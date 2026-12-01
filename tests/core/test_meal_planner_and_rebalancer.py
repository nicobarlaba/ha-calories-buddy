"""Pure-Python tests for MealPlannerService, PlanRepository, Zero-Trust safety, and Rebalancer."""

from __future__ import annotations

import asyncio
import json
from datetime import date, time, timedelta
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from pydantic import BaseModel

from custom_components.ha_calories_buddy.core.llm.anthropic_client import (
    AnthropicClient,
)
from custom_components.ha_calories_buddy.core.llm.base import LLMClient
from custom_components.ha_calories_buddy.core.llm.gemini_client import (
    GeminiClient,
    _cached_gemini_schema,
    sanitize_gemini_schema,
)
from custom_components.ha_calories_buddy.core.llm.prompts.food_estimate import (
    EstimatedFoodSchema,
)
from custom_components.ha_calories_buddy.core.llm.prompts.meal_plan import (
    DayPlanProposalSchema,
    MealSuggestionListSchema,
    PlannedIngredientSpec,
    PlannedMealSkeleton,
    SingleMealSwapSchema,
    build_day_plan_prompts,
)
from custom_components.ha_calories_buddy.core.models import (
    ActivityLevel,
    GoalType,
    IngredientRole,
    LLMConfig,
    Macros,
    MealLog,
    MealLogItem,
    MealPlan,
    MealPlanDay,
    MealPlanItem,
    MealSlotConfig,
    MealStatus,
    MealSuggestion,
    PersonProfile,
    PlanGenerationOptions,
    PlanItemStatus,
    PlannedIngredient,
    PreparationState,
    Sex,
    TargetMode,
    TDEEEngineType,
)
from custom_components.ha_calories_buddy.core.nutrition.resolver import FoodResolver
from custom_components.ha_calories_buddy.core.physiology.targets import TargetResult
from custom_components.ha_calories_buddy.core.planner.meal_planner import (
    HardConstraintViolationError,
    MealPlannerService,
    _find_sweet_slot_savory_item,
    _primary_anchor_pair,
)
from custom_components.ha_calories_buddy.core.planner.planner_generation import (
    resolve_day_concurrency,
)
from custom_components.ha_calories_buddy.core.planner.preferences import (
    PreferenceContext,
    PreferenceEngine,
)
from custom_components.ha_calories_buddy.core.planner.rebalancer import (
    MealRebalancerService,
)
from custom_components.ha_calories_buddy.core.planner.slot_resolver import (
    default_slots_for_language,
)
from custom_components.ha_calories_buddy.core.storage.database import Database
from custom_components.ha_calories_buddy.core.storage.food_repo import FoodRepository
from custom_components.ha_calories_buddy.core.storage.meal_repo import MealRepository
from custom_components.ha_calories_buddy.core.storage.plan_repo import (
    MealPlanRepository,
)
from custom_components.ha_calories_buddy.core.storage.preference_repo import (
    PreferenceRepository,
)
from custom_components.ha_calories_buddy.core.storage.profile_repo import (
    ProfileRepository,
)
from custom_components.ha_calories_buddy.core.storage.seeder import (
    seed_database_if_empty,
)
from tests.core.http_mock import FakeClientSession


class ScriptedLLMClient(LLMClient):
    """Queue-backed pure Python LLMClient mock avoiding HTTP."""

    def __init__(self, responses: list[str]) -> None:
        super().__init__(
            LLMConfig(provider="ollama", model="test", max_retries=1),
            aiohttp.ClientSession(),  # unused; closed cleanly in close()
        )
        self._responses = list(responses)
        self.prompts_seen: list[str] = []
        self.system_prompts_seen: list[str] = []

    async def _raw_structured_completion(
        self,
        system_prompt: str,
        user_prompt: str,
        response_model: type[BaseModel],
    ) -> str:
        self.system_prompts_seen.append(system_prompt)
        self.prompts_seen.append(user_prompt)
        if not self._responses:
            raise AssertionError("ScriptedLLMClient ran out of scripted responses")
        return self._responses.pop(0)

    async def health_check(self) -> bool:
        """Return True for mocked LLM client."""
        return True


@pytest.fixture
async def ctx(tmp_path: Path) -> dict[str, Any]:
    """Initialize DB, repos, and services for planner & rebalancer tests."""
    db = Database(tmp_path / "planner.db")
    await db.initialize()
    await seed_database_if_empty(db)

    profile_repo = ProfileRepository(db)
    food_repo = FoodRepository(db)
    meal_repo = MealRepository(db)
    pref_repo = PreferenceRepository(db)
    plan_repo = MealPlanRepository(db)
    resolver = FoodResolver(food_repo)
    pref_engine = PreferenceEngine(pref_repo, meal_repo)

    profile = PersonProfile(
        person_id="p_nico",
        config_entry_id="ce_nico",
        display_name="Nicola",
        language="it",
        sex=Sex.MALE,
        birth_year=1990,
        height_cm=178.0,
        initial_weight_kg=74.0,
        target_mode=TargetMode.PHYSIOLOGY,
        goal_type=GoalType.MAINTAIN,
        tdee_engine=TDEEEngineType.STATIC,
        activity_level=ActivityLevel.MODERATE,
        dietary_regime="omnivore",
        allergies=["arachidi"],
        meal_slots=default_slots_for_language("it"),
    )
    await profile_repo.upsert_person(profile)

    yield {
        "db": db,
        "profile_repo": profile_repo,
        "food_repo": food_repo,
        "meal_repo": meal_repo,
        "pref_repo": pref_repo,
        "plan_repo": plan_repo,
        "resolver": resolver,
        "pref_engine": pref_engine,
        "profile": profile,
    }
    await db.close()


def _safe_day_skeletons() -> DayPlanProposalSchema:
    return DayPlanProposalSchema(
        meals=[
            PlannedMealSkeleton(
                meal_slot="Colazione",
                title="Porridge proteico e mandorle",
                prep_minutes=10,
                steps=["Cuoci i fiocchi d'avena", "Unisci yogurt greco e mandorle"],
                ingredients=[
                    PlannedIngredientSpec(name="Fiocchi d'avena", grams=60, preparation_state=PreparationState.RAW, role=IngredientRole.CARB_ANCHOR),
                    PlannedIngredientSpec(name="Yogurt greco 0%", grams=170, preparation_state=PreparationState.READY_TO_EAT, role=IngredientRole.PROTEIN_ANCHOR),
                    PlannedIngredientSpec(name="Mandorle", grams=15, preparation_state=PreparationState.READY_TO_EAT, role=IngredientRole.FAT_ANCHOR),
                ],
            ),
            PlannedMealSkeleton(
                meal_slot="Pranzo",
                title="Pollo con riso basmati e zucchine",
                prep_minutes=20,
                steps=["Cuoci il riso basmati", "Griglia il pollo con olio"],
                ingredients=[
                    PlannedIngredientSpec(name="Riso basmati", grams=80, preparation_state=PreparationState.RAW, role=IngredientRole.CARB_ANCHOR),
                    PlannedIngredientSpec(name="Petto di pollo", grams=150, preparation_state=PreparationState.RAW, role=IngredientRole.PROTEIN_ANCHOR),
                    PlannedIngredientSpec(name="Olio extravergine di oliva", grams=12, preparation_state=PreparationState.READY_TO_EAT, role=IngredientRole.FAT_ANCHOR),
                    PlannedIngredientSpec(name="Zucchine", grams=150, preparation_state=PreparationState.RAW, role=IngredientRole.PRODUCE_FIXED),
                ],
            ),
            PlannedMealSkeleton(
                meal_slot="Spuntino",
                title="Pane integrale e yogurt greco",
                prep_minutes=5,
                steps=["Servi yogurt greco con pane"],
                ingredients=[
                    PlannedIngredientSpec(name="Pane integrale", grams=40, preparation_state=PreparationState.READY_TO_EAT, role=IngredientRole.CARB_ANCHOR),
                    PlannedIngredientSpec(name="Yogurt greco 0%", grams=150, preparation_state=PreparationState.READY_TO_EAT, role=IngredientRole.PROTEIN_ANCHOR),
                ],
            ),
            PlannedMealSkeleton(
                meal_slot="Cena",
                title="Salmone al forno con patate e spinaci",
                prep_minutes=25,
                steps=["Cuoci salmone e patate in forno"],
                ingredients=[
                    PlannedIngredientSpec(name="Salmone fresco", grams=160, preparation_state=PreparationState.RAW, role=IngredientRole.PROTEIN_ANCHOR),
                    PlannedIngredientSpec(name="Patate", grams=220, preparation_state=PreparationState.RAW, role=IngredientRole.CARB_ANCHOR),
                    PlannedIngredientSpec(name="Olio extravergine di oliva", grams=8, preparation_state=PreparationState.READY_TO_EAT, role=IngredientRole.FAT_ANCHOR),
                ],
            ),
        ]
    )


