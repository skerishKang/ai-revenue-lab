"""웹 로그인이 끝난 회원은 PC 화면에서 설치가 아니라 다시 로그인을 본다.

PC 요청의 401은 "PC 연결이 끊겼다"도 "확인 실패"도 아니다. 화면이 아직 로그인된 줄 아는
경우와 로그인이 끝난 것을 이미 아는 경우를 모두 실제 화면으로 연다. 서버 오류·통신 실패는
예전처럼 확인 실패로 남는다.
"""
from __future__ import annotations

import json
import re
import threading
from http.server import ThreadingHTTPServer
from urllib.parse import urlsplit

import pytest

from _support.glass_browser_9407 import AUTH, StaticHandler, calendar_browser  # noqa: F401

try:
    import playwright.sync_api  # noqa: F401
except ImportError:
    playwright = None

pytestmark = pytest.mark.skipif(playwright is None, reason="Playwright not installed")
BACK = "return_to=%2F%3Fpc_return%3D1"

WORDS = {
    "ko": ("로그인이 끝났어요. 다시 로그인하면 연결된 PC가 보여요.", "다시 로그인", "로그인이 끝났어요"),
    "en": ("Your sign-in has ended. Sign in again to see your connected PCs.", "Sign in again",
           "Your sign-in has ended"),
}
FAILED = "확인 실패 · 다시 시도"
GUEST = {"ready": True, "authenticated": False, "history_ready": True, "user": None,
         "session_state": "guest", "methods": {"google": True, "password": True}}
LINK = {"link_id": "link." + "a" * 32, "state": "active", "online": True, "connection_state": "ready",
        "label": "작업실 PC", "mesh_node_id": "node//a"}


class _Site(ThreadingHTTPServer):
    request_queue_size = 128  # 첫 화면은 스크립트 백여 개를 한꺼번에 묻는다


