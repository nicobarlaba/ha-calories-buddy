"""Two-tier Food Vault repository (Global Food Vault + Person Food Overrides)."""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import aiosqlite

from custom_components.ha_calories_buddy.core.models import (
    EffectiveFood,
    FoodItem,
    FoodPortion,
    FoodSource,
    LabelStandard,
    Macros,
    PersonFoodOverride,
    PreparationState,
)
from custom_components.ha_calories_buddy.core.storage.database import Database
from custom_components.ha_calories_buddy.core.storage.seeder import normalize_text

CATEGORY_GROUPS: dict[str, tuple[str, ...]] = {
    "protein": ("poultry", "red_meat", "fish", "egg"),
    "carbs": ("rice", "pasta", "grains", "oats", "bread", "potatoes"),
    "legumes": ("legumes",),
    "dairy": ("dairy",),
    "produce": ("vegetables", "fruit"),
    "fats": ("oil", "nuts"),
    "other": ("snack", "beverage", "pizza", "prepared_meal", "bakery", "other"),
}

_SQL_IN_CHUNK_SIZE = 450

_LEXICAL_STOP_WORDS = frozenset(
    {
        "di",
        "da",
        "del",
        "della",
        "dello",
        "dei",
        "degli",
        "delle",
        "d",
        "al",
        "alla",
        "allo",
        "ai",
        "agli",
        "alle",
        "con",
        "in",
        "a",
        "e",
        "o",
        "il",
        "lo",
        "la",
        "i",
        "gli",
        "le",
        "un",
        "uno",
        "una",
        "of",
        "with",
        "and",
        "or",
        "the",
        "for",
        "to",
    }
)

_ITALIAN_MODIFIER_PREPS = frozenset(
    {"di", "d", "al", "alla", "allo", "alle", "ai", "con", "del", "della", "delle"}
)

_TRANSFORMER_NOUNS = frozenset(
    {
        "lievito",
        "aceto",
        "olio",
        "farina",
        "amido",
        "fecola",
        "salsa",
        "sugo",
        "crema",
        "sciroppo",
        "aroma",
        "estratto",
        "essenza",
        "polvere",
        "brodo",
        "dado",
        "succo",
        "spremuta",
        "liquore",
        "yeast",
        "vinegar",
        "oil",
        "flour",
        "starch",
        "sauce",
        "cream",
        "syrup",
        "flavoring",
        "flavouring",
        "extract",
        "essence",
        "powder",
        "broth",
        "stock",
        "juice",
        "liqueur",
    }
)

_STRICT_LIQUID_UNIT_CANONICAL: dict[str, str] = {
    "ml": "ml",
    "l": "l",
    "lt": "l",
    "litro": "l",
    "litri": "l",
    "glass": "cup",
    "bicchiere": "cup",
    "bicchieri": "cup",
    "calice": "cup",
    "calici": "cup",
    "lattina": "can",
    "lattine": "can",
    "bottle": "bottle",
    "bottiglia": "bottle",
    "bottiglie": "bottle",
    "pint": "pint",
    "pinta": "pint",
    "pinte": "pint",
}

_STRICT_LIQUID_UNIT_ALIASES = frozenset(_STRICT_LIQUID_UNIT_CANONICAL.keys())
_LIQUID_CATEGORIES = frozenset({"beverage", "oil", "dairy"})
_LIQUID_NAME_HINTS = frozenset(
    {
        "brodo",
        "broth",
        "salsa",
        "sauce",
        "passata",
        "aceto",
        "vinegar",
        "sciroppo",
        "syrup",
        "latte",
        "milk",
        "succo",
        "juice",
        "spremuta",
        "birra",
        "beer",
        "vino",
        "wine",
        "caffe",
        "coffee",
        "te",
        "tea",
    }
)

_UPSERT_GLOBAL_FOOD_SQL = """
    INSERT INTO global_foods (
        food_id, name, name_it, normalized_name, aliases_text,
        brand, normalized_brand, barcode_ean, category,
        preparation_state, kcal_per_100g, protein_per_100g,
        carbs_per_100g, fat_per_100g, fiber_per_100g, sugars_per_100g,
        label_standard, yield_factor, source, verified,
        atwater_warning, updated_at
    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    ON CONFLICT(food_id) DO UPDATE SET
        name = excluded.name,
        name_it = COALESCE(excluded.name_it, global_foods.name_it),
        normalized_name = excluded.normalized_name,
        aliases_text = CASE
            WHEN excluded.aliases_text = '' THEN global_foods.aliases_text
            ELSE excluded.aliases_text
        END,
        brand = excluded.brand,
        normalized_brand = excluded.normalized_brand,
        barcode_ean = COALESCE(excluded.barcode_ean, global_foods.barcode_ean),
        category = excluded.category,
        preparation_state = excluded.preparation_state,
        kcal_per_100g = excluded.kcal_per_100g,
        protein_per_100g = excluded.protein_per_100g,
        carbs_per_100g = excluded.carbs_per_100g,
        fat_per_100g = excluded.fat_per_100g,
        fiber_per_100g = excluded.fiber_per_100g,
        sugars_per_100g = excluded.sugars_per_100g,
        label_standard = excluded.label_standard,
        yield_factor = excluded.yield_factor,
        source = excluded.source,
        verified = excluded.verified,
        atwater_warning = excluded.atwater_warning,
        updated_at = excluded.updated_at
"""

_UPSERT_PORTION_SQL = """
    INSERT INTO food_portions (portion_id, food_id, unit_name, grams, description)
    VALUES (?, ?, ?, ?, ?)
    ON CONFLICT(food_id, unit_name) DO UPDATE SET
        grams = excluded.grams,
        description = excluded.description
"""


@dataclass(frozen=True, slots=True)
class _PreparedCandidate:
    """Pre-normalized candidate metadata to avoid repeated normalization during scoring."""

    food: EffectiveFood
    names: tuple[str, ...]
    name_tokens: tuple[frozenset[str], ...]
    content_tokens: tuple[tuple[str, ...], ...]
    content_sets: tuple[frozenset[str], ...]
    norm_brand: str
    norm_alias: str


