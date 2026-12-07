/** Homemade Composite Recipes Sub-View: CRUD editor, food-picker lookup, live nutrition preview with sugars, pagination & lazy details */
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
  localizedFoodName,
  pickDefaultSlotForNow,
  renderRecipeBadge,
  renderUnitSelectOptions,
  round1,
  wireTwoTapConfirm,
} from "../utils.js";

const RECIPE_CATEGORIES = [
  "other",
  "prepared_meal",
  "pizza",
  "bakery",
  "snack",
  "beverage",
  "protein",
  "carbs",
  "dairy",
  "legumes",
  "produce",
];

function localizeRecipeCategory(category, lang) {
  switch (String(category || "other").toLowerCase()) {
    case "prepared_meal":
      return t(lang, "cat_prepared_meal");
    case "pizza":
      return t(lang, "cat_pizza");
    case "bakery":
      return t(lang, "cat_bakery");
    case "snack":
      return t(lang, "cat_snack");
    case "beverage":
      return t(lang, "cat_beverage");
    case "protein":
      return t(lang, "cat_protein");
    case "carbs":
      return t(lang, "cat_carbs");
    case "dairy":
      return t(lang, "cat_dairy");
    case "legumes":
      return t(lang, "cat_legumes");
    case "produce":
      return t(lang, "cat_produce");
    default:
      return t(lang, "cat_other");
  }
}

function localizeServingUnit(unit, lang) {
  switch (String(unit || "serving").toLowerCase()) {
    case "slice":
      return t(lang, "unit_slice");
    case "piece":
      return t(lang, "unit_piece");
    default:
      return t(lang, "unit_serving");
  }
}

function estimateIngGrams(ing) {
  const qty = Number(ing.quantity || 0);
  if (!Number.isFinite(qty) || qty <= 0) return 0;
  const u = String(ing.unit || "g").trim().toLowerCase();
  if (
    ["g", "kg", "oz", "lb", "ml", "l"].includes(u) ||
    (ing.food_portions && typeof ing.food_portions[u] === "number") ||
    (ing.person_portions && typeof ing.person_portions[u] === "number")
  ) {
    return estimateGramsForFoodUnit(qty, u, ing);
  }
  const baseUnit = ing.base_unit
    ? String(ing.base_unit).trim().toLowerCase()
    : null;
  if (
    ing.grams_estimate &&
    Number(ing.base_quantity || 0) > 0 &&
    (!baseUnit || baseUnit === u)
  ) {
    return (qty / Number(ing.base_quantity)) * Number(ing.grams_estimate);
  }
  return estimateGramsForFoodUnit(qty, u, ing);
}

function computeDraftPreview(draft) {
  let rawTotalG = 0;
  let kcal = 0;
  let protein = 0;
  let carbs = 0;
  let fat = 0;
  let fiber = 0;
  let sugars = 0;
  let hasSugars = false;

  for (const ing of draft.ingredients || []) {
    const grams = estimateIngGrams(ing);
    rawTotalG += grams;
    const m100 = ing.macros_per_100g;
    if (!m100 || grams <= 0) continue;

    const st = String(ing.state || "unspecified");
    const refSt = String(ing.ref_state || "ready_to_eat");
    const yf = Math.max(0.1, Number(ing.yield_factor || 1.0));
    let refG = grams;
    if (st === "cooked" && refSt === "raw") {
      refG = grams / yf;
    } else if (st === "raw" && refSt === "cooked") {
      refG = grams * yf;
    }
    const factor = refG / 100;
    kcal += Number(m100.kcal || 0) * factor;
    protein += Number(m100.protein_g || 0) * factor;
    carbs += Number(m100.carbs_g || 0) * factor;
    fat += Number(m100.fat_g || 0) * factor;
    fiber += Number(m100.fiber_g || 0) * factor;

    const rawSug100 =
      m100.sugars_g !== null && m100.sugars_g !== undefined
        ? m100.sugars_g
        : ing.sugars_g_per_100g;
    if (
      rawSug100 !== null &&
      rawSug100 !== undefined &&
      Number.isFinite(Number(rawSug100))
    ) {
      hasSugars = true;
      sugars += Number(rawSug100) * factor;
    }
  }

  const finalW = Number(draft.final_weight_g || 0);
  const effG = finalW > 0 ? finalW : rawTotalG;
  const servings = Math.max(0.1, Number(draft.servings || 1));
  const safeEff = Math.max(1, effG);
  const s100 = 100 / safeEff;
  const sSrv = 1 / servings;

  return {
    rawTotalG: round1(rawTotalG),
    effG: round1(effG),
    gramsPerServing: round1(effG * sSrv),
    perServing: {
      kcal: Math.round(kcal * sSrv),
      protein_g: round1(protein * sSrv),
      carbs_g: round1(carbs * sSrv),
      fat_g: round1(fat * sSrv),
      fiber_g: round1(fiber * sSrv),
      sugars_g: hasSugars ? round1(sugars * sSrv) : null,
    },
    per100g: {
      kcal: Math.round(kcal * s100),
      protein_g: round1(protein * s100),
      carbs_g: round1(carbs * s100),
      fat_g: round1(fat * s100),
      fiber_g: round1(fiber * s100),
      sugars_g: hasSugars ? round1(sugars * s100) : null,
    },
  };
}

function showInlineError(el, message) {
  if (!el) return;
  if (message) {
    el.textContent = message;
    el.hidden = false;
  } else {
    el.textContent = "";
    el.hidden = true;
  }
}

/**
 * Render the body of a recipe `<details>` panel (hydrated ingredients, loading spinner, or error).
 * Exported so vault-controller.js can patch an open panel in-place when lazy hydration resolves.
 */
