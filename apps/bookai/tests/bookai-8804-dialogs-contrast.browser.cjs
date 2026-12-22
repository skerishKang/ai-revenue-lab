/* #8804 / PR #9108: text contrast audit across dialog, startup and failure states.
 * Composited colors are sampled from actual Chromium screenshots, not guessed
 * from a single ancestor background. The baseline is captured from origin/main
 * with the exact same test via BOOKAI_AUDIT_BASELINE_CAPTURE=1. */
const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const {chromium}=require(process.env.BOOKAI_PLAYWRIGHT||'playwright');
const BASE=process.env.BOOKAI_BASE_URL||'http://127.0.0.1:9085/';
const THEMES=process.env.BOOKAI_AUDIT_THEME?[process.env.BOOKAI_AUDIT_THEME]:['default','light','sepia','dark','glass'];
const WIDTHS=process.env.BOOKAI_AUDIT_WIDTH?[Number(process.env.BOOKAI_AUDIT_WIDTH)]:[1440,390];
const STATES=['feedback-open','feedback-sending','feedback-sent','feedback-error',
 'delete-first','delete-confirmed','delete-pending','delete-error',
 'startup-booting','startup-load-failure','startup-offline',
 'trash-list','trash-toast','trash-confirm','ask-limit',
 // 세피아 서재만 따로 본다(다른 테마의 서재는 이 행렬의 범위가 아니다).
 'library-sepia'];
const output=process.env.BOOKAI_AUDIT_OUTPUT;
const baselineFile=path.join(__dirname,'bookai-8804-dialogs-contrast-baseline.json');
const rgb=s=>(s.match(/[\d.]+/g)||[]).slice(0,3).map(Number);
const lum=a=>a.map(v=>{v/=255;return v<=.04045?v/12.92:((v+.055)/1.055)**2.4})
 .reduce((s,v,i)=>s+v*[.2126,.7152,.0722][i],0);
const ratio=(a,b)=>{const x=lum(a),y=lum(b);return (Math.max(x,y)+.05)/(Math.min(x,y)+.05)};

