"""#5573 — the PC scope notice is displayed live as its own line.

The web-desktop E2E gate runs this file. It loads the REAL browser module
(``apps/padiem-chat/static/pc-scope-notice.js``) in Node against a minimal DOM
double and pins the three live render points that hand it a notice: the
completed-answer render, the stream completion, and the owner-scoped recovery.

The contract under test is display only: the notice is a separate element with
its own role above the answer, an absent notice leaves the surface byte-for-byte
as it was, and the answer text never contains the notice.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
CHAT_ROOT = REPO_ROOT / "apps" / "padiem-chat"
STATIC = CHAT_ROOT / "static"
INDEX_HTML = STATIC / "index.html"
APP_JS = STATIC / "app.js"
CONVERSATION_JS = STATIC / "chat-conversation-module.js"
STREAMING_JS = STATIC / "chat-streaming-module.js"
PC_RUN_JS = STATIC / "chat-pc-run-module.js"
RECOVERY_JS = STATIC / "chat-pc-result-recovery.js"
NOTICE_JS = STATIC / "pc-scope-notice.js"

sys.path.insert(0, str(CHAT_ROOT))

from app.history import PC_SCOPE_NOTICE_LABELS  # noqa: E402


_NODE_CHECK = r"""
"use strict";
const fs = require("fs");
const path = require("path");
const assert = require("assert");

class FakeNode {
  constructor(tag) {
    this.tagName = tag.toUpperCase();
    this.children = [];
    this.className = "";
    this.attrs = {};
    this.textContent = "";
  }
  get firstChild() {
    return this.children.length ? this.children[0] : null;
  }
  insertBefore(node, ref) {
    const old = this.children.indexOf(node);
    if (old >= 0) this.children.splice(old, 1);
    const at = ref ? this.children.indexOf(ref) : -1;
    this.children.splice(at < 0 ? this.children.length : at, 0, node);
    return node;
  }
  appendChild(node) {
    this.children.push(node);
    return node;
  }
  setAttribute(name, value) {
    this.attrs[name] = value;
  }
}

globalThis.document = { createElement: (tag) => new FakeNode(tag) };

const modulePath = process.argv[2];
const notice = process.argv[3];
assert.ok(modulePath && notice, "the checker was called without its arguments");
assert.ok(fs.existsSync(modulePath), "the notice module is missing");
require(path.resolve(modulePath));

const scope = globalThis.PadiemChatPcScopeNotice;
assert.ok(scope, "PadiemChatPcScopeNotice was not installed");
assert.strictEqual(typeof scope.render, "function");

// Live stream completion: the answer paragraph is already drawn.
const content = new FakeNode("div");
const answer = new FakeNode("p");
answer.textContent = "bounded answer text";
content.appendChild(answer);
const line = scope.render(content, notice);
assert.ok(line, "a present notice was not rendered");
assert.strictEqual(line.className, "pc-scope-notice");
assert.strictEqual(line.attrs.role, "note");
assert.strictEqual(line.textContent, notice);
assert.strictEqual(content.children.length, 2);
assert.strictEqual(content.firstChild, line, "the notice must sit above the result");
assert.strictEqual(content.children[1], answer, "the answer must stay intact");
assert.strictEqual(answer.textContent, "bounded answer text");
assert.ok(!answer.textContent.includes(notice), "the notice leaked into the answer");

// A second notice updates the existing line in place and does not add a second.
const updated = scope.render(content, notice + " updated");
assert.strictEqual(updated, line);
assert.strictEqual(content.children.length, 2);
assert.strictEqual(content.firstChild, line);
assert.strictEqual(content.children[1], answer);
assert.strictEqual(line.textContent, notice + " updated");
assert.strictEqual(scope.render(content, ""), null);
assert.strictEqual(content.children.length, 2);
assert.strictEqual(line.textContent, notice + " updated");

// An existing notice below another child moves back to the front.
const movedContent = new FakeNode("div");
const answer2 = new FakeNode("p");
answer2.textContent = "other answer";
const existingLine = new FakeNode("p");
existingLine.className = "pc-scope-notice";
existingLine.textContent = "old notice";
movedContent.appendChild(answer2);
movedContent.appendChild(existingLine);
const moved = scope.render(movedContent, "new notice");
assert.strictEqual(moved, existingLine);
assert.strictEqual(movedContent.children.length, 2);
assert.strictEqual(movedContent.firstChild, existingLine);
assert.strictEqual(movedContent.children[1], answer2);
assert.strictEqual(existingLine.textContent, "new notice");

