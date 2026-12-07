# ha-calories-buddy — Technical Architecture & Design

**Version:** `0.4.2`  
**Date:** `2026-12-07`  
**Companion Documents:** [REQUIREMENTS.md](REQUIREMENTS.md) · [USER_MANUAL.md](USER_MANUAL.md)

---

## 1. Architectural Principles

1. **Strict Separation of Concerns (Hexagonal / Clean Architecture):**
   - The **Core Domain (`custom_components/ha_calories_buddy/core/`)** is pure, async Python with **zero imports from `homeassistant`**, enforced automatically via AST inspection in `tests/core/test_architecture_boundary.py`. It owns Pydantic domain models, deterministic nutrition math (including `sugars_g` sub-quota accounting and EU/US Atwater checks), yield conversion, smart portion resolution, lexical food matching, physiology/TDEE/trends engines, SQLite WAL storage and migrations, external food providers, unified LLM clients/prompts, decomposed meal planning, reversible rebalancing, and shopping aggregation.
   - The **Home Assistant Adapter Layer (`custom_components/ha_calories_buddy/`)** orchestrates HA Config/Options Flows, a single-instance `DomainRuntime`, a shared `actions/` application layer, modular `ws/` (44 commands) and `services/` (23 services) packages, Assist `llm_api.py` (12 tools), `PersonNutritionCoordinator`, unified `CaloriesBuddyEntity` platforms (`sensor`, `switch`, `calendar`), notifications, todo sync, and versioned static serving of the Custom Card.
2. **LLM as Structured Parser & Planner, Python as Source of Truth:**
   - Every calorie sum, macro breakdown, sugar sub-quota, raw/cooked yield conversion, TDEE/EMA update, meal scaling (`base_grams`), and shopping quantity aggregation is computed deterministically in Python.
3. **Zero-Build Modular ES Frontend & Single-Package HACS Distribution:**
   - One repository distributes both the Python custom integration and the **zero-build native ES module** Lovelace Custom Card (`frontend_dist/`), with no Node/bundler pipeline required at runtime or in CI. All static frontend verification runs in pure Python inside `tests/integration/test_frontend.py`.
4. **Low-Cardinality Structured Logging & Strict Static Typing:**
   - Modules emit structured logs via `core/logging.py:log_event()` using fixed event templates and structured fields (never interpolating user text, API keys, or secrets into message strings).
   - `pyproject.toml` enforces `mypy --strict` (with `pydantic.mypy`) across the entire `custom_components.ha_calories_buddy` package (both `core/` and every HA adapter module).

---

## 2. High-Level System Architecture

```mermaid
flowchart TB
    subgraph UI["User Channels"]
        VOICE["HA Assist (Voice / Text)"]
        CARD["Zero-Build Modular ES Custom Card + Barcode Web Worker"]
        CAL_UI["HA Calendar View & Todo List"]
    end

    subgraph HA["Home Assistant Adapter Layer (custom_components/ha_calories_buddy)"]
        CONFIG["ConfigFlow & OptionsFlow (1 Hub + N Persons, Sectioned Forms)"]
        ACTIONS["Shared Application Layer (actions/* + validators.py)"]
        WS["Modular WebSocket API (ws/* — 44 Commands)"]
        SVC["Modular Services Package (services/* — 23 Services)"]
        LLM_API["HA Assist llm.API (llm_api.py — 12 Dynamic Tools)"]
        COORD["PersonNutritionCoordinator (units_ha.py, 28d Cache, Activities)"]
        ENT["CaloriesBuddyEntity (10 Sensors, 1 Switch, 1 Calendar)"]
        BRIDGE["shopping_bridge.py, notifications.py, biometrics_backfill.py"]
        STATIC["frontend.py (Versioned StaticPathConfig + Lovelace Auto-Register)"]
    end

    subgraph CORE["Pure Python Domain Core (core/ — Zero HA Imports)"]
        PARSER["Meal NLP Parser & Hybrid Confirmation"]
        RESOLVER["Food Resolver (Override -> FTS5 Vault -> OFF/USDA -> LLM)"]
        CALC["Nutrition Engine (Atwater, Sugars, Yield, 6-Level Smart Portions)"]
        PHYS["Physiology & Trends (BMR, Adaptive EMA TDEE, g/kg Analytics)"]
        PLANNER["Decomposed Planner (quality, catalog, generation, promotion, scaler, rebalancer)"]
        BUTLER["The Butler Shopping Aggregator"]
        LLM_CLIENT["Unified LLM Client (+ HA ai_task Bridge)"]
    end

    subgraph DATA["Persistence & External Services"]
        SQLITE[("SQLite WAL DB + Dedicated RO Conn (.storage/ha_calories_buddy.db)")]
        OFF["Open Food Facts (TTL/Neg Cache + Token-Bucket Limiter)"]
        USDA["USDA FoodData Central (TTL/Neg Cache + Live API Key)"]
        EXT_LLM["Cloud / Local LLM or HA ai_task.*"]
    end

    VOICE --> LLM_API
    CARD --> WS
    CARD -.-> STATIC
    CAL_UI <--> ENT
    CAL_UI <--> BRIDGE

    CONFIG --> COORD
    WS --> ACTIONS
    SVC --> ACTIONS
    LLM_API --> ACTIONS
    BRIDGE --> ACTIONS
    COORD --> PHYS
    COORD --> ENT

    ACTIONS --> PARSER
    ACTIONS --> RESOLVER
    ACTIONS --> PLANNER
    ACTIONS --> BUTLER
    ACTIONS --> BRIDGE

    PARSER --> LLM_CLIENT
    PARSER --> RESOLVER
    RESOLVER --> CALC
    RESOLVER --> SQLITE
    RESOLVER --> OFF
    RESOLVER --> USDA
    RESOLVER --> LLM_CLIENT
    PHYS --> SQLITE
    PLANNER --> LLM_CLIENT
    PLANNER --> CALC
    PLANNER --> SQLITE
    BUTLER --> SQLITE
    LLM_CLIENT --> EXT_LLM
```

---

## 3. Repository & Module Structure

