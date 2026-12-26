"""PC status on the 내 컴퓨터 connector page: the page head and the PC list agree.

At 2026-12-23 06:15~06:18 KST the 앱 연결 > 내 컴퓨터 page showed
`확인 실패 · 다시 시도` in its head while the PC list right below it showed the
linked PC as connected. The pairing list (`/api/pc/pairings`) answered every
time; the connectors status read was slow and once cancelled by the browser.

Every test here serves the real page from the static tree, with a local API
server that answers the same endpoints (`/api/auth/status`, `/api/pc/pairings`,
`/api/connectors/status`, `/api/connectors/github/status`). It checks the page
head (#connectorDetailStatus) and the PC list badge below it
(#pcPairingSection .pc-pairing-state) — and the card's own status line
(#clawComputerLiveStatus) — with the same expected word.

Covers: slow (3 s) connectors/status, failing, dropped or hanging
connectors/status, PC pairing read failure then retry, PC offline, no PC, a read
the page itself aborted, and Korean/English screens. All names are synthetic.
"""
from __future__ import annotations

import http.server
import json
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

import pytest

try:  # pragma: no cover - environment dependent
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover - environment dependent
    sync_playwright = None

pytestmark = pytest.mark.skipif(
    sync_playwright is None, reason="playwright is not installed in this environment"
)

STATIC = Path(__file__).resolve().parents[1] / "static"
SIGNED_IN = {
    "ok": True, "ready": True, "authenticated": True, "history_ready": True,
    "session_state": "signed_in",
    "user": {"email": "member@example.invalid", "name": "Member"},
}
DIRECTORY_UNCONFIGURED = {
    "ok": True, "available": False, "reason": "device_directory_unconfigured",
    "scopeStatus": "not_configured", "brokerScope": "product_fallback",
}
CONNECTORS_OK = {
    "static_support_vs_workspace_state_separated": True,
    "send_write_authorized": False,
    "connectors": [{
        "connector_id": "connector:google:drive@1",
        "workspace_state": "connected",
        "read_availability": "complete",
    }],
}
LABELS = {
    "ready": ("연결됨", "Connected"),
    "offline": ("현재 연결 끊김", "PC offline"),
    "none": ("연결 안 됨", "Not connected"),
    "paused": ("일시 중지", "Paused"),
    "check_failed": ("확인 실패 · 다시 시도", "Check failed · Try again"),
    "checking": ("확인 중…", "Checking…"),
}
ROW_STATE = {"ready": "ready", "offline": "offline", "paused": "paused"}


def _link(state: str) -> dict:
    link = {
        "link_id": "link." + "a" * 32,
        "mesh_node_id": "node//mesh-1",
        "label": "테스트 PC",
        "device_kind": "pc",
        "state": "active",
        "online": state in ("ready", "preparing"),
        "connection_state": state,
        "last_seen_at": "2026-12-22T21:00:00Z",
        "command_ready": "ready" if state == "ready" else "unknown",
        "drivesStatus": "pending",
    }
    if state == "paused":
        link["state"] = "paused"
    return link


class ApiState:
    def __init__(self):
        self.reset()

    def reset(self):
        self.lock = threading.Lock()
        self.pc_state = "ready"        # ready | offline | paused | none
        self.pairings_fail = 0         # HTTP status, 0 = answer
        self.pairings_delay = 0.0
        self.pairings_silent_first = 0 # number of first requests that never answer
        self.connectors_fail = 0
        self.connectors_drop = False
        self.connectors_delay = 0.0
        self.connectors_calls = 0
        self.github_fail = 0
        self.github_delay = 0.0
        self.github_calls = 0
        self.pairings_calls = 0
        self.connectors_started = threading.Event()
        self.connectors_finished = threading.Event()


API = ApiState()


