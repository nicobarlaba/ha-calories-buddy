"""Tests for async SQLite storage, seeding, and two-tier repositories."""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from pathlib import Path

import pytest

from custom_components.ha_calories_buddy.core.models import (
    BiometricSnapshot,
    ConfidenceLevel,
    FoodItem,
    FoodPortion,
    FoodSource,
    LabelStandard,
    Macros,
    MealLog,
    MealLogItem,
    MealStatus,
    PersonFoodOverride,
    PersonProfile,
    PreferenceEntry,
    PreferenceScope,
    PreferenceStance,
    PreparationState,
    WarningCode,
)
from custom_components.ha_calories_buddy.core.storage import seeder
from custom_components.ha_calories_buddy.core.storage.database import Database
from custom_components.ha_calories_buddy.core.storage.food_repo import FoodRepository
from custom_components.ha_calories_buddy.core.storage.meal_repo import MealRepository
from custom_components.ha_calories_buddy.core.storage.profile_repo import ProfileRepository
from custom_components.ha_calories_buddy.core.storage.seeder import (
    normalize_text,
    seed_database_if_empty,
)


@pytest.fixture
async def db(tmp_path: Path) -> Database:
    """Provide an initialized temporary SQLite database."""
    database = Database(tmp_path / "test.db")
    await database.initialize()
    yield database
    await database.close()


async def test_migrations_and_seeder_idempotent(db: Database) -> None:
    """Verify seeding loads baseline foods once and remains idempotent."""
    first_count = await seed_database_if_empty(db)
    second_count = await seed_database_if_empty(db)
    await db.initialize()  # idempotent re-init

    assert first_count >= 40
    assert second_count == 0

    food_repo = FoodRepository(db)
    results = await food_repo.search("riso basmati")
    assert results
    assert any("basmati" in r.normalized_name for r in results)


async def test_two_tier_food_vault_isolation(db: Database) -> None:
    """Verify global foods are shared while overrides stay isolated per person."""
    profile_repo = ProfileRepository(db)
    food_repo = FoodRepository(db)

    marco = PersonProfile(
        person_id="p_marco",
        config_entry_id="entry_marco",
        ha_person_entity="person.marco",
        ha_user_id="user_marco",
        display_name="Marco",
    )
    giulia = PersonProfile(
        person_id="p_giulia",
        config_entry_id="entry_giulia",
        ha_person_entity="person.giulia",
        ha_user_id="user_giulia",
        display_name="Giulia",
    )
    await profile_repo.upsert_person(marco)
    await profile_repo.upsert_person(giulia)

    food = FoodItem(
        food_id="food_scotti_basmati",
        name="Riso Basmati",
        normalized_name=normalize_text("Riso Basmati"),
        brand="Scotti",
        barcode_ean="8001234567890",
        category="rice",
        preparation_state=PreparationState.RAW,
        macros_per_100g=Macros(kcal=352, protein_g=8.5, carbs_g=77.7, fat_g=0.5, fiber_g=1.4),
        label_standard=LabelStandard.EU,
        yield_factor=2.5,
        source=FoodSource.OPEN_FOOD_FACTS,
        verified=True,
        portions=[FoodPortion(food_id="food_scotti_basmati", unit_name="cup", grams=180.0)],
    )
    await food_repo.upsert_global_food(food)

    # Giulia overrides yield factor and macros + adds custom portion
    await food_repo.upsert_person_override(
        PersonFoodOverride(
            override_id="ovr_1",
            person_id="p_giulia",
            food_id="food_scotti_basmati",
            preferred_alias="Il mio basmati al dente",
            kcal_per_100g=360.0,
            yield_factor=2.3,
            custom_portions={"scodella": 90.0},
        )
    )

    marco_view = await food_repo.get_by_barcode("8001234567890", person_id="p_marco")
    giulia_view = await food_repo.get_by_barcode("8001234567890", person_id="p_giulia")

    assert marco_view is not None
    assert giulia_view is not None
    assert marco_view.has_override is False
    assert marco_view.macros_per_100g.kcal == 352.0
    assert marco_view.yield_factor == 2.5
    assert "scodella" not in marco_view.person_portions

    assert giulia_view.has_override is True
    assert giulia_view.macros_per_100g.kcal == 360.0
    assert giulia_view.macros_per_100g.protein_g == 8.5  # inherited non-overridden fields
    assert giulia_view.yield_factor == 2.3
    assert giulia_view.person_portions["scodella"] == 90.0
    assert giulia_view.preferred_alias == "Il mio basmati al dente"


