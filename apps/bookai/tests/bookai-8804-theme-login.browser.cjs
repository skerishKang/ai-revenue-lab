const test=require('node:test');
const assert=require('node:assert/strict');
const {chromium}=require(process.env.BOOKAI_PLAYWRIGHT||'playwright');
const BASE=process.env.BOOKAI_BASE_URL||'http://127.0.0.1:9407/';
let browser;
test.before(async()=>{browser=await chromium.launch({headless:true,executablePath:process.env.BOOKAI_CHROME_PATH||undefined});});
test.after(async()=>{await browser?.close();});
async function open(width,routeBlock){
 const page=await browser.newPage({viewport:{width,height:width===390?844:900},reducedMotion:'reduce'});
 if(routeBlock)await page.route('**/*',routeBlock);
 await page.goto(BASE,{waitUntil:'domcontentloaded',timeout:30000});
 await page.locator('#library.active').waitFor({timeout:20000});
 await page.waitForTimeout(1500);
 return page;
}
const THEMES=['default','light','sepia','dark','glass'];

test('#8804 테마 5개가 서재·오늘·읽기 모두에 적용된다',async()=>{
 const page=await open(1440);
 try{
  const seen={};
  for(const t of THEMES){
   await page.evaluate(name=>{window.__smReaderSettingsV1.setTheme(name);},t);
   await page.waitForTimeout(300);
   seen['library-'+t]=await page.evaluate(()=>{
    const ink=getComputedStyle(document.querySelector('#library .hero-title')).color;
    const chip=getComputedStyle(document.querySelector('#library .today-entry')).backgroundColor;
    return ink+' / '+chip;
   });
  }
  const libInks=new Set(Object.entries(seen).filter(([k])=>k.startsWith('library')).map(([,v])=>v.split(' / ')[0]));
  assert.ok(libInks.size>=4,'서재 글자색이 테마마다 바뀌지 않는다 '+JSON.stringify(seen));
  await page.locator('#todayEntry').click();
  await page.waitForSelector('#today.active',{timeout:10000});
  for(const t of THEMES){
   await page.evaluate(name=>{window.__smReaderSettingsV1.setTheme(name);},t);
   await page.waitForTimeout(300);
   seen['today-'+t]=await page.evaluate(()=>getComputedStyle(document.querySelector('#today')).backgroundColor);
  }
  const todayBgs=new Set(Object.entries(seen).filter(([k])=>k.startsWith('today')).map(([,v])=>v));
  assert.ok(todayBgs.size>=3,'오늘 바탕이 테마마다 바뀌지 않는다 '+JSON.stringify(seen));
  await page.evaluate(()=>document.getElementById('todayBack').click());
  await page.waitForSelector('#library.active',{timeout:10000});
  await page.locator('#openBook').click();
  await page.waitForSelector('#index.active',{timeout:15000});
  await page.locator('#openChapter').click();
  await page.waitForSelector('#reader.active',{timeout:15000});
  await page.waitForTimeout(1500);
  const papers={};
  for(const t of ['default','light','sepia','dark','glass']){
   await page.evaluate(name=>{window.__smReaderSettingsV1.setTheme(name);},t);
   await page.waitForTimeout(300);
   papers[t]=await page.evaluate(()=>getComputedStyle(document.getElementById('paper')).backgroundColor);
  }
  assert.ok(new Set(Object.values(papers)).size>=4,'읽기 종이가 테마마다 바뀌지 않는다 '+JSON.stringify(papers));
 }finally{await page.close();}
});

test('#8804 서재·오늘 ⋯ 메뉴에 테마 항목이 있고 읽기 ⋯ 메뉴는 의견 보내기 하나·AI 질문이다',async()=>{
 const page=await open(1440);
 try{
  await page.locator('#libOverflow').click();
  await page.waitForTimeout(300);
  const libItems=await page.evaluate(()=>[...document.querySelectorAll('#libOverflowMenu > *')].map(e=>(e.textContent||'').trim()));
  assert.ok(libItems.some(t=>t==='읽기 화면 테마'),'서재 메뉴에 읽기 화면 테마 없음 '+JSON.stringify(libItems));
  assert.equal(libItems.filter(t=>t.includes('의견 보내기')).length,1,'서재 메뉴 의견 보내기 중복');
  await page.locator('#libOverflowMenu .sm-library-theme-item').click();
  await page.waitForTimeout(250);
  const picked=await page.evaluate(()=>{
   const p=document.getElementById('smThemePicker');if(!p)return null;
   const before=document.querySelector('#library .hero-title').textContent;
   [...p.querySelectorAll('button')].find(b=>b.textContent.trim()==='어둡게')?.click();
   return {before,applied:document.body.classList.contains('smr-theme-dark')};
  });
  assert.ok(picked&&picked.applied,'테마 선택 팝이 적용되지 않는다 '+JSON.stringify(picked));
  await page.evaluate(()=>{document.getElementById('todayEntry')?.click();});
  await page.waitForSelector('#today.active',{timeout:10000});
  await page.waitForTimeout(400);
  await page.locator('#bookaiTodayOverflow').click();
  await page.waitForTimeout(250);
  const todayItems=await page.evaluate(()=>[...document.querySelectorAll('#bookaiTodayOverflowMenu > button')].map(e=>(e.textContent||'').trim()));
  assert.ok(todayItems.some(t=>t==='읽기 화면 테마'),'오늘 메뉴에 읽기 화면 테마 없음 '+JSON.stringify(todayItems));
  await page.evaluate(()=>{document.getElementById('todayBack')?.click();});
  await page.waitForSelector('#library.active',{timeout:10000});
  await page.locator('#openBook').click();
  await page.waitForSelector('#index.active',{timeout:15000});
  await page.locator('#openChapter').click();
  await page.waitForSelector('#reader.active',{timeout:15000});
  await page.waitForTimeout(1500);
  await page.locator('#smalOverflowBtn').click();
  await page.waitForTimeout(300);
  const readerItems=await page.evaluate(()=>[...document.querySelectorAll('#smalOverflowMenu > button')].map(e=>(e.textContent||'').trim()));
  assert.equal(readerItems.filter(t=>t.includes('의견 보내기')).length,1,'읽기 메뉴 의견 보내기 중복 '+JSON.stringify(readerItems));
  assert.ok(readerItems.some(t=>t.includes('AI 질문')),'읽기 메뉴 이름이 AI 질문이 아니다 '+JSON.stringify(readerItems));
  assert.ok(!readerItems.some(t=>t.includes('AI 도우미')),'옛 이름 AI 도우미가 남아 있다');
 }finally{await page.close();}
});

