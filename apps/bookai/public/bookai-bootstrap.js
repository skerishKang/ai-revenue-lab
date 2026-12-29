/* Prepare IndexedDB before any of the legacy reader's synchronous startup code.
   One bad script must never hold the first screen hostage: every script is
   isolated and the gate is always removed. The 15s deadline only reveals the
   screen; the remaining scripts keep loading and the final flush still runs. */
(function () {
  'use strict';
  const BOOT_TIMEOUT_MS = 15000;
  // The theme mirror is synchronous, so the first boot frame uses the same
  // palette as the persisted library before IndexedDB hydration completes.
  try{
    const theme=localStorage.getItem('bookai.bootTheme.v1');
    if(['light','sepia','dark','glass'].includes(theme))document.body.classList.add('smr-theme-'+theme);
  }catch(_){}
  const gate=document.createElement('div');
  gate.id='bookai-startup';
  gate.setAttribute('role','status');
  gate.style.cssText='position:fixed;inset:0;z-index:99999;display:grid;place-content:center;gap:14px;background:var(--sm-library-bg);color:var(--sm-app-ink,#f7f2ea);font:16px system-ui;text-align:center;padding:24px';
  gate.textContent='책과 기록을 열고 있습니다.';
  const progress=document.createElement('span');
  progress.className='bookai-startup-progress';
  progress.setAttribute('aria-hidden','true');
  gate.append(progress);
  document.body.append(gate);
  document.body.setAttribute('aria-busy','true');
  let finished=false;
  let deadlineTimer=null;
  function storageStatus(event) {
    const el=document.getElementById('todayDataStatus');
    if(el){el.classList.toggle('saving',!!event.detail.pending);el.textContent=event.detail.error?'기록을 저장하지 못했습니다. 이 화면을 닫지 마세요.':event.detail.pending?'기기에 저장 중':'기기에 저장됨';el.classList.toggle('error',!!event.detail.error);}
  }
  window.addEventListener('bookai-storage-status',storageStatus);
  function toast(message){
    const el=document.createElement('div');
    el.id='bookai-boot-toast';
    el.setAttribute('role','status');
    el.textContent=message;
    el.style.cssText='position:fixed;left:50%;bottom:24px;transform:translateX(-50%);z-index:100000;background:#282622;color:#fff;padding:10px 16px;border-radius:10px;font:14px system-ui;box-shadow:0 4px 16px rgba(0,0,0,.25);max-width:calc(100vw - 32px);text-align:center';
    document.body.append(el);
    setTimeout(()=>el.remove(),8000);
  }
  function reveal(reason){
    const current=document.getElementById('bookai-startup');
    if(current)current.remove();
    document.body.removeAttribute('aria-busy');
    if(reason==='timeout')toast('일부 기능을 불러오지 못했어요');
  }
  function finish(reason){
    if(finished)return;
    finished=true;
    clearTimeout(deadlineTimer);
    reveal(reason);
    window.dispatchEvent(new Event('bookai-ready'));
  }
  function scriptName(script){
    return script.getAttribute('src')||'inline';
  }
  // 다운로드만 앞당긴다. 실행과 오류 처리는 계속 runScript 한 곳에서 맡는다.
  function preloadScripts(scripts){
    if(!document.head)return;
    const known=new Set(Array.from(document.head.querySelectorAll('link[rel=preload][as=script]'),link=>link.href));
    for(const item of scripts){
      if(!item.src||known.has(item.src))continue;
      const hint=document.createElement('link');
      hint.rel='preload';
      hint.as='script';
      hint.href=item.src;
      if(item.crossOrigin!==null)hint.crossOrigin=item.crossOrigin;
      if(item.integrity)hint.integrity=item.integrity;
      document.head.append(hint);
      known.add(item.src);
    }
  }
  async function runScript(old) {
    const script=document.createElement('script');
    for(const attr of old.attributes)if(!['type','data-bookai-script'].includes(attr.name))script.setAttribute(attr.name,attr.value);
    script.async=false;
    if(script.src)await new Promise((resolve,reject)=>{
      script.onload=resolve;
      script.onerror=()=>reject(new Error('reader_script_unavailable'));
      old.replaceWith(script);
    });
    else{script.textContent=old.textContent;old.replaceWith(script);}
  }
  window.BookAIReady=(async()=>{
    deadlineTimer=setTimeout(()=>reveal('timeout'),BOOT_TIMEOUT_MS);
    try{
      const selector='script[data-bookai-script]';
      const scripts=document.querySelectorAll(selector);
      try{preloadScripts(scripts);}
      catch(error){console.warn('bookai_preload_unavailable',error.name);}
      try{await BookAILocalDB.init();}
      catch(error){
        clearTimeout(deadlineTimer);
        gate.textContent='기록을 안전하게 열 수 없습니다. 저장 공간을 확인하고 다시 열어 주세요.';
        if(!gate.isConnected)document.body.append(gate);
        console.error('bookai_storage_failed',error.name);
        return false;
      }
      // 부팅 태그 뒤에 선언되는 탐색 스크립트까지 포함한 뒤 원래 문서 순서로 실행한다.
      if(document.readyState==='loading'){
        await new Promise(resolve=>document.addEventListener('DOMContentLoaded',resolve,{once:true}));
      }
      const ordered=Array.from(document.querySelectorAll(selector));
      if(ordered.length!==scripts.length){
        try{preloadScripts(ordered);}
        catch(error){console.warn('bookai_preload_unavailable',error.name);}
      }
      for(const script of ordered){
        try{await runScript(script);}
        catch(error){console.error('bookai_script_failed',scriptName(script),error&&error.message||error);}
      }
      try{await BookAILocalDB.flush();}
      catch(error){console.error('bookai_storage_flush_failed',error&&error.message||error);}
      finish('ready');
    }catch(error){
      console.error('bookai_boot_failed',error&&error.message||error);
      finish('error');
    }
    return true;
  })();
})();
