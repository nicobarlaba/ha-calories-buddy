"""Intra-day and physiologically safe multi-day dynamic meal plan rebalancer."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import date, time, timedelta

from custom_components.ha_calories_buddy.core.i18n import format_message
from custom_components.ha_calories_buddy.core.llm.base import LLMError
from custom_components.ha_calories_buddy.core.logging import get_logger, log_event
from custom_components.ha_calories_buddy.core.models import (
    EffectiveFood,
    Macros,
    MealPlanItem,
    PersonProfile,
    PlanItemStatus,
    PlannedIngredient,
    PreparationState,
    RebalanceResult,
    RecipeDetail,
    Sex,
)
from custom_components.ha_calories_buddy.core.nutrition.calculator import (
    compute_macros_for_grams,
    sum_macros,
)
from custom_components.ha_calories_buddy.core.nutrition.resolver import FoodResolver
from custom_components.ha_calories_buddy.core.nutrition.yield_factors import (
    convert_to_reference_grams,
)
from custom_components.ha_calories_buddy.core.physiology.targets import (
    TargetResult,
    default_fiber_target_g,
)
from custom_components.ha_calories_buddy.core.planner.macro_scaler import (
    ScalableIngredientInput,
    scale_day_meals,
)
from custom_components.ha_calories_buddy.core.planner.meal_planner import (
    MealPlannerService,
)
from custom_components.ha_calories_buddy.core.planner.slot_resolver import (
    default_slots_for_language,
    extract_logged_slot_keys,
    is_slot_expired_for_today,
)
from custom_components.ha_calories_buddy.core.storage.meal_repo import (
    MealRepository,
    compute_daily_totals_from_meals,
)
from custom_components.ha_calories_buddy.core.storage.plan_repo import (
    MealPlanRepository,
)
from custom_components.ha_calories_buddy.core.storage.seeder import normalize_text

_LOGGER = get_logger(__name__)
_RESOLVE_CONCURRENCY = 4

RebalanceResolveKey = tuple[str, str, str, PreparationState]
RebalanceResolveCache = dict[RebalanceResolveKey, EffectiveFood | None]


class MealRebalancerService:
    """Dynamically adjusts planned meals when actual intake diverges from targets."""

    def __init__(
        self,
        *,
        plan_repo: MealPlanRepository,
        meal_repo: MealRepository,
        resolver: FoodResolver,
        planner_service: MealPlannerService,
    ) -> None:
        self._plan_repo = plan_repo
        self._meal_repo = meal_repo
        self._resolver = resolver
        self._planner = planner_service

    async def rebalance_intraday(
        self,
        profile: PersonProfile,
        *,
        target_date: date,
        daily_targets: TargetResult,
        allow_llm_swap: bool = True,
        now_time: time | None = None,
    ) -> RebalanceResult:
        """Recalibrate remaining planned meals on target_date to close the daily macro gap."""
        logged_meals = await self._meal_repo.list_meals_for_date(
            profile.person_id, target_date
        )
        totals = compute_daily_totals_from_meals(logged_meals, target_date)
        consumed = totals.consumed
        remaining_budget = Macros(
            kcal=max(0.0, daily_targets.target_kcal - consumed.kcal),
            protein_g=max(0.0, daily_targets.protein_g - consumed.protein_g),
            carbs_g=max(0.0, daily_targets.carbs_g - consumed.carbs_g),
            fat_g=max(0.0, daily_targets.fat_g - consumed.fat_g),
            fiber_g=max(0.0, daily_targets.fiber_g - (consumed.fiber_g or 0.0)),
        )
        logged_slots = extract_logged_slot_keys(logged_meals)
        configured_slots = profile.meal_slots or default_slots_for_language(
            profile.language
        )

        plan_day = await self._plan_repo.get_plan_day(profile.person_id, target_date)
        remaining_items = (
            [
                it
                for it in plan_day.items
                if it.status == PlanItemStatus.PLANNED
                and normalize_text(it.meal_slot) not in logged_slots
                and not is_slot_expired_for_today(
                    it.meal_slot,
                    configured_slots,
                    now_time=now_time,
                    logged_slot_keys=logged_slots,
                )
            ]
            if plan_day is not None
            else []
        )

        if not remaining_items:
            return RebalanceResult(
                mode="no_items",
                remaining_before=remaining_budget,
                remaining_after=remaining_budget,
                safety_warnings=[],
                summary_message=format_message(
                    profile.language, "rebalance_no_items"
                ),
            )

        raw_remaining_kcal = daily_targets.target_kcal - consumed.kcal
        if raw_remaining_kcal < 100.0 or (
            daily_targets.target_kcal > 0.0
            and raw_remaining_kcal <= 0.05 * daily_targets.target_kcal
        ):
            log_event(
                _LOGGER,
                logging.INFO,
                "meal_plan_rebalance_budget_reached",
                person_id=profile.person_id,
                remaining_kcal=round(max(0.0, raw_remaining_kcal)),
            )
            return RebalanceResult(
                mode="budget_reached",
                updated_items=[],
                updated_days=[],
                remaining_before=remaining_budget,
                remaining_after=remaining_budget,
                safety_warnings=["over_budget_suggest_multiday"],
                summary_message=format_message(
                    profile.language,
                    "rebalance_budget_reached",
                    kcal=round(max(0.0, raw_remaining_kcal)),
                ),
            )

        warnings: list[str] = []
        if raw_remaining_kcal < 250.0:
            warnings.append("over_budget_suggest_multiday")

        # Stage 1: fast deterministic re-scaling (0 LLM calls)
        resolve_cache: RebalanceResolveCache = {}
        rescaled_items, fit_warning = await self._deterministic_rescale_items(
            profile=profile,
            items=remaining_items,
            remaining_budget=remaining_budget,
            resolve_cache=resolve_cache,
        )

        # Stage 2: swap remaining slots via Chef LLM if scaling hit hard culinary limits
        used_swap = False
        if (
            fit_warning
            and allow_llm_swap
            and remaining_budget.kcal >= 250.0
        ):
            try:
                swapped: list[MealPlanItem] = []
                anchor_macros = [
                    self._compute_item_anchor_macros(
                        it, self._parse_ingredients(it), resolve_cache
                    )
                    for it in remaining_items
                ]
                slot_targets = self._allocate_anchored_slot_budgets(
                    anchor_macros,
                    remaining_budget,
                    min_kcal=120.0,
                    min_protein=5.0,
                    min_fat=2.0,
                )
                for it, slot_target in zip(
                    remaining_items, slot_targets, strict=True
                ):
                    updated_it = await self._planner.swap_plan_meal(
                        profile,
                        it.plan_item_id,
                        user_instruction=(
                            "Rebalance for remaining daily macro budget after earlier intake; "
                            "favor lean high-protein, high-satiety ingredients fitting the exact macro gap."
                        ),
                        target_override=slot_target,
                    )
                    swapped.append(updated_it)
                rescaled_items = swapped
                used_swap = True
            except (RuntimeError, LLMError):
                # LLM unconfigured or swap failed: keep best-effort deterministic rescaled items
                warnings.append("llm_unavailable_kept_rescaled")

        if not used_swap:
            await self._plan_repo.replace_plan_items_batch(rescaled_items)

        log_event(
            _LOGGER,
            logging.INFO,
            "meal_plan_rebalanced_intraday",
            person_id=profile.person_id,
            mode="intraday_swap" if used_swap else "intraday_rescale",
            items=len(rescaled_items),
        )
        msg_key = "rebalance_swap_ok" if used_swap else "rebalance_intraday_ok"
        return RebalanceResult(
            mode="intraday_swap" if used_swap else "intraday_rescale",
            updated_items=rescaled_items,
            updated_days=[target_date],
            remaining_before=remaining_budget,
            remaining_after=remaining_budget,
            safety_warnings=warnings,
            summary_message=format_message(
                profile.language, msg_key, kcal=round(remaining_budget.kcal)
            ),
        )

    async def rebalance_multiday(
        self,
        profile: PersonProfile,
        *,
        start_date: date,
        excess_kcal: float,
        bmr_kcal: float,
        weight_kg: float,
        spread_days: int = 3,
    ) -> RebalanceResult:
        """Spread a caloric surplus/deficit over the next 2-4 days respecting physiological floors."""
        clamped_days = max(2, min(4, int(spread_days)))
        kcal_floor = max(
            1200.0 if profile.sex == Sex.FEMALE else 1500.0,
            0.85 * bmr_kcal,
        )
        fat_floor_g = 0.65 * weight_kg
        delta_per_day = -excess_kcal / clamped_days

        updated_items: list[MealPlanItem] = []
        updated_days: list[date] = []
        warnings: list[str] = []
        resolve_cache: RebalanceResolveCache = {}

        for offset in range(1, clamped_days + 1):
            day_date = start_date + timedelta(days=offset)
            plan_day = await self._plan_repo.get_plan_day(profile.person_id, day_date)
            if plan_day is None:
                continue

            cur = plan_day.target_macros
            raw_new_kcal = cur.kcal + delta_per_day
            if raw_new_kcal < kcal_floor:
                new_kcal = kcal_floor
                warnings.append("daily_calorie_floor_enforced")
            else:
                new_kcal = raw_new_kcal

            actual_delta_kcal = new_kcal - cur.kcal
            # Preserve protein target; distribute caloric adjustment across carbs (70%) and fats (30%)
            new_fat = max(fat_floor_g, cur.fat_g + (0.30 * actual_delta_kcal) / 9.0)
            fat_kcal_delta = (new_fat - cur.fat_g) * 9.0
            carbs_kcal_delta = actual_delta_kcal - fat_kcal_delta
            new_carbs = max(30.0, cur.carbs_g + (carbs_kcal_delta / 4.0))

            new_target = Macros(
                kcal=round(new_kcal, 1),
                protein_g=round(cur.protein_g, 1),
                carbs_g=round(new_carbs, 1),
                fat_g=round(new_fat, 1),
                fiber_g=cur.fiber_g or default_fiber_target_g(new_kcal),
            )

            planned_items = [
                it for it in plan_day.items if it.status == PlanItemStatus.PLANNED
            ]
            day_rescaled: list[MealPlanItem] = []
            if planned_items:
                day_rescaled, _ = await self._deterministic_rescale_items(
                    profile=profile,
                    items=planned_items,
                    remaining_budget=new_target,
                    resolve_cache=resolve_cache,
                )
            await self._plan_repo.save_rebalanced_day(
                plan_day.plan_day_id, new_target, day_rescaled
            )
            updated_items.extend(day_rescaled)
            updated_days.append(day_date)

        zero_macros = Macros(kcal=0.0, protein_g=0.0, carbs_g=0.0, fat_g=0.0, fiber_g=0.0)
        log_event(
            _LOGGER,
            logging.INFO,
            "meal_plan_rebalanced_multiday",
            person_id=profile.person_id,
            days=len(updated_days),
        )
        return RebalanceResult(
            mode="multiday_smooth",
            updated_items=updated_items,
            updated_days=updated_days,
            remaining_before=zero_macros,
            remaining_after=zero_macros,
            safety_warnings=list(dict.fromkeys(warnings)),
            summary_message=format_message(
                profile.language, "rebalance_multiday_ok", days=len(updated_days)
            ),
        )

    async def _deterministic_rescale_items(
        self,
        *,
        profile: PersonProfile,
        items: list[MealPlanItem],
        remaining_budget: Macros,
        resolve_cache: RebalanceResolveCache | None = None,
    ) -> tuple[list[MealPlanItem], bool]:
        cache = resolve_cache if resolve_cache is not None else {}

        parsed_by_item: list[list[PlannedIngredient]] = []
        uncached: dict[RebalanceResolveKey, PlannedIngredient] = {}

        for it in items:
            ings = self._parse_ingredients(it)
            parsed_by_item.append(ings)
            for ing in ings:
                key = self._ingredient_cache_key(ing)
                if key not in cache and key not in uncached:
                    uncached[key] = ing

        if uncached:
            semaphore = asyncio.Semaphore(_RESOLVE_CONCURRENCY)
            keys = list(uncached.keys())

            async def _resolve_one(ing: PlannedIngredient) -> EffectiveFood | None:
                async with semaphore:
                    return await self._resolver.resolve_food_candidate(
                        person_id=profile.person_id,
                        name=ing.name,
                        brand=ing.brand,
                        food_id=ing.food_id,
                        state=ing.preparation_state,
                        language=profile.language,
                    )

            resolved_batch = await asyncio.gather(
                *(_resolve_one(uncached[key]) for key in keys)
            )
            for key, food in zip(keys, resolved_batch, strict=True):
                cache[key] = food

        anchor_macros = [
            self._compute_item_anchor_macros(it, ings, cache)
            for it, ings in zip(items, parsed_by_item, strict=True)
        ]
        slot_budgets = self._allocate_anchored_slot_budgets(
            anchor_macros,
            remaining_budget,
            min_kcal=80.0,
            min_protein=2.0,
            min_fat=1.0,
        )

        skeletons: list[tuple[str, list[ScalableIngredientInput], Macros]] = []
        for it, ings, slot_budget in zip(
            items, parsed_by_item, slot_budgets, strict=True
        ):
            scalable = [
                ScalableIngredientInput(
                    name=ing.name,
                    food=cache.get(self._ingredient_cache_key(ing)),
                    proposed_grams=(anchor_g := self._anchor_grams(ing)),
                    preparation_state=ing.preparation_state,
                    role=ing.role,
                    brand=ing.brand,
                    course=ing.course,
                    base_grams=anchor_g,
                )
                for ing in ings
            ]
            skeletons.append((it.meal_slot, scalable, slot_budget))

        scaled_meals, _, day_warn = scale_day_meals(skeletons, remaining_budget)
        result: list[MealPlanItem] = []
        for idx, it in enumerate(items):
            _, scaled_ings, new_macros, meal_warn = scaled_meals[idx]
            try:
                recipe = RecipeDetail.model_validate_json(it.recipe_json or "{}")
            except Exception:  # noqa: BLE001
                recipe = RecipeDetail(prep_minutes=it.prep_minutes)
            recipe.macro_fit_warning = meal_warn
            result.append(
                MealPlanItem(
                    plan_item_id=it.plan_item_id,
                    plan_day_id=it.plan_day_id,
                    meal_slot=it.meal_slot,
                    title=it.title,
                    recipe_json=recipe.model_dump_json(),
                    ingredients_json=json.dumps(
                        [ing.model_dump(mode="json") for ing in scaled_ings]
                    ),
                    macros=new_macros,
                    prep_minutes=it.prep_minutes,
                    macro_fit_warning=meal_warn,
                    status=it.status,
                )
            )
        return result, day_warn

    @staticmethod
    def _parse_ingredients(item: MealPlanItem) -> list[PlannedIngredient]:
        raw_ings = json.loads(item.ingredients_json or "[]")
        return [PlannedIngredient.model_validate(raw) for raw in raw_ings]

    @staticmethod
    def _anchor_grams(ing: PlannedIngredient) -> float:
        """Return immutable baseline grams for reversible scaling."""
        return (
            ing.base_grams
            if ing.base_grams is not None and ing.base_grams > 0.0
            else ing.grams
        )

    @classmethod
    def _compute_item_anchor_macros(
        cls,
        item: MealPlanItem,
        ingredients: list[PlannedIngredient],
        cache: RebalanceResolveCache,
    ) -> Macros:
        """Compute baseline meal macros anchored to each ingredient's base_grams."""
        if not ingredients:
            return item.macros
        ing_macros: list[Macros] = []
        for ing in ingredients:
            anchor_g = cls._anchor_grams(ing)
            food = cache.get(cls._ingredient_cache_key(ing))
            if food is not None:
                eff_state = ing.preparation_state
                if eff_state == PreparationState.UNSPECIFIED:
                    eff_state = food.preparation_state
                ref_grams = convert_to_reference_grams(
                    input_grams=anchor_g,
                    effective_state=eff_state,
                    ref_state=food.preparation_state,
                    yield_factor=food.yield_factor,
                )
                ing_macros.append(
                    compute_macros_for_grams(food.macros_per_100g, ref_grams)
                )
            elif ing.grams > 0.0:
                scale = anchor_g / ing.grams
                ing_macros.append(
                    Macros(
                        kcal=round(ing.macros.kcal * scale, 1),
                        protein_g=round(ing.macros.protein_g * scale, 1),
                        carbs_g=round(ing.macros.carbs_g * scale, 1),
                        fat_g=round(ing.macros.fat_g * scale, 1),
                        fiber_g=(
                            round(ing.macros.fiber_g * scale, 1)
                            if ing.macros.fiber_g is not None
                            else None
                        ),
                        sugars_g=(
                            round(ing.macros.sugars_g * scale, 1)
                            if ing.macros.sugars_g is not None
                            else None
                        ),
                    )
                )
            else:
                ing_macros.append(ing.macros)
        total = sum_macros(ing_macros)
        return total if total.kcal > 0.0 else item.macros

    @staticmethod
    def _allocate_anchored_slot_budgets(
        anchor_macros: list[Macros],
        remaining_budget: Macros,
        *,
        min_kcal: float,
        min_protein: float,
        min_fat: float,
    ) -> list[Macros]:
        """Distribute remaining_budget across items using base_grams-anchored macro shares."""
        total_k = sum(max(m.kcal, 100.0) for m in anchor_macros) or 1.0
        total_p = sum(m.protein_g for m in anchor_macros)
        total_c = sum(m.carbs_g for m in anchor_macros)
        total_f = sum(m.fat_g for m in anchor_macros)

        budgets: list[Macros] = []
        for m in anchor_macros:
            k_share = max(m.kcal, 100.0) / total_k
            p_share = (m.protein_g / total_p) if total_p > 1.0 else k_share
            c_share = (m.carbs_g / total_c) if total_c > 1.0 else k_share
            f_share = (m.fat_g / total_f) if total_f > 1.0 else k_share
            budgets.append(
                Macros(
                    kcal=max(min_kcal, remaining_budget.kcal * k_share),
                    protein_g=max(min_protein, remaining_budget.protein_g * p_share),
                    carbs_g=max(0.0, remaining_budget.carbs_g * c_share),
                    fat_g=max(min_fat, remaining_budget.fat_g * f_share),
                    fiber_g=(remaining_budget.fiber_g or 0.0) * k_share,
                )
            )
        return budgets

    @staticmethod
    def _ingredient_cache_key(ing: PlannedIngredient) -> RebalanceResolveKey:
        return (
            ing.food_id or "",
            normalize_text(ing.name),
            normalize_text(ing.brand or ""),
            ing.preparation_state,
        )
