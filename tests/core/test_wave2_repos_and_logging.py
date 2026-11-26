"""Unit tests for Wave 2 storage repository optimizations and structured logging safety."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from custom_components.ha_calories_buddy.core.logging import get_logger, log_event
from custom_components.ha_calories_buddy.core.models import (
    ConfidenceLevel,
    FoodItem,
    FoodSource,
    HomemadeRecipe,
    Macros,
    MealLog,
    MealLogItem,
    MealStatus,
    PersonProfile,
    PreparationState,
    RecipeIngredient,
    ScheduledCalendarWorkout,
    ShoppingDraft,
    ShoppingDraftItem,
    TrainingDayOverride,
    WarningCode,
    WorkoutActivityType,
    WorkoutScheduleItem,
)
from custom_components.ha_calories_buddy.core.storage.database import Database
from custom_components.ha_calories_buddy.core.storage.food_repo import FoodRepository
from custom_components.ha_calories_buddy.core.storage.meal_repo import (
    MealRepository,
    compute_daily_totals_from_meals,
)
from custom_components.ha_calories_buddy.core.storage.profile_repo import ProfileRepository
from custom_components.ha_calories_buddy.core.storage.recipe_repo import (
    RecipeRepository,
    compute_recipe_breakdown,
)
from custom_components.ha_calories_buddy.core.storage.seeder import normalize_text
from custom_components.ha_calories_buddy.core.storage.shopping_repo import (
    ShoppingRepository,
)
from custom_components.ha_calories_buddy.core.storage.workout_repo import (
    WorkoutRepository,
)


@pytest.fixture
async def db(tmp_path: Path) -> AsyncIterator[Database]:
    """Provide an initialized temporary SQLite database with two test profiles."""
    database = Database(tmp_path / "wave2_repos.db")
    await database.initialize()
    profile_repo = ProfileRepository(database)
    await profile_repo.upsert_person(
        PersonProfile(
            person_id="p_alice",
            config_entry_id="entry_alice",
            display_name="Alice",
        )
    )
    await profile_repo.upsert_person(
        PersonProfile(
            person_id="p_bob",
            config_entry_id="entry_bob",
            display_name="Bob",
        )
    )
    yield database
    await database.close()


def _make_meal(
    *,
    log_id: str,
    person_id: str = "p_alice",
    log_date: date,
    meal_slot: str,
    status: MealStatus = MealStatus.CONFIRMED,
    macros: Macros,
    logged_at: datetime | None = None,
    items: list[MealLogItem] | None = None,
) -> MealLog:
    return MealLog(
        log_id=log_id,
        person_id=person_id,
        log_date=log_date,
        meal_slot=meal_slot,
        logged_at=logged_at or datetime(2026, 11, 26, 12, 0, tzinfo=UTC),
        status=status,
        total_macros=macros,
        items=items or [],
    )


async def test_daily_totals_parity_and_skips_items_hydration(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify get_daily_totals matches compute_daily_totals_from_meals without hydrating items."""
    meal_repo = MealRepository(db)
    day_with_fiber = date(2026, 11, 26)
    day_no_fiber = date(2026, 11, 25)
    empty_day = date(2026, 11, 24)

    meals_day1 = [
        _make_meal(
            log_id="m_bf_1",
            log_date=day_with_fiber,
            meal_slot="Breakfast",
            macros=Macros(kcal=320.4, protein_g=22.1, carbs_g=35.2, fat_g=9.3, fiber_g=None),
            logged_at=datetime(2026, 11, 26, 8, 0, tzinfo=UTC),
            items=[
                MealLogItem(
                    item_id="i_bf_1",
                    log_id="m_bf_1",
                    display_name="Greek Yogurt",
                    input_quantity=200.0,
                    input_unit="g",
                    input_state=PreparationState.READY_TO_EAT,
                    resolved_grams_ref=200.0,
                    macros=Macros(kcal=320.4, protein_g=22.1, carbs_g=35.2, fat_g=9.3),
                )
            ],
        ),
        _make_meal(
            log_id="m_ln_1",
            log_date=day_with_fiber,
            meal_slot="Lunch",
            macros=Macros(kcal=410.2, protein_g=35.4, carbs_g=42.6, fat_g=10.1, fiber_g=None),
            logged_at=datetime(2026, 11, 26, 12, 30, tzinfo=UTC),
        ),
        _make_meal(
            log_id="m_ln_2",
            log_date=day_with_fiber,
            meal_slot="Lunch",
            macros=Macros(kcal=189.9, protein_g=4.7, carbs_g=28.5, fat_g=6.4, fiber_g=5.3),
            logged_at=datetime(2026, 11, 26, 13, 0, tzinfo=UTC),
        ),
        _make_meal(
            log_id="m_sn_pending",
            log_date=day_with_fiber,
            meal_slot="Snack",
            status=MealStatus.PENDING_CONFIRMATION,
            macros=Macros(kcal=250.0, protein_g=10.0, carbs_g=30.0, fat_g=8.0, fiber_g=4.0),
            logged_at=datetime(2026, 11, 26, 16, 0, tzinfo=UTC),
        ),
        _make_meal(
            log_id="m_dn_deleted",
            log_date=day_with_fiber,
            meal_slot="Dinner",
            status=MealStatus.DELETED,
            macros=Macros(kcal=600.0, protein_g=40.0, carbs_g=50.0, fat_g=20.0, fiber_g=8.0),
            logged_at=datetime(2026, 11, 26, 20, 0, tzinfo=UTC),
        ),
    ]
    for meal in meals_day1:
        await meal_repo.create_meal_log(meal)

    meals_day2 = [
        _make_meal(
            log_id="m_d2_1",
            log_date=day_no_fiber,
            meal_slot="Lunch",
            macros=Macros(kcal=300.0, protein_g=25.0, carbs_g=30.0, fat_g=8.0, fiber_g=None),
        ),
        _make_meal(
            log_id="m_d2_2",
            log_date=day_no_fiber,
            meal_slot="Lunch",
            macros=Macros(kcal=150.0, protein_g=10.0, carbs_g=15.0, fat_g=5.0, fiber_g=None),
        ),
    ]
    for meal in meals_day2:
        await meal_repo.create_meal_log(meal)

    executed_sql: list[str] = []
    orig_fetch_all = db.fetch_all

    async def spy_fetch_all(query: str, params: tuple[Any, ...] = ()) -> list[Any]:
        executed_sql.append(query)
        return await orig_fetch_all(query, params)

    monkeypatch.setattr(db, "fetch_all", spy_fetch_all)

    db_totals_d1 = await meal_repo.get_daily_totals("p_alice", day_with_fiber)
    pure_totals_d1 = compute_daily_totals_from_meals(meals_day1, day_with_fiber)
    assert db_totals_d1 == pure_totals_d1
    assert db_totals_d1.confirmed_count == 3
    assert db_totals_d1.pending_count == 1
    assert db_totals_d1.consumed.kcal == 920.5
    assert db_totals_d1.consumed.fiber_g == 5.3
    assert db_totals_d1.by_slot["Breakfast"].fiber_g is None
    assert db_totals_d1.by_slot["Lunch"].kcal == 600.1
    assert db_totals_d1.by_slot["Lunch"].fiber_g == 5.3
    assert "Dinner" not in db_totals_d1.by_slot
    assert "Snack" not in db_totals_d1.by_slot

    db_totals_d2 = await meal_repo.get_daily_totals("p_alice", day_no_fiber)
    pure_totals_d2 = compute_daily_totals_from_meals(meals_day2, day_no_fiber)
    assert db_totals_d2 == pure_totals_d2
    assert db_totals_d2.consumed.fiber_g is None
    assert db_totals_d2.by_slot["Lunch"].fiber_g is None

    db_totals_empty = await meal_repo.get_daily_totals("p_alice", empty_day)
    assert db_totals_empty == compute_daily_totals_from_meals([], empty_day)
    assert db_totals_empty.confirmed_count == 0
    assert db_totals_empty.consumed.fiber_g is None

    # Confirm none of the get_daily_totals calls queried meal_log_items
    assert len(executed_sql) == 3
    assert all("meal_log_items" not in sql for sql in executed_sql)


