// #10538-1: 기억(형광펜·밑줄·구절 메모)을 누르면 그 구절이 있는 쪽이 열리고 잠깐 강조된다.
// 1440x900 · 390x844, 전체 기억 · 오늘 화면 두 길 모두.
const {test,before,after}=require('node:test');
const assert=require('node:assert/strict');
const {chromium}=require(process.env.BOOKAI_PLAYWRIGHT||'playwright');
const fs=require('node:fs');
const path=require('node:path');
const base=process.env.B61_BASE_URL;
const CAPTURE=process.env.B61_CAPTURE_DIR||'';
let browser;

before(async()=>{
  assert.ok(['localhost','127.0.0.1'].includes(new URL(base).hostname),'기대값: 로컬 시험');
  browser=await chromium.launch({headless:true,executablePath:process.env.B61_CHROME_PATH});
});
after(async()=>browser?.close());

async function open(t,width,height){
  const context=await browser.newContext({viewport:{width,height},locale:'ko-KR',reducedMotion:'reduce'});
  t.after(()=>context.close());
  const p=await context.newPage();
  p.setDefaultTimeout(12000);
  await p.route('**/*',route=>new URL(route.request().url()).origin===new URL(base).origin?route.continue():route.abort());
  await p.goto(base,{waitUntil:'domcontentloaded'});
  await p.waitForFunction(()=>window.BookAIReady,{timeout:30000});
  await p.evaluate(()=>window.BookAIReady);
  return p;
}

async function chapter(p,ch){
  await p.evaluate(chapter=>{
    setReaderContext({kind:'bible',book:'성경',volume:'고린도전서',chapter,chapterCount:16});
    showScreen('reader');
    applyReaderViewMode('page');
  },ch);
  await p.waitForSelector(`#readerPageBody [data-source-locator*="1CO:${ch}:"]`);
  await p.waitForFunction(chapter=>{
    const s=typeof __smDynamicReaderState!=='undefined'?__smDynamicReaderState:null;
    return !!(s&&Array.isArray(s.pagePassages)&&s.pagePassages.some(g=>(g||[]).some(x=>String(x.canonicalLocator||x.sourceRef?.id||x.id||'').includes('1CO:'+chapter+':'))));
  },ch,{timeout:15000});
  await p.waitForTimeout(700);
}

const KINDS=[
  {kind:'highlight',label:'형광펜'},
  {kind:'underline',label:'밑줄'},
  {kind:'memo',label:'구절 메모'}
];
const VIEWPORTS=[[1440,900],[390,844]];
const ENTRIES=[['global','전체 기억'],['today','오늘 화면']];

async function prepare(p,kind){
  await chapter(p,13);
  const made=await p.evaluate(kind=>{
    const loc='bible:web:1CO:13:5';
    const el=document.querySelector(`#readerPageBody [data-source-locator="${loc}"]`);
    if(!el)throw Error('13:5 본문 요소를 찾지 못했다');
    const quote=el.textContent.replace(/^\d+/,'').trim().slice(0,4);
    const item={kind,locator:loc,start:0,end:quote.length,text:quote};
    if(kind==='highlight')item.color='yellow';
    if(kind==='memo')item.note='내 구절 메모';
    __smAnnotationStoreModuleV1.save([item]);
    __smAnnotationLayerV1.reload();
    return {quote,items:__smAnnotationLayerV1.list().map(x=>({id:x.id,kind:x.kind,text:x.text}))};
  },kind);
  assert.equal(made.items.length,1,`기대값: 표시 1개 저장 (${kind})`);
  const markId=made.items[0].id;

  // 이 장에서 마지막으로 본 쪽은 2쪽으로 둔다(13:5는 1쪽에 있음).
  await p.evaluate(()=>{
    readerPageIndex=1;
    renderReaderPage(0);
    saveReaderProgress();
  });
  await p.waitForTimeout(500);
  const last=await p.evaluate(()=>({idx:readerPageIndex,label:__smCurrentReaderLabel,count:document.getElementById('readerPageCount').textContent}));
  assert.equal(last.label,'고린도전서 13장',`기대값: 마지막으로 본 장 (${kind})`);
  assert.equal(last.idx,1,`기대값: 마지막으로 본 쪽은 2쪽 (${kind})`);
  assert.match(last.count,new RegExp(`^페이지 2 / \\d+$`),`기대값: 2쪽 표시 (${kind})`);
  return {quote:made.quote,markId};
}

async function clickEntry(p,entry,quote,kind){
  if(entry==='global'){
    await p.evaluate(()=>{
      document.body.classList.add('memory-open');
      applyMemoryScope('global');
      __smGlobalView='readings';
      renderGlobalMemoryOverview();
    });
    await p.waitForTimeout(300);
    const clicked=await p.evaluate(quote=>{
      const rows=[...document.querySelectorAll('#globalMemoryOverview .global-context-preview button')];
      const row=rows.find(b=>/고린도전서 13:5/.test(b.innerText)&&b.innerText.replace(/\s+/g,' ').includes(quote));
      if(!row)return {ok:false,rows:rows.map(b=>b.innerText.replace(/\s+/g,' ').slice(0,80))};
      row.click();
      return {ok:true,text:row.innerText.replace(/\s+/g,' ').slice(0,100)};
    },quote);
    assert.ok(clicked.ok,`기대값: 전체 기억에 13:5 행이 보임 ${JSON.stringify(clicked.rows)}`);
  }else{
    await p.evaluate(()=>{showScreen('today');renderTodayHome();});
    await p.waitForTimeout(300);
    const clicked=await p.evaluate(({quote,kind})=>{
      const rows=[...document.querySelectorAll('#today .today-memory-row')];
      const needle=kind==='memo'?'내 구절 메모':quote;
      const row=rows.find(b=>b.innerText.replace(/\s+/g,' ').includes(needle));
      if(!row)return {ok:false,rows:rows.map(b=>b.innerText.replace(/\s+/g,' ').slice(0,80))};
      row.click();
      return {ok:true,text:row.innerText.replace(/\s+/g,' ').slice(0,100)};
    },{quote,kind});
    assert.ok(clicked.ok,`기대값: 오늘 화면에 기억 행이 보임 ${JSON.stringify(clicked.rows)}`);
  }
}