class FoodRepository:
    """Repository for global foods, portions, and per-person food overrides."""

    def __init__(self, db: Database) -> None:
        self._db = db

    @staticmethod
    def _expand_categories(category: str | None) -> tuple[str, ...]:
        if not category:
            return ()
        key = category.strip().lower()
        if not key or key == "all":
            return ()
        return CATEGORY_GROUPS.get(key, (key,))

    async def get_by_id(self, food_id: str) -> FoodItem | None:
        """Fetch a global food item by ID."""
        row = await self._db.fetch_one(
            "SELECT * FROM global_foods WHERE food_id = ?",
            (food_id,),
        )
        if row is None:
            return None
        portions = await self._get_portions_for_food(food_id)
        return self._row_to_food(row, portions)

    async def get_override(
        self, person_id: str, food_id: str
    ) -> PersonFoodOverride | None:
        """Fetch a person's override for a given food if one exists."""
        row = await self._db.fetch_one(
            "SELECT * FROM person_food_overrides WHERE person_id = ? AND food_id = ?",
            (person_id, food_id),
        )
        if row is None:
            return None
        return self._row_to_override(row)

    async def get_effective_food(
        self, food_id: str, person_id: str | None = None
    ) -> EffectiveFood | None:
        """Return a FoodItem merged with any per-person override."""
        food = await self.get_by_id(food_id)
        if food is None:
            return None
        override = await self.get_override(person_id, food_id) if person_id else None
        return self._merge_effective_food(food, override)

    async def get_by_barcode(
        self, ean: str, person_id: str | None = None
    ) -> EffectiveFood | None:
        """Look up a food by EAN/UPC barcode, applying person override if present."""
        clean_ean = ean.strip()
        if not clean_ean:
            return None
        row = await self._db.fetch_one(
            "SELECT * FROM global_foods WHERE barcode_ean = ?",
            (clean_ean,),
        )
        if row is None:
            return None
        portions = await self._get_portions_for_food(row["food_id"])
        food = self._row_to_food(row, portions)
        override = (
            await self.get_override(person_id, food.food_id) if person_id else None
        )
        return self._merge_effective_food(food, override)

    async def list_foods(
        self,
        person_id: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[EffectiveFood]:
        """List foods from the Global Vault merged with optional person overrides."""
        rows = await self._db.fetch_all(
            """
            SELECT * FROM global_foods
            ORDER BY verified DESC, name ASC
            LIMIT ? OFFSET ?
            """,
            (limit, offset),
        )
        return await self._hydrate_rows(rows, person_id)

    async def get_effective_foods_by_ids(
        self,
        food_ids: Sequence[str],
        person_id: str | None = None,
    ) -> dict[str, EffectiveFood]:
        """Batch-fetch effective foods (merged with person overrides) by food_id."""
        unique_ids = list(dict.fromkeys(fid for fid in food_ids if fid))
        if not unique_ids:
            return {}

        result: dict[str, EffectiveFood] = {}
        for chunk in self._chunked(unique_ids, _SQL_IN_CHUNK_SIZE):
            placeholders = ",".join("?" for _ in chunk)
            rows = await self._db.fetch_all(
                f"SELECT * FROM global_foods WHERE food_id IN ({placeholders})",
                tuple(chunk),
            )
            hydrated = await self._hydrate_rows(rows, person_id)
            for ef in hydrated:
                result[ef.food_id] = ef
        return result

    async def get_effective_foods_by_barcodes(
        self,
        barcodes: Sequence[str],
        person_id: str | None = None,
    ) -> dict[str, EffectiveFood]:
        """Batch-fetch effective foods (merged with person overrides) by barcode_ean."""
        unique_barcodes = list(
            dict.fromkeys(b.strip() for b in barcodes if b and b.strip())
        )
        if not unique_barcodes:
            return {}

        result: dict[str, EffectiveFood] = {}
        for chunk in self._chunked(unique_barcodes, _SQL_IN_CHUNK_SIZE):
            placeholders = ",".join("?" for _ in chunk)
            rows = await self._db.fetch_all(
                f"SELECT * FROM global_foods WHERE barcode_ean IN ({placeholders})",
                tuple(chunk),
            )
            hydrated = await self._hydrate_rows(rows, person_id)
            for ef in hydrated:
                if ef.barcode_ean:
                    result[ef.barcode_ean] = ef
        return result

    async def list_catalog_hint_rows(self, limit: int = 400) -> list[dict[str, Any]]:
        """Return lightweight SQL projection rows for planner prompt catalog hints."""
        safe_limit = int(limit)
        if safe_limit <= 0:
            return []
        rows = await self._db.fetch_all(
            """
            SELECT food_id, name, name_it, category, preparation_state, source, verified
            FROM global_foods
            ORDER BY verified DESC, (source = 'seed') DESC, name ASC
            LIMIT ?
            """,
            (safe_limit,),
        )
        return [
            {
                "food_id": str(row["food_id"]),
                "name": str(row["name"]),
                "name_it": str(row["name_it"]) if row["name_it"] is not None else None,
                "category": str(row["category"]),
                "preparation_state": str(row["preparation_state"]),
                "source": str(row["source"]),
                "verified": bool(row["verified"]),
            }
            for row in rows
        ]

    async def list_foods_paginated(
        self,
        person_id: str | None = None,
        *,
        query: str = "",
        brand: str | None = None,
        category: str | None = None,
        sort: str = "relevance",
        limit: int = 20,
        offset: int = 0,
        language: str = "en",
    ) -> tuple[list[EffectiveFood], int]:
        """Search or browse the Global Vault with deterministic pagination and category filtering."""
        safe_limit = max(1, min(100, int(limit)))
        safe_offset = max(0, int(offset))
        categories = self._expand_categories(category)
        norm_q = normalize_text(query)
        norm_brand = normalize_text(brand) if brand else ""
        sort_key = (sort or "relevance").strip().lower()

        if not norm_q and not norm_brand:
            where_sql = ""
            params: list[str | int] = []
            if categories:
                placeholders = ",".join("?" for _ in categories)
                where_sql = f"WHERE category IN ({placeholders})"
                params.extend(categories)

            count_row = await self._db.fetch_one(
                f"SELECT COUNT(*) AS cnt FROM global_foods {where_sql}",
                tuple(params),
            )
            total = int(count_row["cnt"]) if count_row is not None else 0
            order_col = (
                "COALESCE(name_it, name)" if language == "it" else "name"
            )
            sort_sql_map = {
                "name_asc": f"{order_col} ASC, verified DESC",
                "kcal_asc": f"kcal_per_100g ASC, {order_col} ASC",
                "kcal_desc": f"kcal_per_100g DESC, {order_col} ASC",
                "protein_desc": f"protein_per_100g DESC, {order_col} ASC",
            }
            order_sql = sort_sql_map.get(sort_key, f"verified DESC, {order_col} ASC")
            rows = await self._db.fetch_all(
                f"""
                SELECT * FROM global_foods
                {where_sql}
                ORDER BY {order_sql}
                LIMIT ? OFFSET ?
                """,
                tuple([*params, safe_limit, safe_offset]),
            )
            items = await self._hydrate_rows(rows, person_id)
            return items, total

        matches = await self.search(
            query,
            person_id=person_id,
            brand=brand,
            limit=200,
            categories=categories or None,
        )
        if sort_key == "name_asc":
            matches.sort(
                key=lambda ef: ((ef.name_it or ef.name) if language == "it" else ef.name).lower()
            )
        elif sort_key == "kcal_asc":
            matches.sort(key=lambda ef: ef.macros_per_100g.kcal)
        elif sort_key == "kcal_desc":
            matches.sort(key=lambda ef: ef.macros_per_100g.kcal, reverse=True)
        elif sort_key == "protein_desc":
            matches.sort(key=lambda ef: ef.macros_per_100g.protein_g, reverse=True)
        total = len(matches)
        return matches[safe_offset : safe_offset + safe_limit], total

    async def search(
        self,
        query: str,
        person_id: str | None = None,
        brand: str | None = None,
        limit: int = 20,
        *,
        categories: Sequence[str] | None = None,
    ) -> list[EffectiveFood]:
        """Search foods via FTS5 across names, aliases, brands, and personal preferred aliases."""
        norm_q = normalize_text(query)
        norm_brand = normalize_text(brand) if brand else ""
        norm_categories = (
            tuple(dict.fromkeys(c.strip().lower() for c in categories if c and c.strip()))
            if categories
            else ()
        )
        safe_limit = max(1, int(limit))

        if not norm_q and not norm_brand:
            if not norm_categories:
                return await self.list_foods(person_id=person_id, limit=safe_limit)
            placeholders = ",".join("?" for _ in norm_categories)
            rows = await self._db.fetch_all(
                f"""
                SELECT * FROM global_foods
                WHERE category IN ({placeholders})
                ORDER BY verified DESC, name ASC
                LIMIT ?
                """,
                tuple([*norm_categories, safe_limit]),
            )
            return await self._hydrate_rows(rows, person_id)

        search_source = norm_q or norm_brand
        tokens = self._extract_search_tokens(search_source)
        fts_terms = self._build_fts_terms(tokens)
        sql_limit = max(safe_limit, 100)

        fts_rows: list[aiosqlite.Row] = []
        if fts_terms:
            fts_rows = await self._fts_query_rows(
                " AND ".join(fts_terms), norm_categories, sql_limit
            )
            if not fts_rows and len(fts_terms) > 1:
                fts_rows = await self._fts_query_rows(
                    " OR ".join(fts_terms), norm_categories, sql_limit
                )

            if norm_q and norm_brand:
                brand_terms = self._build_fts_terms(
                    self._extract_search_tokens(norm_brand)
                )
                if brand_terms:
                    combined_terms = list(dict.fromkeys([*fts_terms, *brand_terms]))[:8]
                    branded_rows = await self._fts_query_rows(
                        " AND ".join(combined_terms), norm_categories, sql_limit
                    )
                    if branded_rows:
                        fts_rows = [*fts_rows, *branded_rows]

        override_rows: list[aiosqlite.Row] = []
        if person_id and tokens:
            override_rows = await self._search_person_override_rows(
                person_id, tokens, norm_categories
            )

        rows_by_id: dict[str, aiosqlite.Row] = {}
        for row in fts_rows:
            rows_by_id.setdefault(str(row["food_id"]), row)
        for row in override_rows:
            rows_by_id.setdefault(str(row["food_id"]), row)

        # Safe substring LIKE fallback if FTS5 prefix terms and personal aliases found nothing
        if not rows_by_id and tokens:
            fallback_rows = await self._like_fallback_rows(
                tokens, norm_categories, sql_limit
            )
            for row in fallback_rows:
                rows_by_id.setdefault(str(row["food_id"]), row)

        if not rows_by_id:
            return []

        candidates = await self._hydrate_rows(list(rows_by_id.values()), person_id)
        q_tokens = frozenset(norm_q.split())
        q_content = self._extract_content_tokens(norm_q) if norm_q else ()
        q_content_set = frozenset(q_content)
        scored_pairs: list[tuple[float, EffectiveFood]] = []
        for ef in candidates:
            prepared = self._prepare_candidate(ef)
            lex = (
                self._prepared_lexical_score(
                    prepared,
                    norm_q,
                    q_tokens,
                    q_content=q_content,
                    q_content_set=q_content_set,
                )
                if norm_q
                else 0.0
            )
            if norm_q and q_content_set and lex <= 0.0:
                if not (norm_brand and self._prepared_matches_brand(prepared, norm_brand)):
                    continue
            scored_pairs.append(
                (
                    self._score_prepared(
                        prepared,
                        norm_q,
                        q_tokens,
                        norm_brand,
                        lexical_override=lex,
                    ),
                    ef,
                )
            )
        scored_pairs.sort(key=lambda pair: pair[0], reverse=True)
        return [ef for _, ef in scored_pairs[:safe_limit]]

    async def find_best_match(
        self,
        name: str,
        brand: str | None = None,
        person_id: str | None = None,
        preferred_state: PreparationState | None = None,
        strict_brand: bool = False,
        unit: str | None = None,
    ) -> EffectiveFood | None:
        """Find the single best matching food in local Vault/Overrides."""
        candidates = await self.search(name, person_id=person_id, brand=brand, limit=25)
        if not candidates:
            return None

        norm_q = normalize_text(name)
        q_tokens = frozenset(norm_q.split())
        q_content = self._extract_content_tokens(norm_q)
        q_content_set = frozenset(q_content)
        norm_brand = normalize_text(brand) if brand else ""

        prepared = [self._prepare_candidate(c) for c in candidates]
        if strict_brand and norm_brand:
            prepared = [
                p for p in prepared if self._prepared_matches_brand(p, norm_brand)
            ]
            if not prepared:
                return None

        best_food: EffectiveFood | None = None
        best_score = float("-inf")
        for prep in prepared:
            lexical = self._prepared_lexical_score(
                prep,
                norm_q,
                q_tokens,
                q_content=q_content,
                q_content_set=q_content_set,
            )
            effective_lexical = lexical
            if lexical < 80.0 and self._is_liquid_unit_mismatch(prep, unit):
                effective_lexical = max(0.0, lexical - 15.0)
            # Require sufficient lexical similarity (30.0+ on F1/Jaccard scale)
            if norm_q and effective_lexical < 30.0:
                continue
            total = self._score_prepared(
                prep,
                norm_q,
                q_tokens,
                norm_brand,
                preferred_state=preferred_state,
                lexical_override=lexical,
                unit=unit,
            )
            if total > best_score:
                best_score = total
                best_food = prep.food

        return best_food

    async def upsert_global_food(
        self, food: FoodItem, *, replace_portions: bool = False
    ) -> FoodItem:
        """Insert or update a food item and its standard portions in the Global Vault."""
        saved = await self.upsert_global_foods_batch(
            [food], replace_portions=replace_portions
        )
        return saved[0] if saved else food

    async def upsert_global_foods_batch(
        self,
        foods: Sequence[FoodItem],
        *,
        replace_portions: bool = False,
    ) -> list[FoodItem]:
        """Insert or update multiple global foods atomically in a single transaction.

        Handles barcode_ean UNIQUE conflicts safely by updating the existing
        barcode owner when an incoming food_id is new, or clearing the
        conflicting barcode when both food_ids already exist.
        """
        if not foods:
            return []

        now = datetime.now(UTC).isoformat()
        incoming_ids = list(dict.fromkeys(f.food_id for f in foods))
        incoming_barcodes = list(
            dict.fromkeys(
                cleaned
                for f in foods
                if f.barcode_ean and (cleaned := f.barcode_ean.strip())
            )
        )

        resolved_ids: list[str] = []
        async with self._db.transaction() as conn:
            existing_ids: set[str] = set()
            id_to_barcode: dict[str, str] = {}
            for chunk in self._chunked(incoming_ids, _SQL_IN_CHUNK_SIZE):
                placeholders = ",".join("?" for _ in chunk)
                async with conn.execute(
                    f"SELECT food_id, barcode_ean FROM global_foods WHERE food_id IN ({placeholders})",
                    tuple(chunk),
                ) as cursor:
                    for row in await cursor.fetchall():
                        fid = str(row["food_id"])
                        existing_ids.add(fid)
                        if row["barcode_ean"]:
                            id_to_barcode[fid] = str(row["barcode_ean"])

            barcode_owners: dict[str, str] = {}
            for chunk in self._chunked(incoming_barcodes, _SQL_IN_CHUNK_SIZE):
                placeholders = ",".join("?" for _ in chunk)
                async with conn.execute(
                    f"SELECT food_id, barcode_ean FROM global_foods WHERE barcode_ean IN ({placeholders})",
                    tuple(chunk),
                ) as cursor:
                    for row in await cursor.fetchall():
                        if row["barcode_ean"]:
                            bc = str(row["barcode_ean"])
                            fid = str(row["food_id"])
                            barcode_owners[bc] = fid
                            existing_ids.add(fid)
                            id_to_barcode[fid] = bc

            food_rows: list[tuple[Any, ...]] = []
            portion_rows: list[tuple[str, str, str, float, str]] = []
            replace_target_ids: list[str] = []

            for food in foods:
                clean_barcode = (
                    food.barcode_ean.strip()
                    if food.barcode_ean and food.barcode_ean.strip()
                    else None
                )
                target_food_id = food.food_id
                barcode_to_store = clean_barcode

                if clean_barcode is not None:
                    owner_id = barcode_owners.get(clean_barcode)
                    if owner_id is not None and owner_id != target_food_id:
                        if target_food_id not in existing_ids:
                            # Reuse existing barcode owner to avoid UNIQUE IntegrityError
                            target_food_id = owner_id
                        else:
                            # Both IDs already exist separately: keep owner's barcode
                            barcode_to_store = None

                existing_ids.add(target_food_id)
                if barcode_to_store is not None:
                    prev_bc = id_to_barcode.get(target_food_id)
                    if prev_bc and prev_bc != barcode_to_store:
                        if barcode_owners.get(prev_bc) == target_food_id:
                            del barcode_owners[prev_bc]
                    barcode_owners[barcode_to_store] = target_food_id
                    id_to_barcode[target_food_id] = barcode_to_store

                resolved_ids.append(target_food_id)
                if replace_portions:
                    replace_target_ids.append(target_food_id)

                norm_name = normalize_text(food.name)
                norm_brand = normalize_text(food.brand) if food.brand else None
                aliases_norm = [normalize_text(a) for a in food.aliases]
                aliases_text = "|".join(dict.fromkeys(a for a in aliases_norm if a))
                clean_category = (food.category or "other").strip().lower() or "other"

                food_rows.append(
                    (
                        target_food_id,
                        food.name,
                        food.name_it,
                        norm_name,
                        aliases_text,
                        food.brand,
                        norm_brand,
                        barcode_to_store,
                        clean_category,
                        food.preparation_state.value,
                        food.macros_per_100g.kcal,
                        food.macros_per_100g.protein_g,
                        food.macros_per_100g.carbs_g,
                        food.macros_per_100g.fat_g,
                        food.macros_per_100g.fiber_g,
                        food.macros_per_100g.sugars_g,
                        food.label_standard.value,
                        food.yield_factor,
                        food.source.value,
                        1 if food.verified else 0,
                        1 if food.atwater_warning else 0,
                        now,
                    )
                )

                remapped = target_food_id != food.food_id
                for portion in food.portions:
                    portion_id = (
                        str(uuid.uuid4())
                        if remapped or not portion.portion_id
                        else portion.portion_id
                    )
                    portion_rows.append(
                        (
                            portion_id,
                            target_food_id,
                            portion.unit_name.lower(),
                            portion.grams,
                            portion.description,
                        )
                    )

            await conn.executemany(_UPSERT_GLOBAL_FOOD_SQL, food_rows)

            if replace_portions and replace_target_ids:
                unique_replace = list(dict.fromkeys(replace_target_ids))
                for chunk in self._chunked(unique_replace, _SQL_IN_CHUNK_SIZE):
                    placeholders = ",".join("?" for _ in chunk)
                    await conn.execute(
                        f"DELETE FROM food_portions WHERE food_id IN ({placeholders})",
                        tuple(chunk),
                    )

            if portion_rows:
                await conn.executemany(_UPSERT_PORTION_SQL, portion_rows)

        unique_resolved = list(dict.fromkeys(resolved_ids))
        saved_by_id = await self._get_foods_by_ids(unique_resolved)
        return [saved_by_id[fid] for fid in unique_resolved if fid in saved_by_id]

    async def delete_global_food(self, food_id: str) -> bool:
        """Delete a food from the Global Vault (historical meal logs keep snapshots via ON DELETE SET NULL)."""
        async with self._db.transaction() as conn:
            cursor = await conn.execute(
                "DELETE FROM global_foods WHERE food_id = ?",
                (food_id,),
            )
            return cursor.rowcount > 0

    async def upsert_person_override(
        self, override: PersonFoodOverride
    ) -> PersonFoodOverride:
        """Insert or update a per-person override for a global food."""
        now = datetime.now(UTC).isoformat()
        portions_json = json.dumps(
            {k.lower(): float(v) for k, v in override.custom_portions.items()}
        )

        async with self._db.transaction() as conn:
            await conn.execute(
                """
                INSERT INTO person_food_overrides (
                    override_id, person_id, food_id, preferred_alias,
                    kcal_per_100g, protein_per_100g, carbs_per_100g,
                    fat_per_100g, fiber_per_100g, sugars_per_100g, yield_factor,
                    custom_portions_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(person_id, food_id) DO UPDATE SET
                    preferred_alias = COALESCE(excluded.preferred_alias, person_food_overrides.preferred_alias),
                    kcal_per_100g = COALESCE(excluded.kcal_per_100g, person_food_overrides.kcal_per_100g),
                    protein_per_100g = COALESCE(excluded.protein_per_100g, person_food_overrides.protein_per_100g),
                    carbs_per_100g = COALESCE(excluded.carbs_per_100g, person_food_overrides.carbs_per_100g),
                    fat_per_100g = COALESCE(excluded.fat_per_100g, person_food_overrides.fat_per_100g),
                    fiber_per_100g = COALESCE(excluded.fiber_per_100g, person_food_overrides.fiber_per_100g),
                    sugars_per_100g = COALESCE(excluded.sugars_per_100g, person_food_overrides.sugars_per_100g),
                    yield_factor = COALESCE(excluded.yield_factor, person_food_overrides.yield_factor),
                    custom_portions_json = excluded.custom_portions_json,
                    updated_at = excluded.updated_at
                """,
                (
                    override.override_id,
                    override.person_id,
                    override.food_id,
                    override.preferred_alias,
                    override.kcal_per_100g,
                    override.protein_g_per_100g,
                    override.carbs_g_per_100g,
                    override.fat_g_per_100g,
                    override.fiber_g_per_100g,
                    override.sugars_g_per_100g,
                    override.yield_factor,
                    portions_json,
                    now,
                ),
            )

        stored = await self.get_override(override.person_id, override.food_id)
        return stored or override

    async def verify_food(self, food_id: str, verified: bool = True) -> None:
        """Mark a global food as verified (clearing warning when explicitly confirmed)."""
        await self._db.execute(
            """
            UPDATE global_foods
            SET verified = ?, atwater_warning = CASE WHEN ? = 1 THEN 0 ELSE atwater_warning END,
                updated_at = ?
            WHERE food_id = ?
            """,
            (1 if verified else 0, 1 if verified else 0, datetime.now(UTC).isoformat(), food_id),
        )

    async def _get_portions_for_food(self, food_id: str) -> list[FoodPortion]:
        rows = await self._db.fetch_all(
            "SELECT * FROM food_portions WHERE food_id = ?",
            (food_id,),
        )
        return [
            FoodPortion(
                portion_id=row["portion_id"],
                food_id=row["food_id"],
                unit_name=row["unit_name"],
                grams=float(row["grams"]),
                description=row["description"],
            )
            for row in rows
        ]

    async def _hydrate_rows(
        self, rows: list[aiosqlite.Row], person_id: str | None
    ) -> list[EffectiveFood]:
        if not rows:
            return []
        food_ids = [row["food_id"] for row in rows]
        placeholders = ",".join("?" for _ in food_ids)

        portion_rows = await self._db.fetch_all(
            f"SELECT * FROM food_portions WHERE food_id IN ({placeholders})",
            tuple(food_ids),
        )
        portions_by_food: dict[str, list[FoodPortion]] = {}
        for pr in portion_rows:
            portions_by_food.setdefault(pr["food_id"], []).append(
                FoodPortion(
                    portion_id=pr["portion_id"],
                    food_id=pr["food_id"],
                    unit_name=pr["unit_name"],
                    grams=float(pr["grams"]),
                    description=pr["description"],
                )
            )

        overrides_by_food: dict[str, PersonFoodOverride] = {}
        if person_id:
            override_rows = await self._db.fetch_all(
                f"SELECT * FROM person_food_overrides WHERE person_id = ? AND food_id IN ({placeholders})",
                tuple([person_id, *food_ids]),
            )
            for ovr in override_rows:
                overrides_by_food[ovr["food_id"]] = self._row_to_override(ovr)

        result: list[EffectiveFood] = []
        for row in rows:
            fid = row["food_id"]
            food = self._row_to_food(row, portions_by_food.get(fid, []))
            result.append(self._merge_effective_food(food, overrides_by_food.get(fid)))
        return result

    @staticmethod
    def _row_to_food(row: aiosqlite.Row, portions: list[FoodPortion]) -> FoodItem:
        aliases_raw = row["aliases_text"] or ""
        aliases = [a for a in aliases_raw.split("|") if a]
        row_keys = row.keys()
        name_it = row["name_it"] if "name_it" in row_keys else None
        sugars_per_100g = (
            float(row["sugars_per_100g"])
            if "sugars_per_100g" in row_keys and row["sugars_per_100g"] is not None
            else None
        )
        return FoodItem(
            food_id=row["food_id"],
            name=row["name"],
            name_it=name_it,
            normalized_name=row["normalized_name"],
            aliases=aliases,
            brand=row["brand"],
            barcode_ean=row["barcode_ean"],
            category=row["category"],
            preparation_state=PreparationState(row["preparation_state"]),
            macros_per_100g=Macros(
                kcal=float(row["kcal_per_100g"]),
                protein_g=float(row["protein_per_100g"]),
                carbs_g=float(row["carbs_per_100g"]),
                fat_g=float(row["fat_per_100g"]),
                fiber_g=(
                    float(row["fiber_per_100g"])
                    if row["fiber_per_100g"] is not None
                    else None
                ),
                sugars_g=sugars_per_100g,
            ),
            label_standard=LabelStandard(row["label_standard"]),
            yield_factor=float(row["yield_factor"]),
            source=FoodSource(row["source"]),
            verified=bool(row["verified"]),
            atwater_warning=bool(row["atwater_warning"]),
            portions=portions,
            updated_at=datetime.fromisoformat(row["updated_at"]),
        )

    @staticmethod
    def _row_to_override(row: aiosqlite.Row) -> PersonFoodOverride:
        custom_portions_raw = json.loads(row["custom_portions_json"] or "{}")
        row_keys = row.keys()
        sugars_g_per_100g = (
            float(row["sugars_per_100g"])
            if "sugars_per_100g" in row_keys and row["sugars_per_100g"] is not None
            else None
        )
        return PersonFoodOverride(
            override_id=row["override_id"],
            person_id=row["person_id"],
            food_id=row["food_id"],
            preferred_alias=row["preferred_alias"],
            kcal_per_100g=(
                float(row["kcal_per_100g"]) if row["kcal_per_100g"] is not None else None
            ),
            protein_g_per_100g=(
                float(row["protein_per_100g"])
                if row["protein_per_100g"] is not None
                else None
            ),
            carbs_g_per_100g=(
                float(row["carbs_per_100g"])
                if row["carbs_per_100g"] is not None
                else None
            ),
            fat_g_per_100g=(
                float(row["fat_per_100g"])
                if row["fat_per_100g"] is not None
                else None
            ),
            fiber_g_per_100g=(
                float(row["fiber_per_100g"])
                if row["fiber_per_100g"] is not None
                else None
            ),
            sugars_g_per_100g=sugars_g_per_100g,
            yield_factor=(
                float(row["yield_factor"]) if row["yield_factor"] is not None else None
            ),
            custom_portions={str(k).lower(): float(v) for k, v in custom_portions_raw.items()},
            updated_at=datetime.fromisoformat(row["updated_at"]),
        )

    @staticmethod
    def _merge_effective_food(
        food: FoodItem, override: PersonFoodOverride | None
    ) -> EffectiveFood:
        base_macros = food.macros_per_100g
        food_portions = {p.unit_name.lower(): p.grams for p in food.portions}

        if override is None:
            return EffectiveFood(
                food_id=food.food_id,
                name=food.name,
                name_it=food.name_it,
                normalized_name=food.normalized_name,
                aliases=food.aliases,
                brand=food.brand,
                barcode_ean=food.barcode_ean,
                category=food.category,
                preparation_state=food.preparation_state,
                macros_per_100g=base_macros,
                label_standard=food.label_standard,
                yield_factor=food.yield_factor,
                source=food.source,
                verified=food.verified,
                atwater_warning=food.atwater_warning,
                has_override=False,
                food_portions=food_portions,
                person_portions={},
            )

        merged_macros = Macros(
            kcal=(
                override.kcal_per_100g
                if override.kcal_per_100g is not None
                else base_macros.kcal
            ),
            protein_g=(
                override.protein_g_per_100g
                if override.protein_g_per_100g is not None
                else base_macros.protein_g
            ),
            carbs_g=(
                override.carbs_g_per_100g
                if override.carbs_g_per_100g is not None
                else base_macros.carbs_g
            ),
            fat_g=(
                override.fat_g_per_100g
                if override.fat_g_per_100g is not None
                else base_macros.fat_g
            ),
            fiber_g=(
                override.fiber_g_per_100g
                if override.fiber_g_per_100g is not None
                else base_macros.fiber_g
            ),
            sugars_g=(
                override.sugars_g_per_100g
                if override.sugars_g_per_100g is not None
                else base_macros.sugars_g
            ),
        )
        return EffectiveFood(
            food_id=food.food_id,
            name=food.name,
            name_it=food.name_it,
            normalized_name=food.normalized_name,
            aliases=food.aliases,
            preferred_alias=override.preferred_alias,
            brand=food.brand,
            barcode_ean=food.barcode_ean,
            category=food.category,
            preparation_state=food.preparation_state,
            macros_per_100g=merged_macros,
            label_standard=food.label_standard,
            yield_factor=(
                override.yield_factor
                if override.yield_factor is not None
                else food.yield_factor
            ),
            source=food.source,
            verified=food.verified,
            atwater_warning=food.atwater_warning,
            has_override=True,
            food_portions=food_portions,
            person_portions=dict(override.custom_portions),
        )

    @staticmethod
    def _chunked(items: Sequence[str], size: int) -> Iterator[Sequence[str]]:
        for idx in range(0, len(items), size):
            yield items[idx : idx + size]

    @staticmethod
    def _extract_search_tokens(normalized_text: str) -> list[str]:
        raw_tokens = normalized_text.split()
        if not raw_tokens:
            return []
        non_stop = [
            t
            for t in raw_tokens
            if (len(t) >= 2 or t.isdigit()) and t not in _LEXICAL_STOP_WORDS
        ]
        if non_stop:
            return non_stop
        tokens = [t for t in raw_tokens if len(t) >= 2 or t.isdigit()]
        return tokens if tokens else raw_tokens

    @staticmethod
    def _build_fts_terms(tokens: Sequence[str]) -> list[str]:
        terms: list[str] = []
        for tok in tokens[:8]:
            cleaned = tok.replace('"', "").strip()
            if cleaned:
                terms.append(f'"{cleaned}"*')
        return terms

    async def _fts_query_rows(
        self,
        fts_expr: str,
        categories: tuple[str, ...],
        sql_limit: int,
    ) -> list[aiosqlite.Row]:
        params: list[str | int] = [fts_expr]
        cat_sql = ""
        if categories:
            placeholders = ",".join("?" for _ in categories)
            cat_sql = f"AND gf.category IN ({placeholders})"
            params.extend(categories)
        params.append(sql_limit)
        return await self._db.fetch_all(
            f"""
            SELECT gf.*
            FROM global_foods_fts
            JOIN global_foods gf ON gf.rowid = global_foods_fts.rowid
            WHERE global_foods_fts MATCH ?
              {cat_sql}
            ORDER BY gf.verified DESC, bm25(global_foods_fts)
            LIMIT ?
            """,
            tuple(params),
        )

    async def _search_person_override_rows(
        self,
        person_id: str,
        tokens: Sequence[str],
        categories: tuple[str, ...],
    ) -> list[aiosqlite.Row]:
        params: list[str] = [person_id]
        cat_sql = ""
        if categories:
            placeholders = ",".join("?" for _ in categories)
            cat_sql = f"AND gf.category IN ({placeholders})"
            params.extend(categories)
        rows = await self._db.fetch_all(
            f"""
            SELECT gf.*, pfo.preferred_alias AS _pfo_alias
            FROM person_food_overrides pfo
            JOIN global_foods gf ON gf.food_id = pfo.food_id
            WHERE pfo.person_id = ?
              AND pfo.preferred_alias IS NOT NULL
              AND pfo.preferred_alias != ''
              {cat_sql}
            """,
            tuple(params),
        )
        if not rows:
            return []

        and_matches: list[aiosqlite.Row] = []
        or_matches: list[aiosqlite.Row] = []
        for row in rows:
            norm_alias = normalize_text(str(row["_pfo_alias"] or ""))
            if not norm_alias:
                continue
            if all(tok in norm_alias for tok in tokens):
                and_matches.append(row)
            elif len(tokens) > 1 and any(tok in norm_alias for tok in tokens):
                or_matches.append(row)
        return and_matches if and_matches else or_matches

    async def _like_fallback_rows(
        self,
        tokens: Sequence[str],
        categories: tuple[str, ...],
        sql_limit: int,
    ) -> list[aiosqlite.Row]:
        single_token = len(tokens) == 1
        like_clauses: list[str] = []
        like_params: list[str | int] = []
        for tok in tokens[:5]:
            if single_token and len(tok) >= 4:
                pattern = f"%{tok}%"
                like_clauses.append(
                    "(gf.normalized_name LIKE ? OR gf.aliases_text LIKE ? OR "
                    "LOWER(COALESCE(gf.name_it, '')) LIKE ? OR "
                    "COALESCE(gf.normalized_brand, '') LIKE ?)"
                )
                like_params.extend([pattern, pattern, pattern, pattern])
            else:
                prefix_pat = f"{tok}%"
                word_pat = f"% {tok}%"
                alias_pat = f"%|{tok}%"
                like_clauses.append(
                    "(gf.normalized_name LIKE ? OR gf.normalized_name LIKE ? OR "
                    "gf.aliases_text LIKE ? OR gf.aliases_text LIKE ? OR gf.aliases_text LIKE ? OR "
                    "LOWER(COALESCE(gf.name_it, '')) LIKE ? OR "
                    "LOWER(COALESCE(gf.name_it, '')) LIKE ? OR "
                    "COALESCE(gf.normalized_brand, '') LIKE ? OR "
                    "COALESCE(gf.normalized_brand, '') LIKE ?)"
                )
                like_params.extend(
                    [
                        prefix_pat,
                        word_pat,
                        prefix_pat,
                        word_pat,
                        alias_pat,
                        prefix_pat,
                        word_pat,
                        prefix_pat,
                        word_pat,
                    ]
                )

        cat_sql = ""
        cat_params: list[str | int] = []
        if categories:
            placeholders = ",".join("?" for _ in categories)
            cat_sql = f"AND gf.category IN ({placeholders})"
            cat_params.extend(categories)

        and_where = " AND ".join(like_clauses)
        rows = await self._db.fetch_all(
            f"""
            SELECT gf.*
            FROM global_foods gf
            WHERE ({and_where})
              {cat_sql}
            ORDER BY gf.verified DESC, gf.name ASC
            LIMIT ?
            """,
            tuple([*like_params, *cat_params, sql_limit]),
        )
        if not rows and len(like_clauses) > 1:
            or_where = " OR ".join(like_clauses)
            rows = await self._db.fetch_all(
                f"""
                SELECT gf.*
                FROM global_foods gf
                WHERE ({or_where})
                  {cat_sql}
                ORDER BY gf.verified DESC, gf.name ASC
                LIMIT ?
                """,
                tuple([*like_params, *cat_params, sql_limit]),
            )
        return rows

    async def _get_foods_by_ids(self, food_ids: Sequence[str]) -> dict[str, FoodItem]:
        if not food_ids:
            return {}
        result: dict[str, FoodItem] = {}
        for chunk in self._chunked(food_ids, _SQL_IN_CHUNK_SIZE):
            placeholders = ",".join("?" for _ in chunk)
            rows = await self._db.fetch_all(
                f"SELECT * FROM global_foods WHERE food_id IN ({placeholders})",
                tuple(chunk),
            )
            if not rows:
                continue
            portion_rows = await self._db.fetch_all(
                f"SELECT * FROM food_portions WHERE food_id IN ({placeholders})",
                tuple(chunk),
            )
            portions_by_food: dict[str, list[FoodPortion]] = {}
            for pr in portion_rows:
                portions_by_food.setdefault(str(pr["food_id"]), []).append(
                    FoodPortion(
                        portion_id=pr["portion_id"],
                        food_id=pr["food_id"],
                        unit_name=pr["unit_name"],
                        grams=float(pr["grams"]),
                        description=pr["description"],
                    )
                )
            for row in rows:
                fid = str(row["food_id"])
                result[fid] = self._row_to_food(row, portions_by_food.get(fid, []))
        return result

    @staticmethod
    def _extract_content_tokens(normalized_text: str) -> tuple[str, ...]:
        raw = normalized_text.split()
        if not raw:
            return ()
        content = tuple(tok for tok in raw if tok not in _LEXICAL_STOP_WORDS)
        return content if content else tuple(raw)

    @staticmethod
    def _is_liquid_unit_mismatch(
        prepared: _PreparedCandidate,
        unit: str | None,
    ) -> bool:
        if not unit:
            return False
        raw_unit = unit.strip().lower().rstrip(".")
        canon_unit = _STRICT_LIQUID_UNIT_CANONICAL.get(raw_unit)
        if canon_unit is None:
            return False

        candidate = prepared.food
        if candidate.category.strip().lower() in _LIQUID_CATEGORIES:
            return False

        portion_keys = {raw_unit, canon_unit}
        if any(
            key in candidate.food_portions or key in candidate.person_portions
            for key in portion_keys
        ):
            return False

        if any(tokens & _LIQUID_NAME_HINTS for tokens in prepared.name_tokens):
            return False

        return True

    @classmethod
    def _prepare_candidate(cls, candidate: EffectiveFood) -> _PreparedCandidate:
        norm_alias = (
            normalize_text(candidate.preferred_alias)
            if candidate.preferred_alias
            else ""
        )
        norm_brand = normalize_text(candidate.brand) if candidate.brand else ""
        names_list: list[str] = [
            normalize_text(candidate.normalized_name),
            *(normalize_text(a) for a in candidate.aliases),
        ]
        if candidate.name_it:
            names_list.append(normalize_text(candidate.name_it))
        if norm_alias:
            names_list.append(norm_alias)
        names = tuple(dict.fromkeys(n for n in names_list if n))
        name_tokens = tuple(frozenset(n.split()) for n in names)
        content_tokens = tuple(cls._extract_content_tokens(n) for n in names)
        content_sets = tuple(frozenset(ct) for ct in content_tokens)
        return _PreparedCandidate(
            food=candidate,
            names=names,
            name_tokens=name_tokens,
            content_tokens=content_tokens,
            content_sets=content_sets,
            norm_brand=norm_brand,
            norm_alias=norm_alias,
        )

    @staticmethod
    def _prepared_matches_brand(
        prepared: _PreparedCandidate, norm_brand: str
    ) -> bool:
        if prepared.norm_brand and norm_brand in prepared.norm_brand:
            return True
        if prepared.norm_alias and norm_brand in prepared.norm_alias:
            return True
        return norm_brand in prepared.food.normalized_name

    @classmethod
    def _prepared_lexical_score(
        cls,
        prepared: _PreparedCandidate,
        norm_q: str,
        q_tokens: frozenset[str],
        *,
        q_content: tuple[str, ...] | None = None,
        q_content_set: frozenset[str] | None = None,
    ) -> float:
        if not norm_q:
            return 0.0
        _ = q_tokens
        q_ct = q_content if q_content is not None else cls._extract_content_tokens(norm_q)
        q_set = q_content_set if q_content_set is not None else frozenset(q_ct)
        if not q_set:
            return 0.0

        q_transformers = q_set & _TRANSFORMER_NOUNS
        best = 0.0
        for name, raw_tokens, n_content, n_set in zip(
            prepared.names,
            prepared.name_tokens,
            prepared.content_tokens,
            prepared.content_sets,
            strict=True,
        ):
            if name == norm_q:
                return 100.0
            if n_content == q_ct:
                if 95.0 > best:
                    best = 95.0
                continue

            inter = len(q_set & n_set)
            if inter == 0:
                if name.startswith(norm_q):
                    raw = 18.0
                elif norm_q in name:
                    raw = 12.0
                else:
                    raw = 0.0
                if raw > best:
                    best = raw
                continue

            recall = inter / len(q_set)
            precision = inter / len(n_set)
            f1 = (2.0 * precision * recall) / (precision + recall)
            jaccard = inter / len(q_set | n_set)
            base = 55.0 * f1 + 15.0 * jaccard
            if name.startswith(norm_q + " "):
                base += 10.0

            if recall < 0.5:
                base *= recall

            extra_transformers = (n_set & _TRANSFORMER_NOUNS) - q_transformers
            if n_content[0] in extra_transformers:
                raw = base * 0.15
            elif extra_transformers:
                raw = base * 0.20
            elif len(q_ct) == 1 and n_content[0] not in q_set:
                if raw_tokens & _ITALIAN_MODIFIER_PREPS:
                    raw = base * 0.30
                elif n_content[-1] not in q_set:
                    raw = base * 0.55
                else:
                    raw = base
            else:
                raw = base

            if raw > best:
                best = raw

        return best

    @classmethod
    def _score_prepared(
        cls,
        prepared: _PreparedCandidate,
        norm_q: str,
        q_tokens: frozenset[str],
        norm_brand: str,
        preferred_state: PreparationState | None = None,
        *,
        lexical_override: float | None = None,
        unit: str | None = None,
    ) -> float:
        score = (
            lexical_override
            if lexical_override is not None
            else cls._prepared_lexical_score(prepared, norm_q, q_tokens)
        )
        if norm_brand and cls._prepared_matches_brand(prepared, norm_brand):
            score += 40.0
        candidate = prepared.food
        if candidate.has_override:
            score += 15.0
        if candidate.verified:
            score += 10.0
        if preferred_state and preferred_state != PreparationState.UNSPECIFIED:
            if candidate.preparation_state == preferred_state:
                score += 28.0
            elif {
                candidate.preparation_state,
                preferred_state,
            } == {PreparationState.RAW, PreparationState.COOKED}:
                score -= 12.0
        if cls._is_liquid_unit_mismatch(prepared, unit):
            score -= 20.0
        return score

    @classmethod
    def _matches_brand(cls, candidate: EffectiveFood, norm_brand: str) -> bool:
        return cls._prepared_matches_brand(cls._prepare_candidate(candidate), norm_brand)

    @classmethod
    def _lexical_score(cls, candidate: EffectiveFood, norm_q: str) -> float:
        return cls._prepared_lexical_score(
            cls._prepare_candidate(candidate), norm_q, frozenset(norm_q.split())
        )

    @classmethod
    def _score_candidate(
        cls,
        candidate: EffectiveFood,
        norm_q: str,
        norm_brand: str,
        preferred_state: PreparationState | None = None,
        *,
        unit: str | None = None,
    ) -> float:
        return cls._score_prepared(
            cls._prepare_candidate(candidate),
            norm_q,
            frozenset(norm_q.split()),
            norm_brand,
            preferred_state=preferred_state,
            unit=unit,
        )