```text
ha-calories-buddy/
├── hacs.json
├── README.md
├── LICENSE
├── requirements.txt                           # Dev/test dependencies (isolated .venv)
├── pyproject.toml                             # ruff, full-package strict mypy, pytest config
├── docs/
│   ├── REQUIREMENTS.md
│   ├── ARCHITECTURE.md
│   ├── USER_MANUAL.md
│   └── assets/
├── custom_components/
│   └── ha_calories_buddy/
│       ├── __init__.py                        # Synchronized Hub/Person lifecycle & service cleanup
│       ├── manifest.json                      # HA/HACS manifest (version 0.4.2, aiosqlite, pydantic)
│       ├── const.py                           # Domain constants, VERSION, versioned frontend URLs
│       ├── runtime.py                         # Single-build DomainRuntime, PersonRuntimeData.llm_lock
│       ├── identity.py                        # Multi-person routing (explicit -> user_id -> single)
│       ├── config_flow.py                     # Hub/Person ConfigFlow & OptionsFlow (Identity, 2-step LLM, sections)
│       ├── coordinator.py                     # Per-person coordinator (28d cache, activities, historical context)
│       ├── units_ha.py                        # Shared HA biometric state/unit converters & bounds
│       ├── entity.py                          # Shared CaloriesBuddyEntity (DeviceInfo + attr memoization)
│       ├── sensor.py                          # 10 daily telemetry sensors + _unrecorded_attributes
│       ├── switch.py                          # Training Day switch + _unrecorded_attributes
│       ├── calendar.py                        # Unified per-person nutrition diary & plan calendar
│       ├── biometrics_backfill.py             # Recorder backfill, chronological EMA recompute & trends builder
│       ├── shopping_bridge.py                 # Concurrent Semaphore(4) HA todo.add_item sync w/ partial failure info
│       ├── notifications.py                   # Actionable mobile notifications (Confirm/Delete/Undo + clear)
│       ├── ha_llm_client.py                   # Home Assistant ai_task.* LLMClient adapter
│       ├── llm_api.py                         # Assist llm.API (12 dynamic tools over actions/)
│       ├── websocket_api.py                   # Thin registration entry point (7 LOC -> ws/)
│       ├── frontend.py                        # Versioned + legacy StaticPathConfig & Lovelace resource migration
│       ├── services.yaml                      # 23 service schemas (100% parity with services/)
│       ├── strings.json                       # Canonical UI strings (100% parity with translations/)
│       ├── brand/                             # icon/logo/dark_logo PNG assets (@1x & @2x)
│       ├── translations/
│       │   ├── en.json
│       │   └── it.json
│       ├── actions/                           # Shared application layer (WS, Services, Assist, Switch, Notif)
│       │   ├── __init__.py
│       │   ├── context.py                     # ActionError taxonomy, person resolution, llm_lock, refresh
│       │   ├── validators.py                  # Shared strict probatio schemas & input bounds
│       │   ├── meals.py                       # Meal CRUD, historical logging, deterministic auto-rebalance, weight
│       │   ├── planning.py                    # Dashboard payload (food_meta, planned_today_meta), plan, rebalance, trends
│       │   ├── shopping.py                    # Grocery draft generation, compact item updates, todo commit
│       │   ├── vault.py                       # Search, barcode, save_food, override_food, recipes, preferences
│       │   └── workouts.py                    # Recurring schedules & Training Day override + auto-rebalance
│       ├── ws/                                # Modular WebSocket API (44 commands)
│       │   ├── __init__.py
│       │   ├── common.py                      # Centralized ActionError mapping & structured failure logging
│       │   ├── dashboard.py                   # list_persons, dashboard(date), get_trends
│       │   ├── meals.py                       # log_text/item, confirm, add/update/delete/restore, log_weight(date)
│       │   ├── planning.py                    # get/generate plan, suggest, swap, promote, rebalance
│       │   ├── preferences.py                 # deduplicated get_preferences, upsert/delete, meal feedback
│       │   ├── shopping.py                    # draft CRUD, compact update_shopping_item, commit
│       │   ├── vault.py                       # search, barcode, save_food, override_food, recipes CRUD/get_recipe
│       │   └── workouts.py                    # get_workouts, save/delete schedule, set_training_day
│       ├── services/                          # Modular HA Services package (23 services)
│       │   ├── __init__.py                    # Exports async_register_services(hass)
│       │   ├── common.py                      # register_person_service + ServiceValidationError/HAError mapping
│       │   ├── meals.py
│       │   ├── planning.py
│       │   ├── vault.py
│       │   └── shopping_and_workouts.py
│       ├── frontend_dist/                     # Zero-build modular ES Lovelace Card (served directly by HA)
│       │   ├── ha-calories-buddy-card.js      # Persistent <ha-card> shell + lazy module orchestration
│       │   ├── api.js                         # WS client w/ _inflight read deduplication
│       │   ├── styles.js                      # Constructable CSS (@container, WCAG AA, touch targets, vars)
│       │   ├── utils.js                       # Intl formatters, smart portion defaults, wireTwoTapConfirm
│       │   ├── i18n/
│       │   │   ├── index.js                   # Lazy ensureLanguageLoaded() + sync fallback
│       │   │   ├── en.js                      # English dictionary (100% key & placeholder parity)
│       │   │   └── it.js                      # Italian dictionary (100% key & placeholder parity)
│       │   ├── components/
│       │   │   ├── modal.js                   # Accessible Shadow-DOM dialog (focus trap/restore, Escape)
│       │   │   ├── food-picker.js             # Unified Vault/Online/Barcode food picker w/ reqSeq
│       │   │   ├── card-editor.js             # Dark-mode localized Lovelace visual card editor
│       │   │   ├── quick-log-bar.js           # AI natural-language bar + slot pills + manual/barcode hooks
│       │   │   ├── barcode-scanner.js         # Live camera reticle, torch/camera switcher & HTTP photo UI
│       │   │   ├── barcode-decoder.js         # Native BarcodeDetector fast-path + pure-JS scanline core
│       │   │   └── barcode-worker.js          # Module Web Worker (OffscreenCanvas/ImageBitmap + RGBA fallback)
│       │   ├── controllers/                   # Uniform tab controllers (AbortController delegated events)
│       │   │   ├── diary-controller.js
│       │   │   ├── plan-controller.js
│       │   │   ├── vault-controller.js
│       │   │   └── auxiliary-controller.js
│       │   └── views/
│       │       ├── diary-view.js              # Navigable & editable Diary (replaces obsolete today-view.js)
│       │       ├── plan-view.js
│       │       ├── workouts-subview.js        # Lazy-loaded Plan sub-tab
│       │       ├── shopping-view.js
│       │       ├── vault-view.js
│       │       ├── recipes-subview.js         # Lazy-loaded Vault sub-tab (20/page + lazy details)
│       │       ├── trends-view.js             # 7/14/30/90d charts, inline g/kg, single-chart toggle
│       │       └── preferences-view.js
│       └── core/                              # Pure Python domain (zero homeassistant imports)
│           ├── __init__.py
│           ├── logging.py                     # Low-cardinality structured log_event helper
│           ├── models.py                      # Pydantic v2 models (Macros.sugars_g, base_grams, TrendsSummary)
│           ├── i18n/
│           │   └── __init__.py                # Bilingual EN/IT core warning & summary templates
│           ├── storage/
│           │   ├── database.py                # Async SQLite WAL writer + dedicated RO conn + migrations
│           │   ├── migrations/
│           │   │   ├── 001_initial.sql
│           │   │   ├── 002_phase2_and_hardening.sql
│           │   │   ├── 003_homemade_recipes.sql
│           │   │   ├── 004_phase3_butler_adaptive_workouts.sql
│           │   │   ├── 005_wave2_indexes_fts5_and_normalization.sql
│           │   │   └── 006_wave3_sugars_and_portions.sql
│           │   ├── seeder.py                  # SHA-256 short-circuiting idempotent seeder
│           │   ├── seed_foods.json            # 315 bilingual verified staples (incl. sugars_g & alcohol_g)
│           │   ├── food_repo.py               # FTS5 + lexical/liquid-unit matcher, overrides & portions
│           │   ├── meal_repo.py               # Meal logs, daily/range macro totals (NULL-safe sugars)
│           │   ├── plan_repo.py               # Active plans, days, items & base_grams preservation
│           │   ├── preference_repo.py         # Global/personal preferences & meal feedback
│           │   ├── profile_repo.py            # Persons, biometric snapshots & adaptive state
│           │   ├── recipe_repo.py             # Homemade recipes & Vault sync
│           │   ├── shopping_repo.py           # Grocery drafts & compact item updates
│           │   └── workout_repo.py            # Weekly workout schedules & day overrides
│           ├── nutrition/
│           │   ├── calculator.py              # Deterministic macro/fiber/sugars math
│           │   ├── atwater.py                 # EU/US Atwater validator (no sugar double-count)
│           │   ├── yield_factors.py           # Raw <-> cooked yield & ready-to-eat category rules
│           │   ├── units.py                   # Household unit aliases & category portion defaults
│           │   ├── resolver.py                # 6-level portion + waterfall food resolver
│           │   ├── recipes.py                 # Homemade recipe composition & AI ingredient parser
│           │   └── providers/
│           │       ├── base.py
│           │       ├── open_food_facts.py     # TTL/neg cache, token-bucket limiter, multipack portions
│           │       └── usda.py                # TTL/neg cache, sugars 2000/1063, live set_api_key()
│           ├── physiology/
│           │   ├── bmr.py                     # Katch-McArdle & Mifflin-St Jeor
│           │   ├── tdee.py                    # Static, Wearable-Dynamic, Two-Compartment Adaptive EMA
│           │   ├── targets.py                 # Macro/fiber allocation & physiological safety guardrails
│           │   └── trends.py                  # 7/14/30/90d analytics, ETA, reference_weight_kg & g/kg
│           ├── llm/
│           │   ├── base.py                    # Abstract LLMClient + structured JSON repair loop
│           │   ├── factory.py                 # Provider factory w/ per-person override resolution
│           │   ├── openai_compat.py           # OpenAI, LM Studio, OpenRouter, vLLM, Groq
│           │   ├── anthropic_client.py
│           │   ├── gemini_client.py
│           │   ├── ollama_client.py
│           │   └── prompts/                   # meal_parse (estimated_grams), food_estimate (sugars), meal_plan, recipe_parse
│           └── planner/
│               ├── preferences.py             # Two-tier preference merge + zero-trust hard-constraint gate
│               ├── slot_resolver.py           # Slot normalization, time inference & is_slot_expired_for_today
│               ├── macro_scaler.py            # Bounded algebraic scaler anchored on base_grams
│               ├── meal_parser.py             # NLP utterance -> resolved items + hybrid status decision
│               ├── meal_planner.py            # Thin facade delegating to planner_* collaborators
│               ├── planner_quality.py         # Culinary & sweet/savory slot quality validator
│               ├── planner_catalog.py         # Lightweight Vault + opt-in Recipe prompt catalog builder
│               ├── planner_generation.py      # Safe LLM generation, parallel waves & concurrent resolve cache
│               ├── planner_promotion.py       # Planned meal / suggestion -> confirmed MealLog promotion
│               ├── rebalancer.py              # Reversible intraday rescaling, budget_reached & 2-4d smoothing
│               └── shopping.py                # The Butler aisle/yield aggregator & todo dedup
└── tests/
    ├── core/                                  # Fast pure-Python unit tests + test_architecture_boundary.py
    └── integration/                           # HA flows, runtime/entities, WS, services, Assist & static JS frontend tests
```

