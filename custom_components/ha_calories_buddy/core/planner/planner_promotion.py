"""Promotion service converting planned meals or Chef suggestions into confirmed MealLogs."""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Sequence
from datetime import UTC, date, datetime

from custom_components.ha_calories_buddy.core.logging import get_logger, log_event
from custom_components.ha_calories_buddy.core.models import (
    Macros,
    MealLog,
    MealLogItem,
    MealStatus,
    MealSuggestion,
    PersonProfile,
    PlanItemStatus,
    PlannedIngredient,
)
from custom_components.ha_calories_buddy.core.nutrition.calculator import sum_macros
from custom_components.ha_calories_buddy.core.planner.slot_resolver import (
    resolve_meal_slot,
)
from custom_components.ha_calories_buddy.core.storage.meal_repo import MealRepository
from custom_components.ha_calories_buddy.core.storage.plan_repo import (
    MealPlanRepository,
)

_LOGGER = get_logger(__name__)


class MealPromotionService:
    """Promotes planned meal slots and accepted Chef suggestions into confirmed MealLogs."""

    def __init__(
        self,
        *,
        plan_repo: MealPlanRepository,
        meal_repo: MealRepository,
    ) -> None:
        self._plan_repo = plan_repo
        self._meal_repo = meal_repo

    @staticmethod
    def _build_scaled_log_items(
        *,
        log_id: str,
        ingredients: Sequence[PlannedIngredient],
        scale: float,
    ) -> list[MealLogItem]:
        """Scale planned ingredients into MealLogItem entries under a shared log_id."""
        log_items: list[MealLogItem] = []
        for ing in ingredients:
            scaled_grams = round(ing.grams * scale, 1)
            scaled_macros = Macros(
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
            log_items.append(
                MealLogItem(
                    item_id=f"item_{uuid.uuid4().hex[:12]}",
                    log_id=log_id,
                    food_id=ing.food_id,
                    display_name=ing.name,
                    brand=ing.brand,
                    input_quantity=scaled_grams,
                    input_unit="g",
                    input_state=ing.preparation_state,
                    resolved_grams_ref=scaled_grams,
                    macros=scaled_macros,
                )
            )
        return log_items

    async def promote_plan_meal(
        self,
        profile: PersonProfile,
        plan_item_id: str,
        *,
        actual_scale: float = 1.0,
    ) -> MealLog:
        """Convert a planned meal item into a confirmed MealLog in one tap."""
        found = await self._plan_repo.get_plan_item(profile.person_id, plan_item_id)
        if found is None:
            raise ValueError(f"Planned item not found: {plan_item_id}")

        plan_day, plan_item = found
        scale = max(0.1, min(5.0, float(actual_scale)))

        raw_ings = json.loads(plan_item.ingredients_json or "[]")
        planned_ings = [PlannedIngredient.model_validate(raw) for raw in raw_ings]
        log_id = f"log_{uuid.uuid4().hex[:12]}"
        log_items = self._build_scaled_log_items(
            log_id=log_id,
            ingredients=planned_ings,
            scale=scale,
        )

        total_macros = sum_macros([i.macros for i in log_items])
        meal_slot = resolve_meal_slot(
            plan_item.meal_slot,
            profile.meal_slots,
            language=profile.language,
        )
        meal_log = MealLog(
            log_id=log_id,
            person_id=profile.person_id,
            log_date=plan_day.plan_date,
            meal_slot=meal_slot,
            logged_at=datetime.now(UTC),
            status=MealStatus.CONFIRMED,
            source_channel="plan_promote",
            raw_input_text=plan_item.title,
            total_macros=total_macros,
            plan_item_id=plan_item.plan_item_id,
            items=log_items,
        )
        await self._meal_repo.create_meal_log(meal_log)
        await self._plan_repo.update_plan_item_status(
            profile.person_id, plan_item.plan_item_id, PlanItemStatus.CONSUMED
        )
        log_event(
            _LOGGER,
            logging.INFO,
            "plan_meal_promoted",
            person_id=profile.person_id,
            scale=scale,
        )
        return meal_log

    async def log_suggestion_as_meal(
        self,
        profile: PersonProfile,
        suggestion: MealSuggestion,
        *,
        log_date: date | None = None,
        actual_scale: float = 1.0,
    ) -> MealLog:
        """Persist an accepted MealSuggestion as one single grouped confirmed MealLog."""
        scale = max(0.1, min(5.0, float(actual_scale)))
        log_id = f"log_{uuid.uuid4().hex[:12]}"
        log_items = self._build_scaled_log_items(
            log_id=log_id,
            ingredients=suggestion.ingredients,
            scale=scale,
        )

        total_macros = sum_macros([i.macros for i in log_items])
        meal_slot = resolve_meal_slot(
            suggestion.meal_slot,
            profile.meal_slots,
            language=profile.language,
        )
        meal_log = MealLog(
            log_id=log_id,
            person_id=profile.person_id,
            log_date=log_date or date.today(),
            meal_slot=meal_slot,
            logged_at=datetime.now(UTC),
            status=MealStatus.CONFIRMED,
            source_channel="suggestion_accept",
            raw_input_text=suggestion.title,
            total_macros=total_macros,
            plan_item_id=None,
            items=log_items,
        )
        await self._meal_repo.create_meal_log(meal_log)
        log_event(
            _LOGGER,
            logging.INFO,
            "suggestion_logged_as_meal",
            person_id=profile.person_id,
            scale=scale,
            item_count=len(log_items),
        )
        return meal_log