async def test_meal_logs_confirm_update_and_soft_delete(db: Database) -> None:
    """Verify meal lifecycle, daily totals filtering, atomic updates, and undo."""
    profile_repo = ProfileRepository(db)
    meal_repo = MealRepository(db)
    await seed_database_if_empty(db)

    await profile_repo.upsert_person(
        PersonProfile(
            person_id="p_marco",
            config_entry_id="entry_marco",
            display_name="Marco",
        )
    )

    today = date(2026, 11, 25)
    confirmed_meal = MealLog(
        log_id="log_1",
        person_id="p_marco",
        log_date=today,
        meal_slot="Lunch",
        status=MealStatus.CONFIRMED,
        source_channel="voice",
        total_macros=Macros(kcal=370.0, protein_g=10.0, carbs_g=60.0, fat_g=10.0),
        items=[
            MealLogItem(
                item_id="item_1",
                log_id="log_1",
                food_id="seed_basmati_rice_raw",
                display_name="Basmati Rice (Raw)",
                input_quantity=80.0,
                input_unit="g",
                input_state=PreparationState.RAW,
                resolved_grams_ref=80.0,
                macros=Macros(kcal=281.6, protein_g=6.8, carbs_g=62.2, fat_g=0.4),
            ),
            MealLogItem(
                item_id="item_2",
                log_id="log_1",
                food_id="seed_olive_oil",
                display_name="Extra Virgin Olive Oil",
                input_quantity=1.0,
                input_unit="tbsp",
                input_state=PreparationState.READY_TO_EAT,
                resolved_grams_ref=10.0,
                macros=Macros(kcal=88.4, protein_g=0.0, carbs_g=0.0, fat_g=9.8),
            ),
        ],
    )
    pending_meal = MealLog(
        log_id="log_2",
        person_id="p_marco",
        log_date=today,
        meal_slot="Snack",
        status=MealStatus.PENDING_CONFIRMATION,
        source_channel="voice",
        total_macros=Macros(kcal=200.0, protein_g=5.0, carbs_g=20.0, fat_g=10.0),
        items=[
            MealLogItem(
                item_id="item_3",
                log_id="log_2",
                food_id=None,
                display_name="Mystery Biscuit",
                input_quantity=40.0,
                input_unit="g",
                input_state=PreparationState.READY_TO_EAT,
                resolved_grams_ref=40.0,
                macros=Macros(kcal=200.0, protein_g=5.0, carbs_g=20.0, fat_g=10.0),
                confidence=ConfidenceLevel.LOW,
                warning_code=WarningCode.LLM_ESTIMATED,
            )
        ],
    )
    await meal_repo.create_meal_log(confirmed_meal)
    await meal_repo.create_meal_log(pending_meal)

    totals = await meal_repo.get_daily_totals("p_marco", today)
    assert totals.confirmed_count == 1
    assert totals.pending_count == 1
    assert totals.consumed.kcal == 370.0

    # Confirm pending meal -> totals increase
    await meal_repo.confirm_meal("p_marco", "log_2")
    totals_after_confirm = await meal_repo.get_daily_totals("p_marco", today)
    assert totals_after_confirm.confirmed_count == 2
    assert totals_after_confirm.pending_count == 0
    assert totals_after_confirm.consumed.kcal == 570.0

    # Update item_1 -> meal total updates atomically
    updated = await meal_repo.update_meal_item(
        "p_marco",
        "log_1",
        "item_1",
        input_quantity=100.0,
        input_unit="g",
        input_state=PreparationState.RAW,
        resolved_grams_ref=100.0,
        macros=Macros(kcal=352.0, protein_g=8.5, carbs_g=77.7, fat_g=0.5),
    )
    assert updated is not None
    assert updated.total_macros.kcal == pytest.approx(440.4, abs=0.2)

    # Soft delete and restore
    assert await meal_repo.soft_delete_meal("p_marco", "log_2") is True
    totals_deleted = await meal_repo.get_daily_totals("p_marco", today)
    assert totals_deleted.confirmed_count == 1

    assert await meal_repo.restore_meal("p_marco", "log_2") is True
    totals_restored = await meal_repo.get_daily_totals("p_marco", today)
    assert totals_restored.confirmed_count == 2

    freq = await meal_repo.get_top_frequent_foods("p_marco")
    assert len(freq) >= 2


