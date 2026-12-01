"""WebSocket commands for shopping drafts, compact item deltas, and todo.* commit."""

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

from custom_components.ha_calories_buddy.actions.shopping import (
    async_add_shopping_item,
    async_commit_shopping_draft,
    async_delete_shopping_item,
    async_generate_shopping_draft,
    async_get_shopping_draft,
    async_update_shopping_item,
)
from custom_components.ha_calories_buddy.actions.validators import (
    non_empty_text,
    optional_bounded_text,
    optional_iso_date_str,
    positive_float,
)
from custom_components.ha_calories_buddy.const import DOMAIN
from custom_components.ha_calories_buddy.runtime import DomainRuntime, PersonRuntimeData
from custom_components.ha_calories_buddy.ws.common import run_ws_person_command


@websocket_command(
    {
        "type": f"{DOMAIN}/get_shopping_draft",
        vol.Optional("person_id"): optional_bounded_text(100),
        vol.Optional("include_committed", default=True): bool,
    }
)
@async_response
async def ws_get_shopping_draft(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Return the latest shopping draft and configured HA todo.* entity."""

    async def _execute(
        runtime: DomainRuntime, person_rt: PersonRuntimeData
    ) -> dict[str, Any]:
        return await async_get_shopping_draft(
            runtime,
            person_rt,
            include_committed=bool(msg.get("include_committed", True)),
        )

    await run_ws_person_command(hass, connection, msg, _execute)


@websocket_command(
    {
        "type": f"{DOMAIN}/generate_shopping_draft",
        vol.Optional("person_id"): optional_bounded_text(100),
        vol.Optional("start_date"): optional_iso_date_str,
        vol.Optional("end_date"): optional_iso_date_str,
        vol.Optional("include_household", default=False): bool,
    }
)
@async_response
async def ws_generate_shopping_draft(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Generate a consolidated shopping draft across a bounded date range."""

    async def _execute(
        runtime: DomainRuntime, person_rt: PersonRuntimeData
    ) -> dict[str, Any]:
        draft = await async_generate_shopping_draft(
            runtime,
            person_rt,
            start_date=msg.get("start_date"),
            end_date=msg.get("end_date"),
            include_household=bool(msg.get("include_household", False)),
            reason="ws_generate_shopping_draft",
        )
        return {
            "draft": draft.model_dump(mode="json"),
            "todo_entity": person_rt.profile.entity_mappings.todo_entity,
        }

    await run_ws_person_command(hass, connection, msg, _execute)


@websocket_command(
    {
        "type": f"{DOMAIN}/update_shopping_item",
        vol.Required("draft_id"): non_empty_text(120),
        vol.Required("draft_item_id"): non_empty_text(120),
        vol.Optional("label"): non_empty_text(200),
        vol.Optional("quantity"): positive_float(100000.0),
        vol.Optional("unit"): non_empty_text(40),
        vol.Optional("aisle"): non_empty_text(80),
        vol.Optional("brand"): optional_bounded_text(120),
        vol.Optional("checked"): bool,
        vol.Optional("compact", default=False): bool,
        vol.Optional("person_id"): optional_bounded_text(100),
    }
)
@async_response
async def ws_update_shopping_item(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Update a shopping item, returning either a compact delta or full draft."""

    async def _execute(
        runtime: DomainRuntime, person_rt: PersonRuntimeData
    ) -> dict[str, Any]:
        return await async_update_shopping_item(
            runtime,
            person_rt,
            draft_id=str(msg["draft_id"]),
            draft_item_id=str(msg["draft_item_id"]),
            label=msg.get("label"),
            quantity=float(msg["quantity"]) if msg.get("quantity") is not None else None,
            unit=msg.get("unit"),
            aisle=msg.get("aisle"),
            brand=msg.get("brand"),
            update_brand="brand" in msg,
            checked=bool(msg["checked"]) if "checked" in msg else None,
            compact=bool(msg.get("compact", False)),
        )

    await run_ws_person_command(hass, connection, msg, _execute)


@websocket_command(
    {
        "type": f"{DOMAIN}/add_shopping_item",
        vol.Optional("draft_id"): optional_bounded_text(120),
        vol.Required("label"): non_empty_text(200),
        vol.Optional("quantity", default=1.0): positive_float(100000.0),
        vol.Optional("unit", default="pcs"): non_empty_text(40),
        vol.Optional("aisle"): optional_bounded_text(80),
        vol.Optional("brand"): optional_bounded_text(120),
        vol.Optional("person_id"): optional_bounded_text(100),
    }
)
@async_response
async def ws_add_shopping_item(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Append a manual grocery item to the specified or latest shopping draft."""

    async def _execute(
        runtime: DomainRuntime, person_rt: PersonRuntimeData
    ) -> dict[str, Any]:
        updated = await async_add_shopping_item(
            runtime,
            person_rt,
            draft_id=msg.get("draft_id"),
            label=str(msg["label"]),
            quantity=float(msg.get("quantity", 1.0)),
            unit=str(msg.get("unit", "pcs")),
            aisle=msg.get("aisle"),
            brand=msg.get("brand"),
        )
        return {"draft": updated.model_dump(mode="json")}

    await run_ws_person_command(hass, connection, msg, _execute)


@websocket_command(
    {
        "type": f"{DOMAIN}/delete_shopping_item",
        vol.Required("draft_id"): non_empty_text(120),
        vol.Required("draft_item_id"): non_empty_text(120),
        vol.Optional("person_id"): optional_bounded_text(100),
    }
)
@async_response
async def ws_delete_shopping_item(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Remove an item from an existing shopping draft."""

    async def _execute(
        runtime: DomainRuntime, person_rt: PersonRuntimeData
    ) -> dict[str, Any]:
        updated = await async_delete_shopping_item(
            runtime,
            person_rt,
            draft_id=str(msg["draft_id"]),
            draft_item_id=str(msg["draft_item_id"]),
        )
        return {"draft": updated.model_dump(mode="json")}

    await run_ws_person_command(hass, connection, msg, _execute)


@websocket_command(
    {
        "type": f"{DOMAIN}/commit_shopping_draft",
        vol.Optional("draft_id"): optional_bounded_text(120),
        vol.Optional("todo_entity"): optional_bounded_text(120),
        vol.Optional("person_id"): optional_bounded_text(100),
    }
)
@async_response
async def ws_commit_shopping_draft(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Commit checked shopping draft items to the configured HA todo.* list."""

    async def _execute(
        runtime: DomainRuntime, person_rt: PersonRuntimeData
    ) -> dict[str, Any]:
        return await async_commit_shopping_draft(
            runtime,
            person_rt,
            draft_id=msg.get("draft_id"),
            todo_entity=msg.get("todo_entity"),
        )

    await run_ws_person_command(hass, connection, msg, _execute)


def async_register_commands(hass: HomeAssistant) -> None:
    """Register shopping draft and todo.* commit WebSocket commands."""
    for cmd in (
        ws_get_shopping_draft,
        ws_generate_shopping_draft,
        ws_update_shopping_item,
        ws_add_shopping_item,
        ws_delete_shopping_item,
        ws_commit_shopping_draft,
    ):
        websocket_api.async_register_command(hass, cmd)