// No notice: the surface keeps exactly the children it already had.
const untouched = new FakeNode("div");
const existing = new FakeNode("p");
existing.textContent = "bounded answer text";
untouched.appendChild(existing);
for (const absent of [undefined, null, "", 0, false]) {
  assert.strictEqual(scope.render(untouched, absent), null);
}
assert.strictEqual(untouched.children.length, 1);
assert.strictEqual(untouched.firstChild, existing);

// Only a non-empty string is a notice.
assert.strictEqual(scope.value({ scope_notice: notice }), notice);
assert.strictEqual(scope.value({}), null);
assert.strictEqual(scope.value({ scope_notice: 3 }), null);
assert.strictEqual(scope.value(null), null);

process.stdout.write("ok");
"""


def test_the_scope_notice_is_a_separate_line_above_the_answer(tmp_path):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed in this runner")
    checker = tmp_path / "check_pc_scope_notice.cjs"
    checker.write_text(_NODE_CHECK, encoding="utf-8")
    notice = PC_SCOPE_NOTICE_LABELS["files_list"]
    completed = subprocess.run(
        [node, str(checker), str(NOTICE_JS), notice],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True, encoding="utf-8",
        timeout=60,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert completed.stdout.strip() == "ok"


def test_every_live_render_point_hands_the_notice_to_the_surface():
    """The three live answer surfaces are wired; the page loads the module first."""
    index = INDEX_HTML.read_text(encoding="utf-8")
    assert index.index("./pc-scope-notice.js") < index.index("./app.js")

    app_js = APP_JS.read_text(encoding="utf-8")
    # Completed JSON answer (/api/chat) — cleared container, notice first.
    # #7216 R5 step 5a moved the completed render into chat-conversation-module.js.
    conversation_js = CONVERSATION_JS.read_text(encoding="utf-8")
    assert "window.PadiemChatPcScopeNotice?.render?.(content, window.PadiemChatPcScopeNotice?.value?.(result));" in conversation_js
    # Stream completion: run the real streaming module and notice module.
    # #7216 R5 step 5b moved applyStreamDone into chat-streaming-module.js.
    # #7216 R5 A3 moved waitForAcceptedPcRun and renderStoredPcAnswer into chat-pc-run-module.js.
    assert index.index("./pc-scope-notice.js") < index.index("./chat-pc-run-module.js") < index.index("./app.js")
    assert "window.PadiemChatPcRunModule.create(Object.setPrototypeOf({" in app_js
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed in this runner")
    script = r"""
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const staticDir = process.argv[1];
const strictSrc = fs.readFileSync(path.join(staticDir, "..", "tests", "_r5_strict_deps.js"), "utf8");
const noticeSrc = fs.readFileSync(path.join(staticDir, "pc-scope-notice.js"), "utf8");
const modSrc = fs.readFileSync(path.join(staticDir, "chat-pc-run-module.js"), "utf8");

function makeDom() {
  const mk = (tag) => ({
    tagName: tag.toUpperCase(),
    className: "",
    textContent: "",
    attrs: {},
    children: [],
    get firstChild() { return this.children[0] || null; },
    setAttribute(k, v) { this.attrs[k] = v; },
    replaceChildren() { this.children = []; },
    appendChild(c) { this.children.push(c); return c; },
    insertBefore(c, ref) {
      const old = this.children.indexOf(c);
      if (old >= 0) this.children.splice(old, 1);
      const idx = ref ? this.children.indexOf(ref) : -1;
      if (idx === -1) this.children.push(c);
      else this.children.splice(idx, 0, c);
      return c;
    },
  });
  return {
    documentElement: { lang: "ko" },
    createElement: mk,
    makeArticle() {
      const content = mk("div");
      return {
        isConnected: true,
        content,
        querySelector: (sel) => sel === ".assistant-content" ? content : null,
        scrollIntoView: () => {},
      };
    },
  };
}

