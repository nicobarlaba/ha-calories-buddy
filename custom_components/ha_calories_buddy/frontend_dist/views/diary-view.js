/** Navigable & Editable Diary View: date bar, calorie ring, macros + sugars, smart planned meals, meal diary, biometrics */
import { t } from "../i18n/index.js";
import {
  computeMacroPieSlices,
  escapeHtml,
  estimateGramsForFoodUnit,
  formatDateShort,
  formatMacroShort,
  formatNumber,
  formatSugarsSubline,
  formatUnitLabel,
  getFoodUnitGrams,
  getUnitOptionsForFood,
  isMassOrVolumeUnit,
  isRecipeItem,
  localizeEngineName,
  localizeSafetyWarning,
  localizedFoodName,
  parseJsonSafe,
  renderRecipeBadge,
  renderUnitSelectOptions,
  round1,
  shiftIsoDate,
  toLocalIsoDate,
} from "../utils.js";

const VALID_EDIT_STATES = new Set(["raw", "cooked", "ready_to_eat", "unspecified"]);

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

function localizeTrainingSource(source, lang) {
  switch (String(source || "").toLowerCase()) {
    case "manual_on":
      return t(lang, "training_source_manual_on");
    case "manual_off":
      return t(lang, "training_source_manual_off");
    case "calendar":
      return t(lang, "training_source_calendar");
    case "schedule":
      return t(lang, "training_source_schedule");
    case "activity":
      return t(lang, "training_source_activity");
    case "rest":
      return t(lang, "training_source_rest");
    default:
      return source ? String(source) : "";
  }
}

function localizeWarningCode(code, lang) {
  switch (String(code || "").toLowerCase()) {
    case "ambiguous_state":
      return t(lang, "warn_ambiguous_state");
    case "llm_estimated":
      return t(lang, "warn_llm_estimated");
    case "atwater_warning":
      return t(lang, "warn_atwater_warning");
    case "unknown_unit":
      return t(lang, "warn_unknown_unit");
    case "estimated_portion":
      return t(lang, "warn_estimated_portion");
    default:
      return code ? String(code) : "";
  }
}

function localizeAdaptiveConfidence(confidence, lang) {
  switch (String(confidence || "").toLowerCase()) {
    case "high":
      return t(lang, "trends_conf_high");
    case "medium":
      return t(lang, "trends_conf_medium");
    case "bootstrapping":
      return t(lang, "trends_conf_bootstrapping");
    case "low_adherence":
      return t(lang, "trends_conf_low_adherence");
    default:
      return confidence ? String(confidence) : "";
  }
}

function localizePieSliceLabel(key, lang) {
  switch (key) {
    case "protein":
      return t(lang, "protein");
    case "carbs":
      return t(lang, "carbs");
    case "fat":
      return t(lang, "fat");
    case "fiber":
      return t(lang, "fiber");
    default:
      return String(key || "");
  }
}

/**
 * Resolve effective food metadata for a logged item from replacement food or
 * dashboard.food_meta without extra WebSocket calls.
 */
export function resolveItemFoodMeta(item, foodMeta = null, replacementFood = null) {
  if (replacementFood) return replacementFood;
  const fid = item?.food_id;
  if (!fid || !foodMeta || typeof foodMeta !== "object") return null;
  const meta = foodMeta[fid];
  if (!meta) return null;
  return {
    food_id: fid,
    category: meta.category || "other",
    preparation_state: meta.preparation_state || item.input_state || "ready_to_eat",
    yield_factor: meta.yield_factor ?? 1.0,
    food_portions: meta.food_portions || {},
    person_portions: meta.person_portions || {},
    macros_per_100g: {
      sugars_g: meta.sugars_g ?? null,
    },
  };
}

/**
 * Compute raw grams per 1 input unit for a logged item, inverting yield_factor
 * when input_state differs from food reference preparation_state.
 */
export function inferLoggedGramsPerUnit(item, activeFoodMeta = null) {
  const qty = Number(item?.input_quantity || 0);
  const refGrams = Number(item?.resolved_grams_ref || 0);
  if (!Number.isFinite(qty) || qty <= 0 || !Number.isFinite(refGrams) || refGrams <= 0) {
    return 0;
  }
  const yieldFactor = Number(activeFoodMeta?.yield_factor || 1.0);
  const refState = String(activeFoodMeta?.preparation_state || "ready_to_eat");
  const inputState = String(item?.input_state || "unspecified");
  let rawTotal = refGrams;
  if (Number.isFinite(yieldFactor) && yieldFactor > 0 && yieldFactor !== 1.0) {
    if (inputState === "cooked" && refState === "raw") {
      rawTotal = refGrams * yieldFactor;
    } else if (inputState === "raw" && refState === "cooked") {
      rawTotal = refGrams / yieldFactor;
    }
  }
  return round1(rawTotal / qty);
}

/**
 * Determine whether the current edit draft qualifies for 1-tap "Remember: 1 <unit> = Xg".
 * Supports both keeping/adjusting a non-mass unit and switching a non-mass item to grams.
 */
export function computeRememberPortionCandidate(
  item,
  activeFoodMeta,
  draftQty,
  draftUnit,
  customGramsOverride = null
) {
  const foodId = activeFoodMeta?.food_id || item?.food_id || null;
  if (!foodId) return null;

  const origUnit = String(item?.input_unit || "g").trim().toLowerCase();
  const curUnit = String(draftUnit || origUnit || "g").trim().toLowerCase();
  const origQty = Number(item?.input_quantity || 0);
  const curQty = Number(draftQty || 0);

  if (!isMassOrVolumeUnit(origUnit) && curUnit === "g" && origQty > 0 && curQty > 0) {
    const inferredGrams = round1(curQty / origQty);
    if (inferredGrams > 0 && inferredGrams <= 10000) {
      return {
        foodId,
        unit: origUnit,
        grams: inferredGrams,
        source: "switched_to_grams",
      };
    }
  }

  if (!isMassOrVolumeUnit(curUnit)) {
    let grams = 0;
    const overrideNum = Number(customGramsOverride);
    if (
      customGramsOverride !== null &&
      customGramsOverride !== undefined &&
      customGramsOverride !== "" &&
      Number.isFinite(overrideNum) &&
      overrideNum > 0
    ) {
      grams = round1(overrideNum);
    } else if (
      activeFoodMeta?.person_portions &&
      typeof activeFoodMeta.person_portions[curUnit] === "number" &&
      activeFoodMeta.person_portions[curUnit] > 0
    ) {
      grams = round1(activeFoodMeta.person_portions[curUnit]);
    } else if (origUnit === curUnit) {
      const fromLogged = inferLoggedGramsPerUnit(item, activeFoodMeta);
      grams = fromLogged > 0 ? fromLogged : round1(getFoodUnitGrams(curUnit, activeFoodMeta));
    } else {
      grams = round1(getFoodUnitGrams(curUnit, activeFoodMeta));
    }

    if (grams > 0 && grams <= 10000) {
      return {
        foodId,
        unit: curUnit,
        grams,
        source: "non_mass_unit",
      };
    }
  }

  return null;
}

