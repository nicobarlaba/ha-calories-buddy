"""OpenAI and OpenAI-compatible (llama.cpp, LM Studio, vLLM, OpenRouter, Groq) client."""

from __future__ import annotations

import codecs
import json
import logging
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass, replace
from typing import Any, Literal
from urllib.parse import urlparse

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
DEFAULT_COMPAT_MAX_TOKENS = 4096
_MAX_SSE_CONTENT_CHARS = 256_000
_MAX_COMPAT_PROBE_ATTEMPTS = 8
_TRANSIENT_HTTP_STATUSES = frozenset({429, 500, 502, 503, 529})
_STREAM_ERR_RE = re.compile(r"\bstream(?:ing)?\b")
_FORMAT_INDEX_CACHE: dict[tuple[str, str], int] = {}
_FORMAT_INDEX_CACHE_MAX_SIZE = 128

ThinkingMode = Literal["both", "chat_template_kwargs", "reasoning_effort", "none"]
TokenLimitMode = Literal["max_tokens", "max_completion_tokens", "none"]


@dataclass(frozen=True, slots=True)
class _CompatParamProfile:
    """Cached capability profile for an OpenAI-compatible endpoint + model pair."""

    thinking_mode: ThinkingMode = "both"
    token_limit_mode: TokenLimitMode = "max_tokens"
    stream_enabled: bool = True


_CLOUD_DEFAULT_PROFILE = _CompatParamProfile(
    thinking_mode="none",
    token_limit_mode="none",
    stream_enabled=False,
)
_LOCAL_DEFAULT_PROFILE = _CompatParamProfile(
    thinking_mode="both",
    token_limit_mode="max_tokens",
    stream_enabled=True,
)
_COMPAT_PROFILE_CACHE: dict[tuple[str, str], _CompatParamProfile] = {}


def _record_bounded_cache[V](
    cache: dict[tuple[str, str], V],
    cache_key: tuple[str, str],
    value: V,
) -> None:
    """Record a value in a bounded FIFO cache."""
    if cache_key not in cache and len(cache) >= _FORMAT_INDEX_CACHE_MAX_SIZE:
        oldest_key = next(iter(cache))
        cache.pop(oldest_key, None)
    cache[cache_key] = value


def _record_format_index(cache_key: tuple[str, str], idx: int) -> None:
    """Record the working response_format index in a bounded module-level cache."""
    _record_bounded_cache(_FORMAT_INDEX_CACHE, cache_key, idx)


def _record_compat_profile(
    cache_key: tuple[str, str], profile: _CompatParamProfile
) -> None:
    """Record the working compatibility profile in a bounded module-level cache."""
    _record_bounded_cache(_COMPAT_PROFILE_CACHE, cache_key, profile)


def _is_openai_cloud_endpoint(provider: str, base_url: str) -> bool:
    """Return True for official OpenAI cloud endpoints."""
    if (provider or "").strip().lower() == "openai":
        return True
    host = (urlparse(base_url).hostname or "").strip().lower()
    return host == "openai.com" or host.endswith(".openai.com")


def _is_event_stream_response(resp: aiohttp.ClientResponse) -> bool:
    """Return True when HTTP response headers indicate Server-Sent Events."""
    headers = getattr(resp, "headers", None)
    ct = ""
    if headers is not None:
        ct = str(headers.get("Content-Type") or headers.get("content-type") or "")
    if not ct:
        ct = str(getattr(resp, "content_type", "") or "")
    return "text/event-stream" in ct.lower()


async def _iter_sse_lines(resp: aiohttp.ClientResponse) -> AsyncIterator[str]:
    """Yield decoded SSE lines from an aiohttp response without 64 KiB line caps."""
    content_stream = getattr(resp, "content", None)
    if content_stream is None:
        return
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    buf = ""
    iter_any = getattr(content_stream, "iter_any", None)
    if callable(iter_any):
        async for raw_chunk in iter_any():
            if isinstance(raw_chunk, bytes):
                buf += decoder.decode(raw_chunk, final=False)
            else:
                buf += str(raw_chunk)
            while "\n" in buf:
                line, buf = buf.split("\n", 1)
                yield line.rstrip("\r")
        tail = decoder.decode(b"", final=True)
        if tail:
            buf += tail
        if buf:
            yield buf.rstrip("\r")
        return

    async for raw_line in content_stream:
        if isinstance(raw_line, bytes):
            yield raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
        else:
            yield str(raw_line).rstrip("\r\n")