class _Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(STATIC), **kwargs)

    def log_message(self, *_args):
        pass

    def _json(self, status: int, body: dict) -> None:
        raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):  # noqa: N802 - http.server API
        path = urlsplit(self.path).path
        if not path.startswith("/api/"):
            return super().do_GET()
        if path == "/api/auth/status":
            return self._json(200, SIGNED_IN)
        if path == "/api/pc/pairings":
            with API.lock:
                API.pairings_calls += 1
                fail, delay, state = API.pairings_fail, API.pairings_delay, API.pc_state
                if API.pairings_silent_first > 0:
                    API.pairings_silent_first -= 1
                    delay = 20.0
            if delay:
                time.sleep(delay)
            if fail:
                return self._json(fail, {"ok": False, "error": {"code": "pc_pairing_unavailable"}})
            links = [] if state == "none" else [_link(state)]
            return self._json(200, {"ok": True, "links": links, "codes": []})
        if path == "/api/connectors/status":
            with API.lock:
                API.connectors_calls += 1
                fail, drop, delay = API.connectors_fail, API.connectors_drop, API.connectors_delay
            API.connectors_started.set()
            try:
                if delay:
                    time.sleep(delay)
                if drop:
                    self.close_connection = True
                    try:
                        self.connection.close()
                    except OSError:
                        pass
                    return
                if fail:
                    return self._json(fail, {"error": "down"})
                return self._json(200, CONNECTORS_OK)
            finally:
                API.connectors_finished.set()
        if path == "/api/connectors/github/status":
            with API.lock:
                API.github_calls += 1
                delay = API.github_delay
            if delay:
                time.sleep(delay)
            if API.github_fail:
                return self._json(API.github_fail, {"error": "down"})
            return self._json(200, {"ok": True, "state": "off", "linked": False})
        if path == "/api/claw/local-access/devices":
            return self._json(200, DIRECTORY_UNCONFIGURED)
        if path == "/api/claw/local-access/connect":
            return self._json(200, {"ok": True, "available": False})
        if path == "/api/connectors/google/drive/ticket":
            return self._json(200, {"ok": False})
        return self._json(200, {})