/**
 * Format live approx grams, kcal, and sugars preview for Diary inline item editing.
 */
export function formatInlineEditPreview(
  item,
  activeFoodMeta,
  replacementFood,
  qty,
  unit,
  state,
  customGramsPerUnit,
  lang = "en"
) {
  const numQty = Number(qty);
  if (!Number.isFinite(numQty) || numQty <= 0) return "";
  const cleanUnit = String(unit || "g").trim().toLowerCase();

  let rawGrams = 0;
  const customNum = Number(customGramsPerUnit);
  if (
    !isMassOrVolumeUnit(cleanUnit) &&
    customGramsPerUnit !== null &&
    customGramsPerUnit !== undefined &&
    customGramsPerUnit !== "" &&
    Number.isFinite(customNum) &&
    customNum > 0
  ) {
    rawGrams = numQty * customNum;
  } else if (
    !replacementFood &&
    !isMassOrVolumeUnit(cleanUnit) &&
    cleanUnit === String(item?.input_unit || "").trim().toLowerCase() &&
    !(activeFoodMeta?.person_portions?.[cleanUnit] > 0) &&
    !(activeFoodMeta?.food_portions?.[cleanUnit] > 0)
  ) {
    const loggedPerUnit = inferLoggedGramsPerUnit(item, activeFoodMeta);
    rawGrams =
      loggedPerUnit > 0
        ? numQty * loggedPerUnit
        : estimateGramsForFoodUnit(numQty, cleanUnit, activeFoodMeta);
  } else {
    rawGrams = estimateGramsForFoodUnit(numQty, cleanUnit, activeFoodMeta);
  }

  if (!Number.isFinite(rawGrams) || rawGrams <= 0) return "";

  const refState = String(activeFoodMeta?.preparation_state || "ready_to_eat");
  const yieldFactor = Number(activeFoodMeta?.yield_factor || 1.0);
  let refGrams = rawGrams;
  if (Number.isFinite(yieldFactor) && yieldFactor > 0 && yieldFactor !== 1.0) {
    if (state === "cooked" && refState === "raw") {
      refGrams = rawGrams / yieldFactor;
    } else if (state === "raw" && refState === "cooked") {
      refGrams = rawGrams * yieldFactor;
    }
  }

  let estKcal = null;
  let estSugars = null;
  if (replacementFood?.macros_per_100g) {
    estKcal = Math.round((Number(replacementFood.macros_per_100g.kcal || 0) * refGrams) / 100);
    const sug100 = replacementFood.macros_per_100g.sugars_g;
    if (sug100 !== null && sug100 !== undefined && Number(sug100) > 0) {
      estSugars = round1((Number(sug100) * refGrams) / 100);
    }
  } else if (Number(item?.resolved_grams_ref || 0) > 0) {
    const scale = refGrams / Number(item.resolved_grams_ref);
    estKcal = Math.round(Number(item.macros?.kcal || 0) * scale);
    if (
      item.macros?.sugars_g !== null &&
      item.macros?.sugars_g !== undefined &&
      Number(item.macros.sugars_g) > 0
    ) {
      estSugars = round1(Number(item.macros.sugars_g) * scale);
    }
  }

  if (estKcal === null || !Number.isFinite(estKcal)) return "";
  const gramsStr = formatNumber(round1(rawGrams), lang, 1);
  const kcalStr = formatNumber(estKcal, lang, 0);
  if (estSugars !== null && estSugars > 0) {
    return t(lang, "unit_approx_preview_sugars", {
      grams: gramsStr,
      kcal: kcalStr,
      sugars: formatNumber(estSugars, lang, 1),
    });
  }
  return t(lang, "unit_approx_preview", {
    grams: gramsStr,
    kcal: kcalStr,
  });
}

function renderMacroPieSvg(pieData) {
  const r = 34;
  const c = 2 * Math.PI * r;
  if (pieData.totalKcal <= 0) {
    return `
      <svg width="88" height="88" viewBox="0 0 88 88" aria-hidden="true">
        <circle cx="44" cy="44" r="${r}" fill="none" stroke="var(--secondary-background-color, rgba(127,127,127,0.22))" stroke-width="14" />
      </svg>
    `;
  }
  let offset = 0;
  const circles = pieData.slices
    .filter((s) => s.exactShare > 0.005)
    .map((s) => {
      const len = s.exactShare * c;
      const el = `<circle cx="44" cy="44" r="${r}" fill="none" stroke="${s.color}" stroke-width="14" stroke-dasharray="${len.toFixed(2)} ${(c - len).toFixed(2)}" stroke-dashoffset="${(-offset).toFixed(2)}" transform="rotate(-90 44 44)" />`;
      offset += len;
      return el;
    })
    .join("");
  return `<svg width="88" height="88" viewBox="0 0 88 88" aria-hidden="true">${circles}</svg>`;
}

function buildConfirmedGroups(confirmedMeals, slots) {
  const slotOrder = new Map((slots || []).map((s, idx) => [s.name, idx]));
  const groupsMap = new Map();

  for (const meal of confirmedMeals) {
    const key = meal.meal_slot || "Meal";
    if (!groupsMap.has(key)) {
      groupsMap.set(key, {
        meal_slot: key,
        logIds: [],
        primaryLogId: meal.log_id,
        items: [],
        total_macros: {
          kcal: 0,
          protein_g: 0,
          carbs_g: 0,
          fat_g: 0,
          fiber_g: 0,
          sugars_g: null,
        },
      });
    }
    const grp = groupsMap.get(key);
    grp.logIds.push(meal.log_id);
    grp.total_macros.kcal += Number(meal.total_macros?.kcal || 0);
    grp.total_macros.protein_g += Number(meal.total_macros?.protein_g || 0);
    grp.total_macros.carbs_g += Number(meal.total_macros?.carbs_g || 0);
    grp.total_macros.fat_g += Number(meal.total_macros?.fat_g || 0);
    grp.total_macros.fiber_g += Number(meal.total_macros?.fiber_g || 0);
    if (
      meal.total_macros?.sugars_g !== null &&
      meal.total_macros?.sugars_g !== undefined &&
      Number.isFinite(Number(meal.total_macros.sugars_g))
    ) {
      grp.total_macros.sugars_g =
        Number(grp.total_macros.sugars_g || 0) + Number(meal.total_macros.sugars_g);
    }
    for (const item of meal.items || []) {
      grp.items.push({ ...item, _logId: item.log_id || meal.log_id });
    }
  }

  return Array.from(groupsMap.values()).sort((a, b) => {
    const ia = slotOrder.has(a.meal_slot) ? slotOrder.get(a.meal_slot) : 999;
    const ib = slotOrder.has(b.meal_slot) ? slotOrder.get(b.meal_slot) : 999;
    return ia - ib;
  });
}

