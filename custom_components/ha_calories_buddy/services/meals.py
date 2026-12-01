"""Meal logging, editing, confirmation, deletion, and weigh-in service registrations."""

from __future__ import annotations

from typing import Any

import probatio as vol
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.helpers import config_validation as cv

from custom_components.ha_calories_buddy.actions import meals as act_meals
from custom_components.ha_calories_buddy.actions.context import ResourceNotFoundError
from custom_components.ha_calories_buddy.actions.validators import (
    non_empty_text,
    optional_bounded_text,
    optional_iso_date_str,
    optional_prep_state_str,
    positive_float,
    prep_state_str,
    weight_kg_float,
)
from custom_components.ha_calories_buddy.const import (
    ATTR_BARCODE,
    ATTR_DATE,
    ATTR_FOOD_ID,
    ATTR_ITEM_ID,
    ATTR_LOG_ID,
    ATTR_MEAL_SLOT,
    ATTR_PERSON,
    ATTR_QUANTITY,
    ATTR_STATE,
    ATTR_TEXT,
    ATTR_UNIT,
    ATTR_WEIGHT_KG,
)
from custom_components.ha_calories_buddy.core.models import MealStatus, PreparationState
from custom_components.ha_calories_buddy.runtime import DomainRuntime, PersonRuntimeData
from custom_components.ha_calories_buddy.services.common import register_person_service


