"""Modular authenticated WebSocket API package for ha-calories-buddy."""

from __future__ import annotations

from homeassistant.core import HomeAssistant

from custom_components.ha_calories_buddy.ws import (
    dashboard,
    meals,
    planning,
    preferences,
    shopping,
    vault,
    workouts,
)


def async_register_websocket_api(hass: HomeAssistant) -> None:
    """Register all ha_calories_buddy/* WebSocket commands across domain modules."""
    dashboard.async_register_commands(hass)
    meals.async_register_commands(hass)
    planning.async_register_commands(hass)
    shopping.async_register_commands(hass)
    vault.async_register_commands(hass)
    workouts.async_register_commands(hass)
    preferences.async_register_commands(hass)


__all__ = ["async_register_websocket_api"]