async def test_confirm_meal_cross_person_and_deleted_isolation(db: Database) -> None:
    """Verify confirm_meal never mutates another person's or deleted meal_log_items."""
    meal_repo = MealRepository(db)
    today = date(2026, 11, 26)

    pending_meal = _make_meal(
        log_id="log_alice_pending",
        person_id="p_alice",
        log_date=today,
        meal_slot="Dinner",
        status=MealStatus.PENDING_CONFIRMATION,
        macros=Macros(kcal=500.0, protein_g=30.0, carbs_g=50.0, fat_g=18.0),
        items=[
            MealLogItem(
                item_id="item_alice_1",
                log_id="log_alice_pending",
                display_name="Homemade Lasagna",
                input_quantity=1.0,
                input_unit="serving",
                input_state=PreparationState.COOKED,
                resolved_grams_ref=280.0,
                macros=Macros(kcal=500.0, protein_g=30.0, carbs_g=50.0, fat_g=18.0),
                confidence=ConfidenceLevel.LOW,
                warning_code=WarningCode.LLM_ESTIMATED,
                warning_detail="Estimated portion",
            )
        ],
    )
    await meal_repo.create_meal_log(pending_meal)

    # Bob tries to confirm Alice's meal -> must return None and leave items untouched
    cross_res = await meal_repo.confirm_meal("p_bob", "log_alice_pending")
    assert cross_res is None

    still_pending = await meal_repo.get_meal_log("log_alice_pending")
    assert still_pending is not None
    assert still_pending.status == MealStatus.PENDING_CONFIRMATION
    assert len(still_pending.items) == 1
    assert still_pending.items[0].confidence == ConfidenceLevel.LOW
    assert still_pending.items[0].warning_code == WarningCode.LLM_ESTIMATED
    assert still_pending.items[0].warning_detail == "Estimated portion"

    # Nonexistent meal -> None
    assert await meal_repo.confirm_meal("p_alice", "does_not_exist") is None

    # Owner confirms successfully -> status and item confidence updated
    confirmed = await meal_repo.confirm_meal("p_alice", "log_alice_pending")
    assert confirmed is not None
    assert confirmed.status == MealStatus.CONFIRMED
    assert confirmed.items[0].confidence == ConfidenceLevel.HIGH
    assert confirmed.items[0].warning_code is None
    assert confirmed.items[0].warning_detail is None

    # Deleted meal cannot be confirmed and its items remain unchanged
    deleted_meal = _make_meal(
        log_id="log_alice_deleted",
        person_id="p_alice",
        log_date=today,
        meal_slot="Snack",
        status=MealStatus.DELETED,
        macros=Macros(kcal=120.0, protein_g=5.0, carbs_g=15.0, fat_g=4.0),
        items=[
            MealLogItem(
                item_id="item_alice_del",
                log_id="log_alice_deleted",
                display_name="Cookie",
                input_quantity=30.0,
                input_unit="g",
                input_state=PreparationState.READY_TO_EAT,
                resolved_grams_ref=30.0,
                macros=Macros(kcal=120.0, protein_g=5.0, carbs_g=15.0, fat_g=4.0),
                confidence=ConfidenceLevel.MEDIUM,
                warning_code=WarningCode.AMBIGUOUS_STATE,
                warning_detail="Brand unclear",
            )
        ],
    )
    await meal_repo.create_meal_log(deleted_meal)
    assert await meal_repo.confirm_meal("p_alice", "log_alice_deleted") is None
    after_del_confirm = await meal_repo.get_meal_log("log_alice_deleted")
    assert after_del_confirm is not None
    assert after_del_confirm.status == MealStatus.DELETED
    assert after_del_confirm.items[0].confidence == ConfidenceLevel.MEDIUM
    assert after_del_confirm.items[0].warning_code == WarningCode.AMBIGUOUS_STATE


