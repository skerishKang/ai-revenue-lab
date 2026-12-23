"""Real JS controlled-delay regressions; these are not production timings."""
from __future__ import annotations

from _r5_function_source import definition_source

# #8060: shipped reads live in _support; assertions stay here.
from _support.final_share_source import locale_source, read

import ast
import json
import os
from pathlib import Path
import subprocess


TESTS = Path(__file__).parent
STATIC = TESTS.parent / "static"
# Argon review of PR #7249 (d): a fake deps that omits a used property hides the
# call inside a swallowed TypeError. The shared strict Proxy fails on the read.
STRICT = read(TESTS / "_r5_strict_deps.js")


def literal(path, name):
    tree = ast.parse(read(path))
    assignment = next(node for node in tree.body if isinstance(node, ast.Assign)
                      and any(isinstance(target, ast.Name) and target.id == name
                              for target in node.targets))
    return ast.literal_eval(assignment.value)


def function(name, source=None):
    if source is None:
        source = definition_source(name)
    marker = "async function " + name + "("
    start = source.index(marker) if marker in source else source.index("function " + name + "(")
    depth = 0
    for index in range(source.index("{", start), len(source)):
        if source[index] == "{":
            depth += 1
        elif source[index] == "}":
            depth -= 1
            if depth == 0:
                return source[start:index + 1]
    raise AssertionError(name)


def run_node(source, **environment):
    result = subprocess.run(["node", "-e", source], capture_output=True, text=True,
                            encoding="utf-8", timeout=15, env={**os.environ, **environment})
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(result.stdout.strip().splitlines()[-1])


PRELUDE = """
const assert=require('node:assert/strict');
const flush=async()=>{for(let i=0;i<10;i++)await new Promise(r=>setImmediate(r));};
const deferred=()=>{let resolve;const promise=new Promise(r=>{resolve=r});return {promise,resolve};};
"""

READ_CLOCK = """
const readTimers=new Map();let nextReadTimer=0;
global.setTimeout=(callback,ms)=>{assert.equal(ms,3000);const id=++nextReadTimer;readTimers.set(id,callback);return id};
global.clearTimeout=id=>readTimers.delete(id);
global.AbortController=class {
 constructor(){const listeners=[];this.signal={aborted:false,addEventListener(name,callback){if(name==='abort')listeners.push(callback)}};this.listeners=listeners}
 abort(){if(this.signal.aborted)return;this.signal.aborted=true;for(const callback of this.listeners)callback()}
};
const blockedRead=signal=>new Promise((resolve,reject)=>signal.addEventListener('abort',()=>reject(new Error('aborted'))));
const expireReads=()=>{for(const callback of [...readTimers.values()])callback()};
"""


def test_projects_and_history_start_in_parallel_without_holding_claw_panels():
    # loadAuthStatus moved into chat-auth-module.js (#7216 R5 step 4); the same
    # harness runs the moved body against the same stubs through strict deps.
    auth_module = read(STATIC / "chat-auth-module.js")
    result = run_node(PRELUDE + STRICT + function("loadAuthStatus", auth_module) + """
let authState={};
const events=[], projects=deferred(), history=deferred();
const fetchAuthStatusOnce=async()=>({authenticated:true});
const applyAuthState=data=>{authState=data};
const scheduleSharedRefresh=()=>{};
const loadProjects=()=>{events.push('projects');return projects.promise};
const loadRecentConversations=()=>{events.push('history');return history.promise};
const historyListLoaded=()=>false;
const syncApprovedMemoryVisibility=()=>events.push('memory');
const syncClawRunHistoryVisibility=()=>events.push('runs');
const deps=r5StrictDeps({
 get authState(){return authState},
 get fetchAuthStatusOnce(){return fetchAuthStatusOnce},
 get applyAuthState(){return applyAuthState},
 get scheduleSharedRefresh(){return scheduleSharedRefresh},
 get loadProjects(){return loadProjects},
 get loadRecentConversations(){return loadRecentConversations},
 get historyListLoaded(){return historyListLoaded},
 get syncApprovedMemoryVisibility(){return syncApprovedMemoryVisibility},
 get syncClawRunHistoryVisibility(){return syncClawRunHistoryVisibility}}, "ui_request_speed.loadAuthStatus");
(async()=>{
const pending=loadAuthStatus();await flush();
assert.deepEqual(events,['projects','history','memory','runs']);
history.resolve();projects.resolve();await pending;
console.log(JSON.stringify({parallel:true,panelsStarted:2}));
})().catch(e=>{console.error(e);process.exitCode=1});
""")
    assert result == {"parallel": True, "panelsStarted": 2}


