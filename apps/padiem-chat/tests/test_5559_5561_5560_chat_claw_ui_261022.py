"""#5559, #5561 and #5560 in one change: the Chat/Claw common UI.

Three owner decisions land in the same surface, so they are verified together:

* #5559 — one status surface for Chat and Claw. The card is rendered from the
  first moment of a turn, it names the real state, it opens on request, and
  the duplicate waiting surfaces (the meta badge, the composer notice, the
  waiting dots, the second answer listen button) are gone.
* #5561 — the composer has ONE primary action slot: the voice waveform for an
  empty composer, the send arrow once there is text. The M1 microphone stays a
  separate control.
* #5560 — the standalone sidebar rows (admin hub, conversation export,
  sign-out) moved into the existing Settings screen. The profile is the
  one-step Settings entry and Padiem Home stays in the sidebar.

The static contracts run everywhere. The browser contracts use Playwright and
skip when it is not installed.
"""

from __future__ import annotations

import http.server
import json
import re
import secrets
import threading
from pathlib import Path

import pytest

from _r5_auth_module_harness import observations
from css_rules import declaration, find_rules_with_selector, parse_rules

from app.orchestration_stream import ProgressFrameBuilder

try:  # pragma: no cover - environment dependent
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover - environment dependent
    sync_playwright = None

requires_browser = pytest.mark.skipif(
    sync_playwright is None, reason="playwright is not installed in this environment"
)

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "static"


from _support.claw_static import locale_source, sheet  # noqa: E402


class Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC))

    def log_message(self, *args):
        pass


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True


@pytest.fixture(scope="module")
def server():
    web = None
    # Chromium blocks a small set of well-known ports. The OS ephemeral range
    # on this machine includes those ports, so reserve a high unprivileged port
    # explicitly to keep the browser contract tests independent of that draw.
    for _ in range(64):
        port = 49152 + secrets.randbelow(16384)
        try:
            web = Server(("127.0.0.1", port), Handler)
            break
        except OSError:
            continue
    if web is None:
        raise OSError("no safe ephemeral test port was available")
    with web:
        thread = threading.Thread(target=web.serve_forever, daemon=True)
        thread.start()
        yield f"http://127.0.0.1:{web.server_address[1]}/index.html"
        web.shutdown()


@pytest.fixture(scope="module")
def browser():
    if sync_playwright is None:
        pytest.skip("playwright is not installed in this environment")
    with sync_playwright() as pw:
        instance = pw.chromium.launch(headless=True)
        yield instance


# ── #5559 one status surface ───────────────────────────────────────────────


def test_the_status_card_is_the_one_status_surface() -> None:
    """The card renderer is shared, and a plain turn gets the card too."""
    lifecycle = sheet("message-lifecycle.js")
    assert "function renderTaskCard(article, view, handlers = {})" in lifecycle
    assert "function renderTaskStatus(article, handlers = {})" in lifecycle
    # One renderer, one component: Chat and Claw do not fork the card.
    assert lifecycle.count('section.className = "capability-kit"') == 1
    assert 'section.dataset.orchestrationUi = "kit"' in lifecycle
    # A plain turn has no orchestration events and still gets the card.
    assert "if (!model.valid) {" in lifecycle
    assert "renderTaskStatus(article, handlers);" in lifecycle
    # The card is rendered from the first moment of the turn, not after it.
    stream = sheet("chat-streaming-module.js")
    assert "window.PadiemChatLifecycle?.renderTaskStatus?.(article);" in stream
    assert "window.PadiemChatLifecycle?.recordTaskEvent?.(article, \"request_sent\");" in stream


def test_the_meta_badge_does_not_repeat_the_card_status() -> None:
    """The badge stays in the DOM (the auth projection reads it) but hidden.

    The card owns the live status of a running turn. The badge keeps the
    terminal outcome, so the two never show the same thing at once.
    """
    lifecycle = sheet("message-lifecycle.js")
    assert "marker.hidden = Boolean(statusCardElement(article)) && cardShowsLiveStatus(article);" in lifecycle
    assert 'article.querySelector(\'[data-orchestration-ui="kit"]\')' in lifecycle
    assert 'return lifecycle === states.STREAMING || lifecycle === states.WAITING_APPROVAL;' in lifecycle
    # The plain lane keeps its outcome in the badge, so the card does not
    # repeat it.
    assert "terminalLine: false," in lifecycle


def test_the_duplicate_waiting_surfaces_are_gone() -> None:
    """The waiting state is the card. Nothing else says it again."""
    polish = sheet("interaction-polish.js")
    assert "요청을 준비하고 있습니다." not in polish
    assert 'if (next === phases.PREPARING) return "";' in polish
    # The composer notice stays hidden when its phase has no copy.
    assert "statusNode.hidden = next === phases.IDLE || !message;" in polish
    # The waiting dots are not drawn any more. The marker element stays,
    # because the sources and export flows read it.
    module = sheet("chat-history-module.js")
    typing_block = module[module.index("function renderTyping(article)"):]
    typing_block = typing_block[: typing_block.index("\n  }")]
    assert 'typing.className = "typing";' in typing_block
    assert "document.createElement(\"i\")" not in typing_block
    assert 'typing.setAttribute("aria-hidden", "true");' in typing_block
    editorial = sheet("padiem-editorial.css")
    assert ".typing:empty {" in editorial


