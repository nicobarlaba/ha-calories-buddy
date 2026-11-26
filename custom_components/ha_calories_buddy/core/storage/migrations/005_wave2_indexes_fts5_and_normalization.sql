-- Migration 005: Wave 2 index cleanup, FTS5 search index, and schema normalization

-- 1. Drop redundant indexes that duplicate UNIQUE auto-indexes
DROP INDEX IF EXISTS idx_global_foods_barcode;
DROP INDEX IF EXISTS idx_person_food_overrides_person;
DROP INDEX IF EXISTS idx_biometric_person_date;
DROP INDEX IF EXISTS idx_meal_plan_days_plan_date;

-- 2. Normalize global_foods.category to lowercase and add missing query/FK indexes
UPDATE global_foods
SET category = LOWER(TRIM(category))
WHERE category != LOWER(TRIM(category));

CREATE INDEX IF NOT EXISTS idx_shopping_drafts_person_status
    ON shopping_drafts (person_id, status, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_shopping_draft_items_draft
    ON shopping_draft_items (draft_id);
CREATE INDEX IF NOT EXISTS idx_shopping_draft_items_food
    ON shopping_draft_items (food_id);
CREATE INDEX IF NOT EXISTS idx_meal_log_items_food
    ON meal_log_items (food_id);
CREATE INDEX IF NOT EXISTS idx_recipe_ingredients_food
    ON recipe_ingredients (food_id);
CREATE INDEX IF NOT EXISTS idx_person_food_overrides_food
    ON person_food_overrides (food_id);
CREATE INDEX IF NOT EXISTS idx_meal_logs_person_date_status
    ON meal_logs (person_id, log_date, status, logged_at);
CREATE INDEX IF NOT EXISTS idx_global_foods_cat_verified
    ON global_foods (category, verified DESC, name ASC);

-- 3. External-content FTS5 virtual table for fast accent-insensitive food search
CREATE VIRTUAL TABLE IF NOT EXISTS global_foods_fts USING fts5(
    name,
    name_it,
    normalized_name,
    aliases_text,
    normalized_brand,
    content='global_foods',
    content_rowid='rowid',
    tokenize='unicode61 remove_diacritics 2'
);

CREATE TRIGGER IF NOT EXISTS global_foods_fts_ai
AFTER INSERT ON global_foods BEGIN
    INSERT INTO global_foods_fts(
        rowid, name, name_it, normalized_name, aliases_text, normalized_brand
    ) VALUES (
        new.rowid, new.name, new.name_it, new.normalized_name, new.aliases_text, new.normalized_brand
    );
END;

CREATE TRIGGER IF NOT EXISTS global_foods_fts_ad
AFTER DELETE ON global_foods BEGIN
    INSERT INTO global_foods_fts(
        global_foods_fts, rowid, name, name_it, normalized_name, aliases_text, normalized_brand
    ) VALUES (
        'delete', old.rowid, old.name, old.name_it, old.normalized_name, old.aliases_text, old.normalized_brand
    );
END;

CREATE TRIGGER IF NOT EXISTS global_foods_fts_au
AFTER UPDATE ON global_foods BEGIN
    INSERT INTO global_foods_fts(
        global_foods_fts, rowid, name, name_it, normalized_name, aliases_text, normalized_brand
    ) VALUES (
        'delete', old.rowid, old.name, old.name_it, old.normalized_name, old.aliases_text, old.normalized_brand
    );
    INSERT INTO global_foods_fts(
        rowid, name, name_it, normalized_name, aliases_text, normalized_brand
    ) VALUES (
        new.rowid, new.name, new.name_it, new.normalized_name, new.aliases_text, new.normalized_brand
    );
END;

INSERT INTO global_foods_fts(global_foods_fts) VALUES('rebuild');

-- 4. Normalize and deduplicate person_preferences with a unique normalized index
ALTER TABLE person_preferences ADD COLUMN normalized_target_value TEXT;

UPDATE person_preferences
SET normalized_target_value = LOWER(TRIM(target_value))
WHERE normalized_target_value IS NULL;

DELETE FROM person_preferences
WHERE rowid NOT IN (
    SELECT rowid FROM (
        SELECT
            rowid,
            ROW_NUMBER() OVER (
                PARTITION BY scope, COALESCE(person_id, ''), LOWER(target_type), normalized_target_value
                ORDER BY updated_at DESC, rowid DESC
            ) AS rn
        FROM person_preferences
    )
    WHERE rn = 1
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_person_prefs_unique_norm
    ON person_preferences (scope, COALESCE(person_id, ''), LOWER(target_type), normalized_target_value);

-- 5. Promote macro_fit_warning to a dedicated column on meal_plan_items
ALTER TABLE meal_plan_items ADD COLUMN macro_fit_warning INTEGER;

UPDATE meal_plan_items
SET macro_fit_warning = CASE
    WHEN json_valid(recipe_json)
        THEN COALESCE(CAST(json_extract(recipe_json, '$.macro_fit_warning') AS INTEGER), 0)
    ELSE 0
END
WHERE macro_fit_warning IS NULL;