def test_history_is_usable_before_optional_run_labels_and_discards_old_auth_reply():
    # loadRecentConversations moved into chat-history-module.js (#7216 R5 step 3);
    # the same harness runs the moved body, now reading its closure values
    # through the deps getters/setters exactly like the shipped factory does.
    history_module = read(STATIC / "chat-history-module.js")
    # 2026-12-02: the first page's drawing lives in small helpers beside the loader; the
    # slice carries them and the module-level state they share, so the body still runs
    # exactly as shipped.
    helpers = "".join(function(name, history_module) for name in (
        "isToolRequestTitle", "historyCollapsed", "historyAccountKey", "buildConversationRow", "stopWatchingMore",
        "drawMoreRow", "insertListRow", "drawConversationPage", "buildToolGroup",
        "buildLazyToolGroup", "loadMoreConversations", "enrichClawLabels",
        # #9911: the first page also resets the trash toggle's label.
        "historyTrashToggle", "syncTrashToggle"))
    result = run_node(PRELUDE + STRICT + """
const HISTORY_PAGE_SIZE=20,TOOL_REQUEST_PREFIX='tool-request:',CONNECTOR_CONVERSATION_PREFIX='connector-work';
const historyButtons=new Map();
const listState={loaded:false,stale:false,cursor:null,loadingMore:false,moreRow:null,observer:null,pinnedLabelDrawn:false,toolGroup:null};
let firstPageFlight=null;let firstPageFlightAccountKey=null;
""" + helpers + function("loadRecentConversations", history_module) + """
let authViewEpoch=1,historyReadSequence=0,clawConversationLabelsRead=null;
let authState={authenticated:true,history_ready:true};
const clawConversationIds=new Set(), labels=deferred();
const id='chat_'+'a'.repeat(32);
const fetchRecentConversations=async()=>({conversations:[{id,title:'Existing conversation'}]});
const fetch=()=>labels.promise;
let readClawRunsCalls=0;
const readClawRuns=async(limit)=>{readClawRunsCalls+=1;
 const response=await fetch('/api/claw/runs?limit='+limit);
 const data=await response.json().catch(()=>null);
 return {response,data};};
const el=()=>({children:[],dataset:{},append(...v){this.children.push(...v)},appendChild(v){this.children.push(v)},
 replaceChildren(...v){this.children=v},addEventListener(){},setAttribute(){},querySelectorAll(){return[]}});
const historyList=el(),historySection={},historyEmpty={};
const document={createElement:el,createTextNode:x=>x};
const window={};const uiT=x=>x;const sidebarActionIcon=el;
const renderHistorySkeleton=()=>historyList.replaceChildren();
const clearHistoryUI=()=>historyList.replaceChildren();
const clearHistoryActionStatus=()=>{};
const renderHistoryLoadFailed=()=>{throw Error('unexpected failure')};
const deps=r5StrictDeps({
 get authState(){return authState},get authViewEpoch(){return authViewEpoch},
 get historyReadSequence(){return historyReadSequence},set historyReadSequence(v){historyReadSequence=v},
 get clawConversationLabelsRead(){return clawConversationLabelsRead},set clawConversationLabelsRead(v){clawConversationLabelsRead=v},
 get clawConversationIds(){return clawConversationIds},
 get historyList(){return historyList},get historySection(){return historySection},get historyEmpty(){return historyEmpty},
 get uiT(){return uiT},get sidebarActionIcon(){return sidebarActionIcon},
 get readClawRuns(){return readClawRuns},
 get openSavedConversation(){return ()=>{}}}, "ui_request_speed.deps");
(async()=>{
let finished=false;const pending=loadRecentConversations().then(()=>{finished=true});
await flush();assert.equal(finished,true);assert.equal(historyList.children.length,1);
const button=historyList.children[0].children[0];assert.equal(button.textContent,'Existing conversation');
authViewEpoch++;authState.authenticated=false;clearHistoryUI();
labels.resolve({ok:true,json:async()=>({ok:true,runs:[{channel:'web',action:'general',status:'completed',session:{conversation_id:id}}]})});
await flush();await pending;
assert.equal(clawConversationIds.size,0);assert.equal(historyList.children.length,0);
assert.equal(button.textContent,'Existing conversation');
console.log(JSON.stringify({renderedBeforeLabels:true,oldAuthReplyDiscarded:true,runsRead:readClawRunsCalls}));
})().catch(e=>{console.error(e);process.exitCode=1});
""")
    assert result["renderedBeforeLabels"] and result["oldAuthReplyDiscarded"]
    # Argon review of PR #7249 (d): the optional run-label read must really be
    # driven; a missing deps getter used to swallow a TypeError and skip it.
    assert result["runsRead"] == 1, "readClawRuns stub must be called exactly once"


