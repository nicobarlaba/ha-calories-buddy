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
    MealPlan,
    MealPlanDay,
    MealPlanItem,
    MealStatus,
    PersonFoodOverride,
    PersonProfile,
    PlanItemStatus,
    PreferenceScope,
    PreferenceStance,
    PreparationState,
    WarningCode,
)
from custom_components.ha_calories_buddy.core.storage import plan_repo as plan_repo_mod
from custom_components.ha_calories_buddy.core.storage import seeder
from custom_components.ha_calories_buddy.core.storage.database import (
    MIGRATIONS_DIR,
    Database,
    _split_sql_statements,
)
from custom_components.ha_calories_buddy.core.storage.food_repo import FoodRepository
from custom_components.ha_calories_buddy.core.storage.meal_repo import MealRepository
from custom_components.ha_calories_buddy.core.storage.plan_repo import MealPlanRepository
from custom_components.ha_calories_buddy.core.storage.preference_repo import (
    PreferenceRepository,
)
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
    """Verify two-tier global-vs-person preferences (via PreferenceRepository) and biometrics."""
    profile_repo = ProfileRepository(db)
    pref_repo = PreferenceRepository(db)
    assert not hasattr(profile_repo, "upsert_preference")
    assert not hasattr(profile_repo, "delete_preference")
    assert not hasattr(profile_repo, "get_effective_preferences")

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
    await pref_repo.upsert_preference(
        pref_id="pref_g1",
        scope=PreferenceScope.GLOBAL,
        target_type="food",
        target_value="Salmon",
        stance=PreferenceStance.LIKE,
    )
    await pref_repo.upsert_preference(
        pref_id="pref_g2",
        scope=PreferenceScope.GLOBAL,
        target_type="food",
        target_value="Broccoli",
        stance=PreferenceStance.DISLIKE,
    )
    # Giulia loves broccoli (overrides global dislike) and is allergic to walnuts
    await pref_repo.upsert_preference(
        pref_id="pref_p1",
        person_id="p_giulia",
        scope=PreferenceScope.PERSON,
        target_type="food",
        target_value="Broccoli",
        stance=PreferenceStance.LOVE,
    )
    await pref_repo.upsert_preference(
        pref_id="pref_p2",
        person_id="p_giulia",
        scope=PreferenceScope.PERSON,
        target_type="food",
        target_value="Walnuts",
        stance=PreferenceStance.ALLERGY,
    )

    marco_prefs = {
        (p.target_value, p.stance)
        for p in await pref_repo.get_effective_preferences("p_marco")
    }
    giulia_prefs = {
        (p.target_value, p.stance)
        for p in await pref_repo.get_effective_preferences("p_giulia")
    }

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


def test_split_sql_statements_trigger_and_quote_safe() -> None:
    """Verify SQL splitter handles triggers, CASE..END, escaped quotes, and inline comments."""
    script = """
    -- Leading comment; should not split
    CREATE TABLE items (
        id TEXT PRIMARY KEY, -- inline; comment
        note TEXT DEFAULT 'it''s; -- not a comment; END;'
    );

    CREATE TRIGGER IF NOT EXISTS items_au
    AFTER UPDATE ON items BEGIN
        INSERT INTO audit_log(val) VALUES ('old;''val');
        UPDATE audit_log
        SET label = CASE WHEN new.id = 'x;y' THEN 'a;b' ELSE 'c' END
        WHERE ref_id = new.id;
    END;

    CREATE TEMP TRIGGER items_ad AFTER DELETE ON items BEGIN
        DELETE FROM audit_log WHERE ref_id = old.id;
    END;

    /* block comment; with END; inside */
    INSERT INTO items(id, note) VALUES ('1', 'hello; world');
    """
    stmts = _split_sql_statements(script)
    assert len(stmts) == 4
    assert stmts[0].startswith("CREATE TABLE items")
    assert "'it''s; -- not a comment; END;'" in stmts[0]
    assert stmts[1].startswith("CREATE TRIGGER IF NOT EXISTS items_au")
    assert stmts[1].endswith("END")
    assert "INSERT INTO audit_log(val) VALUES ('old;''val');" in stmts[1]
    assert stmts[2].startswith("CREATE TEMP TRIGGER items_ad")
    assert stmts[2].endswith("END")
    assert stmts[3] == "INSERT INTO items(id, note) VALUES ('1', 'hello; world')"

    # Verify all migration scripts 001..005 split cleanly and preserve FTS5 triggers intact
    migration_files = sorted(MIGRATIONS_DIR.glob("*.sql"))
    assert len(migration_files) >= 5
    for mig in migration_files:
        parts = _split_sql_statements(mig.read_text(encoding="utf-8"))
        assert parts
        for part in parts:
            if part.upper().startswith("CREATE TRIGGER"):
                assert part.upper().endswith("END")


