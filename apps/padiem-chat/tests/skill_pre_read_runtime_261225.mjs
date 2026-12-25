import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import vm from "node:vm";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "../static");
const src = readFileSync(resolve(root, "claw-skill-reference.js"), "utf8");
const SKILL = "skl_" + "a".repeat(32);
const STREAM = "POST /api/chat/stream";
const PREF = "GET /api/claw/skills?view=preferences";
const QUERY = "GET /api/claw/skills?query=" + encodeURIComponent("보고서 점검해 줘");
const flush = () => new Promise(resolve => setImmediate(resolve));

class Element {
  constructor(tag) {
    this.tag = tag; this.children = []; this.dataset = {}; this.attributes = {};
    this.handlers = new Map(); this.isConnected = true; this.hidden = false;
    this.disabled = false; this.text = ""; this.firstChild = null;
  }
  set textContent(v) { this.text = String(v); this.children = []; }
  get textContent() { return this.text + this.children.map(c => c.textContent).join(""); }
  appendChild(node) { this.children.push(node); node.parent = this; this.firstChild = this.children[0]; return node; }
  append(...nodes) { nodes.forEach(node => this.appendChild(node)); }
  insertBefore(node, after) {
    const index = after ? this.children.indexOf(after) : -1;
    if (index === -1) return this.appendChild(node);
    this.children.splice(index, 0, node); node.parent = this; this.firstChild = this.children[0]; return node;
  }
  addEventListener(name, fn) { this.handlers.set(name, fn); }
  removeEventListener(name) { this.handlers.delete(name); }
  setAttribute(k, v) { this.attributes[k] = String(v); }
  querySelector(selector) {
    const klass = selector.startsWith(".") ? selector.slice(1) : null;
    for (const child of this.children) {
      if (klass && child.className?.split(" ").includes(klass)) return child;
      if (selector === child.tag) return child;
      const nested = child.querySelector(selector); if (nested) return nested;
    }
    return null;
  }
}

