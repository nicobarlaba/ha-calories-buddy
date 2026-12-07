/** HA Calories Buddy Custom Lovelace Card v0.4.2 (Zero-Build Persistent Shell ES Web Component) */
import { CaloriesBuddyApi } from "./api.js";
import "./components/card-editor.js";
import { createDiaryController } from "./controllers/diary-controller.js";
import { ensureLanguageLoaded, resolveLang, t } from "./i18n/index.js";
import { CARD_STYLES } from "./styles.js";
import { escapeHtml } from "./utils.js";

const PRIMARY_TABS = [
  { key: "diary", labelKey: "tab_diary" },
  { key: "plan", labelKey: "tab_plan" },
  { key: "shopping", labelKey: "tab_shopping" },
  { key: "vault", labelKey: "tab_vault" },
  { key: "trends", labelKey: "tab_trends" },
];
const ALL_TAB_KEYS = new Set(["diary", "plan", "shopping", "vault", "trends", "preferences"]);
const AUX_TAB_KEYS = new Set(["shopping", "trends", "preferences"]);
const DIRTY_KEYS = ["header", "busy", "error", "toast", "tabs", "bootstrap", "view"];
const TRAINING_SOURCE_KEYS = {
  manual_on: "training_source_manual_on",
  manual_off: "training_source_manual_off",
  calendar: "training_source_calendar",
  schedule: "training_source_schedule",
  activity: "training_source_activity",
  rest: "training_source_rest",
};
const CONTROLLER_LOADERS = {
  plan: (host) => import("./controllers/plan-controller.js").then((m) => m.createPlanController(host)),
  vault: (host) => import("./controllers/vault-controller.js").then((m) => m.createVaultController(host)),
  auxiliary: (host) => import("./controllers/auxiliary-controller.js").then((m) => m.createAuxiliaryController(host)),
};

let _sharedStyleSheet = null;
let _supportsAdoptedStyleSheets = null;

function getSharedStyleSheet() {
  if (_supportsAdoptedStyleSheets === false) return null;
  if (_sharedStyleSheet) return _sharedStyleSheet;
  try {
    if (typeof CSSStyleSheet !== "undefined" && typeof CSSStyleSheet.prototype.replaceSync === "function") {
      const sheet = new CSSStyleSheet();
      sheet.replaceSync(CARD_STYLES);
      _sharedStyleSheet = sheet;
      _supportsAdoptedStyleSheets = true;
      return _sharedStyleSheet;
    }
  } catch {
    // Fallback to inline <style> when constructable stylesheets are unsupported
  }
  _supportsAdoptedStyleSheets = false;
  return null;
}

function slugifyEntityPart(value) {
  return String(value || "").normalize("NFKD").replace(/[\u0300-\u036f]/g, "")
    .toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "");
}

function normalizeTabKey(tabKey) {
  if (tabKey === "today") return "diary";
  return ALL_TAB_KEYS.has(tabKey) ? tabKey : "diary";
}

function controllerKeyForTab(tabKey) {
  if (tabKey === "plan") return "plan";
  if (tabKey === "vault") return "vault";
  return AUX_TAB_KEYS.has(tabKey) ? "auxiliary" : "diary";
}

