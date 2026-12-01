"""Meal planning, suggestion, promotion, and rebalancing service registrations."""

from __future__ import annotations

from typing import Any

import probatio as vol
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.helpers import config_validation as cv

from custom_components.ha_calories_buddy.actions import planning as act_planning
from custom_components.ha_calories_buddy.actions.validators import (
    budget_mode_str,
    count_int,
    max_cook_minutes_int,
    non_empty_text,
    num_days_int,
    optional_bounded_text,
    optional_iso_date_str,
    scale_float,
    spread_days_int,
)
from custom_components.ha_calories_buddy.const import (
    ATTR_DATE,
    ATTR_MEAL_SLOT,
    ATTR_PERSON,
)
from custom_components.ha_calories_buddy.runtime import DomainRuntime, PersonRuntimeData
from custom_components.ha_calories_buddy.services.common import register_person_service


def register_planning_services(hass: HomeAssistant) -> None:
    """Register meal suggestion, planning, promotion, and rebalance services."""

    async def handle_suggest_meal(
        _hass: HomeAssistant,
        call: ServiceCall,
        runtime: DomainRuntime,
        person_rt: PersonRuntimeData,
    ) -> dict[str, Any]:
        output = await act_planning.async_suggest_meal(
            runtime,
            person_rt,
            meal_slot=call.data.get(ATTR_MEAL_SLOT),
            hint=str(call.data.get("hint") or ""),
            max_cook_minutes=call.data.get("max_cook_minutes"),
            count=int(call.data.get("count", 3)),
            budget_mode=str(call.data.get("budget_mode", "auto")),
        )
        return output.to_payload()

    async def handle_generate_meal_plan(
        _hass: HomeAssistant,
        call: ServiceCall,
        runtime: DomainRuntime,
        person_rt: PersonRuntimeData,
    ) -> dict[str, Any]:
        plan = await act_planning.async_generate_meal_plan(
            runtime,
            person_rt,
            start_date=call.data.get("start_date"),
            num_days=int(call.data.get("num_days", 7)),
            meal_prep_mode=bool(call.data.get("meal_prep_mode", False)),
            notes=str(call.data.get("notes") or ""),
            reason="service_generate_meal_plan",
        )
        return {"plan": plan.model_dump(mode="json")}

    async def handle_swap_plan_meal(
        _hass: HomeAssistant,
        call: ServiceCall,
        runtime: DomainRuntime,
        person_rt: PersonRuntimeData,
    ) -> dict[str, Any]:
        updated = await act_planning.async_swap_plan_meal(
            runtime,
            person_rt,
            plan_item_id=str(call.data["plan_item_id"]),
            instruction=str(call.data.get("instruction") or ""),
            reason="service_swap_plan_meal",
        )
        return {"plan_item": updated.model_dump(mode="json")}

    async def handle_promote_plan_meal(
        _hass: HomeAssistant,
        call: ServiceCall,
        runtime: DomainRuntime,
        person_rt: PersonRuntimeData,
    ) -> dict[str, Any]:
        logged = await act_planning.async_promote_plan_meal(
            runtime,
            person_rt,
            plan_item_id=str(call.data["plan_item_id"]),
            scale=float(call.data.get("scale", 1.0)),
            reason="service_promote_plan_meal",
        )
        return {"meal_log": logged.model_dump(mode="json")}

    async def handle_rebalance_today(
        _hass: HomeAssistant,
        call: ServiceCall,
        runtime: DomainRuntime,
        person_rt: PersonRuntimeData,
    ) -> dict[str, Any]:
        res = await act_planning.async_rebalance_plan(
            runtime,
            person_rt,
            target_date=call.data.get(ATTR_DATE),
            spread_days=call.data.get("spread_days"),
            allow_llm_swap=bool(call.data.get("allow_llm_swap", True)),
            reason="service_rebalance_today",
        )
        return {"rebalance": res.model_dump(mode="json")}

    register_person_service(
        hass,
        "suggest_meal",
        vol.Schema(
            {
                vol.Optional(ATTR_MEAL_SLOT): optional_bounded_text(80),
                vol.Optional("hint"): optional_bounded_text(400),
                vol.Optional("max_cook_minutes"): vol.Any(None, max_cook_minutes_int),
                vol.Optional("count", default=3): count_int,
                vol.Optional("budget_mode", default="auto"): budget_mode_str,
                vol.Optional(ATTR_PERSON): optional_bounded_text(120),
            }
        ),
        handle_suggest_meal,
    )
    register_person_service(
        hass,
        "generate_meal_plan",
        vol.Schema(
            {
                vol.Optional("start_date"): optional_iso_date_str,
                vol.Optional("num_days", default=7): num_days_int,
                vol.Optional("meal_prep_mode", default=False): cv.boolean,
                vol.Optional("notes"): optional_bounded_text(1000),
                vol.Optional(ATTR_PERSON): optional_bounded_text(120),
            }
        ),
        handle_generate_meal_plan,
    )
    register_person_service(
        hass,
        "swap_plan_meal",
        vol.Schema(
            {
                vol.Required("plan_item_id"): non_empty_text(120),
                vol.Optional("instruction"): optional_bounded_text(400),
                vol.Optional(ATTR_PERSON): optional_bounded_text(120),
            }
        ),
        handle_swap_plan_meal,
    )
    register_person_service(
        hass,
        "promote_plan_meal",
        vol.Schema(
            {
                vol.Required("plan_item_id"): non_empty_text(120),
                vol.Optional("scale", default=1.0): scale_float,
                vol.Optional(ATTR_PERSON): optional_bounded_text(120),
            }
        ),
        handle_promote_plan_meal,
    )
    register_person_service(
        hass,
        "rebalance_today",
        vol.Schema(
            {
                vol.Optional(ATTR_DATE): optional_iso_date_str,
                vol.Optional("spread_days"): vol.Any(None, spread_days_int),
                vol.Optional("allow_llm_swap", default=True): cv.boolean,
                vol.Optional(ATTR_PERSON): optional_bounded_text(120),
            }
        ),
        handle_rebalance_today,
    )
