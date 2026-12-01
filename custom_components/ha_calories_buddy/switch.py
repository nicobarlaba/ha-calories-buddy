"""Switch entity representing whether today is an active Training Day."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from custom_components.ha_calories_buddy.actions.context import ActionError
from custom_components.ha_calories_buddy.actions.workouts import async_set_training_day
from custom_components.ha_calories_buddy.const import CONF_PERSON_ID, DOMAIN
from custom_components.ha_calories_buddy.coordinator import (
    PersonDashboardState,
    PersonNutritionCoordinator,
)
from custom_components.ha_calories_buddy.entity import CaloriesBuddyEntity
from custom_components.ha_calories_buddy.runtime import DomainRuntime


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Training Day switch entity for a Person Profile entry."""
    person_id = entry.data.get(CONF_PERSON_ID)
    if not person_id:
        return
    runtime: DomainRuntime = hass.data[DOMAIN]
    person_rt = runtime.persons.get(person_id)
    if person_rt is None:
        return

    async_add_entities([CaloriesBuddyTrainingDaySwitch(person_rt.coordinator, runtime)])


class CaloriesBuddyTrainingDaySwitch(CaloriesBuddyEntity, SwitchEntity):
    """Toggle manual/auto Training Day status for today (activates training targets)."""

    _attr_translation_key = "training_day"
    _attr_icon = "mdi:dumbbell"
    _unrecorded_attributes = frozenset({"scheduled_workouts", "calendar_workouts"})

    def __init__(
        self,
        coordinator: PersonNutritionCoordinator,
        runtime: DomainRuntime,
    ) -> None:
        super().__init__(coordinator)
        self._runtime = runtime
        person = coordinator.profile
        self._person_id = person.person_id
        self._attr_unique_id = f"{person.person_id}_training_day"

    @property
    def is_on(self) -> bool | None:
        """Return True when today is an active training day."""
        if self.coordinator.data is None:
            return None
        return bool(self.coordinator.data.is_training_day)

    def _compute_extra_state_attributes(
        self, state: PersonDashboardState
    ) -> dict[str, Any] | None:
        """Expose workout source, scheduled sessions, and whether training targets apply."""
        manual = state.profile.manual_targets
        training_targets_active = bool(
            state.is_training_day
            and manual is not None
            and manual.training_kcal is not None
        )
        return {
            "source": state.training_day_source,
            "scheduled_workouts": [
                w.model_dump(mode="json") for w in state.today_workouts
            ],
            "calendar_workouts": [
                w.model_dump(mode="json")
                for w in state.calendar_workouts_by_date.get(state.today, [])
            ],
            "training_targets_active": training_targets_active,
        }

    async def _async_apply_training_day(
        self, *, is_training_day: bool, reason: str
    ) -> None:
        person_rt = self._runtime.persons.get(self._person_id)
        if person_rt is None:
            raise HomeAssistantError(
                f"Person profile is not active: {self._person_id}"
            )
        today = (
            self.coordinator.data.today
            if self.coordinator.data is not None
            else dt_util.now().date()
        )
        try:
            await async_set_training_day(
                self._runtime,
                person_rt,
                target_date=today,
                is_training_day=is_training_day,
                source="manual",
                reason=reason,
            )
        except ActionError as exc:
            raise HomeAssistantError(str(exc)) from exc

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Mark today as a manual Training Day and recompute targets."""
        await self._async_apply_training_day(
            is_training_day=True, reason="training_day_on"
        )

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Mark today as a manual Rest Day and recompute targets."""
        await self._async_apply_training_day(
            is_training_day=False, reason="training_day_off"
        )
