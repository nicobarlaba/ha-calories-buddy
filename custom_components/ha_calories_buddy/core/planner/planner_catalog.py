"""Lightweight Food Vault catalog hint builder for Chef LLM prompts."""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

from custom_components.ha_calories_buddy.core.llm.prompts.meal_plan import (
    is_savory_hint,
)
from custom_components.ha_calories_buddy.core.models import FoodSource, PersonProfile
from custom_components.ha_calories_buddy.core.nutrition.resolver import FoodResolver
from custom_components.ha_calories_buddy.core.planner.slot_resolver import (
    canonical_slot_group,
    is_sweet_default_slot_group,
)
from custom_components.ha_calories_buddy.core.storage.recipe_repo import (
    RecipeRepository,
)

_DEFAULT_CATALOG_LIMIT = 400
_MAX_HINT_CHARS = 1200
_MAX_ITEMS_PER_BUCKET = 8
_MAX_HOMEMADE_RECIPES = 4

_SWEET_SNACK_CAT_TO_BUCKET: dict[str, str] = {
    "dairy": "Dairy",
    "oats": "Carbs",
    "bread": "Carbs",
    "fruit": "Fruit",
    "nuts": "Fats",
    "snack": "Snack",
}

_FULL_MEAL_CAT_TO_BUCKET: dict[str, str] = {
    "poultry": "Protein",
    "red_meat": "Protein",
    "fish": "Protein",
    "egg": "Protein",
    "rice": "Carbs",
    "pasta": "Carbs",
    "grains": "Carbs",
    "oats": "Carbs",
    "bread": "Carbs",
    "potatoes": "Carbs",
    "legumes": "Legumes",
    "dairy": "Dairy",
    "vegetables": "Vegetables",
    "fruit": "Fruit",
    "oil": "Fats",
    "nuts": "Fats",
}


@runtime_checkable
class _CatalogHintFoodRepository(Protocol):
    """Protocol for lightweight catalog hint SQL projections."""

    async def list_catalog_hint_rows(self, limit: int = 400) -> list[dict[str, Any]]:
        """Return lightweight SQL projection rows for catalog hints."""


class VaultCatalogBuilder:
    """Builds compact categorized Food Vault hints using lightweight SQL projections."""

    def __init__(
        self,
        *,
        resolver: FoodResolver,
        food_repo: _CatalogHintFoodRepository | None = None,
        recipe_repo: RecipeRepository | None = None,
    ) -> None:
        self._resolver = resolver
        self._food_repo = food_repo
        self._recipe_repo = recipe_repo

    async def build_hint(
        self,
        profile: PersonProfile,
        *,
        meal_slot: str | None = None,
        user_hint: str = "",
    ) -> str:
        """Build a compact categorized list of verified Food Vault names for the Chef."""
        rows = await self._load_catalog_rows(profile)
        if not rows:
            return ""

        slot_group = canonical_slot_group(meal_slot or "")
        sweet_snack_focus = (
            is_sweet_default_slot_group(slot_group)
            and not is_savory_hint(user_hint)
        )
        if sweet_snack_focus:
            buckets: dict[str, list[str]] = {
                "Dairy": [],
                "Carbs": [],
                "Fruit": [],
                "Fats": [],
                "Snack": [],
            }
            cat_to_bucket = _SWEET_SNACK_CAT_TO_BUCKET
        else:
            buckets = {
                "Protein": [],
                "Carbs": [],
                "Legumes": [],
                "Dairy": [],
                "Vegetables": [],
                "Fruit": [],
                "Fats": [],
            }
            cat_to_bucket = _FULL_MEAL_CAT_TO_BUCKET

        allowed_recipe_fids = (
            await self._recipe_repo.list_planner_allowed_food_ids()
            if self._recipe_repo is not None
            else set()
        )
        homemade_names: list[str] = []
        is_italian = profile.language == "it"

        for row in rows:
            raw_name = str(row.get("name") or "")
            raw_name_it = row.get("name_it")
            label = str(raw_name_it) if is_italian and raw_name_it else raw_name
            if not label:
                continue

            source = str(row.get("source") or "")
            if source == FoodSource.RECIPE.value:
                if str(row.get("food_id") or "") not in allowed_recipe_fids:
                    continue
                if (
                    label not in homemade_names
                    and len(homemade_names) < _MAX_HOMEMADE_RECIPES
                ):
                    homemade_names.append(label)
                continue

            bucket = cat_to_bucket.get(str(row.get("category") or "").lower())
            if bucket is None or len(buckets[bucket]) >= _MAX_ITEMS_PER_BUCKET:
                continue
            if label not in buckets[bucket]:
                buckets[bucket].append(label)

        lines = [
            f"- {bucket}: {', '.join(names)}"
            for bucket, names in buckets.items()
            if names
        ]
        if homemade_names:
            lines.insert(0, f"- Homemade: {', '.join(homemade_names)}")
        return "\n".join(lines)[:_MAX_HINT_CHARS]

    async def _load_catalog_rows(self, profile: PersonProfile) -> list[dict[str, Any]]:
        """Fetch lightweight SQL hint rows without hydrating full EffectiveFood objects."""
        repo = self._food_repo
        if repo is None:
            candidate = getattr(self._resolver, "_food_repo", None)
            if isinstance(candidate, _CatalogHintFoodRepository):
                repo = candidate

        if repo is not None:
            return await repo.list_catalog_hint_rows(limit=_DEFAULT_CATALOG_LIMIT)

        # Fallback for stub resolvers without a SQL repository reference
        foods = await self._resolver.list_vault_foods(
            person_id=profile.person_id, limit=_DEFAULT_CATALOG_LIMIT
        )
        return [
            {
                "food_id": food.food_id,
                "name": food.localized_name("en"),
                "name_it": food.localized_name("it"),
                "category": food.category,
                "preparation_state": food.preparation_state.value,
                "source": food.source.value,
                "verified": food.verified,
            }
            for food in foods
        ]
