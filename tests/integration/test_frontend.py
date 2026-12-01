"""Tests for Custom Card frontend assets and Lovelace auto-registration."""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from homeassistant.components.lovelace.const import LOVELACE_DATA
from homeassistant.core import HomeAssistant

from custom_components.ha_calories_buddy.const import (
    FRONTEND_CARD_FILENAME,
    FRONTEND_CARD_URL,
    FRONTEND_LEGACY_URL_BASE,
    FRONTEND_URL_BASE,
    VERSION,
)
from custom_components.ha_calories_buddy.frontend import (
    FRONTEND_DIR,
    async_register_frontend,
)


def _extract_i18n_keys(source: str) -> list[str]:
    """Extract top-level string dictionary keys from a JS i18n export module."""
    return re.findall(r"^\s{2}([a-zA-Z0-9_]+)\s*:", source, re.MULTILINE)


def _extract_i18n_entries(source: str) -> dict[str, str]:
    """Extract top-level key -> string literal value pairs from a JS i18n module."""
    matches = re.findall(
        r'^\s{2}([a-zA-Z0-9_]+)\s*:\s*"((?:[^"\\]|\\.)*)"\s*,?\s*$',
        source,
        re.MULTILINE,
    )
    return dict(matches)


def _extract_placeholders(text: str) -> list[str]:
    """Extract sorted `{placeholder}` tokens from a localized template string."""
    return sorted(re.findall(r"\{([a-zA-Z0-9_]+)\}", text))


def test_frontend_bundle_files_and_exports_exist() -> None:
    """Verify modular ES frontend files exist with expected custom element hooks and v0.3.1 exports."""
    assert VERSION == "0.3.1"
    assert FRONTEND_LEGACY_URL_BASE == "/ha_calories_buddy/frontend"
    assert FRONTEND_URL_BASE == f"/ha_calories_buddy/frontend/{VERSION}"
    assert (
        FRONTEND_CARD_URL
        == f"{FRONTEND_URL_BASE}/{FRONTEND_CARD_FILENAME}?v={VERSION}"
    )
    assert FRONTEND_CARD_URL.endswith("?v=0.3.1")
    expected_files = [
        "ha-calories-buddy-card.js",
        "api.js",
        "styles.js",
        "utils.js",
        "i18n/index.js",
        "i18n/en.js",
        "i18n/it.js",
        "components/quick-log-bar.js",
        "components/barcode-decoder.js",
        "components/barcode-scanner.js",
        "views/today-view.js",
        "views/plan-view.js",
        "views/shopping-view.js",
        "views/workouts-subview.js",
        "views/trends-view.js",
        "views/vault-view.js",
        "views/recipes-subview.js",
        "views/preferences-view.js",
    ]
    for rel in expected_files:
        path = Path(FRONTEND_DIR) / rel
        assert path.is_file(), f"Missing frontend module: {path}"
        content = path.read_text(encoding="utf-8")
        assert len(content.strip()) > 0

    brand_dir = Path(FRONTEND_DIR).parent / "brand"
    for png in (
        "icon.png",
        "icon@2x.png",
        "logo.png",
        "logo@2x.png",
        "dark_logo.png",
        "dark_logo@2x.png",
    ):
        png_path = brand_dir / png
        assert png_path.is_file(), f"Missing brand asset: {png_path}"
        assert png_path.stat().st_size > 100

    entry_js = (Path(FRONTEND_DIR) / "ha-calories-buddy-card.js").read_text(
        encoding="utf-8"
    )
    assert "ha-calories-buddy-card" in entry_js
    assert "ha-calories-buddy-card-editor" in entry_js
    assert "window.customCards" in entry_js
    assert "adoptedStyleSheets" in entry_js
    assert "new CSSStyleSheet()" in entry_js
    assert "queueMicrotask" in entry_js
    assert "_watchedEntityIds" in entry_js
    assert "_isUserEditing" in entry_js
    assert 'id="card-root"' in entry_js
    assert 'id="barcode-modal-host"' in entry_js

    api_js = (Path(FRONTEND_DIR) / "api.js").read_text(encoding="utf-8")
    assert "deleteMealFeedback(" in api_js
    assert '"delete_meal_feedback"' in api_js
    assert "_inflight" in api_js
    assert "overrideFood(" in api_js
    assert '"override_food"' in api_js
    assert "getRecipe(" in api_js
    assert '"get_recipe"' in api_js

    scanner_js = (Path(FRONTEND_DIR) / "components/barcode-scanner.js").read_text(
        encoding="utf-8"
    )
    assert "destroy: closeModal" in scanner_js
    assert "visibilitychange" in scanner_js
    assert "width: { ideal: 1280 }" in scanner_js
    assert "height: { ideal: 720 }" in scanner_js

    decoder_js = (Path(FRONTEND_DIR) / "components/barcode-decoder.js").read_text(
        encoding="utf-8"
    )
    assert "export async function decodeBarcodeFromImageSource" in decoder_js
    assert "export function validateEanCheckDigit" in decoder_js

    utils_js = (Path(FRONTEND_DIR) / "utils.js").read_text(encoding="utf-8")
    assert "export function isRecipeItem" in utils_js
    assert "export function renderRecipeBadge" in utils_js
    assert "export function getUnitOptionsForFood" in utils_js
    assert "export function getDefaultUnitAndQty" in utils_js
    assert "export function wireTwoTapConfirm" in utils_js
    assert "dataset.armed" in utils_js
    assert "scodella" not in utils_js

    for view_rel in (
        "views/preferences-view.js",
        "views/recipes-subview.js",
        "views/workouts-subview.js",
        "views/plan-view.js",
    ):
        view_js = (Path(FRONTEND_DIR) / view_rel).read_text(encoding="utf-8")
        assert (
            "wireTwoTapConfirm" in view_js or "dataset.armed" in view_js
        ), f"Missing 2-tap confirm in {view_rel}"
        assert "confirm_delete_btn" in view_js, f"Missing confirm i18n key in {view_rel}"

    i18n_index_js = (Path(FRONTEND_DIR) / "i18n/index.js").read_text(encoding="utf-8")
    assert not re.search(
        r"^\s*import\b.*(?:en|it)\.js", i18n_index_js, re.MULTILINE
    ), "i18n/index.js must lazy-load en.js and it.js without static imports"
    assert "export function ensureLanguageLoaded" in i18n_index_js
    assert 'import("./en.js")' in i18n_index_js
    assert 'import("./it.js")' in i18n_index_js

    en_js = (Path(FRONTEND_DIR) / "i18n/en.js").read_text(encoding="utf-8")
    it_js = (Path(FRONTEND_DIR) / "i18n/it.js").read_text(encoding="utf-8")
    en_keys = _extract_i18n_keys(en_js)
    it_keys = _extract_i18n_keys(it_js)
    assert len(en_keys) == len(set(en_keys)), "Duplicate keys found in i18n/en.js"
    assert len(it_keys) == len(set(it_keys)), "Duplicate keys found in i18n/it.js"
    assert set(en_keys) == set(it_keys), (
        f"i18n key mismatch: only_en={set(en_keys) - set(it_keys)} "
        f"only_it={set(it_keys) - set(en_keys)}"
    )
    en_entries = _extract_i18n_entries(en_js)
    it_entries = _extract_i18n_entries(it_js)
    assert set(en_entries) == set(en_keys), "Failed to parse all i18n/en.js entries"
    assert set(it_entries) == set(it_keys), "Failed to parse all i18n/it.js entries"
    placeholder_mismatches = {
        key: (_extract_placeholders(en_entries[key]), _extract_placeholders(it_entries[key]))
        for key in en_keys
        if _extract_placeholders(en_entries[key]) != _extract_placeholders(it_entries[key])
    }
    assert not placeholder_mismatches, (
        f"i18n placeholder mismatch between en.js and it.js: {placeholder_mismatches}"
    )
    for key in (
        "tab_diary",
        "training_source_activity",
        "warn_estimated_portion",
        "of_which_sugars",
        "remember_portion_label",
        "unit_bottle",
        "unit_pint",
        "trends_14d",
        "recipe_reassociate_btn",
        "confirm_delete_btn",
        "feedback_saved_toast",
        "feedback_deleted_toast",
    ):
        assert key in en_keys and key in it_keys


