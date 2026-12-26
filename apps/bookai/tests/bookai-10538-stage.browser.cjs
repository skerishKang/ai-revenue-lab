// #10538 마지막 1개: 기억을 누르면 책이 위로 밀림(.reader-stage 스크롤) 회귀 시험.
// 1440x900 · 390x844. 오늘 화면 → 전체 기억 보기 → 고린도전서 13:5 형광펜 누름 순서.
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
    return {quote,id:__smAnnotationLayerV1.list()[0].id};
  },kind);
  assert.ok(made.id,'기대값: 표시 1개 저장');
  // 이 장의 마지막으로 본 쪽을 2쪽(13:5는 1쪽)으로 둔다.
  await p.evaluate(()=>{readerPageIndex=1;renderReaderPage(0);saveReaderProgress();});
  await p.waitForTimeout(500);
  // 14장으로 이동한 뒤 종이 위치를 잰다. (이 값이 누르기 전 기준)
  await chapter(p,14);
  const baseline=await p.evaluate(()=>{
    const stage=document.querySelector('.reader-stage'),paper=document.querySelector('.paper-stack');
    const r=paper.getBoundingClientRect();
    return {stageTop:stage.scrollTop,stageLeft:stage.scrollLeft,paperTop:Math.round(r.top*100)/100,paperLeft:Math.round(r.left*100)/100,stageOverflow:getComputedStyle(stage).overflow};
  });
  assert.equal(baseline.stageTop,0,'기대값: 누르기 전 .reader-stage scrollTop 0');
  return {quote:made.quote,markId:made.id,baseline};
}

