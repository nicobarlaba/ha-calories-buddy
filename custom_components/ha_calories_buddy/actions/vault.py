"""Shared application actions for Food Vault, overrides, homemade recipes, and preferences."""

from __future__ import annotations

import uuid
from typing import Any

from homeassistant.util import dt as dt_util

from custom_components.ha_calories_buddy.actions.context import (
    OperationFailedError,
    ResourceNotFoundError,
    ValidationError,
    build_food_meta_map,
    llm_operation_lock,
    schedule_person_update,
)
from custom_components.ha_calories_buddy.core.models import (
    EffectiveFood,
    FoodItem,
    FoodPortion,
    FoodSource,
    HomemadeRecipe,
    LabelStandard,
    Macros,
    MealFeedback,
    MealFeedbackRating,
    PersonFoodOverride,
    PreferenceEntry,
    PreferenceScope,
    PreferenceStance,
    PreparationState,
)
from custom_components.ha_calories_buddy.core.nutrition.atwater import check_atwater
from custom_components.ha_calories_buddy.core.nutrition.recipes import (
    parse_recipe_ingredient_inputs,
)
from custom_components.ha_calories_buddy.core.nutrition.yield_factors import (
    default_yield_for_category,
)
from custom_components.ha_calories_buddy.core.storage.seeder import normalize_text
from custom_components.ha_calories_buddy.runtime import DomainRuntime, PersonRuntimeData


def _normalize_custom_portions(
    raw: dict[str, float] | None,
) -> dict[str, float]:
    if not raw:
        return {}
    out: dict[str, float] = {}
    for k, v in raw.items():
        key = str(k).strip().lower()
        grams = float(v)
        if key and grams > 0.0:
            out[key] = round(grams, 2)
    return out


async def async_search_foods(
    runtime: DomainRuntime,
    person_rt: PersonRuntimeData,
    *,
    query: str = "",
    brand: str | None = None,
    category: str | None = None,
    sort: str = "relevance",
    limit: int = 20,
    offset: int = 0,
    include_external: bool = True,
) -> dict[str, Any]:
    """Search foods across local Vault, person overrides, and optional external providers."""
    safe_limit = max(1, min(100, int(limit)))
    safe_offset = max(0, int(offset))
    result = await runtime.resolver.search_foods_detailed(
        query=query,
        person_id=person_rt.person_id,
        brand=brand,
        category=category,
        language=person_rt.profile.language,
        include_external=include_external,
        limit=safe_limit,
        offset=safe_offset,
        sort=sort,
    )
    return {
        "foods": [f.model_dump(mode="json") for f in result.foods],
        "total_count": result.total_count,
        "offset": safe_offset,
        "limit": safe_limit,
        "has_more": (safe_offset + len(result.foods)) < result.total_count,
        "external_searched": result.external_searched,
        "external_skipped_reason": result.external_skipped_reason,
    }


async def async_lookup_barcode(
    runtime: DomainRuntime,
    person_rt: PersonRuntimeData,
    *,
    barcode: str,
) -> EffectiveFood | None:
    """Resolve an EAN/UPC barcode from local Vault or OpenFoodFacts/USDA."""
    return await runtime.resolver.lookup_barcode(
        barcode.strip(),
        person_id=person_rt.person_id,
        language=person_rt.profile.language,
    )