async def test_suggest_generate_meal_prep_swap_and_promote(ctx: dict[str, Any]) -> None:
    """Verify Chef suggestions, 3-day meal_prep_mode reuse, single swap, and 1-tap promote."""
    profile: PersonProfile = ctx["profile"]

    suggest_payload = MealSuggestionListSchema(
        suggestions=[
            PlannedMealSkeleton(
                meal_slot="Cena",
                title="Salmone e riso basmati",
                prep_minutes=20,
                steps=["Cuoci il riso", "Rosola il salmone"],
                ingredients=[
                    PlannedIngredientSpec(name="Salmone fresco", grams=150, preparation_state=PreparationState.RAW, role=IngredientRole.PROTEIN_ANCHOR),
                    PlannedIngredientSpec(name="Riso basmati", grams=80, preparation_state=PreparationState.RAW, role=IngredientRole.CARB_ANCHOR),
                    PlannedIngredientSpec(name="Olio extravergine di oliva", grams=10, preparation_state=PreparationState.READY_TO_EAT, role=IngredientRole.FAT_ANCHOR),
                ],
            ),
            PlannedMealSkeleton(
                meal_slot="Cena",
                title="Pollo e lenticchie cotte",
                prep_minutes=25,
                ingredients=[
                    PlannedIngredientSpec(name="Petto di pollo", grams=140, preparation_state=PreparationState.RAW, role=IngredientRole.PROTEIN_ANCHOR),
                    PlannedIngredientSpec(name="Lenticchie cotte", grams=180, preparation_state=PreparationState.COOKED, role=IngredientRole.CARB_ANCHOR),
                ],
            ),
        ]
    ).model_dump_json()

    day1_payload = _safe_day_skeletons().model_dump_json()
    day3_payload = _safe_day_skeletons().model_dump_json()
    swap_payload = SingleMealSwapSchema(
        meal=PlannedMealSkeleton(
            meal_slot="Cena",
            title="Merluzzo con patate e olio",
            prep_minutes=20,
            ingredients=[
                PlannedIngredientSpec(name="Merluzzo", grams=200, preparation_state=PreparationState.RAW, role=IngredientRole.PROTEIN_ANCHOR),
                PlannedIngredientSpec(name="Patate", grams=250, preparation_state=PreparationState.RAW, role=IngredientRole.CARB_ANCHOR),
                PlannedIngredientSpec(name="Olio extravergine di oliva", grams=14, preparation_state=PreparationState.READY_TO_EAT, role=IngredientRole.FAT_ANCHOR),
            ],
        )
    ).model_dump_json()

    # Notice num_days=3 with meal_prep_mode=True consumes ONLY 2 day LLM calls (day 1 & day 3; day 2 reuses day 1)
    client = ScriptedLLMClient([suggest_payload, day1_payload, day3_payload, swap_payload])
    try:
        planner = MealPlannerService(
            plan_repo=ctx["plan_repo"],
            meal_repo=ctx["meal_repo"],
            preference_engine=ctx["pref_engine"],
            resolver=ctx["resolver"],
            llm_client_getter=lambda _p: client,
        )

        # 1. On-demand meal suggestion
        suggestions = await planner.suggest_meal(
            profile,
            meal_slot="Cena",
            target_macros=Macros(kcal=700, protein_g=45, carbs_g=70, fat_g=24, fiber_g=10),
            user_hint="veloce",
            count=2,
        )
        assert len(suggestions) == 2
        assert all(s.meal_slot == "Cena" for s in suggestions)
        assert suggestions[0].macros.kcal > 0

        # 2. 3-day plan with meal_prep_mode=True
        today = date.today()
        daily_targets = TargetResult(
            target_kcal=2300.0,
            protein_g=155.0,
            carbs_g=250.0,
            fat_g=70.0,
            fiber_g=32.0,
            mode=TargetMode.PHYSIOLOGY,
        )
        plan = await planner.generate_meal_plan(
            profile,
            start_date=today,
            daily_targets=daily_targets,
            options=PlanGenerationOptions(num_days=3, meal_prep_mode=True),
        )
        assert len(plan.days) == 3
        assert len(client._responses) == 1  # only swap_payload remains!
        assert plan.days[1].items[1].title == plan.days[0].items[1].title  # batch reused!

        persisted = await ctx["plan_repo"].get_active_plan(profile.person_id, reference_date=today)
        assert persisted is not None
        assert persisted.plan_id == plan.plan_id

        # 3. Swap Dinner on day 0
        dinner_item = next(it for it in persisted.days[0].items if it.meal_slot == "Cena")
        swapped = await planner.swap_plan_meal(
            profile, dinner_item.plan_item_id, user_instruction="pesce bianco"
        )
        assert "Merluzzo" in swapped.title

        # 4. 1-tap promote Lunch with actual_scale=1.2
        lunch_item = next(it for it in persisted.days[0].items if it.meal_slot == "Pranzo")
        logged = await planner.promote_plan_meal(profile, lunch_item.plan_item_id, actual_scale=1.2)
        assert logged.status == MealStatus.CONFIRMED
        assert logged.source_channel == "plan_promote"
        assert logged.plan_item_id == lunch_item.plan_item_id
        assert logged.total_macros.kcal == pytest.approx(lunch_item.macros.kcal * 1.2, abs=5.0)

        after_promote = await ctx["plan_repo"].get_plan_item(profile.person_id, lunch_item.plan_item_id)
        assert after_promote is not None
        assert after_promote[1].status == PlanItemStatus.CONSUMED
    finally:
        await client._session.close()


async def test_adversarial_allergen_rejection_retry_and_block(ctx: dict[str, Any]) -> None:
    """Reject LLM proposals containing peanuts/allergens, retry cleanly, or block SQLite write."""
    profile: PersonProfile = ctx["profile"]

    poisoned = MealSuggestionListSchema(
        suggestions=[
            PlannedMealSkeleton(
                meal_slot="Spuntino",
                title="Yogurt e burro di arachidi",
                ingredients=[
                    PlannedIngredientSpec(name="Yogurt greco 0%", grams=150, preparation_state=PreparationState.READY_TO_EAT, role=IngredientRole.PROTEIN_ANCHOR),
                    PlannedIngredientSpec(name="Burro di arachidi", grams=20, preparation_state=PreparationState.READY_TO_EAT, role=IngredientRole.FAT_ANCHOR),
                ],
            )
        ]
    ).model_dump_json()

    repaired = MealSuggestionListSchema(
        suggestions=[
            PlannedMealSkeleton(
                meal_slot="Spuntino",
                title="Yogurt greco con mandorle",
                ingredients=[
                    PlannedIngredientSpec(name="Yogurt greco 0%", grams=150, preparation_state=PreparationState.READY_TO_EAT, role=IngredientRole.PROTEIN_ANCHOR),
                    PlannedIngredientSpec(name="Mandorle", grams=20, preparation_state=PreparationState.READY_TO_EAT, role=IngredientRole.FAT_ANCHOR),
                ],
            )
        ]
    ).model_dump_json()

    # Attempt 1 poisoned, Attempt 2 clean -> succeeds
    client_recover = ScriptedLLMClient([poisoned, repaired])
    try:
        planner = MealPlannerService(
            plan_repo=ctx["plan_repo"],
            meal_repo=ctx["meal_repo"],
            preference_engine=ctx["pref_engine"],
            resolver=ctx["resolver"],
            llm_client_getter=lambda _p: client_recover,
        )
        res = await planner.suggest_meal(
            profile,
            meal_slot="Spuntino",
            target_macros=Macros(kcal=250, protein_g=20, carbs_g=10, fat_g=12),
        )
        assert "mandorle" in res[0].title.lower()
        assert "REJECTED DUE TO FORBIDDEN INGREDIENTS" in client_recover.prompts_seen[1]
    finally:
        await client_recover._session.close()

    # If ALL retries still violate allergen constraints -> HardConstraintViolationError, 0 DB plans written
    bad_day = DayPlanProposalSchema(
        meals=[
            PlannedMealSkeleton(
                meal_slot="Colazione",
                title="Toast alle arachidi",
                ingredients=[
                    PlannedIngredientSpec(name="Peanuts", grams=30, preparation_state=PreparationState.READY_TO_EAT, role=IngredientRole.FAT_ANCHOR),
                ],
            )
        ]
    ).model_dump_json()
    client_fail = ScriptedLLMClient([bad_day, bad_day, bad_day])
    try:
        planner_fail = MealPlannerService(
            plan_repo=ctx["plan_repo"],
            meal_repo=ctx["meal_repo"],
            preference_engine=ctx["pref_engine"],
            resolver=ctx["resolver"],
            llm_client_getter=lambda _p: client_fail,
        )
        with pytest.raises(HardConstraintViolationError) as exc_info:
            await planner_fail.generate_meal_plan(
                profile,
                start_date=date.today(),
                daily_targets=TargetResult(
                    target_kcal=2200, protein_g=140, carbs_g=250, fat_g=70, fiber_g=30, mode=TargetMode.PHYSIOLOGY
                ),
                options=PlanGenerationOptions(num_days=1),
            )
        assert exc_info.value.violations
        assert await ctx["plan_repo"].get_active_plan(profile.person_id) is None
    finally:
        await client_fail._session.close()


async def test_rebalancer_intraday_and_multiday_floors(ctx: dict[str, Any]) -> None:
    """Verify deterministic intraday rescale, LLM swap fallback, and strict multiday floors."""
    profile: PersonProfile = ctx["profile"]
    today = date.today()

    # Seed a 3-day active plan via MealPlannerService
    day_payload = _safe_day_skeletons().model_dump_json()
    swap_payload = SingleMealSwapSchema(
        meal=PlannedMealSkeleton(
            meal_slot="Cena",
            title="Merluzzo leggero",
            ingredients=[
                PlannedIngredientSpec(name="Merluzzo", grams=150, preparation_state=PreparationState.RAW, role=IngredientRole.PROTEIN_ANCHOR),
                PlannedIngredientSpec(name="Zucchine", grams=200, preparation_state=PreparationState.RAW, role=IngredientRole.PRODUCE_FIXED),
            ],
        )
    ).model_dump_json()

    client = ScriptedLLMClient([day_payload, day_payload, day_payload, swap_payload, swap_payload])
    try:
        planner = MealPlannerService(
            plan_repo=ctx["plan_repo"],
            meal_repo=ctx["meal_repo"],
            preference_engine=ctx["pref_engine"],
            resolver=ctx["resolver"],
            llm_client_getter=lambda _p: client,
        )
        rebalancer = MealRebalancerService(
            plan_repo=ctx["plan_repo"],
            meal_repo=ctx["meal_repo"],
            resolver=ctx["resolver"],
            planner_service=planner,
        )

        # No plan yet -> returns mode='no_items'
        daily_targets = TargetResult(
            target_kcal=2200.0, protein_g=150.0, carbs_g=240.0, fat_g=70.0, fiber_g=31.0, mode=TargetMode.PHYSIOLOGY
        )
        empty_res = await rebalancer.rebalance_intraday(
            profile, target_date=today, daily_targets=daily_targets
        )
        assert empty_res.mode == "no_items"

        # Generate 3-day plan
        plan = await planner.generate_meal_plan(
            profile,
            start_date=today,
            daily_targets=daily_targets,
            options=PlanGenerationOptions(num_days=3, meal_prep_mode=False),
        )

        # Consume Colazione & Pranzo, then log a moderate extra snack -> deterministic rescale handles it
        day0 = plan.days[0]
        for slot in ("Colazione", "Pranzo"):
            it = next(x for x in day0.items if x.meal_slot == slot)
            await planner.promote_plan_meal(profile, it.plan_item_id)

        # Modest extra snack so remaining dinner budget stays feasible (~500 kcal)
        await ctx["meal_repo"].create_meal_log(
            MealLog(
                log_id="extra_mod",
                person_id=profile.person_id,
                log_date=today,
                meal_slot="Spuntino",
                status=MealStatus.CONFIRMED,
                total_macros=Macros(kcal=350, protein_g=10, carbs_g=45, fat_g=14, fiber_g=3),
                items=[],
            )
        )
        # Skip original planned Spuntino so only Cena remains
        spuntino_it = next(x for x in day0.items if x.meal_slot == "Spuntino")
        await ctx["plan_repo"].update_plan_item_status(
            profile.person_id, spuntino_it.plan_item_id, PlanItemStatus.SKIPPED
        )

        intra_res = await rebalancer.rebalance_intraday(
            profile, target_date=today, daily_targets=daily_targets, allow_llm_swap=True
        )
        assert intra_res.mode in {"intraday_rescale", "intraday_swap"}
        assert len(intra_res.updated_items) == 1

        # Huge caloric excess triggers strict multiday physiological floor (max(1500, 0.85 * 1700)=1500, fat >= 0.65 * 74 = 48.1)
        multi_res = await rebalancer.rebalance_multiday(
            profile,
            start_date=today,
            excess_kcal=4500.0,
            bmr_kcal=1700.0,
            weight_kg=74.0,
            spread_days=3,
        )
        assert multi_res.mode == "multiday_smooth"
        assert len(multi_res.updated_days) == 2  # today+1 and today+2 in a 3-day plan
        assert "daily_calorie_floor_enforced" in multi_res.safety_warnings

        for future_day in multi_res.updated_days:
            pday = await ctx["plan_repo"].get_plan_day(profile.person_id, future_day)
            assert pday is not None
            assert pday.target_macros.kcal >= 1500.0
            assert pday.target_macros.fat_g >= (0.65 * 74.0) - 0.2
    finally:
        await client._session.close()


