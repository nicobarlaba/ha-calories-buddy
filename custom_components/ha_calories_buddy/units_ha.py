"""Shared Home Assistant biometric unit conversion and state reading helpers."""

from __future__ import annotations

import math

from homeassistant.core import HomeAssistant, State

INVALID_STATES = frozenset({"unknown", "unavailable", "none", ""})

_LB_TO_KG = 0.45359237
_KJ_PER_KCAL = 4.184
_WH_TO_KCAL = 0.860421
_KWH_TO_KCAL = 860.421

_WEIGHT_MIN_KG = 20.0
_WEIGHT_MAX_KG = 350.0
_ENERGY_MIN_KCAL = 0.0
_ENERGY_MAX_KCAL = 15000.0
_BODY_FAT_MIN_PCT = 3.0
_BODY_FAT_MAX_PCT = 65.0
_STEPS_MIN = 0
_STEPS_MAX = 200000


def parse_numeric_state(state: State | None) -> tuple[float | None, str]:
    """Parse a Home Assistant state into (finite float value, unit string)."""
    if state is None:
        return None, ""
    raw = str(state.state).strip()
    if raw.lower() in INVALID_STATES:
        return None, ""
    try:
        val = float(raw)
    except ValueError:
        return None, ""
    if not math.isfinite(val):
        return None, ""
    unit = str(state.attributes.get("unit_of_measurement") or "").strip()
    return val, unit


def convert_weight_to_kg(
    val: float,
    unit: str | None = None,
    *,
    enforce_bounds: bool = True,
) -> float | None:
    """Convert a numeric weight reading (kg, g, lb/lbs/pound/pounds) into kilograms."""
    if not math.isfinite(val) or val <= 0.0:
        return None
    u = (unit or "").strip().lower()
    if u in ("lb", "lbs", "pound", "pounds"):
        kg = val * _LB_TO_KG
    elif u == "g":
        kg = val / 1000.0
    else:
        kg = val
    if enforce_bounds and not (_WEIGHT_MIN_KG <= kg <= _WEIGHT_MAX_KG):
        return None
    return round(kg, 2)


def convert_energy_to_kcal(
    val: float,
    unit: str | None = None,
    *,
    enforce_bounds: bool = True,
) -> float | None:
    """Convert a numeric energy reading (kcal, kJ, MJ, MCal, Wh, kWh) into kcal."""
    if not math.isfinite(val) or val < 0.0:
        return None
    u = (unit or "").strip().lower()
    if u in ("kj", "kilojoule", "kilojoules"):
        kcal = val / _KJ_PER_KCAL
    elif u == "mj":
        kcal = (val * 1000.0) / _KJ_PER_KCAL
    elif u == "mcal":
        kcal = val * 1000.0
    elif u == "wh":
        kcal = val * _WH_TO_KCAL
    elif u == "kwh":
        kcal = val * _KWH_TO_KCAL
    else:
        kcal = val
    if enforce_bounds and not (_ENERGY_MIN_KCAL <= kcal <= _ENERGY_MAX_KCAL):
        return None
    return round(kcal, 1)


def convert_body_fat_pct(
    val: float,
    _unit: str | None = None,
) -> float | None:
    """Validate and round a body-fat percentage reading within physiological bounds."""
    if not math.isfinite(val) or not (_BODY_FAT_MIN_PCT <= val <= _BODY_FAT_MAX_PCT):
        return None
    return round(val, 1)


def convert_steps(
    val: float,
    _unit: str | None = None,
    *,
    enforce_bounds: bool = True,
) -> int | None:
    """Validate and round a daily step count reading."""
    if not math.isfinite(val) or val < 0.0:
        return None
    iv = int(round(val))
    if enforce_bounds and not (_STEPS_MIN <= iv <= _STEPS_MAX):
        return None
    return iv


def read_weight_kg(hass: HomeAssistant, entity_id: str | None) -> float | None:
    """Read and convert a weight sensor state into kg."""
    if not entity_id:
        return None
    val, unit = parse_numeric_state(hass.states.get(entity_id))
    if val is None:
        return None
    return convert_weight_to_kg(val, unit, enforce_bounds=True)


def read_energy_kcal(hass: HomeAssistant, entity_id: str | None) -> float | None:
    """Read and convert an energy expenditure sensor state into kcal."""
    if not entity_id:
        return None
    val, unit = parse_numeric_state(hass.states.get(entity_id))
    if val is None:
        return None
    return convert_energy_to_kcal(val, unit, enforce_bounds=True)


def read_body_fat_pct(hass: HomeAssistant, entity_id: str | None) -> float | None:
    """Read and validate a body-fat percentage sensor state."""
    if not entity_id:
        return None
    val, unit = parse_numeric_state(hass.states.get(entity_id))
    if val is None:
        return None
    return convert_body_fat_pct(val, unit)


def read_steps(hass: HomeAssistant, entity_id: str | None) -> int | None:
    """Read and validate a step count sensor state."""
    if not entity_id:
        return None
    val, unit = parse_numeric_state(hass.states.get(entity_id))
    if val is None:
        return None
    return convert_steps(val, unit, enforce_bounds=True)
