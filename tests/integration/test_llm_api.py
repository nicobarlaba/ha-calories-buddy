"""Integration tests for Home Assistant Assist llm.API tools."""

from __future__ import annotations

import asyncio
import json
import logging
import sys
from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import probatio as vol
import pytest
from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import llm
from homeassistant.util import dt as dt_util

from custom_components.ha_calories_buddy.const import (
    CONF_DISPLAY_NAME,
    CONF_HA_USER_ID,
    CONF_LANGUAGE_OVERRIDE,
    CONF_LLM_MODEL,
    CONF_LLM_OVERRIDE_ENABLED,
    CONF_LLM_PROVIDER,
    CONF_PERSON_ID,
    DOMAIN,
    LLM_PROVIDER_NONE,
    LLM_PROVIDER_OLLAMA,
)
from custom_components.ha_calories_buddy.core.models import (
    DailyTotals,
    Macros,
    MealPlan,
    RebalanceResult,
    WorkoutActivityType,
    WorkoutScheduleItem,
)
from custom_components.ha_calories_buddy.runtime import DomainRuntime
from tests.integration.conftest import setup_hub_and_persons

_DETERMINISTIC_TOOLS = {
    "add_meal_item",
    "update_meal_item",
    "remove_meal_item",
    "get_today_nutrition_summary",
    "rebalance_today",
    "manage_shopping_list",
    "get_nutrition_trends",
    "manage_workouts",
}
_LLM_ONLY_TOOLS = {
    "log_meal",
    "suggest_meal",
    "generate_meal_plan",
    "swap_plan_meal",
}
_ALL_TOOLS = _DETERMINISTIC_TOOLS | _LLM_ONLY_TOOLS


def _fake_conversation_module() -> SimpleNamespace:
    return SimpleNamespace(
        ConversationTraceEventType=SimpleNamespace(TOOL_CALL="tool_call"),
        async_conversation_trace_append=lambda *_args, **_kwargs: None,
    )


def _openapi_properties(tool: llm.Tool) -> dict[str, Any]:
    spec = vol.to_openapi(tool.parameters, custom_serializer=llm.selector_serializer)
    assert spec["type"] == "object"
    props = spec.get("properties", {})
    assert isinstance(props, dict)
    return props


