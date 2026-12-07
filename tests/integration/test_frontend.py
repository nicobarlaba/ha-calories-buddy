"""Tests for Custom Card frontend assets, static JS integrity, and Lovelace auto-registration."""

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

EXPECTED_FRONTEND_MODULES: tuple[str, ...] = (
    "ha-calories-buddy-card.js",
    "api.js",
    "styles.js",
    "utils.js",
    "i18n/index.js",
    "i18n/en.js",
    "i18n/it.js",
    "components/barcode-decoder.js",
    "components/barcode-scanner.js",
    "components/barcode-worker.js",
    "components/card-editor.js",
    "components/food-picker.js",
    "components/modal.js",
    "components/quick-log-bar.js",
    "controllers/auxiliary-controller.js",
    "controllers/diary-controller.js",
    "controllers/plan-controller.js",
    "controllers/vault-controller.js",
    "views/diary-view.js",
    "views/plan-view.js",
    "views/preferences-view.js",
    "views/recipes-subview.js",
    "views/shopping-view.js",
    "views/trends-view.js",
    "views/vault-view.js",
    "views/workouts-subview.js",
)

_REGEX_PREV_KEYWORDS = frozenset(
    {
        "return",
        "case",
        "throw",
        "in",
        "of",
        "typeof",
        "void",
        "delete",
        "new",
        "yield",
        "await",
        "else",
        "do",
    }
)
_REGEX_PREV_CHARS = frozenset("([{:;,=?&|!^~+-*%<>")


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


