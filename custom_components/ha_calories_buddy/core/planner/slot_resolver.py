"""Deterministic meal slot normalization and time-of-day slot inference."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, time

from custom_components.ha_calories_buddy.core.models import (
    MealLog,
    MealSlotConfig,
    MealStatus,
)
from custom_components.ha_calories_buddy.core.storage.seeder import normalize_text

_JUNK_SLOTS = frozenset(
    {
        "",
        "unspecified",
        "unknown",
        "none",
        "null",
        "n/a",
        "other",
        "meal",
        "pasto",
        "altro",
    }
)

_CANONICAL_GROUPS: dict[str, tuple[str, ...]] = {
    "breakfast": ("breakfast", "colazione", "prima colazione", "morning"),
    "morning_snack": (
        "morning snack",
        "spuntino mattutino",
        "spuntino mattina",
        "merenda mattina",
    ),
    "lunch": ("lunch", "pranzo", "midday", "mezzogiorno"),
    "snack": (
        "snack",
        "spuntino",
        "merenda",
        "afternoon snack",
        "spuntino pomeridiano",
        "pre workout",
        "post workout",
    ),
    "dinner": ("dinner", "cena", "supper", "evening"),
    "evening_snack": (
        "spuntino serale",
        "spuntino notturno",
        "dopocena",
        "dopo cena",
        "evening snack",
        "night snack",
        "late snack",
        "bedtime snack",
        "after dinner",
    ),
}

_SYNONYM_TO_GROUP: dict[str, str] = {
    normalize_text(alias): group
    for group, aliases in _CANONICAL_GROUPS.items()
    for alias in aliases
}

_SORTED_SYNONYM_ITEMS: tuple[tuple[str, str], ...] = tuple(
    sorted(_SYNONYM_TO_GROUP.items(), key=lambda pair: len(pair[0]), reverse=True)
)

_EVENING_SNACK_PHRASES = (
    "serale",
    "notturno",
    "dopocena",
    "dopo cena",
    "evening snack",
    "night snack",
    "late snack",
    "bedtime",
    "after dinner",
)

_DEFAULT_SLOT_TIMES: dict[str, int] = {
    "breakfast": 8 * 60,
    "morning_snack": 10 * 60 + 30,
    "lunch": 13 * 60,
    "snack": 16 * 60 + 30,
    "dinner": 20 * 60,
    "evening_snack": 22 * 60,
}


def is_sweet_default_slot_group(group: str) -> bool:
    """Return True when a slot group defaults to sweet/light snacks or breakfast."""
    return group in {"breakfast", "morning_snack", "snack", "evening_snack"}


def canonical_slot_group(slot_name: str) -> str:
    """Resolve any meal slot name to a canonical culinary slot group."""
    norm = normalize_text(slot_name)
    if not norm:
        return "other"
    exact = _SYNONYM_TO_GROUP.get(norm)
    if exact is not None:
        return exact
    for alias, group in _SORTED_SYNONYM_ITEMS:
        if alias and alias in norm:
            return group
    return "other"


def parse_hhmm_minutes(hhmm: str | None) -> int | None:
    """Parse an HH:MM string into minutes since midnight."""
    if not hhmm:
        return None
    parts = hhmm.strip().split(":")
    if len(parts) < 2:
        return None
    try:
        hour = int(parts[0])
        minute = int(parts[1])
    except ValueError:
        return None
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return hour * 60 + minute


def default_slots_for_language(language: str) -> list[MealSlotConfig]:
    """Return standard 4-slot configuration for a language."""
    if language == "it":
        return [
            MealSlotConfig(slot_id="colazione", name="Colazione", approx_time="08:00", max_cook_minutes=15),
            MealSlotConfig(slot_id="pranzo", name="Pranzo", approx_time="13:00", max_cook_minutes=30),
            MealSlotConfig(slot_id="spuntino", name="Spuntino", approx_time="16:30", max_cook_minutes=10),
            MealSlotConfig(slot_id="cena", name="Cena", approx_time="20:00", max_cook_minutes=30),
        ]
    return [
        MealSlotConfig(slot_id="breakfast", name="Breakfast", approx_time="08:00", max_cook_minutes=15),
        MealSlotConfig(slot_id="lunch", name="Lunch", approx_time="13:00", max_cook_minutes=30),
        MealSlotConfig(slot_id="snack", name="Snack", approx_time="16:30", max_cook_minutes=10),
        MealSlotConfig(slot_id="dinner", name="Dinner", approx_time="20:00", max_cook_minutes=30),
    ]


def effective_slot_group(
    slot: MealSlotConfig,
    all_slots: list[MealSlotConfig] | None = None,
) -> str:
    """Resolve a slot's culinary group, disambiguating morning vs afternoon snacks."""
    group = canonical_slot_group(slot.name)
    if group != "snack" or not all_slots:
        return group

    snack_indices = [
        idx
        for idx, candidate in enumerate(all_slots)
        if canonical_slot_group(candidate.name) == "snack"
    ]
    if len(snack_indices) < 2:
        return group

    norm_name = normalize_text(slot.name)
    cur_idx = next(
        (idx for idx, s in enumerate(all_slots) if s.slot_id == slot.slot_id and s.name == slot.name),
        snack_indices[0],
    )
    lunch_idx = next(
        (idx for idx, s in enumerate(all_slots) if canonical_slot_group(s.name) == "lunch"),
        None,
    )
    has_explicit_afternoon = any(
        "merenda" in normalize_text(all_slots[idx].name)
        or "afternoon" in normalize_text(all_slots[idx].name)
        or "pomerid" in normalize_text(all_slots[idx].name)
        for idx in snack_indices
    )
    if lunch_idx is not None and cur_idx < lunch_idx:
        return "morning_snack"
    if (
        has_explicit_afternoon
        and "merenda" not in norm_name
        and "afternoon" not in norm_name
        and "pomerid" not in norm_name
        and cur_idx == snack_indices[0]
    ):
        return "morning_snack"
    if lunch_idx is None and not has_explicit_afternoon and cur_idx == snack_indices[0]:
        return "morning_snack"
    return group


