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
 // 서재(#library)를 다섯 테마 모두에서 잰다 — 3D 책장이라 자리·배경을 실제 그려진 글자에서 찾는다(samplePainted).
 'library'];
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
 if(boot){
  await page.goto(BASE,{waitUntil:'commit',timeout:60000});
  await page.locator('#bookai-startup').waitFor({timeout:10000});
  return {context,page};
 }
 // 첫 부팅이 가끔 느려 테마 설정 함수가 20초 안에 안 뜼다. 같은 페이지를 다시 열어 한 번 더 기다린다.
 let ready=false;
 for(let attempt=0;attempt<3&&!ready;attempt++){
  await page.goto(BASE,{waitUntil:'domcontentloaded',timeout:60000});
  await page.locator('#library.active').waitFor({timeout:40000});
  try{await page.waitForFunction(()=>typeof window.__smReaderSettingsV1?.setTheme==='function',null,{timeout:15000});ready=true;}
  catch(_){ }
 }
 if(!ready)throw Error('theme setter not ready '+width+'/'+theme);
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
 if(state==='library'){
  // 책장이 움직임을 멈추고 글꼴이 온 뒤에 잰다. 잰 두 스크린샷이 같아야 글자 자리 비교가 된다.
  await page.addStyleTag({content:'*,*::before,*::after{animation:none!important;transition:none!important}'});
  await page.evaluate(()=>document.fonts.ready);
  for(let i=0;i<40;i++){
   const stable=await page.evaluate(()=>new Promise(res=>{
    const el=document.querySelector('#shelfTrack .book-rig.selected')||document.querySelector('#shelfTrack .book-rig');
    if(!el)return res(true);
    const p=()=>{const r=el.getBoundingClientRect();return [r.x,r.y,r.width,r.height].map(v=>Math.round(v*10)/10).join(',');};
    const a=p();setTimeout(()=>res(a===p()),280);
   }));
   if(stable)break;
  }
  await page.waitForTimeout(300);
  return '#library';
 }
 if(state==='ask-limit'){
  await page.waitForFunction(()=>typeof window.appendAIMessage==='function'&&typeof window.showScreen==='function'&&typeof window.storyMemoryRenderCompanionMarkdownV1==='function',null,{timeout:20000});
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

/* 서재(#library) 측정. 책장은 3D 로 돌아가서 DOM 사각형(getBoundingClientRect)이 실제로 그려진 글자 자리와
   어긋난다(예: 선택한 책 위 읽기 상태 칩이 책 뒤로 가려지거나 290px 넘게 다른 자리에 그려진다).
   그래서 그 요소의 글자만 잠시 투명으로 만들고 두 스크린샷을 비교해 글자가 실제로 그려진 자리를 찾은 뒤,
   그 자리의 배경색을 같은 잣대로 잰다. 기준 아래가 아닌 글자는 같은 자리에서 계산한 글자색 그대로다.
   뺀 것: 비활성 단추(disabled·aria-disabled=true — 누를 수 없는 컨트롤)와 표지 장식 그림 안 글자
   (.motif·.back-monogram — 표지 그림의 글자 장식). 그 밖에 그려진 자리가 없는 글자(가려져 안 보이는 것)는 잴 수 없어 뺀다. */
const LIBRARY_COLLECT=()=>{
 const root=document.querySelector('#library');
 if(!root)return [];
 const out=[];
 const visible=e=>{
  for(let x=e;x&&x!==document.documentElement;x=x.parentElement){
   const c=getComputedStyle(x);
   if(c.display==='none'||c.visibility==='hidden'||parseFloat(c.opacity)===0)return false;
   const r=x.getBoundingClientRect();
   if(r.width<1||r.height<1)return false;
  }
  return true;
 };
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
 for(const e of root.querySelectorAll('*')){
  if(e.matches('script,style,noscript'))continue;
  const own=Array.from(e.childNodes).filter(n=>n.nodeType===3&&n.textContent.trim()).map(n=>n.textContent.trim()).join(' ');
  if(!own)continue;
  if(!visible(e))continue;
  if(e.closest('.motif,.back-monogram'))continue;                        // 표지 장식 그림 안 글자
  const btn=e.closest('button,[role=button]');
  if(btn&&(btn.disabled||btn.getAttribute('aria-disabled')==='true'))continue;  // 비활성 단추
  const c=getComputedStyle(e),m=c.color.match(/[\d.]+/g);
  if(!m)continue;
  const frac=/^color\(/.test(c.color);
  const color=m.slice(0,3).map(Number).map(v=>frac&&v<=1?Math.round(v*255):v);
  out.push({selector:selector(e),text:own.slice(0,30),color,font:parseFloat(c.fontSize),
   fontWeight:Number(c.fontWeight)||400});
 }
 return out;
};
async function samplePainted(page,state,theme,width){
 const els=await page.evaluate(LIBRARY_COLLECT);
 const group=new Map();
 for(const el of els){
  let measured=null;
  for(let attempt=0;attempt<3&&!measured;attempt++){
   const base=await page.screenshot({animations:'disabled',timeout:60000});
   const hid=await page.evaluate(({sel})=>{
    let e=null;try{e=document.querySelector(sel);}catch(_){}
    if(!e)return false;
    e.dataset.auditPrevStyle=e.getAttribute('style')||'';
    e.style.setProperty('color','transparent','important');
    e.style.setProperty('-webkit-text-fill-color','transparent','important');
    return true;
   },{sel:el.selector});
   if(!hid)break;
   let hidden;try{hidden=await page.screenshot({animations:'disabled',timeout:60000});}
   finally{await page.evaluate(({sel})=>{
    let e=null;try{e=document.querySelector(sel);}catch(_){}
    if(!e)return;
    const p=e.dataset.auditPrevStyle||'';if(p)e.setAttribute('style',p);else e.removeAttribute('style');
    delete e.dataset.auditPrevStyle;
   },{sel:el.selector});}
   const diff=await page.evaluate(async({a,b})=>{
    const load=async data=>{const img=new Image();img.src='data:image/png;base64,'+data;await img.decode();
     const c=document.createElement('canvas');c.width=img.width;c.height=img.height;
     const x=c.getContext('2d',{willReadFrequently:true});x.drawImage(img,0,0);return x.getImageData(0,0,img.width,img.height);};
    const A=await load(a),B=await load(b),W=A.width,H=A.height,da=A.data,db=B.data;
    let count=0,minX=W,maxX=-1,minY=H,maxY=-1;const bins=new Map();
    for(let y=0;y<H;y++)for(let x=0;x<W;x++){
     const k=(y*W+x)*4;
     if(Math.abs(da[k]-db[k])+Math.abs(da[k+1]-db[k+1])+Math.abs(da[k+2]-db[k+2])<=36)continue;
     count++;if(x<minX)minX=x;if(x>maxX)maxX=x;if(y<minY)minY=y;if(y>maxY)maxY=y;
     const key=(Math.floor(db[k]/12)*12+6)+','+(Math.floor(db[k+1]/12)*12+6)+','+(Math.floor(db[k+2]/12)*12+6);
     bins.set(key,(bins.get(key)||0)+1);
    }
    if(!count)return {count:0};
    let best=null,bc=-1;for(const [k,v] of bins)if(v>bc){bc=v;best=k;}
    return {count,area:(maxX-minX+1)*(maxY-minY+1),screen:W*H,bg:best.split(',').map(Number)};
   },{a:base.toString('base64'),b:hidden.toString('base64')});
   if(!diff.count||diff.count<8)break;                 // 안 그려진 글자
   if(diff.area>0.25*diff.screen)continue;             // 화면 전체가 흔들린 순간 — 다시
   measured={bg:diff.bg,glyph:diff.count};
  }
  if(!measured)continue;
  const value=ratio(el.color,measured.bg);
  const item={width,theme,state,selector:el.selector,text:el.text,
   ratio:Number(value.toFixed(2)),required:el.font>=18?3:4.5,font:el.font,fontWeight:el.fontWeight,
   foreground:el.color,background:measured.bg,glyph:measured.glyph};
  const key=el.selector;const ex=group.get(key);if(!ex||ex.ratio>item.ratio)group.set(key,item);
 }
 return Array.from(group.values());
}

test('#8804 dialog/startup contrast matrix: 15 dialog states + library × 5 themes × 2 widths',async()=>{
 const browser=await chromium.launch({headless:true});
 const entries=[],missing=[];
 try{
  for(const width of WIDTHS)for(const theme of THEMES){
   for(const state of STATES){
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
     entries.push(...(state==='library'?await samplePainted(page,state,theme,width):await sample(page,root,state,theme,width)));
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
 /* 서재 글자(다섯 테마 모두)는 이 행렬의 다른 상태와 달리 기준을 그대로 쓴다:
    보통 글자 4.5:1, 큰 글자(24px 이상 또는 굵은 18.66px 이상) 3:1.
    baseline 에 실패를 새로 등록해 통과시키지 않고 여기서 0 건을 요구한다. */
 const library=entries.filter(x=>x.state==='library');
 if(!process.env.BOOKAI_AUDIT_BASELINE_CAPTURE&&library.length){
  const below=library.filter(x=>{
   const large=x.font>=24||(x.font>=18.66&&Number(x.fontWeight)>=700);
   return x.ratio<(large?3:4.5);
  });
  console.log('LIBRARY_COUNTS',JSON.stringify({entries:library.length,below:below.length}));
  if(below.length)console.log('LIBRARY_LOW',JSON.stringify(below.slice(0,20)));
  assert.equal(below.length,0,'library text below contrast 4.5/3 '+JSON.stringify(below.slice(0,10)));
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
