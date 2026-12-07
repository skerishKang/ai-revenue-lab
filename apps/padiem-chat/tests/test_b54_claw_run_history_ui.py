"""B54 Claw recent-run presentation contracts.

The owner-scoped, bounded run-history route (``GET /api/claw/runs``, #2317) had
no browser consumer: a Claw execution wrote history (with its artifact
reference) but the surface was unreachable after reload. This file guards the
presentation slice that consumes that existing route.

Static string assertions alone do not prove behavior, so this file also runs a
Node harness that executes the REAL app.js against a minimal DOM shim with a
recording fetch. The harness proves actual behavior:

- RUN_HISTORY_NOT_FETCHED_OUTSIDE_CLAW=PASS
- RUN_HISTORY_FETCHED_ON_CLAW_OPEN=PASS
- RUN_HISTORY_SINGLE_FLIGHT=PASS
- RUN_CARD_RENDERS_SUMMARY_AND_ARTIFACT=PASS
- RUN_HISTORY_EMPTY_STATE=PASS
- RUN_HISTORY_ERROR_RETRY=PASS
- ARTIFACT_REDOWNLOAD_REUSES_BOUNDED_ROUTE=PASS
- RUN_HISTORY_HIDDEN_IN_INBOX_VIEW=PASS
- SENSITIVE_FIELD_DOM_PROJECTION=0
- RUN_HISTORY_WAITING_APPROVAL_UI=PASS
- APPROVAL_DECISION_BODY_BOUNDED=PASS
- APPROVAL_TERMINAL_REFRESH=PASS

The slice is presentation-only: no run/history truth is minted in the browser,
and no new route, store, schema, or provider call is introduced.
"""

from __future__ import annotations
import locale_bundle

from functools import lru_cache

import json
import os
import shutil
import subprocess
from pathlib import Path

from _android_handoff_storage_guard import assert_session_storage_is_handoff_only

# #8060 46차: 시트·서버 소스 원문 읽기는 _support 헬퍼(claw_static)가 담당하고
# 시험은 파싱 값(id·role·로케일 키 집합)과 계산 값(카운트·순서)·부재 금지
# 경계를 단언한다. 이 모듈은 원문 read를 갖지 않는다.
from _support import claw_static
from _support.app_factory_modules import factory_area_source
from _support.html_tags import tags_for_page

# R5 0단계(R-01): 함수 선언은 app.js든 분리 모듈이든 같은 도우미로 찾는다.
from _r5_function_source import definition_source

ROOT = Path(__file__).resolve().parents[1]

RUN_HISTORY_KEYS = (
    "claw-runs-title",
    "claw-runs-kicker",
    "claw-runs-tagline",
    "claw-runs-refresh-aria",
    "claw-runs-loading",
    "claw-runs-empty",
    "claw-runs-error",
    "claw-runs-download",
    "claw-runs-show-up-to-30",
    "claw-runs-status-completed",
)


def _app_source() -> str:
    # #7216 R5 step 3 + A2: the run-history panel, card renderer and runs-read
    # cache moved into chat-history-module.js and chat-run-history-module.js;
    # every contract below spans the shipped sources.
    # 읽기는 _support/claw_static이 담당한다(#8060 46차).
    return (claw_static.sheet("app.js")
            + claw_static.sheet("chat-history-module.js")
            + claw_static.sheet("chat-run-history-module.js")
            # #7216 R5 A5a: 다운로드·승인 본문은 chat-claw-run-module.js에 있다.
            + claw_static.sheet("chat-claw-run-module.js"))


# ── static structural contracts ────────────────────────────────────────────


def test_run_history_surface_is_declared_inside_the_claw_workspace() -> None:
    html = claw_static.sheet("index.html")
    for token in (
        'id="clawRunHistory"',
        'id="clawRunHistoryRefresh"',
        'id="clawRunHistoryLoading"',
        'id="clawRunHistoryError"',
        'id="clawRunHistoryList"',
        'id="clawRunHistoryEmpty"',
        'id="clawRunHistoryExpand"',
    ):
        assert token in html
    # The workspace-level heading must stay an h2: the shell keeps one h1.
    by_id = {attrs.get("id"): (tag, attrs) for tag, attrs in tags_for_page("index.html")
             if attrs.get("id")}
    assert by_id["clawRunHistoryTitle"][0] == "h2"
    assert "claw-workspace-title" in by_id["clawRunHistoryTitle"][1].get("class", "")
    assert sum(1 for tag, _attrs in tags_for_page("index.html") if tag == "h1") == 1
    # The surface is owner-scoped and starts hidden.
    surface_attrs = by_id["clawRunHistory"][1]
    assert surface_attrs.get("aria-labelledby") == "clawRunHistoryTitle"
    assert "hidden" in surface_attrs


def test_accessible_loading_error_empty_and_refresh_states() -> None:
    by_id = {attrs.get("id"): attrs for tag, attrs in tags_for_page("index.html")
             if attrs.get("id")}
    assert by_id["clawRunHistoryLoading"].get("role") == "status"
    assert by_id["clawRunHistoryError"].get("role") == "alert"
    assert "clawRunHistoryRefresh" in by_id
    app = _app_source()
    assert 'setClawRunHistoryStatus("")' in app
    assert 'clawRunHistoryError.dataset.state = "error";' in app
    assert 'clawRunHistoryError.removeAttribute("data-state");' in app