def _next_compat_state(
    fmt_idx: int,
    num_formats: int,
    profile: _CompatParamProfile,
    error_body: str,
) -> tuple[int, _CompatParamProfile] | None:
    """Choose the next (fmt_idx, profile) state after HTTP 400/422."""
    body_lc = (error_body or "").lower()
    has_ctk = "chat_template_kwargs" in body_lc or "enable_thinking" in body_lc
    has_re = "reasoning_effort" in body_lc

    if has_ctk and has_re and profile.thinking_mode != "none":
        return (fmt_idx, replace(profile, thinking_mode="none"))
    if has_ctk:
        if profile.thinking_mode == "both":
            return (fmt_idx, replace(profile, thinking_mode="reasoning_effort"))
        if profile.thinking_mode == "chat_template_kwargs":
            return (fmt_idx, replace(profile, thinking_mode="none"))
    if has_re:
        if profile.thinking_mode == "both":
            return (fmt_idx, replace(profile, thinking_mode="chat_template_kwargs"))
        if profile.thinking_mode == "reasoning_effort":
            return (fmt_idx, replace(profile, thinking_mode="none"))

    if "max_completion_tokens" in body_lc and profile.token_limit_mode == "max_tokens":
        return (fmt_idx, replace(profile, token_limit_mode="max_completion_tokens"))
    if "max_tokens" in body_lc and profile.token_limit_mode == "max_tokens":
        return (fmt_idx, replace(profile, token_limit_mode="none"))
    if (
        "max_completion_tokens" in body_lc
        and profile.token_limit_mode == "max_completion_tokens"
    ):
        return (fmt_idx, replace(profile, token_limit_mode="none"))

    if _STREAM_ERR_RE.search(body_lc) and profile.stream_enabled:
        return (fmt_idx, replace(profile, stream_enabled=False))

    if any(
        tok in body_lc
        for tok in (
            "response_format",
            "json_schema",
            "json_object",
            "grammar",
            "structured_output",
            "structured output",
        )
    ):
        if fmt_idx + 1 < num_formats:
            return (fmt_idx + 1, profile)

    # Opaque 400/422 fallback ladder
    if profile.thinking_mode != "none":
        return (fmt_idx, replace(profile, thinking_mode="none"))
    if fmt_idx + 1 < num_formats:
        return (fmt_idx + 1, profile)
    if profile.token_limit_mode == "max_tokens":
        return (fmt_idx, replace(profile, token_limit_mode="max_completion_tokens"))
    if profile.token_limit_mode == "max_completion_tokens":
        return (fmt_idx, replace(profile, token_limit_mode="none"))
    if profile.stream_enabled:
        return (fmt_idx, replace(profile, stream_enabled=False))
    return None