async def test_v023_tier4_fallback_diversity_anti_repetition_and_grouped_log(
    ctx: dict[str, Any],
) -> None:
    """Verify Tier 4 candidate fallback, same-day anti-repetition retry, course labels, and grouped log."""
    profile: PersonProfile = ctx["profile"]
    today = date.today()

    # Lunch already eaten today with Pasta and Lentils (should be avoided at Cena!)
    await ctx["meal_repo"].create_meal_log(
        MealLog(
            log_id="lunch_pasta_lentils",
            person_id=profile.person_id,
            log_date=today,
            meal_slot="Pranzo",
            status=MealStatus.CONFIRMED,
            total_macros=Macros(kcal=580, protein_g=24, carbs_g=92, fat_g=10, fiber_g=9),
            items=[
                MealLogItem(
                    item_id="li_pasta",
                    log_id="lunch_pasta_lentils",
                    food_id="seed_pasta_semolina_raw",
                    display_name="Pasta di Semola (Cruda)",
                    input_quantity=80,
                    input_unit="g",
                    input_state=PreparationState.RAW,
                    resolved_grams_ref=80,
                    macros=Macros(kcal=285.6, protein_g=10, carbs_g=57.6, fat_g=1.2, fiber_g=2.4),
                ),
                MealLogItem(
                    item_id="li_lentils",
                    log_id="lunch_pasta_lentils",
                    food_id="seed_lentils_cooked",
                    display_name="Lenticchie (Cotte / Lessate)",
                    input_quantity=250,
                    input_unit="g",
                    input_state=PreparationState.COOKED,
                    resolved_grams_ref=250,
                    macros=Macros(kcal=290, protein_g=22.5, carbs_g=40, fat_g=1, fiber_g=19.8),
                ),
            ],
        )
    )

    # Attempt 1 repeats lunch lentils + pasta twice -> quality retry triggers once!
    repetitive_payload = MealSuggestionListSchema(
        suggestions=[
            PlannedMealSkeleton(
                meal_slot="Cena",
                title="Pasta con lenticchie",
                prep_minutes=20,
                ingredients=[
                    PlannedIngredientSpec(name="Pasta di Semola (Cruda)", grams=80, preparation_state=PreparationState.RAW, role=IngredientRole.CARB_ANCHOR, course="Primo"),
                    PlannedIngredientSpec(name="Lenticchie (Cotte / Lessate)", grams=180, preparation_state=PreparationState.COOKED, role=IngredientRole.PROTEIN_ANCHOR, course="Secondo"),
                ],
            ),
            PlannedMealSkeleton(
                meal_slot="Cena",
                title="Pasta al pomodoro",
                prep_minutes=15,
                ingredients=[
                    PlannedIngredientSpec(name="Pasta di Semola (Cruda)", grams=90, preparation_state=PreparationState.RAW, role=IngredientRole.CARB_ANCHOR, course="Primo"),
                    PlannedIngredientSpec(name="Passata di pomodoro", grams=150, preparation_state=PreparationState.READY_TO_EAT, role=IngredientRole.PRODUCE_FIXED, course="Contorno"),
                ],
            ),
        ]
    ).model_dump_json()

    # Attempt 2 includes 1 exotic unseeded item ('Tempeh') to exercise Tier 4 LLM fallback
    diversified_payload = MealSuggestionListSchema(
        suggestions=[
            PlannedMealSkeleton(
                meal_slot="Cena",
                title="Orata al forno con patate e rucola",
                prep_minutes=25,
                steps=["Cuoci l'orata con le patate", "Servi con rucola fresca"],
                ingredients=[
                    PlannedIngredientSpec(name="Orata / Branzino (Crudo)", grams=220, preparation_state=PreparationState.RAW, role=IngredientRole.PROTEIN_ANCHOR, course="Secondo"),
                    PlannedIngredientSpec(name="Patate (Crude)", grams=260, preparation_state=PreparationState.RAW, role=IngredientRole.CARB_ANCHOR, course="Pane / Carbo"),
                    PlannedIngredientSpec(name="Rucola", grams=60, preparation_state=PreparationState.READY_TO_EAT, role=IngredientRole.PRODUCE_FIXED, course="Contorno"),
                    PlannedIngredientSpec(name="Olio Extravergine di Oliva", grams=15, preparation_state=PreparationState.READY_TO_EAT, role=IngredientRole.FAT_ANCHOR, course="Contorno"),
                ],
            ),
            PlannedMealSkeleton(
                meal_slot="Cena",
                title="Tempeh con riso basmati e melanzane",
                prep_minutes=20,
                steps=["Griglia il tempeh", "Cuoci il riso basmati"],
                ingredients=[
                    PlannedIngredientSpec(name="Tempeh", grams=180, preparation_state=PreparationState.READY_TO_EAT, role=IngredientRole.PROTEIN_ANCHOR, course="Secondo"),
                    PlannedIngredientSpec(name="Riso Basmati (Crudo)", grams=85, preparation_state=PreparationState.RAW, role=IngredientRole.CARB_ANCHOR, course="Pane / Carbo"),
                    PlannedIngredientSpec(name="Melanzane (Crude)", grams=180, preparation_state=PreparationState.RAW, role=IngredientRole.PRODUCE_FIXED, course="Contorno"),
                ],
            ),
        ]
    ).model_dump_json()

    tier4_estimate_payload = EstimatedFoodSchema(
        name="Tempeh",
        category="other",
        preparation_state=PreparationState.READY_TO_EAT,
        kcal_per_100g=195.0,
        protein_g_per_100g=19.0,
        carbs_g_per_100g=9.0,
        fat_g_per_100g=10.0,
        fiber_g_per_100g=5.0,
        yield_factor=1.0,
    ).model_dump_json()

    client = ScriptedLLMClient([repetitive_payload, diversified_payload, tier4_estimate_payload])
    try:
        planner = MealPlannerService(
            plan_repo=ctx["plan_repo"],
            meal_repo=ctx["meal_repo"],
            preference_engine=ctx["pref_engine"],
            resolver=ctx["resolver"],
            llm_client_getter=lambda _p: client,
        )
        dinner_budget = Macros(kcal=1100.0, protein_g=65.0, carbs_g=120.0, fat_g=34.0, fiber_g=14.0)
        suggestions = await planner.suggest_meal(
            profile,
            meal_slot="Cena",
            target_macros=dinner_budget,
            count=2,
            reference_date=today,
            budget_mode="remaining_last_slot",
        )
        assert len(suggestions) == 2
        assert "ALREADY EATEN TODAY" in client.system_prompts_seen[0]
        assert "MULTI-COURSE STRUCTURE" in client.system_prompts_seen[0]
        assert "Verified Food Vault ingredients" in client.system_prompts_seen[0]
        assert "QUALITY IMPROVEMENT NEEDED" in client.prompts_seen[1]

        # Tier 4 estimated food produces real > 0 kcal instead of 0 kcal!
        tempeh_opt = next(s for s in suggestions if "Tempeh" in s.title)
        tempeh_ing = next(i for i in tempeh_opt.ingredients if "Tempeh" in i.name)
        assert tempeh_ing.macros.kcal > 0.0
        assert tempeh_ing.course == "Secondo"
        assert suggestions[0].target_macros is not None
        assert suggestions[0].target_macros.kcal == 1100.0
        assert suggestions[0].budget_mode == "remaining_last_slot"

        # 1-tap grouped logging persists 1 single MealLog containing all suggestion items
        orata_opt = next(s for s in suggestions if "Orata" in s.title)
        logged = await planner.log_suggestion_as_meal(profile, orata_opt, log_date=today)
        assert logged.status == MealStatus.CONFIRMED
        assert logged.source_channel == "suggestion_accept"
        assert logged.raw_input_text == orata_opt.title
        assert len(logged.items) == len(orata_opt.ingredients)
        assert logged.total_macros.kcal == pytest.approx(orata_opt.macros.kcal, abs=2.0)
    finally:
        await client._session.close()


