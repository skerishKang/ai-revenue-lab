import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import vm from "node:vm";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "../static");
const source = readFileSync(resolve(root, "memory-suggestion.js"), "utf8");
assert.doesNotMatch(source, /\b(?:localStorage|sessionStorage)\b/);

class Node {
  constructor(tag) {
    this.tag = tag; this.children = []; this.handlers = {}; this.dataset = {};
    this.attributes = {}; this.hidden = false; this.disabled = false;
    this.isConnected = true; this.text = ""; this.parent = null;
  }
  set textContent(value) { this.text = String(value); this.children = []; }
  get textContent() { return this.text + this.children.map(x => x.textContent).join(""); }
  appendChild(node) { this.children.push(node); node.parent = this; return node; }
  append(...nodes) { nodes.forEach(n => this.appendChild(n)); }
  replaceChildren(...nodes) { this.children = []; this.text = ""; this.append(...nodes); }
  addEventListener(key,fn) { this.handlers[key] = fn; }
  click() { if (!this.disabled) return this.handlers.click?.(); }
  setAttribute(key,value) { this.attributes[key] = String(value); }
  remove() { this.isConnected = false; if (this.parent) this.parent.children = this.parent.children.filter(n=>n!==this); }
  querySelector(selector) {
    const css = selector.startsWith(".") ? selector.slice(1) : null;
    for (const node of this.children) {
      if ((css && node.className?.split(" ").includes(css))
          || (!css && node.tag === selector)) return node;
      const child = node.querySelector(selector); if (child) return child;
    }
    return null;
  }
}
const settings = new Node("section");
const toggle = new Node("button");
const status = new Node("p");
const pref = new Map();
const calls = [], events = {};
let account = "a";
let suggestion = null;
let memoryRefreshes = 0;
const document = {
  getElementById:id=>({
    memorySuggestionSettingsSection:settings,
    memorySuggestionSettingsToggle:toggle,
    memorySuggestionSettingsNote:status,
  }[id]||null),
  createElement:tag=>new Node(tag),
  querySelectorAll:()=>[],
};
const window = {
  PadiemAuthSession:{get:()=>({authenticated:true,ownerKey:account})},
  __padiemLocale:{text:key=>key},
  PadiemChatMemoryReview:{sync:()=>{memoryRefreshes++;}},
  addEventListener:(type,cb)=>{(events[type]??=[]).push(cb)},
  dispatchEvent:e=>{(events[e.type]??[]).forEach(fn=>fn(e))},
};
const preferences = "/api/claw/memory/preferences";
const fetch = async(url,opts)=>{
  const body=opts.body?JSON.parse(opts.body):null;
  calls.push({url,method:opts.method,body,account});
  if (url === preferences && opts.method === "GET") return {
    ok:true,json:async()=>({ok:true,enabled:pref.get(account)??true}),
  };
  if (url === preferences && opts.method === "PATCH") {
    pref.set(account,body.enabled);
    return {ok:true,json:async()=>({ok:true,enabled:body.enabled})};
  }
  if (url.includes("view=suggestion")) return {
    ok:true,json:async()=>({ok:true,proposal:suggestion}),
  };
  if (url.endsWith("/approve")) return {
    ok:true,json:async()=>({ok:true,memory:{memory_id:"mem_"+"a".repeat(32)}}),
  };
  if (url.endsWith("/reject")) return {
    ok:true,json:async()=>({ok:true,persisted:false}),
  };
  throw new Error("unexpected request");
};
class CustomEvent {constructor(type){this.type=type;}}
vm.runInNewContext(source,{window,document,fetch,CustomEvent});
const api = window.PadiemMemorySuggestion;
assert.equal(api.enabled(),false,"unknown preference must fail closed");
await api.refresh();
assert.equal(api.enabled(),true);
const article=()=>{const a=new Node("article"),body=new Node("div");body.className="assistant-body";a.appendChild(body);return a;};
const first=article();
await api.afterTurn(first,"chat_one");
assert.equal(first.querySelector(".memory-suggestion-card"),null);
suggestion={type:"preference",name:"Personal preference",note:"I prefer concise replies",source_channel:"web"};
await api.afterTurn(first,"chat_one");
assert.ok(first.querySelector(".memory-suggestion-card"),"later eligible turn must be offered");
assert.equal(calls.filter(x=>x.url.endsWith("/approve")).length,0);
const before=calls.filter(x=>x.url.includes("view=suggestion")).length;
await api.afterTurn(first,"chat_one");
assert.equal(calls.filter(x=>x.url.includes("view=suggestion")).length,before);
const actions=first.querySelector(".memory-suggestion-actions");
assert.ok(actions);
await actions.children[1].click();
assert.equal(calls.filter(x=>x.url.endsWith("/reject")).length,1);
assert.equal(calls.filter(x=>x.url.endsWith("/approve")).length,0);
assert.equal(first.querySelector(".memory-suggestion-card"),null);
const next=article();
await api.afterTurn(next,"chat_two");
assert.ok(next.querySelector(".memory-suggestion-card"));
await next.querySelector(".memory-suggestion-actions").children[0].click();
const approvals=calls.filter(x=>x.url.endsWith("/approve"));
assert.equal(approvals.length,1);
assert.equal(approvals[0].body.approved,true);
assert.deepEqual(approvals[0].body.proposal,suggestion);
assert.equal(memoryRefreshes,1);
assert.equal(await api.setEnabled(false), true);
assert.equal(calls.at(-1).url, preferences);
assert.equal(calls.at(-1).method, "PATCH");
assert.deepEqual(calls.at(-1).body, {enabled:false});
assert.equal(api.enabled(),false);
const beforeOff=calls.length;
await api.afterTurn(article(),"chat_three");
assert.equal(calls.length,beforeOff);
account="b";
window.dispatchEvent(new CustomEvent("padiem:auth-state"));
await api.refresh();
assert.equal(api.enabled(),true,"other account cannot inherit opt-out");
account="a";
window.dispatchEvent(new CustomEvent("padiem:auth-state"));
await api.refresh();
assert.equal(api.enabled(),false,"account opt-out persists via server");
console.log("MEMORY_SUGGESTION_RUNTIME=PASS cases=11");
