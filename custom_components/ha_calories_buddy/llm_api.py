"""Home Assistant Assist llm.API tool registration over the shared actions layer."""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from datetime import timedelta
from typing import Any, ClassVar

import probatio as vol
from homeassistant.core import HomeAssistant
from homeassistant.helpers import llm
from homeassistant.util import dt as dt_util
from homeassistant.util.json import JsonValueType

from custom_components.ha_calories_buddy.actions import (
    meals as meal_actions,
)
from custom_components.ha_calories_buddy.actions import (
    planning as planning_actions,
)
from custom_components.ha_calories_buddy.actions import (
    shopping as shopping_actions,
)
from custom_components.ha_calories_buddy.actions import (
    workouts as workout_actions,
)
from custom_components.ha_calories_buddy.actions.context import (
    ActionError,
    ResourceNotFoundError,
    ValidationError,
    ensure_dashboard_state,
    parse_iso_date,
    resolve_person_runtime,
)
from custom_components.ha_calories_buddy.const import DOMAIN
from custom_components.ha_calories_buddy.core.logging import get_logger, log_event
from custom_components.ha_calories_buddy.core.models import (
    Macros,
    MealLog,
    MealStatus,
    PlanItemStatus,
)
from custom_components.ha_calories_buddy.core.planner.slot_resolver import (
    resolve_meal_slot,
)
from custom_components.ha_calories_buddy.identity import (
    PersonAmbiguousError,
    PersonNotFoundError,
    resolve_person,
)
from custom_components.ha_calories_buddy.runtime import DomainRuntime

_LOGGER = get_logger(__name__)

_PREP_STATES = ["raw", "cooked", "ready_to_eat", "unspecified"]
_BUDGET_MODES = ["auto", "remaining", "slot"]
_SHOPPING_ACTIONS = ["get", "generate", "commit", "add_item"]
_WORKOUT_ACTIONS = ["status", "set_training_day", "clear_training_day", "list_schedule"]


def _user_id_from_llm_context(llm_context: llm.LLMContext) -> str | None:
    """Extract the Home Assistant user_id from an Assist LLMContext."""
    if llm_context.context is None:
        return None
    return llm_context.context.user_id


def _build_tool_schema(
    fields: dict[Any, Any],
    *,
    include_person: bool,
) -> vol.Schema:
    """Build a probatio.Schema, omitting the optional `person` field on single-person setups."""
    schema_dict = dict(fields)
    if include_person:
        schema_dict[vol.Optional("person")] = str
    return vol.Schema(schema_dict)


def _tool_error(tool_name: str, exc: Exception) -> llm.ToolResult:
    """Log low-cardinality failure telemetry and return a clean Assist error ToolResult."""
    if isinstance(exc, ActionError):
        log_event(
            _LOGGER,
            logging.WARNING,
            "assist_tool_failed",
            tool=tool_name,
            error_code=exc.code,
            error_type=type(exc).__name__,
        )
        return llm.ToolResult(data={"error": exc.message}, error=True)

    log_event(
        _LOGGER,
        logging.WARNING,
        "assist_tool_failed",
        tool=tool_name,
        error_code="unexpected_error",
        error_type=type(exc).__name__,
    )
    return llm.ToolResult(data={"error": str(exc)}, error=True)


def _meal_macros_payload(
    macros: Macros,
    *,
    kcal_key: str = "kcal",
) -> dict[str, JsonValueType]:
    """Serialize compact meal macros, including `sugars_g` only when tracked."""
    payload: dict[str, JsonValueType] = {
        kcal_key: macros.kcal,
        "protein_g": macros.protein_g,
        "carbs_g": macros.carbs_g,
        "fat_g": macros.fat_g,
        "fiber_g": round(macros.fiber_g or 0.0, 1),
    }
    if macros.sugars_g is not None:
        payload["sugars_g"] = round(macros.sugars_g, 1)
    return payload


def _find_target_meal_item(
    meals: Sequence[MealLog],
    item_name: str | None,
) -> tuple[str, str | None, float]:
    """Locate the target meal and optional item by substring match or single-item fallback."""
    needle = (item_name or "").strip().lower()
    if needle:
        for meal in reversed(meals):
            for item in reversed(meal.items):
                if needle in item.display_name.lower():
                    return meal.log_id, item.item_id, item.input_quantity
        raise ResourceNotFoundError(f"No item matching '{item_name}' logged on this date")

    latest_meal = meals[-1]
    if len(latest_meal.items) == 1:
        only_item = latest_meal.items[0]
        return latest_meal.log_id, only_item.item_id, only_item.input_quantity
    return latest_meal.log_id, None, 0.0


class _CaloriesBuddyTool(llm.Tool):
    """Base Assist tool supporting dynamic single-person parameter slimming."""

    integration = DOMAIN
    _schema_fields: ClassVar[dict[Any, Any]] = {}

    def __init__(self, *, include_person: bool = True) -> None:
        """Initialize the tool with a dynamically slimmed parameter schema."""
        self.parameters = _build_tool_schema(
            self._schema_fields,
            include_person=include_person,
        )