function renderDateHeader(activeDate, todayIso, isToday, busy, lang) {
  const isYesterday = activeDate === shiftIsoDate(todayIso, -1);
  const shortDate = formatDateShort(activeDate, lang);
  let displayLabel = shortDate;
  if (isToday) {
    displayLabel = `${t(lang, "diary_today_label")} · ${shortDate}`;
  } else if (isYesterday) {
    displayLabel = `${t(lang, "diary_yesterday_label")} · ${shortDate}`;
  }
  const canGoNext = !isToday && activeDate < todayIso;
  const nextDisabled = !canGoNext || busy;

  return `
    <div class="diary-date-bar">
      <button
        type="button"
        class="icon-btn"
        data-action="prev-day"
        aria-label="${escapeHtml(t(lang, "diary_prev_day"))}"
        title="${escapeHtml(t(lang, "diary_prev_day"))}"
        data-mutation-btn
        ${busy ? "disabled" : ""}
      >◀</button>
      <div class="diary-date-center">
        <span class="diary-date-label">${escapeHtml(displayLabel)}</span>
        <label class="sr-only" for="diary-date-input">${escapeHtml(t(lang, "diary_pick_date"))}</label>
        <input
          type="date"
          id="diary-date-input"
          class="diary-date-input"
          value="${escapeHtml(activeDate)}"
          max="${escapeHtml(todayIso)}"
          aria-label="${escapeHtml(t(lang, "diary_pick_date"))}"
          data-mutation-btn
          ${busy ? "disabled" : ""}
        />
        ${
          !isToday
            ? `<button
                 type="button"
                 class="chip-btn active"
                 data-action="back-to-today"
                 data-mutation-btn
                 ${busy ? "disabled" : ""}
               >${escapeHtml(t(lang, "diary_back_to_today"))}</button>`
            : ""
        }
      </div>
      <button
        type="button"
        class="icon-btn"
        data-action="next-day"
        aria-label="${escapeHtml(t(lang, "diary_next_day"))}"
        title="${escapeHtml(t(lang, "diary_next_day"))}"
        ${canGoNext ? "data-mutation-btn" : ""}
        ${nextDisabled ? "disabled" : ""}
      >▶</button>
    </div>
    ${
      !isToday
        ? `<div class="past-day-banner" role="status">
             <span>📅 ${escapeHtml(t(lang, "diary_past_day_banner", { date: shortDate }))}</span>
           </div>`
        : ""
    }
  `;
}

function renderMacroBar(label, val, maxVal, color, lang, sublineHtml = "") {
  const numVal = Number(val || 0);
  const numMax = Number(maxVal || 0);
  const pct = numMax > 0 ? Math.min(100, Math.round((numVal / numMax) * 100)) : 0;
  return `
    <div class="macro-row">
      <div class="macro-label">
        <span>${escapeHtml(label)}</span>
        <span class="tabular"><strong>${escapeHtml(formatNumber(round1(numVal), lang, 1))}g</strong> / ${escapeHtml(formatNumber(round1(numMax), lang, 1))}g</span>
      </div>
      <div class="bar-track">
        <div class="bar-fill" style="width:${pct}%; background:${color};"></div>
      </div>
      ${sublineHtml}
    </div>
  `;
}

