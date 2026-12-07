/** Workouts Subview (inside Plan -> Menu | Workouts): Training Day switch, schedule, Garmin Calendar & Activities */
import { t } from "../i18n/index.js";
import {
  escapeHtml,
  formatDateShort,
  formatDateTimeShort,
  formatMacroShort,
  formatNumber,
  round1,
  wireTwoTapConfirm,
} from "../utils.js";

const _containerAbortMap = new WeakMap();

const ACTIVITY_TYPES = [
  "strength",
  "cardio",
  "running",
  "cycling",
  "hiit",
  "mobility",
  "sport",
  "other",
];

const ACTIVITY_ICONS = {
  strength: "🏋️",
  cardio: "💓",
  running: "🏃",
  cycling: "🚴",
  hiit: "⚡",
  mobility: "🧘",
  sport: "⚽",
  other: "🏅",
};

function localizeWeekday(wd, lang) {
  switch (Number(wd)) {
    case 0:
      return t(lang, "wday_0");
    case 1:
      return t(lang, "wday_1");
    case 2:
      return t(lang, "wday_2");
    case 3:
      return t(lang, "wday_3");
    case 4:
      return t(lang, "wday_4");
    case 5:
      return t(lang, "wday_5");
    case 6:
      return t(lang, "wday_6");
    default:
      return String(wd ?? "");
  }
}

function localizeActivityType(rawType, lang) {
  const norm = String(rawType || "other").trim().toLowerCase();
  switch (norm) {
    case "strength":
    case "strength_training":
      return t(lang, "wtype_strength");
    case "cardio":
      return t(lang, "wtype_cardio");
    case "running":
      return t(lang, "wtype_running");
    case "cycling":
      return t(lang, "wtype_cycling");
    case "hiit":
      return t(lang, "wtype_hiit");
    case "mobility":
    case "yoga":
    case "stretching":
      return t(lang, "wtype_mobility");
    case "sport":
    case "sports":
      return t(lang, "wtype_sport");
    case "other":
      return t(lang, "wtype_other");
    default:
      return String(rawType || t(lang, "wtype_other"));
  }
}

function localizeTrainingSource(source, lang) {
  switch (source) {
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
      return String(source || t(lang, "training_source_rest"));
  }
}

function formatWorkoutTimestamp(raw, lang) {
  if (!raw) return "";
  const str = String(raw).trim();
  if (/^\d{4}-\d{2}-\d{2}$/.test(str)) {
    return formatDateShort(str, lang);
  }
  return formatDateTimeShort(str, lang);
}

function normalizeHhmmTime(raw) {
  const cleaned = String(raw || "").trim().slice(0, 5);
  return /^\d{2}:\d{2}$/.test(cleaned) ? cleaned : "18:00";
}

function setInlineError(container, message) {
  const el = container.querySelector("#wrk-form-error");
  if (!el) return;
  if (message) {
    el.textContent = message;
    el.hidden = false;
  } else {
    el.textContent = "";
    el.hidden = true;
  }
}

