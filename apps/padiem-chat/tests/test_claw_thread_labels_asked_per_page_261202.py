"""The sidebar asks about the rows it has drawn, one read for each page.

The Claw label used to come from the owner's newest thirty runs. It now comes
from a question about the conversations on screen, so these tests run the
shipped modules in Node and watch what is asked and when:

* opening the list asks once, about exactly the rows of the first page;
* the next page asks once more, about its own rows only;
* connector work rows are never asked about;
* a conversation opened from somewhere else asks about itself, and a row that is
  already on screen waits for its page's read instead of asking again;
* a failed read and a reply for a signed-out account label nothing.

Every harness makes a fixed number of calls and the Node process has a timeout.
"""
from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from _support.r5_step3_history import (
    history_module_path, run_history_source, static_dir, strict_deps_text)

DOM = r'''
const fs = require("fs");
const vm = require("vm");
function makeElement(tag) {
  return {
    tagName: String(tag || "div").toUpperCase(), parentNode: null, isConnected: false, className: "",
    textContent: "", hidden: false, open: false, dataset: {}, children: [], listeners: {}, attrs: {},
    classList: { contains: () => false, add() {}, remove() {} },
    setAttribute(k, v) { this.attrs[k] = String(v); },
    getAttribute(k) { return this.attrs[k] === undefined ? null : this.attrs[k]; },
    removeAttribute(k) { delete this.attrs[k]; },
    appendChild(child) { if (child.parentNode) child.remove(); child.parentNode = this; this.children.push(child); return child; },
    insertBefore(child, ref) {
      if (child.parentNode) child.remove();
      const at = this.children.indexOf(ref);
      child.parentNode = this;
      if (at < 0) this.children.push(child); else this.children.splice(at, 0, child);
      return child;
    },
    remove() {
      if (!this.parentNode) return;
      this.parentNode.children = this.parentNode.children.filter((c) => c !== this);
      this.parentNode = null;
    },
    append(...nodes) { nodes.forEach((n) => this.appendChild(n)); },
    replaceChildren(...nodes) { this.children = []; nodes.forEach((n) => this.appendChild(n)); },
    addEventListener(name, fn) { (this.listeners[name] ||= []).push(fn); },
    fire(name) { return Promise.all((this.listeners[name] || []).map((fn) => fn({ target: this }))); },
    click() { return this.fire("click"); },
    focus() {},
    querySelectorAll(sel) { return descendants(this).filter((n) => matches(n, sel)); },
    querySelector(sel) { return descendants(this).find((n) => matches(n, sel)) || null; },
  };
}
function descendants(root) {
  const out = [];
  const walk = (node) => (node.children || []).forEach((child) => { out.push(child); walk(child); });
  walk(root);
  return out;
}
function matches(node, selector) {
  const names = String(node.className || "").split(/\s+/).filter(Boolean);
  return String(selector).split(".").filter(Boolean).every((name) => names.includes(name));
}
const document = {
  createElement: makeElement, createTextNode: (text) => ({ textContent: String(text) }),
  addEventListener() {}, documentElement: { dataset: {} }, body: { dataset: {} },
};
const flush = async () => { for (let i = 0; i < 6; i += 1) await new Promise((resolve) => setTimeout(resolve, 0)); };
const id = (n) => "chat_" + n.toString(16).padStart(32, "0");
'''

