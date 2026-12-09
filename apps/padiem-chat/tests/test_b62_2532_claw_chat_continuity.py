"""#2532 KILO2 — Claw ↔ Chat visual continuity contracts (static, bounded).

Owner decision: Claw is a special working mode inside Padiem Chat, not a
separate app. These contracts lock the accepted slice:

- CLAW_BOTTOM_COMPOSER_VISIBLE: the shared composer stays visible in
  data-state="claw"; only the chat conversation column yields the canvas.
- CLAW_MESSAGE_INPUT_PRIMARY: #messageInput is the Claw request input;
  the old hero textarea (#clawRequestText) is gone and Enter in the
  composer always routes to the general conversation (#3531); the
  quotation workflow runs only via the manual form's explicit submit.
- The workspace stacks above the fixed glass portrait layer (z-index).
- Contrast regressions from #2114 stay fixed (no stacked opacity, glass
  kicker uses the chat eyebrow ink).
- Typography reuses the chat scale (title/copy/body parity).
"""

from __future__ import annotations

from pathlib import Path

from css_rules import declaration, parse_rules

from _support.claw_continuity import (
    app_source,
    calendar_css,
    claw_form_source,
    claw_run_source,
    claw_status_source,
    panel_layout_css,
    glass_css,
    index_html,
    library_css,
    library_js_source,
    locale_phrases,
    locale_source,
    portrait_css,
    standalone_css,
    workspace_css,
)

INDEX = index_html()
APP = app_source()
# #7216 R5 A5a: Claw 실행 본문은 chat-claw-run-module.js에 있다(핀은 정의 본문 기준).
CLAW_RUN = claw_run_source()
# R5 A5b: the manual form submit/preview handler lives in its own module.
CLAW_FORM = claw_form_source()
CLAW_STATUS = claw_status_source()
WORKSPACE_CSS = workspace_css()
GLASS_CSS = glass_css()
STANDALONE_CSS = standalone_css()
CALENDAR_CSS = calendar_css()
LIBRARY_CSS = library_css()
PORTRAIT_CSS = portrait_css()


# ── CLAW_BOTTOM_COMPOSER_VISIBLE ─────────────────────────────────────────────


def test_claw_bottom_composer_visible() -> None:
    # The composer is no longer hidden by the claw state.
    assert '.app-shell[data-state="claw"] .composer-wrap' not in WORKSPACE_CSS
    # R1: the shared conversation column stays VISIBLE in manual Claw — it is not
    # display:none. Only the generic chat empty-state is replaced.
    conv_rule = WORKSPACE_CSS.split('.app-shell[data-state="claw"] .conversation {', 1)[1].split("}", 1)[0]
    assert "display: block" in conv_rule
    assert "display: none" not in conv_rule
    empty_rule = WORKSPACE_CSS.split('.app-shell[data-state="claw"] .conversation .empty-state {', 1)[1].split("}", 1)[0]
    assert "display: none" in empty_rule
    # The workspace chrome yields to the conversation in manual view...
    manual_rule = WORKSPACE_CSS.split('.claw-workspace[data-view="manual"] {', 1)[1].split("}", 1)[0]
    assert "display: none" in manual_rule
    # ...and only the inbox/automation (non-manual, non-general) subviews
    # hide the conversation (#3531: general keeps the primary surface).
    inbox_rule = WORKSPACE_CSS.split('.claw-workspace:not([data-view="manual"]):not([data-view="general"]) ~ .conversation {', 1)[1].split("}", 1)[0]
    assert "display: none !important" in inbox_rule
    # The intake form now lives inside the composer wrap, above #composerForm.
    wrap = INDEX.split('class="composer-wrap"', 1)[1]
    assert 'class="claw-mode-bar" id="clawManualForm"' in wrap
    assert wrap.index('class="claw-mode-bar"') < wrap.index('class="composer" id="composerForm"')
    # And it is a sibling, never nested inside the chat composer form.
    composer_form = wrap.split('class="composer" id="composerForm"', 1)[1].split("</form>", 1)[0]
    assert "clawManualForm" not in composer_form


