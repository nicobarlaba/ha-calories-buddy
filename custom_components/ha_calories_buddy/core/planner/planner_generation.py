"""Safe LLM meal generation engine, parallel wave scheduler, and concurrent resolver."""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta
from enum import StrEnum
from typing import TypeVar

from pydantic import BaseModel

from custom_components.ha_calories_buddy.core.llm.base import LLMClient
from custom_components.ha_calories_buddy.core.llm.prompts.meal_plan import (
    DayPlanProposalSchema,
    MealSuggestionListSchema,
    PlannedIngredientSpec,
    PlannedMealSkeleton,
    SingleMealSwapSchema,
    build_day_plan_prompts,
)
from custom_components.ha_calories_buddy.core.logging import get_logger, log_event
from custom_components.ha_calories_buddy.core.models import (
    EffectiveFood,
    Macros,
    MealPlanDay,
    MealPlanItem,
    MealSlotConfig,
    PersonProfile,
    PlanGenerationOptions,
    PlanItemStatus,
    PlannedIngredient,
    PreparationState,
    RecipeDetail,
)
from custom_components.ha_calories_buddy.core.nutrition.resolver import FoodResolver
from custom_components.ha_calories_buddy.core.nutrition.yield_factors import (
    convert_to_reference_grams,
)
from custom_components.ha_calories_buddy.core.physiology.targets import TargetResult
from custom_components.ha_calories_buddy.core.planner.macro_scaler import (
    ScalableIngredientInput,
    allocate_slot_targets,
    classify_ingredient_role,
    scale_day_meals,
)
from custom_components.ha_calories_buddy.core.planner.meal_parser import (
    LLMFoodEstimatorAdapter,
)
from custom_components.ha_calories_buddy.core.planner.planner_quality import (
    MealQualityValidator,
)
from custom_components.ha_calories_buddy.core.planner.preferences import (
    PreferenceContext,
    PreferenceEngine,
)
from custom_components.ha_calories_buddy.core.planner.slot_resolver import (
    extract_logged_slot_keys,
    resolve_meal_slot,
)
from custom_components.ha_calories_buddy.core.storage.meal_repo import (
    MealRepository,
    compute_daily_totals_from_meals,
)
from custom_components.ha_calories_buddy.core.storage.seeder import normalize_text

_LOGGER = get_logger(__name__)
MAX_SAFETY_RETRIES = 2
DEFAULT_CLOUD_CONCURRENT_DAYS = 3
_INGREDIENT_RESOLVE_CONCURRENCY = 4

_LOCAL_LLM_PROVIDERS = frozenset({"ollama", "openai_compatible"})
_CLOUD_LLM_PROVIDERS = frozenset({"openai", "anthropic", "gemini", "ha_ai_task"})
_DRY_STAPLE_CATEGORIES = frozenset({"rice", "pasta", "grains", "oats"})

_PARALLEL_VARIETY_CUES: tuple[str, ...] = (
    "Day theme A (within allowed foods/regime): favor Mediterranean roasted or grilled proteins paired with rice or potatoes and leafy greens.",
    "Day theme B (within allowed foods/regime): favor pan-seared or braised distinct proteins paired with pasta, quinoa, or whole-grain bread and roasted vegetables.",
    "Day theme C (within allowed foods/regime): favor balanced bowls or oven-baked dishes rotating legumes, eggs/dairy, or fish/plant proteins with farro, oats, or root vegetables.",
    "Day theme D (within allowed foods/regime): favor quick skillet or stir-fry dishes with crisp vegetables and a different grain or starch base than other days.",
    "Day theme E (within allowed foods/regime): favor herb-and-citrus baked mains with fresh contrasting sides and whole-grain carbohydrates.",
    "Day theme F (within allowed foods/regime): favor rustic one-pan or warm-salad combinations rotating secondary proteins and seasonal produce.",
)

TModel = TypeVar("TModel", bound=BaseModel)
ResolveCacheKey = tuple[str, str, PreparationState]
ResolveCache = dict[ResolveCacheKey, EffectiveFood | None]
InFlightMap = dict[ResolveCacheKey, asyncio.Task[EffectiveFood | None]]
ResolvedSkeleton = tuple[PlannedMealSkeleton, list[ScalableIngredientInput]]
ReusableDaySkeleton = tuple[str, str, int, list[str], str, list[ScalableIngredientInput]]


