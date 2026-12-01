"""Integration tests for HA services and authenticated WebSocket commands."""

from __future__ import annotations

import json
import logging
from datetime import timedelta
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.core import Context, HomeAssistant
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockUser
from pytest_homeassistant_custom_component.typing import WebSocketGenerator

from custom_components.ha_calories_buddy.const import (
    CONF_DISPLAY_NAME,
    CONF_HA_USER_ID,
    CONF_LANGUAGE_OVERRIDE,
    CONF_LLM_API_KEY,
    CONF_LLM_MODEL,
    CONF_LLM_PROVIDER,
    CONF_MEAL_SLOTS,
    CONF_PERSON_ID,
    DOMAIN,
    EVENT_DATA_UPDATED,
    LLM_PROVIDER_OLLAMA,
)
from custom_components.ha_calories_buddy.core.models import (
    IngredientRole,
    PlanItemStatus,
    PlannedIngredient,
    PreparationState,
)
from custom_components.ha_calories_buddy.core.models import (
    Macros as CoreMacros,
)
from custom_components.ha_calories_buddy.core.models import (
    MealPlan as CoreMealPlan,
)
from custom_components.ha_calories_buddy.core.models import (
    MealPlanDay as CoreMealPlanDay,
)
from custom_components.ha_calories_buddy.core.models import (
    MealPlanItem as CoreMealPlanItem,
)
from tests.integration.conftest import setup_hub_and_persons


