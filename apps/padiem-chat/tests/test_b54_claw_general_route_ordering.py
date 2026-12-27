"""#3539/#3931 — canonical Claw routing and same-workspace composition.

Executes real routing and presentation functions from app.js against bounded
stubs. Claw submit must preserve the Claw workspace and canonical P01 lane;
normal Chat and explicit manual workflow routes must remain unchanged.
"""

from __future__ import annotations

# #8060: shipped reads live in _support; assertions stay here.
from _support.pc_command_ops_route_source import (
    admin_css, admin_html, admin_ops_js, index_html, pc_command_ready_js,
    pc_pairing_card_css, read,
)

import json
import subprocess
import tempfile
from pathlib import Path

# R5 0단계(R-01): app.js 구역 경계는 모듈로 옮겨진 뒤에도 도우미로 찾는다.
from _r5_function_source import combined_source

APP_DIR = Path(__file__).resolve().parents[1]
APP_JS = APP_DIR / "static" / "app.js"
SOURCE = combined_source()
#7216 R5 step 4: this contract moved into chat-auth-module.js.
AUTH_SOURCE = read(APP_JS.with_name("chat-auth-module.js"))
#7216 R5 step 5a: showConversation moved into chat-conversation-module.js.
CONV_SOURCE = read(APP_JS.with_name("chat-conversation-module.js"))
#7216 R5 step 5b: requestAnswer / requestStreamingAnswer moved into chat-streaming-module.js.
STREAM_SOURCE = read(APP_JS.with_name("chat-streaming-module.js"))
#7216 R5 A10: switchConversationProduct moved into chat-nav-module.js.
NAV_SOURCE = read(APP_JS.with_name("chat-nav-module.js"))

ROUTING_FUNCTIONS = (
    "showConversation",
    "clawGeneralRequestActive",
    "requireSessionForModelUse",
    "submitPrompt",
    "requestAnswer",
    "requestStreamingAnswer",
)


def _js_function(source: str, name: str) -> str:
    """Extract a function declaration, keeping any ``async`` prefix.

    Unlike the trimming helper in test_b54_claw_general_p01_routing.py this keeps
    the whole declaration (including ``async``) so the block is executable.
    """
    marker = f"function {name}("
    hit = source.index(marker)
    line_start = source.rfind("\n", 0, hit) + 1
    rest = source[hit + len(marker):]
    candidates = [
        i
        for i in (
            rest.find("\n  async function "),
            rest.find("\n  function "),
            rest.find("\n      async function "),
            rest.find("\n      function "),
            rest.find("\n      return {"),
            rest.find("\n  window.PadiemChatTransport"),
            # B7-3: the openSettings forwarder used to be submitPrompt's slice
            # boundary; it moved onto the registry, so the next top-level
            # statement after it takes over as the boundary.
            rest.find("\n  const advancedSettingsView"),
            rest.find("\n})();"),
        )
        if i != -1
    ]
    end = hit + len(marker) + (min(candidates) if candidates else len(rest))
    return source[line_start:end]


