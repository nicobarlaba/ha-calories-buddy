/** Plan View: Menu | Workouts sub-tabs, 7-day strip, Generate Plan, Suggest Meal, Recipe & Overwrite modals */
import { t } from "../i18n/index.js";
import {
  escapeHtml,
  formatDayPill,
  formatMacroShort,
  formatNumber,
  isRecipeItem,
  pickDefaultSlotForNow,
  renderRecipeBadge,
  round1,
  wireTwoTapConfirm,
} from "../utils.js";

const _containerAbortMap = new WeakMap();

function localizePrepState(state, lang) {
  switch (state) {
    case "raw":
      return t(lang, "state_raw");
    case "cooked":
      return t(lang, "state_cooked");
    case "ready_to_eat":
      return t(lang, "state_ready_to_eat");
    case "unspecified":
      return t(lang, "state_unspecified");
    default:
      return String(state || t(lang, "state_unspecified"));
  }
}

function localizeBudgetModeUsed(mode, lang) {
  switch (mode) {
    case "slot_standard":
      return t(lang, "budget_used_slot_standard");
    case "remaining_last_slot":
      return t(lang, "budget_used_remaining_last_slot");
    case "remaining_full":
      return t(lang, "budget_used_remaining_full");
    case "remaining_shared":
      return t(lang, "budget_used_remaining_shared");
    case "over_budget_light":
      return t(lang, "budget_used_over_budget_light");
    case "auto":
      return t(lang, "budget_mode_auto");
    case "remaining":
      return t(lang, "budget_mode_remaining");
    case "slot":
      return t(lang, "budget_mode_slot");
    default:
      return String(mode || "");
  }
}

function getPreParsedIngredients(item) {
  if (!item) return [];
  if (Array.isArray(item._parsedIngredients)) return item._parsedIngredients;
  if (Array.isArray(item.ingredients)) return item.ingredients;
  return [];
}

function getPreParsedRecipe(item) {
  if (!item) return { prep_minutes: 20, steps: [], tips: "" };
  if (item._parsedRecipe && typeof item._parsedRecipe === "object") {
    return item._parsedRecipe;
  }
  return {
    prep_minutes: Number(item.prep_minutes || 20),
    steps: Array.isArray(item.steps) ? item.steps : [],
    tips: typeof item.tips === "string" ? item.tips : "",
  };
}

function groupIngredientsByCourse(ingredients, lang = "en") {
  const list = Array.isArray(ingredients) ? ingredients : [];
  const hasCourse = list.some((ing) => Boolean(ing?.course));
  if (!hasCourse) return null;
  const fallbackCourse = t(lang, "plan_course_other");
  const groups = [];
  const byCourse = new Map();
  for (const ing of list) {
    const label = String(ing?.course || "").trim() || fallbackCourse;
    if (!byCourse.has(label)) {
      const bucket = [];
      byCourse.set(label, bucket);
      groups.push([label, bucket]);
    }
    byCourse.get(label).push(ing);
  }
  return groups;
}

function formatCompactIngLabel(ing, lang = "en") {
  const name = String(ing?.name || "");
  const st = ing?.preparation_state;
  let stateHint = "";
  if (st === "raw" || st === "cooked") {
    const lbl = localizePrepState(st, lang).toLowerCase();
    if (lbl && !name.toLowerCase().includes(lbl)) {
      stateHint = ` (${lbl})`;
    }
  }
  const badge = isRecipeItem(ing) ? ` ${renderRecipeBadge(lang)}` : "";
  const gramsStr = formatNumber(round1(ing?.grams), lang, 1);
  return `${escapeHtml(name + stateHint)}${badge} ${escapeHtml(gramsStr)}g`;
}

function renderCompactIngredientsHtml(ingredients, lang = "en") {
  const list = Array.isArray(ingredients) ? ingredients : [];
  const groups = groupIngredientsByCourse(list, lang);
  if (!groups) {
    return list.map((i) => formatCompactIngLabel(i, lang)).join(" · ");
  }
  return groups
    .map(
      ([course, ings]) =>
        `<div class="course-line"><span class="course-tag">${escapeHtml(course)}</span> ${ings
          .map((i) => formatCompactIngLabel(i, lang))
          .join(" · ")}</div>`
    )
    .join("");
}

