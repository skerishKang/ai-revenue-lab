"""#10306: an unconfirmed status never bounces between the screen and the entry."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parents[1] / "static"
NODE = shutil.which("node")
APPROVAL_ID = "mcpa_" + "a" * 32

HARNESS = r'''
const fs = require("fs");
const vm = require("vm");
const source = fs.readFileSync(process.argv[1], "utf8");

function makeElement(tag) {
  return { tagName: String(tag || "div").toUpperCase(), hidden: true, textContent: "",
    className: "", dataset: {}, listeners: {}, attrs: {},
    addEventListener(name, fn) { (this.listeners[name] ||= []).push(fn); },
    setAttribute(k, v) { this.attrs[k] = v; }, getAttribute(k) { return this.attrs[k] || null; },
    click() { (this.listeners.click || []).forEach((fn) => fn({ target: this })); },
    querySelector() { return null; }, querySelectorAll() { return []; },
  };
}
function context(search, answer) {
  const events = {};
  const moves = [];
  const reads = [];
  const nodes = new Map();
  for (const id of ["advancedSettingsView", "settingsAdvancedOpen", "mcpApprovalEntryStatus",
    "mcpApprovalNotice", "mcpApprovalNoticeOpen"]) nodes.set(id, makeElement("div"));
  nodes.get("advancedSettingsView").hidden = true;
  const location = { search, pathname: "/", hash: "", replace(url) { moves.push(url); } };
  const document = {
    readyState: "complete", documentElement: { lang: "ko" },
    getElementById: (id) => nodes.get(id) || null,
    querySelector: () => null, querySelectorAll: () => [],
    addEventListener() {},
  };
  const window = {
    document, location,
    PadiemAuthStatusRead: { read: async (options) => { reads.push(options); return answer; } },
    history: { replaceState() {} },
    __padiemLocale: { text: (key) => key },
    addEventListener(name, fn) { (events[name] ||= []).push(fn); },
    dispatchEvent(event) { (events[event.type] || []).forEach((fn) => fn(event)); },
  };
  window.window = window;
  vm.createContext(window);
  vm.runInContext(source, window, { filename: "mcp-approval-entry.js" });
  return { moves, events, nodes, reads, async fire() {
    const event = { type: "padiem:auth-state", detail: { authenticated: false, generation: 1 } };
    (events["padiem:auth-state"] || []).forEach((fn) => fn(event));
    await new Promise((resolve) => setImmediate(resolve));
  }};
}

async function run(answer) {
  const app = context("?approval_id=" + process.argv[2], answer);
  await app.fire();
  return { reads: app.reads, moves: app.moves.length, url: app.moves[0] || "",
    status: app.nodes.get("mcpApprovalEntryStatus").textContent,
    hidden: app.nodes.get("mcpApprovalEntryStatus").hidden };
}
async function runGuest(answer) {
  const first = context("?approval_id=" + process.argv[2], answer);
  await first.fire();
  const second = context("?approval_id=" + process.argv[2] + "&approval_entry=1", answer);
  await second.fire();
  return { reads: first.reads.concat(second.reads), moves: first.moves.length + second.moves.length, url: first.moves[0] || "",
    status: second.nodes.get("mcpApprovalEntryStatus").textContent,
    hidden: second.nodes.get("mcpApprovalEntryStatus").hidden };
}
(async () => console.log(JSON.stringify({
  http503: await run({ ok: false, status: 503,
    data: { authenticated: false, ready: false, session_state: "unavailable" } }),
  http401: await run(null),
  network: await run(null),
  cookie_guest: await runGuest({ ok: true, status: 200,
    data: { authenticated: false, ready: true, session_state: "guest" } }),
})))();
'''


@pytest.mark.skipif(NODE is None, reason="node is required")
def test_only_a_confirmed_guest_moves_and_only_once():
    completed = subprocess.run(
        [NODE, "-e", HARNESS, str(STATIC / "mcp-approval-entry.js"), APPROVAL_ID],
        text=True, encoding="utf-8", capture_output=True, timeout=30,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    result = json.loads(completed.stdout.strip().splitlines()[-1])
    for name in result:
        assert all(options == {"last": True} for options in result[name]["reads"]), (name, result[name])
    for name in ("http503", "http401", "network"):
        assert result[name]["moves"] == 0, (name, result[name])
        assert result[name]["status"] == "mcp-approval-login-unconfirmed", (name, result[name])
        assert result[name]["hidden"] is False, (name, result[name])
    guest = result["cookie_guest"]
    assert guest["moves"] == 1, guest
    assert guest["url"] == "/approval/" + APPROVAL_ID, guest
    assert guest["status"] == "mcp-approval-login-needed", guest