def _harness() -> str:
    # #3936 gave the real renderer a module-scope failure-copy selector. Evaluate
    # the closed map and that function exactly as app.js declares them, ahead of
    # the routed functions, so this harness keeps the browser's scope chain.
    map_start = SOURCE.index("  const CLAW_BOUNDED_REFUSAL_COPY")
    map_end = SOURCE.index("\n  function buildRetryBox(", map_start)
    # #2505: the routed functions consult the shared turn store, so its constants
    # and the product switch helper travel with them. R5 A10: the product switch
    # helper itself moved to chat-nav-module.js (deps-prefixed); stripping the
    # prefixes restores the exact pre-move code this harness executes.
    product_start = SOURCE.index('  const PRODUCT_CHAT = "chat";')
    product_end = SOURCE.index("  const MESSAGE_LIFECYCLE =", product_start)

    # Step 5a/5b: showConversation and requestAnswer/requestStreamingAnswer live in
    # their modules with deps. prefixes; stripping them restores the exact pre-move
    # code this harness executes against its direct-name stubs.
    def _conv_function(name):
        return _js_function(CONV_SOURCE, name).replace("deps.", "")

    def _stream_function(name):
        return _js_function(STREAM_SOURCE, name).replace("deps.", "")

    def _nav_function(name):
        return _js_function(NAV_SOURCE, name).replace("deps.", "")

    extracted = "\n\n".join(
        [SOURCE[product_start:product_end]]
        + [_nav_function("switchConversationProduct")]
        + [SOURCE[map_start:map_end].replace("deps.", "")]
        + [_conv_function(name) if name == "showConversation"
           else _stream_function(name) if name in ("requestAnswer", "requestStreamingAnswer")
           else _js_function(SOURCE, name).replace("deps.", "") if name in ("submitPrompt", "clawGeneralRequestActive")
           else _js_function(AUTH_SOURCE if name == "requireSessionForModelUse" else SOURCE, name)
           for name in ROUTING_FUNCTIONS]
    )
    return r"""
// Minimal stub environment: exercises the real routing functions, no DOM needed.
const trace = [];
const __pendingTimers = new Set();
const __nativeSetTimeout = setTimeout;
const __nativeClearTimeout = clearTimeout;
function __clearPendingTimers() {
  for (const id of __pendingTimers) __nativeClearTimeout(id);
  __pendingTimers.clear();
}
globalThis.setTimeout = (fn, delay, ...args) => {
  const id = __nativeSetTimeout(() => {
    __pendingTimers.delete(id);
    fn(...args);
  }, delay);
  __pendingTimers.add(id);
  return id;
};
globalThis.clearTimeout = (id) => {
  __pendingTimers.delete(id);
  __nativeClearTimeout(id);
};
const window = {}; // Browser global; optional #3930 event projection is absent here.
const shell = { dataset: {} };
const emptyState = { hidden: false };
const messageList = { hidden: true, childElementCount: 0, children: [], replaceChildren() {}, appendChild() {}, closest: () => null };
const setNavActive = () => {};
// B7: the session gate is on the registry; mirror the same stub in this slice.
const authModule = () => ({ requireSessionForModelUse: () => true });
// B7: the core helpers are on the registry; submitPrompt reaches them through
// it, so the harness mirrors the same path (unconditional setNote/uiT use is
// inert here, but the stub keeps the slice executable).
const coreModule = () => ({ uiT: (key) => key, setNote: () => {}, idleNote: () => "", mappedUiError: (m) => new Error(m), clawT: (key) => key, localeOr: (key, fallback) => fallback || key });
// #4833 made showConversation hide the Claw disclosures through the DOM when it
// leaves for Chat, so this harness needs the same minimal document surface.
const document = {
  getElementById: () => null,
  createElement: () => ({ className: "", dataset: {}, appendChild() {}, setAttribute() {} }),
  querySelector: () => null,
  querySelectorAll: () => [],
};
// The shared composer gates the model behind a session only when the deployment
// asks for one (auth/status model_requires_session). This harness certifies
// routing, so it runs signed in with the requirement off.
const authState = { authenticated: true, model_requires_session: false };
const loginButton = { hidden: false, disabled: false, click() {} };
const setNote = () => {};
// B7: the settings API is reached through the registry (app.provide("settings"));
// the sliced boot tail calls it, so the harness mirrors the same path with
// no-op methods.
const settings = new Proxy({}, { get: () => () => {} });
// B7: the same for the streaming registry piece — submitPrompt reaches
// requestAnswer through it, so delegate to the extracted real module
// function (hoisted declaration below).
const streaming = { requestAnswer: (...args) => requestAnswer(...args) };
const clawManualForm = { hidden: false };
const input = { value: "", focus() {} };
let inFlight = false;
let activeRequestCancelReason = null;
let activeRequestArticle = null;
let activeRequestController = null;
let conversationEpoch = 0;
// submitPrompt invalidates an older conversation open; its counter lives in the
// entry module's scope, outside the sliced function.
let newestOpen = 0;
let selectedAttachments = [];
let activeProject = null;

const conversationState = {
  setSkill() {},
  getSkill() { return "auto"; },
  getConversationId() { return null; },
  outboundWithUser() { return []; },
  commitAssistant() {},
  setConversationId() {},
};
// Chat/Claw separation: the Claw artifact index is absent in this routing harness.
const conversationArtifactContext = null;
const uiT = (key) => key;
const updateComposer = () => {};
// B7 18차+19차: the conversation piece is reached through the registry; mirror
// the same path with the stubs the sliced routing functions use.
const conversationModule = () => ({
  updateComposer, clearAttachment, showConversation,
  addUserMessage: () => {},
});
const renderTyping = () => {};
const selectedProductTier = () => "plus";
const attachmentPayload = () => null;
const lifecycleForError = () => "failed";
const clearAttachment = () => {};
const renderError = () => {};
const renderCancelled = () => {};
// #5121: requestAnswer consults the custom-key failure handler after a failed
// attempt. Routing is under test here, so the handler stays inert.
const handleCustomRequestFailure = () => {};
const requestCompletedAnswer = async () => false;
const addAssistantShell = () => ({ querySelector: () => ({ replaceChildren() {}, appendChild() {} }) });
const addUserMessage = () => {};
const chatTransport = {
  requestStreaming: async (payload) => {
    trace.push(payload && payload.product === "claw" ? "transport:streaming:claw" : "transport:streaming");
    return {};
  },
  readSseEvents: async () => {},
  errorFor: () => new Error("stub"),
};
// The moved auth gate reads its closure values through deps getters.
const openAuthDialog = () => {};
const deps = {
  get authState() { return authState; },
  get setNote() { return setNote; },
  get uiT() { return uiT; },
  get loginButton() { return loginButton; },
  get openAuthDialog() { return openAuthDialog; },
};

__EXTRACTED__

// Instrument the actual presentation function, not a simulated replacement.
const __realShowConversation = showConversation;
showConversation = function (options) {
  trace.push("showConversation:state_before=" + shell.dataset.state);
  __realShowConversation(options);
  trace.push("showConversation:state_after=" + shell.dataset.state);
};

// Record exactly when the routing predicate is evaluated.
const __realClawGeneralRequestActive = clawGeneralRequestActive;
clawGeneralRequestActive = function () {
  const value = __realClawGeneralRequestActive();
  trace.push("route_decided:" + value);
  return value;
};

async function scenario(state, manualHidden) {
  trace.length = 0;
  inFlight = false;
  shell.dataset.state = state;
  clawManualForm.hidden = manualHidden;
  await submitPrompt("라우팅 회귀 시나리오");
  return { trace: trace.slice(), finalState: shell.dataset.state };
}

async function run() {
  const clawGeneral = await scenario("claw", true);
  const standalone = await scenario("chat", true);
  const clawManualVisible = await scenario("claw", false);
  __clearPendingTimers();
  console.log(JSON.stringify({ clawGeneral, standalone, clawManualVisible }));
}

run().catch((error) => { console.error(error); process.exit(1); });
""".replace("__EXTRACTED__", extracted)


