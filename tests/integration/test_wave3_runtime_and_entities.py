"""Integration & unit tests for Wave 3B-1 HA foundation, actions layer, coordinator, entities, bridge & notifications."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, time, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import probatio as vol
import pytest
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util

from custom_components.ha_calories_buddy.actions import (
    ResourceNotFoundError,
    RuntimeNotLoadedError,
    ValidationError,
)
from custom_components.ha_calories_buddy.actions import (
    context as act_context,
)
from custom_components.ha_calories_buddy.actions import (
    meals as act_meals,
)
from custom_components.ha_calories_buddy.actions import (
    planning as act_planning,
)
from custom_components.ha_calories_buddy.actions import (
    shopping as act_shopping,
)
from custom_components.ha_calories_buddy.actions import (
    validators as act_validators,
)
from custom_components.ha_calories_buddy.actions import (
    vault as act_vault,
)
from custom_components.ha_calories_buddy.actions import (
    workouts as act_workouts,
)
from custom_components.ha_calories_buddy.biometrics_backfill import (
    async_ensure_biometrics_backfilled,
)
from custom_components.ha_calories_buddy.const import (
    CONF_ACTIVITIES_ENTITY,
    CONF_DISPLAY_NAME,
    CONF_INITIAL_WEIGHT_KG,
    CONF_LANGUAGE_OVERRIDE,
    CONF_MANUAL_CARBS_G,
    CONF_MANUAL_FAT_G,
    CONF_MANUAL_KCAL,
    CONF_MANUAL_PROTEIN_G,
    CONF_MANUAL_TRAINING_CARBS_G,
    CONF_MANUAL_TRAINING_FAT_G,
    CONF_MANUAL_TRAINING_KCAL,
    CONF_MANUAL_TRAINING_PROTEIN_G,
    CONF_MEAL_SLOTS,
    CONF_NOTIFY_SERVICE,
    CONF_PERSON_ID,
    CONF_TARGET_MODE,
    CONF_TDEE_ENGINE,
    CONF_TODO_ENTITY,
    CONF_USDA_API_KEY,
    CONF_WEIGHT_ENTITY,
    DOMAIN,
)
from custom_components.ha_calories_buddy.coordinator import (
    filter_active_planned_today,
    is_meaningful_activity_for_date,
)
from custom_components.ha_calories_buddy.core.models import (
    CompletedActivity,
    ConfidenceLevel,
    IngredientRole,
    Macros,
    MealLog,
    MealLogItem,
    MealPlan,
    MealPlanDay,
    MealPlanItem,
    MealStatus,
    PlanItemStatus,
    PlannedIngredient,
    PreparationState,
    ShoppingDraft,
    ShoppingDraftItem,
    TDEEEngineType,
    TrainingDayOverride,
    WarningCode,
)
from custom_components.ha_calories_buddy.notifications import (
    ACTION_CONFIRM_PREFIX,
    ACTION_DELETE_PREFIX,
    async_send_meal_notification,
)
from custom_components.ha_calories_buddy.runtime import DomainRuntime
from custom_components.ha_calories_buddy.sensor import (
    SENSOR_DESCRIPTIONS,
    CaloriesBuddySensor,
)
from custom_components.ha_calories_buddy.shopping_bridge import (
    async_commit_draft_to_todo,
)
from custom_components.ha_calories_buddy.switch import CaloriesBuddyTrainingDaySwitch
from custom_components.ha_calories_buddy.units_ha import (
    convert_body_fat_pct,
    convert_energy_to_kcal,
    convert_steps,
    convert_weight_to_kg,
)
from tests.integration.conftest import setup_hub_and_persons


def test_units_ha_conversions_and_bounds() -> None:
    """Verify unified weight, energy, body-fat, and step conversions and safety bounds."""
    assert convert_weight_to_kg(176.37, "lb") == pytest.approx(80.0, abs=0.05)
    assert convert_weight_to_kg(176.37, "pounds") == pytest.approx(80.0, abs=0.05)
    assert convert_weight_to_kg(75500, "g") == pytest.approx(75.5, abs=0.01)
    assert convert_weight_to_kg(75.2, "kg") == pytest.approx(75.2)
    assert convert_weight_to_kg(10.0, "kg") is None
    assert convert_weight_to_kg(400.0, "kg") is None
    assert convert_weight_to_kg(10.0, "kg", enforce_bounds=False) == 10.0
    assert convert_weight_to_kg(float("nan"), "kg") is None

    assert convert_energy_to_kcal(4184.0, "kJ") == pytest.approx(1000.0, abs=0.2)
    assert convert_energy_to_kcal(4184.0, "kilojoules") == pytest.approx(1000.0, abs=0.2)
    assert convert_energy_to_kcal(4.184, "MJ") == pytest.approx(1000.0, abs=0.2)
    assert convert_energy_to_kcal(2.2, "MCal") == pytest.approx(2200.0, abs=0.2)
    assert convert_energy_to_kcal(1000.0, "Wh") == pytest.approx(860.4, abs=0.2)
    assert convert_energy_to_kcal(2.0, "kWh") == pytest.approx(1720.8, abs=0.2)
    assert convert_energy_to_kcal(-5.0, "kcal") is None
    assert convert_energy_to_kcal(20000.0, "kcal") is None
    assert convert_energy_to_kcal(20000.0, "kcal", enforce_bounds=False) == 20000.0

    assert convert_body_fat_pct(18.5) == 18.5
    assert convert_body_fat_pct(2.0) is None
    assert convert_body_fat_pct(70.0) is None

    assert convert_steps(8540.4) == 8540
    assert convert_steps(-1.0) is None
    assert convert_steps(250000.0) is None
    assert convert_steps(250000.0, enforce_bounds=False) == 250000


def test_probatio_validators_strict_rejections() -> None:
    """Verify strict probatio validators reject invalid dates, quantities, spans, enums, and booleans."""
    schema = vol.Schema(
        {
            vol.Required("date"): act_validators.iso_date_str,
            vol.Required("qty"): act_validators.positive_float(),
            vol.Required("kcal"): act_validators.non_negative_float(),
            vol.Required("spread_days"): act_validators.spread_days_int,
            vol.Required("text"): act_validators.non_empty_text(max_len=20),
            vol.Required("state"): act_validators.prep_state_str,
            vol.Optional("portions"): act_validators.custom_portions_map,
        }
    )
    ok = schema(
        {
            "date": "2026-04-10",
            "qty": 150,
            "kcal": 0,
            "spread_days": 3,
            "text": "  Chicken breast  ",
            "state": "RAW",
            "portions": {"Slice": 45},
        }
    )
    assert ok["text"] == "Chicken breast"
    assert ok["state"] == "raw"
    assert ok["portions"] == {"slice": 45.0}

    with pytest.raises(vol.Invalid):
        schema({**ok, "date": "2026-4-10"})
    with pytest.raises(vol.Invalid):
        schema({**ok, "qty": 0})
    with pytest.raises(vol.Invalid):
        schema({**ok, "qty": True})
    with pytest.raises(vol.Invalid):
        schema({**ok, "kcal": -1})
    with pytest.raises(vol.Invalid):
        schema({**ok, "spread_days": 9})
    with pytest.raises(vol.Invalid):
        schema({**ok, "text": "x" * 25})
    with pytest.raises(vol.Invalid):
        schema({**ok, "state": "grilled"})
    with pytest.raises(vol.Invalid):
        schema({**ok, "portions": {"slice": -10}})


async def test_runtime_no_service_rebuild_and_synchronized_full_unload(
    hass: HomeAssistant,
) -> None:
    """Verify DomainRuntime.create eliminates service rebuilds and full unload cleans up services safely."""
    with pytest.raises(RuntimeNotLoadedError):
        act_context.get_runtime(hass)

    hub_entry, person_entries = await setup_hub_and_persons(
        hass,
        hub_data={CONF_USDA_API_KEY: "initial_key"},
    )
    runtime: DomainRuntime = hass.data[DOMAIN]
    person_rt = runtime.persons["person_marco"]
    assert isinstance(person_rt.llm_lock, asyncio.Lock)
    assert runtime.usda_provider.enabled is True

    # Updating USDA API key mutates provider in-place without rebuilding any service
    orig_objs = (
        runtime.usda_provider,
        runtime.resolver,
        runtime.logging_service,
        runtime.planner_service,
        runtime.rebalancer_service,
        runtime.recipe_service,
        runtime.shopping_service,
    )
    runtime.update_usda_api_key("rotated_key")
    assert runtime.usda_provider.enabled is True
    assert (
        runtime.usda_provider,
        runtime.resolver,
        runtime.logging_service,
        runtime.planner_service,
        runtime.rebalancer_service,
        runtime.recipe_service,
        runtime.shopping_service,
    ) == orig_objs

    runtime.update_usda_api_key(None)
    assert runtime.usda_provider.enabled is False

    # Services exist while loaded
    assert len(hass.services.async_services_for_domain(DOMAIN)) > 0
    lock_before = hass.data[f"{DOMAIN}_init_lock"]

    # Unload all entries -> all domain services removed, runtime popped, lock preserved
    assert await hass.config_entries.async_unload(person_entries[0].entry_id)
    assert await hass.config_entries.async_unload(hub_entry.entry_id)
    await hass.async_block_till_done()

    assert DOMAIN not in hass.data
    assert hass.data[f"{DOMAIN}_init_lock"] is lock_before
    assert hass.services.async_services_for_domain(DOMAIN) == {}

    # Re-setup works cleanly and re-registers services
    assert await hass.config_entries.async_setup(hub_entry.entry_id)
    assert await hass.config_entries.async_setup(person_entries[0].entry_id)
    await hass.async_block_till_done()
    assert len(hass.services.async_services_for_domain(DOMAIN)) > 0


async def test_coordinator_single_query_history_cache_and_static_skip(
    hass: HomeAssistant,
) -> None:
    """Verify single list_meals_for_date query, 28d cache hit/invalidation, STATIC skip, and backfill invalidation."""
    hass.states.async_set("sensor.adapt_weight", "80.0", {"unit_of_measurement": "kg"})
    await setup_hub_and_persons(
        hass,
        persons=[
            {
                CONF_PERSON_ID: "person_static_perf",
                CONF_DISPLAY_NAME: "StaticPerf",
                CONF_TDEE_ENGINE: TDEEEngineType.STATIC.value,
            },
            {
                CONF_PERSON_ID: "person_adapt_perf",
                CONF_DISPLAY_NAME: "AdaptPerf",
                CONF_TDEE_ENGINE: TDEEEngineType.ADAPTIVE.value,
                CONF_WEIGHT_ENTITY: "sensor.adapt_weight",
            },
        ],
    )
    runtime: DomainRuntime = hass.data[DOMAIN]
    static_coord = runtime.persons["person_static_perf"].coordinator
    adapt_rt = runtime.persons["person_adapt_perf"]
    adapt_coord = adapt_rt.coordinator

    with (
        patch.object(
            runtime.meal_repo,
            "get_daily_totals",
            new=AsyncMock(wraps=runtime.meal_repo.get_daily_totals),
        ) as totals_spy,
        patch.object(
            runtime.meal_repo,
            "list_meals_for_date",
            new=AsyncMock(wraps=runtime.meal_repo.list_meals_for_date),
        ) as meals_spy,
        patch.object(
            runtime.profile_repo,
            "get_recent_biometric_snapshots",
            new=AsyncMock(wraps=runtime.profile_repo.get_recent_biometric_snapshots),
        ) as snaps_spy,
        patch.object(
            runtime.meal_repo,
            "get_daily_macros_range",
            new=AsyncMock(wraps=runtime.meal_repo.get_daily_macros_range),
        ) as macros_range_spy,
    ):
        # STATIC mode: 0 get_daily_totals, 1 list_meals_for_date, 0 28d queries
        await static_coord.async_refresh()
        assert totals_spy.call_count == 0
        assert meals_spy.call_count == 1
        assert snaps_spy.call_count == 0
        assert macros_range_spy.call_count == 0

        # ADAPTIVE mode: 2nd refresh hits cache (0 additional 28d queries!)
        await adapt_coord.async_refresh()
        assert totals_spy.call_count == 0
        assert snaps_spy.call_count == 0
        assert macros_range_spy.call_count == 0

        # Explicit invalidation triggers fresh 28d fetch on next refresh
        adapt_coord.invalidate_history_cache()
        await adapt_coord.async_refresh()
        assert snaps_spy.call_count == 1
        assert macros_range_spy.call_count == 1

        # Subsequent refresh hits cache again
        await adapt_coord.async_refresh()
        assert snaps_spy.call_count == 1
        assert macros_range_spy.call_count == 1

    # Verify biometrics_backfill invalidates coordinator history cache when writing snapshots
    today = dt_util.now().date()
    d2 = today - timedelta(days=2)
    d2_ts = datetime(
        d2.year, d2.month, d2.day, 12, 0, tzinfo=dt_util.DEFAULT_TIME_ZONE
    ).timestamp()
    fake_recorder = MagicMock()

    async def _run_job(fn: object, *args: object) -> object:
        return fn(*args)  # type: ignore[operator]

    fake_recorder.async_add_executor_job = _run_job
    hass.config.components.add("recorder")

    with (
        patch("homeassistant.helpers.recorder.get_instance", return_value=fake_recorder),
        patch(
            "homeassistant.components.recorder.statistics.statistics_during_period",
            return_value={
                "sensor.adapt_weight": [
                    {"start": d2_ts, "mean": 79.4, "min": 79.4, "max": 79.4}
                ]
            },
        ),
        patch(
            "homeassistant.components.recorder.history.get_significant_states",
            return_value={},
        ),
        patch.object(
            adapt_coord,
            "invalidate_history_cache",
            wraps=adapt_coord.invalidate_history_cache,
        ) as inv_spy,
    ):
        written = await async_ensure_biometrics_backfilled(
            hass, runtime, adapt_rt, days=14
        )
        assert written == 1
        assert inv_spy.call_count == 1


async def test_feature5_wearable_activity_training_day_noise_precedence_and_flip_rebalance(
    hass: HomeAssistant,
) -> None:
    """Verify Feature #5 activity parsing, noise filter, override precedence, and False->True auto-rebalance."""
    today = dt_util.now().date()
    today_iso = today.isoformat()
    today_noon_ms = int(
        datetime(
            today.year, today.month, today.day, 12, 0, tzinfo=dt_util.DEFAULT_TIME_ZONE
        ).timestamp()
        * 1000
    )

    # Pure helper noise checks
    assert (
        is_meaningful_activity_for_date(
            CompletedActivity(
                name="Tiny Walk", start_time=f"{today_iso}T08:00:00", duration_min=6.0, calories=30.0
            ),
            today,
        )
        is False
    )
    assert (
        is_meaningful_activity_for_date(
            CompletedActivity(
                name="Micro Log", start_time=f"{today_iso}T08:00:00", duration_min=None, calories=35.0
            ),
            today,
        )
        is False
    )
    assert (
        is_meaningful_activity_for_date(
            CompletedActivity(
                name="Intense HIIT", start_time=f"{today_iso}T08:00:00", duration_min=8.0, calories=110.0
            ),
            today,
        )
        is True
    )

    # Start with only noise activity -> Rest Day
    hass.states.async_set(
        "sensor.strava_recent",
        "1",
        {
            "last_activity": {
                "id": "a1",
                "name": "Short Stroll",
                "type": "Walk",
                "start_date_local": f"{today_iso}T08:00:00",
                "moving_time": 300,  # 5 min
                "calories": 25,
            }
        },
    )
    await setup_hub_and_persons(
        hass,
        persons=[
            {
                CONF_PERSON_ID: "person_wear5",
                CONF_DISPLAY_NAME: "WearFive",
                CONF_LANGUAGE_OVERRIDE: "it",
                CONF_TARGET_MODE: "manual",
                CONF_MANUAL_KCAL: 1900.0,
                CONF_MANUAL_PROTEIN_G: 140.0,
                CONF_MANUAL_CARBS_G: 190.0,
                CONF_MANUAL_FAT_G: 60.0,
                CONF_MANUAL_TRAINING_KCAL: 2500.0,
                CONF_MANUAL_TRAINING_PROTEIN_G: 160.0,
                CONF_MANUAL_TRAINING_CARBS_G: 310.0,
                CONF_MANUAL_TRAINING_FAT_G: 65.0,
                CONF_ACTIVITIES_ENTITY: "sensor.strava_recent",
                CONF_MEAL_SLOTS: "Colazione, Pranzo, Cena",
            }
        ],
    )
    runtime: DomainRuntime = hass.data[DOMAIN]
    person_rt = runtime.persons["person_wear5"]
    coord = person_rt.coordinator
    assert coord.data is not None
    assert coord.data.is_training_day is False
    assert coord.data.training_day_source == "rest"
    assert coord.data.targets.target_kcal == pytest.approx(1900.0)

    # Seed a planned Dinner for today so False -> True flip triggers deterministic intraday rebalance
    rice = (await runtime.food_repo.search("basmati", limit=1))[0]
    chicken = (await runtime.food_repo.search("chicken breast", limit=1))[0]
    await runtime.plan_repo.save_plan(
        MealPlan(
            plan_id="plan_flip_5",
            person_id="person_wear5",
            start_date=today,
            end_date=today,
            days=[
                MealPlanDay(
                    plan_day_id="day_flip_5",
                    plan_id="plan_flip_5",
                    plan_date=today,
                    target_macros=Macros(kcal=1900, protein_g=140, carbs_g=190, fat_g=60),
                    items=[
                        MealPlanItem(
                            plan_item_id="pi_flip_cena",
                            plan_day_id="day_flip_5",
                            meal_slot="Cena",
                            title="Pollo e Riso",
                            ingredients_json=json.dumps(
                                [
                                    PlannedIngredient(
                                        food_id=rice.food_id,
                                        name=rice.name,
                                        grams=120.0,
                                        base_grams=120.0,
                                        preparation_state=rice.preparation_state,
                                        role=IngredientRole.CARB_ANCHOR,
                                        macros=Macros(kcal=420, protein_g=9, carbs_g=94, fat_g=1),
                                    ).model_dump(mode="json"),
                                    PlannedIngredient(
                                        food_id=chicken.food_id,
                                        name=chicken.name,
                                        grams=180.0,
                                        base_grams=180.0,
                                        preparation_state=chicken.preparation_state,
                                        role=IngredientRole.PROTEIN_ANCHOR,
                                        macros=Macros(kcal=220, protein_g=42, carbs_g=0, fat_g=4),
                                    ).model_dump(mode="json"),
                                ]
                            ),
                            macros=Macros(kcal=640, protein_g=51, carbs_g=94, fat_g=5),
                        )
                    ],
                )
            ],
        )
    )

    # Update sensor with meaningful activity encoded via beginTimestamp (ms epoch) under recent_activities
    hass.states.async_set(
        "sensor.strava_recent",
        "2",
        {
            "recent_activities": [
                {
                    "activityId": 999,
                    "activityName": "Tempo Run",
                    "activityType": {"typeKey": "running"},
                    "beginTimestamp": today_noon_ms,
                    "duration": 2700,  # 45 min
                    "calories": 520,
                }
            ]
        },
    )
    await coord.async_refresh()
    assert coord.data is not None
    assert coord.data.is_training_day is True
    assert coord.data.training_day_source == "activity"
    assert coord.data.targets.target_kcal == pytest.approx(2500.0)
    assert coord.data.planned_today_meta["auto_rebalanced"] is True
    assert coord.data.planned_today[0].macros.kcal > 640.0

    # Manual OFF override ALWAYS suppresses activity auto-detection
    await runtime.workout_repo.set_override(
        TrainingDayOverride(
            person_id="person_wear5",
            override_date=today,
            is_training_day=False,
            source="manual",
        )
    )
    await coord.async_refresh()
    assert coord.data.is_training_day is False
    assert coord.data.training_day_source == "manual_off"


