/** Quick Meal Log Bar + Manual Search Modal with smart slot selection */
import { t } from "../i18n/index.js";
import {
  escapeHtml,
  estimateGramsForFoodUnit,
  getDefaultUnitAndQty,
  getUnitOptionsForFood,
  isRecipeItem,
  localizedFoodName,
  pickDefaultSlotForNow,
  renderRecipeBadge,
  renderUnitSelectOptions,
  round1,
} from "../utils.js";

export function renderQuickLogBar(container, state, callbacks) {
  const { language, llmEnabled, mealSlots, busy, selectedAiSlot } = state;
  const slots = mealSlots && mealSlots.length ? mealSlots : [{ name: "Breakfast" }, { name: "Lunch" }, { name: "Snack" }, { name: "Dinner" }];
  let activeAiSlot = selectedAiSlot || null;

  container.innerHTML = `
    <div class="quick-bar">
      <div class="quick-input-row">
        <input
          type="text"
          id="quick-text-input"
          placeholder="${escapeHtml(t(language, "quick_input_placeholder"))}"
          ${!llmEnabled || busy ? "disabled" : ""}
        />
        <button id="quick-ai-btn" ${!llmEnabled || busy ? "disabled" : ""}>
          ${escapeHtml(t(language, "log_ai_btn"))}
        </button>
      </div>
      ${
        llmEnabled
          ? `<div class="quick-actions">
              <span class="hint-text">${escapeHtml(t(language, "meal_slot_label"))}:</span>
              <button type="button" class="chip-btn ai-slot-chip ${!activeAiSlot ? "active" : ""}" data-slot="">${escapeHtml(t(language, "auto_slot_option"))}</button>
              ${slots
                .map(
                  (s) =>
                    `<button type="button" class="chip-btn ai-slot-chip ${activeAiSlot === s.name ? "active" : ""}" data-slot="${escapeHtml(s.name)}">${escapeHtml(s.name)}</button>`
                )
                .join("")}
            </div>`
          : `<div class="hint-text">${escapeHtml(t(language, "llm_disabled_hint"))}</div>`
      }
      <div class="quick-actions">
        <button type="button" class="secondary" id="open-manual-btn">${escapeHtml(t(language, "manual_log_btn"))}</button>
        <button type="button" class="secondary" id="open-barcode-btn">📷 ${escapeHtml(t(language, "barcode_btn"))}</button>
      </div>
      <div id="manual-modal-host"></div>
    </div>
  `;

  const input = container.querySelector("#quick-text-input");
  const aiBtn = container.querySelector("#quick-ai-btn");
  if (input && state.quickTextDraft) {
    input.value = state.quickTextDraft;
  }
  input?.addEventListener("input", () => {
    callbacks.onQuickTextChange?.(input.value);
  });
  const submitAi = () => {
    const val = (input?.value || "").trim();
    if (val) {
      callbacks.onLogText(val, activeAiSlot);
      input.value = "";
      callbacks.onQuickTextChange?.("");
    }
  };
  aiBtn?.addEventListener("click", submitAi);
  input?.addEventListener("keydown", (ev) => {
    if (ev.key === "Enter") {
      ev.preventDefault();
      submitAi();
    }
  });

  const aiSlotChips = container.querySelectorAll(".ai-slot-chip");
  aiSlotChips.forEach((chip) => {
    chip.addEventListener("click", () => {
      const slot = chip.getAttribute("data-slot") || null;
      activeAiSlot = slot;
      aiSlotChips.forEach((c) => {
        const cSlot = c.getAttribute("data-slot") || null;
        c.classList.toggle("active", cSlot === activeAiSlot);
      });
      callbacks.onSelectAiSlot?.(slot);
    });
  });

  container.querySelector("#open-barcode-btn")?.addEventListener("click", () => {
    callbacks.onOpenBarcode();
  });

  container.querySelector("#open-manual-btn")?.addEventListener("click", () => {
    openManualSearchModal(
      container.querySelector("#manual-modal-host"),
      { language, slots, api: callbacks.api, personId: state.personId },
      callbacks.onLogItem
    );
  });
}