class LogMealTool(_CaloriesBuddyTool):
    """Assist tool to log meals from natural speech or text."""

    name = "log_meal"
    title = "Log meal calories and macros"
    description = (
        "Log a meal consumed by the user from a natural language description. "
        "Preserve all brand names, quantities, units, and raw/cooked wording verbatim in `text`, "
        "and ALWAYS pass `meal_slot` (e.g. Colazione/Breakfast, Pranzo/Lunch, Spuntino/Snack, Cena/Dinner) "
        "when the user mentions which meal it was."
    )
    _schema_fields: ClassVar[dict[Any, Any]] = {
        vol.Required("text"): str,
        vol.Optional("meal_slot"): str,
        vol.Optional("date"): str,
    }

    async def async_call(
        self,
        hass: HomeAssistant,
        tool_input: llm.ToolInput,
        llm_context: llm.LLMContext,
    ) -> llm.ToolResult:
        """Execute natural-language meal logging with non-blocking coordinator refresh."""
        args = tool_input.tool_args
        try:
            runtime, person_rt = resolve_person_runtime(
                hass,
                explicit_person=args.get("person"),
                context_user_id=_user_id_from_llm_context(llm_context),
            )
            result = await meal_actions.async_log_meal_text(
                runtime,
                person_rt,
                text=str(args.get("text") or ""),
                log_date=args.get("date"),
                meal_slot=args.get("meal_slot"),
                source_channel="voice",
                reason="assist_log_meal",
                send_notification=True,
                non_blocking_refresh=True,
            )
        except Exception as exc:  # noqa: BLE001
            return _tool_error(self.name, exc)

        warnings_json: list[JsonValueType] = list(result.warnings)
        data: dict[str, JsonValueType] = {
            "person": person_rt.profile.display_name,
            "date": result.meal_log.log_date.isoformat(),
            "meal_slot": result.meal_log.meal_slot,
            "status": result.meal_log.status.value,
            "needs_confirmation": result.needs_confirmation,
            "summary": result.summary_message,
            "warnings": warnings_json,
            **_meal_macros_payload(result.meal_log.total_macros, kcal_key="kcal"),
        }
        return llm.ToolResult(data=data)


class AddMealItemTool(_CaloriesBuddyTool):
    """Focused Assist tool to add one ingredient to an existing meal or slot."""

    name = "add_meal_item"
    title = "Add ingredient to meal"
    description = (
        "Add a single food or forgotten ingredient to an existing meal (latest meal or specified "
        "`meal_slot`, defaulting to today). Creates a new meal if `meal_slot` has none yet."
    )
    _schema_fields: ClassVar[dict[Any, Any]] = {
        vol.Required("food_name"): str,
        vol.Required("quantity"): vol.All(
            vol.Coerce(float), vol.Range(min=0.01, max=100000.0)
        ),
        vol.Optional("unit", default="g"): str,
        vol.Optional("state", default="unspecified"): vol.In(_PREP_STATES),
        vol.Optional("brand"): str,
        vol.Optional("meal_slot"): str,
        vol.Optional("date"): str,
    }

    async def async_call(
        self,
        hass: HomeAssistant,
        tool_input: llm.ToolInput,
        llm_context: llm.LLMContext,
    ) -> llm.ToolResult:
        """Append an ingredient to a meal or create one in `meal_slot` with non-blocking refresh."""
        args = tool_input.tool_args
        try:
            runtime, person_rt = resolve_person_runtime(
                hass,
                explicit_person=args.get("person"),
                context_user_id=_user_id_from_llm_context(llm_context),
            )
            profile = person_rt.profile
            food_name = str(args.get("food_name") or "").strip()
            if not food_name:
                raise ValidationError("food_name must not be empty")

            raw_qty = args.get("quantity")
            if raw_qty is None:
                raise ValidationError("quantity must be greater than zero")
            qty = float(raw_qty)
            if qty <= 0.0:
                raise ValidationError("quantity must be greater than zero")

            unit = str(args.get("unit") or "g").strip() or "g"
            state = str(args.get("state") or "unspecified").strip().lower()
            brand = (str(args["brand"]).strip() or None) if args.get("brand") else None
            target_date = parse_iso_date(args.get("date"), default=dt_util.now().date())

            meals = await runtime.meal_repo.list_meals_for_date(
                profile.person_id, target_date
            )
            target_meal_id: str | None = None
            resolved_slot: str | None = None
            if args.get("meal_slot"):
                resolved_slot = resolve_meal_slot(
                    str(args["meal_slot"]),
                    profile.meal_slots,
                    language=profile.language,
                )
                for meal in reversed(meals):
                    if meal.meal_slot == resolved_slot:
                        target_meal_id = meal.log_id
                        break
            elif meals:
                target_meal_id = meals[-1].log_id

            if target_meal_id is not None:
                added_meal = await meal_actions.async_add_meal_item(
                    runtime,
                    person_rt,
                    log_id=target_meal_id,
                    name=food_name,
                    brand=brand,
                    quantity=qty,
                    unit=unit,
                    state=state,
                    reason="assist_add_meal_item",
                    non_blocking_refresh=True,
                )
            elif resolved_slot is not None:
                resolved_food_id: str | None = None
                if brand:
                    candidate = await runtime.resolver.resolve_food_candidate(
                        person_id=profile.person_id,
                        name=food_name,
                        brand=brand,
                        language=profile.language,
                        llm_estimator=None,
                    )
                    if candidate is not None:
                        resolved_food_id = candidate.food_id
                logged = await meal_actions.async_log_meal_item(
                    runtime,
                    person_rt,
                    food_id=resolved_food_id,
                    name=food_name,
                    quantity=qty,
                    unit=unit,
                    state=state,
                    meal_slot=resolved_slot,
                    log_date=target_date,
                    source_channel="assist_add_meal_item",
                    reason="assist_add_meal_item",
                    non_blocking_refresh=True,
                )
                added_meal = logged.meal_log
            else:
                raise ValidationError(
                    "No meals logged for this date and no meal_slot provided"
                )
        except Exception as exc:  # noqa: BLE001
            return _tool_error(self.name, exc)

        data: dict[str, JsonValueType] = {
            "person": profile.display_name,
            "date": added_meal.log_date.isoformat(),
            "meal_slot": added_meal.meal_slot,
            "added": True,
            **_meal_macros_payload(added_meal.total_macros, kcal_key="new_meal_kcal"),
        }
        return llm.ToolResult(data=data)


