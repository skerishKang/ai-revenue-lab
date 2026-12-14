"""Project trash is operated through the real project module."""
from pathlib import Path

from _project_module_test_support import _DOM_SETUP, _node

STATIC = Path(__file__).resolve().parents[1] / "static"
STRICT = Path(__file__).with_name("_r5_strict_deps.js")


def test_project_trash_entry_loads_server_rows():
    script = _DOM_SETUP + r'''
const calls = [];
const deps = {
  projectsReady: true, authState: {authenticated:true, project_files_ready:true},
  selectedAttachments: [], inFlight:false, activeProject:null,
  uiT: (key, vars) => key + (vars ? JSON.stringify(vars) : ''),
  fetch: async (url, init={}) => {
    calls.push([url, init.method || 'GET']);
    return {ok:true, json:async () => ({files:url.endsWith('/trash') ? [
      {id:'f1',name:'<img src=x onerror=alert(1)>',deleted_at:new Date(Date.now()-86400000).toISOString()}
    ] : []})};
  }, safeLocalUiMessage: (_, fallback) => fallback, failureCodeNote: () => null,
  mappedUiError: (s) => Error(s), setNote(){}, idleNote(){return ''}
};
(async () => {
  const mod = window.PadiemChatProjectModule.create(deps);
  mod.wireProjectListeners();
  mod.openProjectDialog({id:'p1',name:'P'});
  const button = documentStub.getElementById('projectTrashToggle');
  assert.equal(button.type, 'button');
  assert.ok(button.listeners.click, 'trash entry must be wired');
  await button.listeners.click[0]();
  assert.ok(calls.some(([u,m]) => u === '/api/projects/p1/files/trash' && m === 'GET'));
  const list = documentStub.getElementById('projectTrashList');
  assert.equal(list.children.length, 1);
  assert.equal(list.children[0].children[0].children[0].textContent, '<img src=x onerror=alert(1)>');
  assert.ok(list.children[0].children[0].children[1].textContent.includes('29'));
})().catch(e => { console.error(e); process.exitCode=1; });
'''
    result = _node(script, STATIC / 'chat-project-module.js', STRICT)
    assert result.returncode == 0, result.stderr


def test_trash_actions_confirm_cancel_restore_and_errors():
    script = _DOM_SETUP + r'''
const calls = []; let rows = [{id:'f/1',name:'<b>x</b>',deleted_at:new Date().toISOString()}];
let confirmed = false, confirmOptions, fail = false;
sandbox.PadiemConfirmDialog.confirm = async (options) => { confirmOptions=options; return confirmed; };
const deps = {projectsReady:true,authState:{authenticated:true,project_files_ready:true},selectedAttachments:[],inFlight:false,activeProject:null,
  uiT:(key, vars) => key + (vars ? JSON.stringify(vars) : ''), setNote(){},idleNote(){return ''},
  safeLocalUiMessage:(_, fallback)=>fallback, failureCodeNote:()=>null,mappedUiError:(s)=>Error(s),
  fetch:async (url, init={}) => {
    const method=init.method || 'GET'; calls.push([url,method]);
    if (fail) return {ok:false,json:async()=>({error:{message:'<img>'}})};
    if (method !== 'GET') rows=[];
    return {ok:true,json:async()=>({files:url.endsWith('/trash') ? rows : []})};
  }};
(async()=>{
 const mod=window.PadiemChatProjectModule.create(deps); mod.wireProjectListeners(); mod.openProjectDialog({id:'p1',name:'P'});
 await documentStub.getElementById('projectTrashToggle').listeners.click[0]();
 const list=documentStub.getElementById('projectTrashList');
 let actions=list.children[0].children[1].children;
 assert.equal(actions[0].type,'button'); assert.equal(actions[1].type,'button');
 await actions[1].listeners.click[0]();
 assert.ok(confirmOptions.message.includes('project-trash-confirm-message'));
 assert.ok(!calls.some(([u,m])=>m==='DELETE'));
 confirmed=true; await actions[1].listeners.click[0]();
 assert.ok(calls.some(([u,m])=>u==='/api/projects/p1/files/f%2F1/permanent' && m==='DELETE'));
 assert.equal(documentStub.getElementById('projectTrashEmpty').hidden,false);
 rows=[{id:'f1',name:'file',deleted_at:new Date().toISOString()}];
 await documentStub.getElementById('projectTrashToggle').listeners.click[0]();
 await documentStub.getElementById('projectTrashToggle').listeners.click[0]();
 actions=list.children[0].children[1].children;
 fail=true; await actions[0].listeners.click[0]();
 assert.equal(documentStub.getElementById('projectFormError').hidden,false);
 assert.equal(documentStub.getElementById('projectFormError').textContent,'project-trash-failed');
 fail=false; await actions[0].listeners.click[0]();
 assert.ok(calls.some(([u,m])=>u==='/api/projects/p1/files/f1/restore' && m==='POST'));
 assert.equal(documentStub.getElementById('projectTrashEmpty').hidden,false);
})().catch(e=>{console.error(e);process.exitCode=1});
'''
    result = _node(script, STATIC / 'chat-project-module.js', STRICT)
    assert result.returncode == 0, result.stderr


