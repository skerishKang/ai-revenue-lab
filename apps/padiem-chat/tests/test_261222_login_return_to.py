"""#261222: the shared login returns to the allowlisted screen it came from.

Only the existing exact-match allowlist from app/auth.py is accepted:
/apps/council/ and /admin. Anything else, including external or near-miss
addresses, stays ignored and lands on '/'. The PC OAuth return cookie set by
mcp_oauth is left untouched when the login starts without a return_to.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import time
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse, urlsplit

import pytest
from starlette.requests import Request
from starlette.responses import RedirectResponse

from app import cpython_shared_login as host_login
from app import shared_login_flow
from app.shared_login_flow import (
    LOGIN_RETURN_COOKIE,
    STATE_COOKIE,
    SharedLoginFlow,
    _restart_login_href,
    clear_login_return_cookie,
    login_return_target,
)

NOW = 1_794_000_000
COUNCIL = "/apps/council/"
ADMIN = "/admin"
PC_RETURN = "/oauth/authorize?client_id=abc&state=1"


class Crypto:
    async def sign(self, key, data):
        return b"x" * 64


def _request(query="", cookie="", path="/auth/shared/start"):
    headers = [(b"cookie", cookie.encode("ascii"))] if cookie else []
    return Request({
        "type": "http", "method": "GET", "path": path,
        "query_string": query.encode("ascii"), "headers": headers,
    })


def _flow():
    async def exchange(url, data):
        return {
            "access_token": "synthetic-access-token",
            "refresh_token": "synthetic-refresh-token",
        }

    async def resolve(request, access):
        return "user_synthetic"

    async def issue(request, user, access, refresh):
        response = RedirectResponse(login_return_target(request), status_code=302)
        return clear_login_return_cookie(response)

    return SharedLoginFlow(
        state_key=b"x" * 32, client_id="b62", kid="test",
        client_jwk={"kty": "EC", "crv": "P-256", "x": "x", "y": "y", "d": "d"},
        operator_guard=lambda request: True, legacy_user=lambda request: None,
        comparator=lambda *args: None, exchange=exchange, crypto=Crypto(),
        resolve_account=resolve, issue_session=issue, clock=lambda: NOW)


def _set_cookie(response, name):
    for item in response.headers.getlist("set-cookie"):
        if item.startswith(name + "="):
            return item
    return None


def _cookie_pair(response, name):
    item = _set_cookie(response, name)
    return item.split(";", 1)[0] if item else None


def _state(start):
    return parse_qs(urlparse(start.headers["location"]).query)["state"][0]


async def _finish(flow, start, extra_cookie=""):
    state_pair = _cookie_pair(start, STATE_COOKIE)
    cookie = "; ".join(part for part in (state_pair, extra_cookie) if part)
    return await flow.finish_login(_request(
        f"state={_state(start)}&code=synthetic-code", cookie,
        path="/auth/shared/callback"))


@pytest.mark.asyncio
@pytest.mark.parametrize("target", [COUNCIL, ADMIN, "/?pc_return=1"])
async def test_allowed_return_to_is_set_and_finish_returns_there_then_clears(target):
    flow = _flow()
    start = await flow.start_login(_request("return_to=" + quote(target, safe="")))
    assert start.status_code == 302
    return_cookie = _cookie_pair(start, LOGIN_RETURN_COOKIE)
    assert return_cookie, start.headers.getlist("set-cookie")
    result = await _finish(flow, start, return_cookie)
    assert result.status_code == 302
    assert result.headers["location"] == target
    cleared = _set_cookie(result, LOGIN_RETURN_COOKIE)
    assert cleared and "Max-Age=0" in cleared, result.headers.getlist("set-cookie")


@pytest.mark.asyncio
@pytest.mark.parametrize("target", [
    "https://evil.example/",
    "//evil.example/",
    "/apps/council",
    "/admin/",
    "/apps/council/../admin",
    "/api/chat",
    "/?pc_return=1&next=//evil.example/",
    "//evil.example/?pc_return=1",
])
async def test_unlisted_and_external_return_to_is_ignored_and_lands_on_root(target):
    flow = _flow()
    start = await flow.start_login(_request("return_to=" + quote(target, safe="")))
    assert _set_cookie(start, LOGIN_RETURN_COOKIE) is None
    result = await _finish(flow, start)
    assert result.status_code == 302
    assert result.headers["location"] == "/"


@pytest.mark.asyncio
async def test_no_return_to_keeps_the_old_root_landing():
    flow = _flow()
    start = await flow.start_login(_request())
    assert _set_cookie(start, LOGIN_RETURN_COOKIE) is None
    result = await _finish(flow, start)
    assert result.status_code == 302
    assert result.headers["location"] == "/"


@pytest.mark.asyncio
async def test_google_start_also_keeps_the_allowed_return_to():
    flow = _flow()
    start = await flow.start_login(_request(
        "provider=google&return_to=" + quote(COUNCIL, safe="")))
    return_cookie = _cookie_pair(start, LOGIN_RETURN_COOKIE)
    assert return_cookie
    result = await _finish(flow, start, return_cookie)
    assert result.headers["location"] == COUNCIL


@pytest.mark.asyncio
async def test_pc_oauth_return_cookie_is_not_cleared_or_overwritten():
    flow = _flow()
    existing = f"{LOGIN_RETURN_COOKIE}={PC_RETURN}"
    start = await flow.start_login(_request(cookie=existing))
    assert _set_cookie(start, LOGIN_RETURN_COOKIE) is None
    result = await _finish(flow, start, existing)
    assert result.status_code == 302
    assert result.headers["location"] == PC_RETURN
    cleared = _set_cookie(result, LOGIN_RETURN_COOKIE)
    assert cleared and "Max-Age=0" in cleared


@pytest.mark.asyncio
@pytest.mark.parametrize("old", [COUNCIL, ADMIN])
async def test_abandoned_old_return_cookie_does_not_hijack_a_new_chat_login(old):
    flow = _flow()
    start = await flow.start_login(_request(
        cookie=f"{LOGIN_RETURN_COOKIE}={old}"))
    cleared = _set_cookie(start, LOGIN_RETURN_COOKIE)
    assert cleared and "Max-Age=0" in cleared, start.headers.getlist("set-cookie")
    # The browser applied the deletion before the callback.
    result = await _finish(flow, start)
    assert result.headers["location"] == "/"


@pytest.mark.asyncio
async def test_failed_login_restart_link_keeps_the_allowed_return_to():
    flow = _flow()
    start = await flow.start_login(_request("return_to=" + quote(COUNCIL, safe="")))
    return_cookie = _cookie_pair(start, LOGIN_RETURN_COOKIE)
    state_pair = _cookie_pair(start, STATE_COOKIE)
    response = await flow.finish_login(_request(
        "state=wrong&code=synthetic-code",
        f"{state_pair}; {return_cookie}", path="/auth/shared/callback"))
    assert response.status_code == 400
    body = response.body.decode("utf-8")
    assert f'href="/auth/shared/start?return_to={quote(COUNCIL, safe="")}"' in body


@pytest.mark.asyncio
async def test_host_login_finish_clears_the_return_cookie(monkeypatch):
    now = int(time.time())
    env = {
        "PADIEM_CHAT_SHARED_LOGIN_ENABLED": "true",
        "PADIEM_CHAT_SHARED_AUTH_CLIENT_PRIVATE_JWK": json.dumps(
            {"kty": "EC", "crv": "P-256", "x": "x", "y": "y", "d": "d"}),
        "PADIEM_CHAT_SHARED_AUTH_COMPARE_STATE_KEY": "eA" * 32,
        "PADIEM_CHAT_SHARED_AUTH_CLIENT_KID": "synthetic",
    }

    class Signer:
        def prepare(self, jwk):
            return None

        async def sign(self, jwk, data):
            return b"x" * 64

    class Verifier:
        def verify(self, token):
            return {"accountId": "sub_261222", "expiresAt": now + 900}

    class Authority:
        async def resolve_product_user_for_subject(self, *, product_id, canonical_subject_id):
            return "usr_synthetic"

    async def exchange(url, data):
        return {
            "access_token": "synthetic-access-token",
            "refresh_token": "synthetic-refresh-token",
        }

    monkeypatch.setattr(host_login, "NativeES256Signer", Signer)
    monkeypatch.setattr(host_login, "NativeTokenVerifier", lambda audience: Verifier())
    monkeypatch.setattr(host_login, "prewarm_local_token_verifier", lambda verifier: None)
    flow = host_login.create_host_shared_login_flow(env, Authority(), "https://chat.example")
    assert flow is not None
    flow.provision_profile = None
    flow.exchange = exchange
    flow.clock = lambda: now
    flow.auth._clock = lambda: now
    start = await flow.start_login(_request("return_to=" + quote(COUNCIL, safe="")))
    return_cookie = _cookie_pair(start, LOGIN_RETURN_COOKIE)
    assert return_cookie
    result = await _finish(flow, start, return_cookie)
    assert result.status_code == 302
    assert result.headers["location"] == COUNCIL
    cleared = _set_cookie(result, LOGIN_RETURN_COOKIE)
    assert cleared and "Max-Age=0" in cleared


# --- 의원3종의 말 (#10428) ---------------------------------------------------------
# 의원3종에서 시작한 로그인만 의원3종의 말로 나오게 정해 둔 값을 넘긴다. 로그인 서버의 화면은
# apps/padiem-auth/test/service-name-261225.test.mjs 가 본다. 여기서는 언제 그 값을 넘기는지와,
# 가입 뒤 단추를 누르면 끝에 의원3종에 닿는지를 본다.

AUTH_APP = Path(__file__).resolve().parents[2] / "padiem-auth"

#: 로그인 서버의 실제 코드로 가입을 마치고 (화면 제목, 단추의 글, 단추의 주소)를 낸다.
SIGN_UP = """
const { createSkinHarness, url } = await import('./test/skin-harness.mjs');
const { submit } = await import('./test/walk-screens.mjs');
const say = console.log; console.log = () => {};
const f = await createSkinHarness({ clients: { b62: { redirect_uris: ['https://chat.padiem.net/auth/shared/callback'] } } });
const asked = process.argv[1];
const page = await f.app.fetch(new Request(url + '/signup?' + asked));
const html = await page.text();
const done = await submit(f.app, html, { email: 'person@example.invalid', password: 'synthetic-safe-password', name: '', age_confirm: 'yes' },
  page.headers.get('set-cookie').split(';')[0]);