class OpenAICompatClient(LLMClient):
    """Async client for OpenAI and OpenAI-compatible HTTP endpoints."""

    def __init__(self, config: LLMConfig, session: aiohttp.ClientSession) -> None:
        super().__init__(config, session)
        base = (config.base_url or DEFAULT_OPENAI_BASE_URL).rstrip("/")
        if not base.endswith("/v1") and "openai.com" in base:
            base = f"{base}/v1"
        self._base_url = base
        self._is_openai_cloud = _is_openai_cloud_endpoint(
            config.provider, self._base_url
        )

    def _headers(self, *, accept_sse: bool = False) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if accept_sse:
            headers["Accept"] = "text/event-stream, application/json"
        if self._config.api_key:
            headers["Authorization"] = f"Bearer {self._config.api_key}"
        return headers

    def _build_payload(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        fmt: dict[str, Any] | None,
        profile: _CompatParamProfile,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self._config.model,
            "temperature": self._config.temperature,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        if fmt is not None:
            payload["response_format"] = fmt
        if profile.token_limit_mode == "max_tokens":
            payload["max_tokens"] = DEFAULT_COMPAT_MAX_TOKENS
        elif profile.token_limit_mode == "max_completion_tokens":
            payload["max_completion_tokens"] = DEFAULT_COMPAT_MAX_TOKENS
        if profile.thinking_mode in ("both", "chat_template_kwargs"):
            payload["chat_template_kwargs"] = {"enable_thinking": False}
        if profile.thinking_mode in ("both", "reasoning_effort"):
            payload["reasoning_effort"] = "none"
        if profile.stream_enabled:
            payload["stream"] = True
        return payload

    async def _read_sse_completion(
        self, resp: aiohttp.ClientResponse
    ) -> tuple[str, str | None, bool]:
        """Reassemble SSE chat completion deltas and detect truncation or mid-stream errors."""
        content_parts: list[str] = []
        total_chars = 0
        finish_reason: str | None = None
        saw_choice = False
        saw_reasoning = False
        data_lines: list[str] = []
        done = False

        def _flush_event() -> bool:
            nonlocal total_chars, finish_reason, saw_choice, saw_reasoning
            if not data_lines:
                return False
            raw_data = "\n".join(data_lines).strip()
            data_lines.clear()
            if not raw_data:
                return False
            if raw_data == "[DONE]":
                return True
            try:
                chunk = json.loads(raw_data)
            except ValueError as exc:
                raise LLMConnectionError(
                    "Invalid JSON chunk in OpenAI-compatible SSE stream"
                ) from exc

            if isinstance(chunk, dict) and chunk.get("error"):
                err_obj = chunk["error"]
                err_msg = (
                    str(err_obj.get("message") or err_obj)
                    if isinstance(err_obj, dict)
                    else str(err_obj)
                )
                err_code = err_obj.get("code") if isinstance(err_obj, dict) else None
                numeric_code: int | None = None
                if isinstance(err_code, int) and not isinstance(err_code, bool):
                    numeric_code = err_code
                elif isinstance(err_code, str) and err_code.isdigit():
                    numeric_code = int(err_code)
                if numeric_code in _TRANSIENT_HTTP_STATUSES:
                    raise LLMTransientError(
                        f"OpenAI-compatible stream error ({numeric_code}): {err_msg[:200]}"
                    )
                raise LLMConnectionError(
                    f"OpenAI-compatible stream error: {err_msg[:200]}"
                )

            choices = chunk.get("choices") or [] if isinstance(chunk, dict) else []
            if not choices:
                return False
            saw_choice = True
            first = choices[0] if isinstance(choices[0], dict) else {}
            fr = first.get("finish_reason")
            if isinstance(fr, str) and fr:
                finish_reason = fr
            delta = first.get("delta") or first.get("message") or {}
            if isinstance(delta, dict):
                if delta.get("reasoning_content") or delta.get("reasoning"):
                    saw_reasoning = True
                piece = delta.get("content")
                if isinstance(piece, str) and piece:
                    total_chars += len(piece)
                    if total_chars > _MAX_SSE_CONTENT_CHARS:
                        raise LLMConnectionError(
                            "OpenAI-compatible SSE stream exceeded max content size"
                        )
                    content_parts.append(piece)
            return False

        async for line in _iter_sse_lines(resp):
            if not line:
                if _flush_event():
                    done = True
                    break
                continue
            if line.startswith(":"):
                continue
            if line.startswith("data:"):
                val = line[5:]
                if val.startswith(" "):
                    val = val[1:]
                if data_lines:
                    joined = "\n".join(data_lines).strip()
                    if joined == "[DONE]":
                        if _flush_event():
                            done = True
                            break
                    else:
                        try:
                            json.loads(joined)
                        except ValueError:
                            pass
                        else:
                            if _flush_event():
                                done = True
                                break
                data_lines.append(val)

        if not done and data_lines:
            _flush_event()

        if not saw_choice:
            raise LLMConnectionError("Empty choices returned by LLM endpoint")

        return "".join(content_parts), finish_reason, saw_reasoning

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
        fmt_idx = _FORMAT_INDEX_CACHE.get(cache_key, 0)
        if not 0 <= fmt_idx < len(response_formats):
            fmt_idx = 0

        default_profile = (
            _CLOUD_DEFAULT_PROFILE if self._is_openai_cloud else _LOCAL_DEFAULT_PROFILE
        )
        profile = _COMPAT_PROFILE_CACHE.get(cache_key, default_profile)

        url = f"{self._base_url}/chat/completions"
        visited: set[tuple[int, _CompatParamProfile]] = set()
        for _attempt in range(_MAX_COMPAT_PROBE_ATTEMPTS):
            state = (fmt_idx, profile)
            if state in visited:
                break
            visited.add(state)

            fmt = response_formats[fmt_idx]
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

            payload = self._build_payload(
                system_prompt=effective_system_prompt,
                user_prompt=user_prompt,
                fmt=fmt,
                profile=profile,
            )

            try:
                async with self._session.post(
                    url,
                    json=payload,
                    headers=self._headers(accept_sse=profile.stream_enabled),
                    timeout=self._aiohttp_timeout(),
                ) as resp:
                    if resp.status in (400, 422):
                        body = await resp.text()
                        next_state = _next_compat_state(
                            fmt_idx, len(response_formats), profile, body
                        )
                        if next_state is not None and next_state not in visited:
                            next_fmt_idx, next_profile = next_state
                            log_event(
                                _LOGGER,
                                logging.DEBUG,
                                "openai_compat_fallback_params",
                                status=resp.status,
                                fmt_idx=next_fmt_idx,
                                thinking_mode=next_profile.thinking_mode,
                                limit_mode=next_profile.token_limit_mode,
                                stream_enabled=next_profile.stream_enabled,
                            )
                            fmt_idx, profile = next_fmt_idx, next_profile
                            continue
                        raise LLMConnectionError(
                            f"OpenAI-compatible endpoint returned HTTP {resp.status}: {body[:200]}"
                        )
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

                    is_sse = _is_event_stream_response(resp)
                    if is_sse:
                        content, finish_reason, saw_reasoning = (
                            await self._read_sse_completion(resp)
                        )
                    else:
                        data = await resp.json()
                        choices = data.get("choices") or []
                        if not choices:
                            raise LLMConnectionError(
                                "Empty choices returned by LLM endpoint"
                            )
                        first_choice = (
                            choices[0] if isinstance(choices[0], dict) else {}
                        )
                        message = first_choice.get("message") or {}
                        raw_content = (
                            message.get("content")
                            if isinstance(message, dict)
                            else None
                        )
                        content = raw_content if isinstance(raw_content, str) else ""
                        fr = first_choice.get("finish_reason")
                        finish_reason = fr if isinstance(fr, str) and fr else None
                        saw_reasoning = bool(
                            isinstance(message, dict)
                            and (
                                message.get("reasoning_content")
                                or message.get("reasoning")
                            )
                        )

                    _record_format_index(cache_key, fmt_idx)
                    if not self._is_openai_cloud or profile != default_profile:
                        _record_compat_profile(cache_key, profile)

                    if finish_reason == "length":
                        log_event(
                            _LOGGER,
                            logging.WARNING,
                            "openai_compat_output_truncated",
                            model=self._config.model,
                            streamed=is_sse,
                            has_content=bool(content.strip()),
                            saw_reasoning=saw_reasoning,
                        )
                        raise LLMConnectionError(
                            "OpenAI-compatible response truncated at max_tokens"
                        )

                    if not content.strip() and saw_reasoning:
                        log_event(
                            _LOGGER,
                            logging.WARNING,
                            "openai_compat_reasoning_only_response",
                            model=self._config.model,
                        )
                        return ""

                    return content
            except TimeoutError as exc:
                raise LLMConnectionError(
                    f"OpenAI-compatible request timed out after {int(self._config.timeout_s)}s; "
                    "increase LLM timeout or use a faster model"
                ) from exc
            except aiohttp.ClientError as exc:
                raise LLMConnectionError(
                    f"Connection failed to OpenAI-compatible endpoint: {type(exc).__name__}"
                ) from exc

        raise LLMConnectionError(
            "OpenAI-compatible endpoint rejected all parameter combinations"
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
