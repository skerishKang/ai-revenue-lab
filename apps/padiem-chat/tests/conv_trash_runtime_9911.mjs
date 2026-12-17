import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import vm from "node:vm";

const testsDir = dirname(fileURLToPath(import.meta.url));
const staticDir = resolve(testsDir, "../static");
const moduleSource = readFileSync(resolve(staticDir, "chat-history-module.js"), "utf8");
const localeSource = readFileSync(resolve(staticDir, "locale-chat.js"), "utf8");
const indexSource = readFileSync(resolve(staticDir, "index.html"), "utf8");
const toggleTag = indexSource.match(/<button[^>]*id="historyTrashToggleButton"[^>]*>/);
assert.ok(toggleTag, "trash toggle button is shipped in index.html");
assert.match(toggleTag[0], /data-locale-key="conversation-trash-toggle"/);
assert.match(toggleTag[0], /aria-pressed="false"/);
const localeWindow = {};
vm.runInNewContext(localeSource, { window: localeWindow });
const chatLocale = localeWindow.PadiemLocaleGroups.chat;
for (const key of [
  "conversation-delete-message", "conversation-trashed", "conversation-undo",
  "conversation-restored", "conversation-trash-toggle", "conversation-trash-toggle-off",
  "conversation-trash-empty", "conversation-trash-restore", "conversation-trash-permanent",
  "conversation-permanent-title", "conversation-permanent-message",
  "conversation-permanent-confirm", "conversation-permanent-done",
]) {
  assert.ok(chatLocale.ko[key], "missing ko " + key);
  assert.ok(chatLocale.en[key], "missing en " + key);
}
assert.match(chatLocale.ko["conversation-delete-message"], /휴지통으로 옮겨요\. 30일 뒤 완전히 지워져요\./);
assert.match(chatLocale.en["conversation-delete-message"], /to trash\? It will be permanently deleted in 30 days\./);

class Node {
  constructor(tag) {
    this.tag = tag; this.className = ""; this.dataset = {}; this.attrs = {};
    this.children = []; this.listeners = {}; this.hidden = false;
    this.text = ""; this.value = ""; this.type = ""; this.disabled = false;
    this.parentNode = null; this.isConnected = true;
    this.classList = { contains: (name) => this.className.split(" ").includes(name) };
  }
  get textContent() { return this.text + this.children.map((x) => x.textContent).join(""); }
  set textContent(value) { this.text = String(value); this.children = []; }
  appendChild(child) { this.children.push(child); child.parentNode = this; return child; }
  append(...children) {
    for (const child of children) {
      if (child && child.tag === "#text") this.appendChild(child);
      else this.appendChild(child);
    }
  }
  insertBefore(child, before) {
    const index = this.children.indexOf(before);
    child.parentNode = this;
    if (index < 0) this.children.push(child); else this.children.splice(index, 0, child);
    return child;
  }
  replaceChildren(...children) {
    this.text = ""; this.children = [];
    for (const child of children) this.appendChild(child);
  }
  replaceWith(node) {
    if (!this.parentNode) return;
    const index = this.parentNode.children.indexOf(this);
    if (index >= 0) this.parentNode.children[index] = node;
    node.parentNode = this.parentNode;
  }
  remove() {
    this.isConnected = false;
    if (this.parentNode) {
      this.parentNode.children = this.parentNode.children.filter((x) => x !== this);
    }
  }
  addEventListener(type, fn) { this.listeners[type] = fn; }
  click() { return this.listeners.click ? this.listeners.click() : undefined; }
  setAttribute(name, value) { this.attrs[name] = String(value); }
  getAttribute(name) { return Object.prototype.hasOwnProperty.call(this.attrs, name) ? this.attrs[name] : null; }
  removeAttribute(name) { delete this.attrs[name]; }
  focus() {}
  querySelectorAll(selector) {
    const className = selector.startsWith(".") ? selector.slice(1) : null;
    const found = [];
    const walk = (node) => {
      for (const child of node.children || []) {
        if (child.className?.split(" ").includes(className)) found.push(child);
        walk(child);
      }
    };
    walk(this); return found;
  }
  querySelector(selector) {
    if (selector === "#historyTrashToggleButton") {
      return this.children.find((child) => child.attrs?.id === "historyTrashToggleButton") || null;
    }
    const className = selector.startsWith(".") ? selector.slice(1) : null;
    let found = null;
    const walk = (node) => {
      for (const child of node.children || []) {
        if ((className && child.className?.split(" ").includes(className)) || (!className && child.tag === selector)) {
          found = child; return;
        }
        walk(child); if (found) return;
      }
    };
    walk(this); return found;
  }
}