# ── CLAW_MESSAGE_INPUT_PRIMARY ───────────────────────────────────────────────


def test_claw_message_input_primary() -> None:
    assert 'id="clawRequestText"' not in INDEX
    assert "clawRequestText" not in APP
    # #3531: composer submit always routes to the general Claw conversation,
    # in every shell state. No claw-state branch may divert the composer into
    # the quotation workflow.
    assert "clawManualForm.requestSubmit()" not in APP
    from _support.claw_general_routing_view import composer_submit_facts
    assert composer_submit_facts()["submits_prompt"]
    assert not composer_submit_facts()["forbidden"]
    # Preview and execute read the composer value; the API contract is unchanged.
    assert (APP + CLAW_STATUS).count('const body = (input.value || "").trim();') == 1
    assert CLAW_FORM.count('const body = (deps.input.value || "").trim();') == 1
    assert 'fetch("/api/claw/manual-intake/preview"' in CLAW_FORM
    assert 'fetch("/api/claw/manual-intake/execute"' in CLAW_RUN
    # Placeholder/limit sync for the claw mode, re-applied on locale change.
    assert 'function syncComposerForClaw' in (APP + CLAW_STATUS)
    assert 'localeOr("claw-request-placeholder"' in (APP + CLAW_STATUS)
    assert "syncComposerForClaw(shell.dataset.state === \"claw\")" in APP


# ── stacking above the fixed portrait layer ──────────────────────────────────


def test_workspace_stacks_above_portrait_layer() -> None:
    block = WORKSPACE_CSS.split('.app-shell[data-state="claw"] .claw-workspace', 1)[1]
    block = block.split("}", 1)[0]
    assert "position: relative" in block
    assert "z-index: 2" in block
    assert 'html[data-theme="padiem-glass"] .claw-workspace' in PORTRAIT_CSS


# ── contrast regression guards ───────────────────────────────────────────────


def test_no_stacked_opacity_on_claw_surfaces() -> None:
    assert "opacity: 0.7" not in WORKSPACE_CSS
    assert "opacity: 0.85" not in WORKSPACE_CSS
    disabled = WORKSPACE_CSS.split(".claw-disabled-control", 1)[1].split("/*", 1)[0]
    assert "opacity" not in disabled


def test_glass_kicker_uses_chat_eyebrow_ink() -> None:
    eyebrow = GLASS_CSS.split("html[data-theme=\"padiem-glass\"] .eyebrow {", 1)[1].split("}", 1)[0]
    # #9566: 유리 머리표 잉크도 다섯 테마 공용 accent-strong(#26587e)을 읽는다.
    assert "var(--accent-strong)" in eyebrow
    # The per-page kicker restatements are gone; one shared rule carries the same
    # ink for every destination, so the brand lines cannot drift apart again.
    assert 'html[data-theme="padiem-glass"] .claw-workspace-kicker' not in GLASS_CSS
    assert 'data-state="calendar"] .calendar-view-kicker' not in CALENDAR_CSS
    unified = STANDALONE_CSS.split(".claw-workspace-kicker) {", 1)[1].split("}", 1)[0]
    for declaration in ("var(--accent-strong)", "font-size: 10px",
                        "font-weight: 600", "letter-spacing: 0.16em"):
        assert declaration in unified, declaration
    # The brand copy carries its own capitalisation now, so the shared rule must
    # not force it back to caps.
    assert "text-transform" not in unified