async def test_assist_llm_api_tools(hass: HomeAssistant) -> None:
    """Verify Assist llm.API registers 12 tools (3 split meal edit tools) and works end-to-end."""
    await setup_hub_and_persons(
        hass,
        hub_data={
            CONF_LLM_PROVIDER: LLM_PROVIDER_OLLAMA,
            CONF_LLM_MODEL: "qwen2.5:14b",
        },
        persons=[
            {
                CONF_PERSON_ID: "person_marco",
                CONF_DISPLAY_NAME: "Marco",
                CONF_HA_USER_ID: "uid_marco",
                CONF_LANGUAGE_OVERRIDE: "it",
            },
            {
                CONF_PERSON_ID: "person_giulia",
                CONF_DISPLAY_NAME: "Giulia",
                CONF_HA_USER_ID: "uid_giulia",
                CONF_LANGUAGE_OVERRIDE: "en",
            },
        ],
    )

    llm_ctx = llm.LLMContext(
        platform="conversation",
        context=Context(user_id="uid_marco"),
        language="it",
        assistant="conversation",
        device_id=None,
    )
    api_instance = await llm.async_get_api(hass, DOMAIN, llm_ctx)
    tool_names = {tool.name for tool in api_instance.tools}
    assert tool_names == _ALL_TOOLS
    assert "correct_last_meal" not in tool_names

    # Multi-person setup exposes optional `person` on every tool and serializes to OpenAPI cleanly
    for tool in api_instance.tools:
        props = _openapi_properties(tool)
        assert "person" in props

    parsed_lunch = json.dumps(
        {
            "meal_slot": "Pranzo",
            "items": [
                {
                    "name": "riso basmati",
                    "quantity": 80,
                    "unit": "g",
                    "preparation_state": "raw",
                },
                {
                    "name": "olio di oliva",
                    "quantity": 1,
                    "unit": "tbsp",
                    "preparation_state": "ready_to_eat",
                },
                {
                    "name": "lenticchie cotte",
                    "quantity": 250,
                    "unit": "g",
                    "preparation_state": "cooked",
                },
            ],
        }
    )
    with (
        patch.dict(
            sys.modules,
            {"homeassistant.components.conversation": _fake_conversation_module()},
        ),
        patch(
            "custom_components.ha_calories_buddy.core.llm.ollama_client.OllamaClient._raw_structured_completion",
            return_value=parsed_lunch,
        ),
    ):
        log_res = await api_instance.async_call_tool(
            llm.ToolInput(
                tool_name="log_meal",
                tool_args={
                    "text": "A pranzo 80g riso basmati, 1 cucchiaio olio di oliva, 250g lenticchie cotte"
                },
            )
        )

        assert isinstance(log_res, llm.ToolResult)
        assert log_res.error is False
        assert log_res.data["person"] == "Marco"
        assert log_res.data["meal_slot"] == "Pranzo"
        assert log_res.data["status"] == "confirmed"
        assert log_res.data["kcal"] == pytest.approx(660.0, abs=1.0)
        assert float(log_res.data["fiber_g"]) > 0.0
        assert "sugars_g" in log_res.data
        assert float(log_res.data["sugars_g"]) >= 0.0

        # Update lentils from 250g to 150g AND move meal_slot to Cena via update_meal_item
        corr_res = await api_instance.async_call_tool(
            llm.ToolInput(
                tool_name="update_meal_item",
                tool_args={
                    "item_name": "Lenticchie",
                    "new_quantity": 150,
                    "new_meal_slot": "Cena",
                },
            )
        )
        assert corr_res.error is False
        assert corr_res.data["meal_slot"] == "Cena"
        assert corr_res.data["new_meal_kcal"] == pytest.approx(544.0, abs=1.0)

        # Replace Basmati Rice with Pasta via update_meal_item
        swap_res = await api_instance.async_call_tool(
            llm.ToolInput(
                tool_name="update_meal_item",
                tool_args={
                    "item_name": "Riso Basmati",
                    "replacement_food_name": "Pasta di Semola (Cruda)",
                },
            )
        )
        assert swap_res.error is False
        assert float(swap_res.data["new_meal_kcal"]) > 500.0

        # Remove Lentils via remove_meal_item
        remove_res = await api_instance.async_call_tool(
            llm.ToolInput(
                tool_name="remove_meal_item",
                tool_args={
                    "item_name": "Lenticchie",
                },
            )
        )
        assert remove_res.error is False
        assert remove_res.data["removed"] is True
        assert remove_res.data["meal_deleted"] is False
        assert float(remove_res.data["new_meal_kcal"]) < 420.0

        # Add forgotten ingredient to existing meal via add_meal_item
        add_res = await api_instance.async_call_tool(
            llm.ToolInput(
                tool_name="add_meal_item",
                tool_args={
                    "food_name": "Olio Extravergine di Oliva",
                    "quantity": 10,
                    "unit": "g",
                    "state": "ready_to_eat",
                },
            )
        )
        assert add_res.error is False
        assert add_res.data["added"] is True
        assert float(add_res.data["new_meal_kcal"]) > float(remove_res.data["new_meal_kcal"]) + 70.0

        # Query today summary including fiber and sugars metrics
        summary_res = await api_instance.async_call_tool(
            llm.ToolInput(tool_name="get_today_nutrition_summary", tool_args={})
        )
        assert summary_res.error is False
        assert summary_res.data["person"] == "Marco"
        assert summary_res.data["consumed_kcal"] == pytest.approx(
            float(add_res.data["new_meal_kcal"]), abs=1.0
        )
        assert float(summary_res.data["fiber_consumed_g"]) > 0.0
        assert float(summary_res.data["fiber_target_g"]) >= 20.0
        assert "sugars_consumed_g" in summary_res.data

        # Shared satellite without user_id -> returns clean ambiguity error
        anon_ctx = llm.LLMContext(
            platform="conversation",
            context=Context(user_id=None),
            language="it",
            assistant="conversation",
            device_id=None,
        )
        anon_api = await llm.async_get_api(hass, DOMAIN, anon_ctx)
        amb_res = await anon_api.async_call_tool(
            llm.ToolInput(tool_name="get_today_nutrition_summary", tool_args={})
        )
        assert amb_res.error is True
        assert "Multiple person profiles" in str(amb_res.data["error"])

    await hass.async_block_till_done()