def test_the_answer_carries_one_playback_control() -> None:
    """The answer action row keeps the listen control; the meta row loses it."""
    voice_answer = sheet("voice-answer-ui.js")
    assert "voice-answer-listen" not in voice_answer
    assert "meta.appendChild(b)" not in voice_answer
    outputs = sheet("outputs.js")
    assert '"answer-action answer-listen"' in outputs
    # The single control stops the M3 auto-speech instead of starting a
    # second reading of the same answer.
    assert 'article.dataset.ttsSpeaking === "true"' in outputs
    assert "window.PadiemVoiceAnswer?.stop?.();" in outputs


def test_no_stage_is_invented() -> None:
    """Only a real event or a real lifecycle state produces a label."""
    lifecycle = sheet("message-lifecycle.js")
    for forbidden in ("생각 중", "thinking", "정리 중", "progressbar"):
        assert forbidden not in lifecycle, forbidden
    # Every status label is a closed catalogue entry.
    assert 'preparing: Object.freeze({ state: "active"' in lifecycle
    assert 'generating: Object.freeze({ state: "active"' in lifecycle
    assert 'searching: Object.freeze({ state: "active"' in lifecycle
    # #6783 removed the manual search controls: the evidence renderer only
    # renders the server-selected evidence and never sets a stage of its own.
    sources = sheet("search-sources.js")
    assert "setTaskHint" not in sources
    assert "recordTaskEvent" not in sources
    # The web-search step is recorded only when the completed answer carries
    # the real server tool and its evidence.
    stream = sheet("chat-streaming-module.js")
    assert 'if (Array.isArray(data.evidence) && data.evidence.length) {' in stream
    assert 'if (data.tool && data.tool.id === "web_search") {' in stream
    assert 'window.PadiemChatLifecycle?.recordTaskEvent?.(article, "web_search");' in stream
    assert stream.index(
        'if (Array.isArray(data.evidence) && data.evidence.length) {'
    ) < stream.index('if (data.tool && data.tool.id === "web_search") {')


# ── #4816 / Owner 2026-10-31: two persistent icons (A안) ───────────────────


def test_the_voice_waveform_is_its_own_control_beside_the_microphone() -> None:
    """The waveform no longer borrows the send slot — #4816 reopened on exactly that.

    The retired #5561 shape hid the waveform whenever the composer held text,
    which is the behaviour the Owner reported on 2026-10-23 and replaced with
    "마이크·파형·전송·첨부 4개 버튼이 항상 따로 보인다".
    """
    menu = sheet("voice-ui-menu.js")
    # A real, separate control exists and is mounted into the composer row.
    assert 'waveform.id = "voiceWaveformButton"' in menu
    assert "actions.insertBefore(waveform," in menu
    # The send slot keeps one face for good.
    assert 'send.dataset.primaryAction = "send";' in menu
    assert 'voice ? "voice" : "send"' not in menu
    assert "isVoicePrimaryAction" not in menu
    # The microphone stays its own control (unchanged by this decision).
    assert 'const MIC_BUTTON_ID = "voiceMicButton";' in sheet("voice-composer.js")
    assert 'button.id = MIC_BUTTON_ID;' in sheet("voice-composer.js")


def test_the_faces_move_by_attribute_not_by_an_invisible_property() -> None:
    """The slot's faces are <svg>, which has no `hidden` IDL property.

    `arrow.hidden = true` on an SVGElement writes a plain JS expando: it is
    readable back in the same script, it satisfies a test that reads the same
    property, and it changes nothing the browser draws. That is how an empty
    signed-in composer kept showing the send arrow while every check passed.
    The content attribute the stylesheet keys on is what has to move.

    This survives the 2026-10-31 decision unchanged: the arrow is shown by
    removing the attribute and the waveform SVG still sitting inside the send
    button is pinned hidden by setting it, so stale markup cannot bring the
    swap back.
    """
    menu = sheet("voice-ui-menu.js")
    assert ".hidden = " not in menu.split("function setFaceHidden")[1][:400]
    assert 'face.setAttribute("hidden", "");' in menu
    assert "face.removeAttribute(\"hidden\");" in menu
    assert 'setFaceHidden(send.querySelector(".send-arrow-icon"), false);' in menu
    assert 'setFaceHidden(send.querySelector(".send-waveform-icon"), true);' in menu
    # A real click targets the icon inside the control, so containment decides,
    # not identity; the picker's own opener is now the waveform button.
    assert "waveform.contains(event.target)" in menu
    assert "event.target !== waveform" not in menu


def test_the_icon_state_no_longer_depends_on_the_input() -> None:
    """Typing must not change which icons exist — the #4816 complaint itself.

    The old gates (trimmed input, open IME composition, request in flight) only
    ever decided which face the shared slot wore. With the waveform owning its
    own control they are gone, and availability is decided by the account plus
    the microphone's own readiness. #261223: the voice identity is proved when
    the microphone is pressed, so the first-screen icon does not wait for it.
    """
    menu = sheet("voice-ui-menu.js")
    assert 'String(input.value || "").trim() === ""' not in menu
    assert "if (composing) return false;" not in menu
    assert "let composing" not in menu
    assert "function voiceReason()" in menu
    assert "status.authKnown !== true || status.authenticated !== true" in menu
    assert 'if (!key() && status.availability !== "ready") return "wiring";' in menu
    assert "isVoiceAvailable: voiceAvailable" in menu
    assert "isVoicePrimaryAction" not in menu