async def test_migration_005_schema_indexes_and_query_plans(
    db: Database, tmp_path: Path
) -> None:
    """Verify migration 005 objects, dropped duplicates, legacy backfill, and EXPLAIN plans."""
    await seed_database_if_empty(db)

    master_rows = await db.fetch_all(
        "SELECT type, name FROM sqlite_master WHERE type IN ('table', 'index', 'trigger')"
    )
    tables = {str(r["name"]) for r in master_rows if r["type"] == "table"}
    indexes = {str(r["name"]) for r in master_rows if r["type"] == "index"}
    triggers = {str(r["name"]) for r in master_rows if r["type"] == "trigger"}

    # FTS5 virtual table and 3 sync triggers exist
    assert "global_foods_fts" in tables
    assert {"global_foods_fts_ai", "global_foods_fts_ad", "global_foods_fts_au"} <= triggers

    # 4 duplicate indexes dropped
    for dropped in (
        "idx_global_foods_barcode",
        "idx_person_food_overrides_person",
        "idx_biometric_person_date",
        "idx_meal_plan_days_plan_date",
    ):
        assert dropped not in indexes

    # All new Wave 2 indexes exist
    expected_indexes = {
        "idx_shopping_drafts_person_status",
        "idx_shopping_draft_items_draft",
        "idx_shopping_draft_items_food",
        "idx_meal_log_items_food",
        "idx_recipe_ingredients_food",
        "idx_person_food_overrides_food",
        "idx_meal_logs_person_date_status",
        "idx_global_foods_cat_verified",
        "idx_person_prefs_unique_norm",
    }
    assert expected_indexes <= indexes

    # EXPLAIN QUERY PLAN assertions
    async def _plan_text(sql: str, params: tuple[object, ...] = ()) -> str:
        rows = await db.fetch_all(f"EXPLAIN QUERY PLAN {sql}", params)
        return " | ".join(str(r["detail"]) for r in rows)

    fts_plan = await _plan_text(
        """
        SELECT gf.* FROM global_foods_fts
        JOIN global_foods gf ON gf.rowid = global_foods_fts.rowid
        WHERE global_foods_fts MATCH ?
        ORDER BY gf.verified DESC, bm25(global_foods_fts)
        LIMIT 20
        """,
        ('"basmati"*',),
    )
    assert "global_foods_fts" in fts_plan

    cat_plan = await _plan_text(
        """
        SELECT * FROM global_foods
        WHERE category = ?
        ORDER BY verified DESC, name ASC
        LIMIT 20
        """,
        ("rice",),
    )
    assert "idx_global_foods_cat_verified" in cat_plan

    drafts_plan = await _plan_text(
        """
        SELECT * FROM shopping_drafts
        WHERE person_id = ? AND status = ?
        ORDER BY updated_at DESC
        """,
        ("p_1", "draft"),
    )
    assert "idx_shopping_drafts_person_status" in drafts_plan

    meal_logs_plan = await _plan_text(
        """
        SELECT * FROM meal_logs
        WHERE person_id = ? AND log_date = ? AND status = ?
        ORDER BY logged_at ASC
        """,
        ("p_1", "2026-11-25", "confirmed"),
    )
    assert "idx_meal_logs_person_date_status" in meal_logs_plan

    prefs_plan = await _plan_text(
        """
        SELECT * FROM person_preferences
        WHERE scope = ?
          AND COALESCE(person_id, '') = ?
          AND LOWER(target_type) = ?
          AND normalized_target_value = ?
        """,
        ("global", "", "food", "peanuts"),
    )
    assert "idx_person_prefs_unique_norm" in prefs_plan

    # Verify upgrade path from pre-005 DB: mixed-case category, duplicate prefs, JSON warning
    upgrade_path = tmp_path / "upgrade_005.db"
    raw_conn = sqlite3.connect(upgrade_path)
    try:
        raw_conn.execute(
            "CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
        )
        raw_conn.execute(
            "CREATE TABLE app_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
        )
        for ver in (1, 2, 3, 4):
            mig_path = next(MIGRATIONS_DIR.glob(f"{ver:03d}_*.sql"))
            for stmt in _split_sql_statements(mig_path.read_text(encoding="utf-8")):
                raw_conn.execute(stmt)
            raw_conn.execute(
                "INSERT INTO schema_migrations (version, applied_at) VALUES (?, '2026-01-01T00:00:00Z')",
                (ver,),
            )
        raw_conn.execute(
            """
            INSERT INTO persons (
                person_id, config_entry_id, display_name, language, profile_json, created_at
            ) VALUES ('p1', 'ce1', 'Test', 'en', '{}', '2026-01-01T00:00:00Z')
            """
        )
        raw_conn.execute(
            """
            INSERT INTO global_foods (
                food_id, name, normalized_name, aliases_text, category,
                preparation_state, kcal_per_100g, protein_per_100g,
                carbs_per_100g, fat_per_100g, label_standard, yield_factor,
                source, verified, atwater_warning, updated_at
            ) VALUES (
                'legacy_1', 'Caffè Espresso', 'caffe espresso', '', 'Beverage',
                'ready_to_eat', 2, 0.1, 0, 0, 'eu', 1.0, 'manual', 1, 0, '2026-01-01T00:00:00Z'
            )
            """
        )
        # Insert duplicate legacy preferences (older vs newer updated_at, plus tie-break on rowid)
        raw_conn.execute(
            """
            INSERT INTO person_preferences (
                pref_id, person_id, scope, target_type, target_value, stance, notes, updated_at
            ) VALUES
                ('dup_old', NULL, 'global', 'Food', 'Peanuts', 'dislike', 'old', '2026-01-01T00:00:00Z'),
                ('dup_new', NULL, 'global', 'food', ' peanuts ', 'allergy', 'new', '2026-01-02T00:00:00Z'),
                ('tie_1', 'p1', 'person', 'food', 'Dairy', 'dislike', 'first', '2026-01-02T00:00:00Z'),
                ('tie_2', 'p1', 'person', 'food', 'dairy', 'blacklist', 'second', '2026-01-02T00:00:00Z')
            """
        )
        raw_conn.execute(
            """
            INSERT INTO meal_plans (plan_id, person_id, start_date, end_date, status, created_at)
            VALUES ('pl1', 'p1', '2026-11-25', '2026-11-25', 'active', '2026-11-25T00:00:00Z')
            """
        )
        raw_conn.execute(
            """
            INSERT INTO meal_plan_days (
                plan_day_id, plan_id, plan_date, target_kcal, target_protein, target_carbs, target_fat
            ) VALUES ('pd1', 'pl1', '2026-11-25', 2000, 150, 200, 60)
            """
        )
        raw_conn.execute(
            """
            INSERT INTO meal_plan_items (
                plan_item_id, plan_day_id, meal_slot, title, recipe_json, ingredients_json,
                kcal, protein, carbs, fat, status
            ) VALUES (
                'pi1', 'pd1', 'Lunch', 'Bowl', '{"macro_fit_warning": true}', '[]',
                600, 40, 60, 15, 'planned'
            )
            """
        )
        raw_conn.commit()
    finally:
        raw_conn.close()

    upgraded_db = Database(upgrade_path)
    await upgraded_db.initialize()
    try:
        cat_row = await upgraded_db.fetch_one(
            "SELECT category FROM global_foods WHERE food_id = 'legacy_1'"
        )
        assert cat_row is not None and cat_row["category"] == "beverage"

        # FTS5 rebuild indexed pre-existing row
        fts_hit = await upgraded_db.fetch_one(
            "SELECT rowid FROM global_foods_fts WHERE global_foods_fts MATCH '\"caffe\"*'"
        )
        assert fts_hit is not None

        # Duplicate preferences deduplicated keeping newest updated_at & rowid DESC tie-break
        pref_rows = await upgraded_db.fetch_all(
            "SELECT pref_id, stance, normalized_target_value FROM person_preferences ORDER BY pref_id"
        )
        kept = {str(r["pref_id"]): (str(r["stance"]), str(r["normalized_target_value"])) for r in pref_rows}
        assert kept == {
            "dup_new": ("allergy", "peanuts"),
            "tie_2": ("blacklist", "dairy"),
        }

        # macro_fit_warning backfilled from recipe_json
        pi_row = await upgraded_db.fetch_one(
            "SELECT macro_fit_warning FROM meal_plan_items WHERE plan_item_id = 'pi1'"
        )
        assert pi_row is not None and int(pi_row["macro_fit_warning"]) == 1

        # Re-running migration 005 is idempotent
        await upgraded_db.execute("DELETE FROM schema_migrations WHERE version = 5")
    finally:
        await upgraded_db.close()

    upgraded_again = Database(upgrade_path)
    await upgraded_again.initialize()
    try:
        v5 = await upgraded_again.fetch_one(
            "SELECT version FROM schema_migrations WHERE version = 5"
        )
        assert v5 is not None
    finally:
        await upgraded_again.close()