async def test_async_register_frontend_registers_static_and_lovelace_resource(
    hass: HomeAssistant,
) -> None:
    """Verify versioned/legacy static paths and Lovelace resource creation & migration."""
    mock_http = MagicMock()
    mock_http.async_register_static_paths = AsyncMock()
    hass.http = mock_http  # type: ignore[assignment]

    mock_resources = MagicMock()
    mock_resources.async_get_info = AsyncMock(return_value={"resources": 0})
    mock_resources.async_items = MagicMock(return_value=[])
    mock_resources.async_create_item = AsyncMock()
    mock_resources.async_update_item = AsyncMock()

    hass.data[LOVELACE_DATA] = SimpleNamespace(resources=mock_resources)  # type: ignore[assignment]

    await async_register_frontend(hass)

    mock_http.async_register_static_paths.assert_awaited_once()
    static_configs = mock_http.async_register_static_paths.await_args.args[0]
    by_url = {cfg.url_path: cfg for cfg in static_configs}
    assert set(by_url) == {FRONTEND_URL_BASE, FRONTEND_LEGACY_URL_BASE}
    assert by_url[FRONTEND_URL_BASE].path == str(FRONTEND_DIR)
    assert by_url[FRONTEND_URL_BASE].cache_headers is True
    assert by_url[FRONTEND_LEGACY_URL_BASE].path == str(FRONTEND_DIR)
    assert by_url[FRONTEND_LEGACY_URL_BASE].cache_headers is False

    mock_resources.async_create_item.assert_awaited_once_with(
        {"res_type": "module", "url": FRONTEND_CARD_URL}
    )

    # Idempotent if exact version already registered
    mock_resources.async_items = MagicMock(
        return_value=[{"id": "res_1", "url": FRONTEND_CARD_URL}]
    )
    await async_register_frontend(hass)
    assert mock_resources.async_create_item.await_count == 1
    assert mock_resources.async_update_item.await_count == 0

    # Migrates legacy unversioned resource URL to versioned FRONTEND_CARD_URL
    mock_resources.async_items = MagicMock(
        return_value=[
            {
                "id": "res_legacy",
                "url": "/ha_calories_buddy/frontend/ha-calories-buddy-card.js?v=0.3.0",
            }
        ]
    )
    await async_register_frontend(hass)
    mock_resources.async_update_item.assert_awaited_once_with(
        "res_legacy",
        {"res_type": "module", "url": FRONTEND_CARD_URL},
    )

    # Also migrates prior versioned resource URL to current FRONTEND_CARD_URL
    mock_resources.async_update_item.reset_mock()
    mock_resources.async_items = MagicMock(
        return_value=[
            {
                "id": "res_old_ver",
                "url": "/ha_calories_buddy/frontend/0.3.0/ha-calories-buddy-card.js?v=0.3.0",
            }
        ]
    )
    await async_register_frontend(hass)
    mock_resources.async_update_item.assert_awaited_once_with(
        "res_old_ver",
        {"res_type": "module", "url": FRONTEND_CARD_URL},
    )