def test_the_slot_keeps_its_touch_target_and_does_not_move() -> None:
    css = sheet("voice-composer.css")
    assert "#composerForm .send-button {" in css
    block = css[css.index("#composerForm .send-button {"):]
    block = block[: block.index("}")]
    assert "width: 44px;" in block
    assert "height: 44px;" in block
    assert "flex: 0 0 44px;" in block
    # Only the active face is drawn, so the slot never changes size.
    assert ".send-arrow-icon[hidden]," in css
    assert ".send-waveform-icon[hidden] {" in css
    assert "display: none !important;" in css


def test_the_primary_action_markup_carries_both_faces() -> None:
    html = sheet("index.html")
    send = html[html.index('id="sendButton"'):]
    send = send[: send.index("</button>")]
    assert 'class="send-arrow-icon"' in send
    assert 'class="send-waveform-icon"' in send
    assert 'data-locale-aria-label="send"' in send


# ── #5560 the sidebar rows moved into Settings ─────────────────────────────


def test_the_sidebar_no_longer_owns_the_three_rows() -> None:
    html = sheet("index.html")
    bottom = html[html.index('<div class="sidebar-bottom"'):]
    bottom = bottom[: bottom.index("</div>\n    </aside>")]
    assert 'id="adminHubLink"' not in bottom
    assert 'id="conversationExportButton"' not in bottom
    # Padiem Home stays in the sidebar.
    assert 'class="home-link"' in bottom
    assert 'id="settingsButton"' in bottom
    assert 'class="sidebar-account account-controls"' in bottom


def test_settings_owns_the_admin_hub_and_sign_out_entries() -> None:
    html = sheet("index.html")
    # The modal keeps the admin hub entry and sign-out; the data section moved
    # to the advanced settings page (#7136-era split, 2026-11-08 decision).
    assert 'id="adminSettingsSection"' in html
    assert 'id="adminHubLink"' in html
    assert 'href="./admin"' in html
    assert 'id="settingsLogoutButton"' in html
    # The password change stays a password-account-only entry (the block now
    # lives in the advanced settings page).
    assert 'id="accountPasswordActions" hidden' in html
    assert 'id="passwordChangeOpen"' in html


def test_the_export_entry_mounts_in_settings_and_keeps_its_scope() -> None:
    export = sheet("conversation-export.js")
    assert 'document.getElementById("dataSettingsActions")' in export
    assert "exportMount.appendChild(exportButton);" in export
    # The fail-closed export scope is unchanged.
    assert "lifecycleApi().isCompleted(article)" in export
    assert "exportButton.hidden = !settled;" in export
    assert "exportButton.disabled = !usable;" in export


def test_the_sign_out_has_one_implementation() -> None:
    app = sheet("app.js")
    #7216 R5 step 4: this contract moved into chat-auth-module.js.
    # R2(#7186): the sign-out request and its bookkeeping are observed by
    # executing the module; the wiring below stays as a structure check.
    seen = observations()["requests"]["logout"]
    assert seen["url"] == "/api/auth/logout"
    assert seen["method"] == "POST"
    assert seen["resetView"] is False
    assert seen["projectsCleared"] == 1
    assert seen["statusRefreshed"] == 1
    # Both entries reach the one implementation (event wiring at load time).
    auth_text = sheet("chat-auth-module.js")
    assert "settingsLogoutButton.addEventListener(\"click\"" in (app + auth_text)
    assert "await deps.signOutCurrentAccount();" in (app + auth_text)
    assert "authModule().wireLogoutButton();" in app
    # The sidebar keeps the sign-in affordance; the signed-in profile is the
    # one-step Settings entry. #5479: the sign-in entry point also survives an
    # unreadable session state — observed on the executed module, with the
    # shipped presentation table injected.
    states = observations()["states"]
    assert states["signed_in"]["loginHidden"] is True
    assert states["unreachable"]["loginHidden"] is False
    assert states["guest"]["loginHidden"] is False
    capabilities = sheet("product-capabilities.js")
    assert "loginButton.hidden = shared.loginHidden;" in capabilities
    assert "loginButton.hidden = !available || state === \"signed_in\";" not in capabilities
    assert 'loginButton.hidden !== shared.loginHidden' in capabilities


def test_the_admin_entry_still_asks_the_server() -> None:
    entry = sheet("admin-entry.js")
    assert '"/api/admin/session"' in entry
    assert "credentials: \"same-origin\"" in entry
    assert "data.authenticated === true" in entry
    assert "link.hidden = !authorized" in entry
    assert 'document.getElementById("adminSettingsSection")' in entry


def test_the_locale_carries_the_new_settings_copy() -> None:
    locale = locale_source()
    ko, en = locale.split("en: {", 1)
    for key in ("admin-settings-title", "admin-hub", "admin-hub-aria", "data-settings-title"):
        assert f'"{key}":' in ko, key
        assert f'"{key}":' in en, key


def test_the_settings_screen_stays_reachable_on_a_phone() -> None:
    """The screen owns three more sections now, so it scrolls instead of clipping."""
    # #7476-14: the dialog rule moved to the consolidated settings sheet.
    rules = find_rules_with_selector(parse_rules(sheet("padiem-settings.css")), ".settings-dialog")
    assert rules, "the settings dialog sizing rule still exists"
    assert any(declaration(rule, "max-height") == "calc(100dvh - 32px)" for rule in rules)
    assert any(declaration(rule, "overflow-y") == "auto" for rule in rules)
    # The export entry carries the settings button skin, not the sidebar one.
    export = sheet("conversation-export.js")
    assert 'exportButton.className = "settings-action conversation-export-button";' in export


