/** Trends View: 7/14/30/90d Mobile-Legible Native SVG Charts, Inline g/kg, Sugars & Adaptive TDEE */
import { t } from "../i18n/index.js";
import {
  escapeHtml,
  formatAxisDate,
  formatDateShort,
  formatGPerKg,
  formatMacroShort,
  formatNumber,
  formatSugarsSubline,
  localizeEngineName,
  localizeSafetyWarning,
  round1,
} from "../utils.js";

const SVG_W = 460;
const SVG_H = 190;
const PAD_L = 44;
const PAD_R = 20;
const PAD_T = 16;
const PAD_B = 30;
const PLOT_W = SVG_W - PAD_L - PAD_R;
const PLOT_H = SVG_H - PAD_T - PAD_B;
const AXIS_FONT_SIZE = "11.5";

const TRENDS_STATUS_KEYS = {
  on_track: "trends_status_on_track",
  faster_than_expected: "trends_status_faster_than_expected",
  slower_than_expected: "trends_status_slower_than_expected",
  drifting: "trends_status_drifting",
  insufficient_data: "trends_status_insufficient_data",
};

const TRENDS_CONF_KEYS = {
  high: "trends_conf_high",
  medium: "trends_conf_medium",
  bootstrapping: "trends_conf_bootstrapping",
  low_adherence: "trends_conf_low_adherence",
};

function localizeTrendStatus(status, lang) {
  const key = TRENDS_STATUS_KEYS[status];
  return key ? t(lang, key) : String(status || "");
}

function localizeTrendConfidence(conf, lang) {
  const key = TRENDS_CONF_KEYS[conf];
  return key ? t(lang, key) : String(conf || "");
}

function buildTickIndices(n) {
  if (n <= 1) return [0];
  const targetTicks = n <= 7 ? Math.min(n, 4) : 4;
  const set = new Set([0, n - 1]);
  for (let i = 1; i < targetTicks - 1; i += 1) {
    set.add(Math.round((i * (n - 1)) / (targetTicks - 1)));
  }
  return Array.from(set).sort((a, b) => a - b);
}

function getMetricConfig(metric, eva) {
  if (metric === "body_fat") {
    return {
      key: "body_fat",
      rawKey: "body_fat_pct",
      lineKey: "body_fat_ema_pct",
      valueKeys: ["body_fat_pct", "body_fat_ema_pct"],
      rawColor: "#ffa726",
      lineColor: "#ef6c00",
      unit: "%",
      goalLine: eva?.target_body_fat_pct ?? null,
    };
  }
  if (metric === "lean_mass") {
    return {
      key: "lean_mass",
      rawKey: null,
      lineKey: "lean_mass_kg",
      valueKeys: ["lean_mass_kg"],
      rawColor: "#26a69a",
      lineColor: "#26a69a",
      unit: "kg",
      goalLine: null,
    };
  }
  return {
    key: "weight",
    rawKey: "weight_kg",
    lineKey: "weight_ema_kg",
    valueKeys: ["weight_kg", "weight_ema_kg"],
    rawColor: "#90a4ae",
    lineColor: "var(--primary-color, #03a9f4)",
    unit: "kg",
    goalLine: eva?.target_weight_kg ?? null,
  };
}

function formatDayLabel(point, idx, total, lang) {
  const base = formatAxisDate(point?.point_date, lang);
  return idx === total - 1 ? `${base} (${t(lang, "trends_today_label")})` : base;
}

function formatSignedRate(val, lang) {
  const num = Number(val);
  if (!Number.isFinite(num)) return "—";
  const sign = num > 0 ? "+" : "";
  return `${sign}${formatNumber(num, lang, 2)} ${t(lang, "trends_rate_unit")}`;
}

function renderInlineGPerKg(val, lang) {
  const formatted = formatGPerKg(val, lang);
  return formatted ? `<span class="kpi-gkg">(${escapeHtml(formatted)})</span>` : "";
}