async def test_food_repo_fts5_search_category_pushdown_and_batch_ops(db: Database) -> None:
    """Verify FTS5 search, accents, punctuation, alias matching, category pushdown, and batch APIs."""
    profile_repo = ProfileRepository(db)
    food_repo = FoodRepository(db)
    await profile_repo.upsert_person(
        PersonProfile(person_id="p_giulia", config_entry_id="ce_g", display_name="Giulia")
    )
    await profile_repo.upsert_person(
        PersonProfile(person_id="p_marco", config_entry_id="ce_m", display_name="Marco")
    )

    # Batch upsert with mixed-case category, accented names, punctuation, and barcode conflict
    base_foods = [
        FoodItem(
            food_id="f_caffe",
            name="Caffè Espresso Decaffeinato",
            name_it="Caffè Espresso",
            normalized_name=normalize_text("Caffè Espresso Decaffeinato"),
            category="Beverage",
            macros_per_100g=Macros(kcal=2, protein_g=0.1, carbs_g=0.0, fat_g=0.0),
            source=FoodSource.SEED,
            verified=True,
        ),
        FoodItem(
            food_id="f_cola",
            name="Coca-Cola 0%",
            normalized_name=normalize_text("Coca-Cola 0%"),
            brand="Coca-Cola",
            barcode_ean="5449000131805",
            category="BEVERAGE",
            macros_per_100g=Macros(kcal=0.3, protein_g=0.0, carbs_g=0.0, fat_g=0.0),
            source=FoodSource.OPEN_FOOD_FACTS,
            verified=True,
        ),
        FoodItem(
            food_id="f_basmati",
            name="Riso Basmati",
            normalized_name=normalize_text("Riso Basmati"),
            brand="Scotti",
            barcode_ean="8001234567890",
            category="Rice",
            macros_per_100g=Macros(kcal=352, protein_g=8.5, carbs_g=77.7, fat_g=0.5),
            source=FoodSource.MANUAL,
            verified=True,
            portions=[FoodPortion(food_id="f_basmati", unit_name="cup", grams=180.0)],
        ),
    ]
    saved_batch = await food_repo.upsert_global_foods_batch(base_foods)
    assert len(saved_batch) == 3
    assert {f.category for f in saved_batch} == {"beverage", "rice"}

    # Conflicting barcode_ean with a NEW food_id reuses existing owner cleanly (no IntegrityError)
    conflict_batch = await food_repo.upsert_global_foods_batch(
        [
            FoodItem(
                food_id="off_duplicate_cola",
                name="Coca-Cola 0% Updated",
                normalized_name=normalize_text("Coca-Cola 0% Updated"),
                brand="Coca-Cola",
                barcode_ean="5449000131805",
                category="beverage",
                macros_per_100g=Macros(kcal=0.5, protein_g=0.0, carbs_g=0.0, fat_g=0.0),
                source=FoodSource.OPEN_FOOD_FACTS,
                verified=True,
            ),
            # Intra-batch duplicate barcode between two brand-new food_ids
            FoodItem(
                food_id="f_bar_a",
                name="Protein Bar A",
                normalized_name=normalize_text("Protein Bar A"),
                barcode_ean="9990001112223",
                category="snack",
                macros_per_100g=Macros(kcal=380, protein_g=30.0, carbs_g=35.0, fat_g=12.0),
            ),
            FoodItem(
                food_id="f_bar_b",
                name="Protein Bar A Refreshed",
                normalized_name=normalize_text("Protein Bar A Refreshed"),
                barcode_ean="9990001112223",
                category="snack",
                macros_per_100g=Macros(kcal=385, protein_g=31.0, carbs_g=34.0, fat_g=12.0),
            ),
        ]
    )
    assert [f.food_id for f in conflict_batch] == ["f_cola", "f_bar_a"]
    refreshed_cola = await food_repo.get_by_barcode("5449000131805")
    assert refreshed_cola is not None
    assert refreshed_cola.food_id == "f_cola"
    assert refreshed_cola.name == "Coca-Cola 0% Updated"

    # Single upsert_global_food also guards against barcode_ean collision
    single_conflict = await food_repo.upsert_global_food(
        FoodItem(
            food_id="off_another_cola",
            name="Coca-Cola 0%",
            normalized_name=normalize_text("Coca-Cola 0%"),
            brand="Coca-Cola",
            barcode_ean="5449000131805",
            category="beverage",
            macros_per_100g=Macros(kcal=0.3, protein_g=0.0, carbs_g=0.0, fat_g=0.0),
        )
    )
    assert single_conflict.food_id == "f_cola"

    # Existing food_id attempting to steal another existing food_id's barcode skips conflict safely
    existing_conflict = await food_repo.upsert_global_food(
        FoodItem(
            food_id="f_caffe",
            name="Caffè Espresso Decaffeinato",
            name_it="Caffè Espresso",
            normalized_name=normalize_text("Caffè Espresso Decaffeinato"),
            barcode_ean="5449000131805",  # already owned by f_cola
            category="beverage",
            macros_per_100g=Macros(kcal=2, protein_g=0.1, carbs_g=0.0, fat_g=0.0),
            source=FoodSource.SEED,
            verified=True,
        )
    )
    assert existing_conflict.food_id == "f_caffe"
    assert existing_conflict.barcode_ean is None
    assert (await food_repo.get_by_barcode("5449000131805")) is not None

    # Accent-insensitive FTS5 search
    caffe_hits = await food_repo.search("caffe")
    assert any(h.food_id == "f_caffe" for h in caffe_hits)
    caffe_accent_hits = await food_repo.search("caffè espresso")
    assert caffe_accent_hits and caffe_accent_hits[0].food_id == "f_caffe"

    # Punctuation-safe FTS5 search (must never throw syntax error)
    cola_hits = await food_repo.search("coca-cola 0%")
    assert cola_hits and cola_hits[0].food_id == "f_cola"
    operator_hits = await food_repo.search('coca "OR" (NOT)* 0%')
    assert any(h.food_id == "f_cola" for h in operator_hits)

    # Substring fallback recall still works when FTS5 prefix does not match mid-word
    substring_hits = await food_repo.search("smati")
    assert any(h.food_id == "f_basmati" for h in substring_hits)

    # Personal preferred_alias search works only for the owning person
    await food_repo.upsert_person_override(
        PersonFoodOverride(
            override_id="ovr_al_dente",
            person_id="p_giulia",
            food_id="f_basmati",
            preferred_alias="Il mio basmati al dente",
            kcal_per_100g=358.0,
        )
    )
    giulia_alias_hits = await food_repo.search("al dente", person_id="p_giulia")
    assert giulia_alias_hits and giulia_alias_hits[0].food_id == "f_basmati"
    assert giulia_alias_hits[0].macros_per_100g.kcal == 358.0
    marco_alias_hits = await food_repo.search("al dente", person_id="p_marco")
    assert not any(h.food_id == "f_basmati" for h in marco_alias_hits)

    # Category pushdown BEFORE LIMIT: 110 matching snacks must not truncate 3 matching dairy items
    pushdown_batch = [
        FoodItem(
            food_id=f"f_snack_shake_{idx:03d}",
            name=f"Super Shake Snack {idx:03d}",
            normalized_name=normalize_text(f"Super Shake Snack {idx:03d}"),
            category="snack",
            macros_per_100g=Macros(kcal=120, protein_g=10, carbs_g=10, fat_g=4),
            verified=True,
        )
        for idx in range(110)
    ] + [
        FoodItem(
            food_id=f"f_dairy_shake_{idx}",
            name=f"Super Shake Dairy {idx}",
            normalized_name=normalize_text(f"Super Shake Dairy {idx}"),
            category="dairy",
            macros_per_100g=Macros(kcal=90, protein_g=12, carbs_g=6, fat_g=2),
            verified=False,
        )
        for idx in range(3)
    ]
    await food_repo.upsert_global_foods_batch(pushdown_batch)

    dairy_page, dairy_total = await food_repo.list_foods_paginated(
        query="super shake",
        category="dairy",
        limit=10,
        offset=0,
    )
    assert dairy_total == 3
    assert {f.food_id for f in dairy_page} == {
        "f_dairy_shake_0",
        "f_dairy_shake_1",
        "f_dairy_shake_2",
    }

    # get_effective_foods_by_ids batches foods + overrides
    by_ids = await food_repo.get_effective_foods_by_ids(
        ["f_basmati", "f_caffe", "does_not_exist"], person_id="p_giulia"
    )
    assert set(by_ids.keys()) == {"f_basmati", "f_caffe"}
    assert by_ids["f_basmati"].has_override is True
    assert by_ids["f_basmati"].macros_per_100g.kcal == 358.0
    assert by_ids["f_caffe"].has_override is False
    assert await food_repo.get_effective_foods_by_ids([]) == {}

    # list_catalog_hint_rows returns lightweight dicts ordered verified DESC, source='seed' DESC, name ASC
    hint_rows = await food_repo.list_catalog_hint_rows(limit=10)
    assert hint_rows
    assert set(hint_rows[0].keys()) == {
        "food_id",
        "name",
        "name_it",
        "category",
        "preparation_state",
        "source",
        "verified",
    }
    assert hint_rows[0]["food_id"] == "f_caffe"  # verified=True, source='seed'
    assert hint_rows[0]["verified"] is True

    # Delete trigger removes deleted food from FTS5 cleanly
    assert await food_repo.delete_global_food("f_caffe") is True
    assert not any(h.food_id == "f_caffe" for h in await food_repo.search("espresso"))