@requires_browser
def test_the_settings_actions_are_reachable_at_390px(browser, server):
    """Every new settings entry can be scrolled to and used on a phone."""
    page = browser.new_page(viewport={"width": 390, "height": 844})
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(server, wait_until="domcontentloaded")
    page.wait_for_timeout(1200)
    page.evaluate(
        """() => {
          const dialog = document.getElementById('settingsDialog');
          if (dialog && dialog.open) return;
          const profile = document.getElementById('accountProfileButton');
          if (profile) profile.click();
          if (dialog && !dialog.open) {
            const button = document.getElementById('settingsButton');
            if (button) button.click();
          }
          if (dialog && !dialog.open && typeof dialog.showModal === 'function') dialog.showModal();
        }"""
    )
    page.wait_for_timeout(400)
    state = page.evaluate(
        """() => {
          const dialog = document.getElementById('settingsDialog');
          const account = document.getElementById('accountSettingsSection');
          return {
            open: Boolean(dialog && dialog.open),
            scrollable: Boolean(dialog && dialog.scrollHeight > dialog.clientHeight),
            exportInSettings: Boolean(document.getElementById('dataSettingsActions')),
            logoutInAccount: Boolean(document.getElementById('settingsLogoutButton')),
            accountHidden: account ? account.hidden : null,
          };
        }"""
    )
    assert state["open"] is True, state
    # The screen scrolls, so the last sections are not clipped out of reach.
    assert state["scrollable"] is True, state
    assert state["exportInSettings"] is True, state
    assert state["logoutInAccount"] is True, state
    # Without a session there is nothing to sign out of, so the account
    # section stays closed. The sign-in affordance stays in the sidebar.
    assert state["accountHidden"] is True, state
    assert not errors, errors
    page.close()


# ── browser contracts ──────────────────────────────────────────────────────


@requires_browser
def test_both_voice_icons_stay_and_the_send_slot_keeps_the_arrow(browser):
    """Owner 2026-10-31 (A안): mic + waveform are always there; send stays the arrow.

    The page is a harness, not the product shell: the voice picker needs an
    account whose voice identity the server accepted, and that is stubbed the
    way the composer reports it.

    What is asserted is what the user SEES. The faces are <svg>, and an SVG
    element has no `hidden` IDL property, so reading `el.hidden` proves nothing:
    it is a plain JS expando that never moves the attribute the CSS keys on. The
    product's first version wrote exactly that, shipped green in this suite, and
    every signed-in composer kept showing the send arrow (#5561). The content
    attribute and its computed display are therefore the contract here, with the
    product stylesheet loaded so `display` means something.
    """
    page = browser.new_page(viewport={"width": 390, "height": 844})
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.set_content(
        """<!doctype html><html lang="ko"><body>
          <div class="app-shell" data-state="chat">
            <form id="composerForm">
              <div class="composer-actions">
                <button class="send-button" id="sendButton" type="submit">
                  <svg class="send-arrow-icon" aria-hidden="true"></svg>
                  <svg class="send-waveform-icon" aria-hidden="true" hidden></svg>
                </button>
              </div>
              <textarea id="messageInput"></textarea>
            </form>
            <main id="messageList"></main>
          </div>
        </body></html>"""
    )
    page.add_style_tag(path=str(STATIC / "voice-composer.css"))
    page.add_style_tag(path=str(STATIC / "voice-ui.css"))
    page.add_script_tag(path=str(STATIC / "voice-live-turn-controller.js"))
    page.evaluate(
        """() => {
          window.__sent = 0;
          document.getElementById('composerForm').addEventListener('submit', (event) => {
            event.preventDefault();
            window.__sent += 1;
          });
          window.PadiemVoiceComposer = {
            getController: () => ({
              getStatus: () => ({ authenticated: true, authKnown: true, identityKey: 'voice-key', generation: 1 }),
            }),
          };
        }"""
    )
    page.add_script_tag(path=str(STATIC / "voice-ui-menu.js"))

    def state() -> dict:
        return page.evaluate(
            """() => {
              const box = (el) => {
                if (!el) return null;
                const cs = getComputedStyle(el);
                const r = el.getBoundingClientRect();
                return {attr: el.hasAttribute('hidden'), display: cs.display,
                        shown: r.width > 0 && r.height > 0 && cs.display !== 'none',
                        w: Math.round(r.width), h: Math.round(r.height)};
              };
              const send = document.getElementById('sendButton');
              const wave = document.getElementById('voiceWaveformButton');
              const r = send.getBoundingClientRect();
              return {
                action: send.dataset.primaryAction || null,
                arrow: box(send.querySelector('.send-arrow-icon')),
                innerWave: box(send.querySelector('.send-waveform-icon')),
                waveButton: box(wave),
                waveState: wave ? wave.getAttribute('data-voice-state') : null,
                waveExpanded: wave ? wave.getAttribute('aria-expanded') : null,
                waveHasPopup: wave ? wave.getAttribute('aria-haspopup') : null,
                left: Math.round(r.left), width: Math.round(r.width), height: Math.round(r.height),
              };
            }"""
        )

    empty = state()
    # Two icons, each with its own 44px target.
    assert empty["waveButton"] is not None and empty["waveButton"]["shown"] is True, empty
    assert empty["waveButton"]["w"] >= 44 and empty["waveButton"]["h"] >= 44, empty
    assert empty["waveState"] in ("ready", "active"), empty
    assert empty["waveHasPopup"] == "menu", empty
    # The send slot is the arrow, not a second copy of the waveform.
    assert empty["action"] == "send", empty
    assert empty["arrow"]["shown"] is True and empty["arrow"]["attr"] is False, empty
    assert empty["innerWave"]["shown"] is False, empty
    assert empty["height"] >= 44 and empty["width"] >= 44, empty

    # A real pointer gesture on the waveform opens the M2/M3/M4 picker and
    # submits nothing.
    page.click("#voiceWaveformButton")
    page.wait_for_timeout(150)
    opened = page.evaluate(
        """() => {
          const menu = document.getElementById('voiceModeMenu');
          const cs = getComputedStyle(menu);
          const r = menu.getBoundingClientRect();
          const wave = document.getElementById('voiceWaveformButton');
          return {
            menuShown: r.width > 0 && cs.display !== 'none',
            menuAttrHidden: menu.hasAttribute('hidden'),
            expanded: wave.getAttribute('aria-expanded'),
            modes: Array.from(menu.querySelectorAll('[data-mode]'))
              .map((item) => item.getAttribute('data-mode')),
            sent: window.__sent,
          };
        }"""
    )
    assert opened["menuShown"] is True, opened
    assert opened["menuAttrHidden"] is False, opened
    assert opened["expanded"] == "true", opened
    assert opened["modes"] == ["text", "tts", "call"], opened
    assert opened["sent"] == 0, opened
    page.keyboard.press("Escape")
    page.wait_for_timeout(150)

    # Text changes nothing about which icons exist — the #4816 complaint.
    page.evaluate(
        """() => {
          const input = document.getElementById('messageInput');
          input.value = '안녕';
          input.dispatchEvent(new Event('input', { bubbles: true }));
        }"""
    )
    page.wait_for_timeout(150)
    typed = state()
    assert typed["waveButton"]["shown"] is True, typed
    assert typed["arrow"]["shown"] is True, typed
    assert typed["action"] == "send", typed
    # The slot itself did not move.
    assert (typed["left"], typed["width"], typed["height"]) == (
        empty["left"], empty["width"], empty["height"]), (empty, typed)

    # Whitespace is not a special case either.
    page.evaluate(
        """() => {
          const input = document.getElementById('messageInput');
          input.value = '   ';
          input.dispatchEvent(new Event('input', { bubbles: true }));
        }"""
    )
    page.wait_for_timeout(150)
    blank = state()
    assert blank["waveButton"]["shown"] is True, blank
    assert blank["arrow"]["shown"] is True, blank
    assert not errors, errors
    page.close()


