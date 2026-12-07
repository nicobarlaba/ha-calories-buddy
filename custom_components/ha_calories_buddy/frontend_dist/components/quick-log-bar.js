/** Quick Meal Log Bar + Lazy Accessible Manual Food Picker Modal */
import { t } from "../i18n/index.js";
import {
  escapeHtml,
  formatDateShort,
  pickDefaultSlotForNow,
} from "../utils.js";

const DEFAULT_SLOTS = [
  { name: "Breakfast" },
  { name: "Lunch" },
  { name: "Snack" },
  { name: "Dinner" },
];

/**
 * Lazy-load modal.js and food-picker.js and mount the accessible Manual Food Log dialog.
 *
 * @param {object} opts
 * @returns {Promise<{ close: () => void, destroy: () => void, isOpen: () => boolean } | null>}
 */
export async function openManualFoodModal(opts = {}) {
  const {
    modalHost,
    api,
    personId = null,
    language = "en",
    slots = DEFAULT_SLOTS,
    defaultSlot = null,
    selectedDate = null,
    setActiveModal = null,
    onLogItem = null,
    onOpenBarcode = null,
    onClose = null,
    onError = null,
    isCancelled = null,
  } = opts;

  if (!modalHost) return null;

  const [{ openAccessibleModal }, { mountFoodPicker }] = await Promise.all([
    import("./modal.js"),
    import("./food-picker.js"),
  ]);

  if (typeof isCancelled === "function" && isCancelled()) {
    return null;
  }

  const slotList = Array.isArray(slots) && slots.length ? slots : DEFAULT_SLOTS;
  let chosenSlot =
    defaultSlot && slotList.some((s) => s.name === defaultSlot)
      ? defaultSlot
      : pickDefaultSlotForNow(slotList);

  let pickerHandle = null;
  let modalHandle = null;
  const bodyAbort = new AbortController();

  const handleModalClose = () => {
    bodyAbort.abort();
    if (pickerHandle) {
      pickerHandle.destroy();
      pickerHandle = null;
    }
    setActiveModal?.(null);
    onClose?.();
  };

  modalHandle = openAccessibleModal(modalHost, {
    title: t(language, "manual_modal_title"),
    language,
    initialFocusSelector: '[data-fp-input="search"]',
    onClose: handleModalClose,
  });

  const wrappedHandle = {
    close: () => modalHandle.close(),
    destroy: () => modalHandle.close(),
    isOpen: () => modalHandle.isOpen(),
  };
  setActiveModal?.(wrappedHandle);

  const dateBannerHtml = selectedDate
    ? `<div class="past-day-banner" role="status"><span>📅 ${escapeHtml(
        t(language, "diary_past_day_banner", {
          date: formatDateShort(selectedDate, language),
        })
      )}</span></div>`
    : "";

  modalHandle.bodyEl.innerHTML = `
    ${dateBannerHtml}
    <div class="quick-actions" role="group" aria-label="${escapeHtml(t(language, "meal_slot_label"))}">
      <span class="hint-text">${escapeHtml(t(language, "meal_slot_label"))}:</span>
      ${slotList
        .map((s) => {
          const isActive = chosenSlot === s.name;
          return `<button
            type="button"
            class="chip-btn manual-slot-chip${isActive ? " active" : ""}"
            data-slot="${escapeHtml(s.name)}"
            aria-pressed="${isActive ? "true" : "false"}"
          >${escapeHtml(s.name)}</button>`;
        })
        .join("")}
    </div>
    <div data-manual-picker-host></div>
  `;

  modalHandle.bodyEl.addEventListener(
    "click",
    (ev) => {
      const chip = ev.target?.closest?.(".manual-slot-chip");
      if (!chip || !modalHandle.bodyEl.contains(chip)) return;
      const nextSlot = chip.getAttribute("data-slot");
      if (!nextSlot) return;
      chosenSlot = nextSlot;
      modalHandle.bodyEl.querySelectorAll(".manual-slot-chip").forEach((el) => {
        const active = el.getAttribute("data-slot") === chosenSlot;
        el.classList.toggle("active", active);
        el.setAttribute("aria-pressed", active ? "true" : "false");
      });
    },
    { signal: bodyAbort.signal }
  );

  const pickerHost = modalHandle.bodyEl.querySelector("[data-manual-picker-host]");
  pickerHandle = mountFoodPicker(
    pickerHost,
    {
      api,
      personId,
      language,
      allowExternal: true,
      defaultIncludeExternal: true,
      allowBarcode: typeof onOpenBarcode === "function",
      allowFreeText: false,
      showQuantityControls: true,
      showStateControl: true,
      includeUnspecifiedState: true,
      alwaysShowQuantityControls: false,
      autoSelectFirst: false,
      submitLabel: t(language, "log_item_btn"),
      showCancel: true,
    },
    {
      onBarcodeClick: () => {
        const slotAtSwitch = chosenSlot;
        modalHandle.close();
        onOpenBarcode?.({
          defaultSlot: slotAtSwitch,
          selectedDate: selectedDate || null,
        });
      },
      onCancel: () => {
        modalHandle.close();
      },
      onSubmit: async (payload) => {
        const itemPayload = {
          ...(payload.food_id ? { food_id: payload.food_id } : {}),
          name: payload.name,
          quantity: payload.quantity,
          unit: payload.unit,
          state: payload.state,
          meal_slot: chosenSlot,
          ...(selectedDate ? { date: selectedDate } : {}),
        };
        modalHandle.close();
        try {
          await onLogItem?.(itemPayload, selectedDate || null);
        } catch (err) {
          onError?.(err?.message || t(language, "err_action_failed"));
        }
      },
    }
  );

  return wrappedHandle;
}

