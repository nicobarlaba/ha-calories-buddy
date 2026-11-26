"""ConfigFlow and OptionsFlow integration tests."""

from __future__ import annotations

from unittest.mock import patch

from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.ha_calories_buddy.config_flow import merged_entry_config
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
    LLM_PROVIDER_HA_AI_TASK,
    LLM_PROVIDER_NONE,
    LLM_PROVIDER_OLLAMA,
    LLM_PROVIDER_OPENAI,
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
            CONF_SEX: "male",
            CONF_BIRTH_YEAR: 1990,
            CONF_HEIGHT_CM: 180.0,
            CONF_INITIAL_WEIGHT_KG: 80.0,
            CONF_TARGET_MODE: "physiology",
            CONF_GOAL_TYPE: "lose_weight",
            CONF_WEEKLY_RATE_KG: -0.4,
            CONF_TDEE_ENGINE: "wearable_dynamic",
            CONF_ACTIVITY_LEVEL: "moderate",
            CONF_WEARABLE_CORRECTION_FACTOR: 0.9,
        },
    )
    assert res2_ent["step_id"] == "person_entities"

    res2_llm = await hass.config_entries.flow.async_configure(res2["flow_id"], {})
    assert res2_llm["step_id"] == "person_llm"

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
            CONF_SEX: "female",
            CONF_BIRTH_YEAR: 1993,
            CONF_HEIGHT_CM: 165.0,
            CONF_INITIAL_WEIGHT_KG: 58.0,
            CONF_TARGET_MODE: "manual",
            CONF_GOAL_TYPE: "maintain",
            CONF_WEEKLY_RATE_KG: 0.0,
            CONF_TDEE_ENGINE: "static",
            CONF_ACTIVITY_LEVEL: "light",
            CONF_WEARABLE_CORRECTION_FACTOR: 1.0,
        },
    )
    assert res3_man["step_id"] == "person_manual_targets"

    res3_ent = await hass.config_entries.flow.async_configure(
        res3["flow_id"],
        {
            CONF_MANUAL_KCAL: 1850.0,
            CONF_MANUAL_PROTEIN_G: 120.0,
            CONF_MANUAL_CARBS_G: 200.0,
            CONF_MANUAL_FAT_G: 60.0,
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

    # 2. Clear optional biometrics and manual target numbers
    opt_bio = await hass.config_entries.options.async_init(person_entry.entry_id)
    bio_form = await hass.config_entries.options.async_configure(
        opt_bio["flow_id"],
        {"next_step_id": "biometrics"},
    )
    assert bio_form["step_id"] == "biometrics"
    man_form = await hass.config_entries.options.async_configure(
        opt_bio["flow_id"],
        {
            CONF_SEX: "male",
            CONF_BIRTH_YEAR: 1990,
            CONF_HEIGHT_CM: 180.0,
            CONF_INITIAL_WEIGHT_KG: 80.0,
            CONF_TARGET_MODE: "manual",
            CONF_GOAL_TYPE: "maintain",
            CONF_WEEKLY_RATE_KG: 0.0,
            CONF_TDEE_ENGINE: "static",
            CONF_ACTIVITY_LEVEL: "moderate",
            CONF_WEARABLE_CORRECTION_FACTOR: 1.0,
        },
    )
    assert man_form["step_id"] == "manual_targets"
    man_done = await hass.config_entries.options.async_configure(
        opt_bio["flow_id"],
        {
            CONF_MANUAL_KCAL: 2100.0,
            CONF_MANUAL_PROTEIN_G: 155.0,
            CONF_MANUAL_CARBS_G: 220.0,
            CONF_MANUAL_FAT_G: 65.0,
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


async def test_person_llm_override_options_sanitizes_provider_switch_and_disable(
    hass: HomeAssistant,
) -> None:
    """Switching or disabling per-person LLM override clears stale provider fields."""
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

    # 1. Switch override provider ollama -> openai even if form submits stale base_url
    with patch(
        "custom_components.ha_calories_buddy.config_flow.create_llm_client",
        side_effect=lambda cfg, _sess: _FakeOpenAIClient(cfg),
    ):
        opt = await hass.config_entries.options.async_init(person_entry.entry_id)
        llm_form = await hass.config_entries.options.async_configure(
            opt["flow_id"], {"next_step_id": "llm"}
        )
        assert llm_form["step_id"] == "llm"
        done_openai = await hass.config_entries.options.async_configure(
            opt["flow_id"],
            {
                CONF_LLM_OVERRIDE_ENABLED: True,
                CONF_LLM_PROVIDER: LLM_PROVIDER_OPENAI,
                CONF_LLM_API_KEY: "sk-sara-key",
                CONF_LLM_BASE_URL: "http://localhost:11434",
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

    # 2. Disabling override clears all provider credentials and endpoints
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