function openManualSearchModal(host, ctx, onLogItem) {
  const { language, slots, api, personId } = ctx;
  let searchQuery = "";
  let searchResults = [];
  let selectedFood = null;
  let selectedQty = 100;
  let selectedUnit = "g";
  let selectedState = "ready_to_eat";
  let chosenSlot = pickDefaultSlotForNow(slots);
  let listScrollTop = 0;

  const closeManualModal = () => {
    host.innerHTML = "";
    host.dispatchEvent(new CustomEvent("manual-modal-closed", { bubbles: true }));
  };

  const selectFoodItem = (food) => {
    selectedFood = food || null;
    const def = getDefaultUnitAndQty(selectedFood);
    selectedQty = def.quantity;
    selectedUnit = def.unit;
    selectedState =
      selectedFood && ["raw", "cooked", "ready_to_eat"].includes(selectedFood.preparation_state)
        ? selectedFood.preparation_state
        : "ready_to_eat";
  };

  const renderApproxText = (qty, unit, food) => {
    if (!food) return "";
    const grams = round1(estimateGramsForFoodUnit(qty, unit, food));
    const kcal = Math.round((Number(food.macros_per_100g?.kcal || 0) * grams) / 100);
    return t(language, "unit_approx_preview", { grams, kcal });
  };

  const renderModal = () => {
    const prevList = host.querySelector("#manual-search-list");
    if (prevList) listScrollTop = prevList.scrollTop;
    const prevQ = host.querySelector("#manual-search-q");
    if (prevQ) searchQuery = prevQ.value;

    const unitOptions = selectedFood
      ? getUnitOptionsForFood(selectedFood, language, selectedUnit)
      : [];
    host.innerHTML = `
      <div class="modal-backdrop">
        <div class="modal-panel">
          <div class="modal-header">
            <span>${escapeHtml(t(language, "manual_modal_title"))}</span>
            <button type="button" class="secondary" id="close-manual-modal">✕</button>
          </div>
          <div class="quick-input-row" style="margin-bottom: 10px;">
            <input type="text" id="manual-search-q" value="${escapeHtml(searchQuery)}" placeholder="${escapeHtml(t(language, "search_foods_placeholder"))}" />
            <button type="button" id="manual-search-go">${escapeHtml(t(language, "search_btn"))}</button>
          </div>
          <div id="manual-search-list" style="max-height: 200px; overflow-y: auto; margin-bottom: 10px;">
            ${searchResults
              .map(
                (f, idx) => `
                <div class="food-list-item">
                  <div>
                    <strong>${escapeHtml(localizedFoodName(f, language))}</strong>
                    ${f.brand ? `<span class="pill">${escapeHtml(f.brand)}</span>` : ""}
                    ${isRecipeItem(f) ? renderRecipeBadge(language) : ""}
                    <div class="meal-item-meta">
                      ${round1(f.macros_per_100g.kcal)} kcal | P ${round1(f.macros_per_100g.protein_g)}g C ${round1(f.macros_per_100g.carbs_g)}g F ${round1(f.macros_per_100g.fat_g)}g (${escapeHtml(t(language, "per_100g"))})
                    </div>
                  </div>
                  <button type="button" class="secondary pick-food-btn" data-idx="${idx}">+</button>
                </div>
              `
              )
              .join("")}
          </div>
          ${
            selectedFood
              ? `
              <div class="meal-card">
                <div class="controls-row" style="font-weight: 600; margin-bottom: 8px;">
                  <span>${escapeHtml(localizedFoodName(selectedFood, language))}</span>
                  ${selectedFood.brand ? `<span class="pill">${escapeHtml(selectedFood.brand)}</span>` : ""}
                  ${isRecipeItem(selectedFood) ? renderRecipeBadge(language) : ""}
                </div>
                <div class="quick-actions" style="margin-bottom: 8px;">
                  ${slots
                    .map(
                      (s) =>
                        `<button type="button" class="chip-btn manual-slot-chip ${chosenSlot === s.name ? "active" : ""}" data-slot="${escapeHtml(s.name)}">${escapeHtml(s.name)}</button>`
                    )
                    .join("")}
                </div>
                <div class="form-grid">
                  <div class="form-field">
                    <label>${escapeHtml(t(language, "state_label"))}</label>
                    <select id="manual-state">
                      <option value="raw" ${selectedState === "raw" ? "selected" : ""}>${escapeHtml(t(language, "state_raw"))}</option>
                      <option value="cooked" ${selectedState === "cooked" ? "selected" : ""}>${escapeHtml(t(language, "state_cooked"))}</option>
                      <option value="ready_to_eat" ${selectedState === "ready_to_eat" ? "selected" : ""}>${escapeHtml(t(language, "state_ready_to_eat"))}</option>
                    </select>
                  </div>
                  <div class="form-field">
                    <label>${escapeHtml(t(language, "quantity_label"))}</label>
                    <input type="number" step="0.5" min="0.1" id="manual-qty" value="${selectedQty}" />
                  </div>
                  <div class="form-field">
                    <label>${escapeHtml(t(language, "unit_label"))}</label>
                    <select id="manual-unit">
                      ${renderUnitSelectOptions(unitOptions, selectedUnit)}
                    </select>
                  </div>
                </div>
                <div id="manual-approx-preview" class="hint-text" style="margin: 4px 0 8px;">
                  ${escapeHtml(renderApproxText(selectedQty, selectedUnit, selectedFood))}
                </div>
                <button type="button" class="success" id="confirm-manual-log">${escapeHtml(t(language, "log_item_btn"))}</button>
              </div>
            `
              : ""
          }
        </div>
      </div>
    `;

    const nextList = host.querySelector("#manual-search-list");
    if (nextList && listScrollTop > 0) {
      nextList.scrollTop = listScrollTop;
    }

    host.querySelector("#close-manual-modal")?.addEventListener("click", closeManualModal);

    const runSearch = async () => {
      const q = (host.querySelector("#manual-search-q")?.value || "").trim();
      if (!q) return;
      searchQuery = q;
      listScrollTop = 0;
      const resp = await api.searchFoods(personId, q, true, { limit: 25, offset: 0 });
      if (!host.isConnected || !host.innerHTML) return;
      searchResults = resp.foods || [];
      selectFoodItem(searchResults[0] || null);
      renderModal();
    };

    host.querySelector("#manual-search-go")?.addEventListener("click", runSearch);
    const qInput = host.querySelector("#manual-search-q");
    qInput?.addEventListener("input", () => {
      searchQuery = qInput.value;
    });
    qInput?.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") {
        ev.preventDefault();
        runSearch();
      }
    });

    host.querySelectorAll(".pick-food-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const idx = Number(btn.getAttribute("data-idx"));
        selectFoodItem(searchResults[idx] || null);
        renderModal();
      });
    });

    const updateManualPreview = () => {
      selectedQty = Number(host.querySelector("#manual-qty")?.value || 0);
      selectedUnit = (host.querySelector("#manual-unit")?.value || "g").trim();
      const prevEl = host.querySelector("#manual-approx-preview");
      if (prevEl && selectedFood) {
        prevEl.textContent = renderApproxText(selectedQty, selectedUnit, selectedFood);
      }
    };
    host.querySelector("#manual-qty")?.addEventListener("input", updateManualPreview);
    host.querySelector("#manual-unit")?.addEventListener("change", updateManualPreview);
    host.querySelector("#manual-state")?.addEventListener("change", (ev) => {
      selectedState = ev.target.value || "ready_to_eat";
    });

    const manualSlotChips = host.querySelectorAll(".manual-slot-chip");
    manualSlotChips.forEach((chip) => {
      chip.addEventListener("click", () => {
        chosenSlot = chip.getAttribute("data-slot") || chosenSlot;
        manualSlotChips.forEach((c) => {
          c.classList.toggle("active", c.getAttribute("data-slot") === chosenSlot);
        });
      });
    });

    host.querySelector("#confirm-manual-log")?.addEventListener("click", async () => {
      if (!selectedFood) return;
      const qty = Number(host.querySelector("#manual-qty")?.value || 100);
      const unit = (host.querySelector("#manual-unit")?.value || "g").trim();
      const state = host.querySelector("#manual-state")?.value || selectedState || "unspecified";
      closeManualModal();
      await onLogItem({
        food_id: selectedFood.food_id,
        name: localizedFoodName(selectedFood, language),
        quantity: qty,
        unit,
        state,
        meal_slot: chosenSlot,
      });
    });
  };

  renderModal();
}