async def test_v024_snack_sweet_style_and_user_craving_priority(
    ctx: dict[str, Any],
) -> None:
    """Verify sweet/light snack defaults, craving token exemption, and savory snack guardrail."""
    profile: PersonProfile = ctx["profile"]
    today = date.today()

    # Breakfast already contained Greek yogurt 0% earlier today
    await ctx["meal_repo"].create_meal_log(
        MealLog(
            log_id="bk_yogurt",
            person_id=profile.person_id,
            log_date=today,
            meal_slot="Colazione",
            status=MealStatus.CONFIRMED,
            total_macros=Macros(kcal=114, protein_g=20.6, carbs_g=7.2, fat_g=0.4, fiber_g=0.0),
            items=[
                MealLogItem(
                    item_id="bk_i_yog",
                    log_id="bk_yogurt",
                    food_id="seed_greek_yogurt_0",
                    display_name="Yogurt Greco 0% Grassi",
                    input_quantity=200,
                    input_unit="g",
                    input_state=PreparationState.READY_TO_EAT,
                    resolved_grams_ref=200,
                    macros=Macros(kcal=114, protein_g=20.6, carbs_g=7.2, fat_g=0.4, fiber_g=0.0),
                )
            ],
        )
    )

    # Attempt 1 wrongly includes dinner items (chicken/salmon) on an evening snack -> guardrail triggers retry!
    off_topic_payload = MealSuggestionListSchema(
        suggestions=[
            PlannedMealSkeleton(
                meal_slot="Spuntino",
                title="Ricotta con fette biscottate e mandorle",
                prep_minutes=5,
                ingredients=[
                    PlannedIngredientSpec(name="Ricotta Vaccina", grams=120, preparation_state=PreparationState.READY_TO_EAT, role=IngredientRole.PROTEIN_ANCHOR),
                    PlannedIngredientSpec(name="Fette Biscottate", grams=30, preparation_state=PreparationState.READY_TO_EAT, role=IngredientRole.CARB_ANCHOR),
                    PlannedIngredientSpec(name="Mandorle", grams=15, preparation_state=PreparationState.READY_TO_EAT, role=IngredientRole.FAT_ANCHOR),
                ],
            ),
            PlannedMealSkeleton(
                meal_slot="Spuntino",
                title="Pollo con patate",
                prep_minutes=20,
                ingredients=[
                    PlannedIngredientSpec(name="Petto di pollo", grams=150, preparation_state=PreparationState.RAW, role=IngredientRole.PROTEIN_ANCHOR),
                    PlannedIngredientSpec(name="Patate", grams=200, preparation_state=PreparationState.RAW, role=IngredientRole.CARB_ANCHOR),
                ],
            ),
        ]
    ).model_dump_json()

    # Attempt 2 returns 2 sweet snack variations honoring yogurt + almonds craving
    sweet_snack_payload = MealSuggestionListSchema(
        suggestions=[
            PlannedMealSkeleton(
                meal_slot="Spuntino",
                title="Yogurt greco con mandorle, banana e fiocchi d'avena",
                prep_minutes=5,
                ingredients=[
                    PlannedIngredientSpec(name="Yogurt Greco 0% Grassi", grams=170, preparation_state=PreparationState.READY_TO_EAT, role=IngredientRole.PROTEIN_ANCHOR),
                    PlannedIngredientSpec(name="Mandorle", grams=20, preparation_state=PreparationState.READY_TO_EAT, role=IngredientRole.FAT_ANCHOR),
                    PlannedIngredientSpec(name="Banana", grams=120, preparation_state=PreparationState.READY_TO_EAT, role=IngredientRole.PRODUCE_FIXED),
                    PlannedIngredientSpec(name="Fiocchi d'avena", grams=30, preparation_state=PreparationState.RAW, role=IngredientRole.CARB_ANCHOR),
                ],
            ),
            PlannedMealSkeleton(
                meal_slot="Spuntino",
                title="Yogurt greco con mandorle, frutti di bosco e fette biscottate",
                prep_minutes=5,
                ingredients=[
                    PlannedIngredientSpec(name="Yogurt Greco 0% Grassi", grams=170, preparation_state=PreparationState.READY_TO_EAT, role=IngredientRole.PROTEIN_ANCHOR),
                    PlannedIngredientSpec(name="Mandorle", grams=20, preparation_state=PreparationState.READY_TO_EAT, role=IngredientRole.FAT_ANCHOR),
                    PlannedIngredientSpec(name="Frutti di Bosco", grams=100, preparation_state=PreparationState.READY_TO_EAT, role=IngredientRole.PRODUCE_FIXED),
                    PlannedIngredientSpec(name="Fette Biscottate", grams=25, preparation_state=PreparationState.READY_TO_EAT, role=IngredientRole.CARB_ANCHOR),
                ],
            ),
        ]
    ).model_dump_json()

    client = ScriptedLLMClient([off_topic_payload, sweet_snack_payload])
    try:
        planner = MealPlannerService(
            plan_repo=ctx["plan_repo"],
            meal_repo=ctx["meal_repo"],
            preference_engine=ctx["pref_engine"],
            resolver=ctx["resolver"],
            llm_client_getter=lambda _p: client,
        )
        # Even with a high remaining budget (>= 650 kcal), snack must NOT trigger multi-course dinner structure
        suggestions = await planner.suggest_meal(
            profile,
            meal_slot="Spuntino serale",
            target_macros=Macros(kcal=720.0, protein_g=45.0, carbs_g=75.0, fat_g=24.0, fiber_g=9.0),
            user_hint="Ho voglia di yogurt e mandorle",
            count=2,
            reference_date=today,
        )
        assert len(suggestions) == 2
        assert "SWEET / LIGHT SNACK BY DEFAULT" in client.system_prompts_seen[0]
        assert "USER CRAVING IS MANDATORY ACROSS ALL OPTIONS" in client.system_prompts_seen[0]
        assert "MULTI-COURSE STRUCTURE" not in client.system_prompts_seen[0]
        assert "ALREADY EATEN TODAY" not in client.system_prompts_seen[0]
        assert "QUALITY IMPROVEMENT NEEDED" in client.prompts_seen[1]
        assert all("Yogurt" in s.title for s in suggestions)
    finally:
        await client._session.close()