const [, href, label] = done.html.match(/<a class="btn primary" href="([^"]+)">([^<]*)<\\/a>/);
say(JSON.stringify([html.match(/<title>([^<]*)/)[1], label, href.replaceAll('&amp;', '&')]));
"""


def _asked(start):
    location = urlsplit(start.headers["location"])
    assert (location.scheme, location.netloc, location.path) == ("https", "auth.padiem.net", "/login")
    return parse_qs(location.query), location.query


@pytest.mark.asyncio
@pytest.mark.parametrize("extra", ["", "&lang=en", "&provider=google"])
async def test_a_council_start_names_the_council(extra):
    start = await _flow().start_login(_request("return_to=" + quote(COUNCIL, safe="") + extra))
    asked, _query = _asked(start)
    assert asked["variant"] == ["council"]
    assert asked["client_id"] == ["b62"]


@pytest.mark.asyncio
@pytest.mark.parametrize("query", [
    "", "return_to=" + quote(ADMIN, safe=""), "return_to=%2F", "return_to=%2Fapps%2Fcouncil",
    "return_to=%2Fapps%2Fother%2F", "return_to=https%3A%2F%2Fevil.example%2Fapps%2Fcouncil%2F",
    "return_to=%2F%2Fevil.example%2Fapps%2Fcouncil%2F", "variant=council",
    "variant=council&return_to=" + quote(ADMIN, safe=""),
])
async def test_no_other_start_names_it(query):
    asked, _query = _asked(await _flow().start_login(_request(query)))
    assert "variant" not in asked


@pytest.mark.asyncio
async def test_a_leftover_council_return_does_not_name_a_chat_start():
    cookie = f"{LOGIN_RETURN_COOKIE}={COUNCIL}"
    asked, _query = _asked(await _flow().start_login(_request("", cookie)))
    assert "variant" not in asked


@pytest.mark.asyncio
async def test_starting_again_after_a_failure_keeps_the_council():
    href = _restart_login_href(_request("", f"{LOGIN_RETURN_COOKIE}={COUNCIL}"))
    asked, _query = _asked(await _flow().start_login(_request(urlsplit(href).query)))
    assert asked["variant"] == [shared_login_flow.COUNCIL_LOGIN_VARIANT]


@pytest.mark.asyncio
async def test_the_button_after_signing_up_ends_at_the_council():
    node = shutil.which("node")
    if node is None or subprocess.run([node, "-e", "import('node:sqlite').catch(() => process.exit(1))"],
                                      capture_output=True, timeout=30).returncode:
        pytest.skip("node with sqlite is not installed in this runner")
    flow = _flow()
    start = await flow.start_login(_request("return_to=" + quote(COUNCIL, safe="")))
    _params, query = _asked(start)
    done = subprocess.run([node, "--input-type=module", "-e", SIGN_UP, query], cwd=AUTH_APP,
                          capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stderr
    title, label, href = json.loads(done.stdout)
    assert title == "이메일로 회원가입 · PADIEM 의원3종"
    assert label == "의원3종으로 돌아가기"

    landing = urlsplit(href)
    assert landing.netloc + landing.path == "chat.padiem.net/auth/shared/callback"
    cookies = "; ".join((_cookie_pair(start, STATE_COOKIE), _cookie_pair(start, LOGIN_RETURN_COOKIE)))
    finished = await flow.finish_login(_request(landing.query, cookies, path=landing.path))
    assert (finished.status_code, finished.headers["location"]) == (302, COUNCIL)