class UpdateMealItemTool(_CaloriesBuddyTool):
    """Focused Assist tool to adjust quantity/unit/state, swap food, or move meal_slot."""

    name = "update_meal_item"
    title = "Update logged meal item or slot"
    description = (
        "Adjust quantity, unit, or raw/cooked state of a logged ingredient, replace a wrongly "
        "recognized ingredient with another Food Vault item (`replacement_food_name`), and/or "
        "change the meal's `new_meal_slot`. Defaults to today's meals."
    )
    _schema_fields: ClassVar[dict[Any, Any]] = {
        vol.Optional("item_name"): str,
        vol.Optional("new_quantity"): vol.All(
            vol.Coerce(float), vol.Range(min=0.01, max=100000.0)
        ),
        vol.Optional("new_unit"): str,
        vol.Optional("new_state"): vol.In(_PREP_STATES),
        vol.Optional("replacement_food_name"): str,
        vol.Optional("replacement_brand"): str,
        vol.Optional("new_meal_slot"): str,
        vol.Optional("date"): str,
    }

    async def async_call(
        self,
        hass: HomeAssistant,
        tool_input: llm.ToolInput,
        llm_context: llm.LLMContext,
    ) -> llm.ToolResult:
        """Update an existing logged meal item and/or move its meal slot."""
        args = tool_input.tool_args
        try:
            runtime, person_rt = resolve_person_runtime(
                hass,
                explicit_person=args.get("person"),
                context_user_id=_user_id_from_llm_context(llm_context),
            )
            profile = person_rt.profile
            today = dt_util.now().date()
            target_date = parse_iso_date(args.get("date"), default=today)

            meals = await runtime.meal_repo.list_meals_for_date(
                profile.person_id, target_date
            )
            if not meals:
                msg = (
                    "No meals logged today"
                    if target_date == today
                    else f"No meals logged on {target_date.isoformat()}"
                )
                raise ResourceNotFoundError(msg)

            target_log_id, target_item_id, current_qty = _find_target_meal_item(
                meals, args.get("item_name")
            )

            raw_new_qty = args.get("new_quantity")
            new_qty: float | None = None
            if raw_new_qty is not None:
                new_qty = float(raw_new_qty)
                if new_qty <= 0.0:
                    raise ValidationError(
                        "new_quantity must be greater than zero; use remove_meal_item to remove an item"
                    )

            new_unit = (
                str(args["new_unit"]).strip() or None
                if args.get("new_unit") is not None
                else None
            )
            new_state = (
                str(args["new_state"]).strip().lower() or None
                if args.get("new_state") is not None
                else None
            )
            replacement_name = str(args.get("replacement_food_name") or "").strip()
            replacement_brand = (
                str(args["replacement_brand"]).strip() or None
                if args.get("replacement_brand")
                else None
            )

            updated: MealLog | None = None
            if replacement_name:
                if target_item_id is None:
                    raise ValidationError(
                        "Specify item_name to replace a specific ingredient"
                    )
                replacement = await runtime.resolver.resolve_food_candidate(
                    person_id=profile.person_id,
                    name=replacement_name,
                    brand=replacement_brand,
                    language=profile.language,
                    llm_estimator=None,
                )
                if replacement is None:
                    raise ResourceNotFoundError(
                        f"Food '{replacement_name}' not found in Food Vault"
                    )
                qty_to_use = new_qty if new_qty is not None else max(1.0, current_qty)
                updated = await meal_actions.async_update_meal_item(
                    runtime,
                    person_rt,
                    log_id=target_log_id,
                    item_id=target_item_id,
                    quantity=qty_to_use,
                    unit=new_unit,
                    state=new_state,
                    food_id=replacement.food_id,
                    reason="assist_update_meal_item",
                    non_blocking_refresh=True,
                )
            elif new_qty is not None or new_unit is not None or new_state is not None:
                if target_item_id is None:
                    raise ValidationError(
                        "Specify item_name to update a specific ingredient"
                    )
                qty_to_use = new_qty if new_qty is not None else max(1.0, current_qty)
                updated = await meal_actions.async_update_meal_item(
                    runtime,
                    person_rt,
                    log_id=target_log_id,
                    item_id=target_item_id,
                    quantity=qty_to_use,
                    unit=new_unit,
                    state=new_state,
                    reason="assist_update_meal_item",
                    non_blocking_refresh=True,
                )

            if args.get("new_meal_slot"):
                updated = await meal_actions.async_update_meal_slot(
                    runtime,
                    person_rt,
                    log_id=target_log_id,
                    meal_slot=str(args["new_meal_slot"]),
                    reason="assist_update_meal_item",
                    non_blocking_refresh=True,
                )

            if updated is None:
                raise ValidationError(
                    "Specify new_quantity, new_unit, new_state, replacement_food_name, "
                    "or new_meal_slot to update"
                )
        except Exception as exc:  # noqa: BLE001
            return _tool_error(self.name, exc)

        data: dict[str, JsonValueType] = {
            "person": profile.display_name,
            "date": updated.log_date.isoformat(),
            "meal_slot": updated.meal_slot,
            **_meal_macros_payload(updated.total_macros, kcal_key="new_meal_kcal"),
        }
        return llm.ToolResult(data=data)


