"""Shared service registration, person resolution, error mapping, and logging helpers."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any, NoReturn

import probatio as vol
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from custom_components.ha_calories_buddy.actions.context import (
    ActionError,
    PersonResolutionError,
    ValidationError,
    resolve_person_runtime,
)
from custom_components.ha_calories_buddy.const import ATTR_PERSON, DOMAIN
from custom_components.ha_calories_buddy.core.logging import get_logger, log_event
from custom_components.ha_calories_buddy.runtime import DomainRuntime, PersonRuntimeData

_LOGGER = get_logger(__name__)

ServiceActionHandler = Callable[
    [HomeAssistant, ServiceCall, DomainRuntime, PersonRuntimeData],
    Awaitable[dict[str, Any]],
]


def raise_for_action_error(service_name: str, exc: ActionError) -> NoReturn:
    """Log a low-cardinality failure event and map ActionError to HA service exceptions."""
    log_event(
        _LOGGER,
        logging.WARNING,
        "service_call_failed",
        service=service_name,
        error_code=exc.code,
        error_type=type(exc).__name__,
    )
    if isinstance(exc, (ValidationError, PersonResolutionError)):
        raise ServiceValidationError(exc.message) from exc
    raise HomeAssistantError(exc.message) from exc


def resolve_service_person(
    hass: HomeAssistant,
    call: ServiceCall,
    service_name: str,
) -> tuple[DomainRuntime, PersonRuntimeData]:
    """Resolve DomainRuntime and PersonRuntimeData for an incoming service call."""
    try:
        return resolve_person_runtime(
            hass,
            explicit_person=call.data.get(ATTR_PERSON),
            context_user_id=call.context.user_id,
        )
    except ActionError as exc:
        raise_for_action_error(service_name, exc)


def register_person_service(
    hass: HomeAssistant,
    service_name: str,
    schema: vol.Schema,
    handler: ServiceActionHandler,
) -> None:
    """Register a domain service with centralized person resolution and error mapping."""

    async def _wrapped(call: ServiceCall) -> dict[str, Any]:
        runtime, person_rt = resolve_service_person(hass, call, service_name)
        try:
            return await handler(hass, call, runtime, person_rt)
        except ActionError as exc:
            raise_for_action_error(service_name, exc)

    hass.services.async_register(
        DOMAIN,
        service_name,
        _wrapped,
        schema=schema,
        supports_response=SupportsResponse.OPTIONAL,
    )
