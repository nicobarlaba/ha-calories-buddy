"""WebSocket commands for dietary preferences and meal feedback."""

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
    feedback_rating_str,
    non_empty_text,
    optional_bounded_text,
    preference_scope_str,
    preference_stance_str,
)
from custom_components.ha_calories_buddy.actions.vault import (
    async_delete_meal_feedback,
    async_delete_preference,
    async_get_preferences,
    async_set_meal_feedback,
    async_upsert_preference,
)
from custom_components.ha_calories_buddy.const import DOMAIN
from custom_components.ha_calories_buddy.runtime import DomainRuntime, PersonRuntimeData
from custom_components.ha_calories_buddy.ws.common import run_ws_person_command


@websocket_command(
    {
        "type": f"{DOMAIN}/get_preferences",
        vol.Optional("person_id"): optional_bounded_text(100),
    }
)
@async_response
async def ws_get_preferences(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Fetch dietary preference context, raw rules, and meal feedback in deduplicated queries."""

    async def _execute(
        runtime: DomainRuntime, person_rt: PersonRuntimeData
    ) -> dict[str, Any]:
        return await async_get_preferences(runtime, person_rt)

    await run_ws_person_command(hass, connection, msg, _execute)


@websocket_command(
    {
        "type": f"{DOMAIN}/upsert_preference",
        vol.Optional("person_id"): optional_bounded_text(100),
        vol.Required("scope"): preference_scope_str,
        vol.Required("target_type"): non_empty_text(64),
        vol.Required("target_value"): non_empty_text(200),
        vol.Required("stance"): preference_stance_str,
        vol.Optional("notes", default=""): bounded_text(500),
    }
)
@async_response
async def ws_upsert_preference(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Create or update a global or per-person dietary preference rule."""

    async def _execute(
        runtime: DomainRuntime, person_rt: PersonRuntimeData
    ) -> dict[str, Any]:
        pref = await async_upsert_preference(
            runtime,
            person_rt,
            scope=str(msg["scope"]),
            target_type=str(msg["target_type"]),
            target_value=str(msg["target_value"]),
            stance=str(msg["stance"]),
            notes=str(msg.get("notes") or ""),
        )
        return {"preference": pref.model_dump(mode="json")}

    await run_ws_person_command(hass, connection, msg, _execute)


@websocket_command(
    {
        "type": f"{DOMAIN}/delete_preference",
        vol.Required("pref_id"): non_empty_text(120),
        vol.Optional("person_id"): optional_bounded_text(100),
    }
)
@async_response
async def ws_delete_preference(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Delete a dietary preference rule."""

    async def _execute(
        runtime: DomainRuntime, person_rt: PersonRuntimeData
    ) -> dict[str, Any]:
        deleted = await async_delete_preference(
            runtime,
            person_rt,
            pref_id=str(msg["pref_id"]),
        )
        return {"deleted": deleted}

    await run_ws_person_command(hass, connection, msg, _execute)


@websocket_command(
    {
        "type": f"{DOMAIN}/set_meal_feedback",
        vol.Required("title"): non_empty_text(200),
        vol.Required("rating"): feedback_rating_str,
        vol.Optional("notes", default=""): bounded_text(500),
        vol.Optional("person_id"): optional_bounded_text(100),
    }
)
@async_response
async def ws_set_meal_feedback(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Save a like, dislike, or never_suggest rating for a dish."""

    async def _execute(
        runtime: DomainRuntime, person_rt: PersonRuntimeData
    ) -> dict[str, Any]:
        fb = await async_set_meal_feedback(
            runtime,
            person_rt,
            title=str(msg["title"]),
            rating=str(msg["rating"]),
            notes=str(msg.get("notes") or ""),
        )
        return {"feedback": fb.model_dump(mode="json")}

    await run_ws_person_command(hass, connection, msg, _execute)


@websocket_command(
    {
        "type": f"{DOMAIN}/delete_meal_feedback",
        vol.Optional("person_id"): optional_bounded_text(100),
        vol.Required("feedback_id"): non_empty_text(120),
    }
)
@async_response
async def ws_delete_meal_feedback(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Delete a per-person meal feedback record."""

    async def _execute(
        runtime: DomainRuntime, person_rt: PersonRuntimeData
    ) -> dict[str, Any]:
        deleted = await async_delete_meal_feedback(
            runtime,
            person_rt,
            feedback_id=str(msg["feedback_id"]),
        )
        return {"deleted": deleted}

    await run_ws_person_command(hass, connection, msg, _execute)


def async_register_commands(hass: HomeAssistant) -> None:
    """Register dietary preference and meal feedback WebSocket commands."""
    for cmd in (
        ws_get_preferences,
        ws_upsert_preference,
        ws_delete_preference,
        ws_set_meal_feedback,
        ws_delete_meal_feedback,
    ):
        websocket_api.async_register_command(hass, cmd)