class RemoveMealItemTool(_CaloriesBuddyTool):
    """Focused Assist tool to remove an ingredient from a logged meal."""

    name = "remove_meal_item"
    title = "Remove ingredient from meal"
    description = (
        "Remove a single unwanted ingredient from a logged meal (defaults to today). "
        "Deletes the parent meal automatically if it was the last remaining ingredient."
    )
    _schema_fields: ClassVar[dict[Any, Any]] = {
        vol.Required("item_name"): str,
        vol.Optional("date"): str,
    }

    async def async_call(
        self,
        hass: HomeAssistant,
        tool_input: llm.ToolInput,
        llm_context: llm.LLMContext,
    ) -> llm.ToolResult:
        """Remove a logged meal item and trigger non-blocking coordinator refresh."""
        args = tool_input.tool_args
        try:
            runtime, person_rt = resolve_person_runtime(
                hass,
                explicit_person=args.get("person"),
                context_user_id=_user_id_from_llm_context(llm_context),
            )
            profile = person_rt.profile
            today = dt_util.now().date()
            target_date = parse_iso_date(args.get("date"), default=today)

            meals = await runtime.meal_repo.list_meals_for_date(
                profile.person_id, target_date
            )
            if not meals:
                msg = (
                    "No meals logged today"
                    if target_date == today
                    else f"No meals logged on {target_date.isoformat()}"
                )
                raise ResourceNotFoundError(msg)

            target_log_id, target_item_id, _ = _find_target_meal_item(
                meals, args.get("item_name")
            )
            if target_item_id is None:
                raise ValidationError(
                    "Specify item_name to remove a specific ingredient"
                )

            removed_meal = await meal_actions.async_delete_meal_item(
                runtime,
                person_rt,
                log_id=target_log_id,
                item_id=target_item_id,
                reason="assist_remove_meal_item",
                non_blocking_refresh=True,
            )
        except Exception as exc:  # noqa: BLE001
            return _tool_error(self.name, exc)

        data: dict[str, JsonValueType] = {
            "person": profile.display_name,
            "date": removed_meal.log_date.isoformat(),
            "meal_slot": removed_meal.meal_slot,
            "removed": True,
            "meal_deleted": removed_meal.status == MealStatus.DELETED,
            **_meal_macros_payload(removed_meal.total_macros, kcal_key="new_meal_kcal"),
        }
        return llm.ToolResult(data=data)


class GetTodayNutritionSummaryTool(_CaloriesBuddyTool):
    """Assist tool to query fresh calories, macros, fiber, sugars, remaining budget, and plan."""

    name = "get_today_nutrition_summary"
    title = "Get nutrition summary"
    description = (
        "Check consumed and remaining calories, protein, carbs, fat, fiber, sugars (when tracked), "
        "TDEE, pending meal confirmations, and remaining planned meals for today or an optional `date` (YYYY-MM-DD)."
    )
    _schema_fields: ClassVar[dict[Any, Any]] = {
        vol.Optional("date"): str,
    }

    async def async_call(
        self,
        hass: HomeAssistant,
        tool_input: llm.ToolInput,
        llm_context: llm.LLMContext,
    ) -> llm.ToolResult:
        """Return fresh SQLite-backed daily nutrition totals and remaining planned meals."""
        args = tool_input.tool_args
        try:
            _runtime, person_rt = resolve_person_runtime(
                hass,
                explicit_person=args.get("person"),
                context_user_id=_user_id_from_llm_context(llm_context),
            )
            state = await ensure_dashboard_state(person_rt)
            req_date = parse_iso_date(args.get("date"), default=state.today)
            ctx = await person_rt.coordinator.async_compute_date_context(req_date)
        except Exception as exc:  # noqa: BLE001
            return _tool_error(self.name, exc)

        fiber_consumed = round(ctx.totals.consumed.fiber_g or 0.0, 1)
        planned_list: list[JsonValueType] = [
            {
                "meal_slot": str(p["meal_slot"]),
                "title": str(p["title"]),
                "kcal": round(float(p["macros"]["kcal"]), 1),
                "prep_minutes": int(p["prep_minutes"]),
            }
            for p in ctx.planned_payload
            if p.get("status") == PlanItemStatus.PLANNED.value
            and not p.get("covered_by_log", False)
        ]
        summary_data: dict[str, JsonValueType] = {
            "person": person_rt.profile.display_name,
            "date": ctx.target_date.isoformat(),
            "consumed_kcal": round(ctx.totals.consumed.kcal, 1),
            "target_kcal": round(ctx.targets.target_kcal, 1),
            "remaining_kcal": round(
                ctx.targets.target_kcal - ctx.totals.consumed.kcal, 1
            ),
            "protein_consumed_g": round(ctx.totals.consumed.protein_g, 1),
            "protein_target_g": round(ctx.targets.protein_g, 1),
            "protein_remaining_g": round(
                ctx.targets.protein_g - ctx.totals.consumed.protein_g, 1
            ),
            "carbs_consumed_g": round(ctx.totals.consumed.carbs_g, 1),
            "carbs_target_g": round(ctx.targets.carbs_g, 1),
            "fat_consumed_g": round(ctx.totals.consumed.fat_g, 1),
            "fat_target_g": round(ctx.targets.fat_g, 1),
            "fiber_consumed_g": fiber_consumed,
            "fiber_target_g": round(ctx.targets.fiber_g, 1),
            "fiber_remaining_g": round(ctx.targets.fiber_g - fiber_consumed, 1),
            "tdee_kcal": round(ctx.tdee.tdee_kcal, 1),
            "pending_confirmations": ctx.totals.pending_count,
            "planned_meals_remaining": planned_list,
        }
        if ctx.totals.consumed.sugars_g is not None:
            summary_data["sugars_consumed_g"] = round(ctx.totals.consumed.sugars_g, 1)
        return llm.ToolResult(data=summary_data)


