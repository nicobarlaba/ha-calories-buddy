/** Shared HTML escaping, Intl formatters, two-tap confirm, recipe badges, unit options, and macro math */
import { resolveLang, t } from "./i18n/index.js";

const _numFmtCache = new Map();
const _dateFmtCache = new Map();
const _armedConfirmState = new WeakMap();

function _intlLocale(language) {
  return resolveLang(language) === "it" ? "it-IT" : "en-US";
}

function _getNumberFormatter(language, maxDecimals = 1, minDecimals = 0, useGrouping = false) {
  const locale = _intlLocale(language);
  const key = `${locale}|${minDecimals}|${maxDecimals}|${useGrouping ? 1 : 0}`;
  let fmt = _numFmtCache.get(key);
  if (!fmt) {
    fmt = new Intl.NumberFormat(locale, {
      minimumFractionDigits: minDecimals,
      maximumFractionDigits: maxDecimals,
      useGrouping,
    });
    _numFmtCache.set(key, fmt);
  }
  return fmt;
}

function _getDateFormatter(language, variant, options) {
  const locale = _intlLocale(language);
  const key = `${locale}|${variant}`;
  let fmt = _dateFmtCache.get(key);
  if (!fmt) {
    fmt = new Intl.DateTimeFormat(locale, options);
    _dateFmtCache.set(key, fmt);
  }
  return fmt;
}

function _capitalizeFirst(str) {
  if (!str) return "";
  return str.charAt(0).toUpperCase() + str.slice(1);
}

export function escapeHtml(value) {
  if (value === null || value === undefined) return "";
  return String(value)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

export function round1(val) {
  return Math.round((Number(val) || 0) * 10) / 10;
}

export function formatNumber(val, lang = "en", maxDecimals = 1, minDecimals = 0) {
  const num = Number(val);
  if (!Number.isFinite(num)) return "0";
  return _getNumberFormatter(lang, maxDecimals, minDecimals, false).format(num);
}

export function parseIsoDateLocal(isoStr) {
  if (!isoStr || typeof isoStr !== "string") return null;
  const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(isoStr.trim());
  if (!match) return null;
  const year = Number(match[1]);
  const month = Number(match[2]);
  const day = Number(match[3]);
  const d = new Date(year, month - 1, day);
  if (
    d.getFullYear() !== year ||
    d.getMonth() !== month - 1 ||
    d.getDate() !== day
  ) {
    return null;
  }
  return d;
}

export function toLocalIsoDate(date = new Date()) {
  const d = date instanceof Date ? date : new Date(date);
  if (Number.isNaN(d.getTime())) return "";
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, "0");
  const day = String(d.getDate()).padStart(2, "0");
  return `${y}-${m}-${day}`;
}

export function shiftIsoDate(isoStr, deltaDays) {
  const d = parseIsoDateLocal(isoStr);
  if (!d) return isoStr || "";
  d.setDate(d.getDate() + Number(deltaDays || 0));
  return toLocalIsoDate(d);
}

export function formatDateShort(isoStr, lang = "en") {
  const d = parseIsoDateLocal(isoStr);
  if (!d) return String(isoStr || "");
  const formatted = _getDateFormatter(lang, "date_short", {
    weekday: "short",
    day: "numeric",
    month: "short",
  }).format(d);
  return _capitalizeFirst(formatted);
}

export function formatDayPill(isoStr, lang = "en") {
  const d = parseIsoDateLocal(isoStr);
  if (!d) return String(isoStr || "");
  const formatted = _getDateFormatter(lang, "day_pill", {
    weekday: "short",
    day: "numeric",
  }).format(d);
  return _capitalizeFirst(formatted);
}

export function formatAxisDate(isoStr, lang = "en") {
  const d = parseIsoDateLocal(isoStr);
  if (!d) return String(isoStr || "");
  return _getDateFormatter(lang, "axis_date", {
    day: "numeric",
    month: "short",
  }).format(d);
}