async def test_preferences_override_and_biometric_history(db: Database) -> None:
    """Verify two-tier global-vs-person preferences and biometric snapshots."""
    profile_repo = ProfileRepository(db)
    await profile_repo.upsert_person(
        PersonProfile(
            person_id="p_marco",
            config_entry_id="entry_m",
            ha_person_entity="person.marco",
            ha_user_id="uid_m",
            display_name="Marco",
        )
    )
    await profile_repo.upsert_person(
        PersonProfile(
            person_id="p_giulia",
            config_entry_id="entry_g",
            ha_person_entity="person.giulia",
            ha_user_id="uid_g",
            display_name="Giulia",
        )
    )

    assert (await profile_repo.get_person_by_user_id("uid_m")) is not None
    assert (await profile_repo.get_person_by_entity("person.giulia")) is not None

    # Global household likes salmon, dislikes broccoli
    await profile_repo.upsert_preference(
        PreferenceEntry(
            pref_id="pref_g1",
            scope=PreferenceScope.GLOBAL,
            target_type="food",
            target_value="Salmon",
            stance=PreferenceStance.LIKE,
        )
    )
    await profile_repo.upsert_preference(
        PreferenceEntry(
            pref_id="pref_g2",
            scope=PreferenceScope.GLOBAL,
            target_type="food",
            target_value="Broccoli",
            stance=PreferenceStance.DISLIKE,
        )
    )
    # Giulia loves broccoli (overrides global dislike) and is allergic to walnuts
    await profile_repo.upsert_preference(
        PreferenceEntry(
            pref_id="pref_p1",
            person_id="p_giulia",
            scope=PreferenceScope.PERSON,
            target_type="food",
            target_value="Broccoli",
            stance=PreferenceStance.LOVE,
        )
    )
    await profile_repo.upsert_preference(
        PreferenceEntry(
            pref_id="pref_p2",
            person_id="p_giulia",
            scope=PreferenceScope.PERSON,
            target_type="food",
            target_value="Walnuts",
            stance=PreferenceStance.ALLERGY,
        )
    )

    marco_prefs = {(p.target_value, p.stance) for p in await profile_repo.get_effective_preferences("p_marco")}
    giulia_prefs = {(p.target_value, p.stance) for p in await profile_repo.get_effective_preferences("p_giulia")}

    assert ("Salmon", PreferenceStance.LIKE) in marco_prefs
    assert ("Broccoli", PreferenceStance.DISLIKE) in marco_prefs
    assert ("Walnuts", PreferenceStance.ALLERGY) not in marco_prefs

    assert ("Salmon", PreferenceStance.LIKE) in giulia_prefs
    assert ("Broccoli", PreferenceStance.LOVE) in giulia_prefs
    assert ("Broccoli", PreferenceStance.DISLIKE) not in giulia_prefs
    assert ("Walnuts", PreferenceStance.ALLERGY) in giulia_prefs

    # Biometric snapshots query
    today = date(2026, 11, 25)
    for offset in range(1, 5):
        await profile_repo.upsert_biometric_snapshot(
            BiometricSnapshot(
                snapshot_id=f"snap_{offset}",
                person_id="p_marco",
                snap_date=today - timedelta(days=offset),
                weight_kg=75.0 - offset * 0.1,
                active_kcal=500.0,
                total_kcal=2300.0,
            )
        )
    recent = await profile_repo.get_recent_biometric_snapshots("p_marco", before_date=today, days=7)
    assert len(recent) == 4