async def test_feature2_filter_and_reversible_auto_rebalance_on_mutations(
    hass: HomeAssistant,
) -> None:
    """Verify filter_active_planned_today rules and deterministic reversible auto-rebalance."""
    await setup_hub_and_persons(hass)
    runtime: DomainRuntime = hass.data[DOMAIN]
    person_rt = runtime.persons["person_marco"]
    coord = person_rt.coordinator
    assert coord.data is not None
    today = coord.data.today

    # Unit check filter_active_planned_today: keeps covered_by_log=True, hides unlogged expired & budget-reached
    p_col = MealPlanItem(
        plan_item_id="p_col",
        plan_day_id="d1",
        meal_slot="Colazione",
        title="Porridge",
        macros=Macros(kcal=400, protein_g=20, carbs_g=60, fat_g=8),
        status=PlanItemStatus.PLANNED,
    )
    p_pranzo = MealPlanItem(
        plan_item_id="p_pranzo",
        plan_day_id="d1",
        meal_slot="Pranzo",
        title="Pasta",
        macros=Macros(kcal=700, protein_g=35, carbs_g=90, fat_g=18),
        status=PlanItemStatus.PLANNED,
    )
    p_cena = MealPlanItem(
        plan_item_id="p_cena",
        plan_day_id="d1",
        meal_slot="Cena",
        title="Salmone",
        macros=Macros(kcal=650, protein_g=45, carbs_g=40, fat_g=30),
        status=PlanItemStatus.PLANNED,
    )
    logged_col = MealLog(
        log_id="l_col",
        person_id="person_marco",
        log_date=today,
        meal_slot="Colazione",
        status=MealStatus.CONFIRMED,
        total_macros=Macros(kcal=350, protein_g=15, carbs_g=50, fat_g=8),
    )
    from custom_components.ha_calories_buddy.core.storage.meal_repo import (
        compute_daily_totals_from_meals,
    )

    totals_low = compute_daily_totals_from_meals([logged_col], today)
    models, payloads, meta = filter_active_planned_today(
        [p_col, p_pranzo, p_cena],
        [logged_col],
        person_rt.profile,
        coord.data.targets,
        totals_low,
        target_date=today,
        today=today,
        now_time=time(18, 0),
        auto_rebalanced=True,
    )
    # Colazione is covered_by_log=True -> KEPT; Pranzo is unlogged & expired at 18:00 -> HIDDEN; Cena is last slot -> KEPT
    assert [m.meal_slot for m in models] == ["Colazione", "Cena"]
    assert payloads[0]["covered_by_log"] is True
    assert payloads[1]["covered_by_log"] is False
    assert meta["expired_count"] == 1
    assert meta["budget_reached"] is False
    assert meta["auto_rebalanced"] is True

    # When remaining kcal < 100, unlogged Cena is suppressed while covered Colazione stays
    heavy_log = MealLog(
        log_id="l_heavy",
        person_id="person_marco",
        log_date=today,
        meal_slot="Colazione",
        status=MealStatus.CONFIRMED,
        total_macros=Macros(
            kcal=coord.data.targets.target_kcal - 40.0,
            protein_g=100,
            carbs_g=200,
            fat_g=60,
        ),
    )
    totals_full = compute_daily_totals_from_meals([heavy_log], today)
    models2, _, meta2 = filter_active_planned_today(
        [p_col, p_cena],
        [heavy_log],
        person_rt.profile,
        coord.data.targets,
        totals_full,
        target_date=today,
        today=today,
        now_time=time(10, 0),
    )
    assert [m.meal_slot for m in models2] == ["Colazione"]
    assert meta2["budget_reached"] is True
    assert meta2["budget_suppressed_count"] == 1

    # Reversible deterministic rebalance via actions/meals: log heavy meal -> Cena shrinks -> delete meal -> Cena restores!
    rice = (await runtime.food_repo.search("basmati", limit=1))[0]
    chicken = (await runtime.food_repo.search("chicken breast", limit=1))[0]
    await runtime.plan_repo.save_plan(
        MealPlan(
            plan_id="plan_rev_2",
            person_id="person_marco",
            start_date=today,
            end_date=today,
            days=[
                MealPlanDay(
                    plan_day_id="day_rev_2",
                    plan_id="plan_rev_2",
                    plan_date=today,
                    target_macros=Macros(kcal=2000, protein_g=150, carbs_g=200, fat_g=60),
                    items=[
                        MealPlanItem(
                            plan_item_id="pi_rev_cena",
                            plan_day_id="day_rev_2",
                            meal_slot="Cena",
                            title="Pollo e Riso",
                            ingredients_json=json.dumps(
                                [
                                    PlannedIngredient(
                                        food_id=rice.food_id,
                                        name=rice.name,
                                        grams=150.0,
                                        base_grams=150.0,
                                        preparation_state=rice.preparation_state,
                                        role=IngredientRole.CARB_ANCHOR,
                                        macros=Macros(kcal=525, protein_g=11, carbs_g=117, fat_g=1.5),
                                    ).model_dump(mode="json"),
                                    PlannedIngredient(
                                        food_id=chicken.food_id,
                                        name=chicken.name,
                                        grams=200.0,
                                        base_grams=200.0,
                                        preparation_state=chicken.preparation_state,
                                        role=IngredientRole.PROTEIN_ANCHOR,
                                        macros=Macros(kcal=240, protein_g=46, carbs_g=0, fat_g=4),
                                    ).model_dump(mode="json"),
                                ]
                            ),
                            macros=Macros(kcal=765, protein_g=57, carbs_g=117, fat_g=5.5),
                        )
                    ],
                )
            ],
        )
    )

    logged = await act_meals.async_log_meal_item(
        runtime,
        person_rt,
        food_id="seed_basmati_rice_raw",
        quantity=350.0,
        unit="g",
        state="raw",
        meal_slot="Pranzo",
        log_date=today,
    )
    after_log_day = await runtime.plan_repo.get_plan_day("person_marco", today)
    assert after_log_day is not None
    kcal_after_heavy = after_log_day.items[0].macros.kcal
    assert coord.was_auto_rebalanced(today) is True

    # Delete the heavy meal -> reversible rebalance scales Cena back up!
    assert (
        await act_meals.async_delete_meal(
            runtime, person_rt, log_id=logged.meal_log.log_id
        )
        is True
    )
    after_del_day = await runtime.plan_repo.get_plan_day("person_marco", today)
    assert after_del_day is not None
    assert after_del_day.items[0].macros.kcal > kcal_after_heavy

    # Past-date meal mutation skips today's auto-rebalance and invalidates history cache
    yesterday = today - timedelta(days=1)
    with (
        patch.object(
            runtime.rebalancer_service,
            "rebalance_intraday",
            new=AsyncMock(wraps=runtime.rebalancer_service.rebalance_intraday),
        ) as rebal_spy,
        patch.object(
            coord, "invalidate_history_cache", wraps=coord.invalidate_history_cache
        ) as inv_spy,
    ):
        await act_meals.async_log_meal_item(
            runtime,
            person_rt,
            food_id="seed_apple",
            quantity=120.0,
            unit="g",
            meal_slot="Spuntino",
            log_date=yesterday,
        )
        assert rebal_spy.call_count == 0
        assert inv_spy.call_count == 1