class SuggestMealTool(_CaloriesBuddyTool):
    """Assist tool to propose 1-3 personalized meals matching remaining macros & constraints."""

    name = "suggest_meal"
    title = "Suggest balanced meal or recipe"
    description = (
        "Propose concrete meal/recipe ideas tailored to the user's remaining or slot "
        "calories, macros, dietary constraints, allergies, and max cooking time."
    )
    _schema_fields: ClassVar[dict[Any, Any]] = {
        vol.Optional("meal_slot"): str,
        vol.Optional("hint"): str,
        vol.Optional("max_cook_minutes"): vol.All(
            vol.Coerce(int), vol.Range(min=1, max=480)
        ),
        vol.Optional("budget_mode", default="auto"): vol.In(_BUDGET_MODES),
    }

    async def async_call(
        self,
        hass: HomeAssistant,
        tool_input: llm.ToolInput,
        llm_context: llm.LLMContext,
    ) -> llm.ToolResult:
        """Generate constraint-verified, macro-scaled recipe suggestions."""
        args = tool_input.tool_args
        try:
            runtime, person_rt = resolve_person_runtime(
                hass,
                explicit_person=args.get("person"),
                context_user_id=_user_id_from_llm_context(llm_context),
            )
            max_cook = (
                int(args["max_cook_minutes"])
                if args.get("max_cook_minutes") is not None
                else None
            )
            out = await planning_actions.async_suggest_meal(
                runtime,
                person_rt,
                meal_slot=args.get("meal_slot"),
                hint=str(args.get("hint") or ""),
                max_cook_minutes=max_cook,
                count=3,
                budget_mode=str(args.get("budget_mode") or "auto"),
            )
        except Exception as exc:  # noqa: BLE001
            return _tool_error(self.name, exc)

        opts_json: list[JsonValueType] = []
        for s in out.suggestions:
            opt: dict[str, JsonValueType] = {
                "title": s.title,
                "prep_minutes": s.prep_minutes,
                "kcal": round(s.macros.kcal),
                "protein_g": s.macros.protein_g,
                "carbs_g": s.macros.carbs_g,
                "fat_g": s.macros.fat_g,
                "fiber_g": s.macros.fiber_g or 0.0,
                "ingredients": [
                    f"[{i.course}] {i.name} {round(i.grams)}g"
                    if i.course
                    else f"{i.name} {round(i.grams)}g"
                    for i in s.ingredients
                ],
            }
            if s.macros.sugars_g is not None:
                opt["sugars_g"] = round(s.macros.sugars_g, 1)
            opts_json.append(opt)

        return llm.ToolResult(
            data={
                "person": person_rt.profile.display_name,
                "meal_slot": out.meal_slot,
                "target_kcal": round(out.target_macros.kcal),
                "budget_mode_used": out.budget_mode_used,
                "options": opts_json,
            }
        )


class GenerateMealPlanTool(_CaloriesBuddyTool):
    """Assist tool to generate a 1-7 day meal plan and project onto HA Calendar."""

    name = "generate_meal_plan"
    title = "Generate weekly or multi-day meal plan"
    description = (
        "Generate a personalized 1 to 7 day meal plan matching daily targets, "
        "allergies, preferences, and optional meal-prep batch reuse."
    )
    _schema_fields: ClassVar[dict[Any, Any]] = {
        vol.Optional("num_days", default=7): vol.All(
            vol.Coerce(int), vol.Range(min=1, max=7)
        ),
        vol.Optional("meal_prep_mode", default=False): bool,
        vol.Optional("notes"): str,
        vol.Optional("start_date"): str,
    }

    async def async_call(
        self,
        hass: HomeAssistant,
        tool_input: llm.ToolInput,
        llm_context: llm.LLMContext,
    ) -> llm.ToolResult:
        """Generate and save a new active meal plan passing reference_today cleanly."""
        args = tool_input.tool_args
        try:
            runtime, person_rt = resolve_person_runtime(
                hass,
                explicit_person=args.get("person"),
                context_user_id=_user_id_from_llm_context(llm_context),
            )
            plan = await planning_actions.async_generate_meal_plan(
                runtime,
                person_rt,
                start_date=args.get("start_date"),
                num_days=int(args.get("num_days", 7)),
                meal_prep_mode=bool(args.get("meal_prep_mode", False)),
                notes=str(args.get("notes") or ""),
                reason="assist_generate_plan",
                non_blocking_refresh=True,
            )
        except Exception as exc:  # noqa: BLE001
            return _tool_error(self.name, exc)

        return llm.ToolResult(
            data={
                "person": person_rt.profile.display_name,
                "plan_id": plan.plan_id,
                "start_date": plan.start_date.isoformat(),
                "end_date": plan.end_date.isoformat(),
                "days_generated": len(plan.days),
            }
        )


class SwapPlanMealTool(_CaloriesBuddyTool):
    """Assist tool to replace one planned meal slot on a given date."""

    name = "swap_plan_meal"
    title = "Swap planned meal"
    description = (
        "Replace a single meal in the active meal plan (defaults to today) "
        "according to the user's instruction while preserving daily macro targets."
    )
    _schema_fields: ClassVar[dict[Any, Any]] = {
        vol.Required("meal_slot"): str,
        vol.Optional("instruction"): str,
        vol.Optional("date"): str,
    }

    async def async_call(
        self,
        hass: HomeAssistant,
        tool_input: llm.ToolInput,
        llm_context: llm.LLMContext,
    ) -> llm.ToolResult:
        """Find the matching planned item and regenerate it with non-blocking refresh."""
        args = tool_input.tool_args
        try:
            runtime, person_rt = resolve_person_runtime(
                hass,
                explicit_person=args.get("person"),
                context_user_id=_user_id_from_llm_context(llm_context),
            )
            meal_slot = str(args.get("meal_slot") or "").strip()
            if not meal_slot:
                raise ValidationError("meal_slot is required")
            target_d, updated = await planning_actions.async_swap_plan_meal_by_slot(
                runtime,
                person_rt,
                meal_slot=meal_slot,
                target_date=args.get("date"),
                instruction=str(args.get("instruction") or ""),
                reason="assist_swap_plan_meal",
                non_blocking_refresh=True,
            )
        except Exception as exc:  # noqa: BLE001
            return _tool_error(self.name, exc)

        data: dict[str, JsonValueType] = {
            "person": person_rt.profile.display_name,
            "date": target_d.isoformat(),
            "meal_slot": updated.meal_slot,
            "new_title": updated.title,
            "kcal": round(updated.macros.kcal),
            "protein_g": updated.macros.protein_g,
        }
        if updated.macros.sugars_g is not None:
            data["sugars_g"] = round(updated.macros.sugars_g, 1)
        return llm.ToolResult(data=data)


