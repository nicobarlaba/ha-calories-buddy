"""WebSocket commands for the Food Vault, per-person overrides, and homemade recipes."""

from __future__ import annotations

from typing import Any

import probatio as vol
from homeassistant.components import websocket_api
from homeassistant.components.websocket_api.connection import ActiveConnection
from homeassistant.components.websocket_api.decorators import (
    async_response,
    websocket_command,
)
from homeassistant.core import HomeAssistant

from custom_components.ha_calories_buddy.actions.validators import (
    bounded_text,
    food_scope_str,
    food_search_sort_str,
    limit_int,
    non_empty_text,
    non_negative_float,
    offset_int,
    optional_bounded_text,
    optional_custom_portions_map,
    optional_non_negative_float,
    optional_positive_float,
    positive_float,
    prep_state_str,
    yield_factor_float,
)
from custom_components.ha_calories_buddy.actions.vault import (
    async_delete_recipe,
    async_get_recipe,
    async_list_recipes,
    async_lookup_barcode,
    async_override_food,
    async_parse_recipe_text,
    async_save_food,
    async_save_recipe,
    async_search_foods,
)
from custom_components.ha_calories_buddy.const import DOMAIN
from custom_components.ha_calories_buddy.runtime import DomainRuntime, PersonRuntimeData
from custom_components.ha_calories_buddy.ws.common import run_ws_person_command


def _optional_yield_factor(value: Any) -> float | None:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    return yield_factor_float(value)


def _recipe_ingredients_list(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list) or not value:
        raise vol.Invalid("ingredients must be a non-empty list of objects")
    if len(value) > 100:
        raise vol.Invalid("ingredients supports at most 100 items")
    out: list[dict[str, Any]] = []
    for item in value:
        if not isinstance(item, dict):
            raise vol.Invalid("each recipe ingredient must be an object")
        out.append(item)
    return out