async def async_override_food(
    runtime: DomainRuntime,
    person_rt: PersonRuntimeData,
    *,
    food_id: str,
    preferred_alias: str | None = None,
    kcal_per_100g: float | None = None,
    protein_g_per_100g: float | None = None,
    carbs_g_per_100g: float | None = None,
    fat_g_per_100g: float | None = None,
    fiber_g_per_100g: float | None = None,
    sugars_g_per_100g: float | None = None,
    yield_factor: float | None = None,
    custom_portions: dict[str, float] | None = None,
    merge_custom_portions: bool = True,
) -> EffectiveFood:
    """Create or partially update a per-person override, preserving untouched fields.

    Requires only ``food_id``. When ``merge_custom_portions`` is True (default),
    incoming custom portions are merged into existing saved units rather than
    overwriting them. Untouched macros are preserved via SQLite ``COALESCE``.
    """
    clean_food_id = food_id.strip()
    if not clean_food_id:
        raise ValidationError("food_id is required")

    base_food = await runtime.food_repo.get_by_id(clean_food_id)
    if base_food is None:
        materialized = await runtime.resolver.materialize_food(
            clean_food_id, person_id=person_rt.person_id
        )
        if materialized is None:
            raise ResourceNotFoundError(f"Food not found: {clean_food_id}")

    existing = await runtime.food_repo.get_override(
        person_rt.person_id, clean_food_id
    )
    incoming_portions = _normalize_custom_portions(custom_portions)
    if custom_portions is None:
        final_portions = dict(existing.custom_portions) if existing is not None else {}
    elif merge_custom_portions and existing is not None:
        final_portions = {**existing.custom_portions, **incoming_portions}
    else:
        final_portions = incoming_portions

    clean_alias = (
        preferred_alias.strip() or None
        if isinstance(preferred_alias, str)
        else None
    )
    override = PersonFoodOverride(
        override_id=(
            existing.override_id
            if existing is not None
            else f"ovr_{uuid.uuid4().hex[:10]}"
        ),
        person_id=person_rt.person_id,
        food_id=clean_food_id,
        preferred_alias=clean_alias,
        kcal_per_100g=(
            float(kcal_per_100g) if kcal_per_100g is not None else None
        ),
        protein_g_per_100g=(
            float(protein_g_per_100g) if protein_g_per_100g is not None else None
        ),
        carbs_g_per_100g=(
            float(carbs_g_per_100g) if carbs_g_per_100g is not None else None
        ),
        fat_g_per_100g=(
            float(fat_g_per_100g) if fat_g_per_100g is not None else None
        ),
        fiber_g_per_100g=(
            float(fiber_g_per_100g) if fiber_g_per_100g is not None else None
        ),
        sugars_g_per_100g=(
            float(sugars_g_per_100g) if sugars_g_per_100g is not None else None
        ),
        yield_factor=(
            float(yield_factor) if yield_factor is not None else None
        ),
        custom_portions=final_portions,
    )
    await runtime.food_repo.upsert_person_override(override)
    eff = await runtime.food_repo.get_effective_food(
        clean_food_id, person_id=person_rt.person_id
    )
    if eff is None:
        raise ResourceNotFoundError(f"Food not found: {clean_food_id}")
    return eff


async def async_save_food(
    runtime: DomainRuntime,
    person_rt: PersonRuntimeData,
    *,
    name: str,
    kcal_per_100g: float,
    protein_g_per_100g: float,
    carbs_g_per_100g: float,
    fat_g_per_100g: float,
    fiber_g_per_100g: float | None = None,
    sugars_g_per_100g: float | None = None,
    food_id: str | None = None,
    brand: str | None = None,
    barcode_ean: str | None = None,
    category: str = "other",
    preparation_state: PreparationState | str = PreparationState.READY_TO_EAT,
    yield_factor: float | None = None,
    verified: bool = True,
    scope: str = "global",
    preferred_alias: str | None = None,
    custom_portions: dict[str, float] | None = None,
    merge_custom_portions: bool = False,
) -> EffectiveFood | None:
    """Save a Global Food Vault item or per-person override with sugars & portions support."""
    clean_scope = (scope or "global").strip().lower()
    if clean_scope == "person" and food_id:
        return await async_override_food(
            runtime,
            person_rt,
            food_id=str(food_id),
            preferred_alias=preferred_alias,
            kcal_per_100g=float(kcal_per_100g),
            protein_g_per_100g=float(protein_g_per_100g),
            carbs_g_per_100g=float(carbs_g_per_100g),
            fat_g_per_100g=float(fat_g_per_100g),
            fiber_g_per_100g=(
                float(fiber_g_per_100g) if fiber_g_per_100g is not None else None
            ),
            sugars_g_per_100g=(
                float(sugars_g_per_100g) if sugars_g_per_100g is not None else None
            ),
            yield_factor=float(yield_factor) if yield_factor is not None else 1.0,
            custom_portions=custom_portions if custom_portions is not None else {},
            merge_custom_portions=merge_custom_portions,
        )

    clean_name = name.strip()
    if not clean_name:
        raise ValidationError("Food name must not be empty")

    if isinstance(preparation_state, PreparationState):
        prep_state = preparation_state
    else:
        try:
            prep_state = PreparationState(preparation_state.strip().lower())
        except ValueError as exc:
            raise ValidationError(
                f"Invalid preparation_state: {preparation_state}"
            ) from exc

    macros = Macros(
        kcal=float(kcal_per_100g),
        protein_g=float(protein_g_per_100g),
        carbs_g=float(carbs_g_per_100g),
        fat_g=float(fat_g_per_100g),
        fiber_g=float(fiber_g_per_100g) if fiber_g_per_100g is not None else None,
        sugars_g=float(sugars_g_per_100g) if sugars_g_per_100g is not None else None,
    )
    atwater = check_atwater(macros, LabelStandard.EU)
    clean_category = (category or "other").strip().lower() or "other"
    yield_f = (
        float(yield_factor)
        if yield_factor is not None and float(yield_factor) > 0.0
        else default_yield_for_category(clean_category)
    )
    target_fid = str(food_id).strip() if food_id else f"custom_{uuid.uuid4().hex[:12]}"

    norm_portions = _normalize_custom_portions(custom_portions)
    portions = [
        FoodPortion(food_id=target_fid, unit_name=u, grams=g)
        for u, g in norm_portions.items()
    ]
    food = FoodItem(
        food_id=target_fid,
        name=clean_name,
        normalized_name=normalize_text(clean_name),
        aliases=[normalize_text(clean_name)],
        brand=brand.strip() or None if isinstance(brand, str) else None,
        barcode_ean=(
            barcode_ean.strip() or None if isinstance(barcode_ean, str) else None
        ),
        category=clean_category,
        preparation_state=prep_state,
        macros_per_100g=macros,
        label_standard=LabelStandard.EU,
        yield_factor=yield_f,
        source=FoodSource.MANUAL,
        verified=bool(verified),
        atwater_warning=atwater.warning and not bool(verified),
        portions=portions,
    )
    saved = await runtime.food_repo.upsert_global_food(
        food,
        replace_portions=bool(custom_portions is not None and not merge_custom_portions),
    )
    return await runtime.food_repo.get_effective_food(
        saved.food_id, person_id=person_rt.person_id
    )


