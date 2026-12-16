import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import vm from "node:vm";

const staticDir = resolve(dirname(fileURLToPath(import.meta.url)), "../static");
const js = readFileSync(resolve(staticDir, "claw-account-skills.js"), "utf8");
const locale = readFileSync(resolve(staticDir, "locale-account-skills.js"), "utf8");
assert.doesNotMatch(js, /[가-힣]|\.innerHTML|\.insertAdjacentHTML|eval\(/);
for (const key of ["skill-library-trash-toggle", "skill-library-restore",
  "skill-library-permanent", "skill-library-undo"]) {
  assert.equal(locale.split('"' + key + '"').length, 3, key);
}
assert.match(locale, /"skill-library-deleted": "휴지통으로 옮겼어요\. 30일 뒤 완전히 지워져요\."/);

class Node {
  constructor(tag) {
    this.tag = tag; this.dataset = {}; this.children = []; this.handlers = {};
    this.hidden = false; this.isConnected = true; this.disabled = false;
    this.value = ""; this.text = ""; this.className = "";
  }
  set textContent(value) { this.text = String(value); this.children = []; }
  get textContent() { return this.text + this.children.map(x => x.textContent).join(""); }
  appendChild(child) { this.children.push(child); child.parent = this; return child; }
  append(...children) { children.forEach(child => this.appendChild(child)); }
  replaceChildren(...children) { this.text = ""; this.children = []; this.append(...children); }
  addEventListener(event, fn) { this.handlers[event] = fn; }
  click() { return this.handlers.click?.(); }
  remove() {
    this.isConnected = false;
    if (this.parent) this.parent.children = this.parent.children.filter(x => x !== this);
  }
  setAttribute(name, value) { this[name] = String(value); }
  querySelector(selector) {
    const className = selector.startsWith(".") ? selector.slice(1) : null;
    let found = null;
    const walk = node => {
      for (const child of node.children) {
        if ((className && child.className?.split(" ").includes(className))
            || (!className && child.tag === selector)) { found = child; return; }
        walk(child); if (found) return;
      }
    };
    walk(this); return found;
  }
}
const library = new Node("section"); library.hidden = true;
const list = new Node("div"), status = new Node("p"), toggle = new Node("button");
const elements = {
  accountSkillList: list, librarySkillsPanel: library,
  accountSkillLibraryStatus: status, accountSkillTrashToggle: toggle,
};
const events = new Map();
let owner = "account-a";
let confirmDecision = false;
let confirmCalls = 0;
const window = {
  __padiemLocale: { text: (key, vars) => key + (vars ? JSON.stringify(vars) : "") },
  PadiemAuthSession: { get: () => ({authenticated: true, ownerKey: owner}) },
  PadiemConfirmDialog: {confirm: async () => { confirmCalls++; return confirmDecision; }},
  addEventListener: (type, fn) => events.set(type, [...(events.get(type) || []), fn]),
  dispatchEvent: event => (events.get(event.type) || []).forEach(fn => fn(event)),
};
const document = {
  getElementById: id => elements[id] || null,
  createElement: tag => new Node(tag),
  querySelector: selector => selector === ".app-shell" ? {dataset: {state: "library"}} : null,
  querySelectorAll: () => [],
};
const sid = "skl_" + "c".repeat(32);
const otherSid = "skl_" + "d".repeat(32);
let live = [{skill_id: sid, name: "Approved", description: "Example", enabled: true}];
let trash = [];
const calls = [];
const fetch = async (url, options) => {
  const method = options.method || "GET";
  const body = options.body ? JSON.parse(options.body) : null;
  calls.push({url, method, body});
  let response = {ok: true};
  if (url.includes("?trashed=1") && method === "GET") {
    response = {ok: true, skills: trash.slice(), next_cursor: null};
  } else if (url.endsWith("/api/claw/skills") && method === "GET") {
    response = {ok: true, skills: live.slice(), next_cursor: null};
  } else if (url.endsWith("/" + sid) && method === "DELETE") {
    const row = live.find(item => item.skill_id === sid);
    live = live.filter(item => item.skill_id !== sid);
    trash.push({...row, deleted_at: "2026-12-17T00:00:00Z"});
    response = {ok: true, deleted: true, trashed: true};
  } else if (url.endsWith("/" + sid + "/restore") && method === "POST") {
    const row = trash.find(item => item.skill_id === sid);
    trash = trash.filter(item => item.skill_id !== sid);
    live.push({...row, deleted_at: undefined});
    response = {ok: true, restored: true, skill: row};
  } else if (url.endsWith("/" + sid + "/permanent") && method === "DELETE") {
    assert.equal(body.name, "Approved");
    trash = trash.filter(item => item.skill_id !== sid);
    response = {ok: true, purged: true};
  } else if (url.endsWith("/" + otherSid + "/restore") && method === "POST") {
    const row = trash.find(item => item.skill_id === otherSid);
    trash = trash.filter(item => item.skill_id !== otherSid);
    live.push({...row, deleted_at: undefined});
    response = {ok: true, restored: true, skill: row};
  }
  return {ok: true, json: async () => response};
};
class CustomEvent { constructor(type) { this.type = type; }}
vm.runInNewContext(js, {window, document, fetch, CustomEvent});
const api = window.PadiemAccountSkills;
const tick = () => new Promise(resolve => setTimeout(resolve, 0));
const find = (node, key) => {
  if (node.dataset?.skillLocale === key) return node;
  for (const child of node.children) {
    const result = find(child, key); if (result) return result;
  }
  return null;
};
library.hidden = false;
await api.openLibrary();
assert.ok(find(list, "skill-library-delete"));
confirmDecision = false;
await find(list, "skill-library-delete").click();
assert.equal(calls.filter(x => x.method === "DELETE").length, 0);
confirmDecision = true;
await find(list, "skill-library-delete").click();
assert.equal(calls.filter(x => x.url.endsWith("/" + sid) && x.method === "DELETE").length, 1);
assert.equal(list.children.length, 0);
assert.ok(status.textContent.includes("skill-library-deleted"));
assert.ok(find(status, "skill-library-undo"));
await find(status, "skill-library-undo").click();
await tick();
assert.ok(calls.some(x => x.url.endsWith("/" + sid + "/restore") && x.method === "POST"));
assert.equal(live.length, 1);
assert.ok(find(list, "skill-library-delete"));

// Move to trash again, then browse trash through the toggle.
await find(list, "skill-library-delete").click();
toggle.click();
await tick();
assert.ok(calls.some(x => x.url.endsWith("/api/claw/skills?trashed=1") && x.method === "GET"));
assert.equal(list.children.length, 1);
const restoreBtn = find(list, "skill-library-restore");
const permanentBtn = find(list, "skill-library-permanent");
assert.ok(restoreBtn && permanentBtn);
confirmDecision = false;
await permanentBtn.click();
await tick();
assert.equal(calls.filter(x => x.url.endsWith("/permanent")).length, 0);
confirmDecision = true;
await permanentBtn.click();
await tick();
assert.equal(calls.filter(x => x.url.endsWith("/permanent")).length, 1);
assert.equal(trash.length, 0);
assert.ok(status.textContent.includes("skill-library-permanent-done"));

// Restore from trash returns the skill to the live list.
trash.push({skill_id: otherSid, name: "Other", description: "Example",
  deleted_at: "2026-12-17T00:00:00Z"});
live = [];
toggle.click();
await tick();
toggle.click();
await tick();
assert.equal(list.children.length, 1);
const restore2 = find(list.children[0], "skill-library-restore");
assert.ok(restore2);
await restore2.click();
await tick();
assert.ok(calls.some(x => x.url.endsWith("/" + otherSid + "/restore")));
assert.equal(live.length, 1);
assert.equal(confirmCalls, 5);
console.log("SKILL_TRASH_RUNTIME_CONTRACT=PASS");