> **Note on `core/` placement:** Housing `core/` inside `custom_components/ha_calories_buddy/core/` lets HACS distribute the entire integration as a single folder with zero extra packaging steps while `tests/core/test_architecture_boundary.py` AST-verifies that no module under `core/` ever imports `homeassistant`.

---

## 4. Refactored Home Assistant Backend

### 4.1 Config Entry Topology, Lifecycle & `DomainRuntime`
- **1 Hub + N Person Config Entries (`config_flow.py`):**
  - **Hub (`entry_kind = "hub"`):** 2-step setup/options (`hub` → `hub_llm`; `hub_options` → `hub_options_llm`) showing only the fields required for the chosen provider with friendly provider names (`PROVIDER_DISPLAY_NAMES`) and field-level error reporting (`CONF_LLM_API_KEY`, `CONF_LLM_MODEL`).
  - **Person (`entry_kind = "person"`):** Setup wizard (`person_identity` → `person_biometrics` → conditional `person_manual_targets` → `person_entities` → 2-step `person_llm` / `person_llm_details` → `person_diet`) and Options menu (`identity`, `biometrics`, `entities`, `llm` → `llm_details`, `diet`).
  - **Sectioned Forms Flattened Transparently:** Biometrics (`body_metrics`, `goals`, `tdee_settings`) and Manual Targets (`rest_targets`, `training_targets`) use `homeassistant.data_entry_flow.section()` with collapsible `SectionConfig`, flattened via `_flatten_section_input()` so `entry.data` and `entry.options` stay 100% flat while allowing optional fields inside sections to be cleared to `None`. `strings.json`, `translations/en.json`, and `translations/it.json` maintain 100% recursive key parity.
