"""Shared application-layer actions used by WebSocket, Services, Assist, Switch, and Notifications."""

from __future__ import annotations

from custom_components.ha_calories_buddy.actions import (
    context,
    meals,
    planning,
    shopping,
    validators,
    vault,
    workouts,
)
from custom_components.ha_calories_buddy.actions.context import (
    ActionError,
    DashboardUnavailableError,
    OperationFailedError,
    PersonResolutionError,
    ResourceNotFoundError,
    RuntimeNotLoadedError,
    ValidationError,
)

__all__ = [
    "ActionError",
    "DashboardUnavailableError",
    "OperationFailedError",
    "PersonResolutionError",
    "ResourceNotFoundError",
    "RuntimeNotLoadedError",
    "ValidationError",
    "context",
    "meals",
    "planning",
    "shopping",
    "validators",
    "vault",
    "workouts",
]
