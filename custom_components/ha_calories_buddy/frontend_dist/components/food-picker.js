/** Unified accessible Food Picker component (Vault, external search, barcode, free-text & smart portion preview) */
import { t } from "../i18n/index.js";
import {
  adaptQuantityForUnitSwitch,
  escapeHtml,
  estimateGramsForFoodUnit,
  formatMacroShort,
  formatNumber,
  formatSugarsInline,
  formatUnitLabel,
  getDefaultUnitAndQty,
  getUnitOptionsForFood,
  hasKnownUnitGrams,
  isRecipeItem,
  localizedFoodName,
  renderFoodSourceIcon,
  renderUnitSelectOptions,
  round1,
} from "../utils.js";

const VALID_FOOD_STATES = new Set(["raw", "cooked", "ready_to_eat"]);
const VALID_ALL_STATES = new Set(["raw", "cooked", "ready_to_eat", "unspecified"]);

let _pickerUidCounter = 0;

function nextPickerUid() {
  _pickerUidCounter += 1;
  return `fp-${_pickerUidCounter}`;
}

function normalizeUnit(unit) {
  return String(unit || "g").trim().toLowerCase();
}

function localizePrepState(state, lang) {
  switch (String(state || "").toLowerCase()) {
    case "raw":
      return t(lang, "state_raw");
    case "cooked":
      return t(lang, "state_cooked");
    case "ready_to_eat":
      return t(lang, "state_ready_to_eat");
    case "unspecified":
      return t(lang, "state_unspecified");
    default:
      return state ? String(state) : "";
  }
}

function renderFreeTextOptionLabel(lang, labelKey, name) {
  if (labelKey === "recipe_use_free_text_btn") {
    return t(lang, "recipe_use_free_text_btn", { name });
  }
  if (labelKey && labelKey !== "recipe_add_free_text_btn") {
    return t(lang, labelKey, { name });
  }
  return t(lang, "recipe_add_free_text_btn", { name });
}

function localizeExternalSkippedReason(reason, lang) {
  switch (reason) {
    case "category_filtered":
      return t(lang, "search_ext_skipped_category");
    case "no_providers":
      return t(lang, "search_ext_skipped_unavailable");
    case "disabled":
      return t(lang, "search_ext_skipped_disabled");
    default:
      return "";
  }
}

/**
 * Build select options for a food without injecting a fake "(100g)" label
 * if the caller's currentUnit is unknown for this food.
 */
function buildUnitOptions(food, lang, currentUnit) {
  const cleanCur = currentUnit ? normalizeUnit(currentUnit) : null;
  const knownCur = cleanCur && (!food || hasKnownUnitGrams(cleanCur, food));
  const opts = getUnitOptionsForFood(food, lang, knownCur ? cleanCur : null);
  if (cleanCur && !opts.some((opt) => opt.value === cleanCur)) {
    opts.push({
      value: cleanCur,
      gramsPerUnit: 0,
      label: formatUnitLabel(cleanCur, 0, lang),
    });
  }
  return opts;
}

/**
 * Estimate portion grams, kcal, and sugars for a selected food.
 * Returns null grams/kcal/sugars when quantity is invalid or unit is unknown.
 */
function computeSmartPortionPreview(food, qty, unit, state) {
  const numQty = Number(qty);
  if (!food || !Number.isFinite(numQty) || numQty <= 0) {
    return { grams: null, kcal: null, sugarsG: null, unknownUnit: false };
  }
  const cleanUnit = normalizeUnit(unit);
  if (!hasKnownUnitGrams(cleanUnit, food)) {
    return { grams: null, kcal: null, sugarsG: null, unknownUnit: true };
  }
  const rawGrams = estimateGramsForFoodUnit(numQty, cleanUnit, food);
  if (
    rawGrams === null ||
    rawGrams === undefined ||
    !Number.isFinite(rawGrams) ||
    rawGrams <= 0
  ) {
    return { grams: null, kcal: null, sugarsG: null, unknownUnit: true };
  }

  const refState = String(food.preparation_state || "ready_to_eat");
  const yieldFactor = Number(food.yield_factor || 1.0);
  let refGrams = rawGrams;
  if (Number.isFinite(yieldFactor) && yieldFactor > 0 && yieldFactor !== 1.0) {
    if (state === "cooked" && refState === "raw") {
      refGrams = rawGrams / yieldFactor;
    } else if (state === "raw" && refState === "cooked") {
      refGrams = rawGrams * yieldFactor;
    }
  }

  const m100 = food.macros_per_100g || {};
  const kcal = Math.round((Number(m100.kcal || 0) * refGrams) / 100);
  const rawSug100 = m100.sugars_g;
  const hasSugars =
    rawSug100 !== null &&
    rawSug100 !== undefined &&
    Number.isFinite(Number(rawSug100)) &&
    Number(rawSug100) > 0;
  const sugarsG = hasSugars ? round1((Number(rawSug100) * refGrams) / 100) : null;

  return {
    grams: round1(rawGrams),
    kcal,
    sugarsG,
    unknownUnit: false,
  };
}