def chip_harness():
    harness = literal(TESTS / "test_4139_claw_connection_card_reason.py", "_HARNESS")
    harness = harness[:harness.index("global.fetch =")]
    harness = harness.replace('global.window = {addEventListener() {}, location: {assign() {}}};', """
const listeners={};
global.window={addEventListener(name,handler){(listeners[name]??=[]).push(handler)},location:{assign(){}}};
const emit=(name,detail)=>{for(const handler of listeners[name]||[])handler({detail})};
""")
    return PRELUDE + harness


def test_opening_an_early_history_row_preserves_the_verified_claw_lane():
    result = run_node(PRELUDE + function("openSavedConversation") + """
let newestOpen=0,authViewEpoch=1,authState={authenticated:true},inFlight=false;
const labels=deferred(),id='chat_'+'b'.repeat(32),clawConversationIds=new Set();
let clawConversationLabelsRead={epoch:1,promise:labels.promise};
const fetch=async()=>({ok:true,json:async()=>({conversation:{id,messages:[]}})});
let conversationProduct='',activeProject=null,activeProjectFileCount=0,clawArtifactShownFor='';
const PRODUCT_CLAW='claw',PRODUCT_CHAT='chat';
const conversationState={resetProduct(){},setProduct(){},setConversationId(){},appendMessage(){}};
const messageList={replaceChildren(){}};const conversationArtifactContext=null;
const clearAttachment=()=>{},renderProjectState=()=>{},refreshActiveProjectFileCount=()=>{};
const projectModule={renderProjectState,refreshActiveProjectFileCount};
const openClawWorkspace=()=>{},showConversation=()=>{},resumeUnfinishedPcRun=()=>{};
// B7 18차+19차: the conversation piece is reached through the registry; this
// harness mirrors the same path with the same stubs (clearAttachment,
// showConversation and addUserMessage are called by the sliced function).
const conversationModule=()=>({clearAttachment, showConversation, addUserMessage:()=>{}});
// B7: the nav registry piece is reached through the same stub in this slice.
const navModuleInstance={setNavActive:()=>{},openClawWorkspace};
// B7: the pc-run registry piece is reached through the same stub in this slice.
const pcRunModuleInstance={resumeUnfinishedPcRun:async()=>{}};
const syncApprovedMemoryVisibility=()=>{},syncClawRunHistoryVisibility=()=>{};
const app={syncApprovedMemoryVisibility};
// B7: app.js reaches the run-history module through the registry; this harness
// mirrors the same path with the same stub.
const runHistory={syncClawRunHistoryVisibility};
const window={},input={focus(){}},closeSidebar=()=>{};
// B7: the same for the sidebar registry piece (closeSidebar).
const sidebar={closeSidebar};
const uiT=x=>x,setNote=message=>{throw Error(message)};
// B7: the core helpers are on the registry; openSavedConversation reaches them
// through it (success path does not call them, but the stub keeps the slice
// executable).
const coreModule=()=>({uiT,setNote, idleNote:()=>"idle"});
const deps = {authState, inFlight, authViewEpoch, clawConversationLabelsRead, clawConversationIds, PRODUCT_CLAW, PRODUCT_CHAT, conversationState, messageList, conversationArtifactContext, clearAttachment, renderProjectState, refreshActiveProjectFileCount, openClawWorkspace, showConversation, resumeUnfinishedPcRun, syncApprovedMemoryVisibility, syncClawRunHistoryVisibility, input, closeSidebar, uiT, setNote, get conversationProduct(){return conversationProduct}, set conversationProduct(v){conversationProduct=v}, get activeProject(){return activeProject}, set activeProject(v){activeProject=v}, get activeProjectFileCount(){return activeProjectFileCount}, set activeProjectFileCount(v){activeProjectFileCount=v}, get clawArtifactShownFor(){return clawArtifactShownFor}, set clawArtifactShownFor(v){clawArtifactShownFor=v}};
(async()=>{
const pending=openSavedConversation(id);await flush();assert.equal(conversationProduct,'');
clawConversationIds.add(id);labels.resolve();assert.equal(await pending,true);
assert.equal(conversationProduct,'claw');assert.equal(clawArtifactShownFor,id);
console.log(JSON.stringify({verifiedClawLanePreserved:true}));
})().catch(e=>{console.error(e);process.exitCode=1});
""")
    assert result == {"verifiedClawLanePreserved": True}