function renderCaloriesSvg(points, lang = "en") {
  const n = Math.max(1, points.length);
  const vals = points.flatMap((p) =>
    [p.kcal_consumed, p.kcal_target].filter(
      (v) => typeof v === "number" && Number.isFinite(v) && v > 0
    )
  );
  const maxVal = Math.max(1200, vals.length ? Math.max(...vals) * 1.1 : 2500);
  const yOf = (v) =>
    PAD_T + PLOT_H - (Math.max(0, Math.min(maxVal, v)) / maxVal) * PLOT_H;
  const stepX = PLOT_W / n;
  const barW = Math.max(3, Math.min(22, stepX * 0.66));

  const gridLines = [0.25, 0.5, 0.75, 1.0].map((frac) => {
    const val = Math.round(maxVal * frac);
    const y = yOf(val).toFixed(1);
    return `
      <line x1="${PAD_L}" y1="${y}" x2="${SVG_W - PAD_R}" y2="${y}" stroke="var(--divider-color, rgba(127,127,127,0.2))" stroke-width="1" />
      <text x="${PAD_L - 6}" y="${(Number(y) + 4).toFixed(1)}" text-anchor="end" fill="var(--secondary-text-color)" font-size="${AXIS_FONT_SIZE}">${escapeHtml(formatNumber(val, lang, 0))}</text>
    `;
  });

  const bars = points
    .map((p, idx) => {
      const cx = PAD_L + idx * stepX + stepX / 2;
      const x = cx - barW / 2;
      const kcal = Number(p.kcal_consumed || 0);
      const tgt = Number(p.kcal_target || 0);
      let fill = "var(--secondary-background-color, rgba(127,127,127,0.24))";
      if (p.is_logged && kcal > 0) {
        if (tgt > 0 && kcal > tgt * 1.1) {
          fill = "var(--warning-color, #ff9800)";
        } else if (tgt > 0 && Math.abs(kcal - tgt) <= tgt * 0.1) {
          fill = "var(--success-color, #4caf50)";
        } else {
          fill = "var(--primary-color, #03a9f4)";
        }
      }
      const barH = kcal > 0 ? Math.max(2, PAD_T + PLOT_H - yOf(kcal)) : 1.5;
      const y = kcal > 0 ? yOf(kcal) : PAD_T + PLOT_H - 1.5;
      const lblDate = formatDayLabel(p, idx, n, lang);
      const tooltip = `${lblDate}: ${formatNumber(Math.round(kcal), lang, 0)} kcal${tgt ? ` / ${formatNumber(Math.round(tgt), lang, 0)} kcal` : ""}`;
      return `
        <rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${barW.toFixed(1)}" height="${barH.toFixed(1)}" rx="2" fill="${fill}" pointer-events="none">
          <title>${escapeHtml(tooltip)}</title>
        </rect>
      `;
    })
    .join("");

  const targetCoords = points
    .map((p, idx) =>
      p.kcal_target && p.kcal_target > 0
        ? `${(PAD_L + idx * stepX + stepX / 2).toFixed(1)},${yOf(p.kcal_target).toFixed(1)}`
        : null
    )
    .filter(Boolean);

  const hitW = stepX >= 24 ? stepX : Math.max(stepX, 4);
  const hitTargets = points
    .map((p, idx) => {
      const cx = PAD_L + idx * stepX + stepX / 2;
      const hx = Math.max(PAD_L, Math.min(SVG_W - PAD_R - hitW, cx - hitW / 2));
      const lblDate = formatDayLabel(p, idx, n, lang);
      const aria = t(lang, "trends_readout_kcal", {
        date: lblDate,
        consumed: formatNumber(Math.round(p.kcal_consumed || 0), lang, 0),
        target: p.kcal_target ? formatNumber(Math.round(p.kcal_target), lang, 0) : "—",
      });
      return `
        <rect class="chart-hit" data-chart="kcal" data-idx="${idx}" x="${hx.toFixed(1)}" y="${PAD_T}" width="${hitW.toFixed(1)}" height="${PLOT_H}" fill="transparent" role="button" tabindex="0" aria-label="${escapeHtml(aria)}">
          <title>${escapeHtml(aria)}</title>
        </rect>
      `;
    })
    .join("");

  const labelIdx = buildTickIndices(n).filter((v) => points[v]);
  const xLabels = labelIdx
    .map((idx) => {
      const cx = PAD_L + idx * stepX + stepX / 2;
      const txt = formatAxisDate(points[idx].point_date, lang);
      return `<text x="${cx.toFixed(1)}" y="${SVG_H - 8}" text-anchor="middle" fill="var(--secondary-text-color)" font-size="${AXIS_FONT_SIZE}">${escapeHtml(txt)}</text>`;
    })
    .join("");

  return `
    <svg class="chart-svg" data-chart="kcal" viewBox="0 0 ${SVG_W} ${SVG_H}" role="img" aria-label="${escapeHtml(t(lang, "trends_kcal_chart_title"))}">
      ${gridLines.join("")}
      ${bars}
      ${
        targetCoords.length >= 2
          ? `<polyline fill="none" stroke="var(--error-color, #db4437)" stroke-width="2" stroke-dasharray="4 3" points="${targetCoords.join(" ")}" pointer-events="none" />`
          : ""
      }
      ${hitTargets}
      ${xLabels}
    </svg>
  `;
}