let clock = 1_000_000;
let owner = "user-a";
let authSummary = { auto_reference_enabled: true, has_saved_skills: false };
let authAvailable = true;
const preferences = new Map();
const saved = new Map();
const replies = new Map();
const calls = [];
const events = new Map();
const docEvents = new Map();
const ids = {
  accountSkillAutoReferenceSection: new Element("section"),
  accountSkillAutoReferenceToggle: new Element("button"),
  accountSkillAutoReferenceNote: new Element("p"),
};
const document = {
  visibilityState: "visible",
  getElementById: key => ids[key] ?? null,
  createElement: tag => new Element(tag),
  querySelectorAll: () => [],
  addEventListener: (key, cb) => {
    docEvents.set(key, [...(docEvents.get(key) || []), cb]);
  },
  removeEventListener: (key, cb) => {
    docEvents.set(key, (docEvents.get(key) || []).filter(v => v !== cb));
  },
};
const json = data => ({ ok: true, status: 200, json: async () => data });
const stateFor = who => preferences.get(who) || {
  auto_reference_enabled: true,
  has_saved_skills: saved.get(who) ?? false,
};
let prefFailure = null;
let nextPreference = null;
let nextQuery = null;
const deferred = () => {
  let resolve, reject;
  const promise = new Promise((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
};
const fetch = async (url, options = {}) => {
  const method = options.method || "GET";
  calls.push({ line: `${method} ${url}`, url, owner, method });
  if (url.endsWith("?view=preferences")) {
    if (prefFailure === "reject") throw new Error("network");
    if (prefFailure === "http") return { ok: false, status: 503, json: async () => ({ ok: false }) };
    if (nextPreference) {
      const pending = nextPreference.promise;
      nextPreference = null;
      return pending;
    }
    return json({ ok: true, ...stateFor(owner) });
  }
  if (url === "/api/claw/skills" && method === "PATCH") {
    const value = JSON.parse(options.body).auto_reference_enabled;
    preferences.set(owner, { ...stateFor(owner), auto_reference_enabled: value });
    return json({ ok: true, auto_reference_enabled: value, ...stateFor(owner) });
  }
  if (url.startsWith("/api/claw/skills?query=")) {
    if (nextQuery) {
      const pending = nextQuery.promise;
      nextQuery = null;
      return pending;
    }
    const current = stateFor(owner);
    if (!current.auto_reference_enabled) {
      return json({ ok: true, mode: "none", matches: [], selected: null, skills: [],
        next_cursor: null, auto_reference_enabled: false, has_saved_skills: current.has_saved_skills });
    }
    const reply = replies.get(owner) || {
      ok: true, mode: "auto", selected: { skill_id: SKILL, name: "보고서 점검", version: 1 },
      matches: [{ skill_id: SKILL, name: "보고서 점검", version: 1 }], skills: [],
      next_cursor: null,
    };
    return json({ ...reply, ...current });
  }
  if (url === "/api/claw/skills") return json({ ok: true, skills: [], next_cursor: null });
  throw new Error("unexpected " + method + " " + url);
};
const window = {
  __padiemLocale: { text: key => key },
  PadiemAuthSession: { get: () => ({ authenticated: true, ownerKey: owner }) },
  PadiemAuthStatusRead: {
    last: () => authAvailable && authSummary
      ? { ok: true, status: 200, data: {
          authenticated: true, user: { email: owner }, account_skill_reference: authSummary,
        } }
      : null,
  },
  addEventListener: (key, cb) => { events.set(key, [...(events.get(key) || []), cb]); },
  removeEventListener: (key, cb) => { events.set(key, (events.get(key) || []).filter(v => v !== cb)); },
  dispatchEvent: event => { for (const cb of events.get(event.type) || []) cb(event); },
};
class CustomEvent { constructor(type) { this.type = type; } }
vm.runInNewContext(src, {
  window, document, fetch, CustomEvent,
  Date: { now: () => clock },
});
const api = window.PadiemSkillReference;
const article = new Element("article"), body = new Element("div");
body.className = "assistant-body"; article.appendChild(body);
const message = [{ role: "user", content: "보고서 점검해 줘" }];

async function send(from = calls.length) {
  const skill = await api.prepareTurn(article, message, {});
  calls.push({ line: STREAM, url: "/api/chat/stream", owner, method: "POST" });
  return { skill, lines: calls.slice(from).map(call => call.line) };
}
function switchTo(next, summary, available = true) {
  owner = next;
  authSummary = summary;
  authAvailable = available;
  window.dispatchEvent(new CustomEvent("padiem:auth-state"));
}
function becomeVisible() {
  document.visibilityState = "visible";
  for (const cb of docEvents.get("visibilitychange") || []) cb({ type: "visibilitychange" });
}
function becomeHidden() {
  document.visibilityState = "hidden";
  for (const cb of docEvents.get("visibilitychange") || []) cb({ type: "visibilitychange" });
}

const out = {};
// 화면 부팅: 이미 읽은 인증 답을 쓰고 요청을 만들지 않는다.
assert.equal(calls.length, 0, "boot must not add requests");
out.boot = { calls: calls.length, enabled: api.enabled() };

// 1) 스킬 없는 계정: 연 직후와 10분 뒤 모두 보내기 전 스킬 요청 0개.
let from = calls.length;
let result = await send(from);
assert.deepEqual(result.lines, [STREAM]);
out.no_skills_boot = result.lines;
clock += 10 * 60 * 1000;
from = calls.length;
result = await send(from);
assert.deepEqual(result.lines, [STREAM]);
out.no_skills_10min = result.lines;

// 2) 자동 참고 설정이 꺼진 계정: 연 직후와 10분 뒤 모두 0개.
preferences.set(owner, { auto_reference_enabled: false, has_saved_skills: true });
authSummary = { auto_reference_enabled: false, has_saved_skills: true };
window.dispatchEvent(new CustomEvent("padiem:auth-state"));
from = calls.length;
result = await send(from);
assert.deepEqual(result.lines, [STREAM]);
out.setting_off_boot = result.lines;
clock += 10 * 60 * 1000;
from = calls.length;
result = await send(from);
assert.deepEqual(result.lines, [STREAM]);
out.setting_off_10min = result.lines;

// 3) 스킬 있는 계정: 연 직후와 10분 뒤 모두 찾기 1개만.
preferences.set(owner, { auto_reference_enabled: true, has_saved_skills: true });
authSummary = { auto_reference_enabled: true, has_saved_skills: true };
window.dispatchEvent(new CustomEvent("padiem:auth-state"));
from = calls.length;
result = await send(from);
assert.deepEqual(result.lines, [QUERY, STREAM]);
assert.equal(result.skill.mode, "select");
out.has_skills_boot = result.lines;
clock += 10 * 60 * 1000;
from = calls.length;
result = await send(from);
assert.deepEqual(result.lines, [QUERY, STREAM]);
out.has_skills_10min = result.lines;

// 4) 미리 읽기 실패(인증 요약 없음): 한 번도 못 읽은 계정은 지금처럼 설정, 찾기.
switchTo("user-b", null, false);
preferences.set(owner, { auto_reference_enabled: true, has_saved_skills: true });
from = calls.length;
result = await send(from);
assert.deepEqual(result.lines, [PREF, QUERY, STREAM]);
out.pre_read_failed = result.lines;
clock += 10 * 60 * 1000;
from = calls.length;
result = await send(from);
assert.deepEqual(result.lines, [QUERY, STREAM]);
out.pre_read_failed_10min = result.lines;

// 5) 계정 바뀜: 앞 계정의 값을 버리고 새 계정 값을 쓴다.
switchTo("user-a", { auto_reference_enabled: true, has_saved_skills: false });
from = calls.length;
result = await send(from);
assert.deepEqual(result.lines, [STREAM]);
switchTo("user-c", { auto_reference_enabled: true, has_saved_skills: true });
preferences.set("user-c", { auto_reference_enabled: true, has_saved_skills: true });
from = calls.length;
result = await send(from);
assert.deepEqual(result.lines, [QUERY, STREAM]);
out.account_changed = result.lines;

// 6) 방금 스킬을 만든 뒤: 이벤트가 미리 읽은 값을 버리고 설정을 다시 읽는다.
switchTo("user-d", { auto_reference_enabled: true, has_saved_skills: false });
await send();
preferences.set("user-d", { auto_reference_enabled: true, has_saved_skills: true });
const eventAt = calls.length;
window.dispatchEvent(new CustomEvent("padiem:account-skill-changed"));
result = await send(eventAt);
assert.deepEqual(result.lines, [PREF, QUERY, STREAM]);
out.just_created = result.lines;

// 7) 화면이 다시 보이면 뒤에서 한 번 읽고, 그 읽기 중에도 질문은 기다리지 않는다.
preferences.set("user-e", { auto_reference_enabled: true, has_saved_skills: true });
switchTo("user-e", { auto_reference_enabled: true, has_saved_skills: true });
await send();
preferences.set("user-e", { auto_reference_enabled: false, has_saved_skills: true });
becomeHidden();
const bgCallsBefore = calls.length;
const bgPref = deferred();
nextPreference = bgPref;
becomeVisible();
const bgStarted = calls.slice(bgCallsBefore).map(call => call.line);
assert.deepEqual(bgStarted, [PREF]);
becomeVisible(); // 이미 읽는 중이면 또 읽지 않는다.
assert.deepEqual(calls.slice(bgCallsBefore).map(call => call.line), [PREF]);
from = calls.length;
result = await send(from); // 읽기를 기다리지 않고 전 값(스킬 있음)으로 찾기
assert.deepEqual(result.lines, [QUERY, STREAM]);
bgPref.resolve({ ok: true, json: async () => ({
  ok: true, auto_reference_enabled: false, has_saved_skills: true }) });
await flush();
from = calls.length;
result = await send(from); // 뒤에서 읽은 새 값(설정 꺼짐)을 쓴다
assert.deepEqual(result.lines, [STREAM]);
out.visibility_once_and_no_wait = {
  started: bgStarted,
  during: [QUERY, STREAM],
  after: [STREAM],
};

// 8) 뒤에서 읽기가 실패하면 전에 읽은 값을 그대로 쓴다.
preferences.set("user-f", { auto_reference_enabled: true, has_saved_skills: true });
switchTo("user-f", { auto_reference_enabled: true, has_saved_skills: true });
await send();
prefFailure = "reject";
const failCallsBefore = calls.length;
becomeVisible();
await flush();
assert.deepEqual(calls.slice(failCallsBefore).map(call => call.line), [PREF]);
from = calls.length;
result = await send(from);
assert.deepEqual(result.lines, [QUERY, STREAM]);
prefFailure = "http";
from = calls.length;
becomeVisible();
await flush();
assert.deepEqual(calls.slice(from).map(call => call.line), [PREF]);
from = calls.length;
result = await send(from);
assert.deepEqual(result.lines, [QUERY, STREAM]);
prefFailure = null;
out.visibility_failure = result.lines;

// 9) 계정이 바뀌면 앞 계정으로 보낸 늦은 설정 답과 늦은 찾기 답을 버린다.
switchTo("user-h", { auto_reference_enabled: true, has_saved_skills: false });
await send();
const latePref = deferred();
nextPreference = latePref;
becomeVisible();
switchTo("user-i", { auto_reference_enabled: true, has_saved_skills: true });
preferences.set("user-i", { auto_reference_enabled: true, has_saved_skills: true });
from = calls.length;
result = await send(from);
assert.deepEqual(result.lines, [QUERY, STREAM]);
latePref.resolve({ ok: true, json: async () => ({
  ok: true, auto_reference_enabled: false, has_saved_skills: true }) });
await flush();
from = calls.length;
result = await send(from);
assert.deepEqual(result.lines, [QUERY, STREAM]);
out.late_pref_discarded = result.lines;

switchTo("user-j", { auto_reference_enabled: true, has_saved_skills: true });
preferences.set("user-j", { auto_reference_enabled: true, has_saved_skills: true });
const lateQuery = deferred();
nextQuery = lateQuery;
const pendingA = api.prepareTurn(article, message, {});
await flush();
switchTo("user-k", { auto_reference_enabled: true, has_saved_skills: true });
preferences.set("user-k", { auto_reference_enabled: true, has_saved_skills: true });
from = calls.length;
result = await send(from);
assert.deepEqual(result.lines, [QUERY, STREAM]);
lateQuery.resolve({ ok: true, json: async () => ({
  ok: true, mode: "auto",
  selected: { skill_id: SKILL, name: "앞 계정 스킬", version: 1 },
  matches: [{ skill_id: SKILL, name: "앞 계정 스킬", version: 1 }],
  auto_reference_enabled: true, has_saved_skills: true,
}) });
assert.equal((await pendingA).mode, "off");
from = calls.length;
result = await send(from);
assert.deepEqual(result.lines, [QUERY, STREAM]);
out.late_query_discarded = result.lines;

console.log(JSON.stringify(out));