function renderPlannedSection(dashboard, state, lang, busy, isToday) {
  const llmEnabled = Boolean(dashboard?.llm_enabled);
  const plannedMeta = dashboard?.planned_today_meta || {};
  const activePlanned = (dashboard?.planned_today || []).filter(
    (p) => p.status === "planned" && !p.covered_by_log
  );
  const expiredCount = Number(plannedMeta.expired_count || 0);
  const budgetReached = Boolean(isToday && plannedMeta.budget_reached);
  const autoRebalanced = Boolean(isToday && plannedMeta.auto_rebalanced);
  const feedbackByTitle = state.feedbackByTitle || {};

  if (!activePlanned.length && !budgetReached && expiredCount <= 0 && !autoRebalanced) {
    return "";
  }

  const budgetBannerHtml = budgetReached
    ? `
      <div class="budget-reached-banner" role="status">
        <div class="controls-row">
          <span class="pill good">✅ ${escapeHtml(t(lang, "planned_budget_reached"))}</span>
          ${
            autoRebalanced && !activePlanned.length
              ? `<span class="pill auto-rebalanced-badge">⚖️ ${escapeHtml(t(lang, "planned_auto_rebalanced"))}</span>`
              : ""
          }
        </div>
        <div class="controls-row">
          <button
            type="button"
            class="secondary"
            data-action="rebalance-today"
            data-mutation-btn
            ${busy ? "disabled" : ""}
          >⚖️ ${escapeHtml(t(lang, "rebalance_today_btn"))}</button>
          <button
            type="button"
            class="secondary"
            data-action="rebalance-multiday"
            data-mutation-btn
            ${busy ? "disabled" : ""}
          >📆 ${escapeHtml(t(lang, "smooth_multiday_btn"))}</button>
        </div>
      </div>
    `
    : "";

  const cardsHtml = activePlanned
    .map((p) => {
      const ings = Array.isArray(p.ingredients)
        ? p.ingredients
        : parseJsonSafe(p.ingredients_json, []);
      const preview = ings
        .slice(0, 3)
        .map((ing) => `${ing.name} ${formatNumber(Math.round(ing.grams || 0), lang, 0)}g`)
        .join(" · ");
      const macroSummary = formatMacroShort(p.macros, lang, { includeSugars: true });
      const isSwapping = state.swappingPlanItemId === p.plan_item_id;
      const safePlanId = escapeHtml(p.plan_item_id);
      const normTitle = String(p.title || "").trim().toLowerCase();
      const dishRating = feedbackByTitle[normTitle]?.rating || null;

      return `
        <div class="meal-card planned">
          <div class="meal-header">
            <span class="controls-row">
              <span>📋 [${escapeHtml(p.meal_slot)}] ${escapeHtml(p.title)}</span>
              ${
                p.macro_fit_warning
                  ? `<span class="pill warn">⚠️ ${escapeHtml(t(lang, "fit_warning_badge"))}</span>`
                  : ""
              }
            </span>
            <span class="tabular">${escapeHtml(formatNumber(Math.round(p.macros?.kcal || 0), lang, 0))} kcal</span>
          </div>
          <div class="meal-item-meta tabular">
            ${preview ? `${escapeHtml(preview)} · ` : ""}${escapeHtml(macroSummary)}
          </div>
          ${
            isSwapping
              ? `
                <div class="quick-input-row" style="margin-top: 8px;">
                  <label class="sr-only" for="diary-swap-instr-${safePlanId}">${escapeHtml(t(lang, "swap_instruction_placeholder"))}</label>
                  <input
                    type="text"
                    id="diary-swap-instr-${safePlanId}"
                    data-swap-input="${safePlanId}"
                    value="${escapeHtml(state.swapInstructionDraft || "")}"
                    placeholder="${escapeHtml(t(lang, "swap_instruction_placeholder"))}"
                    aria-label="${escapeHtml(t(lang, "swap_instruction_placeholder"))}"
                  />
                  <button
                    type="button"
                    class="success"
                    data-action="confirm-swap"
                    data-plan-item-id="${safePlanId}"
                    data-mutation-btn
                    ${busy ? "disabled" : ""}
                  >${escapeHtml(t(lang, "swap_btn"))}</button>
                  <button
                    type="button"
                    class="secondary"
                    data-action="cancel-swap"
                  >${escapeHtml(t(lang, "cancel_btn"))}</button>
                </div>
              `
              : `
                <div class="meal-actions">
                  <button
                    type="button"
                    class="success"
                    data-action="promote-plan-meal"
                    data-plan-item-id="${safePlanId}"
                    data-scale="1.0"
                    data-mutation-btn
                    ${busy ? "disabled" : ""}
                  >${escapeHtml(t(lang, "log_as_eaten_btn"))}</button>
                  <button
                    type="button"
                    class="secondary"
                    data-action="promote-plan-meal"
                    data-plan-item-id="${safePlanId}"
                    data-scale="0.75"
                    data-mutation-btn
                    ${busy ? "disabled" : ""}
                  >0.75×</button>
                  <button
                    type="button"
                    class="secondary"
                    data-action="promote-plan-meal"
                    data-plan-item-id="${safePlanId}"
                    data-scale="1.25"
                    data-mutation-btn
                    ${busy ? "disabled" : ""}
                  >1.25×</button>
                  ${
                    llmEnabled
                      ? `<button
                           type="button"
                           class="secondary"
                           data-action="start-swap"
                           data-plan-item-id="${safePlanId}"
                           data-mutation-btn
                           ${busy ? "disabled" : ""}
                         >${escapeHtml(t(lang, "swap_btn"))}</button>`
                      : ""
                  }
                  <button
                    type="button"
                    class="chip-btn${dishRating === "like" ? " active" : ""}"
                    data-action="meal-feedback"
                    data-title="${escapeHtml(p.title)}"
                    data-rating="like"
                    aria-label="${escapeHtml(t(lang, "feedback_rating_like"))}"
                    title="${escapeHtml(t(lang, "feedback_rating_like"))}"
                    aria-pressed="${dishRating === "like" ? "true" : "false"}"
                    data-mutation-btn
                    ${busy ? "disabled" : ""}
                  >👍</button>
                  <button
                    type="button"
                    class="chip-btn${dishRating === "dislike" ? " active" : ""}"
                    data-action="meal-feedback"
                    data-title="${escapeHtml(p.title)}"
                    data-rating="dislike"
                    aria-label="${escapeHtml(t(lang, "feedback_rating_dislike"))}"
                    title="${escapeHtml(t(lang, "feedback_rating_dislike"))}"
                    aria-pressed="${dishRating === "dislike" ? "true" : "false"}"
                    data-mutation-btn
                    ${busy ? "disabled" : ""}
                  >👎</button>
                  <button
                    type="button"
                    class="chip-btn${dishRating === "never_suggest" ? " active" : ""}"
                    data-action="meal-feedback"
                    data-title="${escapeHtml(p.title)}"
                    data-rating="never_suggest"
                    aria-label="${escapeHtml(t(lang, "feedback_rating_never_suggest"))}"
                    title="${escapeHtml(t(lang, "feedback_rating_never_suggest"))}"
                    aria-pressed="${dishRating === "never_suggest" ? "true" : "false"}"
                    data-mutation-btn
                    ${busy ? "disabled" : ""}
                  >🚫</button>
                </div>
              `
          }
        </div>
      `;
    })
    .join("");

  return `
    <div class="controls-row" style="justify-content: space-between; margin: 14px 0 8px;">
      <div class="controls-row">
        <h3 class="section-title" style="margin: 0;">📋 ${escapeHtml(t(lang, "planned_today_title"))}</h3>
        ${
          autoRebalanced && activePlanned.length
            ? `<span class="pill auto-rebalanced-badge">⚖️ ${escapeHtml(t(lang, "planned_auto_rebalanced"))}</span>`
            : ""
        }
        ${
          expiredCount > 0
            ? `<span class="pill">${escapeHtml(t(lang, "planned_expired_hidden", { count: expiredCount }))}</span>`
            : ""
        }
      </div>
      ${
        activePlanned.length && isToday
          ? `<button
               type="button"
               class="chip-btn"
               data-action="rebalance-today"
               data-mutation-btn
               ${busy ? "disabled" : ""}
             >⚖️ ${escapeHtml(t(lang, "rebalance_today_btn"))}</button>`
          : ""
      }
    </div>
    ${budgetBannerHtml}
    ${cardsHtml}
  `;
}

/**
 * Render the inner controls for 1-tap "Remember: 1 <unit> = Xg" inside inline edit.
 */
export function renderRememberPortionInnerHtml(
  candidate,
  itemId,
  rememberChecked = false,
  lang = "en",
  busy = false
) {
  if (!candidate) return "";
  const safeItemId = escapeHtml(itemId);
  const unitDisplay = formatUnitLabel(candidate.unit, 0, lang);
  const rememberText = t(lang, "remember_portion_label", {
    unit: unitDisplay,
    grams: formatNumber(candidate.grams, lang, 1),
  });
  return `
    <div class="controls-row">
      <label class="remember-portion-row" for="edit-remember-check-${safeItemId}">
        <input
          type="checkbox"
          id="edit-remember-check-${safeItemId}"
          data-edit-field="remember-check"
          ${rememberChecked ? "checked" : ""}
        />
        <span data-remember-text>${escapeHtml(rememberText)}</span>
      </label>
      ${
        candidate.source === "non_mass_unit"
          ? `
            <label class="sr-only" for="edit-portion-grams-${safeItemId}">${escapeHtml(t(lang, "custom_portion_label"))}</label>
            <input
              type="number"
              step="1"
              min="1"
              max="10000"
              id="edit-portion-grams-${safeItemId}"
              data-edit-field="portion-grams"
              data-item-id="${safeItemId}"
              value="${escapeHtml(candidate.grams)}"
              aria-label="${escapeHtml(t(lang, "custom_portion_label"))}"
              style="width: 76px;"
            />
          `
          : ""
      }
      <button
        type="button"
        class="remember-portion-chip"
        data-action="remember-portion"
        data-food-id="${escapeHtml(candidate.foodId)}"
        data-unit="${escapeHtml(candidate.unit)}"
        data-grams="${escapeHtml(candidate.grams)}"
        data-item-id="${safeItemId}"
        data-mutation-btn
        ${busy ? "disabled" : ""}
      >💾 ${escapeHtml(t(lang, "save_btn"))}</button>
    </div>
  `;
}