def test_page_eyebrow_shares_the_hero_vertical_origin() -> None:
    """The brand line must land on the Chat/Claw row at any viewport height.

    #5561: this used to restate the hero's inset as its own `clamp(52px, 7.4vh,
    88px)` copy. A copy tracks one height only, and it was one of five places
    that declared the same origin; the row now reads the shared token, so one
    edit moves Chat, Claw and every page together.
    """
    layout = parse_rules(panel_layout_css())
    assert any(declaration(rule, "padding") == "var(--padiem-six-panel-page-padding)"
               and any(".calendar-view" in sel for sel in rule.selectors) for rule in layout)
    padding = next(value for rule in layout
                   if (value := declaration(rule, "--padiem-six-panel-page-padding")))
    assert "calc(var(--padiem-first-screen-inset) - 7px)" in padding
    assert "clamp(52px, 7.4vh, 88px)" not in padding, "a copied inset drifts from the hero"
    assert "78px" not in padding, "a fixed inset cannot track the height-relative hero inset"
    for key, expected in (("connectors-kicker", "Padiem Connectors"),
                          ("automation-view-kicker", "Padiem Automation")):
        phrases = locale_phrases(key)
        assert phrases["ko"] == expected and phrases["en"] == expected, key
    html = index_html()
    assert ">Padiem Chat</span>" in html
    assert ">Padiem Claw</span>" in html


def test_every_destination_shares_one_glass_eyebrow() -> None:
    """The Chat/Claw landing is the visual authority for all product panels."""
    states = [s for s in ("claw", "connectors", "automation", "meeting", "calendar", "library")
              if f'[data-state="{s}"]' in STANDALONE_CSS]
    assert len(states) == 6, states
    classes = [c for c in ("standalone-view-kicker", "calendar-view-kicker",
                           "library-kicker", "claw-workspace-kicker")
               if c in STANDALONE_CSS.split("One Glass page eyebrow", 1)[1]]
    assert len(classes) == 4, classes
    # Library now carries its own brand rather than borrowing Chat's.
    library_js = library_js_source()
    assert 'copy("Padiem Library", "Padiem Library")' in library_js
    assert 'copy("Padiem Chat", "Padiem Chat")' not in library_js


def test_glass_mode_bar_matches_composer_surface() -> None:
    mode_bar = GLASS_CSS.split('html[data-theme="padiem-glass"] .claw-mode-bar {', 1)[1].split("}", 1)[0]
    assert "rgba(255, 255, 255, .64)" in mode_bar
    assert "backdrop-filter" in mode_bar


# ── typography parity with chat ──────────────────────────────────────────────


def test_typography_reuses_chat_scale() -> None:
    title = WORKSPACE_CSS.split(".claw-workspace-title", 1)[1].split("}", 1)[0]
    assert "clamp(26px, 4vw, 34px)" in title
    assert "font-weight: 770" in title
    assert "letter-spacing: -0.045em" in title
    body = WORKSPACE_CSS.split(".claw-result-body {", 1)[1].split("}", 1)[0]
    assert "font-size: 16px" in body


def test_workspace_reserves_room_for_fixed_composer() -> None:
    layout = WORKSPACE_CSS.split("/* ── Workspace layout", 1)[1]
    # #5014/#5260: the workspace strip reserves the measured composer
    # clearance, with 280px only as its fallback for older runtime values.
    strip = layout.split("}", 1)[0]
    assert "padding: clamp(20px, 5vh, 48px) 0 calc(" in strip
    assert "var(--padiem-composer-clearance, 280px)" in strip
    assert "var(--padiem-visual-keyboard-inset, 0px)" in strip
    assert "padding: clamp(20px, 5vh, 48px) 0 280px" not in strip
    mobile = WORKSPACE_CSS.split("@media (max-width: 920px)", 1)[1]
    assert "padding: 16px 0 260px" in mobile


# ── R2: Claw result surfaces render inside the shared conversation column ─────


def _conversation_inner() -> str:
    return INDEX.split('class="conversation"', 1)[1].split('class="composer-wrap"', 1)[0]


def _workspace_inner() -> str:
    return INDEX.split('id="clawWorkspace"', 1)[1].split('class="conversation"', 1)[0]