export function formatDateTimeShort(isoDateTimeStr, lang = "en") {
  if (!isoDateTimeStr) return "";
  const d = new Date(isoDateTimeStr);
  if (Number.isNaN(d.getTime())) return String(isoDateTimeStr);
  return _getDateFormatter(lang, "datetime_short", {
    day: "numeric",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
  }).format(d);
}

export function formatSugarsInline(sugarsG, lang = "en") {
  if (sugarsG === null || sugarsG === undefined) return "";
  const num = Number(sugarsG);
  if (!Number.isFinite(num) || num <= 0) return "";
  return t(lang, "sugars_inline_compact", {
    grams: formatNumber(round1(num), lang, 1),
  });
}

export function formatSugarsSubline(sugarsG, lang = "en") {
  if (sugarsG === null || sugarsG === undefined) return "";
  const num = Number(sugarsG);
  if (!Number.isFinite(num) || num < 0) return "";
  return t(lang, "of_which_sugars", {
    grams: formatNumber(round1(num), lang, 1),
  });
}

export function formatGPerKg(val, lang = "en") {
  if (val === null || val === undefined) return "";
  const num = Number(val);
  if (!Number.isFinite(num)) return "";
  return `${formatNumber(num, lang, 1, 1)} ${t(lang, "unit_g_per_kg")}`;
}

export function formatMacroShort(macros, lang = "en", { includeSugars = true } = {}) {
  if (!macros) return "";
  const p = formatNumber(round1(macros.protein_g || 0), lang, 1);
  const c = formatNumber(round1(macros.carbs_g || 0), lang, 1);
  const f = formatNumber(round1(macros.fat_g || 0), lang, 1);
  const fib = formatNumber(round1(macros.fiber_g || 0), lang, 1);
  const base = `${t(lang, "macro_short_p")} ${p}g · ${t(lang, "macro_short_c")} ${c}g · ${t(lang, "macro_short_f")} ${f}g · ${t(lang, "macro_short_fib")} ${fib}g`;
  if (!includeSugars) return base;
  const sug = formatSugarsInline(macros.sugars_g, lang);
  return sug ? `${base} · ${sug}` : base;
}

export function localizeSafetyWarning(code, lang = "en") {
  if (!code) return "";
  const key = `safety_${code}`;
  const translated = t(lang, key);
  return translated === key ? String(code) : translated;
}

export function localizeEngineName(engine, lang = "en") {
  if (!engine) return "";
  const key = `engine_${engine}`;
  const translated = t(lang, key);
  return translated === key ? String(engine) : translated;
}

export function localizedFoodName(food, language = "en") {
  if (!food) return "";
  if (food.preferred_alias) return food.preferred_alias;
  if (resolveLang(language) === "it" && food.name_it) return food.name_it;
  return food.name || "";
}

function parseSlotMinutes(slot) {
  const approx = slot?.approx_time;
  if (approx && approx !== "12:30" && approx.includes(":")) {
    const [h, m] = approx.split(":").map(Number);
    if (!Number.isNaN(h) && !Number.isNaN(m)) return h * 60 + m;
  }
  const n = (slot?.name || "").toLowerCase();
  if (n.includes("colaz") || n.includes("break")) return 8 * 60;
  if (n.includes("pranz") || n.includes("lunch")) return 13 * 60;
  if (n.includes("spunt") || n.includes("snack") || n.includes("merend")) return 16 * 60 + 30;
  if (n.includes("cen") || n.includes("din") || n.includes("supper")) return 20 * 60;
  return 13 * 60;
}

export function pickDefaultSlotForNow(slots) {
  if (!slots || !slots.length) return "Lunch";
  const now = new Date();
  const nowMins = now.getHours() * 60 + now.getMinutes();
  let best = slots[0].name;
  let bestDist = 24 * 60;
  for (const s of slots) {
    const d = Math.abs(nowMins - parseSlotMinutes(s));
    if (d < bestDist) {
      bestDist = d;
      best = s.name;
    }
  }
  return best;
}

