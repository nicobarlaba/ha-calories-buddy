"""Thin authenticated WebSocket API entrypoint for ha-calories-buddy."""

from __future__ import annotations

from custom_components.ha_calories_buddy.ws import async_register_websocket_api

__all__ = ["async_register_websocket_api"]