def test_consumes_the_existing_owner_scoped_route_without_new_authority() -> None:
    app = _app_source()
    # The one owner-scoped run-history read, bounded by the same limit.
    # R5 B3 (#7812): the bounded read moved into chat-run-history-module.js.
    assert 'deps.readClawRuns(deps.clawRunHistoryLimit' in app
    assert '/api/claw/runs?limit=${limit}' in app
    # Reuses the single bounded artifact route rather than a second download path.
    assert "/api/claw/manual-intake/artifact/" in app
    assert app.count("/api/claw/manual-intake/artifact/") == 1
    routes = claw_static.server_source("claw_routes")
    assert "async def claw_runs_history(request: Request)" in routes
    factory = factory_area_source()
    # Reuses the existing route registration unchanged: no second run route.
    assert factory.count('/api/claw/runs"') == 1
    assert 'Route("/api/claw/runs", claw_runs_history, methods=["GET"])' in factory


def test_presentation_does_not_mint_run_truth_in_the_browser() -> None:
    app = _app_source()
    # No local persistence, no interception, no client-side identity/authority.
    for token in ("localStorage", "indexedDB", "cookieStore", "caches.open", "MutationObserver", "window.fetch ="):
        assert token not in app
    assert_session_storage_is_handoff_only(app)
    for token in ("user_id", "workspace_id", "tenant_id"):
        assert token not in app
    # The client never derives run status: unknown tokens stay raw, never "completed".
    assert "function clawRunStatusLabel(status)" in definition_source("clawRunStatusLabel")
    assert "return text === key ? raw : text;" in app


def test_single_flight_and_visibility_guards_are_present() -> None:
    app = _app_source()
    assert "let clawRunHistoryInFlight = false;" in app
    assert "if (deps.clawRunHistoryInFlight) return;" in app
    # Unguarded fetch is only reachable through the single-flight wrapper.
    assert app.count("await fetchClawRunHistory(options);") == 1
    assert 'const inSurface = deps.authState.authenticated === true' in app
    assert 'const show = inSurface && clawRunHistoryRevealRequested;' in app
    # The removed inbox must not survive as a run-history visibility gate.
    assert 'clawWorkspace?.dataset.view !== "inbox"' not in app


def test_auth_loss_clears_rendered_run_history_dom() -> None:
    app = _app_source()
    assert "window.PadiemClawSession.bind({" in app
    session = claw_static.sheet("claw-session.js")
    assert 'const runHistoryList = document.getElementById("clawRunHistoryList");' in session
    assert "if (runHistoryList) runHistoryList.replaceChildren();" in session
    assert "if (runHistory) runHistory.hidden = true;" in session


def test_locale_keys_are_declared_for_both_languages() -> None:
    ko = locale_bundle.keys("ko")
    en = locale_bundle.keys("en")
    for key in RUN_HISTORY_KEYS:
        assert key in ko, key
        assert key in en, key
    html = claw_static.sheet("index.html")
    app = _app_source()
    # Statically bound keys must be referenced by the panel markup.
    for key in ("claw-runs-kicker", "claw-runs-title", "claw-runs-tagline", "claw-runs-loading", "claw-runs-empty"):
        assert f'data-locale-key="{key}"' in html, key
    assert 'data-locale-aria-label="claw-runs-refresh-aria"' in html
    # Runtime-resolved keys must be resolved through the Claw locale helper.
    for key in ("claw-runs-error", "claw-runs-download"):
        assert f'clawT("{key}")' in app, key
    # Status is resolved by suffix so it never falls back to invented copy.
    assert "claw-runs-status-" in app
    assert '"claw-runs-status-completed"' in app


def test_runtime_copy_stays_locale_driven() -> None:
    app = _app_source()
    for line_no, line in enumerate(app.splitlines(), start=1):
        assert not any("\uac00" <= ch <= "\ud7a3" for ch in line), f"hardcoded Korean in app.js:{line_no}: {line.strip()}"
    for key in ("claw-runs-empty", "claw-runs-error", "claw-runs-download", "claw-runs-status-completed"):
        assert f'"{key}"' in app  # English fallback copy for the non-locale path


def test_theme_roles_inherit_shared_tokens() -> None:
    css = claw_static.sheet("claw-workspace.css")
    block = css.split("#2317 recent-run presentation", 1)[-1]
    assert block != css
    assert "var(--text)" in block
    assert "var(--muted)" in block
    assert "var(--line)" in block
    assert "var(--card-bg)" in block
    assert "var(--accent)" in block
    assert "var(--accent-soft)" in block
    assert "--claw-" not in block
    assert 'html[data-theme="padiem-glass"]' not in block
    assert "min-height: 44px" in block
    assert "@media (max-width: 920px)" in block
    # Hidden outside the Claw shell state, like every other Claw-only node.
    assert '.app-shell:not([data-state="claw"]) .claw-run-history,' in css


def test_waiting_approval_ui_reuses_existing_owner_decision_endpoint() -> None:
    app = _app_source()
    assert 'fetch("/api/claw/approvals/decision"' in app
    assert 'body: JSON.stringify({ run_id: runId, decision })' in app
    assert 'result.status === "waiting_approval"' in app
    assert 'run.status === "waiting_approval"' in app
    # Browser never submits the opaque continuation/pause authority.
    decision_block = app.split('fetch("/api/claw/approvals/decision"', 1)[1].split("});", 1)[0]
    for forbidden in ("continuation_ref", "pause_id", "workspace_id", "user_id", "tenant_id", "approval_scope"):
        assert forbidden not in decision_block


