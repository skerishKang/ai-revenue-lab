"""Chat 에서 고른 언어가 공용 로그인 시작 주소로 넘어가는지 확인한다."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
from starlette.requests import Request

from app.shared_login_flow import CALLBACK, STATE_COOKIE, SharedLoginFlow

STATIC = Path(__file__).parents[1] / "static"
BASE_KEYS = {"client_id", "redirect_uri", "state", "code_challenge", "code_challenge_method"}


def _flow():
    return SharedLoginFlow(
        state_key=b"x" * 32, client_id="b62", kid="test",
        client_jwk={"kty": "EC", "crv": "P-256", "x": "x", "y": "y", "d": "d"},
        operator_guard=lambda request: True, legacy_user=lambda request: None,
        comparator=lambda *args: None, exchange=lambda *args: None, crypto=object(),
        resolve_account=lambda *args: None, issue_session=lambda *args: None, clock=lambda: 1000)


async def _start(query=""):
    response = await _flow().start_login(Request({
        "type": "http", "method": "GET", "path": "/auth/shared/start",
        "query_string": query.encode(), "headers": []}))
    assert response.status_code == 302
    assert response.headers["set-cookie"].startswith(STATE_COOKIE + "=")
    params = parse_qs(urlparse(response.headers["location"]).query, keep_blank_values=True)
    # 로그인 보안 값과 복귀 주소는 언어와 상관없이 같은 모양이다.
    assert params["redirect_uri"] == [CALLBACK]
    assert params["code_challenge_method"] == ["S256"]
    assert len(params["state"][0]) == 43 and len(params["code_challenge"][0]) == 43
    return params


@pytest.mark.asyncio
@pytest.mark.parametrize("lang", ["ko", "en"])
async def test_a_picked_language_reaches_the_login_address(lang):
    params = await _start("lang=" + lang)
    assert params["lang"] == [lang]
    assert set(params) == BASE_KEYS | {"lang"}
    google = await _start("provider=google&lang=" + lang)
    assert google["lang"] == [lang] and google["provider"] == ["google"]


@pytest.mark.asyncio
@pytest.mark.parametrize("query", [
    "", "lang=", "lang=xx", "lang=EN", "lang=ja", "lang=en%26state%3Dforged", "lang=%22%3E%3Cscript%3E"])
async def test_no_pick_or_an_odd_value_keeps_the_old_address(query):
    assert set(await _start(query)) == BASE_KEYS


HARNESS = r"""
const assert = require("node:assert/strict");
const fs = require("node:fs"), vm = require("node:vm");
const [localeJs, dialogJs] = process.argv.slice(-2).map((p) => fs.readFileSync(p, "utf8"));
function boot(search, { shared = true, admin = false } = {}) {
  const assigns = [], windowListeners = {};
  const el = () => { const on = {}, attrs = {}; return {
    on, attrs, dataset: {}, style: {}, hidden: false, textContent: "",
    append() {}, addEventListener(t, f) { on[t] = f; },
    setAttribute(k, v) { attrs[k] = v; }, getAttribute(k) { return attrs[k] ?? null; } }; };
  const nodes = { languagePicker: el(), passwordLoginContinue: el() }, google = el();
  nodes.passwordLoginContinue.attrs.href = "/auth/shared/start";
  const href = { value: "https://chat.example.test/" + search };
  const ctx = {
    console, URL, URLSearchParams, setTimeout, CustomEvent: class { constructor(t, o) { this.type = t; this.detail = o?.detail; } },
    document: { readyState: "complete", documentElement: { lang: "ko" }, body: null, title: "",
      getElementById: (id) => nodes[id] || null, querySelector: () => null, querySelectorAll: () => [],
      createElement: el, addEventListener() {} },
    history: { replaceState: (_s, _t, u) => { href.value = new URL(u, href.value).toString(); } },
    location: { get href() { return href.value; }, get search() { return new URL(href.value).search; }, assign: (u) => assigns.push(u) },
    addEventListener: (t, f) => { windowListeners[t] = f; }, dispatchEvent() {},
    MutationObserver: class { observe() {} },
  };
  ctx.window = ctx; ctx.globalThis = ctx;
  if (admin) ctx.PadiemAdminSession = { pendingAdminReturn: () => true };
  vm.createContext(ctx);
  vm.runInContext(localeJs, ctx); vm.runInContext(dialogJs, ctx);
  const api = ctx.PadiemChatLoginDialogModule.create({
    uiT: (k) => k, googleLoginButton: google, authMethodEnabled: () => true, isAndroidWebView: () => false,
    authState: { shared_login_enabled: shared } });
  api.wireGoogleLogin();
  return {
    pick: (lang) => nodes.languagePicker.on.click({ target: { closest: () => ({ dataset: { localeValue: lang } }) } }),
    email: () => { nodes.passwordLoginContinue.on.click({}); return nodes.passwordLoginContinue.attrs.href; },
    google: () => { google.on.click({}); return assigns.at(-1); },
    go: (search) => { href.value = "https://chat.example.test/" + search; },
    back: (search) => { href.value = "https://chat.example.test/" + search; windowListeners.popstate(); },
  };
}
const EMAIL = "/auth/shared/start", GOOGLE = "/auth/google/start";
let page = boot("");
assert.equal(page.email(), EMAIL); assert.equal(page.google(), GOOGLE);
for (const lang of ["en", "ko"]) {
  page.pick(lang);
  assert.equal(page.email(), EMAIL + "?lang=" + lang);
  assert.equal(page.google(), EMAIL + "?provider=google&lang=" + lang);
}
// Signing out keeps the page, so signing in again keeps the pick, even when
// the address lost its query in between.
page.go("");
assert.equal(page.email(), EMAIL + "?lang=ko");
page = boot("?lang=en");
assert.equal(page.email(), EMAIL + "?lang=en");
page.back("");
assert.equal(page.email(), EMAIL);
for (const odd of ["?lang=xx", "?lang=ja", "?lang=EN", "?lang="]) {
  page = boot(odd);
  assert.equal(page.email(), EMAIL); assert.equal(page.google(), GOOGLE);
}
assert.equal(boot("?lang=en", { shared: false }).google(), GOOGLE);
assert.equal(boot("?lang=en", { admin: true }).google(), GOOGLE + "?return_to=%2Fadmin");
console.log(JSON.stringify({ ok: true }));
"""


def test_the_login_buttons_carry_only_a_picked_language():
    node = shutil.which("node")
    assert node, "node is required for the browser-module contract"
    done = subprocess.run(
        [node, "-e", HARNESS, str(STATIC / "locale.js"), str(STATIC / "chat-login-dialog-module.js")],
        capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == {"ok": True}
