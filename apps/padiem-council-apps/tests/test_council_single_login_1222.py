# -*- coding: utf-8 -*-
"""#10280 의원3종 로그인 한 번으로.

1~3 은 Node 하네스(공통 로그인으로 바로 이동·기억한 도구·상태 확인 실패·세션 끝남·
같은 계정/다른 계정), 나머지는 Playwright 헤드리스 390·1280(옛 로그인 칸 없음,
실제 이동 주소, 쓰던 글·사진 유지, 넘침 없음, 초점).
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote

import pytest
from playwright.sync_api import sync_playwright

from _council_module import run
from test_8778_design_fix2 import StaticHandler

APP_ROOT = Path(__file__).resolve().parents[1]
COUNCIL_JS = APP_ROOT / "static" / "council-app.js"
HARNESS_JS = APP_ROOT / "tests" / "_council_harness.js"
PORT = 9480

LOGIN_URL = "/auth/shared/start?return_to=%2Fapps%2Fcouncil%2F"
EXPIRED = "세션이 만료되었습니다. 다시 로그인하면 이 화면에서 이어나갑니다."
NEW_TAB_HINT = "로그인은 새 탭에서 열립니다. 마친 뒤 이 탭으로 돌아오면 쓰던 글이 그대로 있습니다."
OTHER_ACCOUNT = "다른 계정으로 로그인했습니다. 쓰던 글을 복사해 둔 뒤 새로고침해 주세요."
CHECK_FAILED = "로그인 상태 확인에 실패했습니다. 다시 시도해 주세요."


def phase(observation: dict, name: str) -> dict:
    found = [row for row in observation["phases"] if row["name"] == name]
    assert len(found) == 1, name
    return found[0]


# ── 1: 로그인 전 네 갈래 길 — 한 번만, 같은 주소로, 고른 도구를 적어 둔다 ────────────


def test_signed_out_entries_navigate_once_to_the_shared_login_with_the_chosen_tool():
    seen = run("single_login_1222")
    assert seen["loginUrl"] == LOGIN_URL
    assert seen["loginButton"]["moves"] == [LOGIN_URL], seen["loginButton"]
    assert seen["loginButton"]["remembered"] == "", seen["loginButton"]
    assert seen["loginButton"]["panelHidden"] is True, seen["loginButton"]
    for key, tool in (("cardButton", "meeting"), ("topMenu", "sns"), ("search", "speech")):
        row = seen[key]
        assert row["moves"] == [LOGIN_URL], (key, row)
        assert row["remembered"] == tool, (key, row)
        assert row["panelHidden"] is True, (key, row)
    assert seen["cardButton"]["pending"] == "meeting"
    assert seen["cardButton"]["anyToolBuilt"] is False, "fail-closed: no builder while signed out"
    assert seen["loginAttempts"] == 0, "no password request may leave the page"
    assert set(seen["endpoints"]) == {"GET /api/auth/status"}, seen["endpoints"]
    assert seen["alerts"] == [] and seen["pageErrors"] == [], seen


# ── 2: 서버가 상태를 답하지 못하면 이동 0회, 단추 숨김, 다시 누르면 한 번 더 확인 ────


def test_unavailable_status_blocks_navigation_hides_login_and_retries():
    seen = run("single_login_unavailable_1222")
    blocked = seen["blocked"]
    assert blocked["initUnavailable"] is True and blocked["unavailable"] is True
    assert blocked["moves"] == [], blocked
    assert blocked["panelHidden"] is False
    assert blocked["status"] == CHECK_FAILED
    assert blocked["linkHidden"] is True, "the login control hides while the state is unknown"
    assert blocked["hintHidden"] is True
    assert blocked["anyToolBuilt"] is False
    assert blocked["readsAfterPick"] == blocked["readsAfterInit"]
    still = seen["still"]
    assert still["moves"] == [] and still["panelHidden"] is False
    assert still["status"] == CHECK_FAILED and still["linkHidden"] is True
    assert still["reads"] > blocked["readsAfterInit"], "pressing again asks the server once more"
    proceeded = seen["proceeded"]
    assert proceeded["moves"] == [LOGIN_URL], proceeded
    assert proceeded["remembered"] == "sns"
    assert proceeded["reads"] > still["reads"]
    assert seen["loginAttempts"] == 0
    assert seen["alerts"] == [] and seen["pageErrors"] == [], seen


# ── 1·3: 공통 로그인에서 돌아오기, 세션 끝남, 같은 계정/다른 계정 ───────────────────


def test_signed_out_visit_builds_no_tool_and_has_no_in_app_password_form():
    signed_out = phase(run("auth"), "signed_out")
    assert signed_out["initSignedIn"] is False
    assert signed_out["anyToolBuilt"] is False
    assert signed_out["badge"] == "로그인 필요"
    assert signed_out["panelHidden"] is True
    assert signed_out["actionHidden"] is False
    assert signed_out["loginFormGone"] is True, "the in-app identifier/password form is gone"
    assert signed_out["moves"] == []
    assert set(signed_out["requests"]) == {"GET /api/auth/status"}


def test_chosen_tool_is_remembered_and_opens_after_the_shared_login_returns():
    observation = run("auth")
    picked = phase(observation, "pick_while_signed_out")
    assert picked["remembered"] == "sns"
    assert picked["moves"] == [LOGIN_URL]
    assert picked["panelHidden"] is True
    assert picked["anyToolBuilt"] is False
    assert picked["state"]["pending"] == "sns"
    assert set(picked["requests"]) == {"GET /api/auth/status"}
    assert phase(observation, "second_pick_once")["moves"] == [LOGIN_URL], "one move only"
    back = phase(observation, "returned_signed_in")
    assert back["state"]["signedIn"] is True
    assert back["state"]["selected"] == "sns"
    assert back["badge"] == "로그인됨"
    assert back["panelHidden"] is True
    assert back["toolsBuilt"] == "111"
    assert back["selectedHidden"] is False and back["otherHidden"] is True
    assert back["ariaExpanded"] == "true"
    assert back["otherActiveClass"] is False
    assert observation["loginAttempts"] == 0


def test_session_lost_opens_the_panel_with_new_tab_login_and_does_not_navigate():
    lost = phase(run("auth"), "session_lapsed")
    assert lost["movedOnLoss"] == 0, "the writer is never sent away mid-draft"
    assert lost["panelHidden"] is False
    assert lost["status"] == EXPIRED
    assert lost["hintHidden"] is False
    assert lost["hintText"] == NEW_TAB_HINT
    assert lost["linkHidden"] is False
    assert lost["linkHref"] == LOGIN_URL
    assert lost["linkTarget"] == "_blank"
    assert lost["linkRel"] == "noopener"
    assert lost["draftKept"] == "쓰던 글 그대로"
    assert lost["state"]["signedIn"] is False
    assert lost["state"]["lost"] is True


def test_returning_before_login_keeps_the_panel_then_same_account_resumes_in_place():
    observation = run("auth")
    still = phase(observation, "return_still_signed_out")
    assert still["panelHidden"] is False
    assert still["status"] == EXPIRED
    assert still["state"]["signedIn"] is False
    resumed = phase(observation, "same_account_resume")
    assert resumed["panelHidden"] is True
    assert resumed["state"]["signedIn"] is True
    assert resumed["state"]["lost"] is False
    assert resumed["state"]["selected"] == "sns"
    assert resumed["draftKept"] == "쓰던 글 그대로"
    assert resumed["sameFormNode"] is True, "the tool is not rebuilt"
    assert resumed["resultHidden"] is False
    assert resumed["moved"] == 0, "the screen is not moved"


def test_other_account_stops_use_shows_the_notice_and_sends_no_save_request():
    other = phase(run("auth"), "other_account")
    assert other["panelHidden"] is False
    assert other["status"] == OTHER_ACCOUNT
    assert other["linkHidden"] is True
    assert other["state"]["otherAccount"] is True
    assert other["state"]["signedIn"] is False
    assert other["draftKept"].startswith("생성된 초안 본문입니다.")
    assert other["saveEnabled"] is True, "the click below was a real save attempt"
    assert other["saveRequests"] == [], other["saveRequests"]


# ── Playwright 헤드리스 390·1280: 실제 이동·패널·유지·넘침·초점 ──────────────────────

PNG_1X1 = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
    "0000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082"
)
ANSWER = "오곡리 경로잔치 소식입니다. 함께해요."


@pytest.fixture(scope="module")
def url():
    server = ThreadingHTTPServer(("127.0.0.1", PORT), StaticHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{PORT}/apps/council/"
    server.shutdown()
    server.server_close()


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as p:
        b = p.chromium.launch(headless=True)
        yield b
        b.close()


def _open(browser, url, width, status):
    height = 844 if width <= 620 else 900
    ctx = browser.new_context(viewport={"width": width, "height": height},
                              locale="ko-KR", timezone_id="Asia/Seoul", reduced_motion="reduce")
    ctx.grant_permissions(["clipboard-read", "clipboard-write"])
    seen = {"password": 0, "saves": [], "navigations": []}

    def mock(route):
        request = route.request
        raw = request.url
        path = raw.split("?", 1)[0].split("://", 1)[1].partition("/")[2]
        method = request.method
        if path.startswith("auth/shared/start"):
            seen["navigations"].append(raw)
            route.fulfill(status=200, content_type="text/html; charset=utf-8",
                          body="<html><body>shared login</body></html>")
            return
        if not path.startswith("api/"):
            route.continue_()
            return
        if path == "api/auth/password/login":
            seen["password"] += 1
            route.fulfill(status=409, content_type="application/json",
                          body=json.dumps({"error": {"code": "email_login_moved"}}))
            return
        if path == "api/chat/stream":
            body = ("event: delta\ndata: " + json.dumps({"delta": ANSWER}, ensure_ascii=False) + "\n\n"
                    'event: done\ndata: {"done":true}\n\n')
            route.fulfill(status=200, content_type="text/event-stream", body=body)
            return
        if path == "api/auth/status":
            if status["mode"] == "fault":
                route.fulfill(status=500, content_type="text/html", body="<html>bad gateway</html>")
                return
            if status["mode"] == "signed_in":
                data = {"authenticated": True, "member_grade": "max",
                        "user": {"name": "시험", "email": status.get("email", "first@example.test")},
                        "methods": {"password": True, "google": True}}
            else:
                data = {"authenticated": False, "session_state": "guest",
                        "methods": {"password": True, "google": True}}
            route.fulfill(status=200, content_type="application/json", body=json.dumps(data, ensure_ascii=False))
            return
        if path == "api/account/model-selection":
            data = {"allowed_tiers": ["max"], "restorable_tier": "max", "default_tier": "max"}
        elif path == "api/projects":
            data = {"projects": [{"id": "p", "name": "의원3종"}]}
        elif path == "api/projects/p/files":
            if method == "POST":
                seen["saves"].append(method + " " + raw)
                ctype = request.headers.get("content-type", "")
                if "json" in ctype:
                    try:
                        name = json.loads(request.post_data or "{}").get("name", "file")
                    except Exception:
                        name = "file"
                else:
                    from urllib.parse import unquote
                    name = unquote(request.headers.get("x-padiem-filename", "file"))
                data = {"file": {"id": "nf" + str(len(seen["saves"])), "name": name, "content_chars": 10}}
            else:
                data = {"files": []}
        elif path.startswith("api/projects/p/files/"):
            data = {"file": {"id": path.rsplit("/", 1)[-1], "name": "기록.txt",
                             "content": "저장 본문", "text": "저장 본문"}}
        else:
            data = {"ok": True, "items": [], "links": []}
        route.fulfill(status=200, content_type="application/json", body=json.dumps(data, ensure_ascii=False))

    ctx.route("**/*", mock)
    page = ctx.new_page()
    page.set_default_timeout(8000)
    return ctx, page, status, seen


def _open_sns(page):
    if not page.locator("#councilSnsForm").is_visible():
        page.locator("#council-sns .council-card-select").click()
    page.locator("#councilSnsForm").wait_for(state="visible")
    page.wait_for_timeout(250)


def _no_overflow(page, width):
    m = page.evaluate(
        """(w) => {
          const p = document.getElementById('councilAuthPanel');
          const r = p.getBoundingClientRect();
          return {sw: document.documentElement.scrollWidth, vw: window.innerWidth,
                  left: r.left, right: r.right, top: r.top, bottom: r.bottom, vh: window.innerHeight};
        }""",
        width,
    )
    assert m["sw"] <= width and m["vw"] == width, m
    assert m["left"] >= -0.5 and m["right"] <= width + 0.5, m
    assert m["top"] >= -0.5 and m["bottom"] <= m["vh"] + 0.5, m


@pytest.mark.parametrize("width", [390, 1280])
def test_signed_out_visit_has_no_password_form_and_moves_to_the_shared_login(browser, url, width):
    status = {"mode": "signed_out"}
    ctx, page, status, seen = _open(browser, url, width, status)
    try:
        page.goto(url, wait_until="load")
        page.wait_for_timeout(400)
        assert page.locator("#councilAuthPanel").is_hidden()
        counts = page.evaluate(
            """() => ({
              loginForm: document.querySelectorAll('#councilLoginForm').length,
              password: document.querySelectorAll('input[type=password]').length,
              signup: document.querySelectorAll('.council-auth-signup').length,
              google: document.querySelectorAll('#councilGoogleLogin, .council-google').length,
              lead: document.querySelectorAll('.council-auth-lead').length,
              forms: document.querySelectorAll('.council-form').length,
            })"""
        )
        assert counts == {"loginForm": 0, "password": 0, "signup": 0, "google": 0, "lead": 0, "forms": 0}, counts
        page.locator("#council-sns .council-card-select").click()
        page.wait_for_url("**/auth/shared/start**")
        page.wait_for_timeout(200)
        assert len(seen["navigations"]) == 1, seen["navigations"]
        assert seen["navigations"][0].endswith("/auth/shared/start?return_to=%2Fapps%2Fcouncil%2F"), seen["navigations"]
        assert page.evaluate("() => localStorage.getItem('padiem-council-tool')") == "sns"
        assert seen["password"] == 0, "the app never posts a password any more"
        # 공통 로그인에서 돌아온다 — 고른 도구가 열린다.
        status["mode"] = "signed_in"
        page.goto(url, wait_until="load")
        page.locator("#councilSnsForm").wait_for(state="visible")
        assert page.evaluate("() => window.PadiemCouncilApps.state().selected") == "sns"
        assert page.locator("html").get_attribute("class") == "council-in-workspace"
    finally:
        ctx.close()


@pytest.mark.parametrize("width", [390, 1280])
def test_session_lost_panel_keeps_text_and_photo_and_blocks_other_account_saves(browser, url, width):
    status = {"mode": "signed_in", "email": "first@example.test"}
    ctx, page, status, seen = _open(browser, url, width, status)
    try:
        page.goto(url, wait_until="load")
        page.wait_for_timeout(350)
        _open_sns(page)
        page.fill("#councilSnsForm [name=event]", "오곡리 경로잔치")
        page.fill("#councilSnsForm [name=content]", "어르신 초청 점심 대접")
        page.set_input_files("#councilSnsPhotoInput", files=[{"name": "village.png", "mimeType": "image/png", "buffer": PNG_1X1}])
        page.wait_for_function("() => document.getElementById('councilSnsPhotoCount').textContent.trim() === '1장'")
        page.locator("#councilSnsGenerate").click()
        page.wait_for_function("() => { const r = document.getElementById('councilSnsResult'); return r && !r.hidden; }")
        page.wait_for_timeout(300)
        page.evaluate("() => { document.getElementById('councilSnsForm').__mark = 'kept'; }")
        hash_before = page.evaluate("() => location.hash")
        guard_before = page.evaluate("() => { const e = new Event('beforeunload', {cancelable: true}); window.dispatchEvent(e); return e.defaultPrevented; }")
        page.evaluate("() => window.PadiemCouncilApps.sessionLost()")
        page.wait_for_timeout(300)

        # 세션 끝남 창: 문구·새 탭 안내·새 탭 로그인 단추·초점·넘침 없음.
        assert page.locator("#councilAuthPanel").is_visible()
        assert page.locator("#councilAuthStatus").inner_text() == EXPIRED
        assert page.locator("#councilAuthNewTabHint").is_visible()
        assert page.locator("#councilAuthNewTabHint").inner_text() == NEW_TAB_HINT
        link = page.locator("#councilAuthLoginLink")
        assert link.is_visible()
        assert link.get_attribute("href") == LOGIN_URL
        assert link.get_attribute("target") == "_blank"
        assert link.get_attribute("rel") == "noopener"
        assert link.inner_text().strip() == "로그인"
        assert page.evaluate("() => document.activeElement && document.activeElement.id") == "councilAuthLoginLink"
        _no_overflow(page, width)
        assert len(seen["navigations"]) == 0
        # 쓰던 글·사진 그대로.
        assert page.input_value("#councilSnsOutput").startswith("오곡리 경로잔치")
        assert page.locator("#councilSnsPhotoCount").inner_text().strip() == "1장"
        assert page.input_value("#councilSnsForm [name=event]") == "오곡리 경로잔치"

        # 아직 로그인 전이면 창을 그대로 둔다.
        status["mode"] = "signed_out"
        page.evaluate("() => document.dispatchEvent(new Event('visibilitychange'))")
        page.wait_for_timeout(350)
        assert page.locator("#councilAuthPanel").is_visible()
        assert page.locator("#councilAuthStatus").inner_text() == EXPIRED

        # 같은 계정으로 돌아오면 창을 닫고 그대로 이어 쓴다(도구를 다시 만들지 않는다).
        status["mode"] = "signed_in"
        status["email"] = "first@example.test"
        page.evaluate("() => document.dispatchEvent(new Event('visibilitychange'))")
        page.wait_for_function("() => document.getElementById('councilAuthPanel').hidden")
        page.wait_for_timeout(250)
        assert page.evaluate("() => window.PadiemCouncilApps.state().signedIn") is True
        assert page.evaluate("() => document.getElementById('councilSnsForm').__mark") == "kept"
        assert page.input_value("#councilSnsOutput").startswith("오곡리 경로잔치")
        assert page.locator("#councilSnsPhotoCount").inner_text().strip() == "1장"
        assert page.evaluate("() => location.hash") == hash_before
        guard_after = page.evaluate("() => { const e = new Event('beforeunload', {cancelable: true}); window.dispatchEvent(e); return e.defaultPrevented; }")
        assert guard_after == guard_before, "unsaved-warning state stays as it was"

        # 다시 세션이 끝나고, 이번에는 다른 계정으로 로그인돼 있다.
        page.evaluate("() => window.PadiemCouncilApps.sessionLost()")
        page.wait_for_timeout(250)
        status["email"] = "second@example.test"
        page.evaluate("() => document.dispatchEvent(new Event('visibilitychange'))")
        page.wait_for_function(
            "() => document.getElementById('councilAuthStatus').textContent.trim() === "
            + json.dumps(OTHER_ACCOUNT, ensure_ascii=False)
        )
        page.wait_for_timeout(200)
        assert page.locator("#councilAuthPanel").is_visible()
        assert page.locator("#councilAuthLoginLink").is_hidden()
        assert page.evaluate("() => document.activeElement && document.activeElement.id") == "councilAuthClose"
        _no_overflow(page, width)
        # 저장 요청은 나가지 않는다.
        saves_before = len(seen["saves"])
        assert page.locator("#councilSnsSave").is_enabled()
        page.locator("#councilSnsSave").click()
        page.wait_for_timeout(400)
        assert len(seen["saves"]) == saves_before, seen["saves"]
        assert page.evaluate("() => window.PadiemCouncilApps.state().otherAccount") is True
        # 창을 닫아 글을 복사할 수 있다.
        page.locator("#councilAuthClose").click()
        page.wait_for_timeout(200)
        assert page.locator("#councilAuthPanel").is_hidden()
        assert page.input_value("#councilSnsOutput").startswith("오곡리 경로잔치")
        assert page.locator("#councilSnsPhotoCount").inner_text().strip() == "1장"
        page.locator("#councilSnsEdit").click() if page.locator("#councilSnsEdit").is_visible() else None
        page.locator("#councilSnsCopy").click()
        page.wait_for_timeout(200)
        clip = page.evaluate("async () => await navigator.clipboard.readText()")
        assert clip.replace("\r\n", "\n") == page.input_value("#councilSnsOutput")
        assert seen["password"] == 0
    finally:
        ctx.close()


@pytest.mark.parametrize("width", [390, 1280])
def test_unavailable_state_panel_hides_login_link_and_retries_on_press(browser, url, width):
    status = {"mode": "fault"}
    ctx, page, status, seen = _open(browser, url, width, status)
    try:
        page.goto(url, wait_until="load")
        page.wait_for_timeout(500)
        assert page.locator("#councilAuthPanel").is_hidden()
        page.locator("#councilAuthAction").click()
        page.locator("#councilAuthPanel").wait_for(state="visible")
        page.wait_for_timeout(200)
        assert page.locator("#councilAuthStatus").inner_text() == CHECK_FAILED
        assert page.locator("#councilAuthLoginLink").is_hidden()
        assert page.locator("#councilAuthNewTabHint").is_hidden()
        assert page.locator("#councilAuthAction").is_visible()
        assert len(seen["navigations"]) == 0
        _no_overflow(page, width)
        assert page.evaluate("() => document.activeElement && document.activeElement.id") == "councilAuthClose"
        # 다시 누르면 상태를 한 번 더 확인한다 — 이번에는 서버가 '로그인 전'이라고 답한다.
        status["mode"] = "signed_out"
        page.locator("#councilAuthAction").click()
        page.wait_for_url("**/auth/shared/start**")
        page.wait_for_timeout(200)
        assert len(seen["navigations"]) == 1
        assert seen["navigations"][0].endswith(LOGIN_URL)
        assert seen["password"] == 0
    finally:
        ctx.close()


@pytest.mark.parametrize("width", (390, 1280))
def test_coming_back_from_the_shared_login_lets_the_visitor_press_login_again(browser, url, width):
    """'뒤로'로 되살아난 화면(pageshow)에서 '로그인'이 다시 눌린다. 그 전에는 한 번만 옮긴다."""
    ctx, page, _status, seen = _open(browser, url, width, {"mode": "signed_out"})
    try:
        page.goto(url, wait_until="networkidle")
        # 이동을 204로 받아 화면이 떠나지 않게 한다: 되살아난 화면과 같은 JS 상태가 남는다.
        def stay(route):
            seen["navigations"].append(route.request.url)
            route.fulfill(status=204, body="")
        page.route("**/auth/shared/start*", stay)
        press = "() => document.querySelector('#councilAuthAction').click()"
        page.evaluate(press)
        page.evaluate(press)
        page.wait_for_timeout(300)
        assert len(seen["navigations"]) == 1, seen["navigations"]
        page.evaluate("() => window.dispatchEvent(new PageTransitionEvent('pageshow', {persisted: true}))")
        page.evaluate(press)
        page.wait_for_timeout(300)
        assert len(seen["navigations"]) == 2, seen["navigations"]
    finally:
        ctx.close()


CONTRAST_JS = """(sel) => {
  const c = getComputedStyle(document.querySelector(sel));
  const rgb = (s) => { const x = document.createElement('canvas').getContext('2d');
    x.fillStyle = s; x.fillRect(0, 0, 1, 1); return [...x.getImageData(0, 0, 1, 1).data].slice(0, 3); };
  const lum = (a) => { const v = a.map((n) => { n /= 255;
    return n <= .03928 ? n / 12.92 : Math.pow((n + .055) / 1.055, 2.4); });
    return .2126 * v[0] + .7152 * v[1] + .0722 * v[2]; };
  const a = lum(rgb(c.color)), b = lum(rgb(c.backgroundColor));
  return (Math.max(a, b) + .05) / (Math.min(a, b) + .05);
}"""


# 화면에서 고를 수 있는 국가는 kr 하나다. 나머지 국가는 고친 modern 만 함께 본다
# (us·fr 의 classic 은 고를 수 없는 조합이고 아직 4.5:1 에 못 미친다).
@pytest.mark.parametrize("country,style", [("kr", s) for s in ("classic", "modern", "light", "dark", "minimal")]
                         + [(c, "modern") for c in ("us", "uk", "fr")])
def test_filled_primary_buttons_are_readable_in_every_style(browser, url, style, country):
    """채운 주 단추의 글자가 바탕과 겹치지 않는다(modern 은 1.02:1 이었다)."""
    ctx, page, _status, _seen = _open(browser, url, 1280, {"mode": "signed_in"})
    try:
        page.goto(url, wait_until="networkidle")
        page.evaluate("([c, s]) => PadiemCouncilApps.setTheme(c, s)", [country, style])
        _open_sns(page)
        page.wait_for_timeout(300)
        for selector in ("#councilSnsGenerate", "#council-sns .council-card-select"):
            ratio = page.evaluate(CONTRAST_JS, selector)
            assert ratio >= 4.5, (country, style, selector, ratio)
    finally:
        ctx.close()
