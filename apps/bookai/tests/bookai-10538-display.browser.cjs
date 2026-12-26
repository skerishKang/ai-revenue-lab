// #10538-2~5: 성경 진도 표시, 기억 화면 부호·옛 이름 정규화, 서재 메뉴 상태 글자.
// 1440x900 · 390x844.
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

async function readChapter(p,volume,chapter){
  await p.evaluate(({volume,chapter})=>{
    setReaderContext({kind:'bible',book:'성경',volume,chapter,chapterCount:VOLUME_CHAPTERS[volume]||16});
    showScreen('reader');
    applyReaderViewMode('page');
  },{volume,chapter});
  const code=await p.evaluate(volume=>STORYMEMORY_BIBLE_USFM_CODES[volume],volume);
  await p.waitForSelector(`#readerPageBody [data-source-locator*="${code}:${chapter}:"]`);
  await p.waitForTimeout(800);
}

for(const [width,height] of [[1440,900],[390,844]]){
  test(`#10538-2 ${width} 성경 진도: 숫자·%·막대 없이 읽는 중, 마지막 쪽은 완료, 다른 책 숫자 유지`,{timeout:90000},async t=>{
    const p=await open(t,width,height);
    const bibleIndex=await p.evaluate(()=>BOOKS.findIndex(b=>b.motif==='bible'));

    // 고린도전서 14장까지 읽은 서재
    await readChapter(p,'고린도전서',14);
    await p.evaluate(()=>{saveReaderProgress();showScreen('library');renderLibrary();});
    await p.waitForTimeout(800);
    const reading=await p.evaluate(()=>{
      const lib=document.getElementById('library');
      const badge=document.querySelector('.book-rig[data-motif="bible"] .book-reading-state');
      const wrap=badge?.closest('.book-rig');
      const state=window.storyMemoryBookReadingState(BOOKS.find(b=>b.motif==='bible'));
      return {
        pctCount:(lib.innerText.match(/%/g)||[]).length,
        pctInText:lib.innerText.includes('%'),
        badgeText:badge?.textContent.replace(/\s+/g,' ').trim()||'',
        badgeBar:badge?.querySelector('i')?getComputedStyle(badge.querySelector('i')).display:'none',
        progressText:document.getElementById('libProgressText')?.textContent.trim()||'',
        progressBarDisplay:getComputedStyle(document.querySelector('.sel-progress i')).display,
        state:state.state,pct:state.pct,stateLabel:state.stateLabel,
        rowSelected:!!wrap?.classList.contains('selected')
      };
    });
    assert.equal(reading.pctInText,false,`기대값: 성경 서재에 % 없음 (${JSON.stringify(reading)})`);
    assert.equal(reading.pctCount,0,'기대값: 성경 서재 % 0개');
    assert.equal(reading.badgeText,'읽는 중','기대값: 성경 상태표는 읽는 중만');
    assert.equal(reading.badgeBar,'none','기대값: 성경 상태표 진도 막대 숨김');
    assert.equal(reading.progressText,'읽는 중','기대값: 서재 진도 글자도 상태만');
    assert.equal(reading.progressBarDisplay,'none','기대값: 서재 진도 막대 숨김');
    assert.equal(reading.state,'reading','기대값: 읽는 중 상태');
    if(CAPTURE){
      fs.mkdirSync(CAPTURE,{recursive:true});
      await p.screenshot({path:path.join(CAPTURE,`library-bible-${width}.png`),animations:'disabled'});
    }

    // 요한계시록 22장 마지막 쪽 → 완료
    await readChapter(p,'요한계시록',22);
    await p.evaluate(()=>{readerPageIndex=READER_PAGES.length-1;renderReaderPage(0);saveReaderProgress();showScreen('library');renderLibrary();});
    await p.waitForTimeout(800);
    const complete=await p.evaluate(()=>{
      const lib=document.getElementById('library');
      const badge=document.querySelector('.book-rig[data-motif="bible"] .book-reading-state');
      const state=window.storyMemoryBookReadingState(BOOKS.find(b=>b.motif==='bible'));
      return {pctCount:(lib.innerText.match(/%/g)||[]).length,badgeText:badge?.textContent.replace(/\s+/g,' ').trim()||'',state:state.state,progressText:document.getElementById('libProgressText')?.textContent.trim()||''};
    });
    assert.equal(complete.badgeText,'완료','기대값: 마지막 장 마지막 쪽 뒤 완료');
    assert.equal(complete.state,'complete','기대값: 완료 상태');
    assert.equal(complete.pctCount,0,'기대값: 완료에도 % 없음');
    assert.equal(complete.progressText,'완료','기대값: 서재 진도 글자 완료');

    // 다른 책(아이네이스) 숫자는 그대로
    await p.evaluate(()=>{setReaderContext({kind:'book',book:'아이네이스',unitOrdinal:1});showScreen('reader');});
    await p.waitForTimeout(1300);
    await p.evaluate(()=>{readerPageIndex=Math.min(24,READER_PAGES.length-1);renderReaderPage(0);saveReaderProgress();showScreen('library');renderLibrary();});
    await p.waitForTimeout(800);
    const other=await p.evaluate(()=>{
      const state=window.storyMemoryBookReadingState(BOOKS.find(b=>b.motif==='aeneid'));
      const badge=document.querySelector('.book-rig[data-motif="aeneid"] .book-reading-state');
      const marker=[...document.querySelectorAll('#markers .marker')][BOOKS.findIndex(b=>b.motif==='aeneid')];
      return {pct:state.pct,state:state.state,badgeText:badge?.textContent.replace(/\s+/g,' ').trim()||'',badgeHTML:badge?.innerHTML||'',markerTitle:marker?.title||'',hasBar:!!badge?.querySelector('i')};
    });
    assert.ok(other.pct>0&&other.pct<100,`기대값: 아이네이스 진도 숫자 유지 ${JSON.stringify(other)}`);
    assert.match(other.badgeText,new RegExp(`^${Math.round(other.pct)}%`),`기대값: 아이네이스 % 표시 ${JSON.stringify(other)}`);
    assert.ok(other.markerTitle.includes(`${Math.round(other.pct)}%`),`기대값: 아이네이스 표식 제목 숫자 유지 ${other.markerTitle}`);
    assert.equal(other.hasBar,true,'기대값: 다른 책 진도 막대 유지');
    assert.ok(bibleIndex>=0);
  });
}

