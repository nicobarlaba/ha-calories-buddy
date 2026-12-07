# HA Calories Buddy — User & Operator Manual

**Version:** `0.4.3` (*Navigable Diary, Sugars Tracking, Smart Portions, Auto-Rebalance, Wearable Activity Detection & Trends g/kg*)  
**Minimum Home Assistant:** `2026.10.0` (verified on `2026.11.3` / Python `3.14`)  
**Languages:** English (`en`) & Italian (`it`)

---

## Table of Contents

1. [Prerequisites & Compatibility](#1-prerequisites--compatibility)
2. [Installation](#2-installation)
3. [First-Time Setup Wizard & Options Flow](#3-first-time-setup-wizard--options-flow)
4. [LLM Provider Configuration Guide](#4-llm-provider-configuration-guide)
5. [Biophysical Sensor Mapping & Automatic Training Day Detection](#5-biophysical-sensor-mapping--automatic-training-day-detection)
6. [Physiology vs. Manual Target Modes](#6-physiology-vs-manual-target-modes)
7. [Daily Usage: Custom Lovelace Card](#7-daily-usage-custom-lovelace-card)
8. [Daily Usage: Voice Logging & Planning with Home Assistant Assist](#8-daily-usage-voice-logging--planning-with-home-assistant-assist)
9. [Barcode Scanner, Food Matching & Two-Tier Food Vault](#9-barcode-scanner-food-matching--two-tier-food-vault)
10. [Calendars, Sensors, Switches & Automations](#10-calendars-sensors-switches--automations)
11. [Home Assistant Services Reference](#11-home-assistant-services-reference)
12. [Lovelace YAML Mode Setup](#12-lovelace-yaml-mode-setup)
13. [Troubleshooting & FAQ](#13-troubleshooting--faq)
14. [Privacy, AI Disclosure & Medical Disclaimer](#14-privacy-ai-disclosure--medical-disclaimer)

---

## 1. Prerequisites & Compatibility

- **Home Assistant:** `2026.10.0` or newer (compatible with Home Assistant OS, Supervised, Container, and Core).
- **Lovelace Mode:** Both **Storage Mode** (default — Custom Card auto-registers with versioned cache-busting) and **YAML Mode** (manual resource snippet in [Section 12](#12-lovelace-yaml-mode-setup)) are supported, including Home Assistant **Sections** dashboards (`getGridOptions()`).
- **Barcode Scanning (HTTPS & Plain HTTP):**
  - Over **HTTPS** or `localhost` on browsers with live camera access, the scanner provides a live viewfinder reticle with conditional **Torch / Flashlight** and **Camera Switcher** controls, using a native `BarcodeDetector` fast-path and a bundled **module Web Worker** pure-JS decoder fallback.
  - Over **plain HTTP LAN** installs or mobile WebViews without live camera `BarcodeDetector` (such as iOS Safari / Companion App), tap **Photo / Gallery Barcode** to snap or upload a barcode image decoded locally in-browser (`EAN-13`, `EAN-8`, `UPC-A`). Manual EAN/UPC typing works everywhere.
- **LLM Optional:** Natural-language meal parsing and AI recipe/plan generation require a Home Assistant `ai_task.*` entity, a cloud LLM API key, or a local LLM server (Ollama / LM Studio). Manual search, the 315-food Vault, Homemade Recipes, barcode scanning, sensors, calendars, physiological target math, and deterministic intraday rebalancing work **100% offline** with provider set to `none`.

---

## 2. Installation

### Option A — Home Assistant Marketplace / HACS (Recommended)

Click the **My Home Assistant** badge in [README.md](../README.md) or add the repository manually:

1. Open **Settings → Marketplace** (or **HACS** on older installs).
2. Open the top-right `⋮` menu → **Custom repositories**.
3. Add repository URL: `https://github.com/nicobarlaba/ha-calories-buddy`
4. Select Category: **Integration**.
5. Click **Add**, find **HA Calories Buddy**, and click **Download / Install**.
6. **Restart Home Assistant** so the integration and its Python runtime dependencies (`aiosqlite`, `pydantic`) are loaded.

### Option B — Manual Installation

1. Copy the `custom_components/ha_calories_buddy` folder into `<ha_config>/custom_components/ha_calories_buddy`.
2. **Restart Home Assistant**.

---

## 3. First-Time Setup Wizard & Options Flow

`ha-calories-buddy` uses a **1 Household Hub + N Person Profiles** architecture:

### Part 1 — Household Hub Setup (First Run)

1. Go to **Settings → Devices & Services → + Add Integration**.
2. Search for **HA Calories Buddy**.
3. **Step 1 (`hub`) — Household Hub — Language & AI Provider:**
   - **Default Language:** `en` (English) or `it` (Italiano).
   - **Default LLM Provider:** Shared across household members unless a person configures an override (see [Section 4](#4-llm-provider-configuration-guide)). Choose `Home Assistant AI Task` to reuse an existing HA AI integration without duplicating credentials, a direct cloud/local provider, or `None` for 100% offline tracking.
   - **USDA FoodData Central API Key (optional):** Enables US database fallback alongside Open Food Facts.
   - **Household Food Baseline Notes (optional):** Shared baseline household notes/preferences.
4. **Step 2 (`hub_llm`, conditional) — Provider Settings:**
   - Shown only when the selected provider is not `none`, displaying a friendly provider title (e.g., *Home Assistant AI Task*, *Anthropic Claude*, *Google Gemini*) and **only** the fields required by that provider.
   - Field-level validation highlights missing API keys (`api_key_required`) or model names (`model_required`) directly on the corresponding input, and performs a live connectivity check before saving.

### Part 2 — Adding Person Profiles (1..N Household Members)

1. Click **+ Add Integration → HA Calories Buddy** again (repeat once per monitored person).
2. **Step 1 (`person_identity`) — Person Identity & Home Assistant Mapping:**
   - Select the Home Assistant **`person.*`** entity (for example, `person.marco`). If linked to an HA login user, `Display Name` and `Home Assistant User ID` are auto-detected.
   - Choose `Language`: **Inherit from Hub**, `English`, or `Italiano`.
3. **Step 2 (`person_biometrics`) — Biometrics, Goals & TDEE Engine:**
   Organized into three clean collapsible sections:
   - **`body_metrics` (expanded):** Biological Sex, Birth Year, Height (`cm`), Initial Weight (`kg`), optional Body Fat `%` (enables Katch-McArdle BMR).
   - **`goals` (expanded):** **Target Mode** (`Physiology-Guided` or `Manual / Nutritionist Plan`), Goal (`lose_weight`, `maintain`, `recomposition`, `gain_muscle`), Weekly Weight Change Rate (`kg/week`), and optional `Target Weight` / `Target Body Fat %` for Trends ETA projection.
   - **`tdee_settings` (collapsed by default):** TDEE Engine (`static`, `wearable_dynamic`, `adaptive`), Baseline Activity Level (`PAL`), and Wearable Calorie Correction Factor (default `1.0`).
4. **Step 3 (`person_manual_targets`, conditional) — Manual / Nutritionist Macro Targets:**
   Shown only when `Target Mode` is `manual`, organized into two collapsible sections:
   - **`rest_targets` (expanded):** Daily Calories, Protein, Carbs, Fat, and optional Fiber (`g`).
   - **`training_targets` (collapsed unless populated):** Optional Training Day overrides for Calories, Protein, Carbs, Fat, and Fiber (`g`).
5. **Step 4 (`person_entities`) — Biophysical Sensors & Household Services:**
   Optionally map HA weight/body-fat/energy/steps sensors, Garmin Coach workout `calendar.*`, completed activities `sensor.*` (`activities_entity`), `todo.*` shopping list, and `notify.*` service (see [Section 5](#5-biophysical-sensor-mapping--automatic-training-day-detection)).
6. **Step 5 & 6 (`person_llm` → `person_llm_details`) — 2-Step Per-Person LLM Override:**
   - Leave override disabled to inherit the Household Hub LLM.
   - Enable override and pick a provider; clicking Submit opens `person_llm_details` showing **only** the settings required by that provider (matching the Hub wizard).
7. **Step 7 (`person_diet`) — Meal Schedule & Dietary Constraints:**
   Customize comma-separated meal slots (e.g., `Breakfast, Lunch, Snack, Dinner` or `Colazione, Pranzo, Spuntino, Cena`), dietary pattern (`omnivore`, `mediterranean`, `vegetarian`, `vegan`, `pescatarian`, `keto`), allergies, intolerances, and excluded foods.

### Editing Existing Profiles (Options Flow)

Open **Settings → Devices & Services → HA Calories Buddy → Configure** on the Hub or any Person entry at any time without recreating entities:

- **Person Options Menu (`init`):**
  1. **Identity, Linked Person & Language (`identity`):** Rename the profile (automatically updates the Config Entry title), remap the HA `person.*` entity / `ha_user_id`, or change the language override post-setup.
  2. **Biometrics & Calorie Targets (`biometrics` → conditional `manual_targets`):** Same collapsible sections (`body_metrics`, `goals`, `tdee_settings`, `rest_targets`, `training_targets`). Clearing an optional field inside any section cleanly resets it to unset (`None`).
  3. **Mapped Sensors & Services (`entities`):** Add, change, or clear any linked HA sensor, calendar, todo list, or notification service.
  4. **Per-Person LLM Override (`llm` → `llm_details`):** 2-step override flow with field-level validation; disabling the override or selecting `none` clears stored per-person credentials.
  5. **Meal Slots & Dietary Constraints (`diet`):** Update meal slots, dietary regime, allergies, intolerances, and blacklist.

---

## 4. LLM Provider Configuration Guide

| Provider Value | Display Name | Endpoint / Auth | Suggested Default Model | Notes |
| :--- | :--- | :--- | :--- | :--- |
| `ha_ai_task` | Home Assistant AI Task | Reuses an existing Home Assistant `ai_task.*` entity | Managed in HA | **Recommended** if you already configured Google AI, OpenAI, Anthropic, or Ollama in HA — zero duplicated API keys or URLs. Step 2 shows only the `ai_task.*` selector. |
| `none` | None | No network / no API key | — | Manual search, paginated Food Vault, Homemade Recipes, barcode scanning, and deterministic rebalancing remain 100% active. |
| `openai` | OpenAI | OpenAI API key (`https://api.openai.com/v1`) | `gpt-4o-mini` | Native JSON schema + automatic repair retry (default timeout `60s`, configurable). |
| `anthropic` | Anthropic Claude | Anthropic API key (`https://api.anthropic.com`) | `claude-sonnet-4-5` | Forced structured tool output (default timeout `60s`, configurable). |
| `gemini` | Google Gemini | Google AI Studio API key | `gemini-2.5-flash` | Sanitized `responseSchema` JSON mode (default timeout `60s`, configurable). |
| `ollama` | Ollama | Local URL (default `http://localhost:11434`) | `qwen2.5:14b` | 100% local; default timeout is `180s` (configurable up to `600s`) for multi-meal planning. |
| `openai_compatible` | OpenAI-Compatible | Custom Base URL (default `http://localhost:1234/v1`) + optional key | `local-model` | Works with **LM Studio**, OpenRouter, vLLM, Groq, and LocalAI (default timeout `180s`). |

> **Important:** The LLM **never** calculates final calories or sums macros. It extracts food names, brands, quantities, units, preparation states, and optional estimated household portion weights into a strict JSON schema; Python resolves nutrition deterministically from the Food Vault and structured databases.

---

## 5. Biophysical Sensor Mapping & Automatic Training Day Detection

In Setup Step 4 (or **Configure → Mapped Sensors & Services**), link Home Assistant entities using native selectors:

- **Body Weight Sensor (`sensor.*`):** Automatically converts `kg`, `lb`/`lbs`/`pound`/`pounds`, and `g` into `kg` (validated within `20–350 kg`).
- **Body Fat % Sensor (`sensor.*`):** Accepts percentages (`3%–65%`) and switches BMR calculation to **Katch-McArdle** when valid.
- **Active Calories Burned Sensor (`sensor.*`, e.g., Garmin Connect):** Automatically converts `kcal`, `kJ`, `MJ`, `Mcal`, `Wh`, and `kWh` into `kcal`.
- **Total Calories Burned Sensor (`sensor.*`, e.g., Garmin Connect):** Preferred source for `wearable_dynamic` baseline when available.
- **Daily Steps Sensor (`sensor.*`):** Recorded into daily biometric snapshots.
- **Workout Schedule Calendar (`calendar.*`, e.g., `calendar.connect_<user>_scheduled_workouts`):** Syncs Garmin Coach or scheduled workout calendars over a 7-day window to detect Training Days automatically and inform the AI Meal Planner.
- **Completed Activities Sensor (`sensor.*`, e.g., `sensor.connect_<user>_last_activities` or Strava):** Surfaces recent completed activities inside **Plan → Workouts** and powers **automatic Training Day detection** when you record an unplanned workout!
- **Shopping List (`todo.*`):** Target list entity (supports sharing one household list across multiple persons).
- **Notification Service (e.g., `notify.mobile_app_phone`):** Receives Companion App actionable notifications (**Confirm** / **Delete** on pending meals and **Undo** on voice/service logs) handled natively via `mobile_app_notification_action`. Notifications summarize up to 4 items (appending `+N more` / `+N altri` for larger meals), automatically dismiss themselves (`clear_notification`) after confirmation or deletion, and trigger deterministic auto-rebalancing when confirmed or deleted.

### Automatic Training Day Detection from Wearable Activities (`activities_entity`)

When `activities_entity` is mapped, HA Calories Buddy inspects wearable activity lists (`last_activities`, `recent_activities`, `activities`, single `last_activity`, or flat attributes supporting `startTimeLocal`, `start_date_local`, `startTime`, `beginTimestamp` in ms, `moving_time`, `elapsed_time`, `calories`/`activeKilocalories`):

- **Micro-Noise Filter:** Short or trivial activities (`duration < 10 min` AND `calories < 50 kcal`, or `calories < 50 kcal` when duration is absent) are ignored so quick walks or accidental recordings never flip your day into a Training Day.
- **Precedence Order (highest to lowest):**
  1. **Manual Override (`manual_on` / `manual_off`):** Always wins. Setting today manually to **Rest (`manual_off`)** explicitly suppresses calendar, weekly schedule, and wearable activity auto-detection.
  2. **Workout Calendar (`calendar`):** Scheduled Garmin Coach / calendar event on that date.
  3. **Weekly Schedule (`schedule`):** Enabled recurring Mon–Sun workout slot.
  4. **Wearable Activity (`activity`):** Meaningful completed activity recorded on that date.
  5. **Rest Day (`rest`):** Default when none of the above apply.
- **Automatic Intraday Rebalance:** When a newly synced wearable activity flips today from **Rest → Training**, daily targets update immediately (activating `training_targets` in Manual Mode or reflecting updated targets) and remaining planned meals for today are deterministically rebalanced without an LLM call.

### Resilience Against Unavailable Sensors

Every night at `23:55` (and whenever you log weight manually), the coordinator persists a `BiometricSnapshot` to SQLite (`.storage/ha_calories_buddy.db`). If a smart scale or wearable entity temporarily goes `unavailable` or `unknown`, HA Calories Buddy safely falls back to the latest valid stored snapshot without breaking targets or sensors.

---

## 6. Physiology vs. Manual Target Modes

### BMR Equations
- **Katch-McArdle** (used automatically when valid Body Fat `%` is present):  
  $\text{BMR} = 370 + 21.6 \times \text{LBM}_{\text{kg}}$
- **Mifflin-St Jeor** (used when Body Fat `%` is unavailable):  
  $\text{BMR} = 10W + 6.25H - 5A + s$ ($s = +5$ male, $-161$ female)

### TDEE Engines (Anti-Double-Counting & Morning Budget Protection)
1. **`static`:** $\text{TDEE} = \text{BMR} \times \text{PAL}$ (`sedentary: 1.2`, `light: 1.375`, `moderate: 1.55`, `very_active: 1.725`, `athlete: 1.9`).
2. **`wearable_dynamic`:**
   - Uses a **7-day rolling average of completed past days** (`total_kcal`, or `BMR + active_kcal × correction_factor`) to establish today's morning baseline—so cumulative wearable sensors starting at `0` at midnight never make your 09:00 AM budget artificially tiny.
   - Only when today's live active expenditure exceeds your 7-day average active burn does the surplus `(today_active - baseline_active) × correction_factor` increase today's budget.
   - Falls back cleanly to the static prior until at least 3 completed past snapshots exist.
3. **`adaptive` (Closed-Loop Hybrid Model):**
   - Evaluates a 14–28 day rolling window (requiring `>= 14d` span, `>= 4` weigh-ins, and `>= 70%` logged adherence) comparing intake against **weight EMA (`alpha = 0.12`)** and, when body fat data is available without BIA noise (`|ΔBF%| <= 2.5%`), two-compartment **Fat Mass (`9400 kcal/kg`) + Lean Mass (`1800 kcal/kg`)** energy balance.
   - Clamps weekly drift to `±75 kcal/week` max, auto-calibrates your wearable multiplier inside `[0.65, 1.35]`, and falls back gracefully to `wearable_dynamic` or `static` during bootstrap or low adherence.

### Macro, Fiber & Sugars Accounting & Safety Guardrails
- Protein is anchored to `1.8–2.0 g/kg` body weight (or automatically anchored to **Lean Body Mass** at `2.0–2.2 g/kg LBM` when body fat exceeds `25%` male / `32%` female).
- Essential fat floor (`>= 0.65 g/kg`, target `25%` of kcal) is preserved before assigning remaining calories to carbohydrates.
- **Dietary Fiber Target:** Computed automatically at `14g per 1000 kcal` clamped to `[20g, 45g]` in Physiology mode, or explicitly configurable per rest/training day in Manual mode (`manual_fiber_g`, `manual_training_fiber_g`).
- **Sugars (`sugars_g`) Sub-Quota:** Tracked inside Carbohydrates (*"of which sugars"* / *"di cui zuccheri"*). Sugars are **never** double-counted in Atwater calorie validation ($4P + 4C_{\text{avail}} + 9F + 2\text{Fiber}$); labels reporting `sugars_g > available_carbs + 1.0 g` automatically raise an Atwater warning. Legacy foods/days without sugar data remain untracked (`null`) rather than showing a misleading `0 g`.
- Non-blocking `safety_warnings` (`excessive_deficit`, `low_calorie_floor`, `fat_floor_strained`) appear localized inside the Custom Card and on `sensor.*_calories_target` if configured rates are overly aggressive.

---

## 7. Daily Usage: Custom Lovelace Card

In standard Home Assistant Storage dashboards, the versioned module URL **`/ha_calories_buddy/frontend/0.4.3/ha-calories-buddy-card.js?v=0.4.3`** is registered automatically on startup with HTTP caching enabled (and any older resource URL such as `0.4.2`, `0.4.1`, `0.4.0`, `0.3.1`, or the legacy unversioned path is migrated automatically).

1. Refresh your browser (`Ctrl+Shift+R` / clear mobile app cache once if upgrading).
2. Edit a dashboard → **+ Add Card** → search **HA Calories Buddy** (or add YAML `type: custom:ha-calories-buddy-card`). In Home Assistant **Sections** dashboards, the card ships responsive grid defaults (`columns: 12`, `min_columns: 6`, `rows: "auto"`, `min_rows: 4`).
3. Use the Dark-Mode-ready visual **Card Editor** to set an optional custom title or pin a specific person from the dropdown (default **Auto** detects the signed-in Home Assistant user `hass.user.id`).
4. Navigate via the 5 main tabs (**Diary · Plan · Shop · Vault · Trends**) and the header **`⚙️`** icon button for **Preferences**, alongside the header **Training Day** chip (showing the active source, including **Wearable Activity**) and **`↻`** refresh button.

### `Diary` Tab (Navigable & Editable Daily Log)
Renamed from **Today** (`Oggi`) → **Diary** (`Diario`), the primary view supports full date navigation and editing:

- **Date Navigation Bar & Past-Day Editing:**
  - Step backward/forward with **`◀`** / **`▶`** (`▶` is disabled on today), pick any date from the native date picker, or tap **Back to Today** (`Torna a Oggi`) when inspecting a past date.
  - Viewing a past date displays a subtle past-day banner along with that date's exact historical calorie/macro targets, Training Day status, meals, and biometrics.
  - Logging, editing, confirming, or deleting meals on a past date writes cleanly to that date without triggering today's auto-rebalance, and automatically invalidates cached trend history.
  - **Historical Weight Logging:** Even when an automatic smart scale sensor is mapped, past dates always let you toggle manual weight entry to record a missed weigh-in, automatically recomputing chronological weight EMAs across subsequent days.
- **Calorie Ring, Fiber Bar, Sugars Sub-Quota & Macro Donut:**
  - Live consumed vs. target `kcal`, Protein, Carbs (**with `of which sugars Yg` / `di cui zuccheri Yg`** whenever sugars are tracked), Fat, and Fiber, plus Remaining/Over-budget pill, TDEE pill, and a **Consumed / Target** Macro Distribution Donut Chart.
- **Quick AI Natural-Language Bar & Time-Aware Slot Selector:**
  - Accept or switch the time-of-day suggested meal slot pill, type a meal in plain English or Italian, and press Enter (e.g., *"For lunch 80g Scotti basmati rice, 1 tbsp olive oil, 250g cooked lentils"*), or tap **Manual** / **Barcode** to log deterministically into the selected date.
- **Hybrid Confirmation Banner (`Needs Confirmation`) & Smart Portions:**
  - High-confidence logs save immediately as **Confirmed**.
  - Items flagged with AI estimation (`llm_estimated`), raw/cooked state ambiguity (`ambiguous_state`), Atwater mismatch (`atwater_warning`), **LLM estimated household portion (`estimated_portion`)**, or unknown unit (`unknown_unit`) are saved as **Pending Confirmation** with clear warning badges and tooltips.
  - Review pending items inline: adjust quantity, unit, or `Raw / Cooked / Ready to eat`, then tap **Confirm** (or **Confirm & Save Food** to promote an AI-estimated food permanently into the Food Vault).
- **1-Tap "Remember Portion" in Inline Edit:**
  - When editing any logged food linked to the Food Vault using a non-mass household unit (`piece`, `slice`, `cup`, `tbsp`, `pack`, `serving`, `can`, `bottle`, `pint`, etc.), check **"Remember: 1 `<unit>` = Xg for this food"** (*"Ricorda: 1 `<unità>` = Xg per questo alimento"*).
  - Saving merges that unit into your personal `custom_portions` override without altering other custom units or macros, so future logs resolve accurately on the first try.
- **Unified Slot Diary:**
  - Confirmed items in the same slot group into one combined slot card with summed macros (including compact `· sug. Yg` when `> 0`), 1-tap inline slot reassignment, inline edit/swap, **`+ Add Ingredient`**, remove (`✕`), and toast **Undo** on deletes.
- **Smart Planned Meals & Reversible Auto-Rebalance (Today):**
  - Unlogged planned slots automatically hide once **expired** (either because a strictly later slot was logged, or local time passed `max(next_slot_time, target_slot_time + 60 min)` — while **always preserving the last meal of the day** until midnight).
  - Every meal change on today (logging, editing, deleting, restoring, confirming, promoting a plan meal, or toggling today's Training Day) runs a **zero-LLM deterministic intraday rebalance** anchored to each ingredient's initial planned `base_grams` (displaying a subtle **Auto-rebalanced** badge). Because scaling anchors to `base_grams`, deleting or shrinking an off-plan meal scales remaining dinner/snack portions cleanly back up!
  - If today's remaining calories drop below `< 100 kcal` or `<= 5%` of your daily target, unlogged remaining proposals are suppressed instead of being shrunk to tiny portions, showing a **"Daily calorie target reached"** banner with 1-tap **Rebalance Today** and **Smooth Next 3 Days** actions.
  - Each planned card on Diary also supports `0.75×` / `1.0×` / `1.25×` quick promotion and an inline **Swap** instruction box.

### `Plan` Tab & `Workouts` Sub-Tab
- **Realtime Sync:** Voice/Assist logs and service calls emit `ha_calories_buddy_updated` and read fresh SQLite totals so the Custom Card updates live.
- **Suggest Meal ("What should I eat now?"):** Slot-aware suggestions (1–3 options) honoring hard dietary constraints and macro targets, with **Log as Eaten** and a **Dismiss** button to clear proposals cleanly.
- **1–7 Day Meal Plan & Plan ↔ Log Sync:** Generate a macro-scaled plan (`±5%` daily accuracy) with optional **Meal Prep Batch Mode**. Generating over an existing active plan opens an accessible confirmation dialog first. Off-plan logs automatically mark covered slots `🔄 Replaced`; deleting an off-plan log restores the planned slot. Expand any dish to view ingredients, sugars (`· sug. Yg`), and steps; swap with a custom instruction; promote at `0.75×` / `1.0×` / `1.25×`; or rate dishes (`Like`, `Dislike`, `Never Suggest`).
- **Workouts (`Plan → Workouts` & Header Training Chip):** Toggle today between **Training** and **Rest**, or rely on automatic detection from **Workout Calendar**, **Weekly Schedule** (editable with native `<input type="time">` and activity types including `strength`, `cardio`, `running`, `cycling`, `hiit`, `mobility`, `sport`, `other`), and **Wearable Completed Activities (`activities_entity`)**. Recent wearable activities and the active Training Day source (`Manual`, `Calendar`, `Schedule`, `Wearable Activity`, or `Rest`) are surfaced directly in the banner and header chip.

### `Shop` Tab (*The Butler*)
- Generate an aisle-grouped editable grocery draft across any date range (with optional multi-person **Merge household plans**), excluding already-logged meals, converting cooked recipe weights back to raw purchase quantities via `yield_factor`, converting whole eggs into `pcs`/`pz`, and applying preferred brands.
- Checking off items or editing quantities/units updates **optimistically in-place** (using compact WebSocket deltas without rebuilding the view or losing scroll position, rolling back cleanly on error).
- Push checked items to Home Assistant `todo.*` while skipping active duplicates and reporting any partial failures safely without marking failed pushes as committed.

### `Trends` Tab (`7d / 14d / 30d / 90d` + Inline `g/kg`)
- Switch across **`7 Days` / `14 Days` (default) / `30 Days` / `90 Days`**.
- **KPI Overview:** Expected vs. Actual weekly weight rate + Goal ETA, Adaptive TDEE confidence & wearable multiplier, and Logging / Calorie adherence.
- **Daily Macro & Fiber Averages with Inline `g/kg`:**
  - Each of the 4 macro cards (Protein, Carbs, Fat, Fiber) displays its average daily grams alongside **inline `g/kg`** (e.g., `136 g (1.7 g/kg)`), anchored to a compact **`Ref. <weight> kg`** badge in the section header (derived from current weight EMA → latest raw weigh-in → profile initial weight).
  - The Carbs card also shows average tracked sugars (**`avg sugars Yg`**) when sugar-tracked logs exist in the window.
- **Interactive SVG Charts:**
  - **Daily Calories vs Target** with a clear HTML color legend (`On target`, `Under target`, `Over target`, `Target line`).
  - **Weight & Body Composition** with instant in-place toggling across **Weight**, **Body Fat %**, and **Lean Mass** (without re-rendering the other charts).
  - **TDEE Calibration Trend** showing adaptive trajectory.
  - Tap or click any day bar/point on mobile or desktop to inspect exact daily values in the readout strip.

### `⚙️ Preferences` View
- Manage **Global Household** rules (shared allergens/blacklist) and **Personal Overrides** (`allergy`, `intolerance`, `blacklist`, `dislike`, `like`, `love`, `preferred_brand`) across localized target types (`ingredient`, `category`, `brand`, `dish`), enforced deterministically by HA Calories Buddy's Zero-Trust Hard-Constraint Gate before any AI meal reaches your plan.

---

## 8. Daily Usage: Voice Logging & Planning with Home Assistant Assist

HA Calories Buddy registers a native Home Assistant Assist `llm.API` (`HA Calories Buddy`) with **12 focused tools**:

| Tool | Mode | Parameters | Purpose |
| :--- | :--- | :--- | :--- |
| `log_meal` | LLM | `text`, `meal_slot?`, `date?`, `person?` | Parse & log a natural-language meal utterance. |
| `add_meal_item` | Deterministic | `food_name`, `quantity`, `unit?`, `state?`, `brand?`, `meal_slot?`, `date?`, `person?` | Append a forgotten ingredient to an existing meal or create one in `meal_slot`. |
| `update_meal_item` | Deterministic | `item_name?`, `new_quantity?`, `new_unit?`, `new_state?`, `replacement_food_name?`, `replacement_brand?`, `new_meal_slot?`, `date?`, `person?` | Adjust quantity/unit/state, swap a food from the Vault, or move a meal's slot. |
| `remove_meal_item` | Deterministic | `item_name`, `date?`, `person?` | Remove an ingredient (soft-deleting the parent meal if it was the last item). |
| `get_today_nutrition_summary` | Deterministic | `date?`, `person?` | Fresh SQLite summary of kcal, P/C/F/Fiber, `sugars_consumed_g`, TDEE, pending count, and remaining planned meals. |
| `suggest_meal` | LLM | `meal_slot?`, `hint?`, `max_cook_minutes?`, `budget_mode?`, `person?` | Propose 1–3 macro-scaled meals honoring constraints (`auto`/`remaining`/`slot`). |
| `generate_meal_plan` | LLM | `num_days?`, `meal_prep_mode?`, `notes?`, `start_date?`, `person?` | Generate a 1–7 day active meal plan. |
| `swap_plan_meal` | LLM | `meal_slot`, `instruction?`, `date?`, `person?` | Replace a planned slot while keeping daily macro targets. |
| `rebalance_today` | Deterministic\* | `spread_days?`, `person?` | Rebalance remaining meals today (or smooth across 2–4 days). Uses LLM swap fallback only if LLM is enabled. |
| `manage_shopping_list` | Deterministic | `action`, `days?`, `include_household?`, `item_label?`, `quantity?`, `unit?`, `person?` | `get`, `generate`, `add_item`, or `commit` grocery drafts to HA `todo.*`. |
| `get_nutrition_trends` | Deterministic | `days?` (default `14`), `person?` | 7/14/30/90d pace, ETA, adaptive TDEE, macro averages in `g` & `g/kg`, `reference_weight_kg`, and sugars averages. |
| `manage_workouts` | Deterministic | `action`, `is_training_day?`, `date?`, `person?` | `status`, `list_schedule`, `set_training_day`, or `clear_training_day`. |

### Smart Dynamic Tool Filtering
- **Single-Person Households:** When only one Person Profile is configured, the optional `person` parameter is automatically omitted from every tool schema to simplify voice prompts and prevent unnecessary disambiguation.
- **Offline / LLM-Disabled Mode (`provider = none`):** The 4 LLM-dependent tools (`log_meal`, `suggest_meal`, `generate_meal_plan`, `swap_plan_meal`) are automatically hidden, while all **8 deterministic tools** remain active for your Assist conversation agent.
- **Fast Voice Responses:** Mutating Assist tools trigger non-blocking coordinator refreshes for lower voice latency, while `get_today_nutrition_summary` and `rebalance_today` always read fresh SQLite totals so back-to-back tool calls never see stale numbers.

### Enabling Assist Tools
1. Open **Settings → Voice assistants** and select your Assist pipeline / Conversation Agent.
2. Under **Control Home Assistant / Assist APIs**, enable **HA Calories Buddy**.

### Example Voice Commands
- *"At lunch I had 80g Scotti basmati rice, 1 tablespoon olive oil, and 250g cooked lentils."*
- *"Add 10g of extra virgin olive oil to my lunch."*
- *"Change my basmati rice to 100 grams and move the meal to Dinner."*
- *"Remove the olive oil from lunch."*
- *"How many calories, protein, and sugars do I have today?"*
- *"What are my 14-day protein grams per kilo and weight trend?"*
- *"Suggest a quick high-protein dinner within my remaining macros today."*
- On shared smart speakers without an authenticated `user_id`, name the person explicitly: *"Log for Marco: 150g Greek yogurt 0%."*

---

## 9. Barcode Scanner, Food Matching & Two-Tier Food Vault

### Barcode Scanning (Live Camera, Photo Fallback & Web Worker)
1. Click **Barcode** in the Diary Quick Log bar or inside the **Food Vault** tab.
2. **Choose your capture mode:**
   - **Live Camera (HTTPS / `localhost`):** Tap **Start Camera** to open the viewfinder reticle. Where supported by your device camera, conditional **Torch / Flashlight** and **Switch Camera** buttons appear automatically. Decoding runs via the native browser `BarcodeDetector` fast-path first, falling back to a **module Web Worker** pure-JS EAN scanline decoder so the UI stays smooth.
   - **HTTP / iOS Photo Capture Fallback:** On plain HTTP LAN setups or browsers without live camera `BarcodeDetector`, tap **Photo / Gallery Barcode** (`📸`) to snap or upload a product barcode photo decoded locally in the Web Worker (`EAN-13`, `EAN-8`, `UPC-A`).
   - **Manual Entry:** Type or paste any EAN/UPC digits at any time.
3. HA Calories Buddy checks the local Food Vault first, then queries **Open Food Facts** (extracting `sugars_100g` and synthesizing realistic `serving` / `pack` / `piece` / `can` portions from `serving_size`, `product_quantity`, and multipacks like `2 x 125g`), runs the **EU/US Atwater consistency check**, and highlights label mismatches with an `Atwater Warning` badge.
4. Review or edit macros (including optional **Sugars / 100g**) and click **Save to Global Vault** or **Save & Log** (logging directly into the currently selected Diary date).

### Improved Food Matching & Smart Portions
- **Lexical & Unit-Aware Matching:** Food resolution strips IT/EN stop words, applies a recall floor plus transformer-noun / modifier-preposition penalties, and scores liquid units (`ml`, `l`, `glass`, `bottle`, `can`, `pint`) against liquid categories/names. This prevents false positives such as matching *"birra"* / *"beer"* to *"Lievito di birra"* (brewer's yeast), *"vino"* to *"Aceto di vino"*, or *"latte"* to *"Cioccolato al latte"*.
- **Category-Aware Smart Portions:** Household units resolve deterministically in priority order: exact mass/volume → personal `custom_portions` → Food Vault `food_portions` → category defaults (including `pizza`: `piece=330g, slice=85g`; `prepared_meal`: `serving=300g, piece=250g, pack=300g`; `bakery`: `piece=70g, slice=60g`; `beverage`: `can=330g, bottle=330g, pint=500g, cup=200g, pack=200g, serving=250g`) → LLM total `estimated_grams` (flagged as `estimated_portion` for confirmation) → unknown-unit fallback. The misleading generic `100g` fallback for `other.serving` has been removed.

### Two-Tier Food Vault (`Vault` Tab)
- **Expanded Bilingual Seed Catalog (315 Verified Staples):** Pre-seeded with **315 verified Italian/English foods** across all categories — all backfilled with CREA/USDA-aligned `sugars_g` — including expanded beverages (26 items, with 7 alcoholic drinks carrying `alcohol_g` validated at `7 kcal/g` in Atwater checks), pizzas, bakery staples, and common prepared meals with realistic household portions, alongside every barcode scan, USDA hit, or custom food you save.
- **Fast Search, Category Filters & Quick Log:** Backed by SQLite FTS5 accent-insensitive search, category filter chips, pagination (`Previous` / `Next`), a category selector (`pizza`, `prepared_meal`, `bakery`, `beverage`, etc.) + **Sugars / 100g** field on **Add Custom Food**, accessible `⚠️` Atwater warnings, and a 1-tap **Log** action right from Vault rows.
- **Personal Overrides:** Click **Edit** on any food to create a per-person override without affecting other household members:
  - Set a **Personal Alias** (e.g., *"My al dente basmati"*).
  - Customize macros (including **Fiber / 100g** and **Sugars / 100g**) or your personal cooked/raw **Yield Factor**.
  - Define **Custom Portions** using `unit=grams` pairs (e.g., `tbsp=12, bowl=90`) — or add them in 1 tap from Diary inline edit via **Remember Portion**.
- **Homemade Recipes Archive (`Vault → Homemade Recipes`):** Paginated (20/page) archive with lazy ingredient expansion. Build multi-ingredient household recipes (e.g., *"Ciambellone della mamma"*) using the unified Food Picker or **Parse with AI**, set portions (`serving`, `slice`, `piece`) and optional cooked `final_weight_g`, see live per-100g & per-serving calories/macros/fiber/sugars preview, sync automatically into the Global Vault, and keep AI planner inclusion opt-in (`allow_in_planner`). Deleting a recipe removes its Vault entry while preserving historical meal snapshots.

---

## 10. Calendars, Sensors, Switches & Automations

### Unified Multi-Person Calendars
Each Person Profile creates one `calendar` entity (`calendar.calories_buddy_<name>_nutrition_diary_plan`) with a stable initial color. In Home Assistant's **Calendar** view, all family members appear side-by-side displaying:
- `🍽️ [Slot] kcal — items` (confirmed meals, grouped by slot and anchored to the slot window if logged outside `±90 min`)
- `⚠️ [Slot] kcal — items` (meals awaiting confirmation)
- `📋 [Plan - Slot] kcal — title` (upcoming planned meals with ingredients & macros in description)
- `📊 consumed / target kcal | P / C / F / Fib` (all-day summary)

### Exposed Entities (10 Sensors + 1 Calendar + 1 Switch per Person)
All entities are grouped under a single device (`Calories Buddy — <Name>`):

| Entity Suffix | Unit / Platform | Key Attributes |
| :--- | :--- | :--- |
| `_calories_consumed` | `kcal` (`sensor`) | `meals_confirmed`, `by_slot` (includes `kcal`, `protein_g`, `carbs_g`, `fat_g`, `fiber_g`, `sugars_g`) |
| `_calories_target` | `kcal` (`sensor`) | `mode`, `goal_type`, `bmr_kcal`, `tdee_kcal`, `is_training_day`, `training_day_source` (`manual_on`/`manual_off`/`calendar`/`schedule`/`activity`/`rest`), `safety_warnings` |
| `_calories_remaining` | `kcal` (`sensor`) | — |
| `_protein_consumed` | `g` (`sensor`) | `target_g`, `remaining_g` |
| `_carbs_consumed` | `g` (`sensor`) | `target_g`, `remaining_g`, `sugars_g` |
| `_fat_consumed` | `g` (`sensor`) | `target_g`, `remaining_g` |
| `_fiber_consumed` | `g` (`sensor`) | `target_g`, `remaining_g` |
| `_estimated_tdee` | `kcal` (`sensor`) | `engine`, `bmr_kcal`, `bmr_formula`, `wearable_baseline_kcal`, `intraday_delta_kcal`, `fallback_to_static`, `fallback_engine`, `days_used`, `weight_kg`, `weight_ema_kg`, `body_fat_ema_pct`, `adaptive_tdee_kcal`, `wearable_multiplier`, `adaptive_confidence`, `adaptive_delta_kcal`, `adaptive_window_days`, `logged_days_in_window`, `weigh_ins_in_window`, `two_compartment_used` |
| `_pending_meal_confirmations` | count (`sensor`) | Trigger automations whenever `state > 0` |
| `_calorie_target_adherence` | `%` (`sensor`) | — |
| `_training_day` | on/off (`switch`) | `source` (incl. `activity`), `scheduled_workouts`, `calendar_workouts`, `training_targets_active` |

> **Recorder Optimization (`_unrecorded_attributes`):** High-cardinality structured attributes (`by_slot`, `safety_warnings`, `bmr_formula`, `fallback_engine`, `fallback_to_static`, `days_used`, `adaptive_confidence`, `adaptive_window_days`, `logged_days_in_window`, `weigh_ins_in_window`, `two_compartment_used` on sensors; `scheduled_workouts`, `calendar_workouts` on the Training Day switch) are excluded from Home Assistant's `recorder` history via `_unrecorded_attributes`. They remain 100% available in live state, templates, and dashboards while keeping your Home Assistant database compact.

### Example Automation (Pending Confirmation Alert)

```yaml
alias: Calories Buddy — Pending Confirmation Reminder
trigger:
  - trigger: numeric_state
    entity_id: sensor.calories_buddy_marco_pending_meal_confirmations
    above: 0
    for:
      minutes: 15
action:
  - action: notify.mobile_app_marco_phone
    data:
      title: "Calories Buddy"
      message: "You have {{ states('sensor.calories_buddy_marco_pending_meal_confirmations') }} meal(s) waiting for confirmation."
```

---

## 11. Home Assistant Services Reference

All **23 domain services** support optional response data (`SupportsResponse.OPTIONAL`), validate inputs strictly, and resolve the target person from the `person` parameter, calling `context.user_id`, or single-person default.

| Service | Parameters | Purpose |
| :--- | :--- | :--- |
| `ha_calories_buddy.log_meal_text` | `text` (req), `person`, `meal_slot`, `date` | Parse & log a natural-language meal via LLM (supports historical `date`). |
| `ha_calories_buddy.log_meal_item` | `quantity` (req), `food_id` / `barcode` / `name`, `unit`, `state`, `meal_slot`, `date`, `person` | Deterministic offline/manual item logging (supports historical `date`). |
| `ha_calories_buddy.confirm_meal` | `log_id` (req), `promote_to_vault`, `person` | Confirm a pending meal and optionally save AI-estimated foods to Vault. |
| `ha_calories_buddy.update_meal_item` | `log_id` (req), `item_id` (req), `quantity` (req), `unit`, `state` (`raw`/`cooked`/`ready_to_eat`/`unspecified`), `food_id`, `person` | Update quantity/unit/state or swap item with another Food Vault `food_id` and recalculate totals. |
| `ha_calories_buddy.add_meal_item` | `log_id` (req), `quantity` (req), `food_id` / `barcode` / `name`, `brand`, `unit`, `state`, `person` | Resolve and append a forgotten ingredient to an existing meal log and recalculate totals. |
| `ha_calories_buddy.delete_meal_item` | `log_id` (req), `item_id` (req), `person` | Remove a single ingredient and recalculate parent totals (soft-deletes meal if empty). |
| `ha_calories_buddy.update_meal_slot` | `log_id` (req), `meal_slot` (req), `person` | Reassign a logged meal to a different slot (e.g., `Dinner` / `Cena`). |
| `ha_calories_buddy.delete_meal` | `log_id` (req), `person` | Soft-delete a logged meal. |
| `ha_calories_buddy.lookup_barcode` | `barcode` (req), `person` | Look up EAN/UPC in local Vault + Open Food Facts. |
| `ha_calories_buddy.save_food` | `name` (req), `kcal_per_100g` (req), `protein_g_per_100g` (req), `carbs_g_per_100g` (req), `fat_g_per_100g` (req), `fiber_g_per_100g`, `sugars_g_per_100g`, `food_id`, `brand`, `barcode_ean`, `category`, `preparation_state`, `yield_factor`, `verified`, `scope` (`global`/`person`), `preferred_alias`, `custom_portions`, `merge_custom_portions`, `person` | Create/update a Global Food Vault entry or per-person food override, including sugars and custom portions. |
| `ha_calories_buddy.log_weight` | `weight_kg` (req), `date`, `person` | Record body weight for today or a historical date (rejects future dates), recomputing chronological EMAs and refreshing targets. |
| `ha_calories_buddy.suggest_meal` | `meal_slot`, `hint`, `max_cook_minutes`, `count`, `budget_mode` (`auto`/`remaining`/`slot`), `person` | Propose 1–3 personalized macro-scaled recipes. |
| `ha_calories_buddy.generate_meal_plan` | `start_date`, `num_days`, `meal_prep_mode`, `notes`, `person` | Generate a 1–7 day macro-scaled meal plan. |
| `ha_calories_buddy.swap_plan_meal` | `plan_item_id` (req), `instruction`, `person` | Swap one planned slot with a fresh recipe matching daily budget. |
| `ha_calories_buddy.promote_plan_meal` | `plan_item_id` (req), `scale`, `person` | Log a planned meal directly as confirmed intake. |
| `ha_calories_buddy.rebalance_today` | `date`, `spread_days`, `allow_llm_swap`, `person` | Rescale/swap remaining meals today or smooth over 2–4 days. |
| `ha_calories_buddy.set_preference` | `scope` (req), `target_type` (req), `target_value` (req), `stance` (req), `notes`, `person` | Add/update global or personal preference, dislike, or allergen. |
| `ha_calories_buddy.save_recipe` | `name` (req), `ingredients` (req), `servings`, `serving_unit`, `final_weight_g`, `category`, `allow_in_planner`, `notes`, `recipe_id`, `person` | Create/update a homemade composite recipe and sync its verified Food Vault item. |
| `ha_calories_buddy.delete_recipe` | `recipe_id` (req), `person` | Delete a homemade recipe and linked Vault food while preserving logged meal snapshots. |
| `ha_calories_buddy.create_shopping_draft` | `start_date`, `end_date`, `include_household`, `person` | Aggregate unconsumed planned meals into an editable aisle-sorted grocery draft. |
| `ha_calories_buddy.commit_shopping_draft` | `draft_id`, `todo_entity`, `person` | Push checked items from the active draft to HA `todo.*` skipping duplicates. |
| `ha_calories_buddy.set_training_day` | `is_training_day`, `date`, `clear_override`, `person` | Override a date's Training/Rest Day status or restore automatic calendar/schedule/activity detection. |
| `ha_calories_buddy.save_workout_schedule` | `weekday` (req), `title` (req), `activity_type` (`strength`/`cardio`/`running`/`cycling`/`hiit`/`mobility`/`sport`/`other`), `duration_min`, `estimated_kcal`, `time_of_day`, `notes`, `enabled`, `schedule_id`, `person` | Create or update a recurring weekly workout slot (`0=Mon`..`6=Sun`). |

Example YAML service call:

```yaml
action: ha_calories_buddy.save_food
data:
  person: Marco
  scope: person
  food_id: seed_pizza_margherita
  name: Pizza Margherita
  kcal_per_100g: 250
  protein_g_per_100g: 10.5
  carbs_g_per_100g: 32.0
  fat_g_per_100g: 8.5
  sugars_g_per_100g: 3.2
  custom_portions:
    piece: 340
  merge_custom_portions: true
```

---

## 12. Lovelace YAML Mode Setup

If your Home Assistant uses `lovelace: mode: yaml` instead of UI storage mode, add the versioned module resource to `configuration.yaml` (or `resources.yaml`):

```yaml
lovelace:
  mode: yaml
  resources:
    - url: /ha_calories_buddy/frontend/0.4.3/ha-calories-buddy-card.js?v=0.4.3
      type: module
```

> **Tip:** The versioned URL (`/ha_calories_buddy/frontend/<version>/ha-calories-buddy-card.js?v=<version>`) is served with aggressive immutable cache headers and automatically busts caches on upgrade. If you prefer a fixed YAML entry across upgrades without editing `resources.yaml`, you can alternatively use the unversioned legacy path `/ha_calories_buddy/frontend/ha-calories-buddy-card.js` (served with `cache_headers=False`).

Then add the card to any dashboard view:

```yaml
type: custom:ha-calories-buddy-card
title: Calories Buddy
# Optional: omit person_id to auto-match the signed-in HA user
# person_id: person_xxxxxxxxxx
```

---

## 13. Troubleshooting & FAQ

- **Custom Card shows "Custom element doesn't exist: ha-calories-buddy-card":**  
  Hard-refresh your browser (`Ctrl+Shift+R`) or clear cache in the Home Assistant Companion app. Confirm under **Settings → Dashboards → Resources** that `/ha_calories_buddy/frontend/0.4.3/ha-calories-buddy-card.js?v=0.4.3` is listed (for YAML mode, see [Section 12](#12-lovelace-yaml-mode-setup)).
- **Live camera barcode scanner is unavailable over plain HTTP or iOS Safari:**  
  Browsers restrict `getUserMedia` to HTTPS / `localhost`, and iOS Safari does not expose native `BarcodeDetector`. Use **Photo / Gallery Barcode** (`📸`) to snap or pick a photo—decoded locally by the bundled pure-JS Web Worker—or type/paste the EAN digits directly into the manual input.
- **My short walk did not activate Training Day (or a wearable activity activated Training Day unexpectedly):**  
  Activities shorter than `10 min` with `< 50 kcal` burned are filtered out as micro-noise. To force Rest Day on a specific day regardless of wearable/calendar data, toggle the **Training Day** chip/switch OFF (`manual_off` always overrides automatic sources).
- **Voice logging from a shared smart speaker returns an ambiguity error:**  
  Voice satellites without a linked `user_id` cannot tell multiple household members apart automatically. Include the person's name in your request (*"Log for Giulia..."*).
- **Where is my nutrition data stored? Will Home Assistant purge it after 10 days?**  
  No. All logs, foods, recipes, preferences, workouts, plans, and biometric snapshots live in `<ha_config>/.storage/ha_calories_buddy.db` (SQLite WAL mode with a dedicated read-only connection), completely independent of Home Assistant's `recorder` purge window.

---

## 14. Privacy, AI Disclosure & Medical Disclaimer

- **Privacy & Local Control:** API keys are stored in Home Assistant Config Entries and are never logged or exposed over WebSocket endpoints. Using Ollama or LM Studio with local Food Vault entries keeps 100% of your dietary data inside your LAN.
- **LLM Capability Disclaimer:** Structured parsing accuracy depends on the selected model's instruction-following capability. Whenever uncertainty is detected (`llm_estimated`, `ambiguous_state`, `atwater_warning`, `estimated_portion`, `unknown_unit`), HA Calories Buddy routes the meal through hybrid confirmation rather than silently trusting unverified numbers.
- **Medical Disclaimer:** HA Calories Buddy is a personal nutrition and wellness tool and does not replace professional medical advice, diagnosis, or clinical dietetic care.
