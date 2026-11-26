/** HA Calories Buddy Custom Lovelace Card v0.3.0 (Zero-Build Modular ES Web Component) */
import { CaloriesBuddyApi } from "./api.js";
import { openBarcodeScannerModal } from "./components/barcode-scanner.js";
import { t } from "./i18n/index.js";
import { CARD_STYLES } from "./styles.js";
import { escapeHtml } from "./utils.js";
import { renderPlanView } from "./views/plan-view.js";
import { renderPreferencesView } from "./views/preferences-view.js";
import { renderShoppingView } from "./views/shopping-view.js";
import { renderTodayView } from "./views/today-view.js";
import { renderTrendsView } from "./views/trends-view.js";
import { renderVaultView } from "./views/vault-view.js";

let _sharedStyleSheet = null;
let _supportsAdoptedStyleSheets = null;

function getSharedStyleSheet() {
  if (_supportsAdoptedStyleSheets === false) return null;
  if (_sharedStyleSheet) return _sharedStyleSheet;
  try {
    if (
      typeof CSSStyleSheet !== "undefined" &&
      typeof CSSStyleSheet.prototype.replaceSync === "function"
    ) {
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
  return String(value || "")
    .normalize("NFKD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "_")
    .replace(/^_+|_+$/g, "");
}

class HaCaloriesBuddyCard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    const sharedSheet = getSharedStyleSheet();
    const canAdopt = Boolean(sharedSheet && "adoptedStyleSheets" in this.shadowRoot);
    if (canAdopt) {
      this.shadowRoot.adoptedStyleSheets = [sharedSheet];
    }
    this.shadowRoot.innerHTML = `${canAdopt ? "" : `<style>${CARD_STYLES}</style>`}<div id="card-root"></div><div id="barcode-modal-host"></div>`;
    this._cardRoot = this.shadowRoot.querySelector("#card-root");
    this._cardRoot.addEventListener("manual-modal-closed", () => {
      this._flushPendingLiveRefresh();
    });
    this._cardRoot.addEventListener("focusout", (ev) => {
      const next = ev.relatedTarget;
      if (next && ["INPUT", "TEXTAREA", "SELECT"].includes(next.tagName)) return;
      queueMicrotask(() => this._flushPendingLiveRefresh());
    });
    this._config = {};
    this._hass = null;
    this._api = null;
    this._persons = [];
    this._activePersonId = null;
    this._activeTab = "today";
    this._dashboard = null;
    this._vaultState = {
      subTab: "foods",
      query: "",
      category: "all",
      foods: [],
      totalCount: 0,
      offset: 0,
      limit: 20,
      showAddForm: false,
      overrideFood: null,
    };
    this._recipeState = {
      loaded: false,
      query: "",
      recipes: [],
      totalCount: 0,
      showEditor: false,
      editingRecipeId: null,
      draft: null,
      quickLogRecipeId: null,
    };
    this._planState = {
      subTab: "menu",
      plan: null,
      selectedDate: null,
      showGenerateForm: false,
      showSuggestForm: false,
      suggestions: [],
      suggestMeta: null,
      suggestBudgetMode: "auto",
      swappingItemId: null,
      feedbackByTitle: {},
    };
    this._shoppingState = {
      loaded: false,
      draft: null,
      todoEntity: null,
      startDate: null,
      endDate: null,
      includeHousehold: false,
      lastCommitResult: null,
    };
    this._workoutState = {
      loaded: false,
      data: null,
      showForm: false,
    };
    this._trendsState = {
      loaded: false,
      days: 14,
      weightMetric: "weight",
      summary: null,
    };
    this._prefState = {
      loaded: false,
      context: null,
      entries: [],
      feedback: [],
    };
    this._uiState = {
      language: "en",
      busy: false,
      error: null,
      infoToast: null,
      toastLogId: null,
      editingItemId: null,
      editReplacementFood: null,
      addingToLogId: null,
      addSelectedFood: null,
      showManualWeightFallback: false,
      selectedAiSlot: null,
      quickTextDraft: "",
      macroPieMode: null,
    };
    this._initialized = false;
    this._eventUnsub = null;
    this._subscribedConn = null;
    this._refreshTimer = null;
    this._toastTimer = null;
    this._activeBarcodeModal = null;
    this._pendingLiveRefresh = false;
    this._renderScheduled = false;
    this._renderPendingOnConnect = false;
    this._lastStatesRef = null;
    this._watchedEntityIds = null;
    this._watchedPersonKey = null;
    this._lastStatesCount = -1;
    this._lastWatchedStates = new Map();
  }

  connectedCallback() {
    if (this._hass) {
      this._ensureEventSubscription();
      this._lastStatesRef = null;
      this._watchSensorUpdates(this._hass);
    }
    if (this._renderPendingOnConnect) {
      this._renderPendingOnConnect = false;
      this._scheduleRender();
    }
  }

  disconnectedCallback() {
    if (this._refreshTimer) {
      clearTimeout(this._refreshTimer);
      this._refreshTimer = null;
    }
    if (this._toastTimer) {
      clearTimeout(this._toastTimer);
      this._toastTimer = null;
    }
    if (this._activeBarcodeModal) {
      this._activeBarcodeModal.destroy();
      this._activeBarcodeModal = null;
    }
    this._unsubscribeEvents();
  }

  _showInfoToast(message) {
    if (this._toastTimer) clearTimeout(this._toastTimer);
    this._uiState.infoToast = message;
    this._scheduleRender();
    this._toastTimer = setTimeout(() => {
      this._toastTimer = null;
      this._uiState.infoToast = null;
      this._scheduleRender();
    }, 4000);
  }

  _unsubscribeEvents() {
    const unsub = this._eventUnsub;
    this._eventUnsub = null;
    this._subscribedConn = null;
    if (typeof unsub === "function") {
      try {
        unsub();
      } catch (_err) {
        // Ignore teardown errors
      }
    } else if (unsub && typeof unsub.then === "function") {
      unsub
        .then((fn) => {
          if (typeof fn === "function") fn();
        })
        .catch(() => {});
    }
  }

  _ensureEventSubscription() {
    const conn = this._hass?.connection;
    if (!conn?.subscribeEvents || this._subscribedConn === conn) return;
    this._unsubscribeEvents();
    this._subscribedConn = conn;
    this._eventUnsub = conn.subscribeEvents((ev) => {
      const pid = ev?.data?.person_id;
      if (!pid || pid === this._activePersonId) {
        this._scheduleLiveRefresh();
      }
    }, "ha_calories_buddy_updated");
  }

  _buildWatchedEntityIds(states, keys = null) {
    const allKeys = keys || Object.keys(states);
    this._lastStatesCount = allKeys.length;
    const allBuddy = [];
    for (const key of allKeys) {
      if (
        key.startsWith("sensor.calories_buddy_") ||
        key.startsWith("switch.calories_buddy_")
      ) {
        allBuddy.push(key);
      }
    }

    const displayName = this._dashboard?.person?.display_name;
    const slug = slugifyEntityPart(displayName);
    let watched = allBuddy;
    if (slug) {
      const prefixSensor = `sensor.calories_buddy_${slug}_`;
      const prefixSwitch = `switch.calories_buddy_${slug}_`;
      const filtered = allBuddy.filter(
        (key) => key.startsWith(prefixSensor) || key.startsWith(prefixSwitch)
      );
      if (filtered.length > 0) {
        watched = filtered;
      }
    }

    const weightEntity = this._dashboard?.biometrics?.weight_entity_id;
    if (
      weightEntity &&
      Object.prototype.hasOwnProperty.call(states, weightEntity) &&
      !watched.includes(weightEntity)
    ) {
      watched = [...watched, weightEntity];
    }
    const bfEntity = this._dashboard?.biometrics?.body_fat_entity_id;
    if (
      bfEntity &&
      Object.prototype.hasOwnProperty.call(states, bfEntity) &&
      !watched.includes(bfEntity)
    ) {
      watched = [...watched, bfEntity];
    }
    return watched;
  }

  _watchSensorUpdates(hass) {
    if (!this.isConnected || !hass?.states || hass.states === this._lastStatesRef) {
      return;
    }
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
      for (const id of this._watchedEntityIds) {
        this._lastWatchedStates.set(id, states[id]);
      }
      return;
    }

    let changed = false;
    for (const id of this._watchedEntityIds) {
      const st = states[id];
      if (st !== this._lastWatchedStates.get(id)) {
        this._lastWatchedStates.set(id, st);
        changed = true;
      }
    }
    if (this._initialized && changed) {
      this._scheduleLiveRefresh();
    }
  }

  _isUserEditing() {
    if (this._activeBarcodeModal) return true;
    const manualHost = this.shadowRoot?.querySelector("#manual-modal-host");
    if (manualHost && manualHost.childElementCount > 0) return true;
    if (this._recipeState.showEditor) return true;
    if (this._vaultState.showAddForm || this._vaultState.overrideFood) return true;
    if (this._uiState.editingItemId || this._uiState.addingToLogId) return true;
    if (this._workoutState.showForm) return true;
    const active = this.shadowRoot?.activeElement;
    if (active && ["INPUT", "TEXTAREA", "SELECT"].includes(active.tagName)) {
      return true;
    }
    return false;
  }

  _flushPendingLiveRefresh() {
    if (this._pendingLiveRefresh && !this._uiState.busy && !this._isUserEditing()) {
      this._pendingLiveRefresh = false;
      this._scheduleLiveRefresh();
    }
  }

  _scheduleLiveRefresh() {
    if (!this.isConnected) return;
    if (this._uiState.busy || this._isUserEditing()) {
      this._pendingLiveRefresh = true;
      return;
    }
    if (this._refreshTimer) clearTimeout(this._refreshTimer);
    this._refreshTimer = setTimeout(async () => {
      this._refreshTimer = null;
      if (!this.isConnected) return;
      if (this._uiState.busy || this._isUserEditing()) {
        this._pendingLiveRefresh = true;
        return;
      }
      await this._loadDashboard();
      if (!this.isConnected) return;
      if (this._activeTab === "plan") {
        if (this._planState.subTab === "workouts") {
          await this._loadWorkouts();
        } else if (this._planState.plan) {
          await this._loadPlan();
        }
      } else if (this._activeTab === "shopping" && this._shoppingState.loaded) {
        await this._loadShopping();
      } else if (this._activeTab === "trends" && this._trendsState.loaded) {
        await this._loadTrends(this._trendsState.days);
      } else if (this._activeTab === "vault" && this._vaultState.subTab === "recipes") {
        await this._loadRecipes(this._recipeState.query);
      }
    }, 300);
  }

  setConfig(config) {
    this._config = config || {};
    if (this._config.person_id && this._config.person_id !== this._activePersonId) {
      this._activePersonId = this._config.person_id;
      this._watchedEntityIds = null;
      this._watchedPersonKey = null;
      this._lastWatchedStates.clear();
    }
    this._renderNow();
  }

  set hass(hass) {
    const firstSet = !this._hass;
    this._hass = hass;
    if (!this._api) {
      this._api = new CaloriesBuddyApi(hass);
    } else {
      this._api.setHass(hass);
    }

    if (hass?.language && !this._dashboard?.person?.language) {
      this._uiState.language = hass.language.startsWith("it") ? "it" : "en";
    }

    if (this.isConnected) {
      this._ensureEventSubscription();
    }
    this._watchSensorUpdates(hass);

    if (firstSet && !this._initialized) {
      this._initialized = true;
      this._bootstrap();
    }
  }

  getCardSize() {
    return 7;
  }

  static getConfigElement() {
    return document.createElement("ha-calories-buddy-card-editor");
  }

  static getStubConfig() {
    return { title: "Calories Buddy" };
  }

  _syncFeedbackMap() {
    const fbMap = {};
    for (const fb of this._prefState.feedback || []) {
      const key = String(fb.title || "").trim().toLowerCase();
      if (key && fb.rating) fbMap[key] = fb.rating;
    }
    this._planState.feedbackByTitle = fbMap;
  }

  async _bootstrap() {
    if (!this._api) return;
    try {
      const resp = await this._api.listPersons();
      this._persons = resp.persons || [];
      if (!this._activePersonId && this._persons.length > 0) {
        const uid = this._hass?.user?.id;
        const matched = this._persons.find((p) => p.ha_user_id === uid);
        this._activePersonId = (matched || this._persons[0]).person_id;
      }
      if (this._activePersonId) {
        await this._loadDashboard();
      } else {
        this._scheduleRender();
      }
    } catch (err) {
      this._uiState.error = err?.message || "Failed to load persons";
      this._scheduleRender();
    }
  }

  async _loadDashboard() {
    if (!this._api || !this._activePersonId) return;
    try {
      this._uiState.error = null;
      this._pendingLiveRefresh = false;
      const data = await this._api.getDashboard(this._activePersonId);
      this._dashboard = data;
      if (data?.person?.language) {
        this._uiState.language = data.person.language;
      }
      this._scheduleRender();
    } catch (err) {
      this._uiState.error = err?.message || "Failed to load dashboard";
      this._scheduleRender();
    }
  }

  async _loadVault(query = "", category = this._vaultState.category, offset = 0) {
    if (!this._api || !this._activePersonId) return;
    try {
      const resp = await this._api.searchFoods(
        this._activePersonId,
        query,
        query.length >= 2,
        {
          category: category === "all" ? null : category,
          limit: this._vaultState.limit,
          offset,
        }
      );
      this._vaultState.query = query;
      this._vaultState.category = category || "all";
      this._vaultState.offset = Number(resp.offset || 0);
      this._vaultState.totalCount = Number(resp.total_count ?? (resp.foods || []).length);
      this._vaultState.foods = resp.foods || [];
      this._scheduleRender();
    } catch (err) {
      this._uiState.error = err?.message || "Search failed";
      this._scheduleRender();
    }
  }

  async _loadRecipes(query = "") {
    if (!this._api || !this._activePersonId) return;
    try {
      const resp = await this._api.listRecipes(this._activePersonId, query, {
        limit: 50,
        offset: 0,
      });
      this._recipeState.loaded = true;
      this._recipeState.query = query;
      this._recipeState.recipes = resp.recipes || [];
      this._recipeState.totalCount = Number(
        resp.total_count ?? this._recipeState.recipes.length
      );
      this._scheduleRender();
    } catch (err) {
      this._uiState.error = err?.message || "Failed to load recipes";
      this._scheduleRender();
    }
  }

  async _loadPlan() {
    if (!this._api || !this._activePersonId) return;
    try {
      const pid = this._activePersonId;
      const resp = await this._api.getPlan(pid);
      this._planState.plan = resp.plan || null;
      if (this._planState.plan?.days?.length && !this._planState.selectedDate) {
        const todayStr = this._dashboard?.date;
        const hasToday = this._planState.plan.days.some((d) => d.plan_date === todayStr);
        this._planState.selectedDate = hasToday
          ? todayStr
          : this._planState.plan.days[0].plan_date;
      }
      if (!this._prefState.loaded) {
        this._api
          .getPreferences(pid)
          .then((prefResp) => {
            if (!this.isConnected || this._activePersonId !== pid) return;
            this._prefState.loaded = true;
            this._prefState.context = prefResp.context || null;
            this._prefState.entries = prefResp.entries || [];
            this._prefState.feedback = prefResp.feedback || [];
            this._syncFeedbackMap();
            this._scheduleRender();
          })
          .catch(() => {});
      }
      this._scheduleRender();
    } catch (err) {
      this._uiState.error = err?.message || "Failed to load meal plan";
      this._scheduleRender();
    }
  }

  async _loadPreferences() {
    if (!this._api || !this._activePersonId) return;
    try {
      const resp = await this._api.getPreferences(this._activePersonId);
      this._prefState.loaded = true;
      this._prefState.context = resp.context || null;
      this._prefState.entries = resp.entries || [];
      this._prefState.feedback = resp.feedback || [];
      this._syncFeedbackMap();
      this._scheduleRender();
    } catch (err) {
      this._uiState.error = err?.message || "Failed to load preferences";
      this._scheduleRender();
    }
  }

  async _loadShopping() {
    if (!this._api || !this._activePersonId) return;
    try {
      const resp = await this._api.getShoppingDraft(this._activePersonId, true);
      this._shoppingState.loaded = true;
      this._shoppingState.draft = resp.draft || null;
      this._shoppingState.todoEntity =
        resp.todo_entity || this._dashboard?.person?.todo_entity || null;
      this._scheduleRender();
    } catch (err) {
      this._uiState.error = err?.message || "Failed to load shopping list";
      this._scheduleRender();
    }
  }

  async _loadWorkouts() {
    if (!this._api || !this._activePersonId) return;
    try {
      const resp = await this._api.getWorkouts(this._activePersonId);
      this._workoutState.loaded = true;
      this._workoutState.data = resp || null;
      this._scheduleRender();
    } catch (err) {
      this._uiState.error = err?.message || "Failed to load workouts";
      this._scheduleRender();
    }
  }

  async _loadTrends(days = this._trendsState.days || 14) {
    if (!this._api || !this._activePersonId) return;
    try {
      const resp = await this._api.getTrends(this._activePersonId, days);
      this._trendsState.loaded = true;
      this._trendsState.days = resp?.trends?.days || days;
      this._trendsState.summary = resp?.trends || null;
      this._scheduleRender();
    } catch (err) {
      this._uiState.error = err?.message || "Failed to load trends";
      this._scheduleRender();
    }
  }

  async _withBusy(fn) {
    this._uiState.busy = true;
    this._uiState.error = null;
    this._scheduleRender();
    try {
      await fn();
    } catch (err) {
      this._uiState.error = err?.message || "Action failed";
    } finally {
      this._uiState.busy = false;
      this._scheduleRender();
      this._flushPendingLiveRefresh();
    }
  }

  _scheduleRender() {
    if (!this.isConnected) {
      this._renderPendingOnConnect = true;
      return;
    }
    if (this._renderScheduled) return;
    this._renderScheduled = true;
    queueMicrotask(() => {
      this._renderScheduled = false;
      if (!this.isConnected) {
        this._renderPendingOnConnect = true;
        return;
      }
      this._renderNow();
    });
  }

  _render() {
    this._scheduleRender();
  }

  _renderNow() {
    if (!this.shadowRoot) return;
    const root = this._cardRoot || this.shadowRoot.querySelector("#card-root");
    if (!root) return;
    const lang = this._uiState.language;
    const cardTitle = this._config.title || t(lang, "title");

    const isTrainDay = Boolean(this._dashboard?.workouts?.is_training_day);
    const trainSource = this._dashboard?.workouts?.source || "rest";

    root.innerHTML = `
      <ha-card>
        <div class="header">
          <div class="header-title">
            <span class="header-emblem">🥗</span>
            <span>${escapeHtml(cardTitle)}</span>
          </div>
          <div class="controls-row">
            ${
              this._persons.length > 1
                ? `<select id="person-select">
                    ${this._persons
                      .map(
                        (p) =>
                          `<option value="${escapeHtml(p.person_id)}" ${p.person_id === this._activePersonId ? "selected" : ""}>${escapeHtml(p.display_name)}</option>`
                      )
                      .join("")}
                  </select>`
                : this._dashboard?.person
                  ? `<span class="pill">${escapeHtml(this._dashboard.person.display_name)}</span>`
                  : ""
            }
            ${
              this._dashboard
                ? `<button type="button" class="chip-btn ${isTrainDay ? "active" : ""}" id="btn-header-training" title="${escapeHtml(t(lang, `training_source_${trainSource}`) || trainSource)}">${isTrainDay ? "🏋️" : "🧘"}</button>`
                : ""
            }
            <button type="button" class="icon-btn ${this._activeTab === "preferences" ? "active" : ""}" id="btn-prefs-tab" title="${escapeHtml(t(lang, "tab_preferences"))}">⚙️</button>
            <button type="button" class="icon-btn" id="btn-refresh-card" title="${escapeHtml(t(lang, "refresh_btn"))}" ${this._uiState.busy ? "disabled" : ""}>↻</button>
          </div>
        </div>

        ${this._uiState.error ? `<div class="error-banner">${escapeHtml(this._uiState.error)}</div>` : ""}

        ${
          this._uiState.infoToast
            ? `<div class="toast success-toast"><span>✅ ${escapeHtml(this._uiState.infoToast)}</span></div>`
            : ""
        }

        ${
          this._uiState.toastLogId
            ? `<div class="toast">
                <span>${escapeHtml(t(lang, "meal_deleted"))}</span>
                <button type="button" class="secondary" id="undo-delete-btn">${escapeHtml(t(lang, "undo_btn"))}</button>
              </div>`
            : ""
        }

        ${
          !this._persons.length
            ? `<div class="hint-text">${escapeHtml(t(lang, "no_persons"))}</div>`
            : `
          <div class="tabs">
            <button type="button" class="tab-btn ${this._activeTab === "today" ? "active" : ""}" data-tab="today">${escapeHtml(t(lang, "tab_today"))}</button>
            <button type="button" class="tab-btn ${this._activeTab === "plan" ? "active" : ""}" data-tab="plan">${escapeHtml(t(lang, "tab_plan"))}</button>
            <button type="button" class="tab-btn ${this._activeTab === "shopping" ? "active" : ""}" data-tab="shopping">${escapeHtml(t(lang, "tab_shopping"))}</button>
            <button type="button" class="tab-btn ${this._activeTab === "vault" ? "active" : ""}" data-tab="vault">${escapeHtml(t(lang, "tab_vault"))}</button>
            <button type="button" class="tab-btn ${this._activeTab === "trends" ? "active" : ""}" data-tab="trends">${escapeHtml(t(lang, "tab_trends"))}</button>
          </div>
          <div id="view-host"></div>
        `
        }
      </ha-card>
    `;

    root.querySelector("#btn-header-training")?.addEventListener("click", async () => {
      if (!this._api || !this._activePersonId) return;
      await this._withBusy(async () => {
        await this._api.setTrainingDay(this._activePersonId, {
          is_training_day: !isTrainDay,
        });
        await this._loadDashboard();
        if (this._activeTab === "plan" && this._planState.subTab === "workouts") {
          await this._loadWorkouts();
        }
      });
    });

    root.querySelector("#btn-prefs-tab")?.addEventListener("click", async () => {
      this._activeTab =
        this._activeTab === "preferences" ? "today" : "preferences";
      if (this._activeTab === "preferences" && !this._prefState.loaded) {
        await this._loadPreferences();
      } else {
        this._render();
      }
    });

    root.querySelector("#btn-refresh-card")?.addEventListener("click", async () => {
      await this._loadDashboard();
      if (this._activeTab === "plan") {
        if (this._planState.subTab === "workouts") {
          await this._loadWorkouts();
        } else {
          await this._loadPlan();
        }
      } else if (this._activeTab === "shopping") {
        await this._loadShopping();
      } else if (this._activeTab === "trends") {
        await this._loadTrends(this._trendsState.days);
      } else if (this._activeTab === "vault") {
        if (this._vaultState.subTab === "recipes") {
          await this._loadRecipes(this._recipeState.query);
        } else {
          await this._loadVault(this._vaultState.query, this._vaultState.category, this._vaultState.offset);
        }
      } else if (this._activeTab === "preferences") {
        await this._loadPreferences();
      }
    });

    root.querySelector("#person-select")?.addEventListener("change", async (ev) => {
      this._activePersonId = ev.target.value;
      this._watchedEntityIds = null;
      this._watchedPersonKey = null;
      this._lastWatchedStates.clear();
      this._uiState.editingItemId = null;
      this._uiState.quickTextDraft = "";
      this._planState.plan = null;
      this._planState.suggestions = [];
      this._planState.suggestMeta = null;
      this._planState.feedbackByTitle = {};
      this._shoppingState.loaded = false;
      this._shoppingState.draft = null;
      this._shoppingState.lastCommitResult = null;
      this._workoutState.loaded = false;
      this._workoutState.data = null;
      this._trendsState.loaded = false;
      this._trendsState.summary = null;
      this._prefState.loaded = false;
      this._recipeState.loaded = false;
      this._recipeState.quickLogRecipeId = null;
      await this._loadDashboard();
      if (this._activeTab === "vault") {
        if (this._vaultState.subTab === "recipes") {
          await this._loadRecipes(this._recipeState.query);
        } else {
          await this._loadVault(this._vaultState.query, this._vaultState.category, 0);
        }
      } else if (this._activeTab === "plan") {
        if (this._planState.subTab === "workouts") {
          await this._loadWorkouts();
        } else {
          await this._loadPlan();
        }
      } else if (this._activeTab === "shopping") {
        await this._loadShopping();
      } else if (this._activeTab === "trends") {
        await this._loadTrends(this._trendsState.days);
      } else if (this._activeTab === "preferences") {
        await this._loadPreferences();
      }
    });

    root.querySelector("#undo-delete-btn")?.addEventListener("click", async () => {
      const rawToast = this._uiState.toastLogId;
      this._uiState.toastLogId = null;
      if (rawToast) {
        const logIds = String(rawToast).split(",").filter(Boolean);
        await this._withBusy(async () => {
          for (const lid of logIds) {
            await this._api.restoreMeal(this._activePersonId, lid);
          }
          await this._loadDashboard();
          if (this._planState.plan) await this._loadPlan();
        });
      }
    });

    root.querySelectorAll(".tab-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        this._activeTab = btn.getAttribute("data-tab");
        if (this._activeTab === "vault") {
          if (this._vaultState.subTab === "recipes" && !this._recipeState.loaded) {
            await this._loadRecipes(this._recipeState.query);
          } else if (this._vaultState.subTab !== "recipes" && this._vaultState.foods.length === 0) {
            await this._loadVault("", "all", 0);
          } else {
            this._render();
          }
        } else if (this._activeTab === "plan") {
          if (this._planState.subTab === "workouts") {
            await this._loadWorkouts();
          } else {
            await this._loadPlan();
          }
        } else if (this._activeTab === "shopping") {
          await this._loadShopping();
        } else if (this._activeTab === "trends") {
          await this._loadTrends(this._trendsState.days);
        } else if (this._activeTab === "preferences" && !this._prefState.loaded) {
          await this._loadPreferences();
        } else {
          this._render();
        }
      });
    });

    const viewHost = root.querySelector("#view-host");
    if (!viewHost || !this._dashboard) return;

    const openBarcodeForRecipe = (onPicked) => {
      this._activeBarcodeModal?.destroy();
      this._activeBarcodeModal = openBarcodeScannerModal(
        this.shadowRoot.querySelector("#barcode-modal-host"),
        {
          language: lang,
          api: this._api,
          personId: this._activePersonId,
          mealSlots: this._dashboard?.person?.meal_slots || [],
          pickOnly: true,
        },
        {
          onClose: () => {
            this._activeBarcodeModal = null;
            this._flushPendingLiveRefresh();
          },
          onSelectFood: async (food) => {
            if (food) await onPicked?.(food);
          },
        }
      );
    };

    const openBarcode = () => {
      this._activeBarcodeModal?.destroy();
      this._activeBarcodeModal = openBarcodeScannerModal(
        this.shadowRoot.querySelector("#barcode-modal-host"),
        {
          language: lang,
          api: this._api,
          personId: this._activePersonId,
          mealSlots: this._dashboard?.person?.meal_slots || [],
        },
        {
          onClose: () => {
            this._activeBarcodeModal = null;
            this._flushPendingLiveRefresh();
          },
          onVaultUpdated: async () => {
            if (this._activeTab === "vault") {
              await this._loadVault(this._vaultState.query, this._vaultState.category, this._vaultState.offset);
            } else {
              this._vaultState.foods = [];
            }
            this._showInfoToast(t(this._uiState.language, "saved_global_ok"));
          },
          onLogFood: async (itemPayload) => {
            await this._withBusy(async () => {
              await this._api.logItem(this._activePersonId, itemPayload);
              await this._loadDashboard();
            });
          },
        }
      );
    };

    if (this._activeTab === "today") {
      renderTodayView(viewHost, this._dashboard, this._uiState, {
        api: this._api,
        onSelectAiSlot: (slot) => {
          this._uiState.selectedAiSlot = slot;
        },
        onSetMacroPieMode: (mode) => {
          this._uiState.macroPieMode = mode;
          this._render();
        },
        onLogText: (text, mealSlot = null) => {
          this._uiState.quickTextDraft = "";
          return this._withBusy(async () => {
            await this._api.logText(this._activePersonId, text, null, mealSlot);
            await this._loadDashboard();
          });
        },
        onLogItem: (payload) =>
          this._withBusy(async () => {
            await this._api.logItem(this._activePersonId, payload);
            await this._loadDashboard();
          }),
        onOpenBarcode: openBarcode,
        onConfirmMeal: (logId, promote) =>
          this._withBusy(async () => {
            await this._api.confirmMeal(this._activePersonId, logId, promote);
            await this._loadDashboard();
          }),
        onDeleteMeal: (logIds) =>
          this._withBusy(async () => {
            const ids = Array.isArray(logIds) ? logIds : [logIds];
            for (const lid of ids) {
              await this._api.deleteMeal(this._activePersonId, lid);
            }
            this._uiState.toastLogId = ids.join(",");
            await this._loadDashboard();
          }),
        onUpdateMealSlot: (logIds, mealSlot) =>
          this._withBusy(async () => {
            const ids = Array.isArray(logIds) ? logIds : [logIds];
            for (const lid of ids) {
              await this._api.updateMealSlot(this._activePersonId, lid, mealSlot);
            }
            await this._loadDashboard();
          }),
        onStartEditItem: (itemId) => {
          this._uiState.editingItemId = itemId;
          this._uiState.editReplacementFood = null;
          if (itemId) {
            this._uiState.addingToLogId = null;
            this._uiState.addSelectedFood = null;
          } else {
            this._flushPendingLiveRefresh();
          }
          this._render();
        },
        onSelectEditFood: (food) => {
          this._uiState.editReplacementFood = food || null;
          this._render();
        },
        onStartAddItem: (logId) => {
          this._uiState.addingToLogId = logId || null;
          this._uiState.addSelectedFood = null;
          if (logId) {
            this._uiState.editingItemId = null;
            this._uiState.editReplacementFood = null;
          } else {
            this._flushPendingLiveRefresh();
          }
          this._render();
        },
        onSelectAddFood: (food) => {
          this._uiState.addSelectedFood = food || null;
          this._render();
        },
        onAddMealItem: (logId, itemPayload) =>
          this._withBusy(async () => {
            await this._api.addMealItem(this._activePersonId, logId, itemPayload);
            this._uiState.addingToLogId = null;
            this._uiState.addSelectedFood = null;
            await this._loadDashboard();
          }),
        onUpdateMealItem: (logId, itemId, qty, unit, state, foodId = null) =>
          this._withBusy(async () => {
            await this._api.updateMealItem(
              this._activePersonId,
              logId,
              itemId,
              qty,
              unit,
              state,
              foodId
            );
            this._uiState.editingItemId = null;
            this._uiState.editReplacementFood = null;
            await this._loadDashboard();
          }),
        onDeleteMealItem: (logId, itemId) =>
          this._withBusy(async () => {
            const resp = await this._api.deleteMealItem(
              this._activePersonId,
              logId,
              itemId
            );
            if (this._uiState.editingItemId === itemId) {
              this._uiState.editingItemId = null;
              this._uiState.editReplacementFood = null;
            }
            if (resp?.meal_deleted) {
              this._uiState.toastLogId = logId;
            }
            await this._loadDashboard();
          }),
        onPromotePlanMeal: (planItemId, scale) =>
          this._withBusy(async () => {
            await this._api.promotePlanMeal(this._activePersonId, planItemId, scale);
            await this._loadDashboard();
            if (this._planState.plan) await this._loadPlan();
          }),
        onSwapPlanMeal: (planItemId, instruction) =>
          this._withBusy(async () => {
            await this._api.swapPlanMeal(this._activePersonId, planItemId, instruction);
            await this._loadDashboard();
            if (this._planState.plan) await this._loadPlan();
          }),
        onRebalanceToday: (opts) =>
          this._withBusy(async () => {
            await this._api.rebalanceToday(this._activePersonId, opts);
            await this._loadDashboard();
            if (this._planState.plan) await this._loadPlan();
          }),
        onLogWeight: (weightKg) =>
          this._withBusy(async () => {
            await this._api.logWeight(this._activePersonId, weightKg);
            this._uiState.showManualWeightFallback = false;
            await this._loadDashboard();
          }),
        onToggleManualWeightFallback: () => {
          this._uiState.showManualWeightFallback = !this._uiState.showManualWeightFallback;
          this._render();
        },
      });
      const quickInput = viewHost.querySelector("#quick-text-input");
      if (quickInput) {
        if (this._uiState.quickTextDraft) {
          quickInput.value = this._uiState.quickTextDraft;
        }
        quickInput.addEventListener("input", () => {
          this._uiState.quickTextDraft = quickInput.value;
        });
      }
    } else if (this._activeTab === "plan") {
      renderPlanView(
        viewHost,
        this._planState,
        this._dashboard,
        this._uiState,
        {
          onSwitchPlanSubTab: async (subTab) => {
            this._planState.subTab = subTab === "workouts" ? "workouts" : "menu";
            if (this._planState.subTab === "workouts") {
              await this._loadWorkouts();
            } else if (!this._planState.plan) {
              await this._loadPlan();
            } else {
              this._render();
            }
          },
          onToggleWorkoutForm: () => {
            this._workoutState.showForm = !this._workoutState.showForm;
            if (!this._workoutState.showForm) {
              this._flushPendingLiveRefresh();
            }
            this._render();
          },
          onSetTrainingDay: (opts) =>
            this._withBusy(async () => {
              await this._api.setTrainingDay(this._activePersonId, opts);
              await this._loadDashboard();
              await this._loadWorkouts();
            }),
          onSaveWorkout: (payload) =>
            this._withBusy(async () => {
              await this._api.saveWorkoutItem(this._activePersonId, payload);
              this._workoutState.showForm = false;
              await this._loadDashboard();
              await this._loadWorkouts();
              this._showInfoToast(t(this._uiState.language, "workouts_saved_ok"));
            }),
          onDeleteWorkout: (scheduleId) =>
            this._withBusy(async () => {
              await this._api.deleteWorkoutItem(this._activePersonId, scheduleId);
              await this._loadDashboard();
              await this._loadWorkouts();
              this._showInfoToast(t(this._uiState.language, "workouts_deleted_ok"));
            }),
          onToggleGenerate: () => {
            this._planState.showGenerateForm = !this._planState.showGenerateForm;
            this._render();
          },
          onToggleSuggest: () => {
            this._planState.showSuggestForm = !this._planState.showSuggestForm;
            this._render();
          },
          onSelectDate: (d) => {
            this._planState.selectedDate = d;
            this._planState.swappingItemId = null;
            this._render();
          },
          onGeneratePlan: (opts) =>
            this._withBusy(async () => {
              const resp = await this._api.generatePlan(this._activePersonId, opts);
              this._planState.plan = resp.plan || null;
              this._planState.selectedDate = this._planState.plan?.days?.[0]?.plan_date || null;
              this._planState.showGenerateForm = false;
              await this._loadDashboard();
            }),
          onSuggestMeal: (opts) =>
            this._withBusy(async () => {
              const resp = await this._api.suggestMeal(this._activePersonId, opts);
              this._planState.suggestions = resp.suggestions || [];
              this._planState.suggestBudgetMode = opts.budget_mode || "auto";
              this._planState.suggestMeta = {
                target_macros: resp.target_macros || null,
                budget_mode_used: resp.budget_mode_used || opts.budget_mode || "auto",
                meal_slot: resp.meal_slot || opts.meal_slot || "",
              };
              this._planState.showSuggestForm = false;
            }),
          onLogSuggestion: (sug) =>
            this._withBusy(async () => {
              await this._api.logSuggestion(
                this._activePersonId,
                sug,
                1.0,
                this._dashboard?.date || null
              );
              this._planState.suggestions = [];
              this._planState.suggestMeta = null;
              await this._loadDashboard();
            }),
          onPromotePlanMeal: (planItemId, scale) =>
            this._withBusy(async () => {
              await this._api.promotePlanMeal(this._activePersonId, planItemId, scale);
              await this._loadPlan();
              await this._loadDashboard();
            }),
          onStartSwap: (itemId) => {
            this._planState.swappingItemId = itemId;
            this._render();
          },
          onSwapPlanMeal: (planItemId, instruction) =>
            this._withBusy(async () => {
              await this._api.swapPlanMeal(this._activePersonId, planItemId, instruction);
              this._planState.swappingItemId = null;
              await this._loadPlan();
              await this._loadDashboard();
            }),
          onSetFeedback: (title, rating) =>
            this._withBusy(async () => {
              await this._api.setMealFeedback(this._activePersonId, title, rating);
              const key = String(title || "").trim().toLowerCase();
              if (key) {
                this._planState.feedbackByTitle = {
                  ...(this._planState.feedbackByTitle || {}),
                  [key]: rating,
                };
              }
              this._prefState.loaded = false;
              this._showInfoToast(t(this._uiState.language, "feedback_saved_toast"));
            }),
          onRebalance: (opts) =>
            this._withBusy(async () => {
              await this._api.rebalanceToday(this._activePersonId, opts);
              await this._loadPlan();
              await this._loadDashboard();
            }),
        },
        this._workoutState
      );
    } else if (this._activeTab === "shopping") {
      renderShoppingView(
        viewHost,
        this._shoppingState,
        this._dashboard,
        this._uiState,
        this._persons.length,
        {
          onUpdateRange: (startDate, endDate) => {
            if (startDate !== null) this._shoppingState.startDate = startDate;
            if (endDate !== null) this._shoppingState.endDate = endDate;
          },
          onToggleHousehold: (val) => {
            this._shoppingState.includeHousehold = Boolean(val);
          },
          onGenerateDraft: (opts) =>
            this._withBusy(async () => {
              this._shoppingState.lastCommitResult = null;
              const resp = await this._api.generateShoppingDraft(
                this._activePersonId,
                opts
              );
              this._shoppingState.draft = resp.draft || null;
              this._shoppingState.todoEntity =
                resp.todo_entity || this._shoppingState.todoEntity;
            }),
          onUpdateItem: (draftId, itemId, patch) =>
            this._withBusy(async () => {
              const resp = await this._api.updateShoppingItem(
                this._activePersonId,
                draftId,
                itemId,
                patch
              );
              this._shoppingState.draft = resp.draft || this._shoppingState.draft;
            }),
          onAddItem: (payload) =>
            this._withBusy(async () => {
              const resp = await this._api.addShoppingItem(
                this._activePersonId,
                payload
              );
              this._shoppingState.draft = resp.draft || this._shoppingState.draft;
            }),
          onDeleteItem: (draftId, itemId) =>
            this._withBusy(async () => {
              const resp = await this._api.deleteShoppingItem(
                this._activePersonId,
                draftId,
                itemId
              );
              this._shoppingState.draft = resp.draft || this._shoppingState.draft;
            }),
          onCommitDraft: (draftId) =>
            this._withBusy(async () => {
              const resp = await this._api.commitShoppingDraft(
                this._activePersonId,
                { draft_id: draftId }
              );
              this._shoppingState.draft = resp.draft || this._shoppingState.draft;
              this._shoppingState.lastCommitResult = resp;
            }),
        }
      );
    } else if (this._activeTab === "trends") {
      renderTrendsView(viewHost, this._trendsState, this._dashboard, this._uiState, {
        onChangeDays: async (days) => {
          this._trendsState.days = days;
          await this._loadTrends(days);
        },
        onChangeMetric: (metric) => {
          this._trendsState.weightMetric = metric;
          this._render();
        },
      });
    } else if (this._activeTab === "vault") {
      renderVaultView(
        viewHost,
        this._vaultState,
        this._uiState,
        {
          api: this._api,
          onSwitchVaultSubTab: async (subTab) => {
            this._vaultState.subTab = subTab === "recipes" ? "recipes" : "foods";
            if (this._vaultState.subTab === "recipes" && !this._recipeState.loaded) {
              await this._loadRecipes(this._recipeState.query);
            } else if (
              this._vaultState.subTab === "foods" &&
              this._vaultState.foods.length === 0
            ) {
              await this._loadVault(this._vaultState.query, this._vaultState.category, 0);
            } else {
              this._render();
            }
          },
          onSearchVault: (q, cat = "all", off = 0) => this._loadVault(q, cat, off),
          onOpenBarcode: openBarcode,
          onScanRecipeBarcode: openBarcodeForRecipe,
          onToggleAddForm: () => {
            this._vaultState.showAddForm = !this._vaultState.showAddForm;
            if (!this._vaultState.showAddForm) {
              this._flushPendingLiveRefresh();
            }
            this._render();
          },
          onSelectOverrideFood: (food) => {
            this._vaultState.overrideFood = food;
            if (!food) {
              this._flushPendingLiveRefresh();
            }
            this._render();
          },
          onSaveFood: (payload) =>
            this._withBusy(async () => {
              await this._api.saveFood(this._activePersonId, payload);
              this._vaultState.showAddForm = false;
              this._vaultState.overrideFood = null;
              await this._loadVault(
                this._vaultState.query,
                this._vaultState.category,
                this._vaultState.offset
              );
            }),
          onSearchRecipes: (q) => this._loadRecipes(q),
          onToggleRecipeEditor: (open) => {
            this._recipeState.showEditor = Boolean(open);
            this._recipeState.editingRecipeId = null;
            this._recipeState.draft = this._recipeState.showEditor
              ? {
                  recipe_id: null,
                  name: "",
                  category: "other",
                  servings: 1,
                  serving_unit: "serving",
                  final_weight_g: "",
                  allow_in_planner: false,
                  notes: "",
                  ingredients: [],
                }
              : null;
            if (!this._recipeState.showEditor) {
              this._flushPendingLiveRefresh();
            }
            this._render();
          },
          onEditRecipe: (rec) => {
            this._recipeState.editingRecipeId = rec.recipe_id;
            this._recipeState.showEditor = true;
            this._recipeState.quickLogRecipeId = null;
            this._recipeState.draft = {
              recipe_id: rec.recipe_id,
              name: rec.name || "",
              category: rec.category || "other",
              servings: rec.servings || 1,
              serving_unit: rec.serving_unit || "serving",
              final_weight_g: rec.final_weight_g || "",
              allow_in_planner: Boolean(rec.allow_in_planner),
              notes: rec.notes || "",
              ingredients: (rec.ingredients || []).map((ing) => {
                const g = Math.max(1, Number(ing.grams || 100));
                const factor = 100 / g;
                const m = ing.macros || {};
                return {
                  food_id: ing.food_id || null,
                  name: ing.display_name || "",
                  raw_name: null,
                  matched_brand: null,
                  category: "other",
                  food_portions: {},
                  person_portions: {},
                  quantity: ing.input_quantity || g,
                  unit: ing.input_unit || "g",
                  state: ing.input_state || "unspecified",
                  base_quantity: ing.input_quantity || g,
                  grams_estimate: ing.grams || g,
                  ref_state: ing.input_state || "unspecified",
                  yield_factor: 1.0,
                  macros_per_100g: {
                    kcal: (Number(m.kcal) || 0) * factor,
                    protein_g: (Number(m.protein_g) || 0) * factor,
                    carbs_g: (Number(m.carbs_g) || 0) * factor,
                    fat_g: (Number(m.fat_g) || 0) * factor,
                    fiber_g: (Number(m.fiber_g) || 0) * factor,
                  },
                };
              }),
            };
            this._render();
          },
          onParseRecipeText: (text) =>
            this._withBusy(async () => {
              const resp = await this._api.parseRecipeText(this._activePersonId, text);
              const parsed = resp?.draft;
              if (parsed) {
                const cur = this._recipeState.draft || {};
                this._recipeState.draft = {
                  recipe_id: cur.recipe_id || null,
                  name: parsed.name || cur.name || "",
                  category: parsed.category || "other",
                  servings: parsed.servings || 1,
                  serving_unit: parsed.serving_unit || "serving",
                  final_weight_g: parsed.final_weight_g || "",
                  allow_in_planner: Boolean(cur.allow_in_planner),
                  notes: parsed.notes || "",
                  ingredients: (parsed.ingredients || []).map((i) => ({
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
                    grams_estimate: i.grams_estimate || 100,
                    macros_per_100g: i.macros_per_100g || null,
                    yield_factor: i.yield_factor || 1.0,
                    ref_state: i.ref_state || "ready_to_eat",
                  })),
                };
              }
            }),
          onSaveRecipe: (payload) =>
            this._withBusy(async () => {
              await this._api.saveRecipe(this._activePersonId, payload);
              this._recipeState.showEditor = false;
              this._recipeState.editingRecipeId = null;
              this._recipeState.draft = null;
              this._vaultState.foods = [];
              await this._loadRecipes(this._recipeState.query);
              this._showInfoToast(t(this._uiState.language, "recipe_saved_ok"));
            }),
          onDeleteRecipe: (recipeId) =>
            this._withBusy(async () => {
              await this._api.deleteRecipe(this._activePersonId, recipeId);
              this._vaultState.foods = [];
              await this._loadRecipes(this._recipeState.query);
              await this._loadDashboard();
              this._showInfoToast(t(this._uiState.language, "recipe_deleted_ok"));
            }),
          onToggleQuickLogRecipe: (recipeId) => {
            this._recipeState.quickLogRecipeId =
              this._recipeState.quickLogRecipeId === recipeId ? null : recipeId;
            this._render();
          },
          onQuickLogRecipe: (itemPayload) =>
            this._withBusy(async () => {
              await this._api.logItem(this._activePersonId, itemPayload);
              this._recipeState.quickLogRecipeId = null;
              await this._loadDashboard();
              if (this._planState.plan) await this._loadPlan();
              this._showInfoToast(t(this._uiState.language, "recipe_logged_ok"));
            }),
        },
        this._recipeState,
        this._dashboard
      );
    } else if (this._activeTab === "preferences") {
      renderPreferencesView(viewHost, this._prefState, this._uiState, {
        onAddPreference: (payload) =>
          this._withBusy(async () => {
            await this._api.upsertPreference(this._activePersonId, payload);
            await this._loadPreferences();
          }),
        onDeletePreference: (prefId) =>
          this._withBusy(async () => {
            await this._api.deletePreference(this._activePersonId, prefId);
            await this._loadPreferences();
          }),
        onDeleteFeedback: (feedbackId) =>
          this._withBusy(async () => {
            await this._api.deleteMealFeedback(this._activePersonId, feedbackId);
            await this._loadPreferences();
            this._showInfoToast(t(this._uiState.language, "feedback_deleted_toast"));
          }),
      });
    }
  }
}

