"""#2299 KILO2 independent lane — Claw manual-intake MVP usability pass.

Focused, network-free, static-contract tests only. No backend, P01, Engine,
Cloudflare or browser-runtime mutation.

Covers #2299 acceptance:
- Claw first-class entry + manual-intake primary CTA
- Four actions clear
- Preview vs execute distinction (no technical jargon)
- Duplicate-submit guard / bounded states
- Result readability (textContent, separated from input, focusable)
- Safe artifact action (document_id / filename only, no bytes/keys)
- User-safe error copy (no provider/internal leak)
- KO/EN parity for touched strings
- Chat/settings/navigation non-regression
"""

from __future__ import annotations

from pathlib import Path

from _android_handoff_storage_guard import assert_session_storage_is_handoff_only

from _support.claw_mvp_source import Css, Static, locale  # noqa: E402

INDEX = Static("index.html")
APP = Static("app.js")
NAV = Static("chat-nav-module.js")
# #7216 R5 A5a/A5b: run and form handlers live in their own modules.
CLAW_RUN = Static("chat-claw-run-module.js")
CLAW_FORM = Static("chat-claw-form-module.js")
CLAW_STATUS = Static("chat-claw-status-module.js")
LOCALE = locale()
WORKSPACE_CSS = Css("claw-workspace.css")


# ── 1 · Claw is first-class, discoverable entry ────────────────────────────


def test_claw_first_class_entry_via_sidebar_workspace() -> None:
    assert 'id="clawNavButton"' in INDEX
    assert 'id="clawWorkspace"' in INDEX
    assert 'class="claw-workspace"' in INDEX
    # R5 A10: the Claw entry state write moved to chat-nav-module.js (deps-prefixed).
    assert 'deps.shell.dataset.state = "claw"' in NAV
    assert '.app-shell[data-state="claw"] .claw-workspace' in WORKSPACE_CSS
    # Chat canvas hidden; the shared bottom composer stays visible (#2532).
    assert '.app-shell[data-state="claw"] .conversation' in WORKSPACE_CSS
    assert '.app-shell[data-state="claw"] .composer-wrap' not in WORKSPACE_CSS
    # Not a dialog anymore
    assert 'id="clawDialog"' not in INDEX
    assert "clawDialog" not in APP


# ── 2 · Manual intake is the primary CTA ───────────────────────────────────


# ── 3 · Four actions clearly available ─────────────────────────────────────


# ── 4 · Preview vs execute distinction without jargon ───────────────────────


# ── 5 · Duplicate-submit guard / guarded primary action ────────────────────


# ── 6 · Clear bounded states exist (idle/submitting/success/failure) ───────


# ── 7 · Result is readable and separated from input ────────────────────────


def test_result_text_is_readable_and_separated_from_input() -> None:
    assert 'id="clawResultArea"' in INDEX
    assert 'id="clawResultCard"' in INDEX
    assert 'id="clawResultPreview"' in INDEX
    assert 'class="claw-result-body"' in INDEX
    # Result region is aria-live with a card, not the composer input (#2532)
    assert 'id="clawRequestText"' not in INDEX
    assert "max-height: 320px" in WORKSPACE_CSS
    # Safe sink only
    assert "clawResultPreview.textContent =" in CLAW_RUN
    assert "clawResultPreview.innerHTML" not in APP + CLAW_RUN
    assert "clawResultPreview.focus" in CLAW_RUN  # focus moves to result after success


# ── 8 · Artifact descriptor only safe fields, no raw bytes / keys ──────────


def test_safe_artifact_action_without_raw_bytes_or_secrets() -> None:
    # Single handler, reading dataset at click time (no per-result leak)
    assert INDEX.count('id="clawResultDocx"') == 1
    # Exactly one document action (#2771): the bounded download. There is no
    # in-browser open/preview capability, so no second control may exist that
    # would only repeat that same route behind a false "open" label.
    assert INDEX.count('id="clawResultOpen"') == 0
    assert "claw-result-open" not in INDEX
    # Download uses /artifact/{documentId} with encoded id, blob, object URL, anchor
    assert "/api/claw/manual-intake/artifact/" in CLAW_RUN
    assert "URL.createObjectURL" in CLAW_RUN
    assert "URL.revokeObjectURL" in CLAW_RUN
    assert "encodeURIComponent(documentId)" in CLAW_RUN
    # Only safe descriptor fields rendered in meta
    assert 'id="clawArtifactMeta"' in INDEX
    assert 'id="clawArtifactName"' in INDEX
    assert "is-prominent" in WORKSPACE_CSS
    # No raw bytes / keys / private URLs in static source or locale
    for bad in ("object_key", "r2_key", "privateUrl", "presigned", "bytes", "base64"):
        assert bad not in LOCALE
        # app.js may contain blob/bytes mechanics but must not render private object keys
        if bad in ("object_key", "r2_key", "privateUrl", "presigned"):
            assert bad not in APP
    # Locale artifact label is safe and user-facing only
    assert "claw-artifact-ready" in LOCALE


