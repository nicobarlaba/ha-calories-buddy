"""Shared application actions for dashboard, meal planning, suggestions, rebalancing, and trends."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

from homeassistant.util import dt as dt_util

from custom_components.ha_calories_buddy.actions.context import (
    DashboardUnavailableError,
    OperationFailedError,
    ResourceNotFoundError,
    ValidationError,
    build_food_meta_map,
    ensure_dashboard_state,
    llm_operation_lock,
    parse_iso_date,
    safe_person_payload,
    schedule_person_update,
)
from custom_components.ha_calories_buddy.actions.meals import (
    async_maybe_auto_rebalance_today,
)
from custom_components.ha_calories_buddy.biometrics_backfill import (
    async_build_trends_for_person,
)
from custom_components.ha_calories_buddy.core.models import (
    Macros,
    MealLog,
    MealPlan,
    MealPlanItem,
    MealStatus,
    MealSuggestion,
    PlanGenerationOptions,
    PlanItemStatus,
    RebalanceResult,
    TrendsSummary,
)
from custom_components.ha_calories_buddy.core.planner.macro_scaler import (
    compute_smart_slot_budget,
)
from custom_components.ha_calories_buddy.core.planner.slot_resolver import (
    default_slots_for_language,
    resolve_meal_slot,
)
from custom_components.ha_calories_buddy.core.storage.meal_repo import (
    compute_daily_totals_from_meals,
)
from custom_components.ha_calories_buddy.core.storage.seeder import normalize_text
from custom_components.ha_calories_buddy.runtime import DomainRuntime, PersonRuntimeData

__all__ = [
    "SuggestMealOutput",
    "async_build_dashboard_payload",
    "async_generate_meal_plan",
    "async_get_active_plan",
    "async_get_trends",
    "async_log_suggestion",
    "async_promote_plan_meal",
    "async_rebalance_plan",
    "async_suggest_meal",
    "async_swap_plan_meal",
    "async_swap_plan_meal_by_slot",
    "build_food_meta_map",
    "serialize_plan_with_coverage",
]


@dataclass
class SuggestMealOutput:
    """Typed output from meal suggestion generation."""

    suggestions: list[MealSuggestion]
    target_macros: Macros
    budget_mode_used: str
    meal_slot: str

    def to_payload(self) -> dict[str, Any]:
        """Serialize to JSON-compatible dict for WebSocket and Service responses."""
        return {
            "suggestions": [s.model_dump(mode="json") for s in self.suggestions],
            "target_macros": self.target_macros.model_dump(mode="json"),
            "budget_mode_used": self.budget_mode_used,
            "meal_slot": self.meal_slot,
        }


async def serialize_plan_with_coverage(
    runtime: DomainRuntime,
    person_id: str,
    plan: MealPlan | None,
) -> dict[str, Any] | None:
    """Serialize a MealPlan annotating PLANNED items superseded by non-deleted logs."""
    if plan is None:
        return None
    range_meals = await runtime.meal_repo.list_meals_for_range(
        person_id, plan.start_date, plan.end_date
    )
    covered_by_date: dict[date, set[str]] = {}
    for meal in range_meals:
        if meal.status != MealStatus.DELETED:
            slot_key = normalize_text(meal.meal_slot)
            if slot_key:
                covered_by_date.setdefault(meal.log_date, set()).add(slot_key)

    payload = plan.model_dump(mode="json")
    for day_dict in payload.get("days", []):
        day_d = date.fromisoformat(day_dict["plan_date"])
        day_slots = covered_by_date.get(day_d, set())
        for item_dict in day_dict.get("items", []):
            item_dict["covered_by_log"] = (
                item_dict.get("status") == PlanItemStatus.PLANNED.value
                and normalize_text(item_dict.get("meal_slot", "")) in day_slots
            )
    return payload


async def async_build_dashboard_payload(
    runtime: DomainRuntime,
    person_rt: PersonRuntimeData,
    *,
    req_date: date | str | None = None,
) -> dict[str, Any]:
    """Build the complete dashboard payload for today or any historical/future date."""
    state = await ensure_dashboard_state(person_rt)
    target_date = parse_iso_date(req_date, default=state.today)
    ctx = await person_rt.coordinator.async_compute_date_context(target_date)

    meal_food_ids = [
        item.food_id
        for meal in ctx.meals
        for item in meal.items
        if item.food_id
    ]
    food_meta = await build_food_meta_map(
        runtime, person_rt.person_id, meal_food_ids
    )

    return {
        "person": safe_person_payload(runtime, person_rt.profile),
        "llm_enabled": runtime.is_llm_enabled(person_rt.profile),
        "date": ctx.target_date.isoformat(),
        "today": ctx.today.isoformat(),
        "is_today": ctx.is_today,
        "tdee": ctx.tdee.model_dump(mode="json"),
        "targets": ctx.targets.model_dump(mode="json"),
        "totals": ctx.totals.model_dump(mode="json"),
        "meals": [m.model_dump(mode="json") for m in ctx.meals],
        "planned_today": ctx.planned_payload,
        "planned_today_meta": ctx.planned_today_meta,
        "food_meta": food_meta,
        "latest_weight_kg": ctx.latest_weight_kg,
        "workouts": ctx.workouts,
        "biometrics": ctx.biometrics,
    }


async def async_get_active_plan(
    runtime: DomainRuntime,
    person_rt: PersonRuntimeData,
    *,
    reference_date: str | date | None = None,
) -> dict[str, Any] | None:
    """Fetch and serialize the active meal plan with logged-slot coverage flags."""
    ref_d = parse_iso_date(
        reference_date, default=dt_util.now().date(), field_name="reference_date"
    )
    plan = await runtime.plan_repo.get_active_plan(
        person_rt.person_id, reference_date=ref_d
    )
    return await serialize_plan_with_coverage(runtime, person_rt.person_id, plan)


async def async_generate_meal_plan(
    runtime: DomainRuntime,
    person_rt: PersonRuntimeData,
    *,
    start_date: str | date | None = None,
    num_days: int = 7,
    meal_prep_mode: bool = False,
    notes: str = "",
    reason: str = "ws_generate_plan",
    non_blocking_refresh: bool = False,
) -> MealPlan:
    """Generate and persist a 1-7 day meal plan under per-person LLM lock."""
    data = await ensure_dashboard_state(person_rt)
    start_d = parse_iso_date(start_date, default=data.today, field_name="start_date")
    clamped_days = max(1, min(7, int(num_days)))
    options = PlanGenerationOptions(
        num_days=clamped_days,
        meal_prep_mode=bool(meal_prep_mode),
        notes=notes.strip(),
    )
    workout_ctx = await runtime.workout_repo.build_workout_prompt_context(
        person_rt.person_id,
        start_d,
        options.num_days,
        language=person_rt.profile.language,
        calendar_workouts_by_date=data.calendar_workouts_by_date,
    )
    try:
        async with llm_operation_lock(person_rt):
            plan = await runtime.planner_service.generate_meal_plan(
                person_rt.profile,
                start_date=start_d,
                daily_targets=data.targets,
                options=options,
                reference_today=data.today,
                workout_context=workout_ctx,
            )
    except Exception as exc:  # noqa: BLE001
        raise OperationFailedError(str(exc), code="generate_plan_failed") from exc

    await schedule_person_update(
        runtime,
        person_rt.person_id,
        reason,
        non_blocking_refresh=non_blocking_refresh,
    )
    return plan


async def async_suggest_meal(
    runtime: DomainRuntime,
    person_rt: PersonRuntimeData,
    *,
    meal_slot: str | None = None,
    hint: str = "",
    max_cook_minutes: int | None = None,
    count: int = 3,
    budget_mode: str = "auto",
) -> SuggestMealOutput:
    """Generate 1-3 macro-scaled meal suggestions from fresh single-query SQLite totals."""
    data = await ensure_dashboard_state(person_rt)
    profile = person_rt.profile
    slots = profile.meal_slots or default_slots_for_language(profile.language)
    slot_name = resolve_meal_slot(meal_slot, slots, language=profile.language)
    today = data.today

    meals = await runtime.meal_repo.list_meals_for_date(profile.person_id, today)
    totals = compute_daily_totals_from_meals(meals, today)
    slot_macro, mode_used = compute_smart_slot_budget(
        data.targets,
        slots,
        slot_name,
        totals.consumed,
        set(totals.by_slot.keys()),
        budget_mode=(budget_mode or "auto").strip().lower(),
    )
    workout_ctx = await runtime.workout_repo.build_workout_prompt_context(
        profile.person_id,
        today,
        1,
        language=profile.language,
        calendar_workouts_by_date=data.calendar_workouts_by_date,
    )
    try:
        async with llm_operation_lock(person_rt):
            suggestions = await runtime.planner_service.suggest_meal(
                profile,
                meal_slot=slot_name,
                target_macros=slot_macro,
                user_hint=hint.strip(),
                max_cook_minutes=max_cook_minutes,
                count=max(1, min(3, int(count))),
                reference_date=today,
                budget_mode=mode_used,
                workout_context=workout_ctx,
            )
    except Exception as exc:  # noqa: BLE001
        raise OperationFailedError(str(exc), code="suggest_meal_failed") from exc

    return SuggestMealOutput(
        suggestions=suggestions,
        target_macros=slot_macro,
        budget_mode_used=mode_used,
        meal_slot=slot_name,
    )


async def async_log_suggestion(
    runtime: DomainRuntime,
    person_rt: PersonRuntimeData,
    *,
    suggestion: MealSuggestion | dict[str, Any],
    scale: float = 1.0,
    log_date: str | date | None = None,
    reason: str = "ws_log_suggestion",
    non_blocking_refresh: bool = False,
) -> MealLog:
    """Persist an accepted MealSuggestion as a logged meal and auto-rebalance today."""
    if scale <= 0.0:
        raise ValidationError("scale must be greater than zero")
    target_date = parse_iso_date(log_date, default=dt_util.now().date())
    try:
        validated = (
            suggestion
            if isinstance(suggestion, MealSuggestion)
            else MealSuggestion.model_validate(suggestion)
        )
        meal_log = await runtime.planner_service.log_suggestion_as_meal(
            person_rt.profile,
            validated,
            log_date=target_date,
            actual_scale=float(scale),
        )
    except Exception as exc:  # noqa: BLE001
        raise OperationFailedError(str(exc), code="log_suggestion_failed") from exc

    await async_maybe_auto_rebalance_today(runtime, person_rt, meal_log.log_date)
    await schedule_person_update(
        runtime,
        person_rt.person_id,
        reason,
        non_blocking_refresh=non_blocking_refresh,
    )
    return meal_log


async def async_swap_plan_meal(
    runtime: DomainRuntime,
    person_rt: PersonRuntimeData,
    *,
    plan_item_id: str,
    instruction: str = "",
    reason: str = "ws_swap_plan_meal",
    non_blocking_refresh: bool = False,
) -> MealPlanItem:
    """Swap a planned meal item by ID under per-person LLM lock."""
    try:
        async with llm_operation_lock(person_rt):
            updated = await runtime.planner_service.swap_plan_meal(
                person_rt.profile,
                plan_item_id.strip(),
                user_instruction=instruction.strip(),
            )
    except ValueError as exc:
        raise ResourceNotFoundError(str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise OperationFailedError(str(exc), code="swap_failed") from exc

    await schedule_person_update(
        runtime,
        person_rt.person_id,
        reason,
        non_blocking_refresh=non_blocking_refresh,
    )
    return updated


async def async_swap_plan_meal_by_slot(
    runtime: DomainRuntime,
    person_rt: PersonRuntimeData,
    *,
    meal_slot: str,
    target_date: str | date | None = None,
    instruction: str = "",
    reason: str = "assist_swap_plan_meal",
    non_blocking_refresh: bool = False,
) -> tuple[date, MealPlanItem]:
    """Find a planned meal by date + slot and swap it via LLM."""
    profile = person_rt.profile
    target_d = parse_iso_date(target_date, default=dt_util.now().date())
    slot_name = resolve_meal_slot(
        meal_slot, profile.meal_slots, language=profile.language
    )
    day_plan = await runtime.plan_repo.get_plan_day(profile.person_id, target_d)
    if day_plan is None:
        raise ResourceNotFoundError(f"No active plan for {target_d.isoformat()}")

    item = next(
        (
            it
            for it in day_plan.items
            if it.meal_slot == slot_name and it.status == PlanItemStatus.PLANNED
        ),
        None,
    )
    if item is None:
        raise ResourceNotFoundError(
            f"No planned meal in slot '{slot_name}' on {target_d.isoformat()}"
        )

    updated = await async_swap_plan_meal(
        runtime,
        person_rt,
        plan_item_id=item.plan_item_id,
        instruction=instruction,
        reason=reason,
        non_blocking_refresh=non_blocking_refresh,
    )
    return target_d, updated


async def async_promote_plan_meal(
    runtime: DomainRuntime,
    person_rt: PersonRuntimeData,
    *,
    plan_item_id: str,
    scale: float = 1.0,
    reason: str = "ws_promote_plan_meal",
    non_blocking_refresh: bool = False,
) -> MealLog:
    """Promote a planned meal into a confirmed MealLog and auto-rebalance today."""
    if scale <= 0.0:
        raise ValidationError("scale must be greater than zero")
    try:
        meal_log = await runtime.planner_service.promote_plan_meal(
            person_rt.profile,
            plan_item_id.strip(),
            actual_scale=float(scale),
        )
    except ValueError as exc:
        raise ResourceNotFoundError(str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise OperationFailedError(str(exc), code="promote_failed") from exc

    await async_maybe_auto_rebalance_today(runtime, person_rt, meal_log.log_date)
    await schedule_person_update(
        runtime,
        person_rt.person_id,
        reason,
        non_blocking_refresh=non_blocking_refresh,
    )
    return meal_log


async def async_rebalance_plan(
    runtime: DomainRuntime,
    person_rt: PersonRuntimeData,
    *,
    target_date: str | date | None = None,
    spread_days: int | None = None,
    allow_llm_swap: bool = True,
    reason: str = "ws_rebalance_today",
    non_blocking_refresh: bool = False,
) -> RebalanceResult:
    """Execute intraday or multi-day dynamic rebalancing using fresh SQLite meals/totals."""
    data = await ensure_dashboard_state(person_rt)
    target_d = parse_iso_date(target_date, default=data.today)
    profile = person_rt.profile

    if target_d == data.today:
        daily_targets = data.targets
        bmr_kcal = data.tdee.bmr_kcal
        weight_kg = data.weight_kg
    else:
        ctx = await person_rt.coordinator.async_compute_date_context(target_d)
        daily_targets = ctx.targets
        bmr_kcal = ctx.tdee.bmr_kcal
        weight_kg = float(ctx.biometrics.get("weight_kg") or data.weight_kg)

    try:
        if spread_days is not None:
            if not (2 <= int(spread_days) <= 4):
                raise ValidationError("spread_days must be between 2 and 4")
            meals = await runtime.meal_repo.list_meals_for_date(
                profile.person_id, target_d
            )
            totals = compute_daily_totals_from_meals(meals, target_d)
            excess = totals.consumed.kcal - daily_targets.target_kcal
            res = await runtime.rebalancer_service.rebalance_multiday(
                profile,
                start_date=target_d,
                excess_kcal=excess,
                bmr_kcal=bmr_kcal,
                weight_kg=weight_kg,
                spread_days=int(spread_days),
            )
        else:
            now_t = dt_util.now().time() if target_d == data.today else None
            if allow_llm_swap:
                async with llm_operation_lock(person_rt):
                    res = await runtime.rebalancer_service.rebalance_intraday(
                        profile,
                        target_date=target_d,
                        daily_targets=daily_targets,
                        allow_llm_swap=True,
                        now_time=now_t,
                    )
            else:
                res = await runtime.rebalancer_service.rebalance_intraday(
                    profile,
                    target_date=target_d,
                    daily_targets=daily_targets,
                    allow_llm_swap=False,
                    now_time=now_t,
                )
    except ValidationError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise OperationFailedError(str(exc), code="rebalance_failed") from exc

    await schedule_person_update(
        runtime,
        person_rt.person_id,
        reason,
        non_blocking_refresh=non_blocking_refresh,
    )
    return res


async def async_get_trends(
    runtime: DomainRuntime,
    person_rt: PersonRuntimeData,
    *,
    days: int = 14,
) -> TrendsSummary:
    """Build 7/14/30/90d nutrition, weight EMA, and g/kg trend analytics."""
    try:
        return await async_build_trends_for_person(
            runtime.hass, runtime, person_rt, days=int(days)
        )
    except RuntimeError as exc:
        raise DashboardUnavailableError(str(exc)) from exc