export function renderWorkoutsSubview(
  container,
  workoutState,
  dashboard,
  uiState,
  callbacks = {},
  opts = {}
) {
  if (!container) return;

  let signal = opts?.signal || null;
  if (!signal) {
    const prevAbort = _containerAbortMap.get(container);
    if (prevAbort) prevAbort.abort();
    const localAbort = new AbortController();
    _containerAbortMap.set(container, localAbort);
    signal = localAbort.signal;
  }

  const lang = uiState?.language || "en";
  const busy = Boolean(uiState?.busy);
  const info = workoutState?.data || {};
  const isTraining = Boolean(
    info.is_training_day ?? dashboard?.workouts?.is_training_day
  );
  const source =
    info.training_day_source || dashboard?.workouts?.source || "rest";
  const isWearableActivity = source === "activity";
  const hasManualOverride = Boolean(info.has_manual_override);
  const schedule = info.schedule || [];
  const calendarWorkouts = info.calendar_workouts || [];
  const recentActivities = info.recent_activities || [];
  const targets = dashboard?.targets || {};
  const formError = workoutState?.error || "";

  const enabledByDay = new Map();
  for (let d = 0; d < 7; d++) enabledByDay.set(d, []);
  for (const item of schedule) {
    if (item.enabled && enabledByDay.has(item.weekday)) {
      enabledByDay.get(item.weekday).push(item);
    }
  }

  const sourceLabel = localizeTrainingSource(source, lang);
  const macroTargetsLine = formatMacroShort(targets, lang, { includeSugars: false });
  const targetKcalStr = formatNumber(Math.round(targets.target_kcal || 0), lang, 0);

  container.innerHTML = `
    <div class="training-banner ${isTraining ? "is-training" : ""}">
      <div>
        <div style="font-size: 1rem; font-weight: 700; display: flex; align-items: center; gap: 8px; flex-wrap: wrap;">
          <span>${isTraining ? "🏋️" : "🧘"} ${escapeHtml(t(lang, isTraining ? "training_day_badge" : "rest_day_badge"))}</span>
          <span class="pill ${isWearableActivity ? "info" : ""}">${isWearableActivity ? "⌚ " : ""}${escapeHtml(sourceLabel)}</span>
          ${
            info.has_manual_training_targets && isTraining
              ? `<span class="pill good">${escapeHtml(t(lang, "training_targets_on_badge"))}</span>`
              : ""
          }
        </div>
        <div class="hint-text tabular" style="margin-top: 4px;">
          ${escapeHtml(t(lang, "target"))}: <strong>${escapeHtml(targetKcalStr)} kcal</strong>${macroTargetsLine ? ` · ${escapeHtml(macroTargetsLine)}` : ""}
        </div>
      </div>
      <div class="controls-row">
        <button
          type="button"
          class="${isTraining ? "success" : "secondary"}"
          id="wrk-toggle-on"
          data-mutation-btn
          aria-pressed="${isTraining ? "true" : "false"}"
          ${busy ? "disabled" : ""}
        >${escapeHtml(t(lang, "training_set_on_btn"))}</button>
        <button
          type="button"
          class="${!isTraining ? "active-rest" : "secondary"}"
          id="wrk-toggle-off"
          data-mutation-btn
          aria-pressed="${!isTraining ? "true" : "false"}"
          ${busy ? "disabled" : ""}
        >${escapeHtml(t(lang, "training_set_off_btn"))}</button>
        ${
          hasManualOverride
            ? `<button type="button" class="chip-btn" id="wrk-reset-auto" data-mutation-btn ${busy ? "disabled" : ""}>↺ ${escapeHtml(t(lang, "training_reset_auto_btn"))}</button>`
            : ""
        }
      </div>
    </div>

    <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;margin:14px 0 8px;">
      <h3 class="section-title" style="margin:0;">🗓️ ${escapeHtml(t(lang, "workouts_weekly_title"))}</h3>
      <button type="button" class="chip-btn" id="wrk-toggle-form" aria-expanded="${workoutState?.showForm ? "true" : "false"}">${escapeHtml(t(lang, "workouts_add_btn"))}</button>
    </div>

    <div class="workout-day-strip">
      ${[0, 1, 2, 3, 4, 5, 6]
        .map((wd) => {
          const dayItems = enabledByDay.get(wd) || [];
          const has = dayItems.length > 0;
          return `
            <div class="workout-day-cell ${has ? "has-workout" : ""}" title="${escapeHtml(dayItems.map((i) => i.title).join(", "))}">
              <div>${escapeHtml(localizeWeekday(wd, lang))}</div>
              <div aria-hidden="true">${has ? dayItems.map((i) => ACTIVITY_ICONS[i.activity_type] || "🏋️").join("") : "—"}</div>
            </div>
          `;
        })
        .join("")}
    </div>

    ${
      workoutState?.showForm
        ? (() => {
            const fd = workoutState?.formDraft || {};
            const selWd = Number(fd.weekday ?? 0);
            const selType = fd.activity_type || "strength";
            return `
      <div class="meal-card" id="wrk-add-form" style="margin-bottom: 12px;">
        <div class="form-grid">
          <div class="form-field">
            <label for="wrk-weekday">${escapeHtml(t(lang, "workouts_weekday_label"))}</label>
            <select id="wrk-weekday">
              ${[0, 1, 2, 3, 4, 5, 6]
                .map((wd) => `<option value="${wd}" ${wd === selWd ? "selected" : ""}>${escapeHtml(localizeWeekday(wd, lang))}</option>`)
                .join("")}
            </select>
          </div>
          <div class="form-field">
            <label for="wrk-type">${escapeHtml(t(lang, "workouts_type_label"))}</label>
            <select id="wrk-type">
              ${ACTIVITY_TYPES.map((tp) => `<option value="${tp}" ${tp === selType ? "selected" : ""}>${ACTIVITY_ICONS[tp]} ${escapeHtml(localizeActivityType(tp, lang))}</option>`).join("")}
            </select>
          </div>
          <div class="form-field full">
            <label for="wrk-title">${escapeHtml(t(lang, "workouts_title_label"))}</label>
            <input type="text" id="wrk-title" value="${escapeHtml(fd.title || "")}" placeholder="${escapeHtml(t(lang, "workouts_title_placeholder"))}" />
          </div>
          <div class="form-field">
            <label for="wrk-duration">${escapeHtml(t(lang, "workouts_duration_label"))}</label>
            <input type="number" id="wrk-duration" min="5" max="480" value="${escapeHtml(String(fd.duration_min ?? 60))}" />
          </div>
          <div class="form-field">
            <label for="wrk-time">${escapeHtml(t(lang, "workouts_time_label"))}</label>
            <input type="time" id="wrk-time" value="${escapeHtml(fd.time_of_day || "18:00")}" />
          </div>
          <div class="form-field full">
            <label for="wrk-kcal">${escapeHtml(t(lang, "workouts_kcal_label"))}</label>
            <input type="number" id="wrk-kcal" min="0" max="10000" step="10" value="${escapeHtml(String(fd.estimated_kcal ?? ""))}" placeholder="350" />
          </div>
        </div>
        <div id="wrk-form-error" class="inline-error" role="alert" ${formError ? "" : "hidden"}>${escapeHtml(formError)}</div>
        <div class="meal-actions">
          <button type="button" class="success" id="wrk-save-btn" data-mutation-btn ${busy ? "disabled" : ""}>${escapeHtml(t(lang, "workouts_save_btn"))}</button>
          <button type="button" class="secondary" id="wrk-cancel-btn">${escapeHtml(t(lang, "cancel_btn"))}</button>
        </div>
      </div>
    `;
          })()
        : ""
    }

    ${
      !schedule.length
        ? `<div class="empty-state">${escapeHtml(t(lang, "workouts_empty"))}</div>`
        : schedule
            .map((item) => {
              const typeLabel = localizeActivityType(item.activity_type, lang);
              const enabledLabel = t(
                lang,
                item.enabled ? "workouts_enabled_on" : "workouts_enabled_off"
              );
              const durStr = formatNumber(Number(item.duration_min || 0), lang, 0);
              const kcalStr = item.estimated_kcal
                ? formatNumber(Math.round(item.estimated_kcal), lang, 0)
                : "";
              return `
                <div class="food-list-item">
                  <div>
                    <div>
                      <strong class="tabular">${escapeHtml(localizeWeekday(item.weekday, lang))} ${escapeHtml(item.time_of_day)}</strong> ·
                      ${ACTIVITY_ICONS[item.activity_type] || "🏋️"} ${escapeHtml(item.title)}
                      ${!item.enabled ? `<span class="pill warn">${escapeHtml(t(lang, "workouts_enabled_off"))}</span>` : ""}
                    </div>
                    <div class="meal-item-meta tabular">
                      ${escapeHtml(typeLabel)} · ${escapeHtml(durStr)} min${kcalStr ? ` · ~${escapeHtml(kcalStr)} kcal` : ""}
                    </div>
                  </div>
                  <div class="controls-row">
                    <button
                      type="button"
                      class="chip-btn wrk-toggle-enabled ${item.enabled ? "active" : ""}"
                      data-mutation-btn
                      data-id="${escapeHtml(item.schedule_id)}"
                      aria-pressed="${item.enabled ? "true" : "false"}"
                      ${busy ? "disabled" : ""}
                    >${escapeHtml(enabledLabel)}</button>
                    <button
                      type="button"
                      class="icon-danger-btn wrk-delete-btn"
                      data-mutation-btn
                      data-id="${escapeHtml(item.schedule_id)}"
                      aria-label="${escapeHtml(t(lang, "delete_btn"))}: ${escapeHtml(item.title)}"
                      title="${escapeHtml(t(lang, "delete_btn"))}"
                      ${busy ? "disabled" : ""}
                    >✕</button>
                  </div>
                </div>
              `;
            })
            .join("")
    }

    ${
      calendarWorkouts.length
        ? `<h3 class="section-title">📅 ${escapeHtml(t(lang, "workouts_calendar_title"))}</h3>
           ${calendarWorkouts
             .map((cw) => {
               const startFormatted = formatWorkoutTimestamp(cw.start, lang);
               return `
                 <div class="food-list-item">
                   <div>
                     <strong>${escapeHtml(cw.summary)}</strong>
                     <div class="meal-item-meta tabular">${escapeHtml(startFormatted)}${cw.description ? ` · ${escapeHtml(String(cw.description).slice(0, 80))}` : ""}</div>
                   </div>
                 </div>
               `;
             })
             .join("")}`
        : ""
    }

    <h3 class="section-title">⌚ ${escapeHtml(t(lang, "workouts_recent_title"))}</h3>
    ${
      !recentActivities.length
        ? `<div class="hint-text">${escapeHtml(t(lang, "workouts_no_activities"))}</div>`
        : recentActivities
            .slice(0, 6)
            .map((act) => {
              const typeLabel = localizeActivityType(act.activity_type, lang);
              const startFormatted = formatWorkoutTimestamp(act.start_time, lang);
              const durStr = act.duration_min
                ? `${formatNumber(round1(act.duration_min), lang, 1)} min`
                : "";
              const distStr = act.distance_km
                ? `${formatNumber(round1(act.distance_km), lang, 1)} km`
                : "";
              const metaParts = [typeLabel, durStr, distStr, startFormatted].filter(Boolean);
              return `
                <div class="food-list-item">
                  <div>
                    <strong>${escapeHtml(act.name)}</strong>
                    <div class="meal-item-meta tabular">
                      ${metaParts.map((part) => escapeHtml(part)).join(" · ")}
                    </div>
                  </div>
                  ${
                    act.calories
                      ? `<span class="pill tabular">${escapeHtml(formatNumber(Math.round(act.calories), lang, 0))} kcal</span>`
                      : ""
                  }
                </div>
              `;
            })
            .join("")
    }
  `;

  const submitWorkoutForm = () => {
    const saveBtn = container.querySelector("#wrk-save-btn");
    if (saveBtn?.disabled) return;
    const title = (container.querySelector("#wrk-title")?.value || "").trim();
    if (!title) {
      setInlineError(container, t(lang, "validation_required"));
      container.querySelector("#wrk-title")?.focus();
      return;
    }
    const durationMin = Number(container.querySelector("#wrk-duration")?.value);
    if (!Number.isFinite(durationMin) || durationMin < 5 || durationMin > 480) {
      setInlineError(container, t(lang, "validation_positive_number"));
      container.querySelector("#wrk-duration")?.focus();
      return;
    }
    const kcalRaw = (container.querySelector("#wrk-kcal")?.value || "").trim();
    let estimatedKcal = null;
    if (kcalRaw !== "") {
      const parsedKcal = Number(kcalRaw);
      if (!Number.isFinite(parsedKcal) || parsedKcal < 0 || parsedKcal > 10000) {
        setInlineError(container, t(lang, "validation_non_negative_number"));
        container.querySelector("#wrk-kcal")?.focus();
        return;
      }
      estimatedKcal = parsedKcal;
    }
    setInlineError(container, "");
    callbacks.onSaveWorkout?.({
      weekday: Number(container.querySelector("#wrk-weekday")?.value || 0),
      activity_type: container.querySelector("#wrk-type")?.value || "strength",
      title,
      duration_min: Math.round(durationMin),
      time_of_day: normalizeHhmmTime(container.querySelector("#wrk-time")?.value),
      estimated_kcal: estimatedKcal,
      enabled: true,
    });
  };

  // Wire two-tap confirmation on destructive delete workout buttons.
  const confirmLabel = t(lang, "confirm_delete_btn");
  const twoTapCleanups = [];
  container.querySelectorAll(".wrk-delete-btn").forEach((btn) => {
    twoTapCleanups.push(
      wireTwoTapConfirm(btn, {
        confirmLabel,
        signal,
        onConfirm: () => {
          const id = btn.getAttribute("data-id");
          if (id) callbacks.onDeleteWorkout?.(id);
        },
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

  // Delegated click handler for all workout actions.
  container.addEventListener(
    "click",
    (ev) => {
      const target = ev.target?.closest?.("button");
      if (!target || !container.contains(target)) return;

      if (target.id === "wrk-toggle-on") {
        callbacks.onSetTrainingDay?.({ is_training_day: true });
        return;
      }
      if (target.id === "wrk-toggle-off") {
        callbacks.onSetTrainingDay?.({ is_training_day: false });
        return;
      }
      if (target.id === "wrk-reset-auto") {
        callbacks.onSetTrainingDay?.({ clear_override: true });
        return;
      }
      if (target.id === "wrk-toggle-form" || target.id === "wrk-cancel-btn") {
        callbacks.onToggleWorkoutForm?.();
        return;
      }
      if (target.id === "wrk-save-btn") {
        submitWorkoutForm();
        return;
      }
      if (target.classList.contains("wrk-toggle-enabled")) {
        const id = target.getAttribute("data-id");
        const found = schedule.find((s) => s.schedule_id === id);
        if (found) {
          callbacks.onSaveWorkout?.({
            schedule_id: found.schedule_id,
            weekday: found.weekday,
            title: found.title,
            activity_type: found.activity_type,
            duration_min: found.duration_min,
            estimated_kcal: found.estimated_kcal,
            time_of_day: normalizeHhmmTime(found.time_of_day),
            notes: found.notes || "",
            enabled: !found.enabled,
          });
        }
      }
    },
    { signal }
  );

  // Delegated Enter-to-submit for Add Workout form inputs.
  container.addEventListener(
    "keydown",
    (ev) => {
      if (ev.key !== "Enter") return;
      const el = ev.target;
      if (!el || el.tagName !== "INPUT") return;
      if (
        el.id === "wrk-title" ||
        el.id === "wrk-duration" ||
        el.id === "wrk-time" ||
        el.id === "wrk-kcal"
      ) {
        ev.preventDefault();
        submitWorkoutForm();
      }
    },
    { signal }
  );

  const syncWorkoutDraft = (ev) => {
    const el = ev.target;
    if (!el || !el.id) return;
    if (el.id === "wrk-weekday") {
      callbacks.onUpdateWorkoutDraft?.({ weekday: Number(el.value || 0) });
    } else if (el.id === "wrk-type") {
      callbacks.onUpdateWorkoutDraft?.({ activity_type: el.value || "strength" });
    } else if (el.id === "wrk-title") {
      callbacks.onUpdateWorkoutDraft?.({ title: el.value });
    } else if (el.id === "wrk-duration") {
      callbacks.onUpdateWorkoutDraft?.({ duration_min: el.value });
    } else if (el.id === "wrk-time") {
      callbacks.onUpdateWorkoutDraft?.({ time_of_day: el.value });
    } else if (el.id === "wrk-kcal") {
      callbacks.onUpdateWorkoutDraft?.({ estimated_kcal: el.value });
    }
  };
  container.addEventListener("input", syncWorkoutDraft, { signal });
  container.addEventListener("change", syncWorkoutDraft, { signal });
}
