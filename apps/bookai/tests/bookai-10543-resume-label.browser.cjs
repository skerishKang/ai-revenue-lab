// #10543 이어 보기로 읽던 책의 위치 글자: 성경은 장 이름만, 다른 책은 '이어 보기 · N%'.
// 1440x900 · 390x844. 저장 값·위치 계산·완독 판정은 바꾸지 않고 화면 글자만 확인한다.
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
  p.setDefaultTimeout(15000);
  await p.route('**/*',route=>new URL(route.request().url()).origin===new URL(base).origin?route.continue():route.abort());
  await p.goto(base,{waitUntil:'domcontentloaded'});
  await p.waitForFunction(()=>window.BookAIReady,{timeout:30000});
  await p.evaluate(()=>window.BookAIReady);
  return p;
}

async function loadBible13(p){
  await p.evaluate(()=>{
    setReaderContext({kind:'bible',book:'성경',volume:'고린도전서',chapter:13,chapterCount:16});
    showScreen('reader');
  });
  await p.waitForSelector('#readerPageBody [data-source-locator*="1CO:13:"]');
  await p.waitForFunction(()=>{
    const s=typeof __smDynamicReaderState!=='undefined'?__smDynamicReaderState:null;
    return !!(s&&s.mode==='static'&&Array.isArray(s.pagePassages)&&s.pagePassages.some(g=>(g||[]).some(x=>String(x.canonicalLocator||x.sourceRef?.id||x.id||'').includes('1CO:13:'))));
  },{timeout:20000});
  await p.waitForTimeout(500);
}

async function loadBook(p,title){
  await p.evaluate(title=>{setReaderContext({kind:'book',book:title,unitOrdinal:1});showScreen('reader');},title);
  await p.waitForFunction(()=>{
    const s=typeof __smDynamicReaderState!=='undefined'?__smDynamicReaderState:null;
    return !!(s&&(s.mode==='static'||s.mode==='remote')&&Array.isArray(s.passages)&&s.passages.length>0);
  },{timeout:25000});
  await p.waitForSelector('#readerPageBody .verse');
  await p.waitForTimeout(500);
}

async function readFlowAt(p,ratio){
  await p.evaluate(()=>applyReaderViewMode('flow'));
  await p.waitForFunction(()=>readerViewMode==='flow'&&document.querySelectorAll('#readerPageBody .reader-flow-section').length>0);
  await p.waitForTimeout(450);
  const saved=await p.evaluate(ratio=>{
    const inner=document.querySelector('.paper-inner');
    const max=Math.max(1,inner.scrollHeight-inner.clientHeight);
    inner.scrollTop=max*ratio;
    inner.dispatchEvent(new Event('scroll'));
    return Math.max(0,Math.min(1,inner.scrollTop/max));
  },ratio);
  await p.waitForTimeout(350);
  await p.evaluate(()=>saveReaderProgress());
  await p.waitForTimeout(350);
  return saved;
}

async function readPageSecond(p){
  await p.evaluate(()=>applyReaderViewMode('page'));
  await p.waitForTimeout(500);
  await p.evaluate(()=>{readerPageIndex=1;renderReaderPage(0);saveReaderProgress();});
  await p.waitForTimeout(450);
}

async function showLibrary(p,title){
  await p.evaluate(title=>{
    selected=BOOKS.findIndex(b=>b.title===title);
    window.__smLastSelected=selected;
    showScreen('library');
    renderLibrary();
  },title);
  await p.waitForTimeout(800);
}

async function showToday(p){
  await p.evaluate(()=>{showScreen('today');renderTodayHome();});
  await p.waitForTimeout(800);
}

