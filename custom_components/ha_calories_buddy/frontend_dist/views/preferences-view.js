/** Preferences View: Two-tier Global Household & Personal constraints, tastes, learned foods */
import { t } from "../i18n/index.js";
import { escapeHtml, wireTwoTapConfirm } from "../utils.js";

const TARGET_TYPE_OPTIONS = ["ingredient", "brand", "category", "dish"];

const TARGET_TYPE_KEYS = {
  ingredient: "pref_type_ingredient",
  brand: "pref_type_brand",
  category: "pref_type_category",
  dish: "pref_type_dish",
};

const STANCE_OPTIONS = [
  "allergy",
  "intolerance",
  "blacklist",
  "dislike",
  "like",
  "love",
  "preferred_brand",
];

const STANCE_KEYS = {
  allergy: "stance_allergy",
  intolerance: "stance_intolerance",
  blacklist: "stance_blacklist",
  dislike: "stance_dislike",
  like: "stance_like",
  love: "stance_love",
  preferred_brand: "stance_preferred_brand",
};

const FEEDBACK_RATING_KEYS = {
  like: "feedback_rating_like",
  dislike: "feedback_rating_dislike",
  never_suggest: "feedback_rating_never_suggest",
};

function localizeTargetType(targetType, lang) {
  const key = TARGET_TYPE_KEYS[targetType];
  return key ? t(lang, key) : String(targetType || "");
}

function localizeStance(stance, lang) {
  const key = STANCE_KEYS[stance];
  return key ? t(lang, key) : String(stance || "");
}

function localizeFeedbackRating(rating, lang) {
  const key = FEEDBACK_RATING_KEYS[rating];
  return key ? t(lang, key) : String(rating || "");
}

function stancePillClass(stance) {
  if (stance === "allergy" || stance === "intolerance" || stance === "blacklist") {
    return "bad";
  }
  if (stance === "dislike") return "warn";
  if (stance === "like" || stance === "love" || stance === "preferred_brand") {
    return "good";
  }
  return "";
}

function feedbackPillClass(rating) {
  if (rating === "never_suggest") return "bad";
  if (rating === "dislike") return "warn";
  if (rating === "like") return "good";
  return "";
}

const _containerAborts = new WeakMap();

function bindContainerSignal(container, externalSignal) {
  const prev = _containerAborts.get(container);
  if (prev) prev.abort();
  const local = new AbortController();
  _containerAborts.set(container, local);
  if (externalSignal) {
    if (externalSignal.aborted) {
      local.abort();
    } else {
      externalSignal.addEventListener("abort", () => local.abort(), {
        once: true,
        signal: local.signal,
      });
    }
  }
  return local.signal;
}

