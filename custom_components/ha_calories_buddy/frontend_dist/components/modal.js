/** Accessible Shadow-DOM-aware modal dialog primitive */
import { t } from "../i18n/index.js";

const FOCUSABLE_SELECTOR = [
  "a[href]",
  "area[href]",
  "button:not([disabled])",
  'input:not([disabled]):not([type="hidden"])',
  "select:not([disabled])",
  "textarea:not([disabled])",
  "summary",
  "iframe",
  "[contenteditable]:not([contenteditable='false'])",
  "[tabindex]:not([tabindex='-1'])",
].join(", ");

let _modalIdSeq = 0;
const _activeModalByHost = new WeakMap();
let _openModalCount = 0;
let _prevBodyOverflow = "";

/**
 * Resolve the deepest active element across nested open Shadow DOM trees.
 * Prefers the provided root (e.g. the card's ShadowRoot) before falling back to document.
 */
function getDeepActiveElement(root, doc = document) {
  let active =
    (root && "activeElement" in root ? root.activeElement : null) ||
    doc?.activeElement ||
    null;
  const seen = new Set();
  while (active && active.shadowRoot && active.shadowRoot.activeElement) {
    if (seen.has(active)) break;
    seen.add(active);
    active = active.shadowRoot.activeElement;
  }
  return active;
}

/** Check whether a node resides inside container, traversing Shadow DOM boundaries. */
function isNodeInside(node, container) {
  if (!node || !container) return false;
  let cur = node;
  while (cur) {
    if (cur === container) return true;
    if (cur.parentNode) {
      cur = cur.parentNode;
    } else if (cur.host) {
      cur = cur.host;
    } else {
      return false;
    }
  }
  return false;
}

/** Check whether an element and its ancestors up to boundaryEl are visible and interactive. */
function isElementVisible(el, boundaryEl) {
  if (!el || el.nodeType !== 1 || el.hidden) return false;
  const win = el.ownerDocument?.defaultView || window;
  let cur = el;
  while (cur) {
    if (cur.nodeType === 1) {
      if (cur.hidden || cur.hasAttribute("inert")) return false;
      const style = win.getComputedStyle(cur);
      if (
        style.display === "none" ||
        style.visibility === "hidden" ||
        style.visibility === "collapse"
      ) {
        return false;
      }
    }
    if (cur === boundaryEl) break;
    cur = cur.parentNode || cur.host || null;
  }
  return true;
}

/** Collect visible, enabled focusable elements in DOM order, including nested Shadow DOMs. */
function collectFocusableElements(root, out = []) {
  if (!root || !root.children) return out;
  const win = root.ownerDocument?.defaultView || window;
  for (const el of root.children) {
    if (el.hidden || el.hasAttribute("inert")) continue;
    const style = win.getComputedStyle(el);
    if (style.display === "none") continue;

    const isHiddenVis =
      style.visibility === "hidden" || style.visibility === "collapse";
    if (
      !isHiddenVis &&
      el.matches?.(FOCUSABLE_SELECTOR) &&
      !("disabled" in el && el.disabled) &&
      !el.matches?.(":disabled") &&
      el.tabIndex >= 0
    ) {
      out.push(el);
    }

    if (el.tagName === "DETAILS" && !el.open) {
      const summary = Array.from(el.children).find(
        (child) => child.tagName === "SUMMARY"
      );
      if (summary) {
        collectFocusableElements({ children: [summary], ownerDocument: el.ownerDocument }, out);
      }
      continue;
    }

    if (el.shadowRoot) {
      collectFocusableElements(el.shadowRoot, out);
    }
    if (el.children.length > 0) {
      collectFocusableElements(el, out);
    }
  }
  return out;
}

/** Safely focus an element without throwing in detached or non-focusable contexts. */
function safeFocus(el, { requireConnected = true, preventScroll = false } = {}) {
  if (!el || typeof el.focus !== "function") return false;
  if (requireConnected && !el.isConnected) return false;
  try {
    if (preventScroll) {
      el.focus({ preventScroll: true });
    } else {
      el.focus();
    }
    return true;
  } catch {
    try {
      el.focus();
      return true;
    } catch {
      return false;
    }
  }
}

/**
 * Mount an accessible modal dialog inside `host` (typically `#modal-host` outside `<ha-card>`).
 *
 * @param {HTMLElement|ShadowRoot|null} host
 * @param {object} [opts]
 * @param {string} [opts.title=""]
 * @param {string} [opts.ariaLabel=""]
 * @param {string} [opts.language="en"]
 * @param {string|null} [opts.initialFocusSelector=null]
 * @param {Function|null} [opts.onClose=null]
 * @param {boolean} [opts.closeOnBackdrop=true]
 * @param {string} [opts.panelClass=""]
 * @returns {{ backdropEl: HTMLElement|null, panelEl: HTMLElement|null, bodyEl: HTMLElement|null, footerEl: HTMLElement|null, setTitle: (nextTitle: string) => void, close: () => void, isOpen: () => boolean }}
 */
