// #10572 이어 보기로 읽던 자리가 새로 열어도 유지되는지, 저장 위치가 0으로 덮이지 않는지 확인한다.
// 1440x900 · 390x844. 실제 페이지 다시 불러오기와 실제 버튼 클릭을 사용한다.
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
  p.setDefaultTimeout(20000);
  let delayContent=false;
  const delayedRequests=[];
  await context.addInitScript(()=>{
    let real=null;
    window.__smWriteLog=[];
    Object.defineProperty(window,'BookAIStorage',{configurable:true,get(){return real},set(v){
      real={get length(){return v.length},key:i=>v.key(i),getItem:k=>v.getItem(k),
        setItem(k,val){
          const key=String(k);
          if(key.startsWith('storymemory.readerResume.')||key.startsWith('storymemory.readerProgress.')){
            try{window.__smWriteLog.push({key:decodeURIComponent(key),before:v.getItem(key),after:String(val)});}catch(_){}
          }
          return v.setItem(k,val);
        },
        removeItem:k=>v.removeItem(k),clear:()=>v.clear()};
    }});
  });
  await p.route('**/*',async route=>{
    const req=route.request();
    const u=new URL(req.url());
    if(u.origin!==new URL(base).origin)return route.abort();
    if(/\/content\/.*\.json$/i.test(u.pathname)&&(/1CO/i.test(u.pathname)||/aeneid|book/i.test(u.pathname))){
      if(delayContent){
        const entry={path:u.pathname,done:false};
        delayedRequests.push(entry);
        await new Promise(r=>setTimeout(r,3000));
        entry.done=true;
      }
    }
    return route.continue();
  });
  const helper={
    p,context,
    setDelay(v){delayContent=!!v;},
    pendingDelayed(){return delayedRequests.some(x=>!x.done);},
    async resetWrites(){await p.evaluate(()=>{window.__smWriteLog=[];});}
  };
  await p.goto(base,{waitUntil:'domcontentloaded'});
  await p.waitForFunction(()=>window.BookAIReady,{timeout:30000});
  await p.evaluate(()=>window.BookAIReady);
  await p.waitForTimeout(350);
  return helper;
}

async function readyAfterReload(h){
  const p=h.p;
  await p.waitForFunction(()=>window.BookAIReady,{timeout:30000});
  await p.evaluate(()=>window.BookAIReady);
  await p.waitForTimeout(350);
}

async function waitNode(predicate,timeout=6000){
  const start=Date.now();
  while(Date.now()-start<timeout){
    if(await predicate())return true;
    await new Promise(r=>setTimeout(r,100));
  }
  return predicate();
}

async function loadContent(p,kind){
  if(kind==='bible'){
    await p.evaluate(()=>{
      setReaderContext({kind:'bible',book:'성경',volume:'고린도전서',chapter:13,chapterCount:16});
      showScreen('reader');
    });
    await p.waitForSelector('#readerPageBody [data-source-locator*="1CO:13:"]');
    await p.waitForFunction(()=>{
      const s=typeof __smDynamicReaderState!=='undefined'?__smDynamicReaderState:null;
      return !!(s&&s.mode==='static'&&Array.isArray(s.pagePassages)&&s.pagePassages.some(g=>(g||[]).some(x=>String(x.canonicalLocator||x.sourceRef?.id||x.id||'').includes('1CO:13:'))));
    },{timeout:30000});
  }else{
    await p.evaluate(()=>{setReaderContext({kind:'book',book:'아이네이스',unitOrdinal:1});showScreen('reader');});
    await p.waitForFunction(()=>{
      const s=typeof __smDynamicReaderState!=='undefined'?__smDynamicReaderState:null;
      return !!(s&&(s.mode==='static'||s.mode==='remote')&&Array.isArray(s.passages)&&s.passages.length>0);
    },{timeout:30000});
    await p.waitForSelector('#readerPageBody .verse');
  }
  await p.waitForTimeout(400);
}