export function renderRecipeDetailsBodyHtml(
  recipe,
  lang = "en",
  { loading = false, error = "" } = {}
) {
  if (error) {
    return `<div class="inline-error" role="alert">${escapeHtml(error)}</div>`;
  }
  if (loading || !recipe || !Array.isArray(recipe.ingredients)) {
    return `
      <div class="food-picker-status" role="status" aria-live="polite">
        <span class="spinner" aria-hidden="true"></span>
        <span>${escapeHtml(t(lang, "recipe_loading_details"))}</span>
      </div>
    `;
  }

  const rowsHtml = recipe.ingredients
    .map((ing) => {
      const sug = formatSugarsInline(ing.macros?.sugars_g, lang);
      return `
        <div class="meal-item-row">
          <span><strong>${escapeHtml(ing.display_name)}</strong> (${escapeHtml(formatNumber(ing.input_quantity, lang, 1))} ${escapeHtml(formatUnitLabel(ing.input_unit, 0, lang))})</span>
          <span class="tabular">${escapeHtml(formatNumber(round1(ing.grams), lang, 1))}g · ${Math.round(ing.macros?.kcal || 0)} kcal${sug ? ` · ${escapeHtml(sug)}` : ""}</span>
        </div>
      `;
    })
    .join("");

  const notesHtml = recipe.notes
    ? `<div class="hint-text" style="margin-top: 4px;">💡 ${escapeHtml(recipe.notes)}</div>`
    : "";

  return `${rowsHtml}${notesHtml}`;
}