async function clickEntry(p,entry,quote,kind,label){
  if(entry==='global'){
    // 댓글 순서: 오늘 화면 → 전체 기억 보기 → 13:5 형광펜 누름
    await p.evaluate(()=>{showScreen('today');renderTodayHome();});
    await p.waitForTimeout(350);
    await p.evaluate(()=>document.getElementById('todayAllMemoryBtn').click());
    await p.waitForTimeout(500);
    const clicked=await p.evaluate(({quote,kind,label})=>{
      const rows=[...document.querySelectorAll('#globalMemoryOverview .global-context-preview button')];
      const row=rows.find(b=>/고린도전서 13:5/.test(b.innerText)&&(b.innerText.includes(label)||b.innerText.includes(quote)||(kind==='memo'&&b.innerText.includes('내 구절 메모'))));
      if(!row)return {ok:false,rows:rows.map(b=>b.innerText.replace(/\s+/g,' ').slice(0,80))};
      row.click();
      return {ok:true,text:row.innerText.replace(/\s+/g,' ').slice(0,100)};
    },{quote,kind,label});
    assert.ok(clicked.ok,`기대값: 전체 기억에 13:5 행이 보임 ${JSON.stringify(clicked.rows)}`);
  }else{
    await p.evaluate(()=>{showScreen('today');renderTodayHome();});
    await p.waitForTimeout(350);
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

async function readState(p,markId,width,height){
  return p.evaluate(({id,width,height})=>{
    const stage=document.querySelector('.reader-stage');
    const paper=document.querySelector('.paper-stack');
    const inner=document.querySelector('.paper-inner');
    const mark=document.querySelector(`#readerPageBody [data-smal-id="${id}"]`);
    const r=mark&&mark.getBoundingClientRect();
    const pr=paper.getBoundingClientRect();
    return {
      active:document.getElementById('reader')?.classList.contains('active')||false,
      mode:typeof readerViewMode!=='undefined'?readerViewMode:'',
      label:__smCurrentReaderLabel,idx:readerPageIndex,count:document.getElementById('readerPageCount')?.textContent||'',
      stageTop:stage?stage.scrollTop:null,stageLeft:stage?stage.scrollLeft:null,stageOverflow:stage?getComputedStyle(stage).overflow:null,
      paperTop:Math.round(pr.top*100)/100,paperLeft:Math.round(pr.left*100)/100,
      innerTop:inner?inner.scrollTop:null,innerLeft:inner?inner.scrollLeft:null,
      mark:!!mark,markRect:r?{x:Math.round(r.x),y:Math.round(r.y),right:Math.round(r.right),bottom:Math.round(r.bottom)}:null,
      inView:!!(r&&r.x>=0&&r.y>=0&&r.right<=width&&r.bottom<=height&&r.width>0&&r.height>0),
      pulse:!!document.querySelector('#readerPageBody .memory-target-pulse')
    };
  },{id:markId,width,height});
}

function assertNotPushed(state,baseline,where){
  assert.equal(state.stageTop,0,`기대값: ${where} .reader-stage scrollTop 0 (실제 ${state.stageTop})`);
  assert.equal(state.stageLeft,0,`기대값: ${where} .reader-stage scrollLeft 0 (실제 ${state.stageLeft})`);
  assert.ok(Math.abs(state.paperTop-baseline.paperTop)<=0.5,`기대값: ${where} .paper-stack top 누르기 전과 같음 (${baseline.paperTop} → ${state.paperTop})`);
  assert.ok(Math.abs(state.paperLeft-baseline.paperLeft)<=0.5,`기대값: ${where} .paper-stack left 누르기 전과 같음 (${baseline.paperLeft} → ${state.paperLeft})`);
  assert.equal(state.innerTop,0,`기대값: ${where} .paper-inner scrollTop 0 (실제 ${state.innerTop})`);
  assert.equal(state.innerLeft,0,`기대값: ${where} .paper-inner scrollLeft 0 (실제 ${state.innerLeft})`);
}

async function waitOpenedWithPulse(p,markId,width,height){
  const started=Date.now();
  let pulse=false,state=null;
  while(Date.now()-started<6000){
    state=await readState(p,markId,width,height);
    if(state.pulse)pulse=true;
    if(state.active&&state.label==='고린도전서 13장'&&state.idx===0&&/^페이지 1 \//.test(state.count)&&state.mark&&state.inView&&pulse)break;
    await p.waitForTimeout(25);
  }
  return {pulse,state};
}

for(const [width,height] of VIEWPORTS){
  for(const {kind,label} of KINDS){
    for(const [entry,entryLabel] of ENTRIES){
      test(`#10538-stage ${width} ${label} → ${entryLabel}: 책이 밀리지 않고(스크롤 0·종이 위치 유지) 표시가 화면 안`,{timeout:90000},async t=>{
        const p=await open(t,width,height);
        const {quote,markId,baseline}=await prepare(p,kind);
        await clickEntry(p,entry,quote,kind,label);
        const {pulse,state}=await waitOpenedWithPulse(p,markId,width,height);
        assert.equal(state.active,true,'기대값: 읽기 화면이 열림');
        assert.equal(state.label,'고린도전서 13장','기대값: 표시가 있는 장이 열림');
        assert.equal(state.idx,0,`기대값: 13:5가 있는 1쪽 (실제 ${state.count})`);
        assert.match(state.count,/^페이지 1 \//,'기대값: 1쪽 표시');
        assert.equal(state.stageOverflow,'clip','기대값: .reader-stage overflow clip');
        assertNotPushed(state,baseline,`${label}/${entryLabel}`);
        assert.equal(state.mark,true,'기대값: 13:5 표시가 렌더됨');
        assert.equal(state.inView,true,`기대값: 표시가 화면 안에 있음 ${JSON.stringify(state.markRect)}`);
        assert.equal(pulse,true,'기대값: 표시가 잠깐 강조됨');
        if(CAPTURE&&kind==='highlight'&&entry==='global'){
          fs.mkdirSync(CAPTURE,{recursive:true});
          await p.screenshot({path:path.join(CAPTURE,`highlight-after-click-${width}.png`),animations:'disabled'});
        }
        // 강조가 끝난 뒤에도 그대로여야 한다(스크롤이 남지 않음).
        await p.waitForTimeout(1400);
        const settled=await readState(p,markId,width,height);
        assertNotPushed(settled,baseline,`${label}/${entryLabel} 강조 뒤`);
        assert.equal(settled.pulse,false,'기대값: 강조 클래스가 끝나면 제거됨');
        assert.equal(settled.inView,true,'기대값: 강조 뒤에도 표시가 화면 안');
      });
    }
  }
}

for(const [width,height] of VIEWPORTS){
  test(`#10538-stage ${width} 이어 보기(flow)에서도 표시까지 스크롤되고 끝까지 읽힘`,{timeout:60000},async t=>{
    const p=await open(t,width,height);
    const {markId,baseline}=await prepare(p,'highlight');
    // 이어 보기로 바꾼 뒤 오늘 화면 → 전체 기억 보기 → 13:5 형광펜
    await p.evaluate(()=>{const b=document.querySelector('[data-reader-view="flow"]');if(b)b.click();else applyReaderViewMode('flow');});
    await p.waitForTimeout(500);
    assert.equal(await p.evaluate(()=>readerViewMode),'flow','기대값: 이어 보기 모드');
    await p.evaluate(()=>{showScreen('today');renderTodayHome();});
    await p.waitForTimeout(350);
    await p.evaluate(()=>document.getElementById('todayAllMemoryBtn').click());
    await p.waitForTimeout(500);
    const clicked=await p.evaluate(()=>{
      const rows=[...document.querySelectorAll('#globalMemoryOverview .global-context-preview button')];
      const row=rows.find(b=>/고린도전서 13:5/.test(b.innerText)&&/형광펜/.test(b.innerText));
      if(!row)return false;row.click();return true;
    });
    assert.equal(clicked,true,'기대값: 전체 기억에 13:5 형광펜 행');
    let pulse=false,state=null;
    const started=Date.now();
    while(Date.now()-started<6000){
      state=await readState(p,markId,width,height);
      if(state.pulse)pulse=true;
      if(state.active&&state.mode==='flow'&&state.label==='고린도전서 13장'&&state.mark&&state.inView&&state.innerTop>0&&pulse)break;
      await p.waitForTimeout(25);
    }
    assert.equal(state.active,true,'기대값: 읽기 화면이 열림');
    assert.equal(state.mode,'flow','기대값: 이어 보기 모드를 유지');
    assert.equal(state.label,'고린도전서 13장','기대값: 표시가 있는 장');
    assert.equal(state.stageTop,0,`기대값: 이어 보기 .reader-stage scrollTop 0 (실제 ${state.stageTop})`);
    assert.equal(state.stageLeft,0,'기대값: 이어 보기 .reader-stage scrollLeft 0');
    assert.ok(Math.abs(state.paperTop-baseline.paperTop)<=0.5,`기대값: 이어 보기 종이 위치 유지 (${baseline.paperTop} → ${state.paperTop})`);
    assert.ok(state.innerTop>0,`기대값: 이어 보기 스크롤 상자가 표시까지 내려감 (innerTop ${state.innerTop})`);
    assert.equal(state.mark,true,'기대값: 표시 렌더');
    assert.equal(state.inView,true,`기대값: 표시가 화면 안 ${JSON.stringify(state.markRect)}`);
    assert.equal(pulse,true,'기대값: 표시 강조');
    // 끝까지 읽기: 이어 보기 스크롤 상자를 맨 끝으로 내리면 마지막 절(13:13)이 화면 안에 보인다.
    const end=await p.evaluate(async()=>{
      const inner=document.querySelector('.paper-inner');
      inner.scrollTop=inner.scrollHeight;
      await new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)));
      const sects=[...document.querySelectorAll('#readerPageBody .reader-flow-section')];
      const last=sects[sects.length-1];
      const r=last?.getBoundingClientRect();
      const stage=document.querySelector('.reader-stage'),paper=document.querySelector('.paper-stack');
      return {sections:sects.length,lastText:last?last.innerText.replace(/\s+/g,' ').slice(-80):'',lastRect:r?{y:Math.round(r.y),bottom:Math.round(r.bottom)}:null,innerTop:inner.scrollTop,innerMax:inner.scrollHeight-inner.clientHeight,stageTop:stage.scrollTop,stageLeft:stage.scrollLeft,paperTop:Math.round(paper.getBoundingClientRect().top*100)/100,mode:typeof readerViewMode!=='undefined'?readerViewMode:'',vh:innerHeight};
    });
    assert.ok(end.sections>=1,'기대값: 이어 보기 구간이 있음');
    assert.equal(end.mode,'flow','기대값: 끝까지 읽는 동안 이어 보기 유지');
    assert.ok(Math.abs(end.innerTop-end.innerMax)<=1&&end.innerMax>0,`기대값: 이어 보기 맨 끝까지 스크롤됨 (${end.innerTop}/${end.innerMax})`);
    assert.ok(end.lastRect&&end.lastRect.y>=0&&end.lastRect.bottom<=height,`기대값: 마지막 절이 화면 안 ${JSON.stringify(end.lastRect)}`);
    assert.match(end.lastText,/사랑이라/,'기대값: 고린도전서 13:13 끝 절까지 읽힘');
    assert.equal(end.stageTop,0,`기대값: 끝까지 읽어도 .reader-stage scrollTop 0 (실제 ${end.stageTop})`);
    assert.equal(end.stageLeft,0,'기대값: 끝까지 읽어도 .reader-stage scrollLeft 0');
    assert.ok(Math.abs(end.paperTop-baseline.paperTop)<=0.5,`기대값: 끝까지 읽어도 종이 위치 유지 (${baseline.paperTop} → ${end.paperTop})`);
  });
}

for(const [width,height] of VIEWPORTS){
  test(`#10538-stage ${width} 다른 길(기억 메모·책갈피·구절 이동·본문 검색)도 책이 밀리지 않음`,{timeout:90000},async t=>{
    const p=await open(t,width,height);
    await chapter(p,13);
    await p.evaluate(()=>{
      const loc='bible:web:1CO:13:5';
      const el=document.querySelector(`#readerPageBody [data-source-locator="${loc}"]`);
      const quote=el.textContent.replace(/^\d+/,'').trim().slice(0,2);
      __smAnnotationStoreModuleV1.save([{kind:'highlight',locator:loc,start:0,end:quote.length,text:quote,color:'yellow'}]);
      __smAnnotationLayerV1.reload();
      const now=Date.now();
      __smAnnotations.length=0;
      __smAnnotations.push({id:'bookmark-stage',kind:'bookmark',type:'bookmark',locator:loc,canonicalLocator:loc,text:quote,context:'고린도전서 13장',page:0,createdAt:now,updatedAt:now});
      saveAnnotations();
      __smUserMemories.length=0;
      __smUserMemories.push({id:'note-stage',kind:'note',title:'내 메모',body:'13:5 메모 본문',quote,context:'고린도전서 13장',page:0,source:'고린도전서 13:5',createdAt:now,updatedAt:now});
      saveUserMemories();
    });
    await p.evaluate(()=>{readerPageIndex=1;renderReaderPage(0);saveReaderProgress();});
    await p.waitForTimeout(400);

    const baselineFor=async()=>{
      await chapter(p,14);
      return p.evaluate(()=>{
        const stage=document.querySelector('.reader-stage'),paper=document.querySelector('.paper-stack');
        const r=paper.getBoundingClientRect();
        return {stageTop:stage.scrollTop,stageLeft:stage.scrollLeft,paperTop:Math.round(r.top*100)/100,paperLeft:Math.round(r.left*100)/100};
      });
    };
    const waitTarget=async()=>{
      let last=null;
      for(let i=0;i<150;i++){
        last=await p.evaluate(({width,height})=>{
          const stage=document.querySelector('.reader-stage'),paper=document.querySelector('.paper-stack'),inner=document.querySelector('.paper-inner');
          const el=document.querySelector('#readerPageBody .memory-target-pulse,#readerPageBody .sm-ev-target');
          const r=el&&el.getBoundingClientRect(),pr=paper.getBoundingClientRect();
          return {label:__smCurrentReaderLabel,stageTop:stage.scrollTop,stageLeft:stage.scrollLeft,paperTop:Math.round(pr.top*100)/100,paperLeft:Math.round(pr.left*100)/100,innerTop:inner.scrollTop,innerLeft:inner.scrollLeft,target:!!el,rect:r?{x:Math.round(r.x),y:Math.round(r.y),right:Math.round(r.right),bottom:Math.round(r.bottom)}:null,inView:!!(r&&r.x>=0&&r.y>=0&&r.right<=width&&r.bottom<=height&&r.width>0&&r.height>0)};
        },{width,height});
        if(last.label==='고린도전서 13장'&&last.target&&last.inView)break;
        await p.waitForTimeout(30);
      }
      return last;
    };

    // 1) 기억 메모
    let base=await baselineFor();
    await p.evaluate(()=>jumpToUserMemory(__smUserMemories.find(m=>m.id==='note-stage')));
    let s=await waitTarget();
    assert.equal(s.label,'고린도전서 13장','기대값: 기억 메모가 13장을 엶');
    assertNotPushed(s,base,'기억 메모');
    assert.equal(s.inView,true,`기대값: 기억 메모 대상이 화면 안 ${JSON.stringify(s.rect)}`);

    // 2) 책갈피
    base=await baselineFor();
    await p.evaluate(()=>jumpToAnnotation(__smAnnotations.find(a=>a.id==='bookmark-stage')));
    s=await waitTarget();
    assert.equal(s.label,'고린도전서 13장','기대값: 책갈피가 13장을 엶');
    assertNotPushed(s,base,'책갈피');
    assert.equal(s.inView,true,`기대값: 책갈피 대상이 화면 안 ${JSON.stringify(s.rect)}`);

    // 3) 성경 구절로 이동
    base=await baselineFor();
    await p.evaluate(()=>window.__smV1823EvidenceUXV1.navigateLocator('bible:web:1CO:13:5'));
    s=await waitTarget();
    assert.equal(s.label,'고린도전서 13장','기대값: 구절 이동이 13장을 엶');
    assertNotPushed(s,base,'성경 구절로 이동');
    assert.equal(s.inView,true,`기대값: 구절 이동 대상이 화면 안 ${JSON.stringify(s.rect)}`);

    // 4) 본문 검색 결과
    base=await baselineFor();
    await p.evaluate(()=>{const d=document.getElementById('bibleSearchPanel');if(d)d.open=true;});
    await p.locator('#bibleSearchInput').fill('고린도전서 13:5');
    await p.evaluate(()=>document.getElementById('bibleSearchSubmit').click());
    await p.waitForSelector('#bibleSearchResults .bible-search-result',{timeout:8000});
    await p.waitForTimeout(150);
    await p.locator('#bibleSearchResults .bible-search-result').first().click();
    s=await waitTarget();
    assert.equal(s.label,'고린도전서 13장','기대값: 본문 검색 결과가 13장을 엶');
    assertNotPushed(s,base,'본문 검색 결과');
    assert.equal(s.inView,true,`기대값: 본문 검색 결과 대상이 화면 안 ${JSON.stringify(s.rect)}`);
    await p.waitForTimeout(1200);
    const after=await p.evaluate(()=>{
      const stage=document.querySelector('.reader-stage'),paper=document.querySelector('.paper-stack'),inner=document.querySelector('.paper-inner');
      const pr=paper.getBoundingClientRect();
      return {stageTop:stage.scrollTop,stageLeft:stage.scrollLeft,paperTop:Math.round(pr.top*100)/100,paperLeft:Math.round(pr.left*100)/100,innerTop:inner.scrollTop,innerLeft:inner.scrollLeft};
    });
    assertNotPushed(after,base,'본문 검색 결과 강조 뒤');
  });
}
