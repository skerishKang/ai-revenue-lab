"""#3566: an unverified run offers its history, never a one-click replay.

A network-free Node test runs the actual retry-box function. Nothing calls B14,
Engine or a model. The Chat retry behavior must remain unchanged.
"""
from __future__ import annotations

# #8060: shipped reads live in _support; assertions stay here.
from _support.final_share_source import locale_source, read
import locale_bundle

import shutil
import subprocess
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parents[1] / "static"
APP = read(STATIC / "app.js")
TRANSPORT = read(STATIC / "chat-transport.js")
LOCALE = locale_source()

NODE = r"""
const fs = require("fs");
const vm = require("vm");
const path = require("path");
const root = process.argv[1];
const app = fs.readFileSync(path.join(root, "chat-conversation-module.js"), "utf8");

function assert(condition, label) { if (!condition) throw Error(label); }
function element(type) {
  return {
    tagName: type.toUpperCase(), children: [], textContent: "", handlers: {},
    append(...nodes) { this.children.push(...nodes); },
    addEventListener(kind, fn) { this.handlers[kind] = fn; },
    remove() {},
  };
}

// Execute the real Claw/Chat recovery-box function with a minimal DOM stub.
const start = app.indexOf("  function buildRetryBox(");
const end = app.indexOf("\n  function revealErrorState(", start);
assert(start >= 0 && end > start, "source function locator");
let repeatCalls = 0;
// #9658: the run-history action navigates to the Library (filesNavButton),
// where the history section lives now -- it no longer opens the Claw view.
let libraryOpens = 0;
const filesNavButton = {click(){libraryOpens++}};
const context = {
  document: {createElement: element, getElementById: (id)=>id==="filesNavButton" ? filesNavButton : null},
  authState: {authenticated:true},
  navModuleInstance: { openClawWorkspace(){throw new Error("history action must not open the Claw workspace");} },
  uiT: (key) => key,
  // B7 (12차, core 등록부): sliced refusal copy reaches copy through it.
  coreModule: () => ({ uiT: (key) => key }),
  conversationState: {setConversationId() {}},
  projectModule: {renderProjectState() {}},
  requestAnswer: async () => {repeatCalls += 1; return false;},
  // B7: app.js calls the registry piece; mirror the same counting stub.
  streaming: { requestAnswer: async () => {repeatCalls += 1; return false;} },
  selectedAttachment: null,
  clearAttachment() {},
};
context.deps = Object.assign(context, {openClawWorkspace: context.navModuleInstance.openClawWorkspace, renderProjectState: context.projectModule.renderProjectState});
const build = vm.runInNewContext("(" + app.slice(start, end) + ")", context);
const args = ["engine failed", {remove() {}}, [], "auto", null,
              {conversationId:null,project:null}];
const claw = build(...args, true);
assert(claw.children.length === 4, "Claw hint plus read-only history action");
const view = claw.children[3];
assert(view.tagName === "BUTTON" && view.className.includes("claw-check-runs-button"), "only explicit view action");
assert(view.textContent === "claw-general-open-runs" && !view.disabled, "authenticated history option");
assert(claw.children[2].textContent === "claw-general-check-runs", "bounded hint");
assert(!claw.children.some(x => x.className === "retry-button"), "Claw has no one-click replay");
view.handlers.click();
assert(libraryOpens === 1 && repeatCalls === 0, "history action opens the Library without execute POST");
context.authState.authenticated = false;
const signedOut = build(...args, true);
assert(signedOut.children[3].disabled === true, "signed out cannot open private run history");
signedOut.children[3].handlers.click();
assert(libraryOpens === 1 && repeatCalls === 0, "signed out click does not open private history");
context.authState.authenticated = true;
const chat = build(...args, false);
assert(chat.children.some(x => x.tagName === "BUTTON"), "B62 retry preserved");
chat.children.find(x => x.tagName === "BUTTON").handlers.click();
assert(repeatCalls === 1, "explicit B62 retry remains once only");
assert(repeatCalls !== 2, "no Claw replay dispatched");

console.log("CLAW_NO_ONE_CLICK_REPLAY=PASS");
console.log("B62_CHAT_RETRY_UNCHANGED=PASS");
"""


def test_claw_rate_limit_copy_and_retry_guard_have_locale_parity():
    for key in ("claw-general-provider-limit", "claw-general-check-runs", "claw-general-open-runs"):
        # One Korean and one English label; fallback text is not a raw provider body.
        assert LOCALE.count(f'"{key}":') == 2
    assert "model provider or an internal gateway" in LOCALE
    assert "실제 모델 제공자와 내부 제한" in LOCALE
    assert "raw_provider_payload" not in APP
    assert "async function requestStreaming(payload, signal)" in TRANSPORT


def test_claw_general_rate_limit_network_free_browser_behavior():
    if shutil.which("node") is None:
        pytest.skip("Node runtime unavailable; run CI for the behavioral browser contract")
    result = subprocess.run(
        ["node", "-e", NODE, str(STATIC)],
        capture_output=True,
        text=True, encoding="utf-8",
        timeout=20,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    for marker in (
        "CLAW_NO_ONE_CLICK_REPLAY=PASS",
        "B62_CHAT_RETRY_UNCHANGED=PASS",
    ):
        assert marker in result.stdout
