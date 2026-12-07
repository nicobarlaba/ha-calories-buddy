/** Food Vault & Homemade Recipes tab controller adhering to the Stage 4B/4C shell host contract */
import { t } from "../i18n/index.js";
import {
  adaptQuantityForUnitSwitch,
  escapeHtml,
  estimateGramsForFoodUnit,
  formatNumber,
  formatSugarsInline,
  getDefaultUnitAndQty,
  getUnitOptionsForFood,
  hasKnownUnitGrams,
  isRecipeItem,
  localizedFoodName,
  pickDefaultSlotForNow,
  renderRecipeBadge,
  renderUnitSelectOptions,
  round1,
} from "../utils.js";
import { patchVaultFoodsResults, renderVaultView } from "../views/vault-view.js";

const CACHE_TTL_MS = 60_000;
const DEFAULT_PAGE_LIMIT = 20;

let _recipesModule = null;
let _recipesModulePromise = null;
let _foodPickerModule = null;
let _foodPickerModulePromise = null;
let _modalModulePromise = null;

function loadRecipesSubviewModule() {
  if (_recipesModule) return Promise.resolve(_recipesModule);
  if (!_recipesModulePromise) {
    _recipesModulePromise = import("../views/recipes-subview.js")
      .then((mod) => {
        _recipesModule = mod;
        return mod;
      })
      .catch((err) => {
        _recipesModulePromise = null;
        throw err;
      });
  }
  return _recipesModulePromise;
}

function loadFoodPickerModule() {
  if (_foodPickerModule) return Promise.resolve(_foodPickerModule);
  if (!_foodPickerModulePromise) {
    _foodPickerModulePromise = import("../components/food-picker.js")
      .then((mod) => {
        _foodPickerModule = mod;
        return mod;
      })
      .catch((err) => {
        _foodPickerModulePromise = null;
        throw err;
      });
  }
  return _foodPickerModulePromise;
}

function loadModalModule() {
  if (!_modalModulePromise) {
    _modalModulePromise = import("../components/modal.js").catch((err) => {
      _modalModulePromise = null;
      throw err;
    });
  }
  return _modalModulePromise;
}