class HardConstraintViolationError(Exception):
    """Raised when an LLM fails to produce allergen/regime-compliant meals after retries."""

    def __init__(self, violations: list[str]) -> None:
        self.violations = violations
        super().__init__(
            "Generated meal violated dietary hard constraints: "
            + "; ".join(violations[:5])
        )


class DayScheduleKind(StrEnum):
    """Classification of each day in a multi-day meal plan schedule."""

    FULLY_COVERED_TODAY = "fully_covered_today"
    REUSE_PREV_DAY = "reuse_prev_day"
    GENERATE_NEW = "generate_new"


@dataclass(frozen=True, slots=True)
class ScheduledDay:
    """Pre-computed generation metadata for one day in a multi-day plan."""

    offset: int
    plan_day_id: str
    plan_date: date
    kind: DayScheduleKind
    day_slots: list[MealSlotConfig]
    day_slot_targets: dict[str, Macros]
    day_scale_target: Macros
    is_partial_today: bool = False
    reuse_from_offset: int | None = None


def resolve_day_concurrency(
    llm_client: LLMClient,
    max_concurrent_days: int | None = None,
) -> int:
    """Determine safe parallel day-generation concurrency for the active LLM provider."""
    if max_concurrent_days is not None:
        return max(1, int(max_concurrent_days))
    provider = (llm_client.config.provider or "").strip().lower()
    if provider in _LOCAL_LLM_PROVIDERS:
        return 1
    if provider in _CLOUD_LLM_PROVIDERS:
        return DEFAULT_CLOUD_CONCURRENT_DAYS
    return 1


def build_plan_item(
    *,
    plan_day_id: str,
    meal_slot: str,
    title: str,
    prep_minutes: int,
    steps: list[str],
    tips: str,
    ingredients: list[PlannedIngredient],
    macros: Macros,
    macro_fit_warning: bool,
    plan_item_id: str | None = None,
    status: PlanItemStatus = PlanItemStatus.PLANNED,
) -> MealPlanItem:
    """Serialize a scaled meal skeleton into a persistable MealPlanItem."""
    recipe = RecipeDetail(
        prep_minutes=prep_minutes,
        steps=steps,
        tips=tips,
        macro_fit_warning=macro_fit_warning,
    )
    return MealPlanItem(
        plan_item_id=plan_item_id or f"pitem_{uuid.uuid4().hex[:12]}",
        plan_day_id=plan_day_id,
        meal_slot=meal_slot,
        title=title,
        recipe_json=recipe.model_dump_json(),
        ingredients_json=json.dumps(
            [ing.model_dump(mode="json") for ing in ingredients]
        ),
        macros=macros,
        prep_minutes=prep_minutes,
        macro_fit_warning=macro_fit_warning,
        status=status,
    )


