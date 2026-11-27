"""Culinary quality validation helpers for meal suggestions, day plans, and swaps."""

from __future__ import annotations

from custom_components.ha_calories_buddy.core.llm.prompts.meal_plan import (
    PlannedMealSkeleton,
    extract_hint_tokens,
    is_savory_hint,
)
from custom_components.ha_calories_buddy.core.models import (
    IngredientRole,
    MealSlotConfig,
)
from custom_components.ha_calories_buddy.core.planner.macro_scaler import (
    ScalableIngredientInput,
)
from custom_components.ha_calories_buddy.core.planner.preferences import (
    PreferenceContext,
)
from custom_components.ha_calories_buddy.core.planner.slot_resolver import (
    canonical_slot_group,
    effective_slot_group,
    is_sweet_default_slot_group,
)
from custom_components.ha_calories_buddy.core.storage.seeder import normalize_text

_SAVORY_ENTREE_CATS = frozenset(
    {"poultry", "red_meat", "fish", "pasta", "rice", "legumes", "vegetables"}
)
_SAVORY_RAW_KEYWORDS = (
    "bresaola",
    "prosciutto",
    "salame",
    "tacchino",
    "pollo",
    "manzo",
    "tonno",
    "salmone",
    "merluzzo",
    "ceci",
    "lenticchie",
    "cetriol",
    "finocch",
    "carot",
    "rucola",
    "broccol",
    "peperon",
    "funghi",
    "chicken",
    "turkey",
    "beef",
    "tuna",
    "salmon",
    "cod",
    "lentil",
    "chickpea",
    "cucumber",
    "fennel",
    "carrot",
    "broccoli",
    "pepper",
    "mushroom",
)
_PRIMARY_SAVORY_CATS = frozenset(
    {"pasta", "rice", "legumes", "poultry", "fish", "red_meat"}
)
_HEAVY_CARB_CATS = frozenset({"pasta", "rice", "legumes"})


def _find_sweet_slot_savory_item(ings: list[ScalableIngredientInput]) -> str | None:
    """Return the first savory entree/deli/vegetable ingredient name, or None."""
    for ing in ings:
        if ing.food is not None and ing.food.category.lower() in _SAVORY_ENTREE_CATS:
            return ing.name
        norm_name = normalize_text(ing.name)
        if any(kw in norm_name for kw in _SAVORY_RAW_KEYWORDS):
            return ing.name
    return None


def _primary_anchor_pair(ings: list[ScalableIngredientInput]) -> tuple[str, str]:
    """Extract (protein_anchor_token, carb_anchor_token) for diversity comparison."""
    prot = next(
        (
            normalize_text(i.name).split()[0]
            for i in ings
            if i.role == IngredientRole.PROTEIN_ANCHOR and normalize_text(i.name)
        ),
        "",
    )
    carb_ing = next((i for i in ings if i.role == IngredientRole.CARB_ANCHOR), None)
    carb = (
        normalize_text(carb_ing.name).split()[0]
        if carb_ing and normalize_text(carb_ing.name)
        else ""
    )
    return prot, carb


