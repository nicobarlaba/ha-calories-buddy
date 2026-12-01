"""Idempotent baseline food catalog seeder."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import unicodedata
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from custom_components.ha_calories_buddy.core.logging import get_logger, log_event
from custom_components.ha_calories_buddy.core.storage.database import Database

_LOGGER = get_logger(__name__)
SEED_FILE = Path(__file__).resolve().parent / "seed_foods.json"


@dataclass(frozen=True, slots=True)
class _PreparedSeedFood:
    """Pre-parsed and pre-normalized baseline food entry ready for bulk insert."""

    food_id: str
    name: str
    name_it: str | None
    normalized_name: str
    aliases_text: str
    category: str
    preparation_state: str
    kcal: float
    protein_g: float
    carbs_g: float
    fat_g: float
    fiber_g: float | None
    sugars_g: float | None
    yield_factor: float
    portions: tuple[tuple[str, float, str], ...]


def normalize_text(value: str) -> str:
    """Normalize food or brand text for accent-insensitive, punctuation-free matching."""
    decomposed = unicodedata.normalize("NFKD", value)
    ascii_only = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    cleaned = re.sub(r"[^a-z0-9\s]", " ", ascii_only.lower())
    return " ".join(cleaned.split())


def _read_seed_bytes_and_hash() -> tuple[bytes, str]:
    """Read raw seed file bytes and compute its SHA-256 hex digest."""
    raw = SEED_FILE.read_bytes()
    return raw, hashlib.sha256(raw).hexdigest()


def _parse_seed_foods(raw_bytes: bytes) -> list[_PreparedSeedFood]:
    """Parse seed JSON and precompute normalized names/aliases off the event loop."""
    raw_items: list[dict[str, Any]] = json.loads(raw_bytes.decode("utf-8"))
    prepared: list[_PreparedSeedFood] = []
    for item in raw_items:
        food_id = str(item["food_id"])
        name = str(item["name"])
        raw_name_it = item.get("name_it")
        name_it = str(raw_name_it) if raw_name_it is not None else None
        aliases_norm = [normalize_text(str(a)) for a in item.get("aliases", [])]
        if name_it:
            aliases_norm.append(normalize_text(name_it))
        aliases_text = "|".join(dict.fromkeys(a for a in aliases_norm if a))
        fiber_raw = item.get("fiber_g")
        sugars_raw = item.get("sugars_g")
        category_norm = str(item.get("category", "other")).strip().lower() or "other"
        portions = tuple(
            (
                str(portion["unit_name"]).lower(),
                float(portion["grams"]),
                str(portion.get("description", "")),
            )
            for portion in item.get("portions", [])
        )
        prepared.append(
            _PreparedSeedFood(
                food_id=food_id,
                name=name,
                name_it=name_it,
                normalized_name=normalize_text(name),
                aliases_text=aliases_text,
                category=category_norm,
                preparation_state=str(item.get("preparation_state", "ready_to_eat")),
                kcal=float(item["kcal"]),
                protein_g=float(item["protein_g"]),
                carbs_g=float(item["carbs_g"]),
                fat_g=float(item["fat_g"]),
                fiber_g=float(fiber_raw) if fiber_raw is not None else None,
                sugars_g=float(sugars_raw) if sugars_raw is not None else None,
                yield_factor=float(item.get("yield_factor", 1.0)),
                portions=portions,
            )
        )
    return prepared


async def seed_database_if_empty(db: Database) -> int:
    """Load baseline seed foods idempotently without overwriting user modifications."""
    raw_bytes, file_hash = await asyncio.to_thread(_read_seed_bytes_and_hash)

    meta_row = await db.fetch_one(
        """
        SELECT
            (SELECT value FROM app_meta WHERE key = 'seed_foods_sha256') AS saved_hash,
            (SELECT value FROM app_meta WHERE key = 'seed_foods_count') AS saved_cnt,
            (SELECT value FROM app_meta WHERE key = 'seed_foods_null_it_count') AS saved_null_it,
            (SELECT value FROM app_meta WHERE key = 'seed_foods_null_sugars_count') AS saved_null_sugars,
            COUNT(*) AS cur_cnt,
            COALESCE(SUM(CASE WHEN name_it IS NULL THEN 1 ELSE 0 END), 0) AS cur_null_it,
            COALESCE(SUM(CASE WHEN sugars_per_100g IS NULL THEN 1 ELSE 0 END), 0) AS cur_null_sugars
        FROM global_foods
        WHERE source = 'seed'
        """
    )
    if meta_row is not None:
        cur_cnt = int(meta_row["cur_cnt"])
        cur_null_it = int(meta_row["cur_null_it"])
        cur_null_sugars = int(meta_row["cur_null_sugars"])
        if (
            meta_row["saved_hash"] == file_hash
            and meta_row["saved_cnt"] == str(cur_cnt)
            and meta_row["saved_null_it"] == str(cur_null_it)
            and meta_row["saved_null_sugars"] == str(cur_null_sugars)
        ):
            return 0

    prepared_items = await asyncio.to_thread(_parse_seed_foods, raw_bytes)
    now = datetime.now(UTC).isoformat()
    inserted = 0
    backfilled = 0

    async with db.transaction() as conn:
        async with conn.execute(
            "SELECT food_id, source, name_it, aliases_text, sugars_per_100g FROM global_foods"
        ) as cursor:
            existing_foods: dict[str, tuple[str, str | None, str, float | None]] = {
                str(row["food_id"]): (
                    str(row["source"]),
                    str(row["name_it"]) if row["name_it"] is not None else None,
                    str(row["aliases_text"]),
                    (
                        float(row["sugars_per_100g"])
                        if row["sugars_per_100g"] is not None
                        else None
                    ),
                )
                for row in await cursor.fetchall()
            }

        async with conn.execute(
            "SELECT food_id, lower(unit_name) AS unit_name FROM food_portions"
        ) as pcursor:
            existing_portions: dict[str, set[str]] = {}
            for prow in await pcursor.fetchall():
                existing_portions.setdefault(str(prow["food_id"]), set()).add(
                    str(prow["unit_name"])
                )

        foods_to_insert: list[tuple[Any, ...]] = []
        foods_to_update: list[tuple[str | None, str, float | None, str]] = []
        portions_to_insert: list[tuple[str, str, str, float, str]] = []

        for item in prepared_items:
            existing = existing_foods.get(item.food_id)
            if existing is not None:
                (
                    existing_source,
                    existing_name_it,
                    existing_aliases,
                    existing_sugars,
                ) = existing
                if existing_source == "seed":
                    # Idempotently backfill Italian display names, paired aliases, and sugars on untouched seed rows
                    sugars_mismatch = (
                        (existing_sugars is None) != (item.sugars_g is None)
                        or (
                            existing_sugars is not None
                            and item.sugars_g is not None
                            and abs(existing_sugars - item.sugars_g) > 1e-6
                        )
                    )
                    if (
                        existing_name_it != item.name_it
                        or existing_aliases != item.aliases_text
                        or sugars_mismatch
                    ):
                        foods_to_update.append(
                            (item.name_it, item.aliases_text, item.sugars_g, item.food_id)
                        )
                        existing_foods[item.food_id] = (
                            "seed",
                            item.name_it,
                            item.aliases_text,
                            item.sugars_g,
                        )
                        backfilled += 1
                    # Ensure any newly added seed portions exist on already-seeded rows
                    if item.portions:
                        existing_units = existing_portions.setdefault(
                            item.food_id, set()
                        )
                        for u_name, grams, description in item.portions:
                            if u_name not in existing_units:
                                portions_to_insert.append(
                                    (
                                        str(uuid.uuid4()),
                                        item.food_id,
                                        u_name,
                                        grams,
                                        description,
                                    )
                                )
                                existing_units.add(u_name)
                                backfilled += 1
                continue

            foods_to_insert.append(
                (
                    item.food_id,
                    item.name,
                    item.name_it,
                    item.normalized_name,
                    item.aliases_text,
                    None,
                    None,
                    None,
                    item.category,
                    item.preparation_state,
                    item.kcal,
                    item.protein_g,
                    item.carbs_g,
                    item.fat_g,
                    item.fiber_g,
                    item.sugars_g,
                    "eu",
                    item.yield_factor,
                    "seed",
                    1,
                    0,
                    now,
                )
            )
            existing_foods[item.food_id] = (
                "seed",
                item.name_it,
                item.aliases_text,
                item.sugars_g,
            )
            if item.portions:
                existing_units = existing_portions.setdefault(item.food_id, set())
                for u_name, grams, description in item.portions:
                    if u_name not in existing_units:
                        portions_to_insert.append(
                            (
                                str(uuid.uuid4()),
                                item.food_id,
                                u_name,
                                grams,
                                description,
                            )
                        )
                        existing_units.add(u_name)
            inserted += 1

        if foods_to_insert:
            await conn.executemany(
                """
                INSERT INTO global_foods (
                    food_id, name, name_it, normalized_name, aliases_text,
                    brand, normalized_brand, barcode_ean, category,
                    preparation_state, kcal_per_100g, protein_per_100g,
                    carbs_per_100g, fat_per_100g, fiber_per_100g, sugars_per_100g,
                    label_standard, yield_factor, source, verified,
                    atwater_warning, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                foods_to_insert,
            )

        if foods_to_update:
            await conn.executemany(
                """
                UPDATE global_foods
                SET name_it = ?, aliases_text = ?, sugars_per_100g = ?
                WHERE food_id = ? AND source = 'seed'
                """,
                foods_to_update,
            )

        if portions_to_insert:
            await conn.executemany(
                """
                INSERT OR IGNORE INTO food_portions (
                    portion_id, food_id, unit_name, grams, description
                ) VALUES (?, ?, ?, ?, ?)
                """,
                portions_to_insert,
            )

        async with conn.execute(
            """
            SELECT
                COUNT(*) AS cnt,
                COALESCE(SUM(CASE WHEN name_it IS NULL THEN 1 ELSE 0 END), 0) AS null_it,
                COALESCE(SUM(CASE WHEN sugars_per_100g IS NULL THEN 1 ELSE 0 END), 0) AS null_sugars
            FROM global_foods
            WHERE source = 'seed'
            """
        ) as stat_cursor:
            stat_row = await stat_cursor.fetchone()
        final_cnt = int(stat_row["cnt"]) if stat_row is not None else 0
        final_null_it = int(stat_row["null_it"]) if stat_row is not None else 0
        final_null_sugars = int(stat_row["null_sugars"]) if stat_row is not None else 0

        await conn.executemany(
            """
            INSERT INTO app_meta (key, value) VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            [
                ("seed_foods_sha256", file_hash),
                ("seed_foods_count", str(final_cnt)),
                ("seed_foods_null_it_count", str(final_null_it)),
                ("seed_foods_null_sugars_count", str(final_null_sugars)),
            ],
        )

    if inserted > 0 or backfilled > 0:
        log_event(
            _LOGGER,
            logging.INFO,
            "seed_foods_synced",
            inserted=inserted,
            backfilled=backfilled,
        )
    return inserted