async function readFlowAt(p,kind,ratio){
  await loadContent(p,kind);
  await p.evaluate(()=>applyReaderViewMode('flow'));
  await p.waitForFunction(()=>readerViewMode==='flow'&&document.querySelectorAll('#readerPageBody .reader-flow-section').length>0,{timeout:20000});
  await p.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(()=>r()))));
  await p.waitForFunction(()=>/흐름 · \d+%/.test(document.getElementById('readerPageCount')?.textContent||''),{timeout:15000});
  await p.waitForTimeout(150);
  await p.evaluate(ratio=>{
    const inner=document.querySelector('.paper-inner');
    const max=Math.max(1,inner.scrollHeight-inner.clientHeight);
    inner.scrollTop=max*ratio;
    inner.dispatchEvent(new Event('scroll'));
  },ratio);
  await p.waitForTimeout(350);
  await p.evaluate(()=>saveReaderProgress());
  await p.waitForTimeout(350);
  await leaveReaderByLibraryButton(p);
  await p.waitForTimeout(400);
}

async function leaveReaderByLibraryButton(p){
  await p.waitForFunction(()=>document.getElementById('reader')?.classList.contains('active'),{timeout:15000});
  await p.waitForFunction(()=>!!document.getElementById('readerLibrary'),{timeout:10000});
  await p.$eval('#readerLibrary',el=>el.click());
  await p.waitForFunction(()=>document.getElementById('library')?.classList.contains('active'),{timeout:15000});
}

async function readRecord(p,kind){
  return p.evaluate(kind=>{
    const content=storyMemoryResolveContent(kind==='bible'?'성경':'아이네이스');
    const r=storyMemoryInferResumeRecord(content);
    if(!r)return null;
    return {mode:r.mode,scrollRatio:Number(r.scrollRatio),canonicalLocator:r.canonicalLocator||r.locator||'',page:r.page,unitPageCount:r.unitPageCount,contentId:r.contentId};
  },kind);
}

function assertRecordSaved(rec,kind,ratio,label){
  assert.ok(rec,`기대값: ${label} 저장 기록 있음`);
  assert.equal(rec.mode,'flow',`기대값: ${label} 이어 보기 기록`);
  assert.ok(Math.abs(rec.scrollRatio-ratio)<=0.02,`기대값: ${label} 저장 비율 ${ratio} 유지 (실제 ${rec.scrollRatio})`);
  assert.equal(rec.canonicalLocator.startsWith(kind==='bible'?'bible:web:1CO:13:':'aeneid:'),true,`기대값: ${label} 저장 위치 있음 (${rec.canonicalLocator})`);
}

function assertRecordSame(actual,expected,label){
  assert.ok(actual,`기대값: ${label} 기록 있음`);
  assert.equal(actual.mode,expected.mode,`기대값: ${label} 보기 방식 그대로`);
  assert.ok(Math.abs(actual.scrollRatio-expected.scrollRatio)<=0.02,`기대값: ${label} 비율 그대로 (${expected.scrollRatio} → ${actual.scrollRatio})`);
  assert.equal(actual.canonicalLocator,expected.canonicalLocator,`기대값: ${label} canonicalLocator 그대로`);
}

async function selectBookInLibrary(p,title){
  await p.waitForFunction(()=>document.getElementById('library')?.classList.contains('active'),{timeout:15000});
  await p.evaluate(title=>{
    const idx=BOOKS.findIndex(b=>b.title===title);
    const markers=[...document.querySelectorAll('#markers .marker')];
    if(idx>=0&&markers[idx])markers[idx].click();
  },title);
  await p.waitForTimeout(350);
}

async function waitFlowRestored(p,kind){
  await p.waitForFunction(kind=>{
    const reader=document.getElementById('reader');
    const state=typeof __smDynamicReaderState!=='undefined'?__smDynamicReaderState:null;
    const sections=document.querySelectorAll('#readerPageBody .reader-flow-section').length;
    return !!(reader&&reader.classList.contains('active')&&readerViewMode==='flow'&&
      !__smFlowResumePending&&state&&(state.mode==='static'||state.mode==='remote')&&sections>0);
  },kind,{timeout:20000});
  await p.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(()=>r()))));
  await p.waitForTimeout(250);
}

async function openFromLibraryByButton(h,title,kind){
  const p=h.p;
  await selectBookInLibrary(p,title);
  {
    const btn=await p.$eval('#openBook',el=>({text:(el.textContent||'').trim()}));
    assert.match(btn.text,/계속 읽기/,`기대값: 서재 '계속 읽기' 버튼 (${btn.text})`);
  }
  await p.$eval('#openBook',el=>el.click());
  await waitFlowRestored(p,kind);
}