class MealQualityValidator:
    """Deterministic culinary quality validator for suggestions, day plans, and swaps."""

    @staticmethod
    def detect_suggestion_issues(
        candidates: list[tuple[PlannedMealSkeleton, list[ScalableIngredientInput]]],
        *,
        ctx: PreferenceContext,
        requested_count: int,
        user_hint: str = "",
        meal_slot: str = "",
    ) -> list[str]:
        """Flag unresolved ingredients, slot mismatch, same-day repetition, or duplicate bases."""
        issues: list[str] = []
        hint_norm = normalize_text(user_hint)
        hint_tokens = extract_hint_tokens(user_hint)
        slot_group = canonical_slot_group(meal_slot)
        is_sweet_slot = (
            is_sweet_default_slot_group(slot_group)
            and not is_savory_hint(user_hint)
        )

        # 1. Check excessive unresolved ingredients (> 25% missing nutrition)
        for skel, ings in candidates:
            if not ings:
                continue
            missing = sum(1 for i in ings if i.food is None)
            if missing / len(ings) > 0.25:
                issues.append(
                    f"Option '{skel.title}' has unresolved ingredients; use clear single whole-food names."
                )
                break

        # 2. Check snack/breakfast culinary coherence (no deli meats, chicken/fish/pasta, or savory veggies unless requested)
        if is_sweet_slot:
            for skel, ings in candidates:
                savory_bad = _find_sweet_slot_savory_item(ings)
                if savory_bad is not None:
                    issues.append(
                        f"Option '{skel.title}' includes a savory lunch/dinner ingredient "
                        f"('{savory_bad}'); propose light sweet/neutral snack ideas suitable for {meal_slot}."
                    )
                    break

        # 3. Check same-day repetition of primary savory/protein anchors unless requested in user_hint
        eaten_norms = [
            (raw, normalize_text(raw))
            for raw in ctx.eaten_today_foods
            if normalize_text(raw)
        ]
        for _skel, ings in candidates:
            for ing in ings:
                ing_cat = ing.food.category.lower() if ing.food is not None else ""
                is_primary = (
                    ing.role == IngredientRole.PROTEIN_ANCHOR
                    or ing_cat in _PRIMARY_SAVORY_CATS
                )
                if not is_primary:
                    continue
                ing_norm = normalize_text(ing.name)
                if not ing_norm:
                    continue
                ing_tokens = {t for t in ing_norm.split() if len(t) >= 4}
                for raw_eaten, eaten_norm in eaten_norms:
                    eaten_tokens = [t for t in eaten_norm.split() if len(t) >= 4]
                    if eaten_norm in hint_norm or (
                        hint_tokens and any(tok in hint_tokens for tok in eaten_tokens)
                    ):
                        continue
                    if eaten_norm == ing_norm or (
                        eaten_tokens and any(tok in ing_tokens for tok in eaten_tokens)
                    ):
                        issues.append(
                            f"Avoid repeating '{raw_eaten}' already eaten earlier today."
                        )
                        break

        # 4. Check cross-option anchor diversity when >= 2 options exist
        if requested_count >= 2 and len(candidates) >= 2:
            if hint_tokens:
                # When user gave a specific craving (e.g. yogurt & peanut butter), ensure distinct variants
                norm_titles = [normalize_text(skel.title) for skel, _ in candidates]
                if len(set(norm_titles)) < len(norm_titles):
                    issues.append(
                        "Multiple options have identical titles; create distinct variations around the user's craving."
                    )
            else:
                signatures: list[tuple[str, str]] = []
                heavy_carb_cats: list[str] = []
                for _skel, ings in candidates:
                    signatures.append(_primary_anchor_pair(ings))
                    carb_ing = next(
                        (i for i in ings if i.role == IngredientRole.CARB_ANCHOR),
                        None,
                    )
                    if carb_ing and carb_ing.food is not None:
                        c_cat = carb_ing.food.category.lower()
                        if c_cat in _HEAVY_CARB_CATS:
                            heavy_carb_cats.append(c_cat)

                non_empty = [sig for sig in signatures if sig != ("", "")]
                if len(non_empty) >= 2 and len(set(non_empty)) < len(non_empty):
                    issues.append(
                        "Multiple options share the same protein/carb base; vary protein AND carb across options."
                    )
                for repeated_cat in ("pasta", "legumes"):
                    if heavy_carb_cats.count(repeated_cat) >= 2:
                        issues.append(
                            f"Do not propose multiple {repeated_cat} options; diversify bases cleanly."
                        )

        return list(dict.fromkeys(issues))

    @staticmethod
    def detect_day_plan_issues(
        day_meals: list[tuple[PlannedMealSkeleton, list[ScalableIngredientInput]]],
        *,
        slots: list[MealSlotConfig],
        notes: str = "",
    ) -> list[str]:
        """Flag sweet-snack savory intrusions, unresolved foods, or same-day main-meal duplicates."""
        issues: list[str] = []
        wants_savory = is_savory_hint(notes)
        slot_by_name = {s.name: s for s in slots}
        lunch_sig: tuple[str, str] | None = None
        dinner_sig: tuple[str, str] | None = None

        for skel, ings in day_meals:
            if ings:
                missing = sum(1 for i in ings if i.food is None)
                if missing / len(ings) > 0.25:
                    issues.append(
                        f"Meal '{skel.title}' ({skel.meal_slot}) has unresolved ingredients."
                    )
            slot_cfg = slot_by_name.get(skel.meal_slot)
            grp = (
                effective_slot_group(slot_cfg, slots)
                if slot_cfg is not None
                else canonical_slot_group(skel.meal_slot)
            )
            if is_sweet_default_slot_group(grp) and not wants_savory:
                savory_bad = _find_sweet_slot_savory_item(ings)
                if savory_bad is not None:
                    issues.append(
                        f"Slot '{skel.meal_slot}' ('{skel.title}') contains '{savory_bad}': "
                        "snacks and breakfasts must be sweet/light (yogurt, fruit, oats, rusks, ricotta, nut butter), "
                        "NEVER bresaola, meat, fish, legumes, or savory vegetables."
                    )
            elif grp == "lunch":
                lunch_sig = _primary_anchor_pair(ings)
            elif grp == "dinner":
                dinner_sig = _primary_anchor_pair(ings)

        if (
            lunch_sig is not None
            and dinner_sig is not None
            and lunch_sig[0]
            and lunch_sig[0] == dinner_sig[0]
        ):
            issues.append(
                f"Lunch and Dinner share the same protein ('{lunch_sig[0]}'); use distinct proteins across Lunch and Dinner."
            )
        if (
            lunch_sig is not None
            and dinner_sig is not None
            and lunch_sig[1]
            and lunch_sig[1] == dinner_sig[1]
        ):
            issues.append(
                f"Lunch and Dinner share the same carb base ('{lunch_sig[1]}'); vary carb bases across Lunch and Dinner."
            )
        return list(dict.fromkeys(issues))

    @staticmethod
    def detect_swap_issues(
        candidate: tuple[PlannedMealSkeleton, list[ScalableIngredientInput]],
        *,
        meal_slot: str,
        user_instruction: str = "",
    ) -> list[str]:
        """Flag sweet-snack savory intrusions or unresolved ingredients on single-slot swap."""
        skel, ings = candidate
        issues: list[str] = []
        if ings:
            missing = sum(1 for i in ings if i.food is None)
            if missing / len(ings) > 0.25:
                issues.append(f"Replacement '{skel.title}' has unresolved ingredients.")
        grp = canonical_slot_group(meal_slot)
        if is_sweet_default_slot_group(grp) and not is_savory_hint(user_instruction):
            savory_bad = _find_sweet_slot_savory_item(ings)
            if savory_bad is not None:
                issues.append(
                    f"Slot '{meal_slot}' replacement '{skel.title}' includes savory '{savory_bad}'; "
                    "keep snacks sweet/light unless savory was explicitly requested."
                )
        return issues