def test_trash_old_project_response_cannot_repaint_new_project():
    script = _DOM_SETUP + r'''
let release;
const deps={projectsReady:true,authState:{authenticated:true,project_files_ready:true},selectedAttachments:[],inFlight:false,activeProject:null,
 uiT:k=>k,setNote(){},idleNote(){return ''},safeLocalUiMessage:(_,f)=>f,failureCodeNote:()=>null,mappedUiError:s=>Error(s),
 fetch:async url=>{
   if(url==='/api/projects/p1/files/trash') return await new Promise(r=>{release=r});
   return {ok:true,json:async()=>({files:[]})};
 }};
(async()=>{
 const mod=window.PadiemChatProjectModule.create(deps); mod.wireProjectListeners(); mod.openProjectDialog({id:'p1',name:'one'});
 const toggle=documentStub.getElementById('projectTrashToggle'); const old=toggle.listeners.click[0]();
 mod.closeProjectDialog(); mod.openProjectDialog({id:'p2',name:'two'}); await toggle.listeners.click[0]();
 release({ok:true,json:async()=>({files:[{id:'old',name:'old',deleted_at:new Date().toISOString()}]})});
 await old; assert.equal(documentStub.getElementById('projectTrashList').children.length,0);
 assert.equal(documentStub.getElementById('projectTrashEmpty').hidden,false);
})().catch(e=>{console.error(e);process.exitCode=1});
'''
    result = _node(script, STATIC / 'chat-project-module.js', STRICT)
    assert result.returncode == 0, result.stderr


def test_trash_refreshes_after_moving_a_file():
    script = _DOM_SETUP + r'''
let trashed = false;
const deps={projectsReady:true,authState:{authenticated:true,project_files_ready:true},selectedAttachments:[],inFlight:false,activeProject:null,
 uiT:k=>k,setNote(){},idleNote(){return ''},safeLocalUiMessage:(_,f)=>f,failureCodeNote:()=>null,mappedUiError:s=>Error(s),
 fetch:async (url,init={})=>{
   if(init.method==='DELETE') trashed=true;
   return {ok:true,json:async()=>({files:url.endsWith('/trash') && trashed ? [{id:'f1',name:'file',deleted_at:new Date().toISOString()}] : []})};
 }};
(async()=>{
 const mod=window.PadiemChatProjectModule.create(deps);mod.wireProjectListeners();mod.openProjectDialog({id:'p1',name:'P'});
 await documentStub.getElementById('projectTrashToggle').listeners.click[0]();
 await mod.deleteProjectFile('f1','file');
 assert.equal(documentStub.getElementById('projectTrashList').children.length,1);
})().catch(e=>{console.error(e);process.exitCode=1});
'''
    result = _node(script, STATIC / 'chat-project-module.js', STRICT)
    assert result.returncode == 0, result.stderr