@requires_browser
def test_a_guest_sees_an_inactive_waveform_that_says_why(browser):
    """Without a server-attested identity the icon stays visible but inactive.

    Owner 2026-10-31: hiding the icon was the defect. The control keeps the
    microphone's own rule — it stays pressable, it looks inactive, and the
    reason lives in its label and tooltip and is stated again when pressed.
    """
    page = browser.new_page(viewport={"width": 390, "height": 844})
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.set_content(
        """<!doctype html><html lang="ko"><body>
          <div class="app-shell" data-state="chat">
            <form id="composerForm">
              <div class="composer-actions">
                <button class="send-button" id="sendButton" type="submit">
                  <svg class="send-arrow-icon" aria-hidden="true"></svg>
                  <svg class="send-waveform-icon" aria-hidden="true" hidden></svg>
                </button>
              </div>
              <textarea id="messageInput"></textarea>
            </form>
            <main id="messageList"></main>
          </div>
        </body></html>"""
    )
    page.add_style_tag(path=str(STATIC / "voice-composer.css"))
    page.add_style_tag(path=str(STATIC / "voice-ui.css"))
    page.add_script_tag(path=str(STATIC / "voice-live-turn-controller.js"))
    page.evaluate(
        """() => {
          window.PadiemVoiceComposer = {
            getController: () => ({
              getStatus: () => ({ authenticated: false, authKnown: true, identityKey: '', generation: 1 }),
            }),
          };
        }"""
    )
    page.add_script_tag(path=str(STATIC / "voice-ui-menu.js"))
    state = page.evaluate(
        """() => {
          const wave = document.getElementById('voiceWaveformButton');
          const cs = getComputedStyle(wave);
          const r = wave.getBoundingClientRect();
          const send = document.getElementById('sendButton');
          return {
            shown: r.width > 0 && r.height > 0 && cs.display !== 'none',
            w: Math.round(r.width), h: Math.round(r.height),
            state: wave.getAttribute('data-voice-state'),
            label: wave.getAttribute('aria-label'),
            tooltip: wave.getAttribute('data-padiem-tooltip'),
            expanded: wave.getAttribute('aria-expanded'),
            action: send.dataset.primaryAction || null,
            arrow: !send.querySelector('.send-arrow-icon').hasAttribute('hidden'),
          };
        }"""
    )
    assert state["shown"] is True, state
    assert state["w"] >= 44 and state["h"] >= 44, state
    assert state["state"] == "unavailable", state
    assert state["label"] and state["label"] == state["tooltip"], state
    assert "로그인" in state["label"], state
    assert state["action"] == "send" and state["arrow"] is True, state

    # Pressing it explains instead of opening a picker that cannot work.
    page.click("#voiceWaveformButton")
    page.wait_for_timeout(150)
    after = page.evaluate(
        """() => ({
          menuHidden: document.getElementById('voiceModeMenu').hasAttribute('hidden'),
          notice: document.getElementById('voiceWaveformNotice').textContent,
        })"""
    )
    assert after["menuHidden"] is True, after
    assert after["notice"], after
    assert not errors, errors
    page.close()