/** Render accessible Plan sub-tab bar (Menu | Workouts). */
export function renderPlanSubtabBar(lang = "en", subTab = "menu") {
  const active = subTab === "workouts" ? "workouts" : "menu";
  return `
    <div class="subtab-bar" role="tablist" aria-label="${escapeHtml(t(lang, "tab_plan"))}">
      <button
        type="button"
        role="tab"
        id="plan-subtab-menu"
        class="subtab-btn plan-subtab-btn ${active === "menu" ? "active" : ""}"
        aria-selected="${active === "menu" ? "true" : "false"}"
        aria-controls="plan-subtab-panel"
        tabindex="${active === "menu" ? "0" : "-1"}"
        data-subtab="menu"
      >🍽️ ${escapeHtml(t(lang, "plan_subtab_menu"))}</button>
      <button
        type="button"
        role="tab"
        id="plan-subtab-workouts"
        class="subtab-btn plan-subtab-btn ${active === "workouts" ? "active" : ""}"
        aria-selected="${active === "workouts" ? "true" : "false"}"
        aria-controls="plan-subtab-panel"
        tabindex="${active === "workouts" ? "0" : "-1"}"
        data-subtab="workouts"
      >🏋️ ${escapeHtml(t(lang, "plan_subtab_workouts"))}</button>
    </div>
  `;
}

/** Populate an accessible modal handle (from components/modal.js) with recipe & scaled ingredients. */
export function renderRecipeModal(modal, item, lang = "en") {
  if (!modal?.bodyEl || !item) return;
  const ingredients = getPreParsedIngredients(item);
  const recipe = getPreParsedRecipe(item);
  const macrosLine = formatMacroShort(item.macros, lang, { includeSugars: true });
  const prepMinutes = Number(recipe.prep_minutes || item.prep_minutes || 20);
  const kcal = Math.round(Number(item.macros?.kcal || 0));

  modal.bodyEl.innerHTML = `
    <div class="pills">
      <span class="pill tabular">⏱️ ${escapeHtml(formatNumber(prepMinutes, lang, 0))} min</span>
      <span class="pill tabular">${escapeHtml(formatNumber(kcal, lang, 0))} kcal</span>
      ${macrosLine ? `<span class="pill tabular">${escapeHtml(macrosLine)}</span>` : ""}
    </div>

    <h3 class="section-title">${escapeHtml(t(lang, "ingredients_title"))}</h3>
    <div>
      ${ingredients
        .map((ing) => {
          const gramsStr = formatNumber(round1(ing.grams), lang, 1);
          const stateLabel = localizePrepState(ing.preparation_state, lang);
          return `
            <div class="meal-item-row">
              <span>${ing.course ? `<span class="course-tag">${escapeHtml(ing.course)}</span> ` : ""}<strong>${escapeHtml(ing.name)}</strong>${ing.brand ? ` <span class="pill">${escapeHtml(ing.brand)}</span>` : ""}${isRecipeItem(ing) ? ` ${renderRecipeBadge(lang)}` : ""}</span>
              <span class="tabular"><strong>${escapeHtml(gramsStr)} g</strong> (${escapeHtml(stateLabel)})</span>
            </div>
          `;
        })
        .join("")}
    </div>

    ${
      (recipe.steps || []).length
        ? `<h3 class="section-title">${escapeHtml(t(lang, "recipe_steps_title"))}</h3>
           <ol style="padding-left: 20px; margin: 4px 0; font-size: 0.86rem;">
             ${recipe.steps.map((st) => `<li style="margin-bottom: 4px;">${escapeHtml(st)}</li>`).join("")}
           </ol>`
        : ""
    }
    ${recipe.tips ? `<div class="hint-text">💡 ${escapeHtml(recipe.tips)}</div>` : ""}
  `;

  if (modal.footerEl) {
    modal.footerEl.innerHTML = `
      <button type="button" class="secondary" id="plan-recipe-modal-close">${escapeHtml(t(lang, "close_btn"))}</button>
    `;
    modal.footerEl
      .querySelector("#plan-recipe-modal-close")
      ?.addEventListener("click", () => modal.close());
  }
}

/** Populate an accessible modal handle confirming overwrite of an active meal plan. */
export function renderOverwriteConfirmModal(modal, lang = "en", onConfirm = null) {
  if (!modal?.bodyEl) return;
  modal.bodyEl.innerHTML = `
    <p style="margin: 0; font-size: 0.9rem; line-height: 1.45;">
      ${escapeHtml(t(lang, "plan_overwrite_body"))}
    </p>
  `;
  if (modal.footerEl) {
    modal.footerEl.innerHTML = `
      <button type="button" class="secondary" id="plan-overwrite-cancel-btn">${escapeHtml(t(lang, "cancel_btn"))}</button>
      <button type="button" class="danger" id="plan-overwrite-confirm-btn" data-mutation-btn>${escapeHtml(t(lang, "plan_overwrite_confirm_btn"))}</button>
    `;
    modal.footerEl
      .querySelector("#plan-overwrite-cancel-btn")
      ?.addEventListener("click", () => modal.close());
    modal.footerEl
      .querySelector("#plan-overwrite-confirm-btn")
      ?.addEventListener("click", () => {
        onConfirm?.();
        modal.close();
      });
  }
}