function renderLineChartSvg(points, seriesConfig, chartKey, ariaTitle, lang = "en") {
  const n = Math.max(1, points.length);

  const numericVals = [];
  for (const p of points) {
    for (const key of seriesConfig.valueKeys) {
      const v = p[key];
      if (typeof v === "number" && Number.isFinite(v)) numericVals.push(v);
    }
  }
  if (
    typeof seriesConfig.goalLine === "number" &&
    Number.isFinite(seriesConfig.goalLine)
  ) {
    numericVals.push(seriesConfig.goalLine);
  }
  if (!numericVals.length) {
    return `<div class="empty-state" style="margin: 4px 0 0;">${escapeHtml(t(lang, "trends_no_data"))}</div>`;
  }

  let minV = Math.min(...numericVals);
  let maxV = Math.max(...numericVals);
  if (Math.abs(maxV - minV) < 0.5) {
    minV -= 1.0;
    maxV += 1.0;
  } else {
    const pad = (maxV - minV) * 0.14;
    minV -= pad;
    maxV += pad;
  }
  const yOf = (v) =>
    PAD_T + PLOT_H - ((v - minV) / Math.max(0.01, maxV - minV)) * PLOT_H;
  const xOf = (idx) =>
    n <= 1 ? PAD_L + PLOT_W / 2 : PAD_L + (idx / (n - 1)) * PLOT_W;

  const decimals = seriesConfig.unit === "kcal" ? 0 : 1;
  const yTicks = [0, 0.5, 1].map((frac) => {
    const v = minV + (maxV - minV) * frac;
    const y = yOf(v).toFixed(1);
    const label = formatNumber(decimals === 0 ? Math.round(v) : round1(v), lang, decimals);
    return `
      <line x1="${PAD_L}" y1="${y}" x2="${SVG_W - PAD_R}" y2="${y}" stroke="var(--divider-color, rgba(127,127,127,0.2))" stroke-width="1" />
      <text x="${PAD_L - 6}" y="${(Number(y) + 4).toFixed(1)}" text-anchor="end" fill="var(--secondary-text-color)" font-size="${AXIS_FONT_SIZE}">${escapeHtml(label)}</text>
    `;
  });

  const rawDots = seriesConfig.rawKey
    ? points
        .map((p, idx) => {
          const val = p[seriesConfig.rawKey];
          if (typeof val !== "number" || !Number.isFinite(val)) return "";
          const lblDate = formatDayLabel(p, idx, n, lang);
          return `
            <circle cx="${xOf(idx).toFixed(1)}" cy="${yOf(val).toFixed(1)}" r="3.5" fill="${seriesConfig.rawColor}" opacity="0.6" pointer-events="none">
              <title>${escapeHtml(lblDate)}: ${escapeHtml(formatNumber(round1(val), lang, decimals))} ${escapeHtml(seriesConfig.unit)}</title>
            </circle>
          `;
        })
        .join("")
    : "";

  const lineCoords = points
    .map((p, idx) => {
      const val = p[seriesConfig.lineKey];
      if (typeof val !== "number" || !Number.isFinite(val)) return null;
      return `${xOf(idx).toFixed(1)},${yOf(val).toFixed(1)}`;
    })
    .filter(Boolean);

  const lineDots = points
    .map((p, idx) => {
      const val = p[seriesConfig.lineKey];
      if (typeof val !== "number" || !Number.isFinite(val)) return "";
      const lblDate = formatDayLabel(p, idx, n, lang);
      return `
        <circle cx="${xOf(idx).toFixed(1)}" cy="${yOf(val).toFixed(1)}" r="3.8" fill="${seriesConfig.lineColor}" pointer-events="none">
          <title>${escapeHtml(lblDate)}: ${escapeHtml(formatNumber(round1(val), lang, decimals))} ${escapeHtml(seriesConfig.unit)}</title>
        </circle>
      `;
    })
    .join("");

  const hitMarkers = points
    .map((p, idx) => {
      const primary = p[seriesConfig.lineKey];
      const fallback = seriesConfig.rawKey ? p[seriesConfig.rawKey] : null;
      const yVal =
        typeof primary === "number" && Number.isFinite(primary)
          ? primary
          : typeof fallback === "number" && Number.isFinite(fallback)
            ? fallback
            : null;
      if (yVal === null) return "";
      const lblDate = formatDayLabel(p, idx, n, lang);
      const aria = `${lblDate}: ${formatNumber(decimals === 0 ? Math.round(yVal) : round1(yVal), lang, decimals)} ${seriesConfig.unit}`;
      return `
        <circle class="chart-hit" data-chart="${escapeHtml(chartKey)}" data-idx="${idx}" cx="${xOf(idx).toFixed(1)}" cy="${yOf(yVal).toFixed(1)}" r="14" fill="transparent" role="button" tabindex="0" aria-label="${escapeHtml(aria)}">
          <title>${escapeHtml(aria)}</title>
        </circle>
      `;
    })
    .join("");

  const labelIdx = buildTickIndices(n).filter((v) => points[v]);
  const xLabels = labelIdx
    .map(
      (idx) =>
        `<text x="${xOf(idx).toFixed(1)}" y="${SVG_H - 8}" text-anchor="middle" fill="var(--secondary-text-color)" font-size="${AXIS_FONT_SIZE}">${escapeHtml(formatAxisDate(points[idx].point_date, lang))}</text>`
    )
    .join("");

  const goalY =
    typeof seriesConfig.goalLine === "number" && Number.isFinite(seriesConfig.goalLine)
      ? yOf(seriesConfig.goalLine).toFixed(1)
      : null;

  return `
    <svg class="chart-svg" data-chart="${escapeHtml(chartKey)}" viewBox="0 0 ${SVG_W} ${SVG_H}" role="img" aria-label="${escapeHtml(ariaTitle)}">
      ${yTicks.join("")}
      ${
        goalY !== null
          ? `<line x1="${PAD_L}" y1="${goalY}" x2="${SVG_W - PAD_R}" y2="${goalY}" stroke="var(--success-color, #4caf50)" stroke-width="1.8" stroke-dasharray="5 3" pointer-events="none" />`
          : ""
      }
      ${rawDots}
      ${
        lineCoords.length >= 2
          ? `<polyline fill="none" stroke="${seriesConfig.lineColor}" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" points="${lineCoords.join(" ")}" pointer-events="none" />`
          : ""
      }
      ${lineDots}
      ${hitMarkers}
      ${xLabels}
    </svg>
  `;
}

function renderWeightSlotMarkup(summary, metric, lang) {
  const points = summary?.points || [];
  const eva = summary?.expected_vs_actual || {};
  const activeMetricCfg = getMetricConfig(metric, eva);
  const svgHtml = renderLineChartSvg(
    points,
    activeMetricCfg,
    "weight",
    t(lang, "trends_weight_chart_title"),
    lang
  );
  const hasGoal =
    typeof activeMetricCfg.goalLine === "number" &&
    Number.isFinite(activeMetricCfg.goalLine);

  return `
    ${svgHtml}
    <div class="chart-legend" aria-hidden="true">
      ${
        activeMetricCfg.rawKey
          ? `<span class="chart-legend-item"><span class="legend-dot" style="background: ${activeMetricCfg.rawColor};"></span>${escapeHtml(t(lang, "trends_raw_label"))}</span>`
          : ""
      }
      <span class="chart-legend-item"><span style="display:inline-block;width:14px;border-top:2.5px solid ${activeMetricCfg.lineColor};"></span>${escapeHtml(t(lang, "trends_ema_label"))}</span>
      ${
        hasGoal
          ? `<span class="chart-legend-item"><span style="display:inline-block;width:14px;border-top:2px dashed var(--success-color, #4caf50);"></span>${escapeHtml(t(lang, "trends_goal_label"))} (${escapeHtml(formatNumber(round1(activeMetricCfg.goalLine), lang, 1))}${escapeHtml(activeMetricCfg.unit)})</span>`
          : ""
      }
    </div>
    <div class="chart-readout" data-chart-readout="weight" aria-live="polite">
      <span class="hint-text">${escapeHtml(t(lang, "trends_tap_to_inspect"))}</span>
    </div>
  `;
}

function renderReadoutHtml(chartKey, summary, pointIdx, metric, lang) {
  const points = summary?.points || [];
  const p = points[pointIdx];
  if (!p) {
    return `<span class="hint-text">${escapeHtml(t(lang, "trends_tap_to_inspect"))}</span>`;
  }
  const dateLabel = formatDayLabel(p, pointIdx, points.length, lang);

  if (chartKey === "kcal") {
    const consumedStr = formatNumber(Math.round(p.kcal_consumed || 0), lang, 0);
    const targetStr = p.kcal_target
      ? formatNumber(Math.round(p.kcal_target), lang, 0)
      : "—";
    const main = t(lang, "trends_readout_kcal", {
      date: dateLabel,
      consumed: consumedStr,
      target: targetStr,
    });
    const extras = [];
    if (p.is_logged) {
      extras.push(formatMacroShort(p, lang, { includeSugars: false }));
    }
    if (p.sugars_g !== null && p.sugars_g !== undefined) {
      const sugNum = Number(p.sugars_g);
      if (Number.isFinite(sugNum) && sugNum >= 0) {
        extras.push(
          t(lang, "sugars_inline_compact", {
            grams: formatNumber(round1(sugNum), lang, 1),
          })
        );
      }
    }
    return `
      <span><strong>${escapeHtml(main)}</strong></span>
      ${extras.length ? `<span class="hint-text">${escapeHtml(extras.join(" · "))}</span>` : ""}
    `;
  }

  if (chartKey === "tdee") {
    const tdeeVal =
      typeof p.tdee_kcal === "number" && Number.isFinite(p.tdee_kcal)
        ? formatNumber(Math.round(p.tdee_kcal), lang, 0)
        : "—";
    const text = t(lang, "trends_readout_tdee", {
      date: dateLabel,
      tdee: tdeeVal,
    });
    return `<span><strong>${escapeHtml(text)}</strong></span>`;
  }

  const cfg = getMetricConfig(metric, summary?.expected_vs_actual);
  const fmtVal = (val) =>
    typeof val === "number" && Number.isFinite(val)
      ? `${formatNumber(round1(val), lang, 1)} ${cfg.unit}`
      : "—";

  if (!cfg.rawKey) {
    const leanText = `${dateLabel}: ${t(lang, "trends_metric_lean")} ${fmtVal(p[cfg.lineKey])}`;
    return `<span><strong>${escapeHtml(leanText)}</strong></span>`;
  }

  const weightText = t(lang, "trends_readout_weight", {
    date: dateLabel,
    raw: fmtVal(p[cfg.rawKey]),
    ema: fmtVal(p[cfg.lineKey]),
  });
  return `<span><strong>${escapeHtml(weightText)}</strong></span>`;
}

function resolveNearestPointIndex(svgEl, clientX, chartKey, summary, metric) {
  const points = summary?.points || [];
  const n = points.length;
  if (!n || !svgEl) return -1;
  const rect = svgEl.getBoundingClientRect();
  if (!rect || rect.width <= 0) return -1;

  const svgX = ((clientX - rect.left) / rect.width) * SVG_W;
  const clamped = Math.max(PAD_L, Math.min(SVG_W - PAD_R, svgX));
  const frac = (clamped - PAD_L) / PLOT_W;

  if (chartKey === "kcal") {
    return Math.max(0, Math.min(n - 1, Math.floor(frac * n)));
  }

  const targetIdx = n <= 1 ? 0 : frac * (n - 1);
  const valueKeys =
    chartKey === "tdee"
      ? ["tdee_kcal"]
      : getMetricConfig(metric, summary?.expected_vs_actual).valueKeys;

  let bestIdx = -1;
  let bestDist = Infinity;
  for (let i = 0; i < n; i += 1) {
    const hasVal = valueKeys.some((k) => {
      const v = points[i][k];
      return typeof v === "number" && Number.isFinite(v);
    });
    if (!hasVal) continue;
    const dist = Math.abs(i - targetIdx);
    if (dist < bestDist) {
      bestDist = dist;
      bestIdx = i;
    }
  }
  return bestIdx >= 0 ? bestIdx : Math.max(0, Math.min(n - 1, Math.round(targetIdx)));
}

/**
 * Targeted single-chart DOM patch when switching weight / body_fat / lean_mass
 * metrics without rebuilding Calories SVG, TDEE SVG, or KPI cards.
 */
export function patchWeightChart(viewHost, trends, metric = "weight", lang = "en") {
  if (!viewHost || !trends) return;

  const slot = viewHost.querySelector("[data-trends-weight-slot]");
  if (!slot) return;

  const normMetric =
    metric === "body_fat" || metric === "lean_mass" ? metric : "weight";

  viewHost.querySelectorAll(".trends-metric-btn").forEach((btn) => {
    const isActive = btn.getAttribute("data-metric") === normMetric;
    btn.classList.toggle("active", isActive);
    btn.setAttribute("aria-pressed", isActive ? "true" : "false");
  });

  slot.dataset.metric = normMetric;
  slot.innerHTML = renderWeightSlotMarkup(trends, normMetric, lang);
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

export function renderTrendsView(
  container,
  trendsState,
  dashboard,
  uiState,
  callbacks = {}
) {
  const lang = uiState?.language || "en";
  const days = Number(trendsState?.days || 14);
  const summary = trendsState?.summary || null;
  const metric = trendsState?.weightMetric || "weight";
  const signal = bindContainerSignal(container, callbacks?.signal);
  const listenerOpts = { signal };

  const eva = summary?.expected_vs_actual || {};
  const points = summary?.points || [];
  const hasBfData = points.some(
    (p) =>
      typeof p.body_fat_pct === "number" ||
      typeof p.body_fat_ema_pct === "number" ||
      typeof p.lean_mass_kg === "number"
  );
  const hasTdeeData =
    points.filter((p) => typeof p.tdee_kcal === "number" && p.tdee_kcal > 0).length >= 2;
  const tdee = dashboard?.tdee || {};

  const statusTone =
    eva.status === "on_track"
      ? "good"
      : eva.status === "insufficient_data"
        ? ""
        : "warn";

  const warningSet = new Set();
  for (const w of summary?.safety_warnings || []) {
    if (w) warningSet.add(w);
  }
  for (const w of dashboard?.targets?.safety_warnings || []) {
    if (w) warningSet.add(w);
  }
  const safetyWarnings = Array.from(warningSet);

  const hasRefWeight =
    typeof summary?.reference_weight_kg === "number" &&
    Number.isFinite(summary.reference_weight_kg) &&
    summary.reference_weight_kg > 0;
  const hasAvgSugars =
    summary?.avg_sugars_g !== null &&
    summary?.avg_sugars_g !== undefined &&
    Number.isFinite(Number(summary.avg_sugars_g));

  const effectiveMetric = hasBfData ? metric : "weight";

  const rangeTabs = [
    { d: 7, key: "trends_7d" },
    { d: 14, key: "trends_14d" },
    { d: 30, key: "trends_30d" },
    { d: 90, key: "trends_90d" },
  ];

  container.innerHTML = `
    <div class="subtab-bar" role="tablist" aria-label="${escapeHtml(t(lang, "tab_trends"))}">
      ${rangeTabs
        .map(
          (item) =>
            `<button type="button" role="tab" aria-selected="${days === item.d ? "true" : "false"}" class="subtab-btn trends-days-btn ${days === item.d ? "active" : ""}" data-days="${item.d}">${escapeHtml(t(lang, item.key))}</button>`
        )
        .join("")}
    </div>

    ${
      !summary
        ? trendsState?.loading
          ? `<div class="bootstrap-loading" role="status" aria-live="polite">
               <span class="spinner" aria-hidden="true"></span>
               <span>${escapeHtml(t(lang, "loading"))}</span>
             </div>`
          : `<div class="empty-state">${escapeHtml(t(lang, "trends_no_data"))}</div>`
        : `
      ${
        safetyWarnings.length
          ? `<div class="pills">
               ${safetyWarnings
                 .map(
                   (code) =>
                     `<span class="pill warn">⚠️ ${escapeHtml(localizeSafetyWarning(code, lang))}</span>`
                 )
                 .join("")}
             </div>`
          : ""
      }

      <div class="kpi-grid">
        <div class="kpi-card">
          <div class="kpi-label">${escapeHtml(t(lang, "trends_kpi_pace"))}</div>
          <div class="kpi-val tabular">
            ${
              eva.actual_weekly_rate_kg !== null &&
              eva.actual_weekly_rate_kg !== undefined
                ? escapeHtml(formatSignedRate(eva.actual_weekly_rate_kg, lang))
                : "—"
            }
          </div>
          <div class="kpi-sub">
            <span class="pill ${statusTone}" style="padding:2px 7px;font-size:0.72rem;">${escapeHtml(localizeTrendStatus(eva.status, lang))}</span>
            · ${escapeHtml(t(lang, "trends_goal_label"))}: ${escapeHtml(formatSignedRate(eva.expected_weekly_rate_kg, lang))}
          </div>
          ${
            eva.eta_date
              ? `<div class="kpi-sub">${escapeHtml(t(lang, "trends_eta_label"))}: <strong>${escapeHtml(formatDateShort(eva.eta_date, lang))}</strong>${eva.eta_weeks != null ? ` (${escapeHtml(formatNumber(eva.eta_weeks, lang, 1))}${escapeHtml(t(lang, "trends_weeks_short"))})` : ""}</div>`
              : eva.target_weight_kg
                ? `<div class="kpi-sub">${escapeHtml(t(lang, "trends_goal_label"))}: ${escapeHtml(formatNumber(eva.target_weight_kg, lang, 1))} kg</div>`
                : ""
          }
        </div>

        <div class="kpi-card">
          <div class="kpi-label">${escapeHtml(t(lang, "trends_kpi_tdee"))}</div>
          <div class="kpi-val tabular">${escapeHtml(formatNumber(Math.round(tdee.tdee_kcal || summary.adaptive_tdee_kcal || 0), lang, 0))} kcal</div>
          <div class="kpi-sub">
            ${
              summary.engine_used
                ? `<span class="pill info" style="padding:2px 7px;font-size:0.72rem;">${escapeHtml(localizeEngineName(summary.engine_used, lang))}</span>`
                : ""
            }
            ${
              summary.adaptive_confidence
                ? `<span class="pill" style="padding:2px 7px;font-size:0.72rem;">${escapeHtml(localizeTrendConfidence(summary.adaptive_confidence, lang))}</span>`
                : ""
            }
            ${
              summary.two_compartment_used
                ? `<span class="pill good" style="padding:2px 7px;font-size:0.72rem;">${escapeHtml(t(lang, "adaptive_two_comp_badge"))}</span>`
                : ""
            }
          </div>
          ${
            summary.wearable_multiplier
              ? `<div class="kpi-sub">${escapeHtml(localizeEngineName("wearable_dynamic", lang))}: <strong class="tabular">${escapeHtml(formatNumber(summary.wearable_multiplier, lang, 2))}×</strong></div>`
              : ""
          }
        </div>

        <div class="kpi-card">
          <div class="kpi-label">${escapeHtml(t(lang, "trends_kpi_adherence"))}</div>
          <div class="kpi-val tabular">${escapeHtml(formatNumber(Math.round(summary.avg_kcal || 0), lang, 0))} kcal</div>
          <div class="kpi-sub">
            ${escapeHtml(
              t(lang, "trends_logged_days", {
                logged: summary.logged_days ?? 0,
                total: summary.total_days ?? days,
              })
            )} (${escapeHtml(formatNumber(summary.logging_adherence_pct ?? 0, lang, 0))}%) · ${escapeHtml(t(lang, "target"))} ${escapeHtml(formatNumber(Math.round(summary.avg_target_kcal || 0), lang, 0))} kcal
          </div>
        </div>
      </div>

      ${
        (summary.logged_days ?? 0) === 0 && !points.some((p) => p.weight_kg !== null)
          ? `<div class="empty-state">${escapeHtml(t(lang, "trends_no_data"))}</div>`
          : ""
      }

      <div class="chart-card" data-chart-card="kcal">
        <div class="chart-header">
          <span>🔥 ${escapeHtml(t(lang, "trends_kcal_chart_title"))}</span>
          <span class="hint-text tabular">${escapeHtml(formatNumber(Math.round(summary.kcal_adherence_pct || 0), lang, 0))}% ${escapeHtml(t(lang, "target"))}</span>
        </div>
        <div data-trends-kcal-slot>
          ${renderCaloriesSvg(points, lang)}
          <div class="chart-legend" aria-hidden="true">
            <span class="chart-legend-item"><span class="legend-dot" style="background: var(--success-color, #4caf50);"></span>${escapeHtml(t(lang, "trends_legend_on_target"))}</span>
            <span class="chart-legend-item"><span class="legend-dot" style="background: var(--primary-color, #03a9f4);"></span>${escapeHtml(t(lang, "trends_legend_under"))}</span>
            <span class="chart-legend-item"><span class="legend-dot" style="background: var(--warning-color, #ff9800);"></span>${escapeHtml(t(lang, "trends_legend_over"))}</span>
            <span class="chart-legend-item"><span style="display:inline-block;width:14px;border-top:2px dashed var(--error-color, #db4437);"></span>${escapeHtml(t(lang, "trends_legend_target_line"))}</span>
          </div>
          <div class="chart-readout" data-chart-readout="kcal" aria-live="polite">
            <span class="hint-text">${escapeHtml(t(lang, "trends_tap_to_inspect"))}</span>
          </div>
        </div>
      </div>

      <div class="chart-card" data-chart-card="weight">
        <div class="chart-header">
          <span>⚖️ ${escapeHtml(t(lang, "trends_weight_chart_title"))}</span>
          <div class="controls-row">
            <button type="button" class="chip-btn trends-metric-btn ${effectiveMetric === "weight" ? "active" : ""}" data-metric="weight" aria-pressed="${effectiveMetric === "weight" ? "true" : "false"}">${escapeHtml(t(lang, "trends_metric_weight"))}</button>
            ${
              hasBfData
                ? `<button type="button" class="chip-btn trends-metric-btn ${effectiveMetric === "body_fat" ? "active" : ""}" data-metric="body_fat" aria-pressed="${effectiveMetric === "body_fat" ? "true" : "false"}">${escapeHtml(t(lang, "trends_metric_bf"))}</button>
                   <button type="button" class="chip-btn trends-metric-btn ${effectiveMetric === "lean_mass" ? "active" : ""}" data-metric="lean_mass" aria-pressed="${effectiveMetric === "lean_mass" ? "true" : "false"}">${escapeHtml(t(lang, "trends_metric_lean"))}</button>`
                : ""
            }
          </div>
        </div>
        <div data-trends-weight-slot data-metric="${escapeHtml(effectiveMetric)}">
          ${renderWeightSlotMarkup(summary, effectiveMetric, lang)}
        </div>
      </div>

      ${
        hasTdeeData
          ? `<div class="chart-card" data-chart-card="tdee">
               <div class="chart-header">
                 <span>⚡ ${escapeHtml(t(lang, "trends_tdee_chart_title"))}</span>
               </div>
               <div data-trends-tdee-slot>
                 ${renderLineChartSvg(
                   points,
                   {
                     key: "tdee",
                     rawKey: null,
                     lineKey: "tdee_kcal",
                     valueKeys: ["tdee_kcal"],
                     rawColor: "#ab47bc",
                     lineColor: "#ab47bc",
                     unit: "kcal",
                     goalLine: null,
                   },
                   "tdee",
                   t(lang, "trends_tdee_chart_title"),
                   lang
                 )}
                 <div class="chart-readout" data-chart-readout="tdee" aria-live="polite">
                   <span class="hint-text">${escapeHtml(t(lang, "trends_tap_to_inspect"))}</span>
                 </div>
               </div>
             </div>`
          : ""
      }

      <div class="chart-card">
        <div class="chart-header">
          <span>📊 ${escapeHtml(t(lang, "trends_macros_avg_title"))}</span>
          ${
            hasRefWeight
              ? `<span class="pill trends-ref-weight">${escapeHtml(
                  t(lang, "trends_ref_weight", {
                    weight: formatNumber(summary.reference_weight_kg, lang, 1),
                  })
                )}</span>`
              : ""
          }
        </div>
        <div class="kpi-grid" style="margin-bottom: 0;">
          <div class="kpi-card">
            <div class="kpi-label">${escapeHtml(t(lang, "protein"))}</div>
            <div class="kpi-val tabular">${escapeHtml(formatNumber(round1(summary.avg_protein_g), lang, 1))}g${renderInlineGPerKg(summary.avg_protein_g_per_kg, lang)}</div>
            <div class="kpi-sub tabular">/ ${escapeHtml(formatNumber(round1(summary.target_protein_g), lang, 1))}g</div>
          </div>
          <div class="kpi-card">
            <div class="kpi-label">${escapeHtml(t(lang, "carbs"))}</div>
            <div class="kpi-val tabular">${escapeHtml(formatNumber(round1(summary.avg_carbs_g), lang, 1))}g${renderInlineGPerKg(summary.avg_carbs_g_per_kg, lang)}</div>
            <div class="kpi-sub tabular">/ ${escapeHtml(formatNumber(round1(summary.target_carbs_g), lang, 1))}g</div>
            ${
              hasAvgSugars
                ? `<div class="sugars-subline">${escapeHtml(formatSugarsSubline(summary.avg_sugars_g, lang))}</div>`
                : ""
            }
          </div>
          <div class="kpi-card">
            <div class="kpi-label">${escapeHtml(t(lang, "fat"))}</div>
            <div class="kpi-val tabular">${escapeHtml(formatNumber(round1(summary.avg_fat_g), lang, 1))}g${renderInlineGPerKg(summary.avg_fat_g_per_kg, lang)}</div>
            <div class="kpi-sub tabular">/ ${escapeHtml(formatNumber(round1(summary.target_fat_g), lang, 1))}g</div>
          </div>
          <div class="kpi-card">
            <div class="kpi-label">${escapeHtml(t(lang, "fiber"))}</div>
            <div class="kpi-val tabular">${escapeHtml(formatNumber(round1(summary.avg_fiber_g), lang, 1))}g${renderInlineGPerKg(summary.avg_fiber_g_per_kg, lang)}</div>
            <div class="kpi-sub tabular">/ ${escapeHtml(formatNumber(round1(summary.target_fiber_g), lang, 1))}g</div>
          </div>
        </div>
      </div>
    `
    }
  `;

  const updateChartReadout = (chartKey, idx) => {
    if (!summary || idx < 0) return;
    const readoutEl = container.querySelector(`[data-chart-readout="${chartKey}"]`);
    if (!readoutEl) return;
    const weightSlot = container.querySelector("[data-trends-weight-slot]");
    const currentMetric = weightSlot?.dataset.metric || effectiveMetric;
    readoutEl.innerHTML = renderReadoutHtml(chartKey, summary, idx, currentMetric, lang);
  };

  container.addEventListener(
    "click",
    (ev) => {
      const target = ev.target;
      if (!(target instanceof Element)) return;

      const daysBtn = target.closest(".trends-days-btn");
      if (daysBtn) {
        const nextDays = Number(daysBtn.getAttribute("data-days") || 14);
        callbacks.onChangeDays?.(nextDays);
        return;
      }

      const metricBtn = target.closest(".trends-metric-btn");
      if (metricBtn) {
        const nextMetric = metricBtn.getAttribute("data-metric") || "weight";
        callbacks.onChangeMetric?.(nextMetric);
        return;
      }

      const hitEl = target.closest(".chart-hit");
      if (hitEl) {
        const chartKey = hitEl.getAttribute("data-chart");
        const idx = Number(hitEl.getAttribute("data-idx"));
        if (chartKey && Number.isInteger(idx)) {
          updateChartReadout(chartKey, idx);
        }
        return;
      }

      const svgEl = target.closest("svg.chart-svg");
      if (svgEl && summary) {
        const chartKey = svgEl.getAttribute("data-chart");
        const weightSlot = container.querySelector("[data-trends-weight-slot]");
        const currentMetric = weightSlot?.dataset.metric || effectiveMetric;
        if (chartKey) {
          const idx = resolveNearestPointIndex(
            svgEl,
            ev.clientX,
            chartKey,
            summary,
            currentMetric
          );
          if (idx >= 0) {
            updateChartReadout(chartKey, idx);
          }
        }
      }
    },
    listenerOpts
  );

  container.addEventListener(
    "keydown",
    (ev) => {
      const target = ev.target;
      if (!(target instanceof Element)) return;

      const hitEl = target.closest(".chart-hit");
      if (hitEl && (ev.key === "Enter" || ev.key === " ")) {
        ev.preventDefault();
        const chartKey = hitEl.getAttribute("data-chart");
        const idx = Number(hitEl.getAttribute("data-idx"));
        if (chartKey && Number.isInteger(idx)) {
          updateChartReadout(chartKey, idx);
        }
        return;
      }

      const tabBtn = target.closest(".trends-days-btn");
      if (tabBtn) {
        const tabs = Array.from(container.querySelectorAll(".trends-days-btn"));
        const curIdx = tabs.indexOf(tabBtn);
        if (curIdx < 0) return;
        let nextIdx = -1;
        if (ev.key === "ArrowRight") nextIdx = (curIdx + 1) % tabs.length;
        else if (ev.key === "ArrowLeft") nextIdx = (curIdx - 1 + tabs.length) % tabs.length;
        else if (ev.key === "Home") nextIdx = 0;
        else if (ev.key === "End") nextIdx = tabs.length - 1;
        if (nextIdx >= 0) {
          ev.preventDefault();
          const nextTab = tabs[nextIdx];
          nextTab.focus();
          const nextDays = Number(nextTab.getAttribute("data-days") || 14);
          callbacks.onChangeDays?.(nextDays);
        }
      }
    },
    listenerOpts
  );
}
