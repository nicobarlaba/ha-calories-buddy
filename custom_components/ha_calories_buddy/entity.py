"""Shared base Home Assistant entity for HA Calories Buddy platforms."""

from __future__ import annotations

from typing import Any

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from custom_components.ha_calories_buddy.const import DOMAIN, VERSION
from custom_components.ha_calories_buddy.coordinator import (
    PersonDashboardState,
    PersonNutritionCoordinator,
)


class CaloriesBuddyEntity(CoordinatorEntity[PersonNutritionCoordinator]):
    """Base entity providing shared DeviceInfo and attribute memoization per snapshot."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: PersonNutritionCoordinator) -> None:
        super().__init__(coordinator)
        person = coordinator.profile
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, person.person_id)},
            name=f"Calories Buddy — {person.display_name}",
            manufacturer="ha-calories-buddy",
            model="Personal Dietitian Profile",
            sw_version=VERSION,
        )
        self._cached_attrs_state: PersonDashboardState | None = None
        self._cached_attrs: dict[str, Any] | None = None

    @callback
    def _handle_coordinator_update(self) -> None:
        """Invalidate memoized attributes when coordinator delivers a fresh snapshot."""
        self._cached_attrs_state = None
        self._cached_attrs = None
        super()._handle_coordinator_update()

    def _compute_extra_state_attributes(
        self, state: PersonDashboardState
    ) -> dict[str, Any] | None:
        """Compute extra state attributes from a coordinator state snapshot."""
        return None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return extra state attributes memoized by coordinator.data object identity."""
        state = self.coordinator.data
        if state is None:
            return None
        if self._cached_attrs_state is state:
            return self._cached_attrs
        attrs = self._compute_extra_state_attributes(state)
        self._cached_attrs_state = state
        self._cached_attrs = attrs
        return attrs
