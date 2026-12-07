"""Abstract LLM client with structured JSON output enforcement and repair retries."""

from __future__ import annotations

import asyncio
import logging
import math
import random
import re
import time
from abc import ABC, abstractmethod
from collections.abc import Mapping
from contextvars import ContextVar
from typing import TypeVar

import aiohttp
from pydantic import BaseModel, ValidationError

from custom_components.ha_calories_buddy.core.logging import get_logger, log_event
from custom_components.ha_calories_buddy.core.models import LLMConfig

_LOGGER = get_logger(__name__)
T = TypeVar("T", bound=BaseModel)

_MAX_RETRY_AFTER_S = 15.0
_MAX_TRANSIENT_BACKOFF_S = 8.0
_MAX_TRANSIENT_JITTER_S = 0.25
_CURRENT_DEADLINE: ContextVar[float | None] = ContextVar(
    "ha_calories_buddy_llm_deadline", default=None
)


class LLMError(Exception):
    """Base error for LLM client failures."""


class LLMConnectionError(LLMError):
    """Raised when the LLM endpoint is unreachable or returns a server/auth error."""


class LLMTransientError(LLMConnectionError):
    """Raised on transient HTTP 429/5xx responses eligible for bounded backoff retry."""

    def __init__(self, message: str, retry_after_s: float | None = None) -> None:
        super().__init__(message)
        self.retry_after_s = retry_after_s


class LLMSchemaValidationError(LLMError):
    """Raised when the LLM fails to produce valid JSON matching the schema after retries."""


def parse_retry_after(header_val: str | None) -> float | None:
    """Safely parse numeric Retry-After seconds, clamped to <= 15.0."""
    if header_val is None:
        return None
    raw = header_val.strip()
    if not raw:
        return None
    try:
        seconds = float(raw)
    except ValueError:
        return None
    if not math.isfinite(seconds) or seconds < 0.0:
        return None
    return min(seconds, _MAX_RETRY_AFTER_S)


def extract_retry_after(resp: aiohttp.ClientResponse) -> float | None:
    """Safely extract and parse Retry-After from an HTTP response."""
    headers: Mapping[str, str] | None = getattr(resp, "headers", None)
    if headers is None:
        return None
    return parse_retry_after(headers.get("Retry-After"))


_MAX_VALIDATION_ERRORS_SHOWN = 8


def format_validation_error(exc: ValidationError | ValueError) -> str:
    """Format Pydantic/JSON validation errors compactly without URLs or input dumps."""
    if isinstance(exc, ValidationError):
        raw_errors = exc.errors(include_url=False, include_input=False)
        if raw_errors:
            lines: list[str] = []
            for err in raw_errors[:_MAX_VALIDATION_ERRORS_SHOWN]:
                loc_parts = err.get("loc", ())
                loc = ".".join(str(part) for part in loc_parts) if loc_parts else "root"
                msg = str(err.get("msg", "invalid value"))
                lines.append(f"{loc}: {msg}")
            remaining = len(raw_errors) - _MAX_VALIDATION_ERRORS_SHOWN
            if remaining > 0:
                lines.append(f"... (+{remaining} more validation errors)")
            return "\n".join(lines)
    return str(exc)[:400]


_THINK_BLOCK_RE = re.compile(r"<think\b[^>]*>[\s\S]*?</think>", re.IGNORECASE)
_STRAY_CLOSE_THINK_RE = re.compile(r"^[\s\S]*</think>", re.IGNORECASE)
_UNCLOSED_LEADING_THINK_RE = re.compile(
    r"^\s*<think\b[^>]*>[\s\S]*$", re.IGNORECASE
)


def strip_markdown_json_fences(raw: str) -> str:
    """Extract clean JSON text even if wrapped in think blocks, markdown fences, or prose."""
    text = raw.strip()
    text = _THINK_BLOCK_RE.sub("", text).strip()
    if (
        not text.startswith("{")
        and not text.startswith("[")
        and "</think>" in text.lower()
    ):
        text = _STRAY_CLOSE_THINK_RE.sub("", text).strip()
    text = _UNCLOSED_LEADING_THINK_RE.sub("", text).strip()

    fence_match = re.search(r"```(?:json)?\s*([\s\S]*?)```", text, re.IGNORECASE)
    if fence_match:
        text = fence_match.group(1).strip()

    if not text.startswith("{") and not text.startswith("["):
        start_obj = text.find("{")
        end_obj = text.rfind("}")
        if start_obj != -1 and end_obj > start_obj:
            text = text[start_obj : end_obj + 1]
    return text


