"""OpenAI and OpenAI-compatible (LM Studio, OpenRouter, vLLM, Groq) client."""

from __future__ import annotations

import json
import logging
from typing import Any

import aiohttp
from pydantic import BaseModel

from custom_components.ha_calories_buddy.core.llm.base import (
    LLMClient,
    LLMConnectionError,
    LLMTransientError,
    extract_retry_after,
)
from custom_components.ha_calories_buddy.core.logging import get_logger, log_event
from custom_components.ha_calories_buddy.core.models import LLMConfig

_LOGGER = get_logger(__name__)
DEFAULT_OPENAI_BASE_URL = "https://api.openai.com/v1"
_TRANSIENT_HTTP_STATUSES = frozenset({429, 500, 502, 503, 529})
_FORMAT_INDEX_CACHE: dict[tuple[str, str], int] = {}
_FORMAT_INDEX_CACHE_MAX_SIZE = 128


def _record_format_index(cache_key: tuple[str, str], idx: int) -> None:
    """Record the working response_format index in a bounded module-level cache."""
    if (
        cache_key not in _FORMAT_INDEX_CACHE
        and len(_FORMAT_INDEX_CACHE) >= _FORMAT_INDEX_CACHE_MAX_SIZE
    ):
        oldest_key = next(iter(_FORMAT_INDEX_CACHE))
        _FORMAT_INDEX_CACHE.pop(oldest_key, None)
    _FORMAT_INDEX_CACHE[cache_key] = idx


class OpenAICompatClient(LLMClient):
    """Async client for OpenAI and OpenAI-compatible HTTP endpoints."""

    def __init__(self, config: LLMConfig, session: aiohttp.ClientSession) -> None:
        super().__init__(config, session)
        base = (config.base_url or DEFAULT_OPENAI_BASE_URL).rstrip("/")
        if not base.endswith("/v1") and "openai.com" in base:
            base = f"{base}/v1"
        self._base_url = base

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self._config.api_key:
            headers["Authorization"] = f"Bearer {self._config.api_key}"
        return headers

    async def _raw_structured_completion(
        self,
        system_prompt: str,
        user_prompt: str,
        response_model: type[BaseModel],
    ) -> str:
        schema = response_model.model_json_schema()
        schema_prompt: str | None = None

        # Try json_schema first, then fallback to json_object, then plain text if local endpoint rejects both
        response_formats: list[dict[str, Any] | None] = [
            {
                "type": "json_schema",
                "json_schema": {
                    "name": response_model.__name__,
                    "strict": False,
                    "schema": schema,
                },
            },
            {"type": "json_object"},
            None,
        ]

        cache_key = (self._base_url, self._config.model)
        start_idx = _FORMAT_INDEX_CACHE.get(cache_key, 0)
        if not 0 <= start_idx < len(response_formats):
            start_idx = 0

        url = f"{self._base_url}/chat/completions"
        last_status = 0
        for idx in range(start_idx, len(response_formats)):
            fmt = response_formats[idx]
            if fmt is not None and fmt.get("type") == "json_schema":
                effective_system_prompt = system_prompt
            else:
                if schema_prompt is None:
                    schema_prompt = (
                        f"{system_prompt}\n\n"
                        f"Respond ONLY with valid JSON conforming to this JSON Schema:\n"
                        f"{json.dumps(schema)}"
                    )
                effective_system_prompt = schema_prompt

            payload: dict[str, Any] = {
                "model": self._config.model,
                "temperature": self._config.temperature,
                "messages": [
                    {"role": "system", "content": effective_system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
            }
            if fmt is not None:
                payload["response_format"] = fmt

            try:
                async with self._session.post(
                    url,
                    json=payload,
                    headers=self._headers(),
                    timeout=self._aiohttp_timeout(),
                ) as resp:
                    last_status = resp.status
                    if resp.status in (400, 422) and fmt is not None:
                        log_event(
                            _LOGGER,
                            logging.DEBUG,
                            "openai_compat_fallback_response_format",
                            status=resp.status,
                        )
                        continue
                    if resp.status in _TRANSIENT_HTTP_STATUSES:
                        body = await resp.text()
                        raise LLMTransientError(
                            f"OpenAI-compatible endpoint returned HTTP {resp.status}: {body[:200]}",
                            retry_after_s=extract_retry_after(resp),
                        )
                    if resp.status >= 400:
                        body = await resp.text()
                        raise LLMConnectionError(
                            f"OpenAI-compatible endpoint returned HTTP {resp.status}: {body[:200]}"
                        )
                    data = await resp.json()
                    choices = data.get("choices") or []
                    if not choices:
                        raise LLMConnectionError("Empty choices returned by LLM endpoint")
                    content = choices[0].get("message", {}).get("content", "")
                    _record_format_index(cache_key, idx)
                    return str(content)
            except (TimeoutError, aiohttp.ClientError) as exc:
                raise LLMConnectionError(
                    f"Connection failed to OpenAI-compatible endpoint: {type(exc).__name__}"
                ) from exc

        raise LLMConnectionError(
            f"OpenAI-compatible endpoint rejected all response formats (HTTP {last_status})"
        )

    async def health_check(self) -> bool:
        """Verify reachability via GET /models."""
        url = f"{self._base_url}/models"
        try:
            async with self._session.get(
                url,
                headers=self._headers(),
                timeout=self._timeout,
            ) as resp:
                return bool(resp.status == 200)
        except (TimeoutError, aiohttp.ClientError):
            return False
