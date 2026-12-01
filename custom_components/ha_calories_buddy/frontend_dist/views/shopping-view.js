/** Shopping View ("The Butler"): Plan-derived editable grocery draft + HA todo.* sync */
import { t } from "../i18n/index.js";
import {
  UNIT_LABEL_KEYS,
  escapeHtml,
  round1,
  shiftIsoDate,
  toLocalIsoDate,
} from "../utils.js";

const AISLE_ORDER = [
  "produce",
  "meat_fish",
  "dairy_eggs",
  "pantry",
  "beverages_snacks",
  "other",
];

const AISLE_ICONS = {
  produce: "🥬",
  meat_fish: "🥩",
  dairy_eggs: "🥛",
  pantry: "🌾",
  beverages_snacks: "☕",
  other: "🧺",
};

const AISLE_LABEL_KEYS = {
  produce: "aisle_produce",
  meat_fish: "aisle_meat_fish",
  dairy_eggs: "aisle_dairy_eggs",
  pantry: "aisle_pantry",
  beverages_snacks: "aisle_beverages_snacks",
  other: "aisle_other",
};

function localizeAisle(aisle, lang) {
  const key = AISLE_LABEL_KEYS[aisle];
  return key ? t(lang, key) : String(aisle || t(lang, "aisle_other"));
}

function localizeDraftStatus(status, lang) {
  if (status === "committed") return t(lang, "shopping_status_committed");
  if (status === "draft") return t(lang, "shopping_status_draft");
  return String(status || t(lang, "shopping_status_draft"));
}

export function localizeShoppingUnit(unit, lang = "en") {
  const raw = String(unit ?? "").trim();
  if (!raw) return t(lang, "unit_pcs");
  const key = UNIT_LABEL_KEYS[raw.toLowerCase()];
  return key ? t(lang, key) : raw;
}

function findRowByItemId(viewHost, itemId) {
  if (!viewHost || !itemId) return null;
  const target = String(itemId);
  const rows = viewHost.querySelectorAll(".shopping-row");
  for (const row of rows) {
    if (row.dataset.itemId === target) return row;
  }
  return null;
}

/**
 * Patch a single shopping item row and summary counters in-place without
 * rebuilding #view-host, preserving scroll position and active form drafts.
 */