class RebalanceTodayTool(_CaloriesBuddyTool):
    """Assist tool to dynamically rebalance remaining planned meals or smooth over 2-4 days."""

    name = "rebalance_today"
    title = "Rebalance remaining meal plan"
    description = (
        "Adjust today's remaining planned meals to match actual remaining calories/macros "
        "(or spread an excess/deficit safely across 2-4 upcoming days if `spread_days` is given)."
    )
    _schema_fields: ClassVar[dict[Any, Any]] = {
        vol.Optional("spread_days"): vol.All(
            vol.Coerce(int), vol.Range(min=2, max=4)
        ),
    }

    async def async_call(
        self,
        hass: HomeAssistant,
        tool_input: llm.ToolInput,
        llm_context: llm.LLMContext,
    ) -> llm.ToolResult:
        """Execute intra-day or multi-day rebalancing using fresh SQLite totals."""
        args = tool_input.tool_args
        try:
            runtime, person_rt = resolve_person_runtime(
                hass,
                explicit_person=args.get("person"),
                context_user_id=_user_id_from_llm_context(llm_context),
            )
            spread_days = (
                int(args["spread_days"])
                if args.get("spread_days") is not None
                else None
            )
            res = await planning_actions.async_rebalance_plan(
                runtime,
                person_rt,
                spread_days=spread_days,
                allow_llm_swap=runtime.is_llm_enabled(person_rt.profile),
                reason="assist_rebalance_today",
                non_blocking_refresh=True,
            )
        except Exception as exc:  # noqa: BLE001
            return _tool_error(self.name, exc)

        warnings_json: list[JsonValueType] = list(res.safety_warnings)
        return llm.ToolResult(
            data={
                "person": person_rt.profile.display_name,
                "mode": res.mode,
                "updated_items": len(res.updated_items),
                "summary": res.summary_message,
                "safety_warnings": warnings_json,
            }
        )


class ManageShoppingListTool(_CaloriesBuddyTool):
    """Assist tool to read, generate, edit, or push smart grocery lists to HA todo.*."""

    name = "manage_shopping_list"
    title = "Manage shopping list and HA todo sync"
    description = (
        "Read the current grocery draft (`get`), generate a fresh shopping list from "
        "planned meals (`generate`), append a manual item (`add_item`), or push checked "
        "items to the Home Assistant shopping list (`commit`)."
    )
    _schema_fields: ClassVar[dict[Any, Any]] = {
        vol.Required("action"): vol.In(_SHOPPING_ACTIONS),
        vol.Optional("days", default=7): vol.All(
            vol.Coerce(int), vol.Range(min=1, max=14)
        ),
        vol.Optional("include_household", default=False): bool,
        vol.Optional("item_label"): str,
        vol.Optional("quantity", default=1.0): vol.All(
            vol.Coerce(float), vol.Range(min=0.1, max=10000.0)
        ),
        vol.Optional("unit", default="pcs"): str,
    }

    async def async_call(
        self,
        hass: HomeAssistant,
        tool_input: llm.ToolInput,
        llm_context: llm.LLMContext,
    ) -> llm.ToolResult:
        """Execute a shopping list workflow step via Assist."""
        args = tool_input.tool_args
        action = str(args.get("action") or "").strip().lower()
        try:
            runtime, person_rt = resolve_person_runtime(
                hass,
                explicit_person=args.get("person"),
                context_user_id=_user_id_from_llm_context(llm_context),
            )
            profile = person_rt.profile
            if action not in _SHOPPING_ACTIONS:
                raise ValidationError(f"Unsupported shopping action: {action}")

            if action == "generate":
                today = dt_util.now().date()
                days = max(1, min(14, int(args.get("days", 7))))
                draft = await shopping_actions.async_generate_shopping_draft(
                    runtime,
                    person_rt,
                    start_date=today,
                    end_date=today + timedelta(days=days - 1),
                    include_household=bool(args.get("include_household", False)),
                    reason="assist_shopping_generate",
                )
                return llm.ToolResult(
                    data={
                        "action": "generate",
                        "person": profile.display_name,
                        "draft_id": draft.draft_id,
                        "items_count": len(draft.items),
                        "items": [
                            f"{it.label}: {round(it.quantity, 1)} {it.unit} ({it.aisle})"
                            for it in draft.items[:25]
                        ],
                    }
                )

            if action == "commit":
                res = await shopping_actions.async_commit_shopping_draft(
                    runtime, person_rt
                )
                added_json: list[JsonValueType] = list(res["added_items"])
                commit_data: dict[str, JsonValueType] = {
                    "action": "commit",
                    "person": profile.display_name,
                    "todo_entity": str(res["todo_entity"]),
                    "added_count": int(res["added_count"]),
                    "skipped_duplicates_count": int(res["skipped_duplicates_count"]),
                    "added_items": added_json,
                }
                failed_count = int(res.get("failed_count", 0))
                if failed_count > 0:
                    commit_data["failed_count"] = failed_count
                    commit_data["failed_items"] = list(res.get("failed_items", []))
                return llm.ToolResult(data=commit_data)

            if action == "add_item":
                label = str(args.get("item_label") or "").strip()
                if not label:
                    raise ValidationError("item_label is required for add_item")
                updated = await shopping_actions.async_add_shopping_item(
                    runtime,
                    person_rt,
                    label=label,
                    quantity=float(args.get("quantity", 1.0)),
                    unit=str(args.get("unit") or "pcs"),
                    reason="assist_shopping_add",
                )
                return llm.ToolResult(
                    data={
                        "action": "add_item",
                        "added": label,
                        "items_count": len(updated.items),
                    }
                )

            existing_draft = await runtime.shopping_repo.get_latest_draft(
                profile.person_id, include_committed=True
            )
            if existing_draft is None:
                return llm.ToolResult(
                    data={
                        "action": "get",
                        "person": profile.display_name,
                        "items_count": 0,
                        "items": [],
                    }
                )
            return llm.ToolResult(
                data={
                    "action": "get",
                    "person": profile.display_name,
                    "draft_id": existing_draft.draft_id,
                    "status": existing_draft.status,
                    "items_count": len(existing_draft.items),
                    "items": [
                        f"[{'x' if it.checked else ' '}] {it.label}: {round(it.quantity, 1)} {it.unit}"
                        for it in existing_draft.items[:25]
                    ],
                }
            )
        except Exception as exc:  # noqa: BLE001
            return _tool_error(self.name, exc)