@pytest.fixture(scope="module")
def site():
    with _Site(("127.0.0.1", 0), StaticHandler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield f"http://127.0.0.1:{server.server_address[1]}/index.html"
        server.shutdown()


class Server:
    """이 화면이 묻는 답. 시험이 도중에 바꾼다."""

    def __init__(self, *, auth=None, pairings=401, install=401, refresh=401):
        self.auth = auth or {**AUTH, "session_state": "signed_in", "methods": GUEST["methods"]}
        self.pairings, self.install, self.refresh = pairings, install, refresh
        self.calls: list[str] = []
        self.starts: list[str] = []  # 로그인 시작 주소(경로와 물음표 뒤)

    def __call__(self, route):
        request = route.request
        path = urlsplit(request.url).path
        self.calls.append(request.method + " " + path)
        if path.endswith("/start"):
            self.starts.append(request.url.split("/", 3)[3])
        if path == "/api/auth/status":
            return self._json(route, 200, self.auth) if self.auth != "down" else route.abort()
        if path == "/auth/shared/refresh":
            if self.refresh == 200:
                self.pairings = self.install = 200
            return self._json(route, self.refresh, {"ok": self.refresh == 200})
        if path == "/api/pc/pairings":
            if self.pairings == "drop":
                return route.abort()
            return self._json(route, self.pairings, {"ok": True, "links": [LINK], "codes": []})
        if path == "/api/pc/pairings/install-exe":
            if self.install == 200:
                return route.fulfill(status=200, content_type="application/octet-stream", body=b"MZ")
            return self._json(route, self.install, {})
        return self._json(route, 200, {})

    @staticmethod
    def _json(route, status, body):
        if status == 401:
            body = {"error": {"code": "unauthorized"}}
        route.fulfill(status=status, content_type="application/json",
                      body=json.dumps(body, ensure_ascii=False))


def open_page(browser, site, server, *, lang="ko", width=1440, before=False, query=""):
    page = browser.new_context(viewport={"width": width, "height": 844}, reduced_motion="reduce").new_page()
    page.add_init_script("try { localStorage.setItem('padiem.chat.locale', '%s'); } catch (e) {}" % lang)
    if before:
        page.add_init_script("try { localStorage.setItem('padiem.chat.auth.lastSignedIn', '1'); } catch (e) {}")
    page.route(re.compile(r"^https?://[^/]+/(api|auth)/.*$"), server)
    page.goto(site + query, wait_until="domcontentloaded")
    page.wait_for_function("() => window.PadiemAuthSession?.get() && window.PadiemConnectorPages")
    return page


def open_pc_screen(page):
    page.evaluate("document.dispatchEvent(new CustomEvent('padiem:connectors-pc-open'))")
    page.wait_for_selector("#connectorDetail:not([hidden])")


def wait_text(page, selector, expected):
    page.wait_for_function(
        "([s, t]) => document.querySelector(s)?.textContent.trim() === t", arg=[selector, expected], timeout=15000)


def buttons(page, scope):
    """그 안에서 실제로 보이는 단추·접힌 줄의 글자."""
    return page.evaluate("""(scope) => [...document.querySelectorAll(scope + ' button, ' + scope + ' summary')]
      .filter((n) => n.getClientRects().length && getComputedStyle(n).visibility !== 'hidden')
      .map((n) => n.textContent.trim())""", scope)


def shown(page, selector):
    return page.evaluate(
        "(s) => [...document.querySelectorAll(s)].some((n) => n.getClientRects().length > 0)", selector)


ENDED = {
    "screen_still_signed_in": {},
    "session_expired": {"auth": {**GUEST, "session_state": "expired"}},
    "cookie_gone_since_last_visit": {"auth": GUEST},
}


@pytest.mark.parametrize("lang,width", [("ko", 1440), ("ko", 390), ("en", 1440), ("en", 390)])
@pytest.mark.parametrize("case", ENDED)
def test_an_ended_sign_in_offers_one_sign_in_button(calendar_browser, site, case, lang, width):
    page = open_page(calendar_browser, site, Server(**ENDED[case]), lang=lang, width=width, before=True)
    sentence, action, short = WORDS[lang]
    open_pc_screen(page)
    wait_text(page, "#connectorDetailStatus", sentence)
    assert buttons(page, "#connectorsView") == ["← 뒤로", action]
    assert not shown(page, ".pc-pairing-connect") and not shown(page, ".pc-connector-advanced")
    seen = page.evaluate("document.getElementById('connectorDetail').innerText")
    for wrong in ("확인 실패", "Check failed", "끊", "disconnected", "Not connected", "설치", "nstall"):
        assert wrong not in seen, seen
    assert seen.count(sentence) == 1, seen
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    chip = page.locator("#composerPcStatus")
    assert chip.locator(".composer-pc-status-label").text_content() == short
    assert chip.get_attribute("aria-label") == sentence
    page.evaluate("document.getElementById('clawDeviceManagerToggle').click()")
    wait_text(page, "#clawDeviceManagerStatus", sentence)
    page.click("#connectorDetailBack")  # 다른 서비스의 상태 줄은 목록에서 그대로 보인다
    assert page.evaluate("document.getElementById('connectorsLiveStatus').hidden") is False
    page.context.close()


def test_the_composer_opens_a_sign_in_note_instead_of_the_install_window(calendar_browser, site):
    page = open_page(calendar_browser, site, Server())
    wait_text(page, "#composerPcStatus .composer-pc-status-label", WORDS["ko"][2])
    page.click("#composerPcStatus")
    page.wait_for_selector(".pc-login-prompt")
    assert buttons(page, ".pc-login-prompt") == ["×", "다시 로그인"]
    assert not shown(page, "#pcConnectModalTitle")
    page.keyboard.press("Escape")
    assert not shown(page, ".pc-login-prompt")
    page.evaluate("document.getElementById('clawDeviceManagerToggle').click()")
    page.wait_for_selector("#clawDeviceManagerLogin")
    assert "다시 로그인" in buttons(page, "#clawDeviceManagerPanel")
    assert "컴퓨터 연결하기" not in buttons(page, "#clawDeviceManagerPanel")
    page.context.close()


@pytest.mark.parametrize("pairings", [500, 503, "drop"])
def test_a_server_or_network_failure_stays_a_failed_check(calendar_browser, site, pairings):
    page = open_page(calendar_browser, site, Server(pairings=pairings))
    open_pc_screen(page)
    wait_text(page, "#connectorDetailStatus", FAILED)
    assert buttons(page, "#connectorDetailActions") == ["+ 이 PC 연결하기", "다시 확인"]
    assert "로그인이 끝났어요" not in page.evaluate("document.body.innerText")
    page.context.close()


def test_an_unread_session_is_not_called_an_ended_one(calendar_browser, site):
    page = open_page(calendar_browser, site, Server(auth="down"), before=True)
    open_pc_screen(page)
    wait_text(page, "#connectorDetailStatus", FAILED)
    page.context.close()


def test_a_first_visitor_is_asked_to_sign_in_not_told_it_ended(calendar_browser, site):
    page = open_page(calendar_browser, site, Server(auth=GUEST))
    open_pc_screen(page)
    wait_text(page, "#connectorDetailStatus", "로그인한 뒤 PC를 연결할 수 있습니다.")
    assert buttons(page, "#connectorDetailActions") == ["로그인"]
    page.context.close()


def test_a_session_that_ends_while_the_install_window_is_open(calendar_browser, site):
    server = Server(pairings=200)
    page = open_page(calendar_browser, site, server)
    open_pc_screen(page)
    wait_text(page, "#connectorDetailStatus", "연결됨")
    page.click("#connectorDetailConnect")
    page.wait_for_selector("#pcConnectModalTitle")
    server.pairings = 401
    page.click(".pc-connect-modal:not(.pc-login-prompt) .pc-connect-install:not(.pc-connect-redownload)")
    page.wait_for_selector(".pc-login-prompt")
    assert not shown(page, "#pcConnectModalTitle")
    wait_text(page, "#connectorDetailStatus", WORDS["ko"][0])
    page.context.close()


def test_the_connect_button_reads_the_session_before_the_install_window(calendar_browser, site):
    server = Server(pairings=200)
    page = open_page(calendar_browser, site, server)
    open_pc_screen(page)
    wait_text(page, "#connectorDetailStatus", "연결됨")
    server.pairings = 401
    page.click("#connectorDetailConnect")
    page.wait_for_selector(".pc-login-prompt")
    assert not shown(page, "#pcConnectModalTitle")
    assert "POST /api/pc/pairings/install-exe" not in server.calls
    page.context.close()


def test_a_renewable_sign_in_downloads_without_a_sign_in_note(calendar_browser, site):
    """짧은 접근 쿠키만 끝났으면 목록처럼 설치 파일도 한 번 갱신하고 그대로 받는다."""
    server = Server(pairings=200, install=401, refresh=200)
    page = open_page(calendar_browser, site, server)
    open_pc_screen(page)
    wait_text(page, "#connectorDetailStatus", "연결됨")
    page.click("#connectorDetailConnect")
    with page.expect_download():
        page.click(".pc-connect-modal:not(.pc-login-prompt) .pc-connect-install:not(.pc-connect-redownload)")
    assert server.calls.count("POST /api/pc/pairings/install-exe") == 2
    assert not shown(page, ".pc-login-prompt")
    page.context.close()


@pytest.mark.parametrize("shared,google,email", [
    (True, "auth/shared/start?provider=google&lang=ko&" + BACK, "/auth/shared/start?lang=ko&" + BACK),
    (False, "auth/google/start?" + BACK, "/auth/shared/start?lang=ko&" + BACK),
])
def test_sign_in_again_never_signs_out_and_comes_back_to_this_screen(calendar_browser, site, shared, google, email):
    server = Server()
    server.auth = {**server.auth, "shared_login_enabled": shared}
    page = open_page(calendar_browser, site, server)
    open_pc_screen(page)
    page.click("#connectorDetailLogin")  # 화면은 아직 로그인된 줄 안다: #loginButton 은 로그아웃이다
    page.wait_for_selector("#authDialog[open]")
    assert not [call for call in server.calls if "logout" in call]
    # 돌아올 자리는 로그인 시작 주소가 들고 간다. 브라우저에 저장하는 것은 없다.
    assert page.evaluate("sessionStorage.length") == 0
    assert page.evaluate("""() => { const a = document.getElementById('passwordLoginContinue');
      a.addEventListener('click', (e) => e.preventDefault()); a.click(); return a.getAttribute('href'); }""") == email
    page.click("#googleLoginButton")
    page.wait_for_function("() => !document.getElementById('connectorDetail')")  # 로그인 주소로 떠났다
    assert server.starts == [google]
    server.pairings = 200  # 로그인을 마치면 서버가 그 자리로 돌려보낸다
    page.goto(site + "?pc_return=1", wait_until="domcontentloaded")
    page.wait_for_selector("#connectorDetail:not([hidden])")
    wait_text(page, "#connectorDetailStatus", "연결됨")
    assert "pc_return" not in page.url  # 표시는 읽자마자 주소에서 지운다
    assert page.is_visible("#connectorDetailConnect") and not page.query_selector("#connectorDetailLogin")
    assert page.evaluate("window.PadiemPcLogin.returnTo()") == ""
    page.reload(wait_until="domcontentloaded")  # 그래서 새로 고침은 이 화면을 다시 열지 않는다
    page.wait_for_function("() => window.PadiemPcConnectFlow?.current().read === 'ok'")
    assert not shown(page, "#connectorDetail")
    page.context.close()


def test_a_return_that_did_not_sign_in_opens_nothing(calendar_browser, site):
    page = open_page(calendar_browser, site, Server(auth=GUEST), query="?lang=ko&pc_return=1")
    assert page.url.endswith("/index.html?lang=ko")
    assert not shown(page, "#connectorDetail")
    page.context.close()


def test_closing_the_sign_in_window_forgets_the_way_back(calendar_browser, site):
    page = open_page(calendar_browser, site, Server(auth={**GUEST, "session_state": "expired"}))
    open_pc_screen(page)
    page.click("#connectorDetailLogin")
    page.wait_for_selector("#authDialog[open]")
    assert page.evaluate("window.PadiemPcLogin.returnTo()") == "/?pc_return=1"
    page.click("#authDialogClose")
    page.wait_for_function("() => window.PadiemPcLogin.returnTo() === ''")
    page.context.close()


def test_a_session_that_recovered_elsewhere_needs_no_sign_in(calendar_browser, site):
    server = Server()
    page = open_page(calendar_browser, site, server)
    open_pc_screen(page)
    wait_text(page, "#connectorDetailStatus", WORDS["ko"][0])
    server.pairings = 200  # 다른 탭에서 로그인을 마쳤다
    page.evaluate("window.PadiemPcLogin.again()")
    wait_text(page, "#connectorDetailStatus", "연결됨")
    page.wait_for_selector("#connectorDetail .pc-pairing-link")
    assert page.is_visible("#connectorDetail .pc-connector-advanced")
    page.wait_for_function("() => window.PadiemPcLogin.returnTo() === ''")
    assert not shown(page, "#authDialog")
    page.context.close()
