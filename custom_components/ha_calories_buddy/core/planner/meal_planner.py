"""Phase 2 Chef & Dietitian service: recipe suggestions, 7-day plans, swaps, promotion."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta

from custom_components.ha_calories_buddy.core.llm.base import LLMClient
from custom_components.ha_calories_buddy.core.llm.prompts.meal_plan import (
    build_suggest_meal_prompts,
    build_swap_meal_prompts,
)
from custom_components.ha_calories_buddy.core.logging import get_logger, log_event
from custom_components.ha_calories_buddy.core.models import (
    Macros,
    MealLog,
    MealPlan,
    MealPlanItem,
    MealSuggestion,
    PersonProfile,
    PlanGenerationOptions,
    PlanItemStatus,
)
from custom_components.ha_calories_buddy.core.nutrition.calculator import sum_macros
from custom_components.ha_calories_buddy.core.nutrition.resolver import FoodResolver
from custom_components.ha_calories_buddy.core.physiology.targets import TargetResult
from custom_components.ha_calories_buddy.core.planner.macro_scaler import (
    allocate_slot_targets,
    scale_meal_ingredients,
)
from custom_components.ha_calories_buddy.core.planner.planner_catalog import (
    VaultCatalogBuilder,
)
from custom_components.ha_calories_buddy.core.planner.planner_generation import (
    MAX_SAFETY_RETRIES,
    HardConstraintViolationError,
    ResolveCache,
    SafeMealGenerator,
    build_plan_item,
)
from custom_components.ha_calories_buddy.core.planner.planner_promotion import (
    MealPromotionService,
)
from custom_components.ha_calories_buddy.core.planner.planner_quality import (
    MealQualityValidator,
    _find_sweet_slot_savory_item,
    _primary_anchor_pair,
)
from custom_components.ha_calories_buddy.core.planner.preferences import (
    PreferenceEngine,
)
from custom_components.ha_calories_buddy.core.planner.slot_resolver import (
    default_slots_for_language,
    resolve_meal_slot,
)
from custom_components.ha_calories_buddy.core.storage.meal_repo import MealRepository
from custom_components.ha_calories_buddy.core.storage.plan_repo import (
    MealPlanRepository,
)
from custom_components.ha_calories_buddy.core.storage.recipe_repo import (
    RecipeRepository,
)

__all__ = [
    "HardConstraintViolationError",
    "MAX_SAFETY_RETRIES",
    "MealPlannerService",
    "_find_sweet_slot_savory_item",
    "_primary_anchor_pair",
]

_LOGGER = get_logger(__name__)


class MealPlannerService:
    """Orchestrates AI recipe proposals, zero-trust allergen filtering, and macro scaling."""

    def __init__(
        self,
        *,
        plan_repo: MealPlanRepository,
        meal_repo: MealRepository,
        preference_engine: PreferenceEngine,
        resolver: FoodResolver,
        llm_client_getter: Callable[[PersonProfile], LLMClient | None],
        recipe_repo: RecipeRepository | None = None,
        max_concurrent_days: int | None = None,
    ) -> None:
        self._plan_repo = plan_repo
        self._meal_repo = meal_repo
        self._pref_engine = preference_engine
        self._resolver = resolver
        self._get_llm = llm_client_getter
        self._recipe_repo = recipe_repo

        self._quality = MealQualityValidator()
        self._catalog = VaultCatalogBuilder(
            resolver=resolver,
            recipe_repo=recipe_repo,
        )
        self._promotion = MealPromotionService(
            plan_repo=plan_repo,
            meal_repo=meal_repo,
        )
        self._generator = SafeMealGenerator(
            preference_engine=preference_engine,
            resolver=resolver,
            meal_repo=meal_repo,
            quality_validator=self._quality,
            max_concurrent_days=max_concurrent_days,
        )

    async def suggest_meal(
        self,
        profile: PersonProfile,
        *,
        meal_slot: str | None = None,
        target_macros: Macros,
        user_hint: str = "",
        max_cook_minutes: int | None = None,
        count: int = 3,
        reference_date: date | None = None,
        budget_mode: str = "auto",
        workout_context: str = "",
    ) -> list[MealSuggestion]:
        """Generate 1-3 constraint-verified, macro-scaled meal suggestions on demand."""
        llm_client = self._require_llm(profile)
        slots = profile.meal_slots or default_slots_for_language(profile.language)
        chosen_slot = resolve_meal_slot(
            meal_slot, slots, language=profile.language
        )
        slot_cfg = next((s for s in slots if s.name == chosen_slot), slots[0])
        cook_limit = (
            max_cook_minutes
            if max_cook_minutes is not None
            else slot_cfg.max_cook_minutes
        )

        ctx = await self._pref_engine.build_context(profile, reference_date=reference_date)
        vault_hint = await self._build_vault_catalog_hint(
            profile, meal_slot=chosen_slot, user_hint=user_hint
        )
        requested_count = max(1, min(3, count))
        sys_prompt, user_prompt = build_suggest_meal_prompts(
            profile=profile,
            ctx=ctx,
            meal_slot=chosen_slot,
            target_macros=target_macros,
            max_cook_minutes=cook_limit,
            user_hint=user_hint,
            count=requested_count,
            vault_catalog_hint=vault_hint,
            workout_context=workout_context,
        )

        safe_skeletons = await self._generator.generate_safe_suggestions(
            llm_client=llm_client,
            profile=profile,
            ctx=ctx,
            chosen_slot=chosen_slot,
            requested_count=requested_count,
            user_hint=user_hint,
            system_prompt=sys_prompt,
            user_prompt=user_prompt,
        )

        suggestions: list[MealSuggestion] = []
        for skel, resolved_ings in safe_skeletons[:requested_count]:
            scaled_ings, macros, macro_warn = scale_meal_ingredients(
                resolved_ings, target_macros
            )
            suggestions.append(
                MealSuggestion(
                    title=skel.title,
                    meal_slot=chosen_slot,
                    prep_minutes=skel.prep_minutes,
                    steps=skel.steps,
                    tips=skel.tips,
                    ingredients=scaled_ings,
                    macros=macros,
                    target_macros=target_macros,
                    budget_mode=budget_mode,
                    macro_fit_warning=macro_warn,
                )
            )
        return suggestions

    async def generate_meal_plan(
        self,
        profile: PersonProfile,
        *,
        start_date: date,
        daily_targets: TargetResult,
        options: PlanGenerationOptions,
        reference_today: date | None = None,
        workout_context: str = "",
    ) -> MealPlan:
        """Generate a 1-7 day meal plan using cloud-safe parallel waves & <=5% macro scaling."""
        llm_client = self._require_llm(profile)
        slots = profile.meal_slots or default_slots_for_language(profile.language)
        slot_targets = allocate_slot_targets(daily_targets, slots)
        ctx = await self._pref_engine.build_context(profile, reference_date=start_date)
        vault_hint = await self._build_vault_catalog_hint(profile)
        today_date = reference_today or date.today()

        day_target_macros = Macros(
            kcal=daily_targets.target_kcal,
            protein_g=daily_targets.protein_g,
            carbs_g=daily_targets.carbs_g,
            fat_g=daily_targets.fat_g,
            fiber_g=daily_targets.fiber_g,
        )

        plan_id = f"plan_{uuid.uuid4().hex[:12]}"
        days, concurrency = await self._generator.generate_plan_days(
            llm_client=llm_client,
            profile=profile,
            plan_id=plan_id,
            start_date=start_date,
            today_date=today_date,
            daily_targets=daily_targets,
            slots=slots,
            slot_targets=slot_targets,
            day_target_macros=day_target_macros,
            ctx=ctx,
            vault_hint=vault_hint,
            options=options,
            workout_context=workout_context,
        )

        plan = MealPlan(
            plan_id=plan_id,
            person_id=profile.person_id,
            start_date=start_date,
            end_date=start_date + timedelta(days=options.num_days - 1),
            status="active",
            created_at=datetime.now(UTC),
            days=days,
        )
        await self._plan_repo.save_plan(plan)
        log_event(
            _LOGGER,
            logging.INFO,
            "meal_plan_generated",
            person_id=profile.person_id,
            days=len(days),
            meal_prep=options.meal_prep_mode,
            concurrency=concurrency,
        )
        return plan

    async def swap_plan_meal(
        self,
        profile: PersonProfile,
        plan_item_id: str,
        *,
        user_instruction: str = "",
        target_override: Macros | None = None,
    ) -> MealPlanItem:
        """Replace a single planned meal slot while preserving remaining day targets."""
        llm_client = self._require_llm(profile)
        found = await self._plan_repo.get_plan_item(profile.person_id, plan_item_id)
        if found is None:
            raise ValueError(f"Planned item not found: {plan_item_id}")

        plan_day, current_item = found
        slots = profile.meal_slots or default_slots_for_language(profile.language)
        slot_cfg = next(
            (s for s in slots if s.name == current_item.meal_slot),
            slots[0],
        )

        if target_override is not None:
            slot_budget = target_override
        else:
            others_macros = sum_macros(
                [
                    it.macros
                    for it in plan_day.items
                    if it.plan_item_id != plan_item_id
                    and it.status != PlanItemStatus.SKIPPED
                ]
            )
            slot_budget = Macros(
                kcal=max(120.0, plan_day.target_macros.kcal - others_macros.kcal),
                protein_g=max(5.0, plan_day.target_macros.protein_g - others_macros.protein_g),
                carbs_g=max(0.0, plan_day.target_macros.carbs_g - others_macros.carbs_g),
                fat_g=max(2.0, plan_day.target_macros.fat_g - others_macros.fat_g),
                fiber_g=(
                    max(
                        0.0,
                        (plan_day.target_macros.fiber_g or 25.0)
                        - (others_macros.fiber_g or 0.0),
                    )
                ),
            )

        ctx = await self._pref_engine.build_context(
            profile, reference_date=plan_day.plan_date
        )
        vault_hint = await self._build_vault_catalog_hint(
            profile,
            meal_slot=current_item.meal_slot,
            user_hint=user_instruction,
        )
        resolve_cache: ResolveCache = {}
        sys_prompt, user_prompt = build_swap_meal_prompts(
            profile=profile,
            ctx=ctx,
            meal_slot=current_item.meal_slot,
            target_macros=slot_budget,
            max_cook_minutes=slot_cfg.max_cook_minutes,
            current_title=current_item.title,
            user_instruction=user_instruction,
            vault_catalog_hint=vault_hint,
        )

        new_skel, resolved_ings = await self._generator.generate_safe_single_swap(
            llm_client=llm_client,
            profile=profile,
            ctx=ctx,
            slot_name=current_item.meal_slot,
            system_prompt=sys_prompt,
            user_prompt=user_prompt,
            resolve_cache=resolve_cache,
            user_instruction=user_instruction,
        )
        scaled_ings, meal_macros, meal_warn = scale_meal_ingredients(
            resolved_ings, slot_budget
        )
        updated_item = build_plan_item(
            plan_day_id=plan_day.plan_day_id,
            plan_item_id=current_item.plan_item_id,
            meal_slot=current_item.meal_slot,
            title=new_skel.title,
            prep_minutes=new_skel.prep_minutes,
            steps=new_skel.steps,
            tips=new_skel.tips,
            ingredients=scaled_ings,
            macros=meal_macros,
            macro_fit_warning=meal_warn,
            status=PlanItemStatus.PLANNED,
        )
        await self._plan_repo.replace_plan_item(updated_item)
        return updated_item

    async def promote_plan_meal(
        self,
        profile: PersonProfile,
        plan_item_id: str,
        *,
        actual_scale: float = 1.0,
    ) -> MealLog:
        """Convert a planned meal item into a confirmed MealLog in one tap."""
        return await self._promotion.promote_plan_meal(
            profile, plan_item_id, actual_scale=actual_scale
        )

    async def log_suggestion_as_meal(
        self,
        profile: PersonProfile,
        suggestion: MealSuggestion,
        *,
        log_date: date | None = None,
        actual_scale: float = 1.0,
    ) -> MealLog:
        """Persist an accepted MealSuggestion as one single grouped confirmed MealLog."""
        return await self._promotion.log_suggestion_as_meal(
            profile,
            suggestion,
            log_date=log_date,
            actual_scale=actual_scale,
        )

    async def _build_vault_catalog_hint(
        self,
        profile: PersonProfile,
        *,
        meal_slot: str | None = None,
        user_hint: str = "",
    ) -> str:
        """Build a compact categorized list of verified Food Vault names for the Chef."""
        return await self._catalog.build_hint(
            profile, meal_slot=meal_slot, user_hint=user_hint
        )

    def _require_llm(self, profile: PersonProfile) -> LLMClient:
        client = self._get_llm(profile)
        if client is None:
            raise RuntimeError(
                "No active LLM provider configured for meal planning or recipe proposals"
            )
        return client
