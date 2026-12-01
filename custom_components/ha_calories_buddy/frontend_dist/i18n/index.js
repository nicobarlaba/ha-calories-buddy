/** Lazy-loaded localization registry with minimal synchronous fallback */

export const SUPPORTED_LANGUAGES = ["en", "it"];

const BUNDLES = {};
const _inflightLoads = new Map();

const FALLBACK = {
  en: {
    title: "Calories Buddy",
    loading: "Loading nutrition data...",
    refresh_btn: "Refresh",
    tab_diary: "Diary",
    tab_today: "Today",
    tab_plan: "Plan",
    tab_shopping: "Shop",
    tab_vault: "Vault",
    tab_trends: "Trends",
    tab_preferences: "Preferences",
    no_persons:
      "No person profiles configured yet. Add a person in Settings -> Devices & Services -> HA Calories Buddy.",
    save_btn: "Save",
    cancel_btn: "Cancel",
    delete_btn: "Delete",
    close_btn: "Close",
    confirm_delete_btn: "Confirm?",
    err_generic: "Something went wrong. Please retry.",
  },
  it: {
    title: "Calories Buddy",
    loading: "Caricamento dati nutrizionali...",
    refresh_btn: "Aggiorna",
    tab_diary: "Diario",
    tab_today: "Oggi",
    tab_plan: "Piano",
    tab_shopping: "Spesa",
    tab_vault: "Archivio",
    tab_trends: "Trend",
    tab_preferences: "Preferenze",
    no_persons:
      "Nessun profilo persona configurato. Aggiungi una persona in Impostazioni -> Dispositivi e servizi -> HA Calories Buddy.",
    save_btn: "Salva",
    cancel_btn: "Annulla",
    delete_btn: "Elimina",
    close_btn: "Chiudi",
    confirm_delete_btn: "Conferma?",
    err_generic: "Si è verificato un errore. Riprova.",
  },
};

export function resolveLang(language) {
  if (!language || typeof language !== "string") return "en";
  const norm = language.trim().toLowerCase();
  if (norm === "it" || norm.startsWith("it-") || norm.startsWith("it_")) {
    return "it";
  }
  return "en";
}

export function isLanguageLoaded(language) {
  const lang = resolveLang(language);
  return Boolean(BUNDLES[lang]);
}

export function ensureLanguageLoaded(language) {
  const lang = resolveLang(language);
  if (BUNDLES[lang]) {
    return Promise.resolve(BUNDLES[lang]);
  }
  if (_inflightLoads.has(lang)) {
    return _inflightLoads.get(lang);
  }
  const loader = (
    lang === "it"
      ? import("./it.js").then((mod) => {
          BUNDLES.it = mod.IT || {};
          return BUNDLES.it;
        })
      : import("./en.js").then((mod) => {
          BUNDLES.en = mod.EN || {};
          return BUNDLES.en;
        })
  ).finally(() => {
    _inflightLoads.delete(lang);
  });
  _inflightLoads.set(lang, loader);
  return loader;
}

export function t(language, key, vars = null) {
  const lang = resolveLang(language);
  let text =
    BUNDLES[lang]?.[key] ??
    BUNDLES.en?.[key] ??
    FALLBACK[lang]?.[key] ??
    FALLBACK.en?.[key] ??
    key;
  if (vars && typeof vars === "object") {
    for (const [k, v] of Object.entries(vars)) {
      text = text.replaceAll(`{${k}}`, String(v));
    }
  }
  return text;
}
