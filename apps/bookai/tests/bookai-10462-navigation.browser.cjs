const {test}=require('node:test');
const assert=require('node:assert/strict');
const {chromium}=require('playwright');
const base=process.env.B61_BASE_URL;

async function page(t,width,height){
  assert.ok(['localhost','127.0.0.1'].includes(new URL(base).hostname),'기대값: 로컬에서만 실행');
  const b=await chromium.launch({headless:true,executablePath:process.env.B61_CHROME_PATH});
  t.after(()=>b.close());
  const p=await b.newPage({viewport:{width,height},locale:'ko-KR'});
  p.setDefaultTimeout(8000);
  await p.goto(base);
  await p.evaluate(()=>window.BookAIReady);
  return p;
}

test('기록 없는 서재, 추천과 장 번호 선택', {timeout:30000}, async t=>{
  const p=await page(t,1440,900);
  assert.equal(await p.innerText('#libProgressText'),'읽기 전','기대값: 읽기 전');
  await p.evaluate(()=>showScreen('today'));
  assert.equal(await p.innerText('#todayContinueTitle'),'고린도전서 1장','기대값: 첫 장');
  assert.match(await p.innerText('#todayThreadList'),/아직 읽은 기록이 없습니다/,'기대값: 기록 0개 안내');
  await p.evaluate(()=>showScreen('index'));
  await p.click('#chapterNumberPick');
  await p.click('.sm7573-grid-cell:nth-child(14)');
  await p.waitForSelector('#reader.active [data-source-locator*="1CO:14:"]');
  await p.evaluate(()=>{saveReaderProgress();showScreen('index')});
  assert.equal(await p.evaluate(()=>selectedChapter),14,'기대값: 14장 가운데');
  assert.match(await p.innerText('#openChapter'),/14장/,'기대값: 14장 단추');
  const minutes=await p.evaluate(()=>[5,40].map(n=>storyMemoryRelativeReadTime(Date.now()-n*60000)));
  assert.deepEqual(minutes,['5분 전','40분 전'],'기대값: 분 단위 시간');
});

test('검색 초점, 닫기, 현재 장, 서재로 바로 이동', {timeout:45000}, async t=>{
  const p=await page(t,390,844);
  await p.evaluate(()=>{setReaderContext({kind:'bible',volume:'고린도전서',chapter:14,book:'성경'});showScreen('reader')});
  await p.waitForSelector('#reader.active [data-source-locator*="1CO:14:"]');
  for(const [width,height] of [[390,844],[768,1024],[1440,900]]){
    await p.setViewportSize({width,height});
    await p.waitForTimeout(450);
    if(width<=768)assert.match(await p.innerText('#v2ChapterChip'),/고린도전서 14장/,'기대값: 책과 장 함께 표시');
    await p.click('#bibleSearchPanel summary');
    await p.waitForSelector('#bibleSearchInput:focus');
    await p.keyboard.press('Escape');
    assert.equal(await p.locator('#bibleSearchPanel[open]').count(),0,'기대값: 검색만 닫힘');
    assert.equal(await p.locator('#reader.active').count(),1,'기대값: 읽기 유지');
  }
  await p.click('#readerLibrary');
  await p.waitForSelector('#library.active');
});

test('구절 메모와 표시를 중복 없이 집계', {timeout:25000}, async t=>{
  const p=await page(t,1440,900);
  await p.evaluate(()=>{setReaderContext({kind:'bible',volume:'고린도전서',chapter:14,book:'성경'});showScreen('reader')});
  await p.waitForSelector('#reader.active [data-source-locator*="1CO:14:"]');
  const result=await p.evaluate(()=>{
    const loc=document.querySelector('#readerPageBody [data-source-locator]').dataset.sourceLocator;
    __smAnnotationStoreModuleV1.save(['highlight','underline','memo'].map((kind,i)=>({kind,locator:loc,start:i,end:i+1,text:'본문',note:'내 기록'})));
    __smAnnotationLayerV1.reload();
    renderUserMemoryList();
    return [document.querySelectorAll('#userMemoryList .user-memory-entry').length,storyMemoryActivityTimelineStatus().counts.annotation];
  });
  assert.deepEqual(result,[1,3],'기대값: 내 메모 1개, 표시 3개');
});
