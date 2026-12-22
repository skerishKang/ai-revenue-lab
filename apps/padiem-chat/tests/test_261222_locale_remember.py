"""#10265: a language picked with the language button is remembered per browser.

Only the explicit picker writes the one browser-storage value. A URL ?lang=
value is used for that page only; stored garbage, missing storage, and an
unavailable storage object all fall back to the existing Korean behaviour.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import locale_bundle

STATIC = Path(__file__).resolve().parents[1] / "static"
KEY = "padiem.chat.locale"


NODE_HARNESS = r"""
const assert = require("node:assert/strict");
const fs = require("node:fs"), vm = require("node:vm");
const [localeJs, dialogJs, scenario] = process.argv.slice(-3).map((p, i) =>
  i < 2 ? fs.readFileSync(p, "utf8") : p);
const KEY = "padiem.chat.locale";
const store = {};

function boot(search, { blocked = false } = {}) {
  const assigns = [], windowListeners = {};
  const el = () => {
    const on = {}, attrs = {};
    return { on, attrs, dataset: {}, style: {}, hidden: false, textContent: "",
      append() {}, addEventListener(t, f) { on[t] = f; },
      setAttribute(k, v) { attrs[k] = v; }, getAttribute(k) { return attrs[k] ?? null; } };
  };
  const nodes = { languagePicker: el(), passwordLoginContinue: el() }, google = el();
  nodes.passwordLoginContinue.attrs.href = "/auth/shared/start";
  const href = { value: "https://chat.example.test/" + search };
  const ctx = {
    console, URL, URLSearchParams, setTimeout,
    CustomEvent: class { constructor(t, o) { this.type = t; this.detail = o?.detail; } },
    document: { readyState: "complete", documentElement: { lang: "ko" }, body: null, title: "",
      getElementById: (id) => nodes[id] || null, querySelector: () => null, querySelectorAll: () => [],
      createElement: el, addEventListener() {} },
    history: { replaceState: (_s, _t, u) => { href.value = new URL(u, href.value).toString(); } },
    location: { get href() { return href.value; }, get search() { return new URL(href.value).search; },
      assign: (u) => assigns.push(u) },
    addEventListener: (t, f) => { windowListeners[t] = f; }, dispatchEvent() {},
    MutationObserver: class { observe() {} },
  };
  if (blocked) {
    Object.defineProperty(ctx, "localStorage", { get() { throw new Error("blocked"); } });
  } else {
    ctx.localStorage = {
      getItem: (k) => Object.prototype.hasOwnProperty.call(store, k) ? store[k] : null,
      setItem: (k, v) => { store[k] = String(v); },
      removeItem: (k) => { delete store[k]; },
    };
  }
  ctx.window = ctx; ctx.globalThis = ctx;
  vm.createContext(ctx);
  vm.runInContext(localeJs, ctx);
  vm.runInContext(dialogJs, ctx);
  const api = ctx.PadiemChatLoginDialogModule.create({
    uiT: (k) => k, googleLoginButton: google, authMethodEnabled: () => true,
    isAndroidWebView: () => false, authState: { shared_login_enabled: true },
  });
  api.wireGoogleLogin();
  return {
    state: () => ({
      lang: ctx.document.documentElement.lang,
      current: ctx.__padiemLocale.getCurrent(),
      chosen: ctx.__padiemLocale.getChosen(),
      keys: Object.keys(store),
      stored: Object.assign({}, store),
    }),
    pick: (lang) => nodes.languagePicker.on.click(
      { target: { closest: () => ({ dataset: { localeValue: lang } }) } }),
    email: () => { nodes.passwordLoginContinue.on.click({}); return nodes.passwordLoginContinue.attrs.href; },
    google: () => { google.on.click({}); return assigns.at(-1); },
    go: (s) => { href.value = "https://chat.example.test/" + s; },
    back: (s) => { href.value = "https://chat.example.test/" + s; windowListeners.popstate(); },
  };
}