export function computeMacroPieSlices(macros) {
  const pG = Math.max(0, Number(macros?.protein_g || 0));
  const cG = Math.max(0, Number(macros?.carbs_g || 0));
  const fG = Math.max(0, Number(macros?.fat_g || 0));
  const fibG = Math.max(0, Number(macros?.fiber_g || 0));

  const pKcal = pG * 4;
  const cKcal = cG * 4;
  const fKcal = fG * 9;
  const fibKcal = fibG * 2;
  const totalKcal = pKcal + cKcal + fKcal + fibKcal;

  const raw = [
    { key: "protein", grams: pG, kcal: pKcal, color: "var(--macro-protein, #42a5f5)" },
    { key: "carbs", grams: cG, kcal: cKcal, color: "var(--macro-carbs, #ffa726)" },
    { key: "fat", grams: fG, kcal: fKcal, color: "var(--macro-fat, #ab47bc)" },
    { key: "fiber", grams: fibG, kcal: fibKcal, color: "var(--macro-fiber, #66bb6a)" },
  ];

  return {
    totalKcal,
    slices: raw.map((item) => ({
      ...item,
      pct: totalKcal > 0 ? Math.round((item.kcal / totalKcal) * 100) : 0,
      exactShare: totalKcal > 0 ? item.kcal / totalKcal : 0,
    })),
  };
}

export function parseJsonSafe(raw, fallback) {
  if (!raw) return fallback;
  if (typeof raw !== "string") return raw;
  try {
    return JSON.parse(raw);
  } catch {
    return fallback;
  }
}

export function isRecipeItem(item) {
  if (!item) return false;
  return (
    item.source === "recipe" ||
    String(item.food_id || "").startsWith("recipe_")
  );
}

export function renderRecipeBadge(lang = "en") {
  const label = t(lang, "recipe_badge") || "Recipe";
  return `<span class="pill recipe-pill" title="${escapeHtml(label)}"><span class="moleskine-ico" aria-hidden="true"></span><span>${escapeHtml(label)}</span></span>`;
}

export function disarmTwoTapConfirm(btn) {
  if (!btn) return;
  const state = _armedConfirmState.get(btn);
  if (state) {
    if (state.timer) {
      clearTimeout(state.timer);
    }
    _armedConfirmState.delete(btn);
    if (btn.isConnected) {
      btn.textContent = state.origText;
      btn.className = state.origClass;
    }
  }
  delete btn.dataset.armed;
}

export function handleTwoTapConfirmClick(btn, opts = {}) {
  if (!btn) return false;
  const confirmLabel =
    opts.confirmLabel || t(opts.lang || "en", "confirm_delete_btn");
  const timeoutMs = Number(opts.timeoutMs || 3000);
  const onConfirm = opts.onConfirm;

  if (btn.dataset.armed === "1") {
    disarmTwoTapConfirm(btn);
    if (typeof onConfirm === "function") {
      onConfirm(btn);
    }
    return true;
  }

  const origText = btn.textContent;
  const origClass = btn.className;
  btn.dataset.armed = "1";
  btn.textContent = confirmLabel;
  btn.classList.remove("secondary", "icon-danger-btn", "active");
  btn.classList.add("danger");
  const timer = setTimeout(() => disarmTwoTapConfirm(btn), timeoutMs);
  _armedConfirmState.set(btn, { timer, origText, origClass });
  return false;
}

export function wireTwoTapConfirm(btn, optsOrLabel, maybeOnConfirm = null) {
  if (!btn) return () => {};
  let options;
  if (optsOrLabel && typeof optsOrLabel === "object") {
    options = { ...optsOrLabel };
  } else {
    options = {
      confirmLabel: optsOrLabel,
      onConfirm: maybeOnConfirm,
    };
  }
  const listenerOpts = options.signal ? { signal: options.signal } : undefined;
  const onClick = () => handleTwoTapConfirmClick(btn, options);
  btn.addEventListener("click", onClick, listenerOpts);
  return () => {
    disarmTwoTapConfirm(btn);
    btn.removeEventListener("click", onClick);
  };
}