class GetNutritionTrendsTool(_CaloriesBuddyTool):
    """Assist tool returning 7/14/30/90d nutrition, g/kg macros, weight EMA, and ETA."""

    name = "get_nutrition_trends"
    title = "Get nutrition and weight trends"
    description = (
        "Inspect 7, 14, 30, or 90-day weight EMA trend, expected vs actual pace, "
        "goal ETA, adaptive TDEE confidence, calorie adherence, average macros (g and g/kg), "
        "and average sugars (when tracked)."
    )
    _schema_fields: ClassVar[dict[Any, Any]] = {
        vol.Optional("days", default=14): vol.All(
            vol.Coerce(int), vol.Range(min=1, max=365)
        ),
    }

    async def async_call(
        self,
        hass: HomeAssistant,
        tool_input: llm.ToolInput,
        llm_context: llm.LLMContext,
    ) -> llm.ToolResult:
        """Compute and return 7/14/30/90d nutrition, g/kg, and body trend analytics."""
        args = tool_input.tool_args
        try:
            runtime, person_rt = resolve_person_runtime(
                hass,
                explicit_person=args.get("person"),
                context_user_id=_user_id_from_llm_context(llm_context),
            )
            summary = await planning_actions.async_get_trends(
                runtime, person_rt, days=int(args.get("days", 14))
            )
        except Exception as exc:  # noqa: BLE001
            return _tool_error(self.name, exc)

        trends_data: dict[str, JsonValueType] = {
            "person": person_rt.profile.display_name,
            "days": summary.days,
            "logged_days": summary.logged_days,
            "logging_adherence_pct": summary.logging_adherence_pct,
            "avg_kcal": summary.avg_kcal,
            "avg_target_kcal": summary.avg_target_kcal,
            "kcal_adherence_pct": summary.kcal_adherence_pct,
            "avg_protein_g": summary.avg_protein_g,
            "avg_carbs_g": summary.avg_carbs_g,
            "avg_fat_g": summary.avg_fat_g,
            "avg_fiber_g": summary.avg_fiber_g,
            "reference_weight_kg": summary.reference_weight_kg,
            "avg_protein_g_per_kg": summary.avg_protein_g_per_kg,
            "avg_carbs_g_per_kg": summary.avg_carbs_g_per_kg,
            "avg_fat_g_per_kg": summary.avg_fat_g_per_kg,
            "avg_fiber_g_per_kg": summary.avg_fiber_g_per_kg,
            "expected_weekly_rate_kg": summary.expected_vs_actual.expected_weekly_rate_kg,
            "actual_weekly_rate_kg": summary.expected_vs_actual.actual_weekly_rate_kg,
            "pace_status": summary.expected_vs_actual.status,
            "current_weight_ema_kg": summary.expected_vs_actual.current_weight_ema_kg,
            "eta_date": (
                summary.expected_vs_actual.eta_date.isoformat()
                if summary.expected_vs_actual.eta_date
                else None
            ),
            "engine_used": summary.engine_used,
            "adaptive_confidence": summary.adaptive_confidence,
            "wearable_multiplier": summary.wearable_multiplier,
        }
        if summary.avg_sugars_g is not None:
            trends_data["avg_sugars_g"] = summary.avg_sugars_g
        if summary.avg_sugars_g_per_kg is not None:
            trends_data["avg_sugars_g_per_kg"] = summary.avg_sugars_g_per_kg
        return llm.ToolResult(data=trends_data)