- **Single-Instance `DomainRuntime` (`runtime.py` & `__init__.py`):**
  - `DomainRuntime.create(hass, db, session)` builds shared repositories, `USDAProvider`, `OpenFoodFactsProvider`, `FoodResolver`, and all 5 domain services **once** using a late-bound `llm_client_getter=runtime.get_effective_llm_client`. Updating the Hub USDA API key calls `usda_provider.set_api_key()` in-place (clearing provider caches without rebuilding services).
  - Each `PersonRuntimeData` owns a per-person `llm_lock: asyncio.Lock` preventing overlapping concurrent LLM mutations for the same user.
  - `async_unload_entry` is serialized under `hass.data[f"{DOMAIN}_init_lock"]`; when the final entry unloads (`runtime.hub is None and not runtime.persons`), all 23 domain services are unregistered cleanly and SQLite connections are closed (`PRAGMA optimize`).

### 4.2 Shared Application Layer (`actions/`)
All entry points (`ws/`, `services/`, `llm_api.py`, `switch.py`, `notifications.py`) delegate to the 8-module `actions/` package:
- **`actions/context.py`:** Unified `ActionError` taxonomy (`RuntimeNotLoadedError`, `DashboardUnavailableError`, `ResourceNotFoundError`, `ValidationError`, `PersonResolutionError`), `resolve_person_runtime()`, `ensure_dashboard_state()`, `parse_iso_date()`, `validate_date_span()`, `llm_operation_lock()`, and `schedule_person_update(..., non_blocking_refresh=...)`.
- **`actions/validators.py`:** Strict shared `probatio` validators (ISO dates, bounded strings, positive/non-negative numeric ranges, preparation states, custom portions maps, `spread_days` `2..4`, `num_days` `1..7`, `weekday` `0..6`, `weight_kg` `20..350`, `scale` `0.1..5.0`).
- **Domain action modules (`meals.py`, `planning.py`, `shopping.py`, `vault.py`, `workouts.py`):**
  - `_maybe_auto_rebalance_today()` triggers zero-LLM `rebalance_intraday(..., allow_llm_swap=False)` on every today meal mutation or today Training Day toggle, while skipping today's auto-rebalance and invalidating the coordinator's 28d history cache on past-date edits.
  - `async_build_dashboard_payload()` and `async_get_recipe()`/`async_list_recipes()` perform a single batch `food_repo.get_effective_foods_by_ids()` lookup to attach a top-level `food_meta` map (`category`, `preparation_state`, `yield_factor`, `food_portions`, `person_portions`, `sugars_g`), allowing Diary and Recipe editors to preserve custom portions and categories with zero extra round-trips.
  - `async_override_food()` defaults to `merge_custom_portions=True`, merging newly remembered units into existing `person_food_overrides.custom_portions` while preserving existing macro overrides via SQL `COALESCE`.

### 4.3 Modular Adapters (`ws/`, `services/`, `llm_api.py`)
- **WebSocket API (`websocket_api.py` + `ws/` — 44 Commands):**
  - `websocket_api.py` is a thin 7-LOC shim exporting `async_register_websocket_api(hass)` into `ws/__init__.py`.
  - `ws/common.py` centralizes person resolution, `ActionError` mapping, and low-cardinality `ws_command_failed` warning logs across 7 domain modules:
    - `ws/dashboard.py` (3): `list_persons`, `dashboard` (supports historical `date`, returns `today`, `is_today`, `planned_today_meta`, `food_meta`, `sugars_g`), `get_trends` (`reference_weight_kg`, `avg_*_g_per_kg`, `avg_sugars_g`).
    - `ws/meals.py` (10): `log_text`, `log_item`, `confirm_meal`, `add_meal_item`, `update_meal_item`, `delete_meal_item`, `update_meal_slot`, `delete_meal`, `restore_meal`, `log_weight` (supports historical `date`, rejects future dates).
    - `ws/planning.py` (7): `get_plan`, `generate_plan`, `suggest_meal`, `log_suggestion`, `swap_plan_meal`, `promote_plan_meal`, `rebalance_today`.
    - `ws/preferences.py` (5): deduplicated `get_preferences`, `upsert_preference`, `delete_preference`, `set_meal_feedback`, `delete_meal_feedback`.
    - `ws/shopping.py` (6): `get_shopping_draft`, `generate_shopping_draft`, `update_shopping_item` (`compact=True` returns `{item, draft_id, checked_count, total_count}` without re-sending the entire draft), `add_shopping_item`, `delete_shopping_item`, `commit_shopping_draft`.
    - `ws/vault.py` (9): `search_foods`, `lookup_barcode`, `save_food` (`sugars_g_per_100g`, `merge_custom_portions`), `override_food`, `list_recipes` (`summary_only` + pagination), `get_recipe`, `save_recipe`, `delete_recipe`, `parse_recipe_text`.
    - `ws/workouts.py` (4): `get_workouts`, `save_workout_item`, `delete_workout_item`, `set_training_day`.
- **Services Package (`services/` + `services.yaml` — 23 Services):**
  - Replaces the old monolithic `services.py` with `services/{__init__,common,meals,planning,vault,shopping_and_workouts}.py`.
  - `register_person_service()` registers every service with `SupportsResponse.OPTIONAL`, validates via `actions/validators.py`, and maps `ActionError` to `ServiceValidationError` (validation/identity errors) or `HomeAssistantError`.
  - `tests/integration/test_wave3_services.py` enforces 100% 1:1 parity between `services.yaml` and registered HA services (including `save_food`, `log_meal_item.date`, `log_weight.date`, and `update_meal_item.state` options).
- **Home Assistant Assist (`llm_api.py` — 12 Tools):**
  - Splits meal corrections into 3 focused deterministic tools (`add_meal_item`, `update_meal_item`, `remove_meal_item`) alongside `log_meal`, `get_today_nutrition_summary`, `suggest_meal`, `generate_meal_plan`, `swap_plan_meal`, `rebalance_today`, `manage_shopping_list`, `get_nutrition_trends`, and `manage_workouts`.
  - `CaloriesBuddyLLMAPI.async_get_api_instance()` dynamically omits `person` from every schema on single-person installs, and hides the 4 LLM-dependent tools (`log_meal`, `suggest_meal`, `generate_meal_plan`, `swap_plan_meal`) when LLM is disabled while keeping all 8 deterministic tools active.
  - Mutating tools schedule non-blocking coordinator refreshes for snappy voice TTS, while `GetTodayNutritionSummaryTool` and `RebalanceTodayTool` always read fresh SQLite totals.