if (scenario === "remember") {
  let page = boot("");
  assert.deepEqual(page.state(), { lang: "ko", current: "ko", chosen: null, keys: [], stored: {} });
  page.pick("en");
  assert.equal(page.state().lang, "en");
  assert.deepEqual(Object.keys(page.state().stored), [KEY]);
  assert.deepEqual(page.state().stored, { [KEY]: "en" });
  assert.equal(page.email(), "/auth/shared/start?lang=en");
  page.pick("ko");
  page.pick("en");
  assert.deepEqual(Object.keys(page.state().stored), [KEY]);
  page = boot("");
  assert.deepEqual(page.state(), { lang: "en", current: "en", chosen: "en",
    keys: [KEY], stored: { [KEY]: "en" } });
  assert.equal(page.email(), "/auth/shared/start?lang=en");
  assert.equal(page.google(), "/auth/shared/start?provider=google&lang=en");
} else if (scenario === "url_override") {
  store[KEY] = "en";
  const page = boot("?lang=ko");
  assert.equal(page.state().lang, "ko");
  assert.equal(page.state().current, "ko");
  assert.equal(page.state().chosen, "ko");
  assert.equal(store[KEY], "en");
  assert.equal(page.email(), "/auth/shared/start?lang=ko");
} else if (scenario === "no_pick") {
  delete store[KEY];
  const page = boot("");
  assert.deepEqual(page.state(), { lang: "ko", current: "ko", chosen: null, keys: [], stored: {} });
  assert.equal(page.email(), "/auth/shared/start");
  assert.equal(page.google(), "/auth/google/start");
} else if (scenario === "blocked") {
  delete store[KEY];
  let page = boot("", { blocked: true });
  assert.equal(page.state().lang, "ko");
  assert.equal(page.state().chosen, null);
  page.pick("en");
  assert.equal(page.state().lang, "en");
  assert.equal(page.state().chosen, "en");
  assert.deepEqual(page.state().keys, []);
  page = boot("", { blocked: true });
  assert.equal(page.state().lang, "ko");
  assert.equal(page.state().chosen, null);
} else if (scenario === "weird") {
  for (const odd of ["fr", "EN", "ko ", "", "en;account"]) {
    store[KEY] = odd;
    const page = boot("");
    assert.equal(page.state().lang, "ko", odd);
    assert.equal(page.state().chosen, null, odd);
    assert.equal(page.email(), "/auth/shared/start", odd);
  }
} else if (scenario === "popstate") {
  store[KEY] = "en";
  const page = boot("?lang=ko");
  assert.equal(page.state().lang, "ko");
  page.back("");
  assert.equal(page.state().lang, "en");
  assert.equal(page.state().chosen, "en");
  page.back("?lang=ko");
  assert.equal(page.state().lang, "ko");
  assert.equal(page.state().chosen, "ko");
  assert.equal(store[KEY], "en");
} else {
  throw new Error("unknown scenario");
}
console.log(JSON.stringify({ ok: true }));
"""


def _run(scenario: str) -> None:
    node = shutil.which("node")
    assert node, "node is required for the locale-bundle contract"
    done = subprocess.run(
        [node, "-e", NODE_HARNESS, str(STATIC / "locale.js"),
         str(STATIC / "chat-login-dialog-module.js"), scenario],
        capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == {"ok": True}


def test_chosen_english_survives_reopen_and_reaches_login_address():
    _run("remember")


def test_url_language_overrides_only_that_page_and_keeps_stored_value():
    _run("url_override")


def test_no_pick_keeps_korean_and_no_storage():
    _run("no_pick")


def test_blocked_storage_keeps_the_old_behaviour_without_errors():
    _run("blocked")


def test_weird_stored_value_falls_back_to_korean():
    _run("weird")


def test_popstate_uses_url_then_stored_then_korean():
    _run("popstate")


def test_merged_locale_fixture_matches_the_live_sources():
    assert locale_bundle.SOURCE_PATH.read_text(encoding="utf-8") == locale_bundle.source()