async def test_v025_six_slot_day_plan_sweet_snack_retry_and_raw_cooked_norm(
    ctx: dict[str, Any],
) -> None:
    """Verify 6-slot day plan blocks savory deli snacks, enforces lunch/dinner variety, and normalizes raw grains."""
    profile: PersonProfile = ctx["profile"].model_copy(
        update={
            "meal_slots": [
                MealSlotConfig(slot_id="col", name="Colazione"),
                MealSlotConfig(slot_id="sp_m", name="Spuntino"),
                MealSlotConfig(slot_id="pr", name="Pranzo"),
                MealSlotConfig(slot_id="mer", name="Merenda"),
                MealSlotConfig(slot_id="cen", name="Cena"),
                MealSlotConfig(slot_id="sp_s", name="Spuntino Serale"),
            ]
        }
    )
    await ctx["profile_repo"].upsert_person(profile)
    today = date.today()

    # Attempt 1 fails quality checks: Bresaola in Spuntino Serale + Chicken at both Lunch & Dinner
    bad_day = DayPlanProposalSchema(
        meals=[
            PlannedMealSkeleton(
                meal_slot="Colazione",
                title="Porridge e Yogurt",
                prep_minutes=5,
                steps=["Mescola gli ingredienti"],
                ingredients=[
                    PlannedIngredientSpec(name="Yogurt Greco 0% Grassi", grams=170, preparation_state=PreparationState.READY_TO_EAT, role=IngredientRole.PROTEIN_ANCHOR),
                    PlannedIngredientSpec(name="Fiocchi d'avena", grams=60, preparation_state=PreparationState.RAW, role=IngredientRole.CARB_ANCHOR),
                ],
            ),
            PlannedMealSkeleton(
                meal_slot="Spuntino",
                title="Mela e Mandorle",
                prep_minutes=3,
                steps=["Taglia la mela"],
                ingredients=[
                    PlannedIngredientSpec(name="Mela", grams=150, preparation_state=PreparationState.READY_TO_EAT, role=IngredientRole.PRODUCE_FIXED),
                    PlannedIngredientSpec(name="Mandorle", grams=15, preparation_state=PreparationState.READY_TO_EAT, role=IngredientRole.FAT_ANCHOR),
                ],
            ),
            PlannedMealSkeleton(
                meal_slot="Pranzo",
                title="Pollo e Riso",
                prep_minutes=20,
                steps=["Cuoci pollo e riso"],
                ingredients=[
                    PlannedIngredientSpec(name="Petto di pollo", grams=150, preparation_state=PreparationState.RAW, role=IngredientRole.PROTEIN_ANCHOR),
                    PlannedIngredientSpec(name="Riso Integrale", grams=115, preparation_state=PreparationState.COOKED, role=IngredientRole.CARB_ANCHOR),
                ],
            ),
            PlannedMealSkeleton(
                meal_slot="Merenda",
                title="Ricotta e Fette",
                prep_minutes=3,
                steps=["Spalma la ricotta"],
                ingredients=[
                    PlannedIngredientSpec(name="Ricotta Vaccina", grams=80, preparation_state=PreparationState.READY_TO_EAT, role=IngredientRole.PROTEIN_ANCHOR),
                    PlannedIngredientSpec(name="Fette Biscottate", grams=25, preparation_state=PreparationState.READY_TO_EAT, role=IngredientRole.CARB_ANCHOR),
                ],
            ),
            PlannedMealSkeleton(
                meal_slot="Cena",
                title="Pollo e Patate",
                prep_minutes=25,
                steps=["Cuoci pollo e patate"],
                ingredients=[
                    PlannedIngredientSpec(name="Petto di pollo", grams=150, preparation_state=PreparationState.RAW, role=IngredientRole.PROTEIN_ANCHOR),
                    PlannedIngredientSpec(name="Patate", grams=250, preparation_state=PreparationState.RAW, role=IngredientRole.CARB_ANCHOR),
                ],
            ),
            PlannedMealSkeleton(
                meal_slot="Spuntino Serale",
                title="Bresaola e Fette Biscottate",
                prep_minutes=20,
                steps=["Disponi nel piatto"],
                ingredients=[
                    PlannedIngredientSpec(name="Bresaola", grams=80, preparation_state=PreparationState.READY_TO_EAT, role=IngredientRole.PROTEIN_ANCHOR),
                    PlannedIngredientSpec(name="Fette Biscottate", grams=40, preparation_state=PreparationState.READY_TO_EAT, role=IngredientRole.CARB_ANCHOR),
                ],
            ),
        ]
    ).model_dump_json()

    # Attempt 2 fixes snack style, dinner protein variety, AND submits cooked brown rice normalized to raw Vault
    good_day = DayPlanProposalSchema(
        meals=[
            PlannedMealSkeleton(
                meal_slot="Colazione",
                title="Yogurt Greco, Avena e Frutti di Bosco",
                prep_minutes=5,
                steps=["Mescola yogurt, avena e frutti di bosco"],
                ingredients=[
                    PlannedIngredientSpec(name="Yogurt Greco 0% Grassi", grams=170, preparation_state=PreparationState.READY_TO_EAT, role=IngredientRole.PROTEIN_ANCHOR),
                    PlannedIngredientSpec(name="Fiocchi d'avena", grams=60, preparation_state=PreparationState.RAW, role=IngredientRole.CARB_ANCHOR),
                    PlannedIngredientSpec(name="Frutti di Bosco", grams=100, preparation_state=PreparationState.READY_TO_EAT, role=IngredientRole.PRODUCE_FIXED),
                    PlannedIngredientSpec(name="Mandorle", grams=10, preparation_state=PreparationState.READY_TO_EAT, role=IngredientRole.FAT_ANCHOR),
                ],
            ),
            PlannedMealSkeleton(
                meal_slot="Spuntino",
                title="Mela e Mandorle",
                prep_minutes=2,
                steps=["Mangia la mela con le mandorle"],
                ingredients=[
                    PlannedIngredientSpec(name="Mela", grams=150, preparation_state=PreparationState.READY_TO_EAT, role=IngredientRole.PRODUCE_FIXED),
                    PlannedIngredientSpec(name="Mandorle", grams=15, preparation_state=PreparationState.READY_TO_EAT, role=IngredientRole.FAT_ANCHOR),
                ],
            ),
            PlannedMealSkeleton(
                meal_slot="Pranzo",
                title="Pollo con Riso Integrale e Broccoli",
                prep_minutes=22,
                steps=["Cuoci il riso integrale", "Griglia il pollo e condisci i broccoli"],
                ingredients=[
                    PlannedIngredientSpec(name="Petto di pollo", grams=140, preparation_state=PreparationState.RAW, role=IngredientRole.PROTEIN_ANCHOR, course="Secondo"),
                    PlannedIngredientSpec(name="Riso Integrale", grams=115, preparation_state=PreparationState.COOKED, role=IngredientRole.CARB_ANCHOR, course="Primo"),
                    PlannedIngredientSpec(name="Broccoli", grams=150, preparation_state=PreparationState.RAW, role=IngredientRole.PRODUCE_FIXED, course="Contorno"),
                    PlannedIngredientSpec(name="Olio EVO", grams=10, preparation_state=PreparationState.READY_TO_EAT, role=IngredientRole.FAT_ANCHOR, course="Contorno"),
                ],
            ),
            PlannedMealSkeleton(
                meal_slot="Merenda",
                title="Fette Biscottate, Ricotta e Banana",
                prep_minutes=3,
                steps=["Spalma la ricotta sulle fette con fettine di banana"],
                ingredients=[
                    PlannedIngredientSpec(name="Ricotta Vaccina", grams=80, preparation_state=PreparationState.READY_TO_EAT, role=IngredientRole.PROTEIN_ANCHOR),
                    PlannedIngredientSpec(name="Fette Biscottate", grams=25, preparation_state=PreparationState.READY_TO_EAT, role=IngredientRole.CARB_ANCHOR),
                    PlannedIngredientSpec(name="Banana", grams=100, preparation_state=PreparationState.READY_TO_EAT, role=IngredientRole.PRODUCE_FIXED),
                ],
            ),
            PlannedMealSkeleton(
                meal_slot="Cena",
                title="Salmone al Forno con Patate, Zucchine e Pane",
                prep_minutes=25,
                steps=["Cuoci salmone e patate in forno"],
                ingredients=[
                    PlannedIngredientSpec(name="Salmone fresco", grams=160, preparation_state=PreparationState.RAW, role=IngredientRole.PROTEIN_ANCHOR, course="Secondo"),
                    PlannedIngredientSpec(name="Patate", grams=220, preparation_state=PreparationState.RAW, role=IngredientRole.CARB_ANCHOR, course="Contorno"),
                    PlannedIngredientSpec(name="Zucchine", grams=150, preparation_state=PreparationState.RAW, role=IngredientRole.PRODUCE_FIXED, course="Contorno"),
                    PlannedIngredientSpec(name="Pane integrale", grams=40, preparation_state=PreparationState.READY_TO_EAT, role=IngredientRole.CARB_ANCHOR, course="Pane / Carbo"),
                ],
            ),
            PlannedMealSkeleton(
                meal_slot="Spuntino Serale",
                title="Yogurt Greco, Cioccolato Fondente e Fette Biscottate",
                prep_minutes=3,
                steps=["Unisci yogurt greco, scaglie di cioccolato fondente e fette biscottate"],
                ingredients=[
                    PlannedIngredientSpec(name="Yogurt Greco 0% Grassi", grams=120, preparation_state=PreparationState.READY_TO_EAT, role=IngredientRole.PROTEIN_ANCHOR),
                    PlannedIngredientSpec(name="Cioccolato Fondente 85%", grams=12, preparation_state=PreparationState.READY_TO_EAT, role=IngredientRole.FAT_ANCHOR),
                    PlannedIngredientSpec(name="Fette Biscottate", grams=20, preparation_state=PreparationState.READY_TO_EAT, role=IngredientRole.CARB_ANCHOR),
                ],
            ),
        ]
    ).model_dump_json()

    # Also script a 2-attempt swap on Spuntino Serale (Attempt 1 Bresaola -> Attempt 2 Ricotta & Mela)
    bad_swap = SingleMealSwapSchema(
        meal=PlannedMealSkeleton(
            meal_slot="Spuntino Serale",
            title="Bresaola e Pane",
            prep_minutes=5,
            steps=["Servi la bresaola"],
            ingredients=[
                PlannedIngredientSpec(name="Bresaola", grams=60, preparation_state=PreparationState.READY_TO_EAT, role=IngredientRole.PROTEIN_ANCHOR),
                PlannedIngredientSpec(name="Pane integrale", grams=40, preparation_state=PreparationState.READY_TO_EAT, role=IngredientRole.CARB_ANCHOR),
            ],
        )
    ).model_dump_json()
    good_swap = SingleMealSwapSchema(
        meal=PlannedMealSkeleton(
            meal_slot="Spuntino Serale",
            title="Ricotta con Miele e Mela",
            prep_minutes=3,
            steps=["Mescola ricotta e miele con fettine di mela"],
            ingredients=[
                PlannedIngredientSpec(name="Ricotta Vaccina", grams=100, preparation_state=PreparationState.READY_TO_EAT, role=IngredientRole.PROTEIN_ANCHOR),
                PlannedIngredientSpec(name="Miele", grams=10, preparation_state=PreparationState.READY_TO_EAT, role=IngredientRole.CARB_ANCHOR),
                PlannedIngredientSpec(name="Mela", grams=140, preparation_state=PreparationState.READY_TO_EAT, role=IngredientRole.PRODUCE_FIXED),
            ],
        )
    ).model_dump_json()

    client = ScriptedLLMClient([bad_day, good_day, bad_swap, good_swap])
    try:
        planner = MealPlannerService(
            plan_repo=ctx["plan_repo"],
            meal_repo=ctx["meal_repo"],
            preference_engine=ctx["pref_engine"],
            resolver=ctx["resolver"],
            llm_client_getter=lambda _p: client,
        )
        daily = TargetResult(
            target_kcal=2160.0,
            protein_g=155.0,
            carbs_g=240.0,
            fat_g=64.0,
            fiber_g=30.0,
            mode=TargetMode.PHYSIOLOGY,
        )
        plan = await planner.generate_meal_plan(
            profile,
            start_date=today,
            daily_targets=daily,
            options=PlanGenerationOptions(num_days=1),
        )
        assert "SWEET/LIGHT SNACK" in client.prompts_seen[0]
        assert "COMPLETE MULTI-COURSE MAIN MEAL" in client.prompts_seen[0]
        assert "QUALITY IMPROVEMENT NEEDED" in client.prompts_seen[1]

        dinner_snack = next(
            it for it in plan.days[0].items if it.meal_slot == "Spuntino Serale"
        )
        assert "Bresaola" not in dinner_snack.title
        assert dinner_snack.macros.kcal < 260.0

        lunch_item = next(it for it in plan.days[0].items if it.meal_slot == "Pranzo")
        lunch_ings = json.loads(lunch_item.ingredients_json)
        rice_ing = next(i for i in lunch_ings if "Riso" in i["name"])
        assert rice_ing["preparation_state"] == PreparationState.RAW.value
        assert 40.0 <= rice_ing["grams"] <= 140.0

        swapped = await planner.swap_plan_meal(profile, dinner_snack.plan_item_id)
        assert "Ricotta" in swapped.title
        assert "QUALITY IMPROVEMENT NEEDED" in client.prompts_seen[3]
    finally:
        await client._session.close()


class _ParallelWaveLLMClient(LLMClient):
    """Async LLM double that sleeps to prove true parallel wave overlap and records prompts."""

    def __init__(self, *, provider: str = "anthropic", delay_s: float = 0.04) -> None:
        super().__init__(
            LLMConfig(provider=provider, model="test-cloud", max_retries=1),
            aiohttp.ClientSession(),
        )
        self._delay_s = delay_s
        self.active = 0
        self.peak_active = 0
        self.calls: list[tuple[str, str]] = []

    async def _raw_structured_completion(
        self,
        system_prompt: str,
        user_prompt: str,
        response_model: type[BaseModel],
    ) -> str:
        self.active += 1
        self.peak_active = max(self.peak_active, self.active)
        self.calls.append((system_prompt, user_prompt))
        try:
            await asyncio.sleep(self._delay_s)
            # Extract plan date to emit unique dish titles per generated day
            plan_date_line = next(
                (line for line in user_prompt.splitlines() if line.startswith("Plan date:")),
                "Plan date: unknown",
            )
            tag = plan_date_line.split(":", 1)[1].strip()
            base = _safe_day_skeletons()
            for meal in base.meals:
                meal.title = f"{meal.title} [{tag}]"
            return base.model_dump_json()
        finally:
            self.active -= 1

    async def health_check(self) -> bool:
        return True


async def test_parallel_multiday_waves_variety_cues_and_meal_prep(
    ctx: dict[str, Any],
) -> None:
    """Verify cloud parallel wave overlap, distinct variety_cues, Wave B previous_titles, and meal_prep reuse."""
    profile: PersonProfile = ctx["profile"]
    start = date(2026, 6, 1)
    daily_targets = TargetResult(
        target_kcal=2300.0,
        protein_g=155.0,
        carbs_g=250.0,
        fat_g=70.0,
        fiber_g=32.0,
        mode=TargetMode.PHYSIOLOGY,
    )

    client = _ParallelWaveLLMClient(provider="anthropic", delay_s=0.05)
    local_client = ScriptedLLMClient([])
    try:
        # Auto concurrency resolves 1 for local providers and 3 for cloud providers
        assert resolve_day_concurrency(local_client) == 1
        assert resolve_day_concurrency(client) == 3
        assert resolve_day_concurrency(client, max_concurrent_days=2) == 2

        # 7-day plan with meal_prep_mode=True -> 4 generated days (offsets 0, 2, 4 in Wave A; 6 in Wave B)
        # and 3 reused days (offsets 1=0, 3=2, 5=4)
        planner = MealPlannerService(
            plan_repo=ctx["plan_repo"],
            meal_repo=ctx["meal_repo"],
            preference_engine=ctx["pref_engine"],
            resolver=ctx["resolver"],
            llm_client_getter=lambda _p: client,
            max_concurrent_days=3,
        )
        plan = await planner.generate_meal_plan(
            profile,
            start_date=start,
            daily_targets=daily_targets,
            options=PlanGenerationOptions(num_days=7, meal_prep_mode=True),
            reference_today=start,
        )

        assert len(plan.days) == 7
        assert len(client.calls) == 4
        # Wave A ran all 3 days concurrently
        assert client.peak_active == 3

        wave_a_prompts = [usr for _, usr in client.calls[:3]]
        wave_b_prompt = client.calls[3][1]

        # Each parallel day in Wave A received a distinct rotating variety_cue
        variety_lines = [
            next(line for line in prompt.splitlines() if line.startswith("Variety focus:"))
            for prompt in wave_a_prompts
        ]
        assert len(set(variety_lines)) == 3

        # Wave B received previous_titles generated in Wave A
        assert "Avoid repeating dishes already chosen this week:" in wave_b_prompt
        assert f"[{(start + timedelta(days=4)).isoformat()}]" in wave_b_prompt

        # Meal-prep reuse preserved: Day 1 matches Day 0, Day 3 matches Day 2, Day 5 matches Day 4
        for src_idx, reuse_idx in ((0, 1), (2, 3), (4, 5)):
            src_titles = [it.title for it in plan.days[src_idx].items]
            reuse_titles = [it.title for it in plan.days[reuse_idx].items]
            assert reuse_titles == src_titles
            assert {it.plan_item_id for it in plan.days[src_idx].items}.isdisjoint(
                {it.plan_item_id for it in plan.days[reuse_idx].items}
            )
    finally:
        await client._session.close()
        await local_client._session.close()