async def test_feature7_historical_date_context_food_meta_and_historical_weight_ema(
    hass: HomeAssistant,
) -> None:
    """Verify Feature #7 historical dashboard context, batch food_meta, and past-date weight EMA."""
    await setup_hub_and_persons(
        hass,
        persons=[
            {
                CONF_PERSON_ID: "person_hist7",
                CONF_DISPLAY_NAME: "HistUser",
                CONF_LANGUAGE_OVERRIDE: "it",
                CONF_INITIAL_WEIGHT_KG: 82.0,
                CONF_TARGET_MODE: "manual",
                CONF_MANUAL_KCAL: 1900.0,
                CONF_MANUAL_PROTEIN_G: 140.0,
                CONF_MANUAL_CARBS_G: 190.0,
                CONF_MANUAL_FAT_G: 60.0,
                CONF_MANUAL_TRAINING_KCAL: 2400.0,
                CONF_MANUAL_TRAINING_PROTEIN_G: 160.0,
                CONF_MANUAL_TRAINING_CARBS_G: 290.0,
                CONF_MANUAL_TRAINING_FAT_G: 65.0,
            }
        ],
    )
    runtime: DomainRuntime = hass.data[DOMAIN]
    person_rt = runtime.persons["person_hist7"]
    today = dt_util.now().date()
    d_minus_3 = today - timedelta(days=3)
    d_minus_1 = today - timedelta(days=1)
    tomorrow = today + timedelta(days=1)

    # Reject future weight date
    with pytest.raises(ValidationError):
        await act_meals.async_log_weight(
            runtime, person_rt, weight_kg=80.0, log_date=tomorrow
        )

    # Seed today snapshot, then log historical weights -> chronological EMA recomputed!
    await act_meals.async_log_weight(runtime, person_rt, weight_kg=80.0, log_date=today)
    snap_3 = await act_meals.async_log_weight(
        runtime, person_rt, weight_kg=81.5, log_date=d_minus_3
    )
    assert snap_3.weight_kg == pytest.approx(81.5)
    assert snap_3.weight_ema_kg == pytest.approx(81.5)

    snap_1 = await act_meals.async_log_weight(
        runtime, person_rt, weight_kg=80.5, log_date=d_minus_1
    )
    assert snap_1.weight_ema_kg is not None
    assert 80.5 < snap_1.weight_ema_kg < 81.5

    # Mark d_minus_1 as a Training Day and log a meal on d_minus_1
    await runtime.workout_repo.set_override(
        TrainingDayOverride(
            person_id="person_hist7",
            override_date=d_minus_1,
            is_training_day=True,
            source="manual",
        )
    )
    await act_meals.async_log_meal_item(
        runtime,
        person_rt,
        food_id="seed_apple",
        quantity=150.0,
        unit="g",
        meal_slot="Spuntino",
        log_date=d_minus_1,
    )

    payload = await act_planning.async_build_dashboard_payload(
        runtime, person_rt, req_date=d_minus_1
    )
    assert payload["date"] == d_minus_1.isoformat()
    assert payload["today"] == today.isoformat()
    assert payload["is_today"] is False
    assert payload["workouts"]["is_training_day"] is True
    assert payload["workouts"]["source"] == "manual_on"
    assert payload["targets"]["target_kcal"] == pytest.approx(2400.0)
    assert payload["biometrics"]["weight_kg"] == pytest.approx(80.5)
    assert payload["biometrics"]["weight_ema_kg"] == pytest.approx(snap_1.weight_ema_kg)
    assert len(payload["meals"]) == 1
    assert "seed_apple" in payload["food_meta"]
    meta = payload["food_meta"]["seed_apple"]
    assert set(meta.keys()) == {
        "category",
        "preparation_state",
        "yield_factor",
        "food_portions",
        "person_portions",
        "sugars_g",
    }
    assert meta["sugars_g"] is not None


