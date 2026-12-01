/** Lovelace visual configuration editor for ha-calories-buddy-card */
import { CaloriesBuddyApi } from "../api.js";
import {
  ensureLanguageLoaded,
  isLanguageLoaded,
  resolveLang,
  t,
} from "../i18n/index.js";
import { CARD_EDITOR_STYLES } from "../styles.js";

let _editorStyleSheet = null;
let _supportsAdoptedStyleSheets = null;

function getEditorStyleSheet() {
  if (_supportsAdoptedStyleSheets === false) return null;
  if (_editorStyleSheet) return _editorStyleSheet;
  try {
    if (
      typeof CSSStyleSheet !== "undefined" &&
      typeof CSSStyleSheet.prototype.replaceSync === "function"
    ) {
      const sheet = new CSSStyleSheet();
      sheet.replaceSync(CARD_EDITOR_STYLES);
      _editorStyleSheet = sheet;
      _supportsAdoptedStyleSheets = true;
      return _editorStyleSheet;
    }
  } catch {
    // Fallback to inline <style> when constructable stylesheets are unsupported
  }
  _supportsAdoptedStyleSheets = false;
  return null;
}

export class HaCaloriesBuddyCardEditor extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });

    const sharedSheet = getEditorStyleSheet();
    const canAdopt = Boolean(
      sharedSheet && "adoptedStyleSheets" in this.shadowRoot
    );
    if (canAdopt) {
      this.shadowRoot.adoptedStyleSheets = [sharedSheet];
    }

    this.shadowRoot.innerHTML = `${canAdopt ? "" : `<style>${CARD_EDITOR_STYLES}</style>`}
      <div class="editor-root">
        <div class="editor-field">
          <label id="editor-title-label" for="editor-title"></label>
          <input id="editor-title" type="text" autocomplete="off" />
        </div>
        <div class="editor-field">
          <label id="editor-person-label" for="editor-person"></label>
          <select id="editor-person" aria-describedby="editor-person-hint"></select>
          <div id="editor-person-hint" class="editor-hint"></div>
        </div>
      </div>
    `;

    this._titleLabelEl = this.shadowRoot.querySelector("#editor-title-label");
    this._titleInputEl = this.shadowRoot.querySelector("#editor-title");
    this._personLabelEl = this.shadowRoot.querySelector("#editor-person-label");
    this._personSelectEl = this.shadowRoot.querySelector("#editor-person");
    this._personHintEl = this.shadowRoot.querySelector("#editor-person-hint");

    this._config = {};
    this._hass = null;
    this._api = null;
    this._lang = "en";
    this._loadingLang = null;
    this._renderedWithLoadedLang = false;
    this._persons = [];
    this._personsFetchedConn = null;
    this._personsReqSeq = 0;
    this._personsLoadFailed = false;
    this._lastOptionsKey = null;

    this._titleInputEl.addEventListener("input", () => {
      this._emitConfigChanged();
    });
    this._titleInputEl.addEventListener("change", () => {
      this._emitConfigChanged();
      this._syncTitleInputValue();
    });
    this._personSelectEl.addEventListener("change", () => {
      this._emitConfigChanged();
      this._renderPersonOptions();
    });

    this._render();
  }

  connectedCallback() {
    if (this._personsLoadFailed && this._hass) {
      const connKey = this._hass.connection || "__default__";
      this._loadPersons(connKey);
    }
  }

  setConfig(config) {
    this._config = config && typeof config === "object" ? { ...config } : {};
    this._syncInputs();
  }

  get hass() {
    return this._hass;
  }

  set hass(hass) {
    this._hass = hass || null;
    if (!hass) return;

    if (!this._api) {
      this._api = new CaloriesBuddyApi(hass);
    } else {
      this._api.setHass(hass);
    }

    const nextLang = resolveLang(hass?.locale?.language || hass?.language);
    const langChanged = nextLang !== this._lang;
    this._lang = nextLang;

    if (!isLanguageLoaded(nextLang)) {
      if (langChanged) {
        this._render();
      }
      if (this._loadingLang !== nextLang) {
        this._loadingLang = nextLang;
        ensureLanguageLoaded(nextLang)
          .then(() => {
            if (this._loadingLang === nextLang) {
              this._loadingLang = null;
            }
            if (this._lang === nextLang) {
              this._render();
            }
          })
          .catch(() => {
            if (this._loadingLang === nextLang) {
              this._loadingLang = null;
            }
          });
      }
    } else if (langChanged || !this._renderedWithLoadedLang) {
      this._render();
    }

    const connKey = hass.connection || "__default__";
    if (
      typeof hass.callWS === "function" &&
      this._personsFetchedConn !== connKey
    ) {
      this._loadPersons(connKey);
    }
  }

  async _loadPersons(connKey) {
    if (!this._api || typeof this._hass?.callWS !== "function") return;
    const reqSeq = ++this._personsReqSeq;
    this._personsFetchedConn = connKey;
    this._personsLoadFailed = false;
    try {
      const resp = await this._api.listPersons();
      if (reqSeq !== this._personsReqSeq) return;
      this._persons = Array.isArray(resp?.persons) ? resp.persons : [];
      this._renderPersonOptions();
    } catch {
      if (reqSeq !== this._personsReqSeq) return;
      this._personsLoadFailed = true;
      this._renderPersonOptions();
    }
  }

  _syncTitleInputValue() {
    if (!this._titleInputEl) return;
    const titleValue =
      this._config.title !== undefined && this._config.title !== null
        ? String(this._config.title)
        : "";
    if (this._titleInputEl.value !== titleValue) {
      this._titleInputEl.value = titleValue;
    }
  }

  _syncInputs() {
    if (
      this._titleInputEl &&
      this.shadowRoot.activeElement !== this._titleInputEl
    ) {
      this._syncTitleInputValue();
    }
    this._renderPersonOptions();
  }

  _renderLabels() {
    const lang = this._lang;
    this._renderedWithLoadedLang = isLanguageLoaded(lang);
    if (this._titleLabelEl) {
      this._titleLabelEl.textContent = t(lang, "editor_title_label");
    }
    if (this._titleInputEl) {
      this._titleInputEl.placeholder = t(lang, "title");
    }
    if (this._personLabelEl) {
      this._personLabelEl.textContent = t(lang, "editor_person_label");
    }
    if (this._personHintEl) {
      this._personHintEl.textContent = t(lang, "editor_person_hint");
    }
  }

  _renderPersonOptions() {
    if (!this._personSelectEl) return;
    const lang = this._lang;
    const selectedPersonId =
      this._config.person_id !== undefined && this._config.person_id !== null
        ? String(this._config.person_id).trim()
        : "";

    const entries = [{ value: "", label: t(lang, "editor_person_auto") }];
    const seen = new Set();
    let hasSelected = selectedPersonId === "";

    for (const person of this._persons) {
      const pid = String(person?.person_id || "").trim();
      if (!pid || seen.has(pid)) continue;
      seen.add(pid);
      const displayName = String(person?.display_name || "").trim();
      entries.push({ value: pid, label: displayName || pid });
      if (pid === selectedPersonId) {
        hasSelected = true;
      }
    }

    if (selectedPersonId && !hasSelected) {
      entries.push({ value: selectedPersonId, label: selectedPersonId });
    }

    const optionsKey = JSON.stringify(entries);
    if (optionsKey !== this._lastOptionsKey) {
      this._lastOptionsKey = optionsKey;
      const frag = document.createDocumentFragment();
      for (const entry of entries) {
        const opt = document.createElement("option");
        opt.value = entry.value;
        opt.textContent = entry.label;
        frag.appendChild(opt);
      }
      this._personSelectEl.replaceChildren(frag);
    }

    if (this._personSelectEl.value !== selectedPersonId) {
      this._personSelectEl.value = selectedPersonId;
    }
  }

  _render() {
    this._renderLabels();
    this._syncInputs();
  }

  _emitConfigChanged() {
    const nextConfig = { ...this._config };
    const title = (this._titleInputEl?.value || "").trim();
    if (title) {
      nextConfig.title = title;
    } else {
      delete nextConfig.title;
    }

    const personId = (this._personSelectEl?.value || "").trim();
    if (personId) {
      nextConfig.person_id = personId;
    } else {
      delete nextConfig.person_id;
    }

    const prevTitle =
      typeof this._config.title === "string" ? this._config.title : undefined;
    const prevPersonId =
      typeof this._config.person_id === "string"
        ? this._config.person_id
        : undefined;

    if (
      nextConfig.title === prevTitle &&
      nextConfig.person_id === prevPersonId &&
      Object.prototype.hasOwnProperty.call(nextConfig, "title") ===
        Object.prototype.hasOwnProperty.call(this._config, "title") &&
      Object.prototype.hasOwnProperty.call(nextConfig, "person_id") ===
        Object.prototype.hasOwnProperty.call(this._config, "person_id")
    ) {
      return;
    }

    this._config = nextConfig;
    this.dispatchEvent(
      new CustomEvent("config-changed", {
        detail: { config: nextConfig },
        bubbles: true,
        composed: true,
      })
    );
  }
}

if (
  typeof customElements !== "undefined" &&
  !customElements.get("ha-calories-buddy-card-editor")
) {
  customElements.define(
    "ha-calories-buddy-card-editor",
    HaCaloriesBuddyCardEditor
  );
}