export function patchShoppingItemRow(viewHost, item, counts = {}, lang = "en") {
  if (!viewHost || !item) return;

  const row = findRowByItemId(viewHost, item.draft_item_id);
  const rootNode = typeof viewHost.getRootNode === "function" ? viewHost.getRootNode() : null;
  const activeEl = rootNode && "activeElement" in rootNode ? rootNode.activeElement : null;
  const forceInputs = Boolean(counts?.forceInputs);

  if (row) {
    const isChecked = Boolean(item.checked);
    row.classList.toggle("unchecked", !isChecked);

    const chkEl = row.querySelector(".shop-item-check");
    if (chkEl) {
      chkEl.checked = isChecked;
    }

    const qtyEl = row.querySelector(".shop-item-qty");
    if (qtyEl && (forceInputs || qtyEl !== activeEl)) {
      const formattedQty = String(round1(item.quantity));
      qtyEl.value = formattedQty;
      qtyEl.dataset.lastValid = formattedQty;
    }

    const unitEl = row.querySelector(".shop-item-unit");
    if (unitEl && (forceInputs || unitEl !== activeEl)) {
      const formattedUnit = localizeShoppingUnit(item.unit, lang);
      unitEl.value = formattedUnit;
      unitEl.dataset.lastValid = formattedUnit;
    }

    const aisleGroup = row.closest(".aisle-group");
    if (aisleGroup) {
      const aisleChecks = aisleGroup.querySelectorAll(".shop-item-check");
      let aisleChecked = 0;
      for (const box of aisleChecks) {
        if (box.checked) aisleChecked += 1;
      }
      const aisleCountEl = aisleGroup.querySelector("[data-aisle-count]");
      if (aisleCountEl) {
        aisleCountEl.textContent = `${aisleChecked}/${aisleChecks.length}`;
      }
    }
  }

  let checkedCount =
    typeof counts?.checkedCount === "number"
      ? counts.checkedCount
      : typeof counts?.checked_count === "number"
        ? counts.checked_count
        : null;
  let totalCount =
    typeof counts?.totalCount === "number"
      ? counts.totalCount
      : typeof counts?.total_count === "number"
        ? counts.total_count
        : null;

  if (checkedCount === null || totalCount === null) {
    const allChecks = viewHost.querySelectorAll(".shop-item-check");
    let domChecked = 0;
    for (const box of allChecks) {
      if (box.checked) domChecked += 1;
    }
    if (checkedCount === null) checkedCount = domChecked;
    if (totalCount === null) totalCount = allChecks.length;
  }

  const statusPill = viewHost.querySelector("[data-shop-status-pill]");
  if (statusPill) {
    const draftStatus =
      counts?.draftStatus || statusPill.dataset.draftStatus || "draft";
    statusPill.dataset.draftStatus = draftStatus;
    statusPill.classList.toggle("good", draftStatus === "committed");
    statusPill.textContent = `${localizeDraftStatus(draftStatus, lang)} · ${t(
      lang,
      "shopping_checked_summary",
      { checked: checkedCount, total: totalCount }
    )}`;
  }

  const commitBtn = viewHost.querySelector("#shop-commit-btn");
  if (commitBtn) {
    commitBtn.hidden = checkedCount <= 0;
    const countSpan = commitBtn.querySelector("[data-shop-commit-count]");
    if (countSpan) {
      countSpan.textContent = String(checkedCount);
    }
  }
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

export function renderShoppingView(
  container,
  shoppingState,
  dashboard,
  uiState,
  personsCount,
  callbacks = {}
) {
  const lang = uiState?.language || "en";
  const busy = Boolean(uiState?.busy);
  const signal = bindContainerSignal(container, callbacks?.signal);
  const listenerOpts = { signal };

  if (shoppingState?.loading && !shoppingState?.loaded && !shoppingState?.draft) {
    container.innerHTML = `
      <div class="bootstrap-loading" role="status" aria-live="polite">
        <span class="spinner" aria-hidden="true"></span>
        <span>${escapeHtml(t(lang, "loading"))}</span>
      </div>
    `;
    return;
  }

  const todayIso = dashboard?.date || toLocalIsoDate(new Date());
  const startDate = shoppingState?.startDate || todayIso;
  const endDate = shoppingState?.endDate || shiftIsoDate(startDate, 6);
  const includeHousehold = Boolean(shoppingState?.includeHousehold);
  const draft = shoppingState?.draft || null;
  const todoEntity =
    shoppingState?.todoEntity || dashboard?.person?.todo_entity || null;
  const items = draft?.items || [];
  const checkedCount = items.filter((it) => it.checked).length;

  const addDraft = shoppingState?.addDraft || {};
  const addLabelVal = addDraft.label ?? "";
  const addQtyVal = addDraft.quantity ?? "1";
  const addUnitVal = addDraft.unit ?? t(lang, "unit_pcs");
  const addError = shoppingState?.addError || "";

  const grouped = new Map();
  for (const aisle of AISLE_ORDER) grouped.set(aisle, []);
  for (const item of items) {
    const key = AISLE_ORDER.includes(item.aisle) ? item.aisle : "other";
    grouped.get(key).push(item);
  }

  const draftStatus = draft?.status || "draft";

  container.innerHTML = `
    <div class="quick-bar">
      <div class="form-grid" style="margin-bottom: 4px;">
        <div class="form-field">
          <label for="shop-start-date">${escapeHtml(t(lang, "shopping_range_start"))}</label>
          <input type="date" id="shop-start-date" value="${escapeHtml(startDate)}" />
        </div>
        <div class="form-field">
          <label for="shop-end-date">${escapeHtml(t(lang, "shopping_range_end"))}</label>
          <input type="date" id="shop-end-date" value="${escapeHtml(endDate)}" />
        </div>
      </div>
      <div class="controls-row" style="justify-content: space-between;">
        ${
          personsCount > 1
            ? `<label for="shop-merge-household" style="display:flex;align-items:center;gap:6px;font-size:0.84rem;cursor:pointer;">
                 <input type="checkbox" id="shop-merge-household" ${includeHousehold ? "checked" : ""} />
                 <span>${escapeHtml(t(lang, "shopping_merge_household"))}</span>
               </label>`
            : `<span></span>`
        }
        <button type="button" id="shop-generate-btn" data-mutation-btn ${busy ? "disabled" : ""}>🛒 ${escapeHtml(t(lang, "shopping_generate_btn"))}</button>
      </div>
    </div>

    ${
      shoppingState?.lastCommitResult
        ? `<div class="toast success-toast" role="status">
             <span>✅ ${escapeHtml(
               t(lang, "shopping_committed_ok", {
                 added: shoppingState.lastCommitResult.added_count ?? 0,
                 skipped:
                   shoppingState.lastCommitResult.skipped_duplicates_count ?? 0,
               })
             )}</span>
           </div>`
        : ""
    }

    <div class="pills" style="justify-content: space-between; align-items: center;">
      <div class="controls-row">
        ${
          draft
            ? `<span class="pill ${draftStatus === "committed" ? "good" : ""}" data-shop-status-pill data-draft-status="${escapeHtml(draftStatus)}">
                 ${escapeHtml(localizeDraftStatus(draftStatus, lang))} · ${escapeHtml(
                   t(lang, "shopping_checked_summary", {
                     checked: checkedCount,
                     total: items.length,
                   })
                 )}
               </span>`
            : ""
        }
        ${
          todoEntity
            ? `<span class="pill">${escapeHtml(t(lang, "shopping_todo_target", { entity: todoEntity }))}</span>`
            : `<span class="pill warn">${escapeHtml(t(lang, "shopping_todo_not_configured"))}</span>`
        }
      </div>
      ${
        draft && todoEntity
          ? `<button type="button" class="success" id="shop-commit-btn" data-mutation-btn ${checkedCount <= 0 ? "hidden" : ""} ${busy ? "disabled" : ""}>📤 ${escapeHtml(t(lang, "shopping_push_todo_btn"))} (<span data-shop-commit-count class="tabular">${checkedCount}</span>)</button>`
          : ""
      }
    </div>

    <div style="margin-bottom: 12px;">
      <div class="quick-input-row">
        <input type="text" id="shop-add-label" aria-label="${escapeHtml(t(lang, "food_name_label"))}" placeholder="${escapeHtml(t(lang, "shopping_add_placeholder"))}" value="${escapeHtml(addLabelVal)}" />
        <input type="number" step="0.5" min="0.1" id="shop-add-qty" class="tabular" aria-label="${escapeHtml(t(lang, "quantity_label"))}" value="${escapeHtml(String(addQtyVal))}" style="width: 72px; flex: 0 0 auto;" />
        <input type="text" id="shop-add-unit" aria-label="${escapeHtml(t(lang, "unit_label"))}" value="${escapeHtml(addUnitVal)}" style="width: 64px; flex: 0 0 auto;" />
        <button type="button" class="secondary" id="shop-add-item-btn" data-mutation-btn ${busy ? "disabled" : ""}>${escapeHtml(t(lang, "shopping_add_btn"))}</button>
      </div>
      <div id="shop-add-error" class="inline-error" role="alert" ${addError ? "" : "hidden"}>${escapeHtml(addError)}</div>
    </div>

    ${
      !draft || !items.length
        ? `<div class="empty-state">${escapeHtml(t(lang, "shopping_no_draft"))}</div>`
        : AISLE_ORDER.map((aisle) => {
            const list = grouped.get(aisle) || [];
            if (!list.length) return "";
            const icon = AISLE_ICONS[aisle] || "🧺";
            const aisleChecked = list.filter((i) => i.checked).length;
            return `
              <div class="aisle-group" data-aisle="${escapeHtml(aisle)}">
                <div class="aisle-header">
                  <span>${icon} ${escapeHtml(localizeAisle(aisle, lang))}</span>
                  <span class="tabular" data-aisle-count="${escapeHtml(aisle)}">${aisleChecked}/${list.length}</span>
                </div>
                ${list
                  .map((it, rowIdx) => {
                    const chkId = `shop-chk-${aisle}-${rowIdx}`;
                    const displayQty = String(round1(it.quantity));
                    const displayUnit = localizeShoppingUnit(it.unit, lang);
                    const qtyAria = `${it.label} — ${t(lang, "quantity_label")}`;
                    const unitAria = `${it.label} — ${t(lang, "unit_label")}`;
                    const delAria = `${t(lang, "delete_btn")} ${it.label}`;
                    return `
                  <div class="shopping-row ${it.checked ? "" : "unchecked"}" data-item-id="${escapeHtml(it.draft_item_id)}" data-aisle="${escapeHtml(aisle)}">
                    <label class="shopping-row-left" for="${escapeHtml(chkId)}" style="cursor:pointer;">
                      <input type="checkbox" id="${escapeHtml(chkId)}" class="shop-item-check" data-item-id="${escapeHtml(it.draft_item_id)}" ${it.checked ? "checked" : ""} />
                      <span>
                        <strong>${escapeHtml(it.label)}</strong>
                        ${it.brand ? ` <span class="pill">${escapeHtml(it.brand)}</span>` : ""}
                      </span>
                    </label>
                    <div class="shopping-row-right">
                      <input type="number" step="any" min="0.1" class="shop-item-qty tabular" data-item-id="${escapeHtml(it.draft_item_id)}" data-last-valid="${escapeHtml(displayQty)}" aria-label="${escapeHtml(qtyAria)}" value="${escapeHtml(displayQty)}" style="width: 72px; padding: 4px 6px;" />
                      <input type="text" class="shop-item-unit" data-item-id="${escapeHtml(it.draft_item_id)}" data-last-valid="${escapeHtml(displayUnit)}" aria-label="${escapeHtml(unitAria)}" value="${escapeHtml(displayUnit)}" style="width: 60px; padding: 4px 6px;" />
                      <button type="button" class="icon-danger-btn shop-item-del" data-item-id="${escapeHtml(it.draft_item_id)}" data-mutation-btn aria-label="${escapeHtml(delAria)}" title="${escapeHtml(t(lang, "delete_btn"))}">✕</button>
                    </div>
                  </div>
                `;
                  })
                  .join("")}
              </div>
            `;
          }).join("")
    }
  `;

  const setAddError = (message) => {
    const errEl = container.querySelector("#shop-add-error");
    if (errEl) {
      errEl.textContent = message || "";
      errEl.hidden = !message;
    }
  };

  const syncAddDraft = () => {
    const labelEl = container.querySelector("#shop-add-label");
    const qtyEl = container.querySelector("#shop-add-qty");
    const unitEl = container.querySelector("#shop-add-unit");
    callbacks.onUpdateAddDraft?.({
      label: labelEl?.value ?? "",
      quantity: qtyEl?.value ?? "1",
      unit: unitEl?.value ?? t(lang, "unit_pcs"),
    });
  };

  const submitManualAdd = () => {
    const labelEl = container.querySelector("#shop-add-label");
    const qtyEl = container.querySelector("#shop-add-qty");
    const unitEl = container.querySelector("#shop-add-unit");
    const label = (labelEl?.value || "").trim();
    const qty = Number(qtyEl?.value ?? 0);
    const unit = (unitEl?.value || t(lang, "unit_pcs")).trim() || t(lang, "unit_pcs");

    if (!label) {
      setAddError(t(lang, "validation_required"));
      labelEl?.focus();
      return;
    }
    if (!Number.isFinite(qty) || qty <= 0) {
      setAddError(t(lang, "validation_positive_number"));
      qtyEl?.focus();
      return;
    }
    setAddError("");
    callbacks.onAddItem?.({
      draft_id: draft?.draft_id || undefined,
      label,
      quantity: qty,
      unit,
    });
  };

  container.addEventListener(
    "change",
    (ev) => {
      const target = ev.target;
      if (!(target instanceof HTMLElement)) return;

      if (target.id === "shop-start-date") {
        callbacks.onUpdateRange?.(target.value, null);
        return;
      }
      if (target.id === "shop-end-date") {
        callbacks.onUpdateRange?.(null, target.value);
        return;
      }
      if (target.id === "shop-merge-household") {
        callbacks.onToggleHousehold?.(Boolean(target.checked));
        return;
      }

      if (target.classList.contains("shop-item-check")) {
        const id = target.getAttribute("data-item-id");
        if (draft?.draft_id && id) {
          callbacks.onUpdateItem?.(draft.draft_id, id, {
            checked: Boolean(target.checked),
          });
        }
        return;
      }

      if (target.classList.contains("shop-item-qty")) {
        const id = target.getAttribute("data-item-id");
        const val = Number(target.value);
        if (!Number.isFinite(val) || val <= 0) {
          target.value = target.dataset.lastValid || "1";
          return;
        }
        target.dataset.lastValid = String(round1(val));
        if (draft?.draft_id && id) {
          callbacks.onUpdateItem?.(draft.draft_id, id, { quantity: val });
        }
        return;
      }

      if (target.classList.contains("shop-item-unit")) {
        const id = target.getAttribute("data-item-id");
        const val = (target.value || "").trim();
        if (!val) {
          target.value = target.dataset.lastValid || t(lang, "unit_pcs");
          return;
        }
        target.dataset.lastValid = val;
        if (draft?.draft_id && id) {
          callbacks.onUpdateItem?.(draft.draft_id, id, { unit: val });
        }
      }
    },
    listenerOpts
  );

  container.addEventListener(
    "input",
    (ev) => {
      const target = ev.target;
      if (!(target instanceof HTMLElement)) return;
      if (
        target.id === "shop-add-label" ||
        target.id === "shop-add-qty" ||
        target.id === "shop-add-unit"
      ) {
        setAddError("");
        syncAddDraft();
      }
    },
    listenerOpts
  );

  container.addEventListener(
    "click",
    (ev) => {
      const target = ev.target;
      if (!(target instanceof Element)) return;

      const genBtn = target.closest("#shop-generate-btn");
      if (genBtn) {
        const sDate = container.querySelector("#shop-start-date")?.value || startDate;
        const eDate = container.querySelector("#shop-end-date")?.value || endDate;
        const merge = Boolean(container.querySelector("#shop-merge-household")?.checked);
        callbacks.onGenerateDraft?.({
          start_date: sDate,
          end_date: eDate,
          include_household: merge,
        });
        return;
      }

      const commitBtn = target.closest("#shop-commit-btn");
      if (commitBtn) {
        if (draft?.draft_id) {
          callbacks.onCommitDraft?.(draft.draft_id);
        }
        return;
      }

      const addBtn = target.closest("#shop-add-item-btn");
      if (addBtn) {
        submitManualAdd();
        return;
      }

      const delBtn = target.closest(".shop-item-del");
      if (delBtn) {
        const id = delBtn.getAttribute("data-item-id");
        if (draft?.draft_id && id) {
          callbacks.onDeleteItem?.(draft.draft_id, id);
        }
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
      if (
        target.id === "shop-add-label" ||
        target.id === "shop-add-qty" ||
        target.id === "shop-add-unit"
      ) {
        ev.preventDefault();
        submitManualAdd();
      } else if (
        target.classList.contains("shop-item-qty") ||
        target.classList.contains("shop-item-unit")
      ) {
        ev.preventDefault();
        target.blur();
      }
    },
    listenerOpts
  );
}
