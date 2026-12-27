"""#261223: first-screen request counts and first-use loading of deferred reads.

These are real headless-browser contracts against a local stub server. They
pin which owner-scoped addresses each open calls and how often, and prove the
signed-in-only reads stay off the first screen while the screens that use them
still open and show their progress indicators.
"""
from __future__ import annotations

import sys
import threading
from pathlib import Path

import pytest

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import sync_playwright  # noqa: E402

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
from _support import boot_request_stub_261223 as stub  # noqa: E402

TARGETS = (
    "/api/auth/status",
    "/api/chat/conversation-options",
    "/api/claw/memory",
    "/api/pc/pairings",
    "/api/pc/helper-version",
    "/api/voice/identity",
    "/api/claw/local-access/devices",
    "/api/pc/helper-updates",
    "/api/connectors/status",
)


def _expected(auth: str, action: str) -> dict[str, int]:
    counts = {path: 0 for path in TARGETS}
    counts["/api/auth/status"] = 1
    if auth == "guest":
        return counts
    counts["/api/pc/pairings"] = 1
    counts["/api/pc/helper-updates"] = 1
    if action == "saved":
        counts["/api/chat/conversation-options"] = 2
    else:
        counts["/api/chat/conversation-options"] = 1
    if action == "claw":
        counts["/api/connectors/status"] = 1
    return counts


@pytest.fixture(scope="module")
def site():
    server = stub.StubServer()
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        thread.join(timeout=2)
        server.server_close()


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as pw:
        instance = pw.chromium.launch(headless=True)
        try:
            yield instance
        finally:
            instance.close()


def _open(browser, server, auth, *, query="", init_script="", width=1440, height=900):
    server.auth = auth
    server.identity_delay = 0
    server.memory_delay = 0
    server.reset()
    context = browser.new_context(viewport={"width": width, "height": height})
    if init_script:
        context.add_init_script(init_script)
    context.route("https://**", lambda route: route.abort())
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(server.origin + "/index.html" + query, wait_until="load", timeout=45000)
    return context, page, errors


def _wait_count(server, path, expected, timeout_ms=3000):
    deadline = timeout_ms
    while server.count(path) != expected and deadline > 0:
        time_sleep(50)
        deadline -= 50
    assert server.count(path) == expected, (path, server.count(path), server.urls(path))


def time_sleep(ms: int) -> None:
    # Small polling helper without importing the page's wait_for_timeout.
    import time
    time.sleep(ms / 1000)


@pytest.mark.parametrize("auth", ["guest", "free", "pc"])
@pytest.mark.parametrize("action", ["fresh", "saved", "claw"])
def test_boot_request_counts_by_scenario(browser, site, auth, action):
    query = ""
    if action == "saved":
        query = "?notify=conversation&conversation_id=" + stub.CONVERSATION_ID
    init = ("try { localStorage.setItem('padiem.chat.sidebar.historyExpanded', '1'); } "
            "catch (e) {}") if action == "saved" else ""
    context, page, errors = _open(browser, site, auth, query=query, init_script=init)
    try:
        page.wait_for_selector("#messageInput", state="attached", timeout=15000)
        if action == "saved" and auth != "guest":
            page.wait_for_function(
                "() => document.getElementById('messageList')?.innerText?.includes('저장된 답변')",
                timeout=15000)
            page.wait_for_timeout(1200)
        elif action == "claw":
            page.wait_for_timeout(1200)
            page.evaluate("document.getElementById('clawNavButton')?.click()")
            page.wait_for_function(
                "() => document.querySelector('.app-shell')?.dataset.state === 'claw'",
                timeout=15000)
            page.wait_for_timeout(1500)
        else:
            page.wait_for_timeout(2200)
        expected = _expected(auth, action)
        for path, count in expected.items():
            if count > 0:
                _wait_count(site, path, count, timeout_ms=8000)
        counts = {path: site.count(path) for path in TARGETS}
        assert counts == expected, (auth, action, counts)
        if action == "saved" and auth != "guest":
            urls = site.urls("/api/chat/conversation-options")
            assert len(urls) == len(set(urls)), urls
        assert not errors, errors
    finally:
        context.close()


def test_memory_list_loads_with_progress_when_settings_opens(browser, site):
    context, page, errors = _open(browser, site, "free")
    try:
        site.memory_delay = 0.6
        page.wait_for_timeout(1500)
        assert site.count("/api/claw/memory") == 0
        page.evaluate("document.getElementById('settingsButton').click()")
        _wait_count(site, "/api/claw/memory", 1)
        loading = page.locator("#clawApprovedLoading")
        assert loading.is_visible(), "the memory loading indicator must show while waiting"
        assert loading.get_attribute("role") == "status"
        assert loading.get_attribute("aria-live") == "polite"
        page.wait_for_function(
            "() => document.getElementById('clawApprovedLoading')?.hidden === true"
            " && document.getElementById('clawApprovedList')?.innerText?.includes('기억 테스트')",
            timeout=5000)
        assert site.count("/api/claw/memory") == 1
        assert not errors, errors
    finally:
        context.close()