async def test_assist_single_person_omits_person_param_and_auto_resolves(
    hass: HomeAssistant,
) -> None:
    """Single-person setups omit `person` from all tool schemas and auto-resolve the sole profile."""
    await setup_hub_and_persons(
        hass,
        hub_data={
            CONF_LLM_PROVIDER: LLM_PROVIDER_OLLAMA,
            CONF_LLM_MODEL: "qwen2.5:14b",
        },
        persons=[
            {
                CONF_PERSON_ID: "person_marco",
                CONF_DISPLAY_NAME: "Marco",
                CONF_HA_USER_ID: "uid_marco",
                CONF_LANGUAGE_OVERRIDE: "it",
            }
        ],
    )

    anon_ctx = llm.LLMContext(
        platform="conversation",
        context=Context(user_id=None),
        language="it",
        assistant="conversation",
        device_id=None,
    )
    api_instance = await llm.async_get_api(hass, DOMAIN, anon_ctx)
    assert {tool.name for tool in api_instance.tools} == _ALL_TOOLS

    for tool in api_instance.tools:
        props = _openapi_properties(tool)
        assert "person" not in props
        schema_keys = {
            k.schema if hasattr(k, "schema") else k for k in tool.parameters.schema
        }
        assert "person" not in schema_keys

    with patch.dict(
        sys.modules,
        {"homeassistant.components.conversation": _fake_conversation_module()},
    ):
        add_res = await api_instance.async_call_tool(
            llm.ToolInput(
                tool_name="add_meal_item",
                tool_args={
                    "food_name": "Mela",
                    "quantity": 150,
                    "unit": "g",
                    "meal_slot": "Spuntino",
                },
            )
        )
        assert add_res.error is False
        assert add_res.data["person"] == "Marco"
        assert add_res.data["added"] is True
        assert float(add_res.data["sugars_g"]) > 5.0

        summary_res = await api_instance.async_call_tool(
            llm.ToolInput(tool_name="get_today_nutrition_summary", tool_args={})
        )
        assert summary_res.error is False
        assert summary_res.data["person"] == "Marco"
        assert float(summary_res.data["sugars_consumed_g"]) > 5.0

    await hass.async_block_till_done()


async def test_assist_llm_disabled_filters_llm_only_tools_single_and_multi(
    hass: HomeAssistant,
) -> None:
    """When LLM is disabled, omit LLM-only tools while keeping all 8 deterministic tools active."""
    await setup_hub_and_persons(
        hass,
        hub_data={
            CONF_LLM_PROVIDER: LLM_PROVIDER_NONE,
        },
        persons=[
            {
                CONF_PERSON_ID: "person_marco",
                CONF_DISPLAY_NAME: "Marco",
                CONF_HA_USER_ID: "uid_marco",
                CONF_LANGUAGE_OVERRIDE: "it",
            }
        ],
    )

    ctx = llm.LLMContext(
        platform="conversation",
        context=Context(user_id="uid_marco"),
        language="it",
        assistant="conversation",
        device_id=None,
    )
    api_instance = await llm.async_get_api(hass, DOMAIN, ctx)
    tool_names = {tool.name for tool in api_instance.tools}
    assert tool_names == _DETERMINISTIC_TOOLS
    assert tool_names.isdisjoint(_LLM_ONLY_TOOLS)

    with patch.dict(
        sys.modules,
        {"homeassistant.components.conversation": _fake_conversation_module()},
    ):
        add_res = await api_instance.async_call_tool(
            llm.ToolInput(
                tool_name="add_meal_item",
                tool_args={
                    "food_name": "Riso Basmati",
                    "quantity": 80,
                    "unit": "g",
                    "state": "raw",
                    "meal_slot": "Pranzo",
                },
            )
        )
        assert add_res.error is False
        assert float(add_res.data["new_meal_kcal"]) > 250.0

        summary_res = await api_instance.async_call_tool(
            llm.ToolInput(tool_name="get_today_nutrition_summary", tool_args={})
        )
        assert summary_res.error is False
        assert summary_res.data["consumed_kcal"] == pytest.approx(
            float(add_res.data["new_meal_kcal"]), abs=1.0
        )

    await hass.async_block_till_done()