function defaultStateForFood(food, fallbackState = "ready_to_eat") {
  if (food && VALID_FOOD_STATES.has(food.preparation_state)) {
    return food.preparation_state;
  }
  return VALID_ALL_STATES.has(fallbackState) ? fallbackState : "ready_to_eat";
}

function createNoopHandle() {
  return {
    destroy() {},
    clear() {},
    setQuery() {},
    focus() {},
    getSelectedFood() {
      return null;
    },
    getDraft() {
      return null;
    },
    selectFood() {},
    async search() {
      return [];
    },
  };
}

/**
 * Mount a unified accessible food picker inside `container`.
 *
 * @param {HTMLElement} container Target DOM host
 * @param {object} opts Configuration options
 * @param {object} callbacks Event callbacks
 * @returns {{ destroy, clear, setQuery, focus, getSelectedFood, getDraft, selectFood, search }}
 */
export function mountFoodPicker(container, opts = {}, callbacks = {}) {
  if (!container) {
    return createNoopHandle();
  }

  const api = opts.api || null;
  const personId = opts.personId ?? null;
  const lang = opts.language || "en";
  const allowExternal = opts.allowExternal !== false;
  const defaultIncludeExternal = Boolean(opts.defaultIncludeExternal);
  const allowBarcode = Boolean(opts.allowBarcode);
  const allowFreeText = Boolean(opts.allowFreeText);
  const freeTextLabelKey = opts.freeTextLabelKey || "recipe_add_free_text_btn";
  const showQuantityControls = Boolean(opts.showQuantityControls);
  const showStateControl =
    opts.showStateControl !== undefined
      ? Boolean(opts.showStateControl)
      : showQuantityControls;
  const includeUnspecifiedState = opts.includeUnspecifiedState !== false;
  const alwaysShowQuantityControls =
    opts.alwaysShowQuantityControls !== undefined
      ? Boolean(opts.alwaysShowQuantityControls)
      : allowFreeText;
  const preferGramsForBulk = Boolean(opts.preferGramsForBulk);
  const compact = Boolean(opts.compact);
  const autoSelectFirst = Boolean(opts.autoSelectFirst);
  const clearOnPick = Boolean(opts.clearOnPick);
  const searchOnMount = Boolean(opts.searchOnMount);
  const debounceMs = Math.max(0, Number(opts.debounceMs ?? 250));
  const minQueryLength = Math.max(1, Number(opts.minQueryLength ?? 2));
  const localLimit = Math.max(1, Number(opts.localLimit ?? opts.limit ?? 10));
  const externalLimit = Math.max(1, Number(opts.externalLimit ?? opts.limit ?? 20));
  const category = opts.category || null;
  const placeholder =
    opts.placeholder ||
    (allowExternal
      ? t(lang, "search_foods_placeholder")
      : t(lang, "vault_search_placeholder"));
  const ariaLabel = opts.ariaLabel || placeholder;
  const submitLabel = opts.submitLabel || t(lang, "log_item_btn");
  const showCancel =
    opts.showCancel !== undefined
      ? Boolean(opts.showCancel)
      : typeof callbacks.onCancel === "function";

  const uid = nextPickerUid();
  const abortController = new AbortController();
  const { signal } = abortController;

  let destroyed = false;
  let debounceTimer = null;
  let reqSeq = 0;
  let submitting = false;

  let query = String(opts.initialQuery ?? "");
  let results = [];
  let status = "idle"; // "idle" | "loading" | "empty" | "results" | "error"
  let onlineRefining = false;
  let externalSkippedReason = null;
  let errorMsg = "";
  let validationError = "";

  let selectedFood = opts.initialFood || null;
  const initDef = getDefaultUnitAndQty(selectedFood, { preferGramsForBulk });
  let currentQty =
    opts.initialQuantity !== undefined &&
    opts.initialQuantity !== null &&
    Number(opts.initialQuantity) > 0
      ? Number(opts.initialQuantity)
      : initDef.quantity;
  let currentUnit = opts.initialUnit
    ? normalizeUnit(opts.initialUnit)
    : initDef.unit;
  let currentState =
    opts.initialState && VALID_ALL_STATES.has(opts.initialState)
      ? opts.initialState
      : defaultStateForFood(selectedFood, "ready_to_eat");

  const clearPendingDebounce = () => {
    if (debounceTimer !== null) {
      clearTimeout(debounceTimer);
      debounceTimer = null;
    }
  };

  // Render outer shell once so inputs never lose focus across search/preview patches.
  const searchBtnContent = compact ? "🔍" : escapeHtml(t(lang, "search_btn"));
  const barcodeBtnContent = compact
    ? "📷"
    : `📷 ${escapeHtml(t(lang, "barcode_btn"))}`;
  const stateOptionsHtml = `
    <option value="ready_to_eat">${escapeHtml(t(lang, "state_ready_to_eat"))}</option>
    <option value="raw">${escapeHtml(t(lang, "state_raw"))}</option>
    <option value="cooked">${escapeHtml(t(lang, "state_cooked"))}</option>
    ${
      includeUnspecifiedState
        ? `<option value="unspecified">${escapeHtml(t(lang, "state_unspecified"))}</option>`
        : ""
    }
  `;

  container.innerHTML = `
    <div class="food-picker${compact ? " food-picker-compact" : ""}" data-fp-root="${uid}">
      <div class="food-picker-search-row">
        <label class="sr-only" for="${uid}-search">${escapeHtml(ariaLabel)}</label>
        <input
          type="search"
          id="${uid}-search"
          data-fp-input="search"
          value="${escapeHtml(query)}"
          placeholder="${escapeHtml(placeholder)}"
          aria-label="${escapeHtml(ariaLabel)}"
          autocomplete="off"
        />
        <button
          type="button"
          class="secondary"
          data-fp-action="search-local"
          aria-label="${escapeHtml(t(lang, "search_btn"))}"
          title="${escapeHtml(t(lang, "search_btn"))}"
        >${searchBtnContent}</button>
        ${
          allowBarcode
            ? `<button
                 type="button"
                 class="secondary"
                 data-fp-action="barcode"
                 aria-label="${escapeHtml(t(lang, "barcode_btn"))}"
                 title="${escapeHtml(t(lang, "barcode_btn"))}"
               >${barcodeBtnContent}</button>`
            : ""
        }
        ${
          showCancel && !showQuantityControls
            ? `<button
                 type="button"
                 class="secondary"
                 data-fp-action="cancel"
                 aria-label="${escapeHtml(t(lang, "close_btn"))}"
                 title="${escapeHtml(t(lang, "close_btn"))}"
               >✕</button>`
            : ""
        }
      </div>

      <div class="food-picker-status" data-fp-status role="status" aria-live="polite" hidden></div>
      <div class="food-picker-results" data-fp-results role="listbox" aria-label="${escapeHtml(ariaLabel)}" hidden></div>

      ${
        showQuantityControls
          ? `
        <div class="food-picker-controls" data-fp-controls hidden>
          <div class="controls-row" data-fp-selected style="margin-bottom: 6px;" hidden></div>
          <div class="${compact ? "controls-row" : "form-grid"}">
            <div class="form-field">
              <label for="${uid}-qty">${escapeHtml(t(lang, "quantity_label"))}</label>
              <input
                type="number"
                step="0.5"
                min="0.1"
                id="${uid}-qty"
                data-fp-input="qty"
                value="${escapeHtml(currentQty)}"
                ${compact ? 'style="width: 78px;"' : ""}
              />
            </div>
            <div class="form-field">
              <label for="${uid}-unit">${escapeHtml(t(lang, "unit_label"))}</label>
              <select id="${uid}-unit" data-fp-input="unit"></select>
            </div>
            ${
              showStateControl
                ? `<div class="form-field">
                     <label for="${uid}-state">${escapeHtml(t(lang, "state_label"))}</label>
                     <select id="${uid}-state" data-fp-input="state">${stateOptionsHtml}</select>
                   </div>`
                : ""
            }
          </div>
          <div class="food-picker-preview tabular" data-fp-preview hidden></div>
          <div class="inline-error" data-fp-validation role="alert" hidden></div>
          <div class="food-picker-actions" style="margin-top: 6px;">
            <button type="button" class="success" data-fp-action="submit">${escapeHtml(submitLabel)}</button>
            ${
              showCancel
                ? `<button type="button" class="secondary" data-fp-action="cancel">${escapeHtml(t(lang, "cancel_btn"))}</button>`
                : ""
            }
          </div>
        </div>
      `
          : ""
      }
    </div>
  `;

  const rootEl = container.querySelector(`[data-fp-root="${uid}"]`);
  const searchInput = rootEl?.querySelector('[data-fp-input="search"]');
  const statusEl = rootEl?.querySelector("[data-fp-status]");
  const resultsEl = rootEl?.querySelector("[data-fp-results]");
  const controlsEl = rootEl?.querySelector("[data-fp-controls]");
  const selectedEl = rootEl?.querySelector("[data-fp-selected]");
  const qtyInput = rootEl?.querySelector('[data-fp-input="qty"]');
  const unitSelect = rootEl?.querySelector('[data-fp-input="unit"]');
  const stateSelect = rootEl?.querySelector('[data-fp-input="state"]');
  const previewEl = rootEl?.querySelector("[data-fp-preview]");
  const validationEl = rootEl?.querySelector("[data-fp-validation]");
  const submitBtn = rootEl?.querySelector('[data-fp-action="submit"]');

  const buildDraft = () => {
    const trimmed = query.trim();
    const preview = computeSmartPortionPreview(
      selectedFood,
      currentQty,
      currentUnit,
      currentState
    );
    return {
      query: trimmed,
      food: selectedFood,
      food_id: selectedFood?.food_id || null,
      name: selectedFood ? localizedFoodName(selectedFood, lang) : trimmed,
      quantity: currentQty,
      unit: currentUnit,
      state: currentState,
      estimated_grams: preview.grams,
      estimated_kcal: preview.kcal,
      estimated_sugars_g: preview.sugarsG,
    };
  };

  const renderValidation = () => {
    if (!validationEl) return;
    if (validationError) {
      validationEl.textContent = validationError;
      validationEl.hidden = false;
    } else {
      validationEl.textContent = "";
      validationEl.hidden = true;
    }
  };

  const renderPreview = () => {
    if (!previewEl) return;
    if (!selectedFood) {
      previewEl.textContent = "";
      previewEl.hidden = true;
      return;
    }
    const preview = computeSmartPortionPreview(
      selectedFood,
      currentQty,
      currentUnit,
      currentState
    );
    if (preview.unknownUnit) {
      previewEl.textContent = t(lang, "warn_unknown_unit");
      previewEl.hidden = false;
      return;
    }
    if (preview.grams === null || preview.kcal === null) {
      previewEl.textContent = "";
      previewEl.hidden = true;
      return;
    }
    const gramsStr = formatNumber(preview.grams, lang, 1);
    const kcalStr = formatNumber(preview.kcal, lang, 0);
    if (preview.sugarsG !== null && preview.sugarsG > 0) {
      previewEl.textContent = t(lang, "unit_approx_preview_sugars", {
        grams: gramsStr,
        kcal: kcalStr,
        sugars: formatNumber(preview.sugarsG, lang, 1),
      });
    } else {
      previewEl.textContent = t(lang, "unit_approx_preview", {
        grams: gramsStr,
        kcal: kcalStr,
      });
    }
    previewEl.hidden = false;
  };

  const syncSelectedControls = () => {
    if (!showQuantityControls || !controlsEl) return;
    const shouldShow = Boolean(selectedFood) || alwaysShowQuantityControls;
    controlsEl.hidden = !shouldShow;

    if (selectedEl) {
      if (selectedFood) {
        const name = localizedFoodName(selectedFood, lang);
        const kcal100 = formatNumber(
          round1(selectedFood.macros_per_100g?.kcal || 0),
          lang,
          1
        );
        const sugars100 = formatSugarsInline(
          selectedFood.macros_per_100g?.sugars_g,
          lang
        );
        selectedEl.innerHTML = `
          ${renderFoodSourceIcon(selectedFood, lang)}
          <strong>${escapeHtml(name)}</strong>
          ${selectedFood.brand ? `<span class="pill">${escapeHtml(selectedFood.brand)}</span>` : ""}
          <span class="pill good tabular">${escapeHtml(kcal100)} kcal (${escapeHtml(t(lang, "per_100g"))})</span>
          ${sugars100 ? `<span class="pill tabular">${escapeHtml(sugars100)}</span>` : ""}
          <button
            type="button"
            class="chip-btn"
            data-fp-action="clear-selected"
            aria-label="${escapeHtml(t(lang, "close_btn"))}"
          >✕</button>
        `;
        selectedEl.hidden = false;
      } else {
        selectedEl.innerHTML = "";
        selectedEl.hidden = true;
      }
    }

    if (qtyInput && Number(qtyInput.value) !== currentQty) {
      qtyInput.value = String(currentQty);
    }
    if (unitSelect) {
      const unitOptions = buildUnitOptions(selectedFood, lang, currentUnit);
      unitSelect.innerHTML = renderUnitSelectOptions(unitOptions, currentUnit);
      unitSelect.value = currentUnit;
    }
    if (stateSelect) {
      stateSelect.value = currentState;
    }
    renderPreview();
    renderValidation();
  };

  const renderStatusAndResults = () => {
    if (!statusEl || !resultsEl) return;

    // 1. Explicit status indicator (loading / online-refining / empty / error / skipped / idle)
    const skippedText =
      !onlineRefining && status === "results" && externalSkippedReason
        ? localizeExternalSkippedReason(externalSkippedReason, lang)
        : "";
    if (status === "loading" || (onlineRefining && results.length > 0)) {
      const labelKey =
        onlineRefining && results.length > 0
          ? "picker_searching_online"
          : "vault_searching";
      statusEl.setAttribute("role", "status");
      statusEl.innerHTML = `
        <span class="food-picker-online-status">
          <span class="spinner" aria-hidden="true"></span>
          <span>${escapeHtml(t(lang, labelKey))}</span>
        </span>
      `;
      statusEl.hidden = false;
    } else if (status === "error") {
      statusEl.setAttribute("role", "alert");
      statusEl.innerHTML = `
        <div class="inline-error" style="width: 100%; margin-top: 0;">${escapeHtml(errorMsg || t(lang, "vault_search_failed"))}</div>
      `;
      statusEl.hidden = false;
    } else if (status === "empty") {
      statusEl.setAttribute("role", "status");
      statusEl.textContent = skippedText
        ? `${t(lang, "vault_no_matches")} (${skippedText})`
        : t(lang, "vault_no_matches");
      statusEl.hidden = false;
    } else if (skippedText) {
      statusEl.setAttribute("role", "status");
      statusEl.innerHTML = `<span class="hint-text">${escapeHtml(skippedText)}</span>`;
      statusEl.hidden = false;
    } else {
      statusEl.innerHTML = "";
      statusEl.hidden = true;
    }

    // 2. Results list + optional free-text fallback
    const trimmedQuery = query.trim();
    const showFreeTextOption =
      allowFreeText &&
      trimmedQuery.length >= minQueryLength &&
      (status === "results" || status === "empty" || status === "error");

    resultsEl.classList.toggle("is-refining", Boolean(onlineRefining && results.length > 0));

    if (
      status === "loading" ||
      status === "idle" ||
      (!results.length && !showFreeTextOption)
    ) {
      resultsEl.innerHTML = "";
      resultsEl.hidden = true;
      return;
    }

    const selectedId = selectedFood?.food_id || null;
    const atwaterLabel = t(lang, "atwater_warning");
    const overrideLabel = t(lang, "override_badge");
    const hitsHtml = results
      .map((food, idx) => {
        const isSel = Boolean(
          selectedFood &&
            (selectedFood === food || (selectedId && food.food_id === selectedId))
        );
        const m100 = food.macros_per_100g || {};
        const kcalText = `${formatNumber(round1(m100.kcal || 0), lang, 1)} kcal (${t(lang, "per_100g")})`;
        const sugarsText = formatSugarsInline(m100.sugars_g, lang);
        const macroText = formatMacroShort(m100, lang, { includeSugars: false });
        const metaParts = [kcalText];
        if (sugarsText) metaParts.push(sugarsText);
        if (macroText) metaParts.push(macroText);
        const stateText = localizePrepState(food.preparation_state, lang);
        return `
          <button
            type="button"
            class="food-picker-option${isSel ? " selected" : ""}"
            role="option"
            aria-selected="${isSel ? "true" : "false"}"
            data-fp-action="pick"
            data-fp-idx="${idx}"
          >
            <div>
              <div class="controls-row">
                ${renderFoodSourceIcon(food, lang)}
                <strong>${escapeHtml(localizedFoodName(food, lang))}</strong>
                ${food.brand ? `<span class="pill">${escapeHtml(food.brand)}</span>` : ""}
                ${food.has_override ? `<span title="${escapeHtml(overrideLabel)}" aria-label="${escapeHtml(overrideLabel)}">★</span>` : ""}
                ${food.atwater_warning ? `<span title="${escapeHtml(atwaterLabel)}" aria-label="${escapeHtml(atwaterLabel)}">⚠️</span>` : ""}
              </div>
              <div class="meal-item-meta tabular">${escapeHtml(metaParts.join(" · "))}</div>
            </div>
            ${stateText ? `<span class="meal-item-meta">${escapeHtml(stateText)}</span>` : ""}
          </button>
        `;
      })
      .join("");

    const freeTextHtml = showFreeTextOption
      ? `
        <button
          type="button"
          class="food-picker-option"
          role="option"
          aria-selected="false"
          data-fp-action="pick-freetext"
        >
          <span><strong>${escapeHtml(renderFreeTextOptionLabel(lang, freeTextLabelKey, trimmedQuery))}</strong></span>
          <span class="pill warn">AI</span>
        </button>
      `
      : "";

    resultsEl.innerHTML = hitsHtml + freeTextHtml;
    resultsEl.hidden = false;
  };

  const resetResults = ({ clearQuery = false } = {}) => {
    clearPendingDebounce();
    reqSeq += 1;
    if (clearQuery) {
      query = "";
      if (searchInput) searchInput.value = "";
    }
    results = [];
    status = "idle";
    onlineRefining = false;
    externalSkippedReason = null;
    errorMsg = "";
    renderStatusAndResults();
  };

  const applySelectedFood = (
    food,
    { preserveUnitAndQty = false, notify = true } = {}
  ) => {
    selectedFood = food || null;
    validationError = "";
    if (selectedFood && !preserveUnitAndQty) {
      const def = getDefaultUnitAndQty(selectedFood, { preferGramsForBulk });
      currentQty = def.quantity;
      currentUnit = def.unit;
      currentState = defaultStateForFood(selectedFood, currentState);
    } else if (!selectedFood && !preserveUnitAndQty) {
      currentQty = 100;
      currentUnit = "g";
      currentState = "ready_to_eat";
    }

    syncSelectedControls();
    if (clearOnPick && selectedFood && !showQuantityControls) {
      resetResults({ clearQuery: true });
    } else {
      renderStatusAndResults();
    }

    if (notify) {
      const draft = buildDraft();
      callbacks.onSelect?.(selectedFood, draft);
      if (selectedFood) {
        callbacks.onPick?.(selectedFood, draft);
      }
    }
  };

  const runSearch = async (mode = allowExternal ? "auto" : false) => {
    // Always cancel any queued debounce before an immediate search so a stale
    // timer can never overwrite fresh online or Enter-triggered results.
    clearPendingDebounce();
    if (destroyed) return [];

    const trimmed = (searchInput?.value ?? query).trim();
    query = searchInput?.value ?? query;
    if (trimmed.length < minQueryLength) {
      resetResults();
      return [];
    }

    const seq = ++reqSeq;
    const isUnifiedAuto = allowExternal && mode === "auto";
    const runExtDirect = allowExternal && mode === true;
    status = "loading";
    onlineRefining = false;
    externalSkippedReason = null;
    errorMsg = "";
    renderStatusAndResults();

    try {
      if (!api || typeof api.searchFoods !== "function") {
        throw new Error("Food search API unavailable");
      }
      const baseOpts = {
        limit: runExtDirect ? externalLimit : localLimit,
        offset: 0,
        ...(category ? { category } : {}),
      };
      const stage1Resp = await api.searchFoods(
        personId,
        trimmed,
        Boolean(runExtDirect),
        baseOpts
      );
      if (destroyed || seq !== reqSeq) return [];

      results = Array.isArray(stage1Resp?.foods) ? stage1Resp.foods : [];

      if (isUnifiedAuto) {
        onlineRefining = true;
        status = results.length > 0 ? "results" : "loading";
        renderStatusAndResults();

        try {
          const extOpts = {
            limit: externalLimit,
            offset: 0,
            ...(category ? { category } : {}),
          };
          const stage2Resp = await api.searchFoods(personId, trimmed, true, extOpts);
          if (destroyed || seq !== reqSeq) return [];
          onlineRefining = false;
          results = Array.isArray(stage2Resp?.foods) ? stage2Resp.foods : results;
          externalSkippedReason =
            stage2Resp?.external_searched === false
              ? stage2Resp?.external_skipped_reason || null
              : null;
          status = results.length > 0 ? "results" : "empty";
        } catch (_extErr) {
          if (destroyed || seq !== reqSeq) return [];
          onlineRefining = false;
          if (results.length > 0) {
            externalSkippedReason = "no_providers";
            status = "results";
          } else {
            results = [];
            status = "error";
            errorMsg = t(lang, "vault_search_failed");
          }
        }
      } else {
        externalSkippedReason =
          runExtDirect && stage1Resp?.external_searched === false
            ? stage1Resp?.external_skipped_reason || null
            : null;
        status = results.length > 0 ? "results" : "empty";
      }

      if (autoSelectFirst && results.length > 0 && !selectedFood) {
        applySelectedFood(results[0], { notify: true });
      } else {
        renderStatusAndResults();
      }
      return results;
    } catch (_err) {
      if (destroyed || seq !== reqSeq) return [];
      results = [];
      onlineRefining = false;
      status = "error";
      errorMsg = t(lang, "vault_search_failed");
      renderStatusAndResults();
      return [];
    }
  };

  const handleSubmit = async () => {
    if (destroyed || submitting) return;
    const trimmed = query.trim();
    if (!selectedFood && (!allowFreeText || trimmed.length < minQueryLength)) {
      validationError = t(lang, "validation_select_food");
      renderValidation();
      searchInput?.focus();
      return;
    }
    const qtyVal = Number(qtyInput?.value ?? currentQty);
    if (!Number.isFinite(qtyVal) || qtyVal <= 0) {
      validationError = t(lang, "validation_positive_number");
      renderValidation();
      qtyInput?.focus();
      return;
    }
    currentQty = qtyVal;
    if (unitSelect) currentUnit = normalizeUnit(unitSelect.value);
    if (stateSelect) currentState = stateSelect.value || "unspecified";

    validationError = "";
    renderValidation();

    const draft = buildDraft();
    const payload = {
      ...(selectedFood
        ? { food_id: selectedFood.food_id, food: selectedFood }
        : { food_id: null, food: null }),
      name: draft.name,
      quantity: draft.quantity,
      unit: draft.unit,
      state: draft.state,
      estimated_grams: draft.estimated_grams,
      estimated_kcal: draft.estimated_kcal,
      estimated_sugars_g: draft.estimated_sugars_g,
    };

    if (typeof callbacks.onSubmit !== "function") return;
    submitting = true;
    if (submitBtn) submitBtn.disabled = true;
    try {
      await callbacks.onSubmit(payload);
    } finally {
      submitting = false;
      if (!destroyed && submitBtn) {
        submitBtn.disabled = false;
      }
    }
  };

  const handle = {
    destroy() {
      if (destroyed) return;
      destroyed = true;
      clearPendingDebounce();
      reqSeq += 1;
      abortController.abort();
      selectedFood = null;
      results = [];
      if (container && rootEl && rootEl.parentNode === container) {
        container.innerHTML = "";
      }
    },

    clear({ keepSelection = false } = {}) {
      if (destroyed) return;
      validationError = "";
      if (!keepSelection) {
        selectedFood = null;
        currentQty = 100;
        currentUnit = "g";
        currentState = "ready_to_eat";
        syncSelectedControls();
      } else {
        renderValidation();
      }
      resetResults({ clearQuery: true });
    },

    setQuery(nextQuery, { search = false, includeExternal = false } = {}) {
      if (destroyed) return;
      clearPendingDebounce();
      query = String(nextQuery ?? "");
      if (searchInput) searchInput.value = query;
      if (search) {
        runSearch(Boolean(includeExternal));
      } else {
        resetResults();
      }
    },

    focus() {
      if (!destroyed && searchInput?.isConnected) {
        searchInput.focus();
      }
    },

    getSelectedFood() {
      return selectedFood;
    },

    getDraft() {
      return buildDraft();
    },

    selectFood(food, selectOpts = {}) {
      if (destroyed) return;
      applySelectedFood(food, selectOpts);
    },

    search(includeExternal) {
      if (includeExternal === undefined) {
        return runSearch(allowExternal ? "auto" : false);
      }
      return runSearch(Boolean(includeExternal));
    },
  };

  // Delegated event listeners torn down cleanly by abortController.abort() in destroy().
  rootEl?.addEventListener(
    "input",
    (ev) => {
      if (destroyed) return;
      const target = ev.target;
      const kind = target?.getAttribute?.("data-fp-input");
      if (kind === "search") {
        query = target.value;
        validationError = "";
        renderValidation();
        callbacks.onQueryChange?.(query);
        clearPendingDebounce();
        if (query.trim().length < minQueryLength) {
          resetResults();
          return;
        }
        debounceTimer = setTimeout(() => {
          debounceTimer = null;
          runSearch(allowExternal ? "auto" : false);
        }, debounceMs);
      } else if (kind === "qty") {
        currentQty = Number(target.value || 0);
        validationError = "";
        renderValidation();
        renderPreview();
      }
    },
    { signal }
  );

  rootEl?.addEventListener(
    "change",
    (ev) => {
      if (destroyed) return;
      const target = ev.target;
      const kind = target?.getAttribute?.("data-fp-input");
      if (kind === "unit") {
        const prevUnit = currentUnit || "g";
        const nextUnit = normalizeUnit(target.value);
        currentQty = adaptQuantityForUnitSwitch(
          currentQty,
          prevUnit,
          nextUnit,
          selectedFood
        );
        currentUnit = nextUnit;
        if (qtyInput) qtyInput.value = String(currentQty);
        renderPreview();
      } else if (kind === "state") {
        currentState = target.value || "unspecified";
        renderPreview();
      }
    },
    { signal }
  );

  rootEl?.addEventListener(
    "keydown",
    (ev) => {
      if (destroyed) return;
      const target = ev.target;
      const inputKind = target?.getAttribute?.("data-fp-input");

      if (inputKind === "search") {
        if (ev.key === "Enter") {
          ev.preventDefault();
          clearPendingDebounce();
          runSearch(allowExternal ? "auto" : Boolean(defaultIncludeExternal));
          return;
        }
        if (ev.key === "ArrowDown" && resultsEl && !resultsEl.hidden) {
          const firstOpt = resultsEl.querySelector(".food-picker-option");
          if (firstOpt) {
            ev.preventDefault();
            firstOpt.focus();
          }
        }
        return;
      }

      if (inputKind === "qty" && ev.key === "Enter") {
        ev.preventDefault();
        handleSubmit();
        return;
      }

      const optionEl = target?.closest?.(".food-picker-option");
      if (optionEl && resultsEl?.contains(optionEl)) {
        const options = Array.from(
          resultsEl.querySelectorAll(".food-picker-option")
        );
        const curIdx = options.indexOf(optionEl);
        if (ev.key === "ArrowDown") {
          ev.preventDefault();
          options[(curIdx + 1) % options.length]?.focus();
        } else if (ev.key === "ArrowUp") {
          ev.preventDefault();
          if (curIdx <= 0) {
            searchInput?.focus();
          } else {
            options[curIdx - 1]?.focus();
          }
        } else if (ev.key === "Home") {
          ev.preventDefault();
          options[0]?.focus();
        } else if (ev.key === "End") {
          ev.preventDefault();
          options[options.length - 1]?.focus();
        }
      }
    },
    { signal }
  );

  rootEl?.addEventListener(
    "click",
    (ev) => {
      if (destroyed) return;
      const actionEl = ev.target?.closest?.("[data-fp-action]");
      if (!actionEl || !rootEl.contains(actionEl)) return;
      const action = actionEl.getAttribute("data-fp-action");

      if (action === "search-local") {
        clearPendingDebounce();
        runSearch(allowExternal ? "auto" : Boolean(defaultIncludeExternal));
      } else if (action === "barcode") {
        callbacks.onBarcodeClick?.(handle);
      } else if (action === "cancel") {
        callbacks.onCancel?.();
      } else if (action === "clear-selected") {
        applySelectedFood(null, { notify: true });
      } else if (action === "submit") {
        handleSubmit();
      } else if (action === "pick") {
        const idx = Number(actionEl.getAttribute("data-fp-idx"));
        const picked = results[idx] || null;
        if (picked) {
          applySelectedFood(picked, { notify: true });
        }
      } else if (action === "pick-freetext") {
        const cleanText = query.trim();
        if (!cleanText) return;
        selectedFood = null;
        validationError = "";
        syncSelectedControls();
        const draft = buildDraft();
        if (showQuantityControls) {
          resetResults();
          qtyInput?.focus();
        } else if (clearOnPick) {
          resetResults({ clearQuery: true });
        }
        callbacks.onFreeText?.(cleanText, draft);
        callbacks.onSelect?.(null, draft);
      }
    },
    { signal }
  );

  // Initial sync of pre-selected food / controls and optional auto-search on mount.
  syncSelectedControls();
  renderStatusAndResults();
  if (searchOnMount && query.trim().length >= minQueryLength) {
    runSearch(allowExternal ? (defaultIncludeExternal ? true : "auto") : false);
  }

  return handle;
}