@websocket_command(
    {
        "type": f"{DOMAIN}/search_foods",
        vol.Optional("person_id"): optional_bounded_text(100),
        vol.Optional("query", default=""): bounded_text(200),
        vol.Optional("brand"): optional_bounded_text(100),
        vol.Optional("category"): optional_bounded_text(64),
        vol.Optional("sort", default="relevance"): food_search_sort_str,
        vol.Optional("limit", default=20): limit_int,
        vol.Optional("offset", default=0): offset_int,
        vol.Optional("include_external", default=True): bool,
    }
)
@async_response
async def ws_search_foods(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Search foods across the Global Vault, person overrides, and external providers."""

    async def _execute(
        runtime: DomainRuntime, person_rt: PersonRuntimeData
    ) -> dict[str, Any]:
        return await async_search_foods(
            runtime,
            person_rt,
            query=str(msg.get("query") or ""),
            brand=msg.get("brand"),
            category=msg.get("category"),
            sort=str(msg.get("sort") or "relevance"),
            limit=int(msg.get("limit", 20)),
            offset=int(msg.get("offset", 0)),
            include_external=bool(msg.get("include_external", True)),
        )

    await run_ws_person_command(hass, connection, msg, _execute)


@websocket_command(
    {
        "type": f"{DOMAIN}/lookup_barcode",
        vol.Required("barcode"): non_empty_text(64),
        vol.Optional("person_id"): optional_bounded_text(100),
    }
)
@async_response
async def ws_lookup_barcode(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Resolve an EAN/UPC barcode from local Vault or external nutrition providers."""

    async def _execute(
        runtime: DomainRuntime, person_rt: PersonRuntimeData
    ) -> dict[str, Any]:
        food = await async_lookup_barcode(
            runtime,
            person_rt,
            barcode=str(msg["barcode"]),
        )
        return {"food": food.model_dump(mode="json") if food is not None else None}

    await run_ws_person_command(hass, connection, msg, _execute)


@websocket_command(
    {
        "type": f"{DOMAIN}/save_food",
        vol.Optional("person_id"): optional_bounded_text(100),
        vol.Optional("food_id"): optional_bounded_text(120),
        vol.Required("name"): non_empty_text(200),
        vol.Optional("brand"): optional_bounded_text(120),
        vol.Optional("barcode_ean"): optional_bounded_text(64),
        vol.Optional("category", default="other"): bounded_text(64),
        vol.Optional("preparation_state", default="ready_to_eat"): prep_state_str,
        vol.Required("kcal_per_100g"): non_negative_float(1200.0),
        vol.Required("protein_g_per_100g"): non_negative_float(100.0),
        vol.Required("carbs_g_per_100g"): non_negative_float(100.0),
        vol.Required("fat_g_per_100g"): non_negative_float(100.0),
        vol.Optional("fiber_g_per_100g"): optional_non_negative_float(100.0),
        vol.Optional("sugars_g_per_100g"): optional_non_negative_float(100.0),
        vol.Optional("yield_factor"): _optional_yield_factor,
        vol.Optional("verified", default=True): bool,
        vol.Optional("scope", default="global"): food_scope_str,
        vol.Optional("preferred_alias"): optional_bounded_text(200),
        vol.Optional("custom_portions"): optional_custom_portions_map,
        vol.Optional("merge_custom_portions", default=False): bool,
    }
)
@async_response
async def ws_save_food(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Save a Global Food Vault item or full per-person food override."""

    async def _execute(
        runtime: DomainRuntime, person_rt: PersonRuntimeData
    ) -> dict[str, Any]:
        eff = await async_save_food(
            runtime,
            person_rt,
            name=str(msg["name"]),
            kcal_per_100g=float(msg["kcal_per_100g"]),
            protein_g_per_100g=float(msg["protein_g_per_100g"]),
            carbs_g_per_100g=float(msg["carbs_g_per_100g"]),
            fat_g_per_100g=float(msg["fat_g_per_100g"]),
            fiber_g_per_100g=msg.get("fiber_g_per_100g"),
            sugars_g_per_100g=msg.get("sugars_g_per_100g"),
            food_id=msg.get("food_id"),
            brand=msg.get("brand"),
            barcode_ean=msg.get("barcode_ean"),
            category=str(msg.get("category") or "other"),
            preparation_state=str(msg.get("preparation_state") or "ready_to_eat"),
            yield_factor=msg.get("yield_factor"),
            verified=bool(msg.get("verified", True)),
            scope=str(msg.get("scope") or "global"),
            preferred_alias=msg.get("preferred_alias"),
            custom_portions=msg.get("custom_portions"),
            merge_custom_portions=bool(msg.get("merge_custom_portions", False)),
        )
        return {"food": eff.model_dump(mode="json") if eff is not None else None}

    await run_ws_person_command(hass, connection, msg, _execute)


@websocket_command(
    {
        "type": f"{DOMAIN}/override_food",
        vol.Optional("person_id"): optional_bounded_text(100),
        vol.Required("food_id"): non_empty_text(120),
        vol.Optional("preferred_alias"): optional_bounded_text(200),
        vol.Optional("kcal_per_100g"): optional_non_negative_float(1200.0),
        vol.Optional("protein_g_per_100g"): optional_non_negative_float(100.0),
        vol.Optional("carbs_g_per_100g"): optional_non_negative_float(100.0),
        vol.Optional("fat_g_per_100g"): optional_non_negative_float(100.0),
        vol.Optional("fiber_g_per_100g"): optional_non_negative_float(100.0),
        vol.Optional("sugars_g_per_100g"): optional_non_negative_float(100.0),
        vol.Optional("yield_factor"): _optional_yield_factor,
        vol.Optional("custom_portions"): optional_custom_portions_map,
        vol.Optional("merge_custom_portions", default=True): bool,
    }
)
@async_response
async def ws_override_food(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Partially update a per-person food override (supports 1-tap Remember Portion)."""

    async def _execute(
        runtime: DomainRuntime, person_rt: PersonRuntimeData
    ) -> dict[str, Any]:
        eff = await async_override_food(
            runtime,
            person_rt,
            food_id=str(msg["food_id"]),
            preferred_alias=msg.get("preferred_alias"),
            kcal_per_100g=msg.get("kcal_per_100g"),
            protein_g_per_100g=msg.get("protein_g_per_100g"),
            carbs_g_per_100g=msg.get("carbs_g_per_100g"),
            fat_g_per_100g=msg.get("fat_g_per_100g"),
            fiber_g_per_100g=msg.get("fiber_g_per_100g"),
            sugars_g_per_100g=msg.get("sugars_g_per_100g"),
            yield_factor=msg.get("yield_factor"),
            custom_portions=msg.get("custom_portions"),
            merge_custom_portions=bool(msg.get("merge_custom_portions", True)),
        )
        return {"food": eff.model_dump(mode="json")}

    await run_ws_person_command(hass, connection, msg, _execute)


@websocket_command(
    {
        "type": f"{DOMAIN}/list_recipes",
        vol.Optional("person_id"): optional_bounded_text(100),
        vol.Optional("query", default=""): bounded_text(200),
        vol.Optional("limit", default=50): limit_int,
        vol.Optional("offset", default=0): offset_int,
        vol.Optional("summary_only", default=False): bool,
    }
)
@async_response
async def ws_list_recipes(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """List homemade recipes in compact summary mode or hydrated mode with food_meta."""

    async def _execute(
        runtime: DomainRuntime, person_rt: PersonRuntimeData
    ) -> dict[str, Any]:
        return await async_list_recipes(
            runtime,
            person_rt,
            query=str(msg.get("query") or ""),
            limit=int(msg.get("limit", 50)),
            offset=int(msg.get("offset", 0)),
            summary_only=bool(msg.get("summary_only", False)),
        )

    await run_ws_person_command(hass, connection, msg, _execute)


@websocket_command(
    {
        "type": f"{DOMAIN}/get_recipe",
        vol.Optional("person_id"): optional_bounded_text(100),
        vol.Required("recipe_id"): non_empty_text(120),
    }
)
@async_response
async def ws_get_recipe(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Fetch a single homemade recipe with batch-hydrated ingredient food_meta."""

    async def _execute(
        runtime: DomainRuntime, person_rt: PersonRuntimeData
    ) -> dict[str, Any]:
        return await async_get_recipe(
            runtime,
            person_rt,
            recipe_id=str(msg["recipe_id"]),
        )

    await run_ws_person_command(hass, connection, msg, _execute)


@websocket_command(
    {
        "type": f"{DOMAIN}/save_recipe",
        vol.Optional("person_id"): optional_bounded_text(100),
        vol.Optional("recipe_id"): optional_bounded_text(120),
        vol.Required("name"): non_empty_text(200),
        vol.Required("ingredients"): _recipe_ingredients_list,
        vol.Optional("servings", default=1.0): positive_float(1000.0),
        vol.Optional("serving_unit", default="serving"): non_empty_text(40),
        vol.Optional("final_weight_g"): optional_positive_float(100000.0),
        vol.Optional("category", default="other"): bounded_text(64),
        vol.Optional("allow_in_planner", default=False): bool,
        vol.Optional("notes", default=""): bounded_text(2000),
    }
)
@async_response
async def ws_save_recipe(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Create or update a homemade composite recipe."""

    async def _execute(
        runtime: DomainRuntime, person_rt: PersonRuntimeData
    ) -> dict[str, Any]:
        recipe = await async_save_recipe(
            runtime,
            person_rt,
            name=str(msg["name"]),
            ingredients=msg["ingredients"],
            recipe_id=msg.get("recipe_id"),
            servings=float(msg.get("servings", 1.0)),
            serving_unit=str(msg.get("serving_unit") or "serving"),
            final_weight_g=msg.get("final_weight_g"),
            category=str(msg.get("category") or "other"),
            allow_in_planner=bool(msg.get("allow_in_planner", False)),
            notes=str(msg.get("notes") or ""),
            reason="ws_save_recipe",
        )
        return {"recipe": recipe.model_dump(mode="json")}

    await run_ws_person_command(hass, connection, msg, _execute)


@websocket_command(
    {
        "type": f"{DOMAIN}/delete_recipe",
        vol.Required("recipe_id"): non_empty_text(120),
        vol.Optional("person_id"): optional_bounded_text(100),
    }
)
@async_response
async def ws_delete_recipe(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Delete a homemade recipe (notifies listeners only when deletion occurs)."""

    async def _execute(
        runtime: DomainRuntime, person_rt: PersonRuntimeData
    ) -> dict[str, Any]:
        deleted = await async_delete_recipe(
            runtime,
            person_rt,
            recipe_id=str(msg["recipe_id"]),
            reason="ws_delete_recipe",
        )
        return {"deleted": deleted}

    await run_ws_person_command(hass, connection, msg, _execute)


@websocket_command(
    {
        "type": f"{DOMAIN}/parse_recipe_text",
        vol.Required("text"): non_empty_text(4000),
        vol.Optional("person_id"): optional_bounded_text(100),
    }
)
@async_response
async def ws_parse_recipe_text(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Parse free-text recipe notes into a structured draft via LLM."""

    async def _execute(
        runtime: DomainRuntime, person_rt: PersonRuntimeData
    ) -> dict[str, Any]:
        draft = await async_parse_recipe_text(
            runtime,
            person_rt,
            text=str(msg["text"]),
        )
        return {"draft": draft}

    await run_ws_person_command(hass, connection, msg, _execute)


def async_register_commands(hass: HomeAssistant) -> None:
    """Register Food Vault, override, and recipe WebSocket commands."""
    for cmd in (
        ws_search_foods,
        ws_lookup_barcode,
        ws_save_food,
        ws_override_food,
        ws_list_recipes,
        ws_get_recipe,
        ws_save_recipe,
        ws_delete_recipe,
        ws_parse_recipe_text,
    ):
        websocket_api.async_register_command(hass, cmd)