async def test_assist_per_person_llm_override_filtering(hass: HomeAssistant) -> None:
    """Per-person LLM disable hides LLM tools for that user while keeping them for enabled peers."""
    await setup_hub_and_persons(
        hass,
        hub_data={
            CONF_LLM_PROVIDER: LLM_PROVIDER_OLLAMA,
            CONF_LLM_MODEL: "qwen2.5:14b",
        },
        persons=[
            {
                CONF_PERSON_ID: "person_marco",
                CONF_DISPLAY_NAME: "Marco",
                CONF_HA_USER_ID: "uid_marco",
                CONF_LANGUAGE_OVERRIDE: "it",
                CONF_LLM_OVERRIDE_ENABLED: True,
                CONF_LLM_PROVIDER: LLM_PROVIDER_NONE,
            },
            {
                CONF_PERSON_ID: "person_giulia",
                CONF_DISPLAY_NAME: "Giulia",
                CONF_HA_USER_ID: "uid_giulia",
                CONF_LANGUAGE_OVERRIDE: "en",
            },
        ],
    )

    marco_api = await llm.async_get_api(
        hass,
        DOMAIN,
        llm.LLMContext(
            platform="conversation",
            context=Context(user_id="uid_marco"),
            language="it",
            assistant="conversation",
            device_id=None,
        ),
    )
    giulia_api = await llm.async_get_api(
        hass,
        DOMAIN,
        llm.LLMContext(
            platform="conversation",
            context=Context(user_id="uid_giulia"),
            language="en",
            assistant="conversation",
            device_id=None,
        ),
    )
    anon_api = await llm.async_get_api(
        hass,
        DOMAIN,
        llm.LLMContext(
            platform="conversation",
            context=Context(user_id=None),
            language="en",
            assistant="conversation",
            device_id=None,
        ),
    )

    assert {t.name for t in marco_api.tools} == _DETERMINISTIC_TOOLS
    assert {t.name for t in giulia_api.tools} == _ALL_TOOLS
    # Ambiguous caller keeps LLM tools because at least one person (Giulia) has LLM enabled
    assert {t.name for t in anon_api.tools} == _ALL_TOOLS


async def test_assist_multi_person_all_llm_disabled_and_shopping_tool(
    hass: HomeAssistant,
) -> None:
    """When all persons have LLM disabled, anonymous callers get deterministic tools only."""
    await setup_hub_and_persons(
        hass,
        hub_data={CONF_LLM_PROVIDER: LLM_PROVIDER_NONE},
        persons=[
            {
                CONF_PERSON_ID: "person_marco",
                CONF_DISPLAY_NAME: "Marco",
                CONF_HA_USER_ID: "uid_marco",
                CONF_LANGUAGE_OVERRIDE: "it",
            },
            {
                CONF_PERSON_ID: "person_giulia",
                CONF_DISPLAY_NAME: "Giulia",
                CONF_HA_USER_ID: "uid_giulia",
                CONF_LANGUAGE_OVERRIDE: "en",
            },
        ],
    )

    anon_api = await llm.async_get_api(
        hass,
        DOMAIN,
        llm.LLMContext(
            platform="conversation",
            context=Context(user_id=None),
            language="en",
            assistant="conversation",
            device_id=None,
        ),
    )
    assert {t.name for t in anon_api.tools} == _DETERMINISTIC_TOOLS
    for tool in anon_api.tools:
        assert "person" in _openapi_properties(tool)

    with patch.dict(
        sys.modules,
        {"homeassistant.components.conversation": _fake_conversation_module()},
    ):
        add_shop = await anon_api.async_call_tool(
            llm.ToolInput(
                tool_name="manage_shopping_list",
                tool_args={
                    "action": "add_item",
                    "item_label": "Greek Yogurt",
                    "quantity": 2,
                    "unit": "pcs",
                    "person": "Marco",
                },
            )
        )
        assert add_shop.error is False
        assert add_shop.data["added"] == "Greek Yogurt"
        assert add_shop.data["items_count"] == 1

        get_shop = await anon_api.async_call_tool(
            llm.ToolInput(
                tool_name="manage_shopping_list",
                tool_args={"action": "get", "person": "Marco"},
            )
        )
        assert get_shop.error is False
        assert get_shop.data["items_count"] == 1

    await hass.async_block_till_done()