async function screenState(p,screen){
  return p.evaluate(screen=>{
    const root=document.getElementById(screen);
    const visible=el=>{const r=el.getBoundingClientRect();const s=getComputedStyle(el);return r.width>0&&r.height>0&&s.visibility!=='hidden'&&s.display!=='none'};
    const titles=[...root.querySelectorAll('[title]')].filter(visible).map(el=>String(el.title||''));
    if(root.title)titles.push(String(root.title));
    const bibleBadge=document.querySelector('.book-rig[data-motif="bible"] .book-reading-state');
    const aeneidBadge=document.querySelector('.book-rig[data-motif="aeneid"] .book-reading-state');
    const markers=[...document.querySelectorAll('#markers .marker')];
    return {
      text:root.innerText.replace(/\r/g,''),
      titles,
      openBookText:document.getElementById('openBook')?.textContent||'',
      openBookTitle:document.getElementById('openBook')?.title||'',
      libNote:document.getElementById('libNote')?.textContent||'',
      libProgress:document.getElementById('libProgressText')?.textContent||'',
      libProgressBar:document.getElementById('libProgressBar')?.style.width||'',
      bibleBadge:bibleBadge?{text:bibleBadge.innerText.replace(/\s+/g,' ').trim(),title:bibleBadge.title}:null,
      aeneidBadge:aeneidBadge?{text:aeneidBadge.innerText.replace(/\s+/g,' ').trim(),title:aeneidBadge.title}:null,
      bibleMarkerTitle:markers[BOOKS.findIndex(b=>b.title==='성경')]?.title||'',
      aeneidMarkerTitle:markers[BOOKS.findIndex(b=>b.title==='아이네이스')]?.title||'',
      todayTitle:document.getElementById('todayContinueTitle')?.textContent||'',
      todayMeta:document.getElementById('todayContinueMeta')?.textContent||'',
      todayNote:document.getElementById('todayContinueNote')?.textContent||'',
      todayProgress:document.getElementById('todayContinueProgressText')?.textContent||'',
      todayBtn:document.getElementById('todayContinueBtn')?.textContent||'',
      cards:[...document.querySelectorAll('#todayThreadList .sm-activity-card')].map(el=>el.innerText.replace(/\s+/g,' ').trim())
    };
  },screen);
}

const FORBIDDEN=/FLOW|CANONICAL PASSAGE|SEMANTIC POSITION/;
function assertScreenClean(state,label){
  assert.equal(FORBIDDEN.test(state.text),false,`기대값: ${label} 보이는 글자에 FLOW·영문 자리표시 0개`);
  for(const title of state.titles)assert.equal(FORBIDDEN.test(title),false,`기대값: ${label} title에 FLOW·영문 자리표시 0개 (${title})`);
  assert.equal(FORBIDDEN.test(state.openBookTitle),false,`기대값: ${label} 버튼 title에 FLOW·영문 자리표시 0개 (${state.openBookTitle})`);
  const lines=state.text.split('\n').map(line=>line.trim()).filter(Boolean);
  for(const line of lines){
    assert.equal(/(^|[^·])·$/.test(line),false,`기대값: ${label} 줄 끝에 남은 가운뎃점 없음 (${line})`);
    assert.equal(/·\s+·/.test(line),false,`기대값: ${label} 가운뎃점 두 번 없음 (${line})`);
  }
  for(const title of state.titles){
    assert.equal(/·\s+·/.test(title),false,`기대값: ${label} title 가운뎃점 두 번 없음 (${title})`);
    assert.equal(/(^|[^·])·$/.test(title),false,`기대값: ${label} title 끝에 남은 가운뎃점 없음 (${title})`);
  }
}

function assertNoPercent(state,label){
  assert.equal(state.text.includes('%'),false,`기대값: ${label} 보이는 글자에 % 0개`);
  for(const title of state.titles)assert.equal(title.includes('%'),false,`기대값: ${label} title에 % 0개 (${title})`);
  assert.equal((state.openBookTitle||'').includes('%'),false,`기대값: ${label} 버튼 title에 % 0개`);
}

async function openFromLibrary(p){
  await p.evaluate(()=>document.getElementById('openBook').click());
  await p.waitForFunction(()=>document.getElementById('reader')?.classList.contains('active')&&readerViewMode==='flow',{timeout:15000});
  await p.waitForTimeout(900);
  return p.evaluate(()=>{
    const inner=document.querySelector('.paper-inner');
    const max=Math.max(1,inner.scrollHeight-inner.clientHeight);
    return {active:document.getElementById('reader')?.classList.contains('active')||false,mode:readerViewMode,label:__smCurrentReaderLabel,scrollTop:inner.scrollTop,max,ratio:inner.scrollTop/max,count:document.getElementById('readerPageCount')?.textContent||''};
  });
}