async def test_preference_repo_atomic_dedup_and_effective_merge(db: Database) -> None:
    """Verify PreferenceRepository atomic dedup preserves pref_id and merges overrides."""
    profile_repo = ProfileRepository(db)
    pref_repo = PreferenceRepository(db)
    await profile_repo.upsert_person(
        PersonProfile(person_id="p_ana", config_entry_id="ce_ana", display_name="Ana")
    )

    first = await pref_repo.upsert_preference(
        scope=PreferenceScope.GLOBAL,
        target_type="Ingredient",
        target_value="Caffè",
        stance=PreferenceStance.DISLIKE,
        notes="Too bitter",
    )
    # Re-upsert with case/accent/whitespace variant preserves pref_id atomically
    second = await pref_repo.upsert_preference(
        scope=PreferenceScope.GLOBAL,
        target_type="ingredient",
        target_value="  caffe  ",
        stance=PreferenceStance.BLACKLIST,
        notes="No caffeine",
    )
    assert second.pref_id == first.pref_id
    assert second.stance == PreferenceStance.BLACKLIST
    assert second.notes == "No caffeine"

    all_global = await pref_repo.list_preferences(include_global=True)
    assert len(all_global) == 1

    # Person override wins over global on normalized target regardless of target_type casing
    await pref_repo.upsert_preference(
        scope=PreferenceScope.PERSON,
        person_id="p_ana",
        target_type="INGREDIENT",
        target_value="Caffè!",
        stance=PreferenceStance.LOVE,
        notes="Ana loves espresso",
    )
    effective = await pref_repo.get_effective_preferences("p_ana")
    assert len(effective) == 1
    assert effective[0].scope == PreferenceScope.PERSON
    assert effective[0].stance == PreferenceStance.LOVE


