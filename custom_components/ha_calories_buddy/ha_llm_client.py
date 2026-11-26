"""LLMClient adapter backed by Home Assistant's native ai_task.generate_data service."""

from __future__ import annotations

import asyncio
import json
import logging
from functools import lru_cache
from typing import Any

import aiohttp
import probatio as vol
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from pydantic import BaseModel

from custom_components.ha_calories_buddy.core.llm.base import (
    LLMClient,
    LLMConnectionError,
)
from custom_components.ha_calories_buddy.core.logging import get_logger, log_event
from custom_components.ha_calories_buddy.core.models import LLMConfig

_LOGGER = get_logger(__name__)
INVALID_ENTITY_STATES = frozenset({"unavailable"})


@lru_cache(maxsize=32)
def _compact_schema_json(response_model: type[BaseModel]) -> str:
    """Return a compact, cached JSON Schema string for a Pydantic response model."""
    return json.dumps(
        response_model.model_json_schema(),
        ensure_ascii=False,
        separators=(",", ":"),
    )


class HAAITaskLLMClient(LLMClient):
    """Execute structured JSON completions via HA's configured ai_task.* entity."""

    def __init__(
        self,
        hass: HomeAssistant,
        config: LLMConfig,
        session: aiohttp.ClientSession,
    ) -> None:
        super().__init__(config, session)
        self._hass = hass
        self._entity_id = (config.ai_task_entity or "").strip() or None

    async def _raw_structured_completion(
        self,
        system_prompt: str,
        user_prompt: str,
        response_model: type[BaseModel],
    ) -> str:
        if not self._hass.services.has_service("ai_task", "generate_data"):
            raise LLMConnectionError(
                "Home Assistant ai_task.generate_data service is not available"
            )

        schema_json = _compact_schema_json(response_model)
        instructions = (
            f"{system_prompt}\n\n"
            "Return ONLY a single raw JSON object (no markdown fences, no prose) "
            f"strictly matching this JSON Schema:\n{schema_json}\n\n"
            f"Input:\n{user_prompt}"
        )
        service_data: dict[str, Any] = {
            "task_name": f"ha_calories_buddy_{response_model.__name__}",
            "instructions": instructions,
        }
        if self._entity_id:
            service_data["entity_id"] = self._entity_id

        timeout_s = self._request_timeout_s()
        try:
            async with asyncio.timeout(timeout_s):
                response = await self._hass.services.async_call(
                    "ai_task",
                    "generate_data",
                    service_data,
                    blocking=True,
                    return_response=True,
                )
        except (
            HomeAssistantError,
            TimeoutError,
            vol.Invalid,
            ValueError,
            RuntimeError,
        ) as exc:
            log_event(
                _LOGGER,
                logging.WARNING,
                "ha_ai_task_call_failed",
                error_type=type(exc).__name__,
            )
            raise LLMConnectionError(f"HA AI Task failed: {exc}") from exc

        if not isinstance(response, dict) or "data" not in response:
            raise LLMConnectionError("HA AI Task returned empty response")

        data_val = response["data"]
        if isinstance(data_val, (dict, list)):
            return json.dumps(data_val, ensure_ascii=False)
        return str(data_val)

    async def health_check(self) -> bool:
        """Verify ai_task.generate_data exists and target entity is usable."""
        if not self._hass.services.has_service("ai_task", "generate_data"):
            return False
        if self._entity_id:
            state = self._hass.states.get(self._entity_id)
            if state is None:
                return False
            return str(state.state).strip().lower() not in INVALID_ENTITY_STATES
        all_tasks = self._hass.states.async_all("ai_task")
        if all_tasks:
            return any(
                str(st.state).strip().lower() not in INVALID_ENTITY_STATES
                for st in all_tasks
            )
        return True
