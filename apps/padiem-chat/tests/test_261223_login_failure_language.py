"""#261223: shared-login failure pages use the signed state language first."""
from __future__ import annotations

import json
from urllib.parse import parse_qs, quote, urlparse

import pytest
from starlette.requests import Request
from starlette.responses import RedirectResponse

from app.shared_auth_compare_flow import _b64, _encoded
from app.shared_login_flow import (
    LOGIN_RETURN_COOKIE,
    STATE_COOKIE,
    SharedLoginFlow,
)

NOW = 1_794_000_000
COUNCIL = "/apps/council/"


class Crypto:
    async def sign(self, key, data):
        return b"x" * 64


def _request(query="", cookie="", language=None, path="/auth/shared/callback"):
    headers = []
    if cookie:
        headers.append((b"cookie", cookie.encode("ascii")))
    if language is not None:
        headers.append((b"accept-language", language.encode("ascii")))
    return Request({
        "type": "http", "method": "GET", "path": path,
        "query_string": query.encode("ascii"), "headers": headers,
    })


def _flow(*, fail_exchange=False):
    async def exchange(url, data):
        if fail_exchange:
            raise ValueError("exchange_failed")
        return {
            "access_token": "synthetic-access-token",
            "refresh_token": "synthetic-refresh-token",
        }

    async def resolve(request, access):
        return "user_synthetic"

    async def issue(request, user, access, refresh):
        return RedirectResponse("/", status_code=302)

    return SharedLoginFlow(
        state_key=b"x" * 32, client_id="b62", kid="test",
        client_jwk={"kty": "EC", "crv": "P-256", "x": "x", "y": "y", "d": "d"},
        operator_guard=lambda request: True, legacy_user=lambda request: None,
        comparator=lambda *args: None, exchange=exchange, crypto=Crypto(),
        resolve_account=resolve, issue_session=issue, clock=lambda: NOW)


def _cookie_pair(response, name):
    for item in response.headers.getlist("set-cookie"):
        if item.startswith(name + "="):
            return item.split(";", 1)[0]
    return None


def _state(start):
    return parse_qs(urlparse(start.headers["location"]).query)["state"][0]


def _finish(flow, start, *, query_state=None, extra_cookie="", language=None):
    pair = _cookie_pair(start, STATE_COOKIE)
    cookie = "; ".join(part for part in (pair, extra_cookie) if part)
    state = _state(start) if query_state is None else query_state
    return flow.finish_login(_request(
        f"state={state}&code=synthetic-code", cookie,
        language=language, path="/auth/shared/callback"))


def _signed(flow, **fields):
    data = _encoded(fields)
    return STATE_COOKIE + "=" + data + "." + _b64(
        flow._mac(b"shared-login", data.encode("ascii")))


def _href(body):
    marker = 'class="button" href="'
    return body.split(marker, 1)[1].split('"', 1)[0]


@pytest.mark.asyncio
async def test_english_cookie_failure_page_keeps_english_and_restart_link():
    flow = _flow()
    start = await flow.start_login(_request(
        "lang=en&return_to=" + quote(COUNCIL, safe=""), path="/auth/shared/start"))
    return_cookie = _cookie_pair(start, LOGIN_RETURN_COOKIE)
    response = await _finish(flow, start, query_state="wrong",
                             extra_cookie=return_cookie, language="ko-KR,ko;q=0.9")

    body = response.body.decode("utf-8")
    assert response.status_code == 400
    assert '<html lang="en">' in body
    assert "Start signing in again from the beginning" in body
    assert "Sign in again" in body
    assert "로그인을 처음부터" not in body
    query = parse_qs(urlparse(_href(body)).query)
    assert query["return_to"] == [COUNCIL]
    assert query["lang"] == ["en"]


@pytest.mark.asyncio
async def test_retry_page_uses_the_signed_cookie_language():
    flow = _flow(fail_exchange=True)
    start = await flow.start_login(_request("lang=en", path="/auth/shared/start"))
    response = await _finish(flow, start, language="ko-KR,ko;q=0.9")

    body = response.body.decode("utf-8")
    assert response.status_code == 503
    assert '<html lang="en">' in body
    assert "We couldn&#x27;t finish signing you in" in body or "We couldn't finish signing you in" in body
    assert "Please try again shortly" in body
    assert parse_qs(urlparse(_href(body)).query)["lang"] == ["en"]


@pytest.mark.asyncio
async def test_no_pick_falls_back_to_the_browser_language():
    flow = _flow()
    start = await flow.start_login(_request(path="/auth/shared/start"))
    response = await _finish(flow, start, query_state="wrong", language="en-US,en;q=0.9")

    body = response.body.decode("utf-8")
    assert response.status_code == 400
    assert '<html lang="en">' in body
    assert "Start signing in again from the beginning" in body
    assert parse_qs(urlparse(_href(body)).query)["lang"] == ["en"]


@pytest.mark.asyncio
async def test_a_tampered_cookie_language_is_ignored():
    flow = _flow()
    start = await flow.start_login(_request("lang=en", path="/auth/shared/start"))
    pair = _cookie_pair(start, STATE_COOKIE)
    tampered = pair.rsplit(".", 1)[0] + ".forged"
    response = await flow.finish_login(_request(
        f"state={_state(start)}&code=synthetic-code", tampered,
        language="ko-KR,ko;q=0.9", path="/auth/shared/callback"))

    body = response.body.decode("utf-8")
    assert response.status_code == 400
    assert '<html lang="ko">' in body
    assert "로그인을 처음부터 다시 시작해 주세요" in body
    assert "Start signing in again" not in body
    assert parse_qs(urlparse(_href(body)).query)["lang"] == ["ko"]


@pytest.mark.asyncio
async def test_an_expired_cookie_language_is_ignored():
    flow = _flow()
    cookie = _signed(flow, state="s", verifier="v", exp=NOW, lang="en")
    response = await flow.finish_login(_request(
        "state=s&code=synthetic-code", cookie,
        language="ko-KR,ko;q=0.9", path="/auth/shared/callback"))

    body = response.body.decode("utf-8")
    assert response.status_code == 400
    assert '<html lang="ko">' in body
    assert "로그인을 처음부터 다시 시작해 주세요" in body


@pytest.mark.asyncio
async def test_an_old_cookie_without_language_still_signs_in():
    flow = _flow()
    cookie = _signed(flow, state="old-state", verifier="old-verifier", exp=NOW + 600)
    response = await flow.finish_login(_request(
        "state=old-state&code=synthetic-code", cookie,
        path="/auth/shared/callback"))
    assert response.status_code == 302
    assert response.headers["location"] == "/"


@pytest.mark.asyncio
async def test_a_new_cookie_keeps_the_old_fields_an_old_server_reads():
    flow = _flow()
    start = await flow.start_login(_request("lang=en", path="/auth/shared/start"))
    pair = _cookie_pair(start, STATE_COOKIE)
    raw = pair.split("=", 1)[1]
    data, mac = raw.split(".")
    assert mac == _b64(flow._mac(b"shared-login", data.encode("ascii")))
    from app.shared_auth_compare_flow import _un64
    state = json.loads(_un64(data))
    assert state["lang"] == "en"
    assert isinstance(state["state"], str) and state["state"]
    assert isinstance(state["verifier"], str) and state["verifier"]
    assert type(state["exp"]) is int and state["exp"] > NOW
    response = await _finish(flow, start)
    assert response.status_code == 302