test('#8804 로그인 창: Google 공식 단추·닫기 제거·백업·복원 작은 글자 단추·옛 이름 문장 제거',async()=>{
 const page=await open(1440);
 try{
  await page.evaluate(()=>window.openStoryMemoryAuth());
  await page.waitForTimeout(400);
  const s=await page.evaluate(()=>{
   const g=s=>{const e=document.querySelector(s);if(!e)return null;const c=getComputedStyle(e);return {text:(e.textContent||'').trim().replace(/\s+/g,' '),fs:parseFloat(c.fontSize),h:parseFloat(c.height),bg:c.backgroundColor,border:c.borderColor,underline:c.textDecorationLine};};
   return {
    primary:g('#authGatePrimary'),
    closeX:!!document.getElementById('authGateClose'),
    secondaryGone:!document.getElementById('authGateSecondary'),
    backup:g('#smBackupExport'),
    restore:g('#smBackupImport'),
    themeLabel:(document.getElementById('srsg-label-theme')||{textContent:''}).textContent,
    oldNameGone:!document.body.innerHTML.includes('스토리메모리'),
    dot:!!document.getElementById('bookaiAccountDot'),
    toast:!!document.getElementById('bookaiLoginToast'),
   };
  });
  assert.ok(s.primary&&s.primary.text==='Google로 로그인','단추 문구 '+JSON.stringify(s.primary));
  assert.equal(s.primary.bg,'rgb(255, 255, 255)','Google 단추 흰 바탕 '+JSON.stringify(s.primary));
  assert.equal(s.primary.border,'rgb(116, 119, 117)','Google 단추 공식 테두리 '+JSON.stringify(s.primary));
  assert.ok(s.primary.fs>=14&&s.primary.h>=40,'Google 단추 크기 '+JSON.stringify(s.primary));
  assert.ok(s.primary.text.includes('Google로 로그인'));
  assert.ok(s.closeX,'× 단추 없음');
  assert.ok(s.secondaryGone,'닫기 단추가 남아 있다');
  assert.ok(s.backup&&s.backup.fs>=14&&s.backup.underline.includes('underline'),'백업 단추는 작은 글자 단추 '+JSON.stringify(s.backup));
  assert.ok(s.restore&&s.restore.fs>=14,'복원 단추 글자 '+JSON.stringify(s.restore));
  assert.ok(s.oldNameGone,'옛 이름 문장이 남아 있다');
  assert.equal(s.themeLabel,'읽기 화면 테마','설정 이름 '+s.themeLabel);
  assert.ok(s.toast,'알림 요소 없음');
  assert.ok(!s.dot,'로그아웃 상태에서 계정 동그라미가 그려진다');
 }finally{await page.close();}
});

test('#8804 로그인 상태에서만 계정 동그라미가 ⋯ 왼쪽에 8px 간격으로 겹침 0으로 있다',async()=>{
 for(const width of [1440,390]){
  const page=await open(width);
  try{
   await page.route('**/auth/session*',r=>r.fulfill({status:200,contentType:'application/json',body:JSON.stringify({authenticated:true,account_id:'sub_lane'})}));
   await page.route('**/auth/refresh',r=>r.fulfill({status:401,body:''}));
   await page.evaluate(()=>window.BookAISession.refresh());
   await page.waitForFunction("() => !!document.getElementById('bookaiAccountDot')",null,{timeout:8000});
   const m=await page.evaluate(()=>{
    const dot=document.getElementById('bookaiAccountDot'),ov=document.getElementById('libOverflow');
    const r=e=>e.getBoundingClientRect();
    const a=r(dot),b=r(ov);
    const overlap=Math.max(0,Math.min(a.right,b.right)-Math.max(a.left,b.left))*Math.max(0,Math.min(a.bottom,b.bottom)-Math.max(a.top,b.top));
    /* 시각 원은 44px 영역 안에 32px로 중앙 정렬(여백 6px) — 원 사이 간격이 8px. */
    const visualGap=Math.round(b.left-(a.right-6));
    const visualTop=Math.round(a.top+6),visualBottom=Math.round(a.bottom-6);
    return {overlap:Math.round(overlap),visualGap,dotW:Math.round(a.width),dotH:Math.round(a.height),visualH:visualBottom-visualTop,ovW:Math.round(b.width)};
   });
   assert.equal(m.overlap,0,'동그라미와 ⋯ 단추가 겹친다 '+JSON.stringify(m));
   assert.ok(m.visualGap>=6&&m.visualGap<=10,'⋯ 왼쪽 8px 간격 아님 '+JSON.stringify(m));
   assert.ok(m.dotH>=44,'누르는 영역 44px 미만 '+JSON.stringify(m));
   assert.equal(m.visualH,32,'시각 원 크기는 ⋯ 단추와 같게 '+JSON.stringify(m));
   // 로그아웃하면 요소가 없어진다
   await page.evaluate(()=>window.BookAISession.deleted());
   await page.waitForFunction("() => !document.getElementById('bookaiAccountDot')",null,{timeout:8000});
  }finally{await page.close();}
 }
});

