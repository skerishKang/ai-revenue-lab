import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";
await import(new URL("../static/chat-pc-result-recovery.js", import.meta.url));
const RUN = "chat_pcq_"+"a".repeat(32), CID="chat_"+"b".repeat(32);
const pending=()=>({ok:true,json:async()=>({result:{run_id:RUN,conversation_id:CID,status:"running"}})});
test("default pending result reads back off 2s to 10s and stop at the given attempt bound", async()=>{
 const delays=[];let count=0;
 const recovery=globalThis.PadiemChatPcRecovery.create({
  fetchImpl:async()=>{count++;return pending();},sleep:async x=>delays.push(x)});
 const last=await recovery.waitForResult({runId:RUN,conversationId:CID,maxAttempts:8});
 assert.equal(last.kind,"pending");assert.equal(count,8);
 assert.deepEqual(delays,[2000,3000,4500,6750,10000,10000,10000]);
});
test("explicit interval remains fixed and final result stops polling",async()=>{
 const delays=[];let count=0;
 const recovery=globalThis.PadiemChatPcRecovery.create({
  fetchImpl:async()=>{count++;return count===3
   ?{ok:true,json:async()=>({result:{run_id:RUN,conversation_id:CID,status:"completed",
     answer:"done",answer_source:"pc_command_result"}})}:pending();},
  sleep:async x=>delays.push(x)});
 const last=await recovery.waitForResult({runId:RUN,conversationId:CID,maxAttempts:10,intervalMs:0});
 assert.equal(last.kind,"completed");assert.equal(count,3);assert.deepEqual(delays,[0,0]);
});
test("helper update periodic GET needs visible tab and open PC card",async()=>{
 let requests=0,visible="visible",opened=false;const timers=[];
 const node=()=>({hidden:false,isConnected:true,append(){},replaceChildren(){},
   closest(s){return s==="dialog"?{open:opened}:null;}});
 const banner=node(),settings=node(),pc=node();
 const document={get visibilityState(){return visible;},documentElement:{lang:"ko"},
   getElementById(id){return id==="pcHelperUpdateBanner"?banner:
     id==="accountSettingsSection"?settings:id==="connectorComputerCard"?pc:null;},
   createElement:node,addEventListener(){}};
 const listeners={};
 const window={PadiemAuthGate:{authenticated:()=>true},
   addEventListener(type,callback){listeners[type]=callback;}};
 vm.runInNewContext(readFileSync(new URL("../static/pc-helper-update-ui.js",import.meta.url),"utf8"),
   {document,window,setInterval:fn=>timers.push(fn),
    fetch:async()=>{requests++;return{ok:true,json:async()=>({devices:[]})};}});
 await new Promise(r=>setImmediate(r));
 assert.equal(requests,1);assert.equal(timers.length,1);
 for(let n=0;n<20;n++)timers[0]();
 assert.equal(requests,1);
 listeners.focus();
 await new Promise(r=>setImmediate(r));
 assert.equal(requests,2,"explicit focus refresh keeps the prior behavior");
 opened=true;visible="hidden";
 for(let n=0;n<20;n++)timers[0]();
 assert.equal(requests,2);
 visible="visible";timers[0]();
 await new Promise(r=>setImmediate(r));
 assert.equal(requests,3);
});
test("pairing polling skips hidden surfaces and retains cap",()=>{
 const files=["pc-connect-flow.js","pc-pairing-card.js"];
 for(const filename of files){
  const content=readFileSync(new URL("../static/"+filename,import.meta.url),"utf8");
  assert.match(content,/document\.visibilityState === "hidden"\) return;/);
  assert.match(content,/handle\.rounds >= POLL_MAX_ROUNDS/);
 }
 const card=readFileSync(new URL("../static/pc-pairing-card.js",import.meta.url),"utf8");
 assert.match(card,/if \(!surfaceOpen\(\) \|\| document\.visibilityState === "hidden"\) return;/);
});

test("PC result reader loops delay failures and cap backoff at ten seconds",()=>{
 const exchange=readFileSync(new URL("../static/pc-file-exchange.js",import.meta.url),"utf8");
 const quote=readFileSync(new URL("../static/b66-quote-runtime.js",import.meta.url),"utf8");
 assert.match(exchange,/if \(answer === null\) \{\s*await waitNext\(\)/);
 assert.match(exchange,/pollDelayMs = Math\.min\(10000, Math\.ceil\(pollDelayMs \* 1\.5\)\)/);
 assert.equal((quote.match(/let pollDelayMs = 2000;/g)||[]).length,2);
 assert.equal((quote.match(/pollDelayMs = Math\.min\(10000, Math\.ceil\(pollDelayMs \* 1\.5\)\)/g)||[]).length,2);
});