async function waitOpenedWithPulse(p,markId,width,height){
  const started=Date.now();
  let pulse=false,markRect=null,state=null;
  while(Date.now()-started<6000){
    state=await p.evaluate(id=>{
      const mark=document.querySelector(`#readerPageBody [data-smal-id="${id}"]`);
      const r=mark&&mark.getBoundingClientRect();
      return {
        readerActive:document.getElementById('reader')?.classList.contains('active')||false,
        label:__smCurrentReaderLabel,
        idx:readerPageIndex,
        count:document.getElementById('readerPageCount')?.textContent||'',
        mark:!!mark,
        pulse:!!document.querySelector('#readerPageBody .memory-target-pulse'),
        rect:r?{x:r.x,y:r.y,right:r.right,bottom:r.bottom,w:r.width,h:r.height}:null,
        vw:window.innerWidth,vh:window.innerHeight
      };
    },markId);
    if(state.pulse)pulse=true;
    if(state.mark&&state.rect)markRect=state.rect;
    const inView=markRect&&markRect.x>=0&&markRect.y>=0&&markRect.right<=width&&markRect.bottom<=height&&markRect.w>0&&markRect.h>0;
    if(state.readerActive&&state.label==='고린도전서 13장'&&state.idx===0&&/^페이지 1 \//.test(state.count)&&state.mark&&inView&&pulse)break;
    await p.waitForTimeout(25);
  }
  return {pulse,markRect,state};
}

for(const [width,height] of VIEWPORTS){
  for(const {kind,label} of KINDS){
    for(const [entry,entryLabel] of ENTRIES){
      test(`#10538-1 ${width} ${label} → ${entryLabel}: 13장 2쪽을 봤어도 13:5가 있는 1쪽을 열고 강조`,{timeout:90000},async t=>{
        const p=await open(t,width,height);
        const {quote,markId}=await prepare(p,kind);
        await clickEntry(p,entry,quote,kind);
        const result=await waitOpenedWithPulse(p,markId,width,height);
        assert.equal(result.state.readerActive,true,'기대값: 읽기 화면이 열림');
        assert.equal(result.state.label,'고린도전서 13장','기대값: 표시가 있는 장이 열림');
        assert.equal(result.state.idx,0,`기대값: 13:5가 있는 1쪽 (실제 ${result.state.count})`);
        assert.match(result.state.count,/^페이지 1 \//,'기대값: 1쪽 표시');
        assert.equal(result.state.mark,true,'기대값: 13:5 표시가 렌더됨');
        assert.ok(result.markRect&&result.markRect.x>=0&&result.markRect.y>=0&&result.markRect.right<=width&&result.markRect.bottom<=height,`기대값: 표시가 화면 안에 있음 ${JSON.stringify(result.markRect)}`);
        assert.equal(result.pulse,true,'기대값: 표시가 잠깐 강조됨');
        if(CAPTURE&&kind==='highlight'&&entry==='global'){
          fs.mkdirSync(CAPTURE,{recursive:true});
          await p.screenshot({path:path.join(CAPTURE,`opened-${width}.png`),animations:'disabled'});
        }
      });
    }
  }
}

test('#10538-1 오늘 화면 활동 카드로도 13:5가 있는 1쪽을 열고 강조',{timeout:60000},async t=>{
  const p=await open(t,1440,900);
  const {quote,markId}=await prepare(p,'highlight');
  await p.evaluate(()=>{showScreen('today');renderTodayHome();});
  await p.waitForTimeout(300);
  const clicked=await p.evaluate(()=>{
    const cards=[...document.querySelectorAll('#today .sm-activity-card')];
    const card=cards.find(b=>/고린도전서 13장/.test(b.innerText)&&/형광펜|ANNOTATION|표시/.test(b.innerText));
    if(!card)return {ok:false,cards:cards.map(b=>b.innerText.replace(/\s+/g,' ').slice(0,90))};
    card.click();
    return {ok:true,text:card.innerText.replace(/\s+/g,' ').slice(0,120)};
  });
  assert.ok(clicked.ok,`기대값: 오늘 활동 카드에 13:5 표시 ${JSON.stringify(clicked.cards)}`);
  const result=await waitOpenedWithPulse(p,markId,1440,900);
  assert.equal(result.state.label,'고린도전서 13장','기대값: 표시가 있는 장');
  assert.equal(result.state.idx,0,'기대값: 1쪽');
  assert.equal(result.state.mark,true,'기대값: 표시 렌더');
  assert.equal(result.pulse,true,'기대값: 강조');
  assert.ok(result.markRect&&result.markRect.x>=0&&result.markRect.y>=0&&result.markRect.right<=1440&&result.markRect.bottom<=900,`기대값: 화면 안 ${JSON.stringify(result.markRect)}`);
});