class _Server(http.server.ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 128


@pytest.fixture(scope="module")
def site():
    API.reset()
    with _Server(("127.0.0.1", 0), _Handler) as web:
        thread = threading.Thread(target=web.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{web.server_address[1]}/index.html"
        finally:
            web.shutdown()
            thread.join(timeout=5)


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as pw:
        instance = pw.chromium.launch(headless=True)
        try:
            yield instance
        finally:
            instance.close()


@pytest.fixture(autouse=True)
def _fresh_api():
    API.reset()
    yield


def _label(state: str, lang: str) -> str:
    ko, en = LABELS[state]
    return en if lang == "en" else ko


_READ = """() => {
  const text = (id) => { const n = document.getElementById(id); return n ? n.textContent.trim() : null; };
  const tile = document.querySelector('#connectorComputerCard .connector-tile-status');
  const sectionStatus = document.querySelector('#pcPairingSection > .pc-pairing-status');
  return {
    head: text('connectorDetailStatus'),
    live: text('clawComputerLiveStatus'),
    tile: tile ? tile.textContent.trim() : null,
    rows: [...document.querySelectorAll('#pcPairingSection .pc-pairing-state')]
      .map((n) => ({ text: n.textContent.trim(), state: n.dataset.state || '' })),
    sectionStatus: sectionStatus ? sectionStatus.textContent.trim() : null,
    sectionState: sectionStatus ? (sectionStatus.dataset.state || null) : null,
    cardStatus: document.getElementById('connectorComputerCard')?.dataset.connectorStatus || null,
    busy: document.querySelectorAll('[aria-busy="true"]').length,
  };
}"""


def _watch_failure(page):
    # Record whether the head, the card line or the list line ever showed the
    # failure words during this page.
    page.evaluate("""() => {
      window.__pcFailureSeen = false;
      const words = ["확인 실패", "Check failed"];
      const scan = () => {
        if (window.__pcFailureSeen) return;
        const nodes = [
          document.getElementById("connectorDetailStatus"),
          document.getElementById("clawComputerLiveStatus"),
          document.querySelector("#pcPairingSection > .pc-pairing-status"),
        ];
        for (const node of nodes) {
          if (node && words.some((word) => (node.textContent || "").includes(word))) {
            window.__pcFailureSeen = true;
            return;
          }
        }
      };
      const root = document.documentElement;
      if (root) new MutationObserver(scan).observe(root, {
        subtree: true, childList: true, characterData: true,
        attributes: true, attributeFilter: ["data-state", "hidden", "class"],
      });
      scan();
    }""")


def _open_detail(browser, site, lang="ko", pairing_timeout_ms=None, extra_init=None):
    ctx = browser.new_context(
        viewport={"width": 1440, "height": 900},
        locale="ko-KR" if lang == "ko" else "en-US",
        reduced_motion="reduce",
    )
    page = ctx.new_page()
    if lang == "en":
        page.add_init_script(
            "try { window.localStorage.setItem('padiem.chat.locale', 'en'); } catch (e) {}")
    if pairing_timeout_ms is not None:
        # Shorten only the flow's 12 s request deadline for this test; the
        # shipped code keeps the same value.
        page.add_init_script(
            "(() => { const original = window.setTimeout; window.setTimeout = function (fn, ms, ...rest) {"
            f" return original.call(window, fn, ms === 12000 ? {int(pairing_timeout_ms)} : ms, ...rest); }}; }})();")
    if extra_init:
        page.add_init_script(extra_init)
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(site, wait_until="domcontentloaded", timeout=30000)
    page.wait_for_function(
        "() => window.PadiemAuthGate?.authenticated?.() === true", timeout=30000)
    _watch_failure(page)
    page.evaluate("document.getElementById('connectorsNavButton').click()")
    page.wait_for_function(
        "() => { const v = document.getElementById('connectorsView');"
        " return Boolean(v) && !v.hidden; }", timeout=10000)
    page.evaluate("window.PadiemConnectorPages?.open?.('computer')")
    page.wait_for_function(
        "() => window.PadiemConnectorPages?.current?.() === 'computer'"
        " && document.getElementById('connectorDetail')?.hidden === false", timeout=10000)
    return ctx, page, errors


def _read(page) -> dict:
    return page.evaluate(_READ)


def _wait_head(page, expected: str, timeout: int = 12000) -> dict:
    page.wait_for_function(
        "(expected) => document.getElementById('connectorDetailStatus')?.textContent.trim() === expected",
        arg=expected, timeout=timeout)
    return _read(page)


def _assert_both(values: dict, expected: str, *, row_state: str | None = None) -> None:
    assert values["head"] == expected, values
    assert values["live"] == expected, values
    if row_state is not None:
        assert len(values["rows"]) == 1, values
        assert values["rows"][0]["state"] == row_state, values
        assert values["rows"][0]["text"].startswith(expected), values


@pytest.mark.parametrize("lang", ("ko", "en"))
def test_slow_connectors_status_3s_keeps_pc_connected_above_and_below(browser, site, lang):
    API.pc_state = "ready"
    API.connectors_delay = 3.0
    ctx, page, errors = _open_detail(browser, site, lang)
    try:
        expected = _label("ready", lang)
        assert API.connectors_started.wait(timeout=5), "connectors/status was not requested"
        # The page is read while connectors/status is still pending (3 s read).
        assert not API.connectors_finished.is_set()
        _wait_head(page, expected)
        page.wait_for_function(
            "(expected) => { const row = document.querySelector('#pcPairingSection .pc-pairing-state');"
            " return Boolean(row) && row.dataset.state === 'ready'"
            " && row.textContent.trim().startsWith(expected); }",
            arg=expected, timeout=12000)
        during = _read(page)
        _assert_both(during, expected, row_state="ready")
        assert not API.connectors_finished.is_set() or API.connectors_delay < 1.0
        # After the other apps' status lands, the PC display is unchanged.
        assert API.connectors_finished.wait(timeout=8), "connectors/status did not finish"
        page.wait_for_timeout(500)
        after = _read(page)
        _assert_both(after, expected, row_state="ready")
        assert not errors, errors
    finally:
        ctx.close()


@pytest.mark.parametrize("lang", ("ko", "en"))
def test_failed_connectors_or_github_status_does_not_change_pc_display(browser, site, lang):
    API.pc_state = "ready"
    API.connectors_fail = 503
    API.github_fail = 503
    ctx, page, errors = _open_detail(browser, site, lang)
    try:
        expected = _label("ready", lang)
        assert API.connectors_finished.wait(timeout=8), "connectors/status did not finish"
        page.wait_for_function(
            "() => { const t = document.querySelector('#connectorComputerCard .connector-tile-status');"
            " const text = t ? t.textContent.trim() : '';"
            " return text !== '' && text !== '확인 중…' && text !== 'Checking…'; }",
            timeout=30000)
        page.wait_for_timeout(300)
        values = _read(page)
        _assert_both(values, expected, row_state="ready")
        failed_word = _label("check_failed", lang)
        assert values["tile"] == failed_word or values["tile"] in (expected, None), values
        assert not errors, errors
    finally:
        ctx.close()


@pytest.mark.parametrize("lang", ("ko", "en"))
def test_dropped_connectors_status_does_not_change_pc_display(browser, site, lang):
    # "끊김": the status request is cut off without any HTTP answer.
    API.pc_state = "ready"
    API.connectors_drop = True
    ctx, page, errors = _open_detail(browser, site, lang)
    try:
        expected = _label("ready", lang)
        assert API.connectors_finished.wait(timeout=8), "connectors/status did not finish"
        page.wait_for_timeout(2500)
        values = _read(page)
        _assert_both(values, expected, row_state="ready")
        assert _label("check_failed", lang) not in (values["head"] or ""), values
        assert not errors, errors
    finally:
        ctx.close()


def test_hanging_connectors_status_never_turns_the_pc_display_into_a_failure(browser, site):
    API.pc_state = "ready"
    API.connectors_delay = 20.0
    ctx, page, errors = _open_detail(browser, site)
    try:
        expected = _label("ready", "ko")
        _wait_head(page, expected)
        assert API.connectors_started.wait(timeout=5)
        # Past the connectors module's own 10 s deadline the read is aborted by
        # the screen; the PC status is still the same connected answer.
        page.wait_for_timeout(11000)
        values = _read(page)
        _assert_both(values, expected, row_state="ready")
        assert "확인 실패" not in (values["head"] or "")
        assert not errors, errors
    finally:
        ctx.close()


@pytest.mark.parametrize("lang", ("ko", "en"))
def test_pc_read_failure_shows_failure_above_and_below_then_retry_recovers(browser, site, lang):
    API.pairings_fail = 503
    ctx, page, errors = _open_detail(browser, site, lang)
    try:
        failed = _label("check_failed", lang)
        _wait_head(page, failed)
        page.wait_for_function(
            "() => document.querySelector('#pcPairingSection > .pc-pairing-status')?.dataset.state === 'error'",
            timeout=30000)
        values = _read(page)
        assert values["live"] == failed, values
        assert values["rows"] == [], values
        assert values["sectionStatus"] and values["sectionStatus"] != _label("ready", lang), values
        assert page.locator("#connectorDetailRetry").count() == 1, "retry control missing on failure"

        API.pairings_fail = 0
        page.locator("#connectorDetailRetry").click()
        expected = _label("ready", lang)
        page.wait_for_function(
            "() => document.querySelector('#pcPairingSection .pc-pairing-state') !== null",
            timeout=12000)
        recovered = _wait_head(page, expected)
        _assert_both(recovered, expected, row_state="ready")
        assert page.locator("#connectorDetailRetry").count() == 0, "retry stays only on failure"
        assert not errors, errors
    finally:
        ctx.close()


@pytest.mark.parametrize("lang", ("ko", "en"))
@pytest.mark.parametrize("state", ("offline", "none"))
def test_pc_offline_or_no_pc_shows_the_same_word_above_and_below(browser, site, lang, state):
    API.pc_state = state
    ctx, page, errors = _open_detail(browser, site, lang)
    try:
        expected = _label(state, lang)
        _wait_head(page, expected)
        if state == "offline":
            page.wait_for_function(
                "() => document.querySelectorAll('#pcPairingSection .pc-pairing-state').length === 1",
                timeout=12000)
        values = _read(page)
        assert values["live"] == expected, values
        connected = _label("ready", lang)
        if state == "offline":
            assert len(values["rows"]) == 1, values
            assert values["rows"][0]["state"] == "offline", values
            assert values["rows"][0]["text"].startswith(expected), values
            assert not values["rows"][0]["text"].startswith(connected), values
        else:
            assert values["rows"] == [], values
        # An off or absent PC never carries the connected word anywhere.
        assert connected not in (values["head"] or ""), values
        assert connected not in (values["live"] or ""), values
        assert "확인 실패" not in (values["head"] or "")
        assert not errors, errors
    finally:
        ctx.close()


@pytest.mark.parametrize("lang", ("ko", "en"))
def test_silent_server_is_read_once_more_then_fails_and_retry_recovers(browser, site, lang):
    # No answer before the deadline and no confirmed list: one automatic re-read.
    # A second silent deadline fails the head, the card and the list together and
    # shows the retry control; once the server answers, retry recovers.
    API.pairings_delay = 20.0
    ctx, page, errors = _open_detail(browser, site, lang, pairing_timeout_ms=400)
    try:
        failed = _label("check_failed", lang)
        page.wait_for_function(
            "(expected) => document.getElementById('connectorDetailStatus')?.textContent.trim() === expected",
            arg=failed, timeout=30000)
        values = _read(page)
        assert values["live"] == failed, values
        assert values["sectionState"] == "error", values
        assert values["sectionStatus"], values
        assert values["rows"] == [], values
        assert values["busy"] == 0, values
        assert page.locator("#connectorDetailRetry").count() == 1
        calls_at_failure = API.pairings_calls
        assert calls_at_failure >= 2, calls_at_failure
        # Only one automatic re-read: waiting longer adds no request.
        page.wait_for_timeout(1500)
        assert API.pairings_calls == calls_at_failure, (calls_at_failure, API.pairings_calls)
        assert _read(page)["head"] == failed

        API.pairings_delay = 0.0
        API.pc_state = "ready"
        page.locator("#connectorDetailRetry").click()
        expected = _label("ready", lang)
        _wait_head(page, expected)
        page.wait_for_function(
            "() => document.querySelector('#pcPairingSection .pc-pairing-state') !== null",
            timeout=12000)
        values = _read(page)
        _assert_both(values, expected, row_state="ready")
        assert values["busy"] == 0, values
        assert page.locator("#connectorDetailRetry").count() == 0
        assert not errors, errors
    finally:
        ctx.close()


@pytest.mark.parametrize("lang", ("ko", "en"))
def test_first_reads_silent_then_an_answer_never_shows_failure(browser, site, lang):
    # The first requests get no answer; the automatic re-read answers, so the
    # failure words are never shown and the surfaces settle on connected.
    API.pairings_silent_first = 2
    ctx, page, errors = _open_detail(browser, site, lang, pairing_timeout_ms=400)
    try:
        expected = _label("ready", lang)
        _wait_head(page, expected, timeout=30000)
        page.wait_for_function(
            "() => document.querySelector('#pcPairingSection .pc-pairing-state') !== null",
            timeout=12000)
        values = _read(page)
        _assert_both(values, expected, row_state="ready")
        assert page.evaluate("() => window.__pcFailureSeen") is False
        assert page.locator("#connectorDetailRetry").count() == 0
        assert values["busy"] == 0, values
        assert API.pairings_calls >= 3, API.pairings_calls
        assert not errors, errors
    finally:
        ctx.close()


def test_confirmed_list_is_kept_when_a_later_read_gets_no_answer(browser, site):
    API.pc_state = "ready"
    ctx, page, errors = _open_detail(browser, site, pairing_timeout_ms=400)
    try:
        expected = _label("ready", "ko")
        _wait_head(page, expected)
        page.wait_for_function(
            "() => document.querySelector('#pcPairingSection .pc-pairing-state') !== null",
            timeout=12000)
        # Ask again after the short sharing window has passed.
        page.wait_for_timeout(2300)
        calls_before = API.pairings_calls
        API.pairings_delay = 20.0
        page.evaluate("document.getElementById('clawComputerDeviceStatusButton').click()")
        for _ in range(30):
            if API.pairings_calls > calls_before:
                break
            page.wait_for_timeout(100)
        assert API.pairings_calls > calls_before, (calls_before, API.pairings_calls)
        page.wait_for_timeout(1200)
        values = _read(page)
        _assert_both(values, expected, row_state="ready")
        assert page.evaluate("() => window.__pcFailureSeen") is False
        assert page.locator("#connectorDetailRetry").count() == 0
        assert values["busy"] == 0, values
        assert not errors, errors
    finally:
        ctx.close()


def test_a_read_stopped_by_the_page_never_shows_failure_on_return(browser, site):
    # A read the page stopped (AbortError) is not a failure: the surfaces stay
    # on checking. Leaving the screen and returning, then reading again, shows
    # connected without any wrong failure in between.
    abort_init = """(() => {
      const real = window.fetch.bind(window);
      window.__abortPairings = true;
      window.fetch = function (input, init) {
        const url = typeof input === "string" ? input : (input && input.url) || "";
        if (window.__abortPairings && url.indexOf("/api/pc/pairings") !== -1) {
          return Promise.reject(new DOMException("The operation was aborted.", "AbortError"));
        }
        return real(input, init);
      };
    })();"""
    ctx, page, errors = _open_detail(browser, site, "ko", pairing_timeout_ms=400,
                                     extra_init=abort_init)
    try:
        checking = _label("checking", "ko")
        _wait_head(page, checking)
        page.wait_for_timeout(1200)
        values = _read(page)
        assert values["head"] == checking, values
        assert values["live"] == checking, values
        assert values["sectionState"] != "error", values
        assert values["busy"] == 0, values
        assert page.locator("#connectorDetailRetry").count() == 0
        assert page.evaluate("() => window.__pcFailureSeen") is False

        # Leaving the screen and coming back must not show a wrong failure.
        page.locator("#connectorDetailBack").click()
        page.wait_for_function(
            "() => document.getElementById('connectorDetail')?.hidden !== false",
            timeout=10000)
        page.evaluate("window.PadiemConnectorPages?.open?.('computer')")
        page.wait_for_function(
            "() => window.PadiemConnectorPages?.current?.() === 'computer'",
            timeout=10000)
        page.wait_for_timeout(300)
        assert _read(page)["head"] == checking
        assert page.evaluate("() => window.__pcFailureSeen") is False
        assert page.locator("#connectorDetailRetry").count() == 0

        page.evaluate("window.__abortPairings = false")
        page.evaluate("document.getElementById('clawComputerDeviceStatusButton').click()")
        expected = _label("ready", "ko")
        _wait_head(page, expected)
        page.wait_for_function(
            "() => document.querySelector('#pcPairingSection .pc-pairing-state') !== null",
            timeout=12000)
        values = _read(page)
        _assert_both(values, expected, row_state="ready")
        assert page.evaluate("() => window.__pcFailureSeen") is False
        assert values["busy"] == 0, values
        assert not errors, errors
    finally:
        ctx.close()


def test_chips_three_second_deadline_reads_once_more_then_fails_without_confirmed(browser, site):
    # The chip's own 3 s deadline follows the same rule: with nothing confirmed
    # it reads once more while staying on 확인 중…, and a second silent deadline
    # settles on 확인 실패 instead of staying on 확인 중… forever.
    API.connectors_delay = 20.0
    API.github_delay = 20.0
    ctx, page, errors = _open_detail(browser, site, "ko")
    try:
        page.evaluate("""() => {
          document.querySelector(".app-shell").setAttribute("data-state", "claw");
          const claw = document.getElementById("clawWorkspace");
          claw.hidden = false;
          claw.dataset.view = "general";
          const owner = document.querySelector(".sidebar-account");
          if (owner) owner.dataset.accountState = "signed_in";
          window.dispatchEvent(new Event("focus"));
        }""")
        page.wait_for_function("""() => {
          const drive = document.getElementById("clawDriveCardStatus");
          const github = document.getElementById("clawGithubCardStatus");
          return Boolean(drive && github)
            && drive.textContent.includes("확인 실패")
            && github.textContent.includes("확인 실패");
        }""", timeout=30000)
        assert API.connectors_calls >= 2, API.connectors_calls
        assert API.github_calls >= 2, API.github_calls
        # Settlement releases the badge text and no extra automatic attempt runs.
        page.wait_for_timeout(700)
        drive_calls, github_calls = API.connectors_calls, API.github_calls
        page.wait_for_timeout(700)
        assert API.connectors_calls == drive_calls, (drive_calls, API.connectors_calls)
        assert API.github_calls == github_calls, (github_calls, API.github_calls)
        assert _read(page)["busy"] == 0
        assert page.evaluate("() => window.__pcFailureSeen") is False
        assert not errors, errors
    finally:
        ctx.close()