test('#8804 로그인 단추는 pages.dev 주소에서 bookai.padiem.net 으로 보낸다(계약)',async()=>{
 /* 런타임 검증은 /auth/login 이동(CI의 auth-gate 시험)이 담당하고, pages.dev
    분기는 HSTS 때문에 로컬 브라우저로 재현할 수 없어 소스 계약으로 확인한다. */
 const fs=require('node:fs');
 const src=fs.readFileSync(__dirname+'/../public/bookai-login-ui.js','utf8');
 assert.match(src,/pages\\\.dev/,'pages.dev 분기');
 assert.match(src,/LOGIN_ORIGIN='https:\/\/bookai\.padiem\.net'/,'이동 대상 주소');
 assert.match(src,/location\.assign\(LOGIN_ORIGIN\)/,'주소 이동');
 assert.match(src,/location\.assign\('\/auth\/login'\)/,'같은 주소에서는 기존 로그인 경로');
});

test('#8804 글래스 읽기 대비 7:1 및 오늘 어둡게/글래스 표면·글자 대비',async()=>{
 const lum=rgb=>{
  const n=rgb.match(/[0-9.]+/g).slice(0,3).map(Number).map(v=>{
   v/=255;return v<=.04045?v/12.92:((v+.055)/1.055)**2.4;
  });
  return .2126*n[0]+.7152*n[1]+.0722*n[2];
 };
 const ratio=(a,b)=>{const x=lum(a),y=lum(b);return (Math.max(x,y)+.05)/(Math.min(x,y)+.05);};
 for(const width of [1440,390]){
  const page=await open(width);
  try{
   await page.locator('#todayEntry').click();
   await page.waitForSelector('#today.active');
   const data={};
   for(const theme of ['dark','glass']){
    await page.evaluate(t=>window.__smReaderSettingsV1.setTheme(t),theme);
    data[theme]=await page.evaluate(()=>{
     const css=s=>getComputedStyle(document.querySelector(s));
     return {background:css('#today').backgroundImage,
      card:css('#today .today-continue').backgroundColor,
      heading:css('#today .today-panel-head h3').color,
      day:css('#today .today-date-block b').color};
    });
    assert.ok(ratio(data[theme].heading,'rgb(35,35,35)')>=7,
     '오늘 '+theme+' 제목 대비 미달 '+JSON.stringify(data[theme]));
   }
   assert.notEqual(data.dark.background,data.glass.background,'어둡게/글래스 오늘 배경이 같다');
   assert.notEqual(data.dark.card,data.glass.card,'어둡게/글래스 이어 읽기 카드가 같다');
   assert.notEqual(data.dark.day,'rgb(93, 81, 71)','요일이 밝아지지 않았다');
   await page.locator('#todayBack').click();
   await page.waitForSelector('#library.active');
   await page.locator('#openBook').click();
   await page.waitForSelector('#index.active');
   await page.locator('#openChapter').click();
   await page.waitForSelector('#reader.active');
   await page.evaluate(()=>window.__smReaderSettingsV1.setTheme('glass'));
   const paper=await page.evaluate(()=>{
    const css=s=>getComputedStyle(document.querySelector(s));
    return {ink:css('#reader #readerPageBody .verse').color,
     title:css('#reader .paper-head h1').color,
     number:css('#reader #readerPageBody .vn').color,
     paper:css('#reader .paper').backgroundColor};
   });
   assert.ok(ratio(paper.ink,'rgb(250,247,242)')>=7,'글래스 본문 대비 미달 '+JSON.stringify(paper));
   assert.ok(ratio(paper.title,'rgb(250,247,242)')>=7,'글래스 장 제목 대비 미달 '+JSON.stringify(paper));
   assert.ok(ratio(paper.number,'rgb(250,247,242)')>=4.5,'글래스 절 번호 대비 미달 '+JSON.stringify(paper));
  }finally{await page.close();}
 }
});


/* #8804 contrast audit: real composited pixels from headless full-page Chromium.
 * Runs on both pristine main and PR at the same viewport/theme/screen.
 * BOOKAI_CONTRAST_OUTPUT=<JSON> writes all low-contrast evidence.
 * BOOKAI_CONTRAST_BASELINE=<main JSON> permits only identical main failures;
 * any additional or worsened PR case is a regression. No global exemptions. */
/* Snapshot of low-contrast text measured on origin/main 7a2504af3.
 * Keys: screen/theme/width/CSS selector, minimum measured ratio. All 82 entries
 * are documented rather than excluding entire themes or screens. */