const dom = makeDom();
let pollResult = null;
const ctx = vm.createContext({
  fetch: async () => ({ ok: true, json: async () => ({ result: pollResult }) }),
  document: dom,
  window: {
    setTimeout: (fn) => { fn(); return 1; },
    PadiemClawRunEventProjection: { label: () => "완료" },
    PadiemChatLifecycle: {
      setTaskHint() {}, releasePreparingRuntimeLabel() {}, applyRuntimeLabel() {},
    },
  },
  PadiemChatLifecycle: { set() {} },
  Promise, Proxy, Reflect, encodeURIComponent,
});
ctx.globalThis = ctx;
ctx.window.document = dom;
vm.runInContext(noticeSrc, ctx, { filename: "pc-scope-notice.js" });
vm.runInContext(strictSrc + "\n" + modSrc, ctx, { filename: "chat-pc-run-module.js" });

let mod = null;
const deps = ctx.r5StrictDeps({
  get MESSAGE_LIFECYCLE() { return { COMPLETED: "completed", FAILED: "failed", STREAMING: "streaming" }; },
  get authState() { return { authenticated: false, user: { id: "u1" } }; },
  get conversationProduct() { return "chat"; },
  get conversationState() {
    return {
      getConversationId: () => "c1", setProduct() {}, setConversationId() {}, commitAssistant() {},
    };
  },
  get loadRecentConversations() { return () => {}; },
  get resolvedPcRuns() { return new Set(); },
  get showPcRuntimeStatus() { return () => true; },
}, "deps");
mod = ctx.window.PadiemChatPcRunModule.create(deps);

// 1. Owner-scoped recovery render hands result.scopeNotice above answer paragraph.
const artRec = dom.makeArticle();
assert.equal(mod.renderStoredPcAnswer(artRec, { answer: "본문", scopeNotice: "허용 폴더: 문서", conversationId: "c1" }, [], { product: "chat" }), true);
assert.equal(artRec.content.children.length, 2);
assert.equal(artRec.content.children[0].textContent, "허용 폴더: 문서");
assert.equal(artRec.content.children[1].textContent, "본문");

// 2. Live pending-result poll hands result.scope_notice above answer paragraph.
const liveAuth = { authenticated: true, user: { id: "u1" } };
const resolvedLive = new Set();
const depsLive = ctx.r5StrictDeps({
  get MESSAGE_LIFECYCLE() { return { COMPLETED: "completed", FAILED: "failed", STREAMING: "streaming" }; },
  get authState() { return liveAuth; },
  get conversationProduct() { return "chat"; },
  get conversationState() {
    return {
      getConversationId: () => "c1", setProduct() {}, setConversationId() {}, commitAssistant() {},
    };
  },
  get loadRecentConversations() { return () => {}; },
  get resolvedPcRuns() { return resolvedLive; },
  get showPcRuntimeStatus() { return () => true; },
}, "depsLive");
const modLive = ctx.window.PadiemChatPcRunModule.create(depsLive);
pollResult = {
  run_id: "r1", conversation_id: "c1", status: "completed",
  answer: "폴링 본문", answer_source: "pc_command_result", scope_notice: "허용 폴더: 바탕화면",
};
const artLive = dom.makeArticle();
modLive.waitForAcceptedPcRun(artLive, { run_id: "r1", conversation_id: "c1" }, [], { aborted: false }, "chat").then(() => {
  assert.equal(artLive.content.children.length, 2);
  assert.equal(artLive.content.children[0].textContent, "허용 폴더: 바탕화면");
  assert.equal(artLive.content.children[1].textContent, "폴링 본문");
}).catch((err) => { console.error(err); process.exit(1); });
"""
    completed = subprocess.run(
        [node, "-e", script, str(STATIC)],
        capture_output=True, text=True, encoding="utf-8", timeout=30,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr

    notice = PC_SCOPE_NOTICE_LABELS["files_list"]
    scope_script = r"""
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const staticDir = process.argv[1];
const notice = process.argv[2];
const strictSrc = fs.readFileSync(path.join(staticDir, "..", "tests", "_r5_strict_deps.js"), "utf8");
const noticeSrc = fs.readFileSync(path.join(staticDir, "pc-scope-notice.js"), "utf8");
const transportSrc = fs.readFileSync(path.join(staticDir, "chat-transport.js"), "utf8");
const streamingSrc = fs.readFileSync(path.join(staticDir, "chat-streaming-module.js"), "utf8");
const pcRunSrc = fs.readFileSync(path.join(staticDir, "chat-pc-run-module.js"), "utf8");

