"""Shared strict probatio validators for WebSocket, Services, and Assist tools."""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from datetime import date
from typing import Any

import probatio as vol

_PREP_STATES = ("raw", "cooked", "ready_to_eat", "unspecified")
_PREFERENCE_SCOPES = ("global", "person")
_PREFERENCE_STANCES = (
    "allergy",
    "intolerance",
    "blacklist",
    "dislike",
    "like",
    "love",
    "preferred_brand",
)
_FEEDBACK_RATINGS = ("like", "dislike", "never_suggest")
_BUDGET_MODES = ("auto", "remaining", "slot")
_FOOD_SCOPES = ("global", "person")
_FOOD_SEARCH_SORTS = ("relevance", "name_asc", "kcal_asc", "kcal_desc", "protein_desc")
_WORKOUT_ACTIVITY_TYPES = (
    "strength",
    "cardio",
    "hiit",
    "cycling",
    "running",
    "swimming",
    "yoga",
    "sports",
    "other",
)


def _coerce_finite_float(value: Any, *, field_label: str = "number") -> float:
    if isinstance(value, bool):
        raise vol.Invalid(f"Expected {field_label}, got boolean")
    try:
        num = float(value)
    except (TypeError, ValueError) as exc:
        raise vol.Invalid(f"Expected finite {field_label}") from exc
    if not math.isfinite(num):
        raise vol.Invalid(f"Expected finite {field_label}")
    return num


def _coerce_strict_int(value: Any, *, field_label: str = "integer") -> int:
    if isinstance(value, bool):
        raise vol.Invalid(f"Expected {field_label}, got boolean")
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value) or not value.is_integer():
            raise vol.Invalid(f"Expected {field_label}")
        return int(value)
    if isinstance(value, str):
        stripped = value.strip()
        try:
            return int(stripped)
        except ValueError as exc:
            raise vol.Invalid(f"Expected {field_label}") from exc
    raise vol.Invalid(f"Expected {field_label}")


def iso_date_str(value: Any) -> str:
    """Validate a strict YYYY-MM-DD ISO calendar date string."""
    if not isinstance(value, str):
        raise vol.Invalid("Expected ISO date string (YYYY-MM-DD)")
    cleaned = value.strip()
    if len(cleaned) != 10:
        raise vol.Invalid("Expected ISO date string (YYYY-MM-DD)")
    try:
        parsed = date.fromisoformat(cleaned)
    except ValueError as exc:
        raise vol.Invalid("Invalid ISO date string (YYYY-MM-DD)") from exc
    return parsed.isoformat()


def optional_iso_date_str(value: Any) -> str | None:
    """Validate an optional YYYY-MM-DD ISO date string (None or empty -> None)."""
    if value is None:
        return None
    if isinstance(value, str) and not value.strip():
        return None
    return iso_date_str(value)


def hhmm_time_str(value: Any) -> str:
    """Validate an HH:MM 24-hour clock string."""
    if not isinstance(value, str):
        raise vol.Invalid("Expected HH:MM time string")
    cleaned = value.strip()
    parts = cleaned.split(":")
    if len(parts) != 2:
        raise vol.Invalid("Expected HH:MM time string")
    try:
        hour = int(parts[0])
        minute = int(parts[1])
    except ValueError as exc:
        raise vol.Invalid("Expected HH:MM time string") from exc
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise vol.Invalid("Time must be between 00:00 and 23:59")
    return f"{hour:02d}:{minute:02d}"


def non_empty_text(max_len: int = 500) -> Callable[[Any], str]:
    """Return a validator requiring a non-empty stripped string up to max_len chars."""

    def _validate(value: Any) -> str:
        if not isinstance(value, str):
            raise vol.Invalid("Expected string value")
        cleaned = value.strip()
        if not cleaned:
            raise vol.Invalid("Value must not be empty")
        if len(cleaned) > max_len:
            raise vol.Invalid(f"Value exceeds maximum length of {max_len} characters")
        return cleaned

    return _validate


def bounded_text(max_len: int = 1000) -> Callable[[Any], str]:
    """Return a validator accepting a stripped string (possibly empty) up to max_len chars."""

    def _validate(value: Any) -> str:
        if value is None:
            return ""
        if not isinstance(value, str):
            raise vol.Invalid("Expected string value")
        cleaned = value.strip()
        if len(cleaned) > max_len:
            raise vol.Invalid(f"Value exceeds maximum length of {max_len} characters")
        return cleaned

    return _validate


def optional_bounded_text(max_len: int = 500) -> Callable[[Any], str | None]:
    """Return a validator accepting None or a stripped string up to max_len chars."""

    def _validate(value: Any) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise vol.Invalid("Expected string value or None")
        cleaned = value.strip()
        if not cleaned:
            return None
        if len(cleaned) > max_len:
            raise vol.Invalid(f"Value exceeds maximum length of {max_len} characters")
        return cleaned

    return _validate


def positive_float(max_val: float = 100000.0) -> Callable[[Any], float]:
    """Return a validator requiring a strictly positive finite float <= max_val."""

    def _validate(value: Any) -> float:
        num = _coerce_finite_float(value)
        if num <= 0.0:
            raise vol.Invalid("Value must be greater than zero")
        if num > max_val:
            raise vol.Invalid(f"Value must be at most {max_val}")
        return num

    return _validate


