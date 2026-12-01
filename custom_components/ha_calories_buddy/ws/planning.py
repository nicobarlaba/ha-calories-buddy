"""WebSocket commands for meal plans, on-demand suggestions, promotion, and rebalancing."""

from __future__ import annotations

from typing import Any

import probatio as vol
from homeassistant.components import websocket_api
from homeassistant.components.websocket_api.connection import ActiveConnection
from homeassistant.components.websocket_api.decorators import (
    async_response,
    websocket_command,
)
from homeassistant.core import HomeAssistant

from custom_components.ha_calories_buddy.actions.planning import (
    async_generate_meal_plan,
    async_get_active_plan,
    async_log_suggestion,
    async_promote_plan_meal,
    async_rebalance_plan,
    async_suggest_meal,
    async_swap_plan_meal,
    serialize_plan_with_coverage,
)
from custom_components.ha_calories_buddy.actions.validators import (
    bounded_text,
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
from custom_components.ha_calories_buddy.const import DOMAIN
from custom_components.ha_calories_buddy.runtime import DomainRuntime, PersonRuntimeData
from custom_components.ha_calories_buddy.ws.common import run_ws_person_command


@websocket_command(
    {
        "type": f"{DOMAIN}/get_plan",
        vol.Optional("person_id"): optional_bounded_text(100),
        vol.Optional("reference_date"): optional_iso_date_str,
    }
)
@async_response
async def ws_get_plan(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Return the active meal plan with logged-slot coverage annotations."""

    async def _execute(
        runtime: DomainRuntime, person_rt: PersonRuntimeData
    ) -> dict[str, Any]:
        plan_payload = await async_get_active_plan(
            runtime,
            person_rt,
            reference_date=msg.get("reference_date"),
        )
        return {"plan": plan_payload}

    await run_ws_person_command(hass, connection, msg, _execute)


@websocket_command(
    {
        "type": f"{DOMAIN}/generate_plan",
        vol.Optional("person_id"): optional_bounded_text(100),
        vol.Optional("start_date"): optional_iso_date_str,
        vol.Optional("num_days", default=7): num_days_int,
        vol.Optional("meal_prep_mode", default=False): bool,
        vol.Optional("notes", default=""): bounded_text(1000),
    }
)
@async_response
async def ws_generate_plan(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Generate and persist a 1-7 day personalized meal plan."""

    async def _execute(
        runtime: DomainRuntime, person_rt: PersonRuntimeData
    ) -> dict[str, Any]:
        plan = await async_generate_meal_plan(
            runtime,
            person_rt,
            start_date=msg.get("start_date"),
            num_days=int(msg.get("num_days", 7)),
            meal_prep_mode=bool(msg.get("meal_prep_mode", False)),
            notes=str(msg.get("notes") or ""),
            reason="ws_generate_plan",
        )
        plan_payload = await serialize_plan_with_coverage(
            runtime, person_rt.person_id, plan
        )
        return {"plan": plan_payload}

    await run_ws_person_command(hass, connection, msg, _execute)


@websocket_command(
    {
        "type": f"{DOMAIN}/suggest_meal",
        vol.Optional("person_id"): optional_bounded_text(100),
        vol.Optional("meal_slot"): optional_bounded_text(100),
        vol.Optional("hint", default=""): bounded_text(500),
        vol.Optional("max_cook_minutes"): vol.Any(None, max_cook_minutes_int),
        vol.Optional("count", default=3): count_int,
        vol.Optional("budget_mode", default="auto"): budget_mode_str,
    }
)
@async_response
async def ws_suggest_meal(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Generate 1-3 macro-scaled meal suggestions for a slot."""

    async def _execute(
        runtime: DomainRuntime, person_rt: PersonRuntimeData
    ) -> dict[str, Any]:
        output = await async_suggest_meal(
            runtime,
            person_rt,
            meal_slot=msg.get("meal_slot"),
            hint=str(msg.get("hint") or ""),
            max_cook_minutes=msg.get("max_cook_minutes"),
            count=int(msg.get("count", 3)),
            budget_mode=str(msg.get("budget_mode") or "auto"),
        )
        return output.to_payload()

    await run_ws_person_command(hass, connection, msg, _execute)


@websocket_command(
    {
        "type": f"{DOMAIN}/log_suggestion",
        vol.Required("suggestion"): dict,
        vol.Optional("scale", default=1.0): scale_float,
        vol.Optional("date"): optional_iso_date_str,
        vol.Optional("person_id"): optional_bounded_text(100),
    }
)
@async_response
async def ws_log_suggestion(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Accept and log an on-demand MealSuggestion in one tap."""

    async def _execute(
        runtime: DomainRuntime, person_rt: PersonRuntimeData
    ) -> dict[str, Any]:
        meal_log = await async_log_suggestion(
            runtime,
            person_rt,
            suggestion=msg["suggestion"],
            scale=float(msg.get("scale", 1.0)),
            log_date=msg.get("date"),
            reason="ws_log_suggestion",
        )
        return {"meal_log": meal_log.model_dump(mode="json")}

    await run_ws_person_command(hass, connection, msg, _execute)


@websocket_command(
    {
        "type": f"{DOMAIN}/swap_plan_meal",
        vol.Required("plan_item_id"): non_empty_text(120),
        vol.Optional("instruction", default=""): bounded_text(500),
        vol.Optional("person_id"): optional_bounded_text(100),
    }
)
@async_response
async def ws_swap_plan_meal(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Swap a planned meal item with an LLM-proposed alternative."""

    async def _execute(
        runtime: DomainRuntime, person_rt: PersonRuntimeData
    ) -> dict[str, Any]:
        item = await async_swap_plan_meal(
            runtime,
            person_rt,
            plan_item_id=str(msg["plan_item_id"]),
            instruction=str(msg.get("instruction") or ""),
            reason="ws_swap_plan_meal",
        )
        return {"plan_item": item.model_dump(mode="json")}

    await run_ws_person_command(hass, connection, msg, _execute)


@websocket_command(
    {
        "type": f"{DOMAIN}/promote_plan_meal",
        vol.Required("plan_item_id"): non_empty_text(120),
        vol.Optional("scale", default=1.0): scale_float,
        vol.Optional("person_id"): optional_bounded_text(100),
    }
)
@async_response
async def ws_promote_plan_meal(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Promote a planned meal item into a confirmed MealLog."""

    async def _execute(
        runtime: DomainRuntime, person_rt: PersonRuntimeData
    ) -> dict[str, Any]:
        meal_log = await async_promote_plan_meal(
            runtime,
            person_rt,
            plan_item_id=str(msg["plan_item_id"]),
            scale=float(msg.get("scale", 1.0)),
            reason="ws_promote_plan_meal",
        )
        return {"meal_log": meal_log.model_dump(mode="json")}

    await run_ws_person_command(hass, connection, msg, _execute)


@websocket_command(
    {
        "type": f"{DOMAIN}/rebalance_today",
        vol.Optional("person_id"): optional_bounded_text(100),
        vol.Optional("date"): optional_iso_date_str,
        vol.Optional("spread_days"): vol.Any(None, spread_days_int),
        vol.Optional("allow_llm_swap", default=True): bool,
    }
)
@async_response
async def ws_rebalance_today(
    hass: HomeAssistant,
    connection: ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Run intraday or multi-day dynamic plan rebalancing."""

    async def _execute(
        runtime: DomainRuntime, person_rt: PersonRuntimeData
    ) -> dict[str, Any]:
        res = await async_rebalance_plan(
            runtime,
            person_rt,
            target_date=msg.get("date"),
            spread_days=msg.get("spread_days"),
            allow_llm_swap=bool(msg.get("allow_llm_swap", True)),
            reason="ws_rebalance_today",
        )
        return {"rebalance": res.model_dump(mode="json")}

    await run_ws_person_command(hass, connection, msg, _execute)


def async_register_commands(hass: HomeAssistant) -> None:
    """Register meal planning, suggestion, and rebalancing WebSocket commands."""
    for cmd in (
        ws_get_plan,
        ws_generate_plan,
        ws_suggest_meal,
        ws_log_suggestion,
        ws_swap_plan_meal,
        ws_promote_plan_meal,
        ws_rebalance_today,
    ):
        websocket_api.async_register_command(hass, cmd)
