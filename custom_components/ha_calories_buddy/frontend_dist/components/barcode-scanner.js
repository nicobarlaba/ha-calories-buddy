/** Accessible Barcode Scanner, HTTP Photo Decoder & Manual EAN Lookup Modal */
import { decodeBarcodeFromImageSource } from "./barcode-decoder.js";
import { openAccessibleModal } from "./modal.js";
import { t } from "../i18n/index.js";
import {
  CATEGORY_UNIT_DEFAULTS_G,
  escapeHtml,
  estimateGramsForFoodUnit,
  formatDateShort,
  formatNumber,
  getDefaultUnitAndQty,
  getUnitOptionsForFood,
  isMassOrVolumeUnit,
  localizedFoodName,
  pickDefaultSlotForNow,
  renderUnitSelectOptions,
  round1,
  toLocalIsoDate,
} from "../utils.js";

const DEFAULT_MEAL_SLOTS = [
  { name: "Breakfast" },
  { name: "Lunch" },
  { name: "Snack" },
  { name: "Dinner" },
];

const NATIVE_LIVE_FORMATS = ["ean_13", "ean_8", "upc_a", "upc_e", "code_128"];
const SCAN_THROTTLE_MS = 150;

const DRAFT_INPUT_FIELDS = {
  "bc-name": "name",
  "bc-brand": "brand",
  "bc-kcal": "kcal",
  "bc-p": "protein",
  "bc-c": "carbs",
  "bc-f": "fat",
  "bc-fib": "fiber",
  "bc-sugars": "sugars",
  "bc-qty": "quantity",
};

const DRAFT_FOOD_FIELD_IDS = new Set([
  "bc-name",
  "bc-brand",
  "bc-state",
  "bc-kcal",
  "bc-p",
  "bc-c",
  "bc-f",
  "bc-fib",
  "bc-sugars",
]);

function normalizeUnit(unit) {
  return String(unit || "g").trim().toLowerCase();
}