async def test_plan_repo_macro_fit_warning_column_and_batch_ops(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify macro_fit_warning column, zero-JSON hydration, get_active_plan_id, and batch ops."""
    profile_repo = ProfileRepository(db)
    plan_repo = MealPlanRepository(db)
    await profile_repo.upsert_person(
        PersonProfile(person_id="p_plan", config_entry_id="ce_plan", display_name="Planner")
    )

    d1 = date(2026, 11, 25)
    d2 = date(2026, 11, 26)
    large_recipe = '{"steps": ["Step 1", "Step 2"], "macro_fit_warning": false}'

    assert await plan_repo.get_active_plan_id("p_plan", reference_date=d1) is None

    plan = MealPlan(
        plan_id="plan_w2",
        person_id="p_plan",
        start_date=d1,
        end_date=d2,
        status="active",
        days=[
            MealPlanDay(
                plan_day_id="day_1",
                plan_id="plan_w2",
                plan_date=d1,
                target_macros=Macros(kcal=2200, protein_g=160, carbs_g=240, fat_g=65, fiber_g=30),
                items=[
                    MealPlanItem(
                        plan_item_id="item_1",
                        plan_day_id="day_1",
                        meal_slot="Lunch",
                        title="Chicken Bowl",
                        recipe_json=large_recipe,
                        ingredients_json='[{"name": "Chicken"}]',
                        macros=Macros(kcal=700, protein_g=55, carbs_g=70, fat_g=20, fiber_g=8),
                        prep_minutes=25,
                        macro_fit_warning=True,
                        status=PlanItemStatus.PLANNED,
                    ),
                    MealPlanItem(
                        plan_item_id="item_2",
                        plan_day_id="day_1",
                        meal_slot="Dinner",
                        title="Salmon Plate",
                        recipe_json=large_recipe,
                        ingredients_json='[{"name": "Salmon"}]',
                        macros=Macros(kcal=800, protein_g=50, carbs_g=75, fat_g=30, fiber_g=9),
                        prep_minutes=30,
                        macro_fit_warning=False,
                        status=PlanItemStatus.PLANNED,
                    ),
                ],
            ),
        ],
    )
    await plan_repo.save_plan(plan)

    # Single scalar active plan ID lookup (both covering date and fallback date)
    assert await plan_repo.get_active_plan_id("p_plan", reference_date=d1) == "plan_w2"
    assert (
        await plan_repo.get_active_plan_id("p_plan", reference_date=date(2026, 12, 10))
        == "plan_w2"
    )

    # Verify _row_to_item reads macro_fit_warning column directly without json.loads
    def _forbid_json_loads(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("json.loads must not be called when macro_fit_warning column is set")

    monkeypatch.setattr(plan_repo_mod.json, "loads", _forbid_json_loads)

    # include_recipe_json=False skips recipe_json blob while preserving macro_fit_warning
    light_pairs = await plan_repo.get_plan_items_for_range(
        "p_plan", d1, d2, include_recipe_json=False
    )
    assert len(light_pairs) == 2
    assert light_pairs[0][1].recipe_json == "{}"
    assert light_pairs[0][1].macro_fit_warning is True
    assert light_pairs[1][1].macro_fit_warning is False

    # include_recipe_json=True still returns full recipe_json without parsing JSON
    full_pairs = await plan_repo.get_plan_items_for_range(
        "p_plan", d1, d2, include_recipe_json=True
    )
    assert full_pairs[0][1].recipe_json == large_recipe
    assert full_pairs[0][1].macro_fit_warning is True

    # get_plan_item returns day + target item in 2 queries
    fetched = await plan_repo.get_plan_item("p_plan", "item_1")
    assert fetched is not None
    fetched_day, fetched_item = fetched
    assert fetched_day.plan_day_id == "day_1"
    assert len(fetched_day.items) == 2
    assert fetched_item.plan_item_id == "item_1"
    assert fetched_item.macro_fit_warning is True

    # replace_plan_items_batch updates multiple items atomically
    updated_item_1 = fetched_item.model_copy(
        update={
            "title": "Chicken Bowl Rescaled",
            "macro_fit_warning": False,
            "macros": Macros(kcal=650, protein_g=55, carbs_g=60, fat_g=18, fiber_g=8),
        }
    )
    updated_item_2 = fetched_day.items[1].model_copy(
        update={
            "title": "Salmon Plate Rescaled",
            "macro_fit_warning": True,
            "macros": Macros(kcal=750, protein_g=50, carbs_g=65, fat_g=28, fiber_g=9),
        }
    )
    await plan_repo.replace_plan_items_batch([updated_item_1, updated_item_2])

    after_batch = await plan_repo.get_plan_day("p_plan", d1)
    assert after_batch is not None
    assert after_batch.items[0].title == "Chicken Bowl Rescaled"
    assert after_batch.items[0].macro_fit_warning is False
    assert after_batch.items[1].title == "Salmon Plate Rescaled"
    assert after_batch.items[1].macro_fit_warning is True

    # save_rebalanced_day atomically updates day targets + items in one transaction
    new_target = Macros(kcal=1950, protein_g=160, carbs_g=190, fat_g=60, fiber_g=28)
    rebalanced_item_1 = updated_item_1.model_copy(
        update={"macros": Macros(kcal=600, protein_g=55, carbs_g=50, fat_g=17, fiber_g=8)}
    )
    await plan_repo.save_rebalanced_day("day_1", new_target, [rebalanced_item_1])

    rebalanced_day = await plan_repo.get_plan_day("p_plan", d1)
    assert rebalanced_day is not None
    assert rebalanced_day.target_macros.kcal == pytest.approx(1950.0)
    assert rebalanced_day.target_macros.fiber_g == pytest.approx(28.0)
    assert rebalanced_day.items[0].macros.kcal == pytest.approx(600.0)