async function launchPage(browser,width,theme,boot=false){
 const context=await browser.newContext({viewport:{width,height:width===390?844:900},reducedMotion:'reduce',locale:'ko-KR'});
 // Keep contrast runs deterministic when an external font CDN stalls.
 await context.route('**/fonts.googleapis.com/**',r=>r.abort());
 await context.route('**/fonts.gstatic.com/**',r=>r.abort());
 if(boot){
  await context.addInitScript(t=>{
   localStorage.setItem('bookai.bootTheme.v1',t);
   localStorage.setItem('storymemory.readerSettings.v1',JSON.stringify({version:1,font:'noto-sans-kr',fontSize:'base',lineHeight:'relaxed',theme:t,englishMode:'compact',verseNumbers:true}));
   let storage;
   Object.defineProperty(window,'BookAILocalDB',{configurable:true,
    get(){return storage},set(value){
      storage=value;
      if(value&&typeof value.init==='function'){
       const original=value.init.bind(value);
       value.init=async(...args)=>{await new Promise(r=>setTimeout(r,3500));return original(...args)};
      }
    }
   });
  },theme);
 }
 const page=await context.newPage();
 await page.route('**/auth/session*',r=>r.fulfill({status:200,contentType:'application/json',body:'{"authenticated":true,"account_id":"audit_dummy"}'}));
 await page.route('**/auth/refresh',r=>r.fulfill({status:401,body:''}));
 await page.goto(BASE,{waitUntil:boot?'commit':'domcontentloaded',timeout:60000});
 if(boot){
  await page.locator('#bookai-startup').waitFor({timeout:10000});
  return {context,page};
 }
 await page.locator('#library.active').waitFor({timeout:40000});
 await page.waitForFunction(()=>typeof window.__smReaderSettingsV1?.setTheme==='function',null,{timeout:20000});
 await page.evaluate(t=>window.__smReaderSettingsV1.setTheme(t),theme);
 await page.waitForTimeout(180);
 await page.evaluate(()=>document.fonts.ready);
 return {context,page};
}
async function prepare(page,state){
 if(state.startsWith('feedback-')){
  await page.evaluate(()=>{
   document.getElementById('bookaiDeleteDialog')?.close?.();
   document.getElementById('bookaiFeedbackOpen')?.click();
   const form=document.getElementById('bookaiFeedbackForm'),done=document.getElementById('bookaiFeedbackDone');
   if(form)form.hidden=false;if(done)done.hidden=true;
  });
  const type=state.slice('feedback-'.length);
  await page.evaluate(type=>{
    const input=document.getElementById('bookaiFeedbackBody');
    const button=document.querySelector('.bookai-feedback-send');
    const status=document.getElementById('bookaiFeedbackStatus');
    if(input){input.value=type==='open'?'':'의견 보내기 시험 본문';input.dispatchEvent(new Event('input',{bubbles:true}));}
    if(button){button.textContent=type==='sending'?'보내는 중…':type==='error'?'다시 보내기':'보내기';button.disabled=['open','sending'].includes(type);}
    if(status){status.textContent=type==='error'?'⚠ 보내지 못했습니다. 잠시 후 다시 시도해 주세요.':'';status.classList.toggle('error',type==='error');}
    if(type==='sent'){
     document.getElementById('bookaiFeedbackForm').hidden=true;
     document.getElementById('bookaiFeedbackDone').hidden=false;
    }
  },type);
  return '#bookaiFeedbackDialog';
 }
 if(state.startsWith('delete-')){
  const type=state.slice('delete-'.length);
  await page.evaluate(type=>{
    document.getElementById('bookaiFeedbackDialog')?.close?.();
    const d=document.getElementById('bookaiDeleteDialog');
    if(!d)return;
    d.hidden=false;if(typeof d.showModal==='function'&&!d.open)d.showModal();
    const input=document.getElementById('bookaiDeleteConfirm');
    const submit=document.getElementById('bookaiDeleteSubmit');
    const cancel=document.getElementById('bookaiDeleteCancel');
    const status=document.getElementById('bookaiDeleteStatus');
    if(input)input.checked=type!=='first';
    if(status){
      status.textContent=type==='pending'?'삭제하는 중…':type==='error'?'잠시 후 다시 시도해 주세요.':'';
      status.classList.toggle('error',type==='error');
    }
    if(submit)submit.disabled=type==='pending';
    if(cancel)cancel.disabled=type==='pending';
  },type);
  return '#bookaiDeleteDialog';
 }
 if(state==='startup-offline'){
  await page.evaluate(()=>window.dispatchEvent(new Event('offline')));
  await page.locator('#bookaiOfflineBanner').waitFor({state:'visible',timeout:1000}).catch(()=>{});
  return '#bookaiOfflineBanner';
 }
 if(state.startsWith('trash-')){
  await page.waitForFunction(()=>!!window.BookAITrash&&!!window.createUserMemory,null,{timeout:20000});
  await page.evaluate(async()=>{
   window.showScreen('reader');
   const railTab=document.getElementById('memoryRailTab');
   if(railTab&&!document.body.classList.contains('memory-open'))railTab.click();
   await new Promise(r=>setTimeout(r,300));
   const created=window.createUserMemory({kind:'note',title:'휴지통 시험 메모',body:'휴지통 시험 메모',context:window.__smCurrentReaderLabel||'고린도전서 3장',page:0,source:'고린도전서 3장 · 페이지 1'});
   if(created)window.deleteUserMemory(created.id);
   await window.BookAILocalDB.flush();
   await window.BookAITrash.refreshTrash();
  });
  await page.waitForTimeout(260);
  if(state==='trash-toast')return '#bookaiTrashToast';
  await page.evaluate(()=>document.getElementById('memoryTrashOpen')?.click());
  await page.waitForFunction(()=>document.getElementById('memoryTrashPanel')?.hidden===false&&document.querySelectorAll('#memoryTrashList .memory-trash-item').length>0,null,{timeout:10000});
  await page.waitForTimeout(180);
  if(state==='trash-list')return '#memoryTrashPanel';
  await page.evaluate(()=>document.querySelector('#memoryTrashList [data-trash-purge]')?.click());
  await page.waitForFunction(()=>document.getElementById('bookaiTrashConfirm')?.hidden===false,null,{timeout:10000});
  await page.waitForTimeout(120);
  return '#bookaiTrashConfirm';
 }
 if(state==='library-sepia'){
  // launchPage 가 이미 세피아로 바꿔 두었다. 책장이 자리를 잡고 글꼴이 온 뒤에 잰다.
  await page.waitForTimeout(600);
  await page.evaluate(()=>document.fonts.ready);
  await page.waitForTimeout(400);
  return '#library';
 }
 if(state==='ask-limit'){
  await page.waitForFunction(()=>typeof window.appendAIMessage==='function'&&typeof window.showScreen==='function',null,{timeout:20000});
  await page.evaluate(()=>{
   window.showScreen('reader');
   const tab=document.getElementById('aiRailTab');
   if(tab&&!document.body.classList.contains('ai-open'))tab.click();
   window.appendAIMessage('동행 독자','오늘 AI 질문을 다 썼어요 · Padiem Free','StoryMemory',{
    liveCompanion:true,error:'bookai_ask_limit_reached',question:'오늘의 질문'});
  });
  await page.waitForTimeout(220);
  return '#chatThread .msg.ai:last-child';
 }
 if(state==='startup-load-failure'){
  await page.evaluate(()=>document.getElementById('openBook')?.click());
  await page.locator('#index.active').waitFor({timeout:12000});
  await page.evaluate(()=>{
   renderVolumes('new',{preserve:false});
   applyVolumeSelection('고린도전서',document.querySelector('[data-volume="고린도전서"]'));
  });
  await page.locator('#openChapter').click();
  await page.locator('#reader.active').waitFor({timeout:16000});
  for(let attempt=0;attempt<3;attempt++){
   await page.evaluate(()=>{
    window.__smDynamicReaderState={...window.__smDynamicReaderState,mode:'fallback',passages:[],pagePassages:[],remoteError:'AUDIT'};
    READER_PAGES.length=0;
    window.renderReaderPage(0);
   });
   if(await page.locator('.sm-content-failure').isVisible())break;
   await page.waitForTimeout(300);
  }
  return '.sm-content-failure';
 }
 return null;
}
async function sample(page,rootSel,state,theme,width){
 const nodes=await page.evaluate(rootSel=>{
  const root=document.querySelector(rootSel),out=[];
  if(!root)return out;
  const walk=document.createTreeWalker(root,NodeFilter.SHOW_TEXT);
  const selector=e=>{
   if(e.id)return '#'+CSS.escape(e.id);
   let parent=e,parts=[];
   while(parent&&parts.length<5){
    let name=parent.tagName.toLowerCase();
    const cls=Array.from(parent.classList).filter(Boolean).slice(0,2);
    name+=cls.map(x=>'.'+CSS.escape(x)).join('');
    const prev=Array.from(parent.parentElement?.children||[]).filter(x=>x.tagName===parent.tagName);
    if(prev.length>1)name+=':nth-of-type('+(prev.indexOf(parent)+1)+')';
    parts.unshift(name);parent=parent.parentElement;
    if(parent?.id){parts.unshift('#'+CSS.escape(parent.id));break;}
   }
   return parts.join(' > ');
  };
  const visible=e=>{
   for(let x=e;x;x=x.parentElement){
    const c=getComputedStyle(x);
    if(c.display==='none'||c.visibility==='hidden'||parseFloat(c.opacity)===0)return false;
   }
   return true;
  };
  let n;
  while((n=walk.nextNode())){
   if(!n.textContent?.trim())continue;
   const e=n.parentElement;if(!visible(e))continue;
   const c=getComputedStyle(e),match=c.color.match(/[\d.]+/g);
   if(!match)continue;
   const r=document.createRange();r.selectNodeContents(n);
   for(const a of r.getClientRects()){
    if(a.width<3||a.height<3)continue;
    out.push({selector:selector(e),text:n.textContent.trim().slice(0,30),
      color:color255(c.color),font:parseFloat(c.fontSize),fontWeight:Number(c.fontWeight)||400,
      // A fully opaque own surface is the actual text backdrop. Screenshot
      // pixels on a tiny button label contain antialiasing, not background.
      ownBackground:c.backgroundColor,
      rect:{x:a.left,y:a.top+scrollY,w:a.width,h:a.height}});
   }
  }
  for(const e of root.querySelectorAll('input[placeholder],textarea[placeholder]')){
   if(!visible(e)||e.value)continue;
   const r=e.getBoundingClientRect(),c=getComputedStyle(e,'::placeholder');
   out.push({selector:selector(e)+'::placeholder',text:e.placeholder.slice(0,30),
    color:rgbCSS(c.color),font:parseFloat(c.fontSize),ownBackground:getComputedStyle(e).backgroundColor,
    rect:{x:r.left+10,y:r.top+scrollY+10,w:Math.max(4,r.width-20),h:Math.min(24,Math.max(4,r.height-20))}});
  }
  function rgbCSS(c){return (c.match(/[\d.]+/g)||[]).slice(0,3).map(Number)}
  // color(srgb r g b) 는 0..1 값이다 — 0..255 로 맞춰야 rgb() 색과 같은 잣대로 잰다.
  function color255(c){const v=rgbCSS(c);return /^color\(/.test(c)?v.map(x=>x<=1?Math.round(x*255):x):v}
  return out;
 },rootSel);
 const screenshot=(await page.screenshot({fullPage:true,animations:'disabled',timeout:60000})).toString('base64');
 const measured=await page.evaluate(async({imageData,nodes})=>{
  const img=new Image();img.src='data:image/png;base64,'+imageData;await img.decode();
  const canvas=document.createElement('canvas');canvas.width=img.width;canvas.height=img.height;
  const ctx=canvas.getContext('2d',{willReadFrequently:true});ctx.drawImage(img,0,0);
  const pixels=ctx.getImageData(0,0,img.width,img.height).data;
  const out=[];
  for(const n of nodes){
   const bins=new Map(),r=n.rect;
   if(!n.color?.length)continue;
   const own=(n.ownBackground||'').match(/[0-9.]+/g)?.map(Number)||[];
   if(own.length>=3 && (own.length<4||own[3]>=.999)){
    out.push({...n,bg:own.slice(0,3).map(Math.round)});
    continue;
   }
   for(let yi=0;yi<8;yi++)for(let xi=0;xi<16;xi++){
    const x=Math.floor(r.x+r.w*(xi+.5)/16),y=Math.floor(r.y+r.h*(yi+.5)/8);
    if(x<0||y<0||x>=img.width||y>=img.height)continue;
    const k=(y*img.width+x)*4,p=[pixels[k],pixels[k+1],pixels[k+2]];
    if(Math.hypot(...p.map((v,i)=>v-n.color[i]))<35)continue;
    const key=p.map(v=>Math.round(v/18)).join(',');
    const g=bins.get(key)||{count:0,color:[0,0,0]};
    g.count++;p.forEach((v,i)=>g.color[i]+=v);bins.set(key,g);
   }
   const best=Array.from(bins.values()).sort((a,b)=>b.count-a.count)[0];
   if(!best)continue;
   out.push({...n,bg:best.color.map(v=>Math.round(v/best.count))});
  }
  return out;
 },{imageData:screenshot,nodes});
 const group=new Map();
 for(const n of measured){
  const value=ratio(n.color,n.bg),required=n.font>=18?3:4.5;
  const key=[width,theme,state,n.selector].join('|');
  const item={width,theme,state,selector:n.selector,text:n.text,
   ratio:Number(value.toFixed(2)),required,font:n.font,fontWeight:n.fontWeight||400,foreground:n.color,background:n.bg};
  const existing=group.get(key);if(!existing||existing.ratio>item.ratio)group.set(key,item);
 }
 return Array.from(group.values());
}

test('#8804 dialog/startup contrast matrix: 15 dialog states + sepia library × 5 themes × 2 widths',async()=>{
 const browser=await chromium.launch({headless:true});
 const entries=[],missing=[];
 try{
  for(const width of WIDTHS)for(const theme of THEMES){
   for(const state of STATES){
    if(state==='library-sepia'&&theme!=='sepia')continue;
    let context,page;
    try{
     ({context,page}=await launchPage(browser,width,theme,state==='startup-booting'));
     let root=state==='startup-booting'?'#bookai-startup':await prepare(page,state);
     if(!root||!await page.locator(root).isVisible()){missing.push({width,theme,state});continue;}
     const themes=state==='startup-booting'?await page.evaluate(()=>{
       const gate=document.querySelector('#bookai-startup'),lib=document.querySelector('#library');
       return {gate:gate&&getComputedStyle(gate).backgroundImage,library:lib&&getComputedStyle(lib).backgroundImage,
         themeClass:document.body.className};
     }):null;
     entries.push(...await sample(page,root,state,theme,width));
     if(state==='startup-booting'){
      assert.ok(themes.gate&&themes.library,'부팅 게이트 배경 측정 실패 '+width+'/'+theme);
      assert.equal(themes.gate,themes.library,'부팅 배경과 서재 배경 불일치 '+width+'/'+theme);
      if(!process.env.BOOKAI_AUDIT_BASELINE_CAPTURE&&theme!=='default')
        assert.ok(themes.themeClass.includes('smr-theme-'+theme),'저장된 테마 부팅 때 적용 실패 '+width+'/'+theme+' '+themes.themeClass);
     }
    }finally{await context?.close();}
    console.log('AUDITED',width,theme,state);
   }
  }
 }finally{await browser.close();}
 const failures=entries.filter(x=>x.ratio<x.required);
 const result={version:1,entries,failures,missing};
 if(output){fs.mkdirSync(path.dirname(output),{recursive:true});fs.writeFileSync(output,JSON.stringify(result,null,2));}
 console.log('MATRIX_COUNTS',JSON.stringify({entries:entries.length,low:failures.length,missing:missing.length}));
 if(process.env.BOOKAI_AUDIT_BASELINE_CAPTURE)return;
 const baseline=JSON.parse(fs.readFileSync(process.env.BOOKAI_AUDIT_BASELINE||baselineFile,'utf8'));
 const allowed=new Map(baseline.failures.map(x=>[[x.width,x.theme,x.state,x.selector].join('|'),x]));
 /* 세피아 서재 글자는 이 행렬의 다른 상태와 달리 기준을 그대로 쓴다:
    보통 글자 4.5:1, 큰 글자(24px 이상 또는 굵은 18.66px 이상) 3:1.
    baseline 에 실패를 새로 등록해 통과시키지 않고 여기서 0 건을 요구한다. */
 const sepiaLibrary=entries.filter(x=>x.state==='library-sepia');
 if(!process.env.BOOKAI_AUDIT_BASELINE_CAPTURE&&sepiaLibrary.length){
  const below=sepiaLibrary.filter(x=>{
   const large=x.font>=24||(x.font>=18.66&&Number(x.fontWeight)>=700);
   return x.ratio<(large?3:4.5);
  });
  console.log('SEPIA_LIBRARY_COUNTS',JSON.stringify({entries:sepiaLibrary.length,below:below.length}));
  if(below.length)console.log('SEPIA_LIBRARY_LOW',JSON.stringify(below.slice(0,20)));
  assert.equal(below.length,0,'sepia library text below contrast 4.5/3 '+JSON.stringify(below.slice(0,10)));
 }
 const newFail=failures.filter(x=>{
  const prior=allowed.get([x.width,x.theme,x.state,x.selector].join('|'));
  return !prior||x.ratio<prior.ratio-.25;
 });
 console.log('MAIN_LOW='+baseline.failures.length+' PR_LOW='+failures.length+' NEW_FAILURES='+newFail.length);
 if(newFail.length)console.log('REGRESSIONS',JSON.stringify(newFail.slice(0,50)));
 assert.equal(missing.length,0,'requested UI state missing '+JSON.stringify(missing.slice(0,10)));
 assert.equal(newFail.length,0,'new contrast failures '+JSON.stringify(newFail.slice(0,15)));
});
