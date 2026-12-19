"""#7173 PR4 — the quote draft tool opens inside the Util app.

Pinned here:
- the screen lives in util-quote.js/util-quote.css (app.js untouched),
- the draft reuses the existing deterministic manual-intake preview through the
  Util app's signed-in wrapper (/api/util/quote/preview) — no model, no execute
  lane, no second backend,
- input → result stays in the app; "Claw에서 실행" is only a secondary action,
- markdown is rendered by util-tools-markdown.js and copied as plain text,
- error sentences are Korean copy, never a status token.

The Node harness executes the REAL util-quote.js against a DOM shim with a fake
preview endpoint, so the request contract, the result paint, copy, regenerate,
the secondary Claw action and the failure copy are executed rather than grepped.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from css_rules import declaration, find_rules_with_selector, parse_rules

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "static"
from _support.util_quote_source import (
    app_source,
    index_source,
    markdown_source,
    quote_css_source,
    quote_js_source,
    util_app_source,
)

INDEX = index_source()
QUOTE_JS = quote_js_source()
QUOTE_CSS = quote_css_source()
UTIL_JS = util_app_source()
APP_JS = app_source()
MARKDOWN_JS = markdown_source()


# ── static boundary ────────────────────────────────────────────────────────


def test_the_page_loads_the_quote_module_and_sheet_before_the_app() -> None:
    assert '<link rel="stylesheet" href="./util-quote.css" />' in INDEX
    assert '<script src="./util-quote.js" defer></script>' in INDEX
    assert (INDEX.index("./util-tools-markdown.js") < INDEX.index("./util-quote.js")
            < INDEX.index("./util-app.js"))


def test_the_util_app_mounts_the_quote_screen_from_its_own_module() -> None:
    assert "window.PadiemUtilQuote" in UTIL_JS
    assert 'tool.id === "quote"' in UTIL_JS
    assert "window.PadiemUtilQuote.mount(body)" in UTIL_JS


def test_app_js_gains_no_quote_logic() -> None:
    for token in ("util-quote", "PadiemUtilQuote", "/api/util/quote/preview"):
        assert token not in APP_JS, token


def test_the_screen_posts_to_the_signed_in_wrapper_only() -> None:
    assert 'window.fetch("/api/util/quote/preview"' in QUOTE_JS
    assert 'method: "POST"' in QUOTE_JS
    assert 'credentials: "include"' in QUOTE_JS
    assert 'content: values.content' in QUOTE_JS
    assert 'channel: values.channel' in QUOTE_JS
    assert 'action: values.action' in QUOTE_JS
    assert 'sender_hint: values.sender_hint || null' in QUOTE_JS
    # #9663 stage 2: the screen starts work only through the existing claw
    # execute/approval lanes (no invented authority path of its own).
    assert 'window.fetch("/api/claw/manual-intake/execute"' in QUOTE_JS
    assert 'window.fetch("/api/claw/approvals/decision"' in QUOTE_JS
    assert "claw-generate" not in QUOTE_JS


def test_markdown_is_rendered_and_the_copy_is_plain() -> None:
    assert "window.PadiemUtilMarkdown" in QUOTE_JS
    assert 'markdown.render(host, value)' in QUOTE_JS
    assert "const text = plainAnswer(lastPreview && lastPreview.result_text).trim();" in QUOTE_JS
    for sink in (".innerHTML", ".outerHTML", "insertAdjacentHTML", "document.write"):
        assert sink not in QUOTE_JS, sink


def test_the_screen_has_one_primary_button_and_no_claw_secondary() -> None:
    assert 'element("button", "util-generate tool-primary"' in QUOTE_JS
    assert QUOTE_JS.count('element("button", "util-generate tool-primary"') == 1
    assert 'element("button", "util-result-button", t("copy"))' in QUOTE_JS
    assert 'element("button", "util-result-button util-result-generate", t("regenerate"))' in QUOTE_JS
    # #9663 stage 4: the secondary "continue in Claw" action is removed; the
    # work-start action on this screen is the only execution entry.
    assert "util-quote-claw" not in QUOTE_JS
    assert "clawExecute" not in QUOTE_JS
    assert 'document.getElementById("clawNavButton")' not in QUOTE_JS
    assert 'document.getElementById("clawQuoteCard")' not in QUOTE_JS
    assert 'setStatus(t("required"), "error")' in QUOTE_JS


def test_the_error_copy_is_korean_sentences_not_status_tokens() -> None:
    for key in ("authNeeded", "rateLimited", "tooLong", "generic", "invalid"):
        assert key in QUOTE_JS, key
    assert "status + " not in QUOTE_JS
    assert "`${err.status}" not in QUOTE_JS


def test_the_sheet_uses_tokens_and_responsive_guards() -> None:
    rules = parse_rules(QUOTE_CSS)
    row = [r for r in rules if ".util-quote-form .util-field-row" in r.selectors]
    assert row and declaration(row[0], "grid-template-columns") == "1fr 1fr"
    # #9663 stage 4: the secondary Claw action styles are gone with the button.
    assert find_rules_with_selector(rules, ".util-quote-claw") == []
    assert "var(--line," not in QUOTE_CSS
    assert "var(--focus-ring," not in QUOTE_CSS
    assert "@media (max-width: 720px)" in QUOTE_CSS


# ── behaviour: the real util-quote.js in a Node DOM shim ───────────────────

HARNESS = r'''
const fs = require("fs"), vm = require("vm");
const source = fs.readFileSync(process.argv[2], "utf8");
const markdownSource = fs.readFileSync(process.argv[3], "utf8");
const scenario = JSON.parse(process.env.SCENARIO || "{}");
const calls = [], copies = [], downloads = [], anchors = [];
let authState = scenario.signedOut ? { authenticated: false }
  : (scenario.auth === undefined ? { authenticated: true } : scenario.auth);

const createdTags = [];
function El(tag) {
  const node = {
    tagName: (tag || "div").toUpperCase(), id: "", className: "", type: "",
    textContent: "", value: "", rows: 0, required: false, placeholder: "",
    hidden: false, disabled: false, focused: false, noValidate: false,
    children: [], attrs: {}, listeners: {},
    addEventListener(type, fn) { this.listeners[type] = fn; },
    setAttribute(k, v) { this.attrs[k] = v; if (k === "id") this.id = String(v); },
    getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; },
    appendChild(n) { this.children.push(n); n.parentElement = this; return n; },
    replaceChildren(...ns) { this.children.length = 0; ns.forEach((n) => this.appendChild(n)); },
    remove() { if (this.parentElement) { const sibs = this.parentElement.children; const i = sibs.indexOf(this); if (i >= 0) sibs.splice(i, 1); } },
    focus() { this.focused = true; },
    click() { if (this.listeners.click) this.listeners.click({ target: this }); },
    querySelector(sel) { return find(this, sel); },
    querySelectorAll(sel) { return findAll(this, sel); },
  };
  return node;
}
function walk(el, fn) { if (!el) return; fn(el); (el.children || []).forEach((c) => walk(c, fn)); }
function matches(el, sel) {
  if (!sel) return false;
  if (sel.charAt(0) === ".") return String(el.className).split(/\s+/).indexOf(sel.slice(1)) >= 0;
  if (sel.charAt(0) === "#") return el.id === sel.slice(1);
  const attr = /^\[([a-zA-Z-]+)(?:="([^"]*)")?\]$/.exec(sel);
  if (attr) {
    const value = el.getAttribute(attr[1]);
    if (value === null) return false;
    return attr[2] === undefined || value === attr[2];
  }
  return el.tagName === String(sel).toUpperCase();
}
function find(root, sel) { let out = null; walk(root, (e) => { if (!out && e !== root && matches(e, sel)) out = e; }); return out; }
function findAll(root, sel) { const out = []; walk(root, (e) => { if (e !== root && matches(e, sel)) out.push(e); }); return out; }
function text(root) { let out = ""; walk(root, (e) => { if (typeof e.textContent === "string") out += e.textContent + "\n"; }); return out; }

function namedButton(id, mark) {
  const button = El("button"); button.id = id;
  button.addEventListener("click", () => calls.push(mark));
  return button;
}
const loginButton = namedButton("loginButton", "login-button");
const clawNav = namedButton("clawNavButton", "claw-nav");
const clawCard = namedButton("clawQuoteCard", "claw-card");
const byId = { loginButton, clawNavButton: clawNav, clawQuoteCard: clawCard };

const document = {
  readyState: "complete",
  documentElement: { lang: scenario.lang || "ko" },
  body: El("body"),
  createElement: (tag) => { createdTags.push(String(tag).toLowerCase()); const node = El(tag); if (String(tag).toLowerCase() === "a") anchors.push(node); return node; },
  createTextNode: (value) => { const node = El("#text"); node.textContent = String(value); return node; },
  getElementById: (id) => byId[id] || null,
  addEventListener: () => {},
};

const PREVIEW_MARKDOWN = "# 견적서 초안 요약\n\n- 요청 채널: kakao\n- 요청자: 테스트 고객\n\n## 견적서 초안 (DRAFT)\n\n- **필수** 항목 확인\n- 두 번째 항목\n\n| 품목 | 수량 |\n|---|---|\n| 요청 품목 | 1 |\n";
function okResponse(spec) {
  const preview = {
    title: spec && spec.title ? spec.title : "견적서 초안 (DRAFT) — 테스트 고객",
    result_text: spec && spec.result_text !== undefined ? spec.result_text : PREVIEW_MARKDOWN,
    memory_proposals: [],
  };
  return Promise.resolve({
    ok: true, status: 200,
    headers: { get: () => "application/json" },
    json: () => Promise.resolve({ ok: true, preview: preview }),
  });
}
function failResponse(spec) {
  return Promise.resolve({
    ok: false, status: spec.status || 500,
    headers: { get: () => "application/json" },
    json: () => Promise.resolve({ error: { code: spec.code || "invalid_request" } }),
  });
}
function jsonResponse(status, payload) {
  return Promise.resolve({
    ok: status >= 200 && status < 300, status: status,
    headers: { get: () => "application/json" },
    json: () => Promise.resolve(payload),
  });
}
let pendingResolve = null;
let pendingDecisionResolve = null;
function executeResponse(spec) {
  if (spec && Array.isArray(spec.queue)) {
    const next = spec.queue.length ? spec.queue.shift() : {};
    return executeResponse(next);
  }
  if (spec && spec.pending) {
    return new Promise((resolve) => { pendingResolve = resolve; });
  }
  if (spec && spec.status && spec.status !== 200) {
    return jsonResponse(spec.status, { ok: false, error: { code: spec.code || "", message: "" } });
  }
  if (spec && spec.throw) {
    return Promise.reject(new Error("network"));
  }
  if (spec && spec.waiting) {
    return jsonResponse(200, { ok: true, result: { request_id: "run_waiting1", channel: "email", action: "order_draft", title: "승인 대기", result_text: null, status: "waiting_approval", approval_required: true, continuation_ref: "cont_fake1" } });
  }
  return jsonResponse(200, { ok: true, result: { request_id: "run_done1", channel: "email", action: "order_draft", title: "실행 결과", result_text: "# 실행 결과\\n\\n- 완료된 항목", status: "succeeded", artifact: { document_id: "doc_0123456789abcdef0123456789abcdef", filename: "order.docx", media_type: "application/vnd.openxmlformats-officedocument.wordprocessingml.document", byte_length: 10 } } });
}
function decisionResponse(spec) {
  if (spec && Array.isArray(spec.queue)) {
    const next = spec.queue.length ? spec.queue.shift() : {};
    return decisionResponse(next);
  }
  if (spec && spec.pending) {
    return new Promise((resolve) => { pendingDecisionResolve = resolve; });
  }
  if (spec && spec.status && spec.status !== 200) {
    return jsonResponse(spec.status, { ok: false, error: { code: spec.code || "", message: "" } });
  }
  if (spec && spec.cancelled) {
    return jsonResponse(200, { ok: true, result: { run_id: "run_waiting1", status: "cancelled", approval_required: false, result_text: "승인이 거절되었습니다." } });
  }
  return jsonResponse(200, { ok: true, result: { run_id: "run_waiting1", status: "succeeded", approval_required: false, result_text: "# 승인 후 결과\\n\\n- 승인된 항목" } });
}
function artifactResponse() {
  return Promise.resolve({ ok: true, status: 200, blob: () => Promise.resolve(new FakeBlob(["docx-bytes"], { type: "application/vnd.openxmlformats-officedocument.wordprocessingml.document" })) });
}
const requests = [];
const responses = Array.isArray(scenario.responses) ? scenario.responses.slice() : [];
function fetchStub(url, init) {
  requests.push({ url: url, init: init, body: JSON.parse((init && init.body) || "{}") });
  const key = String(url);
  if (key.indexOf("/manual-intake/execute") >= 0) return executeResponse(scenario.execute || {});
  if (key.indexOf("/approvals/decision") >= 0) return decisionResponse(scenario.decision || {});
  if (key.indexOf("/manual-intake/artifact/") >= 0) return artifactResponse();
  const spec = responses.length ? responses.shift() : { status: 200 };
  if (spec.throw) return Promise.reject(new Error("network"));
  if (spec.status && spec.status !== 200) return failResponse(spec);
  return okResponse(spec);
}
const listeners = {};
const dispatched = [];
const windowObj = {
  fetch: fetchStub,
  addEventListener: (type, fn) => { listeners[type] = fn; },
  dispatchEvent: (event) => { dispatched.push(event && event.type); return true; },
  CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init && init.detail; } },
  PadiemAuthSession: { get: () => authState },
  PadiemAnswerCopy: { copyText: (value) => { copies.push(value); return Promise.resolve(true); } },
};
class FakeBlob { constructor(parts, opts) { this.parts = parts; this.type = (opts && opts.type) || ""; } }
const intervals = new Map();
let nextIntervalId = 1;
function tickIntervals(count) { for (let i = 0; i < count; i += 1) { Array.from(intervals.values()).forEach((entry) => entry.fn()); } }
function countOccurrences(haystack, needle) { return haystack.split(needle).length - 1; }
const sandbox = { document: document, window: windowObj, console: console, setTimeout: () => 0, clearTimeout: () => {}, setInterval: (fn, ms) => { const id = nextIntervalId; nextIntervalId += 1; intervals.set(id, { fn: fn, ms: ms }); return id; }, clearInterval: (id) => { intervals.delete(id); }, CustomEvent: windowObj.CustomEvent, Blob: FakeBlob, URL: { createObjectURL: (blob) => { downloads.push(blob); return "blob:fake-1"; }, revokeObjectURL: () => {} } };
sandbox.globalThis = sandbox;
vm.createContext(sandbox);
vm.runInContext(markdownSource, sandbox, { filename: "util-tools-markdown.js" });
vm.runInContext(source, sandbox, { filename: "util-quote.js" });

const api = windowObj.PadiemUtilQuote;
const result = { ok: true, checks: {}, requests: requests, text: "" };
function check(name, cond) { result.checks[name] = Boolean(cond); if (!cond) result.ok = false; }
function tick() { return new Promise((resolve) => setImmediate(resolve)); }

(async () => {
  check("api", Boolean(api) && typeof api.mount === "function");

  if (scenario.signedOut) {
    const host = El("div"); host.className = "util-tool-body";
    check("mount_signed_out", api.mount(host) === true);
    check("gate_shown", Boolean(find(host, ".util-gate")) && !find(host, ".util-form"));
    check("gate_says_login", /로그인/.test(text(host)));
    find(host, ".util-gate-login").click();
    check("gate_opens_chat_login", calls.indexOf("login-button") >= 0);
    authState = { authenticated: true };
    listeners["padiem:auth-state"]();
    check("auth_event_remounts_form", Boolean(find(host, ".util-form")) && !find(host, ".util-gate"));
    console.log(JSON.stringify(result));
    return;
  }

  if (scenario.waitJourney) {
    const host = El("div"); host.className = "util-tool-body";
    check("wait_mount", api.mount(host) === true);
    const form = find(host, ".util-form");
    find(host, "#utilQuoteField-content").value = "A상사에서 10박스 견적 요청";
    form.listeners.submit({ preventDefault() {} });
    await tick(); await tick();
    const workBtn = find(host, "[data-util-work-start]");
    check("wait_work_present", Boolean(workBtn) && workBtn.disabled === false);
    const waitElNow = () => find(host, "#utilQuoteWorkWait");
    workBtn.click();
    await tick(); await tick();
    check("wait_timer_started", intervals.size === 1);
    check("wait_hidden_before_first_tick", Boolean(waitElNow()) && waitElNow().hidden === true);
    const longCopy = "PC에서 작업 중입니다. 오래 걸리면 실행 이력에서 결과를 확인할 수 있습니다.";
    tickIntervals(3);
    check("wait_elapsed_grows", Boolean(waitElNow()) && waitElNow().textContent === "3초 경과" && waitElNow().hidden === false);
    check("wait_no_long_guidance_before_threshold", countOccurrences(text(host), longCopy) === 0);
    tickIntervals(17);
    check("wait_elapsed_at_threshold", Boolean(waitElNow()) && waitElNow().textContent === "20초 경과");
    check("wait_long_guidance_once_at_threshold", countOccurrences(text(host), longCopy) === 1);
    tickIntervals(5);
    check("wait_elapsed_keeps_growing", Boolean(waitElNow()) && waitElNow().textContent === "25초 경과");
    check("wait_long_guidance_still_once", countOccurrences(text(host), longCopy) === 1);
    check("wait_status_still_busy", Boolean(find(host, "#utilQuoteStatus")) && find(host, "#utilQuoteStatus").hidden === false);
    const waitMode = scenario.waitJourney.mode || "success";
    if (waitMode === "authLoss") {
      authState = { authenticated: false };
      listeners["padiem:auth-state"]();
      check("wait_timer_stopped_on_auth_loss", intervals.size === 0);
      check("wait_auth_loss_shows_gate", Boolean(find(host, ".util-gate")));
      pendingResolve({ ok: true, status: 200, headers: { get: () => "application/json" }, json: () => Promise.resolve({ ok: true, result: { request_id: "run_waiting1", channel: "email", action: "order_draft", title: "승인 대기", result_text: null, status: "waiting_approval", approval_required: true, continuation_ref: "cont_fake1" } }) });
      pendingResolve = null;
      await tick(); await tick();
      tickIntervals(3);
      const freshWait = find(host, "#utilQuoteWorkWait");
      check("wait_stale_completion_no_repaint", Boolean(find(host, ".util-gate")) && !find(host, "[data-util-work-approve]"));
      check("wait_stale_timer_stays_stopped", intervals.size === 0 && (!freshWait || (freshWait.hidden === true && String(freshWait.textContent || "") === "")));
      result.text = text(host);
      console.log(JSON.stringify(result));
      return;
    }
    if (waitMode === "navigateAway") {
      if (listeners["padiem:util-route"]) listeners["padiem:util-route"]({ type: "padiem:util-route", detail: { screen: "list" } });
      check("wait_timer_stopped_on_navigation", intervals.size === 0);
      const host2 = El("div"); host2.className = "util-tool-body";
      check("wait_navigation_mounts_fresh", api.mount(host2) === true && Boolean(find(host2, ".util-form")));
      pendingResolve({ ok: true, status: 200, headers: { get: () => "application/json" }, json: () => Promise.resolve({ ok: true, result: { request_id: "run_waiting1", channel: "email", action: "order_draft", title: "승인 대기", result_text: null, status: "waiting_approval", approval_required: true, continuation_ref: "cont_fake1" } }) });
      pendingResolve = null;
      await tick(); await tick();
      tickIntervals(3);
      check("wait_navigation_stale_no_repaint", !find(host2, "[data-util-work-approve]") && intervals.size === 0);
      const freshWait2 = find(host2, "#utilQuoteWorkWait");
      check("wait_navigation_fresh_wait_hidden", Boolean(freshWait2) && freshWait2.hidden === true && String(freshWait2.textContent || "") === "");
      result.text = text(host2);
      console.log(JSON.stringify(result));
      return;
    }
    if (waitMode === "fail") {
      pendingResolve({ ok: false, status: 403, headers: { get: () => "application/json" }, json: () => Promise.resolve({ ok: false, error: { code: "canonical_b54_session_unavailable", message: "" } }) });
      pendingResolve = null;
      await tick(); await tick();
      check("wait_timer_stopped_after_failure", intervals.size === 0);
      check("wait_cleared_after_failure", Boolean(waitElNow()) && waitElNow().hidden === true && String(waitElNow().textContent || "") === "");
      check("wait_failure_shows_permission_copy", /실행할 권한이 아직 없습니다/.test(text(host)) && !/다시 로그인/.test(text(host)));
      tickIntervals(3);
      check("wait_failure_timer_stays_stopped", intervals.size === 0 && Boolean(waitElNow()) && waitElNow().hidden === true);
      result.text = text(host);
      console.log(JSON.stringify(result));
      return;
    }
    pendingResolve({ ok: true, status: 200, headers: { get: () => "application/json" }, json: () => Promise.resolve({ ok: true, result: { request_id: "run_done1", channel: "email", action: "order_draft", title: "실행 결과", result_text: "실행 결과 본문", status: "succeeded" } }) });
    pendingResolve = null;
    await tick(); await tick();
    check("wait_timer_stopped_after_success", intervals.size === 0);
    check("wait_cleared_after_success", Boolean(waitElNow()) && waitElNow().hidden === true && String(waitElNow().textContent || "") === "");
    check("wait_result_rendered", text(host).indexOf("실행 결과") >= 0);
    tickIntervals(3);
    check("wait_timer_stays_stopped_after_success", intervals.size === 0 && Boolean(waitElNow()) && waitElNow().hidden === true && countOccurrences(text(host), longCopy) === 0);
    result.text = text(host);
    console.log(JSON.stringify(result));
    return;
  }

  if (scenario.workJourney) {
    const host = El("div"); host.className = "util-tool-body";
    check("journey_mount", api.mount(host) === true);
    const form = find(host, ".util-form");
    const content = find(host, "#utilQuoteField-content");
    const channel = find(host, "#utilQuoteField-channel");
    const action = find(host, "#utilQuoteField-action");
    const sender = find(host, "#utilQuoteField-sender_hint");
    content.value = "A상사에서 10박스 견적 요청";
    if (channel) channel.value = "email";
    if (action) action.value = "order";
    if (sender) sender.value = "A상사 담당자";
    form.listeners.submit({ preventDefault() {} });
    await tick(); await tick();
    const workBtn = find(host, "[data-util-work-start]");
    check("journey_work_present", Boolean(workBtn) && workBtn.disabled === false);
    const execReqs = () => requests.filter(r => String(r.url).indexOf("/manual-intake/execute") >= 0);
    workBtn.click();
    await tick(); await tick();
    check("journey_first_execute_sent", execReqs().length === 1);
    result.journeyFirstText = text(host);
    if (scenario.workJourney.pending) {
      check("journey_working_text", /실제 작업을 시작하는 중/.test(text(host)));
      const statusEl = find(host, "#utilQuoteStatus");
      check("journey_status_exact_working", Boolean(statusEl) && statusEl.textContent === "실제 작업을 시작하는 중…" && statusEl.hidden === false);
      check("journey_no_elapsed_claim", Boolean(statusEl) && !/[0-9%{]/.test(String(statusEl.textContent || "")));
      check("journey_work_disabled", workBtn.disabled === true);
      const primaryBtn = find(host, ".util-generate");
      const copyBtnNow = find(host, "[data-util-copy]");
      check("journey_controls_disabled_while_pending", Boolean(primaryBtn) && primaryBtn.disabled === true && Boolean(copyBtnNow) && copyBtnNow.disabled === true);
      workBtn.click();
      await tick(); await tick();
      check("journey_duplicate_blocked", execReqs().length === 1);
      check("journey_no_polling_while_pending", requests.length === 2);
      if (scenario.workJourney.authLossDuringPending) {
        authState = { authenticated: false };
        listeners["padiem:auth-state"]();
        check("journey_auth_loss_pending_shows_gate", Boolean(find(host, ".util-gate")) && !find(host, ".util-form"));
        pendingResolve({ ok: true, status: 200, headers: { get: () => "application/json" }, json: () => Promise.resolve({ ok: true, result: { request_id: "run_waiting1", channel: "email", action: "order_draft", title: "승인 대기", result_text: null, status: "waiting_approval", approval_required: true, continuation_ref: "cont_fake1" } }) });
        pendingResolve = null;
        await tick(); await tick();
        check("journey_stale_completion_no_repaint", Boolean(find(host, ".util-gate")) && !find(host, "[data-util-work-approve]") && !find(host, ".util-form"));
        check("journey_stale_completion_no_extra_post", execReqs().length === 1);
        if (scenario.workJourney.relogin) {
          authState = { authenticated: true };
          listeners["padiem:auth-state"]();
          check("journey_relogin_form_present", Boolean(find(host, ".util-form")));
          check("journey_relogin_no_stale_approval", !find(host, "[data-util-work-approve]"));
          const reloginWork = find(host, "[data-util-work-start]");
          check("journey_relogin_work_disabled_until_draft", Boolean(reloginWork) && reloginWork.disabled === true);
        }
        result.text = text(host);
        console.log(JSON.stringify(result));
        return;
      }
      if (scenario.workJourney.navigateAway) {
        const host2 = El("div"); host2.className = "util-tool-body";
        check("journey_navigation_mounts_fresh_screen", api.mount(host2) === true && Boolean(find(host2, ".util-form")));
        const freshWork = find(host2, "[data-util-work-start]");
        check("journey_navigation_fresh_no_working_state", Boolean(freshWork) && freshWork.disabled === true && !/실제 작업을 시작하는 중/.test(text(host2)));
        pendingResolve({ ok: true, status: 200, headers: { get: () => "application/json" }, json: () => Promise.resolve({ ok: true, result: { request_id: "run_waiting1", channel: "email", action: "order_draft", title: "승인 대기", result_text: null, status: "waiting_approval", approval_required: true, continuation_ref: "cont_fake1" } }) });
        pendingResolve = null;
        await tick(); await tick();
        check("journey_navigation_stale_no_repaint", !find(host2, "[data-util-work-approve]") && !/실제 작업을 시작하는 중/.test(text(host2)));
        check("journey_navigation_no_extra_post", execReqs().length === 1);
        const content2 = find(host2, "#utilQuoteField-content");
        content2.value = "새 화면 견적 요청";
        const beforeNavPreview = requests.length;
        find(host2, ".util-form").listeners.submit({ preventDefault() {} });
        await tick(); await tick();
        const navWork = find(host2, "[data-util-work-start]");
        check("journey_navigation_new_screen_usable", requests.length === beforeNavPreview + 1 && Boolean(navWork) && navWork.disabled === false);
        result.text = text(host2);
        console.log(JSON.stringify(result));
        return;
      }
      pendingResolve({ ok: true, status: 200, headers: { get: () => "application/json" }, json: () => Promise.resolve({ ok: true, result: { request_id: "run_waiting1", channel: "email", action: "order_draft", title: "승인 대기", result_text: null, status: "waiting_approval", approval_required: true, continuation_ref: "cont_fake1" } }) });
      pendingResolve = null;
      await tick(); await tick();
      check("journey_approval_after_release", Boolean(find(host, "[data-util-work-approve]")));
      if (scenario.workJourney.authLoss) {
        authState = { authenticated: false };
        listeners["padiem:auth-state"]();
        check("journey_auth_loss_clears_approval", !find(host, "[data-util-work-approve]"));
        check("journey_auth_loss_shows_gate", Boolean(find(host, ".util-gate")));
      }
    } else {
      check("journey_work_reenabled", workBtn.disabled === false);
      content.value = "재작성한 초안";
      workBtn.click();
      await tick(); await tick();
      check("journey_retry_sent", execReqs().length === 2);
      check("journey_retry_uses_current_value", execReqs().length === 2 && execReqs()[1].body.content === "재작성한 초안");
      const output = find(host, "#utilQuoteOutput");
      check("journey_retry_result_rendered", Boolean(output) && text(output).indexOf("실행 결과") >= 0);
      const doneStatus = find(host, "#utilQuoteStatus");
      check("journey_success_clears_working", Boolean(doneStatus) && doneStatus.hidden === true && String(doneStatus.textContent || "").indexOf("실제 작업을 시작하는 중") < 0);
    }
    result.text = text(host);
    console.log(JSON.stringify(result));
    return;
  }

  const host = El("div"); host.className = "util-tool-body";
  check("mount", api.mount(host) === true);
  check("marks_host", host.getAttribute("data-util-mounted") === "form");
  const form = find(host, ".util-form");
  check("form_present", Boolean(form));
  const resultButtons = findAll(find(host, ".util-result-actions"), "button");
  check("result_empty_controls_off", resultButtons.length >= 3 && resultButtons.every(b => b.disabled));
  const generate = find(host, ".util-generate");
  check("one_primary_generate", Boolean(generate) && generate.type === "submit");
  const content = find(host, "#utilQuoteField-content");
  check("required_field_is_native_required", Boolean(content) && content.required === true);
  check("request_max_length", content && content.maxLength === 12000);

  form.listeners.submit({ preventDefault() {} });
  await tick();
  check("empty_submit_blocked", requests.length === 0);
  check("empty_submit_says_required", /받은 원문/.test(text(host)) || scenario.lang === "en");

  content.value = "A상사에서 10박스 견적 요청";
  const channel = find(host, "#utilQuoteField-channel");
  const action = find(host, "#utilQuoteField-action");
  const sender = find(host, "#utilQuoteField-sender_hint");
  if (channel) channel.value = "email";
  if (action) action.value = "order";
  if (sender) sender.value = "A상사 담당자";
  form.listeners.submit({ preventDefault() {} });
  await tick();
  check("one_request", requests.length === 1);
  const sent = requests[0] || { body: {} };
  check("posts_the_preview_wrapper", sent.url === "/api/util/quote/preview");
  check("posts_with_credentials", sent.init && sent.init.credentials === "include");
  check("posts_required_accept", sent.init && sent.init.headers && sent.init.headers.Accept === "application/json");
  check("sends_content", sent.body.content === "A상사에서 10박스 견적 요청");
  check("sends_channel", sent.body.channel === "email");
  check("sends_action", sent.body.action === "order");
  check("sends_sender_hint", sent.body.sender_hint === "A상사 담당자");

  if (scenario.errorStatus) {
    check("error_has_no_status_token", text(host).indexOf(String(scenario.errorStatus)) < 0);
    check("error_is_a_korean_sentence", /[가-힣]/.test(text(host)) || scenario.lang === "en");
    result.text = text(host);
    console.log(JSON.stringify(result));
    return;
  }

  const output = find(host, "#utilQuoteOutput");
  const res = find(host, "#utilQuoteResult");
  check("result_visible", res && res.hidden === false);
  check("result_controls_stay_enabled", resultButtons.length >= 3 && resultButtons.every(b => !b.disabled)
    && find(host, ".util-result-actions") === find(res, ".util-result-actions"));
  check("result_title",  /견적서 초안|Quote draft/.test(text(host)));
  check("md_heading", Boolean(find(output, "h5")));
  check("md_list", Boolean(find(output, "ul")));
  check("md_no_markers_on_screen", text(output).indexOf("##") < 0 && text(output).indexOf("**") < 0);
  check("md_script_not_inserted", createdTags.indexOf("script") < 0);

  find(host, "[data-util-copy]").click();
  await tick();
  const copied = copies[0] || "";
  check("copy_uses_the_shared_module", copies.length === 1);
  check("copy_plain_no_markers", copied.indexOf("##") < 0 && copied.indexOf("**") < 0);
  check("copy_keeps_bullets", copied.indexOf("• ") >= 0);
  check("copy_feedback", /복사됨|Copied/.test(text(host)));

  const downloadBtn = find(host, "[data-util-download]");
  check("download_button_present", Boolean(downloadBtn));
  check("download_enabled_with_result", Boolean(downloadBtn) && downloadBtn.disabled === false);
  if (downloadBtn) downloadBtn.click();
  await tick();
  const blobText = downloads.length ? downloads[0].parts.join("") : "";
  check("download_one_file", downloads.length === 1 && anchors.length === 1);
  check("download_filename_by_action", anchors.length === 1 && anchors[0].download === "발주서 초안.txt");
  check("download_plain_no_markers", blobText.indexOf("##") < 0 && blobText.indexOf("**") < 0);
  check("download_keeps_bullets", blobText.indexOf("• ") >= 0);

  find(host, "[data-util-regenerate]").click();
  await tick();
  check("regenerate_requests_again", requests.length === 2);

  check("claw_secondary_absent", find(host, "[data-util-claw]") === null);

  const workBtn = find(host, "[data-util-work-start]");
  check("work_button_present", Boolean(workBtn));
  check("work_enabled_with_result", Boolean(workBtn) && workBtn.disabled === false);
  if (workBtn) workBtn.click();
  await tick(); await tick();
  const execReq = requests.find(r => String(r.url).indexOf("/manual-intake/execute") >= 0);
  check("work_posts_execute", Boolean(execReq));
  check("work_payload_from_form", Boolean(execReq) && execReq.body.content === "A상사에서 10박스 견적 요청" && execReq.body.channel === "email" && execReq.body.action === "order" && execReq.body.sender_hint === "A상사 담당자");
  check("work_payload_no_tier_or_conversation", Boolean(execReq) && execReq.body.tier === undefined && execReq.body.conversation_id === undefined);
  if (scenario.execute && scenario.execute.waiting) {
    check("work_waiting_shows_approval", Boolean(find(host, "[data-util-work-approve]")) && Boolean(find(host, "[data-util-work-deny]")));
    check("work_waiting_keeps_preview", text(output).indexOf("견적서 초안") >= 0);
    check("work_waiting_no_artifact_yet", !find(host, "[data-util-work-artifact]"));
    const cancelled = Boolean(scenario.decision && scenario.decision.cancelled);
    const beforeDecision = requests.length;
    const approveBtnNow = find(host, "[data-util-work-approve]");
    const denyBtnNow = find(host, "[data-util-work-deny]");
    const approvalBoxNow = find(host, ".util-work-approval");
    const approvalStatusNow = approvalBoxNow ? find(approvalBoxNow, ".util-status") : null;
    check("approval_status_silent_until_action", Boolean(approvalStatusNow) && approvalStatusNow.hidden === true && String(approvalStatusNow.textContent || "") === "");
    const decisionBtn = find(host, cancelled ? "[data-util-work-deny]" : "[data-util-work-approve]");
    decisionBtn.click();
    await tick(); await tick();
    if (scenario.decision && scenario.decision.pending) {
      check("approval_busy_disables_both", Boolean(approveBtnNow) && approveBtnNow.disabled === true && Boolean(denyBtnNow) && denyBtnNow.disabled === true);
      check("approval_busy_shows_processing", Boolean(approvalStatusNow) && /승인을 처리하는 중/.test(String(approvalStatusNow.textContent || "")));
      decisionBtn.click();
      await tick(); await tick();
      check("approval_single_flight", requests.filter(r => String(r.url).indexOf("/approvals/decision") >= 0).length === 1);
      if (scenario.decision.authLossDuringPending) {
        authState = { authenticated: false };
        listeners["padiem:auth-state"]();
        check("approval_auth_loss_shows_gate", Boolean(find(host, ".util-gate")) && !find(host, "[data-util-work-approve]"));
        pendingDecisionResolve({ ok: true, status: 200, headers: { get: () => "application/json" }, json: () => Promise.resolve({ ok: true, result: { run_id: "run_waiting1", status: "succeeded", approval_required: false, result_text: "# 승인 후 결과\\n\\n- 승인된 항목" } }) });
        pendingDecisionResolve = null;
        await tick(); await tick();
        check("approval_stale_decision_no_repaint", Boolean(find(host, ".util-gate")) && !find(host, "[data-util-work-approve]") && text(host).indexOf("승인 후 결과") < 0);
        check("approval_stale_decision_no_extra_post", requests.filter(r => String(r.url).indexOf("/approvals/decision") >= 0).length === 1);
        if (scenario.decision.relogin) {
          authState = { authenticated: true };
          listeners["padiem:auth-state"]();
          check("approval_relogin_fresh_form_no_stale_controls", Boolean(find(host, ".util-form")) && !find(host, "[data-util-work-approve]"));
        }
        result.text = text(host);
        console.log(JSON.stringify(result));
        return;
      }
      pendingDecisionResolve({ ok: true, status: 200, headers: { get: () => "application/json" }, json: () => Promise.resolve({ ok: true, result: { run_id: "run_waiting1", status: "succeeded", approval_required: false, result_text: "# 승인 후 결과\\n\\n- 승인된 항목" } }) });
      pendingDecisionResolve = null;
      await tick(); await tick();
    }
    if (scenario.decision && scenario.decision.status && scenario.decision.status !== 200) {
      const failBox = find(host, ".util-work-approval");
      const failStatus = failBox ? find(failBox, ".util-status") : null;
      check("approval_error_state", Boolean(failStatus) && /승인 처리에 실패했습니다/.test(String(failStatus.textContent || "")));
      const failApprove = find(host, "[data-util-work-approve]");
      const failDeny = find(host, "[data-util-work-deny]");
      check("approval_busy_released_on_error", Boolean(failApprove) && failApprove.disabled === false && Boolean(failDeny) && failDeny.disabled === false);
      check("approval_error_single_post", requests.filter(r => String(r.url).indexOf("/approvals/decision") >= 0).length === 1);
      result.text = text(host);
      console.log(JSON.stringify(result));
      return;
    }
    const decReq = requests.slice(beforeDecision).find(r => String(r.url).indexOf("/approvals/decision") >= 0);
    check("approval_posts_decision", Boolean(decReq) && decReq.body.decision === (cancelled ? "deny" : "approve") && decReq.body.run_id === "run_waiting1");
    check("approval_result_rendered", text(output).indexOf("승인 후 결과") >= 0 || text(output).indexOf("승인이 거절되었습니다") >= 0);
    check("approval_box_closed_after_terminal", find(host, "[data-util-work-approve]") === null);
  } else {
    check("work_result_rendered", text(output).indexOf("실행 결과") >= 0);
    const artBtn = find(host, "[data-util-work-artifact]");
    check("work_artifact_button_present", Boolean(artBtn));
    if (artBtn) artBtn.click();
    await tick(); await tick();
    check("work_artifact_fetched", requests.some(r => String(r.url).indexOf("/manual-intake/artifact/") >= 0));
    check("work_artifact_downloaded", anchors.some(a => a.download === "order.docx"));
  }

  result.text = text(host);
  console.log(JSON.stringify(result));
})();
'''


def _run_harness(scenario: dict) -> dict:
    node = shutil.which("node")
    assert node, "node runtime is required for the util-quote harness"
    with tempfile.TemporaryDirectory() as tmp:
        harness = Path(tmp) / "util_quote_harness.js"
        harness.write_text(HARNESS, encoding="utf-8")
        env = dict(os.environ)
        env["SCENARIO"] = json.dumps(scenario)
        completed = subprocess.run(
            [node, str(harness), str(STATIC / "util-quote.js"),
             str(STATIC / "util-tools-markdown.js")],
            capture_output=True, text=True, encoding="utf-8", env=env, check=False,
        )
    assert completed.stdout.strip(), completed.stdout + completed.stderr
    return json.loads(completed.stdout.strip().splitlines()[-1])


def _assert_checks(result: dict, names) -> None:
    assert result["ok"] is True, {k: v for k, v in result["checks"].items() if not v}
    for name in names:
        assert result["checks"].get(name) is True, name


def test_behaviour_quote_preview_copy_regenerate_and_claw_secondary() -> None:
    result = _run_harness({})
    _assert_checks(result, (
        "api", "mount", "marks_host", "form_present", "one_primary_generate",
        "required_field_is_native_required", "request_max_length",
        "empty_submit_blocked", "empty_submit_says_required",
        "one_request", "posts_the_preview_wrapper", "posts_with_credentials",
        "posts_required_accept", "sends_content", "sends_channel", "sends_action",
        "sends_sender_hint", "result_visible", "result_title", "md_heading", "md_list",
        "md_no_markers_on_screen", "md_script_not_inserted", "copy_uses_the_shared_module",
        "copy_plain_no_markers", "copy_keeps_bullets", "copy_feedback",
        "download_button_present", "download_enabled_with_result", "download_one_file",
        "download_filename_by_action", "download_plain_no_markers", "download_keeps_bullets",
        "regenerate_requests_again", "claw_secondary_absent",
        "work_button_present", "work_enabled_with_result", "work_posts_execute",
        "work_payload_from_form", "work_payload_no_tier_or_conversation",
        "work_result_rendered", "work_artifact_button_present", "work_artifact_fetched",
        "work_artifact_downloaded",
    ))


def test_behaviour_signed_out_shows_the_login_gate() -> None:
    result = _run_harness({"signedOut": True})
    _assert_checks(result, ("mount_signed_out", "gate_shown", "gate_says_login",
                            "gate_opens_chat_login", "auth_event_remounts_form"))


def test_behaviour_refusals_read_as_sentences() -> None:
    for status, code, sentence in (
        (401, "unauthorized", "로그인이 필요합니다"),
        (429, "rate_limited", "잠시 후"),
        (400, "content_too_long", "너무 깁니다"),
        (500, "preview_generation_failed", "다시 시도"),
    ):
        result = _run_harness({"errorStatus": status,
                               "responses": [{"status": status, "code": code}]})
        _assert_checks(result, ("error_has_no_status_token", "error_is_a_korean_sentence"))
        assert sentence in result["text"], (status, result["text"])


def test_behaviour_work_start_waits_for_approval() -> None:
    result = _run_harness({"execute": {"waiting": True}})
    _assert_checks(result, (
        "work_button_present", "work_posts_execute",
        "work_waiting_shows_approval", "work_waiting_keeps_preview",
        "work_waiting_no_artifact_yet", "approval_status_silent_until_action",
        "approval_posts_decision",
        "approval_result_rendered", "approval_box_closed_after_terminal",
    ))


def test_behaviour_work_start_deny_renders_refusal() -> None:
    result = _run_harness({"execute": {"waiting": True},
                           "decision": {"cancelled": True}})
    _assert_checks(result, (
        "work_waiting_shows_approval", "approval_status_silent_until_action",
        "approval_posts_decision",
        "approval_result_rendered", "approval_box_closed_after_terminal",
    ))
    assert "승인이 거절되었습니다" in result["text"]


# #9663 stage 4 follow-up (#9782): the deleted manual-form journeys ported to
# the util work-start lane. What the util lane shows instead of the removed
# form machinery (elapsed clock, long-wait announcements, Retry-After
# cooldown, uncertain-outcome latch): while pending, only the static polite
# status "실제 작업을 시작하는 중…" with every control disabled; on failure
# one error sentence (401 login, 403 canonical permission, plain 403 login,
# network/other generic) and the work button immediately re-enabled for a
# manual retry that re-reads the visible values. There is no automatic
# replay and no polling; execute count always equals explicit clicks.

_JOURNEY_ALLOWED_URLS = {
    "/api/util/quote/preview",
    "/api/claw/manual-intake/execute",
}


def _assert_journey_authority(result: dict, *, execute_posts: int) -> None:
    urls = [r["url"] for r in result["requests"]]
    assert set(urls) <= _JOURNEY_ALLOWED_URLS, urls
    posts = [r for r in result["requests"] if r["url"] == "/api/claw/manual-intake/execute"]
    assert len(posts) == execute_posts, posts
    assert all((r.get("init") or {}).get("method") == "POST" for r in posts), posts


def test_behaviour_work_403_canonical_shows_permission_copy_and_retry_uses_current_value() -> None:
    result = _run_harness({"workJourney": {},
                           "execute": {"queue": [
                               {"status": 403, "code": "canonical_b54_session_unavailable"}, {}]}})
    _assert_checks(result, ("journey_mount", "journey_work_present",
                            "journey_first_execute_sent", "journey_work_reenabled",
                            "journey_retry_sent", "journey_retry_uses_current_value",
                            "journey_retry_result_rendered", "journey_success_clears_working"))
    first = result.get("journeyFirstText") or ""
    assert "이 계정은 PC 작업을 실행할 권한이 아직 없습니다" in first, first
    assert "다시 로그인" not in first, first
    assert "로그인이 필요합니다" not in first, first
    assert "실제 작업을 시작하는 중" not in first, first
    _assert_journey_authority(result, execute_posts=2)


def test_behaviour_work_401_shows_login_guidance() -> None:
    result = _run_harness({"workJourney": {},
                           "execute": {"queue": [
                               {"status": 401, "code": "unauthorized"}, {}]}})
    _assert_checks(result, ("journey_first_execute_sent", "journey_work_reenabled",
                            "journey_success_clears_working"))
    first = result.get("journeyFirstText") or ""
    assert "로그인이 필요합니다" in first, first
    assert "권한을 확인할 수 없습니다" not in first, first
    assert "실제 작업을 시작하는 중" not in first, first
    _assert_journey_authority(result, execute_posts=2)


def test_behaviour_work_plain_403_keeps_login_guidance() -> None:
    result = _run_harness({"workJourney": {},
                           "execute": {"queue": [
                               {"status": 403, "code": ""}, {}]}})
    _assert_checks(result, ("journey_first_execute_sent", "journey_work_reenabled"))
    first = result.get("journeyFirstText") or ""
    assert "로그인이 필요합니다" in first, first
    assert "권한을 확인할 수 없습니다" not in first, first
    _assert_journey_authority(result, execute_posts=2)


def test_behaviour_work_network_failure_shows_generic_sentence_without_automatic_replay() -> None:
    result = _run_harness({"workJourney": {},
                           "execute": {"queue": [{"throw": True}, {}]}})
    _assert_checks(result, ("journey_first_execute_sent", "journey_work_reenabled",
                            "journey_retry_sent", "journey_success_clears_working"))
    first = result.get("journeyFirstText") or ""
    assert "초안을 만들지 못했습니다" in first, first
    assert "실제 작업을 시작하는 중" not in first, first
    _assert_journey_authority(result, execute_posts=2)


def test_behaviour_work_pending_blocks_duplicate_and_auth_loss_clears() -> None:
    result = _run_harness({"workJourney": {"pending": True, "authLoss": True},
                           "execute": {"queue": [{"pending": True}]}})
    _assert_checks(result, ("journey_first_execute_sent", "journey_working_text",
                            "journey_status_exact_working", "journey_no_elapsed_claim",
                            "journey_work_disabled", "journey_controls_disabled_while_pending",
                            "journey_duplicate_blocked", "journey_no_polling_while_pending",
                            "journey_approval_after_release",
                            "journey_auth_loss_clears_approval",
                            "journey_auth_loss_shows_gate"))
    _assert_journey_authority(result, execute_posts=1)


def test_behaviour_work_pending_auth_loss_stale_completion_is_inert_and_relogin_is_fresh() -> None:
    result = _run_harness({"workJourney": {"pending": True, "authLossDuringPending": True,
                                            "relogin": True},
                           "execute": {"queue": [{"pending": True}]}})
    _assert_checks(result, ("journey_first_execute_sent", "journey_working_text",
                            "journey_status_exact_working", "journey_no_elapsed_claim",
                            "journey_duplicate_blocked", "journey_no_polling_while_pending",
                            "journey_auth_loss_pending_shows_gate",
                            "journey_stale_completion_no_repaint",
                            "journey_stale_completion_no_extra_post",
                            "journey_relogin_form_present",
                            "journey_relogin_no_stale_approval",
                            "journey_relogin_work_disabled_until_draft"))
    _assert_journey_authority(result, execute_posts=1)


def test_behaviour_work_navigation_away_clears_working_state_and_stale_completion_is_inert() -> None:
    result = _run_harness({"workJourney": {"pending": True, "navigateAway": True},
                           "execute": {"queue": [{"pending": True}]}})
    _assert_checks(result, ("journey_first_execute_sent", "journey_working_text",
                            "journey_duplicate_blocked",
                            "journey_navigation_mounts_fresh_screen",
                            "journey_navigation_fresh_no_working_state",
                            "journey_navigation_stale_no_repaint",
                            "journey_navigation_no_extra_post",
                            "journey_navigation_new_screen_usable"))
    _assert_journey_authority(result, execute_posts=1)


def test_behaviour_approval_pending_disables_both_and_blocks_duplicate() -> None:
    result = _run_harness({"execute": {"waiting": True},
                           "decision": {"pending": True}})
    _assert_checks(result, ("work_waiting_shows_approval",
                            "approval_status_silent_until_action",
                            "approval_busy_disables_both", "approval_busy_shows_processing",
                            "approval_single_flight", "approval_posts_decision",
                            "approval_result_rendered", "approval_box_closed_after_terminal"))
    decisions = [r for r in result["requests"]
                 if r["url"] == "/api/claw/approvals/decision"]
    assert len(decisions) == 1, decisions


def test_behaviour_approval_failure_shows_error_and_releases_buttons() -> None:
    result = _run_harness({"execute": {"waiting": True},
                           "decision": {"status": 500}})
    _assert_checks(result, ("approval_status_silent_until_action",
                            "approval_error_state", "approval_busy_released_on_error",
                            "approval_error_single_post"))


def test_behaviour_async_approval_decision_cannot_outlive_auth_loss() -> None:
    result = _run_harness({"execute": {"waiting": True},
                           "decision": {"pending": True, "authLossDuringPending": True,
                                        "relogin": True}})
    _assert_checks(result, ("approval_status_silent_until_action",
                            "approval_busy_disables_both", "approval_single_flight",
                            "approval_auth_loss_shows_gate",
                            "approval_stale_decision_no_repaint",
                            "approval_stale_decision_no_extra_post",
                            "approval_relogin_fresh_form_no_stale_controls"))


# #9663 follow-up: while util work runs, the screen clock shows elapsed
# seconds and, once, the long-wait guidance; the ticker is a screen timer
# only (no polling, no automatic replay) and stops on completion, failure,
# auth loss and navigation away.

def test_work_wait_copy_declared_for_both_languages() -> None:
    assert '"{seconds}초 경과"' in QUOTE_JS
    assert "PC에서 작업 중입니다. 오래 걸리면 실행 이력에서 결과를 확인할 수 있습니다." in QUOTE_JS
    assert '"{seconds}s elapsed"' in QUOTE_JS
    assert "The work is running on your PC. If it takes a while, you can check the result in run history." in QUOTE_JS
    assert "WORK_LONG_WAIT_SECONDS" in QUOTE_JS


def test_behaviour_work_wait_elapsed_grows_long_guidance_once_and_timer_stops_on_success() -> None:
    result = _run_harness({"waitJourney": {},
                           "execute": {"queue": [{"pending": True}]}})
    _assert_checks(result, ("wait_mount", "wait_work_present", "wait_timer_started",
                            "wait_hidden_before_first_tick", "wait_elapsed_grows",
                            "wait_no_long_guidance_before_threshold",
                            "wait_elapsed_at_threshold", "wait_long_guidance_once_at_threshold",
                            "wait_elapsed_keeps_growing", "wait_long_guidance_still_once",
                            "wait_status_still_busy", "wait_timer_stopped_after_success",
                            "wait_cleared_after_success", "wait_result_rendered",
                            "wait_timer_stays_stopped_after_success"))
    _assert_journey_authority(result, execute_posts=1)


def test_behaviour_work_wait_timer_stops_on_failure() -> None:
    result = _run_harness({"waitJourney": {"mode": "fail"},
                           "execute": {"queue": [{"pending": True}]}})
    _assert_checks(result, ("wait_timer_started", "wait_elapsed_grows",
                            "wait_long_guidance_once_at_threshold",
                            "wait_timer_stopped_after_failure", "wait_cleared_after_failure",
                            "wait_failure_shows_permission_copy",
                            "wait_failure_timer_stays_stopped"))
    _assert_journey_authority(result, execute_posts=1)


def test_behaviour_work_wait_timer_stops_on_auth_loss_and_stale_completion_is_inert() -> None:
    result = _run_harness({"waitJourney": {"mode": "authLoss"},
                           "execute": {"queue": [{"pending": True}]}})
    _assert_checks(result, ("wait_timer_started", "wait_elapsed_grows",
                            "wait_timer_stopped_on_auth_loss", "wait_auth_loss_shows_gate",
                            "wait_stale_completion_no_repaint",
                            "wait_stale_timer_stays_stopped"))
    _assert_journey_authority(result, execute_posts=1)


def test_behaviour_work_wait_timer_stops_on_navigation() -> None:
    result = _run_harness({"waitJourney": {"mode": "navigateAway"},
                           "execute": {"queue": [{"pending": True}]}})
    _assert_checks(result, ("wait_timer_started", "wait_elapsed_grows",
                            "wait_timer_stopped_on_navigation",
                            "wait_navigation_mounts_fresh",
                            "wait_navigation_stale_no_repaint",
                            "wait_navigation_fresh_wait_hidden"))
    _assert_journey_authority(result, execute_posts=1)