const section = new Node("section");
const toggle = new Node("button");
toggle.setAttribute("id", "historyTrashToggleButton");
section.appendChild(toggle);
const list = new Node("div");
const empty = new Node("p");
const status = new Node("p");
const input = new Node("input");
const document = {
  createElement: (tag) => new Node(tag),
  createTextNode: (text) => { const n = new Node("#text"); n.text = String(text); return n; },
  addEventListener: () => {},
};
const windowObj = {
  addEventListener: () => {},
  PadiemSharedTooltip: null,
  PadiemConfirmDialog: { confirm: async (spec) => { confirmCalls.push(spec); return confirmAnswer; } },
};
const confirmCalls = [];
let confirmAnswer = true;
let live = [
  { id: "chat_" + "a".repeat(32), title: "분기 예산 정리", created_at: "2026-12-17T00:00:00Z", updated_at: "2026-12-17T00:00:00Z" },
  { id: "chat_" + "b".repeat(32), title: "견적서 초안 검토", created_at: "2026-12-17T00:00:00Z", updated_at: "2026-12-17T00:00:00Z" },
];
const liveInitial = live;
let trash = [];
const calls = [];
const jsonResponse = (body, ok = true) => ({
  ok, status: ok ? 200 : 503, json: async () => body,
});
const fetch = async (url, options = {}) => {
  const method = options.method || "GET";
  const body = options.body ? JSON.parse(options.body) : null;
  calls.push({ url, method, body });
  if (url === "/api/conversations?trashed=1" && method === "GET") {
    return jsonResponse({ conversations: trash.map((row) => ({ ...row })) });
  }
  if (url.startsWith("/api/conversations?") && method === "GET") {
    return jsonResponse({ conversations: live.map((row) => ({ ...row })), next_cursor: null, has_tool: false });
  }
  if (url === "/api/conversations" && method === "GET") {
    return jsonResponse({ conversations: live.map((row) => ({ ...row })) });
  }
  if (method === "DELETE" && url.endsWith("/permanent")) {
    const id = url.split("/").slice(-2)[0];
    const row = trash.find((item) => item.id === id);
    assert.ok(row, "permanent target present");
    assert.equal(body.title, row.title);
    trash = trash.filter((item) => item.id !== id);
    return jsonResponse({ purged: true, conversation_id: id });
  }
  if (method === "POST" && url.endsWith("/restore")) {
    const id = url.split("/").slice(-2)[0];
    const row = trash.find((item) => item.id === id);
    assert.ok(row, "restore target present");
    trash = trash.filter((item) => item.id !== id);
    live.push({ ...row, deleted_at: undefined });
    return jsonResponse({ restored: true, conversation_id: id, conversation: row });
  }
  if (method === "DELETE") {
    const id = url.split("/").pop();
    const row = live.find((item) => item.id === id);
    assert.ok(row, "delete target present");
    live = live.filter((item) => item.id !== id);
    trash.push({ ...row, deleted_at: "2026-12-17T00:00:00Z" });
    return jsonResponse({ deleted: true, conversation_id: id, trashed: true });
  }
  return jsonResponse({});
};
const deps = {
  historyList: list, historySection: section, historyEmpty: empty, historyActionStatus: status,
  authState: { authenticated: true, history_ready: true, ready: true }, authViewEpoch: 1,
  clawConversationIds: new Set(), clawConversationLabelsRead: null, inFlight: false,
  conversationState: { getConversationId: () => null },
  input: { focus() {} },
  resetConversationView: () => {},
  setNote: () => {}, idleNote: () => "",
  uiT: (key, vars) => {
    let text = chatLocale.ko[key] ?? key;
    if (vars) text = text.replace(/\{(\w+)\}/g, (_, name) => String(vars[name] ?? ""));
    return text;
  },
  sidebarActionIcon: (name) => { const n = new Node("span"); n.textContent = name; return n; },
  readClawRuns: async () => ({ response: { ok: true }, data: { ok: true, runs: [] } }),
};
const sandbox = {
  window: windowObj, document, fetch, Element: class Element {},
  setTimeout, clearTimeout, Map, Set, Date, Error, JSON, Promise, String, Object, Array, Boolean,
  encodeURIComponent, console,
};
sandbox.window.window = windowObj;
vm.runInNewContext(moduleSource, sandbox);
const api = windowObj.PadiemChatHistoryModule.create(deps);
const tick = () => new Promise((resolveTick) => setTimeout(resolveTick, 0));
const rowOf = (id) => list.children.find((node) => node.dataset?.conversationId === id) || null;
const statusButton = () => status.children.find((node) => node.tag === "button") || null;

