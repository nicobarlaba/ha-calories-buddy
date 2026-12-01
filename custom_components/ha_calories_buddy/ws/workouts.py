"""WebSocket commands for weekly workout schedules and daily Training Day overrides."""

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
    duration_min_int,
    enum_value,
    hhmm_time_str,
    non_empty_text,
    optional_bounded_text,
    optional_iso_date_str,
    optional_non_negative_float,
    weekday_int,
)
from custom_components.ha_calories_buddy.actions.workouts import (
    async_delete_workout_item,
    async_get_workouts,
    async_save_workout_item,
    async_set_training_day,
)
from custom_components.ha_calories_buddy.const import DOMAIN
from custom_components.ha_calories_buddy.core.models import WorkoutActivityType
from custom_components.ha_calories_buddy.runtime import DomainRuntime, PersonRuntimeData
from custom_components.ha_calories_buddy.ws.common import run_ws_person_command

_WORKOUT_ACTIVITY_TYPE_VALIDATOR = enum_value(
    tuple(member.value for member in WorkoutActivityType)
)


@websocket_command(
    {
        "type": f"{DOMAIN}/get_workouts",
        vol.Optional("person_id"): optional_bounded_text(100),
    }
)
@async_response
async def ws_get_workouts(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Return today's training-day state, recurring schedule, calendar, and activities."""

    async def _execute(
        runtime: DomainRuntime, person_rt: PersonRuntimeData
    ) -> dict[str, Any]:
        return await async_get_workouts(runtime, person_rt, include_schedule=True)

    await run_ws_person_command(hass, connection, msg, _execute)


@websocket_command(
    {
        "type": f"{DOMAIN}/save_workout_item",
        vol.Optional("person_id"): optional_bounded_text(100),
        vol.Optional("schedule_id"): optional_bounded_text(120),
        vol.Required("weekday"): weekday_int,
        vol.Required("title"): non_empty_text(200),
        vol.Optional("activity_type", default="strength"): _WORKOUT_ACTIVITY_TYPE_VALIDATOR,
        vol.Optional("duration_min", default=60): duration_min_int,
        vol.Optional("estimated_kcal"): optional_non_negative_float(10000.0),
        vol.Optional("time_of_day", default="18:00"): hhmm_time_str,
        vol.Optional("notes", default=""): bounded_text(500),
        vol.Optional("enabled", default=True): bool,
    }
)
@async_response
async def ws_save_workout_item(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Create or update a weekly recurring workout schedule item."""

    async def _execute(
        runtime: DomainRuntime, person_rt: PersonRuntimeData
    ) -> dict[str, Any]:
        saved = await async_save_workout_item(
            runtime,
            person_rt,
            schedule_id=msg.get("schedule_id"),
            weekday=int(msg["weekday"]),
            title=str(msg["title"]),
            activity_type=str(msg.get("activity_type") or "strength"),
            duration_min=int(msg.get("duration_min", 60)),
            estimated_kcal=msg.get("estimated_kcal"),
            time_of_day=str(msg.get("time_of_day") or "18:00"),
            notes=str(msg.get("notes") or ""),
            enabled=bool(msg.get("enabled", True)),
            reason="ws_save_workout_item",
        )
        return {"workout": saved.model_dump(mode="json")}

    await run_ws_person_command(hass, connection, msg, _execute)


@websocket_command(
    {
        "type": f"{DOMAIN}/delete_workout_item",
        vol.Required("schedule_id"): non_empty_text(120),
        vol.Optional("person_id"): optional_bounded_text(100),
    }
)
@async_response
async def ws_delete_workout_item(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Delete a recurring workout schedule item."""

    async def _execute(
        runtime: DomainRuntime, person_rt: PersonRuntimeData
    ) -> dict[str, Any]:
        deleted = await async_delete_workout_item(
            runtime,
            person_rt,
            schedule_id=str(msg["schedule_id"]),
            reason="ws_delete_workout_item",
        )
        return {"deleted": deleted}

    await run_ws_person_command(hass, connection, msg, _execute)


@websocket_command(
    {
        "type": f"{DOMAIN}/set_training_day",
        vol.Optional("person_id"): optional_bounded_text(100),
        vol.Optional("is_training_day"): vol.Any(bool, None),
        vol.Optional("date"): optional_iso_date_str,
        vol.Optional("clear_override", default=False): bool,
    }
)
@async_response
async def ws_set_training_day(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Set or clear a daily Training Day override and auto-rebalance today."""

    async def _execute(
        runtime: DomainRuntime, person_rt: PersonRuntimeData
    ) -> dict[str, Any]:
        return await async_set_training_day(
            runtime,
            person_rt,
            target_date=msg.get("date"),
            is_training_day=msg.get("is_training_day"),
            clear_override=bool(msg.get("clear_override", False)),
            reason="ws_set_training_day",
        )

    await run_ws_person_command(hass, connection, msg, _execute)


def async_register_commands(hass: HomeAssistant) -> None:
    """Register workout schedule and training-day override WebSocket commands."""
    for cmd in (
        ws_get_workouts,
        ws_save_workout_item,
        ws_delete_workout_item,
        ws_set_training_day,
    ):
        websocket_api.async_register_command(hass, cmd)