@requires_browser
def test_the_settings_screen_carries_the_three_entries(browser, server):
    """The profile opens the existing settings screen, and it owns the rows."""
    page = browser.new_page(viewport={"width": 390, "height": 844})
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(server, wait_until="domcontentloaded")
    page.wait_for_timeout(1200)

    state = page.evaluate(
        """() => {
          const bottom = document.querySelector('.sidebar-bottom');
          const dialog = document.getElementById('settingsDialog');
          const advanced = document.getElementById('advancedSettingsView');
          const admin = document.getElementById('adminHubLink');
          const exportButton = document.getElementById('conversationExportButton');
          const exportSection = document.getElementById('dataSettingsSection');
          const logout = document.getElementById('settingsLogoutButton');
          return {
            adminInSidebar: Boolean(bottom.querySelector('#adminHubLink')),
            exportInSidebar: Boolean(bottom.querySelector('#conversationExportButton')),
            homeInSidebar: Boolean(bottom.querySelector('.home-link')),
            settings: Boolean(dialog),
            adminSection: Boolean(document.getElementById('adminSettingsSection')),
            dataSection: Boolean(exportSection),
            accountSection: Boolean(document.getElementById('accountSettingsSection')),
            logout: Boolean(logout),
            adminInSettings: Boolean(admin && dialog && dialog.contains(admin)),
            exportInSettings: Boolean(exportButton && advanced && advanced.contains(exportButton)
              && exportSection && exportSection.contains(exportButton)),
            logoutInAccount: Boolean(logout && document.getElementById('accountSettingsSection')
              && document.getElementById('accountSettingsSection').contains(logout)),
          };
        }"""
    )
    assert state["adminInSidebar"] is False, state
    assert state["exportInSidebar"] is False, state
    assert state["homeInSidebar"] is True, state
    assert state["settings"] is True, state
    assert state["adminSection"] is True, state
    assert state["dataSection"] is True, state
    assert state["accountSection"] is True, state
    assert state["logout"] is True, state
    # The three entries live in the two settings surfaces: admin and sign-out in
    # the modal, the conversation export on the advanced settings page.
    assert state["adminInSettings"] is True, state
    assert state["exportInSettings"] is True, state
    assert state["logoutInAccount"] is True, state
    assert not errors, errors
    page.close()


@requires_browser
def test_advanced_settings_close_restores_the_opening_screen(browser, server):
    """The back entry and Escape return to the screen the page was opened from."""
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(server, wait_until="domcontentloaded")
    page.wait_for_timeout(1200)

    def open_from_chat() -> None:
        page.evaluate(
            """() => {
              document.querySelector('.app-shell').dataset.state = 'chat';
              const dialog = document.getElementById('settingsDialog');
              if (dialog && !dialog.open && typeof dialog.showModal === 'function') dialog.showModal();
            }"""
        )
        page.locator("#settingsAdvancedOpen").click()
        page.locator("#advancedSettingsView").wait_for(state="visible")

    open_from_chat()
    assert page.evaluate("() => document.querySelector('.app-shell').dataset.state") == "settings"
    page.locator("#advancedSettingsBack").click()
    page.locator("#advancedSettingsView").wait_for(state="hidden")
    assert page.evaluate("() => document.querySelector('.app-shell').dataset.state") == "chat"

    open_from_chat()
    page.keyboard.press("Escape")
    page.locator("#advancedSettingsView").wait_for(state="hidden")
    assert page.evaluate("() => document.querySelector('.app-shell').dataset.state") == "chat"

    assert not errors, errors
    page.close()


@requires_browser
def test_the_turn_carries_the_status_card_from_the_first_moment(browser, server):
    """The card is the one status surface of a turn."""
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(server, wait_until="domcontentloaded")
    page.wait_for_timeout(1200)

    state = page.evaluate(
        """() => {
          const lifecycle = window.PadiemChatLifecycle;
          if (!lifecycle) return {missing: true};
          const article = document.createElement('article');
          article.className = 'assistant-message';
          article.innerHTML = '<div class="assistant-meta">'
            + '<span data-assistant-product>Padiem Chat</span>'
            + '<span class="demo-label" data-runtime-label>답변 준비 중</span>'
            + '</div><div class="assistant-body"><div class="assistant-content"></div></div>';
          document.body.appendChild(article);
          lifecycle.set(article, 'streaming');
          lifecycle.recordTaskEvent(article, 'request_sent');
          lifecycle.renderTaskStatus(article);
          const card = article.querySelector('.capability-kit');
          const badge = article.querySelector('[data-runtime-label]');
          const status = card ? card.querySelector('.capability-current') : null;
          const out = {
            missing: false,
            card: Boolean(card),
            badgeHidden: badge ? badge.hidden : null,
            status: status ? status.textContent.trim() : null,
            stages: card ? card.querySelectorAll('.capability-stage').length : 0,
            summary: card ? card.querySelector('summary') : null,
            open: card ? card.querySelector('details').open : null,
          };
          article.remove();
          return out;
        }"""
    )
    assert state["missing"] is False, state
    assert state["card"] is True, state
    # The badge does not show a second copy of the live status.
    assert state["badgeHidden"] is True, state
    assert state["status"] == "답변 준비 중", state
    # #stage-card (PR1): the checklist renders only from two stages up; a
    # single early stage stays in the header status line only.
    assert state["stages"] == 0, state
    # The card starts closed: the reader opens the real steps on request.
    assert state["open"] is False, state
    assert not errors, errors
    page.close()