### 4.4 Coordinator, Shared Unit Converters & Unified Entities
- **`units_ha.py`:** Centralizes HA state parsing (`INVALID_STATES`) and unit conversion (`kg`/`g`/`lb`/`lbs`, `kcal`/`kJ`/`MJ`/`Mcal`/`Wh`/`kWh`, body fat `3..65%`, steps `0..200000`) shared by `coordinator.py` and `biometrics_backfill.py`.
- **`coordinator.py` (`PersonNutritionCoordinator`):**
  - Reads today's meals once (`list_meals_for_date`) and derives totals in memory via `compute_daily_totals_from_meals`.
  - Caches 28-day biometric/intake history keyed by `(person_id, today)` with `invalidate_history_cache()`; `STATIC` engine skips 28d history queries completely.
  - Parses `activities_entity` (`last_activities`, `recent_activities`, `activities`, `last_activity`, `startTimeLocal`, `start_date_local`, `beginTimestamp`), applies the `< 10 min & < 50 kcal` noise filter, evaluates precedence `manual_on/off > calendar > schedule > activity > rest`, and runs deterministic intraday rebalancing automatically on `False -> True` Training Day flips.
  - Provides `filter_active_planned_today()` (`planned_today_meta`) and `async_compute_date_context(target_date)` for exact historical Diary targets, training day status, and biometrics.
- **`entity.py`, `sensor.py`, `switch.py`, `calendar.py`:**
  - `CaloriesBuddyEntity` unifies `DeviceInfo` and memoizes `extra_state_attributes` per `coordinator.data` snapshot identity (invalidated in `_handle_coordinator_update`).
  - `CaloriesBuddySensor` (10 sensors, surfacing `sugars_g` on `carbs_consumed` and `calories_consumed.by_slot`) and `CaloriesBuddyTrainingDaySwitch` (1 switch) define `_unrecorded_attributes` to keep HA's `recorder` database free of bulky JSON/diagnostic blobs.
  - `CaloriesBuddyCalendarEntity` projects confirmed/pending meals, uncovered planned slots, and daily summaries, logging structured warnings on malformed plan JSON.
- **`shopping_bridge.py` & `notifications.py`:**
  - `shopping_bridge.py` pushes items to `todo.add_item` concurrently via `asyncio.Semaphore(4)` + `asyncio.gather(..., return_exceptions=True)`, reporting `failed_count`/`failed_items` and leaving drafts uncommitted on partial failures.
  - `notifications.py` routes Companion App Confirm/Delete actions through `actions/meals.py` (triggering auto-rebalance and sending `clear_notification`), appends `+N more` / `+N altri` when meals exceed 4 items, and supports optional `clickAction`/`url`.

---

## 5. Core Engine & SQLite Storage