class LLMClient(ABC):
    """Base async LLM client with deterministic schema validation & repair loop."""

    _transient_backoff_base_s: float = 0.5
    _max_transient_retries: int = 2

    def __init__(self, config: LLMConfig, session: aiohttp.ClientSession) -> None:
        self._config = config
        self._session = session
        self._timeout = aiohttp.ClientTimeout(total=config.timeout_s)

    @property
    def config(self) -> LLMConfig:
        """Return active LLM configuration."""
        return self._config

    def _total_budget_s(self) -> float:
        """Return total wall-clock budget across all retries for one structured call."""
        return max(self._config.timeout_s * 1.5, self._config.timeout_s + 30.0)

    def _request_timeout_s(self) -> float:
        """Return effective per-request timeout bounded by the active wall-clock deadline."""
        active_deadline = _CURRENT_DEADLINE.get()
        if active_deadline is None:
            return self._config.timeout_s
        remaining = active_deadline - time.monotonic()
        if remaining <= 0.0:
            raise LLMConnectionError(
                f"LLM request exceeded total wall-clock budget ({self._total_budget_s():.1f}s)"
            )
        return min(self._config.timeout_s, remaining)

    def _aiohttp_timeout(self) -> aiohttp.ClientTimeout:
        """Return an aiohttp timeout bounded by the active wall-clock deadline."""
        return aiohttp.ClientTimeout(total=self._request_timeout_s())

    async def _call_with_transient_retries(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_model: type[BaseModel],
        deadline: float,
    ) -> str:
        """Execute one completion call with bounded exponential backoff on transient errors."""
        for transient_attempt in range(self._max_transient_retries + 1):
            try:
                return await self._raw_structured_completion(
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    response_model=response_model,
                )
            except LLMTransientError as exc:
                if transient_attempt >= self._max_transient_retries:
                    raise
                remaining = deadline - time.monotonic()
                if remaining <= 0.0:
                    raise
                base_delay = (
                    exc.retry_after_s
                    if exc.retry_after_s is not None
                    else self._transient_backoff_base_s * (2**transient_attempt)
                )
                jitter = (
                    random.uniform(0.0, _MAX_TRANSIENT_JITTER_S)
                    if self._transient_backoff_base_s > 0.0
                    else 0.0
                )
                delay_s = min(base_delay, _MAX_TRANSIENT_BACKOFF_S) + jitter
                if delay_s >= remaining:
                    raise
                log_event(
                    _LOGGER,
                    logging.WARNING,
                    "llm_transient_retry",
                    provider=self._config.provider,
                    attempt=transient_attempt + 1,
                    delay_s=round(delay_s, 3),
                )
                await asyncio.sleep(delay_s)

        raise LLMConnectionError("Transient retry loop exhausted unexpectedly")

    async def generate_structured(
        self,
        system_prompt: str,
        user_prompt: str,
        response_model: type[T],
    ) -> T:
        """Request structured JSON output and validate against a Pydantic model.

        Automatically retries with exact validation error feedback if a local
        or cloud model emits malformed JSON, and applies bounded backoff on
        transient HTTP 429/5xx errors within a total wall-clock budget.
        """
        current_user_prompt = user_prompt
        last_error: Exception | None = None
        total_budget_s = self._total_budget_s()
        deadline = time.monotonic() + total_budget_s
        token = _CURRENT_DEADLINE.set(deadline)

        try:
            for attempt in range(self._config.max_retries + 1):
                if attempt > 0 and time.monotonic() >= deadline:
                    raise LLMConnectionError(
                        f"LLM request exceeded total wall-clock budget ({total_budget_s:.1f}s)"
                    )
                raw_text = await self._call_with_transient_retries(
                    system_prompt=system_prompt,
                    user_prompt=current_user_prompt,
                    response_model=response_model,
                    deadline=deadline,
                )
                cleaned = strip_markdown_json_fences(raw_text)
                try:
                    return response_model.model_validate_json(cleaned)
                except (ValidationError, ValueError) as exc:
                    last_error = exc
                    error_summary = format_validation_error(exc)
                    log_event(
                        _LOGGER,
                        logging.WARNING,
                        "llm_schema_validation_retry",
                        provider=self._config.provider,
                        attempt=attempt + 1,
                    )
                    current_user_prompt = (
                        f"{user_prompt}\n\n"
                        f"Your previous JSON output failed validation with error:\n{error_summary}\n"
                        "Return ONLY valid JSON strictly matching the required schema."
                    )

            last_summary = (
                format_validation_error(last_error)
                if isinstance(last_error, (ValidationError, ValueError))
                else str(last_error)
            )
            raise LLMSchemaValidationError(
                f"Model failed schema validation after {self._config.max_retries + 1} attempts: {last_summary}"
            )
        finally:
            _CURRENT_DEADLINE.reset(token)

    @abstractmethod
    async def _raw_structured_completion(
        self,
        system_prompt: str,
        user_prompt: str,
        response_model: type[BaseModel],
    ) -> str:
        """Execute provider-specific structured completion returning raw JSON text."""

    @abstractmethod
    async def health_check(self) -> bool:
        """Check whether the provider endpoint and credentials are reachable."""