def _scan_js_module(source: str, rel_path: str) -> str:
    """Validate JS lexical/bracket/quote/template balance and return comment-stripped source.

    Handles single/double quotes, line/block comments, regex literals, and arbitrarily
    nested `${ ... }` template literal expressions in pure Python.
    """
    n = len(source)
    i = 0
    line = 1
    code_chars: list[str] = []
    bracket_stack: list[tuple[str, int]] = []
    # Each entry records the bracket_stack depth when entering `${ ... }` inside a template.
    template_expr_depths: list[int] = []
    in_template = False
    prev_sig_kind = "start"  # "start" | "punct" | "keyword" | "value"
    prev_sig_val = ""

    def _can_start_regex() -> bool:
        if prev_sig_kind in ("start", "keyword"):
            return True
        if prev_sig_kind == "punct":
            return prev_sig_val in _REGEX_PREV_CHARS
        return False

    while i < n:
        ch = source[i]
        nxt = source[i + 1] if i + 1 < n else ""

        if in_template:
            if ch == "\\":
                assert i + 1 < n, f"{rel_path}:{line}: dangling escape in template literal"
                code_chars.append(ch)
                code_chars.append(source[i + 1])
                if source[i + 1] == "\n":
                    line += 1
                i += 2
                continue
            if ch == "`":
                code_chars.append(ch)
                in_template = False
                prev_sig_kind = "value"
                prev_sig_val = "`"
                i += 1
                continue
            if ch == "$" and nxt == "{":
                code_chars.append("${")
                template_expr_depths.append(len(bracket_stack))
                bracket_stack.append(("${", line))
                in_template = False
                prev_sig_kind = "punct"
                prev_sig_val = "{"
                i += 2
                continue
            if ch == "\n":
                line += 1
            code_chars.append(ch)
            i += 1
            continue

        # Line comment
        if ch == "/" and nxt == "/":
            i += 2
            while i < n and source[i] != "\n":
                i += 1
            continue

        # Block comment
        if ch == "/" and nxt == "*":
            start_line = line
            i += 2
            closed = False
            while i + 1 < n:
                if source[i] == "\n":
                    line += 1
                    code_chars.append("\n")
                if source[i] == "*" and source[i + 1] == "/":
                    i += 2
                    closed = True
                    break
                i += 1
            assert closed, f"{rel_path}:{start_line}: unterminated block comment"
            code_chars.append(" ")
            continue

        # String literals
        if ch in ("'", '"'):
            quote = ch
            start_line = line
            code_chars.append(ch)
            i += 1
            closed = False
            while i < n:
                c = source[i]
                if c == "\\":
                    assert i + 1 < n, f"{rel_path}:{start_line}: dangling escape in string"
                    code_chars.append(c)
                    code_chars.append(source[i + 1])
                    if source[i + 1] == "\n":
                        line += 1
                    i += 2
                    continue
                if c == "\n":
                    raise AssertionError(
                        f"{rel_path}:{start_line}: unescaped newline in {quote} string"
                    )
                code_chars.append(c)
                i += 1
                if c == quote:
                    closed = True
                    break
            assert closed, f"{rel_path}:{start_line}: unterminated {quote} string"
            prev_sig_kind = "value"
            prev_sig_val = quote
            continue

        # Template literal start
        if ch == "`":
            code_chars.append(ch)
            in_template = True
            i += 1
            continue

        # Regex literal vs division operator
        if ch == "/" and _can_start_regex():
            start_line = line
            code_chars.append(ch)
            i += 1
            in_char_class = False
            closed = False
            while i < n:
                c = source[i]
                if c == "\\":
                    assert i + 1 < n, f"{rel_path}:{start_line}: dangling escape in regex"
                    code_chars.append(c)
                    code_chars.append(source[i + 1])
                    i += 2
                    continue
                if c == "\n":
                    raise AssertionError(
                        f"{rel_path}:{start_line}: unterminated regex literal"
                    )
                if c == "[" and not in_char_class:
                    in_char_class = True
                elif c == "]" and in_char_class:
                    in_char_class = False
                elif c == "/" and not in_char_class:
                    code_chars.append(c)
                    i += 1
                    while i < n and source[i].isalpha():
                        code_chars.append(source[i])
                        i += 1
                    closed = True
                    break
                code_chars.append(c)
                i += 1
            assert closed, f"{rel_path}:{start_line}: unterminated regex literal"
            prev_sig_kind = "value"
            prev_sig_val = "/"
            continue

        # Identifiers / keywords
        if ch.isalpha() or ch in ("_", "$"):
            start = i
            while i < n and (source[i].isalnum() or source[i] in ("_", "$")):
                i += 1
            word = source[start:i]
            code_chars.append(word)
            if word in _REGEX_PREV_KEYWORDS:
                prev_sig_kind = "keyword"
            else:
                prev_sig_kind = "value"
            prev_sig_val = word
            continue

        # Numbers
        if ch.isdigit():
            start = i
            while i < n and (source[i].isalnum() or source[i] in (".", "_")):
                i += 1
            num = source[start:i]
            code_chars.append(num)
            prev_sig_kind = "value"
            prev_sig_val = num
            continue

        # Whitespace
        if ch.isspace():
            if ch == "\n":
                line += 1
            code_chars.append(ch)
            i += 1
            continue

        # Brackets & punctuation
        code_chars.append(ch)
        if ch in ("(", "[", "{"):
            bracket_stack.append((ch, line))
            prev_sig_kind = "punct"
            prev_sig_val = ch
        elif ch in (")", "]", "}"):
            assert bracket_stack, f"{rel_path}:{line}: unexpected closing '{ch}'"
            opener, open_line = bracket_stack.pop()
            if ch == "}" and opener == "${":
                assert template_expr_depths, (
                    f"{rel_path}:{line}: template expression stack underflow"
                )
                template_expr_depths.pop()
                in_template = True
                prev_sig_kind = "value"
                prev_sig_val = "}"
            else:
                expected = {"(": ")", "[": "]", "{": "}"}[opener]
                assert ch == expected, (
                    f"{rel_path}:{line}: mismatched '{ch}' for '{opener}' opened at line {open_line}"
                )
                prev_sig_kind = "value" if ch in (")", "]") else "punct"
                prev_sig_val = ch
        else:
            prev_sig_kind = "punct"
            prev_sig_val = ch
        i += 1

    assert not in_template, f"{rel_path}: unterminated template literal at EOF"
    assert not template_expr_depths, f"{rel_path}: unclosed template interpolation at EOF"
    assert not bracket_stack, (
        f"{rel_path}: unclosed brackets at EOF: {bracket_stack}"
    )
    return "".join(code_chars)