class HaCaloriesBuddyCardEditor extends HTMLElement {
  setConfig(config) {
    this._config = config || {};
    this._render();
  }

  _render() {
    this.innerHTML = `
      <div style="display: flex; flex-direction: column; gap: 10px; padding: 8px 0;">
        <label style="font-size: 0.9rem;">
          Title
          <input id="editor-title" type="text" value="${escapeHtml(this._config?.title || "Calories Buddy")}" style="width: 100%; padding: 6px; margin-top: 4px;" />
        </label>
        <label style="font-size: 0.9rem;">
          Pin Person ID (optional, defaults to active HA user)
          <input id="editor-person" type="text" value="${escapeHtml(this._config?.person_id || "")}" style="width: 100%; padding: 6px; margin-top: 4px;" />
        </label>
      </div>
    `;
    const fire = () => {
      const next = {
        ...this._config,
        title: this.querySelector("#editor-title")?.value || "Calories Buddy",
      };
      const pid = (this.querySelector("#editor-person")?.value || "").trim();
      if (pid) next.person_id = pid;
      else delete next.person_id;
      this.dispatchEvent(new CustomEvent("config-changed", { detail: { config: next }, bubbles: true, composed: true }));
    };
    this.querySelector("#editor-title")?.addEventListener("change", fire);
    this.querySelector("#editor-person")?.addEventListener("change", fire);
  }
}

if (!customElements.get("ha-calories-buddy-card")) {
  customElements.define("ha-calories-buddy-card", HaCaloriesBuddyCard);
}
if (!customElements.get("ha-calories-buddy-card-editor")) {
  customElements.define("ha-calories-buddy-card-editor", HaCaloriesBuddyCardEditor);
}

window.customCards = window.customCards || [];
if (!window.customCards.some((c) => c.type === "ha-calories-buddy-card")) {
  window.customCards.push({
    type: "ha-calories-buddy-card",
    name: "HA Calories Buddy",
    description: "Personal AI Dietitian, Food Diary, Meal Planner, and Barcode Scanner",
  });
}