const BOOKAI_MAIN_ALLOWLIST_8804=[
  {
    "screen": "library",
    "theme": "light",
    "width": 1440,
    "selector": "#todayEntryCount",
    "ratio": 2.02
  },
  {
    "screen": "library",
    "theme": "light",
    "width": 1440,
    "selector": "#shelfTrack > div.book-rig:nth-of-type(1) > div.book-front > div.cover-copy.cover-iliad > small:nth-of-type(1)",
    "ratio": 3.66
  },
  {
    "screen": "library",
    "theme": "light",
    "width": 1440,
    "selector": "#shelfTrack > div.book-rig:nth-of-type(1) > div.book-front > div.cover-copy.cover-iliad > div.motif.motif-iliad > span",
    "ratio": 3.88
  },
  {
    "screen": "library",
    "theme": "light",
    "width": 1440,
    "selector": "#shelfTrack > div.book-rig:nth-of-type(1) > div.book-front > div.cover-copy.cover-iliad > small:nth-of-type(2)",
    "ratio": 4.01
  },
  {
    "screen": "library",
    "theme": "light",
    "width": 1440,
    "selector": "#shelfTrack > div.book-rig:nth-of-type(2) > div.book-front > div.cover-copy.cover-odyssey > small:nth-of-type(1)",
    "ratio": 4.37
  },
  {
    "screen": "library",
    "theme": "light",
    "width": 1440,
    "selector": "#shelfTrack > div.book-rig:nth-of-type(2) > div.book-front > div.cover-copy.cover-odyssey > div.motif.motif-odyssey > b",
    "ratio": 4.38
  },
  {
    "screen": "library",
    "theme": "light",
    "width": 1440,
    "selector": "#shelfTrack > div.book-rig:nth-of-type(3) > div.book-front > div.cover-copy.cover-crime > small:nth-of-type(1)",
    "ratio": 4.02
  },
  {
    "screen": "library",
    "theme": "light",
    "width": 1440,
    "selector": "#shelfTrack > div.book-rig:nth-of-type(3) > div.book-front > div.cover-copy.cover-crime > small:nth-of-type(2)",
    "ratio": 4.01
  },
  {
    "screen": "library",
    "theme": "light",
    "width": 1440,
    "selector": "#shelfTrack > div.book-rig.selected > div.book-reading-state > div.brs-top > b",
    "ratio": 1.18
  },
  {
    "screen": "library",
    "theme": "light",
    "width": 1440,
    "selector": "#shelfTrack > div.book-rig:nth-of-type(5) > div.book-front > div.cover-copy.cover-pride > small:nth-of-type(1)",
    "ratio": 3.97
  },
  {
    "screen": "library",
    "theme": "light",
    "width": 1440,
    "selector": "#shelfTrack > div.book-rig:nth-of-type(5) > div.book-front > div.cover-copy.cover-pride > small:nth-of-type(2)",
    "ratio": 4.07
  },
  {
    "screen": "library",
    "theme": "light",
    "width": 1440,
    "selector": "#shelfTrack > div.book-rig:nth-of-type(7) > div.book-front > div.cover-copy.cover-personal > small:nth-of-type(1)",
    "ratio": 3.71
  },
  {
    "screen": "library",
    "theme": "light",
    "width": 1440,
    "selector": "#shelfTrack > div.book-rig:nth-of-type(7) > div.book-front > div.cover-copy.cover-personal > small:nth-of-type(2)",
    "ratio": 4
  },
  {
    "screen": "library",
    "theme": "light",
    "width": 1440,
    "selector": "#shelfTrack > div.book-rig:nth-of-type(8) > div.book-front > div.cover-copy.cover-aeneid > small:nth-of-type(1)",
    "ratio": 3.76
  },
  {
    "screen": "library",
    "theme": "light",
    "width": 1440,
    "selector": "#shelfTrack > div.book-rig:nth-of-type(8) > div.book-front > div.cover-copy.cover-aeneid > small:nth-of-type(2)",
    "ratio": 4.02
  },
  {
    "screen": "library",
    "theme": "light",
    "width": 1440,
    "selector": "#shelfTrack > div.book-rig:nth-of-type(9) > div.book-front > div.cover-copy.cover-metamorphoses > small:nth-of-type(1)",
    "ratio": 3.96
  },
  {
    "screen": "library",
    "theme": "light",
    "width": 1440,
    "selector": "#shelfTrack > div.book-rig:nth-of-type(9) > div.book-front > div.cover-copy.cover-metamorphoses > small:nth-of-type(2)",
    "ratio": 4.2
  },
  {
    "screen": "library",
    "theme": "light",
    "width": 1440,
    "selector": "#shelfTrack > div.book-rig:nth-of-type(10) > div.book-front > div.cover-copy.cover-paradise-lost > small:nth-of-type(1)",
    "ratio": 4.42
  },
  {
    "screen": "library",
    "theme": "light",
    "width": 1440,
    "selector": "#shelfTrack > div.book-rig:nth-of-type(10) > div.book-front > div.cover-copy.cover-paradise-lost > small:nth-of-type(2)",
    "ratio": 4.49
  },
  {
    "screen": "library",
    "theme": "light",
    "width": 1440,
    "selector": "#shelfTrack > div.book-rig:nth-of-type(11) > div.book-front > div.cover-copy.cover-divine-comedy > small:nth-of-type(1)",
    "ratio": 3.91
  },
  {
    "screen": "library",
    "theme": "light",
    "width": 1440,
    "selector": "#shelfTrack > div.book-rig:nth-of-type(11) > div.book-front > div.cover-copy.cover-divine-comedy > small:nth-of-type(2)",
    "ratio": 4.08
  },
  {
    "screen": "library",
    "theme": "light",
    "width": 1440,
    "selector": "#libNote",
    "ratio": 4.08
  },
  {
    "screen": "library",
    "theme": "light",
    "width": 1440,
    "selector": "#libProgressText",
    "ratio": 3.75
  },
  {
    "screen": "library",
    "theme": "light",
    "width": 1440,
    "selector": "#libraryReadingSummary",
    "ratio": 4.14
  },
  {
    "screen": "today",
    "theme": "default",
    "width": 1440,
    "selector": "#todayCloudButton > span",
    "ratio": 2.6
  },
  {
    "screen": "today",
    "theme": "default",
    "width": 1440,
    "selector": "#smJournalSearch::placeholder",
    "ratio": 4.35
  },
  {
    "screen": "today",
    "theme": "light",
    "width": 1440,
    "selector": "#todayCloudButton > span",
    "ratio": 2.6
  },
  {
    "screen": "today",
    "theme": "light",
    "width": 1440,
    "selector": "#smJournalSearch::placeholder",
    "ratio": 4.35
  },
  {
    "screen": "today",
    "theme": "sepia",
    "width": 1440,
    "selector": "#todayCloudButton > span",
    "ratio": 2.6
  },
  {
    "screen": "today",
    "theme": "sepia",
    "width": 1440,
    "selector": "#smJournalSearch::placeholder",
    "ratio": 4.35
  },
  {
    "screen": "today",
    "theme": "dark",
    "width": 1440,
    "selector": "#todayCloudButton > span",
    "ratio": 2.6
  },
  {
    "screen": "today",
    "theme": "dark",
    "width": 1440,
    "selector": "#smJournalSearch::placeholder",
    "ratio": 4.35
  },
  {
    "screen": "today",
    "theme": "glass",
    "width": 1440,
    "selector": "#todayCloudButton > span",
    "ratio": 2.6
  },
  {
    "screen": "today",
    "theme": "glass",
    "width": 1440,
    "selector": "#smJournalSearch::placeholder",
    "ratio": 4.35
  },
  {
    "screen": "reader",
    "theme": "default",
    "width": 1440,
    "selector": "#readerPageBody > div.reader-page-note.sm-verified-source-note > details.sm-source-detail > summary > span.sm-source-short",
    "ratio": 3.98
  },
  {
    "screen": "reader",
    "theme": "default",
    "width": 1440,
    "selector": "#readerPageBody > div.reader-page-note.sm-verified-source-note > details.sm-source-detail > summary > span.sm-source-more",
    "ratio": 4.39
  },
  {
    "screen": "reader",
    "theme": "default",
    "width": 1440,
    "selector": "#readerPageBody > div.reader-page-note.sm-verified-source-note > details.sm-source-detail > div.sm-source-full > b",
    "ratio": 4.39
  },
  {
    "screen": "reader",
    "theme": "default",
    "width": 1440,
    "selector": "#readerPageBody > div.reader-page-note.sm-verified-source-note > details.sm-source-detail > div.sm-source-full",
    "ratio": 3.98
  },
  {
    "screen": "reader",
    "theme": "light",
    "width": 1440,
    "selector": "#readerPageBody > div.reader-page-note.sm-verified-source-note > details.sm-source-detail > summary > span.sm-source-short",
    "ratio": 3.98
  },
  {
    "screen": "reader",
    "theme": "light",
    "width": 1440,
    "selector": "#readerPageBody > div.reader-page-note.sm-verified-source-note > details.sm-source-detail > summary > span.sm-source-more",
    "ratio": 4.39
  },
  {
    "screen": "reader",
    "theme": "light",
    "width": 1440,
    "selector": "#readerPageBody > div.reader-page-note.sm-verified-source-note > details.sm-source-detail > div.sm-source-full > b",
    "ratio": 4.39
  },
  {
    "screen": "reader",
    "theme": "light",
    "width": 1440,
    "selector": "#readerPageBody > div.reader-page-note.sm-verified-source-note > details.sm-source-detail > div.sm-source-full",
    "ratio": 3.98
  },
  {
    "screen": "reader",
    "theme": "sepia",
    "width": 1440,
    "selector": "#readerPageBody > div.reader-page-note.sm-verified-source-note > details.sm-source-detail > summary > span.sm-source-short",
    "ratio": 3.98
  },
  {
    "screen": "reader",
    "theme": "sepia",
    "width": 1440,
    "selector": "#readerPageBody > div.reader-page-note.sm-verified-source-note > details.sm-source-detail > summary > span.sm-source-more",
    "ratio": 4.39
  },
  {
    "screen": "reader",
    "theme": "sepia",
    "width": 1440,
    "selector": "#readerPageBody > div.reader-page-note.sm-verified-source-note > details.sm-source-detail > div.sm-source-full > b",
    "ratio": 4.39
  },
  {
    "screen": "reader",
    "theme": "sepia",
    "width": 1440,
    "selector": "#readerPageBody > div.reader-page-note.sm-verified-source-note > details.sm-source-detail > div.sm-source-full",
    "ratio": 3.98
  },
  {
    "screen": "reader",
    "theme": "dark",
    "width": 1440,
    "selector": "#bibleSearchInput::placeholder",
    "ratio": 3.5
  },
  {
    "screen": "reader",
    "theme": "glass",
    "width": 1440,
    "selector": "#readerPageBody > div.reader-page-note.sm-verified-source-note > details.sm-source-detail > summary > span.sm-source-short",
    "ratio": 3.76
  },
  {
    "screen": "reader",
    "theme": "glass",
    "width": 1440,
    "selector": "#readerPageBody > div.reader-page-note.sm-verified-source-note > details.sm-source-detail > summary > span.sm-source-more",
    "ratio": 4.14
  },
  {
    "screen": "reader",
    "theme": "glass",
    "width": 1440,
    "selector": "#readerPageBody > div.reader-page-note.sm-verified-source-note > details.sm-source-detail > div.sm-source-full > b",
    "ratio": 4.14
  },
  {
    "screen": "reader",
    "theme": "glass",
    "width": 1440,
    "selector": "#readerPageBody > div.reader-page-note.sm-verified-source-note > details.sm-source-detail > div.sm-source-full",
    "ratio": 3.75
  },
  {
    "screen": "reader",
    "theme": "glass",
    "width": 1440,
    "selector": "#bibleSearchInput::placeholder",
    "ratio": 4.27
  },
  {
    "screen": "library",
    "theme": "light",
    "width": 390,
    "selector": "#todayEntryCount",
    "ratio": 2
  },
  {
    "screen": "library",
    "theme": "light",
    "width": 390,
    "selector": "#shelfTrack > div.book-rig:nth-of-type(3) > div.book-front > div.cover-copy.cover-crime > small:nth-of-type(1)",
    "ratio": 4.14
  },
  {
    "screen": "library",
    "theme": "light",
    "width": 390,
    "selector": "#shelfTrack > div.book-rig:nth-of-type(3) > div.book-front > div.cover-copy.cover-crime > small:nth-of-type(2)",
    "ratio": 4.28
  },
  {
    "screen": "library",
    "theme": "light",
    "width": 390,
    "selector": "#shelfTrack > div.book-rig:nth-of-type(5) > div.book-front > div.cover-copy.cover-pride > small:nth-of-type(1)",
    "ratio": 4.02
  },
  {
    "screen": "library",
    "theme": "light",
    "width": 390,
    "selector": "#shelfTrack > div.book-rig:nth-of-type(5) > div.book-front > div.cover-copy.cover-pride > small:nth-of-type(2)",
    "ratio": 2.83
  },
  {
    "screen": "library",
    "theme": "light",
    "width": 390,
    "selector": "#libNote",
    "ratio": 4.46
  },
  {
    "screen": "library",
    "theme": "light",
    "width": 390,
    "selector": "#libProgressText",
    "ratio": 4.37
  },
  {
    "screen": "today",
    "theme": "default",
    "width": 390,
    "selector": "#todayCloudButton > span",
    "ratio": 2.6
  },
  {
    "screen": "today",
    "theme": "light",
    "width": 390,
    "selector": "#todayCloudButton > span",
    "ratio": 2.6
  },
  {
    "screen": "today",
    "theme": "sepia",
    "width": 390,
    "selector": "#todayCloudButton > span",
    "ratio": 2.6
  },
  {
    "screen": "today",
    "theme": "dark",
    "width": 390,
    "selector": "#todayCloudButton > span",
    "ratio": 2.6
  },
  {
    "screen": "today",
    "theme": "glass",
    "width": 390,
    "selector": "#todayCloudButton > span",
    "ratio": 2.6
  },
  {
    "screen": "reader",
    "theme": "default",
    "width": 390,
    "selector": "#readerPageBody > div.reader-page-note.sm-verified-source-note > details.sm-source-detail > summary > span.sm-source-short",
    "ratio": 3.98
  },
  {
    "screen": "reader",
    "theme": "default",
    "width": 390,
    "selector": "#readerPageBody > div.reader-page-note.sm-verified-source-note > details.sm-source-detail > summary > span.sm-source-more",
    "ratio": 4.39
  },
  {
    "screen": "reader",
    "theme": "default",
    "width": 390,
    "selector": "#readerPageBody > div.reader-page-note.sm-verified-source-note > details.sm-source-detail > div.sm-source-full > b",
    "ratio": 4.39
  },
  {
    "screen": "reader",
    "theme": "default",
    "width": 390,
    "selector": "#readerPageBody > div.reader-page-note.sm-verified-source-note > details.sm-source-detail > div.sm-source-full",
    "ratio": 3.91
  },
  {
    "screen": "reader",
    "theme": "light",
    "width": 390,
    "selector": "#readerPageBody > div.reader-page-note.sm-verified-source-note > details.sm-source-detail > summary > span.sm-source-short",
    "ratio": 3.98
  },
  {
    "screen": "reader",
    "theme": "light",
    "width": 390,
    "selector": "#readerPageBody > div.reader-page-note.sm-verified-source-note > details.sm-source-detail > summary > span.sm-source-more",
    "ratio": 4.39
  },
  {
    "screen": "reader",
    "theme": "light",
    "width": 390,
    "selector": "#readerPageBody > div.reader-page-note.sm-verified-source-note > details.sm-source-detail > div.sm-source-full > b",
    "ratio": 4.39
  },
  {
    "screen": "reader",
    "theme": "light",
    "width": 390,
    "selector": "#readerPageBody > div.reader-page-note.sm-verified-source-note > details.sm-source-detail > div.sm-source-full",
    "ratio": 3.91
  },
  {
    "screen": "reader",
    "theme": "sepia",
    "width": 390,
    "selector": "#readerPageBody > div.reader-page-note.sm-verified-source-note > details.sm-source-detail > summary > span.sm-source-short",
    "ratio": 3.98
  },
  {
    "screen": "reader",
    "theme": "sepia",
    "width": 390,
    "selector": "#readerPageBody > div.reader-page-note.sm-verified-source-note > details.sm-source-detail > summary > span.sm-source-more",
    "ratio": 4.39
  },
  {
    "screen": "reader",
    "theme": "sepia",
    "width": 390,
    "selector": "#readerPageBody > div.reader-page-note.sm-verified-source-note > details.sm-source-detail > div.sm-source-full > b",
    "ratio": 4.39
  },
  {
    "screen": "reader",
    "theme": "sepia",
    "width": 390,
    "selector": "#readerPageBody > div.reader-page-note.sm-verified-source-note > details.sm-source-detail > div.sm-source-full",
    "ratio": 3.91
  },
  {
    "screen": "reader",
    "theme": "dark",
    "width": 390,
    "selector": "#bibleSearchInput::placeholder",
    "ratio": 3.5
  },
  {
    "screen": "reader",
    "theme": "glass",
    "width": 390,
    "selector": "#readerPageBody > div.reader-page-note.sm-verified-source-note > details.sm-source-detail > summary > span.sm-source-short",
    "ratio": 3.76
  },
  {
    "screen": "reader",
    "theme": "glass",
    "width": 390,
    "selector": "#readerPageBody > div.reader-page-note.sm-verified-source-note > details.sm-source-detail > summary > span.sm-source-more",
    "ratio": 4.13
  },
  {
    "screen": "reader",
    "theme": "glass",
    "width": 390,
    "selector": "#readerPageBody > div.reader-page-note.sm-verified-source-note > details.sm-source-detail > div.sm-source-full > b",
    "ratio": 4.14
  },
  {
    "screen": "reader",
    "theme": "glass",
    "width": 390,
    "selector": "#readerPageBody > div.reader-page-note.sm-verified-source-note > details.sm-source-detail > div.sm-source-full",
    "ratio": 3.72
  },
  {
    "screen": "reader",
    "theme": "glass",
    "width": 390,
    "selector": "#bibleSearchInput::placeholder",
    "ratio": 4.3
  }
];

