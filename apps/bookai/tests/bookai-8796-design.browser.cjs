const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const {chromium}=require(process.env.BOOKAI_PLAYWRIGHT||'playwright');
const BASE=process.env.BOOKAI_BASE_URL||'http://127.0.0.1:14507/';
const CHROME=process.env.BOOKAI_CHROME_PATH;
const SHOTS=process.env.BOOKAI_8796_CAPTURE_DIR||'';
let browser;
test.before(async()=>{browser=await chromium.launch({headless:true,...(CHROME?{executablePath:CHROME}:{})});});
test.after(async()=>{await browser?.close();});
async function screenshot(p,name){
 if(!SHOTS)return;
 fs.mkdirSync(SHOTS,{recursive:true});
 await p.waitForTimeout(420);
 await p.screenshot({path:path.join(SHOTS,name+'.png'),animations:'disabled'});
}
async function reader(width,theme='default'){
 const p=await browser.newPage({viewport:{width,height:width===390?844:900},reducedMotion:'reduce',deviceScaleFactor:1});
 await p.addInitScript(()=>{window.__smBibleSearchNoPrefetch=true;});
 await p.route('**/*',r=>{const h=new URL(r.request().url()).hostname;return ['127.0.0.1','localhost','fonts.googleapis.com','fonts.gstatic.com'].includes(h)?r.continue():r.abort();});
 await p.goto(BASE,{waitUntil:'domcontentloaded'});
 await p.locator('#library.active').waitFor({timeout:25000});
 await p.locator('#openBook').click();
 await p.locator('#index.active').waitFor({timeout:25000});
 await p.evaluate(()=>document.querySelector('[data-volume="고린도전서"]')?.click());
 await p.waitForTimeout(400);
 await p.evaluate(()=>document.querySelector('.chapter-dot[aria-label="고린도전서 3장"]')?.click());
 await p.waitForTimeout(250);
 for(let i=0;i<5;i++){
  if(await p.evaluate(()=>document.querySelector('.screen.active')?.id)==='reader')break;
  await p.evaluate(()=>document.getElementById('openChapter')?.click());
  await p.waitForTimeout(650);
 }
 await p.locator('#reader.active').waitFor({timeout:25000});
 await p.locator('#readerPageBody .sm-source-passage').first().waitFor({timeout:30000});
 await p.waitForFunction(()=>getComputedStyle(document.querySelector('#paper')).opacity==='1',{timeout:12000});
 if(theme!=='default')await p.evaluate(t=>{document.body.classList.remove('smr-theme-dark','smr-theme-light','smr-theme-glass','smr-theme-sepia');document.body.classList.add('smr-theme-'+t);},theme);
 await p.waitForTimeout(420);
 return p;
}
async function openMemory(p){
 await p.evaluate(()=>{document.body.classList.add('memory-open');document.body.classList.remove('ai-open');});
 await p.waitForTimeout(550);
 assert.equal(await p.evaluate(()=>document.body.classList.contains('memory-open')),true,'기억 시트 열림 상태');
}
function rgba(str){
 const a=(str.match(/[\d.]+/g)||[]).map(Number);
 return [a[0]||0,a[1]||0,a[2]||0,a.length>3?a[3]:1];
}
function luminance(c){return c.slice(0,3).map(v=>{v/=255;return v<=.04045?v/12.92:((v+.055)/1.055)**2.4;}).reduce((v,x,i)=>v+x*[.2126,.7152,.0722][i],0);}
function ratio(fg,bg,fallback){
 const back=rgba(fallback),b=rgba(bg),f=rgba(fg);
 const mixedB=b.map((x,i)=>i<3?x*b[3]+back[i]*(1-b[3]):1);
 const mixedF=f.map((x,i)=>i<3?x*f[3]+mixedB[i]*(1-f[3]):1);
 const a=luminance(mixedF),z=luminance(mixedB);
 return (Math.max(a,z)+.05)/(Math.min(a,z)+.05);
}
test('#8796-1 1440 기억 판 뒤 본문 글자 부분 가림 0',async()=>{
 const p=await reader(1440,'glass');
 try{
  await screenshot(p,'closed-1440-glass');
  await openMemory(p);
  const r=await p.evaluate(()=>{
   const a=document.querySelector('.memory-rail').getBoundingClientRect();
   const b=document.querySelector('#paper').getBoundingClientRect();
   return {railRight:a.right,paperLeft:b.left,paperRight:b.right,vw:innerWidth};
  });
  await screenshot(p,'open-1440-glass');
  assert.ok(r.paperLeft>=r.railRight-2,'기억 판이 본문 종이 일부만 가림 '+JSON.stringify(r));
  assert.ok(r.paperRight<=r.vw+2,'종이 화면 밖 잘림 '+JSON.stringify(r));
 }finally{await p.close();}
});
test('#8796-2 1440·820 닫기 × 옆 장식 L 0개',async()=>{
 for(const width of [1440,820]){
  const p=await reader(width);
  try{
   await openMemory(p);
   const x=await p.evaluate(()=>{
    const a=document.querySelector('.memory-rail>.rail-folio');
    return {text:a?.textContent.trim()||'',visible:!!a&&getComputedStyle(a).display!=='none'&&a.getBoundingClientRect().width>0&&a.getBoundingClientRect().height>0};
   });
   assert.ok(!x.visible||x.text!=='L',width+' 불필요한 L '+JSON.stringify(x));
  }finally{await p.close();}
 }
});
test('#8796-3 820 기억 판 전체 높이·내부 스크롤·본문 밀림 없음',async()=>{
 const p=await reader(820,'light');
 try{
  const before=await p.locator('.reader-stage').boundingBox();
  await screenshot(p,'closed-820-light');
  await openMemory(p);
  const x=await p.evaluate(()=>{
   const rail=document.querySelector('.memory-rail'),r=rail.getBoundingClientRect(),stage=document.querySelector('.reader-stage').getBoundingClientRect(),cs=getComputedStyle(rail),s=getComputedStyle(document.querySelector('.scrim'));
   return {rail:{top:r.top,bottom:r.bottom,height:r.height},stageX:stage.x,stageW:stage.width,viewport:{w:innerWidth,h:innerHeight},overflow:cs.overflowY,scrollHeight:rail.scrollHeight,clientHeight:rail.clientHeight,scrim:{opacity:s.opacity,pointer:s.pointerEvents,backdrop:s.backdropFilter}};
  });
  await screenshot(p,'open-820-light');
  await p.locator('.memory-rail').evaluate(el=>{el.scrollTop=el.scrollHeight;});
  assert.ok(await p.locator('.memory-rail').evaluate(el=>el.scrollTop)>0,'820 시트 안쪽 스크롤 실제 작동');
  await screenshot(p,'scroll-820-light');
  assert.ok(x.rail.top<=2&&x.rail.bottom>=x.viewport.h-2,'태블릿 시트 전체 높이 '+JSON.stringify(x));
  assert.ok(['auto','scroll'].includes(x.overflow)&&x.scrollHeight>x.clientHeight,'시트 안쪽 스크롤 '+JSON.stringify(x));
  assert.ok(Math.abs(x.stageX-before.x)<=2&&Math.abs(x.stageW-before.width)<=2,'열 때 뒤 본문이 밀림 '+JSON.stringify({before,x}));
  assert.ok(Number(x.scrim.opacity)>=.15&&x.scrim.pointer==='auto','태블릿 뒤 본문 가림막 '+JSON.stringify(x.scrim));
  assert.ok(/blur\(\d+(?:\.\d+)?px\)/.test(x.scrim.backdrop),'뒤 본문이 반쪽 글자로 보이지 않게 하는 흐림 '+JSON.stringify(x.scrim));
 }finally{await p.close();}
});
test('#8796-4 작은 글자와 대비: 390·1440, 5개 테마',async()=>{
 for(const width of [390,1440])for(const theme of ['default','light','sepia','glass','dark']){
  const p=await reader(width,theme);
  try{
   await openMemory(p);
   const v=await p.evaluate(()=>{
    const rail=document.querySelector('.memory-rail');
    function state(el,back){if(!el)return null;const s=getComputedStyle(el);return {text:el.textContent.trim(),size:parseFloat(s.fontSize),fg:s.color,bg:back||s.backgroundColor};}
    const chips=[...rail.querySelectorAll('.memory-filter-nav .pill')].filter(e=>e.getBoundingClientRect().width);
    const label=rail.querySelector('.memory-section-label');
    const noteLabels=[...rail.querySelectorAll('.annotation-stat span')];
    const counts=[...rail.querySelectorAll('.annotation-stat b')];
    const empties=[...rail.querySelectorAll('.annotation-empty,.memory-focus-empty span')];
    const title=rail.querySelector('.memory-focus-empty b');
    const input=rail.querySelector('#memorySearchInput');
    const inputStyle=getComputedStyle(input),hintStyle=getComputedStyle(input,'::placeholder');
    return {chips:chips.map(e=>state(e)),label:state(label),noteLabels:noteLabels.map(e=>state(e)),counts:counts.map(e=>state(e,getComputedStyle(rail).backgroundColor)),
      empties:empties.map(e=>state(e,getComputedStyle(rail).backgroundColor)),focusTitle:state(title,getComputedStyle(rail).backgroundColor),
      input:{size:parseFloat(inputStyle.fontSize),fg:hintStyle.color,bg:getComputedStyle(input.parentElement).backgroundColor}};
   });
   await screenshot(p,'open-'+width+'-'+theme);
   const fallback=theme==='dark'?'rgb(38,33,26)':'rgb(250,247,242)';
   for(const [name,items,min] of [['분류',v.chips,13],['이름표',[v.label,...v.noteLabels],12],['빈 안내',v.empties,13],['기억 흐름 제목',[v.focusTitle],12],['표시 수치',v.counts,13],['검색 안내',[v.input],13]]){
    assert.ok(items.length>0,width+'/'+theme+' '+name+' 항목 없음');
    for(const item of items){
     assert.ok(item.size>=min,width+'/'+theme+' '+name+' 글자 '+JSON.stringify(item));
     assert.ok(ratio(item.fg,item.bg,fallback)>=4.5,width+'/'+theme+' '+name+' 대비 '+ratio(item.fg,item.bg,fallback).toFixed(2)+' '+JSON.stringify(item));
    }
   }
  }finally{await p.close();}
 }
});
test('#8796-5 기억 목록 장식 TIMELINE 표 제거',async()=>{
 const css=fs.readFileSync(path.join(__dirname,'../public/styles/storymemory-memory-v29-v298.css'),'utf8');
 assert.ok(!/content\s*:\s*["']TIMELINE["']/i.test(css),'기억 목록의 TIMELINE 장식 정의 잔존');
 const p=await reader(1440);
 try{
  await openMemory(p);
  const value=await p.evaluate(()=>{
   let el=document.querySelector('.memory-rail .system-memory');
   if(!el){el=document.createElement('div');el.className='system-memory';document.querySelector('.memory-rail').append(el);}
   return getComputedStyle(el,'::after').content;
  });
  assert.ok(!/TIMELINE/i.test(value),'장식 글자 노출 '+value);
 }finally{await p.close();}
});
test('#8796-6 기억 흐름 설명 확정 문구·재설정 뒤도 동일',async()=>{
 const p=await reader(390);
 try{
  await openMemory(p);
  const expected='인물·장소를 누르면 언제 나왔는지와 내 메모·AI 질문을 함께 봅니다.';
  assert.equal(await p.locator('#memoryFocus .memory-focus-empty span').innerText(),expected);
  await p.evaluate(()=>renderMemoryFocus(null));
  assert.equal(await p.locator('#memoryFocus .memory-focus-empty span').innerText(),expected);
 }finally{await p.close();}
});
test('#8796-7 390·820·1440 기억 카드 전체 선택·◇ 단추 44px 이상',async()=>{
 for(const width of [390,820,1440]){
  const p=await reader(width);
  try{
   await openMemory(p);
   const x=await p.evaluate(()=>{
    const item=[...document.querySelectorAll('.memory-rail .system-memory')].find(el=>getComputedStyle(el).display!=='none');
    if(!item)return null;
    const pin=item.querySelector('.memory-pin-btn'),first=item.querySelector('.memory-provenance-chip'),last=item.querySelector('.memory-distance-chip');
    return {rowHeight:item.getBoundingClientRect().height,role:item.getAttribute('role'),pin:pin?.getBoundingClientRect().toJSON(),chips:!!first&&!!last};
   });
   assert.ok(x&&x.chips,'검증할 현재 장 기억 카드 없음 '+width+' '+JSON.stringify(x));
   assert.ok(x.rowHeight>=44&&x.role==='button','기억 칩 줄 전체 선택 영역 '+width+' '+JSON.stringify(x));
   assert.ok(x.pin.width>=44&&x.pin.height>=44,'◇ 단추 터치 영역 '+width+' '+JSON.stringify(x));
   const pin=p.locator('.memory-rail .system-memory:visible .memory-pin-btn').first();
   const was=await pin.getAttribute('aria-pressed');
   await pin.click();
   assert.notEqual(await pin.getAttribute('aria-pressed'),was,width+' ◇ 단추를 누르면 고정 상태가 달라져야 함');
  }finally{await p.close();}
 }
});

test('#8796-8 인접 820 AI 시트·닫기 단추 정상',async()=>{
 const p=await reader(820,'dark');
 try{
  await p.evaluate(()=>{document.body.classList.add('ai-open');document.body.classList.remove('memory-open')});
  await p.waitForTimeout(420);
  const x=await p.evaluate(()=>{
   const el=document.querySelector('#reader .ai-panel'),r=el.getBoundingClientRect(),a=getComputedStyle(el);
   return {visible:a.display!=='none',top:r.top,bottom:r.bottom,width:r.width,vh:innerHeight,overflow:a.overflowY};
  });
  assert.ok(x.visible&&x.top<=2&&x.bottom>=x.vh-2&&x.width>=300,'태블릿 AI 판 인접 레이아웃 '+JSON.stringify(x));
  await screenshot(p,'ai-open-820-dark');
  await p.evaluate(()=>document.querySelector('#reader .ai-panel [data-close-sheet]')?.click());
  assert.equal(await p.evaluate(()=>document.body.classList.contains('ai-open')),false,'AI 판 닫기');
 }finally{await p.close();}
});