export function renderRecipesSubview(
  container,
  recipeState,
  dashboard,
  uiState,
  callbacks = {},
  opts = {}
) {
  if (!container) return;

  const lang = uiState?.language || "en";
  const busy = Boolean(uiState?.busy);
  const llmEnabled = Boolean(dashboard?.llm_enabled);
  const personId = dashboard?.person?.person_id || null;
  const slots = dashboard?.person?.meal_slots || [{ name: "Lunch" }];
  const defaultSlot = pickDefaultSlotForNow(slots);
  const signal = opts?.signal;
  const listenerOpts = signal ? { signal } : undefined;

  const recipes = recipeState?.recipes || [];
  const query = recipeState?.query || "";
  const offset = Number(recipeState?.offset || 0);
  const limit = Math.max(1, Number(recipeState?.limit || 20));
  const totalCount = Number(recipeState?.totalCount ?? recipes.length);
  const hasMore = Boolean(
    recipeState?.hasMore ?? offset + recipes.length < totalCount
  );
  const hydratedById = recipeState?.hydratedById || {};
  const expandedIds = recipeState?.expandedIds || {};
  const loadingDetailIds = recipeState?.loadingDetailIds || {};
  const detailErrorById = recipeState?.detailErrorById || {};
  const showEditor = Boolean(recipeState?.showEditor);
  const draft = recipeState?.draft || {
    recipe_id: null,
    name: "",
    category: "other",
    servings: 1,
    serving_unit: "serving",
    final_weight_g: "",
    allow_in_planner: false,
    notes: "",
    ingredients: [],
  };

  let reassocIdx = null;
  let addPickerHandle = null;
  let reassocPickerHandle = null;
  let tornDown = false;

  const destroyReassocPicker = () => {
    if (reassocPickerHandle) {
      reassocPickerHandle.destroy();
      reassocPickerHandle = null;
    }
  };

  const cleanupPickers = () => {
    tornDown = true;
    destroyReassocPicker();
    if (addPickerHandle) {
      addPickerHandle.destroy();
      addPickerHandle = null;
    }
  };

  if (signal) {
    signal.addEventListener("abort", cleanupPickers, { once: true });
  }
  opts?.registerCleanup?.(cleanupPickers);

  const resolveMountFoodPicker = () => {
    if (typeof opts?.mountFoodPicker === "function") {
      return Promise.resolve(opts.mountFoodPicker);
    }
    return import("../components/food-picker.js").then((mod) => mod.mountFoodPicker);
  };

  const applyPickedFoodToIng = (f, existingIng = null) => {
    const defState = ["raw", "cooked", "ready_to_eat"].includes(f.preparation_state)
      ? f.preparation_state
      : "ready_to_eat";
    const defUnitQty = existingIng
      ? {
          quantity: Number(existingIng.quantity || 100),
          unit: existingIng.unit || "g",
        }
      : getDefaultUnitAndQty(f, { preferGramsForBulk: true });
    const rawSug100 = f.macros_per_100g?.sugars_g;
    return {
      food_id: f.food_id,
      raw_name: existingIng?.raw_name || null,
      name: localizedFoodName(f, lang),
      matched_brand: f.brand || null,
      quantity: defUnitQty.quantity,
      unit: defUnitQty.unit,
      state: defState,
      base_quantity: defUnitQty.quantity,
      base_unit: defUnitQty.unit,
      grams_estimate: existingIng?.grams_estimate || null,
      macros_per_100g: f.macros_per_100g ? { ...f.macros_per_100g } : null,
      sugars_g_per_100g:
        rawSug100 !== null && rawSug100 !== undefined ? Number(rawSug100) : null,
      yield_factor: f.yield_factor || 1.0,
      ref_state: f.preparation_state || "ready_to_eat",
      food_portions: f.food_portions ? { ...f.food_portions } : {},
      person_portions: f.person_portions ? { ...f.person_portions } : {},
      category: f.category || "other",
    };
  };

  const createFreeTextIng = (cleanText) => ({
    food_id: null,
    name: cleanText,
    raw_name: cleanText,
    matched_brand: null,
    category: "other",
    food_portions: {},
    person_portions: {},
    quantity: 100,
    unit: "g",
    base_quantity: 100,
    base_unit: "g",
    state: "unspecified",
    macros_per_100g: null,
    sugars_g_per_100g: null,
    yield_factor: 1.0,
    ref_state: "ready_to_eat",
  });

  const renderIngSubHtml = (ing) => {
    const parts = [];
    if (ing.macros_per_100g) {
      parts.push(`${Math.round(ing.macros_per_100g.kcal || 0)} kcal (${t(lang, "per_100g")})`);
      const sug100 = formatSugarsInline(
        ing.macros_per_100g.sugars_g ?? ing.sugars_g_per_100g,
        lang
      );
      if (sug100) parts.push(sug100);
    } else {
      parts.push(t(lang, "recipe_unmatched_hint"));
    }
    if (ing.matched_brand) parts.push(ing.matched_brand);
    if (
      ing.raw_name &&
      String(ing.raw_name).trim().toLowerCase() !==
        String(ing.name || "").trim().toLowerCase()
    ) {
      parts.push(`${t(lang, "recipe_ai_parsed_from")}: "${ing.raw_name}"`);
    }
    return `<div class="recipe-ing-sub">${escapeHtml(parts.join(" · "))}</div>`;
  };

  const renderIngRowsHtml = () => {
    const ings = draft.ingredients || [];
    if (!ings.length) {
      return `<div class="hint-text" style="margin: 6px 0;">${escapeHtml(t(lang, "recipe_ing_search_placeholder"))}</div>`;
    }
    const qtyLabel = t(lang, "quantity_label");
    const unitLabel = t(lang, "unit_label");
    const stateLabel = t(lang, "state_label");
    const reassocLabel = t(lang, "recipe_reassociate_btn");
    const removeLabel = t(lang, "remove_item_btn");

    return ings
      .map((ing, idx) => {
        const unitOpts = getUnitOptionsForFood(ing, lang, ing.unit || "g");
        const isReassoc = reassocIdx === idx;
        return `
          <div class="recipe-ing-row" style="flex-direction: column; align-items: stretch;">
            <div class="controls-row" style="justify-content: space-between; width: 100%;">
              <div style="flex: 1; min-width: 150px;">
                <div>
                  <strong>${escapeHtml(ing.name)}</strong>
                  ${
                    ing.food_id
                      ? `<span class="pill good" aria-hidden="true">✓</span>`
                      : `<span class="pill warn" title="${escapeHtml(t(lang, "recipe_unmatched_hint"))}" aria-label="${escapeHtml(t(lang, "recipe_unmatched_hint"))}">⚠️</span>`
                  }
                </div>
                ${renderIngSubHtml(ing)}
              </div>
              <div class="controls-row">
                <input
                  type="number"
                  step="0.5"
                  min="0.1"
                  data-rec-ing-field="qty"
                  data-idx="${idx}"
                  value="${escapeHtml(ing.quantity)}"
                  aria-label="${escapeHtml(`${qtyLabel}: ${ing.name}`)}"
                  style="width: 68px;"
                />
                <select
                  data-rec-ing-field="unit"
                  data-idx="${idx}"
                  aria-label="${escapeHtml(`${unitLabel}: ${ing.name}`)}"
                >
                  ${renderUnitSelectOptions(unitOpts, ing.unit || "g")}
                </select>
                <select
                  data-rec-ing-field="state"
                  data-idx="${idx}"
                  aria-label="${escapeHtml(`${stateLabel}: ${ing.name}`)}"
                >
                  <option value="ready_to_eat" ${ing.state === "ready_to_eat" ? "selected" : ""}>${escapeHtml(t(lang, "state_ready_to_eat"))}</option>
                  <option value="raw" ${ing.state === "raw" ? "selected" : ""}>${escapeHtml(t(lang, "state_raw"))}</option>
                  <option value="cooked" ${ing.state === "cooked" ? "selected" : ""}>${escapeHtml(t(lang, "state_cooked"))}</option>
                  <option value="unspecified" ${!ing.state || ing.state === "unspecified" ? "selected" : ""}>${escapeHtml(t(lang, "state_unspecified"))}</option>
                </select>
                <button
                  type="button"
                  class="secondary"
                  data-rec-action="toggle-reassoc"
                  data-idx="${idx}"
                  title="${escapeHtml(reassocLabel)}"
                  aria-label="${escapeHtml(`${reassocLabel}: ${ing.name}`)}"
                >🔄</button>
                <button
                  type="button"
                  class="icon-danger-btn"
                  data-rec-action="remove-ing"
                  data-idx="${idx}"
                  title="${escapeHtml(removeLabel)}"
                  aria-label="${escapeHtml(`${removeLabel}: ${ing.name}`)}"
                >✕</button>
              </div>
            </div>
            ${
              isReassoc
                ? `
              <div class="recipe-reassoc-box">
                <div id="rec-reassoc-picker-host"></div>
              </div>
            `
                : ""
            }
          </div>
        `;
      })
      .join("");
  };

  const renderPreviewHtml = () => {
    const p = computeDraftPreview(draft);
    const unitLbl = localizeServingUnit(draft.serving_unit, lang);
    const perSrvMacros = formatMacroShort(p.perServing, lang, {
      includeSugars: true,
    });
    const per100Macros = formatMacroShort(p.per100g, lang, {
      includeSugars: true,
    });
    return `
      <div class="recipe-preview-box tabular">
        <div>
          <strong>${escapeHtml(t(lang, "recipe_preview_per_serving"))}</strong> (1 ${escapeHtml(unitLbl)} · ${escapeHtml(formatNumber(p.gramsPerServing, lang, 1))}g):
          <strong>${p.perServing.kcal} kcal</strong>
          · ${escapeHtml(perSrvMacros)}
        </div>
        <div class="meal-item-meta" style="margin-top: 2px;">
          ${escapeHtml(t(lang, "recipe_preview_per_100g"))}: ${p.per100g.kcal} kcal (${escapeHtml(per100Macros)})
          · ${escapeHtml(formatNumber(p.rawTotalG, lang, 1))}g → ${escapeHtml(formatNumber(p.effG, lang, 1))}g
        </div>
      </div>
    `;
  };

  const totalPages = Math.max(1, Math.ceil(totalCount / limit));
  const currentPage = Math.floor(offset / limit) + 1;
  const startIdx = totalCount > 0 ? offset + 1 : 0;
  const endIdx = Math.min(totalCount, offset + recipes.length);

  const renderRecipeListHtml = () => {
    if (recipeState?.loading && !recipes.length) {
      return `
        <div class="bootstrap-loading" role="status" aria-live="polite">
          <span class="spinner" aria-hidden="true"></span>
          <span>${escapeHtml(t(lang, "loading"))}</span>
        </div>
      `;
    }

    if (!recipes.length) {
      const emptyKey = query.trim() ? "vault_no_matches" : "recipe_no_recipes";
      return `<div class="empty-state" role="status">${escapeHtml(t(lang, emptyKey))}</div>`;
    }

    const qtyLabel = t(lang, "quantity_label");
    const unitLabel = t(lang, "unit_label");
    const slotLabel = t(lang, "meal_slot_label");

    return recipes
      .map((rec, idx) => {
        const rid = rec.recipe_id;
        const hydratedRec =
          hydratedById[rid] || (Array.isArray(rec.ingredients) ? rec : null);
        const ingCount = hydratedRec
          ? hydratedRec.ingredients.length
          : Number(rec.ingredient_count ?? 0);
        const isExpanded = Boolean(expandedIds[rid]);
        const isQuickLog = recipeState?.quickLogRecipeId === rid;
        const unitLbl = localizeServingUnit(rec.serving_unit, lang);
        const perSrvMacros = formatMacroShort(rec.macros_per_serving, lang, {
          includeSugars: true,
        });
        const sug100 = formatSugarsInline(rec.macros_per_100g?.sugars_g, lang);

        return `
          <div class="meal-card">
            <div class="meal-header">
              <span>
                📖 ${escapeHtml(rec.name)}
                ${renderRecipeBadge(lang)}
                ${rec.allow_in_planner ? `<span class="pill good">📅 ${escapeHtml(t(lang, "recipe_planner_badge"))}</span>` : ""}
              </span>
              <span class="tabular">${Math.round(rec.macros_per_serving?.kcal || 0)} kcal / ${escapeHtml(unitLbl)}</span>
            </div>
            <div class="meal-item-meta tabular">
              1 ${escapeHtml(unitLbl)} (${escapeHtml(formatNumber(round1(rec.grams_per_serving), lang, 1))}g):
              ${escapeHtml(perSrvMacros)}
            </div>
            <div class="meal-item-meta tabular" style="margin-top: 2px;">
              100g: ${escapeHtml(formatNumber(round1(rec.macros_per_100g?.kcal), lang, 1))} kcal${sug100 ? ` (${escapeHtml(sug100)})` : ""} · ${escapeHtml(t(lang, "recipe_ingredients_count", { count: ingCount }))} · ${escapeHtml(formatNumber(round1(rec.effective_weight_g), lang, 1))}g
            </div>
            <details data-recipe-details="${escapeHtml(rid)}" ${isExpanded ? "open" : ""} style="margin-top: 6px; font-size: 0.8rem;">
              <summary style="cursor: pointer; color: var(--secondary-text-color);">${escapeHtml(t(lang, "recipe_ingredients_title"))}</summary>
              <div data-recipe-details-body="${escapeHtml(rid)}" style="margin-top: 4px;">
                ${renderRecipeDetailsBodyHtml(hydratedRec, lang, {
                  loading: Boolean(loadingDetailIds[rid]),
                  error: detailErrorById[rid] || "",
                })}
              </div>
            </details>
            ${
              isQuickLog
                ? `
              <div data-qlog-form data-idx="${idx}" style="margin-top: 8px;">
                <div class="controls-row">
                  <label class="sr-only" for="qlog-qty-${idx}">${escapeHtml(qtyLabel)}</label>
                  <input
                    type="number"
                    step="0.5"
                    min="0.25"
                    id="qlog-qty-${idx}"
                    data-qlog-field="qty"
                    value="1"
                    aria-label="${escapeHtml(qtyLabel)}"
                    style="width: 68px;"
                  />
                  <label class="sr-only" for="qlog-unit-${idx}">${escapeHtml(unitLabel)}</label>
                  <select id="qlog-unit-${idx}" data-qlog-field="unit" aria-label="${escapeHtml(unitLabel)}">
                    <option value="${escapeHtml(rec.serving_unit || "serving")}">${escapeHtml(unitLbl)}</option>
                    <option value="g">${escapeHtml(t(lang, "unit_g"))}</option>
                  </select>
                  <label class="sr-only" for="qlog-slot-${idx}">${escapeHtml(slotLabel)}</label>
                  <select id="qlog-slot-${idx}" data-qlog-field="slot" aria-label="${escapeHtml(slotLabel)}">
                    ${slots
                      .map(
                        (s) =>
                          `<option value="${escapeHtml(s.name)}" ${s.name === defaultSlot ? "selected" : ""}>${escapeHtml(s.name)}</option>`
                      )
                      .join("")}
                  </select>
                  <button
                    type="button"
                    class="success"
                    data-rec-action="confirm-qlog"
                    data-idx="${idx}"
                    data-mutation-btn
                    ${busy ? "disabled" : ""}
                  >${escapeHtml(t(lang, "recipe_confirm_log_btn"))}</button>
                  <button
                    type="button"
                    class="secondary"
                    data-rec-action="cancel-qlog"
                  >${escapeHtml(t(lang, "cancel_btn"))}</button>
                </div>
                <div class="inline-error" data-qlog-error role="alert" hidden></div>
              </div>
            `
                : `
              <div class="meal-actions">
                <button
                  type="button"
                  class="success"
                  data-rec-action="open-qlog"
                  data-id="${escapeHtml(rid)}"
                >${escapeHtml(t(lang, "recipe_log_btn"))}</button>
                <button
                  type="button"
                  class="secondary"
                  data-rec-action="edit-recipe"
                  data-idx="${idx}"
                >${escapeHtml(t(lang, "edit_btn"))}</button>
                <button
                  type="button"
                  class="danger"
                  data-rec-delete-btn
                  data-id="${escapeHtml(rid)}"
                  data-mutation-btn
                  ${busy ? "disabled" : ""}
                >${escapeHtml(t(lang, "delete_btn"))}</button>
              </div>
            `
            }
          </div>
        `;
      })
      .join("");
  };

  container.innerHTML = `
    <div class="quick-input-row" style="margin-bottom: 10px;">
      <label class="sr-only" for="recipe-search-input">${escapeHtml(t(lang, "recipe_search_placeholder"))}</label>
      <input
        type="search"
        id="recipe-search-input"
        value="${escapeHtml(query)}"
        placeholder="${escapeHtml(t(lang, "recipe_search_placeholder"))}"
        aria-label="${escapeHtml(t(lang, "recipe_search_placeholder"))}"
        autocomplete="off"
      />
      <button type="button" id="recipe-search-btn" data-rec-action="search">${escapeHtml(t(lang, "search_btn"))}</button>
    </div>

    <div class="controls-row" style="margin-bottom: 12px;">
      <button
        type="button"
        class="secondary"
        id="toggle-recipe-editor-btn"
        aria-expanded="${showEditor ? "true" : "false"}"
        data-rec-action="toggle-editor"
      >${escapeHtml(t(lang, "add_recipe_btn"))}</button>
    </div>

    ${
      showEditor
        ? `
      <div class="meal-card" id="recipe-editor-form" style="margin-bottom: 12px;">
        <div class="meal-header">
          <span>📖 ${escapeHtml(draft.recipe_id ? t(lang, "edit_recipe_title") : t(lang, "new_recipe_title"))}</span>
          <button
            type="button"
            class="secondary"
            id="cancel-recipe-btn"
            data-rec-action="close-editor"
            aria-label="${escapeHtml(t(lang, "close_btn"))}"
            title="${escapeHtml(t(lang, "close_btn"))}"
          >✕</button>
        </div>

        ${
          llmEnabled
            ? `
          <div class="add-item-box" style="margin-top: 0; margin-bottom: 10px;">
            <label for="recipe-ai-text" style="display: block; font-size: 0.78rem; font-weight: 600; margin-bottom: 4px;">${escapeHtml(t(lang, "recipe_ai_import_title"))}</label>
            <textarea id="recipe-ai-text" rows="2" placeholder="${escapeHtml(t(lang, "recipe_ai_import_placeholder"))}" style="width: 100%;"></textarea>
            <div class="inline-error" id="recipe-ai-error" role="alert" hidden></div>
            <div class="meal-actions" style="margin-top: 6px;">
              <button
                type="button"
                class="secondary"
                id="recipe-ai-import-btn"
                data-rec-action="ai-import"
                data-mutation-btn
                ${busy ? "disabled" : ""}
              >${escapeHtml(t(lang, "recipe_ai_import_btn"))}</button>
            </div>
          </div>
        `
            : ""
        }

        <div class="form-grid">
          <div class="form-field full">
            <label for="rec-name">${escapeHtml(t(lang, "recipe_name_label"))}</label>
            <input type="text" id="rec-name" value="${escapeHtml(draft.name || "")}" />
          </div>
          <div class="form-field">
            <label for="rec-category">${escapeHtml(t(lang, "recipe_category_label"))}</label>
            <select id="rec-category">
              ${RECIPE_CATEGORIES.map(
                (c) =>
                  `<option value="${escapeHtml(c)}" ${draft.category === c ? "selected" : ""}>${escapeHtml(localizeRecipeCategory(c, lang))}</option>`
              ).join("")}
            </select>
          </div>
          <div class="form-field">
            <label for="rec-unit">${escapeHtml(t(lang, "recipe_serving_unit_label"))}</label>
            <select id="rec-unit">
              <option value="serving" ${draft.serving_unit === "serving" ? "selected" : ""}>${escapeHtml(t(lang, "unit_serving"))}</option>
              <option value="slice" ${draft.serving_unit === "slice" ? "selected" : ""}>${escapeHtml(t(lang, "unit_slice"))}</option>
              <option value="piece" ${draft.serving_unit === "piece" ? "selected" : ""}>${escapeHtml(t(lang, "unit_piece"))}</option>
            </select>
          </div>
          <div class="form-field">
            <label for="rec-servings">${escapeHtml(t(lang, "recipe_servings_label"))}</label>
            <input type="number" step="0.5" min="0.5" id="rec-servings" value="${escapeHtml(draft.servings || 1)}" />
          </div>
          <div class="form-field">
            <label for="rec-final-weight">${escapeHtml(t(lang, "recipe_final_weight_label"))}</label>
            <input type="number" step="1" min="1" id="rec-final-weight" placeholder="${escapeHtml(t(lang, "recipe_final_weight_hint"))}" value="${draft.final_weight_g ? escapeHtml(draft.final_weight_g) : ""}" />
          </div>
          <div class="form-field full">
            <label for="rec-notes">${escapeHtml(t(lang, "recipe_notes_label"))}</label>
            <input type="text" id="rec-notes" value="${escapeHtml(draft.notes || "")}" />
          </div>
          <div class="form-field full">
            <label for="rec-allow-planner" style="display:flex;align-items:center;gap:6px;flex-direction:row;">
              <input type="checkbox" id="rec-allow-planner" ${draft.allow_in_planner ? "checked" : ""} />
              <span>${escapeHtml(t(lang, "recipe_allow_planner_label"))}</span>
            </label>
          </div>
        </div>

        <h3 class="section-title" style="margin-top: 10px;">${escapeHtml(t(lang, "recipe_ingredients_title"))}</h3>
        <div id="rec-ing-list">${renderIngRowsHtml()}</div>

        <div class="add-item-box">
          <div id="rec-ing-picker-host"></div>
        </div>

        <div id="rec-live-preview">${renderPreviewHtml()}</div>
        <div class="inline-error" id="recipe-editor-error" role="alert" hidden></div>

        <div class="meal-actions">
          <button
            type="button"
            class="success"
            id="save-recipe-btn"
            data-rec-action="save-recipe"
            data-mutation-btn
            ${busy ? "disabled" : ""}
          >${escapeHtml(t(lang, "recipe_save_btn"))}</button>
          <button
            type="button"
            class="secondary"
            id="cancel-recipe-btn-2"
            data-rec-action="close-editor"
          >${escapeHtml(t(lang, "cancel_btn"))}</button>
        </div>
      </div>
    `
        : ""
    }

    <div id="recipe-cards-list">
      ${renderRecipeListHtml()}
    </div>

    ${
      totalCount > 0
        ? `
      <div class="pagination-bar">
        <span class="hint-text tabular">${escapeHtml(
          t(lang, "showing_range", {
            start: startIdx,
            end: endIdx,
            total: totalCount,
          })
        )}</span>
        <div class="controls-row">
          <button
            type="button"
            class="secondary"
            id="recipe-prev-btn"
            data-rec-action="prev-page"
            ${offset <= 0 ? "disabled" : ""}
          >← ${escapeHtml(t(lang, "prev_page"))}</button>
          <span class="tabular">${escapeHtml(
            t(lang, "page_of", { page: currentPage, pages: totalPages })
          )}</span>
          <button
            type="button"
            class="secondary"
            id="recipe-next-btn"
            data-rec-action="next-page"
            ${!hasMore && offset + recipes.length >= totalCount ? "disabled" : ""}
          >${escapeHtml(t(lang, "next_page"))} →</button>
        </div>
      </div>
    `
        : ""
    }
  `;

  const refreshPreview = () => {
    const host = container.querySelector("#rec-live-preview");
    if (host) host.innerHTML = renderPreviewHtml();
  };

  const clearEditorError = () => {
    showInlineError(container.querySelector("#recipe-editor-error"), "");
  };

  const mountReassocPickerIfOpen = () => {
    destroyReassocPicker();
    if (reassocIdx === null || !draft.ingredients[reassocIdx]) return;
    const targetIdx = reassocIdx;
    const targetIng = draft.ingredients[targetIdx];
    const hostEl = container.querySelector("#rec-reassoc-picker-host");
    if (!hostEl) return;

    resolveMountFoodPicker()
      .then((mountFoodPicker) => {
        if (
          tornDown ||
          signal?.aborted ||
          reassocIdx !== targetIdx ||
          !hostEl.isConnected
        ) {
          return;
        }
        destroyReassocPicker();
        reassocPickerHandle = mountFoodPicker(
          hostEl,
          {
            api: callbacks.api,
            personId,
            language: lang,
            initialQuery: targetIng.raw_name || targetIng.name || "",
            placeholder: t(lang, "recipe_reassociate_placeholder"),
            ariaLabel: t(lang, "recipe_reassociate_placeholder"),
            allowExternal: true,
            allowBarcode: true,
            allowFreeText: true,
            freeTextLabelKey: "recipe_use_free_text_btn",
            showQuantityControls: false,
            compact: true,
            showCancel: true,
            localLimit: 8,
            externalLimit: 12,
          },
          {
            onPick: (food) => {
              const cur = draft.ingredients[targetIdx];
              if (!cur) return;
              draft.ingredients[targetIdx] = applyPickedFoodToIng(food, cur);
              reassocIdx = null;
              refreshIngList();
              refreshPreview();
            },
            onFreeText: (cleanText) => {
              const cur = draft.ingredients[targetIdx];
              if (!cur) return;
              draft.ingredients[targetIdx] = {
                ...cur,
                food_id: null,
                name: cleanText,
                matched_brand: null,
                macros_per_100g: null,
                sugars_g_per_100g: null,
                food_portions: {},
                person_portions: {},
              };
              reassocIdx = null;
              refreshIngList();
              refreshPreview();
            },
            onBarcodeClick: () => {
              callbacks.onScanRecipeBarcode?.((pickedFood) => {
                const cur = draft.ingredients[targetIdx];
                if (!pickedFood || !cur) return;
                draft.ingredients[targetIdx] = applyPickedFoodToIng(pickedFood, cur);
                reassocIdx = null;
                refreshIngList();
                refreshPreview();
              });
            },
            onCancel: () => {
              reassocIdx = null;
              refreshIngList();
            },
          }
        );
        reassocPickerHandle.focus();
      })
      .catch(() => {});
  };

  const refreshIngList = () => {
    destroyReassocPicker();
    const listHost = container.querySelector("#rec-ing-list");
    if (listHost) {
      listHost.innerHTML = renderIngRowsHtml();
      mountReassocPickerIfOpen();
    }
  };

  if (showEditor) {
    const addPickerHost = container.querySelector("#rec-ing-picker-host");
    if (addPickerHost) {
      resolveMountFoodPicker()
        .then((mountFoodPicker) => {
          if (tornDown || signal?.aborted || !addPickerHost.isConnected) return;
          if (addPickerHandle) {
            addPickerHandle.destroy();
            addPickerHandle = null;
          }
          addPickerHandle = mountFoodPicker(
            addPickerHost,
            {
              api: callbacks.api,
              personId,
              language: lang,
              placeholder: t(lang, "recipe_ing_search_placeholder"),
              ariaLabel: t(lang, "recipe_ing_search_placeholder"),
              allowExternal: true,
              allowBarcode: true,
              allowFreeText: true,
              freeTextLabelKey: "recipe_add_free_text_btn",
              showQuantityControls: false,
              preferGramsForBulk: true,
              compact: true,
              clearOnPick: true,
              localLimit: 8,
              externalLimit: 12,
            },
            {
              onPick: (food) => {
                draft.ingredients.push(applyPickedFoodToIng(food, null));
                clearEditorError();
                refreshIngList();
                refreshPreview();
              },
              onFreeText: (cleanText) => {
                draft.ingredients.push(createFreeTextIng(cleanText));
                clearEditorError();
                refreshIngList();
                refreshPreview();
              },
              onBarcodeClick: () => {
                callbacks.onScanRecipeBarcode?.((pickedFood) => {
                  if (!pickedFood) return;
                  draft.ingredients.push(applyPickedFoodToIng(pickedFood, null));
                  clearEditorError();
                  refreshIngList();
                  refreshPreview();
                });
              },
            }
          );
        })
        .catch(() => {});
    }
  }

  const submitQuickLog = (formEl) => {
    if (!formEl) return;
    const idx = Number(formEl.getAttribute("data-idx"));
    const rec = recipes[idx];
    if (!rec) return;
    const qtyInput = formEl.querySelector('[data-qlog-field="qty"]');
    const unitSelect = formEl.querySelector('[data-qlog-field="unit"]');
    const slotSelect = formEl.querySelector('[data-qlog-field="slot"]');
    const errEl = formEl.querySelector("[data-qlog-error]");
    const qty = Number(qtyInput?.value || 0);
    if (!Number.isFinite(qty) || qty <= 0) {
      showInlineError(errEl, t(lang, "validation_positive_number"));
      qtyInput?.focus();
      return;
    }
    showInlineError(errEl, "");
    callbacks.onQuickLogRecipe?.({
      food_id: rec.food_id,
      name: rec.name,
      quantity: qty,
      unit: unitSelect?.value || rec.serving_unit || "serving",
      state: "ready_to_eat",
      meal_slot: slotSelect?.value || defaultSlot,
    });
  };

  const submitRecipe = () => {
    const errEl = container.querySelector("#recipe-editor-error");
    const nameInput = container.querySelector("#rec-name");
    const cleanName = (draft.name || "").trim();
    if (!cleanName) {
      showInlineError(errEl, t(lang, "validation_required"));
      nameInput?.focus();
      return;
    }

    const servingsVal = Number(draft.servings || 0);
    if (!Number.isFinite(servingsVal) || servingsVal <= 0) {
      showInlineError(errEl, t(lang, "validation_positive_number"));
      container.querySelector("#rec-servings")?.focus();
      return;
    }

    const rawFinalW = String(
      container.querySelector("#rec-final-weight")?.value ?? draft.final_weight_g ?? ""
    ).trim();
    const finalW = rawFinalW ? Number(rawFinalW) : null;
    if (finalW !== null && (!Number.isFinite(finalW) || finalW <= 0)) {
      showInlineError(errEl, t(lang, "validation_positive_number"));
      container.querySelector("#rec-final-weight")?.focus();
      return;
    }

    const validIngs = (draft.ingredients || []).filter(
      (i) => (i.name || "").trim() && Number(i.quantity) > 0
    );
    if (!validIngs.length) {
      showInlineError(errEl, t(lang, "validation_recipe_ingredients"));
      return;
    }

    showInlineError(errEl, "");
    callbacks.onSaveRecipe?.({
      ...(draft.recipe_id ? { recipe_id: draft.recipe_id } : {}),
      name: cleanName,
      category: draft.category || "other",
      servings: Math.max(0.25, servingsVal),
      serving_unit: draft.serving_unit || "serving",
      final_weight_g: finalW,
      allow_in_planner: Boolean(draft.allow_in_planner),
      notes: (draft.notes || "").trim(),
      ingredients: validIngs.map((i) => ({
        ...(i.food_id ? { food_id: i.food_id } : {}),
        name: i.name.trim(),
        quantity: Number(i.quantity),
        unit: (i.unit || "g").trim(),
        state: i.state || "unspecified",
      })),
    });
  };

  // Delegated click listener for search, editor controls, ingredient actions, quick-log, and pagination.
  container.addEventListener(
    "click",
    (ev) => {
      const actionEl = ev.target?.closest?.("[data-rec-action]");
      if (!actionEl || !container.contains(actionEl)) return;
      const action = actionEl.getAttribute("data-rec-action");

      if (action === "search") {
        const q = (container.querySelector("#recipe-search-input")?.value || "").trim();
        callbacks.onSearchRecipes?.(q, 0);
      } else if (action === "toggle-editor") {
        callbacks.onToggleRecipeEditor?.(!showEditor);
      } else if (action === "close-editor") {
        callbacks.onToggleRecipeEditor?.(false);
      } else if (action === "ai-import") {
        const textArea = container.querySelector("#recipe-ai-text");
        const aiErr = container.querySelector("#recipe-ai-error");
        const txt = (textArea?.value || "").trim();
        if (!txt) {
          showInlineError(aiErr, t(lang, "validation_required"));
          textArea?.focus();
          return;
        }
        showInlineError(aiErr, "");
        callbacks.onParseRecipeText?.(txt);
      } else if (action === "toggle-reassoc") {
        const idx = Number(actionEl.getAttribute("data-idx"));
        reassocIdx = reassocIdx === idx ? null : idx;
        refreshIngList();
      } else if (action === "remove-ing") {
        const idx = Number(actionEl.getAttribute("data-idx"));
        if (!Number.isInteger(idx) || idx < 0 || idx >= draft.ingredients.length) return;
        draft.ingredients.splice(idx, 1);
        if (reassocIdx === idx) {
          reassocIdx = null;
        } else if (reassocIdx !== null && reassocIdx > idx) {
          reassocIdx -= 1;
        }
        refreshIngList();
        refreshPreview();
      } else if (action === "save-recipe") {
        submitRecipe();
      } else if (action === "open-qlog") {
        callbacks.onToggleQuickLogRecipe?.(actionEl.getAttribute("data-id"));
      } else if (action === "cancel-qlog") {
        callbacks.onToggleQuickLogRecipe?.(null);
      } else if (action === "confirm-qlog") {
        submitQuickLog(actionEl.closest("[data-qlog-form]"));
      } else if (action === "edit-recipe") {
        const idx = Number(actionEl.getAttribute("data-idx"));
        if (recipes[idx]) callbacks.onEditRecipe?.(recipes[idx]);
      } else if (action === "prev-page") {
        callbacks.onSearchRecipes?.(query, Math.max(0, offset - limit));
      } else if (action === "next-page") {
        callbacks.onSearchRecipes?.(query, offset + limit);
      }
    },
    listenerOpts
  );

  // Delegated input listener: refreshPreview() runs ONLY for #rec-servings, #rec-final-weight, and ingredient qty.
  container.addEventListener(
    "input",
    (ev) => {
      const target = ev.target;
      if (!target || !container.contains(target)) return;

      if (target.id === "rec-name") {
        draft.name = target.value;
        return;
      }
      if (target.id === "rec-notes") {
        draft.notes = target.value;
        return;
      }
      if (target.id === "rec-servings") {
        draft.servings = Number(target.value || 1);
        refreshPreview();
        return;
      }
      if (target.id === "rec-final-weight") {
        draft.final_weight_g = target.value ? Number(target.value) : "";
        refreshPreview();
        return;
      }
      if (target.getAttribute?.("data-rec-ing-field") === "qty") {
        const idx = Number(target.getAttribute("data-idx"));
        if (draft.ingredients[idx]) {
          draft.ingredients[idx].quantity = Number(target.value || 0);
          refreshPreview();
        }
      }
    },
    listenerOpts
  );

  // Delegated change listener: refreshPreview() runs ONLY for #rec-unit and ingredient unit/state.
  container.addEventListener(
    "change",
    (ev) => {
      const target = ev.target;
      if (!target || !container.contains(target)) return;

      if (target.id === "rec-category") {
        draft.category = target.value || "other";
        return;
      }
      if (target.id === "rec-allow-planner") {
        draft.allow_in_planner = Boolean(target.checked);
        return;
      }
      if (target.id === "rec-unit") {
        draft.serving_unit = target.value || "serving";
        refreshPreview();
        return;
      }
      const ingField = target.getAttribute?.("data-rec-ing-field");
      if (ingField === "unit") {
        const idx = Number(target.getAttribute("data-idx"));
        const ing = draft.ingredients[idx];
        if (ing) {
          const prevUnit = ing.unit || "g";
          const nextUnit = (target.value || "g").trim();
          const adaptedQty = adaptQuantityForUnitSwitch(
            ing.quantity,
            prevUnit,
            nextUnit,
            ing
          );
          ing.unit = nextUnit;
          ing.quantity = adaptedQty;
          const rowEl = target.closest(".recipe-ing-row");
          const qtyEl = rowEl?.querySelector('[data-rec-ing-field="qty"]');
          if (qtyEl) qtyEl.value = String(adaptedQty);
          refreshPreview();
        }
      } else if (ingField === "state") {
        const idx = Number(target.getAttribute("data-idx"));
        if (draft.ingredients[idx]) {
          draft.ingredients[idx].state = target.value || "unspecified";
          refreshPreview();
        }
      }
    },
    listenerOpts
  );

  // Delegated keydown listener for search Enter and quick-log Enter submit.
  container.addEventListener(
    "keydown",
    (ev) => {
      if (ev.key !== "Enter") return;
      const target = ev.target;
      if (!target || !container.contains(target)) return;
      if (target.id === "recipe-search-input") {
        ev.preventDefault();
        const q = (target.value || "").trim();
        callbacks.onSearchRecipes?.(q, 0);
      } else if (target.getAttribute?.("data-qlog-field") === "qty") {
        ev.preventDefault();
        submitQuickLog(target.closest("[data-qlog-form]"));
      }
    },
    listenerOpts
  );

  // Capture-phase toggle listener because `<details>` toggle events do not bubble.
  container.addEventListener(
    "toggle",
    (ev) => {
      const details = ev.target;
      if (!details?.matches?.("details[data-recipe-details]")) return;
      const recipeId = details.getAttribute("data-recipe-details");
      if (!recipeId) return;
      const isOpen = Boolean(details.open);
      callbacks.onToggleRecipeDetails?.(recipeId, isOpen);
      if (isOpen) {
        callbacks.onHydrateRecipe?.(recipeId);
      }
    },
    { capture: true, ...(signal ? { signal } : {}) }
  );

  // Two-tap confirm for destructive recipe deletion using shared utils.js helper + signal cleanup.
  const confirmLabel = t(lang, "confirm_delete_btn");
  container.querySelectorAll("[data-rec-delete-btn]").forEach((btn) => {
    wireTwoTapConfirm(btn, {
      confirmLabel,
      signal,
      onConfirm: () => {
        const id = btn.getAttribute("data-id");
        if (id) callbacks.onDeleteRecipe?.(id);
      },
    });
  });
}