async def test_entity_memoization_and_switch_without_coordinator_data(
    hass: HomeAssistant,
) -> None:
    """Verify attribute memoization on CaloriesBuddyEntity and safe switch toggle when data is None."""
    await setup_hub_and_persons(hass)
    runtime: DomainRuntime = hass.data[DOMAIN]
    person_rt = runtime.persons["person_marco"]
    coord = person_rt.coordinator

    carbs_desc = next(d for d in SENSOR_DESCRIPTIONS if d.key == "carbs_consumed")
    sensor = CaloriesBuddySensor(coord, carbs_desc)
    with patch.object(
        sensor,
        "_compute_extra_state_attributes",
        wraps=sensor._compute_extra_state_attributes,
    ) as compute_spy:
        a1 = sensor.extra_state_attributes
        a2 = sensor.extra_state_attributes
        assert a1 is a2
        assert compute_spy.call_count == 1

        # Refresh produces new snapshot -> invalidates memoized dict
        await coord.async_refresh()
        a3 = sensor.extra_state_attributes
        assert a3 is not a1
        assert compute_spy.call_count == 2

    # Switch works safely even when coordinator.data is None (no AssertionError!)
    sw = CaloriesBuddyTrainingDaySwitch(coord, runtime)
    coord.data = None  # type: ignore[assignment]
    await sw.async_turn_on()
    assert coord.data is not None
    assert coord.data.is_training_day is True

    await sw.async_turn_off()
    assert coord.data.is_training_day is False

    # Inactive person raises explicit HomeAssistantError
    popped = runtime.persons.pop("person_marco")
    try:
        with pytest.raises(HomeAssistantError):
            await sw.async_turn_on()
    finally:
        runtime.persons["person_marco"] = popped


