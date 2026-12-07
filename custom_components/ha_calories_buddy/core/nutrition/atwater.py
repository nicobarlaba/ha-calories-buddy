"""EU/US Atwater energy consistency validator."""

from __future__ import annotations

from dataclasses import dataclass

from custom_components.ha_calories_buddy.core.models import LabelStandard, Macros

DEFAULT_TOLERANCE_PCT = 0.15
DEFAULT_TOLERANCE_KCAL = 25.0


@dataclass(frozen=True, slots=True)
class AtwaterResult:
    """Result of validating declared calories against macronutrient Atwater factors."""

    expected_kcal: float
    declared_kcal: float
    delta_kcal: float
    delta_pct: float
    warning: bool


def check_atwater(
    macros: Macros,
    label_standard: LabelStandard = LabelStandard.EU,
    tolerance_pct: float = DEFAULT_TOLERANCE_PCT,
    tolerance_kcal: float = DEFAULT_TOLERANCE_KCAL,
    *,
    alcohol_g: float | None = None,
    is_alcoholic_beverage: bool = False,
) -> AtwaterResult:
    """Validate declared kcal against macro-derived expected energy.

    - EU standard: carbohydrates represent available (net) carbs; fiber adds ~2 kcal/g.
    - US standard: carbohydrates represent total carbs including fiber; net carbs = C - Fiber.
    - Alcohol adds ~7 kcal/g when declared; unlabelled alcoholic beverages do not trigger
      false-positive energy warnings when declared kcal exceeds macro-only energy.
    - Sugars are a sub-quota of carbohydrates and are never added separately to kcal;
      sugars exceeding available carbs by more than 1.0g flag an inconsistency warning.
    """
    fiber = macros.fiber_g or 0.0
    if label_standard == LabelStandard.US and macros.fiber_g is not None:
        available_carbs = max(0.0, macros.carbs_g - fiber)
    else:
        available_carbs = macros.carbs_g

    fiber_kcal = 2.0 * fiber if macros.fiber_g is not None else 0.0
    alcohol_kcal = 7.0 * alcohol_g if alcohol_g is not None and alcohol_g > 0.0 else 0.0
    expected = (
        4.0 * macros.protein_g
        + 4.0 * available_carbs
        + 9.0 * macros.fat_g
        + fiber_kcal
        + alcohol_kcal
    )

    declared = macros.kcal
    delta = abs(declared - expected)
    delta_pct = (delta / expected) if expected > 1.0 else (1.0 if delta > 5.0 else 0.0)

    # Skip zero-calorie beverages/condiments where tiny rounding causes high relative %
    if declared < 5.0 and expected < 5.0:
        warning = False
    elif (
        is_alcoholic_beverage
        and (alcohol_g is None or alcohol_g <= 0.0)
        and declared >= expected
        and declared <= 400.0
    ):
        warning = False
    else:
        threshold = max(tolerance_kcal, tolerance_pct * expected)
        warning = delta > threshold

    sugars_exceed_carbs = (
        macros.sugars_g is not None and macros.sugars_g > available_carbs + 1.0
    )
    warning = warning or sugars_exceed_carbs

    return AtwaterResult(
        expected_kcal=round(expected, 1),
        declared_kcal=round(declared, 1),
        delta_kcal=round(delta, 1),
        delta_pct=round(delta_pct, 4),
        warning=warning,
    )
