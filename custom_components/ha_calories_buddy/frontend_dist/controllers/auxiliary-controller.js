/** Auxiliary Tab Controller: manages Shopping, Trends, and Preferences with lazy view loading */
import { t } from "../i18n/index.js";
import { escapeHtml } from "../utils.js";

const AUX_TABS = new Set(["shopping", "trends", "preferences"]);
const CACHE_TTL_MS = 60_000;

const _loadedViewModules = {
  shopping: null,
  trends: null,
  preferences: null,
};

const _inflightViewLoads = {
  shopping: null,
  trends: null,
  preferences: null,
};

function loadViewModule(tab) {
  if (_loadedViewModules[tab]) {
    return Promise.resolve(_loadedViewModules[tab]);
  }
  if (_inflightViewLoads[tab]) {
    return _inflightViewLoads[tab];
  }
  let loader;
  if (tab === "shopping") {
    loader = import("../views/shopping-view.js");
  } else if (tab === "trends") {
    loader = import("../views/trends-view.js");
  } else {
    loader = import("../views/preferences-view.js");
  }
  const req = loader
    .then((mod) => {
      _loadedViewModules[tab] = mod;
      return mod;
    })
    .finally(() => {
      if (_inflightViewLoads[tab] === req) {
        _inflightViewLoads[tab] = null;
      }
    });
  _inflightViewLoads[tab] = req;
  return req;
}

function createInitialCache() {
  return {
    shopping: { loaded: false, dirty: true, loadedAt: 0 },
    trends: { loaded: false, dirty: true, loadedAt: 0 },
    preferences: { loaded: false, dirty: true, loadedAt: 0 },
  };
}

function createInitialShoppingState() {
  return {
    loaded: false,
    loading: false,
    startDate: null,
    endDate: null,
    includeHousehold: false,
    draft: null,
    todoEntity: null,
    lastCommitResult: null,
    addDraft: { label: "", quantity: "1", unit: null },
    addError: "",
  };
}

function createInitialTrendsState() {
  return {
    loaded: false,
    loading: false,
    days: 14,
    summary: null,
    weightMetric: "weight",
  };
}

function createInitialPreferencesState() {
  return {
    loaded: false,
    loading: false,
    context: null,
    entries: [],
    feedback: [],
    formDraft: {
      scope: "person",
      target_type: "ingredient",
      target_value: "",
      stance: "like",
    },
  };
}

function hasTextInputFocus(viewHost) {
  if (!viewHost || !viewHost.isConnected) return false;
  const root = typeof viewHost.getRootNode === "function" ? viewHost.getRootNode() : null;
  const active = root && "activeElement" in root ? root.activeElement : null;
  if (!active || !viewHost.contains(active)) return false;
  const tag = String(active.tagName || "").toUpperCase();
  if (tag === "TEXTAREA") return true;
  if (tag === "INPUT") {
    const type = String(active.getAttribute("type") || "text").toLowerCase();
    return !["checkbox", "radio", "button", "submit", "reset"].includes(type);
  }
  return false;
}