async def test_services_and_websocket_multi_user_isolation(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_admin_user: MockUser,
) -> None:
    """Verify services, user_id WS routing, restore undo, Vault save, and zero secret leaks."""
    await setup_hub_and_persons(
        hass,
        hub_data={
            CONF_LLM_PROVIDER: LLM_PROVIDER_OLLAMA,
            CONF_LLM_MODEL: "qwen2.5:14b",
            CONF_LLM_API_KEY: "super-secret-do-not-leak",
        },
        persons=[
            {
                CONF_PERSON_ID: "person_admin",
                CONF_DISPLAY_NAME: "AdminUser",
                CONF_HA_USER_ID: hass_admin_user.id,
                CONF_LANGUAGE_OVERRIDE: "it",
            },
            {
                CONF_PERSON_ID: "person_giulia",
                CONF_DISPLAY_NAME: "Giulia",
                CONF_HA_USER_ID: "other_user_id",
                CONF_LANGUAGE_OVERRIDE: "en",
            },
        ],
    )

    events_received: list[dict[str, object]] = []
    unsub_events = hass.bus.async_listen(
        EVENT_DATA_UPDATED, lambda ev: events_received.append(dict(ev.data))
    )

    # 1. Service log_meal_text via mocked Ollama response
    parsed_json = json.dumps(
        {
            "meal_slot": "Pranzo",
            "items": [
                {
                    "name": "lenticchie",
                    "quantity": 250,
                    "unit": "g",
                    "preparation_state": "unspecified",
                }
            ],
        }
    )
    with patch(
        "custom_components.ha_calories_buddy.core.llm.ollama_client.OllamaClient._raw_structured_completion",
        return_value=parsed_json,
    ):
        svc_resp = await hass.services.async_call(
            DOMAIN,
            "log_meal_text",
            {"text": "250g lenticchie"},
            context=Context(user_id=hass_admin_user.id),
            blocking=True,
            return_response=True,
        )
    await hass.async_block_till_done()
    assert svc_resp is not None
    assert svc_resp["needs_confirmation"] is True
    assert any(e.get("person_id") == "person_admin" for e in events_received)
    log_id = svc_resp["meal_log"]["log_id"]

    # Confirm pending meal via service
    conf_resp = await hass.services.async_call(
        DOMAIN,
        "confirm_meal",
        {"log_id": log_id},
        context=Context(user_id=hass_admin_user.id),
        blocking=True,
        return_response=True,
    )
    assert conf_resp is not None
    assert conf_resp["meal_log"]["status"] == "confirmed"
    unsub_events()

    # 2. WebSocket client automatically routes to hass_admin_user -> person_admin
    client = await hass_ws_client(hass)
    await client.send_json({"id": 1, "type": f"{DOMAIN}/list_persons"})
    msg1 = await client.receive_json()
    assert msg1["success"] is True
    assert len(msg1["result"]["persons"]) == 2
    assert "super-secret-do-not-leak" not in json.dumps(msg1)

    await client.send_json({"id": 2, "type": f"{DOMAIN}/dashboard"})
    msg2 = await client.receive_json()
    assert msg2["success"] is True
    assert msg2["result"]["person"]["person_id"] == "person_admin"
    assert msg2["result"]["totals"]["confirmed_count"] == 1
    assert "super-secret-do-not-leak" not in json.dumps(msg2)

    # 3. WS soft delete & restore undo
    await client.send_json(
        {"id": 3, "type": f"{DOMAIN}/delete_meal", "log_id": log_id}
    )
    msg3 = await client.receive_json()
    assert msg3["success"] is True
    assert msg3["result"]["deleted"] is True

    await client.send_json(
        {"id": 4, "type": f"{DOMAIN}/restore_meal", "log_id": log_id}
    )
    msg4 = await client.receive_json()
    assert msg4["success"] is True
    assert msg4["result"]["restored"] is True

    # 4. WS save_food (global) and person override + log_weight
    await client.send_json(
        {
            "id": 5,
            "type": f"{DOMAIN}/save_food",
            "name": "Test Yogurt",
            "kcal_per_100g": 60,
            "protein_g_per_100g": 10,
            "carbs_g_per_100g": 4,
            "fat_g_per_100g": 0.5,
            "scope": "global",
        }
    )
    msg5 = await client.receive_json()
    assert msg5["success"] is True
    saved_food_id = msg5["result"]["food"]["food_id"]

    await client.send_json(
        {
            "id": 6,
            "type": f"{DOMAIN}/save_food",
            "food_id": saved_food_id,
            "name": "Test Yogurt",
            "preferred_alias": "Mio Yogurt",
            "kcal_per_100g": 65,
            "protein_g_per_100g": 10,
            "carbs_g_per_100g": 5,
            "fat_g_per_100g": 0.5,
            "scope": "person",
        }
    )
    msg6 = await client.receive_json()
    assert msg6["success"] is True
    assert msg6["result"]["food"]["has_override"] is True
    assert msg6["result"]["food"]["preferred_alias"] == "Mio Yogurt"

    # Giulia should NOT see AdminUser's personal override
    await client.send_json(
        {
            "id": 7,
            "type": f"{DOMAIN}/search_foods",
            "person_id": "person_giulia",
            "query": "Test Yogurt",
            "include_external": False,
            "limit": 10,
            "offset": 0,
        }
    )
    msg7 = await client.receive_json()
    assert msg7["success"] is True
    assert msg7["result"]["foods"][0]["has_override"] is False
    assert msg7["result"]["foods"][0]["macros_per_100g"]["kcal"] == 60.0
    assert msg7["result"]["total_count"] >= 1
    assert msg7["result"]["offset"] == 0
    assert msg7["result"]["limit"] == 10
    assert msg7["result"]["has_more"] is False
    assert "super-secret-do-not-leak" not in json.dumps(msg7)

    # Vault pagination & category group filter across seeded catalog
    await client.send_json(
        {
            "id": 70,
            "type": f"{DOMAIN}/search_foods",
            "person_id": "person_admin",
            "query": "",
            "category": "carbs",
            "include_external": False,
            "limit": 5,
            "offset": 0,
        }
    )
    msg70 = await client.receive_json()
    assert msg70["success"] is True
    assert len(msg70["result"]["foods"]) == 5
    assert msg70["result"]["total_count"] > 5
    assert msg70["result"]["has_more"] is True
    assert "super-secret-do-not-leak" not in json.dumps(msg70)

    # Update meal slot inline via WS
    await client.send_json(
        {
            "id": 71,
            "type": f"{DOMAIN}/update_meal_slot",
            "log_id": log_id,
            "meal_slot": "Cena",
        }
    )
    msg71 = await client.receive_json()
    assert msg71["success"] is True
    assert msg71["result"]["meal_log"]["meal_slot"] == "Cena"
    assert "super-secret-do-not-leak" not in json.dumps(msg71)

    await client.send_json(
        {"id": 72, "type": f"{DOMAIN}/log_weight", "weight_kg": 78.4}
    )
    msg8 = await client.receive_json()
    assert msg8["success"] is True
    assert msg8["result"]["snapshot"]["weight_kg"] == pytest.approx(78.4)
    assert "super-secret-do-not-leak" not in json.dumps(msg8)

    # 5. WS update_meal_item with Vault food replacement + WS/service add & delete_meal_item
    await client.send_json(
        {
            "id": 73,
            "type": f"{DOMAIN}/log_item",
            "food_id": "seed_olive_oil",
            "quantity": 10,
            "unit": "g",
            "state": "ready_to_eat",
            "meal_slot": "Spuntino",
        }
    )
    msg73 = await client.receive_json()
    assert msg73["success"] is True
    extra_log = msg73["result"]["meal_log"]
    extra_item_id = extra_log["items"][0]["item_id"]

    # Add a 2-item meal via AI parse so deleting 1 item keeps the meal alive
    two_item_json = json.dumps(
        {
            "meal_slot": "Cena",
            "items": [
                {"name": "pane integrale", "quantity": 70, "unit": "g", "preparation_state": "ready_to_eat"},
                {"name": "banana", "quantity": 120, "unit": "g", "preparation_state": "ready_to_eat"},
            ],
        }
    )
    with patch(
        "custom_components.ha_calories_buddy.core.llm.ollama_client.OllamaClient._raw_structured_completion",
        return_value=two_item_json,
    ):
        await client.send_json(
            {"id": 74, "type": f"{DOMAIN}/log_text", "text": "70g pane integrale e 1 banana"}
        )
        msg74 = await client.receive_json()
    assert msg74["success"] is True
    combo_log = msg74["result"]["meal_log"]
    combo_log_id = combo_log["log_id"]
    bread_item_id = combo_log["items"][0]["item_id"]
    banana_item_id = combo_log["items"][1]["item_id"]

    # Replace bread item with white bread via WS update_meal_item(food_id=...)
    await client.send_json(
        {
            "id": 75,
            "type": f"{DOMAIN}/update_meal_item",
            "log_id": combo_log_id,
            "item_id": bread_item_id,
            "quantity": 80,
            "unit": "g",
            "food_id": "seed_white_bread",
        }
    )
    msg75 = await client.receive_json()
    assert msg75["success"] is True
    swapped_item = next(i for i in msg75["result"]["meal_log"]["items"] if i["item_id"] == bread_item_id)
    assert swapped_item["food_id"] == "seed_white_bread"

    # Delete the unwanted extra banana item via WS delete_meal_item
    await client.send_json(
        {
            "id": 76,
            "type": f"{DOMAIN}/delete_meal_item",
            "log_id": combo_log_id,
            "item_id": banana_item_id,
        }
    )
    msg76 = await client.receive_json()
    assert msg76["success"] is True
    assert msg76["result"]["meal_deleted"] is False
    assert len(msg76["result"]["meal_log"]["items"]) == 1

    # Delete sole remaining item from extra_log via HA service -> parent meal soft-deleted
    del_svc = await hass.services.async_call(
        DOMAIN,
        "delete_meal_item",
        {"log_id": extra_log["log_id"], "item_id": extra_item_id},
        context=Context(user_id=hass_admin_user.id),
        blocking=True,
        return_response=True,
    )
    assert del_svc is not None
    assert del_svc["meal_deleted"] is True
    assert del_svc["meal_log"]["status"] == "deleted"

    # 6. Add forgotten ingredient via WS add_meal_item, HA service add_meal_item & same-slot merge
    await client.send_json(
        {
            "id": 77,
            "type": f"{DOMAIN}/add_meal_item",
            "log_id": combo_log_id,
            "food_id": "seed_olive_oil",
            "quantity": 10,
            "unit": "g",
            "state": "ready_to_eat",
        }
    )
    msg77 = await client.receive_json()
    assert msg77["success"] is True
    assert len(msg77["result"]["meal_log"]["items"]) == 2
    kcal_after_ws_add = msg77["result"]["meal_log"]["total_macros"]["kcal"]

    add_svc = await hass.services.async_call(
        DOMAIN,
        "add_meal_item",
        {
            "log_id": combo_log_id,
            "food_id": "seed_banana",
            "quantity": 100,
            "unit": "g",
            "state": "ready_to_eat",
        },
        context=Context(user_id=hass_admin_user.id),
        blocking=True,
        return_response=True,
    )
    assert add_svc is not None
    assert len(add_svc["meal_log"]["items"]) == 3
    assert add_svc["meal_log"]["total_macros"]["kcal"] > kcal_after_ws_add

    # Manual log_item on an already-confirmed slot merges automatically into that slot's MealLog
    await client.send_json(
        {
            "id": 78,
            "type": f"{DOMAIN}/log_item",
            "food_id": "seed_almonds",
            "quantity": 15,
            "unit": "g",
            "state": "ready_to_eat",
            "meal_slot": "Cena",
        }
    )
    msg78 = await client.receive_json()
    assert msg78["success"] is True
    assert msg78["result"]["meal_log"]["log_id"] == combo_log_id
    assert len(msg78["result"]["meal_log"]["items"]) == 4

    # 7. Dashboard exposes structured biometrics fallback when no sensors are mapped
    await client.send_json({"id": 79, "type": f"{DOMAIN}/dashboard"})
    msg79 = await client.receive_json()
    assert msg79["success"] is True
    bio = msg79["result"]["biometrics"]
    assert bio["weight_kg"] == pytest.approx(78.4)
    assert bio["weight_entity_id"] is None
    assert bio["weight_sensor_available"] is False

    # 8. v0.2.6 Homemade recipes WS & service CRUD + dynamic covered_by_log sync
    await client.send_json(
        {
            "id": 80,
            "type": f"{DOMAIN}/save_recipe",
            "name": "Ciambellone integrale",
            "category": "snack",
            "servings": 10,
            "serving_unit": "slice",
            "final_weight_g": 800,
            "allow_in_planner": False,
            "notes": "Cotto 35 min",
            "ingredients": [
                {"food_id": "seed_oats_raw", "name": "Fiocchi d'avena", "quantity": 300, "unit": "g", "state": "raw"},
                {"food_id": "seed_banana", "name": "Banana", "quantity": 250, "unit": "g", "state": "ready_to_eat"},
            ],
        }
    )
    msg80 = await client.receive_json()
    assert msg80["success"] is True
    rec = msg80["result"]["recipe"]
    assert rec["grams_per_serving"] == pytest.approx(80.0, abs=0.1)
    assert rec["macros_per_serving"]["kcal"] > 0

    await client.send_json({"id": 81, "type": f"{DOMAIN}/list_recipes", "query": "ciambellone"})
    msg81 = await client.receive_json()
    assert msg81["success"] is True
    assert msg81["result"]["total_count"] == 1

    # Save an active plan item on "Colazione" (uncovered) and verify covered_by_log toggles cleanly
    today_d = dt_util.now().date()
    runtime = hass.data[DOMAIN]
    await runtime.plan_repo.save_plan(
        CoreMealPlan(
            plan_id="plan_cov_test",
            person_id="person_admin",
            start_date=today_d,
            end_date=today_d + timedelta(days=1),
            status="active",
            days=[
                CoreMealPlanDay(
                    plan_day_id="day_cov_0",
                    plan_id="plan_cov_test",
                    plan_date=today_d,
                    target_macros=CoreMacros(kcal=2000, protein_g=140, carbs_g=220, fat_g=60, fiber_g=28),
                    items=[
                        CoreMealPlanItem(
                            plan_item_id="pitem_cov_col",
                            plan_day_id="day_cov_0",
                            meal_slot="Colazione",
                            title="Porridge pianificato",
                            macros=CoreMacros(kcal=400, protein_g=25, carbs_g=50, fat_g=10, fiber_g=6),
                            status=PlanItemStatus.PLANNED,
                        )
                    ],
                )
            ],
        )
    )

    await client.send_json({"id": 82, "type": f"{DOMAIN}/get_plan"})
    msg82 = await client.receive_json()
    assert msg82["success"] is True
    assert msg82["result"]["plan"]["days"][0]["items"][0]["covered_by_log"] is False

    # Log an off-plan Colazione item -> dashboard & get_plan report covered_by_log = True
    await client.send_json(
        {
            "id": 83,
            "type": f"{DOMAIN}/log_item",
            "food_id": rec["food_id"],
            "quantity": 1,
            "unit": "slice",
            "state": "ready_to_eat",
            "meal_slot": "Colazione",
        }
    )
    msg83 = await client.receive_json()
    assert msg83["success"] is True
    off_col_log_id = msg83["result"]["meal_log"]["log_id"]

    await client.send_json({"id": 84, "type": f"{DOMAIN}/dashboard"})
    msg84 = await client.receive_json()
    assert msg84["success"] is True
    assert msg84["result"]["planned_today"][0]["covered_by_log"] is True

    # Delete off-plan Colazione -> covered_by_log flips back to False automatically
    await client.send_json({"id": 85, "type": f"{DOMAIN}/delete_meal", "log_id": off_col_log_id})
    msg85 = await client.receive_json()
    assert msg85["success"] is True

    await client.send_json({"id": 86, "type": f"{DOMAIN}/get_plan"})
    msg86 = await client.receive_json()
    assert msg86["success"] is True
    assert msg86["result"]["plan"]["days"][0]["items"][0]["covered_by_log"] is False

    # HA service save_recipe & delete_recipe
    svc_rec = await hass.services.async_call(
        DOMAIN,
        "save_recipe",
        {
            "name": "Porridge espresso",
            "servings": 1,
            "ingredients": [{"food_id": "seed_oats_raw", "name": "Fiocchi d'avena", "quantity": 60, "unit": "g"}],
        },
        context=Context(user_id=hass_admin_user.id),
        blocking=True,
        return_response=True,
    )
    assert svc_rec is not None
    svc_rec_id = svc_rec["recipe"]["recipe_id"]

    del_rec = await hass.services.async_call(
        DOMAIN,
        "delete_recipe",
        {"recipe_id": svc_rec_id},
        context=Context(user_id=hass_admin_user.id),
        blocking=True,
        return_response=True,
    )
    assert del_rec == {"deleted": True}

    await client.send_json({"id": 87, "type": f"{DOMAIN}/delete_recipe", "recipe_id": rec["recipe_id"]})
    msg87 = await client.receive_json()
    assert msg87["success"] is True
    assert msg87["result"]["deleted"] is True


