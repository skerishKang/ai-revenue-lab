const {test,before,after}=require('node:test');
const assert=require('node:assert/strict');
const {chromium}=require('playwright');
const base=process.env.B61_BASE_URL;
let browser;
before(async()=>{
  assert.ok(['localhost','127.0.0.1'].includes(new URL(base).hostname),'기대값: 로컬 화면');
  browser=await chromium.launch({headless:true,executablePath:process.env.B61_CHROME_PATH});
});
after(async()=>browser?.close());
const screens=[[390,844],[820,1180],[768,1024],[1024,768],[1280,800],[1440,900]];
async function start(t){
  const p=await browser.newPage({locale:'ko-KR',reducedMotion:'reduce'});
  p.setDefaultTimeout(8000);
  t.after(()=>p.close());
  await p.goto(base);
  await p.evaluate(()=>window.BookAIReady);
  await p.waitForSelector('#libOverflow');
  return p;
}
async function check(p,labels,targets='button:not(*)'){
  const issues=await p.evaluate(([labels,targets])=>{
    const off=[];
    for(const e of document.querySelectorAll(`${labels},${targets}`)){
      const {width,height}=e.getBoundingClientRect();
      if(!width||!height)continue;
      const size=parseFloat(getComputedStyle(e).fontSize);
      if(e.matches(labels)&&size<12)off.push([e.id||e.className,size]);
      if(e.matches(targets)&&Math.min(width,height)<44)off.push([e.id||e.className,width,height]);
    }
    if(document.documentElement.scrollWidth>innerWidth)off.push('가로 넘침');
    return off;
  },[labels,targets]);
  assert.deepEqual(issues,[],'기대값: 12px 미만 글자·44px 미만 단추·가로 넘침 0');
}
async function overlaps(p,a,b){
  const [x,y]=await Promise.all([a,b].map(s=>p.locator(s).first().boundingBox()));
  assert.ok(x&&y&& (x.x+x.width<=y.x||y.x+y.width<=x.x||x.y+x.height<=y.y||y.y+y.height<=x.y),`기대값: ${a} / ${b} 겹침 0`);
}
async function reader(p){
  await p.evaluate(()=>{
    setReaderContext({kind:'bible',book:'성경',volume:'고린도전서',chapter:14,chapterCount:16});
    showScreen('reader');
  });
  await p.waitForSelector('#readerPageBody [data-source-locator*="1CO:14:"]');
}
test('서재 상태·표지·점', {timeout:45000},async t=>{
  const p=await start(t);
  await p.evaluate(()=>{
    selected=BOOKS.findIndex(b=>b.title==='아이네이스');
    renderLibrary();
    const dot=document.createElement('span');
    dot.className='bookai-account-dot';
    document.getElementById('libOverflow').before(dot);
  });
  for(const [width,height] of screens){
    await p.setViewportSize({width,height});
    await p.waitForTimeout(620);
    await check(p,'#libNote,#libProgressText,#openBook','#todayEntry,#libOverflow,#openBook,.marker,#nextBook,#prevBook');
    await overlaps(p,'#markers','#libraryReadingSummary');
    await overlaps(p,'#libNote','.shelf-plank');
    await overlaps(p,'#todayEntry','.bookai-account-dot');
    const fits=await p.locator('.book-rig.selected .cover-copy strong').evaluate(e=>e.scrollWidth<=e.clientWidth);
    assert.ok(fits,`기대값: ${width} 아이네이스 표지 잘림 0`);
  }
});
test('장 선택과 아래 단추', {timeout:35000},async t=>{
  const p=await start(t);
  await p.evaluate(()=>{showScreen('index');renderVolumes('new')});
  for(const [width,height] of screens){
    await p.setViewportSize({width,height});
    await p.waitForTimeout(450);
    await check(p,'.back-btn,#openChapter,#resume,.testament-tab','.chapter-dot,.chapter-nav button,.back-btn,.testament-tab,#resume');
    const box=await p.locator('#chapterCarousel').boundingBox();
    const row=await p.locator('.chapter-nav').boundingBox();
    assert.ok(row.y+row.height<=box.y+box.height,'기대값: 상자 안쪽 단추');
  }
});
test('계정 설명과 기억 패널', {timeout:25000},async t=>{
  const p=await start(t);
  await p.evaluate(()=>openAuthGate());
  await p.waitForSelector('#authGateSheet[aria-hidden=false]');
  await check(p,'.auth-gate-kicker,#authGateCopy,.auth-gate-foot,#authGateState b,#authGateState span');
  await p.evaluate(()=>closeAuthGate());
  await reader(p);
  await p.click('#memoryRailTab');
  await check(p,'.memory-scope-toggle button,.memory-rail .annotation-memory-entry small','.memory-scope-toggle button,#memorySearchClear,#memoryTrashOpen');
});
test('설정과 입력의 크기·테마 이름', {timeout:25000},async t=>{
  const p=await start(t);
  await reader(p);
  await p.evaluate(()=>document.querySelector('.srsg-btn').click());
  await p.waitForSelector('.srsg-sw button');
  assert.deepEqual(await p.locator('.srsg-sw button').allInnerTexts(),['기본','밝게','누런 종이','어둡게','유리'],'기대값: 테마 이름 5개');
  await check(p,'.srsg-desc,.srsg-opt-note,.srsg-sw button','.srsg-sw button');
  await p.click('.srsg-x');
  await p.click('#aiRailTab');
  await check(p,'#askInput','#sendBtn');
});
test('본문 크기·쪽 넘김·출처·검색', {timeout:35000},async t=>{
  const p=await start(t);
  await reader(p);
  for(const [width,height] of screens){
    await p.setViewportSize({width,height});
    await p.waitForTimeout(500);
    if(width===390){
      const size=await p.locator('#readerPageBody .verse').first().evaluate(e=>getComputedStyle(e).fontSize);
      assert.equal(size,'18px','기대값: 기본 18px');
      await overlaps(p,'#pageTurnNext','#mobileDock');
      await overlaps(p,'#pageTurnPrev','#mobileDock');
    }
    await check(p,'.sm-source-more,.sm-source-short,.vn','.sm-source-detail summary,#smalOverflowBtn,#pageTurnNext,#pageTurnPrev');
    assert.deepEqual(await p.locator('#bibleSearchInput').evaluate(e=>[e.spellcheck,e.type]),[false,'text'],'기대값: 맞춤법 끔·기본 지우기 없음');
  }
});
