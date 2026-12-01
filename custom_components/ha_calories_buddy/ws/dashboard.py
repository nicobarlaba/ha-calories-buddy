"""WebSocket commands for household persons, dashboard state, and nutrition trends."""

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

from custom_components.ha_calories_buddy.actions.context import list_safe_persons
from custom_components.ha_calories_buddy.actions.planning import (
    async_build_dashboard_payload,
    async_get_trends,
)
from custom_components.ha_calories_buddy.actions.validators import (
    optional_bounded_text,
    optional_iso_date_str,
    trends_days_int,
)
from custom_components.ha_calories_buddy.const import DOMAIN
from custom_components.ha_calories_buddy.runtime import DomainRuntime, PersonRuntimeData
from custom_components.ha_calories_buddy.ws.common import run_ws_person_command


@websocket_command({"type": f"{DOMAIN}/list_persons"})
@async_response
async def ws_list_persons(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Return safe serialized profiles for all active household persons."""
    connection.send_result(msg["id"], {"persons": list_safe_persons(hass)})


@websocket_command(
    {
        "type": f"{DOMAIN}/dashboard",
        vol.Optional("person_id"): optional_bounded_text(100),
        vol.Optional("date"): optional_iso_date_str,
    }
)
@async_response
async def ws_dashboard(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Return full dashboard payload for today or any historical/future ISO date."""

    async def _execute(
        runtime: DomainRuntime, person_rt: PersonRuntimeData
    ) -> dict[str, Any]:
        return await async_build_dashboard_payload(
            runtime,
            person_rt,
            req_date=msg.get("date"),
        )

    await run_ws_person_command(hass, connection, msg, _execute)


@websocket_command(
    {
        "type": f"{DOMAIN}/get_trends",
        vol.Optional("person_id"): optional_bounded_text(100),
        vol.Optional("days", default=14): trends_days_int,
    }
)
@async_response
async def ws_get_trends(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Return multi-day nutrition, sugars, weight EMA, and g/kg trend analytics."""

    async def _execute(
        runtime: DomainRuntime, person_rt: PersonRuntimeData
    ) -> dict[str, Any]:
        summary = await async_get_trends(
            runtime,
            person_rt,
            days=int(msg.get("days", 14)),
        )
        return {"trends": summary.model_dump(mode="json")}

    await run_ws_person_command(hass, connection, msg, _execute)


def async_register_commands(hass: HomeAssistant) -> None:
    """Register dashboard, person list, and trends WebSocket commands."""
    for cmd in (ws_list_persons, ws_dashboard, ws_get_trends):
        websocket_api.async_register_command(hass, cmd)