async def test_get_top_frequent_foods_respects_lookback_window(db: Database) -> None:
    """Verify get_top_frequent_foods filters out meals older than lookback_days."""
    meal_repo = MealRepository(db)
    ref_date = date(2026, 11, 26)

    # Old meal: 200 days before ref_date (outside default 180-day window)
    old_date = ref_date - timedelta(days=200)
    await meal_repo.create_meal_log(
        _make_meal(
            log_id="log_old",
            log_date=old_date,
            meal_slot="Lunch",
            macros=Macros(kcal=300.0, protein_g=20.0, carbs_g=30.0, fat_g=10.0),
            items=[
                MealLogItem(
                    item_id="i_old_1",
                    log_id="log_old",
                    display_name="Ancient Oats",
                    input_quantity=80.0,
                    input_unit="g",
                    input_state=PreparationState.RAW,
                    resolved_grams_ref=80.0,
                    macros=Macros(kcal=300.0, protein_g=20.0, carbs_g=30.0, fat_g=10.0),
                )
            ],
        )
    )

    # Boundary meal: exactly 30 days before ref_date (included when lookback_days=30)
    boundary_date = ref_date - timedelta(days=30)
    await meal_repo.create_meal_log(
        _make_meal(
            log_id="log_boundary",
            log_date=boundary_date,
            meal_slot="Lunch",
            macros=Macros(kcal=350.0, protein_g=30.0, carbs_g=40.0, fat_g=6.0),
            items=[
                MealLogItem(
                    item_id="i_bnd_1",
                    log_id="log_boundary",
                    display_name="Boundary Chicken",
                    input_quantity=150.0,
                    input_unit="g",
                    input_state=PreparationState.RAW,
                    resolved_grams_ref=150.0,
                    macros=Macros(kcal=350.0, protein_g=30.0, carbs_g=40.0, fat_g=6.0),
                )
            ],
        )
    )

    # Recent meal: 5 days before ref_date
    recent_date = ref_date - timedelta(days=5)
    await meal_repo.create_meal_log(
        _make_meal(
            log_id="log_recent",
            log_date=recent_date,
            meal_slot="Breakfast",
            macros=Macros(kcal=200.0, protein_g=15.0, carbs_g=20.0, fat_g=5.0),
            items=[
                MealLogItem(
                    item_id="i_rec_1",
                    log_id="log_recent",
                    display_name="Recent Skyr",
                    input_quantity=150.0,
                    input_unit="g",
                    input_state=PreparationState.READY_TO_EAT,
                    resolved_grams_ref=150.0,
                    macros=Macros(kcal=200.0, protein_g=15.0, carbs_g=20.0, fat_g=5.0),
                )
            ],
        )
    )

    # 30-day window includes boundary + recent, excludes 200-day old meal
    window_30 = await meal_repo.get_top_frequent_foods(
        "p_alice", lookback_days=30, reference_date=ref_date
    )
    names_30 = {row["display_name"] for row in window_30}
    assert names_30 == {"Boundary Chicken", "Recent Skyr"}

    # 10-day window includes only recent
    window_10 = await meal_repo.get_top_frequent_foods(
        "p_alice", lookback_days=10, reference_date=ref_date
    )
    names_10 = {row["display_name"] for row in window_10}
    assert names_10 == {"Recent Skyr"}

    # lookback_days=0 disables date cutoff -> includes all 3
    unbounded = await meal_repo.get_top_frequent_foods(
        "p_alice", lookback_days=0, reference_date=ref_date
    )
    names_all = {row["display_name"] for row in unbounded}
    assert names_all == {"Ancient Oats", "Boundary Chicken", "Recent Skyr"}


