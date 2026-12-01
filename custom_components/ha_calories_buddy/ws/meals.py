"""WebSocket commands for meal logging, editing, confirmation, undo, and weight."""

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

from custom_components.ha_calories_buddy.actions.meals import (
    async_add_meal_item,
    async_confirm_meal,
    async_delete_meal,
    async_delete_meal_item,
    async_log_meal_item,
    async_log_meal_text,
    async_log_weight,
    async_restore_meal,
    async_update_meal_item,
    async_update_meal_slot,
)
from custom_components.ha_calories_buddy.actions.validators import (
    bounded_text,
    non_empty_text,
    optional_bounded_text,
    optional_iso_date_str,
    optional_prep_state_str,
    positive_float,
    prep_state_str,
    weight_kg_float,
)
from custom_components.ha_calories_buddy.const import DOMAIN
from custom_components.ha_calories_buddy.core.models import MealStatus
from custom_components.ha_calories_buddy.runtime import DomainRuntime, PersonRuntimeData
from custom_components.ha_calories_buddy.ws.common import run_ws_person_command


@websocket_command(
    {
        "type": f"{DOMAIN}/log_text",
        vol.Required("text"): non_empty_text(1000),
        vol.Optional("person_id"): optional_bounded_text(100),
        vol.Optional("date"): optional_iso_date_str,
        vol.Optional("meal_slot"): optional_bounded_text(100),
    }
)
@async_response
async def ws_log_text(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Parse and log a meal from free text for today or a historical date."""

    async def _execute(
        runtime: DomainRuntime, person_rt: PersonRuntimeData
    ) -> dict[str, Any]:
        res = await async_log_meal_text(
            runtime,
            person_rt,
            text=str(msg["text"]),
            log_date=msg.get("date"),
            meal_slot=msg.get("meal_slot"),
            source_channel="card_ai",
            reason="ws_log_text",
        )
        return res.model_dump(mode="json")

    await run_ws_person_command(hass, connection, msg, _execute)


@websocket_command(
    {
        "type": f"{DOMAIN}/log_item",
        vol.Optional("person_id"): optional_bounded_text(100),
        vol.Optional("food_id"): optional_bounded_text(120),
        vol.Optional("barcode"): optional_bounded_text(64),
        vol.Optional("name"): bounded_text(200),
        vol.Required("quantity"): positive_float(100000.0),
        vol.Optional("unit", default="g"): non_empty_text(40),
        vol.Optional("state", default="unspecified"): prep_state_str,
        vol.Optional("meal_slot"): optional_bounded_text(100),
        vol.Optional("date"): optional_iso_date_str,
    }
)
@async_response
async def ws_log_item(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Log a manual or barcode food item deterministically."""

    async def _execute(
        runtime: DomainRuntime, person_rt: PersonRuntimeData
    ) -> dict[str, Any]:
        res = await async_log_meal_item(
            runtime,
            person_rt,
            food_id=msg.get("food_id"),
            barcode=msg.get("barcode"),
            name=str(msg.get("name") or ""),
            quantity=float(msg["quantity"]),
            unit=str(msg.get("unit", "g")),
            state=str(msg.get("state", "unspecified")),
            meal_slot=msg.get("meal_slot"),
            log_date=msg.get("date"),
            source_channel="card_manual",
            reason="ws_log_item",
        )
        return res.model_dump(mode="json")

    await run_ws_person_command(hass, connection, msg, _execute)


@websocket_command(
    {
        "type": f"{DOMAIN}/confirm_meal",
        vol.Required("log_id"): non_empty_text(120),
        vol.Optional("person_id"): optional_bounded_text(100),
        vol.Optional("promote_to_vault", default=False): bool,
    }
)
@async_response
async def ws_confirm_meal(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Confirm a pending meal log and optionally promote unlinked items to Vault."""

    async def _execute(
        runtime: DomainRuntime, person_rt: PersonRuntimeData
    ) -> dict[str, Any]:
        meal = await async_confirm_meal(
            runtime,
            person_rt,
            log_id=str(msg["log_id"]),
            promote_to_vault=bool(msg.get("promote_to_vault", False)),
            reason="ws_confirm_meal",
        )
        return {"meal_log": meal.model_dump(mode="json")}

    await run_ws_person_command(hass, connection, msg, _execute)


@websocket_command(
    {
        "type": f"{DOMAIN}/add_meal_item",
        vol.Required("log_id"): non_empty_text(120),
        vol.Optional("food_id"): optional_bounded_text(120),
        vol.Optional("barcode"): optional_bounded_text(64),
        vol.Optional("name"): bounded_text(200),
        vol.Optional("brand"): optional_bounded_text(120),
        vol.Required("quantity"): positive_float(100000.0),
        vol.Optional("unit", default="g"): non_empty_text(40),
        vol.Optional("state", default="unspecified"): prep_state_str,
        vol.Optional("person_id"): optional_bounded_text(100),
    }
)
@async_response
async def ws_add_meal_item(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Append an ingredient to an existing meal log."""

    async def _execute(
        runtime: DomainRuntime, person_rt: PersonRuntimeData
    ) -> dict[str, Any]:
        meal = await async_add_meal_item(
            runtime,
            person_rt,
            log_id=str(msg["log_id"]),
            food_id=msg.get("food_id"),
            barcode=msg.get("barcode"),
            name=str(msg.get("name") or ""),
            brand=msg.get("brand"),
            quantity=float(msg["quantity"]),
            unit=str(msg.get("unit", "g")),
            state=str(msg.get("state", "unspecified")),
            reason="ws_add_meal_item",
        )
        return {"meal_log": meal.model_dump(mode="json")}

    await run_ws_person_command(hass, connection, msg, _execute)


@websocket_command(
    {
        "type": f"{DOMAIN}/update_meal_item",
        vol.Required("log_id"): non_empty_text(120),
        vol.Required("item_id"): non_empty_text(120),
        vol.Required("quantity"): positive_float(100000.0),
        vol.Optional("unit"): optional_bounded_text(40),
        vol.Optional("state"): optional_prep_state_str,
        vol.Optional("food_id"): optional_bounded_text(120),
        vol.Optional("person_id"): optional_bounded_text(100),
    }
)
@async_response
async def ws_update_meal_item(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Update quantity, unit, preparation state, or linked food of a logged item."""

    async def _execute(
        runtime: DomainRuntime, person_rt: PersonRuntimeData
    ) -> dict[str, Any]:
        meal = await async_update_meal_item(
            runtime,
            person_rt,
            log_id=str(msg["log_id"]),
            item_id=str(msg["item_id"]),
            quantity=float(msg["quantity"]),
            unit=msg.get("unit"),
            state=msg.get("state"),
            food_id=msg.get("food_id"),
            reason="ws_update_meal_item",
        )
        return {"meal_log": meal.model_dump(mode="json")}

    await run_ws_person_command(hass, connection, msg, _execute)


@websocket_command(
    {
        "type": f"{DOMAIN}/delete_meal_item",
        vol.Required("log_id"): non_empty_text(120),
        vol.Required("item_id"): non_empty_text(120),
        vol.Optional("person_id"): optional_bounded_text(100),
    }
)
@async_response
async def ws_delete_meal_item(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Remove a single ingredient from a meal log."""

    async def _execute(
        runtime: DomainRuntime, person_rt: PersonRuntimeData
    ) -> dict[str, Any]:
        meal = await async_delete_meal_item(
            runtime,
            person_rt,
            log_id=str(msg["log_id"]),
            item_id=str(msg["item_id"]),
            reason="ws_delete_meal_item",
        )
        return {
            "meal_log": meal.model_dump(mode="json"),
            "meal_deleted": meal.status == MealStatus.DELETED,
        }

    await run_ws_person_command(hass, connection, msg, _execute)


@websocket_command(
    {
        "type": f"{DOMAIN}/update_meal_slot",
        vol.Required("log_id"): non_empty_text(120),
        vol.Required("meal_slot"): non_empty_text(100),
        vol.Optional("person_id"): optional_bounded_text(100),
    }
)
@async_response
async def ws_update_meal_slot(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Move an existing meal log to a different configured meal slot."""

    async def _execute(
        runtime: DomainRuntime, person_rt: PersonRuntimeData
    ) -> dict[str, Any]:
        meal = await async_update_meal_slot(
            runtime,
            person_rt,
            log_id=str(msg["log_id"]),
            meal_slot=str(msg["meal_slot"]),
            reason="ws_update_meal_slot",
        )
        return {"meal_log": meal.model_dump(mode="json")}

    await run_ws_person_command(hass, connection, msg, _execute)


@websocket_command(
    {
        "type": f"{DOMAIN}/delete_meal",
        vol.Required("log_id"): non_empty_text(120),
        vol.Optional("person_id"): optional_bounded_text(100),
    }
)
@async_response
async def ws_delete_meal(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Soft-delete a meal log (emits update event only when deletion occurs)."""

    async def _execute(
        runtime: DomainRuntime, person_rt: PersonRuntimeData
    ) -> dict[str, Any]:
        deleted = await async_delete_meal(
            runtime,
            person_rt,
            log_id=str(msg["log_id"]),
            reason="ws_delete_meal",
        )
        return {"deleted": deleted}

    await run_ws_person_command(hass, connection, msg, _execute)


@websocket_command(
    {
        "type": f"{DOMAIN}/restore_meal",
        vol.Required("log_id"): non_empty_text(120),
        vol.Optional("person_id"): optional_bounded_text(100),
    }
)
@async_response
async def ws_restore_meal(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Restore a soft-deleted meal log (emits update event only when restored)."""

    async def _execute(
        runtime: DomainRuntime, person_rt: PersonRuntimeData
    ) -> dict[str, Any]:
        restored = await async_restore_meal(
            runtime,
            person_rt,
            log_id=str(msg["log_id"]),
            reason="ws_restore_meal",
        )
        return {"restored": restored}

    await run_ws_person_command(hass, connection, msg, _execute)


@websocket_command(
    {
        "type": f"{DOMAIN}/log_weight",
        vol.Required("weight_kg"): weight_kg_float,
        vol.Optional("person_id"): optional_bounded_text(100),
        vol.Optional("date"): optional_iso_date_str,
    }
)
@async_response
async def ws_log_weight(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Persist today's or a historical weigh-in (rejects future dates)."""

    async def _execute(
        runtime: DomainRuntime, person_rt: PersonRuntimeData
    ) -> dict[str, Any]:
        snap = await async_log_weight(
            runtime,
            person_rt,
            weight_kg=float(msg["weight_kg"]),
            log_date=msg.get("date"),
            reason="ws_log_weight",
        )
        return {"snapshot": snap.model_dump(mode="json")}

    await run_ws_person_command(hass, connection, msg, _execute)


def async_register_commands(hass: HomeAssistant) -> None:
    """Register meal and biometric weight WebSocket commands."""
    for cmd in (
        ws_log_text,
        ws_log_item,
        ws_confirm_meal,
        ws_add_meal_item,
        ws_update_meal_item,
        ws_delete_meal_item,
        ws_update_meal_slot,
        ws_delete_meal,
        ws_restore_meal,
        ws_log_weight,
    ):
        websocket_api.async_register_command(hass, cmd)