class ManageWorkoutsTool(_CaloriesBuddyTool):
    """Assist tool to check or override Training Day status and inspect workout schedule."""

    name = "manage_workouts"
    title = "Manage workouts and Training Day switch"
    description = (
        "Check Training/Rest Day status (`status`), inspect the weekly workout schedule "
        "(`list_schedule`), manually override a date (`set_training_day` with `is_training_day`), "
        "or restore automatic schedule/calendar/activity detection (`clear_training_day`)."
    )
    _schema_fields: ClassVar[dict[Any, Any]] = {
        vol.Required("action"): vol.In(_WORKOUT_ACTIONS),
        vol.Optional("is_training_day"): bool,
        vol.Optional("date"): str,
    }

    async def async_call(
        self,
        hass: HomeAssistant,
        tool_input: llm.ToolInput,
        llm_context: llm.LLMContext,
    ) -> llm.ToolResult:
        """Read or update Training Day status; fetch weekly schedule only for `list_schedule`."""
        args = tool_input.tool_args
        action = str(args.get("action") or "").strip().lower()
        try:
            runtime, person_rt = resolve_person_runtime(
                hass,
                explicit_person=args.get("person"),
                context_user_id=_user_id_from_llm_context(llm_context),
            )
            profile = person_rt.profile
            if action not in _WORKOUT_ACTIONS:
                raise ValidationError(f"Unsupported workouts action: {action}")

            state = await ensure_dashboard_state(person_rt)
            target_d = parse_iso_date(args.get("date"), default=state.today)

            if action == "set_training_day":
                res = await workout_actions.async_set_training_day(
                    runtime,
                    person_rt,
                    target_date=target_d,
                    is_training_day=bool(args.get("is_training_day", True)),
                    source="assist",
                    reason="assist_set_training_day",
                    non_blocking_refresh=True,
                )
            elif action == "clear_training_day":
                res = await workout_actions.async_set_training_day(
                    runtime,
                    person_rt,
                    target_date=target_d,
                    clear_override=True,
                    source="assist",
                    reason="assist_clear_training_day",
                    non_blocking_refresh=True,
                )
            else:
                res = None

            if target_d != state.today:
                ctx = await person_rt.coordinator.async_compute_date_context(target_d)
                is_training = ctx.is_training_day
                source = ctx.training_day_source
                kcal_target = ctx.targets.target_kcal
                carbs_target_g = ctx.targets.carbs_g
            elif res is not None:
                is_training = bool(res["is_training_day"])
                source = str(res["training_day_source"])
                kcal_target = float(res["kcal_target"])
                carbs_target_g = float(res["carbs_target_g"])
            else:
                is_training = state.is_training_day
                source = state.training_day_source
                kcal_target = state.targets.target_kcal
                carbs_target_g = state.targets.carbs_g

            workout_data: dict[str, JsonValueType] = {
                "person": profile.display_name,
                "date": target_d.isoformat(),
                "is_training_day": is_training,
                "source": source,
                "kcal_target": kcal_target,
                "carbs_target_g": carbs_target_g,
            }
            if action == "list_schedule":
                schedule = await runtime.workout_repo.list_schedule(profile.person_id)
                sched_json: list[JsonValueType] = [
                    f"Day {w.weekday}: {w.title} ({w.activity_type.value}, {w.duration_min}m)"
                    for w in schedule
                    if w.enabled
                ]
                workout_data["schedule"] = sched_json
            return llm.ToolResult(data=workout_data)
        except Exception as exc:  # noqa: BLE001
            return _tool_error(self.name, exc)


def _should_expose_llm_tools(
    hass: HomeAssistant,
    runtime: DomainRuntime | None,
    llm_context: llm.LLMContext,
) -> bool:
    """Return True when LLM-dependent tools should be exposed for this Assist caller."""
    if runtime is None or not runtime.persons:
        return False
    try:
        caller_profile = resolve_person(
            hass,
            explicit_person=None,
            context_user_id=_user_id_from_llm_context(llm_context),
        )
    except PersonAmbiguousError:
        return any(
            runtime.is_llm_enabled(prt.profile) for prt in runtime.persons.values()
        )
    except PersonNotFoundError:
        return False
    return runtime.is_llm_enabled(caller_profile)


class CaloriesBuddyLLMAPI(llm.API):
    """Home Assistant Assist API exposing nutrition, shopping, workout, and trends tools."""

    def __init__(self, hass: HomeAssistant) -> None:
        super().__init__(hass=hass, id=DOMAIN, name="HA Calories Buddy")

    async def async_get_api_instance(
        self, llm_context: llm.LLMContext
    ) -> llm.APIInstance:
        """Return API instance dynamically filtered by person count and LLM availability."""
        runtime: DomainRuntime | None = self.hass.data.get(DOMAIN)
        include_person = runtime is not None and len(runtime.persons) > 1
        include_llm_tools = _should_expose_llm_tools(self.hass, runtime, llm_context)

        tools: list[llm.Tool] = []
        if include_llm_tools:
            tools.append(LogMealTool(include_person=include_person))
        tools.extend(
            [
                AddMealItemTool(include_person=include_person),
                UpdateMealItemTool(include_person=include_person),
                RemoveMealItemTool(include_person=include_person),
                GetTodayNutritionSummaryTool(include_person=include_person),
            ]
        )
        if include_llm_tools:
            tools.extend(
                [
                    SuggestMealTool(include_person=include_person),
                    GenerateMealPlanTool(include_person=include_person),
                    SwapPlanMealTool(include_person=include_person),
                ]
            )
        tools.extend(
            [
                RebalanceTodayTool(include_person=include_person),
                ManageShoppingListTool(include_person=include_person),
                GetNutritionTrendsTool(include_person=include_person),
                ManageWorkoutsTool(include_person=include_person),
            ]
        )

        if include_llm_tools:
            api_prompt = (
                "Use HA Calories Buddy tools whenever the user logs meals, adds/updates/removes "
                "logged food items or changes a meal slot, asks about today's calories/macros/"
                "fiber/sugars/TDEE, asks for recipe suggestions, creates/modifies a meal plan, "
                "rebalances today, manages the grocery/shopping list, toggles/checks workouts & "
                "training days, or asks about weight/nutrition trends."
            )
        else:
            api_prompt = (
                "Use HA Calories Buddy tools whenever the user adds/updates/removes logged food "
                "items or changes a meal slot, asks about today's calories/macros/fiber/sugars/"
                "TDEE, rebalances today's plan deterministically, manages the grocery/shopping "
                "list, toggles/checks workouts & training days, or asks about weight/nutrition trends."
            )

        return llm.APIInstance(
            api=self,
            api_prompt=api_prompt,
            llm_context=llm_context,
            tools=tools,
        )


def async_register_llm_api(hass: HomeAssistant) -> Callable[[], None]:
    """Register HA Calories Buddy Assist API and return unregister callback."""
    return llm.async_register_api(hass, CaloriesBuddyLLMAPI(hass))