export function openAccessibleModal(host, opts = {}) {
  if (!host) {
    return {
      backdropEl: null,
      panelEl: null,
      bodyEl: null,
      footerEl: null,
      setTitle: () => {},
      close: () => {},
      isOpen: () => false,
    };
  }

  const {
    title = "",
    ariaLabel = "",
    language = "en",
    initialFocusSelector = null,
    onClose = null,
    closeOnBackdrop = true,
    panelClass = "",
  } = opts || {};

  const doc = host.ownerDocument || document;
  const rootNode = typeof host.getRootNode === "function" ? host.getRootNode() : doc;

  // Capture trigger element across Shadow DOM before closing any prior modal or mounting.
  let triggerEl = getDeepActiveElement(rootNode, doc);

  const previousModal = _activeModalByHost.get(host);
  if (previousModal) {
    if (
      triggerEl &&
      previousModal.backdropEl &&
      isNodeInside(triggerEl, previousModal.backdropEl) &&
      previousModal.triggerEl
    ) {
      triggerEl = previousModal.triggerEl;
    }
    previousModal.closeInternal({ restoreFocus: false });
  }

  const titleId = `cb-modal-title-${++_modalIdSeq}`;
  const closeLabel = t(language, "close_btn");

  const backdropEl = doc.createElement("div");
  backdropEl.className = "modal-backdrop";

  const panelEl = doc.createElement("div");
  panelEl.className = "modal-panel";
  if (panelClass && typeof panelClass === "string") {
    for (const token of panelClass.trim().split(/\s+/)) {
      if (token) panelEl.classList.add(token);
    }
  }
  panelEl.setAttribute("role", "dialog");
  panelEl.setAttribute("aria-modal", "true");
  panelEl.setAttribute("tabindex", "-1");

  const headerEl = doc.createElement("div");
  headerEl.className = "modal-header";

  const titleEl = doc.createElement("h2");
  titleEl.className = "modal-title";
  titleEl.id = titleId;

  const closeBtnEl = doc.createElement("button");
  closeBtnEl.type = "button";
  closeBtnEl.className = "modal-close-btn";
  closeBtnEl.setAttribute("aria-label", closeLabel);
  closeBtnEl.setAttribute("title", closeLabel);
  const closeGlyph = doc.createElement("span");
  closeGlyph.setAttribute("aria-hidden", "true");
  closeGlyph.textContent = "✕";
  closeBtnEl.appendChild(closeGlyph);

  headerEl.appendChild(titleEl);
  headerEl.appendChild(closeBtnEl);

  const bodyEl = doc.createElement("div");
  bodyEl.className = "modal-body";

  const footerEl = doc.createElement("div");
  footerEl.className = "modal-footer";

  panelEl.appendChild(headerEl);
  panelEl.appendChild(bodyEl);
  panelEl.appendChild(footerEl);
  backdropEl.appendChild(panelEl);

  const setTitle = (nextTitle) => {
    const text =
      nextTitle === null || nextTitle === undefined ? "" : String(nextTitle).trim();
    titleEl.textContent = text;
    if (text) {
      panelEl.setAttribute("aria-labelledby", titleId);
      panelEl.removeAttribute("aria-label");
    } else {
      panelEl.removeAttribute("aria-labelledby");
      const fallbackLabel = String(ariaLabel || "").trim();
      if (fallbackLabel) {
        panelEl.setAttribute("aria-label", fallbackLabel);
      } else {
        panelEl.removeAttribute("aria-label");
      }
    }
  };

  setTitle(title);

  const wasHostConnected = Boolean(host.isConnected ?? host.host?.isConnected);
  if (_openModalCount === 0 && doc?.body) {
    _prevBodyOverflow = doc.body.style.overflow || "";
    doc.body.style.overflow = "hidden";
  }
  _openModalCount += 1;
  host.appendChild(backdropEl);

  let closed = false;
  const controller = new AbortController();
  const { signal } = controller;
  const handledKeyEvents = new WeakSet();

  const isOpen = () => {
    if (closed) return false;
    if (backdropEl.parentNode !== host) return false;
    if (wasHostConnected && !backdropEl.isConnected) return false;
    return true;
  };

  const closeInternal = ({ restoreFocus = true } = {}) => {
    if (closed) return;
    closed = true;

    const currentEntry = _activeModalByHost.get(host);
    if (currentEntry && currentEntry.backdropEl === backdropEl) {
      _activeModalByHost.delete(host);
    }

    controller.abort();

    if (backdropEl.parentNode) {
      backdropEl.remove();
    }

    _openModalCount = Math.max(0, _openModalCount - 1);
    if (_openModalCount === 0 && doc?.body) {
      doc.body.style.overflow = _prevBodyOverflow;
      _prevBodyOverflow = "";
    }

    if (restoreFocus && triggerEl && triggerEl.isConnected) {
      safeFocus(triggerEl, { requireConnected: true, preventScroll: true });
    }

    if (typeof onClose === "function") {
      onClose();
    }
  };

  const close = () => closeInternal({ restoreFocus: true });

  _activeModalByHost.set(host, {
    backdropEl,
    triggerEl,
    closeInternal,
  });

  const handleKeydown = (ev) => {
    if (handledKeyEvents.has(ev)) return;
    handledKeyEvents.add(ev);

    if (!isOpen()) {
      closeInternal({ restoreFocus: false });
      return;
    }

    if (ev.key === "Escape") {
      if (ev.defaultPrevented) return;
      ev.preventDefault();
      ev.stopPropagation();
      close();
      return;
    }

    if (ev.key !== "Tab" || ev.defaultPrevented) return;

    const focusables = collectFocusableElements(panelEl);
    if (focusables.length === 0) {
      ev.preventDefault();
      safeFocus(panelEl, { requireConnected: false });
      return;
    }

    const active = getDeepActiveElement(rootNode, doc);
    const first = focusables[0];
    const last = focusables[focusables.length - 1];
    const inside = isNodeInside(active, panelEl);

    if (ev.shiftKey) {
      const beforeFirst =
        inside &&
        active &&
        active !== panelEl &&
        active.getRootNode?.() === first.getRootNode?.() &&
        Boolean(
          first.compareDocumentPosition(active) & Node.DOCUMENT_POSITION_PRECEDING
        );
      if (!inside || active === panelEl || active === first || beforeFirst) {
        ev.preventDefault();
        safeFocus(last, { requireConnected: false });
      }
      return;
    }

    const afterLast =
      inside &&
      active &&
      active !== panelEl &&
      active.getRootNode?.() === last.getRootNode?.() &&
      Boolean(
        last.compareDocumentPosition(active) & Node.DOCUMENT_POSITION_FOLLOWING
      );
    if (!inside || active === panelEl || active === last || afterLast) {
      ev.preventDefault();
      safeFocus(first, { requireConnected: false });
    }
  };

  // Catch keyboard events inside Shadow DOM before they bubble out to HA listeners,
  // and on document as a fallback if focus sits outside the modal.
  backdropEl.addEventListener("keydown", handleKeydown, { signal });
  doc.addEventListener("keydown", handleKeydown, { signal });

  closeBtnEl.addEventListener("click", () => close(), { signal });

  if (closeOnBackdrop !== false) {
    let pointerDownInsidePanel = false;
    backdropEl.addEventListener(
      "pointerdown",
      (ev) => {
        pointerDownInsidePanel = ev.target !== backdropEl;
      },
      { signal }
    );
    backdropEl.addEventListener(
      "click",
      (ev) => {
        const startedInside = pointerDownInsidePanel;
        pointerDownInsidePanel = false;
        if (!startedInside && ev.target === backdropEl) {
          close();
        }
      },
      { signal }
    );
  }

  const applyInitialFocus = () => {
    if (!isOpen()) return;
    if (initialFocusSelector && typeof initialFocusSelector === "string") {
      try {
        const preferred = panelEl.querySelector(initialFocusSelector);
        if (
          preferred &&
          isElementVisible(preferred, panelEl) &&
          !("disabled" in preferred && preferred.disabled) &&
          !preferred.matches?.(":disabled") &&
          (preferred.matches?.(FOCUSABLE_SELECTOR) || preferred.hasAttribute("tabindex")) &&
          safeFocus(preferred, { requireConnected: false })
        ) {
          return;
        }
      } catch {
        // Ignore invalid CSS selectors and fall back to body/close focus.
      }
    }

    const bodyFocusables = collectFocusableElements(bodyEl);
    if (bodyFocusables.length > 0 && safeFocus(bodyFocusables[0], { requireConnected: false })) {
      return;
    }

    if (
      isElementVisible(closeBtnEl, panelEl) &&
      !closeBtnEl.disabled &&
      safeFocus(closeBtnEl, { requireConnected: false })
    ) {
      return;
    }

    safeFocus(panelEl, { requireConnected: false });
  };

  // Move focus into the dialog synchronously so keyboard focus leaves the trigger immediately,
  // then refine focus in a microtask after the caller finishes populating bodyEl/footerEl.
  safeFocus(panelEl, { requireConnected: false });
  queueMicrotask(() => {
    if (!isOpen()) return;
    const currentActive = getDeepActiveElement(rootNode, doc);
    if (currentActive && currentActive !== panelEl && isNodeInside(currentActive, panelEl)) {
      return;
    }
    applyInitialFocus();
  });

  return {
    backdropEl,
    panelEl,
    bodyEl,
    footerEl,
    setTitle,
    close,
    isOpen,
  };
}
