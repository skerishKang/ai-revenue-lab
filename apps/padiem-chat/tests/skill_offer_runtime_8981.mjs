import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import vm from "node:vm";

const staticDir = resolve(dirname(fileURLToPath(import.meta.url)), "../static");
const js = readFileSync(resolve(staticDir, "claw-account-skills.js"), "utf8");
const css = readFileSync(resolve(staticDir, "claw-account-skills.css"), "utf8");
const html = readFileSync(resolve(staticDir, "index.html"), "utf8");
const locale = readFileSync(resolve(staticDir, "locale-account-skills.js"), "utf8");
assert.doesNotMatch(js, /[가-힣]|\.innerHTML|\.insertAdjacentHTML|eval\(/);
assert.doesNotMatch(css, /!important|rgba\(|#[0-9a-f]{3,8}\b/i);
assert.match(html, /id="librarySkillsPanel"/);
assert.match(html, /data-skill-locale="skill-library-heading"/);
for (const key of ["skill-offer-title", "skill-review-not-saved", "skill-library-tab"]) {
  assert.equal(locale.split('"' + key + '"').length, 3);
}

class Node {
  constructor(tag) {
    this.tag = tag; this.dataset = {}; this.children = []; this.handlers = {};
    this.hidden = false; this.isConnected = true; this.disabled = false;
    this.value = ""; this.text = "";
  }
  set textContent(value) { this.text = String(value); this.children = []; }
  get textContent() { return this.text + this.children.map(x => x.textContent).join(""); }
  appendChild(child) { this.children.push(child); child.parent = this; return child; }
  append(...children) { children.forEach(child => this.appendChild(child)); }
  replaceChildren(...children) { this.text = ""; this.children = []; this.append(...children); }
  addEventListener(event, fn) { this.handlers[event] = fn; }
  click() { return this.handlers.click?.(); }
  input() { return this.handlers.input?.(); }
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
const list = new Node("div"), status = new Node("p");
const heading = new Node("h3"); heading.dataset.skillLocale = "skill-library-heading";
const elements = {accountSkillList: list, librarySkillsPanel: library, accountSkillLibraryStatus: status};
const events = new Map();
let owner = "account-a";
let confirmDecision = false;
let confirmCalls = 0;
const window = {
  __padiemLocale: { text: key => key },
  PadiemAuthSession: { get: () => ({authenticated: true, ownerKey: owner}) },
  PadiemConfirmDialog: {confirm: async () => { confirmCalls++; return confirmDecision; }},
  addEventListener: (type, fn) => events.set(type, [...(events.get(type) || []), fn]),
  dispatchEvent: event => (events.get(event.type) || []).forEach(fn => fn(event)),
};
const document = {
  getElementById: id => elements[id] || null,
  createElement: tag => new Node(tag),
  querySelector: selector => selector === ".app-shell" ? {dataset: {state: "library"}} : null,
  querySelectorAll: selector => selector === "[data-skill-locale]" ? [heading] : [],
};
const workId = "run_" + "a".repeat(24);
const receipt = n => "dsp_" + n.repeat(32);
const sid = "skl_" + "c".repeat(32);
const initial = {
  proposal_id: "skp_" + "1".repeat(32), digest: "d1", name: "Example",
  description: "When needed", steps: [
    {text:"Read", source:"execution", ref:receipt("a")},
    {text:"Write", source:"execution", ref:receipt("b")},
  ],
};
const calls = [];
const fetch = async (url, options) => {
  const body = options.body ? JSON.parse(options.body) : null;
  calls.push({url, method:options.method, body, owner});
  let response = {ok: true};
  if (url.endsWith("/proposals") && options.method === "POST") response.proposal = initial;
  else if (url.endsWith("/proposals") && options.method === "PATCH")
    response.proposal = {...initial, name:"[REDACTED]", digest:"d2"};
  else if (url.endsWith("/approve")) response.skill = {skill_id:sid, name:"[REDACTED]"};
  else if (url.endsWith("/reject")) response.deleted = true;
  else if (url.endsWith("/skills")) response = {
    ok:true, skills:owner === "account-a" ? [{skill_id:sid,name:"Approved",description:"Example"}] : [],
    next_cursor:null
  };
  else if (url.endsWith("/" + sid) && options.method === "GET")
    response.skill = {skill_id:sid,name:"Approved",description:"Example",steps:[{text:"Read"}]};
  else if (url.endsWith("/" + sid) && options.method === "DELETE") response.deleted = true;
  return {ok:true, json:async () => response};
};
class CustomEvent { constructor(type) { this.type = type; }}
vm.runInNewContext(js, {window, document, fetch, CustomEvent});
assert.equal(heading.textContent, "skill-library-heading");
const api = window.PadiemAccountSkills;
const article = new Node("article"), body = new Node("div");
body.className = "assistant-body"; article.appendChild(body);
const progress = (letter, stage = "result") => ({
  pc_run_id: workId, dispatch_id:receipt(letter), stage,
});
const getByKey = (node, key) => {
  if (node.dataset?.skillLocale === key) return node;
  for (const child of node.children) {
    const result = getByKey(child, key); if (result) return result;
  }
  return null;
};
assert.equal(await api.offerCompleted(article,workId),false);
api.observePcProgress(workId,progress("a","accepted"));
api.observePcProgress(workId,progress("a"));
assert.equal(await api.offerCompleted(article,workId),false);
api.observePcProgress(workId,progress("b"));
assert.equal(await api.offerCompleted(article,workId),true);
assert.equal(await api.offerCompleted(article,workId),false);
assert.equal(calls.filter(x => x.method === "POST" && x.url.endsWith("/proposals")).length,1);
const card = body.querySelector(".account-skill-offer");
assert.ok(card);
assert.equal(calls.some(x => x.url.endsWith("/approve")),false);
await getByKey(card,"skill-offer-review").click();
const nameInput = card.querySelector("input");
nameInput.value = "Custom name"; nameInput.input();
assert.equal(getByKey(card,"skill-review-save").disabled,true);
await getByKey(card,"skill-review-edit-check").click();
assert.equal(calls.filter(x=>x.method==="PATCH").length,1);
assert.equal(calls.find(x=>x.method==="PATCH").body.document.name,"Custom name");
assert.equal(getByKey(card,"skill-review-save").disabled,false);
await getByKey(card,"skill-review-save").click();
assert.equal(calls.find(x => x.url.endsWith("/approve")).body.digest,"d2");
assert.ok(getByKey(card,"skill-review-saved"));
library.hidden = false;
await api.openLibrary();
assert.ok(getByKey(list,"skill-library-delete"));
confirmDecision = false;
await getByKey(list,"skill-library-delete").click();
assert.equal(calls.filter(x=>x.method==="DELETE").length,0);
confirmDecision = true;
await getByKey(list,"skill-library-delete").click();
assert.equal(calls.filter(x=>x.method==="DELETE").length,1);
assert.equal(confirmCalls,2);
owner = "account-b";
window.dispatchEvent(new CustomEvent("padiem:auth-state"));
assert.equal(list.children.length,0);
await api.openLibrary();
assert.equal(getByKey(list,"skill-library-delete"),null);
console.log("SKILL_RUNTIME_CONTRACT=PASS cases=12");