def optional_positive_float(
    max_val: float = 100000.0,
) -> Callable[[Any], float | None]:
    """Return a validator accepting None/empty or a strictly positive finite float."""
    validator = positive_float(max_val=max_val)

    def _validate(value: Any) -> float | None:
        if value is None or (isinstance(value, str) and not value.strip()):
            return None
        return validator(value)

    return _validate


def non_negative_float(max_val: float = 100000.0) -> Callable[[Any], float]:
    """Return a validator requiring a non-negative finite float <= max_val."""

    def _validate(value: Any) -> float:
        num = _coerce_finite_float(value)
        if num < 0.0:
            raise vol.Invalid("Value must be non-negative")
        if num > max_val:
            raise vol.Invalid(f"Value must be at most {max_val}")
        return num

    return _validate


def optional_non_negative_float(
    max_val: float = 100000.0,
) -> Callable[[Any], float | None]:
    """Return a validator accepting None/empty or a non-negative finite float."""
    validator = non_negative_float(max_val=max_val)

    def _validate(value: Any) -> float | None:
        if value is None or (isinstance(value, str) and not value.strip()):
            return None
        return validator(value)

    return _validate


def bounded_float(min_val: float, max_val: float) -> Callable[[Any], float]:
    """Return a validator requiring a finite float within [min_val, max_val]."""

    def _validate(value: Any) -> float:
        num = _coerce_finite_float(value)
        if num < min_val or num > max_val:
            raise vol.Invalid(f"Value must be between {min_val} and {max_val}")
        return num

    return _validate


def bounded_int(min_val: int, max_val: int) -> Callable[[Any], int]:
    """Return a validator requiring an integer within [min_val, max_val]."""

    def _validate(value: Any) -> int:
        num = _coerce_strict_int(value)
        if num < min_val or num > max_val:
            raise vol.Invalid(f"Value must be between {min_val} and {max_val}")
        return num

    return _validate


def enum_value(
    allowed: Sequence[str],
    *,
    case_insensitive: bool = True,
) -> Callable[[Any], str]:
    """Return a validator restricting a string to an explicit set of allowed values."""
    allowed_tuple = tuple(allowed)
    lookup = (
        {item.lower(): item for item in allowed_tuple}
        if case_insensitive
        else {item: item for item in allowed_tuple}
    )

    def _validate(value: Any) -> str:
        if not isinstance(value, str):
            raise vol.Invalid(f"Expected one of: {', '.join(allowed_tuple)}")
        cleaned = value.strip()
        key = cleaned.lower() if case_insensitive else cleaned
        if key not in lookup:
            raise vol.Invalid(f"Expected one of: {', '.join(allowed_tuple)}")
        return lookup[key]

    return _validate


def custom_portions_map(value: Any) -> dict[str, float]:
    """Validate a mapping of custom unit names to positive gram weights."""
    if not isinstance(value, dict):
        raise vol.Invalid("custom_portions must be a mapping of unit -> grams")
    if len(value) > 30:
        raise vol.Invalid("custom_portions supports at most 30 unit entries")
    cleaned: dict[str, float] = {}
    for raw_key, raw_grams in value.items():
        if not isinstance(raw_key, str):
            raise vol.Invalid("Portion unit name must be a string")
        unit_key = raw_key.strip().lower()
        if not unit_key or len(unit_key) > 40:
            raise vol.Invalid("Portion unit name must be 1-40 characters")
        grams = _coerce_finite_float(raw_grams, field_label="portion grams")
        if grams <= 0.0 or grams > 10000.0:
            raise vol.Invalid("Portion grams must be between 0 and 10000")
        cleaned[unit_key] = round(grams, 2)
    return cleaned


def optional_custom_portions_map(value: Any) -> dict[str, float] | None:
    """Validate an optional custom_portions mapping."""
    if value is None:
        return None
    return custom_portions_map(value)


prep_state_str = enum_value(_PREP_STATES)


def optional_prep_state_str(value: Any) -> str | None:
    """Validate an optional preparation state enum string."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    return prep_state_str(value)


spread_days_int = bounded_int(2, 4)
num_days_int = bounded_int(1, 7)
count_int = bounded_int(1, 3)
weekday_int = bounded_int(0, 6)
duration_min_int = bounded_int(5, 480)
weight_kg_float = bounded_float(20.0, 350.0)
scale_float = bounded_float(0.1, 5.0)
yield_factor_float = bounded_float(0.1, 10.0)
limit_int = bounded_int(1, 100)
offset_int = bounded_int(0, 100000)
trends_days_int = bounded_int(1, 365)
max_cook_minutes_int = bounded_int(1, 480)

preference_scope_str = enum_value(_PREFERENCE_SCOPES)
preference_stance_str = enum_value(_PREFERENCE_STANCES)
feedback_rating_str = enum_value(_FEEDBACK_RATINGS)
budget_mode_str = enum_value(_BUDGET_MODES)
food_scope_str = enum_value(_FOOD_SCOPES)
food_search_sort_str = enum_value(_FOOD_SEARCH_SORTS)
workout_activity_type_str = enum_value(_WORKOUT_ACTIVITY_TYPES)