def test_delete_confirmation_from_closed_dialog_cannot_delete_after_reopen():
    script = _DOM_SETUP + r'''
let releaseConfirm
const calls = []
sandbox.PadiemConfirmDialog.confirm = () => new Promise(resolve => { releaseConfirm = resolve })
const deps = {projectsReady:true, authState:{authenticated:true, project_files_ready:true}, selectedAttachments:[], inFlight:false, activeProject:null,
  uiT:k=>k, setNote(){}, idleNote(){return ''}, safeLocalUiMessage:(_,f)=>f, failureCodeNote:()=>null, mappedUiError:s=>Error(s),
  fetch:async (url, init={})=>{
    calls.push([url, init.method || 'GET'])
    return {ok:true, json:async()=>({files:[]})}
  }}
;(async()=>{
  const mod=window.PadiemChatProjectModule.create(deps)
  mod.wireProjectListeners()
  mod.openProjectDialog({id:'p1',name:'P'})
  const deletion=mod.deleteProjectFile('f1','file')
  mod.closeProjectDialog()
  mod.openProjectDialog({id:'p1',name:'P'})
  releaseConfirm(true)
  await deletion
  assert.equal(calls.filter(([,method])=>method === 'DELETE').length, 0)
})().catch(e=>{
  console.error(e)
  process.exitCode=1
})
'''
    result = _node(script, STATIC / 'chat-project-module.js', STRICT)
    assert result.returncode == 0, result.stderr


def test_older_trash_load_cannot_overwrite_refresh():
    script = _DOM_SETUP + r'''
let releaseOld
let trashLoads = 0
const deps = {projectsReady:true, authState:{authenticated:true, project_files_ready:true}, selectedAttachments:[], inFlight:false, activeProject:null,
  uiT:k=>k, setNote(){}, idleNote(){return ''}, safeLocalUiMessage:(_,f)=>f, failureCodeNote:()=>null, mappedUiError:s=>Error(s),
  fetch:async (url, init={})=>{
    if (url.endsWith('/trash')) {
      trashLoads++
      if (trashLoads === 1) return await new Promise(resolve=>{releaseOld=resolve})
      return {ok:true, json:async()=>({files:[{id:'new',name:'new',deleted_at:new Date().toISOString()}]})}
    }
    return {ok:true, json:async()=>({files:[]})}
  }}
;(async()=>{
  const mod=window.PadiemChatProjectModule.create(deps)
  mod.wireProjectListeners()
  mod.openProjectDialog({id:'p1',name:'P'})
  const old=documentStub.getElementById('projectTrashToggle').listeners.click[0]()
  await mod.deleteProjectFile('f1','file')
  const list=documentStub.getElementById('projectTrashList')
  assert.equal(list.children[0].children[0].children[0].textContent,'new')
  releaseOld({ok:true,json:async()=>({files:[]})})
  await old
  assert.equal(list.children.length,1)
  assert.equal(list.children[0].children[0].children[0].textContent,'new')
})().catch(e=>{
  console.error(e)
  process.exitCode=1
})
'''
    result = _node(script, STATIC / 'chat-project-module.js', STRICT)
    assert result.returncode == 0, result.stderr


def test_restore_refreshes_active_files_after_trash_panel_closes():
    script = _DOM_SETUP + r'''
let releaseRestore
let restored = false
const deps = {projectsReady:true, authState:{authenticated:true, project_files_ready:true}, selectedAttachments:[], inFlight:false, activeProject:null,
  uiT:k=>k, setNote(){}, idleNote(){return ''}, safeLocalUiMessage:(_,f)=>f, failureCodeNote:()=>null, mappedUiError:s=>Error(s),
  fetch:async (url, init={})=>{
    if (init.method === 'POST') return await new Promise(resolve=>{releaseRestore=resolve})
    if (url.endsWith('/trash')) return {ok:true,json:async()=>({files:[{id:'f1',name:'file',deleted_at:new Date().toISOString()}]})}
    return {ok:true,json:async()=>({files:restored ? [{id:'f1',name:'file',media_type:'text/plain'}] : []})}
  }}
;(async()=>{
  const mod=window.PadiemChatProjectModule.create(deps)
  mod.wireProjectListeners()
  mod.openProjectDialog({id:'p1',name:'P'})
  const toggle=documentStub.getElementById('projectTrashToggle')
  await toggle.listeners.click[0]()
  const list=documentStub.getElementById('projectTrashList')
  const action=list.children[0].children[1].children[0].listeners.click[0]()
  await toggle.listeners.click[0]()
  restored=true
  releaseRestore({ok:true})
  await action
  assert.equal(documentStub.getElementById('projectFilesList').children.length,1)
})().catch(e=>{
  console.error(e)
  process.exitCode=1
})
'''
    result = _node(script, STATIC / 'chat-project-module.js', STRICT)
    assert result.returncode == 0, result.stderr