def _extract_exports(stripped_source: str) -> set[str]:
    """Extract all exported symbol names from a comment-stripped ES module."""
    exports: set[str] = set()
    for match in re.finditer(
        r"\bexport\s+(?:async\s+)?(?:function|const|let|var|class)\s+([A-Za-z_$][A-Za-z0-9_$]*)",
        stripped_source,
    ):
        exports.add(match.group(1))
    for match in re.finditer(
        r"\bexport\s*\{([^}]*)\}", stripped_source, re.DOTALL
    ):
        for part in match.group(1).split(","):
            item = part.strip()
            if not item:
                continue
            as_match = re.match(
                r"^([A-Za-z_$][A-Za-z0-9_$]*)\s+as\s+([A-Za-z_$][A-Za-z0-9_$]*)$",
                item,
            )
            if as_match:
                exports.add(as_match.group(2))
            else:
                exports.add(item)
    return exports


def _extract_static_import_specifiers(stripped_source: str) -> list[str]:
    """Extract all static ES module import/re-export relative specifiers."""
    specs: list[str] = []
    # `import ... from "..."` and `export ... from "..."`
    for match in re.finditer(
        r"\b(?:import|export)\s+(?:[^;\"'`]*?\s+from\s+)?[\"'](\.[^\"']+)[\"']",
        stripped_source,
        re.DOTALL,
    ):
        specs.append(match.group(1))
    return specs


def _extract_named_static_imports(stripped_source: str) -> list[tuple[list[str], str]]:
    """Return `(imported_symbol_names, module_specifier)` pairs for static named imports."""
    results: list[tuple[list[str], str]] = []
    for match in re.finditer(
        r"\bimport\s*\{([^}]*)\}\s*from\s*[\"'](\.[^\"']+)[\"']",
        stripped_source,
        re.DOTALL,
    ):
        names: list[str] = []
        for raw_part in match.group(1).split(","):
            part = raw_part.strip()
            if not part:
                continue
            as_match = re.match(
                r"^([A-Za-z_$][A-Za-z0-9_$]*)\s+as\s+[A-Za-z_$][A-Za-z0-9_$]*$",
                part,
            )
            names.append(as_match.group(1) if as_match else part)
        results.append((names, match.group(2)))
    return results


def _extract_dynamic_imports(stripped_source: str) -> list[str]:
    """Extract all relative `import("...")` specifiers."""
    return re.findall(
        r"\bimport\s*\(\s*[\"'](\.[^\"']+)[\"']\s*\)",
        stripped_source,
        re.DOTALL,
    )


def _extract_destructured_dynamic_imports(
    stripped_source: str,
) -> list[tuple[list[str], str]]:
    """Return `(destructured_symbol_names, specifier)` pairs for `const { ... } = await import(...)`."""
    results: list[tuple[list[str], str]] = []
    for match in re.finditer(
        r"\b(?:const|let|var)\s*\{([^}]*)\}\s*=\s*await\s+import\s*\(\s*[\"'](\.[^\"']+)[\"']\s*\)",
        stripped_source,
        re.DOTALL,
    ):
        names: list[str] = []
        for raw_part in match.group(1).split(","):
            part = raw_part.strip()
            if not part:
                continue
            alias_match = re.match(r"^([A-Za-z_$][A-Za-z0-9_$]*)\s*:", part)
            names.append(alias_match.group(1) if alias_match else part.split("=")[0].strip())
        results.append((names, match.group(2)))
    return results


def _extract_meta_urls(stripped_source: str) -> list[str]:
    """Extract relative paths from `new URL("...", import.meta.url)`."""
    return re.findall(
        r"\bnew\s+URL\s*\(\s*[\"'](\.[^\"']+)[\"']\s*,\s*import\.meta\.url\s*\)",
        stripped_source,
        re.DOTALL,
    )