export function createAuxiliaryController(host) {
  const localSeqs = new Map();
  const nextReqSeq = (key) => {
    if (typeof host?.nextReqSeq === "function") {
      return host.nextReqSeq(key);
    }
    const next = (localSeqs.get(key) || 0) + 1;
    localSeqs.set(key, next);
    return next;
  };
  const isCurrentReq = (key, seq) => {
    if (typeof host?.isCurrentReq === "function") {
      return host.isCurrentReq(key, seq);
    }
    return localSeqs.get(key) === seq;
  };

  const state = {
    activeTab: "shopping",
    cache: createInitialCache(),
    shopping: createInitialShoppingState(),
    trends: createInitialTrendsState(),
    preferences: createInitialPreferencesState(),
  };

  let mountedHost = null;
  let viewAbort = null;
  let hasOptimisticError = false;
  const itemOpSeq = new Map();
  const pendingShoppingOps = new Set();

  function resolveTab(tab) {
    if (typeof tab === "string" && AUX_TABS.has(tab)) {
      return tab;
    }
    return AUX_TABS.has(state.activeTab) ? state.activeTab : "shopping";
  }

  function uiStateSnapshot() {
    return {
      language: host.getLanguage?.() || "en",
      busy: Boolean(host.isBusy?.()),
    };
  }

  function renderLoadingInto(viewHost) {
    const lang = host.getLanguage?.() || "en";
    viewHost.innerHTML = `
      <div class="bootstrap-loading" role="status" aria-live="polite">
        <span class="spinner" aria-hidden="true"></span>
        <span>${escapeHtml(t(lang, "loading"))}</span>
      </div>
    `;
  }

  function isEditing() {
    if (pendingShoppingOps.size > 0) return true;
    if (hasTextInputFocus(mountedHost)) return true;
    if (
      state.activeTab === "shopping" &&
      String(state.shopping.addDraft?.label || "").trim().length > 0
    ) {
      return true;
    }
    if (
      state.activeTab === "preferences" &&
      String(state.preferences.formDraft?.target_value || "").trim().length > 0
    ) {
      return true;
    }
    return false;
  }

  function markDirty(tab) {
    if (typeof tab === "string" && AUX_TABS.has(tab)) {
      state.cache[tab].dirty = true;
      return;
    }
    if (Array.isArray(tab)) {
      for (const entry of tab) {
        if (AUX_TABS.has(entry)) {
          state.cache[entry].dirty = true;
        }
      }
      return;
    }
    for (const key of AUX_TABS) {
      state.cache[key].dirty = true;
    }
  }

  function unmount() {
    if (viewAbort) {
      viewAbort.abort();
      viewAbort = null;
    }
    mountedHost = null;
    nextReqSeq("aux:render");
  }

  function resetForPerson() {
    unmount();
    hasOptimisticError = false;
    itemOpSeq.clear();
    pendingShoppingOps.clear();
    nextReqSeq("aux:shopping");
    nextReqSeq("aux:trends");
    nextReqSeq("aux:preferences");
    state.cache = createInitialCache();
    state.shopping = createInitialShoppingState();
    state.trends = createInitialTrendsState();
    state.preferences = createInitialPreferencesState();
  }

  async function load({ force = false, tab = null, days = null } = {}) {
    const targetTab = resolveTab(tab);
    state.activeTab = targetTab;

    const api = host.getApi?.();
    const pid = host.getPersonId?.();
    if (!api || !pid) {
      return;
    }

    const cacheEntry = state.cache[targetTab];
    const desiredDays =
      targetTab === "trends" && typeof days === "number" && Number.isFinite(days)
        ? days
        : state.trends.days || 14;
    const daysMismatch =
      targetTab === "trends" &&
      state.trends.summary &&
      Number(state.trends.summary.days) !== desiredDays;

    const isFresh =
      cacheEntry.loaded &&
      !cacheEntry.dirty &&
      Date.now() - cacheEntry.loadedAt < CACHE_TTL_MS &&
      !daysMismatch;

    if (!force && isFresh) {
      await loadViewModule(targetTab);
      return;
    }

    const reqKey = `aux:${targetTab}`;
    const seq = nextReqSeq(reqKey);
    state[targetTab].loading = true;
    if (targetTab === "trends") {
      state.trends.days = desiredDays;
    }

    if (mountedHost && state.activeTab === targetTab && !cacheEntry.loaded) {
      host.requestViewRender?.();
    }

    const errKeyByTab = {
      shopping: "err_load_shopping",
      trends: "err_load_trends",
      preferences: "err_load_preferences",
    };

    try {
      let apiPromise;
      if (targetTab === "shopping") {
        apiPromise = api.getShoppingDraft(pid, true);
      } else if (targetTab === "trends") {
        apiPromise = api.getTrends(pid, desiredDays);
      } else {
        apiPromise = api.getPreferences(pid);
      }

      const [, resp] = await Promise.all([loadViewModule(targetTab), apiPromise]);

      if (!isCurrentReq(reqKey, seq) || host.getPersonId?.() !== pid) {
        return;
      }

      if (targetTab === "shopping") {
        state.shopping.draft = resp?.draft || null;
        state.shopping.todoEntity =
          resp?.todo_entity || host.getDashboard?.()?.person?.todo_entity || null;
        state.shopping.loaded = true;
      } else if (targetTab === "trends") {
        const summary = resp?.trends || null;
        state.trends.summary = summary;
        state.trends.days = summary?.days || desiredDays;
        const points = summary?.points || [];
        const hasBf = points.some(
          (p) =>
            typeof p.body_fat_pct === "number" ||
            typeof p.body_fat_ema_pct === "number"
        );
        if (!hasBf && state.trends.weightMetric !== "weight") {
          state.trends.weightMetric = "weight";
        }
        state.trends.loaded = true;
      } else {
        state.preferences.context = resp?.context || null;
        state.preferences.entries = resp?.entries || [];
        state.preferences.feedback = resp?.feedback || [];
        state.preferences.loaded = true;
      }

      cacheEntry.loaded = true;
      cacheEntry.dirty = false;
      cacheEntry.loadedAt = Date.now();
    } catch (err) {
      if (!isCurrentReq(reqKey, seq) || host.getPersonId?.() !== pid) {
        return;
      }
      const lang = host.getLanguage?.() || "en";
      host.setError?.(err?.message || t(lang, errKeyByTab[targetTab]));
    } finally {
      if (isCurrentReq(reqKey, seq)) {
        state[targetTab].loading = false;
        if (mountedHost && state.activeTab === targetTab) {
          host.requestViewRender?.();
        }
      }
    }
  }

  function handleOptimisticShoppingUpdate(draftId, itemId, patch) {
    const api = host.getApi?.();
    const pid = host.getPersonId?.();
    const draft = state.shopping.draft;
    if (!api || !pid || !draft || draft.draft_id !== draftId) return;

    const idx = (draft.items || []).findIndex(
      (it) => it.draft_item_id === itemId
    );
    if (idx < 0) return;

    const lang = host.getLanguage?.() || "en";
    const prevItem = { ...draft.items[idx] };
    const optimisticItem = {
      ...prevItem,
      ...(patch.checked !== undefined ? { checked: Boolean(patch.checked) } : {}),
      ...(patch.quantity !== undefined ? { quantity: Number(patch.quantity) } : {}),
      ...(patch.unit !== undefined ? { unit: String(patch.unit) } : {}),
      ...(patch.label !== undefined ? { label: String(patch.label) } : {}),
    };

    draft.items[idx] = optimisticItem;
    const optimisticTotal = draft.items.length;
    const optimisticChecked = draft.items.filter((it) => it.checked).length;

    if (mountedHost && state.activeTab === "shopping") {
      _loadedViewModules.shopping?.patchShoppingItemRow?.(
        mountedHost,
        optimisticItem,
        {
          checkedCount: optimisticChecked,
          totalCount: optimisticTotal,
          draftStatus: draft.status,
        },
        lang
      );
    }

    const opSeq = (itemOpSeq.get(itemId) || 0) + 1;
    itemOpSeq.set(itemId, opSeq);
    const opToken = Symbol(itemId);
    pendingShoppingOps.add(opToken);

    api
      .updateShoppingItem(pid, draftId, itemId, patch, { compact: true })
      .then((resp) => {
        if (host.getPersonId?.() !== pid) return;
        const curDraft = state.shopping.draft;
        if (!curDraft || curDraft.draft_id !== draftId) return;
        if (itemOpSeq.get(itemId) !== opSeq) return;

        let reconciledItem = optimisticItem;
        let checkedCount = curDraft.items.filter((it) => it.checked).length;
        let totalCount = curDraft.items.length;

        if (resp?.draft && Array.isArray(resp.draft.items)) {
          const fromDraft =
            resp.item ||
            resp.draft.items.find((it) => it.draft_item_id === itemId) ||
            optimisticItem;
          if (pendingShoppingOps.size <= 1) {
            state.shopping.draft = resp.draft;
          } else {
            const curIdx = curDraft.items.findIndex(
              (it) => it.draft_item_id === itemId
            );
            if (curIdx >= 0) {
              curDraft.items[curIdx] = { ...curDraft.items[curIdx], ...fromDraft };
            }
          }
          reconciledItem = fromDraft;
          const activeItems = state.shopping.draft.items || [];
          checkedCount =
            typeof resp.checked_count === "number"
              ? resp.checked_count
              : activeItems.filter((it) => it.checked).length;
          totalCount =
            typeof resp.total_count === "number"
              ? resp.total_count
              : activeItems.length;
        } else {
          if (resp?.item && typeof resp.item === "object") {
            reconciledItem = { ...optimisticItem, ...resp.item };
          }
          const curIdx = curDraft.items.findIndex(
            (it) => it.draft_item_id === itemId
          );
          if (curIdx >= 0) {
            curDraft.items[curIdx] = reconciledItem;
          }
          checkedCount =
            typeof resp?.checked_count === "number"
              ? resp.checked_count
              : curDraft.items.filter((it) => it.checked).length;
          totalCount =
            typeof resp?.total_count === "number"
              ? resp.total_count
              : curDraft.items.length;
        }

        state.cache.shopping.loadedAt = Date.now();
        if (hasOptimisticError) {
          hasOptimisticError = false;
          host.setError?.(null);
        }

        if (mountedHost && state.activeTab === "shopping") {
          _loadedViewModules.shopping?.patchShoppingItemRow?.(
            mountedHost,
            reconciledItem,
            {
              checkedCount,
              totalCount,
              draftStatus: state.shopping.draft?.status || "draft",
            },
            host.getLanguage?.() || lang
          );
        }
      })
      .catch((err) => {
        if (host.getPersonId?.() !== pid) return;
        const curDraft = state.shopping.draft;
        if (!curDraft || curDraft.draft_id !== draftId) return;
        if (itemOpSeq.get(itemId) !== opSeq) return;

        const curIdx = curDraft.items.findIndex(
          (it) => it.draft_item_id === itemId
        );
        if (curIdx >= 0) {
          curDraft.items[curIdx] = prevItem;
        }
        const rbChecked = curDraft.items.filter((it) => it.checked).length;
        const rbTotal = curDraft.items.length;
        const curLang = host.getLanguage?.() || lang;

        if (mountedHost && state.activeTab === "shopping") {
          _loadedViewModules.shopping?.patchShoppingItemRow?.(
            mountedHost,
            prevItem,
            {
              checkedCount: rbChecked,
              totalCount: rbTotal,
              draftStatus: curDraft.status,
              forceInputs: true,
            },
            curLang
          );
        }
        hasOptimisticError = true;
        host.setError?.(err?.message || t(curLang, "shopping_update_failed"));
      })
      .finally(() => {
        pendingShoppingOps.delete(opToken);
        if (pendingShoppingOps.size === 0 && !isEditing()) {
          host.flushPendingLiveRefresh?.();
        }
      });
  }

  function buildShoppingCallbacks(signal) {
    return {
      signal,
      onUpdateRange: (startDate, endDate) => {
        if (startDate !== null) state.shopping.startDate = startDate;
        if (endDate !== null) state.shopping.endDate = endDate;
      },
      onToggleHousehold: (val) => {
        state.shopping.includeHousehold = Boolean(val);
      },
      onUpdateAddDraft: (draftPatch) => {
        state.shopping.addDraft = {
          ...state.shopping.addDraft,
          ...(draftPatch || {}),
        };
        if (!String(state.shopping.addDraft.label || "").trim() && !isEditing()) {
          host.flushPendingLiveRefresh?.();
        }
      },
      onGenerateDraft: (opts) =>
        host.withBusy(async () => {
          const api = host.getApi();
          const pid = host.getPersonId();
          if (!api || !pid) return;
          state.shopping.lastCommitResult = null;
          const resp = await api.generateShoppingDraft(pid, opts);
          if (host.getPersonId() !== pid) return;
          state.shopping.draft = resp?.draft || null;
          state.shopping.todoEntity =
            resp?.todo_entity || state.shopping.todoEntity;
          state.shopping.loaded = true;
          state.cache.shopping.loaded = true;
          state.cache.shopping.dirty = false;
          state.cache.shopping.loadedAt = Date.now();
          host.requestViewRender();
        }),
      onUpdateItem: (draftId, itemId, patch) => {
        handleOptimisticShoppingUpdate(draftId, itemId, patch);
      },
      onAddItem: (payload) =>
        host.withBusy(async () => {
          const api = host.getApi();
          const pid = host.getPersonId();
          if (!api || !pid) return;
          const resp = await api.addShoppingItem(pid, payload);
          if (host.getPersonId() !== pid) return;
          state.shopping.draft = resp?.draft || state.shopping.draft;
          state.shopping.addDraft = { label: "", quantity: "1", unit: null };
          state.shopping.addError = "";
          state.shopping.loaded = true;
          state.cache.shopping.loaded = true;
          state.cache.shopping.dirty = false;
          state.cache.shopping.loadedAt = Date.now();
          host.requestViewRender();
          host.flushPendingLiveRefresh?.();
        }),
      onDeleteItem: (draftId, itemId) =>
        host.withBusy(async () => {
          const api = host.getApi();
          const pid = host.getPersonId();
          if (!api || !pid) return;
          const resp = await api.deleteShoppingItem(pid, draftId, itemId);
          if (host.getPersonId() !== pid) return;
          state.shopping.draft = resp?.draft || state.shopping.draft;
          state.cache.shopping.loadedAt = Date.now();
          host.requestViewRender();
        }),
      onCommitDraft: (draftId) =>
        host.withBusy(async () => {
          const api = host.getApi();
          const pid = host.getPersonId();
          if (!api || !pid) return;
          const resp = await api.commitShoppingDraft(pid, { draft_id: draftId });
          if (host.getPersonId() !== pid) return;
          state.shopping.draft = resp?.draft || state.shopping.draft;
          state.cache.shopping.loadedAt = Date.now();
          const lang = host.getLanguage?.() || "en";
          host.showToast?.(
            t(lang, "shopping_committed_ok", {
              added: resp?.added_count ?? 0,
              skipped: resp?.skipped_duplicates_count ?? 0,
            })
          );
          host.requestViewRender();
        }),
    };
  }

  function buildTrendsCallbacks(signal) {
    return {
      signal,
      onChangeDays: (nextDays) => {
        const cleanDays = Number(nextDays) || 14;
        state.trends.days = cleanDays;
        if (mountedHost && state.activeTab === "trends") {
          mountedHost.querySelectorAll(".trends-days-btn").forEach((btn) => {
            const active = Number(btn.getAttribute("data-days")) === cleanDays;
            btn.classList.toggle("active", active);
            btn.setAttribute("aria-selected", active ? "true" : "false");
          });
        }
        load({ force: true, tab: "trends", days: cleanDays });
      },
      onChangeMetric: (metric) => {
        const norm =
          metric === "body_fat" || metric === "lean_mass" ? metric : "weight";
        state.trends.weightMetric = norm;
        if (mountedHost && state.activeTab === "trends" && state.trends.summary) {
          _loadedViewModules.trends?.patchWeightChart?.(
            mountedHost,
            state.trends.summary,
            norm,
            host.getLanguage?.() || "en"
          );
        }
      },
    };
  }

  function buildPreferencesCallbacks(signal) {
    return {
      signal,
      onUpdateDraft: (nextDraft) => {
        state.preferences.formDraft = {
          ...state.preferences.formDraft,
          ...(nextDraft || {}),
        };
        if (
          !String(state.preferences.formDraft.target_value || "").trim() &&
          !isEditing()
        ) {
          host.flushPendingLiveRefresh?.();
        }
      },
      onAddPreference: (payload) =>
        host.withBusy(async () => {
          const api = host.getApi();
          const pid = host.getPersonId();
          if (!api || !pid) return;
          await api.upsertPreference(pid, payload);
          if (host.getPersonId() !== pid) return;
          state.preferences.formDraft = {
            scope: payload.scope || "person",
            target_type: payload.target_type || "ingredient",
            target_value: "",
            stance: payload.stance || "like",
          };
          host.markDirty?.(["preferences", "plan"]);
          await load({ force: true, tab: "preferences" });
          host.flushPendingLiveRefresh?.();
        }),
      onDeletePreference: (prefId) =>
        host.withBusy(async () => {
          const api = host.getApi();
          const pid = host.getPersonId();
          if (!api || !pid) return;
          await api.deletePreference(pid, prefId);
          if (host.getPersonId() !== pid) return;
          host.markDirty?.(["preferences", "plan"]);
          await load({ force: true, tab: "preferences" });
        }),
      onDeleteFeedback: (feedbackId) =>
        host.withBusy(async () => {
          const api = host.getApi();
          const pid = host.getPersonId();
          if (!api || !pid) return;
          await api.deleteMealFeedback(pid, feedbackId);
          if (host.getPersonId() !== pid) return;
          host.markDirty?.(["preferences", "plan"]);
          await load({ force: true, tab: "preferences" });
          host.showToast?.(
            t(host.getLanguage?.() || "en", "feedback_deleted_toast")
          );
        }),
    };
  }

  function renderLoadedTab(viewHost, targetTab, mod, signal) {
    const uiState = uiStateSnapshot();
    const dashboard = host.getDashboard?.() || null;

    if (targetTab === "shopping") {
      const personsCount = (host.getPersons?.() || []).length;
      mod.renderShoppingView(
        viewHost,
        state.shopping,
        dashboard,
        uiState,
        personsCount,
        buildShoppingCallbacks(signal)
      );
      return;
    }

    if (targetTab === "trends") {
      mod.renderTrendsView(
        viewHost,
        state.trends,
        dashboard,
        uiState,
        buildTrendsCallbacks(signal)
      );
      return;
    }

    mod.renderPreferencesView(
      viewHost,
      state.preferences,
      uiState,
      buildPreferencesCallbacks(signal)
    );
  }

  function render(viewHost, { tab = null } = {}) {
    if (!viewHost) return;
    const targetTab = resolveTab(tab);
    state.activeTab = targetTab;
    mountedHost = viewHost;

    if (viewAbort) {
      viewAbort.abort();
      viewAbort = null;
    }
    viewAbort = new AbortController();

    const loadedMod = _loadedViewModules[targetTab];
    if (loadedMod) {
      renderLoadedTab(viewHost, targetTab, loadedMod, viewAbort.signal);
      return;
    }

    renderLoadingInto(viewHost);
    const renderSeq = nextReqSeq("aux:render");
    loadViewModule(targetTab)
      .then((mod) => {
        if (
          !isCurrentReq("aux:render", renderSeq) ||
          mountedHost !== viewHost ||
          state.activeTab !== targetTab
        ) {
          return;
        }
        if (viewAbort) {
          viewAbort.abort();
        }
        viewAbort = new AbortController();
        renderLoadedTab(viewHost, targetTab, mod, viewAbort.signal);
      })
      .catch((err) => {
        if (!isCurrentReq("aux:render", renderSeq) || mountedHost !== viewHost) {
          return;
        }
        host.setError?.(
          err?.message || t(host.getLanguage?.() || "en", "err_generic")
        );
      });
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