def test_fast_chips_paint_during_slow_github_and_refreshes_share_the_read():
    result = run_node(chip_harness() + """
const github=deferred(), calls=[];let staleRead=null;
global.fetch=async url=>{
 calls.push(url);
 if(staleRead)await staleRead.promise;
 if(url.endsWith('/github/status'))await github.promise;
 const data=url.endsWith('/devices')?payload:url.endsWith('/github/status')?{ok:true,state:'on'}:
 {workspace_state_authority:true,connectors:[{connector_id:'connector:google:drive@1',workspace_state:'connected'}]};
 return {ok:true,status:200,text:async()=>JSON.stringify(data)};
};
eval(require('node:fs').readFileSync(process.env.CLAW_CHIPS_MODULE,'utf8'));
(async()=>{
await flush();assert.equal(pcCard.dataset.pcPhase,'online');assert.equal(chipDrive.dataset.connectionState,'on');
emit('focus');emit('focus');await flush();assert.equal(calls.length,3);
github.resolve();await flush();staleRead=deferred();emit('focus');await flush();
assert.equal(chipPc.dataset.connectionStale,'true');assert.equal(chipPc.dataset.connectionState,'unknown');
emit('padiem:auth-state',{authenticated:false});
staleRead.resolve();await flush();assert.equal(chipPc.dataset.connectionState,'unknown');
assert.equal(pcCard.dataset.pcPhase,'unknown');assert.equal(chipPc.dataset.connectionStale,undefined);
console.log(JSON.stringify({fastCards:2,initialRequests:3,lateReplyDiscarded:true}));
})().catch(e=>{console.error(e);process.exitCode=1});
""", CLAW_CHIPS_MODULE=str(STATIC / "claw-connection-chips.js"), CLAW_CHIPS_PAYLOAD=json.dumps({
        "ok": True, "available": True, "ownerScoped": True,
        "devices": [{"deviceId": "synthetic", "state": "CONNECTED", "usable": True}],
    }))
    assert result == {"fastCards": 2, "initialRequests": 3, "lateReplyDiscarded": True}