def _resolve_module_path(from_file: Path, specifier: str) -> Path:
    """Resolve a relative ES specifier and verify it stays inside FRONTEND_DIR."""
    root = Path(FRONTEND_DIR).resolve()
    target = (from_file.parent / specifier).resolve()
    assert target.is_relative_to(root), (
        f"{from_file.name}: import '{specifier}' escapes frontend_dist"
    )
    assert target.is_file(), (
        f"{from_file.relative_to(root)}: unresolved module path '{specifier}' -> {target}"
    )
    return target


def _load_all_frontend_modules() -> dict[str, tuple[Path, str, str]]:
    """Load, lexically verify, and return `{rel_path: (path, raw, stripped)}` for all JS modules."""
    root = Path(FRONTEND_DIR).resolve()
    modules: dict[str, tuple[Path, str, str]] = {}
    for rel in EXPECTED_FRONTEND_MODULES:
        path = root / rel
        assert path.is_file(), f"Missing frontend module: {path}"
        raw = path.read_text(encoding="utf-8")
        assert len(raw.strip()) > 0, f"Empty frontend module: {rel}"
        stripped = _scan_js_module(raw, rel)
        modules[rel] = (path, raw, stripped)
    return modules


def test_frontend_inventory_and_brand_assets() -> None:
    """Verify exact 26-module frontend inventory, absence of legacy today-view.js, and brand assets."""
    assert VERSION == "0.4.3"
    assert FRONTEND_LEGACY_URL_BASE == "/ha_calories_buddy/frontend"
    assert FRONTEND_URL_BASE == f"/ha_calories_buddy/frontend/{VERSION}"
    assert (
        FRONTEND_CARD_URL
        == f"{FRONTEND_URL_BASE}/{FRONTEND_CARD_FILENAME}?v={VERSION}"
    )
    assert FRONTEND_CARD_URL.endswith("?v=0.4.3")

    root = Path(FRONTEND_DIR).resolve()
    assert not (root / "views/today-view.js").exists(), (
        "Obsolete views/today-view.js must be deleted in Stage 4C"
    )

    discovered = {
        p.relative_to(root).as_posix() for p in root.rglob("*.js") if p.is_file()
    }
    expected = set(EXPECTED_FRONTEND_MODULES)
    assert discovered == expected, (
        f"Frontend JS inventory mismatch: extra={sorted(discovered - expected)} "
        f"missing={sorted(expected - discovered)}"
    )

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


def test_frontend_module_graph_exports_and_syntax() -> None:
    """Verify JS lexical balance, zero console.log, import/URL resolution, and named exports across all modules."""
    modules = _load_all_frontend_modules()
    root = Path(FRONTEND_DIR).resolve()

    exports_by_rel = {
        rel: _extract_exports(stripped) for rel, (_, _, stripped) in modules.items()
    }

    total_meta_urls = 0
    for rel, (path, _raw, stripped) in modules.items():
        assert "console.log(" not in stripped, f"console.log( forbidden in {rel}"

        for spec in _extract_static_import_specifiers(stripped):
            _resolve_module_path(path, spec)

        for spec in _extract_dynamic_imports(stripped):
            _resolve_module_path(path, spec)

        meta_urls = _extract_meta_urls(stripped)
        total_meta_urls += len(meta_urls)
        for spec in meta_urls:
            _resolve_module_path(path, spec)

        for names, spec in _extract_named_static_imports(stripped):
            target_rel = _resolve_module_path(path, spec).relative_to(root).as_posix()
            target_exports = exports_by_rel[target_rel]
            missing = [name for name in names if name not in target_exports]
            assert not missing, (
                f"{rel} imports missing symbol(s) {missing} from {target_rel} "
                f"(available: {sorted(target_exports)})"
            )

        for names, spec in _extract_destructured_dynamic_imports(stripped):
            target_rel = _resolve_module_path(path, spec).relative_to(root).as_posix()
            target_exports = exports_by_rel[target_rel]
            missing = [name for name in names if name not in target_exports]
            assert not missing, (
                f"{rel} dynamically destructures missing symbol(s) {missing} from {target_rel}"
            )

    assert total_meta_urls >= 1, "Expected at least one new URL(..., import.meta.url) worker reference"