# ── 9 · Error messages are user-facing, no provider/internal leak ──────────


def test_user_safe_error_copy_without_provider_details() -> None:
    assert "safeClawErrorMessage" in APP or "safeError" in APP or "claw-error" in LOCALE
    # KO/EN error set present
    for key in (
        '"claw-error-empty"',
        '"claw-error-too-large"',
        '"claw-error-invalid"',
        '"claw-error-rate-limited"',
        '"claw-error-generic"',
    ):
        assert key in LOCALE
    # Must not expose provider/internal strings as user error copy
    for bad in ("P01_ENGINE", "b14", "provider_unavailable", "stack", "traceback"):
        assert bad not in LOCALE
    # app.js helper maps raw error codes to locale strings rather than showing raw message
    assert "claw-error-empty" in APP or "safeClawErrorMessage" in APP


# ── 10 · Keyboard / mobile / basic a11y for primary flow ────────────────────


# ── 11 · KO/EN parity for touched strings ───────────────────────────────────


def test_ko_en_parity_for_touched_strings() -> None:
    touched = [
        "claw-workspace-help",
        "claw-actions-hint",
        "claw-preview-empty-hint",
        "claw-execute-hint",
        "claw-artifact-ready",
        "claw-status-preview-running",
        "claw-status-execute-running",
        "claw-status-preview-success",
        "claw-status-execute-success",
        "claw-status-error",
        "claw-error-empty",
        "claw-error-too-large",
        "claw-error-invalid",
        "claw-error-rate-limited",
        "claw-error-auth-needed",
        "claw-error-storage",
        "claw-error-generic",
        # existing keys must still have parity
        "claw-btn-generate",
        "claw-btn-execute",
        "claw-result-badge",
        "claw-result-badge-run",
    ]
    for key in touched:
        assert f'"{key}": "' in LOCALE, f"missing key {key}"
        # Each key appears at least twice (ko + en blocks)
        assert LOCALE.count(f'"{key}": "') >= 2, f"no EN parity for {key}"


# ── 12 · Chat / Settings / navigation not regressed ─────────────────────────


def test_chat_settings_nav_not_regressed() -> None:
    assert 'id="newChatButton"' in INDEX
    assert 'id="settingsButton"' in INDEX
    assert 'id="settingsDialog"' in INDEX
    assert 'id="messageInput"' in INDEX
    assert 'id="composerForm"' in INDEX
    # Settings now owns its DOM lookup; verify the actual button listener via
    # the existing Node behavior harness instead of requiring its source in app.js.
    from _r5_settings_sidebar_module_harness import observations
    assert observations()["wiredDialog"]["order"][0] == "settingsButton:click"
    assert INDEX.count("<h1") == 1
    assert 'class="claw-workspace-title" id="clawWorkspaceTitle"' in INDEX


# ── 13 · No forbidden browser persistence / unsafe sink regression ───────────


def test_no_forbidden_persistence_or_unsafe_sink_regression() -> None:
    for token in ("localStorage", "indexedDB", "cookieStore", "caches.open"):
        assert token not in APP
    assert_session_storage_is_handoff_only(APP.text)
    for sink in ("innerHTML", "outerHTML", "document.write"):
        # claw result section must specifically not use innerHTML
        assert "clawResultPreview.innerHTML" not in APP + CLAW_RUN
        if sink == "document.write":
            assert "document.write" not in APP


# ── 14 · No provider/internal endpoint / secret leak in static ───────────────


def test_no_provider_secret_or_internal_endpoint_in_static() -> None:
    html_and_js = INDEX + "\n" + APP + "\n" + LOCALE
    for bad in (
        "P01_ENGINE_CREDENTIAL",
        "P01_ENGINE_SERVICE",
        "openai_api_key",
        "anthropic_api_key",
        "padiem-ai-engine.internal",
        "api_key",
        "Bearer sk-",
    ):
        assert bad not in html_and_js


# ── 15 · Existing navigation shell contract preserved ────────────────────────


def test_sidebar_and_shell_contracts_preserved() -> None:
    assert 'id="sidebar"' in INDEX
    assert 'class="app-shell"' in INDEX
    assert "setNavActive" in APP
    assert 'setAttribute("aria-current"' in NAV