def test_approval_copy_and_controls_are_accessible_and_locale_driven() -> None:
    by_id = {attrs.get("id"): attrs for tag, attrs in tags_for_page("index.html")
             if attrs.get("id")}
    actions = by_id["clawApprovalActions"]
    assert actions.get("role") == "group"
    assert actions.get("data-locale-aria-label") == "claw-approval-actions-aria"
    app = _app_source()
    ko = locale_bundle.keys("ko")
    en = locale_bundle.keys("en")
    for key in (
        "claw-approval-actions-aria",
        "claw-approval-required",
        "claw-approval-approve",
        "claw-approval-deny",
        "claw-approval-processing",
        "claw-approval-error",
        "claw-approval-not-available",
        "claw-runs-status-waiting_approval",
    ):
        assert key in ko and key in en, key
        assert f'"{key}"' in app, key
    css = claw_static.sheet("claw-workspace.css")
    assert ".claw-approval-button" in css
    assert "min-height: 44px" in css
    assert "var(--accent)" in css
    assert "--claw-approval" not in css


_HARNESS = r"""
const fs = require("fs");
const vm = require("vm");
const APP = fs.readFileSync(process.argv[2], "utf8");

function makeEl(tag) {
  const el = {
    tagName: tag, id: "", className: "", textContent: "", hidden: false,
    disabled: false, value: "", children: [], listeners: {}, dataset: {},
    style: {}, scrollTop: 0, scrollHeight: 0, clientHeight: 0,
    options: [], selectedIndex: 0, files: [], parentNode: null,
    classList: { add() {}, remove() {}, contains() { return false; }, toggle() {} },
  };
  el.setAttribute = (k, v) => { el[k] = String(v); if (k.startsWith("data-")) el.dataset[k.slice(5).replace(/-(\w)/g, (m, c) => c.toUpperCase())] = String(v); };
  el.getAttribute = (k) => (k in el ? el[k] : null);
  el.removeAttribute = (k) => { delete el[k]; };
  el.appendChild = (c) => { el.children.push(c); c.parentNode = el; return c; };
  el.prepend = (...cs) => cs.forEach((c) => { el.children.unshift(c); c.parentNode = el; });
  el.append = (...cs) => cs.forEach((c) => el.appendChild(c));
  el.replaceChildren = (...cs) => { el.children = []; cs.forEach((c) => el.appendChild(c)); };
  // #4806 inserts the artifact context relative to #messageList, so the shim
  // needs the same child-insertion API the real Element exposes.
  el.insertBefore = (node, ref) => {
    const at = el.children.indexOf(ref);
    if (at < 0) el.children.push(node); else el.children.splice(at, 0, node);
    node.parentNode = el;
    return node;
  };
  el.removeChild = (node) => { el.children = el.children.filter((c) => c !== node); return node; };
  el.remove = () => { if (el.parentNode) el.parentNode.children = el.parentNode.children.filter((c) => c !== el); };
  el.addEventListener = (t, fn) => { (el.listeners[t] = el.listeners[t] || []).push(fn); };
  el.querySelector = (sel) => el.children.find((c) => c.className && c.className.includes(sel.replace(/^\./, ""))) || null;
  el.querySelectorAll = (sel) => (sel && sel.indexOf("claw-chip") >= 0 ? [] : el.children);
  el.focus = () => { doc.activeElement = el; };
  el.blur = () => { if (doc.activeElement === el) doc.activeElement = null; };
  el.scrollIntoView = () => {};
  el.click = () => (el.listeners.click || []).forEach((fn) => fn({ preventDefault() {}, target: el, key: "" }));
  el.requestSubmit = () => (el.listeners.submit || []).forEach((fn) => fn({ preventDefault() {} }));
  el.matches = () => false;
  // #4806 added `messageList.closest(".conversation")` to the real app.js.
  // This minimal DOM shim must expose the same Element API instead of
  // crashing every behavioral harness that runs the real source.
  el.closest = (sel) => {
    const want = String(sel).replace(/^\./, "");
    let node = el;
    while (node) {
      if (node.className && String(node.className).includes(want)) return node;
      node = node.parentNode;
    }
    return null;
  };
  return el;
}

const byId = {};
function add(id, tag) { const e = makeEl(tag); e.id = id; byId[id] = e; return e; }
[
  "emptyState","messageList","composerForm","messageInput","sendButton","cancelStreamButton","newChatButton",
  "mobileMenu","mobileClose","sidebarScrim","settingsButton","settingsDialog","settingsCloseButton",
  "attachmentFileInput","attachmentButton","attachmentTray","attachmentThumb","attachmentKind","attachmentName",
  "attachmentSize","removeAttachment","documentStarterButton","runtimeNote","loginButton","accountName",
  "historySection","historyList","historyEmpty","projectsNavButton","projectsBadge","projectsSection",
  "projectsList","projectsEmpty","projectCreateButton","projectBanner","activeProjectName","activeProjectFiles",
  "editProjectButton","exitProjectButton","projectDialog","projectForm","projectDialogTitle","projectDialogClose",
  "projectDialogCancel","projectNameInput","projectInstructionsInput","projectFormError","projectSaveButton",
  "projectFilesPanel","projectFileInput","projectFilesList","projectFilesEmpty","clawNavButton","clawWorkspace","clawAutomation",
  "clawManualForm","clawChannel","clawAction","clawSender","clawResultArea","clawResultPreview",
  "clawResultCard","clawResultEmpty","clawResultKind","clawGenerateBtn","clawExecuteButton","clawResultBadge",
  "clawResultDocx","clawApprovalActions","clawStatus","clawArtifactMeta","clawArtifactName","clawArtifactSize",
  "clawResultSuccessNote","clawResultHint","clawExecuteHint","clawApprovedMemory","clawApprovedRefresh",
  "clawApprovedLoading","clawApprovedError","clawApprovedList","clawApprovedEmpty","clawMemoryReview",
  "clawRunHistory","clawRunHistoryRefresh","automationNavButton",
  "clawRunHistoryLoading","clawRunHistoryError","clawRunHistoryList","clawRunHistoryEmpty","clawRunHistoryExpand",
].forEach((id) => add(id, "div"));
// index.html nests #messageList inside <section class="conversation">, and the
// real app.js reads that ancestor to decide whether the first turn continues
// the landing panel (#4806). Model the same nesting instead of returning null.
if (byId.messageList) {
  const conversationSection = makeEl("section");
  conversationSection.className = "conversation";
  conversationSection.appendChild(byId.messageList);
}
const shell = add("app-shell", "div");
shell.dataset = { state: "home" };
const accountContainer = add("sidebar-account", "div");
byId.clawChannel.options = [{ textContent: "KakaoTalk" }];
byId.clawChannel.value = "kakao";
byId.clawAction.options = [{ textContent: "quote" }];
byId.clawAction.value = "quote";
byId.clawRunHistoryList.hidden = true;
byId.clawRunHistoryExpand.hidden = true;

const ARTIFACT_ID = "doc_" + "a".repeat(32);
const doc = {
  documentElement: { lang: "ko", classList: { add() {}, remove() {}, contains() { return false; } } },
  body: makeEl("body"),
  activeElement: null,
  getElementById: (id) => byId[id] || null,
  querySelector: (sel) => (sel === ".app-shell" ? shell : sel === ".sidebar-account" ? accountContainer : null),
  querySelectorAll: () => [],
  createElement: (tag) => makeEl(tag),
  addEventListener() {},
};
byId.projectForm.querySelector = () => makeEl("div");

const requests = [];
function jsonResponse(status, obj) { return { ok: status >= 200 && status < 300, status, json: async () => obj }; }
let runState = { runs: [
  { run_id: "run_1", channel: "kakao", action: "quote_draft", title: "[KAKAO] quote_draft: A업체", status: "completed",
    created_at: "2026-09-19T01:00:00Z", updated_at: "2026-09-19T01:00:00Z", result_summary: "견적 요약",
    artifact: { document_id: ARTIFACT_ID, filename: "quote.docx", media_type: "application/vnd.openxmlformats-officedocument.wordprocessingml.document" } },
] };
let runsStatus = 200;
let authenticated = true;

async function fetchImpl(url, opts) {
  opts = opts || {};
  const method = (opts.method || "GET").toUpperCase();
  requests.push({ url: String(url), method, body: opts.body ? JSON.parse(opts.body) : null });
  const u = String(url);
  if (u.startsWith("/api/auth/status")) return jsonResponse(200, { ready: true, authenticated, user: { name: "owner" }, history_ready: false, project_files_ready: false });
  if (u.startsWith("/api/projects")) return jsonResponse(200, { projects: [] });
  if (u.startsWith("/api/conversations")) return jsonResponse(200, { conversations: [] });
  if (u.startsWith("/api/claw/inbox/")) return jsonResponse(200, { ok: true, kind: "tasks", items: [], limit: 20 });
  if (u.startsWith("/api/claw/memory")) return jsonResponse(200, { ok: true, memories: [] });
  if (u.startsWith("/api/claw/runs")) {
    if (runsStatus !== 200) return jsonResponse(runsStatus, { ok: false, error: { code: "run_history_read_failed" } });
    const wanted = Number((u.match(/limit=(\d+)/) || [])[1] || 10);
    return jsonResponse(200, { ok: true, runs: runState.runs.slice(0, wanted),
      has_more: runState.runs.length > wanted });
  }
  if (u === "/api/claw/approvals/decision") {
    const body = opts.body ? JSON.parse(opts.body) : {};
    runState = { runs: [
      { run_id: body.run_id, channel: "email", action: "reply_draft", title: "[EMAIL] reply_draft", status: "completed",
        created_at: "2026-09-24T01:00:00Z", result_summary: body.decision === "deny" ? "승인이 거절되었습니다." : "승인 후 완료", artifact: null },
    ] };
    return jsonResponse(200, { ok: true, result: {
      run_id: body.run_id, status: body.decision === "deny" ? "cancelled" : "completed",
      approval_required: false, result_text: body.decision === "deny" ? "승인이 거절되었습니다." : "승인 후 완료"
    } });
  }
  if (u.startsWith("/api/claw/manual-intake/artifact/")) {
    return { ok: true, status: 200, json: async () => ({}), blob: async () => ({ size: 3, type: "application/octet-stream" }) };
  }
  return jsonResponse(200, {});
}

const sandbox = {
  document: doc,
  fetch: fetchImpl,
  AbortController: class { constructor() { this.signal = {}; } abort() {} },
  URL: { createObjectURL: () => "blob:x", revokeObjectURL() {}, revokeURL() {} },
  setTimeout, clearTimeout, console,
  CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init.detail; } },
  location: { href: "http://localhost/", assign() {} },
  addEventListener() {},
  __padiemLocale: { text: (k) => ({
    "claw-runs-download": "문서 다시 받기",
    "claw-runs-error": "작업 기록을 불러오지 못했습니다. 다시 시도해 주세요.",
    "claw-runs-empty": "최근 작업 기록이 없습니다.",
    "claw-runs-status-completed": "완료",
    "claw-runs-status-waiting_approval": "허락 필요",
    "claw-approval-actions-aria": "허락 여부 선택",
    "claw-approval-required": "이 작업은 사용자의 허락을 기다리고 있습니다.",
    "claw-approval-approve": "허락",
    "claw-approval-deny": "거절",
    "claw-approval-processing": "허락 여부를 처리하고 있습니다…",
    "claw-approval-error": "허락 여부를 처리하지 못했습니다. 자동으로 다시 시도하지 않았습니다.",
    "claw-approval-not-available": "이 허락 요청은 더 이상 사용할 수 없습니다.",
    "claw-error-auth-needed": "다시 로그인해 주세요.",
  }[k] || k) },
  PadiemChatLifecycle: { states: { IDLE: "idle", STREAMING: "streaming", COMPLETED: "completed", FAILED: "failed", CANCELLED: "cancelled", TIMED_OUT: "timed_out" }, set() {} },
  PadiemConfirmDialog: { confirm: async () => true },
  PadiemChatTransport: { requestCompleted: async () => ({}), requestStreaming: async () => ({}), readSseEvents: async () => {}, errorFor: () => new Error("x") },
  PadiemChatConversationState: { reset() {}, setConversationId() {}, getConversationId() { return null; }, outboundWithUser: () => [], commitAssistant() {}, setSkill() {}, getSkill: () => "auto" },
  PadiemAttachmentCapabilities: {
    limits: { imageBytes: 4194304, textBytes: 98304, textChars: 40000 },
    images: [{ mediaTypes: ["image/jpeg", "image/png", "image/webp"] }],
    textDocuments: [{ mediaTypes: ["text/plain"], extensions: [".txt"] }],
    copy: () => ({ idleNote: "idle", unsupportedFormat: "unsupported", textTooLarge: "too large" }),
  },
  PadiemBinaryDocuments: null,
};
sandbox.window = sandbox;
vm.createContext(sandbox);
const sessionWindowListeners = {};
sandbox.addEventListener = (type, fn) => { (sessionWindowListeners[type] ||= []).push(fn); };
sandbox.dispatchEvent = (event) => { (sessionWindowListeners[event.type] || []).forEach(fn => fn(event)); };
vm.runInContext(fs.readFileSync(require("path").join(require("path").dirname(process.argv[2]), "auth-session.js"), "utf8"), sandbox, { filename: "auth-session.js" });
vm.runInContext(fs.readFileSync(require("path").join(require("path").dirname(process.argv[2]), "chat-session.js"), "utf8"), sandbox, { filename: "chat-session.js" });
vm.runInContext(fs.readFileSync(require("path").join(require("path").dirname(process.argv[2]), "claw-session.js"), "utf8"), sandbox, { filename: "claw-session.js" });
vm.runInContext(APP, sandbox, { filename: "app.js" });

function findButton(root, text) {
  const stack = [...(root.children || [])];
  while (stack.length) {
    const el = stack.shift();
    if (String(el.tagName).toUpperCase() === "BUTTON" && el.textContent === text) return el;
    stack.push(...(el.children || []));
  }
  return null;
}
function collectText(root) {
  let out = root.textContent || "";
  (root.children || []).forEach((c) => { out += " " + collectText(c); });
  return out;
}

(async () => {
  const checks = {};
  const fail = (m) => { console.log(JSON.stringify({ ok: false, error: m, requests, checks })); process.exit(0); };
  process.on("unhandledRejection", (e) => { console.log(JSON.stringify({ ok: false, error: "unhandledRejection " + String((e && e.stack) || e) })); process.exit(0); });
  process.on("uncaughtException", (e) => { console.log(JSON.stringify({ ok: false, error: "uncaughtException " + String((e && e.stack) || e) })); process.exit(0); });
  const tick = (ms) => new Promise((r) => setTimeout(r, ms));
  const runCalls = () => requests.filter((r) => r.url.startsWith("/api/claw/runs")).length;
  await tick(40);

  // 1) Signed in but still on Chat: the Claw panel is not fetched.
  checks.RUN_HISTORY_NOT_FETCHED_OUTSIDE_CLAW = runCalls() === 0 && byId.clawRunHistory.hidden === true;
  if (!checks.RUN_HISTORY_NOT_FETCHED_OUTSIDE_CLAW) fail("RUN_HISTORY_NOT_FETCHED_OUTSIDE_CLAW");

  // 2) Opening the Claw workspace fetches the owner-scoped route exactly once.
  // #9564 pre-merge: the center panel stays hidden on the first screen
  // (sidebar zone owns the list); the fetch still happens once.
  byId.clawNavButton.click();
  await tick(50);
  checks.RUN_HISTORY_FETCHED_ON_CLAW_OPEN = runCalls() === 1 && byId.clawRunHistory.hidden === true;
  if (!checks.RUN_HISTORY_FETCHED_ON_CLAW_OPEN) fail("RUN_HISTORY_FETCHED_ON_CLAW_OPEN");

  // 3) The rendered card shows the run summary and its artifact filename.
  const text = collectText(byId.clawRunHistoryList);
  checks.RUN_CARD_RENDERS_SUMMARY_AND_ARTIFACT =
    text.indexOf("quote_draft") >= 0 && text.indexOf("견적 요약") >= 0 && text.indexOf("quote.docx") >= 0;
  if (!checks.RUN_CARD_RENDERS_SUMMARY_AND_ARTIFACT) fail("RUN_CARD_RENDERS_SUMMARY_AND_ARTIFACT");

  // 4) Status token is localized, and no server-internal field leaks into the DOM.
  checks.RUN_STATUS_LOCALIZED = text.indexOf("완료") >= 0;
  if (!checks.RUN_STATUS_LOCALIZED) fail("RUN_STATUS_LOCALIZED");
  checks.SENSITIVE_FIELD_DOM_PROJECTION =
    text.indexOf("user_id") >= 0 || text.indexOf("workspace_id") >= 0 || text.indexOf("tenant_id") >= 0 ? 0 : 1;
  if (checks.SENSITIVE_FIELD_DOM_PROJECTION !== 1) fail("SENSITIVE_FIELD_DOM_PROJECTION");

  // 5) A targeted run reveals the center panel so card actions stay reachable.
  // #9564 pre-merge: plain open keeps it hidden; the calendar run link is the
  // real reveal path, so drive it the same way the app does.
  sandbox.dispatchEvent(new CustomEvent("padiem:calendar-open-link", { detail: { kind: "run", targetId: "run_1" } }));
  await tick(50);
  checks.RUN_HISTORY_PANEL_REVEALED_FOR_CARD =
    byId.clawRunHistory.hidden === false;
  if (!checks.RUN_HISTORY_PANEL_REVEALED_FOR_CARD) fail("RUN_HISTORY_PANEL_REVEALED_FOR_CARD");

  // 6) Two rapid refreshes collapse into one in-flight request (single flight).
  const before = runCalls();
  byId.clawRunHistoryRefresh.click();
  byId.clawRunHistoryRefresh.click();
  await tick(50);
  checks.RUN_HISTORY_SINGLE_FLIGHT = runCalls() === before + 1;
  if (!checks.RUN_HISTORY_SINGLE_FLIGHT) fail("RUN_HISTORY_SINGLE_FLIGHT");

  // 6) Re-download reuses the single bounded artifact route.
  const downloadBtn = findButton(byId.clawRunHistoryList, "문서 다시 받기");
  if (!downloadBtn) fail("RUN_ARTIFACT_DOWNLOAD_BUTTON_MISSING");
  downloadBtn.click();
  await tick(30);
  checks.ARTIFACT_REDOWNLOAD_REUSES_BOUNDED_ROUTE =
    requests.some((r) => r.url === "/api/claw/manual-intake/artifact/" + ARTIFACT_ID);
  if (!checks.ARTIFACT_REDOWNLOAD_REUSES_BOUNDED_ROUTE) fail("ARTIFACT_REDOWNLOAD_REUSES_BOUNDED_ROUTE");

  // 7) The automation view hides the panel and does not fetch run history.
  const beforeInbox = runCalls();
  byId.automationNavButton.click();
  await tick(50);
  checks.RUN_HISTORY_HIDDEN_IN_AUTOMATION_VIEW = byId.clawRunHistory.hidden === true && runCalls() === beforeInbox;
  if (!checks.RUN_HISTORY_HIDDEN_IN_AUTOMATION_VIEW) fail("RUN_HISTORY_HIDDEN_IN_AUTOMATION_VIEW");

  // 8) Returning to the workspace shows the panel again and refetches.
  byId.clawNavButton.click();
  await tick(50);
  if (runCalls() !== beforeInbox + 1) fail("RUN_HISTORY_REFETCH_ON_RETURN");

  // 9) Empty history renders the empty state with no cards.
  runState = { runs: [] };
  byId.clawRunHistoryRefresh.click();
  await tick(50);
  checks.RUN_HISTORY_EMPTY_STATE =
    byId.clawRunHistoryEmpty.hidden === false && byId.clawRunHistoryList.hidden === true && byId.clawRunHistoryList.children.length === 0;
  if (!checks.RUN_HISTORY_EMPTY_STATE) fail("RUN_HISTORY_EMPTY_STATE");

  // 10) Failure surfaces a safe error, and retry recovers.
  runsStatus = 503;
  byId.clawRunHistoryRefresh.click();
  await tick(50);
  const errored = byId.clawRunHistoryError.hidden === false && byId.clawRunHistoryError.dataset.state === "error";
  if (!errored) fail("RUN_HISTORY_ERROR_STATE");
  runsStatus = 200;
  runState = { runs: [
    { run_id: "run_2", channel: "sms", action: "reply_draft", title: "[SMS] reply_draft", status: "completed",
      created_at: "2026-09-19T02:00:00Z", result_summary: "답장 요약", artifact: null },
  ] };
  byId.clawRunHistoryRefresh.click();
  await tick(50);
  checks.RUN_HISTORY_ERROR_RETRY =
    byId.clawRunHistoryError.hidden === true && byId.clawRunHistoryList.hidden === false && collectText(byId.clawRunHistoryList).indexOf("답장 요약") >= 0;
  if (!checks.RUN_HISTORY_ERROR_RETRY) fail("RUN_HISTORY_ERROR_RETRY");

  // 11) A run with no artifact renders no download button.
  checks.RUN_WITHOUT_ARTIFACT_HAS_NO_DOWNLOAD = findButton(byId.clawRunHistoryList, "문서 다시 받기") === null;
  if (!checks.RUN_WITHOUT_ARTIFACT_HAS_NO_DOWNLOAD) fail("RUN_WITHOUT_ARTIFACT_HAS_NO_DOWNLOAD");

  // 12) A server-projected waiting_approval row gets owner decision controls.
  runState = { runs: [
    { run_id: "run_wait", channel: "email", action: "reply_draft", title: "[EMAIL] reply_draft", status: "waiting_approval",
      created_at: "2026-09-24T01:00:00Z", result_summary: "", artifact: null },
  ] };
  byId.clawRunHistoryRefresh.click();
  await tick(50);
  const approve = findButton(byId.clawRunHistoryList, "허락");
  const deny = findButton(byId.clawRunHistoryList, "거절");
  checks.RUN_HISTORY_WAITING_APPROVAL_UI = !!approve && !!deny && collectText(byId.clawRunHistoryList).indexOf("허락 필요") >= 0;
  if (!checks.RUN_HISTORY_WAITING_APPROVAL_UI) fail("RUN_HISTORY_WAITING_APPROVAL_UI");

  // 13) Explicit click sends exactly run_id + decision and then refreshes canonical history.
  approve.click();
  await tick(80);
  const approvalRequests = requests.filter((r) => r.url === "/api/claw/approvals/decision");
  const approvalBody = approvalRequests[0] && approvalRequests[0].body;
  checks.APPROVAL_DECISION_BODY_BOUNDED =
    approvalRequests.length === 1
    && approvalRequests[0].method === "POST"
    && JSON.stringify(Object.keys(approvalBody || {}).sort()) === JSON.stringify(["decision", "run_id"])
    && approvalBody.run_id === "run_wait"
    && approvalBody.decision === "approve";
  if (!checks.APPROVAL_DECISION_BODY_BOUNDED) fail("APPROVAL_DECISION_BODY_BOUNDED");
  checks.APPROVAL_TERMINAL_REFRESH =
    findButton(byId.clawRunHistoryList, "허락") === null
    && collectText(byId.clawRunHistoryList).indexOf("승인 후 완료") >= 0;
  if (!checks.APPROVAL_TERMINAL_REFRESH) fail("APPROVAL_TERMINAL_REFRESH");

  // 14) Hark previous-result continuity: explicit, bounded 10 -> 30 read only.
  runState = { runs: Array.from({length:12}, (_,i)=>({
    run_id:"run_older_"+i,channel:"web",action:"document",title:"Prior file "+i,
    status:"completed",created_at:"2026-10-10T00:00:00Z",
    result_summary:"saved prior run",artifact:null,
  })) };
  const beforeOlder=runCalls();
  byId.clawRunHistoryRefresh.click();
  await tick(50);
  checks.HARK_HISTORY_DEFAULT_10 =
    byId.clawRunHistoryList.children.length===10
    && byId.clawRunHistoryExpand.hidden===false
    && runCalls()===beforeOlder+1
    && requests.filter(r=>r.url.startsWith("/api/claw/runs")).at(-1).url==="/api/claw/runs?limit=10";
  if (!checks.HARK_HISTORY_DEFAULT_10) fail("HARK_HISTORY_DEFAULT_10");
  byId.clawRunHistoryExpand.click();
  await tick(50);
  checks.HARK_HISTORY_BOUNDED_30 =
    byId.clawRunHistoryList.children.length===12
    && byId.clawRunHistoryExpand.hidden===true
    && requests.filter(r=>r.url.startsWith("/api/claw/runs")).at(-1).url==="/api/claw/runs?limit=30";
  if (!checks.HARK_HISTORY_BOUNDED_30) fail("HARK_HISTORY_BOUNDED_30");
  const afterExpand=runCalls();
  byId.clawRunHistoryExpand.click();
  await tick(30);
  checks.HARK_HISTORY_NO_DUPLICATE_EXPAND=runCalls()===afterExpand;
  if (!checks.HARK_HISTORY_NO_DUPLICATE_EXPAND) fail("HARK_HISTORY_NO_DUPLICATE_EXPAND");
  byId.automationNavButton.click();
  await tick(50);
  byId.clawNavButton.click();
  await tick(50);
  checks.HARK_HISTORY_SESSION_VIEW_RESET =
    byId.clawRunHistoryList.children.length===10
    && byId.clawRunHistoryExpand.hidden===false
    && requests.filter(r=>r.url.startsWith("/api/claw/runs")).at(-1).url==="/api/claw/runs?limit=10";
  if (!checks.HARK_HISTORY_SESSION_VIEW_RESET) fail("HARK_HISTORY_SESSION_VIEW_RESET");

  // The server's has_more flag lets verified administrators view beyond 30.
  // A member response with has_more=false keeps the original 10 -> 30 behavior.
  runState = { runs: Array.from({length:65}, (_,i)=>({
    run_id:"run_admin_"+i,channel:"web",action:"document",title:"Prior item "+i,
    status:"completed",created_at:"2026-10-10T00:00:00Z",
    result_summary:"saved prior run",artifact:null,
  })) };
  byId.clawRunHistoryRefresh.click();
  await tick(50);
  byId.clawRunHistoryExpand.click(); // 10 -> 30
  await tick(50);
  const adminMore30=byId.clawRunHistoryExpand.hidden===false;
  byId.clawRunHistoryExpand.click(); // 30 -> 60
  await tick(50);
  const adminMore60=byId.clawRunHistoryExpand.hidden===false
    && requests.filter(r=>r.url.startsWith("/api/claw/runs")).at(-1).url==="/api/claw/runs?limit=60";
  byId.clawRunHistoryExpand.click(); // 60 -> 120
  await tick(50);
  checks.HARK_HISTORY_ADMIN_CAN_CONTINUE =
    adminMore30 && adminMore60 && byId.clawRunHistoryList.children.length===65
    && byId.clawRunHistoryExpand.hidden===true
    && requests.filter(r=>r.url.startsWith("/api/claw/runs")).at(-1).url==="/api/claw/runs?limit=120";
  if (!checks.HARK_HISTORY_ADMIN_CAN_CONTINUE) fail("HARK_HISTORY_ADMIN_CAN_CONTINUE");

  console.log(JSON.stringify({ ok: true, requests, checks }));
  process.exit(0);
})().catch((e) => { console.log(JSON.stringify({ ok: false, error: String((e && e.stack) || e) })); process.exit(0); });
"""