async def test_assist_non_blocking_refresh_and_fresh_summary_read(
    hass: HomeAssistant,
) -> None:
    """Mutating Assist tools schedule non-blocking refreshes while summary reads fresh SQLite."""
    await setup_hub_and_persons(
        hass,
        hub_data={CONF_LLM_PROVIDER: LLM_PROVIDER_NONE},
    )
    runtime: DomainRuntime = hass.data[DOMAIN]
    person_rt = runtime.persons["person_marco"]
    assert person_rt.coordinator.data is not None
    assert person_rt.coordinator.data.totals.consumed.kcal == 0.0

    release_refresh = asyncio.Event()
    refresh_started = asyncio.Event()
    orig_refresh = person_rt.coordinator.async_refresh

    async def _gated_refresh() -> None:
        refresh_started.set()
        await release_refresh.wait()
        await orig_refresh()

    ctx = llm.LLMContext(
        platform="conversation",
        context=Context(user_id="uid_marco"),
        language="it",
        assistant="conversation",
        device_id=None,
    )
    api_instance = await llm.async_get_api(hass, DOMAIN, ctx)

    with (
        patch.dict(
            sys.modules,
            {"homeassistant.components.conversation": _fake_conversation_module()},
        ),
        patch.object(
            person_rt.coordinator, "async_refresh", side_effect=_gated_refresh
        ),
    ):
        # Must return immediately without waiting on release_refresh!
        add_res = await asyncio.wait_for(
            api_instance.async_call_tool(
                llm.ToolInput(
                    tool_name="add_meal_item",
                    tool_args={
                        "food_name": "Riso Basmati",
                        "quantity": 100,
                        "unit": "g",
                        "state": "raw",
                        "meal_slot": "Pranzo",
                    },
                )
            ),
            timeout=2.0,
        )
        assert add_res.error is False
        assert float(add_res.data["new_meal_kcal"]) > 300.0

        # Let the background task enter _gated_refresh while staying blocked
        await asyncio.sleep(0)
        assert refresh_started.is_set()
        # Coordinator cache is still stale (0 kcal)
        assert person_rt.coordinator.data is not None
        assert person_rt.coordinator.data.totals.consumed.kcal == 0.0

        # Immediate follow-up summary MUST still read fresh SQLite totals!
        summary_res = await api_instance.async_call_tool(
            llm.ToolInput(tool_name="get_today_nutrition_summary", tool_args={})
        )
        assert summary_res.error is False
        assert summary_res.data["consumed_kcal"] == pytest.approx(
            float(add_res.data["new_meal_kcal"]), abs=1.0
        )

        # Unblock background refresh and drain cleanly
        release_refresh.set()
        await hass.async_block_till_done()

    assert person_rt.coordinator.data is not None
    assert person_rt.coordinator.data.totals.consumed.kcal == pytest.approx(
        float(add_res.data["new_meal_kcal"]), abs=1.0
    )