async def test_delete_meal_feedback_isolation_and_non_dashboard_ws_decoupling(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_admin_user: MockUser,
) -> None:
    """Verify delete_meal_feedback user isolation and non-dashboard WS refresh decoupling."""
    await setup_hub_and_persons(
        hass,
        persons=[
            {
                CONF_PERSON_ID: "person_admin",
                CONF_DISPLAY_NAME: "AdminUser",
                CONF_HA_USER_ID: hass_admin_user.id,
                CONF_LANGUAGE_OVERRIDE: "it",
            },
            {
                CONF_PERSON_ID: "person_giulia",
                CONF_DISPLAY_NAME: "Giulia",
                CONF_HA_USER_ID: "other_user_id",
                CONF_LANGUAGE_OVERRIDE: "en",
            },
        ],
    )
    runtime = hass.data[DOMAIN]
    client = await hass_ws_client(hass)

    # 1. Create meal feedback for both users and verify strict per-person delete isolation
    await client.send_json(
        {
            "id": 100,
            "type": f"{DOMAIN}/set_meal_feedback",
            "title": "Pasta al pesto",
            "rating": "like",
        }
    )
    fb_admin_resp = await client.receive_json()
    assert fb_admin_resp["success"] is True
    admin_fb_id = fb_admin_resp["result"]["feedback"]["feedback_id"]

    await client.send_json(
        {
            "id": 101,
            "type": f"{DOMAIN}/set_meal_feedback",
            "person_id": "person_giulia",
            "title": "Avocado Toast",
            "rating": "dislike",
        }
    )
    fb_giulia_resp = await client.receive_json()
    assert fb_giulia_resp["success"] is True
    giulia_fb_id = fb_giulia_resp["result"]["feedback"]["feedback_id"]

    # AdminUser cannot delete Giulia's feedback
    await client.send_json(
        {
            "id": 102,
            "type": f"{DOMAIN}/delete_meal_feedback",
            "feedback_id": giulia_fb_id,
        }
    )
    cross_del_resp = await client.receive_json()
    assert cross_del_resp["success"] is True
    assert cross_del_resp["result"]["deleted"] is False

    # Giulia's feedback remains intact
    await client.send_json(
        {
            "id": 103,
            "type": f"{DOMAIN}/get_preferences",
            "person_id": "person_giulia",
        }
    )
    giulia_prefs = await client.receive_json()
    assert giulia_prefs["success"] is True
    assert any(
        fb["feedback_id"] == giulia_fb_id for fb in giulia_prefs["result"]["feedback"]
    )

    # AdminUser deletes own feedback cleanly; repeat delete returns False
    await client.send_json(
        {
            "id": 104,
            "type": f"{DOMAIN}/delete_meal_feedback",
            "feedback_id": admin_fb_id,
        }
    )
    own_del_resp = await client.receive_json()
    assert own_del_resp["success"] is True
    assert own_del_resp["result"]["deleted"] is True

    await client.send_json(
        {
            "id": 105,
            "type": f"{DOMAIN}/delete_meal_feedback",
            "feedback_id": admin_fb_id,
        }
    )
    repeat_del_resp = await client.receive_json()
    assert repeat_del_resp["success"] is True
    assert repeat_del_resp["result"]["deleted"] is False

    # 2. Recipe & shopping WS mutations emit EVENT_DATA_UPDATED without refreshing coordinator
    events_received: list[dict[str, object]] = []
    unsub = hass.bus.async_listen(
        EVENT_DATA_UPDATED, lambda ev: events_received.append(dict(ev.data))
    )
    admin_coord = runtime.persons["person_admin"].coordinator
    try:
        with patch.object(
            admin_coord,
            "async_refresh",
            new=AsyncMock(wraps=admin_coord.async_refresh),
        ) as refresh_spy:
            await client.send_json(
                {
                    "id": 106,
                    "type": f"{DOMAIN}/save_recipe",
                    "name": "Overnight Oats",
                    "servings": 2,
                    "ingredients": [
                        {
                            "food_id": "seed_oats_raw",
                            "name": "Fiocchi d'avena",
                            "quantity": 100,
                            "unit": "g",
                            "state": "raw",
                        }
                    ],
                }
            )
            save_rec_resp = await client.receive_json()
            assert save_rec_resp["success"] is True
            recipe_id = save_rec_resp["result"]["recipe"]["recipe_id"]

            await client.send_json(
                {
                    "id": 107,
                    "type": f"{DOMAIN}/generate_shopping_draft",
                }
            )
            gen_shop_resp = await client.receive_json()
            assert gen_shop_resp["success"] is True

            await client.send_json(
                {
                    "id": 108,
                    "type": f"{DOMAIN}/delete_recipe",
                    "recipe_id": recipe_id,
                }
            )
            del_rec_resp = await client.receive_json()
            assert del_rec_resp["success"] is True
            assert del_rec_resp["result"]["deleted"] is True

            # Non-existent delete_meal / restore_meal should not notify or refresh
            await client.send_json(
                {
                    "id": 109,
                    "type": f"{DOMAIN}/delete_meal",
                    "log_id": "missing_log_id",
                }
            )
            miss_del_resp = await client.receive_json()
            assert miss_del_resp["success"] is True
            assert miss_del_resp["result"]["deleted"] is False

            await client.send_json(
                {
                    "id": 110,
                    "type": f"{DOMAIN}/restore_meal",
                    "log_id": "missing_log_id",
                }
            )
            miss_res_resp = await client.receive_json()
            assert miss_res_resp["success"] is True
            assert miss_res_resp["result"]["restored"] is False

            await hass.async_block_till_done()
            assert refresh_spy.call_count == 0
    finally:
        unsub()

    reasons = [e.get("reason") for e in events_received]
    assert "ws_save_recipe" in reasons
    assert "ws_generate_shopping_draft" in reasons
    assert "ws_delete_recipe" in reasons
    assert "ws_delete_meal" not in reasons
    assert "ws_restore_meal" not in reasons