def register_meal_services(hass: HomeAssistant) -> None:
    """Register meal logging, editing, deletion, and weight tracking services."""

    async def handle_log_meal_text(
        _hass: HomeAssistant,
        call: ServiceCall,
        runtime: DomainRuntime,
        person_rt: PersonRuntimeData,
    ) -> dict[str, Any]:
        result = await act_meals.async_log_meal_text(
            runtime,
            person_rt,
            text=str(call.data[ATTR_TEXT]),
            log_date=call.data.get(ATTR_DATE),
            meal_slot=call.data.get(ATTR_MEAL_SLOT),
            source_channel="service",
            reason="service_log_meal_text",
            send_notification=True,
        )
        return {
            "summary": result.summary_message,
            "needs_confirmation": result.needs_confirmation,
            "warnings": result.warnings,
            "meal_log": result.meal_log.model_dump(mode="json"),
        }

    async def handle_log_meal_item(
        _hass: HomeAssistant,
        call: ServiceCall,
        runtime: DomainRuntime,
        person_rt: PersonRuntimeData,
    ) -> dict[str, Any]:
        result = await act_meals.async_log_meal_item(
            runtime,
            person_rt,
            food_id=call.data.get(ATTR_FOOD_ID),
            barcode=call.data.get(ATTR_BARCODE),
            name=str(call.data.get("name") or ""),
            quantity=float(call.data[ATTR_QUANTITY]),
            unit=str(call.data.get(ATTR_UNIT, "g")),
            state=str(call.data.get(ATTR_STATE, PreparationState.UNSPECIFIED.value)),
            meal_slot=call.data.get(ATTR_MEAL_SLOT),
            log_date=call.data.get(ATTR_DATE),
            source_channel="manual",
            reason="service_log_meal_item",
        )
        return {
            "summary": result.summary_message,
            "needs_confirmation": result.needs_confirmation,
            "warnings": result.warnings,
            "meal_log": result.meal_log.model_dump(mode="json"),
        }

    async def handle_confirm_meal(
        _hass: HomeAssistant,
        call: ServiceCall,
        runtime: DomainRuntime,
        person_rt: PersonRuntimeData,
    ) -> dict[str, Any]:
        confirmed = await act_meals.async_confirm_meal(
            runtime,
            person_rt,
            log_id=str(call.data[ATTR_LOG_ID]),
            promote_to_vault=bool(call.data.get("promote_to_vault", False)),
            reason="service_confirm_meal",
        )
        return {"meal_log": confirmed.model_dump(mode="json")}

    async def handle_add_meal_item(
        _hass: HomeAssistant,
        call: ServiceCall,
        runtime: DomainRuntime,
        person_rt: PersonRuntimeData,
    ) -> dict[str, Any]:
        updated = await act_meals.async_add_meal_item(
            runtime,
            person_rt,
            log_id=str(call.data[ATTR_LOG_ID]),
            food_id=call.data.get(ATTR_FOOD_ID),
            barcode=call.data.get(ATTR_BARCODE),
            name=str(call.data.get("name") or ""),
            brand=call.data.get("brand"),
            quantity=float(call.data[ATTR_QUANTITY]),
            unit=str(call.data.get(ATTR_UNIT, "g")),
            state=str(call.data.get(ATTR_STATE, PreparationState.UNSPECIFIED.value)),
            reason="service_add_meal_item",
        )
        return {"meal_log": updated.model_dump(mode="json")}

    async def handle_update_meal_item(
        _hass: HomeAssistant,
        call: ServiceCall,
        runtime: DomainRuntime,
        person_rt: PersonRuntimeData,
    ) -> dict[str, Any]:
        updated = await act_meals.async_update_meal_item(
            runtime,
            person_rt,
            log_id=str(call.data[ATTR_LOG_ID]),
            item_id=str(call.data[ATTR_ITEM_ID]),
            quantity=float(call.data[ATTR_QUANTITY]),
            unit=call.data.get(ATTR_UNIT),
            state=call.data.get(ATTR_STATE),
            food_id=call.data.get(ATTR_FOOD_ID),
            reason="service_update_meal_item",
        )
        return {"meal_log": updated.model_dump(mode="json")}

    async def handle_delete_meal_item(
        _hass: HomeAssistant,
        call: ServiceCall,
        runtime: DomainRuntime,
        person_rt: PersonRuntimeData,
    ) -> dict[str, Any]:
        updated = await act_meals.async_delete_meal_item(
            runtime,
            person_rt,
            log_id=str(call.data[ATTR_LOG_ID]),
            item_id=str(call.data[ATTR_ITEM_ID]),
            reason="service_delete_meal_item",
        )
        return {
            "meal_log": updated.model_dump(mode="json"),
            "meal_deleted": updated.status == MealStatus.DELETED,
        }

    async def handle_update_meal_slot(
        _hass: HomeAssistant,
        call: ServiceCall,
        runtime: DomainRuntime,
        person_rt: PersonRuntimeData,
    ) -> dict[str, Any]:
        updated = await act_meals.async_update_meal_slot(
            runtime,
            person_rt,
            log_id=str(call.data[ATTR_LOG_ID]),
            meal_slot=str(call.data[ATTR_MEAL_SLOT]),
            reason="service_update_meal_slot",
        )
        return {"meal_log": updated.model_dump(mode="json")}

    async def handle_delete_meal(
        _hass: HomeAssistant,
        call: ServiceCall,
        runtime: DomainRuntime,
        person_rt: PersonRuntimeData,
    ) -> dict[str, Any]:
        log_id = str(call.data[ATTR_LOG_ID])
        deleted = await act_meals.async_delete_meal(
            runtime,
            person_rt,
            log_id=log_id,
            reason="service_delete_meal",
        )
        if not deleted:
            raise ResourceNotFoundError("Meal log not found")
        return {"deleted": True, "log_id": log_id}

    async def handle_log_weight(
        _hass: HomeAssistant,
        call: ServiceCall,
        runtime: DomainRuntime,
        person_rt: PersonRuntimeData,
    ) -> dict[str, Any]:
        snap = await act_meals.async_log_weight(
            runtime,
            person_rt,
            weight_kg=float(call.data[ATTR_WEIGHT_KG]),
            log_date=call.data.get(ATTR_DATE),
            reason="service_log_weight",
        )
        return {"snapshot": snap.model_dump(mode="json")}

    register_person_service(
        hass,
        "log_meal_text",
        vol.Schema(
            {
                vol.Required(ATTR_TEXT): non_empty_text(1000),
                vol.Optional(ATTR_PERSON): optional_bounded_text(120),
                vol.Optional(ATTR_DATE): optional_iso_date_str,
                vol.Optional(ATTR_MEAL_SLOT): optional_bounded_text(80),
            }
        ),
        handle_log_meal_text,
    )
    register_person_service(
        hass,
        "log_meal_item",
        vol.Schema(
            {
                vol.Optional(ATTR_FOOD_ID): optional_bounded_text(120),
                vol.Optional(ATTR_BARCODE): optional_bounded_text(64),
                vol.Optional("name"): optional_bounded_text(200),
                vol.Required(ATTR_QUANTITY): positive_float(50000.0),
                vol.Optional(ATTR_UNIT, default="g"): non_empty_text(40),
                vol.Optional(
                    ATTR_STATE, default=PreparationState.UNSPECIFIED.value
                ): prep_state_str,
                vol.Optional(ATTR_MEAL_SLOT): optional_bounded_text(80),
                vol.Optional(ATTR_DATE): optional_iso_date_str,
                vol.Optional(ATTR_PERSON): optional_bounded_text(120),
            }
        ),
        handle_log_meal_item,
    )
    register_person_service(
        hass,
        "confirm_meal",
        vol.Schema(
            {
                vol.Required(ATTR_LOG_ID): non_empty_text(120),
                vol.Optional("promote_to_vault", default=False): cv.boolean,
                vol.Optional(ATTR_PERSON): optional_bounded_text(120),
            }
        ),
        handle_confirm_meal,
    )
    register_person_service(
        hass,
        "add_meal_item",
        vol.Schema(
            {
                vol.Required(ATTR_LOG_ID): non_empty_text(120),
                vol.Optional(ATTR_FOOD_ID): optional_bounded_text(120),
                vol.Optional(ATTR_BARCODE): optional_bounded_text(64),
                vol.Optional("name"): optional_bounded_text(200),
                vol.Optional("brand"): optional_bounded_text(120),
                vol.Required(ATTR_QUANTITY): positive_float(50000.0),
                vol.Optional(ATTR_UNIT, default="g"): non_empty_text(40),
                vol.Optional(
                    ATTR_STATE, default=PreparationState.UNSPECIFIED.value
                ): prep_state_str,
                vol.Optional(ATTR_PERSON): optional_bounded_text(120),
            }
        ),
        handle_add_meal_item,
    )
    register_person_service(
        hass,
        "update_meal_item",
        vol.Schema(
            {
                vol.Required(ATTR_LOG_ID): non_empty_text(120),
                vol.Required(ATTR_ITEM_ID): non_empty_text(120),
                vol.Required(ATTR_QUANTITY): positive_float(50000.0),
                vol.Optional(ATTR_UNIT): optional_bounded_text(40),
                vol.Optional(ATTR_STATE): optional_prep_state_str,
                vol.Optional(ATTR_FOOD_ID): optional_bounded_text(120),
                vol.Optional(ATTR_PERSON): optional_bounded_text(120),
            }
        ),
        handle_update_meal_item,
    )
    register_person_service(
        hass,
        "delete_meal_item",
        vol.Schema(
            {
                vol.Required(ATTR_LOG_ID): non_empty_text(120),
                vol.Required(ATTR_ITEM_ID): non_empty_text(120),
                vol.Optional(ATTR_PERSON): optional_bounded_text(120),
            }
        ),
        handle_delete_meal_item,
    )
    register_person_service(
        hass,
        "update_meal_slot",
        vol.Schema(
            {
                vol.Required(ATTR_LOG_ID): non_empty_text(120),
                vol.Required(ATTR_MEAL_SLOT): non_empty_text(80),
                vol.Optional(ATTR_PERSON): optional_bounded_text(120),
            }
        ),
        handle_update_meal_slot,
    )
    register_person_service(
        hass,
        "delete_meal",
        vol.Schema(
            {
                vol.Required(ATTR_LOG_ID): non_empty_text(120),
                vol.Optional(ATTR_PERSON): optional_bounded_text(120),
            }
        ),
        handle_delete_meal,
    )
    register_person_service(
        hass,
        "log_weight",
        vol.Schema(
            {
                vol.Required(ATTR_WEIGHT_KG): weight_kg_float,
                vol.Optional(ATTR_DATE): optional_iso_date_str,
                vol.Optional(ATTR_PERSON): optional_bounded_text(120),
            }
        ),
        handle_log_weight,
    )