function renderInlineEditRow(item, itemLogId, foodMeta, state, lang, busy) {
  const safeItemId = escapeHtml(item.item_id);
  const safeLogId = escapeHtml(itemLogId);
  const repFood = state.editReplacementFood || null;
  const activeFoodMeta = resolveItemFoodMeta(item, foodMeta, repFood);
  const draft = state.editDraft || {};

  const activeName = repFood ? localizedFoodName(repFood, lang) : item.display_name;
  const activeBrand = repFood ? repFood.brand : item.brand;
  const activeIsRecipe = repFood ? isRecipeItem(repFood) : isRecipeItem(item);

  const editQty =
    draft.qty !== undefined && draft.qty !== null ? draft.qty : item.input_quantity;
  const editUnit = String(draft.unit || item.input_unit || "g").trim().toLowerCase();
  const fallbackState =
    repFood && VALID_EDIT_STATES.has(repFood.preparation_state)
      ? repFood.preparation_state
      : VALID_EDIT_STATES.has(item.input_state)
        ? item.input_state
        : "ready_to_eat";
  const editState =
    draft.state && VALID_EDIT_STATES.has(draft.state) ? draft.state : fallbackState;

  const editUnitOptions = getUnitOptionsForFood(activeFoodMeta, lang, editUnit);
  const rememberCandidate = computeRememberPortionCandidate(
    item,
    activeFoodMeta,
    editQty,
    editUnit,
    draft.customPortionGrams
  );
  const previewText = formatInlineEditPreview(
    item,
    activeFoodMeta,
    repFood,
    editQty,
    editUnit,
    editState,
    draft.customPortionGrams,
    lang
  );

  return `
    <div class="meal-item-row" data-editing-item-id="${safeItemId}">
      <div style="flex: 1; min-width: 210px;">
        <div class="controls-row">
          <strong>${escapeHtml(activeName)}</strong>
          ${activeBrand ? `<span class="pill">${escapeHtml(activeBrand)}</span>` : ""}
          ${activeIsRecipe ? renderRecipeBadge(lang) : ""}
          ${
            repFood
              ? `<span class="pill good">${escapeHtml(t(lang, "replaced_badge"))}</span>
                 <button
                   type="button"
                   class="chip-btn"
                   data-action="clear-edit-replacement"
                   aria-label="${escapeHtml(t(lang, "close_btn"))}"
                   title="${escapeHtml(t(lang, "close_btn"))}"
                 >✕</button>`
              : ""
          }
        </div>
        <div data-diary-edit-picker-host="${safeItemId}" style="margin-top: 6px;"></div>
        <div class="controls-row" style="margin-top: 8px; align-items: flex-end;">
          <div class="form-field">
            <label for="edit-qty-${safeItemId}">${escapeHtml(t(lang, "quantity_label"))}</label>
            <input
              type="number"
              step="0.5"
              min="0.1"
              id="edit-qty-${safeItemId}"
              data-edit-field="qty"
              data-log-id="${safeLogId}"
              data-item-id="${safeItemId}"
              value="${escapeHtml(editQty)}"
              style="width: 78px;"
            />
          </div>
          <div class="form-field">
            <label for="edit-unit-${safeItemId}">${escapeHtml(t(lang, "unit_label"))}</label>
            <select
              id="edit-unit-${safeItemId}"
              data-edit-field="unit"
              data-item-id="${safeItemId}"
            >
              ${renderUnitSelectOptions(editUnitOptions, editUnit)}
            </select>
          </div>
          <div class="form-field">
            <label for="edit-state-${safeItemId}">${escapeHtml(t(lang, "state_label"))}</label>
            <select
              id="edit-state-${safeItemId}"
              data-edit-field="state"
              data-item-id="${safeItemId}"
            >
              <option value="raw" ${editState === "raw" ? "selected" : ""}>${escapeHtml(t(lang, "state_raw"))}</option>
              <option value="cooked" ${editState === "cooked" ? "selected" : ""}>${escapeHtml(t(lang, "state_cooked"))}</option>
              <option value="ready_to_eat" ${editState === "ready_to_eat" ? "selected" : ""}>${escapeHtml(t(lang, "state_ready_to_eat"))}</option>
              <option value="unspecified" ${editState === "unspecified" ? "selected" : ""}>${escapeHtml(t(lang, "state_unspecified"))}</option>
            </select>
          </div>
        </div>
        <div
          class="hint-text tabular"
          data-edit-preview
          style="margin-top: 4px;"
          ${previewText ? "" : "hidden"}
        >${escapeHtml(previewText)}</div>
        <div data-edit-remember-host style="margin-top: 4px;" ${rememberCandidate ? "" : "hidden"}>
          ${renderRememberPortionInnerHtml(
            rememberCandidate,
            item.item_id,
            Boolean(draft.rememberPortion),
            lang,
            busy
          )}
        </div>
        <div class="inline-error" data-edit-error role="alert" hidden></div>
        <div class="meal-actions">
          <button
            type="button"
            class="success"
            data-action="save-edit-item"
            data-log-id="${safeLogId}"
            data-item-id="${safeItemId}"
            data-mutation-btn
            ${busy ? "disabled" : ""}
          >${escapeHtml(t(lang, "save_btn"))}</button>
          <button
            type="button"
            class="secondary"
            data-action="cancel-edit-item"
          >${escapeHtml(t(lang, "cancel_btn"))}</button>
          <button
            type="button"
            class="danger"
            data-action="remove-meal-item"
            data-log-id="${safeLogId}"
            data-item-id="${safeItemId}"
            data-mutation-btn
            ${busy ? "disabled" : ""}
          >${escapeHtml(t(lang, "remove_item_btn"))}</button>
        </div>
      </div>
    </div>
  `;
}