def test_frontend_lazy_load_contracts() -> None:
    """Verify eager vs lazy dynamic import boundaries across shell, i18n, and controllers."""
    modules = _load_all_frontend_modules()

    shell_stripped = modules["ha-calories-buddy-card.js"][2]
    shell_static = set(_extract_static_import_specifiers(shell_stripped))
    shell_dynamic = set(_extract_dynamic_imports(shell_stripped))
    assert shell_static == {
        "./api.js",
        "./components/card-editor.js",
        "./controllers/diary-controller.js",
        "./i18n/index.js",
        "./styles.js",
        "./utils.js",
    }, f"Unexpected eager static imports in shell: {sorted(shell_static)}"
    assert {
        "./controllers/plan-controller.js",
        "./controllers/vault-controller.js",
        "./controllers/auxiliary-controller.js",
        "./components/barcode-scanner.js",
    }.issubset(shell_dynamic)

    i18n_stripped = modules["i18n/index.js"][2]
    assert not any(
        spec.endswith(("en.js", "it.js"))
        for spec in _extract_static_import_specifiers(i18n_stripped)
    ), "i18n/index.js must lazy-load en.js and it.js without static imports"
    assert "export function ensureLanguageLoaded" in i18n_stripped
    assert {"./en.js", "./it.js"}.issubset(set(_extract_dynamic_imports(i18n_stripped)))

    for mod_rel in ("controllers/plan-controller.js", "views/plan-view.js"):
        specs = _extract_static_import_specifiers(modules[mod_rel][2])
        assert not any("workouts-subview.js" in s for s in specs), (
            f"{mod_rel} must lazy-load workouts-subview.js"
        )

    for mod_rel in ("controllers/vault-controller.js", "views/vault-view.js"):
        specs = _extract_static_import_specifiers(modules[mod_rel][2])
        assert not any("recipes-subview.js" in s for s in specs), (
            f"{mod_rel} must lazy-load recipes-subview.js"
        )

    aux_specs = _extract_static_import_specifiers(
        modules["controllers/auxiliary-controller.js"][2]
    )
    for lazy_view in ("shopping-view.js", "trends-view.js", "preferences-view.js"):
        assert not any(lazy_view in s for s in aux_specs), (
            f"controllers/auxiliary-controller.js must lazy-load {lazy_view}"
        )


def test_frontend_i18n_parity_and_callsite_keys() -> None:
    """Verify 100% EN/IT key parity, placeholder parity, and static t(..., 'key') resolution."""
    modules = _load_all_frontend_modules()
    en_js = modules["i18n/en.js"][1]
    it_js = modules["i18n/it.js"][1]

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
        key: (
            _extract_placeholders(en_entries[key]),
            _extract_placeholders(it_entries[key]),
        )
        for key in en_keys
        if _extract_placeholders(en_entries[key])
        != _extract_placeholders(it_entries[key])
    }
    assert not placeholder_mismatches, (
        f"i18n placeholder mismatch between en.js and it.js: {placeholder_mismatches}"
    )

    valid_keys = set(en_keys)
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
        "dismiss_error_label",
        "select_person_label",
    ):
        assert key in valid_keys

    # Verify every static literal t(<langExpr>, "<key>") call across ALL frontend modules
    t_call_re = re.compile(
        r"(?<![A-Za-z0-9_.$])t\s*\(\s*[^,()]+(?:\([^()]*\))?\s*,\s*[\"']([a-zA-Z0-9_]+)[\"']",
        re.DOTALL,
    )
    missing_by_file: dict[str, list[str]] = {}
    for rel, (_, _, stripped) in modules.items():
        if rel in ("i18n/en.js", "i18n/it.js"):
            continue
        unknown = sorted(
            {
                key
                for key in t_call_re.findall(stripped)
                if key not in valid_keys
            }
        )
        if unknown:
            missing_by_file[rel] = unknown
    assert not missing_by_file, (
        f"Unknown i18n keys referenced via t(...): {missing_by_file}"
    )