api.wireMenuListeners();
await api.loadRecentConversations();
await tick();
assert.ok(rowOf(liveInitial[0].id), "initial first live row");
assert.ok(rowOf(liveInitial[1].id), "initial second live row");

// Delete from the live list: confirm names the title and explains the 30-day trash.
const deleteA = rowOf(liveInitial[0].id).querySelector(".history-menu-delete");
await deleteA.click();
await tick();
assert.equal(calls.filter((c) => c.method === "DELETE" && !c.url.endsWith("/permanent")).length, 1);
assert.equal(rowOf(liveInitial[0].id), null, "deleted row leaves the live list");
assert.match(confirmCalls[confirmCalls.length - 1].message, /분기 예산 정리/);
assert.match(confirmCalls[confirmCalls.length - 1].message, /휴지통으로 옮겨요\. 30일 뒤 완전히 지워져요\./);
assert.match(status.textContent, /대화를 휴지통으로 옮겼어요\./);
const undo = statusButton();
assert.ok(undo && undo.textContent === "되돌리기", "undo button in status line");
await undo.click();
await tick();
assert.ok(calls.some((c) => c.method === "POST" && c.url.endsWith(`/${liveInitial[0].id}/restore`)));
assert.ok(rowOf(liveInitial[0].id), "undo puts the row back on the live list");
assert.match(status.textContent, /대화를 되돌렸어요\./);

// Delete the second row and browse the trash.
confirmAnswer = true;
const deleteB = rowOf(liveInitial[1].id).querySelector(".history-menu-delete");
await deleteB.click();
await tick();
assert.equal(rowOf(liveInitial[1].id), null);
assert.equal(toggle.getAttribute("aria-pressed"), "false");
await toggle.click();
await tick();
assert.equal(toggle.getAttribute("aria-pressed"), "true");
assert.ok(calls.some((c) => c.method === "GET" && c.url === "/api/conversations?trashed=1"));
const trashB = rowOf(liveInitial[1].id);
assert.ok(trashB, "trashed row appears in trash list");
assert.ok(trashB.querySelector(".history-trash-restore"));
assert.ok(trashB.querySelector(".history-trash-permanent"));

// Permanent delete requires confirmation (title in the message) and sends {title}.
confirmAnswer = false;
const beforePermanent = calls.filter((c) => c.url.endsWith("/permanent")).length;
const permanent = trashB.querySelector(".history-trash-permanent");
await permanent.click();
await tick();
assert.equal(calls.filter((c) => c.url.endsWith("/permanent")).length, beforePermanent);
assert.match(confirmCalls[confirmCalls.length - 1].message, /견적서 초안 검토/);
confirmAnswer = true;
await permanent.click();
await tick();
assert.equal(calls.filter((c) => c.method === "DELETE" && c.url.endsWith("/permanent")).length, 1);
assert.equal(rowOf(liveInitial[1].id), null, "permanently deleted row leaves trash");
assert.equal(empty.hidden, false);
assert.match(empty.textContent, /휴지통이 비어 있어요\./);
assert.match(status.textContent, /대화를 완전히 지웠어요\./);

// Restore through the trash list: toggle off, delete the first row again, then restore it.
await toggle.click();
await tick();
assert.equal(toggle.getAttribute("aria-pressed"), "false");
const liveDeleteForTrash = rowOf(liveInitial[0].id).querySelector(".history-menu-delete");
await liveDeleteForTrash.click();
await tick();
await toggle.click();
await tick();
const trashA = rowOf(liveInitial[0].id);
assert.ok(trashA, "row moved to trash before restore");
await trashA.querySelector(".history-trash-restore").click();
await tick();
assert.ok(calls.some((c) => c.method === "POST" && c.url.endsWith(`/${liveInitial[0].id}/restore`)));
assert.equal(rowOf(liveInitial[0].id), null, "restored row leaves trash list");
assert.match(empty.textContent, /휴지통이 비어 있어요\./);
await toggle.click();
await tick();
assert.ok(rowOf(liveInitial[0].id), "restored row is back in the live list");
console.log("CONVERSATION_TRASH_RUNTIME_CONTRACT=PASS");