def slot_approx_minutes(
    slot: MealSlotConfig,
    all_slots: list[MealSlotConfig] | None = None,
) -> int:
    """Resolve approximate time-of-day in minutes for a configured meal slot."""
    parsed = parse_hhmm_minutes(slot.approx_time)
    if parsed is not None and slot.approx_time != "12:30":
        return parsed
    norm_name = normalize_text(slot.name)
    if any(phrase in norm_name for phrase in _EVENING_SNACK_PHRASES):
        return 22 * 60
    group = effective_slot_group(slot, all_slots)
    if group in _DEFAULT_SLOT_TIMES:
        return _DEFAULT_SLOT_TIMES[group]
    return parsed if parsed is not None else 13 * 60


def default_slot_for_time(
    meal_slots: list[MealSlotConfig],
    language: str = "en",
    now_time: time | None = None,
) -> str:
    """Select the most plausible configured meal slot for the given local time."""
    slots = meal_slots or default_slots_for_language(language)
    current = now_time or datetime.now().time()
    now_mins = current.hour * 60 + current.minute

    best_slot = slots[0]
    best_dist = 24 * 60
    for slot in slots:
        target_mins = slot_approx_minutes(slot)
        dist = abs(now_mins - target_mins)
        if dist < best_dist:
            best_dist = dist
            best_slot = slot
    return best_slot.name