@requires_browser
def test_engine_progress_ndjson_frames_render_in_status_order(browser, server):
    builder = ProgressFrameBuilder(clock=lambda: 10.0)
    frames = [
        builder.frame("run_started"),
        builder.frame("context_prepared"),
        builder.frame("tool_started", tool_name="web_search"),
        builder.frame("pc_progress", stage="executing", elapsed_ms=1200),
        builder.frame("heartbeat", elapsed_ms=5000),
        builder.frame("tool_completed", tool_name="pc_tool"),
    ]
    wire = "\n".join(json.dumps(frame, ensure_ascii=False) for frame in frames if frame) + "\n"
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(server, wait_until="domcontentloaded")
    page.wait_for_timeout(300)
    rendered = page.evaluate(
        """async wire => {
          const lifecycle = window.PadiemChatLifecycle;
          const article = document.createElement('article');
          article.className = 'assistant-message';
          article.innerHTML = '<div class="assistant-meta">'
            + '<span data-assistant-product>Padiem Chat</span>'
            + '<span data-runtime-label></span>'
            + '</div><div class="assistant-body"><div class="assistant-content"></div></div>';
          document.body.appendChild(article);
          lifecycle.set(article, 'streaming');
          lifecycle.renderTaskStatus(article);
          const response = new Response(wire, {
            headers: { 'content-type': 'application/x-ndjson; charset=utf-8' },
          });
          await window.PadiemChatTransport.readSseEvents(response, frame => {
            if (frame.event === 'progress') {
              lifecycle.recordProgressFrame(article, JSON.parse(frame.data));
            }
            return false;
          });
          const card = article.querySelector('.capability-kit');
          const labels = Array.from(card.querySelectorAll('.capability-stage'))
            .map(row => row.children[1].textContent.trim());
          article.remove();
          return labels;
        }""",
        wire,
    )
    # #stage-card (PR1): fixed user copy instead of the short internal forms.
    # PR1.1 (가): the PC completion replaces its started row in place, so the
    # started wording no longer renders beside the finished one.
    assert rendered == [
        "질문을 확인하는 중이에요", "질문을 확인하는 중이에요", "웹 검색을 하는 중이에요",
        "PC 작업을 마쳤어요", "작업 중",
    ]
    assert not errors, errors
    page.close()


@requires_browser
def test_long_stream_appends_2500_deltas_without_pulling_reader_down(browser, server):
    page = browser.new_page(viewport={"width": 390, "height": 844})
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(server, wait_until="domcontentloaded")
    page.wait_for_timeout(300)
    result = page.evaluate(
        """() => {
          const lifecycle = window.PadiemChatLifecycle;
          const host = document.createElement('div');
          host.style.cssText = 'width:160px;height:48px;overflow:auto;position:absolute;top:0';
          const paragraph = document.createElement('p');
          const node = document.createTextNode('');
          paragraph.appendChild(node);
          host.appendChild(paragraph);
          document.body.appendChild(host);
          host.scrollTop = 0;
          const piece = '답변 조각 ';
          for (let index = 0; index < 2500; index += 1) {
            if (!lifecycle.appendStreamDelta(node, piece)) throw new Error('delta append rejected');
          }
          const state = {
            chunks: 2500,
            childNodes: paragraph.childNodes.length,
            textLength: node.data.length,
            expectedLength: piece.length * 2500,
            scrollTop: host.scrollTop,
            hasOverflow: host.scrollHeight > host.clientHeight,
          };
          host.remove();
          return state;
        }"""
    )
    assert result == {
        "chunks": 2500,
        "childNodes": 1,
        "textLength": result["expectedLength"],
        "expectedLength": len("답변 조각 ") * 2500,
        "scrollTop": 0,
        "hasOverflow": True,
    }, result
    assert not errors, errors
    page.close()


