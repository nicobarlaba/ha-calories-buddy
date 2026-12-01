"""ConfigFlow and OptionsFlow for ha-calories-buddy (1 Hub + N Person Profiles)."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Mapping
from typing import Any

import probatio as vol
from homeassistant import config_entries
from homeassistant.config_entries import ConfigFlowResult
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import SectionConfig, section
from homeassistant.helpers import selector
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from custom_components.ha_calories_buddy.const import (
    CONF_ACTIVE_KCAL_ENTITY,
    CONF_ACTIVITIES_ENTITY,
    CONF_ACTIVITY_LEVEL,
    CONF_AI_TASK_ENTITY,
    CONF_ALLERGIES,
    CONF_BIRTH_YEAR,
    CONF_BLACKLIST,
    CONF_BODY_FAT_ENTITY,
    CONF_BODY_FAT_PCT,
    CONF_DIETARY_REGIME,
    CONF_DISPLAY_NAME,
    CONF_GLOBAL_BASELINE_NOTES,
    CONF_GOAL_TYPE,
    CONF_HA_PERSON_ENTITY,
    CONF_HA_USER_ID,
    CONF_HEIGHT_CM,
    CONF_INITIAL_WEIGHT_KG,
    CONF_INTOLERANCES,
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
    CONF_MANUAL_TRAINING_CARBS_G,
    CONF_MANUAL_TRAINING_FAT_G,
    CONF_MANUAL_TRAINING_FIBER_G,
    CONF_MANUAL_TRAINING_KCAL,
    CONF_MANUAL_TRAINING_PROTEIN_G,
    CONF_MEAL_SLOTS,
    CONF_NOTIFY_SERVICE,
    CONF_PERSON_ID,
    CONF_SEX,
    CONF_STEPS_ENTITY,
    CONF_TARGET_BODY_FAT_PCT,
    CONF_TARGET_MODE,
    CONF_TARGET_WEIGHT_KG,
    CONF_TDEE_ENGINE,
    CONF_TODO_ENTITY,
    CONF_TOTAL_KCAL_ENTITY,
    CONF_USDA_API_KEY,
    CONF_WEARABLE_CORRECTION_FACTOR,
    CONF_WEEKLY_RATE_KG,
    CONF_WEIGHT_ENTITY,
    CONF_WORKOUT_CALENDAR_ENTITY,
    DEFAULT_LANGUAGE,
    DEFAULT_LLM_TIMEOUT_CLOUD_S,
    DEFAULT_LLM_TIMEOUT_LOCAL_S,
    DEFAULT_MEAL_SLOTS_EN,
    DEFAULT_MEAL_SLOTS_IT,
    DEFAULT_WEARABLE_CORRECTION_FACTOR,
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
    LLM_PROVIDERS,
    SUPPORTED_LANGUAGES,
)
from custom_components.ha_calories_buddy.core.llm.factory import create_llm_client
from custom_components.ha_calories_buddy.core.logging import get_logger, log_event
from custom_components.ha_calories_buddy.core.models import (
    ActivityLevel,
    GoalType,
    LLMConfig,
    Sex,
    TargetMode,
    TDEEEngineType,
)
from custom_components.ha_calories_buddy.ha_llm_client import HAAITaskLLMClient

_LOGGER = get_logger(__name__)

PROVIDER_DISPLAY_NAMES: dict[str, str] = {
    LLM_PROVIDER_NONE: "None",
    LLM_PROVIDER_HA_AI_TASK: "Home Assistant AI Task",
    LLM_PROVIDER_OPENAI: "OpenAI",
    LLM_PROVIDER_ANTHROPIC: "Anthropic Claude",
    LLM_PROVIDER_GEMINI: "Google Gemini",
    LLM_PROVIDER_OLLAMA: "Ollama",
    LLM_PROVIDER_OPENAI_COMPAT: "OpenAI-Compatible",
}

SECTION_BODY_METRICS = "body_metrics"
SECTION_GOALS = "goals"
SECTION_TDEE_SETTINGS = "tdee_settings"
SECTION_REST_TARGETS = "rest_targets"
SECTION_TRAINING_TARGETS = "training_targets"

_TRAINING_TARGET_KEYS: tuple[str, ...] = (
    CONF_MANUAL_TRAINING_KCAL,
    CONF_MANUAL_TRAINING_PROTEIN_G,
    CONF_MANUAL_TRAINING_CARBS_G,
    CONF_MANUAL_TRAINING_FAT_G,
    CONF_MANUAL_TRAINING_FIBER_G,
)

DEFAULT_MODELS_BY_PROVIDER: dict[str, str] = {
    LLM_PROVIDER_OPENAI: "gpt-4o-mini",
    LLM_PROVIDER_ANTHROPIC: "claude-sonnet-4-5",
    LLM_PROVIDER_GEMINI: "gemini-2.5-flash",
    LLM_PROVIDER_OLLAMA: "qwen2.5:14b",
    LLM_PROVIDER_OPENAI_COMPAT: "local-model",
}

DEFAULT_BASE_URLS_BY_PROVIDER: dict[str, str] = {
    LLM_PROVIDER_OLLAMA: "http://localhost:11434",
    LLM_PROVIDER_OPENAI_COMPAT: "http://localhost:1234/v1",
}

_CLEARED_LLM_KEYS_BY_PROVIDER: dict[str, tuple[str, ...]] = {
    LLM_PROVIDER_NONE: (
        CONF_LLM_API_KEY,
        CONF_LLM_BASE_URL,
        CONF_LLM_MODEL,
        CONF_AI_TASK_ENTITY,
        CONF_LLM_TIMEOUT_S,
    ),
    LLM_PROVIDER_HA_AI_TASK: (
        CONF_LLM_API_KEY,
        CONF_LLM_BASE_URL,
        CONF_LLM_MODEL,
    ),
    LLM_PROVIDER_OLLAMA: (
        CONF_LLM_API_KEY,
        CONF_AI_TASK_ENTITY,
    ),
    LLM_PROVIDER_OPENAI: (
        CONF_LLM_BASE_URL,
        CONF_AI_TASK_ENTITY,
    ),
    LLM_PROVIDER_ANTHROPIC: (
        CONF_LLM_BASE_URL,
        CONF_AI_TASK_ENTITY,
    ),
    LLM_PROVIDER_GEMINI: (
        CONF_LLM_BASE_URL,
        CONF_AI_TASK_ENTITY,
    ),
    LLM_PROVIDER_OPENAI_COMPAT: (CONF_AI_TASK_ENTITY,),
}


def merged_entry_config(entry: config_entries.ConfigEntry) -> dict[str, Any]:
    """Return merged ConfigEntry data and options."""
    return {**entry.data, **entry.options}


def _sanitize_llm_provider_fields(
    data: dict[str, Any], provider: str
) -> dict[str, Any]:
    """Explicitly clear LLM keys not applicable to the chosen provider."""
    sanitized = dict(data)
    normalized_provider = str(provider or LLM_PROVIDER_NONE).strip()
    keys_to_clear = _CLEARED_LLM_KEYS_BY_PROVIDER.get(
        normalized_provider,
        _CLEARED_LLM_KEYS_BY_PROVIDER[LLM_PROVIDER_NONE],
    )
    for key in keys_to_clear:
        sanitized[key] = None
    return sanitized


def _provider_display_name(provider: str) -> str:
    """Return a human-friendly display name for an LLM provider slug."""
    return PROVIDER_DISPLAY_NAMES.get(provider, provider)


def _flatten_section_input(
    user_input: Mapping[str, Any],
    schema: vol.Schema,
) -> dict[str, Any]:
    """Flatten data_entry_flow.section() payloads into a flat config dictionary."""
    section_names: set[str] = {
        str(key.schema if isinstance(key, vol.Marker) else key)
        for key, validator in schema.schema.items()
        if isinstance(validator, section)
    }
    flattened: dict[str, Any] = {}
    for key, value in user_input.items():
        if key in section_names and isinstance(value, Mapping):
            flattened.update(value)
        else:
            flattened[key] = value
    return flattened


def _iter_optional_field_names(schema: vol.Schema) -> list[str]:
    """Return all vol.Optional field names, descending into section() sub-schemas."""
    optional_names: list[str] = []
    for key, validator in schema.schema.items():
        if isinstance(validator, section):
            optional_names.extend(_iter_optional_field_names(validator.schema))
        elif isinstance(key, vol.Optional):
            optional_names.append(str(key.schema))
    return optional_names


def _merge_step_options(
    base: Mapping[str, Any],
    schema: vol.Schema,
    user_input: Mapping[str, Any],
) -> dict[str, Any]:
    """Merge (flattened) step input into base options, clearing omitted Optional keys."""
    flat_input = _flatten_section_input(user_input, schema)
    merged = dict(base)
    for key_name in _iter_optional_field_names(schema):
        if key_name not in flat_input:
            merged[key_name] = None
    merged.update(flat_input)
    return merged


def _resolve_identity_input(
    hass: HomeAssistant,
    user_input: Mapping[str, Any],
) -> tuple[dict[str, Any], dict[str, str]]:
    """Validate and resolve Person identity fields from form input and HA state."""
    raw_person_entity = user_input.get(CONF_HA_PERSON_ENTITY)
    ha_person_entity = (
        str(raw_person_entity).strip() if raw_person_entity else None
    )
    display_name = str(user_input.get(CONF_DISPLAY_NAME) or "").strip()
    ha_user_id = str(user_input.get(CONF_HA_USER_ID) or "").strip() or None

    if ha_person_entity:
        state = hass.states.get(ha_person_entity)
        if state is not None:
            if not display_name:
                display_name = str(
                    state.attributes.get("friendly_name") or state.name
                ).strip()
            if not ha_user_id and state.attributes.get("user_id"):
                ha_user_id = str(state.attributes["user_id"])

    if not display_name:
        return {}, {CONF_DISPLAY_NAME: "name_required"}

    resolved: dict[str, Any] = {
        CONF_HA_PERSON_ENTITY: ha_person_entity,
        CONF_HA_USER_ID: ha_user_id,
        CONF_DISPLAY_NAME: display_name,
        CONF_LANGUAGE_OVERRIDE: str(
            user_input.get(CONF_LANGUAGE_OVERRIDE) or "inherit"
        ),
    }
    return resolved, {}


def _find_hub_entry(hass: HomeAssistant) -> config_entries.ConfigEntry | None:
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.data.get(ENTRY_KIND) == ENTRY_KIND_HUB:
            return entry
    return None


def _resolve_effective_language(
    hass: HomeAssistant, config: Mapping[str, Any]
) -> str:
    """Resolve effective language from person override or Hub configuration."""
    lang_ovr = str(config.get(CONF_LANGUAGE_OVERRIDE) or "inherit")
    if lang_ovr != "inherit":
        return lang_ovr
    hub = _find_hub_entry(hass)
    if hub is None:
        return DEFAULT_LANGUAGE
    return str(merged_entry_config(hub).get(CONF_LANGUAGE) or DEFAULT_LANGUAGE)


async def _validate_llm_input(
    hass: HomeAssistant, user_input: dict[str, Any]
) -> dict[str, str]:
    """Validate LLM credentials and connectivity if a provider is active."""
    provider = str(user_input.get(CONF_LLM_PROVIDER, LLM_PROVIDER_NONE))
    if provider in ("", LLM_PROVIDER_NONE):
        return {}

    if provider == LLM_PROVIDER_HA_AI_TASK:
        ai_task_entity = str(user_input.get(CONF_AI_TASK_ENTITY) or "").strip() or None
        cfg = LLMConfig(
            provider=provider,
            ai_task_entity=ai_task_entity,
            timeout_s=10.0,
        )
        client = HAAITaskLLMClient(hass, cfg, async_get_clientsession(hass))
        if not await client.health_check():
            log_event(
                _LOGGER,
                logging.WARNING,
                "config_flow_llm_health_check_failed",
                provider=provider,
            )
            return {"base": "cannot_connect"}
        return {}

    api_key = str(user_input.get(CONF_LLM_API_KEY) or "").strip() or None
    base_url = str(user_input.get(CONF_LLM_BASE_URL) or "").strip() or DEFAULT_BASE_URLS_BY_PROVIDER.get(provider)
    if CONF_LLM_MODEL in user_input:
        model = str(user_input.get(CONF_LLM_MODEL) or "").strip()
    else:
        model = DEFAULT_MODELS_BY_PROVIDER.get(provider, "")

    errors: dict[str, str] = {}
    if provider in (LLM_PROVIDER_OPENAI, LLM_PROVIDER_ANTHROPIC, LLM_PROVIDER_GEMINI) and not api_key:
        errors[CONF_LLM_API_KEY] = "api_key_required"
    if not model:
        errors[CONF_LLM_MODEL] = "model_required"
    if errors:
        return errors

    user_input[CONF_LLM_MODEL] = model
    if base_url:
        user_input[CONF_LLM_BASE_URL] = base_url

    cfg = LLMConfig(
        provider=provider,
        api_key=api_key,
        base_url=base_url,
        model=model,
        timeout_s=10.0,
    )
    direct_client = create_llm_client(cfg, async_get_clientsession(hass))
    if direct_client is None:
        return {}
    if not await direct_client.health_check():
        log_event(
            _LOGGER,
            logging.WARNING,
            "config_flow_llm_health_check_failed",
            provider=provider,
        )
        return {"base": "cannot_connect"}
    return {}


def _suggested_ai_task_entity(defaults: dict[str, Any], hass: HomeAssistant | None) -> str | None:
    if defaults.get(CONF_AI_TASK_ENTITY):
        return str(defaults[CONF_AI_TASK_ENTITY])
    if hass is not None:
        discovered = hass.states.async_entity_ids("ai_task")
        if len(discovered) == 1:
            return discovered[0]
    return None


def _default_timeout_for_provider(provider: str) -> float:
    if provider in (LLM_PROVIDER_OLLAMA, LLM_PROVIDER_OPENAI_COMPAT):
        return DEFAULT_LLM_TIMEOUT_LOCAL_S
    return DEFAULT_LLM_TIMEOUT_CLOUD_S


def _hub_base_schema(defaults: dict[str, Any]) -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(
                CONF_LANGUAGE, default=defaults.get(CONF_LANGUAGE) or DEFAULT_LANGUAGE
            ): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=SUPPORTED_LANGUAGES,
                    translation_key="language",
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            ),
            vol.Required(
                CONF_LLM_PROVIDER,
                default=defaults.get(CONF_LLM_PROVIDER) or LLM_PROVIDER_NONE,
            ): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=LLM_PROVIDERS,
                    translation_key="llm_provider",
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            ),
            vol.Optional(
                CONF_USDA_API_KEY, default=defaults.get(CONF_USDA_API_KEY) or ""
            ): selector.TextSelector(
                selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
            ),
            vol.Optional(
                CONF_GLOBAL_BASELINE_NOTES,
                default=defaults.get(CONF_GLOBAL_BASELINE_NOTES) or "",
            ): selector.TextSelector(selector.TextSelectorConfig(multiline=True)),
        }
    )


def _llm_provider_details_schema(
    provider: str,
    defaults: Mapping[str, Any],
    hass: HomeAssistant | None = None,
    *,
    previous_provider: str | None = None,
) -> vol.Schema:
    same_provider = (previous_provider or defaults.get(CONF_LLM_PROVIDER)) == provider
    suggested_ai_task = _suggested_ai_task_entity(
        dict(defaults) if same_provider else {}, hass
    )
    default_timeout = (
        float(defaults[CONF_LLM_TIMEOUT_S])
        if same_provider and defaults.get(CONF_LLM_TIMEOUT_S) not in (None, "")
        else _default_timeout_for_provider(provider)
    )
    timeout_selector = selector.NumberSelector(
        selector.NumberSelectorConfig(
            min=15.0,
            max=600.0,
            step=5.0,
            unit_of_measurement="s",
            mode=selector.NumberSelectorMode.BOX,
        )
    )

    if provider == LLM_PROVIDER_HA_AI_TASK:
        return vol.Schema(
            {
                vol.Optional(
                    CONF_AI_TASK_ENTITY,
                    description={"suggested_value": suggested_ai_task},
                ): selector.EntitySelector(
                    selector.EntitySelectorConfig(domain="ai_task")
                ),
                vol.Optional(
                    CONF_LLM_TIMEOUT_S,
                    default=default_timeout,
                ): timeout_selector,
            }
        )

    default_model = (
        str(defaults[CONF_LLM_MODEL])
        if same_provider
        and CONF_LLM_MODEL in defaults
        and defaults[CONF_LLM_MODEL] is not None
        else DEFAULT_MODELS_BY_PROVIDER.get(provider, "")
    )
    default_base_url = (
        str(defaults[CONF_LLM_BASE_URL])
        if same_provider
        and CONF_LLM_BASE_URL in defaults
        and defaults[CONF_LLM_BASE_URL] is not None
        else DEFAULT_BASE_URLS_BY_PROVIDER.get(provider, "")
    )

    if provider == LLM_PROVIDER_OLLAMA:
        return vol.Schema(
            {
                vol.Required(
                    CONF_LLM_BASE_URL, default=default_base_url
                ): selector.TextSelector(),
                vol.Required(
                    CONF_LLM_MODEL, default=default_model
                ): selector.TextSelector(),
                vol.Required(
                    CONF_LLM_TIMEOUT_S, default=default_timeout
                ): timeout_selector,
            }
        )

    if provider in (LLM_PROVIDER_OPENAI, LLM_PROVIDER_ANTHROPIC, LLM_PROVIDER_GEMINI):
        return vol.Schema(
            {
                vol.Required(
                    CONF_LLM_API_KEY,
                    default=(defaults.get(CONF_LLM_API_KEY) or "") if same_provider else "",
                ): selector.TextSelector(
                    selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
                ),
                vol.Required(
                    CONF_LLM_MODEL, default=default_model
                ): selector.TextSelector(),
                vol.Required(
                    CONF_LLM_TIMEOUT_S, default=default_timeout
                ): timeout_selector,
            }
        )

    # openai_compatible
    return vol.Schema(
        {
            vol.Required(
                CONF_LLM_BASE_URL, default=default_base_url
            ): selector.TextSelector(),
            vol.Required(
                CONF_LLM_MODEL, default=default_model
            ): selector.TextSelector(),
            vol.Optional(
                CONF_LLM_API_KEY,
                default=(defaults.get(CONF_LLM_API_KEY) or "") if same_provider else "",
            ): selector.TextSelector(
                selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
            ),
            vol.Required(
                CONF_LLM_TIMEOUT_S, default=default_timeout
            ): timeout_selector,
        }
    )


def _identity_schema(defaults: Mapping[str, Any]) -> vol.Schema:
    """Build the shared Person Identity schema for ConfigFlow and OptionsFlow."""
    return vol.Schema(
        {
            vol.Optional(
                CONF_HA_PERSON_ENTITY,
                description={"suggested_value": defaults.get(CONF_HA_PERSON_ENTITY)},
            ): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="person")
            ),
            vol.Optional(
                CONF_DISPLAY_NAME,
                default=str(defaults.get(CONF_DISPLAY_NAME) or ""),
            ): selector.TextSelector(),
            vol.Optional(
                CONF_HA_USER_ID,
                default=str(defaults.get(CONF_HA_USER_ID) or ""),
            ): selector.TextSelector(),
            vol.Required(
                CONF_LANGUAGE_OVERRIDE,
                default=str(defaults.get(CONF_LANGUAGE_OVERRIDE) or "inherit"),
            ): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=["inherit", *SUPPORTED_LANGUAGES],
                    translation_key="language_override",
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            ),
        }
    )


def _biometrics_schema(defaults: Mapping[str, Any]) -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(SECTION_BODY_METRICS): section(
                vol.Schema(
                    {
                        vol.Required(
                            CONF_SEX, default=defaults.get(CONF_SEX, Sex.MALE.value)
                        ): selector.SelectSelector(
                            selector.SelectSelectorConfig(
                                options=[Sex.MALE.value, Sex.FEMALE.value],
                                translation_key="sex",
                                mode=selector.SelectSelectorMode.DROPDOWN,
                            )
                        ),
                        vol.Required(
                            CONF_BIRTH_YEAR,
                            default=int(defaults.get(CONF_BIRTH_YEAR, 1990)),
                        ): selector.NumberSelector(
                            selector.NumberSelectorConfig(
                                min=1920,
                                max=2020,
                                step=1,
                                mode=selector.NumberSelectorMode.BOX,
                            )
                        ),
                        vol.Required(
                            CONF_HEIGHT_CM,
                            default=float(defaults.get(CONF_HEIGHT_CM, 175.0)),
                        ): selector.NumberSelector(
                            selector.NumberSelectorConfig(
                                min=80.0,
                                max=240.0,
                                step=0.5,
                                unit_of_measurement="cm",
                                mode=selector.NumberSelectorMode.BOX,
                            )
                        ),
                        vol.Required(
                            CONF_INITIAL_WEIGHT_KG,
                            default=float(defaults.get(CONF_INITIAL_WEIGHT_KG, 75.0)),
                        ): selector.NumberSelector(
                            selector.NumberSelectorConfig(
                                min=25.0,
                                max=350.0,
                                step=0.1,
                                unit_of_measurement="kg",
                                mode=selector.NumberSelectorMode.BOX,
                            )
                        ),
                        vol.Optional(
                            CONF_BODY_FAT_PCT,
                            description={
                                "suggested_value": defaults.get(CONF_BODY_FAT_PCT)
                            },
                        ): selector.NumberSelector(
                            selector.NumberSelectorConfig(
                                min=3.0,
                                max=65.0,
                                step=0.1,
                                unit_of_measurement="%",
                                mode=selector.NumberSelectorMode.BOX,
                            )
                        ),
                    }
                ),
                SectionConfig(collapsed=False),
            ),
            vol.Required(SECTION_GOALS): section(
                vol.Schema(
                    {
                        vol.Required(
                            CONF_TARGET_MODE,
                            default=defaults.get(
                                CONF_TARGET_MODE, TargetMode.PHYSIOLOGY.value
                            ),
                        ): selector.SelectSelector(
                            selector.SelectSelectorConfig(
                                options=[
                                    TargetMode.PHYSIOLOGY.value,
                                    TargetMode.MANUAL.value,
                                ],
                                translation_key="target_mode",
                                mode=selector.SelectSelectorMode.DROPDOWN,
                            )
                        ),
                        vol.Required(
                            CONF_GOAL_TYPE,
                            default=defaults.get(
                                CONF_GOAL_TYPE, GoalType.MAINTAIN.value
                            ),
                        ): selector.SelectSelector(
                            selector.SelectSelectorConfig(
                                options=[g.value for g in GoalType],
                                translation_key="goal_type",
                                mode=selector.SelectSelectorMode.DROPDOWN,
                            )
                        ),
                        vol.Required(
                            CONF_WEEKLY_RATE_KG,
                            default=float(defaults.get(CONF_WEEKLY_RATE_KG, 0.0)),
                        ): selector.NumberSelector(
                            selector.NumberSelectorConfig(
                                min=-1.5,
                                max=1.5,
                                step=0.05,
                                unit_of_measurement="kg/wk",
                                mode=selector.NumberSelectorMode.BOX,
                            )
                        ),
                        vol.Optional(
                            CONF_TARGET_WEIGHT_KG,
                            description={
                                "suggested_value": defaults.get(CONF_TARGET_WEIGHT_KG)
                            },
                        ): selector.NumberSelector(
                            selector.NumberSelectorConfig(
                                min=25.0,
                                max=350.0,
                                step=0.1,
                                unit_of_measurement="kg",
                                mode=selector.NumberSelectorMode.BOX,
                            )
                        ),
                        vol.Optional(
                            CONF_TARGET_BODY_FAT_PCT,
                            description={
                                "suggested_value": defaults.get(
                                    CONF_TARGET_BODY_FAT_PCT
                                )
                            },
                        ): selector.NumberSelector(
                            selector.NumberSelectorConfig(
                                min=3.0,
                                max=65.0,
                                step=0.1,
                                unit_of_measurement="%",
                                mode=selector.NumberSelectorMode.BOX,
                            )
                        ),
                    }
                ),
                SectionConfig(collapsed=False),
            ),
            vol.Required(SECTION_TDEE_SETTINGS): section(
                vol.Schema(
                    {
                        vol.Required(
                            CONF_TDEE_ENGINE,
                            default=defaults.get(
                                CONF_TDEE_ENGINE, TDEEEngineType.STATIC.value
                            ),
                        ): selector.SelectSelector(
                            selector.SelectSelectorConfig(
                                options=[
                                    TDEEEngineType.STATIC.value,
                                    TDEEEngineType.WEARABLE_DYNAMIC.value,
                                    TDEEEngineType.ADAPTIVE.value,
                                ],
                                translation_key="tdee_engine",
                                mode=selector.SelectSelectorMode.DROPDOWN,
                            )
                        ),
                        vol.Required(
                            CONF_ACTIVITY_LEVEL,
                            default=defaults.get(
                                CONF_ACTIVITY_LEVEL, ActivityLevel.MODERATE.value
                            ),
                        ): selector.SelectSelector(
                            selector.SelectSelectorConfig(
                                options=[a.value for a in ActivityLevel],
                                translation_key="activity_level",
                                mode=selector.SelectSelectorMode.DROPDOWN,
                            )
                        ),
                        vol.Required(
                            CONF_WEARABLE_CORRECTION_FACTOR,
                            default=float(
                                defaults.get(
                                    CONF_WEARABLE_CORRECTION_FACTOR,
                                    DEFAULT_WEARABLE_CORRECTION_FACTOR,
                                )
                            ),
                        ): selector.NumberSelector(
                            selector.NumberSelectorConfig(
                                min=0.4,
                                max=1.4,
                                step=0.05,
                                mode=selector.NumberSelectorMode.BOX,
                            )
                        ),
                    }
                ),
                SectionConfig(collapsed=True),
            ),
        }
    )


def _manual_targets_schema(defaults: Mapping[str, Any]) -> vol.Schema:
    has_training_values = any(
        defaults.get(key) not in (None, "") for key in _TRAINING_TARGET_KEYS
    )
    return vol.Schema(
        {
            vol.Required(SECTION_REST_TARGETS): section(
                vol.Schema(
                    {
                        vol.Required(
                            CONF_MANUAL_KCAL,
                            default=float(defaults.get(CONF_MANUAL_KCAL, 2000.0)),
                        ): selector.NumberSelector(
                            selector.NumberSelectorConfig(
                                min=500.0,
                                max=8000.0,
                                step=10.0,
                                unit_of_measurement="kcal",
                                mode=selector.NumberSelectorMode.BOX,
                            )
                        ),
                        vol.Required(
                            CONF_MANUAL_PROTEIN_G,
                            default=float(defaults.get(CONF_MANUAL_PROTEIN_G, 150.0)),
                        ): selector.NumberSelector(
                            selector.NumberSelectorConfig(
                                min=0.0,
                                max=500.0,
                                step=1.0,
                                unit_of_measurement="g",
                                mode=selector.NumberSelectorMode.BOX,
                            )
                        ),
                        vol.Required(
                            CONF_MANUAL_CARBS_G,
                            default=float(defaults.get(CONF_MANUAL_CARBS_G, 200.0)),
                        ): selector.NumberSelector(
                            selector.NumberSelectorConfig(
                                min=0.0,
                                max=1000.0,
                                step=1.0,
                                unit_of_measurement="g",
                                mode=selector.NumberSelectorMode.BOX,
                            )
                        ),
                        vol.Required(
                            CONF_MANUAL_FAT_G,
                            default=float(defaults.get(CONF_MANUAL_FAT_G, 65.0)),
                        ): selector.NumberSelector(
                            selector.NumberSelectorConfig(
                                min=0.0,
                                max=400.0,
                                step=1.0,
                                unit_of_measurement="g",
                                mode=selector.NumberSelectorMode.BOX,
                            )
                        ),
                        vol.Optional(
                            CONF_MANUAL_FIBER_G,
                            description={
                                "suggested_value": defaults.get(CONF_MANUAL_FIBER_G)
                            },
                        ): selector.NumberSelector(
                            selector.NumberSelectorConfig(
                                min=0.0,
                                max=150.0,
                                step=1.0,
                                unit_of_measurement="g",
                                mode=selector.NumberSelectorMode.BOX,
                            )
                        ),
                    }
                ),
                SectionConfig(collapsed=False),
            ),
            vol.Optional(SECTION_TRAINING_TARGETS): section(
                vol.Schema(
                    {
                        vol.Optional(
                            CONF_MANUAL_TRAINING_KCAL,
                            description={
                                "suggested_value": defaults.get(
                                    CONF_MANUAL_TRAINING_KCAL
                                )
                            },
                        ): selector.NumberSelector(
                            selector.NumberSelectorConfig(
                                min=500.0,
                                max=8000.0,
                                step=10.0,
                                unit_of_measurement="kcal",
                                mode=selector.NumberSelectorMode.BOX,
                            )
                        ),
                        vol.Optional(
                            CONF_MANUAL_TRAINING_PROTEIN_G,
                            description={
                                "suggested_value": defaults.get(
                                    CONF_MANUAL_TRAINING_PROTEIN_G
                                )
                            },
                        ): selector.NumberSelector(
                            selector.NumberSelectorConfig(
                                min=0.0,
                                max=500.0,
                                step=1.0,
                                unit_of_measurement="g",
                                mode=selector.NumberSelectorMode.BOX,
                            )
                        ),
                        vol.Optional(
                            CONF_MANUAL_TRAINING_CARBS_G,
                            description={
                                "suggested_value": defaults.get(
                                    CONF_MANUAL_TRAINING_CARBS_G
                                )
                            },
                        ): selector.NumberSelector(
                            selector.NumberSelectorConfig(
                                min=0.0,
                                max=1000.0,
                                step=1.0,
                                unit_of_measurement="g",
                                mode=selector.NumberSelectorMode.BOX,
                            )
                        ),
                        vol.Optional(
                            CONF_MANUAL_TRAINING_FAT_G,
                            description={
                                "suggested_value": defaults.get(
                                    CONF_MANUAL_TRAINING_FAT_G
                                )
                            },
                        ): selector.NumberSelector(
                            selector.NumberSelectorConfig(
                                min=0.0,
                                max=400.0,
                                step=1.0,
                                unit_of_measurement="g",
                                mode=selector.NumberSelectorMode.BOX,
                            )
                        ),
                        vol.Optional(
                            CONF_MANUAL_TRAINING_FIBER_G,
                            description={
                                "suggested_value": defaults.get(
                                    CONF_MANUAL_TRAINING_FIBER_G
                                )
                            },
                        ): selector.NumberSelector(
                            selector.NumberSelectorConfig(
                                min=0.0,
                                max=150.0,
                                step=1.0,
                                unit_of_measurement="g",
                                mode=selector.NumberSelectorMode.BOX,
                            )
                        ),
                    }
                ),
                SectionConfig(collapsed=not has_training_values),
            ),
        }
    )


def _entities_schema(defaults: dict[str, Any]) -> vol.Schema:
    return vol.Schema(
        {
            vol.Optional(
                CONF_WEIGHT_ENTITY,
                description={"suggested_value": defaults.get(CONF_WEIGHT_ENTITY)},
            ): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="sensor")
            ),
            vol.Optional(
                CONF_BODY_FAT_ENTITY,
                description={"suggested_value": defaults.get(CONF_BODY_FAT_ENTITY)},
            ): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="sensor")
            ),
            vol.Optional(
                CONF_ACTIVE_KCAL_ENTITY,
                description={"suggested_value": defaults.get(CONF_ACTIVE_KCAL_ENTITY)},
            ): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="sensor")
            ),
            vol.Optional(
                CONF_TOTAL_KCAL_ENTITY,
                description={"suggested_value": defaults.get(CONF_TOTAL_KCAL_ENTITY)},
            ): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="sensor")
            ),
            vol.Optional(
                CONF_STEPS_ENTITY,
                description={"suggested_value": defaults.get(CONF_STEPS_ENTITY)},
            ): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="sensor")
            ),
            vol.Optional(
                CONF_WORKOUT_CALENDAR_ENTITY,
                description={"suggested_value": defaults.get(CONF_WORKOUT_CALENDAR_ENTITY)},
            ): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="calendar")
            ),
            vol.Optional(
                CONF_ACTIVITIES_ENTITY,
                description={"suggested_value": defaults.get(CONF_ACTIVITIES_ENTITY)},
            ): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="sensor")
            ),
            vol.Optional(
                CONF_TODO_ENTITY,
                description={"suggested_value": defaults.get(CONF_TODO_ENTITY)},
            ): selector.EntitySelector(selector.EntitySelectorConfig(domain="todo")),
            vol.Optional(
                CONF_NOTIFY_SERVICE,
                default=defaults.get(CONF_NOTIFY_SERVICE) or "",
            ): selector.TextSelector(),
        }
    )


def _llm_override_base_schema(defaults: Mapping[str, Any]) -> vol.Schema:
    """Build Step 1 schema for per-person LLM override (toggle + provider only)."""
    return vol.Schema(
        {
            vol.Required(
                CONF_LLM_OVERRIDE_ENABLED,
                default=bool(defaults.get(CONF_LLM_OVERRIDE_ENABLED, False)),
            ): selector.BooleanSelector(),
            vol.Required(
                CONF_LLM_PROVIDER,
                default=defaults.get(CONF_LLM_PROVIDER) or LLM_PROVIDER_NONE,
            ): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=LLM_PROVIDERS,
                    translation_key="llm_provider",
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            ),
        }
    )


def _diet_schema(defaults: dict[str, Any], language: str) -> vol.Schema:
    default_slots = (
        DEFAULT_MEAL_SLOTS_IT if language == "it" else DEFAULT_MEAL_SLOTS_EN
    )
    return vol.Schema(
        {
            vol.Required(
                CONF_MEAL_SLOTS,
                default=defaults.get(CONF_MEAL_SLOTS) or default_slots,
            ): selector.TextSelector(),
            vol.Required(
                CONF_DIETARY_REGIME,
                default=defaults.get(CONF_DIETARY_REGIME) or "omnivore",
            ): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=[
                        "omnivore",
                        "mediterranean",
                        "vegetarian",
                        "vegan",
                        "pescatarian",
                        "keto",
                    ],
                    translation_key="dietary_regime",
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            ),
            vol.Optional(
                CONF_ALLERGIES, default=defaults.get(CONF_ALLERGIES) or ""
            ): selector.TextSelector(),
            vol.Optional(
                CONF_INTOLERANCES, default=defaults.get(CONF_INTOLERANCES) or ""
            ): selector.TextSelector(),
            vol.Optional(
                CONF_BLACKLIST, default=defaults.get(CONF_BLACKLIST) or ""
            ): selector.TextSelector(),
        }
    )


class CaloriesBuddyConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Config flow creating either the singleton Hub or a new Person Profile."""

    VERSION = 1

    def __init__(self) -> None:
        self._hub_draft: dict[str, Any] = {}
        self._person_data: dict[str, Any] = {}

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> config_entries.OptionsFlow:
        """Return the OptionsFlow handler."""
        return CaloriesBuddyOptionsFlow()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Route to Hub creation if none exists, otherwise add a Person Profile."""
        if _find_hub_entry(self.hass) is None:
            return await self.async_step_hub(user_input)
        return await self.async_step_person_identity(user_input)

    async def async_step_hub(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Step 1: Language, LLM Provider selection, USDA key, and household notes."""
        if user_input is not None:
            provider = str(user_input.get(CONF_LLM_PROVIDER) or LLM_PROVIDER_NONE)
            self._hub_draft = dict(user_input)
            if provider == LLM_PROVIDER_NONE:
                await self.async_set_unique_id("hub")
                self._abort_if_unique_id_configured()
                sanitized = _sanitize_llm_provider_fields(self._hub_draft, provider)
                return self.async_create_entry(
                    title="Calories Buddy — Household Hub",
                    data={ENTRY_KIND: ENTRY_KIND_HUB, **sanitized},
                )
            return await self.async_step_hub_llm()

        return self.async_show_form(
            step_id="hub",
            data_schema=_hub_base_schema(self._hub_draft or {}),
        )

    async def async_step_hub_llm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Step 2: Configure only the fields required by the chosen LLM provider."""
        provider = str(self._hub_draft.get(CONF_LLM_PROVIDER) or LLM_PROVIDER_NONE)
        errors: dict[str, str] = {}
        if user_input is not None:
            combined = _sanitize_llm_provider_fields(
                {**self._hub_draft, **user_input}, provider
            )
            errors = await _validate_llm_input(self.hass, combined)
            if not errors:
                await self.async_set_unique_id("hub")
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title="Calories Buddy — Household Hub",
                    data={ENTRY_KIND: ENTRY_KIND_HUB, **combined},
                )

        return self.async_show_form(
            step_id="hub_llm",
            data_schema=_llm_provider_details_schema(
                provider,
                user_input if user_input is not None else self._hub_draft,
                self.hass,
                previous_provider=provider if user_input is not None else None,
            ),
            errors=errors,
            description_placeholders={"provider": _provider_display_name(provider)},
        )

    async def async_step_person_identity(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Step 1: Map Person Profile to Home Assistant person.* entity and user_id."""
        errors: dict[str, str] = {}
        if user_input is not None:
            resolved, errors = _resolve_identity_input(self.hass, user_input)
            if not errors:
                self._person_data = {
                    ENTRY_KIND: ENTRY_KIND_PERSON,
                    CONF_PERSON_ID: f"person_{uuid.uuid4().hex[:10]}",
                    **resolved,
                }
                return await self.async_step_person_biometrics()

        return self.async_show_form(
            step_id="person_identity",
            data_schema=_identity_schema(
                user_input if user_input is not None else self._person_data
            ),
            errors=errors,
        )

    async def async_step_person_biometrics(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Step 2: Biometrics, Target Mode, Goal, and TDEE Engine."""
        schema = _biometrics_schema(self._person_data)
        if user_input is not None:
            flat = _flatten_section_input(user_input, schema)
            self._person_data.update(flat)
            if flat.get(CONF_TARGET_MODE) == TargetMode.MANUAL.value:
                return await self.async_step_person_manual_targets()
            return await self.async_step_person_entities()

        return self.async_show_form(
            step_id="person_biometrics",
            data_schema=schema,
        )

    async def async_step_person_manual_targets(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Step 3 (conditional): Manual / Nutritionist kcal and macro targets."""
        schema = _manual_targets_schema(self._person_data)
        if user_input is not None:
            flat = _flatten_section_input(user_input, schema)
            self._person_data.update(flat)
            return await self.async_step_person_entities()

        return self.async_show_form(
            step_id="person_manual_targets",
            data_schema=schema,
        )

    async def async_step_person_entities(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Step 4: Energy-Dashboard-style sensor, todo, and notify mappings."""
        if user_input is not None:
            self._person_data.update(user_input)
            return await self.async_step_person_llm()

        return self.async_show_form(
            step_id="person_entities",
            data_schema=_entities_schema(self._person_data),
        )

    async def async_step_person_llm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Step 5a: Toggle per-person LLM override and choose provider."""
        if user_input is not None:
            override_enabled = bool(user_input.get(CONF_LLM_OVERRIDE_ENABLED, False))
            provider = str(user_input.get(CONF_LLM_PROVIDER) or LLM_PROVIDER_NONE)
            if not override_enabled or provider == LLM_PROVIDER_NONE:
                self._person_data = _sanitize_llm_provider_fields(
                    {**self._person_data, **user_input},
                    LLM_PROVIDER_NONE,
                )
                return await self.async_step_person_diet()
            self._person_data.update(user_input)
            return await self.async_step_person_llm_details()

        return self.async_show_form(
            step_id="person_llm",
            data_schema=_llm_override_base_schema(self._person_data),
        )

    async def async_step_person_llm_details(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Step 5b: Configure only the fields required by the selected Person LLM provider."""
        provider = str(self._person_data.get(CONF_LLM_PROVIDER) or LLM_PROVIDER_NONE)
        errors: dict[str, str] = {}
        if user_input is not None:
            combined = _sanitize_llm_provider_fields(
                {**self._person_data, **user_input},
                provider,
            )
            errors = await _validate_llm_input(self.hass, combined)
            if not errors:
                self._person_data = combined
                return await self.async_step_person_diet()

        return self.async_show_form(
            step_id="person_llm_details",
            data_schema=_llm_provider_details_schema(
                provider,
                user_input if user_input is not None else self._person_data,
                self.hass,
                previous_provider=provider if user_input is not None else None,
            ),
            errors=errors,
            description_placeholders={"provider": _provider_display_name(provider)},
        )

    async def async_step_person_diet(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Step 6: Meal slots, dietary regime, allergies, and food blacklist."""
        eff_lang = _resolve_effective_language(self.hass, self._person_data)

        if user_input is not None:
            self._person_data.update(user_input)
            await self.async_set_unique_id(self._person_data[CONF_PERSON_ID])
            self._abort_if_unique_id_configured()
            name = self._person_data[CONF_DISPLAY_NAME]
            return self.async_create_entry(
                title=f"Calories Buddy — {name}", data=self._person_data
            )

        return self.async_show_form(
            step_id="person_diet",
            data_schema=_diet_schema(self._person_data, eff_lang),
        )


class CaloriesBuddyOptionsFlow(config_entries.OptionsFlow):
    """OptionsFlow supporting Hub settings and modular Person Profile editing."""

    def __init__(self) -> None:
        self._hub_draft: dict[str, Any] = {}
        self._hub_options_draft: dict[str, Any] | None = None
        self._person_llm_draft: dict[str, Any] = {}
        self._person_llm_options_draft: dict[str, Any] | None = None
        self._previous_provider: str | None = None
        self._pending_options: dict[str, Any] | None = None

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Dispatch to Hub editor or Person section menu."""
        if self.config_entry.data.get(ENTRY_KIND) == ENTRY_KIND_HUB:
            return await self.async_step_hub_options(user_input)
        return self.async_show_menu(
            step_id="init",
            menu_options=["identity", "biometrics", "entities", "llm", "diet"],
        )

    async def async_step_hub_options(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Step 1: Edit global language, LLM provider, USDA key, and baseline notes."""
        current = merged_entry_config(self.config_entry)
        schema = _hub_base_schema(current)
        if user_input is not None:
            provider = str(user_input.get(CONF_LLM_PROVIDER) or LLM_PROVIDER_NONE)
            self._previous_provider = str(
                current.get(CONF_LLM_PROVIDER) or LLM_PROVIDER_NONE
            )
            self._hub_draft = _merge_step_options(current, schema, user_input)
            step_options = _merge_step_options(
                self.config_entry.options, schema, user_input
            )
            if provider == LLM_PROVIDER_NONE:
                return self.async_create_entry(
                    title="",
                    data=_sanitize_llm_provider_fields(step_options, provider),
                )
            self._hub_options_draft = step_options
            return await self.async_step_hub_options_llm()

        return self.async_show_form(
            step_id="hub_options",
            data_schema=schema,
        )

    async def async_step_hub_options_llm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Step 2: Configure only the fields required by the selected LLM provider."""
        current = merged_entry_config(self.config_entry)
        draft = self._hub_draft or current
        provider = str(draft.get(CONF_LLM_PROVIDER) or LLM_PROVIDER_NONE)
        schema = _llm_provider_details_schema(
            provider,
            draft,
            self.hass,
            previous_provider=self._previous_provider,
        )
        errors: dict[str, str] = {}
        if user_input is not None:
            combined = _sanitize_llm_provider_fields(
                _merge_step_options(draft, schema, user_input),
                provider,
            )
            errors = await _validate_llm_input(self.hass, combined)
            if not errors:
                base_options = (
                    self._hub_options_draft
                    if self._hub_options_draft is not None
                    else self.config_entry.options
                )
                updated_options = _sanitize_llm_provider_fields(
                    _merge_step_options(base_options, schema, user_input),
                    provider,
                )
                updated_options[CONF_LLM_PROVIDER] = provider
                for key in (CONF_LLM_MODEL, CONF_LLM_BASE_URL):
                    if key in combined and combined[key] is not None:
                        updated_options[key] = combined[key]
                return self.async_create_entry(title="", data=updated_options)

        return self.async_show_form(
            step_id="hub_options_llm",
            data_schema=(
                _llm_provider_details_schema(
                    provider,
                    user_input,
                    self.hass,
                    previous_provider=provider,
                )
                if user_input is not None
                else schema
            ),
            errors=errors,
            description_placeholders={"provider": _provider_display_name(provider)},
        )

    async def async_step_identity(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Edit Person display name, linked HA person/user, and language override."""
        current = merged_entry_config(self.config_entry)
        schema = _identity_schema(current)
        errors: dict[str, str] = {}
        if user_input is not None:
            resolved, errors = _resolve_identity_input(self.hass, user_input)
            if not errors:
                updated = _merge_step_options(
                    self.config_entry.options, schema, resolved
                )
                new_title = f"Calories Buddy — {resolved[CONF_DISPLAY_NAME]}"
                if self.config_entry.title != new_title:
                    self.hass.config_entries.async_update_entry(
                        self.config_entry, title=new_title
                    )
                    log_event(
                        _LOGGER,
                        logging.INFO,
                        "person_entry_title_updated",
                        entry_id=self.config_entry.entry_id,
                    )
                return self.async_create_entry(title="", data=updated)

        return self.async_show_form(
            step_id="identity",
            data_schema=(
                _identity_schema(user_input) if user_input is not None else schema
            ),
            errors=errors,
        )

    async def async_step_biometrics(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Edit Person biometrics, goal, and TDEE settings."""
        current = merged_entry_config(self.config_entry)
        schema = _biometrics_schema(current)
        if user_input is not None:
            flat = _flatten_section_input(user_input, schema)
            updated = _merge_step_options(self.config_entry.options, schema, flat)
            if flat.get(CONF_TARGET_MODE) == TargetMode.MANUAL.value:
                self._pending_options = updated
                return await self.async_step_manual_targets()
            return self.async_create_entry(title="", data=updated)

        return self.async_show_form(step_id="biometrics", data_schema=schema)

    async def async_step_manual_targets(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Edit Manual / Nutritionist kcal and macro targets."""
        current = merged_entry_config(self.config_entry)
        schema = _manual_targets_schema(current)
        if user_input is not None:
            base = (
                self._pending_options
                if self._pending_options is not None
                else self.config_entry.options
            )
            return self.async_create_entry(
                title="", data=_merge_step_options(base, schema, user_input)
            )

        return self.async_show_form(step_id="manual_targets", data_schema=schema)

    async def async_step_entities(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Edit mapped HA sensors, shopping list, and notification service."""
        current = merged_entry_config(self.config_entry)
        schema = _entities_schema(current)
        if user_input is not None:
            return self.async_create_entry(
                title="",
                data=_merge_step_options(self.config_entry.options, schema, user_input),
            )

        return self.async_show_form(step_id="entities", data_schema=schema)

    async def async_step_llm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Step 1: Toggle per-person LLM override and choose provider."""
        current = merged_entry_config(self.config_entry)
        schema = _llm_override_base_schema(current)
        if user_input is not None:
            override_enabled = bool(user_input.get(CONF_LLM_OVERRIDE_ENABLED, False))
            provider = str(user_input.get(CONF_LLM_PROVIDER) or LLM_PROVIDER_NONE)
            self._previous_provider = (
                str(current.get(CONF_LLM_PROVIDER) or LLM_PROVIDER_NONE)
                if current.get(CONF_LLM_OVERRIDE_ENABLED)
                else LLM_PROVIDER_NONE
            )
            step_options = _merge_step_options(
                self.config_entry.options, schema, user_input
            )
            if not override_enabled or provider == LLM_PROVIDER_NONE:
                return self.async_create_entry(
                    title="",
                    data=_sanitize_llm_provider_fields(
                        step_options, LLM_PROVIDER_NONE
                    ),
                )
            self._person_llm_draft = _merge_step_options(current, schema, user_input)
            self._person_llm_options_draft = step_options
            return await self.async_step_llm_details()

        return self.async_show_form(step_id="llm", data_schema=schema)

    async def async_step_llm_details(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Step 2: Configure only the fields required by the selected Person LLM provider."""
        current = merged_entry_config(self.config_entry)
        draft = self._person_llm_draft or current
        provider = str(draft.get(CONF_LLM_PROVIDER) or LLM_PROVIDER_NONE)
        schema = _llm_provider_details_schema(
            provider,
            draft,
            self.hass,
            previous_provider=self._previous_provider,
        )
        errors: dict[str, str] = {}
        if user_input is not None:
            combined = _sanitize_llm_provider_fields(
                _merge_step_options(draft, schema, user_input),
                provider,
            )
            errors = await _validate_llm_input(self.hass, combined)
            if not errors:
                base_options = (
                    self._person_llm_options_draft
                    if self._person_llm_options_draft is not None
                    else self.config_entry.options
                )
                updated_options = _sanitize_llm_provider_fields(
                    _merge_step_options(base_options, schema, user_input),
                    provider,
                )
                updated_options[CONF_LLM_OVERRIDE_ENABLED] = True
                updated_options[CONF_LLM_PROVIDER] = provider
                for key in (CONF_LLM_MODEL, CONF_LLM_BASE_URL):
                    if key in combined and combined[key] is not None:
                        updated_options[key] = combined[key]
                return self.async_create_entry(title="", data=updated_options)

        return self.async_show_form(
            step_id="llm_details",
            data_schema=(
                _llm_provider_details_schema(
                    provider,
                    user_input,
                    self.hass,
                    previous_provider=provider,
                )
                if user_input is not None
                else schema
            ),
            errors=errors,
            description_placeholders={"provider": _provider_display_name(provider)},
        )

    async def async_step_diet(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Edit meal slots, dietary regime, allergies, and blacklist."""
        current = merged_entry_config(self.config_entry)
        lang = _resolve_effective_language(self.hass, current)
        schema = _diet_schema(current, lang)
        if user_input is not None:
            return self.async_create_entry(
                title="",
                data=_merge_step_options(self.config_entry.options, schema, user_input),
            )

        return self.async_show_form(step_id="diet", data_schema=schema)