def _serialize_recipe_summary(recipe: HomemadeRecipe) -> dict[str, Any]:
    payload = recipe.model_dump(mode="json", exclude={"ingredients"})
    payload["ingredient_count"] = len(recipe.ingredients)
    return payload


async def async_list_recipes(
    runtime: DomainRuntime,
    person_rt: PersonRuntimeData,
    *,
    query: str = "",
    limit: int = 50,
    offset: int = 0,
    summary_only: bool = False,
) -> dict[str, Any]:
    """List homemade recipes in compact summary mode or hydrated full mode with food_meta."""
    safe_limit = max(1, min(100, int(limit)))
    safe_offset = max(0, int(offset))
    recipes, total_count = await runtime.recipe_repo.list_recipes(
        query=query,
        limit=safe_limit,
        offset=safe_offset,
    )
    has_more = (safe_offset + len(recipes)) < total_count
    if summary_only:
        return {
            "recipes": [_serialize_recipe_summary(r) for r in recipes],
            "total_count": total_count,
            "offset": safe_offset,
            "limit": safe_limit,
            "has_more": has_more,
        }

    ing_food_ids = [
        ing.food_id
        for recipe in recipes
        for ing in recipe.ingredients
        if ing.food_id
    ]
    food_meta = await build_food_meta_map(runtime, person_rt.person_id, ing_food_ids)
    return {
        "recipes": [r.model_dump(mode="json") for r in recipes],
        "total_count": total_count,
        "offset": safe_offset,
        "limit": safe_limit,
        "has_more": has_more,
        "food_meta": food_meta,
    }


async def async_get_recipe(
    runtime: DomainRuntime,
    person_rt: PersonRuntimeData,
    *,
    recipe_id: str,
) -> dict[str, Any]:
    """Fetch a single homemade recipe with batch-hydrated ingredient food_meta."""
    recipe = await runtime.recipe_repo.get_recipe(recipe_id.strip())
    if recipe is None:
        raise ResourceNotFoundError(f"Recipe not found: {recipe_id}")
    ing_food_ids = [ing.food_id for ing in recipe.ingredients if ing.food_id]
    food_meta = await build_food_meta_map(runtime, person_rt.person_id, ing_food_ids)
    return {
        "recipe": recipe.model_dump(mode="json"),
        "food_meta": food_meta,
    }


async def async_save_recipe(
    runtime: DomainRuntime,
    person_rt: PersonRuntimeData,
    *,
    name: str,
    ingredients: list[dict[str, Any]],
    recipe_id: str | None = None,
    servings: float = 1.0,
    serving_unit: str = "serving",
    final_weight_g: float | None = None,
    category: str = "other",
    allow_in_planner: bool = False,
    notes: str = "",
    reason: str = "ws_save_recipe",
) -> HomemadeRecipe:
    """Create or update a homemade composite recipe and notify listeners."""
    if not ingredients:
        raise ValidationError("Recipe must include at least one ingredient")
    try:
        ing_inputs = parse_recipe_ingredient_inputs(ingredients)
        recipe = await runtime.recipe_service.save_recipe(
            person_rt.profile,
            recipe_id=recipe_id or None,
            name=name.strip(),
            ingredients=ing_inputs,
            servings=float(servings),
            serving_unit=serving_unit.strip() or "serving",
            final_weight_g=(
                float(final_weight_g)
                if final_weight_g is not None
                else None
            ),
            category=(category or "other").strip().lower() or "other",
            allow_in_planner=bool(allow_in_planner),
            notes=notes,
        )
    except ValidationError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise OperationFailedError(str(exc), code="save_recipe_failed") from exc

    await schedule_person_update(
        runtime,
        person_rt.person_id,
        reason,
        refresh_coordinator=False,
    )
    return recipe