const BAD_CODE=/(?:^|[^A-Za-z0-9])(?:[0-9]?[A-Z]{2,3})(?=[\s]*\d)/;
const OLD_NAME='StoryMemory';
function assertClean(name,text,label){
  assert.equal(text.includes(OLD_NAME),false,`기대값: ${label} ${name}에 옛 이름 0개`);
  assert.equal(BAD_CODE.test(text),false,`기대값: ${label} ${name}에 세 글자 책 부호 0개 (${(text.match(BAD_CODE)||[])[0]||''})`);
}

for(const [width,height] of [[1440,900],[390,844]]){
  test(`#10538-3·4 ${width} 기억을 보여 주는 모든 화면: 책 부호·StoryMemory 0개, 저장 값은 그대로`,{timeout:90000},async t=>{
    const p=await open(t,width,height);
    await readChapter(p,'고린도전서',1);
    const seeded=await p.evaluate(()=>{
      const now=Date.now();
      const mems=[
        {id:'m1',kind:'ai',title:'1CO 1:17 질문',body:'StoryMemory 답변 본문',question:'1CO 1:17',quote:'1CO 1:17 구절',source:'StoryMemory · 현재 읽은 범위',context:'고린도전서 1장',page:0,createdAt:now,updatedAt:now},
        {id:'m2',kind:'note',title:'1CO 1:17 메모',body:'1CO 1:17에 대한 생각',quote:'1CO 1:17 구절',source:'1CO 1:17 · 페이지 1',context:'고린도전서 1장',page:0,createdAt:now,updatedAt:now},
        {id:'m3',kind:'note',subtype:'bookmark',title:'bible:web:1CO:1:17',canonicalLocator:'bible:web:1CO:1:17',source:'bible:web:1CO:1:17',body:'',context:'고린도전서 1장',page:0,createdAt:now,updatedAt:now}
      ];
      __smUserMemories.push(...mems);
      saveUserMemories();
      __smAnnotations.push({id:'a-'+now,type:'hl-yellow',text:'1CO 1:17 표시 문장',context:'고린도전서 1장',source:'1CO 1:17 · 페이지 1',page:0});
      saveAnnotations();
      return {count:__smUserMemories.length,ann:__smAnnotations.length};
    });
    assert.ok(seeded.count>=3);

    const screens={};
    screens.list=await p.evaluate(()=>{
      renderUserMemoryList();
      renderAnnotationMemoryList();
      return document.getElementById('userMemoryList').innerText+'\n'+document.getElementById('annotationMemoryList').innerText;
    });
    assert.ok(screens.list.includes('고린도전서 1:17'),`기대값: 기억 목록에 고린도전서 1:17 표시 ${screens.list.slice(0,200)}`);
    assert.ok(screens.list.includes('북AI · 현재 읽은 범위'),`기대값: 저장한 AI 기억 출처가 북AI로 표시 ${screens.list.slice(0,300)}`);

    screens.global=await p.evaluate(()=>{
      document.body.classList.add('memory-open');
      applyMemoryScope('global');
      __smGlobalView='readings';
      renderGlobalMemoryOverview();
      return document.getElementById('globalMemoryOverview').innerText;
    });
    assert.ok(screens.global.includes('고린도전서 1:17'),'기대값: 전체 기억 목록에 고린도전서 1:17');
    assert.ok(screens.global.includes('북AI · 현재 읽은 범위'),'기대값: 전체 기억 목록에 북AI · 현재 읽은 범위');
    if(CAPTURE){
      fs.mkdirSync(CAPTURE,{recursive:true});
      await p.screenshot({path:path.join(CAPTURE,`global-memory-${width}.png`),animations:'disabled'});
    }

    screens.recall=await p.evaluate(()=>{__smGlobalView='recall';renderGlobalMemoryOverview();return document.getElementById('globalMemoryOverview').innerText;});
    screens.relationship=await p.evaluate(()=>{__smGlobalView='relationship';renderGlobalMemoryOverview();return document.getElementById('globalMemoryOverview').innerText;});
    screens.today=await p.evaluate(()=>{showScreen('today');renderTodayHome();return document.getElementById('today').innerText;});
    screens.composer=await p.evaluate(()=>{openMemoryNoteComposer({record:__smUserMemories.find(m=>m.id==='m1')});return document.getElementById('memoryNoteComposer').innerText;});
    assert.ok(screens.composer.includes('북AI · 현재 읽은 범위'),`기대값: 편집 창 출처 ${screens.composer}`);
    assert.ok(screens.composer.includes('고린도전서 1:17 구절'),'기대값: 편집 창 인용');
    screens.search=await p.evaluate(()=>{
      applyMemoryScope('global');
      __smGlobalView='readings';
      __smMemorySearch='고린도전서 1:17';
      renderGlobalMemoryOverview();
      const out=document.getElementById('globalMemoryOverview').innerText;
      __smMemorySearch='';
      return out;
    });
    assert.ok(screens.search.includes('고린도전서 1:17'),'기대값: 검색 결과에 고린도전서 1:17');
    screens.aiSource=await p.evaluate(()=>{
      const old=__smCurrentReaderKind;
      __smCurrentReaderKind='book';
      const d=appendAIMessage('AI 답','본문','StoryMemory · 현재 읽은 범위',{});
      const out=d.querySelector('.source')?.textContent||'';
      d.remove();
      __smCurrentReaderKind=old;
      return out;
    });
    assert.ok(screens.aiSource.includes('북AI · 현재 읽은 범위'),`기대값: AI 답 출처 ${screens.aiSource}`);
    for(const [name,text] of Object.entries(screens))assertClean(name,text,'기억 화면');

    // 휴지통 표시 이름
    const trash=await p.evaluate(()=>{
      const now=Date.now();
      const records=[
        {record_id:'r1',updated_at:now,deleted:true,payload:{_bookai:{key:'storymemory.userMemories.v1'},value:{kind:'ai',title:'1CO 1:17 질문',body:'StoryMemory 답변',source:'StoryMemory · 현재 읽은 범위'}}},
        {record_id:'r2',updated_at:now,deleted:true,payload:{_bookai:{key:'storymemory.annotations.v1'},value:{kind:'bookmark',locator:'bible:web:1CO:1:17',label:'bible:web:1CO:1:17'}}},
        {record_id:'r3',updated_at:now,deleted:true,payload:{_bookai:{key:'storymemory.userMemories.v1'},value:{subtype:'bookmark',title:'bible:web:1CO:1:17',canonicalLocator:'bible:web:1CO:1:17'}}},
        {record_id:'r4',updated_at:now,deleted:true,payload:{_bookai:{key:'storymemory.annotations.v2'},value:{type:'hl-yellow',text:'1CO 1:17 표시 문장',source:'1CO 1:17 · 페이지 1',locator:'bible:web:1CO:1:17'}}}
      ];
      const groups=window.BookAITrash.refreshTrashGroups(records);
      return groups.map(g=>({kind:g.kind,name:g.name,label:g.label})).map(g=>g.name+' '+g.label).join('\n');
    });
    assertClean('trash',trash,'휴지통');
    assert.ok(trash.includes('고린도전서 1:17'),`기대값: 휴지통 책갈피 이름 정규화 ${trash}`);

    // 저장된 값은 그대로
    const stored=await p.evaluate(()=>({
      mems:__smUserMemories.filter(m=>/^m[123]$/.test(m.id)).map(m=>({id:m.id,source:m.source,title:m.title,body:m.body})),
      ann:__smAnnotations.map(a=>({source:a.source,text:a.text})),
      raw:BookAIStorage.getItem(userMemoryStorageKey())
    }));
    const byId=Object.fromEntries(stored.mems.map(m=>[m.id,m]));
    assert.equal(byId.m1.source,'StoryMemory · 현재 읽은 범위','기대값: 저장된 AI 출처 원문 유지');
    assert.equal(byId.m1.title,'1CO 1:17 질문','기대값: 저장된 제목 원문 유지');
    assert.equal(byId.m1.body,'StoryMemory 답변 본문','기대값: 저장된 본문 원문 유지');
    assert.equal(byId.m2.source,'1CO 1:17 · 페이지 1','기대값: 저장된 쪽 출처 원문 유지');
    assert.equal(byId.m2.title,'1CO 1:17 메모','기대값: 저장된 메모 제목 원문 유지');
    assert.equal(byId.m3.title,'bible:web:1CO:1:17','기대값: 저장된 책갈피 제목 원문 유지');
    assert.equal(stored.ann[0].source,'1CO 1:17 · 페이지 1','기대값: 저장된 표시 출처 원문 유지');
    assert.ok((stored.raw||'').includes('StoryMemory · 현재 읽은 범위'),'기대값: 저장소에도 원문 유지');
    assert.ok((stored.raw||'').includes('1CO 1:17'),'기대값: 저장소에도 책 부호 원문 유지');
  });
}