function renderLoggedItemRow(item, primaryLogId, foodMeta, state, lang, busy) {
  const itemLogId = item._logId || item.log_id || primaryLogId;
  if (state.editingItemId === item.item_id) {
    return renderInlineEditRow(item, itemLogId, foodMeta, state, lang, busy);
  }

  const safeItemId = escapeHtml(item.item_id);
  const safeLogId = escapeHtml(itemLogId);
  const warnCode = item.warning_code || null;
  const isPortionWarn =
    warnCode === "estimated_portion" || warnCode === "unknown_unit";
  const warnLabel = warnCode ? localizeWarningCode(warnCode, lang) : "";
  const warnTooltip =
    item.warning_detail ||
    (isPortionWarn ? t(lang, "estimated_portion_hint") : warnLabel);
  const warnBadge = warnCode
    ? `<span class="pill ${isPortionWarn ? "portion-warn-pill" : "warn"}" title="${escapeHtml(warnTooltip)}">⚠️ ${escapeHtml(warnLabel)}</span>`
    : "";

  const activeFoodMeta = resolveItemFoodMeta(item, foodMeta, null);
  const normUnit = String(item.input_unit || "g").trim().toLowerCase();
  const perUnitGrams =
    isPortionWarn && item.food_id && !isMassOrVolumeUnit(normUnit)
      ? inferLoggedGramsPerUnit(item, activeFoodMeta)
      : 0;
  const unitDisplay = formatUnitLabel(normUnit, 0, lang);
  const quickRememberChip =
    perUnitGrams > 0 && perUnitGrams <= 10000
      ? `
        <div>
          <button
            type="button"
            class="remember-portion-chip"
            data-action="remember-portion"
            data-food-id="${escapeHtml(item.food_id)}"
            data-unit="${escapeHtml(normUnit)}"
            data-grams="${escapeHtml(perUnitGrams)}"
            data-mutation-btn
            ${busy ? "disabled" : ""}
          >💾 ${escapeHtml(
            t(lang, "remember_portion_label", {
              unit: unitDisplay,
              grams: formatNumber(perUnitGrams, lang, 1),
            })
          )}</button>
        </div>
      `
      : "";

  const approxGramsNote =
    isPortionWarn && Number(item.resolved_grams_ref || 0) > 0
      ? ` ≈ ${formatNumber(round1(item.resolved_grams_ref), lang, 1)}g`
      : "";

  const macroShort = formatMacroShort(item.macros, lang, { includeSugars: true });

  return `
    <div class="meal-item-row">
      <div style="flex: 1 1 200px; min-width: 0;">
        <div class="controls-row">
          <strong>${escapeHtml(item.display_name)}</strong>
          ${item.brand ? `<span class="pill">${escapeHtml(item.brand)}</span>` : ""}
          ${isRecipeItem(item) ? renderRecipeBadge(lang) : ""}
          ${warnBadge}
        </div>
        <div class="meal-item-meta tabular">
          ${escapeHtml(formatNumber(item.input_quantity, lang, 1))} ${escapeHtml(formatUnitLabel(item.input_unit, 0, lang))} (${escapeHtml(localizePrepState(item.input_state, lang))})${escapeHtml(approxGramsNote)}
          · ${escapeHtml(formatNumber(Math.round(item.macros?.kcal || 0), lang, 0))} kcal · ${escapeHtml(macroShort)}
        </div>
        ${quickRememberChip}
      </div>
      <div class="controls-row">
        <button
          type="button"
          class="secondary"
          data-action="start-edit-item"
          data-item-id="${safeItemId}"
          data-mutation-btn
          ${busy ? "disabled" : ""}
        >${escapeHtml(t(lang, "edit_btn"))}</button>
        <button
          type="button"
          class="icon-danger-btn"
          data-action="remove-meal-item"
          data-log-id="${safeLogId}"
          data-item-id="${safeItemId}"
          aria-label="${escapeHtml(t(lang, "remove_item_btn"))}"
          title="${escapeHtml(t(lang, "remove_item_btn"))}"
          data-mutation-btn
          ${busy ? "disabled" : ""}
        >✕</button>
      </div>
    </div>
  `;
}

function renderMealGroupCard(mealOrGroup, isPending, slots, foodMeta, state, lang, busy) {
  const primaryLogId = isPending ? mealOrGroup.log_id : mealOrGroup.primaryLogId;
  const logIds = isPending ? [mealOrGroup.log_id] : mealOrGroup.logIds;
  const safePrimaryId = escapeHtml(primaryLogId);
  const joinedIds = escapeHtml((logIds || []).join(","));
  const itemsList = mealOrGroup.items || [];
  const totalMacros = mealOrGroup.total_macros || {
    kcal: 0,
    protein_g: 0,
    carbs_g: 0,
    fat_g: 0,
    fiber_g: 0,
    sugars_g: null,
  };
  const isAddingHere = state.addingToLogId === primaryLogId;
  const slotNames = (slots || []).map((s) => s.name);
  const hasCurrentSlot = slotNames.includes(mealOrGroup.meal_slot);
  const hasUnlinked = itemsList.some((i) => !i.food_id);

  const itemsHtml = itemsList
    .map((item) =>
      renderLoggedItemRow(item, primaryLogId, foodMeta, state, lang, busy)
    )
    .join("");

  return `
    <div class="meal-card${isPending ? " pending" : ""}">
      <div class="meal-header">
        <span class="controls-row">
          <span aria-hidden="true">${isPending ? "⚠️" : "🍽️"}</span>
          <select
            class="slot-inline-select"
            data-action="change-meal-slot"
            data-log-ids="${joinedIds}"
            aria-label="${escapeHtml(t(lang, "meal_slot_select_label"))}"
            data-mutation-btn
            ${busy ? "disabled" : ""}
          >
            ${
              !hasCurrentSlot
                ? `<option value="${escapeHtml(mealOrGroup.meal_slot)}" selected>${escapeHtml(mealOrGroup.meal_slot)}</option>`
                : ""
            }
            ${slotNames
              .map(
                (name) =>
                  `<option value="${escapeHtml(name)}" ${mealOrGroup.meal_slot === name ? "selected" : ""}>${escapeHtml(name)}</option>`
              )
              .join("")}
          </select>
        </span>
        <span class="tabular">${escapeHtml(formatNumber(Math.round(totalMacros.kcal || 0), lang, 0))} kcal</span>
      </div>
      <div class="meal-item-meta tabular" style="margin-bottom: 4px;">
        ${escapeHtml(formatMacroShort(totalMacros, lang, { includeSugars: true }))}
      </div>
      ${itemsHtml}
      ${
        isAddingHere
          ? `<div class="add-item-box"><div data-diary-add-picker-host="${safePrimaryId}"></div></div>`
          : ""
      }
      <div class="meal-actions">
        ${
          isPending
            ? `<button
                 type="button"
                 class="success"
                 data-action="confirm-meal"
                 data-log-id="${safePrimaryId}"
                 data-promote="0"
                 data-mutation-btn
                 ${busy ? "disabled" : ""}
               >${escapeHtml(t(lang, "confirm_btn"))}</button>`
            : ""
        }
        ${
          isPending && hasUnlinked
            ? `<button
                 type="button"
                 class="warning"
                 data-action="confirm-meal"
                 data-log-id="${safePrimaryId}"
                 data-promote="1"
                 data-mutation-btn
                 ${busy ? "disabled" : ""}
               >${escapeHtml(t(lang, "confirm_promote_btn"))}</button>`
            : ""
        }
        <button
          type="button"
          class="secondary"
          data-action="start-add-item"
          data-log-id="${safePrimaryId}"
          data-mutation-btn
          ${busy ? "disabled" : ""}
        >${escapeHtml(t(lang, "add_item_btn"))}</button>
        <button
          type="button"
          class="secondary"
          data-action="delete-meal"
          data-log-ids="${joinedIds}"
          data-mutation-btn
          ${busy ? "disabled" : ""}
        >${escapeHtml(t(lang, "delete_btn"))}</button>
      </div>
    </div>
  `;
}