function hasKnownUnitGrams(unit, food) {
  const u = normalizeUnit(unit);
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

function parseNonNegativeInput(raw) {
  const trimmed = String(raw ?? "").trim();
  if (trimmed === "") return 0;
  const num = Number(trimmed);
  if (!Number.isFinite(num) || num < 0) return null;
  return num;
}

function parseOptionalNonNegativeInput(raw) {
  const trimmed = String(raw ?? "").trim();
  if (trimmed === "") return { present: false, value: null };
  const num = Number(trimmed);
  if (!Number.isFinite(num) || num < 0) return { present: true, value: null };
  return { present: true, value: num };
}

function createNoopHandle() {
  const closeModal = () => {};
  return {
    destroy: closeModal,
    close: closeModal,
    isOpen: () => false,
  };
}

/**
 * Open the accessible Barcode Scanner modal powered by `components/modal.js`.
 *
 * Accepts the Stage 4B/4C options object (`{ modalHost, container, api, personId, language,
 * slots, defaultSlot, selectedDate, pickOnly, onLogged, onPicked, onClose }`) as well as the
 * legacy 3-argument `(hostEl, ctx, callbacks)` signature for backwards compatibility.
 */
export function openBarcodeScannerModal(
  optsOrHost = {},
  legacyCtx = null,
  legacyCallbacks = null
) {
  const isLegacyCall =
    Boolean(optsOrHost) &&
    typeof optsOrHost === "object" &&
    (typeof optsOrHost.appendChild === "function" ||
      typeof optsOrHost.querySelector === "function") &&
    Boolean(legacyCtx) &&
    typeof legacyCtx === "object";

  const opts = isLegacyCall
    ? {
        modalHost: optsOrHost,
        ...legacyCtx,
        ...(legacyCallbacks || {}),
      }
    : optsOrHost || {};

  const {
    modalHost = null,
    container = null,
    api = null,
    personId = null,
    language = "en",
    slots = [],
    mealSlots = [],
    defaultSlot = null,
    selectedDate = null,
    pickOnly = false,
    onLogged = null,
    onPicked = null,
    onVaultUpdated = null,
    onSaved = null,
    onLogFood = null,
    onSelectFood = null,
    onClose = null,
  } = opts;

  const host = modalHost || container;
  if (!host) {
    return createNoopHandle();
  }

  const activeSlots =
    Array.isArray(slots) && slots.length
      ? slots
      : Array.isArray(mealSlots) && mealSlots.length
        ? mealSlots
        : DEFAULT_MEAL_SLOTS;

  const normalizedDefaultSlot =
    typeof defaultSlot === "string" ? defaultSlot.trim() : "";
  const hasMatchingDefaultSlot =
    normalizedDefaultSlot.length > 0 &&
    activeSlots.some((s) => s.name === normalizedDefaultSlot);

  const targetDate =
    typeof selectedDate === "string" && selectedDate.trim()
      ? selectedDate.trim()
      : null;

  const hasNativeDetector =
    typeof window !== "undefined" && "BarcodeDetector" in window;
  const hasMediaDevices = Boolean(navigator?.mediaDevices?.getUserMedia);
  const isSecure = Boolean(
    (typeof window !== "undefined" && window.isSecureContext) ||
      ["localhost", "127.0.0.1", "::1"].includes(window?.location?.hostname || "")
  );
  const canStartLiveCamera = isSecure && hasMediaDevices && hasNativeDetector;

  let closed = false;
  let onCloseNotified = false;
  let stream = null;
  let rafId = null;
  let scanning = false;
  let lastDetectAt = 0;
  let cameraStartSeq = 0;
  let lookupSeq = 0;
  let photoSeq = 0;

  let torchSupported = false;
  let torchEnabled = false;
  let videoDevices = [];
  let activeDeviceId = null;

  let infoMsg = "";
  let infoBusy = false;
  let errorMsg = "";
  let formErrorMsg = "";
  let saving = false;
  let currentEan = "";
  let foundFood = null;
  let notFound = false;
  let formDraft = null;
  let chosenSlot = hasMatchingDefaultSlot
    ? normalizedDefaultSlot
    : pickDefaultSlotForNow(activeSlots);

  let bodyAbort = new AbortController();
  let modalHandle = null;

  const classifyCameraError = (err) => {
    const name = String(err?.name || "");
    if (
      name === "NotAllowedError" ||
      name === "PermissionDeniedError" ||
      name === "SecurityError"
    ) {
      return t(language, "camera_permission_denied");
    }
    if (name === "NotFoundError" || name === "DevicesNotFoundError") {
      return t(language, "camera_not_found");
    }
    return t(language, "camera_start_failed");
  };

  const buildFormDraft = (food, ean) => {
    const baseFood = food || {
      food_id: null,
      name: "",
      brand: "",
      barcode_ean: ean,
      category: "other",
      preparation_state: "ready_to_eat",
      yield_factor: 1.0,
      atwater_warning: false,
      food_portions: {},
      person_portions: {},
      macros_per_100g: {
        kcal: 0,
        protein_g: 0,
        carbs_g: 0,
        fat_g: 0,
        fiber_g: 0,
        sugars_g: null,
      },
    };
    const defaultUnitQty = getDefaultUnitAndQty(baseFood, {
      preferGramsForBulk: Boolean(pickOnly),
    });
    const m100 = baseFood.macros_per_100g || {};
    const hasSugars =
      m100.sugars_g !== null &&
      m100.sugars_g !== undefined &&
      Number.isFinite(Number(m100.sugars_g));
    return {
      food_id: baseFood.food_id || null,
      category: baseFood.category || "other",
      yield_factor: Number(baseFood.yield_factor || 1.0),
      atwater_warning: Boolean(baseFood.atwater_warning),
      food_portions: baseFood.food_portions ? { ...baseFood.food_portions } : {},
      person_portions: baseFood.person_portions
        ? { ...baseFood.person_portions }
        : {},
      name: food ? localizedFoodName(food, language) : "",
      brand: baseFood.brand || "",
      preparation_state: baseFood.preparation_state || "ready_to_eat",
      kcal: String(round1(m100.kcal || 0)),
      protein: String(round1(m100.protein_g || 0)),
      carbs: String(round1(m100.carbs_g || 0)),
      fat: String(round1(m100.fat_g || 0)),
      fiber: String(round1(m100.fiber_g || 0)),
      sugars: hasSugars ? String(round1(m100.sugars_g)) : "",
      quantity: String(defaultUnitQty.quantity),
      unit: defaultUnitQty.unit,
      dirty: false,
    };
  };

  const getPickCtaLabel = () => {
    const canReuseUnedited = Boolean(
      foundFood && foundFood.food_id && formDraft && !formDraft.dirty
    );
    return t(language, canReuseUnedited ? "use_food_btn" : "save_and_use_btn");
  };

  const computeLivePreviewText = () => {
    if (!formDraft || pickOnly) return "";
    const qty = Number(formDraft.quantity);
    if (!Number.isFinite(qty) || qty <= 0) return "";
    const unit = normalizeUnit(formDraft.unit);
    const foodLike = {
      category: formDraft.category,
      food_portions: formDraft.food_portions,
      person_portions: formDraft.person_portions,
    };
    if (!hasKnownUnitGrams(unit, foodLike)) return "";
    const grams = estimateGramsForFoodUnit(qty, unit, foodLike);
    if (!Number.isFinite(grams) || grams <= 0) return "";

    const kcal100 = Math.max(0, Number(formDraft.kcal) || 0);
    const estKcal = Math.round((kcal100 * grams) / 100);
    const gramsStr = formatNumber(round1(grams), language, 1);
    const kcalStr = formatNumber(estKcal, language, 0);

    const rawSug = String(formDraft.sugars ?? "").trim();
    const sug100 = rawSug !== "" ? Number(rawSug) : NaN;
    if (Number.isFinite(sug100) && sug100 > 0) {
      const estSug = round1((sug100 * grams) / 100);
      return t(language, "unit_approx_preview_sugars", {
        grams: gramsStr,
        kcal: kcalStr,
        sugars: formatNumber(estSug, language, 1),
      });
    }
    return t(language, "unit_approx_preview", {
      grams: gramsStr,
      kcal: kcalStr,
    });
  };

  const updatePreviewInPlace = () => {
    const previewEl = modalHandle?.bodyEl?.querySelector("#bc-portion-preview");
    if (!previewEl) return;
    const text = computeLivePreviewText();
    previewEl.textContent = text;
    previewEl.hidden = !text;
  };

  const updatePickCtaInPlace = () => {
    if (!pickOnly) return;
    const pickBtn = modalHandle?.bodyEl?.querySelector("#bc-pick-use");
    if (pickBtn) {
      pickBtn.textContent = getPickCtaLabel();
    }
  };

  const updateTorchButtonInPlace = () => {
    const torchBtn = modalHandle?.bodyEl?.querySelector("#torch-cam-btn");
    if (!torchBtn) return;
    if (!torchSupported) {
      torchBtn.hidden = true;
      return;
    }
    torchBtn.hidden = false;
    torchBtn.setAttribute("aria-pressed", torchEnabled ? "true" : "false");
    torchBtn.className = torchEnabled ? "warning" : "secondary";
  };

  const stopCamera = () => {
    cameraStartSeq += 1;
    scanning = false;
    torchSupported = false;
    torchEnabled = false;
    if (rafId !== null) {
      cancelAnimationFrame(rafId);
      rafId = null;
    }
    if (stream) {
      stream.getTracks().forEach((tr) => {
        try {
          tr.stop();
        } catch {
          // Ignore stop errors on already-ended tracks
        }
      });
      stream = null;
    }
    const videoEl = modalHandle?.bodyEl?.querySelector("#barcode-video");
    if (videoEl) {
      videoEl.srcObject = null;
    }
  };

  const onVisibilityChange = () => {
    if (document.hidden && (scanning || stream)) {
      stopCamera();
      if (!closed) render();
    }
  };

  const notifyCallerClose = () => {
    if (onCloseNotified) return;
    onCloseNotified = true;
    if (typeof onClose === "function") {
      onClose();
    }
  };

  const cleanupResources = () => {
    if (closed) return;
    closed = true;
    document.removeEventListener("visibilitychange", onVisibilityChange);
    stopCamera();
    if (bodyAbort) {
      bodyAbort.abort();
      bodyAbort = null;
    }
  };

  const handleModalClosed = () => {
    cleanupResources();
    notifyCallerClose();
  };

  modalHandle = openAccessibleModal(host, {
    title: t(language, "barcode_modal_title"),
    language,
    initialFocusSelector: "#photo-scan-btn",
    onClose: handleModalClosed,
  });

  if (modalHandle.footerEl) {
    modalHandle.footerEl.hidden = true;
  }

  document.addEventListener("visibilitychange", onVisibilityChange);

  const closeModal = () => {
    cleanupResources();
    if (modalHandle?.isOpen()) {
      modalHandle.close();
    }
    notifyCallerClose();
  };

  const isOpen = () => !closed && Boolean(modalHandle?.isOpen());

  const refreshVideoDevices = async (videoTrack) => {
    if (!navigator?.mediaDevices?.enumerateDevices) {
      videoDevices = [];
      return;
    }
    try {
      const devices = await navigator.mediaDevices.enumerateDevices();
      videoDevices = devices.filter((dev) => dev.kind === "videoinput");
      const currentId = videoTrack?.getSettings?.()?.deviceId || null;
      if (currentId) {
        activeDeviceId = currentId;
      }
    } catch {
      videoDevices = [];
    }
  };

  const createNativeDetector = async () => {
    const DetectorCtor = window.BarcodeDetector;
    let formats = NATIVE_LIVE_FORMATS;
    if (typeof DetectorCtor.getSupportedFormats === "function") {
      try {
        const supported = await DetectorCtor.getSupportedFormats();
        if (Array.isArray(supported) && supported.length > 0) {
          const filtered = NATIVE_LIVE_FORMATS.filter((fmt) =>
            supported.includes(fmt)
          );
          if (filtered.length > 0) {
            formats = filtered;
          }
        }
      } catch {
        // Keep default format list
      }
    }
    return new DetectorCtor({ formats });
  };

  const doLookup = async (ean) => {
    if (closed) return;
    stopCamera();
    const clean = String(ean || "").trim();
    if (!clean) {
      infoMsg = "";
      infoBusy = false;
      errorMsg = t(language, "validation_required");
      render();
      return;
    }
    if (!api) {
      errorMsg = t(language, "err_action_failed");
      render();
      return;
    }

    const seq = ++lookupSeq;
    currentEan = clean;
    errorMsg = "";
    formErrorMsg = "";
    infoMsg = t(language, "looking_up_barcode");
    infoBusy = true;
    notFound = false;
    foundFood = null;
    formDraft = null;
    render();

    try {
      const resp = await api.lookupBarcode(personId, clean);
      if (closed || seq !== lookupSeq) return;
      infoMsg = "";
      infoBusy = false;
      if (resp?.food) {
        foundFood = resp.food;
        notFound = false;
        formDraft = buildFormDraft(foundFood, clean);
      } else {
        foundFood = null;
        notFound = true;
        formDraft = buildFormDraft(null, clean);
      }
    } catch (err) {
      if (closed || seq !== lookupSeq) return;
      infoMsg = "";
      infoBusy = false;
      errorMsg = err?.message || t(language, "err_search_failed");
    }
    if (!closed && seq === lookupSeq) {
      render();
    }
  };

  const startCamera = async (preferredDeviceId = null) => {
    if (closed) return;
    if (!isSecure) {
      infoMsg = "";
      infoBusy = false;
      errorMsg = t(language, "camera_https_hint");
      render();
      return;
    }
    if (!hasMediaDevices || !hasNativeDetector) {
      infoMsg = "";
      infoBusy = false;
      errorMsg = t(language, "camera_unsupported_browser_hint");
      render();
      return;
    }

    stopCamera();
    const seq = cameraStartSeq;
    errorMsg = "";
    infoMsg = "";
    infoBusy = false;

    const requestStream = (deviceId) =>
      navigator.mediaDevices.getUserMedia({
        video: deviceId
          ? {
              deviceId: { exact: deviceId },
              width: { ideal: 1280 },
              height: { ideal: 720 },
            }
          : {
              facingMode: { ideal: "environment" },
              width: { ideal: 1280 },
              height: { ideal: 720 },
            },
        audio: false,
      });

    let mediaStream = null;
    try {
      try {
        mediaStream = await requestStream(preferredDeviceId);
      } catch (firstErr) {
        if (preferredDeviceId && firstErr?.name === "OverconstrainedError") {
          mediaStream = await requestStream(null);
        } else {
          throw firstErr;
        }
      }

      if (closed || document.hidden || seq !== cameraStartSeq) {
        mediaStream.getTracks().forEach((tr) => tr.stop());
        return;
      }

      const videoTrack = mediaStream.getVideoTracks?.()[0] || null;
      const caps =
        typeof videoTrack?.getCapabilities === "function"
          ? videoTrack.getCapabilities()
          : null;
      torchSupported = Boolean(caps?.torch);
      torchEnabled = false;

      await refreshVideoDevices(videoTrack);
      if (closed || document.hidden || seq !== cameraStartSeq) {
        mediaStream.getTracks().forEach((tr) => tr.stop());
        return;
      }

      stream = mediaStream;
      scanning = true;
      lastDetectAt = 0;
      render();

      const video = modalHandle?.bodyEl?.querySelector("#barcode-video");
      if (!video) {
        stopCamera();
        return;
      }
      video.srcObject = stream;
      await video.play();
      if (closed || !scanning || seq !== cameraStartSeq || !video.isConnected) {
        stopCamera();
        return;
      }

      const detector = await createNativeDetector();
      if (closed || !scanning || seq !== cameraStartSeq || !video.isConnected) {
        stopCamera();
        return;
      }

      const tick = async () => {
        rafId = null;
        if (
          closed ||
          !scanning ||
          seq !== cameraStartSeq ||
          !video ||
          !video.isConnected
        ) {
          return;
        }
        if (video.readyState < 2) {
          rafId = requestAnimationFrame(tick);
          return;
        }
        const now = performance.now();
        if (now - lastDetectAt < SCAN_THROTTLE_MS) {
          rafId = requestAnimationFrame(tick);
          return;
        }
        lastDetectAt = now;
        try {
          const codes = await detector.detect(video);
          if (
            closed ||
            !scanning ||
            seq !== cameraStartSeq ||
            !video.isConnected
          ) {
            return;
          }
          if (codes && codes.length > 0 && codes[0].rawValue) {
            stopCamera();
            await doLookup(codes[0].rawValue);
            return;
          }
        } catch {
          // Ignore single-frame detection errors
        }
        if (
          !closed &&
          scanning &&
          seq === cameraStartSeq &&
          video.isConnected
        ) {
          rafId = requestAnimationFrame(tick);
        }
      };
      rafId = requestAnimationFrame(tick);
    } catch (err) {
      if (mediaStream) {
        mediaStream.getTracks().forEach((tr) => tr.stop());
      }
      stopCamera();
      if (closed) return;
      errorMsg = classifyCameraError(err);
      render();
    }
  };

  const toggleTorch = async () => {
    if (!scanning || !stream || !torchSupported) return;
    const track = stream.getVideoTracks?.()[0];
    if (!track || typeof track.applyConstraints !== "function") return;
    const nextState = !torchEnabled;
    try {
      await track.applyConstraints({ advanced: [{ torch: nextState }] });
      torchEnabled = nextState;
      updateTorchButtonInPlace();
    } catch {
      torchSupported = false;
      torchEnabled = false;
      updateTorchButtonInPlace();
    }
  };

  const switchCamera = async () => {
    if (!scanning || videoDevices.length < 2) return;
    const curIdx = videoDevices.findIndex((d) => d.deviceId === activeDeviceId);
    const nextIdx = curIdx >= 0 ? (curIdx + 1) % videoDevices.length : 0;
    const nextDeviceId = videoDevices[nextIdx]?.deviceId || null;
    await startCamera(nextDeviceId);
  };

  const decodePhotoFile = async (file) => {
    if (!file || closed) return;
    stopCamera();
    const seq = ++photoSeq;
    errorMsg = "";
    formErrorMsg = "";
    infoMsg = t(language, "decoding_photo");
    infoBusy = true;
    foundFood = null;
    notFound = false;
    formDraft = null;
    render();

    let objectUrl = null;
    try {
      let decoded = null;
      let usedBitmap = false;
      if (typeof createImageBitmap === "function") {
        let bitmap = null;
        try {
          bitmap = await createImageBitmap(file);
          usedBitmap = true;
          if (closed || seq !== photoSeq) return;
          decoded = await decodeBarcodeFromImageSource(bitmap);
        } catch {
          if (usedBitmap) {
            throw new Error("bitmap_decode_failed");
          }
        } finally {
          bitmap?.close?.();
        }
      }

      if (!usedBitmap) {
        objectUrl = URL.createObjectURL(file);
        const img = new Image();
        await new Promise((resolve, reject) => {
          img.onload = resolve;
          img.onerror = reject;
          img.src = objectUrl;
        });
        if (closed || seq !== photoSeq) return;
        decoded = await decodeBarcodeFromImageSource(img);
      }

      if (closed || seq !== photoSeq) return;
      if (decoded) {
        await doLookup(decoded);
      } else {
        infoMsg = "";
        infoBusy = false;
        errorMsg = t(language, "photo_barcode_not_found");
        render();
      }
    } catch {
      if (closed || seq !== photoSeq) return;
      infoMsg = "";
      infoBusy = false;
      errorMsg = t(language, "photo_barcode_not_found");
      render();
    } finally {
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    }
  };

  const syncDraftFromDom = () => {
    const bodyEl = modalHandle?.bodyEl;
    if (!bodyEl) return;
    const eanInput = bodyEl.querySelector("#manual-ean-input");
    if (eanInput) {
      currentEan = eanInput.value;
    }
    if (!formDraft) return;
    for (const [id, prop] of Object.entries(DRAFT_INPUT_FIELDS)) {
      const el = bodyEl.querySelector(`#${id}`);
      if (!el) continue;
      if (DRAFT_FOOD_FIELD_IDS.has(id) && el.value !== formDraft[prop]) {
        formDraft.dirty = true;
      }
      formDraft[prop] = el.value;
    }
    const stateEl = bodyEl.querySelector("#bc-state");
    if (stateEl) {
      const nextState = stateEl.value || "ready_to_eat";
      if (nextState !== formDraft.preparation_state) {
        formDraft.dirty = true;
      }
      formDraft.preparation_state = nextState;
    }
    const unitEl = bodyEl.querySelector("#bc-unit");
    if (unitEl) {
      formDraft.unit = normalizeUnit(unitEl.value);
    }
  };

  const validateAndBuildFoodPayload = () => {
    syncDraftFromDom();
    if (!formDraft) {
      return { error: t(language, "err_action_failed") };
    }
    const name =
      (formDraft.name || "").trim() ||
      (currentEan ? `Barcode ${currentEan}` : "");
    if (!name) {
      return { error: t(language, "validation_required") };
    }

    const kcalVal = parseNonNegativeInput(formDraft.kcal);
    const proteinVal = parseNonNegativeInput(formDraft.protein);
    const carbsVal = parseNonNegativeInput(formDraft.carbs);
    const fatVal = parseNonNegativeInput(formDraft.fat);
    const fiberVal = parseNonNegativeInput(formDraft.fiber);
    if (
      kcalVal === null ||
      proteinVal === null ||
      carbsVal === null ||
      fatVal === null ||
      fiberVal === null
    ) {
      return { error: t(language, "validation_non_negative_number") };
    }

    const sugarsParsed = parseOptionalNonNegativeInput(formDraft.sugars);
    if (sugarsParsed.present && sugarsParsed.value === null) {
      return { error: t(language, "validation_non_negative_number") };
    }
    if (
      sugarsParsed.present &&
      sugarsParsed.value !== null &&
      sugarsParsed.value > carbsVal
    ) {
      return { error: t(language, "validation_sugars_exceed_carbs") };
    }

    const payload = {
      food_id: formDraft.food_id || null,
      name,
      brand: (formDraft.brand || "").trim() || null,
      barcode_ean: currentEan || null,
      category: formDraft.category || "other",
      preparation_state: formDraft.preparation_state || "ready_to_eat",
      kcal_per_100g: kcalVal,
      protein_g_per_100g: proteinVal,
      carbs_g_per_100g: carbsVal,
      fat_g_per_100g: fatVal,
      fiber_g_per_100g: fiberVal,
      verified: true,
      scope: "global",
    };

    if (sugarsParsed.present && sugarsParsed.value !== null) {
      payload.sugars_g_per_100g = sugarsParsed.value;
    }
    if (Number.isFinite(formDraft.yield_factor) && formDraft.yield_factor > 0) {
      payload.yield_factor = formDraft.yield_factor;
    }

    return { payload };
  };

  const handleSaveGlobal = async () => {
    if (saving || closed || !api) return;
    stopCamera();
    const { payload, error } = validateAndBuildFoodPayload();
    if (error) {
      formErrorMsg = error;
      render();
      return;
    }

    saving = true;
    formErrorMsg = "";
    errorMsg = "";
    render();
    try {
      const saved = await api.saveFood(personId, payload);
      if (closed) return;
      const savedFood = saved?.food || null;
      if (typeof onVaultUpdated === "function") {
        closeModal();
        await onVaultUpdated(savedFood);
        return;
      }
      if (typeof onSaved === "function") {
        closeModal();
        await onSaved(savedFood);
        return;
      }
      saving = false;
      if (savedFood) {
        foundFood = savedFood;
        notFound = false;
        if (formDraft) {
          formDraft.food_id = savedFood.food_id || formDraft.food_id;
          formDraft.dirty = false;
        }
      }
      infoBusy = false;
      infoMsg = t(language, "saved_global_ok");
      render();
    } catch (err) {
      if (closed) return;
      saving = false;
      formErrorMsg = err?.message || t(language, "save_failed");
      render();
    }
  };

  const handlePickUse = async () => {
    if (saving || closed) return;
    stopCamera();
    syncDraftFromDom();
    const dispatchPicked = async (food) => {
      if (typeof onPicked === "function") {
        await onPicked(food);
      } else if (typeof onSelectFood === "function") {
        await onSelectFood(food);
      }
    };

    if (foundFood && foundFood.food_id && formDraft && !formDraft.dirty) {
      const picked = foundFood;
      closeModal();
      await dispatchPicked(picked);
      return;
    }

    if (!api) {
      formErrorMsg = t(language, "err_action_failed");
      render();
      return;
    }
    const { payload, error } = validateAndBuildFoodPayload();
    if (error) {
      formErrorMsg = error;
      render();
      return;
    }

    saving = true;
    formErrorMsg = "";
    errorMsg = "";
    render();
    try {
      const saved = await api.saveFood(personId, payload);
      if (closed) return;
      const savedFood = saved?.food || null;
      closeModal();
      await dispatchPicked(savedFood);
    } catch (err) {
      if (closed) return;
      saving = false;
      formErrorMsg = err?.message || t(language, "save_failed");
      render();
    }
  };

  const handleSaveAndLog = async () => {
    if (saving || closed || !api) return;
    stopCamera();
    const { payload, error } = validateAndBuildFoodPayload();
    if (error) {
      formErrorMsg = error;
      render();
      return;
    }

    const qty = Number(formDraft?.quantity);
    if (!Number.isFinite(qty) || qty <= 0) {
      formErrorMsg = t(language, "validation_positive_number");
      render();
      return;
    }
    const unit = normalizeUnit(formDraft?.unit || "g") || "g";

    saving = true;
    formErrorMsg = "";
    errorMsg = "";
    render();
    try {
      const saved = await api.saveFood(personId, payload);
      if (closed) return;
      const savedFood = saved?.food || null;
      if (!savedFood) {
        throw new Error(t(language, "save_failed"));
      }
      foundFood = savedFood;
      notFound = false;
      if (formDraft) {
        formDraft.food_id = savedFood.food_id || formDraft.food_id;
        formDraft.dirty = false;
      }

      const itemPayload = {
        food_id: savedFood.food_id,
        name: savedFood.name,
        quantity: qty,
        unit,
        state: savedFood.preparation_state || payload.preparation_state,
        meal_slot: chosenSlot,
      };

      if (typeof onLogFood === "function") {
        closeModal();
        await onLogFood({
          ...itemPayload,
          ...(targetDate ? { date: targetDate } : {}),
        });
        if (typeof onLogged === "function") {
          await onLogged({
            food: savedFood,
            item: itemPayload,
            date: targetDate,
          });
        }
        return;
      }

      const loggedResp = await api.logItem(personId, itemPayload, targetDate);
      if (closed) return;
      closeModal();
      if (typeof onLogged === "function") {
        await onLogged({
          food: savedFood,
          item: itemPayload,
          result: loggedResp,
          date: targetDate,
        });
      }
    } catch (err) {
      if (closed) return;
      saving = false;
      formErrorMsg = err?.message || t(language, "save_failed");
      render();
    }
  };

  const renderCameraHintHtml = () => {
    if (!isSecure) {
      return `<div class="hint-text">${escapeHtml(t(language, "camera_https_hint"))}</div>`;
    }
    if (!hasNativeDetector || !hasMediaDevices) {
      return `<div class="hint-text">${escapeHtml(t(language, "camera_unsupported_browser_hint"))}</div>`;
    }
    return "";
  };

  const render = () => {
    const bodyEl = modalHandle?.bodyEl;
    if (closed || !bodyEl) return;

    const todayIso = toLocalIsoDate();
    const isPastDate = Boolean(!pickOnly && targetDate && targetDate !== todayIso);

    const foodLike = formDraft
      ? {
          category: formDraft.category,
          food_portions: formDraft.food_portions,
          person_portions: formDraft.person_portions,
        }
      : null;
    const unitOpts = formDraft
      ? getUnitOptionsForFood(foodLike, language, formDraft.unit)
      : [];
    const previewText = computeLivePreviewText();

    bodyEl.innerHTML = `
      ${
        isPastDate
          ? `<div class="past-day-banner">${escapeHtml(
              t(language, "diary_past_day_banner", {
                date: formatDateShort(targetDate, language),
              })
            )}</div>`
          : ""
      }

      <div class="scanner-controls">
        <button type="button" id="photo-scan-btn">
          <span aria-hidden="true">📸</span> ${escapeHtml(t(language, "photo_barcode_btn"))}
        </button>
        <input
          type="file"
          id="barcode-photo-input"
          accept="image/*"
          capture="environment"
          hidden
        />
        ${
          scanning
            ? `<button type="button" class="danger" id="stop-cam-btn">${escapeHtml(
                t(language, "stop_camera_btn")
              )}</button>`
            : `<button type="button" class="secondary" id="start-cam-btn" ${
                canStartLiveCamera ? "" : "disabled"
              }>${escapeHtml(t(language, "start_camera_btn"))}</button>`
        }
        ${
          scanning && torchSupported
            ? `<button type="button" class="${
                torchEnabled ? "warning" : "secondary"
              }" id="torch-cam-btn" aria-pressed="${
                torchEnabled ? "true" : "false"
              }"><span aria-hidden="true">🔦</span> ${escapeHtml(
                t(language, "scanner_torch_btn")
              )}</button>`
            : ""
        }
        ${
          scanning && videoDevices.length > 1
            ? `<button type="button" class="secondary" id="switch-cam-btn"><span aria-hidden="true">🔄</span> ${escapeHtml(
                t(language, "scanner_switch_camera_btn")
              )}</button>`
            : ""
        }
      </div>

      ${renderCameraHintHtml()}

      ${
        scanning
          ? `<div class="scanner-viewport">
               <video id="barcode-video" class="scanner-video" autoplay muted playsinline></video>
               <div class="scanner-reticle" aria-hidden="true"></div>
             </div>
             <div class="hint-text">${escapeHtml(t(language, "scanner_aim_hint"))}</div>`
          : ""
      }

      ${
        infoMsg
          ? `<div class="info-banner" role="status" aria-live="polite">
               ${infoBusy ? `<span class="spinner" aria-hidden="true"></span>` : ""}
               <span>${escapeHtml(infoMsg)}</span>
             </div>`
          : ""
      }

      ${
        errorMsg
          ? `<div class="inline-error" role="alert">${escapeHtml(errorMsg)}</div>`
          : ""
      }

      <div class="quick-input-row">
        <input
          type="text"
          id="manual-ean-input"
          inputmode="numeric"
          autocomplete="off"
          value="${escapeHtml(currentEan)}"
          placeholder="${escapeHtml(t(language, "ean_placeholder"))}"
          aria-label="${escapeHtml(t(language, "ean_placeholder"))}"
        />
        <button type="button" id="lookup-ean-btn" ${infoBusy ? "disabled" : ""}>${escapeHtml(
          t(language, "lookup_btn")
        )}</button>
      </div>

      ${
        notFound
          ? `<div class="hint-text">${escapeHtml(t(language, "product_not_found"))}</div>`
          : ""
      }

      ${
        formDraft
          ? `<form id="bc-draft-form" class="meal-card" novalidate>
               ${
                 formDraft.atwater_warning
                   ? `<div class="pill warn" title="${escapeHtml(
                       t(language, "atwater_warning")
                     )}"><span aria-hidden="true">⚠️</span> ${escapeHtml(
                       t(language, "atwater_warning")
                     )}</div>`
                   : ""
               }
               <div class="form-grid">
                 <div class="form-field full">
                   <label for="bc-name">${escapeHtml(t(language, "food_name_label"))}</label>
                   <input type="text" id="bc-name" value="${escapeHtml(formDraft.name)}" />
                 </div>
                 <div class="form-field">
                   <label for="bc-brand">${escapeHtml(t(language, "brand_label"))}</label>
                   <input type="text" id="bc-brand" value="${escapeHtml(formDraft.brand)}" />
                 </div>
                 <div class="form-field">
                   <label for="bc-state">${escapeHtml(t(language, "state_label"))}</label>
                   <select id="bc-state">
                     <option value="ready_to_eat" ${
                       formDraft.preparation_state === "ready_to_eat" ? "selected" : ""
                     }>${escapeHtml(t(language, "state_ready_to_eat"))}</option>
                     <option value="raw" ${
                       formDraft.preparation_state === "raw" ? "selected" : ""
                     }>${escapeHtml(t(language, "state_raw"))}</option>
                     <option value="cooked" ${
                       formDraft.preparation_state === "cooked" ? "selected" : ""
                     }>${escapeHtml(t(language, "state_cooked"))}</option>
                   </select>
                 </div>
                 <div class="form-field">
                   <label for="bc-kcal">kcal (${escapeHtml(t(language, "per_100g"))})</label>
                   <input type="number" step="0.1" min="0" max="1200" id="bc-kcal" value="${escapeHtml(
                     formDraft.kcal
                   )}" />
                 </div>
                 <div class="form-field">
                   <label for="bc-p">${escapeHtml(t(language, "protein"))} (g)</label>
                   <input type="number" step="0.1" min="0" max="100" id="bc-p" value="${escapeHtml(
                     formDraft.protein
                   )}" />
                 </div>
                 <div class="form-field">
                   <label for="bc-c">${escapeHtml(t(language, "carbs"))} (g)</label>
                   <input type="number" step="0.1" min="0" max="100" id="bc-c" value="${escapeHtml(
                     formDraft.carbs
                   )}" />
                 </div>
                 <div class="form-field">
                   <label for="bc-f">${escapeHtml(t(language, "fat"))} (g)</label>
                   <input type="number" step="0.1" min="0" max="100" id="bc-f" value="${escapeHtml(
                     formDraft.fat
                   )}" />
                 </div>
                 <div class="form-field">
                   <label for="bc-fib">${escapeHtml(t(language, "fiber"))} (g)</label>
                   <input type="number" step="0.1" min="0" max="100" id="bc-fib" value="${escapeHtml(
                     formDraft.fiber
                   )}" />
                 </div>
                 <div class="form-field">
                   <label for="bc-sugars">${escapeHtml(
                     t(language, "sugars_per_100g_label")
                   )}</label>
                   <input type="number" step="0.1" min="0" max="100" id="bc-sugars" value="${escapeHtml(
                     formDraft.sugars
                   )}" placeholder="—" />
                 </div>
                 ${
                   pickOnly
                     ? ""
                     : `<div class="form-field">
                          <label for="bc-qty">${escapeHtml(
                            t(language, "quantity_label")
                          )}</label>
                          <input type="number" step="0.5" min="0.1" id="bc-qty" value="${escapeHtml(
                            formDraft.quantity
                          )}" />
                        </div>
                        <div class="form-field">
                          <label for="bc-unit">${escapeHtml(
                            t(language, "unit_label")
                          )}</label>
                          <select id="bc-unit">
                            ${renderUnitSelectOptions(unitOpts, formDraft.unit)}
                          </select>
                        </div>
                        <div class="form-field full">
                          <div id="bc-portion-preview" class="food-picker-preview tabular" aria-live="polite" ${
                            previewText ? "" : "hidden"
                          }>${escapeHtml(previewText)}</div>
                        </div>
                        <div class="form-field full">
                          <span id="bc-slot-label">${escapeHtml(t(language, "meal_slot_label"))}</span>
                          <div class="quick-actions" role="group" aria-labelledby="bc-slot-label">
                            ${activeSlots
                              .map(
                                (s) =>
                                  `<button type="button" class="chip-btn ${
                                    chosenSlot === s.name ? "active" : ""
                                  }" data-bc-slot="${escapeHtml(
                                    s.name
                                  )}" aria-pressed="${
                                    chosenSlot === s.name ? "true" : "false"
                                  }">${escapeHtml(s.name)}</button>`
                              )
                              .join("")}
                          </div>
                        </div>`
                 }
               </div>
               ${
                 formErrorMsg
                   ? `<div class="inline-error" role="alert">${escapeHtml(formErrorMsg)}</div>`
                   : ""
               }
               <div class="meal-actions">
                 ${
                   pickOnly
                     ? `<button type="submit" class="success" id="bc-pick-use" ${
                         saving ? "disabled" : ""
                       }>${escapeHtml(getPickCtaLabel())}</button>`
                     : `<button type="button" class="secondary" id="bc-save-global" ${
                         saving ? "disabled" : ""
                       }>${escapeHtml(t(language, "save_global_btn"))}</button>
                        <button type="submit" class="success" id="bc-save-and-log" ${
                          saving ? "disabled" : ""
                        }>${escapeHtml(t(language, "save_and_log_btn"))}</button>`
                 }
               </div>
             </form>`
          : ""
      }
    `;
  };

  // Single delegated event layer on modal bodyEl torn down cleanly via AbortController.
  const bodyEl = modalHandle.bodyEl;
  if (bodyEl && bodyAbort) {
    const { signal } = bodyAbort;

    bodyEl.addEventListener(
      "click",
      (ev) => {
        const target = ev.target?.closest?.("button");
        if (!target || !bodyEl.contains(target)) return;

        const slotVal = target.getAttribute("data-bc-slot");
        if (slotVal !== null) {
          chosenSlot = slotVal || chosenSlot;
          bodyEl.querySelectorAll("[data-bc-slot]").forEach((chip) => {
            const isSelected = chip.getAttribute("data-bc-slot") === chosenSlot;
            chip.classList.toggle("active", isSelected);
            chip.setAttribute("aria-pressed", isSelected ? "true" : "false");
          });
          return;
        }

        switch (target.id) {
          case "photo-scan-btn":
            bodyEl.querySelector("#barcode-photo-input")?.click();
            break;
          case "start-cam-btn":
            startCamera();
            break;
          case "stop-cam-btn":
            stopCamera();
            render();
            break;
          case "torch-cam-btn":
            toggleTorch();
            break;
          case "switch-cam-btn":
            switchCamera();
            break;
          case "lookup-ean-btn": {
            const val = bodyEl.querySelector("#manual-ean-input")?.value || "";
            doLookup(val);
            break;
          }
          case "bc-save-global":
            handleSaveGlobal();
            break;
          default:
            break;
        }
      },
      { signal }
    );

    bodyEl.addEventListener(
      "input",
      (ev) => {
        const el = ev.target;
        if (!el || !el.id) return;
        if (el.id === "manual-ean-input") {
          currentEan = el.value;
          return;
        }
        if (!formDraft) return;
        const prop = DRAFT_INPUT_FIELDS[el.id];
        if (!prop) return;
        formDraft[prop] = el.value;
        if (DRAFT_FOOD_FIELD_IDS.has(el.id)) {
          formDraft.dirty = true;
          updatePickCtaInPlace();
        }
        if (
          el.id === "bc-kcal" ||
          el.id === "bc-sugars" ||
          el.id === "bc-qty"
        ) {
          updatePreviewInPlace();
        }
      },
      { signal }
    );

    bodyEl.addEventListener(
      "change",
      async (ev) => {
        const el = ev.target;
        if (!el || !el.id) return;
        if (el.id === "barcode-photo-input") {
          const file = el.files?.[0];
          el.value = "";
          if (file) {
            await decodePhotoFile(file);
          }
          return;
        }
        if (!formDraft) return;
        if (el.id === "bc-state") {
          formDraft.preparation_state = el.value || "ready_to_eat";
          formDraft.dirty = true;
          updatePickCtaInPlace();
        } else if (el.id === "bc-unit") {
          formDraft.unit = normalizeUnit(el.value);
          updatePreviewInPlace();
        }
      },
      { signal }
    );

    bodyEl.addEventListener(
      "keydown",
      (ev) => {
        if (ev.key === "Enter" && ev.target?.id === "manual-ean-input") {
          ev.preventDefault();
          doLookup(ev.target.value);
        }
      },
      { signal }
    );

    bodyEl.addEventListener(
      "submit",
      (ev) => {
        if (ev.target?.id !== "bc-draft-form") return;
        ev.preventDefault();
        if (pickOnly) {
          handlePickUse();
        } else {
          handleSaveAndLog();
        }
      },
      { signal }
    );
  }

  render();

  return {
    destroy: closeModal,
    close: closeModal,
    isOpen,
  };
}
