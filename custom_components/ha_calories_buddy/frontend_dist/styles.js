/** Shared Shadow DOM stylesheets matching Home Assistant light/dark themes */

export const CARD_STYLES = `
  *,
  *::before,
  *::after {
    box-sizing: border-box;
  }
  :host {
    display: block;
    width: 100%;
    font-family: var(--paper-font-body1_-_font-family, inherit);
    color: var(--primary-text-color);
    --macro-protein: #42a5f5;
    --macro-carbs: #ffa726;
    --macro-fat: #ab47bc;
    --macro-fiber: #66bb6a;
    --macro-sugars: #ef5350;
    --macro-kcal: var(--primary-color, #03a9f4);
    --cb-protein: var(--macro-protein);
    --cb-carbs: var(--macro-carbs);
    --cb-fat: var(--macro-fat);
    --cb-fiber: var(--macro-fiber);
    --cb-sugars: var(--macro-sugars);
    --cb-kcal: var(--macro-kcal);
  }
  #card-root {
    width: 100%;
  }
  ha-card {
    position: relative;
    background: var(--ha-card-background, var(--card-background-color, #fff));
    border-radius: var(--ha-card-border-radius, 14px);
    border-width: var(--ha-card-border-width, 1px);
    border-style: solid;
    border-color: var(
      --ha-card-border-color,
      var(--divider-color, rgba(127, 127, 127, 0.16))
    );
    box-shadow: var(--ha-card-box-shadow, 0 2px 8px rgba(0, 0, 0, 0.08));
    padding: 16px;
    overflow: hidden;
    container-type: inline-size;
    container-name: cb-card;
  }
  .sr-only {
    position: absolute;
    width: 1px;
    height: 1px;
    padding: 0;
    margin: -1px;
    overflow: hidden;
    clip: rect(0, 0, 0, 0);
    white-space: nowrap;
    border: 0;
  }
  .busy-bar {
    position: absolute;
    top: 0;
    left: 0;
    right: 0;
    height: 3px;
    overflow: hidden;
    opacity: 0;
    pointer-events: none;
    transition: opacity 0.15s ease;
    background: rgba(3, 169, 244, 0.16);
    background: color-mix(in srgb, var(--primary-color, #03a9f4) 18%, transparent);
    z-index: 4;
  }
  .busy-bar.is-busy {
    opacity: 1;
  }
  .busy-bar::after {
    content: "";
    position: absolute;
    top: 0;
    bottom: 0;
    left: -40%;
    width: 40%;
    background: var(--primary-color, #03a9f4);
    animation: cb-busy-slide 1.15s ease-in-out infinite;
  }
  @keyframes cb-busy-slide {
    0% {
      transform: translateX(0);
    }
    100% {
      transform: translateX(350%);
    }
  }
  .spinner {
    display: inline-block;
    width: 16px;
    height: 16px;
    border: 2px solid rgba(127, 127, 127, 0.3);
    border-top-color: var(--primary-color, #03a9f4);
    border-radius: 50%;
    animation: cb-spin 0.8s linear infinite;
    flex-shrink: 0;
  }
  @keyframes cb-spin {
    to {
      transform: rotate(360deg);
    }
  }
  @media (prefers-reduced-motion: reduce) {
    .busy-bar::after,
    .spinner {
      animation: none;
    }
    .busy-bar.is-busy::after {
      left: 0;
      width: 100%;
    }
    .bar-fill,
    button {
      transition: none;
    }
  }
  .bootstrap-loading {
    display: flex;
    align-items: center;
    justify-content: center;
    gap: 10px;
    padding: 28px 12px;
    color: var(--secondary-text-color);
    font-size: 0.9rem;
  }
  .empty-state {
    padding: 16px 12px;
    text-align: center;
    color: var(--secondary-text-color);
    font-size: 0.86rem;
    border: 1px dashed var(--divider-color, rgba(127, 127, 127, 0.28));
    border-radius: 10px;
    margin-bottom: 10px;
  }
  .header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    margin-bottom: 12px;
    flex-wrap: wrap;
  }
  .header-title,
  h2.header-title,
  .header h2 {
    margin: 0;
    font-size: 1.12rem;
    font-weight: 700;
    letter-spacing: -0.01em;
    display: flex;
    align-items: center;
    gap: 8px;
  }
  .header-emblem {
    width: 24px;
    height: 24px;
    border-radius: 7px;
    background: linear-gradient(135deg, #03a9f4, #26a69a);
    color: #fff;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    font-size: 0.85rem;
    flex-shrink: 0;
  }
  .controls-row {
    display: flex;
    align-items: center;
    gap: 7px;
    flex-wrap: wrap;
  }
  .icon-btn {
    background: var(--secondary-background-color, rgba(127, 127, 127, 0.12));
    color: var(--primary-text-color);
    border-radius: 999px;
    width: 32px;
    height: 32px;
    padding: 0;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    font-size: 0.95rem;
  }
  .icon-btn.active {
    background: var(--primary-color, #03a9f4);
    color: var(--text-primary-color, #fff);
  }
  .tabular {
    font-variant-numeric: tabular-nums;
  }
  select,
  input,
  button,
  textarea {
    font-family: inherit;
    font-size: 0.9rem;
  }
  select,
  input[type="text"],
  input[type="number"],
  input[type="date"],
  input[type="time"],
  input[type="search"],
  textarea {
    background: var(--secondary-background-color, rgba(127, 127, 127, 0.08));
    color: var(--primary-text-color);
    border: 1px solid var(--divider-color, rgba(127, 127, 127, 0.25));
    border-radius: 8px;
    padding: 7px 10px;
  }
  select:focus,
  input:focus,
  textarea:focus {
    border-color: var(--primary-color, #03a9f4);
  }
  :focus-visible {
    outline: 2px solid var(--primary-color, #03a9f4);
    outline-offset: 2px;
  }
  select:focus-visible,
  input:focus-visible,
  textarea:focus-visible {
    border-color: var(--primary-color, #03a9f4);
    outline: 2px solid var(--primary-color, #03a9f4);
    outline-offset: 1px;
  }
  button {
    cursor: pointer;
    border: none;
    border-radius: 8px;
    padding: 7px 12px;
    font-weight: 500;
    background: var(--primary-color, #03a9f4);
    color: var(--text-primary-color, #fff);
    transition: opacity 0.15s ease;
  }
  button:hover:not(:disabled) {
    opacity: 0.9;
  }
  button:disabled {
    opacity: 0.45;
    cursor: not-allowed;
  }
  button.secondary {
    background: var(--secondary-background-color, rgba(127, 127, 127, 0.14));
    color: var(--primary-text-color);
  }
  button.success {
    background: #2e7d32;
    color: #fff;
  }
  button.warning {
    background: #c65102;
    color: #fff;
  }
  button.danger {
    background: #c62828;
    color: #fff;
  }
  .active-rest,
  button.active-rest {
    background: rgba(127, 127, 127, 0.2);
    background: color-mix(
      in srgb,
      var(--primary-text-color, #555) 14%,
      var(--secondary-background-color, transparent)
    );
    color: var(--primary-text-color);
    border: 1px solid rgba(127, 127, 127, 0.48);
    border-color: color-mix(in srgb, var(--primary-text-color, #555) 42%, transparent);
    font-weight: 600;
  }
  .chip-btn {
    background: var(--secondary-background-color, rgba(127, 127, 127, 0.12));
    color: var(--primary-text-color);
    border-radius: 999px;
    padding: 4px 10px;
    font-size: 0.78rem;
  }
  .chip-btn.active {
    background: var(--primary-color, #03a9f4);
    color: var(--text-primary-color, #fff);
  }
  .tabs {
    display: flex;
    gap: 4px;
    padding: 4px;
    border-radius: 11px;
    background: var(--secondary-background-color, rgba(127, 127, 127, 0.1));
    margin-bottom: 14px;
    overflow-x: auto;
    scrollbar-width: none;
  }
  .tab-btn {
    flex: 1 0 auto;
    background: transparent;
    color: var(--secondary-text-color);
    padding: 7px 10px;
    border-radius: 8px;
    font-size: 0.84rem;
    font-weight: 600;
    white-space: nowrap;
    text-align: center;
  }
  .tab-btn.active {
    background: var(--ha-card-background, var(--card-background-color, #fff));
    color: var(--primary-text-color);
    border: 1px solid var(--divider-color, rgba(127, 127, 127, 0.22));
    box-shadow: 0 1px 4px rgba(0, 0, 0, 0.14);
  }
  .diary-date-bar {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    padding: 6px 10px;
    border-radius: 10px;
    border: 1px solid var(--divider-color, rgba(127, 127, 127, 0.2));
    background: var(--secondary-background-color, rgba(127, 127, 127, 0.06));
    margin-bottom: 10px;
    flex-wrap: wrap;
  }
  .diary-date-center {
    display: flex;
    align-items: center;
    justify-content: center;
    gap: 8px;
    flex: 1 1 auto;
    min-width: 0;
    flex-wrap: wrap;
  }
  .diary-date-label {
    font-weight: 700;
    font-size: 0.92rem;
    color: var(--primary-text-color);
  }
  .diary-date-input {
    padding: 4px 8px;
    font-size: 0.82rem;
    max-width: 150px;
  }
  .past-day-banner {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    flex-wrap: wrap;
    padding: 7px 10px;
    border-radius: 8px;
    margin-bottom: 10px;
    font-size: 0.82rem;
    background: rgba(255, 152, 0, 0.16);
    background: color-mix(in srgb, var(--warning-color, #ff9800) 16%, transparent);
    border: 1px solid rgba(255, 152, 0, 0.42);
    border-color: color-mix(in srgb, var(--warning-color, #ff9800) 42%, transparent);
    color: var(--primary-text-color);
  }
  .summary-grid {
    display: grid;
    grid-template-columns: 120px 1fr;
    gap: 16px;
    align-items: center;
    margin-bottom: 12px;
  }
  .ring-wrap {
    position: relative;
    width: 116px;
    height: 116px;
    margin: 0 auto;
    display: flex;
    align-items: center;
    justify-content: center;
  }
  .ring-center {
    position: absolute;
    text-align: center;
    line-height: 1.2;
  }
  .ring-kcal {
    font-size: 1.2rem;
    font-weight: 700;
  }
  .ring-sub {
    font-size: 0.72rem;
    color: var(--secondary-text-color);
  }
  .macro-bars {
    display: flex;
    flex-direction: column;
    gap: 7px;
  }
  .macro-row {
    display: flex;
    flex-direction: column;
    gap: 3px;
  }
  .macro-label {
    display: flex;
    justify-content: space-between;
    gap: 6px;
    flex-wrap: wrap;
    font-size: 0.82rem;
  }
  .sugars-subline,
  .macro-subline {
    font-size: 0.74rem;
    color: var(--secondary-text-color);
    line-height: 1.25;
  }
  .bar-track {
    width: 100%;
    height: 8px;
    border-radius: 4px;
    background: var(--secondary-background-color, rgba(127, 127, 127, 0.16));
    overflow: hidden;
  }
  .bar-fill {
    height: 100%;
    border-radius: 4px;
    transition: width 0.25s ease;
  }
  .macro-pie-card {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 14px;
    padding: 10px 12px;
    border-radius: 10px;
    background: var(--secondary-background-color, rgba(127, 127, 127, 0.06));
    margin-bottom: 12px;
    flex-wrap: wrap;
  }
  .macro-pie-left {
    display: flex;
    align-items: center;
    gap: 12px;
  }
  .macro-legend {
    display: grid;
    grid-template-columns: repeat(2, auto);
    gap: 5px 14px;
    font-size: 0.8rem;
  }
  .legend-item {
    display: flex;
    align-items: center;
    gap: 6px;
  }
  .legend-dot {
    width: 9px;
    height: 9px;
    border-radius: 50%;
    flex-shrink: 0;
  }
  .pills {
    display: flex;
    gap: 8px;
    flex-wrap: wrap;
    margin-bottom: 12px;
  }
  .pill {
    display: inline-flex;
    align-items: center;
    gap: 4px;
    font-size: 0.78rem;
    padding: 4px 9px;
    border-radius: 999px;
    background: var(--secondary-background-color, rgba(127, 127, 127, 0.12));
    color: var(--primary-text-color);
  }
  .pill.warn {
    background: rgba(255, 152, 0, 0.18);
    background: color-mix(in srgb, var(--warning-color, #ff9800) 18%, transparent);
    border: 1px solid rgba(255, 152, 0, 0.44);
    border-color: color-mix(in srgb, var(--warning-color, #ff9800) 44%, transparent);
    color: var(--primary-text-color);
  }
  .pill.good {
    background: rgba(76, 175, 80, 0.18);
    background: color-mix(in srgb, var(--success-color, #4caf50) 18%, transparent);
    border: 1px solid rgba(76, 175, 80, 0.42);
    border-color: color-mix(in srgb, var(--success-color, #4caf50) 42%, transparent);
    color: var(--primary-text-color);
  }
  .pill.bad {
    background: rgba(219, 68, 55, 0.18);
    background: color-mix(in srgb, var(--error-color, #db4437) 18%, transparent);
    border: 1px solid rgba(219, 68, 55, 0.42);
    border-color: color-mix(in srgb, var(--error-color, #db4437) 42%, transparent);
    color: var(--primary-text-color);
  }
  .pill.info {
    background: rgba(3, 169, 244, 0.16);
    background: color-mix(in srgb, var(--primary-color, #03a9f4) 16%, transparent);
    border: 1px solid rgba(3, 169, 244, 0.4);
    border-color: color-mix(in srgb, var(--primary-color, #03a9f4) 40%, transparent);
    color: var(--primary-text-color);
  }
  .pill.recipe-pill {
    display: inline-flex;
    align-items: center;
    gap: 4px;
    background: rgba(240, 165, 0, 0.16);
    background: color-mix(in srgb, #f0a500 16%, transparent);
    border: 1px solid rgba(240, 165, 0, 0.48);
    color: var(--primary-text-color);
    font-weight: 600;
  }
  .pill.portion-warn-pill {
    background: rgba(255, 152, 0, 0.18);
    background: color-mix(in srgb, var(--warning-color, #ff9800) 18%, transparent);
    border: 1px solid rgba(255, 152, 0, 0.45);
    border-color: color-mix(in srgb, var(--warning-color, #ff9800) 45%, transparent);
    color: var(--primary-text-color);
    cursor: help;
  }
  .pill.auto-rebalanced-badge {
    background: rgba(3, 169, 244, 0.16);
    background: color-mix(in srgb, var(--primary-color, #03a9f4) 16%, transparent);
    border: 1px solid rgba(3, 169, 244, 0.38);
    border-color: color-mix(in srgb, var(--primary-color, #03a9f4) 38%, transparent);
    color: var(--primary-text-color);
  }
  .remember-portion-chip,
  .remember-portion-row {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    padding: 5px 10px;
    margin-top: 6px;
    border-radius: 999px;
    font-size: 0.78rem;
    background: rgba(3, 169, 244, 0.12);
    background: color-mix(in srgb, var(--primary-color, #03a9f4) 12%, transparent);
    border: 1px solid rgba(3, 169, 244, 0.34);
    border-color: color-mix(in srgb, var(--primary-color, #03a9f4) 34%, transparent);
    color: var(--primary-text-color);
    cursor: pointer;
  }
  .remember-portion-row input[type="checkbox"] {
    margin: 0;
    flex-shrink: 0;
  }
  .moleskine-ico {
    width: 12px;
    height: 12px;
    flex-shrink: 0;
    display: inline-block;
    vertical-align: middle;
    background-repeat: no-repeat;
    background-size: contain;
    background-position: center;
    background-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 16 16'%3E%3Crect x='2.5' y='1.5' width='10.5' height='13' rx='1.8' fill='%234a3525' stroke='%238c6d53' stroke-width='0.9'/%3E%3Cline x1='4.6' y1='1.8' x2='4.6' y2='14.2' stroke='rgba(255,255,255,0.35)' stroke-width='0.8'/%3E%3Cline x1='10.7' y1='1.7' x2='10.7' y2='14.3' stroke='%23f0a500' stroke-width='1.35'/%3E%3Cpath d='M7.5 14v1.8l1-.6 1 .6V14z' fill='%23f0a500'/%3E%3C/svg%3E");
  }
  .recipe-ing-sub {
    font-size: 0.74rem;
    color: var(--secondary-text-color);
    margin-top: 2px;
  }
  .recipe-reassoc-box {
    margin-top: 6px;
    padding: 8px;
    border: 1px dashed var(--divider-color, rgba(127, 127, 127, 0.35));
    border-radius: 8px;
    background: var(--secondary-background-color, rgba(127, 127, 127, 0.04));
  }
  .section-title,
  h3.section-title {
    font-size: 0.92rem;
    font-weight: 600;
    margin: 14px 0 8px;
    color: var(--secondary-text-color);
    text-transform: uppercase;
    letter-spacing: 0.04em;
  }
  .quick-bar {
    display: flex;
    flex-direction: column;
    gap: 8px;
    margin-bottom: 12px;
    padding: 10px;
    border-radius: 10px;
    background: var(--secondary-background-color, rgba(127, 127, 127, 0.06));
  }
  .quick-input-row {
    display: flex;
    gap: 8px;
    flex-wrap: wrap;
    align-items: center;
  }
  .quick-input-row input {
    flex: 1 1 160px;
    min-width: 0;
  }
  .quick-actions {
    display: flex;
    gap: 8px;
    flex-wrap: wrap;
    align-items: center;
  }
  .hint-text {
    font-size: 0.78rem;
    color: var(--secondary-text-color);
  }
  .inline-error {
    color: var(--primary-text-color);
    font-size: 0.8rem;
    font-weight: 500;
    margin-top: 4px;
    padding: 5px 8px;
    border-radius: 6px;
    background: rgba(219, 68, 55, 0.14);
    background: color-mix(in srgb, var(--error-color, #db4437) 14%, transparent);
    border: 1px solid rgba(219, 68, 55, 0.38);
    border-color: color-mix(in srgb, var(--error-color, #db4437) 38%, transparent);
  }
  .info-banner {
    display: flex;
    align-items: center;
    gap: 8px;
    padding: 8px 12px;
    border-radius: 8px;
    background: rgba(3, 169, 244, 0.14);
    background: color-mix(in srgb, var(--primary-color, #03a9f4) 14%, transparent);
    border: 1px solid rgba(3, 169, 244, 0.38);
    border-color: color-mix(in srgb, var(--primary-color, #03a9f4) 38%, transparent);
    color: var(--primary-text-color);
    margin-bottom: 10px;
    font-size: 0.85rem;
  }
  .budget-reached-banner,
  .rebalance-banner {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    flex-wrap: wrap;
    padding: 8px 12px;
    border-radius: 10px;
    margin-bottom: 10px;
    font-size: 0.82rem;
    background: rgba(76, 175, 80, 0.12);
    background: color-mix(in srgb, var(--success-color, #4caf50) 12%, transparent);
    border: 1px solid rgba(76, 175, 80, 0.36);
    border-color: color-mix(in srgb, var(--success-color, #4caf50) 36%, transparent);
    color: var(--primary-text-color);
  }
  .meal-card {
    border: 1px solid var(--divider-color, rgba(127, 127, 127, 0.2));
    border-radius: 10px;
    padding: 10px 12px;
    margin-bottom: 8px;
  }
  .meal-card.pending {
    border-color: var(--warning-color, #ff9800);
    background: rgba(255, 152, 0, 0.08);
    background: color-mix(in srgb, var(--warning-color, #ff9800) 8%, transparent);
  }
  .meal-card.planned {
    border-style: dashed;
    border-color: var(--primary-color, #03a9f4);
    background: rgba(3, 169, 244, 0.06);
    background: color-mix(in srgb, var(--primary-color, #03a9f4) 6%, transparent);
  }
  .meal-card.covered {
    opacity: 0.68;
    border-style: solid;
    border-color: var(--divider-color, rgba(127, 127, 127, 0.3));
    background: var(--secondary-background-color, rgba(127, 127, 127, 0.05));
  }
  .meal-header {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 8px;
    margin-bottom: 6px;
    font-weight: 600;
    font-size: 0.92rem;
    flex-wrap: wrap;
  }
  .slot-inline-select {
    padding: 3px 8px;
    font-size: 0.84rem;
    font-weight: 600;
  }
  .meal-item-row {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 8px;
    padding: 5px 0;
    border-top: 1px dashed var(--divider-color, rgba(127, 127, 127, 0.16));
    font-size: 0.84rem;
    flex-wrap: wrap;
  }
  .meal-item-meta {
    color: var(--secondary-text-color);
    font-size: 0.78rem;
  }
  .meal-actions {
    display: flex;
    gap: 6px;
    margin-top: 8px;
    flex-wrap: wrap;
    align-items: center;
  }
  .day-strip {
    display: flex;
    gap: 6px;
    overflow-x: auto;
    padding-bottom: 6px;
    margin-bottom: 10px;
  }
  .day-pill {
    flex: 0 0 auto;
    min-width: 72px;
    padding: 6px 8px;
    border-radius: 10px;
    border: 1px solid var(--divider-color, rgba(127, 127, 127, 0.25));
    background: transparent;
    color: var(--primary-text-color);
    text-align: center;
    font-size: 0.78rem;
  }
  .day-pill.active {
    background: var(--primary-color, #03a9f4);
    color: var(--text-primary-color, #fff);
    border-color: transparent;
  }
  .pagination-bar {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 8px;
    margin-top: 10px;
    padding-top: 8px;
    border-top: 1px solid var(--divider-color, rgba(127, 127, 127, 0.16));
    flex-wrap: wrap;
    font-size: 0.82rem;
  }
  #modal-host {
    position: relative;
    z-index: 999;
  }
  .modal-backdrop {
    position: fixed;
    inset: 0;
    background: rgba(0, 0, 0, 0.58);
    display: flex;
    align-items: center;
    justify-content: center;
    z-index: 999;
    padding: 16px;
  }
  .modal-panel {
    display: flex;
    flex-direction: column;
    background: var(--ha-card-background, var(--card-background-color, #fff));
    color: var(--primary-text-color);
    border: 1px solid var(--divider-color, rgba(127, 127, 127, 0.24));
    border-radius: 12px;
    padding: 0;
    width: min(540px, 100%);
    max-width: 100%;
    max-height: 90vh;
    max-height: 90dvh;
    overflow: hidden;
    box-shadow: 0 8px 30px rgba(0, 0, 0, 0.35);
  }
  .modal-header {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 8px;
    flex: 0 0 auto;
    padding: 16px 16px 12px;
    margin-bottom: 0;
    border-bottom: 1px solid var(--divider-color, rgba(127, 127, 127, 0.16));
    font-weight: 600;
    font-size: 1.05rem;
  }
  .modal-title {
    margin: 0;
    font-size: 1.05rem;
    font-weight: 600;
  }
  .modal-close-btn {
    background: var(--secondary-background-color, rgba(127, 127, 127, 0.14));
    color: var(--primary-text-color);
    border-radius: 999px;
    width: 32px;
    height: 32px;
    padding: 0;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    flex-shrink: 0;
  }
  .modal-body {
    display: flex;
    flex-direction: column;
    gap: 10px;
    flex: 1 1 auto;
    min-height: 0;
    overflow-y: auto;
    overscroll-behavior: contain;
    padding: 12px 16px;
  }
  .modal-footer {
    display: flex;
    justify-content: flex-end;
    gap: 8px;
    flex-wrap: wrap;
    flex: 0 0 auto;
    padding: 12px 16px 16px;
    margin-top: 0;
    border-top: 1px solid var(--divider-color, rgba(127, 127, 127, 0.16));
  }
  .modal-footer:empty {
    display: none;
  }
  .food-picker {
    display: flex;
    flex-direction: column;
    gap: 8px;
  }
  .food-picker-search-row {
    display: flex;
    gap: 6px;
    flex-wrap: wrap;
    align-items: center;
  }
  .food-picker-search-row input {
    flex: 1 1 160px;
    min-width: 0;
  }
  .food-picker-results {
    display: flex;
    flex-direction: column;
    gap: 4px;
    max-height: 200px;
    overflow-y: auto;
  }
  .food-picker-option {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 8px;
    width: 100%;
    text-align: left;
    padding: 7px 10px;
    border-radius: 8px;
    border: 1px solid var(--divider-color, rgba(127, 127, 127, 0.24));
    background: var(--ha-card-background, var(--card-background-color, #fff));
    color: var(--primary-text-color);
    font-size: 0.82rem;
  }
  .food-picker-option.selected {
    border-color: var(--primary-color, #03a9f4);
    background: rgba(3, 169, 244, 0.1);
    background: color-mix(in srgb, var(--primary-color, #03a9f4) 10%, transparent);
  }
  .food-picker-status {
    display: flex;
    align-items: center;
    gap: 8px;
    font-size: 0.8rem;
    color: var(--secondary-text-color);
    padding: 6px 2px;
  }
  .food-picker-results.is-refining {
    opacity: 0.72;
    transition: opacity 0.15s ease;
  }
  .food-picker-online-status {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    font-size: 0.78rem;
    color: var(--secondary-text-color);
  }
  .food-source-icon {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    font-size: 0.86em;
    line-height: 1;
    opacity: 0.88;
    flex-shrink: 0;
  }
  .food-picker-preview {
    font-size: 0.8rem;
    color: var(--secondary-text-color);
    padding: 6px 8px;
    border-radius: 6px;
    background: var(--secondary-background-color, rgba(127, 127, 127, 0.08));
  }
  .food-picker-actions {
    display: flex;
    gap: 6px;
    flex-wrap: wrap;
    align-items: center;
  }
  .form-grid {
    display: grid;
    grid-template-columns: repeat(2, 1fr);
    gap: 8px;
    margin-bottom: 10px;
  }
  .form-field {
    display: flex;
    flex-direction: column;
    gap: 4px;
    font-size: 0.8rem;
  }
  .form-field.full {
    grid-column: 1 / -1;
  }
  .scanner-viewport {
    position: relative;
    width: 100%;
    border-radius: 10px;
    overflow: hidden;
    background: #000;
    margin-bottom: 8px;
  }
  video.scanner-video {
    display: block;
    width: 100%;
    max-height: 240px;
    border-radius: 8px;
    background: #000;
    object-fit: cover;
  }
  .scanner-reticle {
    position: absolute;
    inset: 20% 10%;
    border: 2px solid rgba(255, 255, 255, 0.85);
    border-radius: 10px;
    box-shadow: 0 0 0 999px rgba(0, 0, 0, 0.35);
    pointer-events: none;
  }
  .scanner-reticle::after {
    content: "";
    position: absolute;
    left: 6%;
    right: 6%;
    top: 50%;
    height: 2px;
    background: rgba(239, 83, 80, 0.85);
  }
  .scanner-controls {
    display: flex;
    gap: 8px;
    flex-wrap: wrap;
    align-items: center;
    margin-bottom: 8px;
  }
  .toast-host {
    position: fixed;
    left: 50%;
    transform: translateX(-50%);
    bottom: calc(16px + env(safe-area-inset-bottom, 0px));
    z-index: 1001;
    pointer-events: none;
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: 8px;
    max-width: min(92vw, 440px);
    width: max-content;
  }
  .toast {
    pointer-events: auto;
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 8px;
    padding: 8px 12px;
    border-radius: 10px;
    background: var(--ha-card-background, var(--card-background-color, #fff));
    border: 1px solid var(--divider-color, rgba(127, 127, 127, 0.24));
    box-shadow: 0 6px 20px rgba(0, 0, 0, 0.24);
    color: var(--primary-text-color);
    margin: 0;
    font-size: 0.86rem;
    max-width: 100%;
  }
  .error-banner {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 8px;
    padding: 8px 12px;
    border-radius: 8px;
    background: rgba(219, 68, 55, 0.16);
    background: color-mix(in srgb, var(--error-color, #db4437) 16%, transparent);
    border: 1px solid rgba(219, 68, 55, 0.42);
    border-color: color-mix(in srgb, var(--error-color, #db4437) 42%, transparent);
    color: var(--primary-text-color);
    margin-bottom: 10px;
    font-size: 0.85rem;
  }
  .error-close-btn {
    background: transparent;
    color: var(--primary-text-color);
    padding: 2px 6px;
    font-size: 0.85rem;
    flex-shrink: 0;
  }
  .food-list-item {
    border: 1px solid var(--divider-color, rgba(127, 127, 127, 0.2));
    border-radius: 8px;
    padding: 8px 10px;
    margin-bottom: 6px;
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 8px;
    flex-wrap: wrap;
  }
  .suggest-banner {
    display: flex;
    justify-content: space-between;
    align-items: center;
    flex-wrap: wrap;
    gap: 8px;
    padding: 8px 12px;
    border-radius: 8px;
    background: rgba(3, 169, 244, 0.12);
    background: color-mix(in srgb, var(--primary-color, #03a9f4) 12%, transparent);
    border: 1px solid rgba(3, 169, 244, 0.32);
    border-color: color-mix(in srgb, var(--primary-color, #03a9f4) 32%, transparent);
    color: var(--primary-text-color);
    margin-bottom: 10px;
    font-size: 0.82rem;
  }
  .course-line {
    margin-top: 3px;
    line-height: 1.45;
  }
  .course-tag {
    display: inline-block;
    font-size: 0.7rem;
    font-weight: 600;
    padding: 1px 6px;
    border-radius: 999px;
    background: var(--secondary-background-color, rgba(127, 127, 127, 0.16));
    color: var(--primary-text-color);
    margin-right: 4px;
  }
  .icon-danger-btn {
    padding: 4px 8px;
    border-radius: 6px;
    background: rgba(219, 68, 55, 0.14);
    background: color-mix(in srgb, var(--error-color, #db4437) 14%, transparent);
    border: 1px solid rgba(219, 68, 55, 0.35);
    border-color: color-mix(in srgb, var(--error-color, #db4437) 35%, transparent);
    color: var(--primary-text-color);
    font-weight: 600;
    font-size: 0.78rem;
  }
  .edit-food-results {
    display: flex;
    flex-direction: column;
    gap: 4px;
    margin-top: 4px;
    max-height: 170px;
    overflow-y: auto;
  }
  .edit-food-option {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 8px;
    width: 100%;
    text-align: left;
    padding: 6px 8px;
    border-radius: 6px;
    border: 1px solid var(--divider-color, rgba(127, 127, 127, 0.25));
    background: var(--ha-card-background, var(--card-background-color, #fff));
    color: var(--primary-text-color);
    font-size: 0.8rem;
  }
  .toast.success-toast {
    background: rgba(76, 175, 80, 0.16);
    background: color-mix(in srgb, var(--success-color, #4caf50) 16%, transparent);
    border: 1px solid rgba(76, 175, 80, 0.42);
    border-color: color-mix(in srgb, var(--success-color, #4caf50) 42%, transparent);
    color: var(--primary-text-color);
  }
  .add-item-box {
    border: 1px dashed var(--divider-color, rgba(127, 127, 127, 0.35));
    border-radius: 8px;
    padding: 8px 10px;
    margin-top: 8px;
    background: rgba(127, 127, 127, 0.04);
  }
  .biometrics-card {
    border: 1px solid var(--divider-color, rgba(127, 127, 127, 0.22));
    border-radius: 10px;
    padding: 10px 12px;
    display: flex;
    flex-direction: column;
    gap: 8px;
  }
  .biometrics-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(110px, 1fr));
    gap: 8px;
  }
  .bio-stat {
    display: flex;
    flex-direction: column;
    gap: 2px;
    font-size: 0.82rem;
  }
  .bio-stat-label {
    font-size: 0.72rem;
    color: var(--secondary-text-color);
  }
  .bio-stat-val {
    font-size: 1rem;
    font-weight: 700;
  }
  .subtab-bar {
    display: flex;
    gap: 6px;
    margin-bottom: 12px;
    padding: 4px;
    border-radius: 10px;
    background: var(--secondary-background-color, rgba(127, 127, 127, 0.1));
  }
  .subtab-btn {
    flex: 1;
    padding: 7px 10px;
    border-radius: 8px;
    background: transparent;
    color: var(--secondary-text-color);
    font-weight: 600;
    font-size: 0.84rem;
    border: none;
  }
  .subtab-btn.active {
    background: var(--ha-card-background, var(--card-background-color, #fff));
    color: var(--primary-text-color);
    box-shadow: 0 1px 3px rgba(0, 0, 0, 0.12);
  }
  .recipe-preview-box {
    margin-top: 10px;
    padding: 8px 10px;
    border-radius: 8px;
    background: rgba(76, 175, 80, 0.12);
    background: color-mix(in srgb, var(--success-color, #4caf50) 12%, transparent);
    border: 1px solid rgba(76, 175, 80, 0.34);
    border-color: color-mix(in srgb, var(--success-color, #4caf50) 34%, transparent);
    color: var(--primary-text-color);
    font-size: 0.82rem;
  }
  .recipe-ing-row {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 6px;
    padding: 5px 0;
    border-top: 1px dashed var(--divider-color, rgba(127, 127, 127, 0.2));
    flex-wrap: wrap;
    font-size: 0.82rem;
  }
  .training-banner {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 10px;
    padding: 12px;
    border-radius: 11px;
    border: 1px solid var(--divider-color, rgba(127, 127, 127, 0.22));
    background: var(--secondary-background-color, rgba(127, 127, 127, 0.06));
    margin-bottom: 12px;
    flex-wrap: wrap;
  }
  .training-banner.is-training {
    border-color: rgba(76, 175, 80, 0.48);
    border-color: color-mix(in srgb, var(--success-color, #4caf50) 48%, transparent);
    background: rgba(76, 175, 80, 0.1);
    background: color-mix(in srgb, var(--success-color, #4caf50) 10%, transparent);
  }
  .aisle-group {
    border: 1px solid var(--divider-color, rgba(127, 127, 127, 0.2));
    border-radius: 10px;
    padding: 8px 12px;
    margin-bottom: 10px;
  }
  .aisle-header {
    display: flex;
    justify-content: space-between;
    align-items: center;
    font-size: 0.82rem;
    font-weight: 700;
    text-transform: uppercase;
    letter-spacing: 0.04em;
    color: var(--secondary-text-color);
    margin-bottom: 6px;
  }
  .shopping-row {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 8px;
    padding: 6px 0;
    border-top: 1px dashed var(--divider-color, rgba(127, 127, 127, 0.16));
    font-size: 0.86rem;
    flex-wrap: wrap;
  }
  .shopping-row.unchecked {
    opacity: 0.52;
    text-decoration: line-through;
  }
  .shopping-row-left {
    display: flex;
    align-items: center;
    gap: 8px;
    flex: 1 1 180px;
    min-width: 0;
  }
  .shopping-row-right {
    display: flex;
    align-items: center;
    gap: 6px;
  }
  .kpi-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
    gap: 8px;
    margin-bottom: 12px;
  }
  .kpi-card {
    border: 1px solid var(--divider-color, rgba(127, 127, 127, 0.2));
    border-radius: 10px;
    padding: 10px 12px;
    background: var(--secondary-background-color, rgba(127, 127, 127, 0.05));
    display: flex;
    flex-direction: column;
    gap: 4px;
  }
  .kpi-label {
    font-size: 0.74rem;
    color: var(--secondary-text-color);
    text-transform: uppercase;
    letter-spacing: 0.03em;
    font-weight: 600;
  }
  .kpi-val {
    font-size: 1.18rem;
    font-weight: 700;
    font-variant-numeric: tabular-nums;
  }
  .kpi-gkg {
    font-size: 0.82rem;
    font-weight: 500;
    color: var(--secondary-text-color);
    margin-left: 4px;
    white-space: nowrap;
  }
  .kpi-sub {
    font-size: 0.76rem;
    color: var(--secondary-text-color);
  }
  .trends-ref-weight {
    font-size: 0.76rem;
    font-weight: 500;
  }
  .chart-card {
    border: 1px solid var(--divider-color, rgba(127, 127, 127, 0.2));
    border-radius: 10px;
    padding: 10px 12px;
    margin-bottom: 10px;
  }
  .chart-header {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 8px;
    margin-bottom: 8px;
    flex-wrap: wrap;
    font-size: 0.88rem;
    font-weight: 600;
  }
  .chart-svg {
    width: 100%;
    height: auto;
    display: block;
    overflow: visible;
  }
  .chart-legend {
    display: flex;
    align-items: center;
    gap: 12px;
    flex-wrap: wrap;
    margin-top: 8px;
    font-size: 0.76rem;
    color: var(--secondary-text-color);
  }
  .chart-legend-item {
    display: inline-flex;
    align-items: center;
    gap: 5px;
  }
  .chart-readout {
    margin-top: 6px;
    padding: 6px 9px;
    border-radius: 8px;
    background: var(--secondary-background-color, rgba(127, 127, 127, 0.08));
    color: var(--primary-text-color);
    font-size: 0.8rem;
    font-variant-numeric: tabular-nums;
    min-height: 28px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    flex-wrap: wrap;
  }
  .chart-hit {
    cursor: pointer;
  }
  .workout-day-strip {
    display: grid;
    grid-template-columns: repeat(7, 1fr);
    gap: 4px;
    margin-bottom: 10px;
  }
  .workout-day-cell {
    border: 1px solid var(--divider-color, rgba(127, 127, 127, 0.22));
    border-radius: 8px;
    padding: 5px 4px;
    text-align: center;
    font-size: 0.72rem;
    background: transparent;
    color: var(--primary-text-color);
  }
  .workout-day-cell.has-workout {
    border-color: rgba(76, 175, 80, 0.55);
    border-color: color-mix(in srgb, var(--success-color, #4caf50) 55%, transparent);
    background: rgba(76, 175, 80, 0.14);
    background: color-mix(in srgb, var(--success-color, #4caf50) 14%, transparent);
    font-weight: 600;
  }
  @container (max-width: 520px) {
    .form-grid {
      grid-template-columns: 1fr;
    }
    .macro-legend {
      grid-template-columns: 1fr;
    }
  }
  @container (max-width: 480px) {
    .summary-grid {
      grid-template-columns: 1fr;
    }
    .header {
      gap: 8px;
    }
    .kpi-grid {
      grid-template-columns: 1fr;
    }
    .diary-date-bar {
      padding: 6px 8px;
    }
    .workout-day-strip {
      gap: 3px;
    }
  }
  @media (max-width: 520px) {
    #modal-host .form-grid {
      grid-template-columns: 1fr;
    }
  }
  @media (max-width: 480px) {
    ha-card {
      padding: 12px;
    }
  }
  @media (pointer: coarse) {
    button,
    .chip-btn,
    .tab-btn,
    .subtab-btn,
    .slot-inline-select,
    .icon-btn,
    .icon-danger-btn,
    .modal-close-btn {
      min-height: 44px;
      min-width: 44px;
    }
    input:not([type="checkbox"]):not([type="radio"]),
    select,
    textarea {
      font-size: 16px;
      min-height: 44px;
    }
    .workout-day-cell {
      min-width: 0;
    }
    .meal-actions,
    .quick-actions,
    .controls-row,
    .scanner-controls {
      gap: 10px;
    }
  }
`;