function makeNode(dom, tag) {
  const attrs = {}, classes = new Set();
  const node = {
    tagName: String(tag || "div").toUpperCase(), textContent: "", hidden: false,
    disabled: false, open: false, isConnected: true, dataset: {}, attrs, children: [],
    parentElement: null,
    get firstChild() { return this.children[0] || null; },
    get className() { return Array.from(classes).join(" "); },
    set className(v) { classes.clear(); String(v || "").split(/\s+/).filter(Boolean).forEach(c => classes.add(c)); },
    classList: {
      add(...xs) { xs.forEach(x => classes.add(x)); },
      remove(...xs) { xs.forEach(x => classes.delete(x)); },
      contains(x) { return classes.has(x); },
    },
    setAttribute(k, v) { attrs[k] = String(v); },
    getAttribute(k) { return attrs[k] === undefined ? null : attrs[k]; },
    appendChild(x) { x.parentElement = this; this.children.push(x); return x; },
    insertBefore(x, ref) {
      const old = this.children.indexOf(x);
      if (old >= 0) this.children.splice(old, 1);
      x.parentElement = this;
      const i = ref ? this.children.indexOf(ref) : -1;
      if (i < 0) this.children.push(x); else this.children.splice(i, 0, x);
      return x;
    },
    replaceChildren(...xs) { this.children = []; xs.forEach(x => this.appendChild(x)); },
    remove() {
      if (!this.parentElement) return;
      const i = this.parentElement.children.indexOf(this);
      if (i >= 0) this.parentElement.children.splice(i, 1);
    },
    focus() {}, scrollIntoView() {},
    querySelector(sel) { return queryIn(this, sel); },
    querySelectorAll(sel) { return queryAllIn(this, sel); },
  };
  return node;
}
function walk(node, out) {
  for (const child of node.children || []) { out.push(child); walk(child, out); }
  return out;
}
function matches(node, sel) {
  if (sel.startsWith(".")) return node.classList.contains(sel.slice(1));
  if (sel.startsWith("[") && sel.endsWith("]")) {
    const body = sel.slice(1, -1), eq = body.indexOf("=");
    if (eq < 0) return node.attrs[body] !== undefined || node.dataset[body] !== undefined;
    const key = body.slice(0, eq), value = body.slice(eq + 1).replace(/^["']|["']$/g, "");
    return node.attrs[key] === value || node.dataset[key] === value;
  }
  return node.tagName === sel.toUpperCase();
}
function queryIn(root, sel) {
  const found = walk(root, []);
  for (const node of found) if (matches(node, sel)) return node;
  return null;
}
function queryAllIn(root, sel) { return walk(root, []).filter(node => matches(node, sel)); }
function sseBody(frames) {
  const text = frames.map(f => `event: ${f.event}\ndata: ${f.data}\n\n`).join("");
  const bytes = new TextEncoder().encode(text);
  let sent = false;
  return { getReader() { return {
    async read() { if (sent) return { done: true, value: undefined }; sent = true; return { done: false, value: bytes }; },
    releaseLock() {}, cancel() {},
  }; } };
}
function makeArticle(dom) {
  const article = makeNode(dom, "article");
  const body = makeNode(dom, "div"); body.className = "assistant-body";
  const content = makeNode(dom, "div"); content.className = "assistant-content";
  const marker = makeNode(dom, "small"); marker.setAttribute("data-runtime-label", "");
  const disclosure = makeNode(dom, "details"); disclosure.className = "capability-kit-disclosure";
  const typing = makeNode(dom, "span"); typing.className = "typing";
  content.appendChild(typing); body.appendChild(marker); body.appendChild(content);
  article.appendChild(body); article.appendChild(disclosure);
  return article;
}
async function run(frames, options = {}) {
  let activeFrames = frames;
  const document = {
    documentElement: { lang: "ko" },
    createElement: tag => makeNode(document, tag),
    createTextNode: value => {
      const node = makeNode(document, "#text");
      node.data = String(value || "");
      node.appendData = function (delta) { this.data += delta; };
      return node;
    },
  };
  const window = {
    document,
    setTimeout(fn) { fn(); return 1; },
    clearTimeout() {},
  };
  window.window = window;
  const lifecycle = {
    startTurnClock() {}, releasePreparingRuntimeLabel() {}, recordTaskEvent() {},
    renderTaskStatus() {}, applyRuntimeLabel() {}, recordProgressFrame() { return true; },
    recordPcProgress() { return true; }, recordPcHeartbeat() { return true; },
    appendStreamDelta(node, delta) { node.appendData(delta); return true; },
    renderTurnStateChip() {}, stripTurnStatusFooter(text) { return text; },
    set(article, state) { article.dataset.lifecycle = state; },
  };
  window.PadiemChatLifecycle = lifecycle;
  window.PadiemChatMemoryReview = { render() {}, sync() {} };
  window.PadiemClawAnswerSources = { render() {} };
  window.PadiemSearchSources = { render() {} };
  window.PadiemAnswerNotice = { renderSave() {} };
  window.PadiemConversationOptions = { saveForNewConversation() {} };
  window.PadiemChatThoughtPanel = {};
  window.PadiemHistorySummary = {};
  async function fakeFetch(url) {
    if (String(url).startsWith("/api/claw/runs/") && String(url).endsWith("/pending-result")) {
      return { ok: true, status: 200, json: async () => ({ result: options.pendingResult || null }) };
    }
    assert.equal(String(url), "/api/chat/stream");
    return {
      ok: true, status: 200,
      headers: { get: name => String(name).toLowerCase() === "content-type" ? "text/event-stream" : null },
      body: sseBody(activeFrames), json: async () => ({}), text: async () => "",
    };
  }
  const ctx = {
    document, window, fetch: fakeFetch, TextEncoder, TextDecoder, AbortController,
    setTimeout, clearTimeout, setImmediate, crypto: require("crypto").webcrypto,
    Uint8Array, Response, Promise, Map, Set, WeakMap, Array, JSON, Date, Error,
    TypeError, Number, String, Boolean, Object, RegExp, Math, console,
  };
  ctx.globalThis = ctx;
  vm.createContext(ctx);
  vm.runInContext(strictSrc, ctx, { filename: "_r5_strict_deps.js" });
  for (const [name, source] of [["pc-scope-notice.js", noticeSrc], ["chat-transport.js", transportSrc], ["chat-streaming-module.js", streamingSrc], ["chat-pc-run-module.js", pcRunSrc]]) {
    vm.runInContext(source, ctx, { filename: name });
  }
  ctx.PadiemChatLifecycle = lifecycle;
  let lastError = null;
  const deps = {
    MESSAGE_LIFECYCLE: { STREAMING: "streaming", COMPLETED: "completed", FAILED: "failed",
      CANCELLED: "cancelled", TIMED_OUT: "timed_out", WAITING_APPROVAL: "waiting_for_approval" },
    activeClawRunId: null, activeProject: null, activeRequestArticle: null,
    activeRequestCancelReason: null, activeRequestController: null, inFlight: false,
    lastCompletedAnswerRequest: null, conversationEpoch: 1, conversationProduct: "chat",
    authState: { authenticated: false }, projectsReady: false,
    setNote() {}, selectedProductTier: () => "plus", addAssistantShell() {},
    renderTyping() {}, renderAnswer() {}, renderProjectState() {}, renderWebGroundingNotice() {},
    renderCancelled() {}, renderError() {},
    renderStreamError(_article, message, _out, _skill, _ctx, _claw, lifecycle, _failure, code) {
      lastError = { message, code: code || null, lifecycle: lifecycle || null };
    },
    revealErrorState() {},
    lifecycleForError: () => "failed",
    clawGeneralFailure: Object.assign(() => ({ message: "", hint: "" }), {
      retryableEngineFailure: () => ({ message: "", hint: "", retryable: true }),
    }),
    handleCustomRequestFailure() {}, openAuthDialog() {}, projectById: () => null,
    loadRecentConversations() {}, loadProjects() {}, invalidateClawRunsRead() {},
    updateComposer() {}, attachmentPayload: () => null, recoverStoredPcResult: async () => false,
    waitForAcceptedPcRun: async () => {},
    conversationState: { setProduct() {}, commitAssistant() {}, setConversationId() {} },
    uiT: key => key,
    chatTransport: window.PadiemChatTransport,
  };
  let api = null;
  for (const name of ["requestCompletedAnswer", "applyStreamDone", "requestStreamingAnswer", "cancelActiveStream", "requestAnswer"]) {
    Object.defineProperty(deps, name, { get() { return api[name]; } });
  }
  api = window.PadiemChatStreamingModule.create(ctx.r5StrictDeps(deps, "scope.deps"));
  const article = makeArticle(document);
  const ok = await api.requestStreamingAnswer(
    article, { messages: [{ role: "user", content: "질문" }] },
    [{ role: "user", content: "질문" }], "auto",
    { product: "chat", project: null }, new AbortController().signal, null,
  );
  if (options.waitForAcceptedPcRun) {
    const pcrAuth = { authenticated: true, user: { email: "u1" } };
    const pcrDeps = {
      MESSAGE_LIFECYCLE: deps.MESSAGE_LIFECYCLE,
      get authState() { return pcrAuth; },
      get conversationProduct() { return "chat"; },
      get conversationState() {
        return {
          getConversationId: () => "c1", setProduct() {}, setConversationId() {}, commitAssistant() {},
        };
      },
      loadRecentConversations() {}, resolvedPcRuns: new Set(),
      showPcRuntimeStatus: () => true,
    };
    const pcr = window.PadiemChatPcRunModule.create(ctx.r5StrictDeps(pcrDeps, "scope.pcr"));
    await pcr.waitForAcceptedPcRun(
      article, { run_id: "r1", conversation_id: "c1" }, [], new AbortController().signal, "chat",
    );
  }
  const content = article.querySelector(".assistant-content");
  const notices = content.children.filter(node => node.classList.contains("pc-scope-notice"));
  const answer = content.children.find(node => node.tagName === "P" && !node.classList.contains("pc-scope-notice"));
  const answerNode = answer && answer.children.find(node => node.tagName === "#TEXT");
  return {
    ok,
    notices: notices.length,
    above: notices.length ? content.children.indexOf(notices[0]) < content.children.indexOf(answer) : false,
    text: notices.length ? notices[0].textContent : null,
    roles: notices.map(node => node.getAttribute("role")),
    answer: answerNode ? answerNode.data : (answer ? answer.textContent : null),
    error: lastError,
  };
}
(async () => {
  const delta = [{ event: "delta", data: JSON.stringify({ delta: "본문" }) }];
  const done = value => ({ event: "done", data: JSON.stringify({
    done: true, conversation_id: "c1", ...(value ? { scope_notice: value } : {}),
  }) });
  const scopeFrame = { event: "scope_notice", data: JSON.stringify({ scope_notice: notice }) };
  const changedNotice = "허용 폴더: 다른 곳";
  const pendingNotice = "허용 폴더: 폴링 결과";
  const out = {
    scope_frame: await run([...delta, scopeFrame, done(null)]),
    done_frame: await run([...delta, done(notice)]),
    both: await run([...delta, scopeFrame, done(notice)]),
    changed_notice: await run([...delta, scopeFrame, done(changedNotice)]),
    done_then_wait: await run([...delta, done(notice)], {
      waitForAcceptedPcRun: true,
      pendingResult: {
        run_id: "r1", conversation_id: "c1", status: "completed",
        answer: "폴링 본문", answer_source: "pc_command_result",
        scope_notice: pendingNotice,
      },
    }),
  };
  process.stdout.write(JSON.stringify(out));
})().catch(err => { console.error(err); process.exit(1); });
"""
    completed = subprocess.run(
        [node, "-e", scope_script, str(STATIC), notice],
        capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    scope = json.loads(completed.stdout)
    for name in ("scope_frame", "done_frame", "both"):
        view = scope[name]
        assert view["ok"] is True, (name, view)
        assert view["notices"] == 1, (name, view)
        assert view["above"] is True, (name, view)
        assert view["text"] == notice, (name, view)
        assert view["roles"] == ["note"], (name, view)
        assert view["answer"] == "본문", (name, view)
    changed = scope["changed_notice"]
    assert changed["ok"] is True, changed
    assert changed["notices"] == 1, changed
    assert changed["above"] is True, changed
    assert changed["text"] == "허용 폴더: 다른 곳", changed
    assert changed["answer"] == "본문", changed
    waited = scope["done_then_wait"]
    assert waited["ok"] is True, waited
    assert waited["notices"] == 1, waited
    assert waited["above"] is True, waited
    assert waited["text"] == "허용 폴더: 폴링 결과", waited
    assert waited["roles"] == ["note"], waited
    assert waited["answer"] == "폴링 본문", waited

    recovery = RECOVERY_JS.read_text(encoding="utf-8")
    assert "result && result.scope_notice" in recovery
    assert recovery.count("scopeNotice: scopeNotice(result)") == 2
