"""#10306: the approval notice only changes after a real read or a decision."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parents[1] / "static"
NODE = shutil.which("node")

HARNESS = r'''
const fs = require("fs");
const vm = require("vm");
const source = fs.readFileSync(process.argv[1], "utf8");

class Element {
  constructor(tag = "div") { this.tagName = tag.toUpperCase(); this.children = []; this.dataset = {};
    this.listeners = {}; this.attrs = {}; this.text = ""; this.hidden = false; this.disabled = false;
    this.className = ""; this.style = {}; this.classList = { add() {}, remove() {}, toggle() {}, contains() { return false; } }; }
  set textContent(value) { this.text = String(value); this.children = []; }
  get textContent() { return this.text + this.children.map((c) => c.textContent || "").join(" "); }
  set value(value) { this._value = String(value); }
  get value() { return this._value === undefined ? "" : this._value; }
  append(...nodes) { this.children.push(...nodes); }
  replaceChildren(...nodes) { this.children = nodes; this.text = ""; }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return this.attrs[k] === undefined ? null : this.attrs[k]; }
  addEventListener(name, fn) { (this.listeners[name] ||= []).push(fn); }
  click() { for (const fn of this.listeners.click || []) fn({ target: this }); }
  querySelector() { return null; }
  all() { return [this, ...this.children.flatMap((c) => c.all ? c.all() : [])]; }
}
const LINK = { link_id: "pclink_" + "a".repeat(32), mesh_node_id: "node/test/pc-one",
  label: "PC", state: "active" };
const APPROVAL = { id: "mcpa_" + "b".repeat(32), token_id: "mcp_" + "c".repeat(32),
  token_name: "AI", device_id: LINK.mesh_node_id, tool_name: "pc_write",
  arguments: { path: "C:/a.txt", content: "x" }, request_digest: "d".repeat(64),
  created_at: "2026-12-23T09:00:00Z", expires_at: "2099-12-24T09:00:00Z", status: "pending" };
const ids = {};
for (const name of ["Status", "Endpoint", "Name", "Issue", "Refresh", "List", "Clients",
  "Approvals", "Issued", "Token", "Copy", "Hide", "Editor", "ApprovalsBlock",
  "ApprovalMessage", "PcLinks"]) ids["mcpGateway" + name] = new Element();
ids.mcpGatewaySettings = new Element("section");
ids.mcpGatewayClientsList = new Element("ul");
ids.mcpGatewayDevice = new Element("select");
ids.mcpGatewayExpiry = new Element("select");
ids.mcpGatewayExpiry.value = "90";
const events = [];
let owner = "owner-a";
let lastAnswer = null;
const window = {
  document: { readyState: "complete", documentElement: { lang: "ko" },
    getElementById: (id) => ids[id] || null, createElement: (tag) => new Element(tag) },
  location: { origin: "https://chat.example.invalid" },
  __padiemLocale: { text: (key, vars) => key + (vars && vars.count !== undefined ? ":" + vars.count : "") },
  PadiemAuthStatusRead: { read: async () => lastAnswer },
  PadiemAuthSession: { get: () => ({ authenticated: Boolean(owner), ownerKey: owner }) },
  addEventListener(name, fn) { (window.listeners[name] ||= []).push(fn); },
  listeners: {},
  dispatchEvent(event) { (window.listeners[event.type] || []).forEach((fn) => fn(event)); },
  fetch: async (url, options = {}) => {
    const method = (options.method || "GET").toUpperCase();
    if (method === "GET" && url === "/api/account/mcp/tokens") return { status: 200, json: async () => ({ ok: true, tokens: [] }) };
    if (method === "GET" && url === "/api/account/mcp/approvals") return { status: 200, json: async () => ({ ok: true, approvals: [APPROVAL] }) };
    if (method === "GET" && url === "/api/account/mcp/oauth/clients") return { status: 200, json: async () => ({ ok: true, clients: [] }) };
    if (method === "GET" && url === "/api/pc/pairings") return { status: 200, json: async () => ({ ok: true, links: [LINK] }) };
    if (method === "POST" && url.startsWith("/api/account/mcp/approvals/")) {
      return { status: 200, json: async () => ({ ok: true, approval: { ...APPROVAL, status: "approved" } }) };
    }
    return { status: 404, json: async () => ({ ok: false }) };
  },
};
window.CustomEvent = class { constructor(type, init = {}) { this.type = type; this.detail = init.detail; } };
window.window = window;
vm.createContext(window);
vm.runInNewContext(source, window, { filename: "mcp-gateway-settings.js" });
const settle = async () => { for (let i = 0; i < 12; i += 1) await new Promise((r) => setImmediate(r)); };
const fire = async (name, detail) => { window.dispatchEvent({ type: name, detail }); await settle(); };
const fireAuth = async (data) => {
  lastAnswer = { ok: true, status: 200, data };
  await fire("padiem:auth-state", { authenticated: data.authenticated, generation: 1 });
};
const noticeEvents = () => events.map((detail) => ({ count: detail.count, clear: detail.clear === true }));
(async () => {
  window.addEventListener("padiem:mcp-approvals-changed", (event) => events.push(event.detail));
  const out = {};
  await settle();
  out.boot = noticeEvents();
  await fireAuth({ authenticated: true, ready: true });
  out.auth = noticeEvents();
  await fire("padiem:localechange", {});
  out.locale = noticeEvents();
  await fire("padiem:advanced-settings-close", {});
  out.close = noticeEvents();
  await fire("padiem:advanced-settings-open", {});
  out.load = noticeEvents();
  const approve = ids.mcpGatewayApprovals.all().find((node) => node.tagName === "BUTTON"
    && node.textContent.endsWith("mcp-settings-approve"));
  approve.click();
  await settle();
  out.decide = noticeEvents();
  await fireAuth({ authenticated: false, ready: true, session_state: "guest" });
  out.logout = noticeEvents();
  owner = "owner-b";
  await fireAuth({ authenticated: true, ready: true });
  out.switch = noticeEvents();
  console.log(JSON.stringify(out));
})().catch((error) => { console.error(error); process.exitCode = 1; });
'''


@pytest.mark.skipif(NODE is None, reason="node is required")
def test_notice_changes_only_on_a_real_read_decision_or_account_change():
    completed = subprocess.run(
        [NODE, "-e", HARNESS, str(STATIC / "mcp-gateway-settings.js")],
        text=True, encoding="utf-8", capture_output=True, timeout=30,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    result = json.loads(completed.stdout.strip().splitlines()[-1])
    assert result["boot"] == []
    assert result["auth"] == []
    assert result["locale"] == []
    assert result["close"] == []
    assert result["load"] == [{"count": 1, "clear": False}]
    assert result["decide"] == [{"count": 1, "clear": False}, {"count": 0, "clear": False}]
    assert result["logout"][-1] == {"count": 0, "clear": True}
    assert result["switch"][-1] == {"count": 0, "clear": True}
