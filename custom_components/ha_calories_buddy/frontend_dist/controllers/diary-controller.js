/** Diary Tab Controller: navigable/editable Diary, smart planned meals, smart portions, delegated events */
import { renderQuickLogBar } from "../components/quick-log-bar.js";
import { t } from "../i18n/index.js";
import {
  adaptQuantityForUnitSwitch,
  escapeHtml,
  formatNumber,
  formatUnitLabel,
  handleTwoTapConfirmClick,
  parseIsoDateLocal,
  round1,
  shiftIsoDate,
  toLocalIsoDate,
} from "../utils.js";
import {
  computeRememberPortionCandidate,
  formatInlineEditPreview,
  renderDiaryView,
  renderRememberPortionInnerHtml,
  resolveItemFoodMeta,
} from "../views/diary-view.js";

const CACHE_TTL_MS = 60_000;
const VALID_PREP_STATES = new Set(["raw", "cooked", "ready_to_eat", "unspecified"]);

function escapeAttrValue(value) {
  return String(value ?? "").replace(/\\/g, "\\\\").replace(/"/g, '\\"');
}

function findMealItemById(dashboard, itemId) {
  if (!dashboard?.meals || !itemId) return null;
  for (const meal of dashboard.meals) {
    for (const item of meal.items || []) {
      if (item.item_id === itemId) {
        return { meal, item };
      }
    }
  }
  return null;
}

function setInlineError(el, message) {
  if (!el) return;
  const text = String(message || "").trim();
  if (text) {
    el.textContent = text;
    el.hidden = false;
  } else {
    el.textContent = "";
    el.hidden = true;
  }
}

/**
 * Create the Diary tab controller bound to the persistent card shell host facade.
 *
 * @param {object} host Shell host facade (see Stage 4B/4C contract)
 * @returns {object} Diary controller API
 */
export function createDiaryController(host) {
  const state = {
    selectedDate: null,
    loaded: false,
    dirty: true,
    loadedAt: 0,
    macroPieMode: null,
    selectedAiSlot: null,
    quickTextDraft: "",
    editingItemId: null,
    editReplacementFood: null,
    editDraft: null,
    addingToLogId: null,
    swappingPlanItemId: null,
    swapInstructionDraft: "",
    showManualWeight: false,
    weightDraft: null,
    feedbackByTitle: {},
    feedbackLoaded: false,
  };

  let viewAbortController = null;
  let quickBarHandle = null;
  let activePickerHandles = [];
  let renderToken = 0;
  let _lastViewHost = null;

  function teardownWidgets({ closeModal = false } = {}) {
    renderToken += 1;
    if (viewAbortController) {
      viewAbortController.abort();
      viewAbortController = null;
    }
    if (quickBarHandle) {
      quickBarHandle.destroy({ closeModal });
      quickBarHandle = null;
    }
    if (activePickerHandles.length) {
      for (const handle of activePickerHandles) {
        try {
          handle?.destroy?.();
        } catch {
          // Ignore child widget teardown errors.
        }
      }
      activePickerHandles = [];
    }
  }

  function clearEphemeralEditors() {
    state.editingItemId = null;
    state.editReplacementFood = null;
    state.editDraft = null;
    state.addingToLogId = null;
    state.swappingPlanItemId = null;
    state.swapInstructionDraft = "";
    state.showManualWeight = false;
    state.weightDraft = null;
  }

  function getTodayIso() {
    return host.getDashboard()?.today || toLocalIsoDate();
  }

  function normalizeSelectedDate(dateStr) {
    if (!dateStr || typeof dateStr !== "string") return null;
    const trimmed = dateStr.trim();
    if (!trimmed) return null;
    if (!parseIsoDateLocal(trimmed)) return state.selectedDate;
    const todayIso = getTodayIso();
    if (trimmed >= todayIso) return null;
    return trimmed;
  }

  function isEditing() {
    return Boolean(
      state.editingItemId ||
        state.addingToLogId ||
        state.swappingPlanItemId ||
        state.showManualWeight ||
        (state.quickTextDraft || "").trim().length > 0 ||
        quickBarHandle?.isEditing?.()
    );
  }

  function markDirty() {
    state.dirty = true;
    state.feedbackLoaded = false;
  }

  function resetForPerson() {
    teardownWidgets({ closeModal: true });
    state.selectedDate = null;
    state.loaded = false;
    state.dirty = true;
    state.loadedAt = 0;
    state.macroPieMode = null;
    state.selectedAiSlot = null;
    state.quickTextDraft = "";
    state.feedbackByTitle = {};
    state.feedbackLoaded = false;
    clearEphemeralEditors();
  }

  function patchFeedbackButtonsInPlace(viewHost = _lastViewHost) {
    if (!viewHost || !viewHost.isConnected) return;
    const btns = viewHost.querySelectorAll('[data-action="meal-feedback"]');
    for (const btn of btns) {
      const normTitle = String(btn.getAttribute("data-title") || "")
        .trim()
        .toLowerCase();
      const rating = btn.getAttribute("data-rating") || "";
      const active = Boolean(
        normTitle && state.feedbackByTitle[normTitle]?.rating === rating
      );
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-pressed", active ? "true" : "false");
    }
  }

  function hydrateFeedbackIfNeeded(dashboard) {
    if (state.feedbackLoaded) return;
    const hasPlanned = (dashboard?.planned_today || []).some(
      (p) => p.status === "planned" && !p.covered_by_log
    );
    if (!hasPlanned) return;
    const api = host.getApi();
    const personId = host.getPersonId();
    if (!api || !personId || typeof api.getPreferences !== "function") return;

    state.feedbackLoaded = true;
    const seq = host.nextReqSeq("diary_feedback");
    api
      .getPreferences(personId)
      .then((resp) => {
        if (
          !host.isCurrentReq("diary_feedback", seq) ||
          host.getPersonId() !== personId
        ) {
          return;
        }
        const map = {};
        for (const fb of resp?.feedback || []) {
          const key = String(fb.title || "").trim().toLowerCase();
          if (key && fb.rating) {
            map[key] = {
              feedback_id: fb.feedback_id || null,
              rating: fb.rating,
            };
          }
        }
        state.feedbackByTitle = map;
        patchFeedbackButtonsInPlace();
      })
      .catch(() => {
        state.feedbackLoaded = false;
      });
  }

  function getSelectedDate() {
    return state.selectedDate;
  }

  async function reloadAfterMutation(dirtyTabs = [], extraPromises = []) {
    if (dirtyTabs.length) {
      host.markDirty(dirtyTabs);
    }
    const [dashboard] = await Promise.all([
      host.reloadDashboard(state.selectedDate),
      ...extraPromises,
    ]);
    state.loaded = true;
    state.dirty = false;
    state.loadedAt = Date.now();
    hydrateFeedbackIfNeeded(dashboard);
    host.requestViewRender();
    return dashboard;
  }

  async function load({ force = false } = {}) {
    const api = host.getApi();
    const personId = host.getPersonId();
    if (!api || !personId) return;

    const existingDash = host.getDashboard();
    const targetDate = state.selectedDate;
    const dashMatchesDate = Boolean(
      existingDash &&
        (targetDate ? existingDash.date === targetDate : existingDash.is_today !== false)
    );
    if (
      !force &&
      state.loaded &&
      !state.dirty &&
      dashMatchesDate &&
      Date.now() - state.loadedAt < CACHE_TTL_MS
    ) {
      hydrateFeedbackIfNeeded(existingDash);
      return;
    }

    const seq = host.nextReqSeq("diary");
    try {
      const data = await api.getDashboard(personId, targetDate);
      if (!host.isCurrentReq("diary", seq) || host.getPersonId() !== personId) {
        return;
      }
      host.setDashboard(data);
      host.setError(null);
      state.loaded = true;
      state.dirty = false;
      state.loadedAt = Date.now();
      hydrateFeedbackIfNeeded(data);
      host.requestViewRender();
    } catch (err) {
      if (!host.isCurrentReq("diary", seq) || host.getPersonId() !== personId) {
        return;
      }
      host.setError(err?.message || t(host.getLanguage(), "err_load_dashboard"));
    }
  }

  async function setSelectedDate(dateStr) {
    const nextDate = normalizeSelectedDate(dateStr);
    if (nextDate === state.selectedDate && state.loaded && !state.dirty) {
      return;
    }
    state.selectedDate = nextDate;
    clearEphemeralEditors();
    state.dirty = true;
    await host.withBusy(async () => {
      await load({ force: true });
    });
    host.flushPendingLiveRefresh();
  }

  function showMealDeletedUndo(logIds) {
    const ids = (Array.isArray(logIds) ? logIds : [logIds]).filter(Boolean);
    if (!ids.length) return;
    const lang = host.getLanguage();
    host.showUndoToast(
      t(lang, "meal_deleted"),
      t(lang, "undo_btn"),
      async () => {
        const api = host.getApi();
        const pid = host.getPersonId();
        if (!api || !pid) return;
        await host.withBusy(async () => {
          await Promise.all(ids.map((lid) => api.restoreMeal(pid, lid)));
          await reloadAfterMutation(["plan", "trends"]);
        });
      }
    );
  }

  async function handleLogText(text, mealSlot = null) {
    const api = host.getApi();
    const pid = host.getPersonId();
    if (!api || !pid || !text) return false;
    state.quickTextDraft = text;
    const ok = await host.withBusy(async () => {
      await api.logText(pid, text, state.selectedDate, mealSlot);
      state.quickTextDraft = "";
      await reloadAfterMutation(["plan", "trends"]);
      return true;
    });
    if (ok === true) {
      host.flushPendingLiveRefresh();
      return true;
    }
    return false;
  }

  async function handleLogItem(itemPayload, dateStr = null) {
    const api = host.getApi();
    const pid = host.getPersonId();
    if (!api || !pid || !itemPayload) return;
    const targetDate = dateStr ?? state.selectedDate;
    await host.withBusy(async () => {
      await api.logItem(pid, itemPayload, targetDate);
      await reloadAfterMutation(["plan", "trends"]);
    });
    host.flushPendingLiveRefresh();
  }

  function handleOpenBarcode(opts = {}) {
    host.openBarcodeScanner({
      pickOnly: false,
      defaultSlot: opts.defaultSlot ?? state.selectedAiSlot ?? null,
      selectedDate: opts.selectedDate ?? state.selectedDate ?? null,
      onLogged: async () => {
        await reloadAfterMutation(["plan", "trends", "vault"]);
      },
    });
  }

  async function handleConfirmMeal(logId, promote = false) {
    const api = host.getApi();
    const pid = host.getPersonId();
    if (!api || !pid || !logId) return;
    await host.withBusy(async () => {
      await api.confirmMeal(pid, logId, Boolean(promote));
      await reloadAfterMutation(
        promote ? ["plan", "trends", "vault"] : ["plan", "trends"]
      );
    });
  }

  async function handleDeleteMeal(logIds) {
    const api = host.getApi();
    const pid = host.getPersonId();
    const ids = (Array.isArray(logIds) ? logIds : [logIds]).filter(Boolean);
    if (!api || !pid || !ids.length) return;
    await host.withBusy(async () => {
      await Promise.all(ids.map((lid) => api.deleteMeal(pid, lid)));
      if (state.addingToLogId && ids.includes(state.addingToLogId)) {
        state.addingToLogId = null;
      }
      if (state.editingItemId) {
        const found = findMealItemById(host.getDashboard(), state.editingItemId);
        if (found && ids.includes(found.meal.log_id)) {
          state.editingItemId = null;
          state.editReplacementFood = null;
          state.editDraft = null;
        }
      }
      await reloadAfterMutation(["plan", "trends"]);
      showMealDeletedUndo(ids);
    });
    host.flushPendingLiveRefresh();
  }

  async function handleUpdateMealSlot(logIds, mealSlot) {
    const api = host.getApi();
    const pid = host.getPersonId();
    const ids = (Array.isArray(logIds) ? logIds : [logIds]).filter(Boolean);
    if (!api || !pid || !ids.length || !mealSlot) return;
    await host.withBusy(async () => {
      await Promise.all(ids.map((lid) => api.updateMealSlot(pid, lid, mealSlot)));
      await reloadAfterMutation(["plan"]);
    });
  }

  async function handleAddMealItem(logId, pickerPayload) {
    const api = host.getApi();
    const pid = host.getPersonId();
    if (!api || !pid || !logId || !pickerPayload) return;
    const itemPayload = {
      ...(pickerPayload.food_id ? { food_id: pickerPayload.food_id } : {}),
      name: pickerPayload.name,
      quantity: pickerPayload.quantity,
      unit: pickerPayload.unit,
      state: pickerPayload.state,
    };
    await host.withBusy(async () => {
      await api.addMealItem(pid, logId, itemPayload);
      state.addingToLogId = null;
      await reloadAfterMutation(["plan", "trends"]);
    });
    host.flushPendingLiveRefresh();
  }

  async function handleRememberPortion(foodId, unit, grams, errorEl = null) {
    const api = host.getApi();
    const pid = host.getPersonId();
    const lang = host.getLanguage();
    const cleanUnit = String(unit || "").trim().toLowerCase();
    const numGrams = round1(Number(grams));

    if (
      !foodId ||
      !cleanUnit ||
      !Number.isFinite(numGrams) ||
      numGrams <= 0 ||
      numGrams > 10000
    ) {
      setInlineError(errorEl, t(lang, "validation_positive_number"));
      return;
    }
    if (!api || !pid) return;

    await host.withBusy(async () => {
      await api.overrideFood(pid, foodId, {
        custom_portions: { [cleanUnit]: numGrams },
        merge_custom_portions: true,
      });
      const unitLabel = formatUnitLabel(cleanUnit, 0, lang);
      host.showToast(
        t(lang, "portion_saved_toast", {
          unit: unitLabel,
          grams: formatNumber(numGrams, lang, 1),
        })
      );
      await reloadAfterMutation(["vault"]);
    });
  }

  async function handleSaveEditItem(logId, itemId, viewHost) {
    const api = host.getApi();
    const pid = host.getPersonId();
    const lang = host.getLanguage();
    if (!api || !pid || !logId || !itemId) return;

    const editRow = viewHost.querySelector(
      `[data-editing-item-id="${escapeAttrValue(itemId)}"]`
    );
    const qtyEl = editRow?.querySelector('[data-edit-field="qty"]');
    const unitEl = editRow?.querySelector('[data-edit-field="unit"]');
    const stateEl = editRow?.querySelector('[data-edit-field="state"]');
    const rememberCheckEl = editRow?.querySelector('[data-edit-field="remember-check"]');
    const portionGramsEl = editRow?.querySelector('[data-edit-field="portion-grams"]');
    const errorEl = editRow?.querySelector("[data-edit-error]");

    const qty = Number(qtyEl?.value ?? state.editDraft?.qty ?? 0);
    if (!Number.isFinite(qty) || qty <= 0) {
      setInlineError(errorEl, t(lang, "validation_positive_number"));
      qtyEl?.focus();
      return;
    }

    const unit = String(unitEl?.value ?? state.editDraft?.unit ?? "g").trim().toLowerCase();
    const prepState = String(
      stateEl?.value ?? state.editDraft?.state ?? "unspecified"
    ).trim();
    const replacementFoodId = state.editReplacementFood?.food_id || null;
    const shouldRemember = Boolean(rememberCheckEl?.checked);

    let rememberCandidate = null;
    if (shouldRemember) {
      const dashboard = host.getDashboard();
      const found = findMealItemById(dashboard, itemId);
      const activeFoodMeta = resolveItemFoodMeta(
        found?.item,
        dashboard?.food_meta,
        state.editReplacementFood
      );
      const customGramsRaw =
        portionGramsEl !== null && portionGramsEl !== undefined
          ? portionGramsEl.value
          : state.editDraft?.customPortionGrams;
      rememberCandidate = computeRememberPortionCandidate(
        found?.item,
        activeFoodMeta,
        qty,
        unit,
        customGramsRaw
      );
      if (
        !rememberCandidate ||
        !Number.isFinite(rememberCandidate.grams) ||
        rememberCandidate.grams <= 0 ||
        rememberCandidate.grams > 10000
      ) {
        setInlineError(errorEl, t(lang, "validation_positive_number"));
        portionGramsEl?.focus();
        return;
      }
    }

    setInlineError(errorEl, "");

    await host.withBusy(async () => {
      if (shouldRemember && rememberCandidate) {
        await api.overrideFood(pid, rememberCandidate.foodId, {
          custom_portions: {
            [rememberCandidate.unit]: rememberCandidate.grams,
          },
          merge_custom_portions: true,
        });
      }
      await api.updateMealItem(
        pid,
        logId,
        itemId,
        qty,
        unit,
        prepState,
        replacementFoodId
      );
      state.editingItemId = null;
      state.editReplacementFood = null;
      state.editDraft = null;
      if (shouldRemember && rememberCandidate) {
        host.showToast(
          t(lang, "portion_saved_toast", {
            unit: formatUnitLabel(rememberCandidate.unit, 0, lang),
            grams: formatNumber(rememberCandidate.grams, lang, 1),
          })
        );
      }
      await reloadAfterMutation(
        shouldRemember ? ["plan", "trends", "vault"] : ["plan", "trends"]
      );
    });
    host.flushPendingLiveRefresh();
  }

  async function handleDeleteMealItem(logId, itemId) {
    const api = host.getApi();
    const pid = host.getPersonId();
    if (!api || !pid || !logId || !itemId) return;

    await host.withBusy(async () => {
      const resp = await api.deleteMealItem(pid, logId, itemId);
      if (state.editingItemId === itemId) {
        state.editingItemId = null;
        state.editReplacementFood = null;
        state.editDraft = null;
      }
      await reloadAfterMutation(["plan", "trends"]);
      if (resp?.meal_deleted) {
        showMealDeletedUndo([logId]);
      }
    });
    host.flushPendingLiveRefresh();
  }

  async function handlePromotePlanMeal(planItemId, scale = 1.0) {
    const api = host.getApi();
    const pid = host.getPersonId();
    if (!api || !pid || !planItemId) return;
    await host.withBusy(async () => {
      await api.promotePlanMeal(pid, planItemId, Number(scale || 1.0));
      await reloadAfterMutation(["plan", "trends", "shopping"]);
    });
  }

  async function handleConfirmSwap(planItemId, instruction = "") {
    const api = host.getApi();
    const pid = host.getPersonId();
    if (!api || !pid || !planItemId) return;
    await host.withBusy(async () => {
      await api.swapPlanMeal(pid, planItemId, String(instruction || "").trim());
      state.swappingPlanItemId = null;
      state.swapInstructionDraft = "";
      await reloadAfterMutation(["plan", "trends", "shopping"]);
    });
    host.flushPendingLiveRefresh();
  }

  async function handleRebalance(opts = {}) {
    const api = host.getApi();
    const pid = host.getPersonId();
    const lang = host.getLanguage();
    if (!api || !pid) return;
    const payload = {
      ...(state.selectedDate ? { date: state.selectedDate } : {}),
      ...opts,
    };
    await host.withBusy(async () => {
      const resp = await api.rebalanceToday(pid, payload);
      const mode = resp?.rebalance?.mode || "";
      let toastKey = "rebalance_done_toast";
      if (mode === "multiday_smooth" || opts.spread_days) {
        toastKey = "rebalance_multiday_done_toast";
      } else if (mode === "budget_reached") {
        toastKey = "rebalance_budget_reached_toast";
      } else if (mode === "no_items") {
        toastKey = "rebalance_no_change_toast";
      }
      host.showToast(t(lang, toastKey));
      await reloadAfterMutation(["plan", "trends", "shopping"]);
    });
  }

  async function deleteMealFeedbackByTitle(normTitle) {
    const api = host.getApi();
    const pid = host.getPersonId();
    const lang = host.getLanguage();
    if (!api || !pid || !normTitle) return;

    await host.withBusy(async () => {
      let feedbackId = state.feedbackByTitle[normTitle]?.feedback_id || null;
      if (!feedbackId) {
        const prefsResp = await api.getPreferences(pid);
        const match = (prefsResp?.feedback || []).find(
          (fb) => String(fb.title || "").trim().toLowerCase() === normTitle
        );
        feedbackId = match?.feedback_id || null;
      }
      if (feedbackId) {
        await api.deleteMealFeedback(pid, feedbackId);
      }
      delete state.feedbackByTitle[normTitle];
      host.markDirty(["plan", "preferences"]);
      host.showToast(t(lang, "feedback_deleted_toast"));
      host.requestViewRender();
    });
  }

  async function saveMealFeedback(title, rating) {
    const api = host.getApi();
    const pid = host.getPersonId();
    const lang = host.getLanguage();
    const normTitle = String(title || "").trim().toLowerCase();
    if (!api || !pid || !normTitle || !rating) return;

    await host.withBusy(async () => {
      const resp = await api.setMealFeedback(pid, title, rating);
      const savedId =
        resp?.feedback?.feedback_id ||
        state.feedbackByTitle[normTitle]?.feedback_id ||
        null;
      state.feedbackByTitle[normTitle] = {
        feedback_id: savedId,
        rating,
      };
      host.markDirty(["plan", "preferences"]);
      host.showToast(t(lang, "feedback_saved_toast"));
      host.requestViewRender();
    });
  }

  function handleMealFeedbackClick(btn, title, rating) {
    const normTitle = String(title || "").trim().toLowerCase();
    if (!normTitle || !rating) return;
    const existing = state.feedbackByTitle[normTitle];
    if (existing && existing.rating === rating) {
      deleteMealFeedbackByTitle(normTitle);
      return;
    }
    if (rating === "never_suggest") {
      const lang = host.getLanguage();
      handleTwoTapConfirmClick(btn, {
        lang,
        confirmLabel: t(lang, "confirm_delete_btn"),
        onConfirm: () => {
          saveMealFeedback(title, rating);
        },
      });
      return;
    }
    saveMealFeedback(title, rating);
  }

  async function handleSaveWeight(viewHost) {
    const api = host.getApi();
    const pid = host.getPersonId();
    const lang = host.getLanguage();
    if (!api || !pid) return;

    const inputEl = viewHost.querySelector("#diary-weight-input");
    const errorEl = viewHost.querySelector("[data-weight-error]");
    const rawVal = inputEl?.value ?? state.weightDraft;
    const weightVal = Number(rawVal);

    if (!Number.isFinite(weightVal) || weightVal < 20 || weightVal > 350) {
      setInlineError(errorEl, t(lang, "validation_weight_range"));
      inputEl?.focus();
      return;
    }

    setInlineError(errorEl, "");
    await host.withBusy(async () => {
      await api.logWeight(pid, weightVal, state.selectedDate);
      state.showManualWeight = false;
      state.weightDraft = null;
      await reloadAfterMutation(["trends"]);
    });
    host.flushPendingLiveRefresh();
  }

  function patchInlineEditLiveState(
    viewHost,
    itemId,
    { forceRebuildRemember = false } = {}
  ) {
    const dashboard = host.getDashboard();
    const lang = host.getLanguage();
    const found = findMealItemById(dashboard, itemId);
    if (!found) return;

    const editRow = viewHost.querySelector(
      `[data-editing-item-id="${escapeAttrValue(itemId)}"]`
    );
    if (!editRow) return;

    const activeFoodMeta = resolveItemFoodMeta(
      found.item,
      dashboard?.food_meta,
      state.editReplacementFood
    );
    const draft = state.editDraft || {};
    const previewEl = editRow.querySelector("[data-edit-preview]");
    if (previewEl) {
      const previewText = formatInlineEditPreview(
        found.item,
        activeFoodMeta,
        state.editReplacementFood,
        draft.qty,
        draft.unit,
        draft.state,
        draft.customPortionGrams,
        lang
      );
      previewEl.textContent = previewText;
      previewEl.hidden = !previewText;
    }

    const candidate = computeRememberPortionCandidate(
      found.item,
      activeFoodMeta,
      draft.qty,
      draft.unit,
      draft.customPortionGrams
    );
    const rememberHost = editRow.querySelector("[data-edit-remember-host]");
    if (!rememberHost) return;

    if (!candidate) {
      rememberHost.hidden = true;
      if (forceRebuildRemember) {
        rememberHost.innerHTML = "";
      }
      return;
    }
    rememberHost.hidden = false;

    const labelSpan = rememberHost.querySelector("[data-remember-text]");
    if (!labelSpan || forceRebuildRemember) {
      rememberHost.innerHTML = renderRememberPortionInnerHtml(
        candidate,
        itemId,
        Boolean(draft.rememberPortion),
        lang,
        host.isBusy()
      );
      return;
    }
    labelSpan.textContent = t(lang, "remember_portion_label", {
      unit: formatUnitLabel(candidate.unit, 0, lang),
      grams: formatNumber(candidate.grams, lang, 1),
    });
    const saveChipBtn = rememberHost.querySelector('[data-action="remember-portion"]');
    if (saveChipBtn) {
      saveChipBtn.setAttribute("data-food-id", candidate.foodId);
      saveChipBtn.setAttribute("data-unit", candidate.unit);
      saveChipBtn.setAttribute("data-grams", String(candidate.grams));
    }
  }

  async function mountInlinePickers(viewHost, token, signal) {
    const addHost = state.addingToLogId
      ? viewHost.querySelector(
          `[data-diary-add-picker-host="${escapeAttrValue(state.addingToLogId)}"]`
        )
      : null;
    const editHost = state.editingItemId
      ? viewHost.querySelector(
          `[data-diary-edit-picker-host="${escapeAttrValue(state.editingItemId)}"]`
        )
      : null;

    if (!addHost && !editHost) return;

    const { mountFoodPicker } = await import("../components/food-picker.js");
    if (signal.aborted || token !== renderToken) return;

    const api = host.getApi();
    const personId = host.getPersonId();
    const language = host.getLanguage();

    if (addHost && addHost.isConnected) {
      const targetLogId = state.addingToLogId;
      const addHandle = mountFoodPicker(
        addHost,
        {
          api,
          personId,
          language,
          placeholder: t(language, "add_item_placeholder"),
          allowExternal: true,
          defaultIncludeExternal: false,
          allowBarcode: true,
          allowFreeText: true,
          showQuantityControls: true,
          showStateControl: true,
          includeUnspecifiedState: true,
          alwaysShowQuantityControls: true,
          compact: true,
          submitLabel: t(language, "add_item_submit_btn"),
          showCancel: true,
        },
        {
          onCancel: () => {
            state.addingToLogId = null;
            host.requestViewRender();
            host.flushPendingLiveRefresh();
          },
          onBarcodeClick: (pickerHandle) => {
            host.openBarcodeScanner({
              pickOnly: true,
              onPicked: (food) => {
                if (food) pickerHandle.selectFood(food);
              },
            });
          },
          onSubmit: async (payload) => {
            await handleAddMealItem(targetLogId, payload);
          },
        }
      );
      activePickerHandles.push(addHandle);
    }

    if (editHost && editHost.isConnected) {
      const editHandle = mountFoodPicker(
        editHost,
        {
          api,
          personId,
          language,
          placeholder: t(language, "replace_food_placeholder"),
          allowExternal: true,
          allowBarcode: true,
          allowFreeText: false,
          showQuantityControls: false,
          showStateControl: false,
          compact: true,
          clearOnPick: true,
        },
        {
          onBarcodeClick: (pickerHandle) => {
            host.openBarcodeScanner({
              pickOnly: true,
              onPicked: (food) => {
                if (food) pickerHandle.selectFood(food);
              },
            });
          },
          onPick: (food) => {
            if (!food) return;
            state.editReplacementFood = food;
            if (state.editDraft) {
              if (VALID_PREP_STATES.has(food.preparation_state)) {
                state.editDraft.state = food.preparation_state;
              }
              state.editDraft.customPortionGrams = null;
              state.editDraft.rememberPortion = false;
            }
            host.requestViewRender();
          },
        }
      );
      activePickerHandles.push(editHandle);
    }
  }

  function bindDelegatedEvents(viewHost, signal) {
    viewHost.addEventListener(
      "click",
      (ev) => {
        const actionEl = ev.target?.closest?.("[data-action]");
        if (!actionEl || !viewHost.contains(actionEl)) return;
        const action = actionEl.getAttribute("data-action");
        if (!action) return;

        const dashboard = host.getDashboard();
        const todayIso = getTodayIso();
        const activeDate = state.selectedDate || dashboard?.date || todayIso;

        switch (action) {
          case "prev-day": {
            setSelectedDate(shiftIsoDate(activeDate, -1));
            break;
          }
          case "next-day": {
            if (activeDate < todayIso) {
              setSelectedDate(shiftIsoDate(activeDate, 1));
            }
            break;
          }
          case "back-to-today": {
            setSelectedDate(null);
            break;
          }
          case "set-pie-mode": {
            const mode = actionEl.getAttribute("data-mode");
            if (mode === "consumed" || mode === "target") {
              state.macroPieMode = mode;
              host.requestViewRender();
            }
            break;
          }
          case "rebalance-today": {
            handleRebalance({});
            break;
          }
          case "rebalance-multiday": {
            handleRebalance({ spread_days: 3 });
            break;
          }
          case "promote-plan-meal": {
            const planItemId = actionEl.getAttribute("data-plan-item-id");
            const scale = Number(actionEl.getAttribute("data-scale") || 1.0);
            handlePromotePlanMeal(planItemId, scale);
            break;
          }
          case "start-swap": {
            const planItemId = actionEl.getAttribute("data-plan-item-id");
            state.swappingPlanItemId = planItemId || null;
            state.swapInstructionDraft = "";
            state.editingItemId = null;
            state.editReplacementFood = null;
            state.editDraft = null;
            state.addingToLogId = null;
            host.requestViewRender();
            break;
          }
          case "cancel-swap": {
            state.swappingPlanItemId = null;
            state.swapInstructionDraft = "";
            host.requestViewRender();
            host.flushPendingLiveRefresh();
            break;
          }
          case "confirm-swap": {
            const planItemId = actionEl.getAttribute("data-plan-item-id");
            const swapInput = viewHost.querySelector(
              `[data-swap-input="${escapeAttrValue(planItemId)}"]`
            );
            handleConfirmSwap(
              planItemId,
              swapInput?.value ?? state.swapInstructionDraft
            );
            break;
          }
          case "meal-feedback": {
            const title = actionEl.getAttribute("data-title");
            const rating = actionEl.getAttribute("data-rating");
            handleMealFeedbackClick(actionEl, title, rating);
            break;
          }
          case "confirm-meal": {
            const logId = actionEl.getAttribute("data-log-id");
            const promote = actionEl.getAttribute("data-promote") === "1";
            handleConfirmMeal(logId, promote);
            break;
          }
          case "delete-meal": {
            const rawIds = actionEl.getAttribute("data-log-ids") || "";
            const logIds = rawIds.split(",").filter(Boolean);
            const confirmLang = host.getLanguage();
            handleTwoTapConfirmClick(actionEl, {
              lang: confirmLang,
              confirmLabel: t(confirmLang, "confirm_delete_btn"),
              onConfirm: () => {
                handleDeleteMeal(logIds);
              },
            });
            break;
          }
          case "start-add-item": {
            const logId = actionEl.getAttribute("data-log-id") || null;
            state.addingToLogId = state.addingToLogId === logId ? null : logId;
            if (state.addingToLogId) {
              state.editingItemId = null;
              state.editReplacementFood = null;
              state.editDraft = null;
              state.swappingPlanItemId = null;
              state.swapInstructionDraft = "";
            } else {
              host.flushPendingLiveRefresh();
            }
            host.requestViewRender();
            break;
          }
          case "start-edit-item": {
            const itemId = actionEl.getAttribute("data-item-id");
            const found = findMealItemById(dashboard, itemId);
            if (!found) break;
            state.editingItemId = itemId;
            state.editReplacementFood = null;
            state.editDraft = {
              qty: found.item.input_quantity,
              unit: String(found.item.input_unit || "g").trim().toLowerCase(),
              state: VALID_PREP_STATES.has(found.item.input_state)
                ? found.item.input_state
                : "ready_to_eat",
              rememberPortion: false,
              customPortionGrams: null,
            };
            state.addingToLogId = null;
            state.swappingPlanItemId = null;
            state.swapInstructionDraft = "";
            host.requestViewRender();
            break;
          }
          case "cancel-edit-item": {
            state.editingItemId = null;
            state.editReplacementFood = null;
            state.editDraft = null;
            host.requestViewRender();
            host.flushPendingLiveRefresh();
            break;
          }
          case "clear-edit-replacement": {
            state.editReplacementFood = null;
            if (state.editDraft) {
              state.editDraft.customPortionGrams = null;
              state.editDraft.rememberPortion = false;
            }
            host.requestViewRender();
            break;
          }
          case "save-edit-item": {
            const logId = actionEl.getAttribute("data-log-id");
            const itemId = actionEl.getAttribute("data-item-id");
            handleSaveEditItem(logId, itemId, viewHost);
            break;
          }
          case "remove-meal-item": {
            const logId = actionEl.getAttribute("data-log-id");
            const itemId = actionEl.getAttribute("data-item-id");
            const confirmLang = host.getLanguage();
            handleTwoTapConfirmClick(actionEl, {
              lang: confirmLang,
              confirmLabel: t(confirmLang, "confirm_delete_btn"),
              onConfirm: () => {
                handleDeleteMealItem(logId, itemId);
              },
            });
            break;
          }
          case "remember-portion": {
            const foodId = actionEl.getAttribute("data-food-id");
            const unit = actionEl.getAttribute("data-unit");
            const itemId = actionEl.getAttribute("data-item-id");
            const editRow = itemId
              ? viewHost.querySelector(
                  `[data-editing-item-id="${escapeAttrValue(itemId)}"]`
                )
              : null;
            const portionGramsEl = editRow?.querySelector(
              '[data-edit-field="portion-grams"]'
            );
            const grams =
              portionGramsEl !== null && portionGramsEl !== undefined
                ? portionGramsEl.value
                : actionEl.getAttribute("data-grams");
            const errorEl = editRow?.querySelector("[data-edit-error]") || null;
            handleRememberPortion(foodId, unit, grams, errorEl);
            break;
          }
          case "toggle-manual-weight": {
            state.showManualWeight = !state.showManualWeight;
            if (!state.showManualWeight) {
              state.weightDraft = null;
              host.flushPendingLiveRefresh();
            }
            host.requestViewRender();
            break;
          }
          case "save-weight": {
            handleSaveWeight(viewHost);
            break;
          }
          default:
            break;
        }
      },
      { signal }
    );

    viewHost.addEventListener(
      "change",
      (ev) => {
        const target = ev.target;
        if (!target) return;

        if (target.id === "diary-date-input") {
          setSelectedDate(target.value);
          return;
        }

        if (target.getAttribute?.("data-action") === "change-meal-slot") {
          const rawIds = target.getAttribute("data-log-ids") || "";
          const logIds = rawIds.split(",").filter(Boolean);
          const newSlot = target.value;
          if (logIds.length && newSlot) {
            handleUpdateMealSlot(logIds, newSlot);
          }
          return;
        }

        const editField = target.getAttribute?.("data-edit-field");
        if (editField && state.editingItemId && state.editDraft) {
          if (editField === "unit") {
            const dashboard = host.getDashboard();
            const found = findMealItemById(dashboard, state.editingItemId);
            const activeFoodMeta = resolveItemFoodMeta(
              found?.item,
              dashboard?.food_meta,
              state.editReplacementFood
            );
            const prevUnit = state.editDraft.unit || "g";
            const nextUnit = String(target.value || "g").trim().toLowerCase();
            const adaptedQty = adaptQuantityForUnitSwitch(
              state.editDraft.qty,
              prevUnit,
              nextUnit,
              activeFoodMeta
            );
            state.editDraft.unit = nextUnit;
            state.editDraft.qty = adaptedQty;
            state.editDraft.customPortionGrams = null;
            state.editDraft.rememberPortion = false;
            const editRow = target.closest?.("[data-editing-item-id]");
            const qtyEl = editRow?.querySelector('[data-edit-field="qty"]');
            if (qtyEl) qtyEl.value = String(adaptedQty);
            patchInlineEditLiveState(viewHost, state.editingItemId, {
              forceRebuildRemember: true,
            });
          } else if (editField === "state") {
            state.editDraft.state = target.value || "unspecified";
            patchInlineEditLiveState(viewHost, state.editingItemId);
          } else if (editField === "remember-check") {
            state.editDraft.rememberPortion = Boolean(target.checked);
          }
        }
      },
      { signal }
    );

    viewHost.addEventListener(
      "input",
      (ev) => {
        const target = ev.target;
        if (!target) return;

        if (target.hasAttribute?.("data-swap-input")) {
          state.swapInstructionDraft = target.value;
          return;
        }

        if (target.id === "diary-weight-input") {
          state.weightDraft = target.value;
          setInlineError(viewHost.querySelector("[data-weight-error]"), "");
          return;
        }

        const editField = target.getAttribute?.("data-edit-field");
        if (editField && state.editingItemId && state.editDraft) {
          const editRow = target.closest?.("[data-editing-item-id]");
          setInlineError(editRow?.querySelector("[data-edit-error]"), "");
          if (editField === "qty") {
            state.editDraft.qty = target.value;
            patchInlineEditLiveState(viewHost, state.editingItemId);
          } else if (editField === "portion-grams") {
            state.editDraft.customPortionGrams = target.value;
            patchInlineEditLiveState(viewHost, state.editingItemId);
          }
        }
      },
      { signal }
    );

    viewHost.addEventListener(
      "keydown",
      (ev) => {
        if (ev.key !== "Enter") return;
        const target = ev.target;
        if (!target) return;

        if (target.hasAttribute?.("data-swap-input")) {
          ev.preventDefault();
          const planItemId = target.getAttribute("data-swap-input");
          handleConfirmSwap(planItemId, target.value);
          return;
        }

        if (target.id === "diary-weight-input") {
          ev.preventDefault();
          handleSaveWeight(viewHost);
          return;
        }

        const editField = target.getAttribute?.("data-edit-field");
        if (editField === "qty" && state.editingItemId) {
          ev.preventDefault();
          const logId = target.getAttribute("data-log-id");
          const itemId = target.getAttribute("data-item-id");
          handleSaveEditItem(logId, itemId, viewHost);
        }
      },
      { signal }
    );
  }

  function render(viewHost) {
    if (!viewHost) return;
    _lastViewHost = viewHost;
    teardownWidgets({ closeModal: false });

    const dashboard = host.getDashboard();
    const language = host.getLanguage();
    const busy = host.isBusy();

    if (!dashboard) {
      viewHost.innerHTML = `
        <div class="bootstrap-loading">
          <span class="spinner" aria-hidden="true"></span>
          <span>${escapeHtml(t(language, "loading"))}</span>
        </div>
      `;
      return;
    }

    hydrateFeedbackIfNeeded(dashboard);

    const token = ++renderToken;
    viewAbortController = new AbortController();
    const { signal } = viewAbortController;

    renderDiaryView(viewHost, {
      dashboard,
      state,
      language,
      busy,
    });

    const quickLogHost = viewHost.querySelector("#quick-log-host");
    if (quickLogHost) {
      quickBarHandle = renderQuickLogBar(
        quickLogHost,
        {
          language,
          llmEnabled: Boolean(dashboard.llm_enabled),
          mealSlots: dashboard.person?.meal_slots || [],
          personId: host.getPersonId() || dashboard.person?.person_id || null,
          busy,
          selectedAiSlot: state.selectedAiSlot,
          quickTextDraft: state.quickTextDraft,
          selectedDate: state.selectedDate,
        },
        {
          api: host.getApi(),
          isBusy: () => host.isBusy(),
          getModalHost: () => host.getModalHost(),
          setActiveModal: (modalHandle) => host.setActiveModal(modalHandle),
          onLogText: (text, slot) => handleLogText(text, slot),
          onLogItem: (itemPayload, dateStr) => handleLogItem(itemPayload, dateStr),
          onOpenBarcode: (opts) => handleOpenBarcode(opts),
          onSelectAiSlot: (slot) => {
            state.selectedAiSlot = slot || null;
          },
          onQuickTextChange: (val) => {
            const prevNonEmpty = (state.quickTextDraft || "").trim().length > 0;
            state.quickTextDraft = val || "";
            const nextNonEmpty = state.quickTextDraft.trim().length > 0;
            if (prevNonEmpty && !nextNonEmpty) {
              host.flushPendingLiveRefresh();
            }
          },
          onManualModalClosed: () => {
            host.flushPendingLiveRefresh();
          },
          onError: (msg) => {
            host.setError(msg || t(host.getLanguage(), "err_action_failed"));
          },
        }
      );
    }

    bindDelegatedEvents(viewHost, signal);

    mountInlinePickers(viewHost, token, signal).catch((err) => {
      if (!signal.aborted && token === renderToken) {
        host.setError(err?.message || t(host.getLanguage(), "err_action_failed"));
      }
    });
  }

  function unmount() {
    teardownWidgets({ closeModal: true });
  }

  return {
    state,
    resetForPerson,
    isEditing,
    markDirty,
    load,
    render,
    unmount,
    getSelectedDate,
    setSelectedDate,
  };
}
