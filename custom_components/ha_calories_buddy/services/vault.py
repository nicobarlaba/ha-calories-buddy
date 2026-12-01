"""Food Vault, barcode lookup, homemade recipe, and preference service registrations."""

from __future__ import annotations

from typing import Any

import probatio as vol
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.helpers import config_validation as cv

from custom_components.ha_calories_buddy.actions import vault as act_vault
from custom_components.ha_calories_buddy.actions.validators import (
    bounded_text,
    enum_value,
    food_scope_str,
    non_empty_text,
    non_negative_float,
    optional_bounded_text,
    optional_custom_portions_map,
    optional_non_negative_float,
    optional_positive_float,
    positive_float,
    preference_scope_str,
    preference_stance_str,
    prep_state_str,
    yield_factor_float,
)
from custom_components.ha_calories_buddy.const import ATTR_BARCODE, ATTR_PERSON
from custom_components.ha_calories_buddy.core.models import PreparationState
from custom_components.ha_calories_buddy.runtime import DomainRuntime, PersonRuntimeData
from custom_components.ha_calories_buddy.services.common import register_person_service

_PREFERENCE_TARGET_TYPES = ("ingredient", "category", "brand", "dish")
_preference_target_type_str = enum_value(_PREFERENCE_TARGET_TYPES)


def _recipe_ingredients_list(value: Any) -> list[dict[str, Any]]:
    """Validate a non-empty list of recipe ingredient dictionaries."""
    if not isinstance(value, list) or not value:
        raise vol.Invalid("ingredients must be a non-empty list of objects")
    if len(value) > 100:
        raise vol.Invalid("ingredients supports at most 100 items")
    cleaned: list[dict[str, Any]] = []
    for item in value:
        if not isinstance(item, dict):
            raise vol.Invalid("Each ingredient entry must be a mapping")
        cleaned.append(dict(item))
    return cleaned