async def test_ws_wave3_override_food_sugars_food_meta_and_trends(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_admin_user: MockUser,
) -> None:
    """Verify Features #1, #3, #4 on WS: sugars, override_food COALESCE/merge, food_meta, trends g/kg."""
    await setup_hub_and_persons(
        hass,
        hub_data={
            CONF_LLM_PROVIDER: LLM_PROVIDER_OLLAMA,
            CONF_LLM_MODEL: "qwen2.5:14b",
        },
        persons=[
            {
                CONF_PERSON_ID: "person_admin",
                CONF_DISPLAY_NAME: "AdminUser",
                CONF_HA_USER_ID: hass_admin_user.id,
                CONF_LANGUAGE_OVERRIDE: "it",
                CONF_MEAL_SLOTS: "Colazione, Pranzo, Spuntino, Cena",
            }
        ],
    )
    client = await hass_ws_client(hass)

    # 1. save_food (global) with sugars_g_per_100g & custom_portions
    await client.send_json(
        {
            "id": 200,
            "type": f"{DOMAIN}/save_food",
            "name": "Granola Proteica Test",
            "category": "bakery",
            "kcal_per_100g": 410,
            "protein_g_per_100g": 18,
            "carbs_g_per_100g": 52,
            "fat_g_per_100g": 12,
            "fiber_g_per_100g": 8,
            "sugars_g_per_100g": 12.5,
            "custom_portions": {"jar": 150},
            "scope": "global",
        }
    )
    save_resp = await client.receive_json()
    assert save_resp["success"] is True
    saved_food = save_resp["result"]["food"]
    food_id = saved_food["food_id"]
    assert saved_food["macros_per_100g"]["sugars_g"] == pytest.approx(12.5)
    assert saved_food["food_portions"]["jar"] == pytest.approx(150.0)

    # 2. override_food initial partial override (macros + sugars + alias + 1 portion)
    await client.send_json(
        {
            "id": 201,
            "type": f"{DOMAIN}/override_food",
            "food_id": food_id,
            "preferred_alias": "Mia Granola",
            "kcal_per_100g": 390,
            "sugars_g_per_100g": 9.0,
            "custom_portions": {"cup": 60},
        }
    )
    ovr1 = await client.receive_json()
    assert ovr1["success"] is True
    food1 = ovr1["result"]["food"]
    assert food1["has_override"] is True
    assert food1["preferred_alias"] == "Mia Granola"
    assert food1["macros_per_100g"]["kcal"] == pytest.approx(390.0)
    assert food1["macros_per_100g"]["sugars_g"] == pytest.approx(9.0)
    assert food1["person_portions"] == {"cup": 60.0}

    # 3. 1-tap Remember Portion: override_food with ONLY food_id + custom_portions (merge=True default)
    # Must preserve existing kcal/sugars/alias via SQLite COALESCE AND keep "cup" alongside "bowl"
    await client.send_json(
        {
            "id": 202,
            "type": f"{DOMAIN}/override_food",
            "food_id": food_id,
            "custom_portions": {"bowl": 85},
        }
    )
    ovr2 = await client.receive_json()
    assert ovr2["success"] is True
    food2 = ovr2["result"]["food"]
    assert food2["preferred_alias"] == "Mia Granola"
    assert food2["macros_per_100g"]["kcal"] == pytest.approx(390.0)
    assert food2["macros_per_100g"]["sugars_g"] == pytest.approx(9.0)
    assert food2["person_portions"] == {"cup": 60.0, "bowl": 85.0}

    # 4. override_food with merge_custom_portions=False replaces portions while preserving macros
    await client.send_json(
        {
            "id": 203,
            "type": f"{DOMAIN}/override_food",
            "food_id": food_id,
            "custom_portions": {"portion": 50},
            "merge_custom_portions": False,
        }
    )
    ovr3 = await client.receive_json()
    assert ovr3["success"] is True
    food3 = ovr3["result"]["food"]
    assert food3["macros_per_100g"]["kcal"] == pytest.approx(390.0)
    assert food3["macros_per_100g"]["sugars_g"] == pytest.approx(9.0)
    assert food3["person_portions"] == {"portion": 50.0}

    # Missing food_id returns not_found ActionError
    await client.send_json(
        {
            "id": 204,
            "type": f"{DOMAIN}/override_food",
            "food_id": "nonexistent_food_id",
            "custom_portions": {"cup": 100},
        }
    )
    ovr_missing = await client.receive_json()
    assert ovr_missing["success"] is False
    assert ovr_missing["error"]["code"] == "not_found"

    # 5. Log the overridden food + verify dashboard surfaces sugars_g & food_meta batch map
    await client.send_json(
        {
            "id": 205,
            "type": f"{DOMAIN}/log_item",
            "food_id": food_id,
            "quantity": 2,
            "unit": "portion",
            "state": "ready_to_eat",
            "meal_slot": "Colazione",
        }
    )
    log_resp = await client.receive_json()
    assert log_resp["success"] is True
    assert log_resp["result"]["meal_log"]["total_macros"]["sugars_g"] == pytest.approx(9.0)

    # 6. Log free-text item with unknown unit + LLM estimated_grams -> warning_code="estimated_portion"
    est_json = json.dumps(
        {
            "meal_slot": "Spuntino",
            "items": [
                {
                    "name": "Granola Proteica Test",
                    "quantity": 1,
                    "unit": "scodella",
                    "preparation_state": "ready_to_eat",
                    "estimated_grams": 75,
                }
            ],
        }
    )
    with patch(
        "custom_components.ha_calories_buddy.core.llm.ollama_client.OllamaClient._raw_structured_completion",
        return_value=est_json,
    ):
        await client.send_json(
            {
                "id": 206,
                "type": f"{DOMAIN}/log_text",
                "text": "1 scodella di granola proteica",
            }
        )
        est_resp = await client.receive_json()
    assert est_resp["success"] is True
    assert est_resp["result"]["needs_confirmation"] is True
    est_meal_id = est_resp["result"]["meal_log"]["log_id"]
    est_item = est_resp["result"]["meal_log"]["items"][0]
    assert est_item["warning_code"] == "estimated_portion"
    assert est_item["resolved_grams_ref"] == pytest.approx(75.0)

    # Confirm the pending estimated-portion meal so its sugars count toward consumed totals & trends
    await client.send_json(
        {"id": 207, "type": f"{DOMAIN}/confirm_meal", "log_id": est_meal_id}
    )
    conf_est = await client.receive_json()
    assert conf_est["success"] is True
    assert conf_est["result"]["meal_log"]["status"] == "confirmed"

    await client.send_json({"id": 208, "type": f"{DOMAIN}/dashboard"})
    dash_resp = await client.receive_json()
    assert dash_resp["success"] is True
    dash = dash_resp["result"]
    assert dash["is_today"] is True
    assert dash["date"] == dash["today"]
    assert dash["totals"]["consumed"]["sugars_g"] == pytest.approx(15.75, abs=0.1)
    assert food_id in dash["food_meta"]
    meta = dash["food_meta"][food_id]
    assert meta["category"] == "bakery"
    assert meta["food_portions"]["jar"] == pytest.approx(150.0)
    assert meta["person_portions"] == {"portion": 50.0}
    assert meta["sugars_g"] == pytest.approx(9.0)

    # 7. Feature #1: get_trends exposes reference_weight_kg, g/kg metrics, and sugars_g
    await client.send_json({"id": 209, "type": f"{DOMAIN}/log_weight", "weight_kg": 80.0})
    w_resp = await client.receive_json()
    assert w_resp["success"] is True

    await client.send_json({"id": 210, "type": f"{DOMAIN}/get_trends", "days": 14})
    trends_resp = await client.receive_json()
    assert trends_resp["success"] is True
    trends = trends_resp["result"]["trends"]
    assert trends["reference_weight_kg"] == pytest.approx(80.0)
    assert trends["avg_protein_g_per_kg"] is not None
    assert trends["avg_carbs_g_per_kg"] is not None
    assert trends["avg_fat_g_per_kg"] is not None
    assert trends["avg_fiber_g_per_kg"] is not None
    assert trends["avg_sugars_g"] == pytest.approx(15.75, abs=0.1)
    assert trends["avg_sugars_g_per_kg"] == pytest.approx(15.75 / 80.0, abs=0.02)
    today_point = next(p for p in trends["points"] if p["point_date"] == dash["today"])
    assert today_point["sugars_g"] == pytest.approx(15.75, abs=0.1)