for(const [width,height] of [[1440,900],[390,844]]){
  test(`#10538-5 ${width} 서재 메뉴 책장 순서 상태: 정확히 기본/최근순, 보통과 글자 크기·줄 일치`,{timeout:60000},async t=>{
    const p=await open(t,width,height);
    await p.evaluate(()=>{showScreen('library');renderLibrary();});
    await p.evaluate(()=>document.getElementById('libOverflow')?.click());
    await p.waitForSelector('#libOverflowMenu.open');
    await p.waitForTimeout(250);
    const measure=async()=>p.evaluate(()=>{
      const state=document.querySelector('#libraryOrderToggle .sm-menu-state');
      const label=document.querySelector('#libraryOrderToggle .sm-menu-label');
      const row=document.getElementById('libraryOrderToggle');
      const motion=document.getElementById('motionValue');
      const motionRow=document.getElementById('motionToggle');
      const cs=state?getComputedStyle(state):null,mcs=motion?getComputedStyle(motion):null;
      const box=el=>{const r=el.getBoundingClientRect();return {x:r.x,y:r.y,right:r.right,bottom:r.bottom,w:r.width,h:r.height,cx:(r.left+r.right)/2,cy:(r.top+r.bottom)/2};};
      return {
        state:state?.textContent??null,label:label?.textContent??null,
        rowText:row?.textContent.replace(/\s+/g,' ').trim()??null,pressed:row?.getAttribute('aria-pressed'),
        stateFont:cs?.fontSize,stateLine:cs?.lineHeight,stateWeight:cs?.fontWeight,stateColor:cs?.color,
        motionFont:mcs?.fontSize,motionLine:mcs?.lineHeight,motionWeight:mcs?.fontWeight,motionColor:mcs?.color,
        stateRect:cs?box(state):null,motionRect:mcs?box(motion):null,rowRect:row?box(row):null,motionRowRect:motionRow?box(motionRow):null
      };
    });
    const first=await measure();
    assert.equal(first.label,'책장 순서','기대값: 이름은 책장 순서');
    assert.equal(first.state,'기본','기대값: 상태 글자는 정확히 기본');
    assert.equal(first.rowText,'책장 순서 기본','기대값: 앞 점 없음');
    assert.equal(first.stateFont,first.motionFont,`기대값: 보통과 글자 크기 일치 ${JSON.stringify(first)}`);
    assert.equal(first.stateLine,first.motionLine,'기대값: 보통과 줄 높이 일치');
    assert.equal(first.stateWeight,first.motionWeight,'기대값: 보통과 글자 굵기 일치');
    assert.equal(first.stateColor,first.motionColor,'기대값: 보통과 글자색 일치');
    assert.ok(Math.abs(first.stateRect.cy-first.rowRect.cy)<1,'기대값: 상태 글자가 메뉴 줄 가운데');
    assert.ok(Math.abs(first.motionRect.cy-first.motionRowRect.cy)<1,'기대값: 보통 글자가 메뉴 줄 가운데');
    assert.ok(Math.abs(first.stateRect.right-first.motionRect.right)<=1,`기대값: 보통과 오른쪽 정렬 ${JSON.stringify({s:first.stateRect,m:first.motionRect})}`);
    if(CAPTURE){
      fs.mkdirSync(CAPTURE,{recursive:true});
      await p.screenshot({path:path.join(CAPTURE,`menu-${width}.png`),animations:'disabled'});
    }
    await p.evaluate(()=>document.getElementById('libraryOrderToggle').click());
    await p.waitForTimeout(400);
    const recent=await measure();
    assert.equal(recent.state,'최근순','기대값: 상태 글자는 정확히 최근순');
    assert.equal(recent.label,'책장 순서','기대값: 최근순에서도 이름 유지');
    assert.equal(recent.rowText,'책장 순서 최근순','기대값: 최근순 앞 점 없음');
    assert.equal(recent.pressed,'true','기대값: 최근순 눌림 상태');
    assert.equal(recent.stateFont,recent.motionFont,'기대값: 최근순 글자 크기 일치');
    assert.equal(recent.stateLine,recent.motionLine,'기대값: 최근순 줄 높이 일치');
    await p.evaluate(()=>document.getElementById('libraryOrderToggle').click());
    await p.waitForTimeout(400);
    const back=await measure();
    assert.equal(back.state,'기본','기대값: 다시 기본');
    assert.equal(back.pressed,'false','기대값: 기본 눌림 해제');
  });
}
