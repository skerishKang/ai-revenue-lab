"""최근 대화: 접힌 채로 시작하고, 펼칠 때 한 페이지씩 읽는다(2026-12-02).

실제 chat-history-module.js를 Node vm에서 돌린다. fetch는 요청을 세는 가짜이고, 모든 시험은
정해진 횟수의 호출과 await로 끝난다. 접힌 화면에서 목록 요청은 0번, 펼치면 1번(첫 페이지)이다.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from _support.r5_step3_history import history_module_path, strict_deps_text

HARNESS = r'''
const fs = require("fs");
const vm = require("vm");

function makeElement(tag) {
  const node = {
    tagName: String(tag || "div").toUpperCase(), parentNode: null, isConnected: false,
    id: "", className: "", textContent: "", value: "", type: "",
    hidden: false, disabled: false, open: false, maxLength: 0,
    dataset: {}, children: [], listeners: {}, attrs: {},
    setAttribute(k, v) { this.attrs[k] = String(v); this[k] = v; },
    getAttribute(k) { return this.attrs[k] === undefined ? null : this.attrs[k]; },
    removeAttribute(k) { delete this.attrs[k]; delete this[k]; },
    appendChild(child) { if (child.parentNode) child.remove(); child.parentNode = this; child.isConnected = true; this.children.push(child); return child; },
    insertBefore(child, ref) {
      if (child.parentNode) child.remove();
      const at = this.children.indexOf(ref);
      child.parentNode = this; child.isConnected = true;
      if (at < 0) this.children.push(child); else this.children.splice(at, 0, child);
      return child;
    },
    remove() {
      if (!this.parentNode) return;
      this.parentNode.children = this.parentNode.children.filter((c) => c !== this);
      this.parentNode = null; this.isConnected = false;
    },
    append(...nodes) { nodes.forEach((n) => this.appendChild(n)); },
    replaceChildren(...nodes) {
      this.children.forEach((c) => { c.parentNode = null; c.isConnected = false; });
      this.children = [];
      nodes.forEach((n) => this.appendChild(n));
    },
    addEventListener(name, fn) { (this.listeners[name] ||= []).push(fn); },
    fire(name) { return Promise.all((this.listeners[name] || []).map((fn) => fn({ target: this }))); },
    click() { return this.fire("click"); },
    focus() {}, select() {},
    querySelectorAll(sel) { return descendants(this).filter((n) => matches(n, sel)); },
    querySelector(sel) { return descendants(this).find((n) => matches(n, sel)) || null; },
  };
  return node;
}
function descendants(root) {
  const out = [];
  const walk = (node) => (node.children || []).forEach((child) => { out.push(child); walk(child); });
  walk(root);
  return out;
}
function matches(node, selector) {
  const found = String(selector).match(/^([a-zA-Z]*)((?:\.[\w-]+)*)(\[open\])?$/);
  if (!found) return false;
  const [, tag, classes, attr] = found;
  if (tag && node.tagName !== tag.toUpperCase()) return false;
  const names = String(node.className || "").split(/\s+/).filter(Boolean);
  for (const name of (classes || "").split(".").filter(Boolean)) if (!names.includes(name)) return false;
  if (attr && node.open !== true) return false;
  return true;
}
const docListeners = {};
const document = {
  createElement(tag) { return makeElement(tag); },
  createTextNode(text) { return { nodeType: 3, textContent: String(text) }; },
  addEventListener(name, fn) { (docListeners[name] ||= []).push(fn); },
  documentElement: { dataset: {} }, body: { dataset: {} },
};
const fire = (name, detail) => Promise.all((docListeners[name] || []).map((fn) => fn({ detail, target: null })));

const section = makeElement("section");
const classes = new Set(["recent-section", "is-collapsed"]);
section.classList = {
  contains: (n) => classes.has(n), add: (n) => classes.add(n), remove: (n) => classes.delete(n),
};
section.hidden = true;
const live = {
  historyList: makeElement("div"), historySection: section, historyEmpty: makeElement("p"),
  historyActionStatus: makeElement("p"),
  authState: { authenticated: true, history_ready: true }, authViewEpoch: 1,
  clawConversationIds: new Set(), clawConversationLabelsRead: null, inFlight: false,
  uiT: (key) => key, sidebarActionIcon: (name) => ({ icon: name }),
  openSavedConversation: () => {},
  readClawRuns: async () => { runReads += 1; return { response: { ok: true }, data: { ok: true, runs: [] } }; },
};
let runReads = 0;
const deps = {};
for (const key of Object.keys(live)) {
  Object.defineProperty(deps, key, { get() { return live[key]; }, set(value) { live[key] = value; } });
}

const requests = [];
const title = (n) => "일반 대화 " + n;
const toolTitle = (n) => "외부 AI PC 작업";
const page = (prefix, start, count, extra) => ({
  conversations: Array.from({ length: count }, (_, i) => ({
    id: "chat_" + prefix + (start + i), title: prefix === "t" ? toolTitle(start + i) : title(start + i), pinned: false,
  })),
  ...extra,
});
const answers = [];
const recordingFetch = async (url, init) => {
  const method = String((init && init.method) || "GET").toUpperCase();
  requests.push({ url: String(url), method });
  const text = String(url);
  let body = { conversations: [] };
  if (text.includes("kind=tool")) body = text.includes("cursor=") ? page("t", 20, 5, { next_cursor: null }) : page("t", 0, 20, { next_cursor: "TOOL2" });
  else if (text.includes("cursor=C1")) body = page("c", 20, 5, { next_cursor: null });
  else body = page("c", 0, 20, { next_cursor: "C1", has_tool: true });
  return { ok: true, status: 200, json: async () => body };
};
const ctx = {
  document, console, Map, Set, Date, Error, JSON, Promise, String, Object, Array, Boolean,
  encodeURIComponent, setTimeout,
  window: { PadiemSharedTooltip: null, addEventListener() {}, PadiemConfirmDialog: { confirm: async () => true } },
  fetch: recordingFetch,
};
ctx.window.window = ctx.window;
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), ctx, { filename: "chat-history-module.js" });
const api = ctx.window.PadiemChatHistoryModule.create(r5StrictDeps(deps, "lazy.history.deps"));
const flush = () => new Promise((resolve) => setTimeout(resolve, 0));
const count = (re) => requests.filter((r) => re.test(r.url)).length;
const listUrls = () => requests.filter((r) => r.url.startsWith("/api/conversations")).map((r) => r.url);
const rows = () => live.historyList.children.filter((n) => String(n.className).split(" ").includes("history-item") || (n.dataset && n.dataset.conversationId));
const conversationRows = () => live.historyList.children.filter((n) => n.dataset && n.dataset.conversationId);

(async () => {
  const out = {};
  api.wireMenuListeners();

  // 1. First screen, folded: nothing is asked.
  await api.loadRecentConversations();
  await flush();
  out.folded = { list: listUrls().length, runs: runReads, sectionHidden: live.historySection.hidden,
    emptyHidden: live.historyEmpty.hidden, children: live.historyList.children.length };

  // 2. Several refresh asks while folded (what streaming and pinning do): still nothing.
  for (let i = 0; i < 3; i += 1) await api.loadRecentConversations();
  out.foldedRefreshes = { list: listUrls().length };

  // 3. Open it: exactly one list read, one page, a more row, a folded external-work group.
  classes.delete("is-collapsed");
  await fire("padiem:sidebar-section", { kind: "history", expanded: true });
  await flush(); await flush();
  const group = () => live.historyList.children.find((n) => String(n.className).includes("history-tool-requests"));
  const moreRow = () => live.historyList.children.find((n) => String(n.className).includes("history-more-row"));
  out.opened = { list: listUrls().length, firstUrl: listUrls()[0], rows: conversationRows().length,
    more: Boolean(moreRow()), group: Boolean(group()), groupOpen: group() ? group().open : null,
    toolReads: count(/kind=tool/), runs: runReads };

  // 4. The more row asks for the next page with the cursor.
  await moreRow().children[0].click();
  await flush(); await flush();
  out.paged = { list: listUrls().length, secondUrl: listUrls()[1], rows: conversationRows().length, more: Boolean(moreRow()) };

  // 5. Opening the external-work group reads it, one page.
  group().open = true;
  await group().fire("toggle");
  await flush(); await flush();
  out.toolGroup = { toolReads: count(/kind=tool/), toolUrl: listUrls()[2], rows: group().children.filter((n) => n.dataset && n.dataset.conversationId).length,
    list: listUrls().length };
  group().open = false; group().open = true;
  await group().fire("toggle");
  await flush();
  out.toolGroupAgain = { toolReads: count(/kind=tool/) };

  // 6. Fold it again; refresh asks stay silent; opening it reads it once more.
  classes.add("is-collapsed");
  const before = listUrls().length;
  await api.loadRecentConversations();
  await fire("padiem:sidebar-section", { kind: "history", expanded: false });
  await flush();
  out.foldedAgain = { delta: listUrls().length - before };
  classes.delete("is-collapsed");
  await fire("padiem:sidebar-section", { kind: "history", expanded: true });
  await flush(); await flush();
  out.reopened = { delta: listUrls().length - before, lastUrl: listUrls()[listUrls().length - 1] };

  // 7. Opening again with nothing changed does not read again.
  const settled = listUrls().length;
  await fire("padiem:sidebar-section", { kind: "history", expanded: true });
  await flush();
  out.unchanged = { delta: listUrls().length - settled };

  // 8. A signed-out browser reads nothing and clears the list.
  live.authState = { authenticated: false, history_ready: false };
  const signedOutBefore = listUrls().length;
  await api.loadRecentConversations();
  out.signedOut = { delta: listUrls().length - signedOutBefore, hidden: live.historySection.hidden, children: live.historyList.children.length };
  console.log(JSON.stringify(out));
})().catch((e) => { console.error(e); process.exitCode = 1; });
'''


def _observed() -> dict:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed in this runner")
    completed = subprocess.run(
        [node, "-e", strict_deps_text() + HARNESS, str(history_module_path())],
        capture_output=True, text=True, encoding="utf-8", timeout=30,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    return json.loads(completed.stdout.strip().splitlines()[-1])


@pytest.fixture(scope="module")
def observed() -> dict:
    return _observed()


def test_the_folded_first_screen_asks_the_server_for_nothing(observed: dict) -> None:
    folded = observed["folded"]
    assert folded["list"] == 0 and folded["runs"] == 0
    # The section still shows its heading so the person can open it; nothing is drawn.
    assert folded["sectionHidden"] is False and folded["emptyHidden"] is True and folded["children"] == 0
    # Streaming, pinning and renaming ask for a refresh; a folded list does not read for them.
    assert observed["foldedRefreshes"]["list"] == 0


def test_opening_reads_exactly_one_first_page_of_twenty(observed: dict) -> None:
    opened = observed["opened"]
    assert opened["list"] == 1
    assert opened["firstUrl"] == "/api/conversations?kind=chat&limit=20"
    assert opened["rows"] == 20 and opened["more"] is True
    # The external-work group is drawn folded and is not read until it is opened.
    assert opened["group"] is True and opened["groupOpen"] is False and opened["toolReads"] == 0


def test_scrolling_to_the_more_row_reads_the_next_page_with_its_cursor(observed: dict) -> None:
    paged = observed["paged"]
    assert paged["list"] == 2
    assert paged["secondUrl"] == "/api/conversations?kind=chat&limit=20&cursor=C1"
    assert paged["rows"] == 25 and paged["more"] is False


def test_the_external_ai_group_is_read_when_opened_and_only_once(observed: dict) -> None:
    group = observed["toolGroup"]
    assert group["toolReads"] == 1 and group["list"] == 3
    assert group["toolUrl"] == "/api/conversations?kind=tool&limit=20"
    assert group["rows"] == 20
    assert observed["toolGroupAgain"]["toolReads"] == 1


def test_a_refresh_asked_while_folded_is_read_once_when_it_opens(observed: dict) -> None:
    assert observed["foldedAgain"]["delta"] == 0
    reopened = observed["reopened"]
    assert reopened["delta"] == 1 and reopened["lastUrl"] == "/api/conversations?kind=chat&limit=20"
    # Opening again with nothing new to read is silent.
    assert observed["unchanged"]["delta"] == 0


def test_a_signed_out_browser_reads_nothing_and_clears_the_list(observed: dict) -> None:
    assert observed["signedOut"] == {"delta": 0, "hidden": True, "children": 0}


def test_the_label_read_follows_the_first_page_not_the_folded_screen(observed: dict) -> None:
    # The existing optional Claw label read still runs once after a page is drawn.
    assert observed["folded"]["runs"] == 0 and observed["opened"]["runs"] == 1
