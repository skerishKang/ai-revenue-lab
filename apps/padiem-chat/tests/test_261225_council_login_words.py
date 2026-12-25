"""의원3종에서 시작한 로그인만 의원3종의 말로 나오게 정해 둔 값을 넘긴다 (#10428).

로그인 서버의 화면은 apps/padiem-auth/test/service-name-261225.test.mjs 가 본다. 여기서는 Chat이
언제 그 값을 넘기는지와, 가입 뒤 단추를 누르면 끝에 의원3종에 닿는지를 본다.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

import pytest

from app import shared_login_flow
from app.shared_login_flow import LOGIN_RETURN_COOKIE, STATE_COOKIE, _restart_login_href
from test_261222_login_return_to import ADMIN, COUNCIL, _cookie_pair, _flow, _request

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