for(const [width,height] of [[1440,900],[390,844]]){
  test(`#10543 ${width} 이어 보기 성경: 읽던 위치는 장 이름만, 서재·오늘 글자와 title에 FLOW·영문 자리표시·% 0개`,{timeout:90000},async t=>{
    const p=await open(t,width,height);
    await loadBible13(p);
    const saved=await readFlowAt(p,0.32);
    const pct=Math.round(saved*100);
    assert.equal(pct,32,`기대값: 저장한 이어 보기 비율 32% (실제 ${pct}%)`);
    await showLibrary(p,'성경');
    const lib=await screenState(p,'library');
    assert.equal(lib.libNote,'읽던 위치 · 고린도전서 13장',`기대값: 성경 읽던 위치는 장 이름까지 (${lib.libNote})`);
    assertScreenClean(lib,'서재');
    assertNoPercent(lib,'서재');
    assert.equal(lib.libProgress,'읽는 중',`기대값: 성경 진도 줄은 상태만 (${lib.libProgress})`);
    assert.equal(lib.bibleBadge.text,'읽는 중',`기대값: 성경 상태표는 읽는 중만 (${lib.bibleBadge.text})`);
    assert.equal(lib.bibleBadge.title,'고린도전서 13장 · 방금 전',`기대값: 성경 상태표 title (${lib.bibleBadge.title})`);
    assert.equal(lib.bibleMarkerTitle,'성경 · 읽는 중 · 방금 전',`기대값: 성경 책장 점 title (${lib.bibleMarkerTitle})`);
    assert.equal(lib.openBookText,'계속 읽기',`기대값: 계속 읽기 버튼 (${lib.openBookText})`);
    if(CAPTURE){
      fs.mkdirSync(CAPTURE,{recursive:true});
      await p.screenshot({path:path.join(CAPTURE,`bookai-10543-flow-bible-library-${width}.png`),animations:'disabled'});
    }
    await showToday(p);
    const today=await screenState(p,'today');
    assert.equal(today.todayTitle,'고린도전서 13장',`기대값: 오늘 화면 이어 읽기 제목 (${today.todayTitle})`);
    assert.equal(today.todayProgress,'고린도전서 13장',`기대값: 오늘 화면 진행 글자 (${today.todayProgress})`);
    assert.equal(today.todayMeta,'최근 읽은 곳 · 정확한 원문 위치 저장',`기대값: 오늘 화면 안내 (${today.todayMeta})`);
    assert.equal(today.cards.length,1,`기대값: 최근 읽기 활동 1개 (${today.cards.length})`);
    assert.ok(today.cards[0].includes('고린도전서 13장'),`기대값: 오늘 활동 카드에 장 이름 ${today.cards[0]}`);
    assertScreenClean(today,'오늘');
    assertNoPercent(today,'오늘');
    // '계속 읽기'를 누르면 이어 보기 그대로 읽던 자리가 열린다.
    await showLibrary(p,'성경');
    const opened=await openFromLibrary(p);
    assert.equal(opened.active,true,'기대값: 읽기 화면이 열림');
    assert.equal(opened.mode,'flow',`기대값: 이어 보기 그대로 열림 (${opened.mode})`);
    assert.equal(opened.label,'고린도전서 13장',`기대값: 고린도전서 13장 (${opened.label})`);
    assert.ok(opened.scrollTop>0,'기대값: 읽던 자리로 내려감');
    assert.ok(Math.abs(opened.ratio-saved)<=0.03,`기대값: 저장한 이어 보기 자리 복원 (${saved} → ${opened.ratio})`);
    assert.match(opened.count,/^흐름 · 32%$/,'기대값: 읽기 화면 흐름 표시');
    // 저장된 값은 그대로
    const stored=await p.evaluate(()=>{
      const rec=storyMemoryResumeForBook(BOOKS.find(b=>b.title==='성경')).record;
      return {mode:rec.mode,ratio:rec.scrollRatio,contentId:rec.contentId,bibleVolume:rec.bibleVolume,bibleChapter:rec.bibleChapter,authoritative:rec.authoritative};
    });
    assert.equal(stored.mode,'flow','기대값: 저장된 보기 방식 유지');
    assert.equal(stored.contentId,'bible:1cor','기대값: 저장된 책 ID 유지');
    assert.equal(stored.bibleVolume,'고린도전서','기대값: 저장된 권 유지');
    assert.equal(stored.bibleChapter,13,'기대값: 저장된 장 유지');
    assert.equal(stored.authoritative,true,'기대값: 저장된 권위 기록 유지');
    assert.ok(Math.abs(Number(stored.ratio)-saved)<0.001,'기대값: 저장된 비율 유지');
  });

  test(`#10543 ${width} 이어 보기 다른 책: '이어 보기 · N%' 표시, FLOW·영문 자리표시 0개`,{timeout:100000},async t=>{
    const p=await open(t,width,height);
    await loadBible13(p);
    await readFlowAt(p,0.32);
    await loadBook(p,'아이네이스');
    const savedOther=await readFlowAt(p,0.32);
    const pctOther=Math.round(savedOther*100);
    assert.equal(pctOther,32,`기대값: 다른 책 저장 비율 32% (실제 ${pctOther}%)`);
    await showLibrary(p,'아이네이스');
    const lib=await screenState(p,'library');
    assert.equal(lib.libNote,`읽던 위치 · 1권 · 이어 보기 · ${pctOther}%`,`기대값: 다른 책 읽던 위치 문구 (${lib.libNote})`);
    assert.equal(lib.aeneidBadge.title,`1권 · 이어 보기 · ${pctOther}% · 방금 전`,`기대값: 다른 책 상태표 title (${lib.aeneidBadge.title})`);
    assert.match(lib.libProgress,/^정확한 위치 · 문단 \d{3} · 방금 전$/,'기대값: 다른 책 진도 줄의 정확한 위치 문구 유지');
    assert.ok(lib.libNote.includes(`이어 보기 · ${pctOther}%`),'기대값: 이어 보기 · N% 표시');
    assert.equal(lib.libNote.includes('FLOW'),false,'기대값: FLOW 없음');
    assertScreenClean(lib,'서재');
    if(CAPTURE){
      fs.mkdirSync(CAPTURE,{recursive:true});
      await p.screenshot({path:path.join(CAPTURE,`bookai-10543-flow-other-library-${width}.png`),animations:'disabled'});
    }
    await showToday(p);
    const today=await screenState(p,'today');
    assert.equal(today.todayTitle,'아이네이스 · 1권',`기대값: 오늘 화면 이어 읽기 제목 (${today.todayTitle})`);
    assert.equal(today.todayProgress,`1권 · 이어 보기 · ${pctOther}%`,`기대값: 오늘 화면 진행 글자 (${today.todayProgress})`);
    assert.equal(today.todayMeta,'최근 읽은 곳 · 정확한 원문 위치 저장',`기대값: 오늘 화면 안내 (${today.todayMeta})`);
    const otherCard=today.cards.find(card=>card.includes('아이네이스'));
    assert.ok(otherCard,`기대값: 오늘 활동 카드에 아이네이스 ${JSON.stringify(today.cards)}`);
    assert.ok(otherCard.includes(`이어 보기 · ${pctOther}%`),`기대값: 다른 책 활동 카드에 이어 보기 · N% (${otherCard})`);
    const bibleCard=today.cards.find(card=>card.includes('고린도전서 13장'));
    assert.ok(bibleCard,`기대값: 오늘 활동 카드에 고린도전서 13장 ${JSON.stringify(today.cards)}`);
    assert.equal(bibleCard.includes('%'),false,`기대값: 성경 활동 카드에 % 0개 (${bibleCard})`);
    assertScreenClean(today,'오늘');
    // '계속 읽기'를 누르면 이어 보기 그대로 읽던 자리가 열린다.
    await showLibrary(p,'아이네이스');
    const opened=await openFromLibrary(p);
    assert.equal(opened.active,true,'기대값: 읽기 화면이 열림');
    assert.equal(opened.mode,'flow',`기대값: 이어 보기 그대로 열림 (${opened.mode})`);
    assert.equal(opened.label,'아이네이스',`기대값: 아이네이스 (${opened.label})`);
    assert.ok(opened.scrollTop>0,'기대값: 읽던 자리로 내려감');
    assert.ok(Math.abs(opened.ratio-savedOther)<=0.06,`기대값: 저장한 이어 보기 자리 근처 복원 (${savedOther} → ${opened.ratio})`);
    assert.match(opened.count,/^흐름 · \d+%$/,'기대값: 읽기 화면 흐름 표시');
  });

  test(`#10543 ${width} 쪽 보기로 읽던 책의 글자는 그대로`,{timeout:100000},async t=>{
    const p=await open(t,width,height);
    await loadBible13(p);
    await readPageSecond(p);
    const bible=await p.evaluate(()=>{
      const content=storyMemoryResolveContent('성경');
      const rec=storyMemoryResumeForBook(BOOKS.find(b=>b.title==='성경')).record;
      return {mode:rec.mode,page:Number(rec.page)+1,count:Number(rec.unitPageCount),position:storyMemoryResumePositionLabel(content,rec),percent:storyMemoryResumePercent(content,rec)};
    });
    assert.equal(bible.mode,'page','기대값: 성경 쪽 보기 기록');
    assert.equal(bible.page,2,'기대값: 성경 쪽 보기 2쪽');
    assert.ok(bible.count>=2,`기대값: 성경 쪽 수 (${bible.count})`);
    assert.equal(bible.position,`페이지 2 / ${bible.count}`,`기대값: 쪽 보기 위치 함수 문구 그대로 (${bible.position})`);
    await showLibrary(p,'성경');
    const lib=await screenState(p,'library');
    assert.equal(lib.libNote,`읽던 위치 · 고린도전서 13장 · 2/${bible.count}쪽`,`기대값: 쪽 보기 성경 읽던 위치 문구 그대로 (${lib.libNote})`);
    assert.equal(lib.libProgress,'읽는 중',`기대값: 쪽 보기 성경 진도 줄 그대로 (${lib.libProgress})`);
    assert.equal(lib.bibleBadge.text,'읽는 중',`기대값: 쪽 보기 성경 상태표 그대로 (${lib.bibleBadge.text})`);
    assert.equal(lib.bibleBadge.title,`고린도전서 13장 · 페이지 2 / ${bible.count} · 방금 전`,`기대값: 쪽 보기 성경 상태표 title 그대로 (${lib.bibleBadge.title})`);
    assert.equal(lib.text.includes('이어 보기'),false,'기대값: 쪽 보기 서재에 이어 보기 없음');
    assertScreenClean(lib,'서재(쪽 보기)');
    await showToday(p);
    const bibleToday=await screenState(p,'today');
    assert.equal(bibleToday.todayTitle,'고린도전서 13장',`기대값: 쪽 보기 오늘 제목 그대로 (${bibleToday.todayTitle})`);
    assert.equal(bibleToday.todayProgress,`고린도전서 13장 · 페이지 2 / ${bible.count}`,`기대값: 쪽 보기 오늘 진행 글자 그대로 (${bibleToday.todayProgress})`);
    assert.ok(bibleToday.cards.some(card=>new RegExp(`고린도전서 13장 · 페이지 2 / ${bible.count} · \\d+절`).test(card)),`기대값: 쪽 보기 성경 활동 카드 그대로 ${JSON.stringify(bibleToday.cards)}`);
    assertScreenClean(bibleToday,'오늘(쪽 보기)');

    await loadBook(p,'아이네이스');
    await readPageSecond(p);
    const other=await p.evaluate(()=>{
      const rec=storyMemoryResumeForBook(BOOKS.find(b=>b.title==='아이네이스')).record;
      return {mode:rec.mode,page:Number(rec.page)+1,count:Number(rec.unitPageCount)};
    });
    assert.equal(other.mode,'page','기대값: 다른 책 쪽 보기 기록');
    assert.equal(other.page,2,'기대값: 다른 책 쪽 보기 2쪽');
    await showLibrary(p,'아이네이스');
    const otherLib=await screenState(p,'library');
    assert.equal(otherLib.libNote,`읽던 위치 · 1권 · 2/${other.count}쪽`,`기대값: 쪽 보기 다른 책 읽던 위치 문구 그대로 (${otherLib.libNote})`);
    assert.match(otherLib.libProgress,/^정확한 위치 · 문단 \d{3} · 방금 전$/,'기대값: 쪽 보기 다른 책 진도 줄 그대로');
    assert.equal(otherLib.aeneidBadge.title,`1권 · 페이지 2 / ${other.count} · 방금 전`,`기대값: 쪽 보기 다른 책 상태표 title 그대로 (${otherLib.aeneidBadge.title})`);
    assert.equal(otherLib.text.includes('이어 보기'),false,'기대값: 쪽 보기 다른 책 서재에 이어 보기 없음');
    assertScreenClean(otherLib,'서재(쪽 보기 다른 책)');
    await showToday(p);
    const otherToday=await screenState(p,'today');
    assert.equal(otherToday.todayTitle,'아이네이스 · 1권',`기대값: 쪽 보기 다른 책 오늘 제목 그대로 (${otherToday.todayTitle})`);
    assert.equal(otherToday.todayProgress,`1권 · 페이지 2 / ${other.count}`,`기대값: 쪽 보기 다른 책 오늘 진행 글자 그대로 (${otherToday.todayProgress})`);
    assert.ok(otherToday.cards.some(card=>card.includes(`1권 · 페이지 2 / ${other.count} · 문단`)),`기대값: 쪽 보기 다른 책 활동 카드 그대로 ${JSON.stringify(otherToday.cards)}`);
    assertScreenClean(otherToday,'오늘(쪽 보기 다른 책)');
  });

  for(const placeholder of ['SEMANTIC POSITION','CANONICAL PASSAGE']){
    test(`#10543 ${width} ${placeholder} 자리표시는 서재·오늘 글자와 title에 나오지 않고 가운뎃점도 남지 않는다`,{timeout:60000},async t=>{
      const p=await open(t,width,height);
      await p.evaluate(placeholder=>{
        const content=storyMemoryResolveContent('아이네이스');
        const record={
          exactResumeSchema:1,contentId:'book:aeneid',contentTitle:'아이네이스',readerKind:'book',
          unitOrdinal:1,unitKind:'권',mode:'flow',page:0,scrollRatio:0.32,
          sourcePassageId:placeholder==='CANONICAL PASSAGE'?'src:probe:1':null,
          canonicalLocator:null,sourceSequence:null,sourcePreview:'',authoritative:false,updatedAt:Date.now()
        };
        storyMemoryWriteResumeRecord(content,record);
      },placeholder);
      await showLibrary(p,'아이네이스');
      const lib=await screenState(p,'library');
      assert.equal(lib.libNote,'읽던 위치 · 1권 · 이어 보기 · 32%',`기대값: 자리표시가 있어도 읽던 위치 문구 (${lib.libNote})`);
      assert.equal(lib.libProgress,'최근 읽음 · 방금 전',`기대값: 자리표시와 앞 가운뎃점 숨김 (${lib.libProgress})`);
      assert.equal(lib.openBookTitle,'마지막 읽던 페이지와 독서 맥락을 복원합니다.',`기대값: 버튼 title에 자리표시 없음 (${lib.openBookTitle})`);
      assert.equal(lib.text.includes(placeholder),false,`기대값: 서재 글자에 ${placeholder} 0개`);
      assert.equal(lib.titles.some(title=>title.includes(placeholder)),false,`기대값: 서재 title에 ${placeholder} 0개`);
      assertScreenClean(lib,'서재');
      await showToday(p);
      const today=await screenState(p,'today');
      assert.equal(today.todayProgress,'1권 · 이어 보기 · 32%',`기대값: 오늘 화면 진행 글자 (${today.todayProgress})`);
      assert.equal(today.text.includes(placeholder),false,`기대값: 오늘 글자에 ${placeholder} 0개`);
      assert.equal(today.titles.some(title=>title.includes(placeholder)),false,`기대값: 오늘 title에 ${placeholder} 0개`);
      assertScreenClean(today,'오늘');
      // 저장된 기록은 그대로다.
      const stored=await p.evaluate(()=>{
        const rec=storyMemoryResumeForBook(BOOKS.find(b=>b.title==='아이네이스')).record;
        return {mode:rec.mode,ratio:rec.scrollRatio,sourcePassageId:rec.sourcePassageId||null,canonicalLocator:rec.canonicalLocator||null,authoritative:rec.authoritative};
      });
      assert.equal(stored.mode,'flow','기대값: 저장된 보기 방식 유지');
      assert.equal(stored.ratio,0.32,'기대값: 저장된 비율 유지');
      assert.equal(stored.authoritative,false,'기대값: 저장된 기록 종류 유지');
      assert.equal(stored.sourcePassageId,placeholder==='CANONICAL PASSAGE'?'src:probe:1':null,'기대값: 저장된 자리 값 유지');
      assert.equal(stored.canonicalLocator,null,'기대값: 저장된 원문 위치 값 유지');
    });
  }
}