async def test_parallel_ingredient_resolution_deduplicates_repeated_items(
    ctx: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify identical (name, brand, state) ingredients across slots resolve only once per day."""
    profile: PersonProfile = ctx["profile"]
    resolver: FoodResolver = ctx["resolver"]
    orig_resolve = resolver.resolve_food_candidate
    resolved_calls: list[tuple[str, PreparationState]] = []

    async def _counting_resolve(*args: Any, **kwargs: Any) -> Any:
        resolved_calls.append((str(kwargs.get("name", "")), kwargs.get("state", PreparationState.UNSPECIFIED)))
        return await orig_resolve(*args, **kwargs)

    monkeypatch.setattr(resolver, "resolve_food_candidate", _counting_resolve)

    # _safe_day_skeletons repeats "Yogurt greco 0%" (Colazione & Spuntino) and "Olio extravergine di oliva" (Pranzo & Cena)
    client = ScriptedLLMClient([_safe_day_skeletons().model_dump_json()])
    try:
        planner = MealPlannerService(
            plan_repo=ctx["plan_repo"],
            meal_repo=ctx["meal_repo"],
            preference_engine=ctx["pref_engine"],
            resolver=resolver,
            llm_client_getter=lambda _p: client,
        )
        await planner.generate_meal_plan(
            profile,
            start_date=date(2026, 6, 1),
            daily_targets=TargetResult(
                target_kcal=2200.0,
                protein_g=150.0,
                carbs_g=240.0,
                fat_g=68.0,
                fiber_g=30.0,
                mode=TargetMode.PHYSIOLOGY,
            ),
            options=PlanGenerationOptions(num_days=1),
            reference_today=date(2026, 6, 1),
        )
        yogurt_calls = [c for c in resolved_calls if "yogurt" in c[0].lower()]
        oil_calls = [c for c in resolved_calls if "olio" in c[0].lower()]
        assert len(yogurt_calls) == 1
        assert len(oil_calls) == 1
    finally:
        await client._session.close()


def test_prompt_slimming_snack_rule_once_and_eaten_today_day2_omitted(
    ctx: dict[str, Any],
) -> None:
    """Verify sweet snack rule appears once in system_prompt and eaten_today is omitted on Day 2+."""
    profile: PersonProfile = ctx["profile"]
    six_slots = [
        MealSlotConfig(slot_id="col", name="Colazione"),
        MealSlotConfig(slot_id="sp1", name="Spuntino"),
        MealSlotConfig(slot_id="pr", name="Pranzo"),
        MealSlotConfig(slot_id="mer", name="Merenda"),
        MealSlotConfig(slot_id="cen", name="Cena"),
        MealSlotConfig(slot_id="sp2", name="Spuntino Serale"),
    ]
    slot_targets = {
        s.name: Macros(kcal=600.0 if s.name in {"Pranzo", "Cena"} else 200.0, protein_g=25.0, carbs_g=40.0, fat_g=10.0)
        for s in six_slots
    }
    pref_ctx = PreferenceContext(
        person_id=profile.person_id,
        eaten_today_foods=["Petto di pollo"],
        eaten_today_categories=["poultry"],
    )
    opts = PlanGenerationOptions(num_days=3)

    sys_day1, usr_day1 = build_day_plan_prompts(
        profile=profile,
        ctx=pref_ctx,
        plan_date_str="2026-06-01",
        slots=six_slots,
        slot_targets=slot_targets,
        options=opts,
        today_date_str="2026-06-01",
        variety_cue="Day theme A: roasted mains",
    )
    sys_day2, usr_day2 = build_day_plan_prompts(
        profile=profile,
        ctx=pref_ctx,
        plan_date_str="2026-06-02",
        slots=six_slots,
        slot_targets=slot_targets,
        options=opts,
        today_date_str="2026-06-01",
    )

    # Full snack rule emitted ONCE in system_prompt (not duplicated across 3 snack slots in user_prompt)
    assert sys_day1.count("NEVER bresaola") == 1
    assert "NEVER bresaola" not in usr_day1
    assert usr_day1.count("[SWEET/LIGHT SNACK]") == 3
    assert "Variety focus: Day theme A: roasted mains" in usr_day1
    assert "Variety focus:" not in usr_day2

    # eaten_today included on Day 1, omitted on Day 2+
    assert "ALREADY EATEN TODAY" in sys_day1
    assert "Primary categories already eaten earlier today" in sys_day1
    assert "ALREADY EATEN TODAY" not in sys_day2
    assert "Primary categories already eaten earlier today" not in sys_day2

    # When no sweet snack slots exist, snack rule is omitted from system_prompt completely
    main_only = [MealSlotConfig(slot_id="pr", name="Pranzo"), MealSlotConfig(slot_id="cen", name="Cena")]
    sys_main_only, _ = build_day_plan_prompts(
        profile=profile,
        ctx=pref_ctx,
        plan_date_str="2026-06-02",
        slots=main_only,
        slot_targets={s.name: Macros(kcal=700.0, protein_g=50.0, carbs_g=70.0, fat_g=20.0) for s in main_only},
        options=opts,
        today_date_str="2026-06-01",
    )
    assert "NEVER bresaola" not in sys_main_only


async def test_compact_validation_error_anthropic_cache_control_and_gemini_schema_cache() -> None:
    """Verify compact ValidationError retries, Anthropic ephemeral cache_control, and Gemini schema LRU cache."""
    # 1. Compact ValidationError retry prompt omits verbose Pydantic doc URLs and caps at 8 entries
    invalid_many = json.dumps(
        {
            "meals": [
                {
                    "meal_slot": "Cena",
                    "title": "X",  # too short (< 2)
                    "prep_minutes": -5,  # < 0
                    "ingredients": [
                        {"name": f"ing{i}", "grams": -1.0} for i in range(10)
                    ],
                }
            ]
        }
    )
    valid_day = _safe_day_skeletons().model_dump_json()
    scripted = ScriptedLLMClient([invalid_many, valid_day])
    try:
        parsed = await scripted.generate_structured("sys", "base prompt", DayPlanProposalSchema)
        assert len(parsed.meals) == 4
        retry_prompt = scripted.prompts_seen[1]
        assert "https://errors.pydantic.dev" not in retry_prompt
        assert "meals.0.title:" in retry_prompt
        assert "more validation errors" in retry_prompt
    finally:
        await scripted._session.close()

    # 2. Anthropic client sends structured system block + tool cache_control={"type": "ephemeral"}
    http_anth = FakeClientSession()
    valid_swap = {
        "meal": {
            "meal_slot": "Cena",
            "title": "Merluzzo al vapore",
            "prep_minutes": 15,
            "ingredients": [{"name": "Merluzzo", "grams": 180.0}],
        }
    }
    http_anth.add_post(
        "https://api.anthropic.com/v1/messages",
        payload={"content": [{"type": "tool_use", "input": valid_swap}]},
    )
    anth_client = AnthropicClient(
        LLMConfig(provider="anthropic", api_key="ak", model="claude-sonnet-4-5"),
        http_anth.as_aiohttp_session(),
    )
    res_anth = await anth_client.generate_structured("chef system", "swap user", SingleMealSwapSchema)
    assert res_anth.meal.title == "Merluzzo al vapore"
    anth_req = http_anth.requests[0][2]["json"]
    assert anth_req["system"] == [
        {
            "type": "text",
            "text": "chef system",
            "cache_control": {"type": "ephemeral"},
        }
    ]
    assert anth_req["tools"][0]["cache_control"] == {"type": "ephemeral"}

    # 3. Gemini schema sanitizer cache returns identical object across calls
    _cached_gemini_schema.cache_clear()
    first_schema = _cached_gemini_schema(DayPlanProposalSchema)
    second_schema = _cached_gemini_schema(DayPlanProposalSchema)
    assert first_schema is second_schema
    assert first_schema == sanitize_gemini_schema(DayPlanProposalSchema.model_json_schema())
    assert _cached_gemini_schema.cache_info().hits == 1

    http_gem = FakeClientSession()
    http_gem.add_post(
        "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent",
        payload={"candidates": [{"content": {"parts": [{"text": json.dumps(valid_swap)}]}}]},
        repeat=True,
    )
    gem_client = GeminiClient(
        LLMConfig(provider="gemini", api_key="gk", model="gemini-2.5-flash"),
        http_gem.as_aiohttp_session(),
    )
    _cached_gemini_schema.cache_clear()
    await gem_client.generate_structured("sys", "u1", SingleMealSwapSchema)
    await gem_client.generate_structured("sys", "u2", SingleMealSwapSchema)
    assert _cached_gemini_schema.cache_info().hits == 1
    assert (
        http_gem.requests[0][2]["json"]["generationConfig"]["responseSchema"]
        is http_gem.requests[1][2]["json"]["generationConfig"]["responseSchema"]
    )


async def test_rebalancer_batch_persistence_single_meal_query_and_shared_resolve_cache(
    ctx: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify Rebalancer skips get_daily_totals, persists in batch transactions, and shares resolve_cache."""
    profile: PersonProfile = ctx["profile"]
    plan_repo: MealPlanRepository = ctx["plan_repo"]
    meal_repo: MealRepository = ctx["meal_repo"]
    resolver: FoodResolver = ctx["resolver"]
    today = date(2026, 6, 10)
    daily_targets = TargetResult(
        target_kcal=2200.0,
        protein_g=150.0,
        carbs_g=240.0,
        fat_g=70.0,
        fiber_g=31.0,
        mode=TargetMode.PHYSIOLOGY,
    )

    day_json = _safe_day_skeletons().model_dump_json()
    client = ScriptedLLMClient([day_json, day_json, day_json])
    try:
        planner = MealPlannerService(
            plan_repo=plan_repo,
            meal_repo=meal_repo,
            preference_engine=ctx["pref_engine"],
            resolver=resolver,
            llm_client_getter=lambda _p: client,
        )
        # Verify re-exports remain intact on meal_planner module
        assert callable(_primary_anchor_pair)
        assert callable(_find_sweet_slot_savory_item)

        await planner.generate_meal_plan(
            profile,
            start_date=today,
            daily_targets=daily_targets,
            options=PlanGenerationOptions(num_days=3),
            reference_today=today,
        )

        # Log Colazione so Pranzo, Spuntino, Cena remain to rescale in batch
        await meal_repo.create_meal_log(
            MealLog(
                log_id="col_logged",
                person_id=profile.person_id,
                log_date=today,
                meal_slot="Colazione",
                status=MealStatus.CONFIRMED,
                total_macros=Macros(kcal=500.0, protein_g=30.0, carbs_g=60.0, fat_g=15.0, fiber_g=6.0),
                items=[],
            )
        )

        # Spy on repository batch & totals methods and resolver lookups
        totals_called = 0

        async def _forbid_get_daily_totals(*_args: Any, **_kwargs: Any) -> Any:
            nonlocal totals_called
            totals_called += 1
            raise AssertionError("get_daily_totals should not be called by rebalance_intraday")

        batch_calls: list[int] = []
        orig_batch = plan_repo.replace_plan_items_batch

        async def _spy_batch(items: Any) -> None:
            batch_calls.append(len(items))
            await orig_batch(items)

        save_day_calls: list[tuple[str, int]] = []
        orig_save_day = plan_repo.save_rebalanced_day

        async def _spy_save_day(plan_day_id: str, new_target: Macros, items: Any) -> None:
            save_day_calls.append((plan_day_id, len(items)))
            await orig_save_day(plan_day_id, new_target, items)

        resolve_calls: list[str] = []
        orig_resolve = resolver.resolve_food_candidate

        async def _spy_resolve(*args: Any, **kwargs: Any) -> Any:
            resolve_calls.append(str(kwargs.get("name", "")))
            return await orig_resolve(*args, **kwargs)

        monkeypatch.setattr(meal_repo, "get_daily_totals", _forbid_get_daily_totals)
        monkeypatch.setattr(plan_repo, "replace_plan_items_batch", _spy_batch)
        monkeypatch.setattr(plan_repo, "save_rebalanced_day", _spy_save_day)
        monkeypatch.setattr(resolver, "resolve_food_candidate", _spy_resolve)

        rebalancer = MealRebalancerService(
            plan_repo=plan_repo,
            meal_repo=meal_repo,
            resolver=resolver,
            planner_service=planner,
        )

        # 1. Intraday rebalance persists all remaining items in ONE batch transaction & skips get_daily_totals
        intra = await rebalancer.rebalance_intraday(
            profile,
            target_date=today,
            daily_targets=daily_targets,
            allow_llm_swap=False,
        )
        assert intra.mode == "intraday_rescale"
        assert totals_called == 0
        assert batch_calls == [3]

        # 2. Multiday rebalance uses save_rebalanced_day once per day AND shares resolve_cache across days
        resolve_calls.clear()
        multi = await rebalancer.rebalance_multiday(
            profile,
            start_date=today,
            excess_kcal=600.0,
            bmr_kcal=1700.0,
            weight_kg=74.0,
            spread_days=2,
        )
        assert len(multi.updated_days) == 2
        assert len(save_day_calls) == 2
        # Day 1 and Day 2 have identical ingredients -> shared resolve_cache resolves each unique ingredient once total
        assert len(resolve_calls) == len(set(resolve_calls))
    finally:
        await client._session.close()


async def test_rebalancer_reversible_base_grams_and_legacy_backfill(
    ctx: dict[str, Any],
) -> None:
    """Verify scale-down -> delete extra meal -> scale-back-up restores exact grams/macros."""
    profile: PersonProfile = ctx["profile"]
    plan_repo: MealPlanRepository = ctx["plan_repo"]
    meal_repo: MealRepository = ctx["meal_repo"]
    resolver: FoodResolver = ctx["resolver"]
    today = date(2026, 6, 15)
    daily_targets = TargetResult(
        target_kcal=2200.0,
        protein_g=150.0,
        carbs_g=240.0,
        fat_g=70.0,
        fiber_g=31.0,
        mode=TargetMode.PHYSIOLOGY,
    )

    client = ScriptedLLMClient([_safe_day_skeletons().model_dump_json()])
    try:
        planner = MealPlannerService(
            plan_repo=plan_repo,
            meal_repo=meal_repo,
            preference_engine=ctx["pref_engine"],
            resolver=resolver,
            llm_client_getter=lambda _p: client,
        )
        rebalancer = MealRebalancerService(
            plan_repo=plan_repo,
            meal_repo=meal_repo,
            resolver=resolver,
            planner_service=planner,
        )

        plan = await planner.generate_meal_plan(
            profile,
            start_date=today,
            daily_targets=daily_targets,
            options=PlanGenerationOptions(num_days=1),
            reference_today=today,
        )

        # Initial generation stores base_grams == grams on every ingredient
        day0 = plan.days[0]
        for item in day0.items:
            parsed = [
                PlannedIngredient.model_validate(raw)
                for raw in json.loads(item.ingredients_json)
            ]
            assert parsed
            assert all(ing.base_grams == ing.grams for ing in parsed)

        # Promote Colazione -> Pranzo, Spuntino, Cena remain
        col_item = next(it for it in day0.items if it.meal_slot == "Colazione")
        await planner.promote_plan_meal(profile, col_item.plan_item_id)

        # Baseline rebalance establishes reference state
        base_res = await rebalancer.rebalance_intraday(
            profile,
            target_date=today,
            daily_targets=daily_targets,
            allow_llm_swap=False,
        )
        assert base_res.mode == "intraday_rescale"
        assert [it.meal_slot for it in base_res.updated_items] == [
            "Pranzo",
            "Spuntino",
            "Cena",
        ]
        baseline_snapshot = {
            it.meal_slot: (
                it.macros.kcal,
                [
                    (raw["name"], raw["grams"], raw["base_grams"])
                    for raw in json.loads(it.ingredients_json)
                ],
            )
            for it in base_res.updated_items
        }
        baseline_total_kcal = sum(it.macros.kcal for it in base_res.updated_items)

        # Log an accidental 550 kcal extra item on Colazione -> remaining meals scale DOWN
        await meal_repo.create_meal_log(
            MealLog(
                log_id="accidental_extra",
                person_id=profile.person_id,
                log_date=today,
                meal_slot="Colazione",
                status=MealStatus.CONFIRMED,
                total_macros=Macros(
                    kcal=550.0, protein_g=20.0, carbs_g=60.0, fat_g=25.0, fiber_g=4.0
                ),
                items=[],
            )
        )
        down_res1 = await rebalancer.rebalance_intraday(
            profile,
            target_date=today,
            daily_targets=daily_targets,
            allow_llm_swap=False,
        )
        assert down_res1.mode == "intraday_rescale"
        down_total_kcal = sum(it.macros.kcal for it in down_res1.updated_items)
        assert down_total_kcal < baseline_total_kcal - 200.0
        for it in down_res1.updated_items:
            orig_bases = [b for _, _, b in baseline_snapshot[it.meal_slot][1]]
            cur_bases = [raw["base_grams"] for raw in json.loads(it.ingredients_json)]
            assert cur_bases == orig_bases

        # Re-running rebalance with identical logs is strictly idempotent (zero drift)
        down_res2 = await rebalancer.rebalance_intraday(
            profile,
            target_date=today,
            daily_targets=daily_targets,
            allow_llm_swap=False,
        )
        assert [it.macros.kcal for it in down_res2.updated_items] == [
            it.macros.kcal for it in down_res1.updated_items
        ]
        assert [it.ingredients_json for it in down_res2.updated_items] == [
            it.ingredients_json for it in down_res1.updated_items
        ]

        # Delete the accidental extra meal -> remaining meals scale cleanly BACK UP
        await meal_repo.soft_delete_meal(profile.person_id, "accidental_extra")
        restored_res = await rebalancer.rebalance_intraday(
            profile,
            target_date=today,
            daily_targets=daily_targets,
            allow_llm_swap=False,
        )
        assert restored_res.mode == "intraday_rescale"
        for it in restored_res.updated_items:
            restored_state = (
                it.macros.kcal,
                [
                    (raw["name"], raw["grams"], raw["base_grams"])
                    for raw in json.loads(it.ingredients_json)
                ],
            )
            assert restored_state == baseline_snapshot[it.meal_slot]

        # Legacy row with base_grams=None self-initializes on first rebalance and stays reversible
        legacy_day = await plan_repo.get_plan_day(profile.person_id, today)
        assert legacy_day is not None
        stripped_items: list[MealPlanItem] = []
        for it in legacy_day.items:
            if it.status != PlanItemStatus.PLANNED:
                continue
            raw_ings = json.loads(it.ingredients_json)
            for raw in raw_ings:
                raw["base_grams"] = None
            stripped_items.append(
                it.model_copy(update={"ingredients_json": json.dumps(raw_ings)})
            )
        await plan_repo.replace_plan_items_batch(stripped_items)

        await meal_repo.create_meal_log(
            MealLog(
                log_id="accidental_extra_legacy",
                person_id=profile.person_id,
                log_date=today,
                meal_slot="Colazione",
                status=MealStatus.CONFIRMED,
                total_macros=Macros(
                    kcal=500.0, protein_g=15.0, carbs_g=55.0, fat_g=22.0, fiber_g=3.0
                ),
                items=[],
            )
        )
        legacy_down = await rebalancer.rebalance_intraday(
            profile,
            target_date=today,
            daily_targets=daily_targets,
            allow_llm_swap=False,
        )
        for it in legacy_down.updated_items:
            assert all(
                raw["base_grams"] is not None
                for raw in json.loads(it.ingredients_json)
            )

        await meal_repo.soft_delete_meal(profile.person_id, "accidental_extra_legacy")
        legacy_restored = await rebalancer.rebalance_intraday(
            profile,
            target_date=today,
            daily_targets=daily_targets,
            allow_llm_swap=False,
        )
        for it in legacy_restored.updated_items:
            restored_ings = [
                (raw["name"], raw["grams"], raw["base_grams"])
                for raw in json.loads(it.ingredients_json)
            ]
            expected_kcal, expected_ings = baseline_snapshot[it.meal_slot]
            # Legacy self-initialization anchored base_grams to the pre-rebalance grams
            assert [b for _, _, b in restored_ings] == [
                g for _, g, _ in expected_ings
            ]
            assert it.macros.kcal == pytest.approx(expected_kcal, abs=10.0)
        assert sum(it.macros.kcal for it in legacy_restored.updated_items) == pytest.approx(
            baseline_total_kcal, abs=10.0
        )
    finally:
        await client._session.close()


async def test_rebalancer_expired_slot_exclusion_and_budget_reached_mode(
    ctx: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify Rule 1/2/3 slot expiry exclusion and budget_reached (<100 kcal / <=5%) with 0 DB writes."""
    profile: PersonProfile = ctx["profile"]
    plan_repo: MealPlanRepository = ctx["plan_repo"]
    meal_repo: MealRepository = ctx["meal_repo"]
    resolver: FoodResolver = ctx["resolver"]
    today = date(2026, 6, 16)
    daily_targets = TargetResult(
        target_kcal=2200.0,
        protein_g=150.0,
        carbs_g=240.0,
        fat_g=70.0,
        fiber_g=31.0,
        mode=TargetMode.PHYSIOLOGY,
    )

    client = ScriptedLLMClient([_safe_day_skeletons().model_dump_json()])
    try:
        planner = MealPlannerService(
            plan_repo=plan_repo,
            meal_repo=meal_repo,
            preference_engine=ctx["pref_engine"],
            resolver=resolver,
            llm_client_getter=lambda _p: client,
        )
        rebalancer = MealRebalancerService(
            plan_repo=plan_repo,
            meal_repo=meal_repo,
            resolver=resolver,
            planner_service=planner,
        )

        await planner.generate_meal_plan(
            profile,
            start_date=today,
            daily_targets=daily_targets,
            options=PlanGenerationOptions(num_days=1),
            reference_today=today,
        )

        # 1. Rule 1: Logging Pranzo while Colazione is unlogged expires Colazione even with now_time=None
        await meal_repo.create_meal_log(
            MealLog(
                log_id="lunch_only",
                person_id=profile.person_id,
                log_date=today,
                meal_slot="Pranzo",
                status=MealStatus.CONFIRMED,
                total_macros=Macros(kcal=750.0, protein_g=50.0, carbs_g=85.0, fat_g=22.0, fiber_g=9.0),
                items=[],
            )
        )
        res_rule1 = await rebalancer.rebalance_intraday(
            profile,
            target_date=today,
            daily_targets=daily_targets,
            allow_llm_swap=False,
            now_time=None,
        )
        assert res_rule1.mode == "intraday_rescale"
        assert [it.meal_slot for it in res_rule1.updated_items] == ["Spuntino", "Cena"]

        # 2. Rule 2 & Rule 3: At 23:55 with profile.meal_slots=[] fallback, Spuntino expires while Cena stays active
        empty_slots_profile = profile.model_copy(update={"meal_slots": []})
        res_late = await rebalancer.rebalance_intraday(
            empty_slots_profile,
            target_date=today,
            daily_targets=daily_targets,
            allow_llm_swap=False,
            now_time=time(23, 55),
        )
        assert res_late.mode == "intraday_rescale"
        assert [it.meal_slot for it in res_late.updated_items] == ["Cena"]

        # Snapshot DB state before testing budget_reached (must remain 100% untouched!)
        before_day = await plan_repo.get_plan_day(profile.person_id, today)
        assert before_day is not None
        before_items = [it.model_dump(mode="json") for it in before_day.items]

        batch_writes = 0
        orig_batch = plan_repo.replace_plan_items_batch

        async def _spy_batch(items: Any) -> None:
            nonlocal batch_writes
            batch_writes += 1
            await orig_batch(items)

        monkeypatch.setattr(plan_repo, "replace_plan_items_batch", _spy_batch)

        # 3a. Budget reached via <= 5% threshold when >= 100 kcal (2600 target -> 5% = 130; 120 kcal left)
        await meal_repo.create_meal_log(
            MealLog(
                log_id="big_feast",
                person_id=profile.person_id,
                log_date=today,
                meal_slot="Spuntino",
                status=MealStatus.CONFIRMED,
                total_macros=Macros(kcal=1730.0, protein_g=90.0, carbs_g=160.0, fat_g=60.0, fiber_g=10.0),
                items=[],
            )
        )
        # Total consumed = 750 + 1730 = 2480 kcal -> 120 kcal remaining on 2600 kcal target (<= 5% = 130)
        high_target = daily_targets.model_copy(update={"target_kcal": 2600.0})
        res_pct = await rebalancer.rebalance_intraday(
            profile,
            target_date=today,
            daily_targets=high_target,
            allow_llm_swap=True,
        )
        assert res_pct.mode == "budget_reached"
        assert res_pct.updated_items == []
        assert res_pct.updated_days == []
        assert res_pct.safety_warnings == ["over_budget_suggest_multiday"]
        assert "120" in res_pct.summary_message
        assert batch_writes == 0

        # 3b. Budget reached via < 100 kcal threshold even when > 5% (1600 target -> 5% = 80; 90 kcal left)
        await meal_repo.soft_delete_meal(profile.person_id, "big_feast")
        await meal_repo.create_meal_log(
            MealLog(
                log_id="medium_feast",
                person_id=profile.person_id,
                log_date=today,
                meal_slot="Spuntino",
                status=MealStatus.CONFIRMED,
                total_macros=Macros(kcal=760.0, protein_g=40.0, carbs_g=70.0, fat_g=25.0, fiber_g=5.0),
                items=[],
            )
        )
        # Total consumed = 750 + 760 = 1510 kcal -> 90 kcal remaining on 1600 kcal target (> 5%=80, < 100)
        low_target = daily_targets.model_copy(update={"target_kcal": 1600.0})
        res_abs = await rebalancer.rebalance_intraday(
            profile,
            target_date=today,
            daily_targets=low_target,
            allow_llm_swap=True,
        )
        assert res_abs.mode == "budget_reached"
        assert res_abs.updated_items == []
        assert res_abs.safety_warnings == ["over_budget_suggest_multiday"]
        assert "90" in res_abs.summary_message
        assert batch_writes == 0

        # 3c. Negative remaining (over budget) clamps summary kcal at 0 and writes nothing
        over_target = daily_targets.model_copy(update={"target_kcal": 1400.0})
        res_over = await rebalancer.rebalance_intraday(
            profile,
            target_date=today,
            daily_targets=over_target,
            allow_llm_swap=True,
        )
        assert res_over.mode == "budget_reached"
        assert res_over.remaining_before.kcal == 0.0
        assert "0" in res_over.summary_message
        assert batch_writes == 0

        after_day = await plan_repo.get_plan_day(profile.person_id, today)
        assert after_day is not None
        assert [it.model_dump(mode="json") for it in after_day.items] == before_items
    finally:
        await client._session.close()


async def test_planner_promotion_preserves_scaled_sugars_g(
    ctx: dict[str, Any],
) -> None:
    """Verify promote_plan_meal and log_suggestion_as_meal scale and persist sugars_g accurately."""
    profile: PersonProfile = ctx["profile"]
    plan_repo: MealPlanRepository = ctx["plan_repo"]
    meal_repo: MealRepository = ctx["meal_repo"]
    today = date(2026, 6, 17)

    planner = MealPlannerService(
        plan_repo=plan_repo,
        meal_repo=meal_repo,
        preference_engine=ctx["pref_engine"],
        resolver=ctx["resolver"],
        llm_client_getter=lambda _p: None,
    )

    ingredients = [
        PlannedIngredient(
            food_id="seed_banana",
            name="Banana",
            grams=100.0,
            base_grams=100.0,
            preparation_state=PreparationState.READY_TO_EAT,
            role=IngredientRole.PRODUCE_FIXED,
            macros=Macros(
                kcal=89.0, protein_g=1.1, carbs_g=22.8, fat_g=0.3, fiber_g=2.6, sugars_g=12.2
            ),
        ),
        PlannedIngredient(
            food_id="seed_chicken_breast_raw",
            name="Petto di pollo",
            grams=150.0,
            base_grams=150.0,
            preparation_state=PreparationState.RAW,
            role=IngredientRole.PROTEIN_ANCHOR,
            macros=Macros(
                kcal=165.0, protein_g=34.7, carbs_g=0.0, fat_g=2.9, fiber_g=0.0, sugars_g=0.0
            ),
        ),
        PlannedIngredient(
            food_id=None,
            name="Legacy Oil",
            grams=10.0,
            base_grams=10.0,
            preparation_state=PreparationState.READY_TO_EAT,
            role=IngredientRole.FAT_ANCHOR,
            macros=Macros(
                kcal=88.4, protein_g=0.0, carbs_g=0.0, fat_g=9.8, fiber_g=None, sugars_g=None
            ),
        ),
    ]

    # 1. promote_plan_meal scales sugars_g by actual_scale=1.5 and persists to SQLite
    plan_item = MealPlanItem(
        plan_item_id="pitem_sugar_test",
        plan_day_id="pday_sugar_test",
        meal_slot="Spuntino",
        title="Banana e Pollo",
        ingredients_json=json.dumps([ing.model_dump(mode="json") for ing in ingredients]),
        macros=Macros(
            kcal=342.4, protein_g=35.8, carbs_g=22.8, fat_g=13.0, fiber_g=2.6, sugars_g=12.2
        ),
    )

    await plan_repo.save_plan(
        MealPlan(
            plan_id="plan_sugar_test",
            person_id=profile.person_id,
            start_date=today,
            end_date=today,
            days=[
                MealPlanDay(
                    plan_day_id="pday_sugar_test",
                    plan_id="plan_sugar_test",
                    plan_date=today,
                    target_macros=Macros(
                        kcal=2000.0, protein_g=140.0, carbs_g=220.0, fat_g=65.0, fiber_g=28.0
                    ),
                    items=[plan_item],
                )
            ],
        )
    )

    promoted = await planner.promote_plan_meal(
        profile, "pitem_sugar_test", actual_scale=1.5
    )
    assert promoted.total_macros.sugars_g == pytest.approx(18.3, abs=0.1)
    by_name = {i.display_name: i for i in promoted.items}
    assert by_name["Banana"].macros.sugars_g == pytest.approx(18.3, abs=0.1)
    assert by_name["Petto di pollo"].macros.sugars_g == 0.0
    assert by_name["Legacy Oil"].macros.sugars_g is None

    reloaded = await meal_repo.get_meal_log(promoted.log_id)
    assert reloaded is not None
    assert reloaded.total_macros.sugars_g == pytest.approx(18.3, abs=0.1)

    # 2. log_suggestion_as_meal scales sugars_g by actual_scale=0.5 and preserves None when all untracked
    suggestion = MealSuggestion(
        title="Banana Snack",
        meal_slot="Spuntino",
        ingredients=ingredients,
        macros=Macros(
            kcal=342.4, protein_g=35.8, carbs_g=22.8, fat_g=13.0, fiber_g=2.6, sugars_g=12.2
        ),
    )
    logged_sugg = await planner.log_suggestion_as_meal(
        profile, suggestion, log_date=today, actual_scale=0.5
    )
    assert logged_sugg.total_macros.sugars_g == pytest.approx(6.1, abs=0.1)
    assert next(i for i in logged_sugg.items if i.display_name == "Banana").macros.sugars_g == pytest.approx(6.1, abs=0.1)
    assert next(i for i in logged_sugg.items if i.display_name == "Legacy Oil").macros.sugars_g is None

    untracked_sugg = MealSuggestion(
        title="Untracked Oil",
        meal_slot="Cena",
        ingredients=[ingredients[2]],
        macros=ingredients[2].macros,
    )
    logged_untracked = await planner.log_suggestion_as_meal(
        profile, untracked_sugg, log_date=today, actual_scale=1.0
    )
    assert logged_untracked.total_macros.sugars_g is None