async def test_ws_wave3_auto_rebalance_planned_meta_and_historical_diary(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_admin_user: MockUser,
) -> None:
    """Verify Feature #2 auto-rebalance/planned_today_meta and Feature #7 historical diary/weight."""
    await setup_hub_and_persons(
        hass,
        persons=[
            {
                CONF_PERSON_ID: "person_admin",
                CONF_DISPLAY_NAME: "AdminUser",
                CONF_HA_USER_ID: hass_admin_user.id,
                CONF_LANGUAGE_OVERRIDE: "it",
                CONF_MEAL_SLOTS: "Colazione, Pranzo, Spuntino, Cena",
            }
        ],
    )
    runtime = hass.data[DOMAIN]
    client = await hass_ws_client(hass)
    today_d = dt_util.now().date()
    past_d = today_d - timedelta(days=3)
    future_d = today_d + timedelta(days=2)

    # Seed an active meal plan for today with scalable ingredients on Cena
    dinner_ings = [
        PlannedIngredient(
            food_id="seed_chicken_breast",
            name="Petto di pollo",
            grams=200.0,
            base_grams=200.0,
            preparation_state=PreparationState.RAW,
            role=IngredientRole.PROTEIN_ANCHOR,
            macros=CoreMacros(kcal=220, protein_g=46, carbs_g=0, fat_g=2.4, fiber_g=0, sugars_g=0),
        ).model_dump(mode="json"),
        PlannedIngredient(
            food_id="seed_basmati_rice",
            name="Riso basmati",
            grams=100.0,
            base_grams=100.0,
            preparation_state=PreparationState.RAW,
            role=IngredientRole.CARB_ANCHOR,
            macros=CoreMacros(kcal=350, protein_g=7.5, carbs_g=78, fat_g=0.8, fiber_g=1.2, sugars_g=0.4),
        ).model_dump(mode="json"),
        PlannedIngredient(
            food_id="seed_olive_oil",
            name="Olio extravergine di oliva",
            grams=15.0,
            base_grams=15.0,
            preparation_state=PreparationState.READY_TO_EAT,
            role=IngredientRole.FAT_ANCHOR,
            macros=CoreMacros(kcal=135, protein_g=0, carbs_g=0, fat_g=15, fiber_g=0, sugars_g=0),
        ).model_dump(mode="json"),
    ]
    await runtime.plan_repo.save_plan(
        CoreMealPlan(
            plan_id="plan_w3_rebal",
            person_id="person_admin",
            start_date=today_d,
            end_date=today_d + timedelta(days=1),
            status="active",
            days=[
                CoreMealPlanDay(
                    plan_day_id="day_w3_0",
                    plan_id="plan_w3_rebal",
                    plan_date=today_d,
                    target_macros=CoreMacros(kcal=2000, protein_g=150, carbs_g=210, fat_g=60, fiber_g=28),
                    items=[
                        CoreMealPlanItem(
                            plan_item_id="pitem_w3_col",
                            plan_day_id="day_w3_0",
                            meal_slot="Colazione",
                            title="Porridge",
                            macros=CoreMacros(kcal=400, protein_g=25, carbs_g=50, fat_g=10, fiber_g=6, sugars_g=8),
                            status=PlanItemStatus.PLANNED,
                        ),
                        CoreMealPlanItem(
                            plan_item_id="pitem_w3_pra",
                            plan_day_id="day_w3_0",
                            meal_slot="Pranzo",
                            title="Pasta e tonno",
                            macros=CoreMacros(kcal=650, protein_g=45, carbs_g=80, fat_g=14, fiber_g=5, sugars_g=4),
                            status=PlanItemStatus.PLANNED,
                        ),
                        CoreMealPlanItem(
                            plan_item_id="pitem_w3_cen",
                            plan_day_id="day_w3_0",
                            meal_slot="Cena",
                            title="Pollo e riso",
                            ingredients_json=json.dumps(dinner_ings),
                            macros=CoreMacros(kcal=705, protein_g=53.5, carbs_g=78, fat_g=18.2, fiber_g=1.2, sugars_g=0.4),
                            status=PlanItemStatus.PLANNED,
                        ),
                    ],
                )
            ],
        )
    )

    # 1. Log a heavy Pranzo -> Colazione expires (Rule 1) and Cena deterministically auto-rebalances
    await client.send_json(
        {
            "id": 300,
            "type": f"{DOMAIN}/log_item",
            "food_id": "seed_olive_oil",
            "quantity": 120,
            "unit": "g",
            "state": "ready_to_eat",
            "meal_slot": "Pranzo",
        }
    )
    m_pranzo = await client.receive_json()
    assert m_pranzo["success"] is True
    pranzo_log_id = m_pranzo["result"]["meal_log"]["log_id"]

    await client.send_json({"id": 301, "type": f"{DOMAIN}/dashboard"})
    d1 = (await client.receive_json())["result"]
    meta1 = d1["planned_today_meta"]
    assert meta1["expired_count"] >= 1
    assert meta1["budget_reached"] is False
    assert meta1["auto_rebalanced"] is True
    planned_slots_1 = {p["meal_slot"] for p in d1["planned_today"]}
    assert "Colazione" not in planned_slots_1
    assert "Pranzo" in planned_slots_1
    assert "Cena" in planned_slots_1
    pranzo_planned = next(p for p in d1["planned_today"] if p["meal_slot"] == "Pranzo")
    assert pranzo_planned["covered_by_log"] is True
    cena_after_pranzo = next(p for p in d1["planned_today"] if p["meal_slot"] == "Cena")
    cena_kcal_after_pranzo = cena_after_pranzo["macros"]["kcal"]

    # 2. Exceed daily budget completely -> budget_reached hides unlogged Cena while keeping covered Pranzo
    await client.send_json(
        {
            "id": 302,
            "type": f"{DOMAIN}/log_item",
            "food_id": "seed_olive_oil",
            "quantity": 250,
            "unit": "g",
            "state": "ready_to_eat",
            "meal_slot": "Spuntino",
        }
    )
    m_huge = await client.receive_json()
    assert m_huge["success"] is True
    huge_log_id = m_huge["result"]["meal_log"]["log_id"]

    await client.send_json({"id": 303, "type": f"{DOMAIN}/dashboard"})
    d_budget = (await client.receive_json())["result"]
    assert d_budget["planned_today_meta"]["budget_reached"] is True
    assert d_budget["planned_today_meta"]["budget_suppressed_count"] >= 1
    assert all(p["covered_by_log"] for p in d_budget["planned_today"])

    # Delete huge snack -> Cena re-appears cleanly and re-scales via base_grams
    await client.send_json(
        {"id": 304, "type": f"{DOMAIN}/delete_meal", "log_id": huge_log_id}
    )
    assert (await client.receive_json())["result"]["deleted"] is True

    await client.send_json({"id": 305, "type": f"{DOMAIN}/dashboard"})
    d_recovered = (await client.receive_json())["result"]
    assert d_recovered["planned_today_meta"]["budget_reached"] is False
    cena_recovered = next(p for p in d_recovered["planned_today"] if p["meal_slot"] == "Cena")
    assert cena_recovered["macros"]["kcal"] == pytest.approx(cena_kcal_after_pranzo, abs=15.0)
    assert pranzo_log_id

    # 3. Feature #7: Past-date log_item skips today auto-rebalance & invalidates history cache
    coord = runtime.persons["person_admin"].coordinator
    with patch.object(
        coord,
        "invalidate_history_cache",
        wraps=coord.invalidate_history_cache,
    ) as inv_spy:
        await client.send_json(
            {
                "id": 306,
                "type": f"{DOMAIN}/log_item",
                "food_id": "seed_banana",
                "quantity": 150,
                "unit": "g",
                "state": "ready_to_eat",
                "meal_slot": "Colazione",
                "date": past_d.isoformat(),
            }
        )
        m_past = await client.receive_json()
        assert m_past["success"] is True
        assert inv_spy.call_count >= 1

    # Today's Cena was NOT modified by past-date meal mutation
    await client.send_json({"id": 307, "type": f"{DOMAIN}/dashboard"})
    d_today_after_past = (await client.receive_json())["result"]
    cena_after_past = next(
        p for p in d_today_after_past["planned_today"] if p["meal_slot"] == "Cena"
    )
    assert cena_after_past["macros"]["kcal"] == pytest.approx(
        cena_recovered["macros"]["kcal"], abs=0.1
    )

    # 4. Feature #7: Historical log_weight(date=past_date) + future-date rejection + dashboard(date)
    await client.send_json(
        {
            "id": 308,
            "type": f"{DOMAIN}/log_weight",
            "weight_kg": 76.5,
            "date": past_d.isoformat(),
        }
    )
    w_past = await client.receive_json()
    assert w_past["success"] is True
    assert w_past["result"]["snapshot"]["snap_date"] == past_d.isoformat()
    assert w_past["result"]["snapshot"]["weight_kg"] == pytest.approx(76.5)

    await client.send_json(
        {
            "id": 309,
            "type": f"{DOMAIN}/log_weight",
            "weight_kg": 76.0,
            "date": future_d.isoformat(),
        }
    )
    w_future = await client.receive_json()
    assert w_future["success"] is False
    assert w_future["error"]["code"] == "invalid_input"

    await client.send_json(
        {
            "id": 310,
            "type": f"{DOMAIN}/dashboard",
            "date": past_d.isoformat(),
        }
    )
    d_past = (await client.receive_json())["result"]
    assert d_past["is_today"] is False
    assert d_past["date"] == past_d.isoformat()
    assert d_past["today"] == today_d.isoformat()
    assert len(d_past["meals"]) == 1
    assert d_past["totals"]["consumed"]["kcal"] > 0
    assert "seed_banana" in d_past["food_meta"]
    assert d_past["biometrics"]["weight_kg"] == pytest.approx(76.5)

    # 5. set_training_day & save_workout_item (including mobility/sport enum values)
    await client.send_json(
        {
            "id": 311,
            "type": f"{DOMAIN}/save_workout_item",
            "weekday": (today_d + timedelta(days=1)).weekday(),
            "title": "Morning Mobility Flow",
            "activity_type": "mobility",
            "duration_min": 30,
            "time_of_day": "07:30",
        }
    )
    wrk_save = await client.receive_json()
    assert wrk_save["success"] is True
    assert wrk_save["result"]["workout"]["activity_type"] == "mobility"

    await client.send_json(
        {
            "id": 312,
            "type": f"{DOMAIN}/set_training_day",
            "is_training_day": True,
        }
    )
    td_resp = await client.receive_json()
    assert td_resp["success"] is True
    assert td_resp["result"]["is_training_day"] is True
    assert td_resp["result"]["training_day_source"] == "manual_on"


