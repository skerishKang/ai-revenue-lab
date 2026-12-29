(function(){
  'use strict';
  const primary=document.getElementById('authGatePrimary');
  const label=document.getElementById('todayCloudLabel');
  const state=document.getElementById('authGateState');
  const copy=document.getElementById('authGateCopy');
  if(!primary||!state||!copy)return;
  const LOGIN_ORIGIN='https://bookai.padiem.net';
  const GOOGLE_BUTTON='<span class="auth-gate-google-logo" aria-hidden="true"><svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 48 48" width="20" height="20"><path fill="#EA4335" d="M24 9.5c3.54 0 6.71 1.22 9.21 3.6l6.85-6.85C35.9 2.38 30.47 0 24 0 14.62 0 6.51 5.38 2.56 13.22l7.98 6.19C12.43 13.72 17.74 9.5 24 9.5z"/><path fill="#4285F4" d="M46.98 24.55c0-1.57-.15-3.09-.38-4.55H24v9.02h12.94c-.58 2.96-2.26 5.48-4.78 7.18l7.73 6c4.51-4.18 7.09-10.36 7.09-17.65z"/><path fill="#FBBC05" d="M10.53 28.59c-.48-1.45-.76-2.99-.76-4.59s.27-3.14.76-4.59l-7.98-6.19C.92 16.46 0 20.12 0 24c0 3.88.92 7.54 2.56 10.78l7.97-6.19z"/><path fill="#34A853" d="M24 48c6.48 0 11.93-2.13 15.89-5.81l-7.73-6c-2.15 1.45-4.92 2.3-8.16 2.3-6.26 0-11.57-4.22-13.47-9.91l-7.98 6.19C6.51 42.62 14.62 48 24 48z"/></svg></span><span class="auth-gate-google-text">Google로 로그인</span>';
  let authenticated=false,accountId=null;
  function show(){
    // The legacy cloud gate hides its primary action until a session bridge is
    // installed; register this client's session first so the login button stays
    // visible and the sync lane follows the same authenticated flag.
    if(typeof window.installStoryMemoryAuthBridge==='function'){
      window.installStoryMemoryAuthBridge({authenticated});
    }
    if(label)label.textContent=authenticated?'로그인됨':'기기 저장';
    /* #8804: 로그인 단추는 Google 공식 규격 모양, 로그인 뒤에는 로그아웃 단추. */
    if(authenticated){
      primary.classList.remove('auth-gate-google');
      primary.querySelector('.auth-gate-google-logo')?.remove();
      const text=primary.querySelector('.auth-gate-google-text');
      if(text)text.textContent='로그아웃';else primary.textContent='로그아웃';
    }else{
      primary.classList.add('auth-gate-google');
      if(!primary.querySelector('.auth-gate-google-logo'))primary.innerHTML=GOOGLE_BUTTON;
    }
    const bold=state.querySelector('b'),detail=state.querySelector('span');
    if(bold)bold.textContent=authenticated?'PADIEM':'기기 저장';
    if(detail)detail.textContent=authenticated?'파디엠 계정으로 로그인됨':'로그인 없이 이 기기에서 읽을 수 있습니다.';
    copy.textContent=authenticated?'파디엠 계정으로 로그인했습니다.':'기록은 이 기기에 저장됩니다. Google 계정으로 로그인할 수 있습니다.';
    if(!authenticated)copy.textContent+=' 로그인하면 파디엠 계정에도 저장됩니다.';
    primary.disabled=false;
  }
  /* #8804: 로그인 직후 짧은 알림과 머리줄 계정 동그라미. */
  function showLoginToast(){
    const toast=document.getElementById('bookaiLoginToast');
    if(!toast)return;
    toast.hidden=false;
    requestAnimationFrame(()=>toast.classList.add('show'));
    setTimeout(()=>{toast.classList.remove('show');toast.hidden=true;},2600);
  }
  /* #8804 CTO 검토: 계정 동그라미는 로그인 상태에서만 존재한다(로그아웃이면
     요소 자체를 두지 않는다). ⋯ 단추 왼쪽에 8px 간격으로 나란히 둔다. */
  function updateAccountDot(){
    const existing=document.getElementById('bookaiAccountDot');
    if(!authenticated){existing?.remove();return;}
    if(existing)return;
    const libOverflow=document.getElementById('libOverflow');
    const parent=(libOverflow&&libOverflow.parentNode)||document.getElementById('library')||document.body;
    const dot=document.createElement('span');
    dot.id='bookaiAccountDot';
    dot.className='bookai-account-dot';
    dot.setAttribute('role','img');
    dot.title='파디엠 계정으로 로그인됨';
    parent.insertBefore(dot,libOverflow||null);
  }
  function maybeCelebrateLogin(){
    try{
      if(!authenticated)return;
      if(sessionStorage.getItem('bookaiLoginStarted')==='1'){
        sessionStorage.removeItem('bookaiLoginStarted');
        showLoginToast();
      }
    }catch(_){}
  }
  /* 키 확인 통로가 잠시 막혔을 때(503 이면서 본문이 {error:'auth_unavailable'})만 로그아웃으로 바꾸지 않고
     지금 화면을 그대로 둔다. 다음 확인 때(동기화의 30초 재시도) 다시 보고, 첫 로딩이면 손님 화면 그대로 있다가 회복한다.
     그 밖의 503(service_unavailable·읽을 수 없는 본문)은 만료·폐기된 로그인일 수 있으니 예전처럼 닫는다. */
  async function authUnavailable(response){
    if(response.status!==503)return false;
    try{
      const body=await response.json();
      return !!body&&body.error==='auth_unavailable';
    }catch(_){return false;}
  }
  function showExitCheck(){
    const banner=document.getElementById('bookaiExitCheck');
    if(banner)banner.hidden=!window.BookAILocalDB?.checkingExit?.();
  }
  window.addEventListener('bookai-exit-check',showExitCheck);
  showExitCheck();
  let generation=0;
  let leaving=false;
  let checking=null;
  function refreshSession(){
    if(leaving)return Promise.resolve(authenticated);
    if(checking)return checking.then(()=>refreshSession());
    checking=readSession(++generation).finally(()=>{checking=null;});
    return checking;
  }
  async function readSession(serial){
    try {
      let response=await fetch('/auth/session',{credentials:'same-origin',cache:'no-store'});
      if(await authUnavailable(response))return authenticated;
      if(!response.ok)throw Error('session_unavailable');
      let data=await response.json();
      let guestConfirmed=false;
      if(!data.authenticated){
        const refreshed=await fetch('/auth/refresh',{method:'POST',credentials:'same-origin'});
        if(await authUnavailable(refreshed))return authenticated;
        if(refreshed.ok){
          response=await fetch('/auth/session',{credentials:'same-origin',cache:'no-store'});
          if(await authUnavailable(response))return authenticated;
          if(!response.ok)throw Error('session_unavailable');
          data=await response.json();
          guestConfirmed=data.authenticated===false;
        }else guestConfirmed=data.authenticated===false&&refreshed.status===401;
      }
      if(serial!==generation||leaving)return authenticated;
      if(guestConfirmed)await window.BookAILocalDB?.confirmGuest?.();
      const signed=data.authenticated===true;
      const next=signed&&/^sub_[A-Za-z0-9_-]+$/.test(data.account_id||'')?data.account_id:null;
      if(next&&next!==accountId){
        await window.BookAISync?.pause();
        if(serial!==generation||leaving)return authenticated;
        try{
          const move=await window.BookAILocalDB.selectAccount(next);
          if(move.reloading)return false;
        }catch(error){
          // Never present the previous person's DOM as a successful new login.
          window.BookAILocalDB.block();
          return false;
        }
      }
      if(serial!==generation||leaving)return authenticated;
      authenticated=signed;
      accountId=next;
      if(next)window.BookAISync?.resume();
    }catch(_){
      if(leaving||serial!==generation)return authenticated;
      authenticated=false;
      accountId=null;
    }
    show();updateAccountDot();maybeCelebrateLogin();
    window.dispatchEvent(new CustomEvent('bookai-session',{detail:{authenticated,accountId}}));
    return authenticated;
  }
  primary.addEventListener('click',async event=>{
    event.stopImmediatePropagation();event.preventDefault();
    if(!authenticated){
      primary.disabled=true;
      try{if(await refreshSession())return;}
      finally{primary.disabled=false;}
      /* #8804: 로그인은 bookai.padiem.net 에서만 동작한다. pages.dev 미리보기 주소에서는 그쪽으로 보낸다. */
      try{sessionStorage.setItem('bookaiLoginStarted','1');}catch(_){}
      if(/(^|\.)pages\.dev$/.test(location.hostname))location.assign(LOGIN_ORIGIN);
      else location.assign('/auth/login');
      return;
    }
    if(leaving)return;
    leaving=true;
    generation++;
    primary.disabled=true;
    let closed=false;
    try{
      const sync=window.BookAISync;
      try{await sync?.syncNow();}catch(_){}
      await sync?.pause();
      await window.BookAILocalDB.flush();
      await window.BookAILocalDB.markExit(true);
      const result=await fetch('/auth/logout',{method:'POST',credentials:'same-origin'});
      if(!result.ok){
        await window.BookAILocalDB.markExit(false);
        throw Error('logout_failed');
      }
      closed=true;
      const switched=await window.BookAILocalDB.releaseAccount();
      if(switched.reloading)return;
      authenticated=false;
      accountId=null;
      show();
      updateAccountDot();
      window.dispatchEvent(new CustomEvent('bookai-session',{detail:{authenticated:false,accountId:null}}));
    }catch(_){
      if(closed){
        window.BookAILocalDB.block();
        return;
      }
      copy.textContent='로그아웃하지 못했습니다. 연결과 저장 공간을 확인한 뒤 다시 시도해 주세요.';
    }finally{
      if(!closed||!authenticated){
        leaving=false;
        primary.disabled=false;
        window.BookAISync?.resume();
      }
    }
  },true);
  document.getElementById('todayCloudButton')?.addEventListener('click',()=>queueMicrotask(show));
  new MutationObserver(()=>{if(document.body.classList.contains('auth-gate-open'))show();}).observe(document.body,{attributes:true,attributeFilter:['class']});
  function deleted(){
    generation++;
    leaving=true;
    authenticated=false;accountId=null;show();updateAccountDot();
    window.dispatchEvent(new CustomEvent('bookai-session',{detail:{authenticated:false,accountId:null}}));
  }
  window.BookAISession=Object.freeze({refresh:refreshSession,deleted,isAuthenticated:()=>authenticated,getAccountId:()=>accountId});
  show();
  // A confirmed logout is authoritative for the document it just opened.
  // Focus, login and the next ordinary visit still recheck the session.
  if(!window.BookAILocalDB?.consumeGuestReload?.())refreshSession();
})();