async def test_shopping_bridge_concurrency_and_partial_failure(
    hass: HomeAssistant,
) -> None:
    """Verify Semaphore(4) concurrent todo push, partial failure reporting without commit, and 100% failure error."""
    await setup_hub_and_persons(
        hass,
        persons=[
            {
                CONF_PERSON_ID: "person_shop_br",
                CONF_DISPLAY_NAME: "ShopUser",
                CONF_TODO_ENTITY: "todo.my_groceries",
            }
        ],
    )
    runtime: DomainRuntime = hass.data[DOMAIN]
    person_rt = runtime.persons["person_shop_br"]
    today = dt_util.now().date()

    draft = await runtime.shopping_repo.save_draft(
        ShoppingDraft(
            draft_id="draft_partial_1",
            person_id="person_shop_br",
            start_date=today,
            end_date=today + timedelta(days=3),
            items=[
                ShoppingDraftItem(
                    draft_item_id="si_1",
                    draft_id="draft_partial_1",
                    label="Eggs",
                    quantity=6,
                    unit="pcs",
                    aisle="dairy",
                    checked=True,
                ),
                ShoppingDraftItem(
                    draft_item_id="si_2",
                    draft_id="draft_partial_1",
                    label="Milk",
                    quantity=1000,
                    unit="ml",
                    aisle="dairy",
                    checked=True,
                ),
                ShoppingDraftItem(
                    draft_item_id="si_3",
                    draft_id="draft_partial_1",
                    label="Oats",
                    quantity=500,
                    unit="g",
                    aisle="pantry",
                    checked=True,
                ),
            ],
        )
    )

    fail_mode = {"fail_all": False}

    async def _todo_add(call: object) -> None:
        item_txt = str(getattr(call, "data", {}).get("item", ""))
        if fail_mode["fail_all"] or "Milk" in item_txt:
            raise RuntimeError("todo backend error")

    hass.services.async_register("todo", "add_item", _todo_add)

    # Partial failure (1 of 3 fails): returns failed_count=1, failed_items, does NOT mark committed
    res = await async_commit_draft_to_todo(
        hass, runtime, person_rt.profile, draft_id=draft.draft_id
    )
    assert res["added_count"] == 2
    assert res["failed_count"] == 1
    assert len(res["failed_items"]) == 1
    assert "Milk" in res["failed_items"][0]
    assert res["draft"]["status"] == "draft"
    reloaded = await runtime.shopping_repo.get_draft(draft.draft_id)
    assert reloaded is not None and reloaded.status == "draft"

    # 100% failure raises HomeAssistantError
    fail_mode["fail_all"] = True
    with pytest.raises(HomeAssistantError):
        await async_commit_draft_to_todo(
            hass, runtime, person_rt.profile, draft_id=draft.draft_id
        )


