"""ConfigFlow and OptionsFlow integration tests."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from unittest.mock import patch

from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, section
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.ha_calories_buddy.config_flow import (
    PROVIDER_DISPLAY_NAMES,
    SECTION_BODY_METRICS,
    SECTION_GOALS,
    SECTION_REST_TARGETS,
    SECTION_TDEE_SETTINGS,
    SECTION_TRAINING_TARGETS,
    _biometrics_schema,
    _manual_targets_schema,
    merged_entry_config,
)
from custom_components.ha_calories_buddy.const import (
    CONF_ACTIVITY_LEVEL,
    CONF_AI_TASK_ENTITY,
    CONF_BIRTH_YEAR,
    CONF_BODY_FAT_PCT,
    CONF_DISPLAY_NAME,
    CONF_GOAL_TYPE,
    CONF_HA_PERSON_ENTITY,
    CONF_HA_USER_ID,
    CONF_HEIGHT_CM,
    CONF_INITIAL_WEIGHT_KG,
    CONF_LANGUAGE,
    CONF_LANGUAGE_OVERRIDE,
    CONF_LLM_API_KEY,
    CONF_LLM_BASE_URL,
    CONF_LLM_MODEL,
    CONF_LLM_OVERRIDE_ENABLED,
    CONF_LLM_PROVIDER,
    CONF_LLM_TIMEOUT_S,
    CONF_MANUAL_CARBS_G,
    CONF_MANUAL_FAT_G,
    CONF_MANUAL_FIBER_G,
    CONF_MANUAL_KCAL,
    CONF_MANUAL_PROTEIN_G,
    CONF_MANUAL_TRAINING_KCAL,
    CONF_MEAL_SLOTS,
    CONF_PERSON_ID,
    CONF_SEX,
    CONF_TARGET_MODE,
    CONF_TARGET_WEIGHT_KG,
    CONF_TDEE_ENGINE,
    CONF_TODO_ENTITY,
    CONF_WEARABLE_CORRECTION_FACTOR,
    CONF_WEEKLY_RATE_KG,
    CONF_WEIGHT_ENTITY,
    DEFAULT_MEAL_SLOTS_EN,
    DEFAULT_MEAL_SLOTS_IT,
    DOMAIN,
    ENTRY_KIND,
    ENTRY_KIND_HUB,
    ENTRY_KIND_PERSON,
    LLM_PROVIDER_ANTHROPIC,
    LLM_PROVIDER_GEMINI,
    LLM_PROVIDER_HA_AI_TASK,
    LLM_PROVIDER_NONE,
    LLM_PROVIDER_OLLAMA,
    LLM_PROVIDER_OPENAI,
    LLM_PROVIDER_OPENAI_COMPAT,
)
from custom_components.ha_calories_buddy.core.models import LLMConfig


async def test_hub_then_two_persons_config_flow(
    hass: HomeAssistant, mock_llm_health_check: None
) -> None:
    """Verify first flow creates Hub, subsequent flows create independent Person entries."""
    # Pre-create person.marco state with linked user_id
    hass.states.async_set(
        "person.marco",
        "home",
        {"friendly_name": "Marco", "user_id": "ha_uid_marco"},
    )

    # 1. First run creates the singleton Hub (2-step wizard: hub -> hub_llm)
    res1 = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert res1["type"] is FlowResultType.FORM
    assert res1["step_id"] == "hub"

    res1_llm = await hass.config_entries.flow.async_configure(
        res1["flow_id"],
        {
            CONF_LANGUAGE: "it",
            CONF_LLM_PROVIDER: LLM_PROVIDER_OLLAMA,
        },
    )
    assert res1_llm["type"] is FlowResultType.FORM
    assert res1_llm["step_id"] == "hub_llm"
    assert res1_llm["description_placeholders"] == {"provider": "Ollama"}

    res1_done = await hass.config_entries.flow.async_configure(
        res1["flow_id"],
        {
            CONF_LLM_MODEL: "qwen2.5:14b",
            CONF_LLM_TIMEOUT_S: 180.0,
        },
    )
    assert res1_done["type"] is FlowResultType.CREATE_ENTRY
    assert res1_done["data"][ENTRY_KIND] == ENTRY_KIND_HUB

    # 2. Second run creates Person 1 (Marco, physiology mode)
    res2 = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert res2["type"] is FlowResultType.FORM
    assert res2["step_id"] == "person_identity"

    res2_bio = await hass.config_entries.flow.async_configure(
        res2["flow_id"],
        {
            CONF_HA_PERSON_ENTITY: "person.marco",
            CONF_LANGUAGE_OVERRIDE: "inherit",
        },
    )
    assert res2_bio["step_id"] == "person_biometrics"

    res2_ent = await hass.config_entries.flow.async_configure(
        res2["flow_id"],
        {
            SECTION_BODY_METRICS: {
                CONF_SEX: "male",
                CONF_BIRTH_YEAR: 1990,
                CONF_HEIGHT_CM: 180.0,
                CONF_INITIAL_WEIGHT_KG: 80.0,
            },
            SECTION_GOALS: {
                CONF_TARGET_MODE: "physiology",
                CONF_GOAL_TYPE: "lose_weight",
                CONF_WEEKLY_RATE_KG: -0.4,
            },
            SECTION_TDEE_SETTINGS: {
                CONF_TDEE_ENGINE: "wearable_dynamic",
                CONF_ACTIVITY_LEVEL: "moderate",
                CONF_WEARABLE_CORRECTION_FACTOR: 0.9,
            },
        },
    )
    assert res2_ent["step_id"] == "person_entities"

    res2_llm = await hass.config_entries.flow.async_configure(res2["flow_id"], {})
    assert res2_llm["step_id"] == "person_llm"
    assert {str(k) for k in res2_llm["data_schema"].schema} == {
        CONF_LLM_OVERRIDE_ENABLED,
        CONF_LLM_PROVIDER,
    }

    res2_diet = await hass.config_entries.flow.async_configure(
        res2["flow_id"],
        {CONF_LLM_OVERRIDE_ENABLED: False, CONF_LLM_PROVIDER: LLM_PROVIDER_NONE},
    )
    assert res2_diet["step_id"] == "person_diet"

    res2_done = await hass.config_entries.flow.async_configure(
        res2["flow_id"],
        {CONF_MEAL_SLOTS: "Colazione, Pranzo, Cena"},
    )
    assert res2_done["type"] is FlowResultType.CREATE_ENTRY
    assert res2_done["data"][ENTRY_KIND] == ENTRY_KIND_PERSON
    assert res2_done["data"][CONF_DISPLAY_NAME] == "Marco"
    assert res2_done["data"][CONF_HA_USER_ID] == "ha_uid_marco"
    # Saved data stays 100% flat (no section wrappers persisted)
    assert SECTION_BODY_METRICS not in res2_done["data"]
    assert SECTION_GOALS not in res2_done["data"]
    assert SECTION_TDEE_SETTINGS not in res2_done["data"]
    assert res2_done["data"][CONF_HEIGHT_CM] == 180.0
    assert res2_done["data"][CONF_TDEE_ENGINE] == "wearable_dynamic"

    # 3. Third run creates Person 2 (Giulia, manual mode)
    res3 = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    res3_bio = await hass.config_entries.flow.async_configure(
        res3["flow_id"],
        {CONF_DISPLAY_NAME: "Giulia", CONF_HA_USER_ID: "ha_uid_giulia"},
    )
    assert res3_bio["step_id"] == "person_biometrics"

    res3_man = await hass.config_entries.flow.async_configure(
        res3["flow_id"],
        {
            SECTION_BODY_METRICS: {
                CONF_SEX: "female",
                CONF_BIRTH_YEAR: 1993,
                CONF_HEIGHT_CM: 165.0,
                CONF_INITIAL_WEIGHT_KG: 58.0,
            },
            SECTION_GOALS: {
                CONF_TARGET_MODE: "manual",
                CONF_GOAL_TYPE: "maintain",
                CONF_WEEKLY_RATE_KG: 0.0,
            },
            SECTION_TDEE_SETTINGS: {
                CONF_TDEE_ENGINE: "static",
                CONF_ACTIVITY_LEVEL: "light",
                CONF_WEARABLE_CORRECTION_FACTOR: 1.0,
            },
        },
    )
    assert res3_man["step_id"] == "person_manual_targets"

    res3_ent = await hass.config_entries.flow.async_configure(
        res3["flow_id"],
        {
            SECTION_REST_TARGETS: {
                CONF_MANUAL_KCAL: 1850.0,
                CONF_MANUAL_PROTEIN_G: 120.0,
                CONF_MANUAL_CARBS_G: 200.0,
                CONF_MANUAL_FAT_G: 60.0,
            },
            SECTION_TRAINING_TARGETS: {},
        },
    )
    assert res3_ent["step_id"] == "person_entities"

    await hass.config_entries.flow.async_configure(res3["flow_id"], {})
    await hass.config_entries.flow.async_configure(
        res3["flow_id"],
        {CONF_LLM_OVERRIDE_ENABLED: False, CONF_LLM_PROVIDER: LLM_PROVIDER_NONE},
    )
    res3_done = await hass.config_entries.flow.async_configure(res3["flow_id"], {})
    assert res3_done["type"] is FlowResultType.CREATE_ENTRY
    assert res3_done["data"][CONF_DISPLAY_NAME] == "Giulia"
    assert SECTION_REST_TARGETS not in res3_done["data"]
    assert SECTION_TRAINING_TARGETS not in res3_done["data"]
    assert res3_done["data"][CONF_MANUAL_KCAL] == 1850.0

    # OptionsFlow works for both Hub and Person (switching Ollama -> HA AI Task & None)
    hub_entry = res1_done["result"]
    hass.states.async_set("ai_task.google_ai_task_3_8", "unknown")
    hass.services.async_register("ai_task", "generate_data", lambda _c: {"data": {}})

    opt_hub = await hass.config_entries.options.async_init(hub_entry.entry_id)
    assert opt_hub["step_id"] == "hub_options"
    opt_hub_llm = await hass.config_entries.options.async_configure(
        opt_hub["flow_id"],
        {CONF_LANGUAGE: "it", CONF_LLM_PROVIDER: LLM_PROVIDER_HA_AI_TASK},
    )
    assert opt_hub_llm["step_id"] == "hub_options_llm"
    assert opt_hub_llm["description_placeholders"] == {
        "provider": "Home Assistant AI Task"
    }
    schema_keys = {str(k) for k in opt_hub_llm["data_schema"].schema}
    assert CONF_AI_TASK_ENTITY in schema_keys
    assert "llm_base_url" not in schema_keys
    assert CONF_LLM_MODEL not in schema_keys

    opt_hub_ai_done = await hass.config_entries.options.async_configure(
        opt_hub["flow_id"],
        {CONF_AI_TASK_ENTITY: "ai_task.google_ai_task_3_8"},
    )
    assert opt_hub_ai_done["type"] is FlowResultType.CREATE_ENTRY
    assert opt_hub_ai_done["data"][CONF_LLM_PROVIDER] == LLM_PROVIDER_HA_AI_TASK
    assert opt_hub_ai_done["data"][CONF_AI_TASK_ENTITY] == "ai_task.google_ai_task_3_8"

    opt_none = await hass.config_entries.options.async_init(hub_entry.entry_id)
    opt_none_done = await hass.config_entries.options.async_configure(
        opt_none["flow_id"],
        {CONF_LANGUAGE: "en", CONF_LLM_PROVIDER: LLM_PROVIDER_NONE},
    )
    assert opt_none_done["type"] is FlowResultType.CREATE_ENTRY

    person_entry = res3_done["result"]
    opt_person = await hass.config_entries.options.async_init(person_entry.entry_id)
    assert opt_person["type"] is FlowResultType.MENU
    assert opt_person["menu_options"] == [
        "identity",
        "biometrics",
        "entities",
        "llm",
        "diet",
    ]


async def test_hub_provider_switch_sanitizes_stale_fields(
    hass: HomeAssistant, mock_llm_health_check: None
) -> None:
    """Switching Hub LLM providers clears stale URLs/keys/models/entities to None."""
    hub_entry = MockConfigEntry(
        domain=DOMAIN,
        title="Calories Buddy — Household Hub",
        unique_id="hub",
        data={
            ENTRY_KIND: ENTRY_KIND_HUB,
            CONF_LANGUAGE: "it",
            CONF_LLM_PROVIDER: LLM_PROVIDER_OLLAMA,
            CONF_LLM_BASE_URL: "http://localhost:11434",
            CONF_LLM_MODEL: "qwen2.5:14b",
            CONF_LLM_TIMEOUT_S: 180.0,
        },
    )
    hub_entry.add_to_hass(hass)

    # 1. Switch Ollama -> OpenAI and confirm stale base_url is cleared BEFORE health_check
    captured_configs: list[LLMConfig] = []

    class _FakeOpenAIClient:
        def __init__(self, cfg: LLMConfig) -> None:
            captured_configs.append(cfg)

        async def health_check(self) -> bool:
            return True

    with patch(
        "custom_components.ha_calories_buddy.config_flow.create_llm_client",
        side_effect=lambda cfg, _sess: _FakeOpenAIClient(cfg),
    ):
        opt = await hass.config_entries.options.async_init(hub_entry.entry_id)
        opt_llm = await hass.config_entries.options.async_configure(
            opt["flow_id"],
            {CONF_LANGUAGE: "it", CONF_LLM_PROVIDER: LLM_PROVIDER_OPENAI},
        )
        assert opt_llm["step_id"] == "hub_options_llm"
        done_openai = await hass.config_entries.options.async_configure(
            opt["flow_id"],
            {
                CONF_LLM_API_KEY: "sk-test-openai",
                CONF_LLM_MODEL: "gpt-4o-mini",
                CONF_LLM_TIMEOUT_S: 60.0,
            },
        )

    assert done_openai["type"] is FlowResultType.CREATE_ENTRY
    assert len(captured_configs) == 1
    assert captured_configs[0].provider == LLM_PROVIDER_OPENAI
    assert captured_configs[0].base_url is None

    merged = merged_entry_config(hub_entry)
    assert merged[CONF_LLM_PROVIDER] == LLM_PROVIDER_OPENAI
    assert merged[CONF_LLM_API_KEY] == "sk-test-openai"
    assert merged[CONF_LLM_MODEL] == "gpt-4o-mini"
    assert merged[CONF_LLM_BASE_URL] is None
    assert merged[CONF_AI_TASK_ENTITY] is None

    # 2. Switch OpenAI -> Ollama clears stale cloud API key
    opt2 = await hass.config_entries.options.async_init(hub_entry.entry_id)
    opt2_llm = await hass.config_entries.options.async_configure(
        opt2["flow_id"],
        {CONF_LANGUAGE: "it", CONF_LLM_PROVIDER: LLM_PROVIDER_OLLAMA},
    )
    assert opt2_llm["step_id"] == "hub_options_llm"
    done_ollama = await hass.config_entries.options.async_configure(
        opt2["flow_id"],
        {
            CONF_LLM_BASE_URL: "http://localhost:11434",
            CONF_LLM_MODEL: "qwen2.5:14b",
            CONF_LLM_TIMEOUT_S: 180.0,
        },
    )
    assert done_ollama["type"] is FlowResultType.CREATE_ENTRY
    merged = merged_entry_config(hub_entry)
    assert merged[CONF_LLM_PROVIDER] == LLM_PROVIDER_OLLAMA
    assert merged[CONF_LLM_API_KEY] is None
    assert merged[CONF_AI_TASK_ENTITY] is None
    assert merged[CONF_LLM_BASE_URL] == "http://localhost:11434"

    # 3. Switch Ollama -> HA AI Task clears API key, base URL, and model while saving timeout
    hass.states.async_set("ai_task.home_llm", "idle")
    hass.services.async_register("ai_task", "generate_data", lambda _c: {"data": {}})

    opt3 = await hass.config_entries.options.async_init(hub_entry.entry_id)
    opt3_llm = await hass.config_entries.options.async_configure(
        opt3["flow_id"],
        {CONF_LANGUAGE: "it", CONF_LLM_PROVIDER: LLM_PROVIDER_HA_AI_TASK},
    )
    assert opt3_llm["step_id"] == "hub_options_llm"
    schema_keys = {str(k) for k in opt3_llm["data_schema"].schema}
    assert CONF_AI_TASK_ENTITY in schema_keys
    assert CONF_LLM_TIMEOUT_S in schema_keys

    done_ai_task = await hass.config_entries.options.async_configure(
        opt3["flow_id"],
        {
            CONF_AI_TASK_ENTITY: "ai_task.home_llm",
            CONF_LLM_TIMEOUT_S: 135.0,
        },
    )
    assert done_ai_task["type"] is FlowResultType.CREATE_ENTRY
    merged = merged_entry_config(hub_entry)
    assert merged[CONF_LLM_PROVIDER] == LLM_PROVIDER_HA_AI_TASK
    assert merged[CONF_AI_TASK_ENTITY] == "ai_task.home_llm"
    assert merged[CONF_LLM_TIMEOUT_S] == 135.0
    assert merged[CONF_LLM_API_KEY] is None
    assert merged[CONF_LLM_BASE_URL] is None
    assert merged[CONF_LLM_MODEL] is None

    # 4. Switch HA AI Task -> None clears all 5 LLM provider fields
    opt4 = await hass.config_entries.options.async_init(hub_entry.entry_id)
    done_none = await hass.config_entries.options.async_configure(
        opt4["flow_id"],
        {CONF_LANGUAGE: "en", CONF_LLM_PROVIDER: LLM_PROVIDER_NONE},
    )
    assert done_none["type"] is FlowResultType.CREATE_ENTRY
    merged = merged_entry_config(hub_entry)
    assert merged[CONF_LLM_PROVIDER] == LLM_PROVIDER_NONE
    assert merged[CONF_LLM_API_KEY] is None
    assert merged[CONF_LLM_BASE_URL] is None
    assert merged[CONF_LLM_MODEL] is None
    assert merged[CONF_AI_TASK_ENTITY] is None
    assert merged[CONF_LLM_TIMEOUT_S] is None


async def test_ha_ai_task_config_flow_exposes_and_persists_timeout(
    hass: HomeAssistant,
) -> None:
    """HA AI Task ConfigFlow and OptionsFlow expose CONF_LLM_TIMEOUT_S and persist custom values."""
    hass.states.async_set("ai_task.local_llm", "idle")
    hass.services.async_register("ai_task", "generate_data", lambda _c: {"data": {}})

    flow = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    step_llm = await hass.config_entries.flow.async_configure(
        flow["flow_id"],
        {CONF_LANGUAGE: "en", CONF_LLM_PROVIDER: LLM_PROVIDER_HA_AI_TASK},
    )
    assert step_llm["type"] is FlowResultType.FORM
    assert step_llm["step_id"] == "hub_llm"
    schema_keys = {str(k) for k in step_llm["data_schema"].schema}
    assert schema_keys == {CONF_AI_TASK_ENTITY, CONF_LLM_TIMEOUT_S}

    done = await hass.config_entries.flow.async_configure(
        flow["flow_id"],
        {
            CONF_AI_TASK_ENTITY: "ai_task.local_llm",
            CONF_LLM_TIMEOUT_S: 120.0,
        },
    )
    assert done["type"] is FlowResultType.CREATE_ENTRY
    hub_entry = done["result"]
    merged = merged_entry_config(hub_entry)
    assert merged[CONF_LLM_PROVIDER] == LLM_PROVIDER_HA_AI_TASK
    assert merged[CONF_AI_TASK_ENTITY] == "ai_task.local_llm"
    assert merged[CONF_LLM_TIMEOUT_S] == 120.0
    assert merged[CONF_LLM_API_KEY] is None
    assert merged[CONF_LLM_BASE_URL] is None
    assert merged[CONF_LLM_MODEL] is None

    # Re-opening OptionsFlow keeps custom timeout default and allows clearing ai_task_entity
    opt = await hass.config_entries.options.async_init(hub_entry.entry_id)
    opt_llm = await hass.config_entries.options.async_configure(
        opt["flow_id"],
        {CONF_LANGUAGE: "en", CONF_LLM_PROVIDER: LLM_PROVIDER_HA_AI_TASK},
    )
    assert opt_llm["step_id"] == "hub_options_llm"
    opt_done = await hass.config_entries.options.async_configure(
        opt["flow_id"],
        {},
    )
    assert opt_done["type"] is FlowResultType.CREATE_ENTRY
    merged_after = merged_entry_config(hub_entry)
    assert merged_after[CONF_AI_TASK_ENTITY] is None
    assert merged_after[CONF_LLM_TIMEOUT_S] == 120.0


async def test_options_flow_clears_optional_entities_and_numbers(
    hass: HomeAssistant,
) -> None:
    """Omitting optional entities/numbers in OptionsFlow clears old entry.data values to None."""
    person_entry = MockConfigEntry(
        domain=DOMAIN,
        title="Calories Buddy — Luca",
        unique_id="person_luca",
        data={
            ENTRY_KIND: ENTRY_KIND_PERSON,
            CONF_PERSON_ID: "person_luca",
            CONF_DISPLAY_NAME: "Luca",
            CONF_LANGUAGE_OVERRIDE: "en",
            CONF_SEX: "male",
            CONF_BIRTH_YEAR: 1990,
            CONF_HEIGHT_CM: 180.0,
            CONF_INITIAL_WEIGHT_KG: 80.0,
            CONF_BODY_FAT_PCT: 18.5,
            CONF_TARGET_MODE: "manual",
            CONF_GOAL_TYPE: "maintain",
            CONF_WEEKLY_RATE_KG: 0.0,
            CONF_TARGET_WEIGHT_KG: 75.0,
            CONF_TDEE_ENGINE: "static",
            CONF_ACTIVITY_LEVEL: "moderate",
            CONF_WEARABLE_CORRECTION_FACTOR: 1.0,
            CONF_MANUAL_KCAL: 2200.0,
            CONF_MANUAL_PROTEIN_G: 160.0,
            CONF_MANUAL_CARBS_G: 230.0,
            CONF_MANUAL_FAT_G: 70.0,
            CONF_MANUAL_FIBER_G: 30.0,
            CONF_MANUAL_TRAINING_KCAL: 2500.0,
            CONF_WEIGHT_ENTITY: "sensor.luca_weight",
            CONF_TODO_ENTITY: "todo.luca_shopping",
        },
    )
    person_entry.add_to_hass(hass)

    # 1. Clear weight_entity while keeping todo_entity
    opt_ent = await hass.config_entries.options.async_init(person_entry.entry_id)
    assert opt_ent["type"] is FlowResultType.MENU
    ent_form = await hass.config_entries.options.async_configure(
        opt_ent["flow_id"],
        {"next_step_id": "entities"},
    )
    assert ent_form["step_id"] == "entities"
    ent_done = await hass.config_entries.options.async_configure(
        opt_ent["flow_id"],
        {CONF_TODO_ENTITY: "todo.luca_shopping"},
    )
    assert ent_done["type"] is FlowResultType.CREATE_ENTRY
    merged = merged_entry_config(person_entry)
    assert merged[CONF_WEIGHT_ENTITY] is None
    assert merged[CONF_TODO_ENTITY] == "todo.luca_shopping"

    # 2. Clear optional biometrics and manual target numbers inside sections
    opt_bio = await hass.config_entries.options.async_init(person_entry.entry_id)
    bio_form = await hass.config_entries.options.async_configure(
        opt_bio["flow_id"],
        {"next_step_id": "biometrics"},
    )
    assert bio_form["step_id"] == "biometrics"
    bio_sections = {
        str(k): v
        for k, v in bio_form["data_schema"].schema.items()
        if isinstance(v, section)
    }
    assert set(bio_sections) == {
        SECTION_BODY_METRICS,
        SECTION_GOALS,
        SECTION_TDEE_SETTINGS,
    }
    assert bio_sections[SECTION_BODY_METRICS].options["collapsed"] is False
    assert bio_sections[SECTION_GOALS].options["collapsed"] is False
    assert bio_sections[SECTION_TDEE_SETTINGS].options["collapsed"] is True

    man_form = await hass.config_entries.options.async_configure(
        opt_bio["flow_id"],
        {
            SECTION_BODY_METRICS: {
                CONF_SEX: "male",
                CONF_BIRTH_YEAR: 1990,
                CONF_HEIGHT_CM: 180.0,
                CONF_INITIAL_WEIGHT_KG: 80.0,
            },
            SECTION_GOALS: {
                CONF_TARGET_MODE: "manual",
                CONF_GOAL_TYPE: "maintain",
                CONF_WEEKLY_RATE_KG: 0.0,
            },
            SECTION_TDEE_SETTINGS: {
                CONF_TDEE_ENGINE: "static",
                CONF_ACTIVITY_LEVEL: "moderate",
                CONF_WEARABLE_CORRECTION_FACTOR: 1.0,
            },
        },
    )
    assert man_form["step_id"] == "manual_targets"
    man_sections = {
        str(k): v
        for k, v in man_form["data_schema"].schema.items()
        if isinstance(v, section)
    }
    assert set(man_sections) == {SECTION_REST_TARGETS, SECTION_TRAINING_TARGETS}
    assert man_sections[SECTION_REST_TARGETS].options["collapsed"] is False
    # Pre-populated training kcal keeps training_targets expanded
    assert man_sections[SECTION_TRAINING_TARGETS].options["collapsed"] is False

    man_done = await hass.config_entries.options.async_configure(
        opt_bio["flow_id"],
        {
            SECTION_REST_TARGETS: {
                CONF_MANUAL_KCAL: 2100.0,
                CONF_MANUAL_PROTEIN_G: 155.0,
                CONF_MANUAL_CARBS_G: 220.0,
                CONF_MANUAL_FAT_G: 65.0,
            },
            SECTION_TRAINING_TARGETS: {},
        },
    )
    assert man_done["type"] is FlowResultType.CREATE_ENTRY
    merged_after = merged_entry_config(person_entry)
    assert merged_after[CONF_BODY_FAT_PCT] is None
    assert merged_after[CONF_TARGET_WEIGHT_KG] is None
    assert merged_after[CONF_MANUAL_FIBER_G] is None
    assert merged_after[CONF_MANUAL_TRAINING_KCAL] is None
    assert merged_after[CONF_WEIGHT_ENTITY] is None
    assert merged_after[CONF_TODO_ENTITY] == "todo.luca_shopping"
    # Options storage stays strictly flat
    for sec_key in (
        SECTION_BODY_METRICS,
        SECTION_GOALS,
        SECTION_TDEE_SETTINGS,
        SECTION_REST_TARGETS,
        SECTION_TRAINING_TARGETS,
    ):
        assert sec_key not in person_entry.options


async def test_person_llm_override_options_sanitizes_provider_switch_and_disable(
    hass: HomeAssistant,
) -> None:
    """Switching or disabling per-person LLM override clears stale provider fields (2-step flow)."""
    person_entry = MockConfigEntry(
        domain=DOMAIN,
        title="Calories Buddy — Sara",
        unique_id="person_sara",
        data={
            ENTRY_KIND: ENTRY_KIND_PERSON,
            CONF_PERSON_ID: "person_sara",
            CONF_DISPLAY_NAME: "Sara",
            CONF_LLM_OVERRIDE_ENABLED: True,
            CONF_LLM_PROVIDER: LLM_PROVIDER_OLLAMA,
            CONF_LLM_BASE_URL: "http://localhost:11434",
            CONF_LLM_MODEL: "qwen2.5:14b",
            CONF_LLM_TIMEOUT_S: 180.0,
        },
    )
    person_entry.add_to_hass(hass)

    captured_configs: list[LLMConfig] = []

    class _FakeOpenAIClient:
        def __init__(self, cfg: LLMConfig) -> None:
            captured_configs.append(cfg)

        async def health_check(self) -> bool:
            return True

    # 1. Switch override provider ollama -> openai via 2-step flow (llm -> llm_details)
    with patch(
        "custom_components.ha_calories_buddy.config_flow.create_llm_client",
        side_effect=lambda cfg, _sess: _FakeOpenAIClient(cfg),
    ):
        opt = await hass.config_entries.options.async_init(person_entry.entry_id)
        llm_form = await hass.config_entries.options.async_configure(
            opt["flow_id"], {"next_step_id": "llm"}
        )
        assert llm_form["step_id"] == "llm"
        assert {str(k) for k in llm_form["data_schema"].schema} == {
            CONF_LLM_OVERRIDE_ENABLED,
            CONF_LLM_PROVIDER,
        }
        details_form = await hass.config_entries.options.async_configure(
            opt["flow_id"],
            {
                CONF_LLM_OVERRIDE_ENABLED: True,
                CONF_LLM_PROVIDER: LLM_PROVIDER_OPENAI,
            },
        )
        assert details_form["step_id"] == "llm_details"
        assert details_form["description_placeholders"] == {"provider": "OpenAI"}
        assert {str(k) for k in details_form["data_schema"].schema} == {
            CONF_LLM_API_KEY,
            CONF_LLM_MODEL,
            CONF_LLM_TIMEOUT_S,
        }
        done_openai = await hass.config_entries.options.async_configure(
            opt["flow_id"],
            {
                CONF_LLM_API_KEY: "sk-sara-key",
                CONF_LLM_MODEL: "gpt-4o-mini",
                CONF_LLM_TIMEOUT_S: 60.0,
            },
        )

    assert done_openai["type"] is FlowResultType.CREATE_ENTRY
    assert len(captured_configs) == 1
    assert captured_configs[0].base_url is None
    merged = merged_entry_config(person_entry)
    assert merged[CONF_LLM_PROVIDER] == LLM_PROVIDER_OPENAI
    assert merged[CONF_LLM_API_KEY] == "sk-sara-key"
    assert merged[CONF_LLM_BASE_URL] is None
    assert merged[CONF_AI_TASK_ENTITY] is None

    # 2. Disabling override finishes in 1 step and clears all provider credentials and endpoints
    opt2 = await hass.config_entries.options.async_init(person_entry.entry_id)
    await hass.config_entries.options.async_configure(
        opt2["flow_id"], {"next_step_id": "llm"}
    )
    done_off = await hass.config_entries.options.async_configure(
        opt2["flow_id"],
        {
            CONF_LLM_OVERRIDE_ENABLED: False,
            CONF_LLM_PROVIDER: LLM_PROVIDER_OPENAI,
        },
    )
    assert done_off["type"] is FlowResultType.CREATE_ENTRY
    merged_off = merged_entry_config(person_entry)
    assert merged_off[CONF_LLM_OVERRIDE_ENABLED] is False
    assert merged_off[CONF_LLM_API_KEY] is None
    assert merged_off[CONF_LLM_BASE_URL] is None
    assert merged_off[CONF_LLM_MODEL] is None
    assert merged_off[CONF_AI_TASK_ENTITY] is None
    assert merged_off[CONF_LLM_TIMEOUT_S] is None


async def test_options_flow_diet_inherits_hub_language(
    hass: HomeAssistant,
) -> None:
    """OptionsFlow.async_step_diet resolves Hub language when language_override is 'inherit'."""
    hub_entry = MockConfigEntry(
        domain=DOMAIN,
        title="Calories Buddy — Household Hub",
        unique_id="hub",
        data={
            ENTRY_KIND: ENTRY_KIND_HUB,
            CONF_LANGUAGE: "en",
            CONF_LLM_PROVIDER: LLM_PROVIDER_NONE,
        },
        options={CONF_LANGUAGE: "it"},
    )
    hub_entry.add_to_hass(hass)

    person_inherit = MockConfigEntry(
        domain=DOMAIN,
        title="Calories Buddy — Chiara",
        unique_id="person_chiara",
        data={
            ENTRY_KIND: ENTRY_KIND_PERSON,
            CONF_PERSON_ID: "person_chiara",
            CONF_DISPLAY_NAME: "Chiara",
            CONF_LANGUAGE_OVERRIDE: "inherit",
        },
    )
    person_inherit.add_to_hass(hass)

    opt = await hass.config_entries.options.async_init(person_inherit.entry_id)
    diet_form = await hass.config_entries.options.async_configure(
        opt["flow_id"], {"next_step_id": "diet"}
    )
    assert diet_form["step_id"] == "diet"
    diet_done = await hass.config_entries.options.async_configure(opt["flow_id"], {})
    assert diet_done["type"] is FlowResultType.CREATE_ENTRY
    assert merged_entry_config(person_inherit)[CONF_MEAL_SLOTS] == DEFAULT_MEAL_SLOTS_IT

    # Explicit language override takes precedence over Hub language
    person_en = MockConfigEntry(
        domain=DOMAIN,
        title="Calories Buddy — Alex",
        unique_id="person_alex",
        data={
            ENTRY_KIND: ENTRY_KIND_PERSON,
            CONF_PERSON_ID: "person_alex",
            CONF_DISPLAY_NAME: "Alex",
            CONF_LANGUAGE_OVERRIDE: "en",
        },
    )
    person_en.add_to_hass(hass)

    opt_en = await hass.config_entries.options.async_init(person_en.entry_id)
    await hass.config_entries.options.async_configure(
        opt_en["flow_id"], {"next_step_id": "diet"}
    )
    diet_en_done = await hass.config_entries.options.async_configure(
        opt_en["flow_id"], {}
    )
    assert diet_en_done["type"] is FlowResultType.CREATE_ENTRY
    assert merged_entry_config(person_en)[CONF_MEAL_SLOTS] == DEFAULT_MEAL_SLOTS_EN


async def test_options_flow_identity_step_rename_person_link_and_validation(
    hass: HomeAssistant,
) -> None:
    """OptionsFlow identity step validates name, updates entry title, and auto-fills HA person fields."""
    hass.states.async_set(
        "person.elena",
        "home",
        {"friendly_name": "Elena Bianchi", "user_id": "ha_uid_elena"},
    )
    person_entry = MockConfigEntry(
        domain=DOMAIN,
        title="Calories Buddy — Old Name",
        unique_id="person_identity_test",
        data={
            ENTRY_KIND: ENTRY_KIND_PERSON,
            CONF_PERSON_ID: "person_identity_test",
            CONF_DISPLAY_NAME: "Old Name",
            CONF_HA_PERSON_ENTITY: "person.old",
            CONF_HA_USER_ID: "uid_old",
            CONF_LANGUAGE_OVERRIDE: "inherit",
        },
    )
    person_entry.add_to_hass(hass)

    # 1. Empty display name with no person entity triggers field-level name_required error
    opt = await hass.config_entries.options.async_init(person_entry.entry_id)
    assert opt["type"] is FlowResultType.MENU
    assert opt["menu_options"][0] == "identity"

    id_form = await hass.config_entries.options.async_configure(
        opt["flow_id"], {"next_step_id": "identity"}
    )
    assert id_form["step_id"] == "identity"

    err_res = await hass.config_entries.options.async_configure(
        opt["flow_id"],
        {
            CONF_DISPLAY_NAME: "   ",
            CONF_HA_USER_ID: "",
            CONF_LANGUAGE_OVERRIDE: "it",
        },
    )
    assert err_res["type"] is FlowResultType.FORM
    assert err_res["step_id"] == "identity"
    assert err_res["errors"] == {CONF_DISPLAY_NAME: "name_required"}

    # 2. Renaming display_name updates ConfigEntry title and clears omitted person entity
    done_rename = await hass.config_entries.options.async_configure(
        opt["flow_id"],
        {
            CONF_DISPLAY_NAME: "New Name",
            CONF_HA_USER_ID: "",
            CONF_LANGUAGE_OVERRIDE: "it",
        },
    )
    assert done_rename["type"] is FlowResultType.CREATE_ENTRY
    assert person_entry.title == "Calories Buddy — New Name"
    merged = merged_entry_config(person_entry)
    assert merged[CONF_DISPLAY_NAME] == "New Name"
    assert merged[CONF_HA_PERSON_ENTITY] is None
    assert merged[CONF_HA_USER_ID] is None
    assert merged[CONF_LANGUAGE_OVERRIDE] == "it"

    # 3. Selecting ha_person_entity with cleared display_name & ha_user_id auto-populates both
    opt2 = await hass.config_entries.options.async_init(person_entry.entry_id)
    await hass.config_entries.options.async_configure(
        opt2["flow_id"], {"next_step_id": "identity"}
    )
    done_link = await hass.config_entries.options.async_configure(
        opt2["flow_id"],
        {
            CONF_HA_PERSON_ENTITY: "person.elena",
            CONF_DISPLAY_NAME: "",
            CONF_HA_USER_ID: "",
            CONF_LANGUAGE_OVERRIDE: "en",
        },
    )
    assert done_link["type"] is FlowResultType.CREATE_ENTRY
    assert person_entry.title == "Calories Buddy — Elena Bianchi"
    merged_linked = merged_entry_config(person_entry)
    assert merged_linked[CONF_HA_PERSON_ENTITY] == "person.elena"
    assert merged_linked[CONF_DISPLAY_NAME] == "Elena Bianchi"
    assert merged_linked[CONF_HA_USER_ID] == "ha_uid_elena"
    assert merged_linked[CONF_LANGUAGE_OVERRIDE] == "en"


async def test_person_llm_override_two_step_config_flow_and_training_section_collapse(
    hass: HomeAssistant,
) -> None:
    """ConfigFlow uses 2-step Person LLM override and collapses empty training_targets."""
    hub_entry = MockConfigEntry(
        domain=DOMAIN,
        title="Calories Buddy — Household Hub",
        unique_id="hub",
        data={
            ENTRY_KIND: ENTRY_KIND_HUB,
            CONF_LANGUAGE: "en",
            CONF_LLM_PROVIDER: LLM_PROVIDER_NONE,
        },
    )
    hub_entry.add_to_hass(hass)

    class _OkClient:
        async def health_check(self) -> bool:
            return True

    # Person 1: override enabled + OpenAI -> person_llm -> person_llm_details
    flow = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert flow["step_id"] == "person_identity"
    await hass.config_entries.flow.async_configure(
        flow["flow_id"], {CONF_DISPLAY_NAME: "Paolo"}
    )
    man_step = await hass.config_entries.flow.async_configure(
        flow["flow_id"],
        {
            SECTION_BODY_METRICS: {
                CONF_SEX: "male",
                CONF_BIRTH_YEAR: 1988,
                CONF_HEIGHT_CM: 178.0,
                CONF_INITIAL_WEIGHT_KG: 76.0,
            },
            SECTION_GOALS: {
                CONF_TARGET_MODE: "manual",
                CONF_GOAL_TYPE: "maintain",
                CONF_WEEKLY_RATE_KG: 0.0,
            },
            SECTION_TDEE_SETTINGS: {
                CONF_TDEE_ENGINE: "static",
                CONF_ACTIVITY_LEVEL: "moderate",
                CONF_WEARABLE_CORRECTION_FACTOR: 1.0,
            },
        },
    )
    assert man_step["step_id"] == "person_manual_targets"
    man_sections = {
        str(k): v
        for k, v in man_step["data_schema"].schema.items()
        if isinstance(v, section)
    }
    assert man_sections[SECTION_REST_TARGETS].options["collapsed"] is False
    assert man_sections[SECTION_TRAINING_TARGETS].options["collapsed"] is True

    # Submit manual_targets omitting optional training_targets section entirely
    ent_step = await hass.config_entries.flow.async_configure(
        flow["flow_id"],
        {
            SECTION_REST_TARGETS: {
                CONF_MANUAL_KCAL: 2100.0,
                CONF_MANUAL_PROTEIN_G: 150.0,
                CONF_MANUAL_CARBS_G: 220.0,
                CONF_MANUAL_FAT_G: 65.0,
            }
        },
    )
    assert ent_step["step_id"] == "person_entities"

    llm_step = await hass.config_entries.flow.async_configure(flow["flow_id"], {})
    assert llm_step["step_id"] == "person_llm"
    assert {str(k) for k in llm_step["data_schema"].schema} == {
        CONF_LLM_OVERRIDE_ENABLED,
        CONF_LLM_PROVIDER,
    }

    details_step = await hass.config_entries.flow.async_configure(
        flow["flow_id"],
        {
            CONF_LLM_OVERRIDE_ENABLED: True,
            CONF_LLM_PROVIDER: LLM_PROVIDER_OPENAI,
        },
    )
    assert details_step["step_id"] == "person_llm_details"
    assert details_step["description_placeholders"] == {"provider": "OpenAI"}
    assert {str(k) for k in details_step["data_schema"].schema} == {
        CONF_LLM_API_KEY,
        CONF_LLM_MODEL,
        CONF_LLM_TIMEOUT_S,
    }

    with patch(
        "custom_components.ha_calories_buddy.config_flow.create_llm_client",
        return_value=_OkClient(),
    ):
        diet_step = await hass.config_entries.flow.async_configure(
            flow["flow_id"],
            {
                CONF_LLM_API_KEY: "sk-paolo-key",
                CONF_LLM_MODEL: "gpt-4o-mini",
                CONF_LLM_TIMEOUT_S: 60.0,
            },
        )
    assert diet_step["step_id"] == "person_diet"

    created = await hass.config_entries.flow.async_configure(flow["flow_id"], {})
    assert created["type"] is FlowResultType.CREATE_ENTRY
    assert created["data"][CONF_LLM_OVERRIDE_ENABLED] is True
    assert created["data"][CONF_LLM_PROVIDER] == LLM_PROVIDER_OPENAI
    assert created["data"][CONF_LLM_API_KEY] == "sk-paolo-key"
    assert created["data"][CONF_LLM_BASE_URL] is None
    assert created["data"][CONF_AI_TASK_ENTITY] is None

    # Person 2: override enabled + provider=none skips person_llm_details immediately
    flow2 = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    await hass.config_entries.flow.async_configure(
        flow2["flow_id"], {CONF_DISPLAY_NAME: "Anna"}
    )
    await hass.config_entries.flow.async_configure(
        flow2["flow_id"],
        {
            SECTION_BODY_METRICS: {CONF_SEX: "female"},
            SECTION_GOALS: {CONF_TARGET_MODE: "physiology"},
            SECTION_TDEE_SETTINGS: {},
        },
    )
    await hass.config_entries.flow.async_configure(flow2["flow_id"], {})
    diet2 = await hass.config_entries.flow.async_configure(
        flow2["flow_id"],
        {
            CONF_LLM_OVERRIDE_ENABLED: True,
            CONF_LLM_PROVIDER: LLM_PROVIDER_NONE,
        },
    )
    assert diet2["step_id"] == "person_diet"


async def test_llm_validation_field_level_errors_and_friendly_provider_names(
    hass: HomeAssistant,
) -> None:
    """Missing API key / model attach field-level errors and display friendly provider names."""
    expected_labels = {
        LLM_PROVIDER_HA_AI_TASK: "Home Assistant AI Task",
        LLM_PROVIDER_OPENAI: "OpenAI",
        LLM_PROVIDER_ANTHROPIC: "Anthropic Claude",
        LLM_PROVIDER_GEMINI: "Google Gemini",
        LLM_PROVIDER_OLLAMA: "Ollama",
        LLM_PROVIDER_OPENAI_COMPAT: "OpenAI-Compatible",
    }
    for slug, label in expected_labels.items():
        assert PROVIDER_DISPLAY_NAMES[slug] == label

    # 1. Hub ConfigFlow with Anthropic: empty API key -> CONF_LLM_API_KEY error,
    #    empty model -> CONF_LLM_MODEL error, failed health_check -> base error
    flow = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    step2 = await hass.config_entries.flow.async_configure(
        flow["flow_id"],
        {CONF_LANGUAGE: "en", CONF_LLM_PROVIDER: LLM_PROVIDER_ANTHROPIC},
    )
    assert step2["step_id"] == "hub_llm"
    assert step2["description_placeholders"] == {"provider": "Anthropic Claude"}

    err_key = await hass.config_entries.flow.async_configure(
        flow["flow_id"],
        {
            CONF_LLM_API_KEY: "",
            CONF_LLM_MODEL: "claude-sonnet-4-5",
            CONF_LLM_TIMEOUT_S: 60.0,
        },
    )
    assert err_key["type"] is FlowResultType.FORM
    assert err_key["errors"] == {CONF_LLM_API_KEY: "api_key_required"}
    assert "base" not in err_key["errors"]
    assert err_key["description_placeholders"] == {"provider": "Anthropic Claude"}

    err_model = await hass.config_entries.flow.async_configure(
        flow["flow_id"],
        {
            CONF_LLM_API_KEY: "sk-ant-valid",
            CONF_LLM_MODEL: "   ",
            CONF_LLM_TIMEOUT_S: 60.0,
        },
    )
    assert err_model["type"] is FlowResultType.FORM
    assert err_model["errors"] == {CONF_LLM_MODEL: "model_required"}
    assert "base" not in err_model["errors"]

    class _FailingClient:
        async def health_check(self) -> bool:
            return False

    with patch(
        "custom_components.ha_calories_buddy.config_flow.create_llm_client",
        return_value=_FailingClient(),
    ):
        err_conn = await hass.config_entries.flow.async_configure(
            flow["flow_id"],
            {
                CONF_LLM_API_KEY: "sk-ant-valid",
                CONF_LLM_MODEL: "claude-sonnet-4-5",
                CONF_LLM_TIMEOUT_S: 60.0,
            },
        )
    assert err_conn["type"] is FlowResultType.FORM
    assert err_conn["errors"] == {"base": "cannot_connect"}

    # 2. Person OptionsFlow llm_details also attaches field-level errors and friendly {provider}
    person_entry = MockConfigEntry(
        domain=DOMAIN,
        title="Calories Buddy — Marco",
        unique_id="person_llm_err_test",
        data={
            ENTRY_KIND: ENTRY_KIND_PERSON,
            CONF_PERSON_ID: "person_llm_err_test",
            CONF_DISPLAY_NAME: "Marco",
        },
    )
    person_entry.add_to_hass(hass)

    opt = await hass.config_entries.options.async_init(person_entry.entry_id)
    await hass.config_entries.options.async_configure(
        opt["flow_id"], {"next_step_id": "llm"}
    )
    opt_details = await hass.config_entries.options.async_configure(
        opt["flow_id"],
        {CONF_LLM_OVERRIDE_ENABLED: True, CONF_LLM_PROVIDER: LLM_PROVIDER_GEMINI},
    )
    assert opt_details["step_id"] == "llm_details"
    assert opt_details["description_placeholders"] == {"provider": "Google Gemini"}

    opt_err = await hass.config_entries.options.async_configure(
        opt["flow_id"],
        {
            CONF_LLM_API_KEY: "",
            CONF_LLM_MODEL: "",
            CONF_LLM_TIMEOUT_S: 60.0,
        },
    )
    assert opt_err["type"] is FlowResultType.FORM
    assert opt_err["step_id"] == "llm_details"
    assert opt_err["errors"] == {
        CONF_LLM_API_KEY: "api_key_required",
        CONF_LLM_MODEL: "model_required",
    }
    assert opt_err["description_placeholders"] == {"provider": "Google Gemini"}


def test_translations_recursive_key_and_placeholder_parity() -> None:
    """strings.json, translations/en.json, and translations/it.json have 100% recursive key and placeholder parity."""
    comp_dir = (
        Path(__file__).resolve().parents[2]
        / "custom_components"
        / "ha_calories_buddy"
    )
    strings_data: dict[str, Any] = json.loads(
        (comp_dir / "strings.json").read_text(encoding="utf-8")
    )
    en_data: dict[str, Any] = json.loads(
        (comp_dir / "translations" / "en.json").read_text(encoding="utf-8")
    )
    it_data: dict[str, Any] = json.loads(
        (comp_dir / "translations" / "it.json").read_text(encoding="utf-8")
    )

    assert strings_data == en_data

    placeholder_re = re.compile(r"\{([a-zA-Z0-9_]+)\}")

    def _collect_leaves(
        node: dict[str, Any], prefix: str = ""
    ) -> dict[str, set[str]]:
        leaves: dict[str, set[str]] = {}
        for key, value in node.items():
            path = f"{prefix}.{key}" if prefix else key
            if isinstance(value, dict):
                assert value, f"Empty object at {path}"
                leaves.update(_collect_leaves(value, path))
            else:
                assert isinstance(value, str), f"Expected string at {path}"
                assert value.strip(), f"Empty translation string at {path}"
                leaves[path] = set(placeholder_re.findall(value))
        return leaves

    strings_leaves = _collect_leaves(strings_data)
    en_leaves = _collect_leaves(en_data)
    it_leaves = _collect_leaves(it_data)

    assert set(strings_leaves) == set(en_leaves) == set(it_leaves)
    for path, expected_placeholders in strings_leaves.items():
        assert it_leaves[path] == expected_placeholders, (
            f"Placeholder mismatch at {path}: "
            f"en={expected_placeholders} vs it={it_leaves[path]}"
        )

    # Verify required UX steps, errors, and section schemas are fully translated
    assert "identity" in strings_data["options"]["step"]["init"]["menu_options"]
    assert "identity" in strings_data["options"]["step"]
    assert "person_llm_details" in strings_data["config"]["step"]
    assert "llm_details" in strings_data["options"]["step"]
    assert "name_required" in strings_data["options"]["error"]

    for flow_root, bio_step, man_step in (
        ("config", "person_biometrics", "person_manual_targets"),
        ("options", "biometrics", "manual_targets"),
    ):
        for step_id, schema in (
            (bio_step, _biometrics_schema({})),
            (man_step, _manual_targets_schema({})),
        ):
            step_tr = strings_data[flow_root]["step"][step_id]
            assert "sections" in step_tr
            assert "data" not in step_tr
            for sec_marker, sec_val in schema.schema.items():
                assert isinstance(sec_val, section)
                sec_name = str(sec_marker)
                assert sec_name in step_tr["sections"]
                sec_tr = step_tr["sections"][sec_name]
                assert sec_tr["name"].strip()
                expected_fields = {str(k) for k in sec_val.schema.schema}
                assert set(sec_tr["data"]) == expected_fields
