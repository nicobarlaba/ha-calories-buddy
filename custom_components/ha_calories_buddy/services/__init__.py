"""Home Assistant service registrations for ha-calories-buddy."""

from __future__ import annotations

from homeassistant.core import HomeAssistant

from custom_components.ha_calories_buddy.services.meals import register_meal_services
from custom_components.ha_calories_buddy.services.planning import (
    register_planning_services,
)
from custom_components.ha_calories_buddy.services.shopping_and_workouts import (
    register_shopping_and_workout_services,
)
from custom_components.ha_calories_buddy.services.vault import register_vault_services

__all__ = ["async_register_services"]


def async_register_services(hass: HomeAssistant) -> None:
    """Register all ha-calories-buddy domain services on Home Assistant."""
    register_meal_services(hass)
    register_planning_services(hass)
    register_vault_services(hass)
    register_shopping_and_workout_services(hass)
