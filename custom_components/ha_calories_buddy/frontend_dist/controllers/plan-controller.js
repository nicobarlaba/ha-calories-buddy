/** Plan Tab Controller: Menu + lazy Workouts sub-tab, pre-parsed plan JSON, accessible modals, and Promise.all reloads */
import { t } from "../i18n/index.js";
import { escapeHtml, parseJsonSafe } from "../utils.js";
import {
  renderOverwriteConfirmModal,
  renderPlanSubtabBar,
  renderPlanView,
  renderRecipeModal,
} from "../views/plan-view.js";

const CACHE_TTL_MS = 60_000;

let _modalModulePromise = null;
let _workoutsModule = null;
let _workoutsModulePromise = null;

function loadModalModule() {
  if (!_modalModulePromise) {
    _modalModulePromise = import("../components/modal.js").catch((err) => {
      _modalModulePromise = null;
      throw err;
    });
  }
  return _modalModulePromise;
}

function loadWorkoutsSubviewModule() {
  if (_workoutsModule) {
    return Promise.resolve(_workoutsModule);
  }
  if (!_workoutsModulePromise) {
    _workoutsModulePromise = import("../views/workouts-subview.js")
      .then((mod) => {
        _workoutsModule = mod;
        return mod;
      })
      .catch((err) => {
        _workoutsModulePromise = null;
        throw err;
      });
  }
  return _workoutsModulePromise;
}

function isCacheFresh(loaded, dirty, loadedAt) {
  return Boolean(loaded && !dirty && Date.now() - loadedAt < CACHE_TTL_MS);
}

/** Parse ingredients_json and recipe_json ONCE on WS receive so render() does 0 JSON.parse calls. */
function hydratePlanItem(item) {
  if (!item || typeof item !== "object") return item;
  const fallbackIngredients = Array.isArray(item.ingredients) ? item.ingredients : [];
  const parsedIngredients = Array.isArray(item._parsedIngredients)
    ? item._parsedIngredients
    : parseJsonSafe(item.ingredients_json, fallbackIngredients);

  const fallbackRecipe = {
    prep_minutes: Number(item.prep_minutes || 20),
    steps: Array.isArray(item.steps) ? item.steps : [],
    tips: typeof item.tips === "string" ? item.tips : "",
  };
  const rawRecipe =
    item._parsedRecipe && typeof item._parsedRecipe === "object"
      ? item._parsedRecipe
      : parseJsonSafe(item.recipe_json, fallbackRecipe);
  const safeRecipe = rawRecipe && typeof rawRecipe === "object" ? rawRecipe : fallbackRecipe;

  return {
    ...item,
    _parsedIngredients: Array.isArray(parsedIngredients) ? parsedIngredients : [],
    _parsedRecipe: {
      prep_minutes: Number(safeRecipe.prep_minutes || item.prep_minutes || 20),
      steps: Array.isArray(safeRecipe.steps) ? safeRecipe.steps : [],
      tips: typeof safeRecipe.tips === "string" ? safeRecipe.tips : "",
    },
  };
}

function hydratePlan(plan) {
  if (!plan || typeof plan !== "object") return null;
  return {
    ...plan,
    days: (plan.days || []).map((day) => ({
      ...day,
      items: (day.items || []).map(hydratePlanItem),
    })),
  };
}

function hydrateSuggestion(sug) {
  if (!sug || typeof sug !== "object") return sug;
  return {
    ...sug,
    _parsedIngredients: Array.isArray(sug.ingredients) ? sug.ingredients : [],
    _parsedRecipe: {
      prep_minutes: Number(sug.prep_minutes || 20),
      steps: Array.isArray(sug.steps) ? sug.steps : [],
      tips: typeof sug.tips === "string" ? sug.tips : "",
    },
  };
}

function stripParsedFields(sug) {
  if (!sug || typeof sug !== "object") return sug;
  const {
    _parsedIngredients: _omitIngs,
    _parsedRecipe: _omitRec,
    ...clean
  } = sug;
  return clean;
}

function pickSelectedPlanDate(plan, currentDate, dashboardDate) {
  const days = plan?.days || [];
  if (!days.length) return null;
  if (currentDate && days.some((d) => d.plan_date === currentDate)) {
    return currentDate;
  }
  if (dashboardDate && days.some((d) => d.plan_date === dashboardDate)) {
    return dashboardDate;
  }
  return days[0].plan_date;
}