def test_frontend_architecture_a11y_css_and_feature_guards() -> None:
    """Verify persistent shell, host facade, a11y, CSS container/touch, barcode, and unit guards."""
    modules = _load_all_frontend_modules()

    entry_js = modules["ha-calories-buddy-card.js"][2]
    for token in (
        "ha-calories-buddy-card",
        "ha-calories-buddy-card-editor",
        "window.customCards",
        "getGridOptions",
        "getCardSize",
        "adoptedStyleSheets",
        "new CSSStyleSheet()",
        "queueMicrotask",
        "_watchedEntityIds",
        "_isUserEditing",
        "Promise.all",
        'id="card-root"',
        'id="modal-host"',
        'role="tablist"',
        'role="tab"',
        'role="tabpanel"',
        'role="progressbar"',
        'role="alert"',
        'role="status"',
        'aria-selected',
        'aria-controls="view-host"',
    ):
        assert token in entry_js, f"Missing shell token {token!r} in ha-calories-buddy-card.js"

    # #modal-host MUST live outside </ha-card> so container-type: inline-size never traps fixed modals
    assert entry_js.index('id="modal-host"') > entry_js.index("</ha-card>"), (
        "#modal-host must be placed outside </ha-card>"
    )

    # All 23 locked host facade methods
    for facade_method in (
        "getApi:",
        "getPersonId:",
        "getPersons:",
        "getDashboard:",
        "setDashboard:",
        "getLanguage:",
        "getModalHost:",
        "isBusy:",
        "setActiveModal:",
        "withBusy:",
        "showToast:",
        "showUndoToast:",
        "setError:",
        "requestViewRender:",
        "requestShellPatch:",
        "markDirty:",
        "reloadDashboard:",
        "reloadActiveTab:",
        "flushPendingLiveRefresh:",
        "openBarcodeScanner:",
        "nextReqSeq:",
        "isCurrentReq:",
        "navigateTab:",
    ):
        assert facade_method in entry_js, (
            f"Missing host facade method {facade_method!r} in ha-calories-buddy-card.js"
        )

    modal_js = modules["components/modal.js"][2]
    assert 'role="dialog"' in modal_js or ('"role"' in modal_js and '"dialog"' in modal_js)
    assert "aria-modal" in modal_js
    assert "_openModalCount" in modal_js
    assert 'overflow = "hidden"' in modal_js

    assert entry_js.index("</ha-card>") < entry_js.index('id="toast-host"'), (
        "#toast-host must live outside </ha-card> to escape container-type fixed positioning trap"
    )

    styles_js = modules["styles.js"][1]
    for css_token in (
        "container-type: inline-size",
        "@container",
        ":focus-visible",
        "@media (pointer: coarse)",
        ".toast-host",
        "flex-direction: column",
        "90dvh",
        ".food-source-icon",
    ):
        assert css_token in styles_js, f"Missing CSS guard {css_token!r} in styles.js"

    api_js = modules["api.js"][2]
    for api_token in (
        "deleteMealFeedback(",
        '"delete_meal_feedback"',
        "_inflight",
        "overrideFood(",
        '"override_food"',
        "getRecipe(",
        '"get_recipe"',
    ):
        assert api_token in api_js, f"Missing API token {api_token!r} in api.js"

    utils_js = modules["utils.js"][2]
    for util_token in (
        "export function isRecipeItem",
        "export function renderRecipeBadge",
        "export function getUnitOptionsForFood",
        "export function getDefaultUnitAndQty",
        "export function wireTwoTapConfirm",
        "export function hasKnownUnitGrams",
        "export function adaptQuantityForUnitSwitch",
        "export function renderFoodSourceIcon",
        "dataset.armed",
    ):
        assert util_token in utils_js, f"Missing utils token {util_token!r}"
    assert "scodella" not in utils_js.lower()
    other_match = re.search(
        r"CATEGORY_UNIT_DEFAULTS_G\s*=\s*\{.*?other\s*:\s*\{([^}]*)\}",
        utils_js,
        re.DOTALL,
    )
    assert other_match is not None, "CATEGORY_UNIT_DEFAULTS_G.other missing in utils.js"
    assert not re.search(r'["\']?serving["\']?\s*:\s*100\b', other_match.group(1)), (
        "CATEGORY_UNIT_DEFAULTS_G.other must not contain serving: 100"
    )

    for view_rel in (
        "views/preferences-view.js",
        "views/recipes-subview.js",
        "views/workouts-subview.js",
        "views/plan-view.js",
        "views/shopping-view.js",
        "controllers/diary-controller.js",
    ):
        view_js = modules[view_rel][2]
        assert (
            "wireTwoTapConfirm" in view_js
            or "handleTwoTapConfirmClick" in view_js
            or "dataset.armed" in view_js
        ), f"Missing 2-tap confirm in {view_rel}"
        assert "confirm_delete_btn" in view_js, (
            f"Missing confirm_delete_btn i18n key in {view_rel}"
        )

    decoder_js = modules["components/barcode-decoder.js"][2]
    assert "export async function decodeBarcodeFromImageSource" in decoder_js
    assert "export function validateEanCheckDigit" in decoder_js
    assert "BarcodeDetector" in decoder_js
    assert "canvas.width = 0" in decoder_js
    assert "new Worker(" in decoder_js
    assert "barcode-worker.js" in decoder_js
    decode_body = decoder_js[
        decoder_js.index("export async function decodeBarcodeFromImageSource") :
    ]
    assert decode_body.index("detectWithNativeBarcodeDetector") < decode_body.index(
        "extractRgba"
    ), "BarcodeDetector fast-path must run before canvas RGBA extraction"

    scanner_js = modules["components/barcode-scanner.js"][2]
    assert "destroy: closeModal" in scanner_js
    assert "visibilitychange" in scanner_js
    assert "width: { ideal: 1280 }" in scanner_js
    assert "height: { ideal: 720 }" in scanner_js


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