function renderBiometricsSection(dashboard, state, lang, busy, isToday, activeDate) {
  const bio = dashboard?.biometrics || null;
  const hasMappedBio = Boolean(
    bio && (bio.weight_entity_id || bio.body_fat_entity_id)
  );
  const rawWeight = bio?.weight_kg ?? dashboard?.latest_weight_kg;
  const defaultWeightVal =
    rawWeight !== null && rawWeight !== undefined && Number(rawWeight) > 0
      ? round1(rawWeight)
      : "";
  const weightInputVal =
    state.weightDraft !== null && state.weightDraft !== undefined
      ? state.weightDraft
      : defaultWeightVal;
  const shortDate = formatDateShort(activeDate, lang);
  const weightFormLabel = isToday
    ? t(lang, "weight_label")
    : t(lang, "diary_weight_for_date", { date: shortDate });

  if (!hasMappedBio) {
    return `
      <h3 class="section-title">${escapeHtml(weightFormLabel)}</h3>
      <div class="controls-row">
        <label class="sr-only" for="diary-weight-input">${escapeHtml(weightFormLabel)}</label>
        <input
          type="number"
          step="0.1"
          min="20"
          max="350"
          id="diary-weight-input"
          aria-label="${escapeHtml(weightFormLabel)}"
          value="${escapeHtml(weightInputVal)}"
          style="width: 112px;"
        />
        <button
          type="button"
          class="secondary"
          data-action="save-weight"
          data-mutation-btn
          ${busy ? "disabled" : ""}
        >${escapeHtml(t(lang, "log_weight_btn"))}</button>
      </div>
      <div class="inline-error" data-weight-error role="alert" hidden></div>
    `;
  }

  const weightBadge = bio.weight_entity_id
    ? bio.weight_sensor_available
      ? `<span class="pill good">📡 ${escapeHtml(bio.weight_entity_name || t(lang, "sensor_source_badge"))}</span>`
      : isToday
        ? `<span class="pill warn">⚠️ ${escapeHtml(t(lang, "sensor_unavailable_badge"))}</span>`
        : `<span class="pill">${escapeHtml(shortDate)}</span>`
    : `<span class="pill">${escapeHtml(t(lang, "weight_label"))}</span>`;

  const bfBadge = bio.body_fat_entity_id
    ? bio.body_fat_sensor_available
      ? `<span class="pill good">📡 ${escapeHtml(bio.body_fat_entity_name || t(lang, "sensor_source_badge"))}</span>`
      : isToday
        ? `<span class="pill warn">⚠️ ${escapeHtml(t(lang, "sensor_unavailable_badge"))}</span>`
        : ""
    : "";

  const allowManualWeight =
    !isToday || !bio.weight_entity_id || !bio.weight_sensor_available;
  const toggleBtnLabel = isToday
    ? t(lang, "manual_weight_fallback_btn")
    : weightFormLabel;

  return `
    <h3 class="section-title">${escapeHtml(t(lang, "biometrics_title"))}</h3>
    <div class="biometrics-card">
      <div class="biometrics-grid">
        <div class="bio-stat">
          <span class="bio-stat-label">${escapeHtml(t(lang, "weight_stat_label"))}</span>
          <span class="bio-stat-val tabular">${escapeHtml(formatNumber(round1(bio.weight_kg), lang, 1))} kg</span>
          <div>${weightBadge}</div>
        </div>
        ${
          bio.body_fat_pct !== null && bio.body_fat_pct !== undefined
            ? `<div class="bio-stat">
                 <span class="bio-stat-label">${escapeHtml(t(lang, "body_fat_label"))}</span>
                 <span class="bio-stat-val tabular">${escapeHtml(formatNumber(round1(bio.body_fat_pct), lang, 1))} %</span>
                 ${bfBadge ? `<div>${bfBadge}</div>` : ""}
               </div>`
            : ""
        }
        ${
          bio.lean_mass_kg !== null && bio.lean_mass_kg !== undefined
            ? `<div class="bio-stat">
                 <span class="bio-stat-label">${escapeHtml(t(lang, "lean_mass_label"))}</span>
                 <span class="bio-stat-val tabular">${escapeHtml(formatNumber(round1(bio.lean_mass_kg), lang, 1))} kg</span>
               </div>`
            : ""
        }
      </div>
      ${
        allowManualWeight
          ? `
            <div>
              <button
                type="button"
                class="chip-btn${state.showManualWeight ? " active" : ""}"
                data-action="toggle-manual-weight"
                aria-expanded="${state.showManualWeight ? "true" : "false"}"
              >${escapeHtml(toggleBtnLabel)}</button>
            </div>
            ${
              state.showManualWeight
                ? `
                  <div class="controls-row">
                    <label class="sr-only" for="diary-weight-input">${escapeHtml(weightFormLabel)}</label>
                    <input
                      type="number"
                      step="0.1"
                      min="20"
                      max="350"
                      id="diary-weight-input"
                      aria-label="${escapeHtml(weightFormLabel)}"
                      value="${escapeHtml(weightInputVal)}"
                      style="width: 112px;"
                    />
                    <button
                      type="button"
                      class="secondary"
                      data-action="save-weight"
                      data-mutation-btn
                      ${busy ? "disabled" : ""}
                    >${escapeHtml(t(lang, "log_weight_btn"))}</button>
                  </div>
                  <div class="inline-error" data-weight-error role="alert" hidden></div>
                `
                : ""
            }
          `
          : ""
      }
    </div>
  `;
}

/**
 * Pure declarative renderer for the Diary tab.
 * All interactive event handling is wired by diary-controller.js via a single
 * delegated AbortController listener on `container`.
 *
 * @param {HTMLElement} container
 * @param {{ dashboard: object, state: object, language: string, busy: boolean }} ctx
 */
