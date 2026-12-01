"""Shopping draft and workout schedule service registrations."""

from __future__ import annotations

from typing import Any

import probatio as vol
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.helpers import config_validation as cv

from custom_components.ha_calories_buddy.actions import shopping as act_shopping
from custom_components.ha_calories_buddy.actions import workouts as act_workouts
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
from custom_components.ha_calories_buddy.const import ATTR_DATE, ATTR_PERSON
from custom_components.ha_calories_buddy.core.models import WorkoutActivityType
from custom_components.ha_calories_buddy.runtime import DomainRuntime, PersonRuntimeData
from custom_components.ha_calories_buddy.services.common import register_person_service

_workout_activity_str = enum_value(tuple(item.value for item in WorkoutActivityType))


def register_shopping_and_workout_services(hass: HomeAssistant) -> None:
    """Register shopping draft and workout/training-day domain services."""

    async def handle_create_shopping_draft(
        _hass: HomeAssistant,
        call: ServiceCall,
        runtime: DomainRuntime,
        person_rt: PersonRuntimeData,
    ) -> dict[str, Any]:
        draft = await act_shopping.async_generate_shopping_draft(
            runtime,
            person_rt,
            start_date=call.data.get("start_date"),
            end_date=call.data.get("end_date"),
            include_household=bool(call.data.get("include_household", False)),
            reason="service_create_shopping_draft",
        )
        return {"draft": draft.model_dump(mode="json")}

    async def handle_commit_shopping_draft(
        _hass: HomeAssistant,
        call: ServiceCall,
        runtime: DomainRuntime,
        person_rt: PersonRuntimeData,
    ) -> dict[str, Any]:
        return await act_shopping.async_commit_shopping_draft(
            runtime,
            person_rt,
            draft_id=call.data.get("draft_id"),
            todo_entity=call.data.get("todo_entity"),
        )

    async def handle_set_training_day(
        _hass: HomeAssistant,
        call: ServiceCall,
        runtime: DomainRuntime,
        person_rt: PersonRuntimeData,
    ) -> dict[str, Any]:
        clear_override = bool(call.data.get("clear_override", False))
        return await act_workouts.async_set_training_day(
            runtime,
            person_rt,
            target_date=call.data.get(ATTR_DATE),
            is_training_day=bool(call.data.get("is_training_day", True)),
            clear_override=clear_override,
            source="service",
            reason=(
                "service_clear_training_day"
                if clear_override
                else "service_set_training_day"
            ),
        )

    async def handle_save_workout_schedule(
        _hass: HomeAssistant,
        call: ServiceCall,
        runtime: DomainRuntime,
        person_rt: PersonRuntimeData,
    ) -> dict[str, Any]:
        saved = await act_workouts.async_save_workout_item(
            runtime,
            person_rt,
            weekday=int(call.data["weekday"]),
            title=str(call.data["title"]),
            schedule_id=call.data.get("schedule_id"),
            activity_type=str(call.data.get("activity_type", "strength")),
            duration_min=int(call.data.get("duration_min", 60)),
            estimated_kcal=call.data.get("estimated_kcal"),
            time_of_day=str(call.data.get("time_of_day") or "18:00"),
            notes=str(call.data.get("notes") or ""),
            enabled=bool(call.data.get("enabled", True)),
            reason="service_save_workout_schedule",
        )
        return {"workout": saved.model_dump(mode="json")}

    register_person_service(
        hass,
        "create_shopping_draft",
        vol.Schema(
            {
                vol.Optional("start_date"): optional_iso_date_str,
                vol.Optional("end_date"): optional_iso_date_str,
                vol.Optional("include_household", default=False): cv.boolean,
                vol.Optional(ATTR_PERSON): optional_bounded_text(120),
            }
        ),
        handle_create_shopping_draft,
    )
    register_person_service(
        hass,
        "commit_shopping_draft",
        vol.Schema(
            {
                vol.Optional("draft_id"): optional_bounded_text(120),
                vol.Optional("todo_entity"): vol.Any(None, cv.entity_id),
                vol.Optional(ATTR_PERSON): optional_bounded_text(120),
            }
        ),
        handle_commit_shopping_draft,
    )
    register_person_service(
        hass,
        "set_training_day",
        vol.Schema(
            {
                vol.Optional("is_training_day", default=True): cv.boolean,
                vol.Optional(ATTR_DATE): optional_iso_date_str,
                vol.Optional("clear_override", default=False): cv.boolean,
                vol.Optional(ATTR_PERSON): optional_bounded_text(120),
            }
        ),
        handle_set_training_day,
    )
    register_person_service(
        hass,
        "save_workout_schedule",
        vol.Schema(
            {
                vol.Required("weekday"): weekday_int,
                vol.Required("title"): non_empty_text(200),
                vol.Optional("activity_type", default="strength"): _workout_activity_str,
                vol.Optional("duration_min", default=60): duration_min_int,
                vol.Optional("estimated_kcal"): optional_non_negative_float(5000.0),
                vol.Optional("time_of_day", default="18:00"): hhmm_time_str,
                vol.Optional("notes", default=""): bounded_text(500),
                vol.Optional("enabled", default=True): cv.boolean,
                vol.Optional("schedule_id"): optional_bounded_text(120),
                vol.Optional(ATTR_PERSON): optional_bounded_text(120),
            }
        ),
        handle_save_workout_schedule,
    )