async def test_ws_wave3_compact_shopping_recipes_summary_and_dedup_preferences(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_admin_user: MockUser,
) -> None:
    """Verify compact shopping delta, list_recipes(summary_only) + get_recipe, and dedup preferences."""
    await setup_hub_and_persons(
        hass,
        persons=[
            {
                CONF_PERSON_ID: "person_admin",
                CONF_DISPLAY_NAME: "AdminUser",
                CONF_HA_USER_ID: hass_admin_user.id,
                CONF_LANGUAGE_OVERRIDE: "it",
            }
        ],
    )
    runtime = hass.data[DOMAIN]
    client = await hass_ws_client(hass)

    # 1. Recipes: save_recipe -> list_recipes(summary_only=True/False) + get_recipe + food_meta
    await client.send_json(
        {
            "id": 400,
            "type": f"{DOMAIN}/save_recipe",
            "name": "Banana Oats Pancakes",
            "category": "bakery",
            "servings": 2,
            "serving_unit": "serving",
            "ingredients": [
                {"food_id": "seed_rolled_oats_raw", "name": "Avena", "quantity": 80, "unit": "g", "state": "raw"},
                {"food_id": "seed_banana", "name": "Banana", "quantity": 120, "unit": "g", "state": "ready_to_eat"},
            ],
        }
    )
    rec_save = await client.receive_json()
    assert rec_save["success"] is True
    recipe_id = rec_save["result"]["recipe"]["recipe_id"]

    await client.send_json(
        {"id": 401, "type": f"{DOMAIN}/list_recipes", "summary_only": True}
    )
    sum_resp = await client.receive_json()
    assert sum_resp["success"] is True
    assert "food_meta" not in sum_resp["result"]
    assert sum_resp["result"]["total_count"] == 1
    assert sum_resp["result"]["has_more"] is False
    rec_summary = sum_resp["result"]["recipes"][0]
    assert "ingredients" not in rec_summary
    assert rec_summary["ingredient_count"] == 2
    assert "sugars_g" in rec_summary["total_macros"]
    assert "sugars_g" in rec_summary["macros_per_serving"]

    await client.send_json(
        {"id": 402, "type": f"{DOMAIN}/list_recipes", "summary_only": False}
    )
    full_resp = await client.receive_json()
    assert full_resp["success"] is True
    assert len(full_resp["result"]["recipes"][0]["ingredients"]) == 2
    assert "seed_rolled_oats_raw" in full_resp["result"]["food_meta"]
    assert "seed_banana" in full_resp["result"]["food_meta"]

    await client.send_json(
        {"id": 403, "type": f"{DOMAIN}/get_recipe", "recipe_id": recipe_id}
    )
    get_rec_resp = await client.receive_json()
    assert get_rec_resp["success"] is True
    assert get_rec_resp["result"]["recipe"]["recipe_id"] == recipe_id
    assert len(get_rec_resp["result"]["recipe"]["ingredients"]) == 2
    assert "seed_banana" in get_rec_resp["result"]["food_meta"]
    assert get_rec_resp["result"]["food_meta"]["seed_banana"]["sugars_g"] is not None

    await client.send_json(
        {"id": 404, "type": f"{DOMAIN}/get_recipe", "recipe_id": "missing_recipe"}
    )
    miss_rec_resp = await client.receive_json()
    assert miss_rec_resp["success"] is False
    assert miss_rec_resp["error"]["code"] == "not_found"

    # 2. Shopping: compact=True returns delta without full draft; compact=False includes full draft
    await client.send_json(
        {
            "id": 405,
            "type": f"{DOMAIN}/add_shopping_item",
            "label": "Latte scremato",
            "quantity": 1,
            "unit": "l",
        }
    )
    add1 = await client.receive_json()
    assert add1["success"] is True
    draft_id = add1["result"]["draft"]["draft_id"]

    await client.send_json(
        {
            "id": 406,
            "type": f"{DOMAIN}/add_shopping_item",
            "draft_id": draft_id,
            "label": "Uova",
            "quantity": 6,
            "unit": "pcs",
        }
    )
    add2 = await client.receive_json()
    assert add2["success"] is True
    item_id = add2["result"]["draft"]["items"][0]["draft_item_id"]

    await client.send_json(
        {
            "id": 407,
            "type": f"{DOMAIN}/update_shopping_item",
            "draft_id": draft_id,
            "draft_item_id": item_id,
            "checked": False,
            "compact": True,
        }
    )
    compact_resp = await client.receive_json()
    assert compact_resp["success"] is True
    assert "draft" not in compact_resp["result"]
    assert compact_resp["result"]["draft_id"] == draft_id
    assert compact_resp["result"]["item"]["draft_item_id"] == item_id
    assert compact_resp["result"]["item"]["checked"] is False
    assert compact_resp["result"]["checked_count"] == 1
    assert compact_resp["result"]["total_count"] == 2

    await client.send_json(
        {
            "id": 408,
            "type": f"{DOMAIN}/update_shopping_item",
            "draft_id": draft_id,
            "draft_item_id": item_id,
            "checked": True,
            "compact": False,
        }
    )
    full_shop_resp = await client.receive_json()
    assert full_shop_resp["success"] is True
    assert "draft" in full_shop_resp["result"]
    assert full_shop_resp["result"]["item"]["checked"] is True
    assert full_shop_resp["result"]["checked_count"] == 2
    assert full_shop_resp["result"]["total_count"] == 2

    # Bounded date span check on generate_shopping_draft (> 31 days rejected)
    today_d = dt_util.now().date()
    await client.send_json(
        {
            "id": 409,
            "type": f"{DOMAIN}/generate_shopping_draft",
            "start_date": today_d.isoformat(),
            "end_date": (today_d + timedelta(days=45)).isoformat(),
        }
    )
    bad_span = await client.receive_json()
    assert bad_span["success"] is False
    assert bad_span["error"]["code"] == "invalid_input"

    # 3. Deduplicated get_preferences: each repo query runs exactly once
    await client.send_json(
        {
            "id": 410,
            "type": f"{DOMAIN}/upsert_preference",
            "scope": "person",
            "target_type": "ingredient",
            "target_value": "Arachidi",
            "stance": "allergy",
        }
    )
    assert (await client.receive_json())["success"] is True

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
        await client.send_json({"id": 411, "type": f"{DOMAIN}/get_preferences"})
        prefs_resp = await client.receive_json()
        assert prefs_resp["success"] is True
        assert "Arachidi" in prefs_resp["result"]["context"]["hard_constraints"]
        assert pref_spy.call_count == 1
        assert fb_spy.call_count == 1