def test_chip_display_deadline_covers_headers_and_body_without_retrying_work():
    result = run_node(chip_harness() + READ_CLOCK + """
let mode='ready';const calls=[];
global.fetch=async(url,options)=>{
 calls.push({url,method:options.method});assert.equal(options.method,'GET');
 if(mode==='headers')return blockedRead(options.signal);
 if(mode==='denied')return {ok:false,status:403,text:()=>{throw Error('must not read denial body')}};
 const data=url.endsWith('/devices')?payload:url.endsWith('/github/status')?{ok:true,state:'on',linked:true}:
 {workspace_state_authority:true,connectors:[{connector_id:'connector:google:drive@1',workspace_state:'connected'}]};
 return {ok:true,status:200,text:()=>mode==='body'?blockedRead(options.signal):Promise.resolve(JSON.stringify(data))};
};
eval(require('node:fs').readFileSync(process.env.CLAW_CHIPS_MODULE,'utf8'));
(async()=>{
await flush();assert.equal(readTimers.size,0);assert.equal(chipPc.dataset.connectionState,'on');
for(const blocked of ['headers','body']){
 mode=blocked;emit('focus');await flush();assert.equal(readTimers.size,3);
 const before=calls.length;expireReads();await flush();assert.equal(calls.length,before);assert.equal(readTimers.size,0);
 assert.equal(chipPc.dataset.connectionStale,'true');assert.equal(chipPc.dataset.connectionState,'unknown');
 assert.equal(chipPc.textContent,'ON');assert.equal(chipGithub.dataset.connectionLinked,undefined);
}
mode='denied';emit('focus');await flush();assert.equal(chipPc.dataset.connectionState,'unknown');
assert.equal(chipPc.dataset.connectionStale,undefined);assert.equal(readTimers.size,0);
console.log(JSON.stringify({deadlineMs:3000,keptPreviousDisplay:true,noAutomaticRetry:true,denialClears:true}));
})().catch(e=>{console.error(e);process.exitCode=1});
""", CLAW_CHIPS_MODULE=str(STATIC / "claw-connection-chips.js"), CLAW_CHIPS_PAYLOAD=json.dumps({
        "ok": True, "available": True, "ownerScoped": True,
        "devices": [{"deviceId": "synthetic", "state": "CONNECTED", "usable": True}],
    }))
    assert result == {"deadlineMs": 3000, "keptPreviousDisplay": True,
                      "noAutomaticRetry": True, "denialClears": True}




def test_entry_restores_all_four_app_closure_states():
    # Execute the shipped accessors and actual registry, not copied setters.
    from _r5_b6_wiring import create_block
    from _r5_function_source import app_source
    source = app_source()
    start = source.index("window.PadiemChatAppContext.create(")
    shared = create_block(source, start)
    tail = source[start + source[start:].index(shared) + len(shared):]
    owners = create_block(tail, 0)
    result = run_node(PRELUDE + """
const window = {};
const document = {getElementById(){return null}};
let authState={authenticated:true}, inFlight=false, authViewEpoch=1;
let conversationProduct='chat', activeProject=null, activeProjectFileCount=17, clawArtifactShownFor='';
const PRODUCT_CLAW='claw', PRODUCT_CHAT='chat', id='saved';
const clawConversationIds=new Set([id]); let clawConversationLabelsRead=null;
const project={id:'project'}, calls=[];
const messageList={replaceChildren(){}}, input={focus(){}};
const conversationArtifactContext=null;
const conversationState={resetProduct(){},setProduct(){},setConversationId(){},appendMessage(){}};
const fetch=async()=>({ok:true,json:async()=>({conversation:{id,project_id:project.id,messages:[]}})});
const projectModule={renderProjectState(){calls.push([activeProject,activeProjectFileCount])},ensureProject:async()=>project,refreshActiveProjectFileCount(){}};
const coreModule=()=>({uiT:x=>x,setNote:x=>{throw Error(x)}});
const sidebar={closeSidebar(){}};
const runHistory={syncClawRunHistoryVisibility(){}};
""" + read(STATIC / "chat-app-context.js") + """
const app=window.PadiemChatAppContext.create(""" + shared + ", " + owners + """);
app.provide('fixture', {ensureProject:projectModule.ensureProject,refreshActiveProjectFileCount:projectModule.refreshActiveProjectFileCount,clearAttachment(){},openClawWorkspace(){},showConversation(){},syncApprovedMemoryVisibility(){},resumeUnfinishedPcRun(){}});
""" + read(STATIC / "chat-entry-module.js") + """
const entry=app.provide('entry',window.PadiemChatEntryModule.create(app));
(async()=>{
assert.equal(await entry.openSavedConversation(id),true);
assert.equal(conversationProduct,'claw');
assert.equal(activeProject,project);
assert.equal(activeProjectFileCount,0);
assert.equal(clawArtifactShownFor,id);
assert.deepEqual(calls,[[project,0]]);
assert.equal(app.openSavedConversation,entry.openSavedConversation);
console.log(JSON.stringify({ok:true}));
})().catch(e=>{console.error(e);process.exitCode=1});
""")
    assert result == {"ok": True}