async def test_wal_read_only_connection_isolation_and_memory_db(tmp_path: Path) -> None:
    """Verify WAL read-only snapshot isolation, rollback safety, and :memory: aliasing."""
    db = Database(tmp_path / "wal_isolation.db")
    await db.initialize()
    try:
        assert db.connection is not db.read_connection

        jm_row = await db.fetch_one("PRAGMA journal_mode")
        qo_row = await db.fetch_one("PRAGMA query_only")
        assert jm_row is not None and str(jm_row[0]).lower() == "wal"
        assert qo_row is not None and int(qo_row[0]) == 1

        with pytest.raises(sqlite3.OperationalError):
            await db.read_connection.execute(
                "INSERT INTO app_meta (key, value) VALUES (?, ?)",
                ("ro_test", "blocked"),
            )

        # Uncommitted writes inside BEGIN IMMEDIATE must not be visible on the read-only conn
        async with db.transaction() as conn:
            await conn.execute(
                "INSERT INTO app_meta (key, value) VALUES (?, ?)",
                ("iso_key", "committed_val"),
            )
            uncommitted = await db.fetch_one(
                "SELECT value FROM app_meta WHERE key = ?", ("iso_key",)
            )
            assert uncommitted is None

            async with conn.execute(
                "SELECT value FROM app_meta WHERE key = ?", ("iso_key",)
            ) as cursor:
                writer_row = await cursor.fetchone()
            assert writer_row is not None
            assert writer_row["value"] == "committed_val"

        committed = await db.fetch_one(
            "SELECT value FROM app_meta WHERE key = ?", ("iso_key",)
        )
        assert committed is not None
        assert committed["value"] == "committed_val"

        # Exception inside transaction rolls back atomically
        with pytest.raises(RuntimeError, match="boom"):
            async with db.transaction() as conn:
                await conn.execute(
                    "INSERT INTO app_meta (key, value) VALUES (?, ?)",
                    ("rollback_key", "never"),
                )
                raise RuntimeError("boom")

        rolled_back = await db.fetch_one(
            "SELECT value FROM app_meta WHERE key = ?", ("rollback_key",)
        )
        assert rolled_back is None
    finally:
        await db.close()
        await db.close()  # idempotent close

    # In-memory DB aliases read_connection to writer connection
    mem_db = Database(":memory:")
    await mem_db.initialize()
    try:
        assert mem_db.connection is mem_db.read_connection
        await mem_db.execute(
            "INSERT INTO app_meta (key, value) VALUES (?, ?)",
            ("mem_key", "ok"),
        )
        mem_row = await mem_db.fetch_one(
            "SELECT value FROM app_meta WHERE key = ?", ("mem_key",)
        )
        assert mem_row is not None and mem_row["value"] == "ok"
        assert await seed_database_if_empty(mem_db) >= 40
    finally:
        await mem_db.close()