async def test_notifications_missing_service_suffix_click_url_and_clear(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Verify structured warning on missing notify service, +N more/altri, clickAction/url, and clear_notification."""
    await setup_hub_and_persons(
        hass,
        persons=[
            {
                CONF_PERSON_ID: "person_notif",
                CONF_DISPLAY_NAME: "NotifUser",
                CONF_LANGUAGE_OVERRIDE: "it",
                CONF_NOTIFY_SERVICE: "notify.missing_device",
            }
        ],
    )
    runtime: DomainRuntime = hass.data[DOMAIN]
    person_rt = runtime.persons["person_notif"]
    today = dt_util.now().date()

    items = [
        MealLogItem(
            item_id=f"it_{i}",
            log_id="log_notif_6",
            display_name=f"Food {i}",
            input_quantity=50,
            input_unit="g",
            input_state=PreparationState.READY_TO_EAT,
            resolved_grams_ref=50,
            macros=Macros(kcal=100, protein_g=5, carbs_g=10, fat_g=3),
            confidence=ConfidenceLevel.LOW,
            warning_code=WarningCode.LLM_ESTIMATED,
        )
        for i in range(6)
    ]
    meal = MealLog(
        log_id="log_notif_6",
        person_id="person_notif",
        log_date=today,
        meal_slot="Pranzo",
        status=MealStatus.PENDING_CONFIRMATION,
        total_macros=Macros(kcal=600, protein_g=30, carbs_g=60, fat_g=18),
        items=items,
    )
    await runtime.meal_repo.create_meal_log(meal)

    # 1. Missing notify service logs structured warning and returns False
    with caplog.at_level(logging.WARNING):
        ok_missing = await async_send_meal_notification(
            hass, person_rt.profile, meal, needs_confirmation=True
        )
    assert ok_missing is False
    assert any("notify_service_unavailable" in r.message for r in caplog.records)

    # 2. Register notify service -> verify +2 altri suffix and clickAction/url
    sent: list[dict[str, object]] = []

    async def _handle_notify(call: object) -> None:
        sent.append(dict(getattr(call, "data", {})))

    hass.services.async_register("notify", "missing_device", _handle_notify)

    ok_it = await async_send_meal_notification(
        hass,
        person_rt.profile,
        meal,
        needs_confirmation=True,
        click_url="/lovelace/calories",
    )
    assert ok_it is True
    assert "(+2 altri)" in str(sent[-1]["message"])
    assert sent[-1]["data"]["clickAction"] == "/lovelace/calories"  # type: ignore[index]
    assert sent[-1]["data"]["url"] == "/lovelace/calories"  # type: ignore[index]

    en_profile = person_rt.profile.model_copy(update={"language": "en"})
    ok_en = await async_send_meal_notification(
        hass, en_profile, meal, needs_confirmation=False
    )
    assert ok_en is True
    assert "(+2 more)" in str(sent[-1]["message"])

    # 3. Confirm action routes through actions/meals.py and sends clear_notification
    hass.bus.async_fire(
        "mobile_app_notification_action",
        {"action": f"{ACTION_CONFIRM_PREFIX}log_notif_6"},
    )
    await hass.async_block_till_done()
    confirmed = await runtime.meal_repo.get_meal_log("log_notif_6")
    assert confirmed is not None and confirmed.status == MealStatus.CONFIRMED
    assert sent[-1]["message"] == "clear_notification"
    assert sent[-1]["data"] == {"tag": "ha_cb_log_notif_6"}

    # 4. Delete action sends clear_notification too
    hass.bus.async_fire(
        "mobile_app_notification_action",
        {"action": f"{ACTION_DELETE_PREFIX}log_notif_6"},
    )
    await hass.async_block_till_done()
    deleted = await runtime.meal_repo.get_meal_log("log_notif_6")
    assert deleted is not None and deleted.status == MealStatus.DELETED
    assert sent[-1]["message"] == "clear_notification"


async def test_actions_vault_override_recipes_shopping_and_dedup_preferences(
    hass: HomeAssistant,
) -> None:
    """Verify async_override_food merge+COALESCE, summary_only/get_recipe+food_meta, compact shopping, and dedup prefs."""
    await setup_hub_and_persons(hass)
    runtime: DomainRuntime = hass.data[DOMAIN]
    person_rt = runtime.persons["person_marco"]

    # 1. save_food with sugars_g_per_100g & custom_portions
    saved_food = await act_vault.async_save_food(
        runtime,
        person_rt,
        name="Artisan Granola",
        kcal_per_100g=450.0,
        protein_g_per_100g=12.0,
        carbs_g_per_100g=60.0,
        fat_g_per_100g=16.0,
        fiber_g_per_100g=8.0,
        sugars_g_per_100g=14.5,
        category="oats",
        custom_portions={"bowl": 50.0},
    )
    assert saved_food is not None
    assert saved_food.macros_per_100g.sugars_g == pytest.approx(14.5)
    assert saved_food.food_portions["bowl"] == pytest.approx(50.0)

    # 2. async_override_food: first override macros + portion, then partial portion-only merge preserves macros & prior unit!
    ovr1 = await act_vault.async_override_food(
        runtime,
        person_rt,
        food_id=saved_food.food_id,
        kcal_per_100g=420.0,
        sugars_g_per_100g=10.0,
        custom_portions={"scoop": 35.0},
        merge_custom_portions=True,
    )
    assert ovr1.macros_per_100g.kcal == pytest.approx(420.0)
    assert ovr1.macros_per_100g.sugars_g == pytest.approx(10.0)
    assert ovr1.person_portions == {"scoop": 35.0}

    ovr2 = await act_vault.async_override_food(
        runtime,
        person_rt,
        food_id=saved_food.food_id,
        custom_portions={"cup": 95.0},
        merge_custom_portions=True,
    )
    assert ovr2.macros_per_100g.kcal == pytest.approx(420.0)
    assert ovr2.macros_per_100g.sugars_g == pytest.approx(10.0)
    assert ovr2.person_portions == {"scoop": 35.0, "cup": 95.0}

    with pytest.raises(ResourceNotFoundError):
        await act_vault.async_override_food(
            runtime, person_rt, food_id="nonexistent_food_id"
        )

    # 3. Recipes: summary_only omits ingredients + get_recipe returns food_meta
    recipe = await act_vault.async_save_recipe(
        runtime,
        person_rt,
        name="Granola Apple Bowl",
        servings=2.0,
        ingredients=[
            {"food_id": saved_food.food_id, "name": "Artisan Granola", "quantity": 60, "unit": "g"},
            {"food_id": "seed_apple", "name": "Apple", "quantity": 150, "unit": "g"},
        ],
    )
    list_sum = await act_vault.async_list_recipes(
        runtime, person_rt, summary_only=True
    )
    assert list_sum["total_count"] == 1
    assert "ingredients" not in list_sum["recipes"][0]
    assert list_sum["recipes"][0]["ingredient_count"] == 2
    assert list_sum["recipes"][0]["total_macros"]["sugars_g"] is not None

    got_rec = await act_vault.async_get_recipe(
        runtime, person_rt, recipe_id=recipe.recipe_id
    )
    assert len(got_rec["recipe"]["ingredients"]) == 2
    assert saved_food.food_id in got_rec["food_meta"]
    assert got_rec["food_meta"][saved_food.food_id]["person_portions"] == {
        "scoop": 35.0,
        "cup": 95.0,
    }

    # 4. Preferences deduplicated SQL queries (1 list_preferences + 1 list_feedback)
    with (
        patch.object(
            runtime.preference_repo,
            "list_preferences",
            new=AsyncMock(wraps=runtime.preference_repo.list_preferences),
        ) as pref_spy,
        patch.object(
            runtime.preference_repo,
            "list_feedback",
            new=AsyncMock(wraps=runtime.preference_repo.list_feedback),
        ) as fb_spy,
    ):
        prefs_payload = await act_vault.async_get_preferences(runtime, person_rt)
        assert "context" in prefs_payload
        assert pref_spy.call_count == 1
        assert fb_spy.call_count == 1

    # 5. Shopping compact update + 31-day span guard
    today = dt_util.now().date()
    with pytest.raises(ValidationError):
        await act_shopping.async_generate_shopping_draft(
            runtime,
            person_rt,
            start_date=today,
            end_date=today + timedelta(days=40),
        )

    draft = await act_shopping.async_add_shopping_item(
        runtime, person_rt, label="Greek Yogurt", quantity=500, unit="g"
    )
    item_id = draft.items[0].draft_item_id
    compact_res = await act_shopping.async_update_shopping_item(
        runtime,
        person_rt,
        draft_id=draft.draft_id,
        draft_item_id=item_id,
        checked=False,
        compact=True,
    )
    assert "draft" not in compact_res
    assert compact_res["item"]["checked"] is False
    assert compact_res["checked_count"] == 0
    assert compact_res["total_count"] == 1

    full_res = await act_shopping.async_update_shopping_item(
        runtime,
        person_rt,
        draft_id=draft.draft_id,
        draft_item_id=item_id,
        checked=True,
        compact=False,
    )
    assert "draft" in full_res
    assert full_res["checked_count"] == 1
    assert full_res["total_count"] == 1

    # 6. Workouts set_training_day action works cleanly and returns updated targets
    w_res = await act_workouts.async_set_training_day(
        runtime, person_rt, is_training_day=True
    )
    assert w_res["is_training_day"] is True
    assert w_res["training_day_source"] == "manual_on"