/** Single-source-of-truth category defaults mirrored 1:1 from core/nutrition/units.py */
export const CATEGORY_UNIT_DEFAULTS_G = {
  oil: { tbsp: 10.0, tsp: 4.0 },
  dairy: { cup: 240.0, tbsp: 15.0, tsp: 5.0, pack: 150.0 },
  egg: { piece: 55.0 },
  bread: { slice: 35.0, piece: 60.0 },
  legumes: { can: 240.0, tbsp: 20.0 },
  fish: { can: 56.0, piece: 150.0 },
  poultry: { piece: 150.0, slice: 20.0 },
  fruit: { piece: 150.0 },
  vegetables: { piece: 120.0 },
  nuts: { tbsp: 15.0, tsp: 5.0, piece: 3.0 },
  snack: { tbsp: 18.0, tsp: 6.0, serving: 30.0 },
  beverage: {
    cup: 200.0,
    can: 330.0,
    bottle: 330.0,
    pint: 500.0,
    pack: 200.0,
    serving: 250.0,
  },
  pizza: { piece: 330.0, serving: 330.0, slice: 85.0 },
  prepared_meal: { serving: 300.0, piece: 250.0, pack: 300.0 },
  bakery: { piece: 70.0, slice: 60.0, serving: 70.0 },
  pasta: { serving: 80.0 },
  rice: { serving: 80.0 },
  grains: { serving: 80.0 },
  oats: { tbsp: 10.0, serving: 40.0 },
  other: { tbsp: 15.0, tsp: 5.0, cup: 200.0 },
};

export const UNIT_LABEL_KEYS = {
  g: "unit_g",
  kg: "unit_kg",
  oz: "unit_oz",
  lb: "unit_lb",
  ml: "unit_ml",
  l: "unit_l",
  tbsp: "unit_tbsp",
  tsp: "unit_tsp",
  cup: "unit_cup",
  glass: "unit_glass",
  piece: "unit_piece",
  pcs: "unit_pcs",
  slice: "unit_slice",
  serving: "unit_serving",
  scoop: "unit_scoop",
  can: "unit_can",
  bottle: "unit_bottle",
  pint: "unit_pint",
  bar: "unit_bar",
  pack: "unit_pack",
};

const LIQUID_OR_SEMILIQUID_CATS = new Set(["oil", "dairy", "beverage"]);
const MASS_OR_VOLUME_UNITS = new Set(["g", "kg", "oz", "lb", "ml", "l"]);

export function isMassOrVolumeUnit(unit) {
  return MASS_OR_VOLUME_UNITS.has(String(unit || "").trim().toLowerCase());
}

export function getFoodUnitGrams(unit, food) {
  const u = String(unit || "g").trim().toLowerCase();
  if (u === "g") return 1;
  if (u === "kg") return 1000;
  if (u === "oz") return 28.3495;
  if (u === "lb") return 453.592;
  const cat = String(food?.category || "other").toLowerCase();
  if (u === "ml") return cat === "oil" ? 0.92 : 1.0;
  if (u === "l") return cat === "oil" ? 920.0 : 1000.0;
  if (food?.person_portions && typeof food.person_portions[u] === "number") {
    return food.person_portions[u];
  }
  if (food?.food_portions && typeof food.food_portions[u] === "number") {
    return food.food_portions[u];
  }
  const catPortions = CATEGORY_UNIT_DEFAULTS_G[cat] || {};
  if (typeof catPortions[u] === "number") return catPortions[u];
  if (typeof CATEGORY_UNIT_DEFAULTS_G.other[u] === "number") {
    return CATEGORY_UNIT_DEFAULTS_G.other[u];
  }
  return 100;
}