def _run_harness() -> dict:
    with tempfile.TemporaryDirectory() as directory:
        script = Path(directory) / "route-ordering-harness.js"
        script.write_text(_harness(), encoding="utf-8")
        completed = subprocess.run(
            ["node", str(script)],
            check=True,
            capture_output=True,
            text=True, encoding="utf-8",
        )
    return json.loads(completed.stdout)


def _count(trace: list[str], entry: str) -> int:
    return trace.count(entry)


def test_claw_general_submit_keeps_claw_workspace_and_canonical_lane() -> None:
    result = _run_harness()
    claw = result["clawGeneral"]
    trace = claw["trace"]

    assert trace[0] == "route_decided:true", trace
    assert trace[1] == "showConversation:state_before=claw", trace
    assert trace[2] == "showConversation:state_after=claw", trace
    assert claw["finalState"] == "claw"
    assert _count(trace, "transport:streaming:claw") == 1, trace
    assert _count(trace, "transport:clawGeneral") == 0, trace


def test_standalone_chat_path_keeps_stream_transport() -> None:
    result = _run_harness()
    standalone = result["standalone"]
    trace = standalone["trace"]

    assert trace[0] == "route_decided:false", trace
    assert standalone["finalState"] == "chat"
    assert _count(trace, "transport:streaming") == 1, trace
    assert _count(trace, "transport:clawGeneral") == 0, trace


def test_request_answer_no_longer_derives_route_from_live_shell_state() -> None:
    block = _js_function(STREAM_SOURCE, "requestAnswer")
    # The live-state predicate must be gone from requestAnswer: re-deriving it
    # there is exactly the Production regression (#3539).
    assert 'shell.dataset.state === "claw"' not in block
    assert 'deps.shell.dataset.state === "claw"' not in block
    # The snapshot arrives as a parameter and is threaded to the transport layer.
    assert "clawGeneralRequest" in block