def _extract_html_open_tags(js_source: str, tags: tuple[str, ...]) -> list[str]:
    """Extract HTML start tags from JS template literals without splitting on `=>` inside `${...}`."""
    pattern = re.compile(rf"<(?:{'|'.join(tags)})\b")
    extracted: list[str] = []
    pos = 0
    length = len(js_source)
    while pos < length:
        match = pattern.search(js_source, pos)
        if not match:
            break
        start = match.start()
        i = match.end()
        expr_depth = 0
        quote: str | None = None
        while i < length:
            ch = js_source[i]
            nxt = js_source[i + 1] if i + 1 < length else ""
            if quote:
                if ch == "\\":
                    i += 2
                    continue
                if ch == quote:
                    quote = None
                i += 1
                continue
            if expr_depth > 0:
                if ch in ('"', "'", "`"):
                    quote = ch
                elif ch == "{":
                    expr_depth += 1
                elif ch == "}":
                    expr_depth -= 1
                i += 1
                continue
            if ch == "$" and nxt == "{":
                expr_depth = 1
                i += 2
                continue
            if ch == '"':
                quote = '"'
                i += 1
                continue
            if ch == ">":
                extracted.append(js_source[start : i + 1])
                i += 1
                break
            i += 1
        pos = i
    return extracted