function syncFeedbackMaps(feedbackList) {
  const byTitle = {};
  const idsByTitle = {};
  for (const fb of feedbackList || []) {
    const key = String(fb?.title || "").trim().toLowerCase();
    if (!key) continue;
    if (fb.rating) byTitle[key] = fb.rating;
    if (fb.feedback_id) idsByTitle[key] = fb.feedback_id;
  }
  return { byTitle, idsByTitle };
}

function renderLoadingHtml(lang) {
  return `
    <div class="bootstrap-loading" role="status" aria-live="polite">
      <span class="spinner" aria-hidden="true"></span>
      <span>${escapeHtml(t(lang, "loading"))}</span>
    </div>
  `;
}

export function createPlanController(host) {
  const state = {
    subTab: "menu",
    plan: null,
    selectedDate: null,
    showGenerateForm: false,
    showSuggestForm: false,
    generateDraft: { days: 7, meal_prep_mode: false, notes: "" },
    suggestDraft: { meal_slot: "", max_cook_minutes: 25, budget_mode: "auto", hint: "" },
    suggestions: [],
    suggestMeta: null,
    suggestBudgetMode: "auto",
    swappingItemId: null,
    feedbackByTitle: {},
    feedbackIdsByTitle: {},
    feedbackLoaded: false,
    feedbackDirty: true,
    planLoaded: false,
    planDirty: true,
    planLoadedAt: 0,
    planLoading: false,
    errors: {
      generate: null,
      suggest: null,
    },
    workouts: {
      data: null,
      showForm: false,
      formDraft: {
        weekday: 0,
        activity_type: "strength",
        title: "",
        duration_min: 60,
        time_of_day: "18:00",
        estimated_kcal: "",
      },
      loaded: false,
      dirty: true,
      loadedAt: 0,
      loading: false,
      error: null,
    },
  };

  let renderAbort = null;
  let activeModal = null;
  let modalOpenSeq = 0;
  let pendingSubtabFocus = null;
  let mounted = false;

  function teardownViewListeners() {
    if (renderAbort) {
      renderAbort.abort();
      renderAbort = null;
    }
  }

  function closeOwnedModal({ flush = false } = {}) {
    modalOpenSeq += 1;
    const handle = activeModal;
    activeModal = null;
    if (!handle) return;
    host.setActiveModal?.(null);
    handle.close?.();
    if (flush) {
      host.flushPendingLiveRefresh?.();
    }
  }

  async function openModal({ title, ariaLabel = "", initialFocusSelector = null, populate }) {
    const modalHost = host.getModalHost?.();
    if (!modalHost) return null;
    const lang = host.getLanguage();
    const openPid = host.getPersonId?.();
    const openSeq = ++modalOpenSeq;
    let mod;
    try {
      mod = await loadModalModule();
    } catch (err) {
      if (mounted && host.getPersonId?.() === openPid) {
        host.setError(err?.message || t(lang, "err_generic"));
      }
      return null;
    }
    if (!mounted || openSeq !== modalOpenSeq || host.getPersonId?.() !== openPid) {
      return null;
    }
    const prevHandle = activeModal;
    activeModal = null;
    if (prevHandle) {
      host.setActiveModal?.(null);
      prevHandle.close?.();
    }
    const currentLang = host.getLanguage();
    const handle = mod.openAccessibleModal(modalHost, {
      title,
      ariaLabel,
      language: currentLang,
      initialFocusSelector,
      closeOnBackdrop: true,
      onClose: () => {
        if (activeModal === handle) {
          activeModal = null;
          host.setActiveModal?.(null);
          host.flushPendingLiveRefresh?.();
        }
      },
    });
    activeModal = handle;
    host.setActiveModal?.(handle);
    populate(handle, currentLang);
    return handle;
  }

  function openRecipeModal(item) {
    if (!item) return;
    const title = `🍽️ ${String(item.title || t(host.getLanguage(), "recipe_btn"))}`;
    openModal({
      title,
      populate: (modal, lang) => renderRecipeModal(modal, item, lang),
    });
  }

  function openOverwriteConfirmModal(opts) {
    const lang = host.getLanguage();
    openModal({
      title: t(lang, "plan_overwrite_title"),
      initialFocusSelector: "#plan-overwrite-cancel-btn",
      populate: (modal, currentLang) =>
        renderOverwriteConfirmModal(modal, currentLang, () => {
          closeOwnedModal({ flush: false });
          executeGeneratePlan(opts);
        }),
    });
  }

  function resetForPerson() {
    closeOwnedModal({ flush: false });
    host.nextReqSeq?.("plan_menu");
    host.nextReqSeq?.("plan_workouts");
    state.plan = null;
    state.selectedDate = null;
    state.showGenerateForm = false;
    state.showSuggestForm = false;
    state.generateDraft = { days: 7, meal_prep_mode: false, notes: "" };
    state.suggestDraft = { meal_slot: "", max_cook_minutes: 25, budget_mode: "auto", hint: "" };
    state.suggestions = [];
    state.suggestMeta = null;
    state.swappingItemId = null;
    state.feedbackByTitle = {};
    state.feedbackIdsByTitle = {};
    state.feedbackLoaded = false;
    state.feedbackDirty = true;
    state.planLoaded = false;
    state.planDirty = true;
    state.planLoadedAt = 0;
    state.planLoading = false;
    state.errors.generate = null;
    state.errors.suggest = null;
    state.workouts.data = null;
    state.workouts.showForm = false;
    state.workouts.formDraft = {
      weekday: 0,
      activity_type: "strength",
      title: "",
      duration_min: 60,
      time_of_day: "18:00",
      estimated_kcal: "",
    };
    state.workouts.loaded = false;
    state.workouts.dirty = true;
    state.workouts.loadedAt = 0;
    state.workouts.loading = false;
    state.workouts.error = null;
  }

  function isEditing() {
    if (activeModal && activeModal.isOpen?.()) return true;
    if (state.subTab === "workouts") {
      return Boolean(state.workouts.showForm);
    }
    return Boolean(
      state.showGenerateForm ||
        state.showSuggestForm ||
        state.swappingItemId
    );
  }

  function markDirty(tab = null) {
    if (!tab || tab === "plan" || tab === "all") {
      state.planDirty = true;
      state.feedbackDirty = true;
      state.workouts.dirty = true;
      return;
    }
    if (tab === "menu") {
      state.planDirty = true;
      state.feedbackDirty = true;
    } else if (tab === "workouts") {
      state.workouts.dirty = true;
    } else if (tab === "feedback" || tab === "preferences") {
      state.feedbackDirty = true;
    } else {
      state.planDirty = true;
      state.feedbackDirty = true;
      state.workouts.dirty = true;
    }
  }

  async function loadPlan({ force = false } = {}) {
    const api = host.getApi?.();
    const pid = host.getPersonId?.();
    if (!api || !pid) return;

    const needPlan =
      force || !isCacheFresh(state.planLoaded, state.planDirty, state.planLoadedAt);
    const needFeedback = force || !state.feedbackLoaded || state.feedbackDirty;
    if (!needPlan && !needFeedback) return;

    const seq = host.nextReqSeq("plan_menu");
    if (needPlan) {
      state.planLoading = true;
      if (!state.planLoaded) {
        host.requestViewRender();
      }
    }

    try {
      const [planResp, prefResp] = await Promise.all([
        needPlan ? api.getPlan(pid) : Promise.resolve(null),
        needFeedback ? api.getPreferences(pid).catch(() => null) : Promise.resolve(null),
      ]);

      if (!host.isCurrentReq("plan_menu", seq) || host.getPersonId() !== pid) {
        return;
      }

      if (needPlan) {
        state.plan = hydratePlan(planResp?.plan || null);
        state.selectedDate = pickSelectedPlanDate(
          state.plan,
          state.selectedDate,
          host.getDashboard()?.date
        );
        state.planLoaded = true;
        state.planDirty = false;
        state.planLoadedAt = Date.now();
      }

      if (prefResp) {
        const { byTitle, idsByTitle } = syncFeedbackMaps(prefResp.feedback || []);
        state.feedbackByTitle = byTitle;
        state.feedbackIdsByTitle = idsByTitle;
        state.feedbackLoaded = true;
        state.feedbackDirty = false;
      }
    } catch (err) {
      if (!host.isCurrentReq("plan_menu", seq) || host.getPersonId() !== pid) {
        return;
      }
      host.setError(err?.message || t(host.getLanguage(), "err_load_plan"));
    } finally {
      if (host.isCurrentReq("plan_menu", seq)) {
        state.planLoading = false;
        host.requestViewRender();
      }
    }
  }

  async function loadWorkouts({ force = false } = {}) {
    const api = host.getApi?.();
    const pid = host.getPersonId?.();
    if (!api || !pid) return;

    const needFetch =
      force ||
      !isCacheFresh(
        state.workouts.loaded,
        state.workouts.dirty,
        state.workouts.loadedAt
      );
    if (!needFetch && _workoutsModule) return;

    const seq = host.nextReqSeq("plan_workouts");
    state.workouts.loading = true;
    if (!state.workouts.loaded || !_workoutsModule) {
      host.requestViewRender();
    }

    try {
      const [, workoutsResp] = await Promise.all([
        loadWorkoutsSubviewModule(),
        needFetch ? api.getWorkouts(pid) : Promise.resolve(null),
      ]);

      if (!host.isCurrentReq("plan_workouts", seq) || host.getPersonId() !== pid) {
        return;
      }

      if (needFetch) {
        state.workouts.data = workoutsResp || null;
        state.workouts.loaded = true;
        state.workouts.dirty = false;
        state.workouts.loadedAt = Date.now();
      }
    } catch (err) {
      if (!host.isCurrentReq("plan_workouts", seq) || host.getPersonId() !== pid) {
        return;
      }
      host.setError(err?.message || t(host.getLanguage(), "err_load_workouts"));
    } finally {
      if (host.isCurrentReq("plan_workouts", seq)) {
        state.workouts.loading = false;
        host.requestViewRender();
      }
    }
  }

  async function load({ force = false, tab = null } = {}) {
    if (tab === "menu" || tab === "workouts") {
      state.subTab = tab;
    }
    if (state.subTab === "workouts") {
      await loadWorkouts({ force });
      return;
    }
    await loadPlan({ force });
  }

  function executeGeneratePlan(opts) {
    return host.withBusy(async () => {
      const pid = host.getPersonId();
      if (!pid) return;
      const resp = await host.getApi().generatePlan(pid, opts);
      if (host.getPersonId() !== pid) return;
      state.plan = hydratePlan(resp?.plan || null);
      state.planLoaded = true;
      state.planDirty = false;
      state.planLoadedAt = Date.now();
      state.selectedDate = pickSelectedPlanDate(
        state.plan,
        null,
        host.getDashboard()?.date
      );
      state.showGenerateForm = false;
      state.generateDraft = { days: 7, meal_prep_mode: false, notes: "" };
      state.swappingItemId = null;
      state.errors.generate = null;
      host.markDirty(["diary", "shopping"]);
      await host.reloadDashboard();
      host.requestViewRender();
    });
  }

  function onSwitchPlanSubTab(subTab) {
    const next = subTab === "workouts" ? "workouts" : "menu";
    const changed = next !== state.subTab;
    state.subTab = next;
    state.errors.generate = null;
    state.errors.suggest = null;
    state.workouts.error = null;
    if (changed) {
      if (!isEditing()) {
        host.flushPendingLiveRefresh?.();
      }
      host.requestViewRender();
    }
    load({ force: false });
  }

  function onUpdateGenerateDraft(patch = {}) {
    state.generateDraft = { ...state.generateDraft, ...(patch || {}) };
  }

  function onUpdateSuggestDraft(patch = {}) {
    state.suggestDraft = { ...state.suggestDraft, ...(patch || {}) };
  }

  function onUpdateWorkoutDraft(patch = {}) {
    state.workouts.formDraft = { ...state.workouts.formDraft, ...(patch || {}) };
  }

  function onToggleGenerate() {
    state.showGenerateForm = !state.showGenerateForm;
    state.errors.generate = null;
    if (state.showGenerateForm) {
      state.showSuggestForm = false;
    } else {
      state.generateDraft = { days: 7, meal_prep_mode: false, notes: "" };
      host.flushPendingLiveRefresh?.();
    }
    host.requestViewRender();
  }

  function onToggleSuggest() {
    state.showSuggestForm = !state.showSuggestForm;
    state.errors.suggest = null;
    if (state.showSuggestForm) {
      state.showGenerateForm = false;
    } else {
      state.suggestDraft = {
        meal_slot: "",
        max_cook_minutes: 25,
        budget_mode: state.suggestBudgetMode || "auto",
        hint: "",
      };
      host.flushPendingLiveRefresh?.();
    }
    host.requestViewRender();
  }

  function onGeneratePlan(opts = {}) {
    const lang = host.getLanguage();
    state.generateDraft = {
      days: opts.num_days ?? state.generateDraft.days,
      meal_prep_mode: Boolean(opts.meal_prep_mode),
      notes: String(opts.notes ?? ""),
    };
    const numDays = Number(opts.num_days);
    if (!Number.isFinite(numDays) || numDays < 1 || numDays > 7) {
      state.errors.generate = t(lang, "validation_positive_number");
      host.requestViewRender();
      return;
    }
    state.errors.generate = null;
    const payload = {
      num_days: Math.round(numDays),
      meal_prep_mode: Boolean(opts.meal_prep_mode),
      notes: String(opts.notes || "").trim(),
    };
    if (state.plan?.days?.length > 0) {
      openOverwriteConfirmModal(payload);
      return;
    }
    executeGeneratePlan(payload);
  }

  function onSuggestMeal(opts = {}) {
    const lang = host.getLanguage();
    state.suggestDraft = {
      meal_slot: String(opts.meal_slot ?? state.suggestDraft.meal_slot ?? ""),
      max_cook_minutes: opts.max_cook_minutes ?? state.suggestDraft.max_cook_minutes,
      budget_mode: opts.budget_mode || "auto",
      hint: String(opts.hint ?? ""),
    };
    const maxMin = Number(opts.max_cook_minutes);
    if (!Number.isFinite(maxMin) || maxMin < 1 || maxMin > 480) {
      state.errors.suggest = t(lang, "validation_positive_number");
      host.requestViewRender();
      return;
    }
    state.errors.suggest = null;
    return host.withBusy(async () => {
      const pid = host.getPersonId();
      if (!pid) return;
      const resp = await host.getApi().suggestMeal(pid, {
        ...opts,
        max_cook_minutes: Math.round(maxMin),
      });
      if (host.getPersonId() !== pid) return;
      state.suggestions = (resp?.suggestions || []).map(hydrateSuggestion);
      state.suggestBudgetMode = opts.budget_mode || "auto";
      state.suggestMeta = {
        target_macros: resp?.target_macros || null,
        budget_mode_used: resp?.budget_mode_used || opts.budget_mode || "auto",
        meal_slot: resp?.meal_slot || opts.meal_slot || "",
      };
      state.showSuggestForm = false;
      state.suggestDraft = {
        meal_slot: "",
        max_cook_minutes: 25,
        budget_mode: state.suggestBudgetMode,
        hint: "",
      };
      host.requestViewRender();
    });
  }

  function onDismissSuggestions() {
    state.suggestions = [];
    state.suggestMeta = null;
    host.requestViewRender();
  }

  function onDismissSuggestion(idx) {
    if (!Number.isInteger(idx) || idx < 0 || idx >= state.suggestions.length) {
      onDismissSuggestions();
      return;
    }
    state.suggestions = state.suggestions.filter((_, i) => i !== idx);
    if (state.suggestions.length === 0) {
      state.suggestMeta = null;
    }
    host.requestViewRender();
  }

  function onLogSuggestion(sug, scale = 1.0) {
    if (!sug) return;
    return host.withBusy(async () => {
      const pid = host.getPersonId();
      if (!pid) return;
      const cleanSug = stripParsedFields(sug);
      const logDate = host.getDashboard()?.today || host.getDashboard()?.date || null;
      await host.getApi().logSuggestion(pid, cleanSug, scale, logDate);
      if (host.getPersonId() !== pid) return;
      state.suggestions = [];
      state.suggestMeta = null;
      host.markDirty(["diary", "plan", "trends"]);
      await Promise.all([
        host.reloadDashboard(),
        state.planLoaded ? loadPlan({ force: true }) : Promise.resolve(),
      ]);
      host.requestViewRender();
    });
  }

  function onSelectDate(dateStr) {
    state.selectedDate = dateStr || null;
    state.swappingItemId = null;
    host.flushPendingLiveRefresh?.();
    host.requestViewRender();
  }

  function onPromotePlanMeal(planItemId, scale = 1.0) {
    if (!planItemId) return;
    return host.withBusy(async () => {
      const pid = host.getPersonId();
      if (!pid) return;
      await host.getApi().promotePlanMeal(pid, planItemId, scale);
      if (host.getPersonId() !== pid) return;
      host.markDirty(["diary", "plan", "trends"]);
      await Promise.all([
        loadPlan({ force: true }),
        host.reloadDashboard(),
      ]);
      host.requestViewRender();
    });
  }

  function onStartSwap(itemId) {
    state.swappingItemId = itemId || null;
    if (!state.swappingItemId) {
      host.flushPendingLiveRefresh?.();
    }
    host.requestViewRender();
  }

  function onSwapPlanMeal(planItemId, instruction = "") {
    if (!planItemId) return;
    return host.withBusy(async () => {
      const pid = host.getPersonId();
      if (!pid) return;
      await host.getApi().swapPlanMeal(pid, planItemId, instruction);
      if (host.getPersonId() !== pid) return;
      state.swappingItemId = null;
      host.markDirty(["diary", "plan", "shopping"]);
      await Promise.all([
        loadPlan({ force: true }),
        host.reloadDashboard(),
      ]);
      host.requestViewRender();
    });
  }

  function onRebalance(opts = {}) {
    return host.withBusy(async () => {
      const pid = host.getPersonId();
      if (!pid) return;
      const resp = await host.getApi().rebalanceToday(pid, opts);
      if (host.getPersonId() !== pid) return;
      host.markDirty(["diary", "plan", "shopping"]);
      await Promise.all([
        loadPlan({ force: true }),
        host.reloadDashboard(),
      ]);
      const lang = host.getLanguage();
      const mode = resp?.rebalance?.mode || "";
      let toastMsg = t(lang, "rebalance_done_toast");
      if (mode === "budget_reached") {
        toastMsg = t(lang, "rebalance_budget_reached_toast");
      } else if (mode === "no_items" || mode === "no_change") {
        toastMsg = t(lang, "rebalance_no_change_toast");
      } else if (mode === "multiday_smooth" || opts?.spread_days) {
        toastMsg =
          Array.isArray(resp?.rebalance?.updated_days) &&
          resp.rebalance.updated_days.length === 0
            ? t(lang, "rebalance_no_change_toast")
            : t(lang, "rebalance_multiday_done_toast");
      }
      host.showToast(toastMsg);
      host.requestViewRender();
    });
  }

  function onSaveFeedback(title, rating) {
    const cleanTitle = String(title || "").trim();
    if (!cleanTitle || !rating) return;
    return host.withBusy(async () => {
      const pid = host.getPersonId();
      if (!pid) return;
      const resp = await host.getApi().setMealFeedback(pid, cleanTitle, rating);
      if (host.getPersonId() !== pid) return;
      const key = cleanTitle.toLowerCase();
      state.feedbackByTitle = {
        ...(state.feedbackByTitle || {}),
        [key]: rating,
      };
      if (resp?.feedback?.feedback_id) {
        state.feedbackIdsByTitle = {
          ...(state.feedbackIdsByTitle || {}),
          [key]: resp.feedback.feedback_id,
        };
      }
      host.markDirty("preferences");
      host.showToast(t(host.getLanguage(), "feedback_saved_toast"));
      host.requestViewRender();
    });
  }

  function onDeleteFeedback(feedbackId, title = "") {
    const key = String(title || "").trim().toLowerCase();
    const resolvedId = feedbackId || (key ? state.feedbackIdsByTitle?.[key] : "");
    if (!resolvedId) return;
    return host.withBusy(async () => {
      const pid = host.getPersonId();
      if (!pid) return;
      await host.getApi().deleteMealFeedback(pid, resolvedId);
      if (host.getPersonId() !== pid) return;
      const nextByTitle = { ...(state.feedbackByTitle || {}) };
      const nextIds = { ...(state.feedbackIdsByTitle || {}) };
      if (key) {
        delete nextByTitle[key];
        delete nextIds[key];
      } else {
        for (const [k, fid] of Object.entries(nextIds)) {
          if (fid === resolvedId) {
            delete nextIds[k];
            delete nextByTitle[k];
          }
        }
      }
      state.feedbackByTitle = nextByTitle;
      state.feedbackIdsByTitle = nextIds;
      host.markDirty("preferences");
      host.showToast(t(host.getLanguage(), "feedback_deleted_toast"));
      host.requestViewRender();
    });
  }

  function onToggleWorkoutForm() {
    state.workouts.showForm = !state.workouts.showForm;
    state.workouts.error = null;
    if (!state.workouts.showForm) {
      state.workouts.formDraft = {
        weekday: 0,
        activity_type: "strength",
        title: "",
        duration_min: 60,
        time_of_day: "18:00",
        estimated_kcal: "",
      };
      host.flushPendingLiveRefresh?.();
    }
    host.requestViewRender();
  }

  function onSetTrainingDay(opts = {}) {
    return host.withBusy(async () => {
      const pid = host.getPersonId();
      if (!pid) return;
      await host.getApi().setTrainingDay(pid, opts);
      if (host.getPersonId() !== pid) return;
      host.markDirty(["diary", "plan"]);
      state.planDirty = true;
      await Promise.all([
        host.reloadDashboard(),
        loadWorkouts({ force: true }),
      ]);
      host.requestViewRender();
    });
  }

  function onSaveWorkout(payload = {}) {
    const lang = host.getLanguage();
    if (!payload.schedule_id) {
      state.workouts.formDraft = {
        weekday: payload.weekday ?? 0,
        activity_type: payload.activity_type || "strength",
        title: String(payload.title ?? ""),
        duration_min: payload.duration_min ?? 60,
        time_of_day: payload.time_of_day || "18:00",
        estimated_kcal:
          payload.estimated_kcal !== null && payload.estimated_kcal !== undefined
            ? String(payload.estimated_kcal)
            : "",
      };
    }
    const title = String(payload.title || "").trim();
    if (!title) {
      state.workouts.error = t(lang, "validation_required");
      host.requestViewRender();
      return;
    }
    const durationMin = Number(payload.duration_min);
    if (!Number.isFinite(durationMin) || durationMin < 5 || durationMin > 480) {
      state.workouts.error = t(lang, "validation_positive_number");
      host.requestViewRender();
      return;
    }
    if (
      payload.estimated_kcal !== null &&
      payload.estimated_kcal !== undefined &&
      (!Number.isFinite(Number(payload.estimated_kcal)) ||
        Number(payload.estimated_kcal) < 0)
    ) {
      state.workouts.error = t(lang, "validation_non_negative_number");
      host.requestViewRender();
      return;
    }
    state.workouts.error = null;
    return host.withBusy(async () => {
      const pid = host.getPersonId();
      if (!pid) return;
      await host.getApi().saveWorkoutItem(pid, {
        ...payload,
        title,
        duration_min: Math.round(durationMin),
      });
      if (host.getPersonId() !== pid) return;
      state.workouts.showForm = false;
      state.workouts.formDraft = {
        weekday: 0,
        activity_type: "strength",
        title: "",
        duration_min: 60,
        time_of_day: "18:00",
        estimated_kcal: "",
      };
      host.markDirty(["diary", "plan"]);
      state.planDirty = true;
      await Promise.all([
        host.reloadDashboard(),
        loadWorkouts({ force: true }),
      ]);
      host.showToast(t(host.getLanguage(), "workouts_saved_ok"));
      host.requestViewRender();
    });
  }

  function onDeleteWorkout(scheduleId) {
    if (!scheduleId) return;
    return host.withBusy(async () => {
      const pid = host.getPersonId();
      if (!pid) return;
      await host.getApi().deleteWorkoutItem(pid, scheduleId);
      if (host.getPersonId() !== pid) return;
      host.markDirty(["diary", "plan"]);
      state.planDirty = true;
      await Promise.all([
        host.reloadDashboard(),
        loadWorkouts({ force: true }),
      ]);
      host.showToast(t(host.getLanguage(), "workouts_deleted_ok"));
      host.requestViewRender();
    });
  }

  const callbacks = {
    onSwitchPlanSubTab,
    onToggleGenerate,
    onToggleSuggest,
    onUpdateGenerateDraft,
    onUpdateSuggestDraft,
    onUpdateWorkoutDraft,
    onGeneratePlan,
    onSuggestMeal,
    onDismissSuggestions,
    onDismissSuggestion,
    onLogSuggestion,
    onSelectDate,
    onOpenRecipeModal: openRecipeModal,
    onPromotePlanMeal,
    onStartSwap,
    onSwapPlanMeal,
    onRebalance,
    onSaveFeedback,
    onSetFeedback: onSaveFeedback,
    onDeleteFeedback,
    onToggleWorkoutForm,
    onSetTrainingDay,
    onSaveWorkout,
    onDeleteWorkout,
  };

  function render(viewHost, { tab = null } = {}) {
    if (!viewHost) return;
    if (tab === "menu" || tab === "workouts") {
      state.subTab = tab;
    }
    mounted = true;
    teardownViewListeners();
    renderAbort = new AbortController();
    const { signal } = renderAbort;

    const lang = host.getLanguage();
    const dashboard = host.getDashboard() || {};
    const uiState = {
      language: lang,
      busy: Boolean(host.isBusy?.()),
    };
    const activeSubTab = state.subTab === "workouts" ? "workouts" : "menu";

    viewHost.innerHTML = `
      ${renderPlanSubtabBar(lang, activeSubTab)}
      <div id="plan-subtab-panel" role="tabpanel" aria-labelledby="plan-subtab-${activeSubTab}"></div>
    `;

    // Delegated sub-tab click & WAI-ARIA keyboard navigation on viewHost.
    viewHost.addEventListener(
      "click",
      (ev) => {
        const btn = ev.target?.closest?.(".plan-subtab-btn");
        if (!btn || !viewHost.contains(btn)) return;
        onSwitchPlanSubTab(btn.getAttribute("data-subtab"));
      },
      { signal }
    );

    viewHost.addEventListener(
      "keydown",
      (ev) => {
        const btn = ev.target?.closest?.(".plan-subtab-btn");
        if (!btn || !viewHost.contains(btn)) return;
        const order = ["menu", "workouts"];
        const curIdx = order.indexOf(btn.getAttribute("data-subtab"));
        if (curIdx < 0) return;
        let nextIdx = -1;
        if (ev.key === "ArrowRight") {
          nextIdx = (curIdx + 1) % order.length;
        } else if (ev.key === "ArrowLeft") {
          nextIdx = (curIdx - 1 + order.length) % order.length;
        } else if (ev.key === "Home") {
          nextIdx = 0;
        } else if (ev.key === "End") {
          nextIdx = order.length - 1;
        }
        if (nextIdx >= 0) {
          ev.preventDefault();
          const nextTab = order[nextIdx];
          pendingSubtabFocus = nextTab;
          onSwitchPlanSubTab(nextTab);
        }
      },
      { signal }
    );

    if (pendingSubtabFocus === activeSubTab) {
      const targetId = `#plan-subtab-${activeSubTab}`;
      pendingSubtabFocus = null;
      queueMicrotask(() => {
        if (!signal.aborted) {
          viewHost.querySelector(targetId)?.focus();
        }
      });
    }

    const panelHost = viewHost.querySelector("#plan-subtab-panel");
    if (!panelHost) return;

    if (activeSubTab === "workouts") {
      if (!_workoutsModule || (state.workouts.loading && !state.workouts.loaded)) {
        panelHost.innerHTML = renderLoadingHtml(lang);
        if (!_workoutsModule) {
          loadWorkoutsSubviewModule()
            .then(() => {
              if (mounted && state.subTab === "workouts") {
                host.requestViewRender();
              }
            })
            .catch((err) => {
              if (mounted && state.subTab === "workouts") {
                host.setError(err?.message || t(host.getLanguage(), "err_load_workouts"));
              }
            });
        }
        return;
      }
      _workoutsModule.renderWorkoutsSubview(
        panelHost,
        state.workouts,
        dashboard,
        uiState,
        callbacks,
        { signal }
      );
      return;
    }

    if (state.planLoading && !state.planLoaded) {
      panelHost.innerHTML = renderLoadingHtml(lang);
      return;
    }

    renderPlanView(panelHost, state, dashboard, uiState, callbacks, {
      signal,
      includeSubtabs: false,
    });
  }

  function unmount() {
    mounted = false;
    pendingSubtabFocus = null;
    teardownViewListeners();
    closeOwnedModal({ flush: false });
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