def test_memory_list_reloads_on_every_open_without_dialog_toggle_events(browser, site):
    no_toggle = "window.addEventListener('toggle', (e) => e.stopImmediatePropagation(), true);"
    context, page, errors = _open(browser, site, "free", init_script=no_toggle)
    try:
        page.wait_for_timeout(1500)
        assert site.count("/api/claw/memory") == 0
        for opened in (1, 2):
            page.evaluate("document.getElementById('settingsButton').click()")
            _wait_count(site, "/api/claw/memory", opened)
            page.wait_for_function(
                "() => document.getElementById('clawApprovedList')?.innerText?.includes('기억 테스트')",
                timeout=5000)
            page.evaluate("document.getElementById('settingsCloseButton').click()")
            page.wait_for_function("() => !document.getElementById('settingsDialog').open", timeout=3000)
        page.evaluate("document.getElementById('modeByokSettingsLink').click()")
        assert page.evaluate("document.getElementById('settingsDialog').open") is True
        _wait_count(site, "/api/claw/memory", 3)
        assert not errors, errors
    finally:
        context.close()


def test_guest_settings_never_requests_memory_or_voice_identity(browser, site):
    context, page, errors = _open(browser, site, "guest")
    try:
        page.wait_for_timeout(1500)
        page.evaluate("document.getElementById('settingsButton').click()")
        page.wait_for_timeout(500)
        assert site.count("/api/claw/memory") == 0
        assert site.count("/api/claw/memory/preferences") == 0
        assert site.count("/api/voice/identity") == 0
        assert not errors, errors
    finally:
        context.close()


FAKE_MIC = r"""
window.__micOpens = 0;
const fakeTrack = { stop() {} };
const fakeStream = { getTracks: () => [fakeTrack] };
Object.defineProperty(navigator, "mediaDevices", {
  configurable: true,
  value: { getUserMedia: async () => { window.__micOpens += 1; return fakeStream; } },
});
class FakeRecorder {
  static isTypeSupported() { return true; }
  constructor() { this.state = "inactive"; }
  start() { this.state = "recording"; }
  stop() { this.state = "inactive"; if (this.onstop) this.onstop(); }
  requestData() {}
}
window.MediaRecorder = FakeRecorder;
class FakeAudioContext {
  constructor() {}
  createMediaStreamSource() { return { connect() {}, disconnect() {} }; }
  createAnalyser() {
    return {
      fftSize: 1024,
      getFloatTimeDomainData(buffer) { buffer.fill(0); },
      connect() {}, disconnect() {},
    };
  }
  close() {}
}
window.AudioContext = FakeAudioContext;
"""


def test_mic_first_press_verifies_identity_with_progress_then_starts(browser, site):
    server = site
    server.auth = "free"
    server.identity_delay = 0.6
    server.memory_delay = 0
    server.reset()
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    context.add_init_script(FAKE_MIC)
    context.route("https://**", lambda route: route.abort())
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    try:
        page.goto(server.origin + "/index.html", wait_until="load", timeout=45000)
        page.wait_for_timeout(1800)
        assert server.count("/api/voice/identity") == 0, "first screen must not prove voice identity"
        page.locator("#voiceMicButton").click()
        _wait_count(server, "/api/voice/identity", 1)
        hint = page.locator("#composerInlineHint")
        hint.wait_for(state="visible", timeout=2000)
        assert "음성 입력을 준비하고 있습니다." in hint.inner_text()
        hint.wait_for(state="hidden", timeout=3000)
        page.wait_for_function("() => window.__micOpens >= 1", timeout=3000)
        page.wait_for_function(
            "() => document.getElementById('voiceMicButton')?.getAttribute('aria-pressed') === 'true'",
            timeout=3000)
        assert server.count("/api/voice/identity") == 1
        assert not errors, errors
    finally:
        context.close()


def test_connectors_first_click_loads_connection_status(browser, site):
    context, page, errors = _open(browser, site, "free")
    try:
        page.wait_for_timeout(1500)
        assert site.count("/api/connectors/status") == 0
        page.evaluate("document.getElementById('connectorsNavButton').click()")
        page.wait_for_selector("#connectorsView", state="visible", timeout=5000)
        _wait_count(site, "/api/connectors/status", 1)
        assert page.locator("#connectorsView").is_visible()
        assert not errors, errors
    finally:
        context.close()


def test_claw_first_click_opens_workspace_and_loads_its_status_once(browser, site):
    context, page, errors = _open(browser, site, "pc")
    try:
        page.wait_for_timeout(1500)
        assert site.count("/api/connectors/status") == 0
        assert site.count("/api/pc/pairings") == 1
        assert site.count("/api/claw/local-access/devices") == 0
        page.evaluate("document.getElementById('clawNavButton').click()")
        page.wait_for_function(
            "() => document.querySelector('.app-shell')?.dataset.state === 'claw'",
            timeout=5000)
        _wait_count(site, "/api/connectors/status", 1)
        page.wait_for_selector("#emptyState", state="visible", timeout=5000)
        assert page.locator("#clawNavButton").get_attribute("aria-current") == "page"
        assert page.locator("#messageList").is_hidden()
        assert site.count("/api/connectors/github/status") == 1
        assert site.count("/api/pc/pairings") == 1
        assert site.count("/api/claw/local-access/devices") == 0
        assert site.count("/api/claw/memory") == 0
        assert site.count("/api/voice/identity") == 0
        assert not errors, errors
    finally:
        context.close()
