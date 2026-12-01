"""Shared WebSocket helpers, person resolution, and centralized ActionError mapping."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from homeassistant.components.websocket_api.connection import ActiveConnection
from homeassistant.core import HomeAssistant

from custom_components.ha_calories_buddy.actions.context import (
    ActionError,
    resolve_person_runtime,
)
from custom_components.ha_calories_buddy.core.logging import get_logger, log_event
from custom_components.ha_calories_buddy.runtime import DomainRuntime, PersonRuntimeData

_LOGGER = get_logger(__name__)


def command_name_from_msg(msg: dict[str, Any]) -> str:
    """Extract a stable low-cardinality command name from a WebSocket message."""
    raw_type = str(msg.get("type") or "unknown")
    if "/" in raw_type:
        return raw_type.rsplit("/", 1)[-1]
    return raw_type


def send_action_error(
    connection: ActiveConnection,
    msg: dict[str, Any],
    err: ActionError,
    *,
    command: str | None = None,
) -> None:
    """Log a low-cardinality structured warning and send a mapped WS error frame."""
    cmd = command or command_name_from_msg(msg)
    log_event(
        _LOGGER,
        logging.WARNING,
        "ws_command_failed",
        command=cmd,
        error_code=err.code,
        error_type=type(err).__name__,
    )
    connection.send_error(msg["id"], err.code, err.message)


def send_unexpected_error(
    connection: ActiveConnection,
    msg: dict[str, Any],
    exc: Exception,
    *,
    code: str = "internal_error",
    command: str | None = None,
) -> None:
    """Log an unexpected WS command exception and emit a clean error frame."""
    cmd = command or command_name_from_msg(msg)
    log_event(
        _LOGGER,
        logging.WARNING,
        "ws_command_failed",
        command=cmd,
        error_code=code,
        error_type=type(exc).__name__,
    )
    connection.send_error(msg["id"], code, str(exc))


def resolve_ws_person_runtime(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
) -> tuple[DomainRuntime, PersonRuntimeData] | None:
    """Resolve DomainRuntime and PersonRuntimeData or send an ActionError."""
    try:
        return resolve_person_runtime(
            hass,
            explicit_person=msg.get("person_id"),
            context_user_id=connection.user.id if connection.user else None,
        )
    except ActionError as exc:
        send_action_error(connection, msg, exc)
        return None


async def run_ws_person_command(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
    handler: Callable[[DomainRuntime, PersonRuntimeData], Awaitable[dict[str, Any]]],
) -> None:
    """Resolve person runtime, execute an action callback, and send result or error."""
    resolved = resolve_ws_person_runtime(hass, connection, msg)
    if resolved is None:
        return
    runtime, person_rt = resolved
    try:
        result = await handler(runtime, person_rt)
    except ActionError as exc:
        send_action_error(connection, msg, exc)
        return
    except Exception as exc:  # noqa: BLE001
        send_unexpected_error(connection, msg, exc)
        return
    connection.send_result(msg["id"], result)