async def test_seeder_sha256_short_circuit_and_name_it_auto_repair(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify warm-boot SHA-256 short-circuit skips JSON parsing and repairs cleared name_it."""
    first_inserted = await seed_database_if_empty(db)
    assert first_inserted >= 40

    meta_rows = await db.fetch_all(
        "SELECT key, value FROM app_meta WHERE key LIKE 'seed_foods_%'"
    )
    meta = {str(row["key"]): str(row["value"]) for row in meta_rows}
    assert len(meta["seed_foods_sha256"]) == 64
    assert int(meta["seed_foods_count"]) == first_inserted

    parse_calls = 0
    real_parse = seeder._parse_seed_foods

    def _counting_parse(raw_bytes: bytes) -> list[seeder._PreparedSeedFood]:
        nonlocal parse_calls
        parse_calls += 1
        return real_parse(raw_bytes)

    monkeypatch.setattr(seeder, "_parse_seed_foods", _counting_parse)

    # Warm boot short-circuits with zero JSON parses
    assert await seed_database_if_empty(db) == 0
    assert parse_calls == 0

    # Clearing name_it on a seed row breaks the null_it count guard and triggers auto-repair
    await db.execute(
        "UPDATE global_foods SET name_it = NULL WHERE food_id = 'seed_lentils_cooked'"
    )
    assert await seed_database_if_empty(db) == 0
    assert parse_calls == 1

    repaired = await db.fetch_one(
        "SELECT name_it FROM global_foods WHERE food_id = 'seed_lentils_cooked'"
    )
    assert repaired is not None
    assert repaired["name_it"] == "Lenticchie (Cotte / Lessate)"

    # Subsequent warm boot short-circuits again
    assert await seed_database_if_empty(db) == 0
    assert parse_calls == 1


async def test_profile_repo_backfill_exact_rowcount_and_ema_batch(db: Database) -> None:
    """Verify backfill_biometric_snapshots returns exact changed rowcount and batches EMAs."""
    profile_repo = ProfileRepository(db)
    await profile_repo.upsert_person(
        PersonProfile(
            person_id="p_bf",
            config_entry_id="entry_bf",
            display_name="Backfill User",
        )
    )

    today = date(2026, 11, 25)
    d_manual = today - timedelta(days=3)
    d_new = today - timedelta(days=6)

    await profile_repo.upsert_biometric_snapshot(
        BiometricSnapshot(
            snapshot_id="manual_1",
            person_id="p_bf",
            snap_date=d_manual,
            weight_kg=80.0,
            active_kcal=None,
        )
    )

    batch = [
        BiometricSnapshot(
            snapshot_id="bf_new",
            person_id="p_bf",
            snap_date=d_new,
            weight_kg=81.0,
            body_fat_pct=20.0,
        ),
        BiometricSnapshot(
            snapshot_id="bf_existing",
            person_id="p_bf",
            snap_date=d_manual,
            weight_kg=75.0,  # must NOT overwrite manual 80.0
            active_kcal=420.0,  # fills NULL column
        ),
    ]
    written_first = await profile_repo.backfill_biometric_snapshots("p_bf", batch)
    assert written_first == 2

    # Identical repeat writes zero rows
    written_repeat = await profile_repo.backfill_biometric_snapshots("p_bf", batch)
    assert written_repeat == 0

    # Filling a previously NULL column on only one row reports exactly 1 changed row
    written_partial = await profile_repo.backfill_biometric_snapshots(
        "p_bf",
        [
            BiometricSnapshot(
                snapshot_id="bf_new_noop",
                person_id="p_bf",
                snap_date=d_new,
                weight_kg=99.0,  # ignored: weight_kg already populated
            ),
            BiometricSnapshot(
                snapshot_id="bf_steps_fill",
                person_id="p_bf",
                snap_date=d_manual,
                steps=9500,  # fills NULL steps
            ),
        ],
    )
    assert written_partial == 1
    assert (
        await profile_repo.backfill_biometric_snapshots(
            "p_bf",
            [
                BiometricSnapshot(
                    snapshot_id="bf_steps_repeat",
                    person_id="p_bf",
                    snap_date=d_manual,
                    steps=12000,
                )
            ],
        )
        == 0
    )

    snaps = await profile_repo.get_biometric_snapshots_range(
        "p_bf", today - timedelta(days=10), today
    )
    manual_snap = next(s for s in snaps if s.snap_date == d_manual)
    assert manual_snap.weight_kg == pytest.approx(80.0)
    assert manual_snap.active_kcal == pytest.approx(420.0)
    assert manual_snap.steps == 9500

    # Batch EMA update via executemany
    ema_updates = [
        snaps[0].model_copy(update={"weight_ema_kg": 81.0, "body_fat_ema_pct": 20.0}),
        snaps[1].model_copy(update={"weight_ema_kg": 80.88, "body_fat_ema_pct": 20.0}),
    ]
    updated_emas = await profile_repo.update_biometric_emas(ema_updates)
    assert updated_emas == 2

    snaps_after = await profile_repo.get_biometric_snapshots_range(
        "p_bf", today - timedelta(days=10), today
    )
    assert snaps_after[0].weight_ema_kg == pytest.approx(81.0)
    assert snaps_after[1].weight_ema_kg == pytest.approx(80.88)
    assert snaps_after[1].body_fat_ema_pct == pytest.approx(20.0)