function setInlineError(container, selector, message) {
  const el = container.querySelector(selector);
  if (!el) return;
  if (message) {
    el.textContent = message;
    el.hidden = false;
  } else {
    el.textContent = "";
    el.hidden = true;
  }
}

export function renderPlanView(
  container,
  planState,
  dashboard,
  uiState,
  callbacks = {},
  opts = {}
) {
  if (!container) return;

  const isOptsBag =
    opts &&
    typeof opts === "object" &&
    ("signal" in opts || "includeSubtabs" in opts);
  const includeSubtabs = isOptsBag ? opts.includeSubtabs !== false : true;
  let signal = isOptsBag ? opts.signal || null : null;

  if (!signal) {
    const prevAbort = _containerAbortMap.get(container);
    if (prevAbort) prevAbort.abort();
    const localAbort = new AbortController();
    _containerAbortMap.set(container, localAbort);
    signal = localAbort.signal;
  }

  const lang = uiState?.language || "en";
  const busy = Boolean(uiState?.busy);
  const subTab = planState?.subTab === "workouts" ? "workouts" : "menu";
  const subTabHeader = includeSubtabs ? renderPlanSubtabBar(lang, subTab) : "";

  if (includeSubtabs && subTab === "workouts") {
    container.innerHTML = `${subTabHeader}<div id="plan-subtab-panel" role="tabpanel" aria-labelledby="plan-subtab-workouts"></div>`;
    container.addEventListener(
      "click",
      (ev) => {
        const tabBtn = ev.target?.closest?.(".plan-subtab-btn");
        if (tabBtn) {
          callbacks.onSwitchPlanSubTab?.(tabBtn.getAttribute("data-subtab"));
        }
      },
      { signal }
    );
    return;
  }

  const llmEnabled = Boolean(dashboard?.llm_enabled);
  const slots = dashboard?.person?.meal_slots || [
    { name: "Breakfast" },
    { name: "Lunch" },
    { name: "Snack" },
    { name: "Dinner" },
  ];
  const defaultSuggestSlot = pickDefaultSlotForNow(slots);
  const plan = planState?.plan || null;
  const days = plan?.days || [];
  const selectedDate = planState?.selectedDate || days[0]?.plan_date || dashboard?.date;
  const activeDay = days.find((d) => d.plan_date === selectedDate) || days[0] || null;
  const suggestions = planState?.suggestions || [];
  const suggestMeta = planState?.suggestMeta || null;
  const genDraft = planState?.generateDraft || {
    days: 7,
    meal_prep_mode: false,
    notes: "",
  };
  const sugDraft = planState?.suggestDraft || {
    meal_slot: "",
    max_cook_minutes: 25,
    budget_mode: planState?.suggestBudgetMode || "auto",
    hint: "",
  };
  const budgetModeVal = sugDraft.budget_mode || planState?.suggestBudgetMode || "auto";
  const selectedSugSlot = sugDraft.meal_slot || defaultSuggestSlot;
  const sugTarget = suggestMeta?.target_macros || suggestions[0]?.target_macros || null;
  const sugModeUsed = suggestMeta?.budget_mode_used || suggestions[0]?.budget_mode || "auto";
  const sugSlotLabel = suggestMeta?.meal_slot || suggestions[0]?.meal_slot || "";
  const feedbackByTitle = planState?.feedbackByTitle || {};
  const feedbackIdsByTitle = planState?.feedbackIdsByTitle || {};
  const genErr = planState?.errors?.generate || "";
  const sugErr = planState?.errors?.suggest || "";

  container.innerHTML = `
    ${subTabHeader}
    <div class="controls-row" style="margin-bottom: 10px;">
      <button type="button" id="toggle-gen-plan-btn" ${llmEnabled ? "data-mutation-btn" : ""} ${!llmEnabled || busy ? "disabled" : ""}>📅 ${escapeHtml(t(lang, "generate_plan_btn"))}</button>
      <button type="button" class="secondary" id="toggle-suggest-btn" ${llmEnabled ? "data-mutation-btn" : ""} ${!llmEnabled || busy ? "disabled" : ""}>🍳 ${escapeHtml(t(lang, "suggest_meal_btn"))}</button>
      ${
        activeDay
          ? `<button type="button" class="secondary" id="plan-rebalance-btn" data-mutation-btn ${busy ? "disabled" : ""}>⚖️ ${escapeHtml(t(lang, "rebalance_today_btn"))}</button>
             <button type="button" class="secondary" id="plan-smooth-btn" data-mutation-btn ${busy ? "disabled" : ""}>📆 ${escapeHtml(t(lang, "smooth_multiday_btn"))}</button>`
          : ""
      }
    </div>

    ${!llmEnabled ? `<div class="hint-text" style="margin-bottom: 8px;">${escapeHtml(t(lang, "llm_disabled_hint"))}</div>` : ""}

    ${
      planState?.showGenerateForm
        ? `
      <div class="meal-card" id="plan-generate-form" style="margin-bottom: 12px;">
        <div class="form-grid">
          <div class="form-field">
            <label for="gen-days">${escapeHtml(t(lang, "plan_days_label"))}</label>
            <input type="number" min="1" max="7" id="gen-days" value="${escapeHtml(String(genDraft.days ?? 7))}" />
          </div>
          <div class="form-field" style="justify-content: flex-end;">
            <label for="gen-meal-prep" style="display:flex;align-items:center;gap:6px;">
              <input type="checkbox" id="gen-meal-prep" ${genDraft.meal_prep_mode ? "checked" : ""} />
              <span>${escapeHtml(t(lang, "meal_prep_label"))}</span>
            </label>
          </div>
          <div class="form-field full">
            <label for="gen-notes">${escapeHtml(t(lang, "plan_notes_label"))}</label>
            <input type="text" id="gen-notes" value="${escapeHtml(genDraft.notes || "")}" placeholder="${escapeHtml(t(lang, "swap_instruction_placeholder"))}" />
          </div>
        </div>
        <div id="gen-plan-error" class="inline-error" role="alert" ${genErr ? "" : "hidden"}>${escapeHtml(genErr)}</div>
        <div class="meal-actions">
          <button type="button" class="success" id="submit-gen-plan-btn" data-mutation-btn ${busy ? "disabled" : ""}>${escapeHtml(t(lang, "generate_now_btn"))}</button>
          <button type="button" class="secondary" id="cancel-gen-plan-btn">${escapeHtml(t(lang, "cancel_btn"))}</button>
        </div>
      </div>
    `
        : ""
    }

    ${
      planState?.showSuggestForm
        ? `
      <div class="meal-card" id="plan-suggest-form" style="margin-bottom: 12px;">
        <div class="form-grid">
          <div class="form-field">
            <label for="sug-slot">${escapeHtml(t(lang, "meal_slot_label"))}</label>
            <select id="sug-slot">
              ${slots
                .map(
                  (s) =>
                    `<option value="${escapeHtml(s.name)}" ${s.name === selectedSugSlot ? "selected" : ""}>${escapeHtml(s.name)}</option>`
                )
                .join("")}
            </select>
          </div>
          <div class="form-field">
            <label for="sug-max-min">${escapeHtml(t(lang, "max_time_label"))}</label>
            <input type="number" min="5" max="120" step="5" id="sug-max-min" value="${escapeHtml(String(sugDraft.max_cook_minutes ?? 25))}" />
          </div>
          <div class="form-field full">
            <label for="sug-budget-mode">${escapeHtml(t(lang, "budget_mode_label"))}</label>
            <select id="sug-budget-mode">
              <option value="auto" ${budgetModeVal === "auto" ? "selected" : ""}>${escapeHtml(t(lang, "budget_mode_auto"))}</option>
              <option value="remaining" ${budgetModeVal === "remaining" ? "selected" : ""}>${escapeHtml(t(lang, "budget_mode_remaining"))}</option>
              <option value="slot" ${budgetModeVal === "slot" ? "selected" : ""}>${escapeHtml(t(lang, "budget_mode_slot"))}</option>
            </select>
          </div>
          <div class="form-field full">
            <label for="sug-hint">${escapeHtml(t(lang, "plan_notes_label"))}</label>
            <input type="text" id="sug-hint" value="${escapeHtml(sugDraft.hint || "")}" placeholder="${escapeHtml(t(lang, "suggest_hint_placeholder"))}" />
          </div>
        </div>
        <div id="sug-meal-error" class="inline-error" role="alert" ${sugErr ? "" : "hidden"}>${escapeHtml(sugErr)}</div>
        <div class="meal-actions">
          <button type="button" class="success" id="submit-suggest-btn" data-mutation-btn ${busy ? "disabled" : ""}>${escapeHtml(t(lang, "suggest_meal_btn"))}</button>
          <button type="button" class="secondary" id="cancel-suggest-btn">${escapeHtml(t(lang, "cancel_btn"))}</button>
        </div>
      </div>
    `
        : ""
    }

    ${
      suggestions.length
        ? `<div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;margin:14px 0 8px;">
             <h3 class="section-title" style="margin:0;">🍳 ${escapeHtml(
               t(lang, "suggest_options_banner", {
                 count: suggestions.length,
                 slot: sugSlotLabel || t(lang, "meal_slot_label"),
               })
             )}</h3>
             <button type="button" class="chip-btn" id="plan-dismiss-suggestions-btn" aria-label="${escapeHtml(t(lang, "plan_dismiss_suggestions_btn"))}">✕ ${escapeHtml(t(lang, "plan_dismiss_suggestions_btn"))}</button>
           </div>
           ${
             sugTarget
               ? `<div class="suggest-banner">
                    <span class="tabular">🎯 ${escapeHtml(t(lang, "target"))}: <strong>${escapeHtml(formatNumber(Math.round(sugTarget.kcal || 0), lang, 0))} kcal</strong> (${escapeHtml(formatMacroShort(sugTarget, lang, { includeSugars: false }))})</span>
                    <span class="pill">${escapeHtml(localizeBudgetModeUsed(sugModeUsed, lang))}</span>
                  </div>`
               : ""
           }
           ${suggestions
             .map((sug, idx) => {
               const sugIngs = getPreParsedIngredients(sug);
               const sugMacros = formatMacroShort(sug.macros, lang, { includeSugars: true });
               return `
                 <div class="meal-card planned">
                   <div class="meal-header">
                     <span>
                       ${escapeHtml(sug.title)}
                       <span class="pill tabular">⏱️ ${escapeHtml(formatNumber(sug.prep_minutes || 20, lang, 0))} ${escapeHtml(t(lang, "minutes_short"))}</span>
                       ${sug.macro_fit_warning ? `<span class="pill warn">⚠️ ${escapeHtml(t(lang, "fit_warning_badge"))}</span>` : ""}
                     </span>
                     <span class="tabular">${escapeHtml(formatNumber(Math.round(sug.macros?.kcal || 0), lang, 0))} kcal</span>
                   </div>
                   <div class="meal-item-meta tabular">
                     ${escapeHtml(sugMacros)}
                   </div>
                   <div class="meal-item-meta" style="margin-top:4px;">
                     ${renderCompactIngredientsHtml(sugIngs, lang)}
                   </div>
                   <div class="meal-actions">
                     <button type="button" class="secondary view-sug-recipe-btn" data-idx="${idx}">${escapeHtml(t(lang, "recipe_btn"))}</button>
                     <button type="button" class="success log-sug-btn" data-mutation-btn data-idx="${idx}" ${busy ? "disabled" : ""}>${escapeHtml(t(lang, "log_as_eaten_btn"))}</button>
                     <button type="button" class="secondary dismiss-sug-btn" data-idx="${idx}" aria-label="${escapeHtml(t(lang, "plan_dismiss_suggestions_btn"))} ${escapeHtml(sug.title)}">${escapeHtml(t(lang, "plan_dismiss_suggestions_btn"))}</button>
                   </div>
                 </div>
               `;
             })
             .join("")}`
        : ""
    }

    ${
      days.length
        ? `
      <div class="day-strip">
        ${days
          .map((d) => {
            const isSelectedDay = d.plan_date === activeDay?.plan_date;
            return `
              <button
                type="button"
                class="day-pill ${isSelectedDay ? "active" : ""}"
                data-date="${escapeHtml(d.plan_date)}"
                aria-pressed="${isSelectedDay ? "true" : "false"}"
              >
                <div><strong>${escapeHtml(formatDayPill(d.plan_date, lang))}</strong></div>
                <div class="tabular">${escapeHtml(formatNumber(Math.round(d.target_macros?.kcal || 0), lang, 0))} kcal</div>
              </button>
            `;
          })
          .join("")}
      </div>
      ${
        activeDay
          ? `
        <div class="pills">
          <span class="pill tabular">🎯 ${escapeHtml(formatNumber(Math.round(activeDay.target_macros?.kcal || 0), lang, 0))} kcal · ${escapeHtml(formatMacroShort(activeDay.target_macros, lang, { includeSugars: false }))}</span>
        </div>
        ${(activeDay.items || [])
          .map((item, idx) => {
            const ings = getPreParsedIngredients(item);
            const isConsumed = item.status === "consumed";
            const isCovered = item.status === "planned" && Boolean(item.covered_by_log);
            const isInactive = isConsumed || isCovered;
            const isSwapping = planState?.swappingItemId === item.plan_item_id;
            const normTitle = String(item.title || "").trim().toLowerCase();
            const dishRating = feedbackByTitle[normTitle] || null;
            const dishFeedbackId = feedbackIdsByTitle[normTitle] || "";
            const statusIcon = isConsumed ? "✅" : isCovered ? "🔄" : "📋";
            const statusBadge = isConsumed
              ? `<span class="pill good">${escapeHtml(t(lang, "consumed_badge"))}</span>`
              : isCovered
                ? `<span class="pill">${escapeHtml(t(lang, "replaced_by_log_badge"))}</span>`
                : "";
            const macroSummary = formatMacroShort(item.macros, lang, { includeSugars: true });
            const safeItemId = escapeHtml(item.plan_item_id);
            return `
              <div class="meal-card ${isCovered ? "covered" : isConsumed ? "" : "planned"}">
                <div class="meal-header">
                  <span>
                    ${statusIcon} [${escapeHtml(item.meal_slot)}] ${escapeHtml(item.title)}
                    ${statusBadge}
                    ${item.macro_fit_warning ? `<span class="pill warn">⚠️ ${escapeHtml(t(lang, "fit_warning_badge"))}</span>` : ""}
                  </span>
                  <span class="tabular">${escapeHtml(formatNumber(Math.round(item.macros?.kcal || 0), lang, 0))} kcal</span>
                </div>
                <div class="meal-item-meta tabular">
                  ⏱️ ${escapeHtml(formatNumber(item.prep_minutes || 20, lang, 0))} ${escapeHtml(t(lang, "minutes_short"))} · ${escapeHtml(macroSummary)}
                </div>
                <div class="meal-item-meta" style="margin-top:4px;">
                  ${renderCompactIngredientsHtml(ings, lang)}
                </div>
                ${
                  isSwapping
                    ? `
                  <div class="quick-input-row" style="margin-top:8px;">
                    <label class="sr-only" for="swap-instr-${safeItemId}">${escapeHtml(t(lang, "swap_instruction_placeholder"))}</label>
                    <input type="text" class="plan-swap-input" id="swap-instr-${safeItemId}" data-id="${safeItemId}" placeholder="${escapeHtml(t(lang, "swap_instruction_placeholder"))}" />
                    <button type="button" class="success confirm-swap-btn" data-mutation-btn data-id="${safeItemId}" ${busy ? "disabled" : ""}>${escapeHtml(t(lang, "swap_btn"))}</button>
                    <button type="button" class="secondary cancel-swap-btn">${escapeHtml(t(lang, "cancel_btn"))}</button>
                  </div>
                `
                    : `
                  <div class="meal-actions">
                    <button type="button" class="secondary view-plan-recipe-btn" data-idx="${idx}">${escapeHtml(t(lang, "recipe_btn"))}</button>
                    ${
                      !isInactive
                        ? `<button type="button" class="success promote-plan-btn" data-mutation-btn data-id="${safeItemId}" data-scale="1.0" ${busy ? "disabled" : ""}>${escapeHtml(t(lang, "log_as_eaten_btn"))}</button>
                           <button type="button" class="secondary promote-plan-btn" data-mutation-btn data-id="${safeItemId}" data-scale="0.75" aria-label="${escapeHtml(t(lang, "log_as_eaten_btn"))} 0.75×" ${busy ? "disabled" : ""}>0.75×</button>
                           <button type="button" class="secondary promote-plan-btn" data-mutation-btn data-id="${safeItemId}" data-scale="1.25" aria-label="${escapeHtml(t(lang, "log_as_eaten_btn"))} 1.25×" ${busy ? "disabled" : ""}>1.25×</button>`
                        : ""
                    }
                    ${
                      !isInactive && llmEnabled
                        ? `<button type="button" class="secondary start-swap-btn" data-mutation-btn data-id="${safeItemId}" ${busy ? "disabled" : ""}>${escapeHtml(t(lang, "swap_btn"))}</button>`
                        : ""
                    }
                    <button
                      type="button"
                      class="chip-btn fb-btn ${dishRating === "like" ? "active" : ""}"
                      data-mutation-btn
                      data-title="${escapeHtml(item.title)}"
                      data-rating="like"
                      data-active="${dishRating === "like" ? "1" : "0"}"
                      data-feedback-id="${escapeHtml(dishFeedbackId)}"
                      aria-label="${escapeHtml(t(lang, "feedback_rating_like"))}: ${escapeHtml(item.title)}"
                      aria-pressed="${dishRating === "like" ? "true" : "false"}"
                      title="${escapeHtml(t(lang, "feedback_rating_like"))}"
                      ${busy ? "disabled" : ""}
                    >👍</button>
                    <button
                      type="button"
                      class="chip-btn fb-btn ${dishRating === "dislike" ? "active" : ""}"
                      data-mutation-btn
                      data-title="${escapeHtml(item.title)}"
                      data-rating="dislike"
                      data-active="${dishRating === "dislike" ? "1" : "0"}"
                      data-feedback-id="${escapeHtml(dishFeedbackId)}"
                      aria-label="${escapeHtml(t(lang, "feedback_rating_dislike"))}: ${escapeHtml(item.title)}"
                      aria-pressed="${dishRating === "dislike" ? "true" : "false"}"
                      title="${escapeHtml(t(lang, "feedback_rating_dislike"))}"
                      ${busy ? "disabled" : ""}
                    >👎</button>
                    <button
                      type="button"
                      class="chip-btn fb-btn ${dishRating === "never_suggest" ? "active" : ""}"
                      data-mutation-btn
                      data-title="${escapeHtml(item.title)}"
                      data-rating="never_suggest"
                      data-active="${dishRating === "never_suggest" ? "1" : "0"}"
                      data-feedback-id="${escapeHtml(dishFeedbackId)}"
                      aria-label="${escapeHtml(t(lang, "feedback_rating_never_suggest"))}: ${escapeHtml(item.title)}"
                      aria-pressed="${dishRating === "never_suggest" ? "true" : "false"}"
                      title="${escapeHtml(t(lang, "feedback_rating_never_suggest"))}"
                      ${busy ? "disabled" : ""}
                    >🚫</button>
                  </div>
                `
                }
              </div>
            `;
          })
          .join("")}
      `
          : ""
      }
    `
        : `<div class="empty-state">${escapeHtml(t(lang, "no_plan_yet"))}</div>`
    }
  `;

  const submitGenerateForm = () => {
    if (container.querySelector("#submit-gen-plan-btn")?.disabled) return;
    const rawDays = Number(container.querySelector("#gen-days")?.value);
    if (!Number.isFinite(rawDays) || rawDays < 1 || rawDays > 7) {
      setInlineError(container, "#gen-plan-error", t(lang, "validation_positive_number"));
      container.querySelector("#gen-days")?.focus();
      return;
    }
    setInlineError(container, "#gen-plan-error", "");
    const mealPrep = Boolean(container.querySelector("#gen-meal-prep")?.checked);
    const notes = (container.querySelector("#gen-notes")?.value || "").trim();
    callbacks.onGeneratePlan?.({
      num_days: Math.round(rawDays),
      meal_prep_mode: mealPrep,
      notes,
    });
  };

  const submitSuggestForm = () => {
    if (container.querySelector("#submit-suggest-btn")?.disabled) return;
    const slot = container.querySelector("#sug-slot")?.value || "";
    const maxMin = Number(container.querySelector("#sug-max-min")?.value);
    if (!Number.isFinite(maxMin) || maxMin < 1 || maxMin > 480) {
      setInlineError(container, "#sug-meal-error", t(lang, "validation_positive_number"));
      container.querySelector("#sug-max-min")?.focus();
      return;
    }
    setInlineError(container, "#sug-meal-error", "");
    const budgetMode = container.querySelector("#sug-budget-mode")?.value || "auto";
    const hint = (container.querySelector("#sug-hint")?.value || "").trim();
    callbacks.onSuggestMeal?.({
      meal_slot: slot,
      max_cook_minutes: Math.round(maxMin),
      budget_mode: budgetMode,
      hint,
    });
  };

  const submitFeedback = (btn) => {
    const title = btn.getAttribute("data-title") || "";
    const rating = btn.getAttribute("data-rating") || "";
    const isActive = btn.getAttribute("data-active") === "1";
    const feedbackId = btn.getAttribute("data-feedback-id") || "";
    if (!title || !rating) return;
    if (isActive && feedbackId && typeof callbacks.onDeleteFeedback === "function") {
      callbacks.onDeleteFeedback(feedbackId, title);
      return;
    }
    const saveFn = callbacks.onSaveFeedback || callbacks.onSetFeedback;
    saveFn?.(title, rating);
  };

  // Wire two-tap confirmation on destructive "never_suggest" feedback chips.
  const confirmLabel = t(lang, "confirm_delete_btn");
  const twoTapCleanups = [];
  container.querySelectorAll('.fb-btn[data-rating="never_suggest"]').forEach((btn) => {
    twoTapCleanups.push(
      wireTwoTapConfirm(btn, {
        confirmLabel,
        signal,
        onConfirm: () => submitFeedback(btn),
      })
    );
  });
  if (twoTapCleanups.length > 0) {
    signal.addEventListener(
      "abort",
      () => {
        for (const cleanup of twoTapCleanups) cleanup();
      },
      { once: true }
    );
  }

  // Delegated click handler for all menu interactions.
  container.addEventListener(
    "click",
    (ev) => {
      const target = ev.target?.closest?.("button");
      if (!target || !container.contains(target)) return;

      if (target.classList.contains("plan-subtab-btn")) {
        callbacks.onSwitchPlanSubTab?.(target.getAttribute("data-subtab"));
        return;
      }
      if (target.id === "toggle-gen-plan-btn" || target.id === "cancel-gen-plan-btn") {
        callbacks.onToggleGenerate?.();
        return;
      }
      if (target.id === "toggle-suggest-btn" || target.id === "cancel-suggest-btn") {
        callbacks.onToggleSuggest?.();
        return;
      }
      if (target.id === "submit-gen-plan-btn") {
        submitGenerateForm();
        return;
      }
      if (target.id === "submit-suggest-btn") {
        submitSuggestForm();
        return;
      }
      if (target.id === "plan-dismiss-suggestions-btn") {
        callbacks.onDismissSuggestions?.();
        return;
      }
      if (target.classList.contains("dismiss-sug-btn")) {
        const idx = Number(target.getAttribute("data-idx"));
        if (typeof callbacks.onDismissSuggestion === "function") {
          callbacks.onDismissSuggestion(idx);
        } else {
          callbacks.onDismissSuggestions?.();
        }
        return;
      }
      if (target.classList.contains("day-pill")) {
        callbacks.onSelectDate?.(target.getAttribute("data-date"));
        return;
      }
      if (target.classList.contains("view-plan-recipe-btn")) {
        const idx = Number(target.getAttribute("data-idx"));
        const item = activeDay?.items?.[idx];
        if (item) callbacks.onOpenRecipeModal?.(item);
        return;
      }
      if (target.classList.contains("view-sug-recipe-btn")) {
        const idx = Number(target.getAttribute("data-idx"));
        const sug = suggestions[idx];
        if (sug) callbacks.onOpenRecipeModal?.(sug);
        return;
      }
      if (target.classList.contains("log-sug-btn")) {
        const idx = Number(target.getAttribute("data-idx"));
        const sug = suggestions[idx];
        if (sug) callbacks.onLogSuggestion?.(sug, 1.0);
        return;
      }
      if (target.classList.contains("promote-plan-btn")) {
        const itemId = target.getAttribute("data-id");
        const scale = Number(target.getAttribute("data-scale") || 1.0);
        if (itemId) callbacks.onPromotePlanMeal?.(itemId, scale);
        return;
      }
      if (target.classList.contains("start-swap-btn")) {
        callbacks.onStartSwap?.(target.getAttribute("data-id"));
        return;
      }
      if (target.classList.contains("cancel-swap-btn")) {
        callbacks.onStartSwap?.(null);
        return;
      }
      if (target.classList.contains("confirm-swap-btn")) {
        const id = target.getAttribute("data-id");
        const row = target.closest(".quick-input-row");
        const instr = (row?.querySelector("input")?.value || "").trim();
        if (id) callbacks.onSwapPlanMeal?.(id, instr);
        return;
      }
      if (target.classList.contains("fb-btn")) {
        // "never_suggest" is wired separately with wireTwoTapConfirm above.
        if (target.getAttribute("data-rating") === "never_suggest") return;
        submitFeedback(target);
        return;
      }
      if (target.id === "plan-rebalance-btn") {
        callbacks.onRebalance?.({ date: activeDay?.plan_date });
        return;
      }
      if (target.id === "plan-smooth-btn") {
        callbacks.onRebalance?.({ date: activeDay?.plan_date, spread_days: 3 });
      }
    },
    { signal }
  );

  // Delegated Enter-to-submit for forms and inline swap input.
  container.addEventListener(
    "keydown",
    (ev) => {
      if (ev.key !== "Enter") return;
      const el = ev.target;
      if (!el || el.tagName !== "INPUT") return;

      if (el.id === "gen-days" || el.id === "gen-notes") {
        ev.preventDefault();
        submitGenerateForm();
        return;
      }
      if (el.id === "sug-max-min" || el.id === "sug-hint") {
        ev.preventDefault();
        submitSuggestForm();
        return;
      }
      if (el.classList.contains("plan-swap-input")) {
        ev.preventDefault();
        const row = el.closest(".quick-input-row");
        if (row?.querySelector(".confirm-swap-btn")?.disabled) return;
        const id = el.getAttribute("data-id");
        const instr = (el.value || "").trim();
        if (id) callbacks.onSwapPlanMeal?.(id, instr);
      }
    },
    { signal }
  );

  const syncFormField = (ev) => {
    const el = ev.target;
    if (!el || !el.id) return;
    if (el.id === "gen-days") {
      callbacks.onUpdateGenerateDraft?.({ days: el.value });
    } else if (el.id === "gen-meal-prep") {
      callbacks.onUpdateGenerateDraft?.({ meal_prep_mode: Boolean(el.checked) });
    } else if (el.id === "gen-notes") {
      callbacks.onUpdateGenerateDraft?.({ notes: el.value });
    } else if (el.id === "sug-slot") {
      callbacks.onUpdateSuggestDraft?.({ meal_slot: el.value });
    } else if (el.id === "sug-max-min") {
      callbacks.onUpdateSuggestDraft?.({ max_cook_minutes: el.value });
    } else if (el.id === "sug-budget-mode") {
      callbacks.onUpdateSuggestDraft?.({ budget_mode: el.value });
    } else if (el.id === "sug-hint") {
      callbacks.onUpdateSuggestDraft?.({ hint: el.value });
    }
  };
  container.addEventListener("input", syncFormField, { signal });
  container.addEventListener("change", syncFormField, { signal });
}