export function estimateGramsForFoodUnit(qty, unit, food) {
  const n = Number(qty || 0);
  if (n <= 0) return 0;
  return n * getFoodUnitGrams(unit, food);
}

export function formatUnitLabel(unit, gramsPerUnit, lang = "en") {
  const u = String(unit || "g").trim().toLowerCase();
  const key = UNIT_LABEL_KEYS[u];
  const base = key ? t(lang, key) : u;
  if (u === "g" || u === "ml" || !gramsPerUnit) return base;
  return `${base} (${round1(gramsPerUnit)}g)`;
}

export function getUnitOptionsForFood(food, lang = "en", currentUnit = null) {
  const optionsMap = new Map();
  const addOpt = (u, grams) => {
    const clean = String(u || "").trim().toLowerCase();
    if (!clean || optionsMap.has(clean)) return;
    optionsMap.set(clean, {
      value: clean,
      gramsPerUnit: Number(grams || 0),
      label: formatUnitLabel(clean, grams, lang),
    });
  };

  if (food?.person_portions) {
    for (const [u, g] of Object.entries(food.person_portions)) addOpt(u, g);
  }
  if (food?.food_portions) {
    for (const [u, g] of Object.entries(food.food_portions)) addOpt(u, g);
  }

  const cat = String(food?.category || "").toLowerCase();
  if (cat && CATEGORY_UNIT_DEFAULTS_G[cat]) {
    for (const [u, g] of Object.entries(CATEGORY_UNIT_DEFAULTS_G[cat])) {
      addOpt(u, g);
    }
  }

  addOpt("g", 1);
  if (LIQUID_OR_SEMILIQUID_CATS.has(cat) || currentUnit === "ml") {
    addOpt("ml", cat === "oil" ? 0.92 : 1.0);
  }

  if (!cat) {
    addOpt("piece", 55);
    addOpt("tbsp", 15);
    addOpt("tsp", 5);
    addOpt("cup", 200);
    addOpt("slice", 35);
  }

  if (currentUnit) {
    const cleanCur = String(currentUnit).trim().toLowerCase();
    if (cleanCur && !optionsMap.has(cleanCur)) {
      addOpt(cleanCur, getFoodUnitGrams(cleanCur, food));
    }
  }
  return Array.from(optionsMap.values());
}

export function renderUnitSelectOptions(options, selectedUnit = "g") {
  const normSel = String(selectedUnit || "g").trim().toLowerCase();
  return options
    .map(
      (opt) =>
        `<option value="${escapeHtml(opt.value)}" ${opt.value === normSel ? "selected" : ""}>${escapeHtml(opt.label)}</option>`
    )
    .join("");
}

export function getDefaultUnitAndQty(food, { preferGramsForBulk = false } = {}) {
  if (!food) return { unit: "g", quantity: 100 };
  const cat = String(food.category || "").toLowerCase();
  const merged = { ...(food.food_portions || {}), ...(food.person_portions || {}) };
  const keys = Object.keys(merged);

  if (isRecipeItem(food)) {
    const recUnit = keys.find((k) => ["slice", "piece", "serving"].includes(k)) || "serving";
    return { unit: recUnit, quantity: 1 };
  }
  if (cat === "egg") {
    return { unit: "piece", quantity: 1 };
  }
  if (preferGramsForBulk) {
    if (cat === "fruit" && merged.piece) return { unit: "piece", quantity: 1 };
    return { unit: "g", quantity: 100 };
  }
  if (cat === "oil") {
    return { unit: merged.tbsp || cat === "oil" ? "tbsp" : "g", quantity: 1 };
  }
  if (cat === "beverage" && merged.cup) {
    return { unit: "cup", quantity: 1 };
  }
  for (const preferred of [
    "piece",
    "slice",
    "can",
    "bottle",
    "pint",
    "pack",
    "cup",
    "tbsp",
    "serving",
  ]) {
    if (typeof merged[preferred] === "number" && merged[preferred] > 0) {
      return { unit: preferred, quantity: 1 };
    }
  }
  return { unit: "g", quantity: 100 };
}

