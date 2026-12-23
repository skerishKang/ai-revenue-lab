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
function context(search, seeded) {
  const events = {};
  const moves = [];
  const storage = new Map(seeded || []);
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
    sessionStorage: { getItem: (k) => storage.get(k) || null, setItem: (k, v) => storage.set(k, String(v)), removeItem: (k) => storage.delete(k) },
    history: { replaceState() {} },
    __padiemLocale: { text: (key) => key },
    addEventListener(name, fn) { (events[name] ||= []).push(fn); },
    dispatchEvent(event) { (events[event.type] || []).forEach((fn) => fn(event)); },
  };
  window.window = window;
  vm.createContext(window);
  vm.runInContext(source, window, { filename: "mcp-approval-entry.js" });
  return { moves, events, nodes, fire(detail) {
    const event = { type: "padiem:auth-state", detail };
    (events["padiem:auth-state"] || []).forEach((fn) => fn(event));
  }};
}

function run(detail, times = 1) {
  const app = context("?approval_id=" + process.argv[2]);
  for (let i = 0; i < times; i += 1) app.fire(detail);
  return { moves: app.moves.length, url: app.moves[0] || "",
    status: app.nodes.get("mcpApprovalEntryStatus").textContent,
    hidden: app.nodes.get("mcpApprovalEntryStatus").hidden };
}
function runGuest(detail) {
  const first = context("?approval_id=" + process.argv[2]);
  first.fire(detail);
  const second = context("?approval_id=" + process.argv[2],
    [["padiem.mcpApprovalEntry.redirected", process.argv[2]]]);
  second.fire(detail);
  return { moves: first.moves.length + second.moves.length, url: first.moves[0] || "",
    status: second.nodes.get("mcpApprovalEntryStatus").textContent,
    hidden: second.nodes.get("mcpApprovalEntryStatus").hidden };
}
const failure = { authenticated: false, ready: false, status_reachable: false };
console.log(JSON.stringify({
  http503: run({ ...failure, session_state: "unavailable" }),
  http401: run({ ...failure, session_state: "" }),
  network: run({ ...failure, session_state: "unreachable" }),
  cookie_guest: runGuest({ authenticated: false, ready: true, status_reachable: true,
    session_state: "guest" }),
}));
'''


@pytest.mark.skipif(NODE is None, reason="node is required")
def test_only_a_confirmed_guest_moves_and_only_once():
    completed = subprocess.run(
        [NODE, "-e", HARNESS, str(STATIC / "mcp-approval-entry.js"), APPROVAL_ID],
        text=True, encoding="utf-8", capture_output=True, timeout=30,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    result = json.loads(completed.stdout.strip().splitlines()[-1])
    for name in ("http503", "http401", "network"):
        assert result[name]["moves"] == 0, (name, result[name])
        assert result[name]["status"] == "mcp-approval-login-unconfirmed", (name, result[name])
        assert result[name]["hidden"] is False, (name, result[name])
    guest = result["cookie_guest"]
    assert guest["moves"] == 1, guest
    assert guest["url"] == "/approval/" + APPROVAL_ID, guest
    assert guest["status"] == "mcp-approval-login-needed", guest