test('#8804 자동 대비 — 서재·오늘·읽기 × 5테마 × 1440·390 (main 비교)',async()=>{
 const fs=require('node:fs');
 const path=require('node:path');
 const themes=['default','light','sepia','dark','glass'];
 const all=[],failures=[];
 const rgb=s=>(s.match(/[0-9.]+/g)||[]).slice(0,3).map(Number);
 const lum=c=>c.map(v=>{v/=255;return v<=.04045?v/12.92:((v+.055)/1.055)**2.4})
   .reduce((sum,v,i)=>sum+v*[.2126,.7152,.0722][i],0);
 const contrast=(a,b)=>{const x=lum(a),y=lum(b);return (Math.max(x,y)+.05)/(Math.min(x,y)+.05)};
 for(const width of [1440,390]){
  const page=await open(width);
  try{
   for(const screen of ['library','today','reader']){
    if(screen==='today'){
     await page.locator('#todayEntry').click();
     await page.locator('#today.active').waitFor();
    }else if(screen==='reader'){
     await page.locator('#todayBack').click();
     await page.locator('#library.active').waitFor();
     await page.locator('#openBook').click();
     await page.locator('#index.active').waitFor();
     await page.evaluate(()=>{
      renderVolumes('new',{preserve:false});
      applyVolumeSelection('고린도전서',document.querySelector('[data-volume="고린도전서"]'));
     });
     await page.locator('#openChapter').click();
     await page.locator('#reader.active').waitFor();
     await page.waitForTimeout(1100);
    }
    for(const theme of themes){
     await page.evaluate(t=>{document.body.classList.remove('smr-theme-light','smr-theme-sepia','smr-theme-dark','smr-theme-glass');if(t!=='default')document.body.classList.add('smr-theme-'+t)},theme);
     await page.evaluate(()=>document.fonts.ready);
     await page.waitForTimeout(120);
     const samples=await page.evaluate(screen=>{
      const root=document.getElementById(screen),out=[];
      const hidden=e=>{
       let p=e;
       while(p){
        const s=getComputedStyle(p);
        if(s.display==='none'||s.visibility==='hidden'||Number(s.opacity)===0)return true;
        p=p.parentElement;
       }
       return false;
      };
      const selector=e=>{
       const pieces=[];
       for(let p=e;p&&p.nodeType===1;p=p.parentElement){
        if(p.id){pieces.unshift('#'+CSS.escape(p.id));break;}
        const classes=Array.from(p.classList).filter(s=>!/^active$|^on$|^is-active$|^smr-/.test(s)).slice(0,2);
        let part=p.tagName.toLowerCase()+classes.map(x=>'.'+CSS.escape(x)).join('');
        if(p.parentElement){
         const same=Array.from(p.parentElement.children).filter(x=>x.tagName===p.tagName && classes.every(c=>x.classList.contains(c)));
         if(same.length>1)part+=':nth-of-type('+ (Array.from(p.parentElement.children).filter(x=>x.tagName===p.tagName).indexOf(p)+1)+')';
        }
        pieces.unshift(part);
        if(p===root)break;
       }
       return pieces.join(' > ');
      };
      const walk=document.createTreeWalker(root,NodeFilter.SHOW_TEXT,{
       acceptNode(n){return n.textContent.trim()?NodeFilter.FILTER_ACCEPT:NodeFilter.FILTER_REJECT}
      });
      let n;
      while(n=walk.nextNode()){
       const el=n.parentElement;
       if(hidden(el))continue;
       const css=getComputedStyle(el);
       const c=css.color, font=Number.parseFloat(css.fontSize);
       const match=c.match(/rgba?\(([^)]+)\)/);if(!match)continue;
       const color=match[1].split(',').slice(0,3).map(Number);
       if(color.length!==3||color.some(v=>!Number.isFinite(v)))continue;
       const range=document.createRange();range.selectNodeContents(n);
       const rects=Array.from(range.getClientRects()).filter(r=>r.width>3&&r.height>3);
       for(const r of rects){
        if(r.bottom<0||r.top>document.documentElement.scrollHeight)continue;
        out.push({selector:selector(el),text:n.textContent.trim().slice(0,32),
         rect:{x:r.left,y:r.top+window.scrollY,w:r.width,h:r.height},
         color,font,large:font>=18});
       }
      }
      for(const el of root.querySelectorAll('input[placeholder],textarea[placeholder]')){
       if(hidden(el)||!el.getAttribute('placeholder'))continue;
       const style=getComputedStyle(el,'::placeholder'),rect=el.getBoundingClientRect();
       const m=style.color.match(/rgba?\(([^)]+)\)/);
       if(!m||rect.width<4||rect.height<4)continue;
       out.push({selector:selector(el)+'::placeholder',text:el.getAttribute('placeholder').slice(0,32),
        rect:{x:rect.left+8,y:rect.top+window.scrollY+rect.height*.3,w:Math.max(4,rect.width-16),h:Math.min(18,rect.height*.4)},
        color:m[1].split(',').slice(0,3).map(Number),font:parseFloat(style.fontSize),large:parseFloat(style.fontSize)>=18});
      }
      return out;
     },screen);
     // Chromium encodes gradients, alpha backgrounds and all stacked surfaces.
     const png=(await page.screenshot({fullPage:true,animations:'disabled'})).toString('base64');
     const measured=await page.evaluate(async({png,samples})=>{
      const img=new Image();
      img.src='data:image/png;base64,'+png;
      await img.decode();
      const canvas=document.createElement('canvas');canvas.width=img.width;canvas.height=img.height;
      const ctx=canvas.getContext('2d',{willReadFrequently:true});ctx.drawImage(img,0,0);
      const bytes=ctx.getImageData(0,0,img.width,img.height).data;
      const measured=[];
      for(const s of samples){
       const {x,y,w,h}=s.rect,groups=new Map();
       // Exclude foreground/antialias pixels by distance from CSS foreground.
       for(let iy=0;iy<7;iy++)for(let ix=0;ix<13;ix++){
        const px=Math.floor(x+w*(ix+.5)/13),py=Math.floor(y+h*(iy+.5)/7);
        if(px<0||py<0||px>=img.width||py>=img.height)continue;
        const k=(py*img.width+px)*4,clr=[bytes[k],bytes[k+1],bytes[k+2]];
        const dist=Math.hypot(...clr.map((v,i)=>v-s.color[i]));
        if(dist<37)continue;
        const key=clr.map(v=>Math.round(v/18)).join(',');
        let g=groups.get(key);if(!g){g={n:0,sum:[0,0,0]};groups.set(key,g)}
        g.n++;clr.forEach((v,i)=>g.sum[i]+=v);
       }
       let best=null;for(const g of groups.values())if(!best||g.n>best.n)best=g;
       if(!best)continue;
       measured.push({...s,bg:best.sum.map(v=>Math.round(v/best.n)),samples:best.n});
      }
      return measured;
     },{png,samples});
     // Multiple lines of the same selector use the minimum observed contrast.
     const group=new Map();
     for(const item of measured){
      const value=contrast(item.color,item.bg),minimum=item.large?3:4.5;
      const key=[screen,theme,width,item.selector].join('|');
      const prior=group.get(key);
      if(!prior||value<prior.ratio)group.set(key,{screen,theme,width,selector:item.selector,
       ratio:Number(value.toFixed(2)),required:minimum,
       text:item.text,font:item.font,
       foreground:item.color,background:item.bg});
     }
     for(const entry of group.values()){
      all.push(entry);
      if(entry.ratio+0.005<entry.required)failures.push(entry);
     }
     console.log('contrast',screen,theme,width,'elements',group.size,'below',Array.from(group.values()).filter(x=>x.ratio<x.required).length);
    }
   }
  }finally{await page.close();}
 }
 const report={version:1,base:BASE,entries:all,failures};
 if(process.env.BOOKAI_CONTRAST_OUTPUT){
  fs.mkdirSync(path.dirname(process.env.BOOKAI_CONTRAST_OUTPUT),{recursive:true});
  fs.writeFileSync(process.env.BOOKAI_CONTRAST_OUTPUT,JSON.stringify(report,null,2));
 }
 if(process.env.BOOKAI_CONTRAST_CAPTURE_MAIN){
  console.log('BASELINE_CAPTURE='+failures.length);
 }else{
  const baseline=process.env.BOOKAI_CONTRAST_BASELINE
    ?JSON.parse(fs.readFileSync(process.env.BOOKAI_CONTRAST_BASELINE,'utf8')).failures
    :BOOKAI_MAIN_ALLOWLIST_8804;
  const allowed=new Map(baseline.map(x=>[[x.screen,x.theme,x.width,x.selector].join('|'),x]));
  const regressions=failures.filter(x=>{
   const old=allowed.get([x.screen,x.theme,x.width,x.selector].join('|'));
   return !old || x.ratio<old.ratio-0.25;
  });
  console.log('BASELINE_ALLOWED='+baseline.length+' PR_LOW='+failures.length+' NEW_FAILURES='+regressions.length);
  if(regressions.length)console.log('REGRESSIONS',JSON.stringify(regressions.slice(0,50)));
  assert.equal(regressions.length,0,'main에 없거나 main보다 대비가 악화된 글자: '+JSON.stringify(regressions.slice(0,12)));
 }
});