function createEmptyRecipeDraft() {
  return {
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
}

function createInitialVaultBucket() {
  return {
    subTab: "foods",
    foods: [],
    query: "",
    category: "all",
    offset: 0,
    limit: DEFAULT_PAGE_LIMIT,
    totalCount: 0,
    hasMore: false,
    showAddForm: false,
    overrideFood: null,
    loading: false,
    loadingOnline: false,
    externalSkippedReason: null,
    loaded: false,
    dirty: true,
    loadedAt: 0,
  };
}

function createInitialRecipesBucket() {
  return {
    recipes: [],
    query: "",
    offset: 0,
    limit: DEFAULT_PAGE_LIMIT,
    totalCount: 0,
    hasMore: false,
    loading: false,
    loaded: false,
    dirty: true,
    loadedAt: 0,
    showEditor: false,
    editingRecipeId: null,
    draft: null,
    quickLogRecipeId: null,
    expandedIds: {},
    hydratedById: {},
    foodMetaByRecipeId: {},
    loadingDetailIds: {},
    detailErrorById: {},
  };
}

function isBucketStale(bucket, force) {
  if (force || bucket.dirty || !bucket.loaded) return true;
  return Date.now() - Number(bucket.loadedAt || 0) > CACHE_TTL_MS;
}

function computeFoodQuickLogPreview(food, qty, unit, foodState) {
  const numQty = Number(qty);
  if (!food || !Number.isFinite(numQty) || numQty <= 0) {
    return { grams: null, kcal: null, sugarsG: null, unknownUnit: false };
  }
  const cleanUnit = String(unit || "g").trim().toLowerCase();
  if (!hasKnownUnitGrams(cleanUnit, food)) {
    return { grams: null, kcal: null, sugarsG: null, unknownUnit: true };
  }
  const rawGrams = estimateGramsForFoodUnit(numQty, cleanUnit, food);
  if (!Number.isFinite(rawGrams) || rawGrams <= 0) {
    return { grams: null, kcal: null, sugarsG: null, unknownUnit: true };
  }
  const refState = String(food.preparation_state || "ready_to_eat");
  const yieldFactor = Number(food.yield_factor || 1.0);
  let refGrams = rawGrams;
  if (Number.isFinite(yieldFactor) && yieldFactor > 0 && yieldFactor !== 1.0) {
    if (foodState === "cooked" && refState === "raw") {
      refGrams = rawGrams / yieldFactor;
    } else if (foodState === "raw" && refState === "cooked") {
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

/**
 * Build an editable recipe draft from a hydrated recipe and its `food_meta` map,
 * preserving each ingredient's category, portions, yield factor, ref state, and sugars/100g.
 */
function buildDraftFromHydratedRecipe(rec, foodMeta = {}) {
  return {
    recipe_id: rec.recipe_id,
    name: rec.name || "",
    category: rec.category || "other",
    servings: rec.servings || 1,
    serving_unit: rec.serving_unit || "serving",
    final_weight_g: rec.final_weight_g || "",
    allow_in_planner: Boolean(rec.allow_in_planner),
    notes: rec.notes || "",
    ingredients: (rec.ingredients || []).map((ing) => {
      const meta = ing.food_id && foodMeta ? foodMeta[ing.food_id] : null;
      const g = Math.max(0.1, Number(ing.grams || 100));
      const inputState = ing.input_state || "unspecified";
      const refState = meta?.preparation_state || inputState || "ready_to_eat";
      const yieldFactor = Math.max(0.1, Number(meta?.yield_factor || 1.0));
      let refG = g;
      if (inputState === "cooked" && refState === "raw") {
        refG = g / yieldFactor;
      } else if (inputState === "raw" && refState === "cooked") {
        refG = g * yieldFactor;
      }
      const factor = 100 / Math.max(0.1, refG);
      const m = ing.macros || {};
      const sugarsPer100 =
        meta && meta.sugars_g !== null && meta.sugars_g !== undefined
          ? Number(meta.sugars_g)
          : m.sugars_g !== null && m.sugars_g !== undefined
            ? Number(m.sugars_g) * factor
            : null;

      return {
        food_id: ing.food_id || null,
        name: ing.display_name || "",
        raw_name: null,
        matched_brand: null,
        category: meta?.category || "other",
        food_portions: meta?.food_portions ? { ...meta.food_portions } : {},
        person_portions: meta?.person_portions ? { ...meta.person_portions } : {},
        quantity: ing.input_quantity || g,
        unit: ing.input_unit || "g",
        state: inputState,
        base_quantity: ing.input_quantity || g,
        base_unit: ing.input_unit || "g",
        grams_estimate: ing.grams || g,
        ref_state: refState,
        yield_factor: yieldFactor,
        sugars_g_per_100g: sugarsPer100,
        macros_per_100g: {
          kcal: (Number(m.kcal) || 0) * factor,
          protein_g: (Number(m.protein_g) || 0) * factor,
          carbs_g: (Number(m.carbs_g) || 0) * factor,
          fat_g: (Number(m.fat_g) || 0) * factor,
          fiber_g: (Number(m.fiber_g) || 0) * factor,
          sugars_g: sugarsPer100,
        },
      };
    }),
  };
}

export function createVaultController(host) {
  const state = {
    subTab: "foods",
    vault: createInitialVaultBucket(),
    recipes: createInitialRecipesBucket(),
  };

  let _renderAbort = null;
  let _cleanupFns = [];
  let _lastViewHost = null;
  let _quickLogModal = null;
  let _pendingFocusSubTab = null;
  const _inflightHydrations = new Map();

  function runViewCleanups() {
    if (_renderAbort) {
      _renderAbort.abort();
      _renderAbort = null;
    }
    if (_cleanupFns.length) {
      const fns = _cleanupFns;
      _cleanupFns = [];
      for (const fn of fns) {
        try {
          fn();
        } catch {
          // Ignore teardown errors on detached DOM nodes.
        }
      }
    }
  }

  function closeQuickLogModal() {
    if (_quickLogModal) {
      const modal = _quickLogModal;
      _quickLogModal = null;
      modal.close();
    }
  }

  function patchRecipeDetailsInPlace(recipeId) {
    if (!_lastViewHost || !_recipesModule?.renderRecipeDetailsBodyHtml) return;
    const bodies = _lastViewHost.querySelectorAll("[data-recipe-details-body]");
    for (const el of bodies) {
      if (el.getAttribute("data-recipe-details-body") === recipeId) {
        el.innerHTML = _recipesModule.renderRecipeDetailsBodyHtml(
          state.recipes.hydratedById[recipeId] || null,
          host.getLanguage(),
          {
            loading: Boolean(state.recipes.loadingDetailIds[recipeId]),
            error: state.recipes.detailErrorById[recipeId] || "",
          }
        );
        break;
      }
    }
  }

  function patchVaultResultsOrRender() {
    if (
      _lastViewHost?.isConnected &&
      state.subTab === "foods" &&
      _lastViewHost.querySelector("#vault-food-list") &&
      Boolean(_lastViewHost.querySelector("#vault-add-food-form")) ===
        Boolean(state.vault.showAddForm) &&
      Boolean(_lastViewHost.querySelector("#vault-override-food-form")) ===
        Boolean(state.vault.overrideFood)
    ) {
      if (
        patchVaultFoodsResults(_lastViewHost, state.vault, {
          language: host.getLanguage(),
          busy: host.isBusy(),
        })
      ) {
        return;
      }
    }
    host.requestViewRender();
  }

  async function loadVault(
    query = state.vault.query,
    category = state.vault.category,
    offset = state.vault.offset,
    { includeExternal = false, autoExternal = false } = {}
  ) {
    const pid = host.getPersonId();
    if (!pid) return;
    const seq = host.nextReqSeq("vault_foods");
    const cleanQuery = String(query ?? "");
    const cleanCategory = category || "all";
    const safeOffset = Math.max(0, Number(offset || 0));
    const canAutoExternal =
      Boolean(autoExternal) &&
      cleanQuery.trim().length > 0 &&
      safeOffset === 0 &&
      cleanCategory === "all";
    const runDirectExt = Boolean(includeExternal) && !canAutoExternal;

    state.vault.query = cleanQuery;
    state.vault.category = cleanCategory;
    state.vault.offset = safeOffset;
    state.vault.loading = true;
    state.vault.loadingOnline = false;
    state.vault.externalSkippedReason =
      cleanQuery.trim() && cleanCategory !== "all" ? "category_filtered" : null;
    patchVaultResultsOrRender();

    try {
      const resp = await host.getApi().searchFoods(
        pid,
        cleanQuery,
        runDirectExt,
        {
          category: cleanCategory === "all" ? null : cleanCategory,
          limit: state.vault.limit,
          offset: safeOffset,
        }
      );
      if (host.getPersonId() !== pid || !host.isCurrentReq("vault_foods", seq)) {
        return;
      }
      const rows = Array.isArray(resp?.foods) ? resp.foods : [];
      state.vault.foods = rows;
      state.vault.offset = Number(resp?.offset ?? safeOffset);
      state.vault.totalCount = Number(resp?.total_count ?? rows.length);
      state.vault.hasMore = Boolean(
        resp?.has_more ?? state.vault.offset + rows.length < state.vault.totalCount
      );
      state.vault.loaded = true;
      state.vault.dirty = false;
      state.vault.loadedAt = Date.now();
      state.vault.loading = false;
      if (runDirectExt && resp?.external_searched === false) {
        state.vault.externalSkippedReason = resp?.external_skipped_reason || null;
      }

      if (canAutoExternal) {
        state.vault.loadingOnline = true;
        patchVaultResultsOrRender();
        try {
          const extResp = await host.getApi().searchFoods(pid, cleanQuery, true, {
            category: null,
            limit: state.vault.limit,
            offset: 0,
          });
          if (host.getPersonId() !== pid || !host.isCurrentReq("vault_foods", seq)) {
            return;
          }
          const extRows = Array.isArray(extResp?.foods) ? extResp.foods : rows;
          state.vault.foods = extRows;
          state.vault.offset = Number(extResp?.offset ?? 0);
          state.vault.totalCount = Number(extResp?.total_count ?? extRows.length);
          state.vault.hasMore = Boolean(
            extResp?.has_more ??
              state.vault.offset + extRows.length < state.vault.totalCount
          );
          state.vault.externalSkippedReason =
            extResp?.external_searched === false
              ? extResp?.external_skipped_reason || null
              : null;
          state.vault.loadingOnline = false;
        } catch (_extErr) {
          if (host.getPersonId() !== pid || !host.isCurrentReq("vault_foods", seq)) {
            return;
          }
          state.vault.loadingOnline = false;
          state.vault.externalSkippedReason = "no_providers";
        }
      }
    } catch (err) {
      if (host.getPersonId() !== pid || !host.isCurrentReq("vault_foods", seq)) {
        return;
      }
      state.vault.loading = false;
      state.vault.loadingOnline = false;
      host.setError(err?.message || t(host.getLanguage(), "err_search_failed"));
    }
    patchVaultResultsOrRender();
  }

  async function loadRecipes(
    query = state.recipes.query,
    offset = state.recipes.offset
  ) {
    const pid = host.getPersonId();
    if (!pid) return;
    const seq = host.nextReqSeq("vault_recipes");
    const cleanQuery = String(query ?? "");
    const safeOffset = Math.max(0, Number(offset || 0));

    state.recipes.query = cleanQuery;
    state.recipes.offset = safeOffset;
    state.recipes.loading = true;
    host.requestViewRender();

    try {
      const resp = await host.getApi().listRecipes(pid, {
        query: cleanQuery,
        limit: state.recipes.limit,
        offset: safeOffset,
        summaryOnly: true,
      });
      if (host.getPersonId() !== pid || !host.isCurrentReq("vault_recipes", seq)) {
        return;
      }
      const rows = Array.isArray(resp?.recipes) ? resp.recipes : [];
      state.recipes.recipes = rows;
      state.recipes.offset = Number(resp?.offset ?? safeOffset);
      state.recipes.totalCount = Number(resp?.total_count ?? rows.length);
      state.recipes.hasMore = Boolean(
        resp?.has_more ?? state.recipes.offset + rows.length < state.recipes.totalCount
      );
      state.recipes.loaded = true;
      state.recipes.dirty = false;
      state.recipes.loadedAt = Date.now();
      state.recipes.loading = false;

      if (resp?.food_meta && typeof resp.food_meta === "object") {
        for (const rec of rows) {
          if (Array.isArray(rec.ingredients)) {
            state.recipes.hydratedById[rec.recipe_id] = rec;
            state.recipes.foodMetaByRecipeId[rec.recipe_id] = resp.food_meta;
          }
        }
      }
    } catch (err) {
      if (host.getPersonId() !== pid || !host.isCurrentReq("vault_recipes", seq)) {
        return;
      }
      state.recipes.loading = false;
      host.setError(err?.message || t(host.getLanguage(), "err_load_recipes"));
    }
    host.requestViewRender();
  }

  async function hydrateRecipe(recipeId, { force = false } = {}) {
    const pid = host.getPersonId();
    if (!pid || !recipeId) return null;

    if (!force && state.recipes.hydratedById[recipeId]) {
      return {
        recipe: state.recipes.hydratedById[recipeId],
        foodMeta: state.recipes.foodMetaByRecipeId[recipeId] || {},
      };
    }
    if (!force && _inflightHydrations.has(recipeId)) {
      return _inflightHydrations.get(recipeId);
    }

    const reqKey = `vault_recipe_detail_${recipeId}`;
    const seq = host.nextReqSeq(reqKey);
    state.recipes.loadingDetailIds[recipeId] = true;
    delete state.recipes.detailErrorById[recipeId];
    patchRecipeDetailsInPlace(recipeId);

    const req = (async () => {
      try {
        const resp = await host.getApi().getRecipe(pid, recipeId);
        if (host.getPersonId() !== pid || !host.isCurrentReq(reqKey, seq)) {
          return null;
        }
        const recipe = resp?.recipe || null;
        const foodMeta = resp?.food_meta || {};
        if (recipe) {
          state.recipes.hydratedById[recipeId] = recipe;
          state.recipes.foodMetaByRecipeId[recipeId] = foodMeta;
        }
        delete state.recipes.loadingDetailIds[recipeId];
        patchRecipeDetailsInPlace(recipeId);
        return recipe ? { recipe, foodMeta } : null;
      } catch (err) {
        if (host.getPersonId() !== pid || !host.isCurrentReq(reqKey, seq)) {
          return null;
        }
        delete state.recipes.loadingDetailIds[recipeId];
        state.recipes.detailErrorById[recipeId] =
          err?.message || t(host.getLanguage(), "err_load_recipe_detail");
        patchRecipeDetailsInPlace(recipeId);
        return null;
      } finally {
        if (_inflightHydrations.get(recipeId) === req) {
          _inflightHydrations.delete(recipeId);
        }
      }
    })();

    _inflightHydrations.set(recipeId, req);
    return req;
  }

  async function openQuickLogFoodModal(food) {
    const pid = host.getPersonId();
    if (!pid || !food) return;
    const modalHost = host.getModalHost();
    if (!modalHost) return;

    let openAccessibleModal;
    try {
      ({ openAccessibleModal } = await loadModalModule());
    } catch (err) {
      host.setError(err?.message || t(host.getLanguage(), "err_generic"));
      return;
    }
    if (host.getPersonId() !== pid) return;

    const lang = host.getLanguage();
    const dashboard = host.getDashboard();
    const slots = dashboard?.person?.meal_slots || [{ name: "Lunch" }];
    const defaultSlot = pickDefaultSlotForNow(slots);
    const def = getDefaultUnitAndQty(food);
    const defaultState = ["raw", "cooked", "ready_to_eat"].includes(
      food.preparation_state
    )
      ? food.preparation_state
      : "ready_to_eat";
    const unitOpts = getUnitOptionsForFood(food, lang, def.unit);
    const foodName = localizedFoodName(food, lang);
    const m100 = food.macros_per_100g || {};
    const kcal100 = formatNumber(round1(m100.kcal || 0), lang, 1);
    const sug100 = formatSugarsInline(m100.sugars_g, lang);

    const modalAbort = new AbortController();
    const { signal } = modalAbort;

    const modal = openAccessibleModal(modalHost, {
      title: foodName,
      language: lang,
      initialFocusSelector: "#vault-qlog-qty",
      onClose: () => {
        modalAbort.abort();
        if (_quickLogModal === modal) {
          _quickLogModal = null;
          host.setActiveModal(null);
        }
        host.flushPendingLiveRefresh?.();
      },
    });
    _quickLogModal = modal;
    host.setActiveModal(modal);

    if (!modal.bodyEl || !modal.footerEl) return;

    modal.bodyEl.innerHTML = `
      <div class="controls-row">
        ${food.brand ? `<span class="pill">${escapeHtml(food.brand)}</span>` : ""}
        ${isRecipeItem(food) ? renderRecipeBadge(lang) : ""}
        <span class="pill good tabular">${escapeHtml(kcal100)} kcal (${escapeHtml(t(lang, "per_100g"))})</span>
        ${sug100 ? `<span class="pill tabular">${escapeHtml(sug100)}</span>` : ""}
      </div>
      <div class="form-grid">
        <div class="form-field">
          <label for="vault-qlog-qty">${escapeHtml(t(lang, "quantity_label"))}</label>
          <input type="number" step="0.5" min="0.1" id="vault-qlog-qty" value="${escapeHtml(def.quantity)}" />
        </div>
        <div class="form-field">
          <label for="vault-qlog-unit">${escapeHtml(t(lang, "unit_label"))}</label>
          <select id="vault-qlog-unit">
            ${renderUnitSelectOptions(unitOpts, def.unit)}
          </select>
        </div>
        <div class="form-field">
          <label for="vault-qlog-state">${escapeHtml(t(lang, "state_label"))}</label>
          <select id="vault-qlog-state">
            <option value="ready_to_eat" ${defaultState === "ready_to_eat" ? "selected" : ""}>${escapeHtml(t(lang, "state_ready_to_eat"))}</option>
            <option value="raw" ${defaultState === "raw" ? "selected" : ""}>${escapeHtml(t(lang, "state_raw"))}</option>
            <option value="cooked" ${defaultState === "cooked" ? "selected" : ""}>${escapeHtml(t(lang, "state_cooked"))}</option>
            <option value="unspecified">${escapeHtml(t(lang, "state_unspecified"))}</option>
          </select>
        </div>
        <div class="form-field">
          <label for="vault-qlog-slot">${escapeHtml(t(lang, "meal_slot_label"))}</label>
          <select id="vault-qlog-slot">
            ${slots
              .map(
                (s) =>
                  `<option value="${escapeHtml(s.name)}" ${s.name === defaultSlot ? "selected" : ""}>${escapeHtml(s.name)}</option>`
              )
              .join("")}
          </select>
        </div>
      </div>
      <div class="food-picker-preview tabular" id="vault-qlog-preview" hidden></div>
      <div class="inline-error" id="vault-qlog-error" role="alert" hidden></div>
    `;

    modal.footerEl.innerHTML = `
      <button type="button" class="secondary" id="vault-qlog-cancel">${escapeHtml(t(lang, "cancel_btn"))}</button>
      <button type="button" class="success" id="vault-qlog-submit" data-mutation-btn ${host.isBusy() ? "disabled" : ""}>${escapeHtml(t(lang, "log_item_btn"))}</button>
    `;

    const qtyInput = modal.bodyEl.querySelector("#vault-qlog-qty");
    const unitSelect = modal.bodyEl.querySelector("#vault-qlog-unit");
    const stateSelect = modal.bodyEl.querySelector("#vault-qlog-state");
    const slotSelect = modal.bodyEl.querySelector("#vault-qlog-slot");
    const previewEl = modal.bodyEl.querySelector("#vault-qlog-preview");
    const errEl = modal.bodyEl.querySelector("#vault-qlog-error");
    const cancelBtn = modal.footerEl.querySelector("#vault-qlog-cancel");
    const submitBtn = modal.footerEl.querySelector("#vault-qlog-submit");

    const updatePreview = () => {
      if (!previewEl) return;
      const p = computeFoodQuickLogPreview(
        food,
        qtyInput?.value,
        unitSelect?.value,
        stateSelect?.value
      );
      if (p.unknownUnit) {
        previewEl.textContent = t(lang, "warn_unknown_unit");
        previewEl.hidden = false;
        return;
      }
      if (p.grams === null || p.kcal === null) {
        previewEl.textContent = "";
        previewEl.hidden = true;
        return;
      }
      const gramsStr = formatNumber(p.grams, lang, 1);
      const kcalStr = formatNumber(p.kcal, lang, 0);
      if (p.sugarsG !== null && p.sugarsG > 0) {
        previewEl.textContent = t(lang, "unit_approx_preview_sugars", {
          grams: gramsStr,
          kcal: kcalStr,
          sugars: formatNumber(p.sugarsG, lang, 1),
        });
      } else {
        previewEl.textContent = t(lang, "unit_approx_preview", {
          grams: gramsStr,
          kcal: kcalStr,
        });
      }
      previewEl.hidden = false;
    };

    const submitQuickLogFood = async () => {
      const qtyVal = Number(qtyInput?.value || 0);
      if (!Number.isFinite(qtyVal) || qtyVal <= 0) {
        if (errEl) {
          errEl.textContent = t(lang, "validation_positive_number");
          errEl.hidden = false;
        }
        qtyInput?.focus();
        return;
      }
      if (errEl) {
        errEl.textContent = "";
        errEl.hidden = true;
      }
      const unitVal = unitSelect?.value || def.unit || "g";
      const stateVal = stateSelect?.value || defaultState;
      const slotVal = slotSelect?.value || defaultSlot;

      if (submitBtn) submitBtn.disabled = true;
      await host.withBusy(async () => {
        try {
          await host.getApi().logItem(pid, {
            food_id: food.food_id,
            name: foodName,
            quantity: qtyVal,
            unit: unitVal,
            state: stateVal,
            meal_slot: slotVal,
          });
          host.markDirty(["diary", "trends", "plan"]);
          modal.close();
          await Promise.all([host.reloadDashboard()]);
          const toastMsg = isRecipeItem(food)
            ? t(lang, "recipe_logged_ok")
            : `${foodName} — ${t(lang, "consumed_badge")}`;
          host.showToast(toastMsg);
        } finally {
          if (modal.isOpen() && submitBtn) {
            submitBtn.disabled = false;
          }
        }
      });
    };

    updatePreview();

    qtyInput?.addEventListener(
      "input",
      () => {
        if (errEl) errEl.hidden = true;
        updatePreview();
      },
      { signal }
    );
    let prevUnit = def.unit || "g";
    unitSelect?.addEventListener(
      "change",
      () => {
        const nextUnit = String(unitSelect.value || "g").trim().toLowerCase();
        if (qtyInput) {
          const adapted = adaptQuantityForUnitSwitch(
            qtyInput.value,
            prevUnit,
            nextUnit,
            food
          );
          qtyInput.value = String(adapted);
        }
        prevUnit = nextUnit;
        updatePreview();
      },
      { signal }
    );
    stateSelect?.addEventListener("change", updatePreview, { signal });
    qtyInput?.addEventListener(
      "keydown",
      (ev) => {
        if (ev.key === "Enter") {
          ev.preventDefault();
          submitQuickLogFood();
        }
      },
      { signal }
    );
    cancelBtn?.addEventListener("click", () => modal.close(), { signal });
    submitBtn?.addEventListener("click", () => submitQuickLogFood(), { signal });
  }

  async function switchSubTab(nextSubTab, { focusTab = false } = {}) {
    const target = nextSubTab === "recipes" ? "recipes" : "foods";
    if (state.subTab === target) return;
    state.subTab = target;
    state.vault.subTab = target;
    if (focusTab) _pendingFocusSubTab = target;
    host.requestViewRender();

    if (target === "recipes") {
      try {
        await Promise.all([
          loadRecipesSubviewModule(),
          isBucketStale(state.recipes, false)
            ? loadRecipes(state.recipes.query, state.recipes.offset)
            : Promise.resolve(),
        ]);
      } catch (err) {
        host.setError(err?.message || t(host.getLanguage(), "err_load_recipes"));
      }
      if (state.subTab === "recipes") {
        host.requestViewRender();
      }
    } else if (isBucketStale(state.vault, false)) {
      await loadVault(state.vault.query, state.vault.category, state.vault.offset, {
        includeExternal: false,
      });
    }
  }

  async function toggleRecipeEditor(open) {
    const shouldOpen = Boolean(open);
    state.recipes.showEditor = shouldOpen;
    state.recipes.editingRecipeId = null;
    state.recipes.quickLogRecipeId = null;
    state.recipes.draft = shouldOpen ? createEmptyRecipeDraft() : null;

    if (!shouldOpen) {
      host.flushPendingLiveRefresh?.();
      host.requestViewRender();
      return;
    }

    if (!_foodPickerModule) {
      try {
        await loadFoodPickerModule();
      } catch (err) {
        host.setError(err?.message || t(host.getLanguage(), "err_generic"));
      }
    }
    host.requestViewRender();
  }

  async function editRecipe(rec) {
    const pid = host.getPersonId();
    if (!pid || !rec?.recipe_id) return;
    const rid = rec.recipe_id;
    const seq = host.nextReqSeq("vault_recipe_edit");

    const openWithHydrated = (hydratedRecipe, foodMeta) => {
      if (
        host.getPersonId() !== pid ||
        !host.isCurrentReq("vault_recipe_edit", seq)
      ) {
        return;
      }
      state.recipes.editingRecipeId = rid;
      state.recipes.showEditor = true;
      state.recipes.quickLogRecipeId = null;
      state.recipes.draft = buildDraftFromHydratedRecipe(
        hydratedRecipe || rec,
        foodMeta || {}
      );
      host.requestViewRender();
    };

    const cached = state.recipes.hydratedById[rid];
    if (cached && _foodPickerModule) {
      openWithHydrated(cached, state.recipes.foodMetaByRecipeId[rid] || {});
      return;
    }

    await host.withBusy(async () => {
      const [hydrated] = await Promise.all([
        hydrateRecipe(rid),
        loadFoodPickerModule(),
      ]);
      if (!hydrated?.recipe) {
        if (!Array.isArray(rec.ingredients)) {
          throw new Error(t(host.getLanguage(), "err_load_recipe_detail"));
        }
        openWithHydrated(rec, {});
        return;
      }
      openWithHydrated(hydrated.recipe, hydrated.foodMeta);
    });
  }

  function resetForPerson() {
    runViewCleanups();
    closeQuickLogModal();
    _inflightHydrations.clear();
    host.nextReqSeq("vault_foods");
    host.nextReqSeq("vault_recipes");
    host.nextReqSeq("vault_recipe_edit");
    state.subTab = "foods";
    state.vault = createInitialVaultBucket();
    state.recipes = createInitialRecipesBucket();
  }

  function isEditing() {
    return Boolean(
      state.vault.showAddForm ||
        state.vault.overrideFood ||
        state.recipes.showEditor ||
        state.recipes.quickLogRecipeId ||
        (_quickLogModal && _quickLogModal.isOpen())
    );
  }

  function markDirty(_tab) {
    state.vault.dirty = true;
    state.recipes.dirty = true;
    state.recipes.hydratedById = {};
    state.recipes.foodMetaByRecipeId = {};
    state.recipes.loadingDetailIds = {};
    state.recipes.detailErrorById = {};
  }

  async function load({ force = false } = {}) {
    const pid = host.getPersonId();
    if (!pid) return;

    if (state.subTab === "recipes") {
      try {
        await Promise.all([
          loadRecipesSubviewModule(),
          isBucketStale(state.recipes, force)
            ? loadRecipes(state.recipes.query, state.recipes.offset)
            : Promise.resolve(),
        ]);
      } catch (err) {
        host.setError(err?.message || t(host.getLanguage(), "err_load_recipes"));
      }
      return;
    }

    if (isBucketStale(state.vault, force)) {
      await loadVault(state.vault.query, state.vault.category, state.vault.offset, {
        includeExternal: false,
      });
    }
  }

  function render(viewHost) {
    if (!viewHost) return;
    runViewCleanups();
    _lastViewHost = viewHost;
    _renderAbort = new AbortController();
    const { signal } = _renderAbort;

    const lang = host.getLanguage();
    const uiState = {
      language: lang,
      busy: host.isBusy(),
    };
    state.vault.subTab = state.subTab;

    const vaultCallbacks = {
      onSwitchVaultSubTab: (nextSub, switchOpts) => {
        switchSubTab(nextSub, switchOpts);
      },
      onSearchVault: (q, cat = "all", off = 0, searchOpts = {}) =>
        loadVault(q, cat, off, {
          includeExternal: Boolean(searchOpts?.includeExternal),
          autoExternal: Boolean(searchOpts?.autoExternal),
        }),
      onOpenBarcode: () => {
        host.openBarcodeScanner({
          pickOnly: false,
          onLogged: async () => {
            host.markDirty(["diary", "trends", "vault"]);
            await Promise.all([
              host.reloadDashboard(),
              loadVault(
                state.vault.query,
                state.vault.category,
                state.vault.offset,
                { includeExternal: false }
              ),
            ]);
          },
        });
      },
      onToggleAddForm: () => {
        state.vault.showAddForm = !state.vault.showAddForm;
        if (!state.vault.showAddForm) {
          host.flushPendingLiveRefresh?.();
        }
        host.requestViewRender();
      },
      onSelectOverrideFood: (food) => {
        state.vault.overrideFood = food || null;
        if (!state.vault.overrideFood) {
          host.flushPendingLiveRefresh?.();
        }
        host.requestViewRender();
      },
      onSaveFood: (payload) => {
        const pid = host.getPersonId();
        if (!pid) return;
        return host.withBusy(async () => {
          await host.getApi().saveFood(pid, payload);
          state.vault.showAddForm = false;
          state.vault.overrideFood = null;
          state.vault.dirty = true;
          host.markDirty(["vault"]);
          await loadVault(
            state.vault.query,
            state.vault.category,
            state.vault.offset,
            { includeExternal: false }
          );
          const toastLang = host.getLanguage();
          const toastMsg =
            payload?.scope === "person"
              ? `${t(toastLang, "override_badge")}: ${payload.preferred_alias || payload.name}`
              : t(toastLang, "saved_global_ok");
          host.showToast(toastMsg);
          host.flushPendingLiveRefresh?.();
        });
      },
      onQuickLogFood: (food) => {
        openQuickLogFoodModal(food);
      },
    };

    const searchElBefore = viewHost.querySelector("#vault-search-input");
    const rootNode = viewHost.getRootNode?.() || document;
    const preserveSearchFocus =
      Boolean(searchElBefore) &&
      rootNode?.activeElement === searchElBefore &&
      state.subTab === "foods";
    const selStart = preserveSearchFocus ? searchElBefore.selectionStart : null;
    const selEnd = preserveSearchFocus ? searchElBefore.selectionEnd : null;

    const recipesHost = renderVaultView(
      viewHost,
      state.vault,
      uiState,
      vaultCallbacks,
      { signal }
    );

    if (preserveSearchFocus) {
      const nextSearchEl = viewHost.querySelector("#vault-search-input");
      if (nextSearchEl) {
        nextSearchEl.focus({ preventScroll: true });
        if (typeof selStart === "number" && typeof selEnd === "number") {
          try {
            nextSearchEl.setSelectionRange(selStart, selEnd);
          } catch {
            // Ignore selection errors on search inputs that disallow setSelectionRange.
          }
        }
      }
    }

    if (_pendingFocusSubTab) {
      const targetTabId =
        _pendingFocusSubTab === "recipes" ? "#vault-tab-recipes" : "#vault-tab-foods";
      _pendingFocusSubTab = null;
      viewHost.querySelector(targetTabId)?.focus();
    }

    if (state.subTab !== "recipes" || !recipesHost) {
      return;
    }

    if (!_recipesModule) {
      recipesHost.innerHTML = `
        <div class="bootstrap-loading" role="status" aria-live="polite">
          <span class="spinner" aria-hidden="true"></span>
          <span>${escapeHtml(t(lang, "loading"))}</span>
        </div>
      `;
      loadRecipesSubviewModule()
        .then(() => {
          if (state.subTab === "recipes" && !signal.aborted) {
            host.requestViewRender();
          }
        })
        .catch((err) => {
          if (!signal.aborted) {
            host.setError(
              err?.message || t(host.getLanguage(), "err_load_recipes")
            );
          }
        });
      return;
    }

    const recipeCallbacks = {
      api: host.getApi(),
      onSearchRecipes: (q, off = 0) => loadRecipes(q, off),
      onToggleRecipeEditor: (open) => {
        toggleRecipeEditor(open);
      },
      onEditRecipe: (rec) => {
        editRecipe(rec);
      },
      onToggleRecipeDetails: (recipeId, isOpen) => {
        if (isOpen) {
          state.recipes.expandedIds[recipeId] = true;
        } else {
          delete state.recipes.expandedIds[recipeId];
        }
      },
      onHydrateRecipe: (recipeId) => hydrateRecipe(recipeId),
      onScanRecipeBarcode: (onPicked) => {
        host.openBarcodeScanner({
          pickOnly: true,
          onPicked: (food) => {
            if (food) onPicked?.(food);
          },
        });
      },
      onParseRecipeText: (text) => {
        const pid = host.getPersonId();
        if (!pid) return;
        return host.withBusy(async () => {
          const resp = await host.getApi().parseRecipeText(pid, text);
          const parsed = resp?.draft;
          if (parsed) {
            const cur = state.recipes.draft || createEmptyRecipeDraft();
            state.recipes.draft = {
              recipe_id: cur.recipe_id || null,
              name: parsed.name || cur.name || "",
              category: parsed.category || "other",
              servings: parsed.servings || 1,
              serving_unit: parsed.serving_unit || "serving",
              final_weight_g: parsed.final_weight_g || "",
              allow_in_planner: Boolean(cur.allow_in_planner),
              notes: parsed.notes || "",
              ingredients: (parsed.ingredients || []).map((i) => {
                const rawSug = i.macros_per_100g?.sugars_g;
                return {
                  food_id: i.food_id || null,
                  name: i.name || "",
                  raw_name: i.raw_name || null,
                  matched_brand: i.matched_brand || null,
                  category: i.category || "other",
                  food_portions: i.food_portions || {},
                  person_portions: i.person_portions || {},
                  quantity: i.quantity || 100,
                  unit: i.unit || "g",
                  state: i.state || "unspecified",
                  base_quantity: i.quantity || 100,
                  base_unit: i.unit || "g",
                  grams_estimate: i.grams_estimate || 100,
                  macros_per_100g: i.macros_per_100g || null,
                  sugars_g_per_100g:
                    rawSug !== null && rawSug !== undefined ? Number(rawSug) : null,
                  yield_factor: i.yield_factor || 1.0,
                  ref_state: i.ref_state || "ready_to_eat",
                };
              }),
            };
          }
          host.requestViewRender();
        });
      },
      onSaveRecipe: (payload) => {
        const pid = host.getPersonId();
        if (!pid) return;
        return host.withBusy(async () => {
          await host.getApi().saveRecipe(pid, payload);
          state.recipes.showEditor = false;
          state.recipes.editingRecipeId = null;
          state.recipes.draft = null;
          state.recipes.hydratedById = {};
          state.recipes.foodMetaByRecipeId = {};
          state.vault.dirty = true;
          host.markDirty(["vault", "plan"]);
          await loadRecipes(state.recipes.query, state.recipes.offset);
          host.showToast(t(host.getLanguage(), "recipe_saved_ok"));
          host.flushPendingLiveRefresh?.();
        });
      },
      onDeleteRecipe: (recipeId) => {
        const pid = host.getPersonId();
        if (!pid || !recipeId) return;
        return host.withBusy(async () => {
          await host.getApi().deleteRecipe(pid, recipeId);
          delete state.recipes.hydratedById[recipeId];
          delete state.recipes.foodMetaByRecipeId[recipeId];
          delete state.recipes.expandedIds[recipeId];
          if (state.recipes.quickLogRecipeId === recipeId) {
            state.recipes.quickLogRecipeId = null;
          }
          state.vault.dirty = true;
          host.markDirty(["diary", "vault", "plan", "trends"]);
          const nextOffset =
            state.recipes.recipes.length <= 1 && state.recipes.offset > 0
              ? Math.max(0, state.recipes.offset - state.recipes.limit)
              : state.recipes.offset;
          await Promise.all([
            loadRecipes(state.recipes.query, nextOffset),
            host.reloadDashboard(),
          ]);
          host.showToast(t(host.getLanguage(), "recipe_deleted_ok"));
          host.flushPendingLiveRefresh?.();
        });
      },
      onToggleQuickLogRecipe: (recipeId) => {
        state.recipes.quickLogRecipeId =
          state.recipes.quickLogRecipeId === recipeId ? null : recipeId;
        if (!state.recipes.quickLogRecipeId) {
          host.flushPendingLiveRefresh?.();
        }
        host.requestViewRender();
      },
      onQuickLogRecipe: (itemPayload) => {
        const pid = host.getPersonId();
        if (!pid) return;
        return host.withBusy(async () => {
          await host.getApi().logItem(pid, itemPayload);
          state.recipes.quickLogRecipeId = null;
          host.markDirty(["diary", "plan", "trends"]);
          await Promise.all([host.reloadDashboard()]);
          host.showToast(t(host.getLanguage(), "recipe_logged_ok"));
          host.flushPendingLiveRefresh?.();
        });
      },
    };

    _recipesModule.renderRecipesSubview(
      recipesHost,
      state.recipes,
      host.getDashboard(),
      uiState,
      recipeCallbacks,
      {
        signal,
        mountFoodPicker: _foodPickerModule?.mountFoodPicker || null,
        registerCleanup: (fn) => {
          if (typeof fn === "function") _cleanupFns.push(fn);
        },
      }
    );

    for (const rec of state.recipes.recipes) {
      const rid = rec.recipe_id;
      if (
        state.recipes.expandedIds[rid] &&
        !state.recipes.hydratedById[rid] &&
        !state.recipes.loadingDetailIds[rid] &&
        !state.recipes.detailErrorById[rid]
      ) {
        hydrateRecipe(rid);
      }
    }
  }

  function unmount() {
    runViewCleanups();
    closeQuickLogModal();
    _lastViewHost = null;
  }

  return {
    state,
    resetForPerson,
    isEditing,
    markDirty,
    load,
    render,
    unmount,
  };
}