def resolve_meal_slot(
    raw_slot: str | None,
    meal_slots: list[MealSlotConfig],
    language: str = "en",
    now_time: time | None = None,
) -> str:
    """Normalize any raw/LLM slot value to a valid configured slot name.

    Guarantees invalid placeholders such as 'unspecified' are never persisted.
    """
    slots = meal_slots or default_slots_for_language(language)
    norm_raw = normalize_text(raw_slot or "")

    if not norm_raw or norm_raw in _JUNK_SLOTS:
        return default_slot_for_time(slots, language=language, now_time=now_time)

    # 1. Exact case/accent-insensitive match on configured slot name or slot_id
    for slot in slots:
        if normalize_text(slot.name) == norm_raw or normalize_text(slot.slot_id) == norm_raw:
            return slot.name

    # 2. Canonical EN <-> IT synonym mapping onto configured slots
    raw_group = _SYNONYM_TO_GROUP.get(norm_raw)
    if raw_group is None:
        for alias, grp in _SORTED_SYNONYM_ITEMS:
            if alias and alias in norm_raw:
                raw_group = grp
                break

    if raw_group is not None:
        for slot in slots:
            if canonical_slot_group(slot.name) == raw_group:
                return slot.name
        if raw_group in ("morning_snack", "evening_snack"):
            for slot in slots:
                if canonical_slot_group(slot.name) == "snack":
                    return slot.name

    # 3. Partial token match on configured slots
    for slot in slots:
        norm_slot = normalize_text(slot.name)
        if norm_raw in norm_slot or norm_slot in norm_raw:
            return slot.name

    # 4. Deterministic time-of-day fallback (never return 'unspecified')
    return default_slot_for_time(slots, language=language, now_time=now_time)


def extract_logged_slot_keys(meals: list[MealLog]) -> set[str]:
    """Return normalized meal_slot names already covered by non-deleted logs."""
    return {
        normalize_text(m.meal_slot)
        for m in meals
        if m.status != MealStatus.DELETED and normalize_text(m.meal_slot)
    }


def is_slot_expired_for_today(
    slot_name: str,
    configured_slots: Sequence[MealSlotConfig],
    *,
    now_time: time | None = None,
    logged_slot_keys: set[str] | frozenset[str] | None = None,
    grace_minutes: int = 60,
) -> bool:
    """Return True when an unlogged planned slot has expired for today.

    Rules:
    - Rule 3 (guard): The last configured slot of the day never expires before midnight.
    - Rule 1 (deterministic): If any strictly later slot has already been logged, the slot is expired.
    - Rule 2 (wall-clock, evaluated only when ``now_time`` is provided): The slot expires once
      ``now_time`` reaches ``max(next_slot_time, target_slot_time + grace_minutes)``.
    """
    slots = list(configured_slots)
    if not slots:
        return False

    norm_target = normalize_text(slot_name)
    if not norm_target:
        return False

    indexed = [
        (slot_approx_minutes(slot, all_slots=slots), idx, slot)
        for idx, slot in enumerate(slots)
    ]
    indexed.sort(key=lambda entry: (entry[0], entry[1]))

    target_idx = next(
        (
            i
            for i, (_, _, slot) in enumerate(indexed)
            if normalize_text(slot.name) == norm_target
            or normalize_text(slot.slot_id) == norm_target
        ),
        None,
    )
    if target_idx is None:
        target_group = canonical_slot_group(slot_name)
        if target_group != "other":
            target_idx = next(
                (
                    i
                    for i, (_, _, slot) in enumerate(indexed)
                    if effective_slot_group(slot, slots) == target_group
                ),
                None,
            )
            if target_idx is None:
                target_idx = next(
                    (
                        i
                        for i, (_, _, slot) in enumerate(indexed)
                        if canonical_slot_group(slot.name) == target_group
                    ),
                    None,
                )
    if target_idx is None:
        return False

    # Rule 3: The last configured slot of the day never expires before midnight.
    if target_idx >= len(indexed) - 1:
        return False

    # Rule 1: Deterministic expiry when any strictly later slot is already logged.
    if logged_slot_keys:
        normalized_logged = {
            norm for key in logged_slot_keys if (norm := normalize_text(key))
        }
        for _, _, later_slot in indexed[target_idx + 1 :]:
            if (
                normalize_text(later_slot.name) in normalized_logged
                or normalize_text(later_slot.slot_id) in normalized_logged
            ):
                return True

    # Rule 2: Wall-clock expiry, evaluated only when now_time is explicitly supplied.
    if now_time is None:
        return False

    target_mins = indexed[target_idx][0]
    next_mins = indexed[target_idx + 1][0]
    now_mins = now_time.hour * 60 + now_time.minute
    cutoff_mins = max(next_mins, target_mins + max(0, int(grace_minutes)))
    return now_mins >= cutoff_mins