async def test_ws_wave3_strict_probatio_rejections_and_structured_error_logging(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    hass_admin_user: MockUser,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Verify strict probatio schema rejections and centralized ActionError warning logs."""
    await setup_hub_and_persons(
        hass,
        persons=[
            {
                CONF_PERSON_ID: "person_admin",
                CONF_DISPLAY_NAME: "AdminUser",
                CONF_HA_USER_ID: hass_admin_user.id,
                CONF_LANGUAGE_OVERRIDE: "it",
            }
        ],
    )
    client = await hass_ws_client(hass)

    invalid_messages = [
        {"type": f"{DOMAIN}/log_item", "food_id": "seed_banana", "quantity": 0},
        {"type": f"{DOMAIN}/log_item", "food_id": "seed_banana", "quantity": -10},
        {"type": f"{DOMAIN}/log_item", "food_id": "seed_banana", "quantity": 100, "state": "fried"},
        {"type": f"{DOMAIN}/log_item", "food_id": "seed_banana", "quantity": 100, "date": "2026-99-99"},
        {"type": f"{DOMAIN}/dashboard", "date": "not-a-date"},
        {"type": f"{DOMAIN}/rebalance_today", "spread_days": 9},
        {"type": f"{DOMAIN}/rebalance_today", "spread_days": 1},
        {"type": f"{DOMAIN}/log_text", "text": "   "},
        {"type": f"{DOMAIN}/log_text", "text": "a" * 1500},
        {
            "type": f"{DOMAIN}/save_food",
            "name": "Bad Macros",
            "kcal_per_100g": 100,
            "protein_g_per_100g": -1,
            "carbs_g_per_100g": 10,
            "fat_g_per_100g": 5,
        },
        {
            "type": f"{DOMAIN}/save_food",
            "name": "Bad Sugars",
            "kcal_per_100g": 100,
            "protein_g_per_100g": 10,
            "carbs_g_per_100g": 10,
            "fat_g_per_100g": 5,
            "sugars_g_per_100g": -0.5,
        },
        {"type": f"{DOMAIN}/override_food", "food_id": "seed_banana", "custom_portions": {"slice": -5}},
        {"type": f"{DOMAIN}/save_recipe", "name": "Empty", "ingredients": []},
        {"type": f"{DOMAIN}/log_weight", "weight_kg": 5.0},
        {"type": f"{DOMAIN}/log_weight", "weight_kg": 500.0},
        {"type": f"{DOMAIN}/log_weight", "weight_kg": 75.0, "date": "bad-date"},
        {"type": f"{DOMAIN}/save_workout_item", "weekday": 7, "title": "Run"},
        {"type": f"{DOMAIN}/save_workout_item", "weekday": 1, "title": "Run", "time_of_day": "25:99"},
        {"type": f"{DOMAIN}/save_workout_item", "weekday": 1, "title": "Run", "duration_min": 1},
        {"type": f"{DOMAIN}/get_trends", "days": 0},
        {"type": f"{DOMAIN}/get_trends", "days": 500},
    ]

    for idx, payload in enumerate(invalid_messages, start=500):
        await client.send_json({"id": idx, **payload})
        resp = await client.receive_json()
        assert resp["success"] is False, f"Expected schema rejection for {payload}"
        assert resp["error"]["code"] == "invalid_format", f"Unexpected error for {payload}: {resp}"

    # Centralized ActionError handling emits low-cardinality structured warning log
    with caplog.at_level(logging.WARNING):
        await client.send_json(
            {"id": 600, "type": f"{DOMAIN}/confirm_meal", "log_id": "missing_meal_id"}
        )
        err_resp = await client.receive_json()

    assert err_resp["success"] is False
    assert err_resp["error"]["code"] == "not_found"
    ws_err_logs = [r for r in caplog.records if r.msg == "ws_command_failed"]
    assert ws_err_logs
    rec = ws_err_logs[-1]
    assert getattr(rec, "command", None) == "confirm_meal"
    assert getattr(rec, "error_code", None) == "not_found"
    assert getattr(rec, "error_type", None) == "ResourceNotFoundError"