LIST = DOM + r'''
const CLAW = new Set([id(3), id(7), id(22), id(300)]);
const TOOL_TITLE = "외부 AI PC 작업";
const page = (start, count, tool, extra) => ({
  conversations: Array.from({ length: count }, (_, i) => ({
    id: id(start + i), title: tool ? TOOL_TITLE : "conversation " + (start + i), pinned: false })),
  ...extra,
});
const listRequests = [];
const fetch = async (url) => {
  const text = String(url);
  listRequests.push(text);
  let body = page(0, 20, false, { next_cursor: "C1", has_tool: true });
  if (text.includes("kind=tool")) body = page(500, 20, true, { next_cursor: null });
  else if (text.includes("cursor=C1")) body = page(20, 5, false, { next_cursor: null });
  return { ok: true, status: 200, json: async () => body };
};
const labelReads = [];
let labelMode = "answer";
let held = null;
const live = {
  historyList: makeElement("div"), historySection: makeElement("section"), historyEmpty: makeElement("p"),
  historyActionStatus: makeElement("p"),
  authState: { authenticated: true, history_ready: true }, authViewEpoch: 1,
  clawConversationIds: new Set(), clawConversationLabelsRead: null, inFlight: false,
  uiT: (key) => key, sidebarActionIcon: (name) => ({ icon: name }), openSavedConversation: () => {},
  readClawRuns: async (limit, epoch, options) => {
    labelReads.push({ limit, epoch, threads: options && options.clawThreads ? [...options.clawThreads] : null });
    if (labelMode === "fail") return { response: { ok: false }, data: null };
    if (labelMode === "hold") await new Promise((resolve) => { held = resolve; });
    const asked = options && options.clawThreads ? options.clawThreads : [];
    return { response: { ok: true }, data: { ok: true, runs: asked.filter((one) => CLAW.has(one)).map((one) => ({
      channel: "web", action: "general", title: "Claw: turn", status: "completed",
      session: { conversation_id: one } })) } };
  },
};
const deps = {};
for (const key of Object.keys(live)) {
  Object.defineProperty(deps, key, { get() { return live[key]; }, set(value) { live[key] = value; } });
}
const ctx = { document, console, Map, Set, Date, Error, JSON, Promise, String, Object, Array, Boolean,
  encodeURIComponent, setTimeout, fetch,
  window: { PadiemSharedTooltip: null, addEventListener() {}, PadiemConfirmDialog: { confirm: async () => true } } };
ctx.window.window = ctx.window;
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), ctx, { filename: "history-module" });
const api = ctx.window.PadiemChatHistoryModule.create(r5StrictDeps(deps, "labels.history.deps"));
const rowsOf = (root) => descendants(root).filter((n) => n.dataset && n.dataset.conversationId);
const label = (n) => (rowsOf(live.historyList).find((row) => row.dataset.conversationId === id(n)) || { children: [{}] }).children[0].textContent;
const moreRow = () => live.historyList.children.find((n) => String(n.className).includes("history-more-row"));
const group = () => live.historyList.children.find((n) => String(n.className).includes("history-tool-requests"));
'''

SCENARIO = LIST + r'''
(async () => {
  const out = {};
  await api.loadRecentConversations();
  await live.clawConversationLabelsRead.promise;
  out.first = { reads: labelReads.length, asked: labelReads[0].threads, rows: rowsOf(live.historyList).length,
    three: label(3), seven: label(7), zero: label(0), ids: [...live.clawConversationIds].sort() };

  await moreRow().children[0].click();
  await flush();
  out.more = { reads: labelReads.length, asked: labelReads[1].threads, twentyTwo: label(22), twenty: label(20),
    three: label(3), rows: rowsOf(live.historyList).length, ids: [...live.clawConversationIds].sort() };

  group().open = true;
  await group().fire("toggle");
  await flush();
  out.tool = { reads: labelReads.length, rows: rowsOf(group()).length, toolLabel: label(500) };

  // A row on screen waits for the read its page already made.
  const drawn = api.ensureClawConversationLabels(1, id(5));
  await drawn.promise;
  out.drawn = { reads: labelReads.length, epoch: drawn.epoch };
  // A conversation that is not on screen asks about itself.
  const elsewhere = api.ensureClawConversationLabels(1, id(300));
  await elsewhere.promise;
  out.elsewhere = { reads: labelReads.length, asked: labelReads[labelReads.length - 1].threads,
    known: live.clawConversationIds.has(id(300)) };
  const plain = api.ensureClawConversationLabels(1, id(301));
  await plain.promise;
  out.plain = { reads: labelReads.length, asked: labelReads[labelReads.length - 1].threads,
    known: live.clawConversationIds.has(id(301)) };
  // Connector work is never a Claw thread, so its row asks nothing.
  await api.ensureClawConversationLabels(1, id(500)).promise;
  out.toolRow = { reads: labelReads.length };
  out.everyReadNamedItsConversations = labelReads.every((read) => Array.isArray(read.threads) && read.threads.length > 0);
  out.listRequests = listRequests.length;
  console.log(JSON.stringify(out));
})().catch((e) => { console.error(e); process.exitCode = 1; });
'''

OLDER_SERVER = LIST.replace(
    'let body = page(0, 20, false, { next_cursor: "C1", has_tool: true });',
    'let body = { conversations: [...page(0, 3, false, {}).conversations, ...page(500, 2, true, {}).conversations] };',
) + r'''
(async () => {
  await api.loadRecentConversations();
  await live.clawConversationLabelsRead.promise;
  console.log(JSON.stringify({ reads: labelReads.length, asked: labelReads[0].threads,
    rows: rowsOf(live.historyList).length, grouped: rowsOf(group()).length, three: label(3) }));
})().catch((e) => { console.error(e); process.exitCode = 1; });
'''