async def test_assist_all_four_tool_bug_fixes(hass: HomeAssistant) -> None:
    """Verify fixes for coordinator.data=None, fresh rebalance totals, reference_today, and workouts fetch."""
    await setup_hub_and_persons(
        hass,
        hub_data={
            CONF_LLM_PROVIDER: LLM_PROVIDER_OLLAMA,
            CONF_LLM_MODEL: "qwen2.5:14b",
        },
    )
    runtime: DomainRuntime = hass.data[DOMAIN]
    person_rt = runtime.persons["person_marco"]
    today = dt_util.now().date()

    await runtime.workout_repo.upsert_schedule_item(
        WorkoutScheduleItem(
            schedule_id="",
            person_id="person_marco",
            weekday=today.weekday(),
            title="Upper Body Strength",
            activity_type=WorkoutActivityType.STRENGTH,
            duration_min=60,
        )
    )

    ctx = llm.LLMContext(
        platform="conversation",
        context=Context(user_id="uid_marco"),
        language="it",
        assistant="conversation",
        device_id=None,
    )
    api_instance = await llm.async_get_api(hass, DOMAIN, ctx)

    with patch.dict(
        sys.modules,
        {"homeassistant.components.conversation": _fake_conversation_module()},
    ):
        # Bug #1: coordinator.data is None auto-refreshes cleanly across tools
        person_rt.coordinator.data = None
        summary_res = await api_instance.async_call_tool(
            llm.ToolInput(tool_name="get_today_nutrition_summary", tool_args={})
        )
        assert summary_res.error is False
        assert float(summary_res.data["target_kcal"]) > 1000.0
        assert person_rt.coordinator.data is not None

        person_rt.coordinator.data = None
        workouts_none_res = await api_instance.async_call_tool(
            llm.ToolInput(
                tool_name="manage_workouts",
                tool_args={"action": "status"},
            )
        )
        assert workouts_none_res.error is False
        assert person_rt.coordinator.data is not None

        # Bug #2: RebalanceTodayTool computes multiday excess from fresh SQLite, not stale coordinator cache
        add_res = await api_instance.async_call_tool(
            llm.ToolInput(
                tool_name="add_meal_item",
                tool_args={
                    "food_name": "Olio Extravergine di Oliva",
                    "quantity": 350,
                    "unit": "g",
                    "state": "ready_to_eat",
                    "meal_slot": "Pranzo",
                },
            )
        )
        assert add_res.error is False
        await hass.async_block_till_done()

        assert person_rt.coordinator.data is not None
        # Force stale zero totals on coordinator.data to verify SQLite read
        person_rt.coordinator.data.totals = DailyTotals(
            log_date=today,
            consumed=Macros(kcal=0.0, protein_g=0.0, carbs_g=0.0, fat_g=0.0),
        )
        fake_rebal = RebalanceResult(
            mode="multiday_spread",
            updated_items=[],
            updated_days=[],
            remaining_before=Macros(kcal=0.0, protein_g=0.0, carbs_g=0.0, fat_g=0.0),
            remaining_after=Macros(kcal=0.0, protein_g=0.0, carbs_g=0.0, fat_g=0.0),
            summary_message="Spread complete",
        )
        rebal_mock = AsyncMock(return_value=fake_rebal)
        with patch.object(
            runtime.rebalancer_service, "rebalance_multiday", rebal_mock
        ):
            rebal_res = await api_instance.async_call_tool(
                llm.ToolInput(
                    tool_name="rebalance_today",
                    tool_args={"spread_days": 2},
                )
            )
        assert rebal_res.error is False
        assert rebal_res.data["mode"] == "multiday_spread"
        rebal_mock.assert_awaited_once()
        passed_excess = float(rebal_mock.call_args.kwargs["excess_kcal"])
        assert passed_excess > 500.0

        # Bug #3: GenerateMealPlanTool passes reference_today=data.today cleanly
        fake_plan = MealPlan(
            plan_id="plan_test_123",
            person_id="person_marco",
            start_date=today,
            end_date=today + timedelta(days=2),
            days=[],
        )
        gen_mock = AsyncMock(return_value=fake_plan)
        with patch.object(runtime.planner_service, "generate_meal_plan", gen_mock):
            plan_res = await api_instance.async_call_tool(
                llm.ToolInput(
                    tool_name="generate_meal_plan",
                    tool_args={"num_days": 3, "meal_prep_mode": True},
                )
            )
        assert plan_res.error is False
        assert plan_res.data["plan_id"] == "plan_test_123"
        gen_mock.assert_awaited_once()
        assert gen_mock.call_args.kwargs["reference_today"] == today

        # Bug #4: ManageWorkoutsTool only fetches list_schedule when action == "list_schedule"
        orig_list_schedule = runtime.workout_repo.list_schedule
        list_sched_spy = AsyncMock(side_effect=orig_list_schedule)
        with patch.object(runtime.workout_repo, "list_schedule", list_sched_spy):
            status_res = await api_instance.async_call_tool(
                llm.ToolInput(
                    tool_name="manage_workouts",
                    tool_args={"action": "status"},
                )
            )
            assert status_res.error is False
            assert "schedule" not in status_res.data
            assert list_sched_spy.await_count == 0

            set_res = await api_instance.async_call_tool(
                llm.ToolInput(
                    tool_name="manage_workouts",
                    tool_args={"action": "set_training_day", "is_training_day": True},
                )
            )
            assert set_res.error is False
            assert set_res.data["is_training_day"] is True
            assert set_res.data["source"] == "manual_on"
            assert "schedule" not in set_res.data
            assert list_sched_spy.await_count == 0

            clear_res = await api_instance.async_call_tool(
                llm.ToolInput(
                    tool_name="manage_workouts",
                    tool_args={"action": "clear_training_day"},
                )
            )
            assert clear_res.error is False
            assert "schedule" not in clear_res.data
            assert list_sched_spy.await_count == 0

            list_res = await api_instance.async_call_tool(
                llm.ToolInput(
                    tool_name="manage_workouts",
                    tool_args={"action": "list_schedule"},
                )
            )
            assert list_res.error is False
            assert list_sched_spy.await_count == 1
            assert isinstance(list_res.data["schedule"], list)
            assert len(list_res.data["schedule"]) == 1
            assert "Upper Body Strength" in str(list_res.data["schedule"][0])

    await hass.async_block_till_done()