async def test_find_active_meal_for_slot_single_meal_query(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify find_active_meal_for_slot returns latest meal without re-fetching meal_logs."""
    meal_repo = MealRepository(db)
    today = date(2026, 11, 26)

    await meal_repo.create_meal_log(
        _make_meal(
            log_id="log_earlier",
            log_date=today,
            meal_slot="Lunch",
            logged_at=datetime(2026, 11, 26, 12, 0, tzinfo=UTC),
            macros=Macros(kcal=200.0, protein_g=10.0, carbs_g=20.0, fat_g=8.0),
        )
    )
    await meal_repo.create_meal_log(
        _make_meal(
            log_id="log_latest",
            log_date=today,
            meal_slot="Lunch",
            logged_at=datetime(2026, 11, 26, 13, 30, tzinfo=UTC),
            macros=Macros(kcal=450.0, protein_g=35.0, carbs_g=45.0, fat_g=12.0),
            items=[
                MealLogItem(
                    item_id="i_lat_1",
                    log_id="log_latest",
                    display_name="Pasta",
                    input_quantity=90.0,
                    input_unit="g",
                    input_state=PreparationState.RAW,
                    resolved_grams_ref=90.0,
                    macros=Macros(kcal=320.0, protein_g=11.0, carbs_g=64.0, fat_g=1.5),
                ),
                MealLogItem(
                    item_id="i_lat_2",
                    log_id="log_latest",
                    display_name="Olive Oil",
                    input_quantity=10.0,
                    input_unit="g",
                    input_state=PreparationState.READY_TO_EAT,
                    resolved_grams_ref=10.0,
                    macros=Macros(kcal=90.0, protein_g=0.0, carbs_g=0.0, fat_g=10.0),
                ),
            ],
        )
    )

    fetch_one_calls: list[str] = []
    orig_fetch_one = db.fetch_one

    async def spy_fetch_one(query: str, params: tuple[Any, ...] = ()) -> Any:
        fetch_one_calls.append(query)
        return await orig_fetch_one(query, params)

    monkeypatch.setattr(db, "fetch_one", spy_fetch_one)

    found = await meal_repo.find_active_meal_for_slot("p_alice", today, "Lunch")
    assert found is not None
    assert found.log_id == "log_latest"
    assert len(found.items) == 2
    assert len(fetch_one_calls) == 1


async def test_shopping_repo_save_and_add_avoid_redundant_hydrations(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify ShoppingRepository batch inserts and eliminates redundant draft reads."""
    shopping_repo = ShoppingRepository(db)

    fetch_one_calls: list[str] = []
    orig_fetch_one = db.fetch_one

    async def spy_fetch_one(query: str, params: tuple[Any, ...] = ()) -> Any:
        fetch_one_calls.append(query)
        return await orig_fetch_one(query, params)

    monkeypatch.setattr(db, "fetch_one", spy_fetch_one)

    draft = ShoppingDraft(
        draft_id="draft_1",
        person_id="p_alice",
        start_date=date(2026, 11, 26),
        end_date=date(2026, 12, 2),
        scope_person_ids=["p_alice"],
        items=[
            ShoppingDraftItem(
                draft_item_id="di_1",
                draft_id="draft_1",
                label="Chicken Breast",
                quantity=600.0,
                unit="g",
                category="meat",
                aisle="butcher",
                source_meals=["Lunch Mon"],
            ),
            ShoppingDraftItem(
                draft_item_id="di_2",
                draft_id="draft_1",
                label="Basmati Rice",
                quantity=500.0,
                unit="g",
                category="grains",
                aisle="pantry",
                checked=False,
                source_meals=["Lunch Mon", "Dinner Tue"],
            ),
        ],
    )
    saved = await shopping_repo.save_draft(draft)
    # save_draft returns directly without re-fetching from SQLite
    assert len(fetch_one_calls) == 0
    assert len(saved.items) == 2

    reloaded = await shopping_repo.get_draft("draft_1")
    assert reloaded is not None
    assert saved == reloaded

    # add_draft_item on missing draft does 0 read queries and returns None
    fetch_one_calls.clear()
    missing = await shopping_repo.add_draft_item(
        "nonexistent_draft",
        ShoppingDraftItem(
            draft_item_id="di_missing",
            draft_id="nonexistent_draft",
            label="Milk",
            quantity=1.0,
            unit="l",
        ),
    )
    assert missing is None
    assert len(fetch_one_calls) == 0

    # add_draft_item on existing draft hydrates only once (after insert)
    fetch_one_calls.clear()
    updated = await shopping_repo.add_draft_item(
        "draft_1",
        ShoppingDraftItem(
            draft_item_id="di_3",
            draft_id="draft_1",
            label="Broccoli",
            quantity=400.0,
            unit="g",
            category="produce",
            aisle="produce",
        ),
    )
    assert updated is not None
    assert len(updated.items) == 3
    assert len(fetch_one_calls) == 1


async def test_recipe_repo_list_recipes_pagination_parity(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify RecipeRepository batch ingredient save and window-function pagination."""
    food_repo = FoodRepository(db)
    recipe_repo = RecipeRepository(db)

    # Empty DB: offset=0 and offset>0 both yield ([], 0)
    assert await recipe_repo.list_recipes(limit=2, offset=0) == ([], 0)
    assert await recipe_repo.list_recipes(limit=2, offset=5) == ([], 0)

    base_ts = datetime(2026, 11, 20, 10, 0, tzinfo=UTC)
    for idx in range(5):
        food_id = f"recipe_food_{idx}"
        recipe_id = f"rec_{idx}"
        name = f"Protein Bowl {idx}" if idx < 4 else "Sweet Berry Tart"
        await food_repo.upsert_global_food(
            FoodItem(
                food_id=food_id,
                name=name,
                normalized_name=normalize_text(name),
                category="recipe",
                preparation_state=PreparationState.READY_TO_EAT,
                macros_per_100g=Macros(kcal=150.0, protein_g=12.0, carbs_g=18.0, fat_g=3.0),
                source=FoodSource.RECIPE,
            )
        )
        ing_macros = Macros(kcal=300.0, protein_g=24.0, carbs_g=36.0, fat_g=6.0, fiber_g=4.0)
        grams_srv, per_100, per_srv = compute_recipe_breakdown(ing_macros, 200.0, 2.0)
        recipe = HomemadeRecipe(
            recipe_id=recipe_id,
            food_id=food_id,
            name=name,
            normalized_name=normalize_text(name),
            category="recipe",
            servings=2.0,
            raw_total_grams=200.0,
            effective_weight_g=200.0,
            grams_per_serving=grams_srv,
            total_macros=ing_macros,
            macros_per_100g=per_100,
            macros_per_serving=per_srv,
            notes="high protein meal prep" if idx < 4 else "dessert",
            created_by_person_id="p_alice",
            created_at=base_ts + timedelta(minutes=idx),
            updated_at=base_ts + timedelta(minutes=idx),
            ingredients=[
                RecipeIngredient(
                    ingredient_id=f"ing_{idx}_a",
                    recipe_id=recipe_id,
                    sort_order=0,
                    display_name="Base Ingredient A",
                    input_quantity=100.0,
                    grams=100.0,
                    macros=Macros(kcal=180.0, protein_g=18.0, carbs_g=16.0, fat_g=4.0, fiber_g=2.0),
                ),
                RecipeIngredient(
                    ingredient_id=f"ing_{idx}_b",
                    recipe_id=recipe_id,
                    sort_order=1,
                    display_name="Base Ingredient B",
                    input_quantity=100.0,
                    grams=100.0,
                    macros=Macros(kcal=120.0, protein_g=6.0, carbs_g=20.0, fat_g=2.0, fiber_g=2.0),
                ),
            ],
        )
        saved = await recipe_repo.save_recipe(recipe)
        assert len(saved.ingredients) == 2

    fetch_one_calls: list[str] = []
    orig_fetch_one = db.fetch_one

    async def spy_fetch_one(query: str, params: tuple[Any, ...] = ()) -> Any:
        fetch_one_calls.append(query)
        return await orig_fetch_one(query, params)

    monkeypatch.setattr(db, "fetch_one", spy_fetch_one)

    # Page 1 (offset=0, limit=2) -> no fallback COUNT(*) query
    page1, total1 = await recipe_repo.list_recipes(limit=2, offset=0)
    assert len(page1) == 2
    assert total1 == 5
    assert len(fetch_one_calls) == 0

    # Mid-page (offset=2, limit=2) -> exact total, no fallback COUNT(*) query
    page2, total2 = await recipe_repo.list_recipes(limit=2, offset=2)
    assert len(page2) == 2
    assert total2 == 5
    assert len(fetch_one_calls) == 0

    # Last partial page (offset=4, limit=2)
    page3, total3 = await recipe_repo.list_recipes(limit=2, offset=4)
    assert len(page3) == 1
    assert total3 == 5
    assert len(fetch_one_calls) == 0

    # Ensure all 5 unique recipes were covered across pages
    all_ids = {r.recipe_id for r in (*page1, *page2, *page3)}
    assert len(all_ids) == 5

    # Out-of-range offset (offset=10, limit=2) -> falls back to COUNT(*) and preserves total=5
    empty_page, total_oob = await recipe_repo.list_recipes(limit=2, offset=10)
    assert empty_page == []
    assert total_oob == 5
    assert len(fetch_one_calls) == 1

    # Filtered query pagination (4 matching "protein bowl")
    fetch_one_calls.clear()
    filt_mid, filt_total = await recipe_repo.list_recipes(
        query="protein bowl", limit=2, offset=2
    )
    assert len(filt_mid) == 2
    assert filt_total == 4
    assert len(fetch_one_calls) == 0

    filt_oob, filt_oob_total = await recipe_repo.list_recipes(
        query="protein bowl", limit=2, offset=8
    )
    assert filt_oob == []
    assert filt_oob_total == 4
    assert len(fetch_one_calls) == 1


async def test_workout_overrides_for_range_and_prompt_context(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify get_overrides_for_range boundaries and N+1 elimination in prompt context."""
    workout_repo = WorkoutRepository(db)
    start = date(2026, 11, 23)  # Monday

    # Recurring workouts on Monday (0) and Wednesday (2)
    await workout_repo.upsert_schedule_item(
        WorkoutScheduleItem(
            schedule_id="w_mon",
            person_id="p_alice",
            weekday=0,
            title="Push Strength",
            activity_type=WorkoutActivityType.STRENGTH,
            duration_min=60,
        )
    )
    await workout_repo.upsert_schedule_item(
        WorkoutScheduleItem(
            schedule_id="w_wed",
            person_id="p_alice",
            weekday=2,
            title="Tempo Run",
            activity_type=WorkoutActivityType.RUNNING,
            duration_min=45,
        )
    )

    # Overrides: before range, start boundary (Rest), mid-range (Training on Tue), end boundary, after range, and other person
    overrides_to_set = [
        TrainingDayOverride(
            person_id="p_alice",
            override_date=start - timedelta(days=1),
            is_training_day=True,
        ),
        TrainingDayOverride(
            person_id="p_alice",
            override_date=start,  # Mon overridden to REST
            is_training_day=False,
        ),
        TrainingDayOverride(
            person_id="p_alice",
            override_date=start + timedelta(days=1),  # Tue overridden to TRAINING
            is_training_day=True,
        ),
        TrainingDayOverride(
            person_id="p_alice",
            override_date=start + timedelta(days=3),  # Thu (end boundary)
            is_training_day=False,
        ),
        TrainingDayOverride(
            person_id="p_alice",
            override_date=start + timedelta(days=4),  # Fri (after range)
            is_training_day=True,
        ),
        TrainingDayOverride(
            person_id="p_bob",
            override_date=start + timedelta(days=2),
            is_training_day=False,
        ),
    ]
    for ovr in overrides_to_set:
        await workout_repo.set_override(ovr)

    range_map = await workout_repo.get_overrides_for_range(
        "p_alice", start, start + timedelta(days=3)
    )
    assert set(range_map.keys()) == {
        start,
        start + timedelta(days=1),
        start + timedelta(days=3),
    }
    assert range_map[start].is_training_day is False
    assert range_map[start + timedelta(days=1)].is_training_day is True
    assert range_map[start + timedelta(days=3)].is_training_day is False

    # Ensure build_workout_prompt_context never invokes per-day get_override
    async def fail_get_override(*args: Any, **kwargs: Any) -> TrainingDayOverride | None:
        raise AssertionError("build_workout_prompt_context should not call get_override per day")

    monkeypatch.setattr(workout_repo, "get_override", fail_get_override)

    prompt = await workout_repo.build_workout_prompt_context(
        "p_alice",
        start,
        4,
        language="en",
        calendar_workouts_by_date={
            start + timedelta(days=3): [
                ScheduledCalendarWorkout(
                    summary="Evening Spin",
                    start=(start + timedelta(days=3)).isoformat(),
                )
            ]
        },
    )
    expected_lines = [
        f"- {start.isoformat()} (Monday): REST DAY",
        f"- {(start + timedelta(days=1)).isoformat()} (Tuesday): TRAINING DAY — Training session",
        f"- {(start + timedelta(days=2)).isoformat()} (Wednesday): TRAINING DAY — Tempo Run [running, 45m]",
        f"- {(start + timedelta(days=3)).isoformat()} (Thursday): REST DAY",
    ]
    assert prompt == "\n".join(expected_lines)


def test_log_event_guards_reserved_keys_and_redacts_secrets(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Verify log_event avoids LogRecord KeyError collisions and strips sensitive fields."""
    logger = get_logger("ha_calories_buddy.tests.wave2_logging")
    with caplog.at_level(logging.INFO, logger=logger.name):
        log_event(
            logger,
            logging.INFO,
            "wave2_safety_check",
            name="x",
            module="y",
            args=("a",),
            msg="inner_msg",
            message="inner_message",
            levelname="CUSTOM",
            lineno=999,
            asctime="2026-01-01",
            structured="attempt_clobber",
            password="p",
            user_password="p2",
            authorization="Bearer z",
            Authorization="Bearer upper",
            api_key="sk-123",
            client_secret="shh",
            access_token="tok-456",
            person_id="p_alice",
            count=3,
        )

    assert len(caplog.records) == 1
    record = caplog.records[0]

    # Built-in LogRecord attributes were not overwritten
    assert record.name == logger.name
    assert record.msg == "wave2_safety_check"
    assert record.levelname == "INFO"

    # Non-reserved safe fields unpacked at top-level
    assert getattr(record, "person_id", None) == "p_alice"
    assert getattr(record, "count", None) == 3

    # Reserved safe fields preserved inside record.structured
    structured = getattr(record, "structured", None)
    assert isinstance(structured, dict)
    assert structured["name"] == "x"
    assert structured["module"] == "y"
    assert structured["args"] == ("a",)
    assert structured["msg"] == "inner_msg"
    assert structured["message"] == "inner_message"
    assert structured["levelname"] == "CUSTOM"
    assert structured["lineno"] == 999
    assert structured["asctime"] == "2026-01-01"
    assert structured["structured"] == "attempt_clobber"
    assert structured["person_id"] == "p_alice"
    assert structured["count"] == 3

    # Sensitive keys stripped from both structured dict and top-level LogRecord
    for secret_key in (
        "password",
        "user_password",
        "authorization",
        "Authorization",
        "api_key",
        "client_secret",
        "access_token",
    ):
        assert secret_key not in structured
        assert not hasattr(record, secret_key)