def test_claw_surfaces_render_in_conversation_not_workspace() -> None:
    # R2: request echo, result and memory review read as part of the Chat
    # thread — they live between the conversation and composer markers,
    # never inside the workspace canvas again.
    # #9658 (selection B): approved memory moved out of the conversation into
    # Settings as "저장한 메모리"; it must be gone from both surfaces and
    # present inside the settings section instead.
    conv = _conversation_inner()
    ws = _workspace_inner()
    for marker in (
        'id="clawRequestEcho"',
        'id="clawResultArea"',
        'id="clawMemoryReview"',
    ):
        assert marker in conv, marker
        assert marker not in ws, marker
    assert 'id="clawApprovedMemory"' not in conv
    assert 'id="clawApprovedMemory"' not in ws
    settings = INDEX.split('id="savedMemorySettingsSection"', 1)[1]
    assert 'id="clawApprovedMemory"' in settings.split("</section>", 1)[0]


def test_claw_status_lives_in_mode_bar_not_conversation() -> None:
    # The single canonical status region sits in the compact mode bar (composer
    # area), keeping the conversation's polite live region free of a nested one.
    assert 'id="clawStatus"' not in _conversation_inner()
    wrap = INDEX.split('class="composer-wrap"', 1)[1]
    assert 'id="clawStatus"' in wrap


def test_request_echo_is_plain_user_message() -> None:
    # The echo reuses the message primitives (no admin-form framing, no source
    # label — see also #2483 which bans "요청 원문:" / "Source text" in app.js).
    # It must NOT carry the generic .user-message class: the shared gutter QA
    # selects ".user-message" / ".user-message .message-bubble" in strict mode.
    conv = _conversation_inner()
    assert 'class="message claw-request-echo"' in conv
    assert 'class="message user-message claw-request-echo"' not in conv
    assert "요청 원문:" not in conv
    assert "Source text" not in conv


# ── R3: disabled capabilities demote to a collapsed disclosure ────────────────


def test_disabled_controls_disclosure_is_gone() -> None:
    # The five never-wired "coming soon" buttons (two of which falsely claimed
    # Markdown/DOCX downloads were missing) are removed rather than collapsed.
    assert 'class="claw-disabled-controls"' not in INDEX
    assert 'class="claw-disabled-control"' not in INDEX
    assert "준비 중인 기능 5개" not in INDEX
    locale = locale_source()
    for key in (
        "claw-disabled-summary",
        "coming-features-aria",
        "claw-ctrl-md-title",
        "claw-ctrl-md-note",
        "claw-ctrl-docx-title",
        "claw-ctrl-docx-note",
        "claw-ctrl-mem-title",
        "claw-ctrl-mem-note",
        "claw-ctrl-email-title",
        "claw-ctrl-email-note",
        "claw-ctrl-share-title",
        "claw-ctrl-share-note",
    ):
        assert f'"{key}"' not in locale, key


# ── R4: auth-unavailable copy is separated from re-login copy ─────────────────


def test_auth_unavailable_copy_distinct_from_relogin() -> None:
    locale = locale_source()
    # KO + EN parity for the new key.
    assert locale.count('"claw-error-auth-unavailable"') == 2
    assert locale.count('"claw-error-auth-needed"') == 2
    # The unavailable copy must NOT tell the user to sign in again; the re-login
    # copy must.
    unavailable_ko = locale.split('"claw-error-auth-unavailable":', 1)[1].split("\n", 1)[0]
    needed_ko = locale.split('"claw-error-auth-needed":', 1)[1].split("\n", 1)[0]
    assert "다시 로그인" not in unavailable_ko
    assert "다시 로그인" in needed_ko
    # safeClawErrorMessage routes scope/identity failures to the unavailable key
    # and 401 / auth_required to the re-login key — two distinct branches.
    scope_line = next(l for l in CLAW_RUN.splitlines() if "workspace_scope_unavailable" in l)
    assert "claw-error-auth-unavailable" in scope_line
    assert "claw-error-auth-needed" not in scope_line
    auth_line = next(l for l in CLAW_RUN.splitlines() if 'code === "auth_required"' in l)
    assert "claw-error-auth-needed" in auth_line
    assert "claw-error-auth-unavailable" not in auth_line
