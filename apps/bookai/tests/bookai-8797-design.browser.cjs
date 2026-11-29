const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const {chromium}=require(process.env.BOOKAI_PLAYWRIGHT||'playwright');
const BASE=process.env.BOOKAI_BASE_URL||'http://127.0.0.1:14507/';
const CHROME=process.env.BOOKAI_CHROME_PATH||'C:/Program Files/Google/Chrome/Application/chrome.exe';
const CAPTURES=process.env.BOOKAI_8797_CAPTURE_DIR||'';
let browser;
test.before(async()=>{browser=await chromium.launch({headless:true,...(CHROME?{executablePath:CHROME}:{})});});
test.after(async()=>{await browser?.close();});
async function snap(p,name){
 if(!CAPTURES)return;
 fs.mkdirSync(CAPTURES,{recursive:true});
 await p.waitForTimeout(380);
 await p.screenshot({path:path.join(CAPTURES,name+'.png'),animations:'disabled'});
}
async function open(width,theme='default'){
 const p=await browser.newPage({viewport:{width,height:width===390?844:900},reducedMotion:'reduce',deviceScaleFactor:1});
 await p.addInitScript(()=>{window.__smBibleSearchNoPrefetch=true;});
 await p.route('**/*',r=>{const h=new URL(r.request().url()).hostname;return ['127.0.0.1','localhost','fonts.googleapis.com','fonts.gstatic.com'].includes(h)?r.continue():r.abort()});
 await p.goto(BASE,{waitUntil:'domcontentloaded'});
 await p.locator('#library.active').waitFor({timeout:20000});
 await p.locator('#openBook').click();
 await p.locator('#index.active').waitFor({timeout:20000});
 await p.evaluate(()=>document.querySelector('[data-volume="고린도전서"]')?.click());
 await p.waitForTimeout(320);
 await p.evaluate(()=>document.querySelector('.chapter-dot[aria-label="고린도전서 3장"]')?.click());
 await p.waitForTimeout(220);
 for(let i=0;i<5;i++){
  if(await p.evaluate(()=>document.querySelector('.screen.active')?.id)==='reader')break;
  await p.evaluate(()=>document.getElementById('openChapter')?.click());
  await p.waitForTimeout(600);
 }
 await p.locator('#reader.active').waitFor({timeout:22000});
 await p.locator('#readerPageBody .sm-source-passage').first().waitFor({timeout:30000});
 if(theme!=='default')await p.evaluate(t=>{document.body.classList.remove('smr-theme-dark','smr-theme-light','smr-theme-glass','smr-theme-sepia');document.body.classList.add('smr-theme-'+t)},theme);
 await p.evaluate(()=>{document.body.classList.add('ai-open');document.body.classList.remove('memory-open')});
 await p.waitForTimeout(500);
 return p;
}
async function answer(p,mode='browse',source='StoryMemory · 현재 읽은 범위'){
 await p.evaluate(({mode,source})=>{
  window.storyMemoryGetReadingModeV1=()=>mode;
  const text='바울은 여러 지역에서 전도하고 공동체를 돌본 인물입니다.';
  appendAIMessage('동행 독자',text,source,{liveCompanion:true,question:'바울은 누구인가요?',route:'SUPPORTED_TEXT'});
 },{mode,source});
 await p.locator('#chatThread .msg.ai').last().waitFor();
}
function rgba(str){const n=(str.match(/[\d.]+/g)||[]).map(Number);return [n[0]||0,n[1]||0,n[2]||0,n.length>3?n[3]:1];}
function luminance(c){return c.slice(0,3).map(v=>{v/=255;return v<=.04045?v/12.92:((v+.055)/1.055)**2.4}).reduce((z,v,i)=>z+v*[.2126,.7152,.0722][i],0)}
function contrast(fg,bg,fallback){
 const b=rgba(bg),parent=rgba(fallback),f=rgba(fg);
 const B=b.map((v,i)=>i<3?v*b[3]+parent[i]*(1-b[3]):1);
 const F=f.map((v,i)=>i<3?v*f[3]+B[i]*(1-f[3]):1);
 const l=luminance(F),m=luminance(B);return (Math.max(l,m)+.05)/(Math.min(l,m)+.05);
}
async function mockPacket(p){
 await p.evaluate(()=>{
  window.storyMemoryEnsureGroundingBlocksV1=async()=>null;
  window.storyMemoryGetReaderContextV1=()=>({current_work_key:'bible-web'});
  window.storyMemoryBuildBoundedCompanionPacketV1=()=>({
   co_reader_decision:{decision:'ALLOW'},diagnostics:{boundary_available:true},
   source_refs:[],source_passages:[]
  });
 });
}
test('#8797-1 출처는 판본 한 줄, 처음 읽어요 방식에서만 한정 안내',async()=>{
 for(const width of [390,1440]){
  const p=await open(width,'glass');
  try{
   await answer(p,'browse');
   await snap(p,'answer-'+width+'-glass');
   assert.equal(await p.locator('#chatThread .msg.ai .source').last().innerText(),'출처 · 개역한글(1961)',width+' 찾아보며 읽기');
   await answer(p,'first_read');
   const s=await p.locator('#chatThread .msg.ai .source').last().innerText();
   assert.equal(s,'출처 · 개역한글(1961)\n읽은 곳까지만 답합니다',width+' 처음 읽어요');
  }finally{await p.close();}
 }
});
test('#8797-2 답 위 표는 근거 하나, 머리줄·첫 안내는 AI 질문으로 통일',async()=>{
 const p=await open(1440);
 try{
  const guide=await p.locator('.ai-panel').innerText();
  await snap(p,'first-1440-default');
  assert.ok(!guide.includes('읽기 동행')&&!guide.includes('AI 도우미'),'첫 화면 이중 이름 '+guide.slice(0,200));
  assert.equal((await p.locator('.ai-panel .side-head .ai-t-desk').innerText()).trim(),'AI 질문','판 이름');
  assert.equal(await p.locator('.ai-panel .side-head .ai-head-actions small').count(),0,'중복 머리줄');
  await answer(p);
  const x=await p.locator('#chatThread .msg.ai').last().evaluate(el=>({
   markers:[...el.querySelectorAll('.verified,.answer-contract span,.ai-persona-chip,.sm-ev-badge')].filter(n=>getComputedStyle(n).display!=='none').map(n=>n.textContent.trim()),
   heading:el.querySelector('h3')?.textContent.trim()||'',
   content:el.innerText
  }));
  assert.deepEqual(x.markers,['근거'],'답 위 표 중복 '+JSON.stringify(x));
  assert.ok(!/(확인된 기억|근거 답변|읽은 범위 내|동행 독자|AI 읽기 동행)/.test(x.heading+x.markers.join(' ')),'사용하지 않는 표 '+JSON.stringify(x));
 }finally{await p.close();}
});
test('#8797-3 답 15px·1.6행, 근거 이름 칩 13px, 입력 보조 글 12px·대비 4.5:1',async()=>{
 for(const width of [390,1440])for(const theme of ['default','dark','glass']){
  const p=await open(width,theme);
  try{
   await answer(p);
   const v=await p.evaluate(()=>{
    const msg=document.querySelector('#chatThread .msg.ai');
    const el=msg.querySelector('.md-body p')||msg.querySelector('.md-body'),chip=msg.querySelector('.ai-entity-link'),hint=document.querySelector('.ai-panel .chat-hint'),head=document.querySelector('.ai-panel .side-head strong.ai-t-desk');
    return {msgBg:getComputedStyle(msg).backgroundColor,railBg:getComputedStyle(document.querySelector('.ai-panel')).backgroundColor,
      body:{size:parseFloat(getComputedStyle(el).fontSize),line:parseFloat(getComputedStyle(el).lineHeight),fg:getComputedStyle(el).color,opacity:getComputedStyle(el).opacity},
      header:{fg:getComputedStyle(head).color,bg:getComputedStyle(document.querySelector('.ai-panel')).backgroundColor},
      chip:{size:parseFloat(getComputedStyle(chip).fontSize),fg:getComputedStyle(chip).color,bg:getComputedStyle(chip).backgroundColor},
      hint:{size:parseFloat(getComputedStyle(hint).fontSize),fg:getComputedStyle(hint).color}};
   });
   await snap(p,'answer-'+width+'-'+theme);
   const fallback=theme==='dark'?'rgb(38,33,26)':'rgb(250,247,242)';
   assert.ok(v.body.size>=15&&v.body.line/v.body.size>=1.6,width+'/'+theme+' 답 글자 '+JSON.stringify(v));
   assert.ok(v.chip.size>=13&&v.hint.size>=12,width+'/'+theme+' 칩·보조 글자 '+JSON.stringify(v));
   assert.ok(contrast(v.body.fg,v.msgBg,fallback)>=4.5,width+'/'+theme+' 답 대비 '+JSON.stringify(v));
   assert.ok(contrast(v.chip.fg,v.chip.bg,v.msgBg)>=4.5,width+'/'+theme+' 칩 대비 '+JSON.stringify(v));
   assert.ok(contrast(v.hint.fg,v.railBg,fallback)>=4.5,width+'/'+theme+' 안내 대비 '+JSON.stringify(v));
   assert.ok(contrast(v.header.fg,v.header.bg,fallback)>=4.5,width+'/'+theme+' 제목 대비 '+JSON.stringify(v));
  }finally{await p.close()}
 }
});
test('#8797-4 AI 질문 판 R 장식이 화면에 없음 (390·1440)',async()=>{
 for(const width of [390,1440]){
  const p=await open(width);
  try{
   const r=await p.evaluate(()=>{
    const n=document.querySelector('.ai-panel>.ai-folio');
    if(!n)return {visible:false,text:''};
    const rect=n.getBoundingClientRect(),cs=getComputedStyle(n);
    return {visible:cs.display!=='none'&&cs.visibility!=='hidden'&&rect.width>0&&rect.height>0,text:n.textContent.trim()};
   });
   assert.ok(!r.visible||r.text!=='R',width+' R 장식 '+JSON.stringify(r));
  }finally{await p.close();}
 }
});
test('#8797-5 첫 안내 내부 범위 칩 0',async()=>{
 for(const width of [390,1440])for(const theme of ['default','glass']){
  const p=await open(width,theme);
  try{
   await snap(p,'first-'+width+'-'+theme);
   assert.equal(await p.locator('.companion-empty-context .context-rule').count(),0,'내부 설명 칩 제거 '+width+'/'+theme);
  }finally{await p.close();}
 }
});
test('#8797-6 가짜 성공·느림·실패: 10초 대기 취소와 실패 다시 묻기 44px',async()=>{
 const p=await open(390,'glass');
 let releaseSlow=null;
 try{
  await mockPacket(p);
  await p.clock.install();
  await p.route('**/api/storymemory-ai',async route=>{
   await new Promise(resolve=>{releaseSlow=resolve});
   try{await route.fulfill({status:200,contentType:'application/json',body:JSON.stringify({ok:true,answer:'가짜 성공 응답입니다.'})});}catch(_){}
  });
  await p.locator('#askInput').fill('바울은 누구인가요?');
  await p.locator('#sendBtn').click();
  await p.locator('#chatThread .sm-pending').waitFor();
  await p.clock.fastForward(10050);
  await snap(p,'slow-390-glass');
  const pending=p.locator('#chatThread .sm-pending');
  assert.ok((await pending.innerText()).includes('조금 더 걸리고 있어요'),'10초 경과 안내');
  const cancel=p.locator('#chatThread .sm-pending button').filter({hasText:'취소'});
  assert.ok(await cancel.isVisible(),'취소 단추 표시');
  assert.ok((await cancel.boundingBox()).height>=44,'취소 단추 44px');
  await cancel.click();
  if(releaseSlow)releaseSlow();
  await p.waitForFunction(()=>!document.querySelector('#chatThread .sm-pending'),{timeout:10000});
  assert.equal(await p.locator('#sendBtn').isEnabled(),true,'취소 후 전송 가능');
  await p.unroute('**/api/storymemory-ai');
  await p.route('**/api/storymemory-ai',route=>route.fulfill({status:502,contentType:'application/json',body:JSON.stringify({ok:false,error:'http_502'})}));
  await p.locator('#askInput').fill('바울은 누구인가요?');
  await p.locator('#sendBtn').click();
  await p.waitForFunction(()=>!!document.querySelector('#chatThread .sm-ev-retry button'),{timeout:15000});
  await snap(p,'error-390-glass');
  const retry=p.locator('#chatThread .sm-ev-retry button').last();
  assert.equal(await retry.innerText(),'다시 묻기');
  assert.ok((await retry.boundingBox()).height>=44,'다시 묻기 44px');
  await p.unroute('**/api/storymemory-ai');
  await p.route('**/api/storymemory-ai',route=>route.fulfill({status:200,contentType:'application/json',body:JSON.stringify({ok:true,answer:'가짜 성공 응답입니다.'})}));
  await retry.click();
  await p.waitForFunction(()=>[...document.querySelectorAll('#chatThread .msg.ai .md-body')].some(n=>n.textContent.includes('가짜 성공 응답입니다.')),{timeout:15000});
  await snap(p,'retry-success-390-glass');
 }finally{if(releaseSlow)releaseSlow();await p.close();}
});
function sameLineForPhrase(root,needle){
 const text=root.textContent||'';const start=text.indexOf(needle);if(start<0)return false;
 const walker=document.createTreeWalker(root,NodeFilter.SHOW_TEXT);
 const units=[];let n;while((n=walker.nextNode())!==null){
   for(let i=0;i<n.textContent.length;i++)units.push({node:n,index:i});
 }
 if(start+needle.length>units.length)return false;
 let top=null;
 for(let i=start;i<start+needle.length;i++){
  const u=units[i],r=document.createRange();r.setStart(u.node,u.index);r.setEnd(u.node,u.index+1);
  const y=r.getBoundingClientRect().top;
  if(top===null)top=y;else if(Math.abs(top-y)>2)return false;
 }
 return true;
}
test('#9010 잔여: 기억 흐름 함/께, 메모/·AI 낱말 갈라짐 0',async()=>{
 for(const width of [390,1440]){
  const p=await open(width,'default');
  try{
   await p.evaluate(()=>{document.body.classList.add('memory-open');document.body.classList.remove('ai-open')});
   await p.waitForTimeout(280);
   await snap(p,'memory-'+width+'-default');
   const x=await p.locator('.memory-focus-empty>span').evaluate(el=>{
    function sameLineForPhrase(root,needle){
      const text=root.textContent||'',start=text.indexOf(needle);
      if(start<0)return false;
      const walker=document.createTreeWalker(root,NodeFilter.SHOW_TEXT),units=[];let n;
      while((n=walker.nextNode())!==null)for(let i=0;i<n.textContent.length;i++)units.push({node:n,index:i});
      if(start+needle.length>units.length)return false;
      let top=null;
      for(let i=start;i<start+needle.length;i++){
        const u=units[i],r=document.createRange();r.setStart(u.node,u.index);r.setEnd(u.node,u.index+1);
        const y=r.getBoundingClientRect().top;
        if(top===null)top=y;else if(Math.abs(top-y)>2)return false;
      }
      return true;
    }
    return {wordBreak:getComputedStyle(el).wordBreak,
      together:sameLineForPhrase(el,'함께'),dot:sameLineForPhrase(el,'메모·AI')};
   });
   assert.equal(x.wordBreak,'keep-all',width+' 낱말 단위 줄바꿈 '+JSON.stringify(x));
   assert.ok(x.together&&x.dot,width+' 낱말·가운뎃점 분리 '+JSON.stringify(x));
  }finally{await p.close();}
 }
});