# All consumers assert read-only facts from the same completed real app.js
# behavior journey. Reuse it once per Python module rather than respawning
# Node for each test; separate pytest processes still run independent checks.
def _node_env_with_module_preload() -> dict:
    preload = Path(__file__).resolve().parents[1] / "tests" / "_node_appjs_modules_preload.js"
    existing = os.environ.get("NODE_OPTIONS", "").strip()
    env = dict(os.environ)
    if preload.as_posix() not in existing:
        env["NODE_OPTIONS"] = f"{existing} --require {preload.as_posix()}".strip()
    return env


@lru_cache(maxsize=1)
def _run_harness() -> dict:
    node = shutil.which("node")
    assert node, "node runtime is required for the behavioral harness"
    harness_path = ROOT / "tests" / "_b54_claw_run_history_harness.js"
    harness_path.write_text(_HARNESS, encoding="utf-8")
    try:
        result = subprocess.run(
            [node, str(harness_path), str(ROOT / "static/app.js")],
            capture_output=True,
            text=True, encoding="utf-8",
            timeout=60,
            env=_node_env_with_module_preload(),
        )
    finally:
        harness_path.unlink(missing_ok=True)
    assert result.returncode == 0, f"harness exited {result.returncode}: {result.stderr}"
    line = result.stdout.strip().splitlines()[-1] if result.stdout.strip() else "{}"
    return json.loads(line)