async function openFromTodayByButton(h,title,kind){
  const p=h.p;
  await p.$eval('#todayEntry',el=>el.click());
  await p.waitForFunction(()=>document.getElementById('today')?.classList.contains('active'),{timeout:15000});
  await p.waitForTimeout(350);
  {
    const btn=await p.$eval('#todayContinueBtn',el=>(el.textContent||'').trim());
    assert.match(btn.text,/이어 읽기|이어 보기/,`기대값: 오늘 화면 이어 읽기 버튼 (${btn.text})`);
  }
  await p.$eval('#todayContinueBtn',el=>el.click());
  await waitFlowRestored(p,kind);
}

async function readerState(p){
  return p.evaluate(()=>{
    const inner=document.querySelector('.paper-inner');
    const max=Math.max(1,inner.scrollHeight-inner.clientHeight);
    return {screen:document.querySelector('.screen.active')?.id||'',mode:readerViewMode,page:readerPageIndex,top:inner.scrollTop,max,ratio:inner.scrollTop/max,count:(document.getElementById('readerPageCount')?.textContent||'').trim()};
  });
}

async function flowWrites(p){
  return p.evaluate(()=>window.__smWriteLog.map(x=>{
    let before=null,after=null;
    try{before=JSON.parse(x.before||'null')}catch(_){}
    try{after=JSON.parse(x.after||'null')}catch(_){}
    return {key:x.key,before,after};
  }));
}

function zeroFlowWrites(writes){
  return writes.filter(w=>{
    const r=w.after||{};
    return r.mode==='flow'&&Number.isFinite(Number(r.scrollRatio))&&Math.abs(Number(r.scrollRatio))<0.001;
  });
}

async function capturePage(p,filename){
  if(!CAPTURE)return;
  fs.mkdirSync(CAPTURE,{recursive:true});
  await p.screenshot({path:path.join(CAPTURE,filename),animations:'disabled'});
}