FAILED_READ = LIST + r'''
(async () => {
  labelMode = "fail";
  await api.loadRecentConversations();
  await live.clawConversationLabelsRead.promise;
  console.log(JSON.stringify({ reads: labelReads.length, rows: rowsOf(live.historyList).length,
    three: label(3), ids: live.clawConversationIds.size }));
})().catch((e) => { console.error(e); process.exitCode = 1; });
'''

SIGNED_OUT = LIST + r'''
(async () => {
  labelMode = "hold";
  await api.loadRecentConversations();
  await flush();
  const before = label(3);
  // The account changes while the answer is on its way.
  live.authViewEpoch = 2;
  live.authState = { authenticated: false, history_ready: false };
  held();
  await live.clawConversationLabelsRead.promise;
  console.log(JSON.stringify({ reads: labelReads.length, before, after: label(3), ids: live.clawConversationIds.size }));
})().catch((e) => { console.error(e); process.exitCode = 1; });
'''

RUNS_READ = r'''
const assert = require("node:assert/strict");
const calls = [];
global.fetch = async (url, init) => { calls.push({ url: String(url), cache: init && init.cache });
  return { ok: true, status: 200, json: async () => ({ ok: true, runs: [] }) }; };
'''

RUNS_READ_SCENARIO = r'''
(async () => {
  const a = "chat_" + "a".repeat(32), b = "chat_" + "b".repeat(32);
  const threads = await readClawRuns(30, 7, { clawThreads: [a, b] });
  const page = await readClawRuns(30, 7);
  const again = await readClawRuns(30, 7, { clawThreads: [a] });
  const cached = await readClawRuns(10, 7);
  console.log(JSON.stringify({ urls: calls.map((call) => call.url), caches: calls.map((call) => call.cache),
    ok: [threads, page, again, cached].every((read) => read.response.ok === true && Array.isArray(read.data.runs)) }));
})().catch((e) => { console.error(e); process.exitCode = 1; });
'''

ENTRY = DOM + r'''
const asked = [];
let release = null;
const state = { product: "", shownClaw: false };
const conversation = id(9);
const deps = {
  authState: { authenticated: true }, inFlight: false, authViewEpoch: 1,
  clawConversationIds: new Set(), clawConversationLabelsRead: null,
  PRODUCT_CLAW: "claw", PRODUCT_CHAT: "chat",
  ensureClawConversationLabels: (epoch, conversationId) => { asked.push([epoch, conversationId]);
    return { epoch, promise: new Promise((resolve) => { release = resolve; }) }; },
  uiT: (key) => key, setNote: (text) => { throw new Error(text); },
  clearAttachment() {}, messageList: { replaceChildren() {}, hidden: false },
  conversationState: { resetProduct() {}, setProduct(product) { state.product = product; },
    setConversationId() {}, appendMessage() {} },
  set conversationProduct(value) { state.product = value; },
  set activeProject(value) {}, get activeProject() { return null; }, set activeProjectFileCount(value) {},
  renderProjectState() {}, refreshActiveProjectFileCount() {},
  openClawWorkspace() { state.shownClaw = true; }, showConversation() {},
  syncApprovedMemoryVisibility() {}, syncClawRunHistoryVisibility() {},
  conversationArtifactContext: null, set clawArtifactShownFor(value) {},
  addUserMessage() {}, renderStoredAssistant() {}, resumeUnfinishedPcRun: async () => {},
  closeSidebar() {}, input: { focus() {} },
};
const fetch = async () => ({ ok: true, json: async () => ({ conversation: { id: conversation, messages: [] } }) });
const ctx = { document, console, Promise, Error, Array, String, Object, encodeURIComponent, setTimeout, fetch, window: {} };
ctx.window.window = ctx.window;
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), ctx, { filename: "entry-module" });
const entry = ctx.window.PadiemChatEntryModule.create(deps);
(async () => {
  const opening = entry.openSavedConversation(conversation);
  await flush();
  const waiting = { asked: asked.slice(), product: state.product };
  // The answer arrives: this conversation is a Claw thread.
  deps.clawConversationIds.add(conversation);
  release();
  const opened = await opening;
  console.log(JSON.stringify({ waiting, opened, product: state.product, shownClaw: state.shownClaw }));
})().catch((e) => { console.error(e); process.exitCode = 1; });
'''