def test_behavioral_harness_passes() -> None:
    payload = _run_harness()
    assert payload.get("ok") is True, f"behavioral harness failed: {payload}"


def test_behavioral_run_history_journey() -> None:
    payload = _run_harness()
    assert payload.get("ok") is True, payload
    checks = payload["checks"]
    for name in (
        "RUN_HISTORY_NOT_FETCHED_OUTSIDE_CLAW",
        "RUN_HISTORY_FETCHED_ON_CLAW_OPEN",
        "RUN_CARD_RENDERS_SUMMARY_AND_ARTIFACT",
        "RUN_STATUS_LOCALIZED",
        "RUN_HISTORY_SINGLE_FLIGHT",
        "ARTIFACT_REDOWNLOAD_REUSES_BOUNDED_ROUTE",
        "RUN_HISTORY_HIDDEN_IN_AUTOMATION_VIEW",
        "RUN_HISTORY_EMPTY_STATE",
        "RUN_HISTORY_ERROR_RETRY",
        "RUN_WITHOUT_ARTIFACT_HAS_NO_DOWNLOAD",
        "RUN_HISTORY_WAITING_APPROVAL_UI",
        "APPROVAL_DECISION_BODY_BOUNDED",
        "APPROVAL_TERMINAL_REFRESH",
        "HARK_HISTORY_DEFAULT_10",
        "HARK_HISTORY_BOUNDED_30",
        "HARK_HISTORY_NO_DUPLICATE_EXPAND",
        "HARK_HISTORY_SESSION_VIEW_RESET",
        "HARK_HISTORY_ADMIN_CAN_CONTINUE",
    ):
        assert checks.get(name) is True, name
    assert checks.get("SENSITIVE_FIELD_DOM_PROJECTION") == 1