export const CARD_EDITOR_STYLES = `
  *,
  *::before,
  *::after {
    box-sizing: border-box;
  }
  :host {
    display: block;
    color: var(--primary-text-color);
    font-family: var(--paper-font-body1_-_font-family, inherit);
  }
  .editor-root {
    display: flex;
    flex-direction: column;
    gap: 12px;
    padding: 8px 0;
  }
  .editor-field {
    display: flex;
    flex-direction: column;
    gap: 5px;
  }
  .editor-field label {
    font-size: 0.88rem;
    font-weight: 600;
    color: var(--primary-text-color);
  }
  .editor-field input,
  .editor-field select {
    width: 100%;
    padding: 8px 10px;
    border-radius: 8px;
    border: 1px solid var(--divider-color, rgba(127, 127, 127, 0.35));
    background: var(--secondary-background-color, var(--card-background-color, transparent));
    color: var(--primary-text-color);
    font-family: inherit;
    font-size: 0.92rem;
  }
  .editor-field input:focus-visible,
  .editor-field select:focus-visible {
    border-color: var(--primary-color, #03a9f4);
    outline: 2px solid var(--primary-color, #03a9f4);
    outline-offset: 1px;
  }
  .editor-hint {
    font-size: 0.78rem;
    color: var(--secondary-text-color);
  }
`;