def _node(source: str, *arguments: str) -> dict:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed in this runner")
    completed = subprocess.run([node, "-e", source, *arguments], capture_output=True, text=True,
                               encoding="utf-8", timeout=30)
    assert completed.returncode == 0, completed.stdout + completed.stderr
    return json.loads(completed.stdout.strip().splitlines()[-1])


def _conversation(index: int) -> str:
    return "chat_" + "%032x" % index


@pytest.fixture(scope="module")
def observed() -> dict:
    return _node(strict_deps_text() + SCENARIO, str(history_module_path()))


def test_opening_the_list_asks_once_about_the_rows_of_the_first_page(observed):
    first = observed["first"]
    assert first["reads"] == 1 and first["rows"] == 20
    assert first["asked"] == [_conversation(index) for index in range(20)]
    assert (first["three"], first["seven"], first["zero"]) == (
        "Claw · conversation 3", "Claw · conversation 7", "conversation 0")
    assert first["ids"] == [_conversation(3), _conversation(7)]


def test_the_next_page_asks_once_more_about_its_own_rows_only(observed):
    more = observed["more"]
    assert more["reads"] == 2 and more["rows"] == 25
    assert more["asked"] == [_conversation(index) for index in range(20, 25)]
    assert (more["twentyTwo"], more["twenty"]) == ("Claw · conversation 22", "conversation 20")
    # What the first page learned is kept.
    assert more["three"] == "Claw · conversation 3"
    assert more["ids"] == [_conversation(3), _conversation(7), _conversation(22)]


def test_connector_work_rows_are_drawn_and_never_asked_about(observed):
    assert observed["tool"]["rows"] == 20 and observed["tool"]["reads"] == 2
    assert observed["tool"]["toolLabel"] == "외부 AI PC 작업"
    assert observed["toolRow"]["reads"] == observed["plain"]["reads"]


def test_a_row_on_screen_waits_for_its_pages_read_and_one_from_elsewhere_asks_about_itself(observed):
    assert observed["drawn"] == {"reads": 2, "epoch": 1}
    assert observed["elsewhere"] == {"reads": 3, "asked": [_conversation(300)], "known": True}
    assert observed["plain"] == {"reads": 4, "asked": [_conversation(301)], "known": False}


def test_no_read_falls_back_to_the_newest_runs_and_the_list_is_read_as_before(observed):
    assert observed["everyReadNamedItsConversations"] is True
    # first page, next page, connector group: the label reads add no list request.
    assert observed["listRequests"] == 3


def test_connector_rows_that_arrive_in_the_main_list_are_left_out_of_the_question():
    # A server that does not split the list sends connector work among the rows.
    result = _node(strict_deps_text() + OLDER_SERVER, str(history_module_path()))
    assert result["rows"] == 5 and result["grouped"] == 2
    assert result["reads"] == 1
    assert result["asked"] == [_conversation(index) for index in range(3)]


def test_a_failed_read_labels_nothing_and_leaves_the_list_usable():
    result = _node(strict_deps_text() + FAILED_READ, str(history_module_path()))
    assert result == {"reads": 1, "rows": 20, "three": "conversation 3", "ids": 0}


def test_an_answer_for_a_signed_out_account_is_dropped():
    result = _node(strict_deps_text() + SIGNED_OUT, str(history_module_path()))
    assert result == {"reads": 1, "before": "conversation 3", "after": "conversation 3", "ids": 0}


def test_the_question_is_one_request_that_names_the_conversations_and_is_never_cached():
    source = run_history_source()
    start = source.index("const CLAW_RUNS_READ_WINDOW_MS")
    end = source.index("function clawRunStatusLabel(", start)
    shipped = "\n".join(line for line in source[start:end].splitlines()
                        if "document.getElementById(" not in line)
    result = _node(RUNS_READ + shipped + RUNS_READ_SCENARIO)
    a, b = "chat_" + "a" * 32, "chat_" + "b" * 32
    assert result["urls"] == [
        "/api/claw/runs?claw_threads=" + a + "," + b,
        "/api/claw/runs?limit=30",
        "/api/claw/runs?claw_threads=" + a,
    ]
    assert result["caches"] == ["no-store", "no-store", "no-store"]
    assert result["ok"] is True


def test_opening_a_conversation_asks_about_that_conversation_and_waits_for_the_answer():
    result = _node(ENTRY, str(static_dir() / "chat-entry-module.js"))
    assert result["waiting"] == {"asked": [[1, _conversation(9)]], "product": ""}
    assert result["opened"] is True
    assert (result["product"], result["shownClaw"]) == ("claw", True)