class SafeMealGenerator:
    """Unified zero-trust safety/quality retry engine with cloud-safe parallel waves."""

    def __init__(
        self,
        *,
        preference_engine: PreferenceEngine,
        resolver: FoodResolver,
        meal_repo: MealRepository,
        quality_validator: MealQualityValidator,
        max_concurrent_days: int | None = None,
    ) -> None:
        self._pref_engine = preference_engine
        self._resolver = resolver
        self._meal_repo = meal_repo
        self._quality = quality_validator
        self._max_concurrent_days = max_concurrent_days

    async def generate_safe_suggestions(
        self,
        *,
        llm_client: LLMClient,
        profile: PersonProfile,
        ctx: PreferenceContext,
        chosen_slot: str,
        requested_count: int,
        user_hint: str,
        system_prompt: str,
        user_prompt: str,
        resolve_cache: ResolveCache | None = None,
    ) -> list[ResolvedSkeleton]:
        """Generate allergen-safe, quality-checked meal suggestions."""
        cache = resolve_cache if resolve_cache is not None else {}
        return await self._run_safe_quality_generation(
            llm_client=llm_client,
            profile=profile,
            ctx=ctx,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            response_model=MealSuggestionListSchema,
            extract_skeletons=lambda resp: list(resp.suggestions),
            detect_quality_issues=lambda cands: self._quality.detect_suggestion_issues(
                cands[:requested_count],
                ctx=ctx,
                requested_count=requested_count,
                user_hint=user_hint,
                meal_slot=chosen_slot,
            ),
            safety_feedback_template=(
                "REJECTED DUE TO FORBIDDEN INGREDIENTS/ALLERGENS: {violations}. "
                "Replace all forbidden items immediately."
            ),
            quality_feedback_header=(
                "QUALITY IMPROVEMENT NEEDED — Please regenerate distinct balanced options fixing:"
            ),
            default_error_code="no_safe_suggestion",
            quality_skip_event="suggest_meal_quality_retry_skipped",
            require_all_skeletons=False,
            accumulate_partial=True,
            resolve_cache=cache,
        )

    async def generate_safe_day(
        self,
        *,
        llm_client: LLMClient,
        profile: PersonProfile,
        ctx: PreferenceContext,
        slots: list[MealSlotConfig],
        system_prompt: str,
        user_prompt: str,
        resolve_cache: ResolveCache | None = None,
        notes: str = "",
        resolve_semaphore: asyncio.Semaphore | None = None,
        in_flight: InFlightMap | None = None,
    ) -> list[ResolvedSkeleton]:
        """Generate one allergen-safe, quality-checked full or partial day of meals."""
        cache = resolve_cache if resolve_cache is not None else {}

        def _extract_day_meals(resp: DayPlanProposalSchema) -> list[PlannedMealSkeleton]:
            for idx, meal in enumerate(resp.meals):
                fallback = (
                    getattr(slots[idx], "name", None) if idx < len(slots) else None
                )
                meal.meal_slot = resolve_meal_slot(
                    meal.meal_slot or fallback,
                    slots,
                    language=profile.language,
                )
            return list(resp.meals)

        return await self._run_safe_quality_generation(
            llm_client=llm_client,
            profile=profile,
            ctx=ctx,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            response_model=DayPlanProposalSchema,
            extract_skeletons=_extract_day_meals,
            detect_quality_issues=lambda cands: self._quality.detect_day_plan_issues(
                cands, slots=slots, notes=notes
            ),
            safety_feedback_template=(
                "CRITICAL SAFETY REJECTION — Forbidden allergen/blacklist/regime detected: "
                "{violations}. Regenerate the full day strictly without these items."
            ),
            quality_feedback_header=(
                "QUALITY IMPROVEMENT NEEDED — Regenerate the day plan fixing these culinary issues:"
            ),
            default_error_code="day_safety_failed",
            quality_skip_event="day_plan_quality_retry_skipped",
            require_all_skeletons=True,
            accumulate_partial=False,
            resolve_cache=cache,
            resolve_semaphore=resolve_semaphore,
            in_flight=in_flight,
        )

    async def generate_safe_single_swap(
        self,
        *,
        llm_client: LLMClient,
        profile: PersonProfile,
        ctx: PreferenceContext,
        slot_name: str,
        system_prompt: str,
        user_prompt: str,
        resolve_cache: ResolveCache | None = None,
        user_instruction: str = "",
    ) -> ResolvedSkeleton:
        """Generate one allergen-safe, quality-checked single-slot replacement meal."""
        cache = resolve_cache if resolve_cache is not None else {}

        def _extract_swap(resp: SingleMealSwapSchema) -> list[PlannedMealSkeleton]:
            resp.meal.meal_slot = slot_name
            return [resp.meal]

        results = await self._run_safe_quality_generation(
            llm_client=llm_client,
            profile=profile,
            ctx=ctx,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            response_model=SingleMealSwapSchema,
            extract_skeletons=_extract_swap,
            detect_quality_issues=lambda cands: self._quality.detect_swap_issues(
                cands[0],
                meal_slot=slot_name,
                user_instruction=user_instruction,
            ),
            safety_feedback_template=(
                "SAFETY REJECTION — Forbidden item detected: {violations}. "
                "Replace cleanly without forbidden ingredients."
            ),
            quality_feedback_header="QUALITY IMPROVEMENT NEEDED — Fix these issues:",
            default_error_code="swap_safety_failed",
            quality_skip_event="swap_quality_retry_skipped",
            require_all_skeletons=True,
            accumulate_partial=False,
            resolve_cache=cache,
        )
        return results[0]

    async def generate_plan_days(
        self,
        *,
        llm_client: LLMClient,
        profile: PersonProfile,
        plan_id: str,
        start_date: date,
        today_date: date,
        daily_targets: TargetResult,
        slots: list[MealSlotConfig],
        slot_targets: dict[str, Macros],
        day_target_macros: Macros,
        ctx: PreferenceContext,
        vault_hint: str,
        options: PlanGenerationOptions,
        workout_context: str = "",
    ) -> tuple[list[MealPlanDay], int]:
        """Schedule and generate multi-day plans using cloud-safe parallel waves."""
        schedule = await self._build_day_schedule(
            profile=profile,
            start_date=start_date,
            today_date=today_date,
            daily_targets=daily_targets,
            slots=slots,
            slot_targets=slot_targets,
            day_target_macros=day_target_macros,
            options=options,
        )

        concurrency = resolve_day_concurrency(llm_client, self._max_concurrent_days)
        resolve_cache: ResolveCache = {}
        in_flight: InFlightMap = {}
        resolve_semaphore = asyncio.Semaphore(_INGREDIENT_RESOLVE_CONCURRENCY)

        generate_entries = [
            entry for entry in schedule if entry.kind == DayScheduleKind.GENERATE_NEW
        ]
        generated_titles: list[str] = []
        generated_days_by_offset: dict[int, MealPlanDay] = {}
        reusable_skeletons_by_offset: dict[int, list[ReusableDaySkeleton]] = {}
        today_date_str = today_date.isoformat()

        for wave_start in range(0, len(generate_entries), concurrency):
            wave = generate_entries[wave_start : wave_start + concurrency]
            wave_prev_titles = list(generated_titles)
            is_parallel_wave = len(wave) > 1

            async def _run_scheduled_day(
                entry: ScheduledDay,
                wave_pos: int,
                *,
                prev_titles: list[str] = wave_prev_titles,
                parallel_wave: bool = is_parallel_wave,
                base_idx: int = wave_start,
            ) -> tuple[ScheduledDay, list[ResolvedSkeleton]]:
                variety_cue = (
                    _PARALLEL_VARIETY_CUES[
                        (base_idx + wave_pos) % len(_PARALLEL_VARIETY_CUES)
                    ]
                    if parallel_wave
                    else ""
                )
                sys_prompt, user_prompt = build_day_plan_prompts(
                    profile=profile,
                    ctx=ctx,
                    plan_date_str=entry.plan_date.isoformat(),
                    slots=entry.day_slots,
                    slot_targets=entry.day_slot_targets,
                    options=options,
                    previous_titles=prev_titles,
                    vault_catalog_hint=vault_hint,
                    workout_context=workout_context,
                    today_date_str=today_date_str,
                    variety_cue=variety_cue,
                )
                day_resolved = await self.generate_safe_day(
                    llm_client=llm_client,
                    profile=profile,
                    ctx=ctx,
                    slots=entry.day_slots,
                    system_prompt=sys_prompt,
                    user_prompt=user_prompt,
                    resolve_cache=resolve_cache,
                    notes=options.notes,
                    resolve_semaphore=resolve_semaphore,
                    in_flight=in_flight,
                )
                return entry, day_resolved

            wave_results = await asyncio.gather(
                *(_run_scheduled_day(entry, pos) for pos, entry in enumerate(wave))
            )

            for entry, day_resolved in wave_results:
                slot_inputs = [
                    (
                        skel.meal_slot,
                        ings,
                        entry.day_slot_targets.get(
                            skel.meal_slot, entry.day_scale_target
                        ),
                    )
                    for skel, ings in day_resolved
                ]
                scaled_meals, _, _ = scale_day_meals(
                    slot_inputs, entry.day_scale_target
                )
                day_items: list[MealPlanItem] = []
                reusable_list: list[ReusableDaySkeleton] | None = (
                    [] if not entry.is_partial_today else None
                )
                for idx, (skel, ings) in enumerate(day_resolved):
                    _, scaled_ings, meal_macros, meal_warn = scaled_meals[idx]
                    generated_titles.append(skel.title)
                    day_items.append(
                        build_plan_item(
                            plan_day_id=entry.plan_day_id,
                            meal_slot=skel.meal_slot,
                            title=skel.title,
                            prep_minutes=skel.prep_minutes,
                            steps=skel.steps,
                            tips=skel.tips,
                            ingredients=scaled_ings,
                            macros=meal_macros,
                            macro_fit_warning=meal_warn,
                        )
                    )
                    if reusable_list is not None:
                        reusable_list.append(
                            (
                                skel.meal_slot,
                                skel.title,
                                skel.prep_minutes,
                                skel.steps,
                                skel.tips,
                                ings,
                            )
                        )

                generated_days_by_offset[entry.offset] = MealPlanDay(
                    plan_day_id=entry.plan_day_id,
                    plan_id=plan_id,
                    plan_date=entry.plan_date,
                    target_macros=day_target_macros,
                    items=day_items,
                )
                if reusable_list is not None:
                    reusable_skeletons_by_offset[entry.offset] = reusable_list

        # Materialize all days in strict chronological order, including meal-prep reuse days
        days: list[MealPlanDay] = []
        for entry in schedule:
            if entry.kind == DayScheduleKind.FULLY_COVERED_TODAY:
                days.append(
                    MealPlanDay(
                        plan_day_id=entry.plan_day_id,
                        plan_id=plan_id,
                        plan_date=entry.plan_date,
                        target_macros=day_target_macros,
                        items=[],
                    )
                )
            elif entry.kind == DayScheduleKind.REUSE_PREV_DAY:
                if entry.reuse_from_offset is None:
                    raise RuntimeError("Meal-prep reuse day missing source day offset")
                source_skeletons = reusable_skeletons_by_offset[entry.reuse_from_offset]
                slot_inputs = [
                    (
                        slot_name,
                        ings,
                        entry.day_slot_targets.get(slot_name, entry.day_scale_target),
                    )
                    for slot_name, _, _, _, _, ings in source_skeletons
                ]
                scaled_meals, _, _ = scale_day_meals(
                    slot_inputs, entry.day_scale_target
                )
                reused_items: list[MealPlanItem] = []
                for idx, (slot_name, title, prep_min, steps, tips, _) in enumerate(
                    source_skeletons
                ):
                    _, scaled_ings, meal_macros, meal_warn = scaled_meals[idx]
                    reused_items.append(
                        build_plan_item(
                            plan_day_id=entry.plan_day_id,
                            meal_slot=slot_name,
                            title=title,
                            prep_minutes=prep_min,
                            steps=steps,
                            tips=tips,
                            ingredients=scaled_ings,
                            macros=meal_macros,
                            macro_fit_warning=meal_warn,
                        )
                    )
                days.append(
                    MealPlanDay(
                        plan_day_id=entry.plan_day_id,
                        plan_id=plan_id,
                        plan_date=entry.plan_date,
                        target_macros=day_target_macros,
                        items=reused_items,
                    )
                )
            else:
                days.append(generated_days_by_offset[entry.offset])

        return days, concurrency

    async def validate_and_resolve_skeletons(
        self,
        *,
        profile: PersonProfile,
        skeletons: list[PlannedMealSkeleton],
        ctx: PreferenceContext,
        llm_client: LLMClient | None = None,
        resolve_cache: ResolveCache | None = None,
        resolve_semaphore: asyncio.Semaphore | None = None,
        in_flight: InFlightMap | None = None,
    ) -> tuple[list[ResolvedSkeleton], list[str]]:
        """Run pre-resolution safety checks, deduplicated parallel resolution, and post checks."""
        all_violations: list[str] = []
        pre_passed: list[PlannedMealSkeleton] = []
        estimator = (
            LLMFoodEstimatorAdapter(llm_client) if llm_client is not None else None
        )
        cache = resolve_cache if resolve_cache is not None else {}

        for skel in skeletons:
            raw_names = [i.name for i in skel.ingredients]
            raw_violations = self._pref_engine.check_hard_constraints(
                title=skel.title,
                ingredient_names=raw_names,
                resolved_foods=None,
                context=ctx,
            )
            if raw_violations:
                all_violations.extend(raw_violations)
                continue
            pre_passed.append(skel)

        # Deduplicate unique uncached ingredient keys across all surviving skeletons
        uncached: dict[ResolveCacheKey, PlannedIngredientSpec] = {}
        for skel in pre_passed:
            for spec in skel.ingredients:
                cache_key: ResolveCacheKey = (
                    normalize_text(spec.name),
                    normalize_text(spec.brand or ""),
                    spec.preparation_state,
                )
                if cache_key not in cache and cache_key not in uncached:
                    uncached[cache_key] = spec

        if uncached:
            await self._resolve_uncached_batch(
                profile=profile,
                uncached=uncached,
                estimator=estimator,
                cache=cache,
                semaphore=(
                    resolve_semaphore
                    if resolve_semaphore is not None
                    else asyncio.Semaphore(_INGREDIENT_RESOLVE_CONCURRENCY)
                ),
                in_flight=in_flight,
            )

        accepted: list[ResolvedSkeleton] = []
        for skel in pre_passed:
            resolved_foods: list[EffectiveFood | None] = []
            scalable: list[ScalableIngredientInput] = []
            for spec in skel.ingredients:
                cache_key = (
                    normalize_text(spec.name),
                    normalize_text(spec.brand or ""),
                    spec.preparation_state,
                )
                food = cache.get(cache_key)
                resolved_foods.append(food)
                role = classify_ingredient_role(food, spec.role)
                eff_state = spec.preparation_state
                proposed_grams = spec.grams
                if eff_state == PreparationState.UNSPECIFIED and food is not None:
                    eff_state = food.preparation_state
                elif (
                    food is not None
                    and food.preparation_state
                    in (PreparationState.RAW, PreparationState.COOKED)
                    and eff_state in (PreparationState.RAW, PreparationState.COOKED)
                    and eff_state != food.preparation_state
                ):
                    proposed_grams = round(
                        max(
                            5.0,
                            convert_to_reference_grams(
                                input_grams=spec.grams,
                                effective_state=eff_state,
                                ref_state=food.preparation_state,
                                yield_factor=food.yield_factor,
                            ),
                        ),
                        1,
                    )
                    eff_state = food.preparation_state
                disp_name = (
                    food.localized_name(profile.language)
                    if food is not None
                    else spec.name
                )
                scalable.append(
                    ScalableIngredientInput(
                        name=disp_name,
                        food=food,
                        proposed_grams=proposed_grams,
                        preparation_state=eff_state,
                        role=role,
                        brand=spec.brand,
                        course=spec.course,
                    )
                )

            # Title and raw ingredient names already passed pre-resolution; check resolved foods only
            post_violations = self._pref_engine.check_hard_constraints(
                title="",
                ingredient_names=[],
                resolved_foods=resolved_foods,
                context=ctx,
            )
            if post_violations:
                all_violations.extend(post_violations)
                continue

            accepted.append((skel, scalable))

        return accepted, list(dict.fromkeys(all_violations))

    async def _build_day_schedule(
        self,
        *,
        profile: PersonProfile,
        start_date: date,
        today_date: date,
        daily_targets: TargetResult,
        slots: list[MealSlotConfig],
        slot_targets: dict[str, Macros],
        day_target_macros: Macros,
        options: PlanGenerationOptions,
    ) -> list[ScheduledDay]:
        """Classify every day in range(options.num_days) before running parallel waves."""
        schedule: list[ScheduledDay] = []
        last_full_source: int | None = None

        for offset in range(options.num_days):
            cur_date = start_date + timedelta(days=offset)
            plan_day_id = f"day_{uuid.uuid4().hex[:12]}"
            day_slots = slots
            day_slot_targets = slot_targets
            day_scale_target = day_target_macros
            is_partial_today = False

            if cur_date == today_date:
                today_meals = await self._meal_repo.list_meals_for_date(
                    profile.person_id, cur_date
                )
                logged_slots = extract_logged_slot_keys(today_meals)
                if logged_slots:
                    uncovered_slots = [
                        s for s in slots if normalize_text(s.name) not in logged_slots
                    ]
                    if not uncovered_slots:
                        schedule.append(
                            ScheduledDay(
                                offset=offset,
                                plan_day_id=plan_day_id,
                                plan_date=cur_date,
                                kind=DayScheduleKind.FULLY_COVERED_TODAY,
                                day_slots=[],
                                day_slot_targets={},
                                day_scale_target=day_target_macros,
                            )
                        )
                        last_full_source = None
                        continue
                    if len(uncovered_slots) < len(slots):
                        is_partial_today = True
                        totals = compute_daily_totals_from_meals(today_meals, cur_date)
                        rem_targets = daily_targets.model_copy(
                            update={
                                "target_kcal": round(
                                    max(
                                        150.0,
                                        daily_targets.target_kcal - totals.consumed.kcal,
                                    ),
                                    1,
                                ),
                                "protein_g": round(
                                    max(
                                        10.0,
                                        daily_targets.protein_g
                                        - totals.consumed.protein_g,
                                    ),
                                    1,
                                ),
                                "carbs_g": round(
                                    max(
                                        0.0,
                                        daily_targets.carbs_g - totals.consumed.carbs_g,
                                    ),
                                    1,
                                ),
                                "fat_g": round(
                                    max(
                                        5.0,
                                        daily_targets.fat_g - totals.consumed.fat_g,
                                    ),
                                    1,
                                ),
                                "fiber_g": round(
                                    max(
                                        0.0,
                                        daily_targets.fiber_g
                                        - (totals.consumed.fiber_g or 0.0),
                                    ),
                                    1,
                                ),
                            }
                        )
                        day_slots = uncovered_slots
                        day_slot_targets = allocate_slot_targets(
                            rem_targets, uncovered_slots
                        )
                        day_scale_target = Macros(
                            kcal=rem_targets.target_kcal,
                            protein_g=rem_targets.protein_g,
                            carbs_g=rem_targets.carbs_g,
                            fat_g=rem_targets.fat_g,
                            fiber_g=rem_targets.fiber_g,
                        )

            if (
                options.meal_prep_mode
                and last_full_source is not None
                and offset % 2 == 1
                and not is_partial_today
            ):
                schedule.append(
                    ScheduledDay(
                        offset=offset,
                        plan_day_id=plan_day_id,
                        plan_date=cur_date,
                        kind=DayScheduleKind.REUSE_PREV_DAY,
                        day_slots=day_slots,
                        day_slot_targets=day_slot_targets,
                        day_scale_target=day_scale_target,
                        reuse_from_offset=last_full_source,
                    )
                )
                continue

            schedule.append(
                ScheduledDay(
                    offset=offset,
                    plan_day_id=plan_day_id,
                    plan_date=cur_date,
                    kind=DayScheduleKind.GENERATE_NEW,
                    day_slots=day_slots,
                    day_slot_targets=day_slot_targets,
                    day_scale_target=day_scale_target,
                    is_partial_today=is_partial_today,
                )
            )
            last_full_source = offset if not is_partial_today else None

        return schedule

    async def _run_safe_quality_generation(
        self,
        *,
        llm_client: LLMClient,
        profile: PersonProfile,
        ctx: PreferenceContext,
        system_prompt: str,
        user_prompt: str,
        response_model: type[TModel],
        extract_skeletons: Callable[[TModel], list[PlannedMealSkeleton]],
        detect_quality_issues: Callable[[list[ResolvedSkeleton]], list[str]],
        safety_feedback_template: str,
        quality_feedback_header: str,
        default_error_code: str,
        quality_skip_event: str,
        require_all_skeletons: bool,
        accumulate_partial: bool,
        resolve_cache: ResolveCache,
        resolve_semaphore: asyncio.Semaphore | None = None,
        in_flight: InFlightMap | None = None,
    ) -> list[ResolvedSkeleton]:
        """Shared safety-retry and single non-blocking quality-improvement retry loop."""
        current_prompt = user_prompt
        last_violations: list[str] = []
        safe_results: list[ResolvedSkeleton] = []
        accepted_clean = False

        for _attempt in range(MAX_SAFETY_RETRIES + 1):
            resp = await llm_client.generate_structured(
                system_prompt=system_prompt,
                user_prompt=current_prompt,
                response_model=response_model,
            )
            skeletons = extract_skeletons(resp)
            passed, violations = await self.validate_and_resolve_skeletons(
                profile=profile,
                skeletons=skeletons,
                ctx=ctx,
                llm_client=llm_client,
                resolve_cache=resolve_cache,
                resolve_semaphore=resolve_semaphore,
                in_flight=in_flight,
            )
            if accumulate_partial:
                safe_results.extend(passed)
                if safe_results and not violations:
                    accepted_clean = True
                    break
            else:
                all_ok = (
                    not violations
                    and bool(passed)
                    and (not require_all_skeletons or len(passed) == len(skeletons))
                )
                if all_ok:
                    safe_results = passed
                    accepted_clean = True
                    break

            if violations:
                last_violations = violations
                current_prompt = (
                    f"{user_prompt}\n\n"
                    + safety_feedback_template.format(violations=", ".join(violations))
                )

        if not accepted_clean and not safe_results:
            raise HardConstraintViolationError(last_violations or [default_error_code])

        quality_issues = detect_quality_issues(safe_results)
        if quality_issues:
            try:
                retry_prompt = (
                    f"{user_prompt}\n\n"
                    f"{quality_feedback_header}\n"
                    + "\n".join(f"- {issue}" for issue in quality_issues)
                )
                retry_resp = await llm_client.generate_structured(
                    system_prompt=system_prompt,
                    user_prompt=retry_prompt,
                    response_model=response_model,
                )
                retry_skeletons = extract_skeletons(retry_resp)
                retry_passed, retry_violations = await self.validate_and_resolve_skeletons(
                    profile=profile,
                    skeletons=retry_skeletons,
                    ctx=ctx,
                    llm_client=llm_client,
                    resolve_cache=resolve_cache,
                    resolve_semaphore=resolve_semaphore,
                    in_flight=in_flight,
                )
                retry_ok = (
                    bool(retry_passed)
                    and not retry_violations
                    and (
                        not require_all_skeletons
                        or len(retry_passed) == len(retry_skeletons)
                    )
                )
                if retry_ok:
                    retry_issues = detect_quality_issues(retry_passed)
                    if len(retry_issues) <= len(quality_issues):
                        return retry_passed
            except Exception as exc:  # noqa: BLE001
                log_event(
                    _LOGGER,
                    logging.INFO,
                    quality_skip_event,
                    error_type=type(exc).__name__,
                )

        return safe_results

    async def _resolve_uncached_batch(
        self,
        *,
        profile: PersonProfile,
        uncached: dict[ResolveCacheKey, PlannedIngredientSpec],
        estimator: LLMFoodEstimatorAdapter | None,
        cache: ResolveCache,
        semaphore: asyncio.Semaphore,
        in_flight: InFlightMap | None,
    ) -> None:
        """Resolve all unique uncached ingredient keys concurrently under a bounded semaphore."""
        keys = list(uncached.keys())

        async def _resolve_one(
            key: ResolveCacheKey, spec: PlannedIngredientSpec
        ) -> EffectiveFood | None:
            async with semaphore:
                food = await self._resolver.resolve_food_candidate(
                    person_id=profile.person_id,
                    name=spec.name,
                    brand=spec.brand,
                    state=spec.preparation_state,
                    language=profile.language,
                    llm_estimator=estimator,
                )
                # For dry pantry staples (rice, pasta, grains, oats), prefer raw/dry
                # reference entries in meal plans so quantities match dry kitchen/shopping weights.
                if (
                    food is not None
                    and spec.preparation_state == PreparationState.COOKED
                    and food.preparation_state == PreparationState.COOKED
                    and food.category.lower() in _DRY_STAPLE_CATEGORIES
                ):
                    raw_key: ResolveCacheKey = (key[0], key[1], PreparationState.RAW)
                    cached_raw = cache.get(raw_key)
                    if (
                        cached_raw is not None
                        and cached_raw.preparation_state == PreparationState.RAW
                    ):
                        food = cached_raw
                    else:
                        raw_counterpart = await self._resolver.resolve_food_candidate(
                            person_id=profile.person_id,
                            name=spec.name,
                            brand=spec.brand,
                            state=PreparationState.RAW,
                            language=profile.language,
                            llm_estimator=None,
                        )
                        if (
                            raw_counterpart is not None
                            and raw_counterpart.preparation_state
                            == PreparationState.RAW
                        ):
                            cache.setdefault(raw_key, raw_counterpart)
                            food = raw_counterpart
                return food

        if in_flight is not None:
            tasks: list[asyncio.Task[EffectiveFood | None]] = []
            for key in keys:
                task = in_flight.get(key)
                if task is None:
                    task = asyncio.create_task(_resolve_one(key, uncached[key]))
                    in_flight[key] = task

                    def _cleanup(
                        _done: asyncio.Task[EffectiveFood | None],
                        k: ResolveCacheKey = key,
                    ) -> None:
                        in_flight.pop(k, None)

                    task.add_done_callback(_cleanup)
                tasks.append(task)
            resolved_batch = await asyncio.gather(*tasks)
        else:
            resolved_batch = await asyncio.gather(
                *(_resolve_one(key, uncached[key]) for key in keys)
            )

        for key, food in zip(keys, resolved_batch, strict=True):
            cache[key] = food