export function hasKnownUnitGrams(unit, food) {
  const u = String(unit || "").trim().toLowerCase();
  if (!u) return false;
  if (isMassOrVolumeUnit(u)) return true;
  if (!food) return false;
  if (
    food.person_portions &&
    typeof food.person_portions[u] === "number" &&
    food.person_portions[u] > 0
  ) {
    return true;
  }
  if (
    food.food_portions &&
    typeof food.food_portions[u] === "number" &&
    food.food_portions[u] > 0
  ) {
    return true;
  }
  const cat = String(food.category || "other").toLowerCase();
  const catPortions = CATEGORY_UNIT_DEFAULTS_G[cat];
  if (catPortions && typeof catPortions[u] === "number" && catPortions[u] > 0) {
    return true;
  }
  if (
    typeof CATEGORY_UNIT_DEFAULTS_G.other?.[u] === "number" &&
    CATEGORY_UNIT_DEFAULTS_G.other[u] > 0
  ) {
    return true;
  }
  return false;
}

function _roundAdaptedDiscreteQty(val) {
  if (!Number.isFinite(val) || val <= 0) return 1;
  if (val >= 3) return Math.max(1, Math.round(val));
  const half = Math.round(val * 2) / 2;
  return Math.max(0.5, half);
}

export function adaptQuantityForUnitSwitch(
  currentQty,
  prevUnit,
  nextUnit,
  food = null,
  opts = {}
) {
  const prev = String(prevUnit || "g").trim().toLowerCase() || "g";
  const next = String(nextUnit || "g").trim().toLowerCase() || "g";
  const qtyNum = Number(currentQty);
  const validQty = Number.isFinite(qtyNum) && qtyNum > 0;
  if (prev === next) {
    return validQty ? qtyNum : next === "g" || next === "ml" ? 100 : 1;
  }

  const prevIsBaseWeight = prev === "g" || prev === "ml";
  const nextIsBaseWeight = next === "g" || next === "ml";

  if (validQty && hasKnownUnitGrams(prev, food) && hasKnownUnitGrams(next, food)) {
    const gramsTotal = qtyNum * getFoodUnitGrams(prev, food);
    const nextUnitGrams = getFoodUnitGrams(next, food);
    if (gramsTotal > 0 && nextUnitGrams > 0) {
      const rawNext = gramsTotal / nextUnitGrams;
      if (nextIsBaseWeight) {
        return Math.max(1, Math.round(rawNext));
      }
      if (next === "kg" || next === "l" || next === "lb" || next === "oz") {
        return Math.max(0.1, round1(rawNext));
      }
      if (
        prevIsBaseWeight &&
        opts?.snapSmallDiscrete !== false &&
        rawNext >= 0.45 &&
        rawNext <= 1.25
      ) {
        return 1;
      }
      return _roundAdaptedDiscreteQty(rawNext);
    }
  }

  if (nextIsBaseWeight) return 100;
  if (prevIsBaseWeight) return 1;
  if (next === "kg" || next === "l" || next === "oz" || next === "lb") return 1;
  return 1;
}

export function renderFoodSourceIcon(food, lang = "en") {
  if (!food) return "";
  const rawSource = String(food.source || "").trim().toLowerCase();
  let icon = "📚";
  let label = t(lang, "source_icon_archive");
  if (rawSource === "recipe" || isRecipeItem(food)) {
    icon = "📖";
    label = t(lang, "source_icon_recipe");
  } else if (rawSource === "open_food_facts" || rawSource === "usda") {
    icon = "🌐";
    label = t(lang, "source_icon_online");
  } else if (rawSource === "llm_estimated") {
    icon = "✨";
    label = t(lang, "source_icon_ai");
  }
  return `<span class="food-source-icon" title="${escapeHtml(label)}" aria-label="${escapeHtml(label)}">${icon}</span>`;
}