def _optional_yield_factor(value: Any) -> float | None:
    """Validate an optional cooking yield factor (None or empty -> None)."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    return yield_factor_float(value)


def register_vault_services(hass: HomeAssistant) -> None:
    """Register Food Vault, recipe CRUD, barcode lookup, and preference services."""

    async def handle_lookup_barcode(
        _hass: HomeAssistant,
        call: ServiceCall,
        runtime: DomainRuntime,
        person_rt: PersonRuntimeData,
    ) -> dict[str, Any]:
        food = await act_vault.async_lookup_barcode(
            runtime,
            person_rt,
            barcode=str(call.data[ATTR_BARCODE]),
        )
        return {"food": food.model_dump(mode="json") if food is not None else None}

    async def handle_save_food(
        _hass: HomeAssistant,
        call: ServiceCall,
        runtime: DomainRuntime,
        person_rt: PersonRuntimeData,
    ) -> dict[str, Any]:
        food = await act_vault.async_save_food(
            runtime,
            person_rt,
            name=str(call.data["name"]),
            kcal_per_100g=float(call.data["kcal_per_100g"]),
            protein_g_per_100g=float(call.data["protein_g_per_100g"]),
            carbs_g_per_100g=float(call.data["carbs_g_per_100g"]),
            fat_g_per_100g=float(call.data["fat_g_per_100g"]),
            fiber_g_per_100g=call.data.get("fiber_g_per_100g"),
            sugars_g_per_100g=call.data.get("sugars_g_per_100g"),
            food_id=call.data.get("food_id"),
            brand=call.data.get("brand"),
            barcode_ean=call.data.get("barcode_ean"),
            category=str(call.data.get("category") or "other"),
            preparation_state=str(
                call.data.get(
                    "preparation_state", PreparationState.READY_TO_EAT.value
                )
            ),
            yield_factor=call.data.get("yield_factor"),
            verified=bool(call.data.get("verified", True)),
            scope=str(call.data.get("scope", "global")),
            preferred_alias=call.data.get("preferred_alias"),
            custom_portions=call.data.get("custom_portions"),
            merge_custom_portions=bool(call.data.get("merge_custom_portions", False)),
        )
        return {"food": food.model_dump(mode="json") if food is not None else None}

    async def handle_set_preference(
        _hass: HomeAssistant,
        call: ServiceCall,
        runtime: DomainRuntime,
        person_rt: PersonRuntimeData,
    ) -> dict[str, Any]:
        pref = await act_vault.async_upsert_preference(
            runtime,
            person_rt,
            scope=str(call.data["scope"]),
            target_type=str(call.data["target_type"]),
            target_value=str(call.data["target_value"]),
            stance=str(call.data["stance"]),
            notes=str(call.data.get("notes") or ""),
        )
        return {"preference": pref.model_dump(mode="json")}

    async def handle_save_recipe(
        _hass: HomeAssistant,
        call: ServiceCall,
        runtime: DomainRuntime,
        person_rt: PersonRuntimeData,
    ) -> dict[str, Any]:
        recipe = await act_vault.async_save_recipe(
            runtime,
            person_rt,
            recipe_id=call.data.get("recipe_id"),
            name=str(call.data["name"]),
            ingredients=list(call.data["ingredients"]),
            servings=float(call.data.get("servings", 1.0)),
            serving_unit=str(call.data.get("serving_unit") or "serving"),
            final_weight_g=call.data.get("final_weight_g"),
            category=str(call.data.get("category") or "other"),
            allow_in_planner=bool(call.data.get("allow_in_planner", False)),
            notes=str(call.data.get("notes") or ""),
            reason="service_save_recipe",
        )
        return {"recipe": recipe.model_dump(mode="json")}

    async def handle_delete_recipe(
        _hass: HomeAssistant,
        call: ServiceCall,
        runtime: DomainRuntime,
        person_rt: PersonRuntimeData,
    ) -> dict[str, Any]:
        deleted = await act_vault.async_delete_recipe(
            runtime,
            person_rt,
            recipe_id=str(call.data["recipe_id"]),
            reason="service_delete_recipe",
        )
        return {"deleted": deleted}

    register_person_service(
        hass,
        "lookup_barcode",
        vol.Schema(
            {
                vol.Required(ATTR_BARCODE): non_empty_text(64),
                vol.Optional(ATTR_PERSON): optional_bounded_text(120),
            }
        ),
        handle_lookup_barcode,
    )
    register_person_service(
        hass,
        "save_food",
        vol.Schema(
            {
                vol.Required("name"): non_empty_text(200),
                vol.Required("kcal_per_100g"): non_negative_float(2000.0),
                vol.Required("protein_g_per_100g"): non_negative_float(100.0),
                vol.Required("carbs_g_per_100g"): non_negative_float(100.0),
                vol.Required("fat_g_per_100g"): non_negative_float(100.0),
                vol.Optional("fiber_g_per_100g"): optional_non_negative_float(100.0),
                vol.Optional("sugars_g_per_100g"): optional_non_negative_float(100.0),
                vol.Optional("food_id"): optional_bounded_text(120),
                vol.Optional("brand"): optional_bounded_text(120),
                vol.Optional("barcode_ean"): optional_bounded_text(64),
                vol.Optional("category", default="other"): non_empty_text(60),
                vol.Optional(
                    "preparation_state",
                    default=PreparationState.READY_TO_EAT.value,
                ): prep_state_str,
                vol.Optional("yield_factor"): _optional_yield_factor,
                vol.Optional("verified", default=True): cv.boolean,
                vol.Optional("scope", default="global"): food_scope_str,
                vol.Optional("preferred_alias"): optional_bounded_text(160),
                vol.Optional("custom_portions"): optional_custom_portions_map,
                vol.Optional("merge_custom_portions", default=False): cv.boolean,
                vol.Optional(ATTR_PERSON): optional_bounded_text(120),
            }
        ),
        handle_save_food,
    )
    register_person_service(
        hass,
        "set_preference",
        vol.Schema(
            {
                vol.Required("scope"): preference_scope_str,
                vol.Required("target_type"): _preference_target_type_str,
                vol.Required("target_value"): non_empty_text(200),
                vol.Required("stance"): preference_stance_str,
                vol.Optional("notes"): optional_bounded_text(500),
                vol.Optional(ATTR_PERSON): optional_bounded_text(120),
            }
        ),
        handle_set_preference,
    )
    register_person_service(
        hass,
        "save_recipe",
        vol.Schema(
            {
                vol.Required("name"): non_empty_text(200),
                vol.Required("ingredients"): _recipe_ingredients_list,
                vol.Optional("servings", default=1.0): positive_float(1000.0),
                vol.Optional("serving_unit", default="serving"): non_empty_text(40),
                vol.Optional("final_weight_g"): optional_positive_float(50000.0),
                vol.Optional("category", default="other"): non_empty_text(60),
                vol.Optional("allow_in_planner", default=False): cv.boolean,
                vol.Optional("notes", default=""): bounded_text(1000),
                vol.Optional("recipe_id"): optional_bounded_text(120),
                vol.Optional(ATTR_PERSON): optional_bounded_text(120),
            }
        ),
        handle_save_recipe,
    )
    register_person_service(
        hass,
        "delete_recipe",
        vol.Schema(
            {
                vol.Required("recipe_id"): non_empty_text(120),
                vol.Optional(ATTR_PERSON): optional_bounded_text(120),
            }
        ),
        handle_delete_recipe,
    )