class HaCaloriesBuddyCard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });

    const sharedSheet = getSharedStyleSheet();
    const canAdopt = Boolean(sharedSheet && "adoptedStyleSheets" in this.shadowRoot);
    if (canAdopt) this.shadowRoot.adoptedStyleSheets = [sharedSheet];

    const tabsHtml = PRIMARY_TABS.map(
      ({ key }) =>
        `<button type="button" class="tab-btn" id="tab-${key}" role="tab" data-tab="${key}" aria-selected="false" aria-controls="view-host" tabindex="-1"></button>`
    ).join("");

    // #modal-host sits OUTSIDE <ha-card> so container-type: inline-size never traps position: fixed modals
    this.shadowRoot.innerHTML = `${canAdopt ? "" : `<style>${CARD_STYLES}</style>`}<div id="card-root">
      <ha-card>
        <div id="busy-bar" class="busy-bar" role="progressbar" aria-hidden="true"></div>
        <div class="header">
          <div class="header-title">
            <span class="header-emblem" aria-hidden="true">🥗</span>
            <h2 id="card-title-text"></h2>
          </div>
          <div class="controls-row">
            <span id="person-picker-host"></span>
            <button type="button" class="chip-btn" id="btn-header-training" hidden></button>
            <button type="button" class="icon-btn" id="btn-prefs-tab" aria-pressed="false">⚙️</button>
            <button type="button" class="icon-btn" id="btn-refresh-card">↻</button>
          </div>
        </div>
        <div id="error-banner-host" role="alert" aria-live="assertive"></div>
        <div id="bootstrap-host"></div>
        <div id="tabs-bar" class="tabs" role="tablist" hidden>${tabsHtml}</div>
        <div id="view-host" role="tabpanel" aria-labelledby="tab-diary" hidden></div>
      </ha-card>
    </div><div id="toast-host" class="toast-host" role="status" aria-live="polite"></div><div id="modal-host"></div>`;

    const $ = (sel) => this.shadowRoot.querySelector(sel);
    this._cardRoot = $("#card-root");
    this._els = {
      busyBar: $("#busy-bar"),
      titleText: $("#card-title-text"),
      personPickerHost: $("#person-picker-host"),
      trainingBtn: $("#btn-header-training"),
      prefsBtn: $("#btn-prefs-tab"),
      refreshBtn: $("#btn-refresh-card"),
      errorHost: $("#error-banner-host"),
      toastHost: $("#toast-host"),
      bootstrapHost: $("#bootstrap-host"),
      tabsBar: $("#tabs-bar"),
      viewHost: $("#view-host"),
      modalHost: $("#modal-host"),
      tabButtons: new Map(PRIMARY_TABS.map(({ key }) => [key, $(`#tab-${key}`)])),
    };

    this._config = {};
    this._hass = null;
    this._api = null;
    this._persons = [];
    this._activePersonId = null;
    this._activeTab = "diary";
    this._dashboard = null;
    this._language = "en";
    this._bootstrapping = true;
    this._busyCount = 0;
    this._error = null;
    this._scrollErrorPending = false;
    this._toast = null;
    this._personPickerSig = "";
    this._dirty = { header: true, busy: true, error: true, toast: true, tabs: true, bootstrap: true, view: false };

    this._initialized = false;
    this._eventUnsub = null;
    this._subscribedConn = null;
    this._refreshTimer = null;
    this._toastTimer = null;
    this._activeModal = null;
    this._pendingLiveRefresh = false;
    this._renderScheduled = false;
    this._renderPendingOnConnect = false;
    this._lastStatesRef = null;
    this._watchedEntityIds = null;
    this._watchedPersonKey = null;
    this._lastStatesCount = -1;
    this._lastWatchedStates = new Map();
    this._reqSeqs = new Map();

    this._host = this._createHostFacade();
    this._controllers = { diary: createDiaryController(this._host), plan: null, vault: null, auxiliary: null };
    this._controllerLoads = new Map();
    this._mountedController = null;
    this._bindPersistentListeners();
  }

  _createHostFacade() {
    return {
      getApi: () => this._api,
      getPersonId: () => this._activePersonId,
      getPersons: () => this._persons,
      getDashboard: () => this._dashboard,
      setDashboard: (data) => this._setDashboard(data),
      getLanguage: () => this._language,
      getModalHost: () => this._els.modalHost,
      isBusy: () => this._busyCount > 0,
      setActiveModal: (handle) => { this._activeModal = handle || null; },
      withBusy: (asyncFn, opts = {}) => this._withBusy(asyncFn, opts),
      showToast: (message) => this._setToast({ type: "info", message: String(message || "") }, 4000),
      showUndoToast: (message, undoLabel, onUndo) =>
        this._setToast({ type: "undo", message: String(message || ""), undoLabel: undoLabel || t(this._language, "undo_btn"), onUndo }, 8000),
      setError: (message) => this._setError(message),
      requestViewRender: () => this._requestShellPatch({ view: true }),
      requestShellPatch: (flags) => this._requestShellPatch(flags),
      markDirty: (tabs) => this._markDirty(tabs),
      reloadDashboard: (dateStr) => this._reloadDashboard(dateStr),
      reloadActiveTab: (opts = {}) => this._refreshActiveTab(opts),
      flushPendingLiveRefresh: () => this._flushPendingLiveRefresh(),
      openBarcodeScanner: (opts = {}) => this._openBarcodeScanner(opts),
      nextReqSeq: (key) => this._nextReqSeq(key),
      isCurrentReq: (key, seq) => this._isCurrentReq(key, seq),
      navigateTab: (tabKey) => this._navigateTab(tabKey),
    };
  }

  _bindPersistentListeners() {
    this._cardRoot.addEventListener("manual-modal-closed", () => this._flushPendingLiveRefresh());
    this._cardRoot.addEventListener("focusout", (ev) => {
      if (ev.relatedTarget && ["INPUT", "TEXTAREA", "SELECT"].includes(ev.relatedTarget.tagName)) return;
      queueMicrotask(() => this._flushPendingLiveRefresh());
    });
    this._els.trainingBtn.addEventListener("click", () => this._handleToggleTrainingDay());
    this._els.prefsBtn.addEventListener("click", () =>
      this._navigateTab(this._activeTab === "preferences" ? "diary" : "preferences")
    );
    this._els.refreshBtn.addEventListener("click", () =>
      this._withBusy(() => this._refreshActiveTab({ force: true }))
    );
    this._els.personPickerHost.addEventListener("change", (ev) => {
      const sel = ev.target?.closest?.("#person-select");
      if (sel) this._handlePersonChange(sel.value);
    });
    this._els.errorHost.addEventListener("click", (ev) => {
      if (ev.target?.closest?.('[data-action="dismiss-error"]')) this._setError(null);
    });
    this._els.toastHost.addEventListener("click", async (ev) => {
      if (!ev.target?.closest?.("#undo-delete-btn")) return;
      const undoFn = this._toast?.onUndo;
      this._clearToast();
      if (typeof undoFn === "function") await undoFn();
    });
    this._els.tabsBar.addEventListener("click", (ev) => {
      const btn = ev.target?.closest?.(".tab-btn[data-tab]");
      if (btn) this._navigateTab(btn.dataset.tab);
    });
    this._els.tabsBar.addEventListener("keydown", (ev) => {
      const btn = ev.target?.closest?.(".tab-btn[data-tab]");
      const idx = btn ? PRIMARY_TABS.findIndex((item) => item.key === btn.dataset.tab) : -1;
      if (idx < 0) return;
      let nextIdx = -1;
      if (ev.key === "ArrowRight") nextIdx = (idx + 1) % PRIMARY_TABS.length;
      else if (ev.key === "ArrowLeft") nextIdx = (idx - 1 + PRIMARY_TABS.length) % PRIMARY_TABS.length;
      else if (ev.key === "Home") nextIdx = 0;
      else if (ev.key === "End") nextIdx = PRIMARY_TABS.length - 1;
      if (nextIdx < 0) return;
      ev.preventDefault();
      const targetKey = PRIMARY_TABS[nextIdx].key;
      this._navigateTab(targetKey);
      this._els.tabButtons.get(targetKey)?.focus();
    });
  }

  connectedCallback() {
    if (this._hass) {
      this._ensureEventSubscription();
      this._lastStatesRef = null;
      this._watchSensorUpdates(this._hass);
    }
    if (!this._bootstrapping && this._persons.length > 0 && !this._mountedController) {
      this._dirty.view = true;
    }
    if (this._renderPendingOnConnect || Object.values(this._dirty).some(Boolean)) {
      this._renderPendingOnConnect = false;
      this._scheduleRender();
    }
  }

  disconnectedCallback() {
    if (this._refreshTimer) { clearTimeout(this._refreshTimer); this._refreshTimer = null; }
    if (this._toastTimer) { clearTimeout(this._toastTimer); this._toastTimer = null; }
    this._closeActiveModal();
    for (const ctrl of Object.values(this._controllers)) {
      try { ctrl?.unmount?.(); } catch { /* Ignore teardown errors */ }
    }
    this._mountedController = null;
    this._unsubscribeEvents();
  }

  setConfig(config) {
    this._config = config || {};
    const pinned = this._config.person_id || null;
    if (pinned && pinned !== this._activePersonId) {
      if (this._initialized && !this._bootstrapping) this._handlePersonChange(pinned);
      else { this._activePersonId = pinned; this._resetWatchedSensors(); }
    }
    this._requestShellPatch({ header: true, tabs: true, bootstrap: true });
  }

  set hass(hass) {
    const firstSet = !this._hass;
    this._hass = hass;
    if (!this._api) this._api = new CaloriesBuddyApi(hass);
    else this._api.setHass(hass);

    if (hass?.language && !this._dashboard?.person?.language) this._setLanguage(hass.language);
    if (this.isConnected) this._ensureEventSubscription();
    this._watchSensorUpdates(hass);

    if (firstSet && !this._initialized) {
      this._initialized = true;
      this._bootstrap();
    }
  }

  getCardSize() { return 7; }
  getGridOptions() { return { columns: 12, min_columns: 6, rows: "auto", min_rows: 4 }; }
  static getConfigElement() { return document.createElement("ha-calories-buddy-card-editor"); }
  static getStubConfig() { return { title: "Calories Buddy" }; }

  _nextReqSeq(key) {
    const next = (this._reqSeqs.get(key) || 0) + 1;
    this._reqSeqs.set(key, next);
    return next;
  }

  _isCurrentReq(key, seq) {
    return this._reqSeqs.get(key) === seq;
  }

  _setLanguage(nextLang) {
    const resolved = resolveLang(nextLang);
    if (resolved === this._language) return;
    this._language = resolved;
    ensureLanguageLoaded(resolved)
      .then(() => {
        if (this._language === resolved) {
          this._requestShellPatch({ header: true, tabs: true, bootstrap: true, view: true });
        }
      })
      .catch(() => {});
  }

  _setDashboard(data) {
    this._dashboard = data || null;
    if (data?.person?.language) this._setLanguage(data.person.language);
    this._watchedPersonKey = null;
    if (this._hass) {
      this._lastStatesRef = null;
      this._watchSensorUpdates(this._hass);
    }
    this._requestShellPatch({ header: true });
  }

  _closeActiveModal() {
    const modal = this._activeModal;
    this._activeModal = null;
    if (!modal) return;
    try {
      if (typeof modal.close === "function") modal.close();
      else if (typeof modal.destroy === "function") modal.destroy();
    } catch { /* Ignore modal teardown errors */ }
  }

  _clearToast() {
    if (this._toastTimer) { clearTimeout(this._toastTimer); this._toastTimer = null; }
    this._toast = null;
    this._requestShellPatch({ toast: true });
  }

  _setToast(toastObj, durationMs) {
    if (this._toastTimer) { clearTimeout(this._toastTimer); this._toastTimer = null; }
    this._toast = toastObj;
    this._requestShellPatch({ toast: true });
    this._toastTimer = setTimeout(() => {
      this._toastTimer = null;
      if (this._toast === toastObj) {
        this._toast = null;
        this._requestShellPatch({ toast: true });
      }
    }, durationMs);
  }

  _setError(message) {
    this._error = message ? String(message) : null;
    this._scrollErrorPending = Boolean(this._error);
    this._requestShellPatch({ error: true });
  }

  async _withBusy(asyncFn, opts = {}) {
    this._busyCount += 1;
    this._error = null;
    this._scrollErrorPending = false;
    this._patchBusy();
    this._requestShellPatch({ error: true });
    try {
      return await asyncFn();
    } catch (err) {
      this._setError(err?.message || t(this._language, "err_action_failed"));
      if (opts?.rethrow === true) throw err;
      return undefined;
    } finally {
      this._busyCount = Math.max(0, this._busyCount - 1);
      this._patchBusy();
      if (this._busyCount === 0) this._flushPendingLiveRefresh();
    }
  }

  _markDirty(tabs) {
    if (!tabs || tabs === "all") {
      Object.values(this._controllers).forEach((c) => c?.markDirty?.());
      return;
    }
    for (const rawTab of Array.isArray(tabs) ? tabs : [tabs]) {
      const tab = rawTab === "today" ? "diary" : rawTab;
      if (tab === "diary") this._controllers.diary?.markDirty();
      else if (tab === "plan" || tab === "menu" || tab === "workouts") {
        this._controllers.plan?.markDirty(tab === "plan" ? null : tab);
      } else if (tab === "vault" || tab === "recipes") {
        this._controllers.vault?.markDirty(tab);
      } else if (AUX_TAB_KEYS.has(tab)) {
        this._controllers.auxiliary?.markDirty(tab);
        if (tab === "preferences") this._controllers.plan?.markDirty("preferences");
      }
    }
  }

  _ensureController(ctrlKey) {
    if (this._controllers[ctrlKey]) return Promise.resolve(this._controllers[ctrlKey]);
    if (this._controllerLoads.has(ctrlKey)) return this._controllerLoads.get(ctrlKey);
    const loader = CONTROLLER_LOADERS[ctrlKey];
    if (!loader) return Promise.resolve(this._controllers.diary);
    const promise = loader(this._host)
      .then((ctrl) => { this._controllers[ctrlKey] = ctrl; return ctrl; })
      .finally(() => this._controllerLoads.delete(ctrlKey));
    this._controllerLoads.set(ctrlKey, promise);
    return promise;
  }

  async _bootstrap() {
    if (!this._api) return;
    const seq = this._nextReqSeq("bootstrap");
    this._bootstrapping = true;
    this._requestShellPatch({ bootstrap: true, header: true, tabs: true });
    const pinnedPersonId = this._config.person_id || this._activePersonId || null;

    try {
      const [, personsResp, pinnedDash] = await Promise.all([
        ensureLanguageLoaded(this._language),
        this._api.listPersons(),
        ...(pinnedPersonId ? [this._api.getDashboard(pinnedPersonId, null).catch(() => null)] : []),
      ]);
      if (!this._isCurrentReq("bootstrap", seq)) return;

      this._persons = personsResp?.persons || [];
      if (!this._activePersonId && this._persons.length > 0) {
        const matched = this._persons.find((p) => p.ha_user_id === this._hass?.user?.id);
        this._activePersonId = (matched || this._persons[0]).person_id;
      }

      let dash = pinnedDash || null;
      if (!dash && this._activePersonId) {
        dash = await this._api.getDashboard(this._activePersonId, null);
        if (!this._isCurrentReq("bootstrap", seq)) return;
      }

      if (dash) {
        const personLang = dash.person?.language ? resolveLang(dash.person.language) : null;
        if (personLang && personLang !== this._language) {
          this._language = personLang;
          await ensureLanguageLoaded(personLang);
          if (!this._isCurrentReq("bootstrap", seq)) return;
        }
        this._dashboard = dash;
        Object.assign(this._controllers.diary.state, { loaded: true, dirty: false, loadedAt: Date.now() });
        this._resetWatchedSensors();
        if (this._hass) this._watchSensorUpdates(this._hass);
      }

      this._bootstrapping = false;
      this._error = null;
      this._requestShellPatch({ bootstrap: true, header: true, tabs: true, error: true, view: true });
    } catch (err) {
      if (!this._isCurrentReq("bootstrap", seq)) return;
      this._bootstrapping = false;
      this._setError(err?.message || t(this._language, "err_load_persons"));
      this._requestShellPatch({ bootstrap: true, header: true, tabs: true });
    }
  }

  async _reloadDashboard(dateStr) {
    if (!this._api || !this._activePersonId) return null;
    const pid = this._activePersonId;
    const effectiveDate =
      dateStr === undefined ? (this._controllers.diary?.getSelectedDate?.() ?? null) : dateStr;
    const seq = this._nextReqSeq("dashboard");
    const data = await this._api.getDashboard(pid, effectiveDate);
    if (!this._isCurrentReq("dashboard", seq) || this._activePersonId !== pid) return this._dashboard;
    this._pendingLiveRefresh = false;
    this._setDashboard(data);
    return data;
  }

  async _refreshActiveTab({ force = false } = {}) {
    if (!this._api || !this._activePersonId) return;
    const pid = this._activePersonId;
    const tab = this._activeTab;
    const seq = this._nextReqSeq("refresh_active");

    try {
      if (tab === "diary") {
        await this._controllers.diary.load({ force });
      } else {
        const ctrl = await this._ensureController(controllerKeyForTab(tab));
        if (!this._isCurrentReq("refresh_active", seq) || this._activePersonId !== pid) return;
        await Promise.all([
          this._reloadDashboard().catch((err) => {
            if (this._activePersonId === pid) {
              this._setError(err?.message || t(this._language, "err_load_dashboard"));
            }
          }),
          AUX_TAB_KEYS.has(tab) ? ctrl.load({ force, tab }) : ctrl.load({ force }),
        ]);
      }
      if (this._isCurrentReq("refresh_active", seq) && this._activePersonId === pid) {
        this._requestShellPatch({ header: true, view: true });
      }
    } catch (err) {
      if (this._isCurrentReq("refresh_active", seq)) {
        this._setError(err?.message || t(this._language, "err_load_dashboard"));
      }
    }
  }

  async _navigateTab(rawTabKey) {
    const tabKey = normalizeTabKey(rawTabKey);
    if (this._activeTab === tabKey && this._mountedController) return;
    this._activeTab = tabKey;
    this._requestShellPatch({ header: true, tabs: true, view: true });

    const seq = this._nextReqSeq("tab_nav");
    try {
      const ctrl = await this._ensureController(controllerKeyForTab(tabKey));
      if (!this._isCurrentReq("tab_nav", seq) || this._activeTab !== tabKey) return;
      this._requestShellPatch({ view: true });
      if (this._activePersonId) {
        await (AUX_TAB_KEYS.has(tabKey) ? ctrl.load({ force: false, tab: tabKey }) : ctrl.load({ force: false }));
        if (this._isCurrentReq("tab_nav", seq) && this._activeTab === tabKey) {
          this._requestShellPatch({ view: true });
        }
      }
    } catch (err) {
      if (this._isCurrentReq("tab_nav", seq)) {
        this._setError(err?.message || t(this._language, "err_generic"));
      }
    }
  }

  async _handlePersonChange(personId) {
    if (!personId || personId === this._activePersonId) return;
    this._activePersonId = personId;
    this._closeActiveModal();
    this._resetWatchedSensors();
    this._dashboard = null;
    this._error = null;
    this._clearToast();
    ["dashboard", "tab_nav", "refresh_active"].forEach((k) => this._nextReqSeq(k));
    Object.values(this._controllers).forEach((c) => c?.resetForPerson?.());
    this._requestShellPatch({ header: true, error: true, view: true });
    await this._withBusy(() => this._refreshActiveTab({ force: true }));
  }

  async _handleToggleTrainingDay() {
    if (!this._api || !this._activePersonId || !this._dashboard) return;
    const pid = this._activePersonId;
    const isTrainDay = Boolean(this._dashboard?.workouts?.is_training_day);
    await this._withBusy(async () => {
      await this._api.setTrainingDay(pid, { is_training_day: !isTrainDay });
      if (this._activePersonId !== pid) return;
      this._markDirty(["diary", "plan"]);
      const tasks = [this._reloadDashboard()];
      if (this._activeTab === "plan" && this._controllers.plan) {
        tasks.push(this._controllers.plan.load({ force: true }));
      }
      await Promise.all(tasks);
      this._requestShellPatch({ header: true, view: true });
    });
  }

  async _openBarcodeScanner(opts = {}) {
    const pid = this._activePersonId;
    if (!this._api || !pid) return null;
    const seq = this._nextReqSeq("barcode_modal");
    try {
      const { openBarcodeScannerModal } = await import("./components/barcode-scanner.js");
      if (!this.isConnected || !this._isCurrentReq("barcode_modal", seq) || this._activePersonId !== pid) {
        return null;
      }
      this._closeActiveModal();
      const selectedDate =
        opts.selectedDate !== undefined
          ? opts.selectedDate
          : (this._controllers.diary?.getSelectedDate?.() ?? null);
      let handle = null;
      handle = openBarcodeScannerModal({
        modalHost: this._els.modalHost,
        api: this._api,
        personId: pid,
        language: this._language,
        slots: this._dashboard?.person?.meal_slots || [],
        defaultSlot: opts.defaultSlot ?? null,
        selectedDate,
        pickOnly: Boolean(opts.pickOnly),
        onLogged: opts.onLogged || null,
        onPicked: opts.onPicked || null,
        onVaultUpdated: async () => {
          this._markDirty(["vault"]);
          this._host.showToast(t(this._language, "saved_global_ok"));
          if (this._activeTab === "vault" && this._controllers.vault) {
            await this._controllers.vault.load({ force: true });
            this._requestShellPatch({ view: true });
          }
        },
        onClose: () => {
          if (this._activeModal === handle) this._activeModal = null;
          opts.onClose?.();
          this._flushPendingLiveRefresh();
        },
      });
      this._host.setActiveModal(handle);
      return handle;
    } catch (err) {
      if (this._isCurrentReq("barcode_modal", seq)) {
        this._setError(err?.message || t(this._language, "err_action_failed"));
      }
      return null;
    }
  }

  _unsubscribeEvents() {
    const unsub = this._eventUnsub;
    this._eventUnsub = null;
    this._subscribedConn = null;
    if (typeof unsub === "function") {
      try { unsub(); } catch { /* Ignore teardown errors */ }
    } else if (unsub && typeof unsub.then === "function") {
      unsub.then((fn) => { if (typeof fn === "function") fn(); }).catch(() => {});
    }
  }

  _ensureEventSubscription() {
    const conn = this._hass?.connection;
    if (!conn?.subscribeEvents || this._subscribedConn === conn) return;
    this._unsubscribeEvents();
    this._subscribedConn = conn;
    this._eventUnsub = conn.subscribeEvents((ev) => {
      const pid = ev?.data?.person_id;
      if (pid && pid !== this._activePersonId) return;
      const scope = String(ev?.data?.event || ev?.data?.kind || ev?.data?.scope || "").toLowerCase();
      if (scope.includes("food") || scope.includes("recipe") || scope.includes("vault")) {
        this._markDirty(["diary", "vault"]);
      } else if (scope.includes("plan") || scope.includes("workout") || scope.includes("training")) {
        this._markDirty(["diary", "plan", "shopping"]);
      } else if (scope.includes("shopping")) {
        this._markDirty(["shopping"]);
      } else if (scope.includes("pref") || scope.includes("feedback")) {
        this._markDirty(["diary", "plan", "preferences"]);
      } else {
        this._markDirty("all");
      }
      this._scheduleLiveRefresh();
    }, "ha_calories_buddy_updated");
  }

  _resetWatchedSensors() {
    this._watchedEntityIds = null;
    this._watchedPersonKey = null;
    this._lastStatesRef = null;
    this._lastWatchedStates.clear();
  }

  _buildWatchedEntityIds(states, keys = null) {
    const allKeys = keys || Object.keys(states);
    this._lastStatesCount = allKeys.length;
    const allBuddy = allKeys.filter(
      (k) => k.startsWith("sensor.calories_buddy_") || k.startsWith("switch.calories_buddy_")
    );
    const slug = slugifyEntityPart(this._dashboard?.person?.display_name);
    let watched = allBuddy;
    if (slug) {
      const filtered = allBuddy.filter(
        (k) => k.startsWith(`sensor.calories_buddy_${slug}_`) || k.startsWith(`switch.calories_buddy_${slug}_`)
      );
      if (filtered.length > 0) watched = filtered;
    }
    for (const bioId of [this._dashboard?.biometrics?.weight_entity_id, this._dashboard?.biometrics?.body_fat_entity_id]) {
      if (bioId && Object.prototype.hasOwnProperty.call(states, bioId) && !watched.includes(bioId)) {
        watched = [...watched, bioId];
      }
    }
    return watched;
  }

  _watchSensorUpdates(hass) {
    if (!this.isConnected || !hass?.states || hass.states === this._lastStatesRef) return;
    const states = hass.states;
    this._lastStatesRef = states;
    const personKey = `${this._activePersonId || ""}|${this._dashboard?.person?.display_name || ""}|${this._dashboard?.biometrics?.weight_entity_id || ""}|${this._dashboard?.biometrics?.body_fat_entity_id || ""}`;
    let rebuilt = false;

    if (this._watchedEntityIds === null || personKey !== this._watchedPersonKey) {
      this._watchedEntityIds = this._buildWatchedEntityIds(states);
      this._watchedPersonKey = personKey;
      rebuilt = true;
    } else if (this._watchedEntityIds.length === 0) {
      const keys = Object.keys(states);
      if (keys.length !== this._lastStatesCount) {
        this._watchedEntityIds = this._buildWatchedEntityIds(states, keys);
        rebuilt = true;
      }
    }

    if (rebuilt) {
      this._lastWatchedStates.clear();
      for (const id of this._watchedEntityIds) this._lastWatchedStates.set(id, states[id]);
      return;
    }

    let changed = false;
    for (const id of this._watchedEntityIds) {
      if (states[id] !== this._lastWatchedStates.get(id)) {
        this._lastWatchedStates.set(id, states[id]);
        changed = true;
      }
    }
    if (this._initialized && changed) {
      this._markDirty(["diary", "trends", "plan"]);
      this._scheduleLiveRefresh();
    }
  }

  _isUserEditing() {
    if (this._activeModal && (typeof this._activeModal.isOpen !== "function" || this._activeModal.isOpen())) {
      return true;
    }
    if (this._els.modalHost && this._els.modalHost.childElementCount > 0) return true;
    if (this._controllers[controllerKeyForTab(this._activeTab)]?.isEditing?.()) return true;
    const active = this.shadowRoot?.activeElement;
    return Boolean(active && ["INPUT", "TEXTAREA", "SELECT"].includes(active.tagName));
  }

  _flushPendingLiveRefresh() {
    if (this._pendingLiveRefresh && this._busyCount === 0 && !this._isUserEditing()) {
      this._pendingLiveRefresh = false;
      this._scheduleLiveRefresh();
    }
  }

  _scheduleLiveRefresh() {
    if (!this.isConnected) return;
    if (this._busyCount > 0 || this._isUserEditing()) {
      this._pendingLiveRefresh = true;
      return;
    }
    if (this._refreshTimer) clearTimeout(this._refreshTimer);
    this._refreshTimer = setTimeout(async () => {
      this._refreshTimer = null;
      if (!this.isConnected) return;
      if (this._busyCount > 0 || this._isUserEditing()) {
        this._pendingLiveRefresh = true;
        return;
      }
      await this._refreshActiveTab({ force: true });
    }, 300);
  }

  _requestShellPatch(flags = {}) {
    if (!flags || typeof flags !== "object") return;
    for (const key of DIRTY_KEYS) {
      if (flags[key]) this._dirty[key] = true;
    }
    this._scheduleRender();
  }

  _scheduleRender() {
    if (!this.isConnected) { this._renderPendingOnConnect = true; return; }
    if (this._renderScheduled) return;
    this._renderScheduled = true;
    queueMicrotask(() => {
      this._renderScheduled = false;
      if (!this.isConnected) { this._renderPendingOnConnect = true; return; }
      this._flushRender();
    });
  }

  _flushRender() {
    const d = { ...this._dirty };
    for (const key of DIRTY_KEYS) this._dirty[key] = false;
    if (d.busy) this._patchBusy();
    if (d.header) this._patchHeader();
    if (d.error) this._patchError();
    if (d.toast) this._patchToast();
    if (d.bootstrap) this._patchBootstrap();
    if (d.tabs) this._patchTabs();
    if (d.view) this._patchView();
  }

  _patchBusy() {
    const busy = this._busyCount > 0;
    this._els.busyBar.classList.toggle("is-busy", busy);
    this._els.busyBar.setAttribute("aria-hidden", busy ? "false" : "true");
    this._els.busyBar.setAttribute("aria-busy", busy ? "true" : "false");
    this._els.refreshBtn.disabled = busy;
    this._els.trainingBtn.disabled = busy;
    for (const btn of this._els.viewHost.querySelectorAll("[data-mutation-btn]")) btn.disabled = busy;
    for (const btn of this._els.modalHost.querySelectorAll("[data-mutation-btn]")) btn.disabled = busy;
  }

  _patchHeader() {
    const lang = this._language;
    this._els.titleText.textContent = this._config.title || t(lang, "title");

    const pickerSig = `${lang}|${this._activePersonId || ""}|${this._dashboard?.person?.display_name || ""}|${this._persons.map((p) => `${p.person_id}:${p.display_name}`).join(",")}`;
    if (pickerSig !== this._personPickerSig) {
      this._personPickerSig = pickerSig;
      if (this._persons.length > 1) {
        const opts = this._persons
          .map((p) => `<option value="${escapeHtml(p.person_id)}" ${p.person_id === this._activePersonId ? "selected" : ""}>${escapeHtml(p.display_name)}</option>`)
          .join("");
        this._els.personPickerHost.innerHTML = `<select id="person-select" aria-label="${escapeHtml(t(lang, "select_person_label"))}">${opts}</select>`;
      } else {
        const singleName = this._dashboard?.person?.display_name || this._persons[0]?.display_name || "";
        this._els.personPickerHost.innerHTML = singleName ? `<span class="pill">${escapeHtml(singleName)}</span>` : "";
      }
    }

    const trainBtn = this._els.trainingBtn;
    if (this._dashboard && this._activePersonId) {
      const isTrainDay = Boolean(this._dashboard?.workouts?.is_training_day);
      const rawSource = this._dashboard?.workouts?.source || (isTrainDay ? "manual_on" : "rest");
      const sourceKey = rawSource === "activity"
        ? "training_source_activity"
        : TRAINING_SOURCE_KEYS[rawSource] || "training_source_rest";
      const sourceLabel = t(lang, sourceKey);
      const stateLabel = t(lang, isTrainDay ? "training_day_badge" : "rest_day_badge");
      trainBtn.hidden = false;
      trainBtn.classList.toggle("active", isTrainDay);
      trainBtn.textContent = isTrainDay ? "🏋️" : "🧘";
      trainBtn.title = `${stateLabel} · ${sourceLabel}`;
      trainBtn.setAttribute("aria-label", `${t(lang, "training_day_toggle_label")}: ${stateLabel} (${sourceLabel})`);
      trainBtn.setAttribute("aria-pressed", String(isTrainDay));
      trainBtn.disabled = this._busyCount > 0;
    } else {
      trainBtn.hidden = true;
    }

    const prefsLabel = t(lang, "tab_preferences");
    const prefsActive = this._activeTab === "preferences";
    this._els.prefsBtn.classList.toggle("active", prefsActive);
    this._els.prefsBtn.setAttribute("aria-pressed", String(prefsActive));
    this._els.prefsBtn.title = prefsLabel;
    this._els.prefsBtn.setAttribute("aria-label", prefsLabel);

    const refreshLabel = t(lang, "refresh_btn");
    this._els.refreshBtn.title = refreshLabel;
    this._els.refreshBtn.setAttribute("aria-label", refreshLabel);
    this._els.refreshBtn.disabled = this._busyCount > 0;
  }

  _patchError() {
    const host = this._els.errorHost;
    if (!this._error) { host.innerHTML = ""; this._scrollErrorPending = false; return; }
    const dismissLabel = escapeHtml(t(this._language, "dismiss_error_label"));
    host.innerHTML = `<div class="error-banner"><span>${escapeHtml(this._error)}</span><button type="button" class="error-close-btn" data-action="dismiss-error" aria-label="${dismissLabel}" title="${dismissLabel}">✕</button></div>`;
    if (this._scrollErrorPending) {
      this._scrollErrorPending = false;
      host.scrollIntoView?.({ behavior: "smooth", block: "nearest" });
    }
  }

  _patchToast() {
    const host = this._els.toastHost;
    if (!this._toast) { host.innerHTML = ""; return; }
    if (this._toast.type === "undo") {
      host.innerHTML = `<div class="toast"><span>${escapeHtml(this._toast.message)}</span><button type="button" class="secondary" id="undo-delete-btn">${escapeHtml(this._toast.undoLabel || t(this._language, "undo_btn"))}</button></div>`;
      return;
    }
    host.innerHTML = `<div class="toast success-toast"><span>✅ ${escapeHtml(this._toast.message)}</span></div>`;
  }

  _patchBootstrap() {
    const lang = this._language;
    if (this._bootstrapping) {
      this._els.bootstrapHost.innerHTML = `<div class="bootstrap-loading"><span class="spinner" aria-hidden="true"></span><span>${escapeHtml(t(lang, "loading"))}</span></div>`;
      this._els.bootstrapHost.hidden = false;
      this._els.tabsBar.hidden = true;
      this._els.viewHost.hidden = true;
      return;
    }
    if (!this._persons.length) {
      this._els.bootstrapHost.innerHTML = `<div class="empty-state">${escapeHtml(t(lang, "no_persons"))}</div>`;
      this._els.bootstrapHost.hidden = false;
      this._els.tabsBar.hidden = true;
      this._els.viewHost.hidden = true;
      return;
    }
    this._els.bootstrapHost.innerHTML = "";
    this._els.bootstrapHost.hidden = true;
    this._els.tabsBar.hidden = false;
    this._els.viewHost.hidden = false;
  }

  _patchTabs() {
    const lang = this._language;
    const isPrimary = PRIMARY_TABS.some((item) => item.key === this._activeTab);
    for (const { key, labelKey } of PRIMARY_TABS) {
      const btn = this._els.tabButtons.get(key);
      if (!btn) continue;
      const selected = this._activeTab === key;
      btn.textContent = t(lang, labelKey);
      btn.classList.toggle("active", selected);
      btn.setAttribute("aria-selected", String(selected));
      btn.setAttribute("tabindex", selected || (!isPrimary && key === "diary") ? "0" : "-1");
    }
    this._els.viewHost.setAttribute("aria-labelledby", isPrimary ? `tab-${this._activeTab}` : "btn-prefs-tab");
  }

  _patchView() {
    if (this._bootstrapping || !this._persons.length || !this._activePersonId) return;
    const ctrlKey = controllerKeyForTab(this._activeTab);
    const ctrl = this._controllers[ctrlKey];

    if (this._mountedController && this._mountedController !== ctrl) {
      try { this._mountedController.unmount?.(); } catch { /* Ignore teardown errors */ }
      this._mountedController = null;
    }

    if (!ctrl) {
      this._els.viewHost.innerHTML = `<div class="bootstrap-loading"><span class="spinner" aria-hidden="true"></span><span>${escapeHtml(t(this._language, "loading"))}</span></div>`;
      this._ensureController(ctrlKey)
        .then(() => { if (controllerKeyForTab(this._activeTab) === ctrlKey) this._requestShellPatch({ view: true }); })
        .catch((err) => this._setError(err?.message || t(this._language, "err_generic")));
      return;
    }

    this._mountedController = ctrl;
    if (AUX_TAB_KEYS.has(this._activeTab)) ctrl.render(this._els.viewHost, { tab: this._activeTab });
    else ctrl.render(this._els.viewHost);
    if (this._busyCount > 0) this._patchBusy();
  }
}

if (!customElements.get("ha-calories-buddy-card")) {
  customElements.define("ha-calories-buddy-card", HaCaloriesBuddyCard);
}

window.customCards = window.customCards || [];
if (!window.customCards.some((c) => c.type === "ha-calories-buddy-card")) {
  window.customCards.push({
    type: "ha-calories-buddy-card",
    name: "HA Calories Buddy",
    description: "Personal AI Dietitian, Food Diary, Meal Planner, and Barcode Scanner",
  });
}