def test_frontend_busy_controls_and_mobile_grid_guards() -> None:
    """Prevent sticky disabled controls after busy renders and mobile Sections overflow."""
    root = Path(FRONTEND_DIR).resolve()

    entry_js = (root / "ha-calories-buddy-card.js").read_text(encoding="utf-8")
    grid_match = re.search(
        r"getGridOptions\s*\(\s*\)\s*\{([^}]*)\}", entry_js, re.DOTALL
    )
    assert grid_match is not None, "getGridOptions() missing in ha-calories-buddy-card.js"
    grid_body = grid_match.group(1)
    assert 'rows: "auto"' in grid_body or "rows: 'auto'" in grid_body, (
        "getGridOptions() must return rows: 'auto' to prevent HA Sections overflow overlap"
    )
    assert not re.search(r"\brows\s*:\s*\d+\b", grid_body), (
        "getGridOptions() must not hardcode a fixed integer rows count"
    )

    patch_busy_match = re.search(
        r"_patchBusy\s*\(\s*\)\s*\{([^}]*)\}", entry_js, re.DOTALL
    )
    assert patch_busy_match is not None, "_patchBusy() missing in ha-calories-buddy-card.js"
    patch_busy_body = patch_busy_match.group(1)
    assert 'this._els.viewHost.querySelectorAll("[data-mutation-btn]")' in patch_busy_body
    assert 'this._els.modalHost.querySelectorAll("[data-mutation-btn]")' in patch_busy_body

    quick_bar_js = (root / "components/quick-log-bar.js").read_text(encoding="utf-8")
    submit_match = re.search(
        r"const submitAi\s*=\s*\(\)\s*=>\s*\{([^}]*)\}", quick_bar_js
    )
    assert submit_match is not None, "submitAi handler missing in quick-log-bar.js"
    assert "callbacks.isBusy" in submit_match.group(1), (
        "submitAi() must read live callbacks.isBusy() rather than captured render-time busy"
    )
    assert "if (destroyed || !llmEnabled || busy)" not in submit_match.group(1)

    for rel in sorted(
        list((root / "views").glob("*.js")) + [root / "components/quick-log-bar.js"]
    ):
        src = rel.read_text(encoding="utf-8")
        for tag in _extract_html_open_tags(src, ("button", "input", "select")):
            if "busy" in tag and '"disabled"' in tag:
                assert "data-mutation-btn" in tag, (
                    f"{rel.relative_to(root)} has busy-disabled control without data-mutation-btn:\n{tag}"
                )

    styles_js = (root / "styles.js").read_text(encoding="utf-8")
    assert re.search(
        r"@media\s*\(max-width:\s*480px\)\s*\{[^}]*ha-card\s*\{[^}]*padding:\s*12px",
        styles_js,
        re.DOTALL,
    ), "Mobile media query must reduce ha-card padding cleanly"
    coarse_idx = styles_js.index("@media (pointer: coarse)")
    coarse_tail = styles_js[coarse_idx:]
    assert re.search(
        r"\.workout-day-cell\s*\{[^}]*min-width:\s*0\s*;", coarse_tail, re.DOTALL
    ), "@media (pointer: coarse) must override min-width: 0 on .workout-day-cell"
    assert re.search(
        r"font-size:\s*16px\s*;\s*min-height:\s*44px", coarse_tail, re.DOTALL
    ), "@media (pointer: coarse) must enforce 16px font / 44px touch targets on inputs"


def test_frontend_vault_search_and_signal_guards() -> None:
    """Prevent undeclared signal ReferenceErrors in views and verify in-place Vault search patching."""
    modules = _load_all_frontend_modules()

    for rel, (_, _, stripped) in sorted(modules.items()):
        if not rel.startswith("views/"):
            continue
        if re.search(r"(?<![.\w$])signal\b", stripped):
            assert re.search(r"\b(?:const|let|var)\s+signal\b", stripped), (
                f"{rel} references bare `signal` without declaring const/let/var signal"
            )

    vault_view_js = modules["views/vault-view.js"][2]
    assert "export function patchVaultFoodsResults" in vault_view_js
    assert 'id="vault-search-status"' in vault_view_js
    assert 'id="vault-pagination-host"' in vault_view_js

    vault_ctrl_js = modules["controllers/vault-controller.js"][2]
    assert "patchVaultFoodsResults" in vault_ctrl_js
    assert re.search(r"\bpatchVaultFoodsResults\s*\(", vault_ctrl_js), (
        "controllers/vault-controller.js must call patchVaultFoodsResults(...)"
    )