for(const [width,height] of [[1440,900],[390,844]]){
  test(`#10572 ${width} 이어 보기 다시 열기 복원: 40·100% 성경·다른 책 · 계속 읽기·오늘 화면`,{timeout:600000},async t=>{
    let capturedContinue=false,capturedToday=false;
    for(const kind of ['bible','aeneid']){
      const title=kind==='bible'?'성경':'아이네이스';
      for(const ratio of [0.4,1]){
        for(const entry of ['library','today']){
          const h=await open(t,width,height);
          const p=h.p;
          await readFlowAt(p,kind,ratio);
          const saved=await readRecord(p,kind);
          assertRecordSaved(saved,kind,ratio,`${width} ${kind} ${ratio} 초기`);
          await p.reload({waitUntil:'domcontentloaded'});
          await readyAfterReload(h);
          const afterReload=await readRecord(p,kind);
          assertRecordSame(afterReload,saved,`${width} ${kind} ${ratio} 새로 열기 직후`);
          if(entry==='library'){
            await openFromLibraryByButton(h,title,kind);
          }else{
            await p.$eval('#todayEntry',el=>el.click());
            await p.waitForFunction(()=>document.getElementById('today')?.classList.contains('active'),{timeout:15000});
            await p.waitForTimeout(400);
            if(kind==='bible'){
              const cards=await p.evaluate(()=>[...document.querySelectorAll('#todayThreadList .sm-activity-card')].map(el=>el.innerText.replace(/\s+/g,' ').trim()));
              const verse=String(saved.canonicalLocator).split(':').pop();
              const readingCard=cards.find(c=>c.includes('고린도전서 13장'));
              assert.ok(readingCard,`기대값: 오늘 활동 카드 있음 (${JSON.stringify(cards)})`);
              assert.ok(readingCard.includes(`${verse}절`),`기대값: 활동 카드 절 표시 (${readingCard})`);
              assert.equal(readingCard.includes(`13 · ${verse}`),false,`기대값: 활동 카드 '13 · ${verse}' 없음 (${readingCard})`);
              if(!capturedToday){
                const card=await p.$('.sm-activity-card');
                if(card)await card.evaluate(el=>el.scrollIntoView({block:'center'}));
                await p.waitForTimeout(200);
                await capturePage(p,`10572-today-activity-card-${width}.png`);
                capturedToday=true;
              }
            }
            const btn=await p.$eval('#todayContinueBtn',el=>(el.textContent||'').trim());
            assert.match(btn,/이어 읽기|이어 보기/,`기대값: 오늘 화면 이어 읽기 버튼 (${btn})`);
            await p.$eval('#todayContinueBtn',el=>el.click());
            await waitFlowRestored(p,kind);
          }
          const state=await readerState(p);
          assert.equal(state.screen,'reader',`기대값: ${width} ${kind} ${ratio} ${entry} 읽기 화면`);
          assert.equal(state.mode,'flow',`기대값: ${width} ${kind} ${ratio} ${entry} 이어 보기 유지`);
          assert.ok(Math.abs(state.ratio-ratio)<=0.02,`기대값: ${width} ${kind} ${ratio} ${entry} 저장 자리 열림 (${state.ratio})`);
          assert.ok(state.top>0,`기대값: ${width} ${kind} ${ratio} ${entry} 맨 위 아님`);
          const opened=await readRecord(p,kind);
          assertRecordSame(opened,saved,`${width} ${kind} ${ratio} ${entry} 연 뒤`);
          if(kind==='bible'&&ratio===1&&entry==='library'&&!capturedContinue){
            await capturePage(p,`10572-continue-after-reload-${width}.png`);
            capturedContinue=true;
          }
        }
      }
    }
  });

  test(`#10572 ${width} 본문 3초 지연 중 0 저장 없음 · 자리 옮기기 전 서재로 나가도 기록 유지`,{timeout:240000},async t=>{
    for(const mode of ['delay','early-library']){
      const h=await open(t,width,height);
      const p=h.p;
      await readFlowAt(p,'bible',1);
      const saved=await readRecord(p,'bible');
      assertRecordSaved(saved,'bible',1,`${width} ${mode} 초기`);
      h.setDelay(true);
      await h.resetWrites();
      await p.reload({waitUntil:'domcontentloaded'});
      await readyAfterReload(h);
      const afterReload=await readRecord(p,'bible');
      assertRecordSame(afterReload,saved,`${width} ${mode} 새로 열기 직후`);
      await h.resetWrites();
      await selectBookInLibrary(p,'성경');
      const btn=await p.$eval('#openBook',el=>(el.textContent||'').trim());
      assert.match(btn,/계속 읽기/,`기대값: ${width} ${mode} 서재 계속 읽기 버튼 (${btn})`);
      await p.$eval('#openBook',el=>el.click());
      await p.waitForFunction(()=>document.getElementById('reader')?.classList.contains('active'),{timeout:15000});
      await p.waitForTimeout(mode==='delay'?900:250);
      if(mode==='delay'){
        assert.equal(h.pendingDelayed(),true,`기대값: ${width} 3초 지연 본문 응답 대기 중`);
        const pendingRecord=await readRecord(p,'bible');
        assertRecordSame(pendingRecord,saved,`${width} 지연 대기 중`);
        const pendingWrites=await flowWrites(p);
        assert.equal(zeroFlowWrites(pendingWrites).length,0,`기대값: ${width} 지연 대기 중 0 저장 없음 ${JSON.stringify(zeroFlowWrites(pendingWrites))}`);
        assert.equal(pendingWrites.every(w=>w.after&&w.after.mode==='flow'&&Math.abs(Number(w.after.scrollRatio)-1)<=0.02&&String(w.after.canonicalLocator||'')===saved.canonicalLocator),true,`기대값: ${width} 지연 대기 중 저장 위치 유지 ${JSON.stringify(pendingWrites.map(w=>w.after))}`);
        await waitFlowRestored(p,'bible');
        await p.waitForTimeout(250);
        const state=await readerState(p);
        assert.ok(Math.abs(state.ratio-1)<=0.02,`기대값: ${width} 지연 뒤 100% 자리 열림 (${state.ratio})`);
        assertRecordSame(await readRecord(p,'bible'),saved,`${width} 지연 뒤`);
      }else{
        await p.waitForFunction(()=>!!document.getElementById('readerLibrary'),{timeout:10000});
        const pendingWritesBefore=await flowWrites(p);
        assert.equal(zeroFlowWrites(pendingWritesBefore).length,0,`기대값: ${width} 서재 이동 전 0 저장 없음`);
        await p.$eval('#readerLibrary',el=>el.click());
        await p.waitForFunction(()=>document.getElementById('library')?.classList.contains('active'),{timeout:15000});
        await p.waitForTimeout(500);
        assertRecordSame(await readRecord(p,'bible'),saved,`${width} 자리 옮기기 전 서재 이동 직후`);
        await p.waitForFunction(()=>!__smFlowResumePending,{timeout:20000});
        await waitNode(()=>!h.pendingDelayed(),6000);
        await p.waitForTimeout(700);
        assert.equal(h.pendingDelayed(),false,`기대값: ${width} 지연 본문 응답 완료`);
        const state=await readerState(p);
        assert.equal(state.screen,'library',`기대값: ${width} 서재에 머무름`);
        assertRecordSame(await readRecord(p,'bible'),saved,`${width} 지연 본문 도착 뒤에도`);
        const writes=await flowWrites(p);
        assert.equal(zeroFlowWrites(writes).length,0,`기대값: ${width} 서재 이동 뒤 0 저장 없음 ${JSON.stringify(zeroFlowWrites(writes))}`);
      }
    }
  });

  test(`#10572 ${width} 쪽 보기는 새로 열어도 읽던 쪽이 열림`,{timeout:240000},async t=>{
    for(const kind of ['bible','aeneid']){
      const title=kind==='bible'?'성경':'아이네이스';
      const h=await open(t,width,height);
      const p=h.p;
      await loadContent(p,kind);
      await p.waitForFunction(()=>window.__smReaderSimplificationV2&&window.__smReaderSimplificationV2.fontsReady&&window.__smReaderSimplificationV2.fontsReady(),{timeout:15000});
      await p.waitForTimeout(400);
      await p.evaluate(()=>applyReaderViewMode('page'));
      await p.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(()=>r()))));
      await p.waitForTimeout(250);
      const saved=await p.evaluate(kind=>{
        const want=kind==='bible'?1:Math.min(2,READER_PAGES.length-1);
        readerPageIndex=want;
        renderReaderPage(0);
        saveReaderProgress();
        return {page:readerPageIndex,count:READER_PAGES.length};
      },kind);
      await p.waitForTimeout(300);
      const rec=await readRecord(p,kind);
      assert.ok(rec,`기대값: ${width} ${kind} 쪽 보기 기록 있음`);
      assert.equal(rec.mode,'page',`기대값: ${width} ${kind} 쪽 보기 기록`);
      assert.equal(Number(rec.page),saved.page,`기대값: ${width} ${kind} 저장한 쪽 ${saved.page} (실제 ${rec.page})`);
      assert.ok(rec.canonicalLocator,`기대값: ${width} ${kind} 쪽 위치 저장`);
      await leaveReaderByLibraryButton(p);
      await p.reload({waitUntil:'domcontentloaded'});
      await readyAfterReload(h);
      assertRecordSame(await readRecord(p,kind),rec,`${width} ${kind} 쪽 보기 새로 열기 직후`);
      await selectBookInLibrary(p,title);
      await p.$eval('#openBook',el=>el.click());
      await p.waitForFunction(()=>{
        const reader=document.getElementById('reader');
        const state=typeof __smDynamicReaderState!=='undefined'?__smDynamicReaderState:null;
        return !!(reader&&reader.classList.contains('active')&&readerViewMode==='page'&&state&&(state.mode==='static'||state.mode==='remote'));
      },{timeout:20000});
      await p.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(()=>r()))));
      await p.waitForTimeout(500);
      const state=await readerState(p);
      assert.equal(state.mode,'page',`기대값: ${width} ${kind} 쪽 보기 유지`);
      assert.equal(state.page,saved.page,`기대값: ${width} ${kind} 읽던 쪽 ${saved.page} 열림 (실제 ${state.page})`);
      assert.ok(state.count.includes(`페이지 ${saved.page+1} /`),`기대값: ${width} ${kind} 쪽 표시 (${state.count})`);
      const after=await readRecord(p,kind);
      assertRecordSame(after,rec,`${width} ${kind} 쪽 보기 연 뒤`);
    }
  });
}
