"""Low-cardinality structured logging helpers for ha-calories-buddy core."""

from __future__ import annotations

import logging
from typing import Any

_REDACTED_KEY_FRAGMENTS: tuple[str, ...] = (
    "api_key",
    "secret",
    "token",
    "password",
    "authorization",
)

_RESERVED_LOG_RECORD_KEYS: frozenset[str] = frozenset(
    {
        "args",
        "asctime",
        "created",
        "exc_info",
        "exc_text",
        "filename",
        "funcName",
        "levelname",
        "levelno",
        "lineno",
        "message",
        "module",
        "msecs",
        "msg",
        "name",
        "pathname",
        "process",
        "processName",
        "relativeCreated",
        "stack_info",
        "structured",
        "taskName",
        "thread",
        "threadName",
    }
    | set(logging.LogRecord("", 0, "", 0, "", (), None).__dict__.keys())
)


def _is_redacted_key(key: str) -> bool:
    """Return True if a structured log field name looks like a secret/credential."""
    lowered = key.lower()
    return any(fragment in lowered for fragment in _REDACTED_KEY_FRAGMENTS)


def get_logger(name: str) -> logging.Logger:
    """Return a standard logger namespaced under ha_calories_buddy."""
    return logging.getLogger(name)


def log_event(
    logger: logging.Logger,
    level: int,
    event: str,
    **fields: Any,
) -> None:
    """Emit a low-cardinality structured log event using `extra` fields.

    Dynamic values must always be passed via keyword arguments (stored in `extra`)
    and never interpolated into the message string. Sensitive keys (such as
    `api_key`, `secret`, `token`, `password`, and `authorization`) are stripped
    defensively, and reserved `logging.LogRecord` attribute names are preserved
    inside `extra["structured"]` without colliding at the top level of `extra`.
    """
    safe_fields = {k: v for k, v in fields.items() if not _is_redacted_key(k)}
    extra: dict[str, Any] = {
        k: v for k, v in safe_fields.items() if k not in _RESERVED_LOG_RECORD_KEYS
    }
    extra["structured"] = safe_fields
    logger.log(level, event, extra=extra)