def test_behavioral_requests_stay_within_existing_authority() -> None:
    payload = _run_harness()
    assert payload.get("ok") is True, payload
    urls = {request["url"].split("?")[0] for request in payload["requests"]}
    allowed = {
        "/api/auth/status",
        "/api/projects",
        "/api/conversations",
        "/api/claw/runs",
        "/api/claw/memory",
        "/api/claw/automation/rules",
        "/api/claw/manual-intake/artifact/" + "doc_" + "a" * 32,
        "/api/claw/approvals/decision",
    }
    assert urls <= allowed, urls - allowed
    # The only POST is the pre-existing owner-scoped approval endpoint, and its
    # body is proven above to contain exactly run_id + decision.
    posts = [request for request in payload["requests"] if request["method"] == "POST"]
    assert all(request["url"] == "/api/claw/approvals/decision" for request in posts)


if __name__ == "__main__":
    test_run_history_surface_is_declared_inside_the_claw_workspace()
    test_accessible_loading_error_empty_and_refresh_states()
    test_consumes_the_existing_owner_scoped_route_without_new_authority()
    test_presentation_does_not_mint_run_truth_in_the_browser()
    test_single_flight_and_visibility_guards_are_present()
    test_auth_loss_clears_rendered_run_history_dom()
    test_locale_keys_are_declared_for_both_languages()
    test_runtime_copy_stays_locale_driven()
    test_theme_roles_inherit_shared_tokens()
    test_waiting_approval_ui_reuses_existing_owner_decision_endpoint()
    test_approval_copy_and_controls_are_accessible_and_locale_driven()
    test_behavioral_harness_passes()
    test_behavioral_run_history_journey()
    test_behavioral_requests_stay_within_existing_authority()
    print("B54_CLAW_RUN_HISTORY_UI_TESTS=PASS")
