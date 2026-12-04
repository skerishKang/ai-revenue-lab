import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import vm from "node:vm";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "../static");
const src = readFileSync(resolve(root, "claw-skill-reference.js"), "utf8");
const SKILL_A = "skl_" + "a".repeat(32);
const SKILL_B = "skl_" + "b".repeat(32);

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
  setAttribute(k,v) { this.attributes[k] = String(v); }
  querySelector(selector) {
    const klass = selector.startsWith(".") ? selector.slice(1) : null;
    for (const child of this.children) {
      if (klass && child.className?.split(" ").includes(klass)) return child;
      if (selector === child.tag) return child;
      const nested = child.querySelector(selector); if (nested) return nested;
    }
    return null;
  }
  remove() {
    this.isConnected = false;
    if (this.parent) this.parent.children = this.parent.children.filter(x => x !== this);
  }
  click() { if (!this.disabled) return this.handlers.get("click")?.(); }
}

let owner = "user-a";
const preferences = new Map(), events = new Map(), calls = [];
const ids = {
  accountSkillAutoReferenceSection: new Element("section"),
  accountSkillAutoReferenceToggle: new Element("button"),
  accountSkillAutoReferenceNote: new Element("p"),
};
const document = {
  getElementById: key => ids[key] ?? null,
  createElement: tag => new Element(tag),
  querySelectorAll: () => [],
};
let reply = {ok: true, mode: "auto", selected: {
  skill_id: SKILL_A, name: "Check reports", version: 1,
}, matches: [{skill_id: SKILL_A,name:"Check reports",version:1}]};
const fetch = async (url, options) => {
  calls.push({url, options,owner});
  if (url.endsWith("?view=preferences")) {
    return {ok:true,json:async()=>({
      ok:true,auto_reference_enabled:preferences.get(owner) ?? true,
    })};
  }
  if (url.endsWith("/skills") && options.method === "PATCH") {
    const value = JSON.parse(options.body).auto_reference_enabled;
    preferences.set(owner,value);
    return {ok:true,json:async()=>({ok:true,auto_reference_enabled:value})};
  }
  return {ok:true,json:async()=>reply};
};
const window = {
  __padiemLocale: {text: (key, vars) => key === "skill-reference-used"
    ? "Referenced: " + vars.name : key},
  PadiemAuthSession: { get: () => ({authenticated:true, ownerKey:owner}) },
  addEventListener: (key,cb) => { events.set(key,[...(events.get(key)||[]),cb]); },
  removeEventListener: (key,cb) => events.set(key,(events.get(key)||[]).filter(v=>v!==cb)),
  dispatchEvent: event => { for(const cb of events.get(event.type)||[])cb(event); },
};
class CustomEvent {constructor(type){this.type=type;}}
vm.runInNewContext(src,{window,document,fetch,CustomEvent});
const api = window.PadiemSkillReference;
const article = new Element("article"), body = new Element("div");
body.className = "assistant-body"; article.appendChild(body);
const message = [{role:"user",content:"Check reports next week"}];
assert.equal(api.enabled(),false,"unknown setting must not auto-apply");
await api.refreshSetting();
assert.equal(api.enabled(),true);
assert.equal(ids.accountSkillAutoReferenceToggle.attributes["aria-checked"],"true");
const auto = await api.prepareTurn(article,message,{});
assert.equal(auto.mode,"select");
assert.equal(auto.skill_id,SKILL_A);
assert.equal(calls.length,2);

let used = 0;
api.renderUsed(article,auto,async()=>{used++;});
const usedRow = body.querySelector(".account-skill-used");
assert.ok(usedRow);
assert.match(usedRow.textContent,/Referenced: Check reports/);
const exclude = usedRow.querySelector(".account-skill-action");
await exclude.click();
assert.equal(used,1);
assert.equal(exclude.disabled,false);
assert.equal(body.querySelector(".account-skill-used"),usedRow);

reply = {ok: true,mode:"choose",selected:null,matches:[
  {skill_id:SKILL_A,name:"Check reports",version:1},
  {skill_id:SKILL_B,name:"Check receipts",version:2}
]};
const choicePromise = api.prepareTurn(article,message,{});
await new Promise(resolve => setImmediate(resolve));
const choice = body.querySelector(".account-skill-choice");
assert.ok(choice,"ambiguous candidates must wait for a user choice");
assert.match(choice.textContent,/skill-reference-choose-title/);
let pick = choice.querySelector(".account-skill-action");
assert.ok(pick);
await pick.click();
assert.equal((await choicePromise).skill_id,SKILL_A);
assert.equal(body.querySelector(".account-skill-choice"),null);

const declinePromise = api.prepareTurn(article,message,{});
await new Promise(resolve => setImmediate(resolve));
const decline = body.querySelector(".account-skill-choice");
const buttons = decline.querySelector(".account-skill-actions").children;
await buttons.at(-1).click();
assert.equal((await declinePromise).mode,"off");

await api.setEnabled(false);
assert.equal(preferences.get(owner),false);
const requestsBeforeOff = calls.length;
assert.equal(api.enabled(),false);
assert.equal(ids.accountSkillAutoReferenceToggle.attributes["aria-checked"],"false");
assert.equal((await api.prepareTurn(article,message,{})).mode,"off");
assert.equal(calls.length,requestsBeforeOff);
assert.equal((await api.prepareTurn(article,message,{accountSkillOff:true})).mode,"off");

owner = "user-b";
window.dispatchEvent(new CustomEvent("padiem:auth-state"));
await api.refreshSetting();
assert.equal(api.enabled(),true,"other account must not inherit opt-out");
owner = "user-a";
window.dispatchEvent(new CustomEvent("padiem:auth-state"));
await api.refreshSetting();
assert.equal(api.enabled(),false,"original account's server preference must persist");
await api.setEnabled(true);
assert.equal(api.enabled(),true);
console.log("SKILL_REFERENCE_RUNTIME=PASS cases=12");