export function renderDiaryView(container, ctx) {
  if (!container || !ctx?.dashboard) return;

  const { dashboard, state = {}, language: lang = "en", busy = false } = ctx;
  const targets = dashboard.targets || {
    target_kcal: 2000,
    protein_g: 150,
    carbs_g: 200,
    fat_g: 65,
    fiber_g: 28,
    safety_warnings: [],
  };
  const totals = dashboard.totals?.consumed || {
    kcal: 0,
    protein_g: 0,
    carbs_g: 0,
    fat_g: 0,
    fiber_g: 0,
    sugars_g: null,
  };
  const tdee = dashboard.tdee || { tdee_kcal: 2200, engine_used: "static" };
  const meals = dashboard.meals || [];
  const slots = dashboard.person?.meal_slots || [];
  const foodMeta = dashboard.food_meta || {};

  const todayIso = dashboard.today || toLocalIsoDate();
  const activeDate = dashboard.date || state.selectedDate || todayIso;
  const isToday =
    dashboard.is_today !== undefined
      ? Boolean(dashboard.is_today)
      : activeDate === todayIso;
  const shortDate = formatDateShort(activeDate, lang);

  const targetKcal = Math.max(1, Number(targets.target_kcal || 1));
  const consumedKcal = Number(totals.kcal || 0);
  const remainingKcal = Math.round(targetKcal - consumedKcal);
  const pct = Math.min(100, Math.round((consumedKcal / targetKcal) * 100));

  const radius = 48;
  const circumference = 2 * Math.PI * radius;
  const dashOffset = circumference - (pct / 100) * circumference;
  const ringColor =
    remainingKcal < 0
      ? "var(--error-color, #db4437)"
      : "var(--macro-kcal, var(--primary-color, #03a9f4))";

  const pieMode = state.macroPieMode || (consumedKcal > 0 ? "consumed" : "target");
  const pieSource =
    pieMode === "target"
      ? {
          protein_g: targets.protein_g,
          carbs_g: targets.carbs_g,
          fat_g: targets.fat_g,
          fiber_g: targets.fiber_g || 0,
        }
      : totals;
  const pieData = computeMacroPieSlices(pieSource);

  const pendingMeals = meals.filter((m) => m.status === "pending_confirmation");
  const confirmedMeals = meals.filter((m) => m.status === "confirmed");
  const confirmedGroups = buildConfirmedGroups(confirmedMeals, slots);

  const sugarsSub =
    totals.sugars_g !== null && totals.sugars_g !== undefined
      ? formatSugarsSubline(totals.sugars_g, lang)
      : "";
  const carbsSugarsSublineHtml = sugarsSub
    ? `<div class="sugars-subline tabular">${escapeHtml(sugarsSub)}</div>`
    : "";

  const isTrainingDay = Boolean(dashboard.workouts?.is_training_day);
  const trainingSource = dashboard.workouts?.source || "rest";
  const trainingSourceLabel = localizeTrainingSource(trainingSource, lang);
  const showTrainingSourceSub =
    trainingSource === "activity" ||
    (isTrainingDay && trainingSource && trainingSource !== "rest") ||
    trainingSource === "manual_off";
  const trainingBadgeText = isTrainingDay
    ? t(lang, "training_day_badge")
    : t(lang, "rest_day_badge");

  const engineLabel = localizeEngineName(tdee.engine_used, lang);
  const confLabel = tdee.adaptive_confidence
    ? localizeAdaptiveConfidence(tdee.adaptive_confidence, lang)
    : "";

  const mealsHeading = isToday
    ? t(lang, "todays_meals")
    : t(lang, "diary_meals_for_date", { date: shortDate });
  const emptyMealsMsg = isToday
    ? t(lang, "no_meals_today")
    : t(lang, "diary_no_meals_for_date", { date: shortDate });

  container.innerHTML = `
    ${renderDateHeader(activeDate, todayIso, isToday, busy, lang)}

    <div id="quick-log-host"></div>

    <div class="summary-grid">
      <div class="ring-wrap">
        <svg width="116" height="116" viewBox="0 0 116 116" aria-hidden="true">
          <circle cx="58" cy="58" r="${radius}" fill="none" stroke="var(--secondary-background-color, rgba(127,127,127,0.18))" stroke-width="10" />
          <circle
            cx="58" cy="58" r="${radius}"
            fill="none"
            stroke="${ringColor}"
            stroke-width="10"
            stroke-linecap="round"
            stroke-dasharray="${circumference}"
            stroke-dashoffset="${dashOffset}"
            transform="rotate(-90 58 58)"
          />
        </svg>
        <div class="ring-center tabular">
          <div class="ring-kcal">${escapeHtml(formatNumber(Math.round(consumedKcal), lang, 0))}</div>
          <div class="ring-sub">/ ${escapeHtml(formatNumber(Math.round(targetKcal), lang, 0))} kcal</div>
        </div>
      </div>

      <div class="macro-bars">
        ${renderMacroBar(t(lang, "protein"), totals.protein_g, targets.protein_g, "var(--macro-protein, #42a5f5)", lang)}
        ${renderMacroBar(t(lang, "carbs"), totals.carbs_g, targets.carbs_g, "var(--macro-carbs, #ffa726)", lang, carbsSugarsSublineHtml)}
        ${renderMacroBar(t(lang, "fat"), totals.fat_g, targets.fat_g, "var(--macro-fat, #ab47bc)", lang)}
        ${renderMacroBar(t(lang, "fiber"), totals.fiber_g || 0, targets.fiber_g || 28, "var(--macro-fiber, #66bb6a)", lang)}
      </div>
    </div>

    <div class="macro-pie-card">
      <div class="macro-pie-left">
        ${renderMacroPieSvg(pieData)}
        <div>
          <div style="font-size: 0.82rem; font-weight: 600; margin-bottom: 6px;">${escapeHtml(t(lang, "macro_split_title"))}</div>
          <div class="macro-legend">
            ${pieData.slices
              .map(
                (s) => `
              <div class="legend-item tabular">
                <span class="legend-dot" style="background:${s.color};" aria-hidden="true"></span>
                <span>${escapeHtml(localizePieSliceLabel(s.key, lang))}: <strong>${s.pct}%</strong> (${escapeHtml(formatNumber(round1(s.grams), lang, 1))}g)</span>
              </div>
            `
              )
              .join("")}
          </div>
        </div>
      </div>
      <div class="controls-row" role="group" aria-label="${escapeHtml(t(lang, "macro_split_title"))}">
        <button
          type="button"
          class="chip-btn${pieMode === "consumed" ? " active" : ""}"
          data-action="set-pie-mode"
          data-mode="consumed"
          aria-pressed="${pieMode === "consumed" ? "true" : "false"}"
        >${escapeHtml(t(lang, "consumed"))}</button>
        <button
          type="button"
          class="chip-btn${pieMode === "target" ? " active" : ""}"
          data-action="set-pie-mode"
          data-mode="target"
          aria-pressed="${pieMode === "target" ? "true" : "false"}"
        >${escapeHtml(t(lang, "target"))}</button>
      </div>
    </div>

    <div class="pills">
      <span class="pill ${remainingKcal >= 0 ? "good" : "warn"} tabular">
        ${escapeHtml(remainingKcal >= 0 ? t(lang, "remaining") : t(lang, "over_budget"))}: <strong>${escapeHtml(formatNumber(Math.abs(remainingKcal), lang, 0))} kcal</strong>
      </span>
      <span class="pill tabular" title="${escapeHtml(engineLabel)}">
        ${escapeHtml(t(lang, "tdee"))}: <strong>${escapeHtml(formatNumber(Math.round(tdee.tdee_kcal || 0), lang, 0))} kcal</strong>
        ${confLabel ? ` · ${escapeHtml(confLabel)}` : engineLabel ? ` · ${escapeHtml(engineLabel)}` : ""}
      </span>
      <span class="pill${isTrainingDay ? " good" : ""}" title="${escapeHtml(trainingSourceLabel)}">
        <span aria-hidden="true">${isTrainingDay ? "🏋️" : "🧘"}</span>
        <span>${escapeHtml(trainingBadgeText)}${showTrainingSourceSub && trainingSourceLabel ? ` · ${escapeHtml(trainingSourceLabel)}` : ""}</span>
      </span>
      ${(targets.safety_warnings || [])
        .map(
          (w) =>
            `<span class="pill warn">⚠️ ${escapeHtml(localizeSafetyWarning(w, lang))}</span>`
        )
        .join("")}
    </div>

    ${
      pendingMeals.length
        ? `<h3 class="section-title">⚠️ ${escapeHtml(t(lang, "pending_title"))} (${pendingMeals.length})</h3>
           ${pendingMeals
             .map((m) => renderMealGroupCard(m, true, slots, foodMeta, state, lang, busy))
             .join("")}`
        : ""
    }

    ${renderPlannedSection(dashboard, state, lang, busy, isToday)}

    <h3 class="section-title">${escapeHtml(mealsHeading)}</h3>
    ${
      confirmedGroups.length
        ? confirmedGroups
            .map((g) => renderMealGroupCard(g, false, slots, foodMeta, state, lang, busy))
            .join("")
        : `<div class="empty-state">${escapeHtml(emptyMealsMsg)}</div>`
    }

    ${renderBiometricsSection(dashboard, state, lang, busy, isToday, activeDate)}
  `;
}
