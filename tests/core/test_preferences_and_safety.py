"""Pure-Python tests for two-tier Preferences, Feedback, and Zero-Trust Hard Constraints."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from custom_components.ha_calories_buddy.core.models import (
    EffectiveFood,
    FoodItem,
    FoodSource,
    IngredientRole,
    LabelStandard,
    Macros,
    MealFeedbackRating,
    MealLog,
    MealLogItem,
    MealPlan,
    MealPlanDay,
    MealPlanItem,
    MealStatus,
    PersonProfile,
    PlannedIngredient,
    PreferenceScope,
    PreferenceStance,
    PreparationState,
)
from custom_components.ha_calories_buddy.core.planner.preferences import (
    PreferenceContext,
    PreferenceEngine,
    _compile_banned_regex,
)
from custom_components.ha_calories_buddy.core.planner.shopping import (
    ShoppingListService,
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
from custom_components.ha_calories_buddy.core.storage.shopping_repo import (
    ShoppingRepository,
)


@pytest.fixture
async def db(tmp_path: Path) -> Database:
    """Provide an initialized temporary SQLite database."""
    database = Database(tmp_path / "prefs.db")
    await database.initialize()
    yield database
    await database.close()


def _person(person_id: str, name: str, **kwargs: object) -> PersonProfile:
    return PersonProfile(
        person_id=person_id,
        config_entry_id=f"ce_{person_id}",
        display_name=name,
        **kwargs,  # type: ignore[arg-type]
    )


async def test_preference_repo_two_tier_crud_isolation_and_feedback(db: Database) -> None:
    """Verify Global vs Person CRUD, ownership isolation, and recipe feedback."""
    profile_repo = ProfileRepository(db)
    pref_repo = PreferenceRepository(db)
    meal_repo = MealRepository(db)

    alice = _person("p_alice", "Alice", dietary_regime="omnivore")
    bob = _person("p_bob", "Bob", dietary_regime="omnivore")
    await profile_repo.upsert_person(alice)
    await profile_repo.upsert_person(bob)

    # Global household dislike vs Alice person override LOVE
    g_pref = await pref_repo.upsert_preference(
        scope=PreferenceScope.GLOBAL,
        target_type="ingredient",
        target_value="Coriander",
        stance=PreferenceStance.DISLIKE,
        notes="Household default",
    )
    a_override = await pref_repo.upsert_preference(
        scope=PreferenceScope.PERSON,
        person_id="p_alice",
        target_type="ingredient",
        target_value="Coriander",
        stance=PreferenceStance.LOVE,
        notes="Alice loves it",
    )
    # Re-upsert deduplicates on target instead of creating duplicates
    await pref_repo.upsert_preference(
        scope=PreferenceScope.GLOBAL,
        target_type="ingredient",
        target_value="Peanuts",
        stance=PreferenceStance.ALLERGY,
    )
    await pref_repo.upsert_preference(
        scope=PreferenceScope.GLOBAL,
        target_type="ingredient",
        target_value="peanuts",
        stance=PreferenceStance.ALLERGY,
        notes="Strict household peanut ban",
    )
    global_only = await pref_repo.list_preferences(include_global=True)
    assert len([p for p in global_only if p.target_value.lower() == "peanuts"]) == 1

    # Bob cannot delete Alice's personal preference; Alice can
    assert await pref_repo.delete_preference(a_override.pref_id, person_id="p_bob") is False
    assert await pref_repo.delete_preference(a_override.pref_id, person_id="p_alice") is True
    await pref_repo.upsert_preference(
        scope=PreferenceScope.PERSON,
        person_id="p_alice",
        target_type="ingredient",
        target_value="Coriander",
        stance=PreferenceStance.LOVE,
    )

    # Feedback upsert with signature collision + ownership check
    fb1 = await pref_repo.upsert_feedback(
        person_id="p_alice",
        title="Pollo e Riso Basmati!",
        rating=MealFeedbackRating.LIKE,
    )
    fb2 = await pref_repo.upsert_feedback(
        person_id="p_alice",
        title="pollo e riso basmati",
        rating=MealFeedbackRating.NEVER_SUGGEST,
        notes="Tired of it",
    )
    assert fb1.feedback_id == fb2.feedback_id
    assert fb2.rating == MealFeedbackRating.NEVER_SUGGEST

    # Frequent foods + recent logs feed PreferenceEngine
    await meal_repo.create_meal_log(
        MealLog(
            log_id="log_a1",
            person_id="p_alice",
            log_date=date.today(),
            meal_slot="Lunch",
            logged_at=datetime.now(UTC),
            status=MealStatus.CONFIRMED,
            raw_input_text="Oats with berries",
            total_macros=Macros(kcal=350, protein_g=14, carbs_g=55, fat_g=7),
            items=[
                MealLogItem(
                    item_id="i1",
                    log_id="log_a1",
                    food_id=None,
                    display_name="Rolled Oats",
                    brand="Quaker",
                    input_quantity=80,
                    input_unit="g",
                    input_state=PreparationState.RAW,
                    resolved_grams_ref=80,
                    macros=Macros(kcal=300, protein_g=11, carbs_g=47, fat_g=6),
                )
            ],
        )
    )

    engine = PreferenceEngine(pref_repo, meal_repo)
    alice_ctx = await engine.build_context(alice)
    bob_ctx = await engine.build_context(bob)

    assert "Coriander" in alice_ctx.liked_items
    assert "Coriander" not in alice_ctx.disliked_items
    assert "Coriander" in bob_ctx.disliked_items
    assert "peanuts" in {t.lower() for t in bob_ctx.hard_constraints}
    # Cold-start guard: single-day food appears in eaten_today_foods, NOT top_frequent_foods
    assert "Rolled Oats" in alice_ctx.eaten_today_foods
    assert not alice_ctx.top_frequent_foods
    assert not bob_ctx.top_frequent_foods

    # Logging the same food across 2 earlier distinct days (3 distinct days total) promotes it
    for day_offset, lid in ((1, "log_a2"), (2, "log_a3")):
        await meal_repo.create_meal_log(
            MealLog(
                log_id=lid,
                person_id="p_alice",
                log_date=date.today() - timedelta(days=day_offset),
                meal_slot="Breakfast",
                logged_at=datetime.now(UTC) - timedelta(days=day_offset),
                status=MealStatus.CONFIRMED,
                raw_input_text="Oats",
                total_macros=Macros(kcal=300, protein_g=11, carbs_g=47, fat_g=6),
                items=[
                    MealLogItem(
                        item_id=f"item_{lid}",
                        log_id=lid,
                        food_id=None,
                        display_name="Rolled Oats",
                        brand="Quaker",
                        input_quantity=80,
                        input_unit="g",
                        input_state=PreparationState.RAW,
                        resolved_grams_ref=80,
                        macros=Macros(kcal=300, protein_g=11, carbs_g=47, fat_g=6),
                    )
                ],
            )
        )
    alice_ctx_multi = await engine.build_context(alice)
    assert any("Rolled Oats" in f for f in alice_ctx_multi.top_frequent_foods)

    eaten_names, _ = await meal_repo.get_eaten_today_foods("p_alice", date.today())
    assert "Rolled Oats" in eaten_names

    assert "pollo e riso basmati" in {t.lower() for t in alice_ctx.never_suggest_titles}
    assert await pref_repo.delete_feedback("p_bob", fb2.feedback_id) is False
    assert await pref_repo.delete_feedback("p_alice", fb2.feedback_id) is True
    assert await pref_repo.delete_preference(g_pref.pref_id) is True


async def test_zero_trust_hard_constraints_allergens_and_regimes(db: Database) -> None:
    """Adversarially verify allergens, bilingual synonyms, word boundaries, and regimes."""
    profile_repo = ProfileRepository(db)
    pref_repo = PreferenceRepository(db)
    meal_repo = MealRepository(db)
    engine = PreferenceEngine(pref_repo, meal_repo)

    # 1. Gluten + Lactose + Peanuts allergic profile
    allergic = _person(
        "p_allergic",
        "Sensitive",
        allergies=["arachidi", "crostacei"],
        intolerances=["glutine", "lattosio"],
        blacklist=["coriandolo"],
    )
    await profile_repo.upsert_person(allergic)
    ctx = await engine.build_context(allergic)

    # Bilingual allergen / intolerance detection
    assert engine.check_hard_constraints(
        title="Toast con burro di arachidi",
        ingredient_names=["Pane integrale", "Burro di arachidi"],
        context=ctx,
    )
    assert engine.check_hard_constraints(
        title="Spaghetti aglio e olio",
        ingredient_names=["Spaghetti di semola", "Olio EVO"],
        context=ctx,
    )
    assert engine.check_hard_constraints(
        title="Risotto con gamberi e mozzarella",
        ingredient_names=["Riso", "Gamberi", "Mozzarella"],
        context=ctx,
    )
    # Clean dish passes with 0 violations (and false-positive 'nocera' must not match 'noci')
    clean = engine.check_hard_constraints(
        title="Pollo arrosto stile Nocera con patate",
        ingredient_names=["Petto di pollo", "Patate", "Olio extravergine"],
        context=ctx,
    )
    assert clean == []

    # 2. Vegan & Vegetarian & Pescatarian regime checks (including resolved food category)
    vegan = _person("p_vegan", "Vegan", dietary_regime="vegan")
    await profile_repo.upsert_person(vegan)
    v_ctx = await engine.build_context(vegan)

    poultry_food = EffectiveFood(
        food_id="seed_chicken",
        name="Chicken Breast",
        name_it="Petto di Pollo",
        normalized_name="chicken breast",
        category="poultry",
        preparation_state=PreparationState.RAW,
        macros_per_100g=Macros(kcal=110, protein_g=23, carbs_g=0, fat_g=2),
        label_standard=LabelStandard.EU,
        yield_factor=0.75,
        source=FoodSource.SEED,
        verified=True,
        atwater_warning=False,
    )
    dairy_food = EffectiveFood(
        food_id="seed_milk",
        name="Whole Milk",
        normalized_name="whole milk",
        category="dairy",
        preparation_state=PreparationState.READY_TO_EAT,
        macros_per_100g=Macros(kcal=64, protein_g=3.3, carbs_g=4.9, fat_g=3.6),
        label_standard=LabelStandard.EU,
        yield_factor=1.0,
        source=FoodSource.SEED,
        verified=True,
        atwater_warning=False,
    )
    lentil_food = EffectiveFood(
        food_id="seed_lentils",
        name="Lentils",
        normalized_name="lentils",
        category="legumes",
        preparation_state=PreparationState.COOKED,
        macros_per_100g=Macros(kcal=116, protein_g=9, carbs_g=16, fat_g=0.4, fiber_g=7.9),
        label_standard=LabelStandard.EU,
        yield_factor=2.6,
        source=FoodSource.SEED,
        verified=True,
        atwater_warning=False,
    )

    assert engine.check_hard_constraints(
        title="Bowl proteica",
        ingredient_names=["Pollo", "Riso"],
        resolved_foods=[poultry_food, None],
        context=v_ctx,
    )
    assert engine.check_hard_constraints(
        title="Porridge",
        ingredient_names=["Avena", "Milk"],
        resolved_foods=[None, dairy_food],
        context=v_ctx,
    )
    assert (
        engine.check_hard_constraints(
            title="Curry di lenticchie e riso basmati",
            ingredient_names=["Lenticchie cotte", "Riso basmati"],
            resolved_foods=[lentil_food, None],
            context=v_ctx,
        )
        == []
    )

    pescatarian = _person("p_pesca", "Pesca", dietary_regime="pescatarian")
    await profile_repo.upsert_person(pescatarian)
    p_ctx = await engine.build_context(pescatarian)
    fish_food = EffectiveFood(
        food_id="seed_salmon",
        name="Fresh Salmon",
        normalized_name="fresh salmon",
        category="fish",
        preparation_state=PreparationState.RAW,
        macros_per_100g=Macros(kcal=182, protein_g=20, carbs_g=0, fat_g=11.3),
        label_standard=LabelStandard.EU,
        yield_factor=0.82,
        source=FoodSource.SEED,
        verified=True,
        atwater_warning=False,
    )
    assert (
        engine.check_hard_constraints(
            title="Salmone al forno con verdure",
            ingredient_names=["Salmone fresco", "Zucchine"],
            resolved_foods=[fish_food, None],
            context=p_ctx,
        )
        == []
    )
    assert engine.check_hard_constraints(
        title="Tagliata di manzo",
        ingredient_names=["Manzo"],
        context=p_ctx,
    )


def test_precompiled_regex_word_boundaries_multi_allergen_and_check_raw_false() -> None:
    """Verify precompiled regex cache, word-boundary safety, multi-allergen matching, and check_raw=False."""
    assert _compile_banned_regex(()) is None
    assert _compile_banned_regex(("",)) is None

    _compile_banned_regex.cache_clear()
    ctx = PreferenceContext(
        person_id="p_multi",
        banned_keywords=["noce", "noci", "arachidi", "gamberi", "egg", "egg white"],
        banned_categories=["dairy"],
        never_suggest_titles=["Pollo alla piastra"],
    )

    # Word-boundary safety: 'nocera' and 'panoce' must not trigger 'noce'
    assert (
        PreferenceEngine.check_hard_constraints(
            title="Pollo stile Nocera e panoce dorato",
            ingredient_names=["Salsa Nocera", "Patate"],
            context=ctx,
        )
        == []
    )
    # Exact standalone 'noce' does match, and multi-allergen title preserves distinct order
    multi_title_violations = PreferenceEngine.check_hard_constraints(
        title="Insalata con noce, arachidi e gamberi più arachidi",
        ingredient_names=["Egg white strapazzato", "Noci tritate"],
        context=ctx,
    )
    assert multi_title_violations == [
        "title_matches_forbidden:noce",
        "title_matches_forbidden:arachidi",
        "title_matches_forbidden:gamberi",
        "ingredient:Egg white strapazzato->forbidden:egg white",
        "ingredient:Noci tritate->forbidden:noci",
    ]
    assert _compile_banned_regex.cache_info().hits >= 1

    # check_raw=False skips never_suggest, title, and ingredient_names while checking resolved_foods
    dairy_food = EffectiveFood(
        food_id="f_milk",
        name="Latte con arachidi",
        normalized_name="latte con arachidi",
        category="dairy",
        preparation_state=PreparationState.READY_TO_EAT,
        macros_per_100g=Macros(kcal=64, protein_g=3.3, carbs_g=4.9, fat_g=3.6),
        label_standard=LabelStandard.EU,
        yield_factor=1.0,
        source=FoodSource.SEED,
        verified=True,
        atwater_warning=False,
    )
    raw_skipped = PreferenceEngine.check_hard_constraints(
        title="Pollo alla piastra con gamberi",
        ingredient_names=["Arachidi"],
        resolved_foods=[dairy_food],
        context=ctx,
        check_raw=False,
    )
    assert raw_skipped == [
        "category:Latte con arachidi(dairy)->forbidden_regime",
        "food:Latte con arachidi->forbidden:arachidi",
    ]
    assert (
        PreferenceEngine.check_hard_constraints(
            title="Pollo alla piastra con gamberi",
            ingredient_names=["Arachidi"],
            resolved_foods=[],
            context=ctx,
            check_raw=False,
        )
        == []
    )


async def test_list_preferred_brands_lightweight_and_shopping_batch_paths(
    db: Database,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify list_preferred_brands skips meal/feedback queries and shopping uses lightweight batch paths."""
    import json

    profile_repo = ProfileRepository(db)
    pref_repo = PreferenceRepository(db)
    meal_repo = MealRepository(db)
    food_repo = FoodRepository(db)
    plan_repo = MealPlanRepository(db)
    shopping_repo = ShoppingRepository(db)

    alice = _person("p_alice_brand", "Alice", language="it")
    await profile_repo.upsert_person(alice)

    # Global preferred brands: Scotti (kept) and Barilla (overridden to DISLIKE by Alice)
    await pref_repo.upsert_preference(
        scope=PreferenceScope.GLOBAL,
        target_type="brand",
        target_value="Scotti",
        stance=PreferenceStance.PREFERRED_BRAND,
        notes="riso basmati",
    )
    await pref_repo.upsert_preference(
        scope=PreferenceScope.GLOBAL,
        target_type="brand",
        target_value="Barilla",
        stance=PreferenceStance.PREFERRED_BRAND,
        notes="pasta",
    )
    await pref_repo.upsert_preference(
        scope=PreferenceScope.PERSON,
        person_id=alice.person_id,
        target_type="brand",
        target_value="Barilla",
        stance=PreferenceStance.DISLIKE,
        notes="Prefer De Cecco",
    )
    await pref_repo.upsert_preference(
        scope=PreferenceScope.PERSON,
        person_id=alice.person_id,
        target_type="brand",
        target_value="De Cecco",
        stance=PreferenceStance.PREFERRED_BRAND,
        notes="pasta",
    )

    engine = PreferenceEngine(pref_repo, meal_repo)

    async def _forbid_call(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("Heavy query method should not be invoked on lightweight path")

    # Ensure list_preferred_brands never touches meal_repo or list_feedback
    monkeypatch.setattr(meal_repo, "get_top_frequent_foods", _forbid_call)
    monkeypatch.setattr(meal_repo, "get_recent_meal_titles", _forbid_call)
    monkeypatch.setattr(meal_repo, "get_eaten_today_foods", _forbid_call)
    monkeypatch.setattr(pref_repo, "list_feedback", _forbid_call)

    brands = await engine.list_preferred_brands(alice)
    brand_values = {entry.target_value for entry in brands}
    assert brand_values == {"Scotti", "De Cecco"}

    # Verify ShoppingListService.generate_draft uses lightweight repo & batch food APIs
    await food_repo.upsert_global_food(
        FoodItem(
            food_id="f_rice_shop",
            name="Basmati Rice",
            name_it="Riso Basmati",
            normalized_name="riso basmati",
            category="rice",
            preparation_state=PreparationState.RAW,
            macros_per_100g=Macros(kcal=350, protein_g=8, carbs_g=77, fat_g=0.8),
            label_standard=LabelStandard.EU,
            yield_factor=2.5,
            source=FoodSource.SEED,
            verified=True,
        )
    )
    today = date(2026, 11, 26)
    await plan_repo.save_plan(
        MealPlan(
            plan_id="plan_shop_batch",
            person_id=alice.person_id,
            start_date=today,
            end_date=today,
            days=[
                MealPlanDay(
                    plan_day_id="day_shop_0",
                    plan_id="plan_shop_batch",
                    plan_date=today,
                    target_macros=Macros(kcal=1800, protein_g=120, carbs_g=200, fat_g=55),
                    items=[
                        MealPlanItem(
                            plan_item_id="item_shop_0",
                            plan_day_id="day_shop_0",
                            meal_slot="Pranzo",
                            title="Riso semplice",
                            recipe_json=json.dumps({"steps": ["Large recipe payload"]}),
                            ingredients_json=json.dumps(
                                [
                                    PlannedIngredient(
                                        food_id="f_rice_shop",
                                        name="Riso Basmati",
                                        grams=100.0,
                                        preparation_state=PreparationState.RAW,
                                        role=IngredientRole.CARB_ANCHOR,
                                        macros=Macros(kcal=350, protein_g=8, carbs_g=77, fat_g=0.8),
                                    ).model_dump(mode="json")
                                ]
                            ),
                            macros=Macros(kcal=350, protein_g=8, carbs_g=77, fat_g=0.8),
                        )
                    ],
                )
            ],
        )
    )

    monkeypatch.setattr(engine, "build_context", _forbid_call)
    monkeypatch.setattr(plan_repo, "get_active_plan", _forbid_call)
    monkeypatch.setattr(food_repo, "get_effective_food", _forbid_call)

    include_recipe_flags: list[bool] = []
    orig_get_items = plan_repo.get_plan_items_for_range

    async def _spy_get_items(*args: object, **kwargs: object) -> object:
        include_recipe_flags.append(bool(kwargs.get("include_recipe_json", True)))
        return await orig_get_items(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(plan_repo, "get_plan_items_for_range", _spy_get_items)

    shopping_svc = ShoppingListService(
        plan_repo=plan_repo,
        meal_repo=meal_repo,
        food_repo=food_repo,
        shopping_repo=shopping_repo,
        preference_engine=engine,
    )
    draft = await shopping_svc.generate_draft(alice, [alice], today, today)
    assert draft.plan_id == "plan_shop_batch"
    assert include_recipe_flags == [False]
    assert len(draft.items) == 1
    assert draft.items[0].brand == "Scotti"
    assert draft.items[0].quantity == 100.0


async def test_build_context_dedup_with_preloaded_entries_and_feedbacks(
    db: Database,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify build_context skips duplicate preference/feedback queries when preloaded."""
    profile_repo = ProfileRepository(db)
    pref_repo = PreferenceRepository(db)
    meal_repo = MealRepository(db)

    today = date(2026, 11, 26)
    alice = _person(
        "p_alice_dedup",
        "Alice",
        allergies=["peanuts"],
        dietary_regime="omnivore",
    )
    await profile_repo.upsert_person(alice)

    await pref_repo.upsert_preference(
        scope=PreferenceScope.GLOBAL,
        target_type="ingredient",
        target_value="Cilantro",
        stance=PreferenceStance.DISLIKE,
    )
    await pref_repo.upsert_preference(
        scope=PreferenceScope.PERSON,
        person_id=alice.person_id,
        target_type="ingredient",
        target_value="Salmon",
        stance=PreferenceStance.LOVE,
    )
    await pref_repo.upsert_preference(
        scope=PreferenceScope.PERSON,
        person_id=alice.person_id,
        target_type="brand",
        target_value="De Cecco",
        stance=PreferenceStance.PREFERRED_BRAND,
    )
    await pref_repo.upsert_feedback(
        person_id=alice.person_id,
        title="Grilled Salmon Bowl",
        rating=MealFeedbackRating.LIKE,
    )
    await pref_repo.upsert_feedback(
        person_id=alice.person_id,
        title="Liver Stew",
        rating=MealFeedbackRating.NEVER_SUGGEST,
    )
    await meal_repo.create_meal_log(
        MealLog(
            log_id="log_dedup_1",
            person_id=alice.person_id,
            log_date=today,
            meal_slot="Lunch",
            logged_at=datetime.now(UTC),
            status=MealStatus.CONFIRMED,
            raw_input_text="Chicken and rice",
            total_macros=Macros(kcal=550, protein_g=45, carbs_g=60, fat_g=12),
            items=[
                MealLogItem(
                    item_id="item_dedup_1",
                    log_id="log_dedup_1",
                    food_id=None,
                    display_name="Chicken Breast",
                    input_quantity=150,
                    input_unit="g",
                    input_state=PreparationState.RAW,
                    resolved_grams_ref=150,
                    macros=Macros(kcal=165, protein_g=34.5, carbs_g=0, fat_g=3),
                )
            ],
        )
    )

    engine = PreferenceEngine(pref_repo, meal_repo)
    baseline = await engine.build_context(alice, reference_date=today)

    preloaded_entries = await pref_repo.list_preferences(
        person_id=alice.person_id, include_global=True
    )
    preloaded_feedbacks = await pref_repo.list_feedback(alice.person_id)

    pref_calls = 0
    fb_calls = 0
    orig_list_prefs = pref_repo.list_preferences
    orig_list_fb = pref_repo.list_feedback

    async def _spy_list_prefs(*args: object, **kwargs: object) -> object:
        nonlocal pref_calls
        pref_calls += 1
        return await orig_list_prefs(*args, **kwargs)  # type: ignore[arg-type]

    async def _spy_list_fb(*args: object, **kwargs: object) -> object:
        nonlocal fb_calls
        fb_calls += 1
        return await orig_list_fb(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(pref_repo, "list_preferences", _spy_list_prefs)
    monkeypatch.setattr(pref_repo, "list_feedback", _spy_list_fb)

    # 1. Both preloaded -> 0 calls to list_preferences and list_feedback, identical context
    dedup = await engine.build_context(
        alice,
        reference_date=today,
        raw_entries=preloaded_entries,
        feedbacks=preloaded_feedbacks,
    )
    assert pref_calls == 0
    assert fb_calls == 0
    assert dedup == baseline

    # 2. Empty preloaded sequences still skip DB queries (must check `is None`, not truthiness)
    empty_ctx = await engine.build_context(
        alice,
        reference_date=today,
        raw_entries=(),
        feedbacks=(),
    )
    assert pref_calls == 0
    assert fb_calls == 0
    assert empty_ctx.effective_entries == []
    assert empty_ctx.liked_titles == []
    assert empty_ctx.never_suggest_titles == []
    assert "peanuts" in empty_ctx.hard_constraints
    assert "Chicken Breast" in empty_ctx.eaten_today_foods

    # 3. Partial preloading only queries the missing repository method
    only_entries_ctx = await engine.build_context(
        alice,
        reference_date=today,
        raw_entries=preloaded_entries,
    )
    assert pref_calls == 0
    assert fb_calls == 1
    assert only_entries_ctx == baseline

    only_feedbacks_ctx = await engine.build_context(
        alice,
        reference_date=today,
        feedbacks=preloaded_feedbacks,
    )
    assert pref_calls == 1
    assert fb_calls == 1
    assert only_feedbacks_ctx == baseline