async def async_delete_recipe(
    runtime: DomainRuntime,
    person_rt: PersonRuntimeData,
    *,
    recipe_id: str,
    reason: str = "ws_delete_recipe",
) -> bool:
    """Delete a homemade recipe and notify listeners only when deletion occurred."""
    deleted = await runtime.recipe_service.delete_recipe(recipe_id.strip())
    if deleted:
        await schedule_person_update(
            runtime,
            person_rt.person_id,
            reason,
            refresh_coordinator=False,
        )
    return deleted


async def async_parse_recipe_text(
    runtime: DomainRuntime,
    person_rt: PersonRuntimeData,
    *,
    text: str,
) -> dict[str, Any]:
    """Parse natural-language recipe text into a structured draft via LLM."""
    cleaned = text.strip()
    if not cleaned:
        raise ValidationError("Recipe text must not be empty")
    try:
        async with llm_operation_lock(person_rt):
            return await runtime.recipe_service.parse_recipe_from_text(
                person_rt.profile, cleaned
            )
    except Exception as exc:  # noqa: BLE001
        raise OperationFailedError(str(exc), code="parse_recipe_failed") from exc


async def async_get_preferences(
    runtime: DomainRuntime,
    person_rt: PersonRuntimeData,
) -> dict[str, Any]:
    """Fetch preference context, raw entries, and meal feedback with deduplicated DB queries."""
    all_entries = await runtime.preference_repo.list_preferences(
        person_rt.person_id, include_global=True
    )
    feedbacks = await runtime.preference_repo.list_feedback(person_rt.person_id)
    ctx = await runtime.preference_engine.build_context(
        person_rt.profile,
        reference_date=dt_util.now().date(),
        raw_entries=all_entries,
        feedbacks=feedbacks,
    )
    return {
        "context": ctx.model_dump(mode="json"),
        "entries": [e.model_dump(mode="json") for e in all_entries],
        "feedback": [f.model_dump(mode="json") for f in feedbacks],
    }


async def async_upsert_preference(
    runtime: DomainRuntime,
    person_rt: PersonRuntimeData,
    *,
    scope: str,
    target_type: str,
    target_value: str,
    stance: str,
    notes: str = "",
) -> PreferenceEntry:
    """Create or update a global or per-person dietary preference rule."""
    try:
        pref_scope = PreferenceScope(scope.strip().lower())
        pref_stance = PreferenceStance(stance.strip().lower())
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc

    return await runtime.preference_repo.upsert_preference(
        scope=pref_scope,
        person_id=(
            person_rt.person_id if pref_scope == PreferenceScope.PERSON else None
        ),
        target_type=target_type.strip(),
        target_value=target_value.strip(),
        stance=pref_stance,
        notes=notes.strip(),
    )


async def async_delete_preference(
    runtime: DomainRuntime,
    person_rt: PersonRuntimeData,
    *,
    pref_id: str,
) -> bool:
    """Delete a dietary preference rule."""
    return await runtime.preference_repo.delete_preference(
        pref_id.strip(), person_id=person_rt.person_id
    )


async def async_set_meal_feedback(
    runtime: DomainRuntime,
    person_rt: PersonRuntimeData,
    *,
    title: str,
    rating: str,
    notes: str = "",
) -> MealFeedback:
    """Save a like/dislike/never_suggest rating for a planned or suggested dish."""
    try:
        fb_rating = MealFeedbackRating(rating.strip().lower())
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc
    return await runtime.preference_repo.upsert_feedback(
        person_id=person_rt.person_id,
        title=title.strip(),
        rating=fb_rating,
        notes=notes.strip(),
    )


async def async_delete_meal_feedback(
    runtime: DomainRuntime,
    person_rt: PersonRuntimeData,
    *,
    feedback_id: str,
) -> bool:
    """Delete a saved meal feedback entry."""
    return await runtime.preference_repo.delete_feedback(
        person_rt.person_id, feedback_id.strip()
    )