test('#8797-7 인접 첫 안내 글도 어두운 테마에서 읽기 대비 4.5:1',async()=>{
 for(const width of [390,1440]){
  const p=await open(width,'dark');
  try{
   const r=await p.evaluate(()=>{
    const rail=document.querySelector('.ai-panel'),fallback=getComputedStyle(rail).backgroundColor;
    const selectors=['.companion-empty-state h3','.companion-empty-state p','.companion-empty-context #aiReadingContext'];
    return {fallback,items:selectors.map(s=>{const el=document.querySelector(s),css=getComputedStyle(el);return {selector:s,fg:css.color,size:parseFloat(css.fontSize),bg:getComputedStyle(el.parentElement).backgroundColor};})};
   });
   await snap(p,'first-'+width+'-dark');
   for(const item of r.items){
    assert.ok(contrast(item.fg,item.bg,r.fallback)>=4.5,width+' 첫 안내 대비 '+JSON.stringify({item,r}));
   }
  }finally{await p.close();}
 }
});

test('#9020 CTO-1 390 느림 말풍선 설명 위·취소 아래, 겹침 0',async()=>{
 const p=await open(390,'glass');
 let releaseSlow=null;
 try{
  await mockPacket(p);
  await p.clock.install();
  await p.route('**/api/storymemory-ai',async route=>{
   await new Promise(resolve=>{releaseSlow=resolve});
   try{await route.fulfill({status:200,contentType:'application/json',body:JSON.stringify({ok:true,answer:'시험 답변'})});}catch(_){}
  });
  await p.locator('#askInput').fill('바울은 누구인가요?');
  await p.locator('#sendBtn').click();
  await p.locator('#chatThread .sm-pending').waitFor();
  await p.clock.fastForward(10050);
  const x=await p.locator('#chatThread .sm-pending').evaluate(el=>{
   const label=el.querySelector('.sm-pending-actions>span:not(.sm-pending-actions)');
   const cancel=el.querySelector('.sm-pending-cancel');
   if(!label||!cancel)return null;
   const a=label.getBoundingClientRect(),b=cancel.getBoundingClientRect(),c=el.getBoundingClientRect();
   return {text:label.textContent.trim(),label:{top:a.top,bottom:a.bottom,left:a.left,right:a.right,scroll:label.scrollWidth,client:label.clientWidth},
     cancel:{top:b.top,bottom:b.bottom,left:b.left,right:b.right,width:b.width,height:b.height},
     bubble:{top:c.top,bottom:c.bottom,left:c.left,right:c.right}};
  });
  assert.ok(x&&x.text==='조금 더 걸리고 있어요','10초 이상 안내 누락 '+JSON.stringify(x));
  assert.ok(x.cancel.top>=x.label.bottom+4,'안내 위/취소 아래 두 줄이 아님 '+JSON.stringify(x));
  assert.ok(x.label.scroll<=x.label.client+1,'안내 글자 잘림 '+JSON.stringify(x));
  assert.ok(x.label.right<=x.bubble.right+1&&x.cancel.right<=x.bubble.right+1,'말풍선 밖 넘침 '+JSON.stringify(x));
  assert.ok(x.cancel.height>=44,'취소 단추 44px 미만 '+JSON.stringify(x));
  await snap(p,'cto-slow-390-glass');
  await p.locator('#chatThread .sm-pending button').filter({hasText:'취소'}).click();
  await p.waitForFunction(()=>!document.querySelector('#chatThread .sm-pending'),{timeout:10000});
 }finally{if(releaseSlow)releaseSlow();await p.close()}
});