/**
 * Render the lightweight Diary Quick Log Bar (free-text AI input, slot selector,
 * manual food picker trigger, and barcode scanner trigger).
 *
 * @param {HTMLElement|null} container
 * @param {object} state
 * @param {object} callbacks
 * @returns {{ destroy: (opts?: { closeModal?: boolean }) => void, isEditing: () => boolean, focusInput: () => void, setValidationError: (msg: string) => void, openManualModal: () => Promise<void> }}
 */
export function renderQuickLogBar(container, state = {}, callbacks = {}) {
  if (!container) {
    return {
      destroy() {},
      isEditing: () => false,
      focusInput() {},
      setValidationError() {},
      async openManualModal() {},
    };
  }

  const {
    language = "en",
    llmEnabled = false,
    mealSlots = DEFAULT_SLOTS,
    personId = null,
    busy = false,
    selectedAiSlot = null,
    quickTextDraft = "",
    selectedDate = null,
    validationError = "",
  } = state;

  const slots =
    Array.isArray(mealSlots) && mealSlots.length ? mealSlots : DEFAULT_SLOTS;
  let activeAiSlot = selectedAiSlot || null;
  let destroyed = false;
  let modalOpening = false;
  let activeModal = null;

  const abortController = new AbortController();
  const { signal } = abortController;

  container.innerHTML = `
    <div class="quick-bar">
      ${
        llmEnabled
          ? `<div class="quick-input-row">
              <label class="sr-only" for="quick-text-input">${escapeHtml(t(language, "quick_input_placeholder"))}</label>
              <input
                type="text"
                id="quick-text-input"
                placeholder="${escapeHtml(t(language, "quick_input_placeholder"))}"
                aria-label="${escapeHtml(t(language, "quick_input_placeholder"))}"
                data-mutation-btn
                ${busy ? "disabled" : ""}
              />
              <button
                type="button"
                id="quick-ai-btn"
                data-mutation-btn
                ${busy ? "disabled" : ""}
              >
                ${escapeHtml(t(language, "log_ai_btn"))}
              </button>
            </div>
            <div
              id="quick-text-error"
              class="inline-error"
              role="alert"
              ${validationError ? "" : "hidden"}
            >${validationError ? escapeHtml(validationError) : ""}</div>`
          : `<div class="hint-text">${escapeHtml(t(language, "llm_disabled_hint"))}</div>`
      }
      <div class="quick-actions" role="group" aria-label="${escapeHtml(t(language, "meal_slot_label"))}">
        <span class="hint-text">${escapeHtml(t(language, "meal_slot_label"))}:</span>
        <button
          type="button"
          class="chip-btn ai-slot-chip${!activeAiSlot ? " active" : ""}"
          data-slot=""
          aria-pressed="${!activeAiSlot ? "true" : "false"}"
        >${escapeHtml(t(language, "auto_slot_option"))}</button>
        ${slots
          .map((s) => {
            const isActive = activeAiSlot === s.name;
            return `<button
              type="button"
              class="chip-btn ai-slot-chip${isActive ? " active" : ""}"
              data-slot="${escapeHtml(s.name)}"
              aria-pressed="${isActive ? "true" : "false"}"
            >${escapeHtml(s.name)}</button>`;
          })
          .join("")}
      </div>
      <div class="quick-actions">
        <button type="button" class="secondary" id="open-manual-btn">${escapeHtml(t(language, "manual_log_btn"))}</button>
        <button type="button" class="secondary" id="open-barcode-btn">📷 ${escapeHtml(t(language, "barcode_btn"))}</button>
      </div>
      ${typeof callbacks.getModalHost === "function" ? "" : '<div id="manual-modal-host"></div>'}
    </div>
  `;

  const rootEl = container.querySelector(".quick-bar");
  const input = container.querySelector("#quick-text-input");
  const aiBtn = container.querySelector("#quick-ai-btn");
  const errorEl = container.querySelector("#quick-text-error");

  if (input && quickTextDraft) {
    input.value = quickTextDraft;
  }

  const setValidationError = (msg) => {
    if (!errorEl) return;
    const text = String(msg || "").trim();
    if (text) {
      errorEl.textContent = text;
      errorEl.hidden = false;
    } else {
      errorEl.textContent = "";
      errorEl.hidden = true;
    }
  };

  const submitAi = () => {
    const isCurrentlyBusy =
      typeof callbacks.isBusy === "function"
        ? Boolean(callbacks.isBusy())
        : Boolean(input?.disabled || aiBtn?.disabled);
    if (destroyed || !llmEnabled || isCurrentlyBusy) return;
    const val = (input?.value || "").trim();
    if (!val) {
      setValidationError(t(language, "validation_required"));
      input?.focus();
      return;
    }
    setValidationError("");
    Promise.resolve(callbacks.onLogText?.(val, activeAiSlot)).then((ok) => {
      if (ok !== false && !destroyed && input && input.value.trim() === val) {
        input.value = "";
        callbacks.onQuickTextChange?.("");
      }
    });
  };

  const openManualModal = async () => {
    if (destroyed || modalOpening) return;
    const modalHost =
      callbacks.getModalHost?.() || container.querySelector("#manual-modal-host");
    if (!modalHost) return;
    modalOpening = true;
    try {
      const handle = await openManualFoodModal({
        modalHost,
        api: callbacks.api,
        personId,
        language,
        slots,
        defaultSlot: activeAiSlot,
        selectedDate,
        setActiveModal: callbacks.setActiveModal,
        onLogItem: callbacks.onLogItem,
        onOpenBarcode: callbacks.onOpenBarcode,
        onError: callbacks.onError,
        isCancelled: () => destroyed,
        onClose: () => {
          activeModal = null;
          if (typeof callbacks.onManualModalClosed === "function") {
            callbacks.onManualModalClosed();
          } else if (container.isConnected) {
            container.dispatchEvent(
              new CustomEvent("manual-modal-closed", { bubbles: true })
            );
          }
        },
      });
      if (!destroyed) {
        activeModal = handle;
      }
    } catch (err) {
      if (!destroyed) {
        callbacks.onError?.(err?.message || t(language, "err_action_failed"));
      }
    } finally {
      modalOpening = false;
    }
  };

  rootEl?.addEventListener(
    "input",
    (ev) => {
      if (destroyed) return;
      if (ev.target === input) {
        setValidationError("");
        callbacks.onQuickTextChange?.(input.value);
      }
    },
    { signal }
  );

  rootEl?.addEventListener(
    "keydown",
    (ev) => {
      if (destroyed) return;
      if (ev.target === input && ev.key === "Enter") {
        ev.preventDefault();
        submitAi();
      }
    },
    { signal }
  );

  rootEl?.addEventListener(
    "click",
    (ev) => {
      if (destroyed) return;
      const target = ev.target?.closest?.("button");
      if (!target || !rootEl.contains(target)) return;

      if (target.id === "quick-ai-btn") {
        submitAi();
        return;
      }

      if (target.id === "open-manual-btn") {
        openManualModal();
        return;
      }

      if (target.id === "open-barcode-btn") {
        callbacks.onOpenBarcode?.({
          defaultSlot: activeAiSlot,
          selectedDate: selectedDate || null,
        });
        return;
      }

      if (target.classList.contains("ai-slot-chip")) {
        const slot = target.getAttribute("data-slot") || null;
        activeAiSlot = slot;
        rootEl.querySelectorAll(".ai-slot-chip").forEach((chip) => {
          const cSlot = chip.getAttribute("data-slot") || null;
          const active = cSlot === activeAiSlot;
          chip.classList.toggle("active", active);
          chip.setAttribute("aria-pressed", active ? "true" : "false");
        });
        callbacks.onSelectAiSlot?.(slot);
      }
    },
    { signal }
  );

  return {
    destroy({ closeModal = false } = {}) {
      if (destroyed) return;
      destroyed = true;
      abortController.abort();
      if (closeModal && activeModal) {
        const toClose = activeModal;
        activeModal = null;
        toClose.close();
      }
    },
    isEditing() {
      const hasDraft = Boolean((input?.value || "").trim().length > 0);
      const modalOpen = Boolean(activeModal?.isOpen?.());
      return hasDraft || modalOpen;
    },
    focusInput() {
      if (!destroyed && input?.isConnected && !input.disabled) {
        input.focus();
      }
    },
    setValidationError,
    openManualModal,
  };
}
