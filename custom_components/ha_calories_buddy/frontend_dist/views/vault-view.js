/** Food Vault View: Foods catalog shell, search, custom foods, personal overrides, and sub-tab host */
import { t } from "../i18n/index.js";
import {
  escapeHtml,
  formatMacroShort,
  formatNumber,
  formatUnitLabel,
  localizedFoodName,
  renderFoodSourceIcon,
  round1,
} from "../utils.js";

const VAULT_FILTER_CATEGORIES = [
  "all",
  "protein",
  "carbs",
  "legumes",
  "dairy",
  "produce",
  "fats",
  "beverage",
  "pizza",
  "prepared_meal",
  "bakery",
  "snack",
  "other",
];

const FOOD_FORM_CATEGORIES = [
  "other",
  "poultry",
  "red_meat",
  "fish",
  "egg",
  "dairy",
  "legumes",
  "pasta",
  "rice",
  "bread",
  "grains",
  "oats",
  "potatoes",
  "fruit",
  "vegetables",
  "oil",
  "nuts",
  "snack",
  "beverage",
  "pizza",
  "prepared_meal",
  "bakery",
];

function localizeVaultSkippedReason(reason, lang) {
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

function localizeCategory(category, lang) {
  switch (String(category || "other").toLowerCase()) {
    case "all":
      return t(lang, "cat_all");
    case "protein":
      return t(lang, "cat_protein");
    case "carbs":
      return t(lang, "cat_carbs");
    case "legumes":
      return t(lang, "cat_legumes");
    case "dairy":
      return t(lang, "cat_dairy");
    case "produce":
      return t(lang, "cat_produce");
    case "fats":
      return t(lang, "cat_fats");
    case "snack":
      return t(lang, "cat_snack");
    case "beverage":
      return t(lang, "cat_beverage");
    case "pizza":
      return t(lang, "cat_pizza");
    case "prepared_meal":
      return t(lang, "cat_prepared_meal");
    case "bakery":
      return t(lang, "cat_bakery");
    case "poultry":
      return t(lang, "cat_poultry");
    case "red_meat":
      return t(lang, "cat_red_meat");
    case "fish":
      return t(lang, "cat_fish");
    case "egg":
      return t(lang, "cat_egg");
    case "pasta":
      return t(lang, "cat_pasta");
    case "rice":
      return t(lang, "cat_rice");
    case "bread":
      return t(lang, "cat_bread");
    case "grains":
      return t(lang, "cat_grains");
    case "oats":
      return t(lang, "cat_oats");
    case "potatoes":
      return t(lang, "cat_potatoes");
    case "fruit":
      return t(lang, "cat_fruit");
    case "vegetables":
      return t(lang, "cat_vegetables");
    case "oil":
      return t(lang, "cat_oil");
    case "nuts":
      return t(lang, "cat_nuts");
    default:
      return t(lang, "cat_other");
  }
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

function parseOptionalSugars(rawText, carbsVal, lang) {
  const trimmed = String(rawText ?? "").trim();
  if (!trimmed) return { value: null, error: null };
  const num = Number(trimmed);
  if (!Number.isFinite(num) || num < 0) {
    return { value: null, error: t(lang, "validation_non_negative_number") };
  }
  if (num > carbsVal + 0.05) {
    return { value: null, error: t(lang, "validation_sugars_exceed_carbs") };
  }
  return { value: num, error: null };
}

function parseCustomPortions(rawText) {
  const trimmed = String(rawText ?? "").trim();
  if (!trimmed) return { portions: {}, error: false };
  const portions = {};
  for (const segment of trimmed.split(",")) {
    const cleanSeg = segment.trim();
    if (!cleanSeg) continue;
    const eqIdx = cleanSeg.indexOf("=");
    if (eqIdx <= 0 || eqIdx !== cleanSeg.lastIndexOf("=")) {
      return { portions: {}, error: true };
    }
    const key = cleanSeg.slice(0, eqIdx).trim().toLowerCase();
    const grams = Number(cleanSeg.slice(eqIdx + 1).trim());
    if (!key || !Number.isFinite(grams) || grams <= 0) {
      return { portions: {}, error: true };
    }
    portions[key] = grams;
  }
  return { portions, error: false };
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

function renderSubTabBarHtml(subTab, lang) {
  const isFoods = subTab === "foods";
  return `
    <div class="subtab-bar" role="tablist" aria-label="${escapeHtml(t(lang, "tab_vault"))}">
      <button
        type="button"
        class="subtab-btn ${isFoods ? "active" : ""}"
        role="tab"
        id="vault-tab-foods"
        aria-selected="${isFoods ? "true" : "false"}"
        aria-controls="vault-tabpanel-foods"
        tabindex="${isFoods ? "0" : "-1"}"
        data-vault-action="switch-subtab"
        data-subtab="foods"
      >🥫 ${escapeHtml(t(lang, "vault_subtab_foods"))}</button>
      <button
        type="button"
        class="subtab-btn ${!isFoods ? "active" : ""}"
        role="tab"
        id="vault-tab-recipes"
        aria-selected="${!isFoods ? "true" : "false"}"
        aria-controls="recipes-subview-host"
        tabindex="${!isFoods ? "0" : "-1"}"
        data-vault-action="switch-subtab"
        data-subtab="recipes"
      >📖 ${escapeHtml(t(lang, "vault_subtab_recipes"))}</button>
    </div>
  `;
}

function renderAddFoodFormHtml(lang, busy) {
  return `
    <div class="meal-card" id="vault-add-food-form" style="margin-bottom: 12px;">
      <div class="form-grid">
        <div class="form-field full">
          <label for="new-food-name">${escapeHtml(t(lang, "food_name_label"))}</label>
          <input type="text" id="new-food-name" autocomplete="off" />
        </div>
        <div class="form-field">
          <label for="new-food-brand">${escapeHtml(t(lang, "brand_label"))}</label>
          <input type="text" id="new-food-brand" autocomplete="off" />
        </div>
        <div class="form-field">
          <label for="new-food-category">${escapeHtml(t(lang, "category_label"))}</label>
          <select id="new-food-category">
            ${FOOD_FORM_CATEGORIES.map(
              (cat) =>
                `<option value="${escapeHtml(cat)}">${escapeHtml(localizeCategory(cat, lang))}</option>`
            ).join("")}
          </select>
        </div>
        <div class="form-field">
          <label for="new-food-state">${escapeHtml(t(lang, "state_label"))}</label>
          <select id="new-food-state">
            <option value="ready_to_eat">${escapeHtml(t(lang, "state_ready_to_eat"))}</option>
            <option value="raw">${escapeHtml(t(lang, "state_raw"))}</option>
            <option value="cooked">${escapeHtml(t(lang, "state_cooked"))}</option>
          </select>
        </div>
        <div class="form-field">
          <label for="new-food-kcal">kcal (${escapeHtml(t(lang, "per_100g"))})</label>
          <input type="number" step="0.1" min="0" id="new-food-kcal" value="0" />
        </div>
        <div class="form-field">
          <label for="new-food-p">${escapeHtml(t(lang, "protein"))} (g)</label>
          <input type="number" step="0.1" min="0" id="new-food-p" value="0" />
        </div>
        <div class="form-field">
          <label for="new-food-c">${escapeHtml(t(lang, "carbs"))} (g)</label>
          <input type="number" step="0.1" min="0" id="new-food-c" value="0" />
        </div>
        <div class="form-field">
          <label for="new-food-f">${escapeHtml(t(lang, "fat"))} (g)</label>
          <input type="number" step="0.1" min="0" id="new-food-f" value="0" />
        </div>
        <div class="form-field">
          <label for="new-food-fib">${escapeHtml(t(lang, "fiber"))} (g)</label>
          <input type="number" step="0.1" min="0" id="new-food-fib" value="0" />
        </div>
        <div class="form-field">
          <label for="new-food-sugars">${escapeHtml(t(lang, "sugars_per_100g_label"))}</label>
          <input type="number" step="0.1" min="0" id="new-food-sugars" placeholder="0" value="" />
        </div>
        <div class="form-field">
          <label for="new-food-yield">${escapeHtml(t(lang, "yield_label"))}</label>
          <input type="number" step="0.05" min="0.1" id="new-food-yield" value="1.0" />
        </div>
      </div>
      <div class="inline-error" id="new-food-error" role="alert" hidden></div>
      <div class="meal-actions">
        <button type="button" class="success" id="save-new-food-btn" data-vault-action="save-new-food" data-mutation-btn ${busy ? "disabled" : ""}>${escapeHtml(t(lang, "save_global_btn"))}</button>
        <button type="button" class="secondary" id="cancel-new-food-btn" data-vault-action="toggle-add-form">${escapeHtml(t(lang, "cancel_btn"))}</button>
      </div>
    </div>
  `;
}

function renderOverrideFoodFormHtml(overrideFood, lang, busy) {
  const m100 = overrideFood.macros_per_100g || {};
  const sugarsVal =
    m100.sugars_g !== null && m100.sugars_g !== undefined
      ? String(round1(m100.sugars_g))
      : "";
  const portionsVal = Object.entries(overrideFood.person_portions || {})
    .map(([k, v]) => `${k}=${v}`)
    .join(", ");

  return `
    <div class="meal-card pending" id="vault-override-food-form" style="margin-bottom: 12px;">
      <div class="meal-header">
        <span>${escapeHtml(t(lang, "override_badge"))}: ${escapeHtml(localizedFoodName(overrideFood, lang))}</span>
        <button type="button" class="secondary" id="close-override-btn" data-vault-action="close-override" aria-label="${escapeHtml(t(lang, "close_btn"))}" title="${escapeHtml(t(lang, "close_btn"))}">✕</button>
      </div>
      <div class="form-grid">
        <div class="form-field full">
          <label for="ovr-alias">${escapeHtml(t(lang, "preferred_alias_label"))}</label>
          <input type="text" id="ovr-alias" value="${escapeHtml(overrideFood.preferred_alias || "")}" />
        </div>
        <div class="form-field">
          <label for="ovr-kcal">kcal (${escapeHtml(t(lang, "per_100g"))})</label>
          <input type="number" step="0.1" min="0" id="ovr-kcal" value="${round1(m100.kcal)}" />
        </div>
        <div class="form-field">
          <label for="ovr-p">${escapeHtml(t(lang, "protein"))} (g)</label>
          <input type="number" step="0.1" min="0" id="ovr-p" value="${round1(m100.protein_g)}" />
        </div>
        <div class="form-field">
          <label for="ovr-c">${escapeHtml(t(lang, "carbs"))} (g)</label>
          <input type="number" step="0.1" min="0" id="ovr-c" value="${round1(m100.carbs_g)}" />
        </div>
        <div class="form-field">
          <label for="ovr-f">${escapeHtml(t(lang, "fat"))} (g)</label>
          <input type="number" step="0.1" min="0" id="ovr-f" value="${round1(m100.fat_g)}" />
        </div>
        <div class="form-field">
          <label for="ovr-fib">${escapeHtml(t(lang, "fiber"))} (g)</label>
          <input type="number" step="0.1" min="0" id="ovr-fib" value="${round1(m100.fiber_g || 0)}" />
        </div>
        <div class="form-field">
          <label for="ovr-sugars">${escapeHtml(t(lang, "sugars_per_100g_label"))}</label>
          <input type="number" step="0.1" min="0" id="ovr-sugars" placeholder="0" value="${escapeHtml(sugarsVal)}" />
        </div>
        <div class="form-field">
          <label for="ovr-yield">${escapeHtml(t(lang, "yield_label"))}</label>
          <input type="number" step="0.05" min="0.1" id="ovr-yield" value="${escapeHtml(overrideFood.yield_factor || 1.0)}" />
        </div>
        <div class="form-field full">
          <label for="ovr-portion">${escapeHtml(t(lang, "custom_portion_label"))}</label>
          <input type="text" id="ovr-portion" placeholder="${escapeHtml(formatUnitLabel("tbsp", 0, lang))}=10" value="${escapeHtml(portionsVal)}" />
        </div>
      </div>
      <div class="inline-error" id="ovr-food-error" role="alert" hidden></div>
      <div class="meal-actions">
        <button type="button" class="success" id="save-override-btn" data-vault-action="save-override" data-mutation-btn ${busy ? "disabled" : ""}>${escapeHtml(t(lang, "save_override_btn"))}</button>
        <button type="button" class="secondary" data-vault-action="close-override">${escapeHtml(t(lang, "cancel_btn"))}</button>
      </div>
    </div>
  `;
}

function renderFoodRowsHtml(foods, vaultState, uiState, lang) {
  if (vaultState.loading && !foods.length) {
    return `
      <div class="bootstrap-loading" role="status" aria-live="polite">
        <span class="spinner" aria-hidden="true"></span>
        <span>${escapeHtml(t(lang, "vault_searching"))}</span>
      </div>
    `;
  }

  if (!foods.length) {
    const hasFilter =
      Boolean((vaultState.query || "").trim()) ||
      Boolean(vaultState.category && vaultState.category !== "all");
    const emptyKey = hasFilter ? "vault_no_matches" : "vault_empty";
    return `<div class="empty-state" role="status">${escapeHtml(t(lang, emptyKey))}</div>`;
  }

  const atwaterHint = t(lang, "atwater_warning");
  const quickLogLabel = t(lang, "vault_quick_log_btn");
  const editLabel = t(lang, "edit_btn");
  const busy = Boolean(uiState.busy);

  return foods
    .map((f, idx) => {
      const displayName = localizedFoodName(f, lang);
      const m100 = f.macros_per_100g || {};
      const kcalStr = formatNumber(round1(m100.kcal || 0), lang, 1);
      const macroStr = formatMacroShort(m100, lang, { includeSugars: true });
      const stateStr = localizePrepState(f.preparation_state, lang);
      const yieldStr = formatNumber(f.yield_factor || 1.0, lang, 2);

      return `
        <div class="food-list-item">
          <div>
            <div class="controls-row">
              ${renderFoodSourceIcon(f, lang)}
              <strong>${escapeHtml(displayName)}</strong>
              ${f.brand ? `<span class="pill">${escapeHtml(f.brand)}</span>` : ""}
              ${f.verified ? `<span class="pill good">${escapeHtml(t(lang, "verified_badge"))}</span>` : ""}
              ${f.has_override ? `<span class="pill">${escapeHtml(t(lang, "override_badge"))}</span>` : ""}
              ${
                f.atwater_warning
                  ? `<span class="pill warn" title="${escapeHtml(atwaterHint)}" aria-label="${escapeHtml(atwaterHint)}">⚠️</span>`
                  : ""
              }
            </div>
            <div class="meal-item-meta tabular">
              ${escapeHtml(kcalStr)} kcal · ${escapeHtml(macroStr)}
              · ${escapeHtml(stateStr)} (×${escapeHtml(yieldStr)})
            </div>
          </div>
          <div class="controls-row">
            <button
              type="button"
              class="success"
              data-vault-action="quick-log"
              data-idx="${idx}"
              data-mutation-btn
              aria-label="${escapeHtml(`${quickLogLabel}: ${displayName}`)}"
              ${busy ? "disabled" : ""}
            >${escapeHtml(quickLogLabel)}</button>
            <button
              type="button"
              class="secondary"
              data-vault-action="edit-override"
              data-idx="${idx}"
              aria-label="${escapeHtml(`${editLabel}: ${displayName}`)}"
            >${escapeHtml(editLabel)}</button>
          </div>
        </div>
      `;
    })
    .join("");
}

function renderSearchStatusHtml(vaultState, lang) {
  const foods = vaultState?.foods || [];
  const query = vaultState?.query || "";
  const loadingOnline = Boolean(vaultState?.loadingOnline);
  const loadingLocal = Boolean(vaultState?.loading) && foods.length > 0;
  if (loadingOnline || loadingLocal) {
    return `<div class="food-picker-status" role="status" aria-live="polite" style="margin-bottom: 6px;">
      <span class="food-picker-online-status">
        <span class="spinner" aria-hidden="true"></span>
        <span>${escapeHtml(t(lang, loadingOnline ? "picker_searching_online" : "vault_searching"))}</span>
      </span>
    </div>`;
  }
  const skippedExtText =
    (query || "").trim() && vaultState?.externalSkippedReason
      ? localizeVaultSkippedReason(vaultState.externalSkippedReason, lang)
      : "";
  if (skippedExtText) {
    return `<div class="hint-text" style="margin-bottom: 6px;">${escapeHtml(skippedExtText)}</div>`;
  }
  return "";
}

function renderPaginationHtml(vaultState, lang) {
  const foods = vaultState?.foods || [];
  const offset = Number(vaultState?.offset || 0);
  const limit = Math.max(1, Number(vaultState?.limit || 20));
  const totalCount = Number(vaultState?.totalCount ?? foods.length);
  if (totalCount <= 0) return "";
  const hasMore = Boolean(vaultState?.hasMore ?? offset + foods.length < totalCount);
  const totalPages = Math.max(1, Math.ceil(totalCount / limit));
  const currentPage = Math.floor(offset / limit) + 1;
  const startIdx = offset + 1;
  const endIdx = Math.min(totalCount, offset + foods.length);
  return `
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
          id="vault-prev-btn"
          data-vault-action="prev-page"
          ${offset <= 0 ? "disabled" : ""}
        >← ${escapeHtml(t(lang, "prev_page"))}</button>
        <span class="tabular">${escapeHtml(
          t(lang, "page_of", { page: currentPage, pages: totalPages })
        )}</span>
        <button
          type="button"
          class="secondary"
          id="vault-next-btn"
          data-vault-action="next-page"
          ${!hasMore && offset + foods.length >= totalCount ? "disabled" : ""}
        >${escapeHtml(t(lang, "next_page"))} →</button>
      </div>
    </div>
  `;
}

/**
 * Update Vault search status, food rows, pagination, and active category pill in place
 * so typing or clicking Search never tears down `#vault-search-input` or `#vault-search-btn`.
 */
export function patchVaultFoodsResults(container, vaultState, uiState = {}) {
  if (!container) return false;
  const listEl = container.querySelector("#vault-food-list");
  if (!listEl) return false;

  const lang = uiState?.language || "en";
  const foods = vaultState?.foods || [];
  const category = vaultState?.category || "all";
  const loadingOnline = Boolean(vaultState?.loadingOnline);

  const statusHost = container.querySelector("#vault-search-status");
  if (statusHost) {
    statusHost.innerHTML = renderSearchStatusHtml(vaultState, lang);
  }
  listEl.classList.toggle("is-refining", Boolean(loadingOnline && foods.length > 0));
  listEl.innerHTML = renderFoodRowsHtml(foods, vaultState, uiState, lang);

  const pagHost = container.querySelector("#vault-pagination-host");
  if (pagHost) {
    pagHost.innerHTML = renderPaginationHtml(vaultState, lang);
  }

  for (const btn of container.querySelectorAll('[data-vault-action="filter-cat"]')) {
    const isActive = (btn.getAttribute("data-cat") || "all") === category;
    btn.classList.toggle("active", isActive);
    btn.setAttribute("aria-pressed", isActive ? "true" : "false");
  }
  return true;
}

/**
 * Render the Food Vault view (sub-tab bar + Foods catalog, or Recipes host container).
 * Does not statically import recipes-subview.js so the Recipes bundle stays lazy-loaded.
 *
 * @returns {HTMLElement|null} The `#recipes-subview-host` element when `subTab === "recipes"`, else null.
 */
export function renderVaultView(
  container,
  vaultState,
  uiState,
  callbacks = {},
  opts = {}
) {
  if (!container) return null;

  const lang = uiState?.language || "en";
  const busy = Boolean(uiState?.busy);
  const subTab = vaultState?.subTab === "recipes" ? "recipes" : "foods";
  const signal = opts?.signal || null;
  const listenerOpts = signal ? { signal } : undefined;
  const subTabBarHtml = renderSubTabBarHtml(subTab, lang);

  const wireSubTabKeyboard = (ev) => {
    const tabBtn = ev.target?.closest?.('[role="tab"][data-vault-action="switch-subtab"]');
    if (!tabBtn || !container.contains(tabBtn)) return;
    const tabs = Array.from(
      container.querySelectorAll('[role="tab"][data-vault-action="switch-subtab"]')
    );
    if (!tabs.length) return;
    const curIdx = tabs.indexOf(tabBtn);
    let nextIdx = -1;
    if (ev.key === "ArrowRight") nextIdx = (curIdx + 1) % tabs.length;
    else if (ev.key === "ArrowLeft") nextIdx = (curIdx - 1 + tabs.length) % tabs.length;
    else if (ev.key === "Home") nextIdx = 0;
    else if (ev.key === "End") nextIdx = tabs.length - 1;
    if (nextIdx >= 0 && tabs[nextIdx]) {
      ev.preventDefault();
      tabs[nextIdx].focus();
      const targetSub = tabs[nextIdx].getAttribute("data-subtab") || "foods";
      callbacks.onSwitchVaultSubTab?.(targetSub, { focusTab: true });
    }
  };

  if (subTab === "recipes") {
    container.innerHTML = `
      ${subTabBarHtml}
      <div id="recipes-subview-host" role="tabpanel" aria-labelledby="vault-tab-recipes"></div>
    `;

    container.addEventListener(
      "click",
      (ev) => {
        const btn = ev.target?.closest?.('[data-vault-action="switch-subtab"]');
        if (!btn || !container.contains(btn)) return;
        callbacks.onSwitchVaultSubTab?.(btn.getAttribute("data-subtab") || "foods");
      },
      listenerOpts
    );
    container.addEventListener("keydown", wireSubTabKeyboard, listenerOpts);

    return container.querySelector("#recipes-subview-host");
  }

  const foods = vaultState.foods || [];
  const query = vaultState.query || "";
  const category = vaultState.category || "all";
  const showAddForm = Boolean(vaultState.showAddForm);
  const overrideFood = vaultState.overrideFood || null;
  const loadingOnline = Boolean(vaultState.loadingOnline);

  const getCurrentFoods = () => vaultState.foods || [];
  const getCurrentQuery = () => vaultState.query || "";
  const getCurrentCategory = () => vaultState.category || "all";
  const getCurrentOffset = () => Number(vaultState.offset || 0);
  const getCurrentLimit = () => Math.max(1, Number(vaultState.limit || 20));

  container.innerHTML = `
    ${subTabBarHtml}
    <div id="vault-tabpanel-foods" role="tabpanel" aria-labelledby="vault-tab-foods">
      <div class="quick-input-row" style="margin-bottom: 10px;">
        <label class="sr-only" for="vault-search-input">${escapeHtml(t(lang, "vault_search_placeholder"))}</label>
        <input
          type="search"
          id="vault-search-input"
          value="${escapeHtml(query)}"
          placeholder="${escapeHtml(t(lang, "vault_search_placeholder"))}"
          aria-label="${escapeHtml(t(lang, "vault_search_placeholder"))}"
          autocomplete="off"
        />
        <button type="button" id="vault-search-btn" data-vault-action="search-local">${escapeHtml(t(lang, "search_btn"))}</button>
        <button type="button" class="secondary" id="vault-barcode-btn" data-vault-action="open-barcode">📷 ${escapeHtml(t(lang, "barcode_btn"))}</button>
      </div>

      <div id="vault-search-status">${renderSearchStatusHtml(vaultState, lang)}</div>

      <div class="controls-row" role="group" aria-label="${escapeHtml(t(lang, "category_label"))}" style="margin-bottom: 10px;">
        ${VAULT_FILTER_CATEGORIES.map(
          (cat) => `
            <button
              type="button"
              class="chip-btn ${category === cat ? "active" : ""}"
              aria-pressed="${category === cat ? "true" : "false"}"
              data-vault-action="filter-cat"
              data-cat="${escapeHtml(cat)}"
            >${escapeHtml(localizeCategory(cat, lang))}</button>
          `
        ).join("")}
      </div>

      <div class="controls-row" style="margin-bottom: 12px;">
        <button
          type="button"
          class="secondary"
          id="toggle-add-food-btn"
          aria-expanded="${showAddForm ? "true" : "false"}"
          data-vault-action="toggle-add-form"
        >${escapeHtml(t(lang, "add_food_btn"))}</button>
      </div>

      ${showAddForm ? renderAddFoodFormHtml(lang, busy) : ""}
      ${overrideFood ? renderOverrideFoodFormHtml(overrideFood, lang, busy) : ""}

      <div id="vault-food-list"${loadingOnline && foods.length > 0 ? ' class="is-refining"' : ""}>
        ${renderFoodRowsHtml(foods, vaultState, uiState, lang)}
      </div>

      <div id="vault-pagination-host">${renderPaginationHtml(vaultState, lang)}</div>
    </div>
  `;

  let searchDebounce = null;
  const clearSearchDebounce = () => {
    if (searchDebounce !== null) {
      clearTimeout(searchDebounce);
      searchDebounce = null;
    }
  };
  if (signal) {
    signal.addEventListener("abort", clearSearchDebounce, { once: true });
  }

  const triggerSearch = () => {
    clearSearchDebounce();
    const q = (container.querySelector("#vault-search-input")?.value || "").trim();
    callbacks.onSearchVault?.(q, getCurrentCategory(), 0, {
      autoExternal: Boolean(q),
    });
  };

  const submitNewFood = () => {
    const errEl = container.querySelector("#new-food-error");
    const nameInput = container.querySelector("#new-food-name");
    const name = (nameInput?.value || "").trim();
    if (!name) {
      showInlineError(errEl, t(lang, "validation_required"));
      nameInput?.focus();
      return;
    }

    const kcal = Number(container.querySelector("#new-food-kcal")?.value ?? 0);
    const protein = Number(container.querySelector("#new-food-p")?.value ?? 0);
    const carbs = Number(container.querySelector("#new-food-c")?.value ?? 0);
    const fat = Number(container.querySelector("#new-food-f")?.value ?? 0);
    const fiber = Number(container.querySelector("#new-food-fib")?.value ?? 0);
    const yieldFactor = Number(container.querySelector("#new-food-yield")?.value ?? 1.0);

    if (
      ![kcal, protein, carbs, fat, fiber].every((n) => Number.isFinite(n) && n >= 0)
    ) {
      showInlineError(errEl, t(lang, "validation_non_negative_number"));
      return;
    }

    const sugarsRes = parseOptionalSugars(
      container.querySelector("#new-food-sugars")?.value,
      carbs,
      lang
    );
    if (sugarsRes.error) {
      showInlineError(errEl, sugarsRes.error);
      container.querySelector("#new-food-sugars")?.focus();
      return;
    }

    if (!Number.isFinite(yieldFactor) || yieldFactor <= 0) {
      showInlineError(errEl, t(lang, "validation_positive_number"));
      container.querySelector("#new-food-yield")?.focus();
      return;
    }

    showInlineError(errEl, "");
    callbacks.onSaveFood?.({
      name,
      brand: (container.querySelector("#new-food-brand")?.value || "").trim() || null,
      category: container.querySelector("#new-food-category")?.value || "other",
      preparation_state:
        container.querySelector("#new-food-state")?.value || "ready_to_eat",
      kcal_per_100g: kcal,
      protein_g_per_100g: protein,
      carbs_g_per_100g: carbs,
      fat_g_per_100g: fat,
      fiber_g_per_100g: fiber,
      ...(sugarsRes.value !== null ? { sugars_g_per_100g: sugarsRes.value } : {}),
      yield_factor: yieldFactor,
      verified: true,
      scope: "global",
    });
  };

  const submitOverrideFood = () => {
    if (!overrideFood) return;
    const errEl = container.querySelector("#ovr-food-error");
    const kcal = Number(container.querySelector("#ovr-kcal")?.value ?? 0);
    const protein = Number(container.querySelector("#ovr-p")?.value ?? 0);
    const carbs = Number(container.querySelector("#ovr-c")?.value ?? 0);
    const fat = Number(container.querySelector("#ovr-f")?.value ?? 0);
    const fiber = Number(container.querySelector("#ovr-fib")?.value ?? 0);
    const yieldFactor = Number(container.querySelector("#ovr-yield")?.value ?? 1.0);

    if (
      ![kcal, protein, carbs, fat, fiber].every((n) => Number.isFinite(n) && n >= 0)
    ) {
      showInlineError(errEl, t(lang, "validation_non_negative_number"));
      return;
    }

    const sugarsRes = parseOptionalSugars(
      container.querySelector("#ovr-sugars")?.value,
      carbs,
      lang
    );
    if (sugarsRes.error) {
      showInlineError(errEl, sugarsRes.error);
      container.querySelector("#ovr-sugars")?.focus();
      return;
    }

    if (!Number.isFinite(yieldFactor) || yieldFactor <= 0) {
      showInlineError(errEl, t(lang, "validation_positive_number"));
      container.querySelector("#ovr-yield")?.focus();
      return;
    }

    const portionsRes = parseCustomPortions(
      container.querySelector("#ovr-portion")?.value
    );
    if (portionsRes.error) {
      showInlineError(errEl, t(lang, "validation_portion_format"));
      container.querySelector("#ovr-portion")?.focus();
      return;
    }

    showInlineError(errEl, "");
    callbacks.onSaveFood?.({
      food_id: overrideFood.food_id,
      name: overrideFood.name,
      preferred_alias:
        (container.querySelector("#ovr-alias")?.value || "").trim() || null,
      kcal_per_100g: kcal,
      protein_g_per_100g: protein,
      carbs_g_per_100g: carbs,
      fat_g_per_100g: fat,
      fiber_g_per_100g: fiber,
      ...(sugarsRes.value !== null ? { sugars_g_per_100g: sugarsRes.value } : {}),
      yield_factor: yieldFactor,
      custom_portions: portionsRes.portions,
      scope: "person",
    });
  };

  container.addEventListener(
    "click",
    (ev) => {
      const actionEl = ev.target?.closest?.("[data-vault-action]");
      if (!actionEl || !container.contains(actionEl)) return;
      const action = actionEl.getAttribute("data-vault-action");

      if (action === "switch-subtab") {
        callbacks.onSwitchVaultSubTab?.(actionEl.getAttribute("data-subtab") || "foods");
      } else if (action === "search-local") {
        triggerSearch();
      } else if (action === "open-barcode") {
        callbacks.onOpenBarcode?.();
      } else if (action === "filter-cat") {
        clearSearchDebounce();
        const cat = actionEl.getAttribute("data-cat") || "all";
        const q = (container.querySelector("#vault-search-input")?.value || "").trim();
        callbacks.onSearchVault?.(q, cat, 0, {
          autoExternal: Boolean(q) && cat === "all",
        });
      } else if (action === "toggle-add-form") {
        callbacks.onToggleAddForm?.();
      } else if (action === "save-new-food") {
        submitNewFood();
      } else if (action === "edit-override") {
        const idx = Number(actionEl.getAttribute("data-idx"));
        callbacks.onSelectOverrideFood?.(getCurrentFoods()[idx] || null);
      } else if (action === "close-override") {
        callbacks.onSelectOverrideFood?.(null);
      } else if (action === "save-override") {
        submitOverrideFood();
      } else if (action === "quick-log") {
        const idx = Number(actionEl.getAttribute("data-idx"));
        const food = getCurrentFoods()[idx] || null;
        if (food) callbacks.onQuickLogFood?.(food);
      } else if (action === "prev-page") {
        const curLimit = getCurrentLimit();
        callbacks.onSearchVault?.(
          getCurrentQuery(),
          getCurrentCategory(),
          Math.max(0, getCurrentOffset() - curLimit),
          {
            includeExternal: false,
          }
        );
      } else if (action === "next-page") {
        callbacks.onSearchVault?.(
          getCurrentQuery(),
          getCurrentCategory(),
          getCurrentOffset() + getCurrentLimit(),
          {
            includeExternal: false,
          }
        );
      }
    },
    listenerOpts
  );

  container.addEventListener(
    "input",
    (ev) => {
      const target = ev.target;
      if (target?.id !== "vault-search-input") return;
      const val = String(target.value || "");
      clearSearchDebounce();
      const trimmed = val.trim();
      const curCat = getCurrentCategory();
      if (!trimmed) {
        callbacks.onSearchVault?.("", curCat, 0, { autoExternal: false });
        return;
      }
      if (trimmed.length >= 2) {
        searchDebounce = setTimeout(() => {
          searchDebounce = null;
          callbacks.onSearchVault?.(trimmed, getCurrentCategory(), 0, {
            autoExternal: true,
          });
        }, 280);
      }
    },
    listenerOpts
  );

  container.addEventListener(
    "keydown",
    (ev) => {
      wireSubTabKeyboard(ev);
      if (ev.key !== "Enter") return;

      const target = ev.target;
      if (target?.id === "vault-search-input") {
        ev.preventDefault();
        triggerSearch();
      } else if (
        target?.tagName === "INPUT" &&
        target.closest?.("#vault-add-food-form")
      ) {
        ev.preventDefault();
        submitNewFood();
      } else if (
        target?.tagName === "INPUT" &&
        target.closest?.("#vault-override-food-form")
      ) {
        ev.preventDefault();
        submitOverrideFood();
      }
    },
    listenerOpts
  );

  return null;
}