### 5.1 Async SQLite WAL Storage & Dual-Connection Design (`core/storage/database.py`)
Stored at `<ha_config>/.storage/ha_calories_buddy.db` (independent of HA's `recorder` purge window):

- **Writer Connection:** Opened with `isolation_level=None`, `PRAGMA journal_mode=WAL`, `PRAGMA synchronous=NORMAL`, `PRAGMA foreign_keys=ON`, `PRAGMA busy_timeout=5000`, `PRAGMA temp_store=MEMORY`, and `PRAGMA cache_size=-16000`. All write transactions serialize through `asyncio.Lock` + `BEGIN IMMEDIATE` (with `PRAGMA optimize` run on close).
- **Dedicated Read-Only Connection:** For file-backed databases, opens a second SQLite connection via `file:<path>?mode=ro` (`uri=True`) with `PRAGMA query_only=ON`, serving `fetch_one()` and `fetch_all()` concurrently without contending on the writer lock.
- **Versioned Idempotent Migrations (`001`–`006`):**
  - Uses a trigger-aware SQL statement splitter (preserving `CREATE TRIGGER ... BEGIN ...; END;` blocks) and skips already-existing columns on `ALTER TABLE ... ADD COLUMN`.
  - `001_initial.sql`: Base tables (`persons`, `global_foods`, `food_portions`, `person_food_overrides`, `person_preferences`, `meal_logs`, `meal_log_items`, `biometric_snapshots`, `meal_plans`, `meal_plan_days`, `meal_plan_items`, `shopping_drafts`, `shopping_draft_items`).
  - `002_phase2_and_hardening.sql`: `meal_feedback`, bilingual `global_foods.name_it`, plan fiber & `prep_minutes`.
  - `003_homemade_recipes.sql`: `recipes` and `recipe_ingredients`.
  - `004_phase3_butler_adaptive_workouts.sql`: `workout_schedules`, `training_day_overrides`, `adaptive_state`, adaptive biometric columns, and aisle/brand shopping columns.
  - **`005_wave2_indexes_fts5_and_normalization.sql`:** Drops redundant indexes duplicating `UNIQUE` constraints; normalizes `global_foods.category` to lowercase; adds 8 missing FK/query indexes; creates external-content FTS5 virtual table **`global_foods_fts`** (`tokenize='unicode61 remove_diacritics 2'`) synced via `AFTER INSERT`/`DELETE`/`UPDATE` triggers; adds `person_preferences.normalized_target_value` with deduplication and unique index `idx_person_prefs_unique_norm`; promotes `meal_plan_items.macro_fit_warning`.
  - **`006_wave3_sugars_and_portions.sql`:** Adds 6 nullable `REAL` sugars columns (`global_foods.sugars_per_100g`, `person_food_overrides.sugars_per_100g`, `meal_logs.total_sugars`, `meal_log_items.sugars`, `meal_plan_items.sugars`, `recipe_ingredients.sugars`). Initial planned ingredient weights (`PlannedIngredient.base_grams`) persist inside `meal_plan_items.ingredients_json`.
- **SHA-256 Warm-Boot Seeder (`seeder.py`):** Stores `seed_foods_sha256`, `seed_foods_count`, `seed_foods_null_it_count`, and `seed_foods_null_sugars_count` in `app_meta` to bypass JSON parsing on warm starts while idempotently backfilling bilingual names and `sugars_per_100g` onto untouched `source='seed'` rows during upgrades.

```mermaid
erDiagram
    persons ||--o{ person_food_overrides : customizes
    persons ||--o{ person_preferences : defines
    persons ||--o{ meal_logs : records
    persons ||--o{ meal_plans : follows
    persons ||--o{ meal_feedback : rates
    persons ||--o{ biometric_snapshots : tracks
    persons ||--o| adaptive_state : calibrates
    persons ||--o{ workout_schedules : schedules
    persons ||--o{ training_day_overrides : overrides
    persons ||--o{ shopping_drafts : edits

    global_foods ||--|| global_foods_fts : indexed_by
    global_foods ||--o{ food_portions : defines
    global_foods ||--o{ person_food_overrides : overridden_by
    global_foods ||--o{ meal_log_items : referenced_by
    global_foods ||--o| recipes : synced_from
    global_foods ||--o{ recipe_ingredients : used_in
    global_foods ||--o{ shopping_draft_items : purchased_as

    meal_logs ||--|{ meal_log_items : contains
    meal_plans ||--|{ meal_plan_days : spans
    meal_plan_days ||--|{ meal_plan_items : includes
    recipes ||--|{ recipe_ingredients : composed_of
    shopping_drafts ||--|{ shopping_draft_items : lists

    global_foods {
        text food_id PK
        text name
        text name_it
        text normalized_name
        text aliases_text
        text barcode_ean UK
        text category
        text preparation_state
        real kcal_per_100g
        real protein_per_100g
        real carbs_per_100g
        real fat_per_100g
        real fiber_per_100g
        real sugars_per_100g
        text label_standard
        real yield_factor
        text source
        int verified
        int atwater_warning
    }

    person_food_overrides {
        text override_id PK
        text person_id FK
        text food_id FK
        text preferred_alias
        real kcal_per_100g
        real protein_per_100g
        real carbs_per_100g
        real fat_per_100g
        real fiber_per_100g
        real sugars_per_100g
        real yield_factor
        text custom_portions_json
    }

    meal_logs {
        text log_id PK
        text person_id FK
        text log_date
        text meal_slot
        text status
        real total_kcal
        real total_protein
        real total_carbs
        real total_fat
        real total_fiber
        real total_sugars
        text plan_item_id
    }

    meal_log_items {
        text item_id PK
        text log_id FK
        text food_id FK
        real input_quantity
        text input_unit
        text input_state
        real resolved_grams_ref
        real kcal
        real protein
        real carbs
        real fat
        real fiber
        real sugars
        text confidence
        text warning_code
        text warning_detail
    }

    meal_plan_items {
        text plan_item_id PK
        text plan_day_id FK
        text meal_slot
        text title
        text ingredients_json
        real kcal
        real protein
        real carbs
        real fat
        real fiber
        real sugars
        int prep_minutes
        int macro_fit_warning
        text status
    }

    recipes {
        text recipe_id PK
        text food_id FK
        text name
        text category
        real servings
        text serving_unit
        real raw_total_grams
        real final_weight_g
        int allow_in_planner
    }

    biometric_snapshots {
        text snapshot_id PK
        text person_id FK
        text snap_date
        real weight_kg
        real weight_ema_kg
        real body_fat_pct
        real body_fat_ema_pct
        real active_kcal
        real total_kcal
        int steps
        real computed_tdee
        real adaptive_tdee_kcal
        real target_kcal
    }
```

### 5.2 Nutrition Resolution, Smart Portions, Lexical Scoring & External Providers
- **Food Resolution Waterfall (`core/nutrition/resolver.py`):**
  1. Personal Override (`person_food_overrides`) + Global Food Vault (`global_foods` via FTS5 `global_foods_fts`).
  2. External Providers (`OpenFoodFactsProvider` → optional `USDAProvider`).
  3. LLM Food Estimation fallback (always flagged `llm_estimated` → `PENDING_CONFIRMATION`).
- **Lexical & Unit-Aware Matching (`core/storage/food_repo.py`):**
  - Strips IT/EN stop words (`di`, `al`, `con`, `of`, `with`, etc.), computes token F1 + Jaccard similarity with a `recall < 0.5` floor, penalizes unrequested transformer head nouns (`lievito`/`yeast`, `aceto`/`vinegar`, `olio`/`oil`, `farina`/`flour`, `salsa`/`sauce`, etc. by `0.15×`/`0.20×`) and Italian modifier prepositions (`0.30×`), and penalizes non-liquid candidates when queried with liquid units (`ml`, `l`, `glass`, `can`, `bottle`, `pint`) before applying the `30.0` acceptance threshold.
- **6-Level Smart Portion Resolution (`core/nutrition/units.py` + `resolver.py`):**
  1. Exact mass (`g`, `kg`, `oz`, `lb`) and volume (`ml`, `l`).
  2. Personal `custom_portions` (`person_food_overrides`).
  3. Food-specific `food_portions` (seed staples + Open Food Facts `serving_size`, `product_quantity`, and multipack `N x M unit` synthesis).
  4. Category-aware defaults (`CATEGORY_DEFAULT_PORTIONS_G`: includes `pizza`, `prepared_meal`, `bakery`, expanded `beverage`; misleading generic `other.serving = 100g` removed).
  5. LLM total `estimated_grams` (`ParsedMealItemSchema.estimated_grams`) → emits `WarningCode.ESTIMATED_PORTION` (`ConfidenceLevel.MEDIUM`, routes to hybrid confirmation).
  6. Last-resort unknown unit (`quantity × 100g`) → emits `WarningCode.UNKNOWN_UNIT`.
- **Sugars & Atwater Validation (`core/nutrition/atwater.py`):**
  - Computes $4P + 4C_{\text{avail}} + 9F + 2\text{Fiber}$ (`sugars_g` is strictly a subset of carbs and never double-counted) and raises an Atwater warning if `sugars_g > available_carbs + 1.0`. Seed catalog validation verifies all 315 foods including 7 alcoholic beverages via $4P + 4C + 9F + 2\text{Fiber} + 7\text{Alcohol}$.
- **Provider Caches & Rate Limiting (`core/nutrition/providers/`):**
  - Both `OpenFoodFactsProvider` and `USDAProvider` use `_BoundedTTLCache` (LRU, `512` max entries, `900s` hit TTL, `300s` negative-hit TTL) and exponential backoff retries (`0.4s` base) for transient HTTP `429/500/502/503` statuses.
  - `OpenFoodFactsProvider` enforces an `_AsyncTokenBucket` rate limiter (default `10.0` RPM) across search/product calls and extracts `sugars_100g` + package/serving portions.
  - `USDAProvider` extracts `NUTRIENT_SUGARS_TOTAL (2000)` / `NUTRIENT_SUGARS_NLEA (1063)` and exposes `set_api_key()` to update credentials and clear caches without reconstructing services.

### 5.3 Decomposed Meal Planning, Slot Expiry & Reversible Rebalancing
`MealPlannerService` (`core/planner/meal_planner.py`) is decomposed into four focused collaborators plus deterministic scaling/rebalancing services:

| Module | Responsibility |
| :--- | :--- |
| `planner_quality.py` | `MealQualityValidator`: validates culinary sanity, sweet vs. savory slot alignment, anchor diversity, and swap quality. |
| `planner_catalog.py` | `VaultCatalogBuilder`: compiles compact bilingual Food Vault and opt-in Homemade Recipe hints for Chef prompts. |
| `planner_generation.py` | `SafeMealGenerator`: enforces the Zero-Trust Hard-Constraint Gate (`preferences.py`) with retries, parallel multi-day wave generation, and concurrent `ResolveCache`. |
| `planner_promotion.py` | `MealPromotionService`: converts planned meals or suggestions into confirmed `MealLog` entries at any scale factor while preserving `sugars_g`. |
| `macro_scaler.py` | Bounded algebraic ingredient scaling anchored on `PlannedIngredient.base_grams` (captured at generation and preserved across repeated rebalances). |
| `slot_resolver.py` | Slot normalization, time-of-day inference, and `is_slot_expired_for_today()` (Rule 1: strictly later slot logged; Rule 2: wall-clock `>= max(next_slot, target + 60m)` when `now_time` supplied; Rule 3: final slot of the day never expires before midnight). |
| `rebalancer.py` | `MealRebalancerService`: excludes expired/covered slots; returns `mode="budget_reached"` without mutating DB rows when remaining kcal `< 100` or `<= 5%` of target; rescales remaining items reversibly from `base_grams` (with optional LLM swap or 2–4d multi-day smoothing). |
| `shopping.py` | *The Butler*: aggregates unconsumed planned ingredients across single/household ranges, converts cooked → raw via `yield_factor`, converts eggs to `pcs`/`pz`, applies preferred brands, and maps categories to supermarket aisles. |

```mermaid
sequenceDiagram
    actor User
    participant Card as Custom Card / Assist
    participant Actions as actions/meals.py
    participant Resolver as FoodResolver + Units
    participant Rebal as MealRebalancerService
    participant DB as SQLite WAL DB

    User->>Card: Log or edit meal on date D
    Card->>Actions: async_log_meal_* / async_update_meal_item
    Actions->>Resolver: Resolve food (FTS5/OFF/USDA) & 6-level smart portion
    Resolver-->>Actions: Macros (incl. sugars_g) + confidence + warning_code
    Actions->>DB: Persist meal_log & meal_log_items (transaction)
    alt D == today
        Actions->>Rebal: rebalance_intraday(allow_llm_swap=False, now_time)
        Rebal->>DB: Read fresh totals + remaining non-expired plan items
        alt remaining_kcal < 100 or <= 5% target
            Rebal-->>Actions: mode="budget_reached" (0 DB mutations)
        else Rescale from base_grams
            Rebal->>DB: Update scaled planned grams & macros (preserving base_grams)
        end
    else D < today
        Actions->>Actions: Skip today auto-rebalance & invalidate 28d history cache
    end
    Actions-->>Card: Updated meal + EVENT_DATA_UPDATED
```

### 5.4 Physiology, Adaptive TDEE & Trends (`g/kg`)
- **BMR & TDEE (`core/physiology/{bmr,tdee,targets}.py`):** Katch-McArdle (with valid body fat %) or Mifflin-St Jeor; `static`, `wearable_dynamic` (7-day completed rolling baseline + live intraday surplus), and two-compartment `adaptive` closed-loop EMA calibration (`±75 kcal/week` clamp, `[0.65, 1.35]` wearable multiplier).
- **Trends Analytics (`core/physiology/trends.py`):** Computes 7/14/30/90-day points (`TrendPoint.sugars_g`), expected-vs-actual weight rate & goal ETA, `reference_weight_kg` (`weight_ema_kg` → latest raw `weight_kg` → `profile.initial_weight_kg`), 2-decimal `avg_{protein,carbs,fat,fiber,sugars}_g_per_kg`, and `avg_sugars_g` (averaging tracked days while ignoring legacy `None` days).

---

## 6. Zero-Build Modular ES Frontend Architecture (`frontend_dist/`)

The Custom Lovelace Card is built as **native zero-build ES modules** inside `custom_components/ha_calories_buddy/frontend_dist/`—requiring zero npm, bundler, or transpilation steps while delivering fast mobile performance and strict accessibility.

### 6.1 Static Asset Serving & Versioned Cache-Busting (`frontend.py`)
- Registers two `StaticPathConfig` routes pointing to `frontend_dist/`:
  1. **Versioned primary URL:** `/ha_calories_buddy/frontend/0.4.2/` with `cache_headers=True`. Auto-registered in Lovelace Storage Mode as `/ha_calories_buddy/frontend/0.4.2/ha-calories-buddy-card.js?v=0.4.2`, automatically migrating any prior versioned or legacy resource URL on startup.
  2. **Legacy unversioned fallback:** `/ha_calories_buddy/frontend/` with `cache_headers=False` for YAML-mode setups that prefer a version-independent URL.

### 6.2 Persistent Shell, Containment Safety & Lazy Module Graph
- **Persistent `<ha-card>` Shell (`ha-calories-buddy-card.js`):**
  - Constructs the Shadow DOM skeleton once in `constructor()` using shared constructable `adoptedStyleSheets` (`new CSSStyleSheet()`, with `<style>` fallback).
  - Places `<div id="modal-host">` **as a sibling outside `<ha-card>`**: because `ha-card` declares `container-type: inline-size` for `@container` responsive layout, placing `#modal-host` outside `<ha-card>` prevents CSS containment from trapping `position: fixed` modal backdrops.
  - Uses dirty bitflags (`header`, `busy`, `error`, `toast`, `tabs`, `bootstrap`, `view`) coalesced via `queueMicrotask` so busy bars, 4-second toast expiry, and error dismissals never rebuild `#view-host` or steal input focus.
  - Exposes `getGridOptions()` (`columns: 12`, `min_columns: 6`, `rows: 6`, `min_rows: 4`) alongside `getCardSize()` for native Home Assistant Sections dashboards.
- **Dynamic `import()` Lazy Loading:**
  - **Initial Diary paint** loads only the shell, `api.js`, `styles.js`, `utils.js`, `i18n/index.js`, synchronous `components/card-editor.js` (required immediately by HA's `getConfigElement()`), `controllers/diary-controller.js`, `views/diary-view.js`, `components/quick-log-bar.js`, and **only the active locale** (`i18n/en.js` OR `i18n/it.js`) fetched in parallel with `_bootstrap()`.
  - **Loaded on demand via dynamic `import()`:** inactive locale bundle, `components/modal.js`, `components/food-picker.js`, `components/barcode-scanner.js` → `barcode-decoder.js` → `barcode-worker.js`, `controllers/plan-controller.js` + `views/plan-view.js` + `views/workouts-subview.js`, `controllers/vault-controller.js` + `views/vault-view.js` + `views/recipes-subview.js`, and `controllers/auxiliary-controller.js` + `views/{shopping,trends,preferences}-view.js`.
  - `views/diary-view.js` replaces the obsolete `views/today-view.js` (which is removed as part of the Wave 4 shell cutover).

### 6.3 Controllers, API Deduplication & Shared Components
- **Uniform Controllers (`controllers/{diary,plan,vault,auxiliary}-controller.js`):** Each controller implements a uniform facade (`state`, `resetForPerson`, `isEditing`, `load`, `render`, `unmount`), attaches a single delegated listener on `#view-host` torn down via `AbortController`, guards async loads with monotonic `reqSeq`, caches tab data with dirty flags, and parallelizes independent reloads with `Promise.all`.
- **API Client (`api.js`):** Deduplicates concurrent identical idempotent reads via an `_inflight` `Map` cleared in `.finally()`, and speaks all Wave 3 contracts (`dashboard(date)`, `logWeight(pid, kg, date)`, `overrideFood`, `getRecipe`, `listRecipes({limit, offset, summaryOnly})`, `updateShoppingItem(..., {compact: true})`).
- **Shared Components (`components/`):**
  - `modal.js`: Accessible Shadow-DOM dialog (`role="dialog"`, `aria-modal="true"`, `aria-labelledby`, `Escape`/backdrop close, nested Shadow-DOM `Tab`/`Shift+Tab` focus trap, trigger focus restoration) mounted in `#modal-host`.
  - `food-picker.js`: Unified debounced Food Vault / Online / Barcode picker with monotonic `reqSeq`, `clearTimeout` on immediate submit, explicit loading/empty/error states, and live grams/kcal/sugars preview.
  - `card-editor.js`: Dark-mode localized `HaCaloriesBuddyCardEditor` using HA CSS variables, `ensureLanguageLoaded()`, and live `list_persons` dropdown.
  - `barcode-scanner.js` + `barcode-decoder.js` + `barcode-worker.js`: Native `BarcodeDetector.detect()` fast-path executed *before* any canvas allocation; zero-allocation pre-allocated typed-array scanline decoder (`Float32Array`/`Float64Array`/`Uint8Array`/`Int32Array`) with center-outward scan order, early consensus exit, and `canvas.width = canvas.height = 0` cleanup; offloaded to a **module Web Worker** (`OffscreenCanvas`/`ImageBitmap` transfer with transparent RGBA/main-thread fallback, 30s idle termination, 10s safety timeout); plus live viewfinder reticle, conditional Torch & Camera switcher, and HTTP photo capture fallback.
- **Design System & Accessibility (`styles.js` + `utils.js`):** Global `box-sizing: border-box`, `@container` responsive rules, native HA CSS custom properties, WCAG AA button/pill contrast, `:focus-visible` outlines, `@media (pointer: coarse)` 44px touch targets, shared `wireTwoTapConfirm` destructive confirmation helper, and cached `Intl.DateTimeFormat`/`Intl.NumberFormat` formatters.

---

## 7. Development, Testing & Quality Strategy

- **Isolated Python Environment:** Local `.venv` targeting Python `3.14` with dependencies pinned in `requirements.txt`.
- **Architectural Boundary Enforcement (`tests/core/test_architecture_boundary.py`):** AST-parses every module under `core/` and fails immediately if any `homeassistant` import appears.
- **Core Domain Unit Tests (`tests/core/`):** Fast, deterministic offline tests covering SQLite WAL + Migrations `001`–`006` + FTS5, SHA-256 seeder + 315-food Atwater/sugars integrity, lexical/liquid-unit matching, 6-level smart portions, OFF/USDA caches & rate limiting, BMR/Adaptive TDEE/Trends `g/kg`, decomposed meal planning, slot expiry, reversible `base_grams` rebalancing, and LLM schema repair.
- **HA Integration Tests (`tests/integration/`):** Powered by `pytest-homeassistant-custom-component`, covering Hub + Person ConfigFlow/OptionsFlow (sections, Identity step, 2-step LLM, translation parity), `DomainRuntime` & unload cleanup, coordinator caching & wearable activity detection, entities & `_unrecorded_attributes`, calendar projection, shopping partial failure, notifications, all 44 WebSocket commands, 100% `services.yaml` parity across all 23 services, and all 12 Assist tools.
- **Pure-Python Static JS Frontend Verification (`tests/integration/test_frontend.py`):** Because CI/runtime requires no `node` installation, `test_frontend.py` verifies the frontend in pure Python:
  - Versioned (`cache_headers=True`) and legacy (`cache_headers=False`) static path registration and Lovelace resource auto-migration.
  - Complete module inventory and brand PNG assets.
  - Export/hook presence, lazy-loading invariants (no static locale or non-default tab imports), and 100% `i18n/en.js` ↔ `i18n/it.js` key and `{placeholder}` parity.
  - Accessibility, responsive CSS, barcode worker/decoder, and feature regression guards.
- **Quality Gates:**
  ```bash
  .venv/bin/pytest -q tests/
  .venv/bin/pytest -q tests/core/test_architecture_boundary.py
  .venv/bin/ruff check custom_components/ tests/
  .venv/bin/mypy --no-incremental
  ```
