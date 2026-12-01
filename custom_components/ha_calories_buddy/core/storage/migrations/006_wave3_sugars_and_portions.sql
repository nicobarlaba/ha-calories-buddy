-- Migration 006: Wave 3 sugars tracking across Food Vault, meal logs, plans, and recipes

ALTER TABLE global_foods ADD COLUMN sugars_per_100g REAL;
ALTER TABLE person_food_overrides ADD COLUMN sugars_per_100g REAL;
ALTER TABLE meal_logs ADD COLUMN total_sugars REAL;
ALTER TABLE meal_log_items ADD COLUMN sugars REAL;
ALTER TABLE meal_plan_items ADD COLUMN sugars REAL;
ALTER TABLE recipe_ingredients ADD COLUMN sugars REAL;