async def test_assist_trends_g_per_kg_sugars_historical_date_and_error_logging(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Verify g/kg + sugars trends surfacing, historical summary date, and structured error logs."""
    await setup_hub_and_persons(
        hass,
        hub_data={CONF_LLM_PROVIDER: LLM_PROVIDER_NONE},
    )
    today = dt_util.now().date()
    yesterday = today - timedelta(days=1)

    ctx = llm.LLMContext(
        platform="conversation",
        context=Context(user_id="uid_marco"),
        language="it",
        assistant="conversation",
        device_id=None,
    )
    api_instance = await llm.async_get_api(hass, DOMAIN, ctx)

    with patch.dict(
        sys.modules,
        {"homeassistant.components.conversation": _fake_conversation_module()},
    ):
        # Log distinct meals for yesterday and today using optional `date`
        yest_add = await api_instance.async_call_tool(
            llm.ToolInput(
                tool_name="add_meal_item",
                tool_args={
                    "food_name": "Mela",
                    "quantity": 200,
                    "unit": "g",
                    "meal_slot": "Spuntino",
                    "date": yesterday.isoformat(),
                },
            )
        )
        assert yest_add.error is False
        assert yest_add.data["date"] == yesterday.isoformat()

        today_add = await api_instance.async_call_tool(
            llm.ToolInput(
                tool_name="add_meal_item",
                tool_args={
                    "food_name": "Petto di Pollo",
                    "quantity": 200,
                    "unit": "g",
                    "state": "raw",
                    "meal_slot": "Pranzo",
                },
            )
        )
        assert today_add.error is False

        # Historical summary reads yesterday's totals specifically
        yest_summary = await api_instance.async_call_tool(
            llm.ToolInput(
                tool_name="get_today_nutrition_summary",
                tool_args={"date": yesterday.isoformat()},
            )
        )
        assert yest_summary.error is False
        assert yest_summary.data["date"] == yesterday.isoformat()
        assert yest_summary.data["consumed_kcal"] == pytest.approx(
            float(yest_add.data["new_meal_kcal"]), abs=1.0
        )
        assert float(yest_summary.data["sugars_consumed_g"]) > 10.0

        # Trends expose reference_weight_kg, g/kg metrics, and tracked sugars
        trends_res = await api_instance.async_call_tool(
            llm.ToolInput(
                tool_name="get_nutrition_trends",
                tool_args={"days": 14},
            )
        )
        assert trends_res.error is False
        assert trends_res.data["reference_weight_kg"] == pytest.approx(80.0, abs=0.1)
        assert trends_res.data["avg_protein_g_per_kg"] is not None
        assert trends_res.data["avg_carbs_g_per_kg"] is not None
        assert trends_res.data["avg_fat_g_per_kg"] is not None
        assert trends_res.data["avg_fiber_g_per_kg"] is not None
        assert "avg_sugars_g" in trends_res.data
        assert float(trends_res.data["avg_sugars_g"]) > 0.0
        assert "avg_sugars_g_per_kg" in trends_res.data
        assert float(trends_res.data["avg_sugars_g_per_kg"]) > 0.0

        # Structured low-cardinality assist_tool_failed warning on validation failure
        with caplog.at_level(logging.WARNING):
            bad_res = await api_instance.async_call_tool(
                llm.ToolInput(
                    tool_name="add_meal_item",
                    tool_args={
                        "food_name": "Mela",
                        "quantity": 100,
                        "date": "not-a-valid-date",
                    },
                )
            )
        assert bad_res.error is True
        assert any("assist_tool_failed" in rec.getMessage() for rec in caplog.records)

    await hass.async_block_till_done()
