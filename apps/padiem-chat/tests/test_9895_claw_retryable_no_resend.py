"""#9895: a retryable Claw general engine failure never offers a one-click resend.

The server marks every engine failure retryable, including a run that stopped
midway, so the earlier request may already have executed. The failure box must
keep the "check recent runs" guidance and its GET-only navigation button, and it
must not carry the one-click replay button. Network-free Node behavior on the
real retry-box builder.
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parents[1] / "static"

NODE = r"""
const fs = require("fs");
const vm = require("vm");
const path = require("path");
const app = fs.readFileSync(path.join(process.argv[1], "chat-conversation-module.js"), "utf8");

function assert(condition, label) { if (!condition) throw Error(label); }
function element(type) {
  return {
    tagName: type.toUpperCase(), children: [], textContent: "", className: "", handlers: {},
    append(...nodes) { this.children.push(...nodes); },
    addEventListener(kind, fn) { this.handlers[kind] = fn; },
    remove() {},
  };
}
const start = app.indexOf("  const CLAW_BOUNDED_REFUSAL_COPY");
const end = app.indexOf("\n  function revealErrorState(", start);
assert(start >= 0 && end > start, "source locator");
let replays = 0;
let historyOpens = 0;
const context = {
  Object,
  window: { PadiemClawRecoveryTruth: { copy: (state) => "recovery:" + state } },
  document: {
    documentElement: { lang: "ko" },
    createElement: element,
    getElementById: (id) => (id === "filesNavButton" ? { click() { historyOpens += 1; } } : null),
  },
  uiT: (key) => key,
  coreModule: () => ({ uiT: (key) => key }),
  authState: { authenticated: true },
  conversationState: { setConversationId() {}, setProduct() {} },
  projectModule: { renderProjectState() {} },
  requestAnswer: async () => { replays += 1; return false; },
  streaming: { requestAnswer: async () => { replays += 1; return false; } },
  selectedAttachment: null,
  clearAttachment() {},
};
context.deps = Object.assign(context, { renderProjectState() {} });
const api = vm.runInNewContext(
  "(function(){" + app.slice(start, end) + "\nreturn { clawGeneralFailure, buildRetryBox };\n})()",
  context,
);

const failure = api.clawGeneralFailure.retryableEngineFailure();
assert(failure.retryable === true, "descriptor stays retryable");
const args = ["message", { remove() {} }, [], "auto", null, { conversationId: null, project: null }];
const box = api.buildRetryBox(...args, true, undefined, failure);
const texts = box.children.map((x) => x.textContent);
assert(!box.children.some((x) => x.className === "retry-button"), "no one-click resend button");
assert(texts.includes("claw-general-check-runs"), "check-runs guidance is shown: " + JSON.stringify(texts));
const open = box.children.find((x) => x.className.includes("claw-check-runs-button"));
assert(open, "check-runs navigation button");
open.handlers.click();
assert(historyOpens === 1 && replays === 0, "navigation is GET-only, never a re-POST");
console.log("RETRYABLE_CLAW_FAILURE_NO_RESEND=PASS");
"""


def test_retryable_claw_failure_keeps_check_runs_and_has_no_one_click_resend():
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
    assert "RETRYABLE_CLAW_FAILURE_NO_RESEND=PASS" in result.stdout