test('#9020 CTO-2 390 첫 안내 추천 질문 칩 13px·대비 4.5:1 (5테마)',async()=>{
 for(const theme of ['default','light','sepia','glass','dark']){
  const p=await open(390,theme);
  try{
   const data=await p.evaluate(()=>{
    const rail=document.querySelector('.ai-panel'),parent=getComputedStyle(rail).backgroundColor;
    return {parent,questions:[...document.querySelectorAll('#companionEmptyState .quick button')].map(el=>{
      const s=getComputedStyle(el),r=el.getBoundingClientRect();
      return {text:el.textContent.trim(),size:parseFloat(s.fontSize),fg:s.color,bg:s.backgroundColor,opacity:s.opacity,width:r.width,height:r.height};
    })};
   });
   assert.ok(data.questions.length>=4,'추천 질문 칩 누락 '+theme);
   const base=theme==='dark'?'rgb(38,33,26)':'rgb(250,247,242)';
   for(const q of data.questions){
    assert.ok(q.size>=13,'추천 질문 글자 13px 미만 '+theme+' '+JSON.stringify(q));
    assert.ok(contrast(q.fg,q.bg,data.parent||base)>=4.5,'추천 질문 대비 4.5:1 미만 '+theme+' '+JSON.stringify(q));
   }
   await snap(p,'cto-first-390-'+theme);
  }finally{await p.close();}
 }
});