export function renderPreferencesView(
  container,
  prefState,
  uiState,
  callbacks = {}
) {
  const lang = uiState?.language || "en";
  const busy = Boolean(uiState?.busy);
  const signal = bindContainerSignal(container, callbacks?.signal);
  const listenerOpts = { signal };

  if (prefState?.loading && !prefState?.loaded) {
    container.innerHTML = `
      <div class="bootstrap-loading" role="status" aria-live="polite">
        <span class="spinner" aria-hidden="true"></span>
        <span>${escapeHtml(t(lang, "loading"))}</span>
      </div>
    `;
    return;
  }

  const entries = prefState?.entries || [];
  const ctx = prefState?.context || {};
  const feedback = prefState?.feedback || [];
  const draft = prefState?.formDraft || {};
  const draftScope = draft.scope === "global" ? "global" : "person";
  const draftType = TARGET_TYPE_OPTIONS.includes(draft.target_type)
    ? draft.target_type
    : "ingredient";
  const draftStance = STANCE_OPTIONS.includes(draft.stance) ? draft.stance : "like";
  const draftValue = draft.target_value || "";

  const globalEntries = entries.filter((e) => e.scope === "global");
  const personEntries = entries.filter((e) => e.scope === "person");

  const renderEntryRow = (e) => {
    const delAria = `${t(lang, "delete_btn")} ${e.target_value}`;
    return `
    <div class="food-list-item">
      <div>
        <strong>${escapeHtml(e.target_value)}</strong>
        <span class="pill ${stancePillClass(e.stance)}">${escapeHtml(localizeStance(e.stance, lang))}</span>
        <span class="pill">${escapeHtml(localizeTargetType(e.target_type, lang))}</span>
        ${e.notes ? `<div class="meal-item-meta">${escapeHtml(e.notes)}</div>` : ""}
      </div>
      <button type="button" class="secondary del-pref-btn" data-id="${escapeHtml(e.pref_id)}" data-mutation-btn aria-label="${escapeHtml(delAria)}" title="${escapeHtml(t(lang, "delete_btn"))}" ${busy ? "disabled" : ""}>✕</button>
    </div>
  `;
  };

  container.innerHTML = `
    <div class="meal-card" style="margin-bottom: 12px;">
      <div style="font-weight: 600; margin-bottom: 8px;">${escapeHtml(t(lang, "pref_add_title"))}</div>
      <div class="form-grid">
        <div class="form-field">
          <label for="pref-scope">${escapeHtml(t(lang, "pref_scope_label"))}</label>
          <select id="pref-scope">
            <option value="person" ${draftScope === "person" ? "selected" : ""}>${escapeHtml(t(lang, "pref_scope_person"))}</option>
            <option value="global" ${draftScope === "global" ? "selected" : ""}>${escapeHtml(t(lang, "pref_scope_global"))}</option>
          </select>
        </div>
        <div class="form-field">
          <label for="pref-type">${escapeHtml(t(lang, "pref_type_label"))}</label>
          <select id="pref-type">
            ${TARGET_TYPE_OPTIONS.map(
              (tt) =>
                `<option value="${escapeHtml(tt)}" ${draftType === tt ? "selected" : ""}>${escapeHtml(localizeTargetType(tt, lang))}</option>`
            ).join("")}
          </select>
        </div>
        <div class="form-field">
          <label for="pref-value">${escapeHtml(t(lang, "pref_value_label"))}</label>
          <input type="text" id="pref-value" placeholder="${escapeHtml(t(lang, "pref_value_placeholder"))}" value="${escapeHtml(draftValue)}" />
        </div>
        <div class="form-field">
          <label for="pref-stance">${escapeHtml(t(lang, "pref_stance_label"))}</label>
          <select id="pref-stance">
            ${STANCE_OPTIONS.map(
              (st) =>
                `<option value="${escapeHtml(st)}" ${draftStance === st ? "selected" : ""}>${escapeHtml(localizeStance(st, lang))}</option>`
            ).join("")}
          </select>
        </div>
      </div>
      <div id="pref-add-error" class="inline-error" role="alert" hidden></div>
      <div style="margin-top: 8px;">
        <button type="button" class="success" id="add-pref-btn" data-mutation-btn ${busy ? "disabled" : ""}>${escapeHtml(t(lang, "pref_add_btn"))}</button>
      </div>
    </div>

    <h3 class="section-title">${escapeHtml(t(lang, "pref_person_title"))}</h3>
    ${
      personEntries.length
        ? personEntries.map(renderEntryRow).join("")
        : `<div class="empty-state">${escapeHtml(t(lang, "pref_empty"))}</div>`
    }

    <h3 class="section-title">${escapeHtml(t(lang, "pref_global_title"))}</h3>
    ${
      globalEntries.length
        ? globalEntries.map(renderEntryRow).join("")
        : `<div class="empty-state">${escapeHtml(t(lang, "pref_empty"))}</div>`
    }

    <h3 class="section-title">${escapeHtml(t(lang, "pref_frequent_title"))}</h3>
    <div class="pills">
      ${
        (ctx.top_frequent_foods || []).length
          ? ctx.top_frequent_foods
              .map((f) => `<span class="pill">${escapeHtml(f)}</span>`)
              .join("")
          : `<span class="hint-text">—</span>`
      }
    </div>

    ${
      feedback.length
        ? `<h3 class="section-title">${escapeHtml(t(lang, "pref_feedback_title"))}</h3>
           ${feedback
             .map((fb) => {
               const delFbAria = `${t(lang, "delete_btn")} ${fb.title}`;
               return `
             <div class="food-list-item">
               <div>
                 <strong>${escapeHtml(fb.title)}</strong>
                 <span class="pill ${feedbackPillClass(fb.rating)}">${escapeHtml(localizeFeedbackRating(fb.rating, lang))}</span>
               </div>
               <button type="button" class="secondary del-fb-btn" data-id="${escapeHtml(fb.feedback_id)}" data-mutation-btn aria-label="${escapeHtml(delFbAria)}" title="${escapeHtml(t(lang, "delete_btn"))}" ${busy ? "disabled" : ""}>✕</button>
             </div>
           `;
             })
             .join("")}`
        : ""
    }
  `;

  const setFormError = (msg) => {
    const errEl = container.querySelector("#pref-add-error");
    if (errEl) {
      errEl.textContent = msg || "";
      errEl.hidden = !msg;
    }
  };

  const syncFormDraft = () => {
    callbacks.onUpdateDraft?.({
      scope: container.querySelector("#pref-scope")?.value || "person",
      target_type: container.querySelector("#pref-type")?.value || "ingredient",
      target_value: container.querySelector("#pref-value")?.value || "",
      stance: container.querySelector("#pref-stance")?.value || "like",
    });
  };

  const submitAddPreference = () => {
    const valInput = container.querySelector("#pref-value");
    const val = (valInput?.value || "").trim();
    if (!val) {
      setFormError(t(lang, "validation_required"));
      valInput?.focus();
      return;
    }
    setFormError("");
    callbacks.onAddPreference?.({
      scope: container.querySelector("#pref-scope")?.value || "person",
      target_type: container.querySelector("#pref-type")?.value || "ingredient",
      target_value: val,
      stance: container.querySelector("#pref-stance")?.value || "like",
    });
  };

  container.addEventListener(
    "click",
    (ev) => {
      const target = ev.target;
      if (!(target instanceof Element)) return;
      if (target.closest("#add-pref-btn")) {
        submitAddPreference();
      }
    },
    listenerOpts
  );

  container.addEventListener(
    "input",
    (ev) => {
      const target = ev.target;
      if (!(target instanceof HTMLElement)) return;
      if (target.id === "pref-value") {
        setFormError("");
        syncFormDraft();
      }
    },
    listenerOpts
  );

  container.addEventListener(
    "change",
    (ev) => {
      const target = ev.target;
      if (!(target instanceof HTMLElement)) return;
      if (
        target.id === "pref-scope" ||
        target.id === "pref-type" ||
        target.id === "pref-stance"
      ) {
        syncFormDraft();
      }
    },
    listenerOpts
  );

  container.addEventListener(
    "keydown",
    (ev) => {
      if (ev.key !== "Enter") return;
      const target = ev.target;
      if (!(target instanceof HTMLElement)) return;
      if (target.id === "pref-value") {
        ev.preventDefault();
        submitAddPreference();
      }
    },
    listenerOpts
  );

  const confirmLabel = t(lang, "confirm_delete_btn");
  const cleanups = [];

  container.querySelectorAll(".del-pref-btn").forEach((btn) => {
    const cleanup = wireTwoTapConfirm(btn, {
      confirmLabel,
      lang,
      signal,
      onConfirm: () => {
        const id = btn.getAttribute("data-id");
        if (id) callbacks.onDeletePreference?.(id);
      },
    });
    cleanups.push(cleanup);
  });

  container.querySelectorAll(".del-fb-btn").forEach((btn) => {
    const cleanup = wireTwoTapConfirm(btn, {
      confirmLabel,
      lang,
      signal,
      onConfirm: () => {
        const id = btn.getAttribute("data-id");
        if (id) callbacks.onDeleteFeedback?.(id);
      },
    });
    cleanups.push(cleanup);
  });

  if (signal && cleanups.length) {
    signal.addEventListener(
      "abort",
      () => {
        for (const fn of cleanups) fn();
      },
      { once: true }
    );
  }
}