@requires_browser
def test_stream_scroll_follows_pauses_resumes_and_keeps_2500_delta_reader_position(browser, server):
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(server, wait_until="domcontentloaded")
    page.wait_for_function("window.__padiemConversationMotion")
    result = page.evaluate(
        """async () => {
          const motion = window.__padiemConversationMotion;
          const shell = document.querySelector('.app-shell');
          const conversation = document.querySelector('.conversation');
          const list = document.getElementById('messageList');
          const empty = document.getElementById('emptyState');
          document.documentElement.setAttribute('data-theme', 'padiem-glass');
          shell.dataset.state = 'chat';
          list.hidden = false;
          if (empty) empty.hidden = true;
          conversation.style.setProperty('height', '160px', 'important');
          conversation.style.setProperty('max-height', '160px', 'important');
          conversation.style.setProperty('overflow-y', 'auto', 'important');
          const article = document.createElement('article');
          article.className = 'message assistant-message';
          const paragraph = document.createElement('p');
          paragraph.style.cssText = 'font-size:16px;line-height:20px;overflow-wrap:anywhere';
          const node = document.createTextNode('older answer '.repeat(12000));
          paragraph.appendChild(node);
          article.appendChild(paragraph);
          list.replaceChildren(article);
          const frame = () => new Promise(resolve => requestAnimationFrame(() => resolve()));
          const settle = async () => { await frame(); await frame(); };
          await frame();
          motion.reset();
          conversation.scrollTop = conversation.scrollHeight;
          conversation.dispatchEvent(new Event('scroll'));
          await frame();
          const gapBeforeStream = conversation.scrollHeight
            - conversation.scrollTop - conversation.clientHeight;

          function append(piece) {
            const shouldFollow = motion.beforeStreamingDelta();
            node.appendData(piece);
            motion.afterStreamingDelta(shouldFollow);
            return shouldFollow;
          }

          const followedFromBottom = append('first stream piece ');
          await settle();
          const bottomGapAfterFollow = conversation.scrollHeight
            - conversation.scrollTop - conversation.clientHeight;
          const followedAtBottom = followedFromBottom === true && bottomGapAfterFollow <= 1;

          conversation.scrollTop = 0;
          conversation.dispatchEvent(new Event('scroll'));
          await frame();
          const stoppedFollowingOnUpScroll = motion.isFollowingLatest() === false;
          const pausedIntent = append('reader is reviewing earlier text ');
          await frame();
          const jumpButton = document.getElementById('conversationJumpButton');
          const existingButtonShown = Boolean(jumpButton && !jumpButton.hidden);
          const pausedTop = conversation.scrollTop;

          if (jumpButton) jumpButton.remove();
          const piece = 'long answer delta ';
          for (let index = 0; index < 2500; index += 1) append(piece);
          await Promise.resolve();
          await frame();
          const longAnswerPreservedPosition = conversation.scrollTop === pausedTop;
          const noButtonCreated = !document.getElementById('conversationJumpButton');
          const chunkCount = 2500;
          const singleTextNode = paragraph.childNodes.length === 1;
          const expectedLength = ('older answer '.repeat(12000)).length
            + 'first stream piece '.length
            + 'reader is reviewing earlier text '.length
            + piece.length * chunkCount;

          conversation.scrollTop = conversation.scrollHeight;
          conversation.dispatchEvent(new Event('scroll'));
          window.dispatchEvent(new WheelEvent('wheel', { deltaY: 120 }));
          await frame();
          const followingAfterReturn = motion.isFollowingLatest();
          const resumedIntent = append('follow resumed ');
          await settle();
          const finalBottomGap = conversation.scrollHeight
            - conversation.scrollTop - conversation.clientHeight;
          motion.endStreaming();
          return {
            followedFromBottom,
            gapBeforeStream,
            bottomGapAfterFollow,
            followedAtBottom,
            stoppedFollowingOnUpScroll,
            pausedIntent,
            existingButtonShown,
            longAnswerPreservedPosition,
            noButtonCreated,
            chunks: chunkCount,
            textLength: node.data.length,
            expectedLength: expectedLength + 'follow resumed '.length,
            singleTextNode,
            followingAfterReturn,
            resumedIntent,
            finalBottomGap,
          };
        }"""
    )
    assert result["gapBeforeStream"] <= 80, result
    assert result["followedFromBottom"] is True, result
    assert result["bottomGapAfterFollow"] <= 1, result
    assert result["followedAtBottom"] is True, result
    assert result["stoppedFollowingOnUpScroll"] is True, result
    assert result["pausedIntent"] is False, result
    assert result["existingButtonShown"] is True, result
    assert result["longAnswerPreservedPosition"] is True, result
    assert result["noButtonCreated"] is True, result
    assert result["chunks"] == 2500, result
    assert result["textLength"] == result["expectedLength"], result
    assert result["singleTextNode"] is True, result
    assert result["followingAfterReturn"] is True, result
    assert result["resumedIntent"] is True, result
    assert result["finalBottomGap"] <= 1, result
    assert not errors, errors
    page.close()


@requires_browser
def test_the_terminal_outcome_stays_in_the_badge(browser, server):
    """A finished turn keeps its own outcome wording, once."""
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(server, wait_until="domcontentloaded")
    page.wait_for_timeout(1200)
    state = page.evaluate(
        """() => {
          const lifecycle = window.PadiemChatLifecycle;
          if (!lifecycle) return {missing: true};
          const article = document.createElement('article');
          article.className = 'assistant-message';
          article.innerHTML = '<div class="assistant-meta">'
            + '<span data-assistant-product>Padiem Chat</span>'
            + '<span class="demo-label" data-runtime-label></span>'
            + '</div><div class="assistant-body"><div class="assistant-content"></div></div>';
          document.body.appendChild(article);
          lifecycle.set(article, 'streaming');
          lifecycle.recordTaskEvent(article, 'request_sent');
          lifecycle.renderTaskStatus(article);
          const duringBadge = article.querySelector('[data-runtime-label]');
          const during = {hidden: duringBadge.hidden, text: duringBadge.textContent.trim()};
          // The turn ends with its own outcome copy.
          lifecycle.applyRuntimeLabel(article, '만들기 취소됨', 'status');
          lifecycle.set(article, 'cancelled');
          const afterBadge = article.querySelector('[data-runtime-label]');
          const card = article.querySelector('.capability-kit');
          const out = {
            missing: false,
            during: during,
            afterHidden: afterBadge.hidden,
            afterText: afterBadge.textContent.trim(),
            cardTerminal: Boolean(card && card.querySelector('[data-capability-terminal]')),
          };
          article.remove();
          return out;
        }"""
    )
    assert state["missing"] is False, state
    # While the turn runs the card owns the status and the badge stays hidden.
    assert state["during"]["hidden"] is True, state
    # When the turn ends the badge carries the outcome exactly once.
    assert state["afterHidden"] is False, state
    assert state["afterText"] == "만들기 취소됨", state
    # The plain lane's card does not repeat the outcome.
    assert state["cardTerminal"] is False, state
    assert not errors, errors
    page.close()
