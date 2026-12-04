import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import vm from "node:vm";

const staticDir = resolve(dirname(fileURLToPath(import.meta.url)), "../static");
const src = readFileSync(resolve(staticDir, "claw-skill-versions.js"), "utf8");
const sid = "skl_" + "c".repeat(32);
class Node {
  constructor(tag) {
    this.tag = tag; this.children = []; this.handlers = new Map();
    this.dataset = {}; this.isConnected = true; this.hidden = false;
    this.disabled = false; this.text = ""; this.parent = null; this.attributes = {};
  }
  set textContent(value) { this.text = String(value); this.children = []; }
  get textContent() { return this.text + this.children.map(x => x.textContent).join(""); }
  appendChild(node) { this.children.push(node); node.parent = this; return node; }
  append(...nodes) { nodes.forEach(n => this.appendChild(n)); }
  replaceChildren(...nodes) { this.children = []; this.text = ""; this.append(...nodes); }
  addEventListener(name, fn) { this.handlers.set(name, fn); }
  setAttribute(key,value) { this.attributes[key] = String(value); }
  remove() {
    this.isConnected = false;
    if (this.parent) this.parent.children = this.parent.children.filter(x => x !== this);
  }
  querySelector(selector) {
    if (selector === "[data-skill-version-more]") {
      return this.children.find(x => x.dataset?.skillVersionMore) || null;
    }
    for (const child of this.children) {
      if (child.tag === selector) return child;
      const found = child.querySelector(selector); if (found) return found;
    }
    return null;
  }
  click() { return this.handlers.get("click")?.(); }
}
const events = [], reviews = [];
let currentOwner = "first-account";
let confirm = false;
const calls = [];
const versions = [
  {version:3, approved_at:"2026-12-03T00:00:00Z",changes:["steps"],current:true},
  {version:2, approved_at:"2026-12-02T00:00:00Z",changes:["name"],current:false},
  {version:1, approved_at:"2026-12-01T00:00:00Z",changes:["created"],current:false},
];
const document = {
  documentElement:{lang:"ko"},
  createElement:tag=>new Node(tag),
};
const window = {
  PadiemAuthSession:{get:()=>({authenticated:true,ownerKey:currentOwner})},
  __padiemLocale:{text:(key, vars)=>vars?.version?key+"-"+vars.version:key},
  PadiemConfirmDialog:{confirm:async()=>{events.push("dialog");return confirm}},
  PadiemAccountSkills:{reviewProposal:(host,draft,options)=>reviews.push({host,draft,options})},
};
const fetch = async (url,opts) => {
  const body = opts.body ? JSON.parse(opts.body) : null;
  calls.push({url,method:opts.method,body});
  if (url.includes("view=versions")) return {ok:true,json:async()=>({
    ok:true,versions,current_version:3,next_cursor:null,
  })};
  if (opts.method === "POST") return {ok:true,json:async()=>({
    ok:true,proposal:{proposal_id:"skp_"+"a".repeat(32),digest:"fixed",base_version:3},
  })};
  throw new Error("unexpected");
};
vm.runInNewContext(src,{document,window,fetch});
const host = new Node("div");
window.PadiemSkillVersions.render(host,{skill_id:sid},{version:3});
await new Promise(r=>setImmediate(r));
const section = host.querySelector("section");
assert.ok(section);
const list = section.querySelector("ol");
assert.equal(list.children.length,3);
assert.match(list.textContent,/skill-version-change-steps/);
const buttons = list.children[1].children.filter(x=>x.tag==="button");
assert.equal(buttons.length,1);
await buttons[0].click();
assert.equal(events.length,1);
assert.equal(calls.filter(x=>x.method==="POST").length,0);
confirm = true;
await buttons[0].click();
assert.equal(calls.filter(x=>x.method==="POST").length,1);
assert.deepEqual(calls.find(x=>x.method==="POST").body,{
  skill_id:sid,restore_version:2,
});
assert.equal(reviews.length,1,"restore opens approval review, not an auto-save");
assert.equal(reviews[0].options.titleKey,"skill-version-review-title");
assert.equal(calls.filter(x=>x.url.endsWith("/approve")).length,0);
const actionRow = section.children.find(x=>x.className==="account-skill-actions");
const editButton = actionRow.children.find(x=>x.tag==="button");
await editButton.click();
await new Promise(r=>setImmediate(r));
assert.equal(calls.filter(x=>x.method==="POST").length,2);
assert.deepEqual(calls.filter(x=>x.method==="POST")[1].body,{skill_id:sid});
assert.equal(reviews.length,2);
currentOwner="second-account";
const freshHost=new Node("div");
window.PadiemSkillVersions.render(freshHost,{skill_id:sid},{version:3});
freshHost.isConnected=false;
await new Promise(r=>setImmediate(r));
assert.equal(reviews.length,2,"foreign or detached view cannot approve");
console.log("SKILL_VERSIONS_RUNTIME=PASS cases=10");
