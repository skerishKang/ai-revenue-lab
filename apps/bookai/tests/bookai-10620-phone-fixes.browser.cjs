// #10620 브라우저 시험: 휴대폰 6가지 수정.
// 390x844, 360x740, 1440x900 · 글씨 '기본'과 '매우 크게'.
// 화면에 보이는 단추와 진짜 터치로만 움직이고, 자리 확인은 화면에 보이는 절 번호로 한다.
const {test,before,after}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const {chromium}=require(process.env.BOOKAI_PLAYWRIGHT||'playwright');
const base=process.env.B61_BASE_URL;
const CAPTURE=process.env.B61_CAPTURE_DIR||process.env.B10620_CAPTURE||'';
const ANSWER='읽은 범위만 보고 답합니다.';
const VIEWPORTS=[
  {name:'390',width:390,height:844,mobile:true},
  {name:'360',width:360,height:740,mobile:true},
  {name:'1440',width:1440,height:900,mobile:false}
];
const FONTS=[{value:'base',label:'기본'},{value:'xl',label:'매우 크게'}];
const METRICS={fix1:[],others:{}};
let browser;

function bibleChapter(code,no){
  return JSON.parse(fs.readFileSync(path.join(__dirname,'../public/content/bible-web',`book-${code}-chapter-${String(no).padStart(3,'0')}.json`),'utf8'));
}
function verseOf(row){
  return String(row?.locator?.verse??row?.verse_label??'').trim();
}
const GEN1=bibleChapter('GEN',1);
const PSA23=bibleChapter('PSA',23);
const PSA119=bibleChapter('PSA',119);
const AENEID1=JSON.parse(fs.readFileSync(path.join(__dirname,'../public/content/aeneid/book-01.json'),'utf8'));
const BOOKS=[
  {key:'psa23',kind:'bible',book:'시편',chapter:23,label:'시편 23장',lastVerse:verseOf(PSA23.passages.at(-1)),lastLocator:String(PSA23.passages.at(-1).canonical_locator||'')},
  {key:'gen1',kind:'bible',book:'창세기',chapter:1,label:'창세기 1장',lastVerse:verseOf(GEN1.passages.at(-1)),lastLocator:String(GEN1.passages.at(-1).canonical_locator||'')},
  {key:'psa119',kind:'bible',book:'시편',chapter:119,label:'시편 119장',lastVerse:verseOf(PSA119.passages.at(-1)),lastLocator:String(PSA119.passages.at(-1).canonical_locator||'')},
  {key:'aeneid1',kind:'book',marker:'아이네이스',label:'아이네이스',lastVerse:'',lastLocator:String(AENEID1.passages.at(-1).canonical_locator||'')}
];

before(async()=>{
  assert.ok(base,'B61_BASE_URL 이 필요합니다');
  assert.ok(['localhost','127.0.0.1'].includes(new URL(base).hostname),'기대값: 로컬 시험');
  browser=await chromium.launch({headless:true,executablePath:process.env.B61_CHROME_PATH});
});
after(async()=>{
  if(CAPTURE){
    fs.mkdirSync(CAPTURE,{recursive:true});
    fs.writeFileSync(path.join(CAPTURE,'bookai-10620-metrics.json'),JSON.stringify(METRICS,null,2));
  }
  await browser?.close();
});

async function openApp(t,v){
  const context=await browser.newContext({
    viewport:{width:v.width,height:v.height},locale:'ko-KR',reducedMotion:'reduce',
    hasTouch:true,isMobile:v.mobile
  });
  t.after(()=>context.close());
  const p=await context.newPage();
  p.setDefaultTimeout(20000);
  const requests=[];
  const baseOrigin=new URL(base).origin;
  await context.route('**/*',route=>{
    const req=route.request();
    const u=new URL(req.url());
    if(u.origin!==baseOrigin)return route.abort();
    if(u.pathname==='/api/storymemory-ai'){
      let body=null;
      try{body=req.postDataJSON();}catch(_){}
      requests.push({body,bytes:Buffer.byteLength(req.postData()||'')});
      return route.fulfill({status:200,contentType:'application/json',body:JSON.stringify({ok:true,answer:ANSWER})});
    }
    return route.continue();
  });
  await p.goto(base,{waitUntil:'domcontentloaded'});
  await p.waitForFunction(()=>window.BookAIReady,{timeout:30000});
  await p.evaluate(()=>window.BookAIReady);
  await p.waitForTimeout(300);
  const cdp=await context.newCDPSession(p);
  const tap=async locator=>{
    await locator.waitFor({state:'visible'});
    await locator.tap();
  };
  return {context,p,cdp,tap,v,requests};
}

async function shot(ctx,name){
  if(!CAPTURE)return;
  fs.mkdirSync(CAPTURE,{recursive:true});
  await ctx.p.screenshot({path:path.join(CAPTURE,`${name}-${ctx.v.name}.png`),animations:'disabled'});
}

async function openSettings(ctx){
  const {p,tap}=ctx;
  if(await p.evaluate(()=>document.body.classList.contains('smr-open')))return;
  await tap(p.locator('#smalOverflowBtn'));
  await p.waitForTimeout(80);
  await tap(p.locator('.srsg-btn'));
  await p.waitForSelector('#smReaderSettingsPanel');
  await p.waitForFunction(()=>document.body.classList.contains('smr-open'));
  await p.waitForTimeout(80);
}
async function closeSettings(ctx){
  const {p,tap}=ctx;
  if(!(await p.evaluate(()=>document.body.classList.contains('smr-open'))))return;
  await tap(p.locator('.srsg-x'));
  await p.waitForFunction(()=>!document.body.classList.contains('smr-open'));
  await p.waitForTimeout(100);
}
async function setFont(ctx,value){
  const {p,tap}=ctx;
  await openSettings(ctx);
  await tap(p.locator(`.srsg-seg[data-field="fontSize"] button[data-value="${value}"]`));
  await p.waitForTimeout(500);
  await closeSettings(ctx);
  await p.waitForTimeout(250);
}
async function setViewMode(ctx,mode){
  const {p,tap}=ctx;
  await openSettings(ctx);
  await tap(p.locator(`[data-field="viewMode"] button[data-value="${mode}"]`));
  if(mode==='flow'){
    await p.waitForFunction(()=>document.getElementById('reader').classList.contains('flow-mode')&&document.querySelectorAll('#readerPageBody .reader-flow-section').length>0,{timeout:15000});
  }else{
    await p.waitForFunction(()=>!document.getElementById('reader').classList.contains('flow-mode')&&/^페이지/.test(document.getElementById('readerPageCount')?.textContent||''),{timeout:15000});
  }
  await closeSettings(ctx);
  await p.waitForTimeout(mode==='flow'?350:200);
}

async function openBookUI(ctx,book){
  const {p,tap}=ctx;
  if(book.kind==='bible'){
    await tap(p.locator('#openBook'));
    await p.waitForSelector('#index.active',{timeout:15000});
    await p.waitForTimeout(250);
    await tap(p.locator('#bookNamePick'));
    await p.waitForSelector('#sm7573BookPicker');
    const btn=p.locator('.sm7573-book-btn',{hasText:new RegExp(`^${book.book}$`)});
    await btn.scrollIntoViewIfNeeded();
    await tap(btn);
    await p.waitForSelector('#sm7573ChapterGrid');
    await tap(p.locator('#sm7573ChapterGrid .sm7573-grid-cell').nth(book.chapter-1));
    await p.waitForSelector('#reader.active',{timeout:20000});
    await p.waitForFunction(lbl=>__smCurrentReaderLabel===lbl,book.label,{timeout:15000});
    await p.waitForSelector('#readerPageBody .verse',{timeout:20000});
    await p.waitForTimeout(550);
  }else{
    for(let i=0;i<12;i++){
      const title=await p.evaluate(()=>document.getElementById('libTitle')?.textContent||'');
      if(title===book.marker)break;
      await tap(p.locator('#nextBook'));
      await p.waitForTimeout(180);
    }
    await p.waitForFunction(title=>document.getElementById('libTitle')?.textContent===title,book.marker,{timeout:10000});
    await p.waitForTimeout(250);
    await tap(p.locator('#openBook'));
    await p.waitForSelector('#reader.active',{timeout:20000});
    await p.waitForSelector('#readerPageBody .verse',{timeout:20000});
    await p.waitForTimeout(800);
  }
}

async function toLibrary(ctx,book){
  const {p,tap}=ctx;
  if(await p.evaluate(()=>document.getElementById('library')?.classList.contains('active')))return;
  await tap(p.locator('#v2ChapterChip'));
  if(book.kind==='bible'){
    await p.waitForSelector('#sm7573ChapterGrid',{timeout:10000});
    await tap(p.locator('.sm7573-grid-otherbooks'));
    await p.waitForSelector('#index.active',{timeout:15000});
    await p.waitForTimeout(200);
    await tap(p.locator('#index [data-back="library"]'));
  }
  await p.waitForSelector('#library.active',{timeout:15000});
  await p.waitForTimeout(350);
}

async function openAi(ctx){
  const {p,tap,v}=ctx;
  if(await p.evaluate(()=>document.body.classList.contains('ai-open')))return;
  if(v.mobile)await tap(p.locator('#mobileDock button[data-mobile="ai"]'));
  else await tap(p.locator('#aiRailTab'));
  await p.waitForSelector('body.ai-open',{timeout:10000});
  await p.waitForTimeout(250);
}
async function closeAi(ctx){
  const {p,tap}=ctx;
  if(!(await p.evaluate(()=>document.body.classList.contains('ai-open'))))return;
  await tap(p.locator('.ai-panel .sheet-close'));
  await p.waitForFunction(()=>!document.body.classList.contains('ai-open'));
  await p.waitForTimeout(200);
}

async function touchDrag(ctx,distance){
  const {p,cdp}=ctx;
  const r=await p.evaluate(()=>{
    const inner=document.querySelector('.paper-inner');
    const b=inner.getBoundingClientRect();
    return {x:Math.round(b.left+b.width/2),top:Math.round(b.top),bottom:Math.round(b.bottom),h:b.height};
  });
  const dir=distance>0?1:-1;
  const y0=Math.round(r.top+r.h*(dir>0?0.78:0.22));
  const travel=dir>0?Math.max(20,y0-(r.top+24)):Math.max(20,(r.bottom-24)-y0);
  const dist=Math.max(12,Math.min(Math.abs(distance),Math.round(Math.min(travel,r.h*0.58))));
  const y1=Math.round(y0-dir*dist);
  await cdp.send('Input.dispatchTouchEvent',{type:'touchStart',touchPoints:[{x:r.x,y:y0,id:1}]});
  const steps=7;
  for(let i=1;i<=steps;i++){
    await cdp.send('Input.dispatchTouchEvent',{type:'touchMove',touchPoints:[{x:r.x,y:Math.round(y0+(y1-y0)*i/steps),id:1}]});
    await p.waitForTimeout(28);
  }
  await p.waitForTimeout(90);
  await cdp.send('Input.dispatchTouchEvent',{type:'touchEnd',touchPoints:[]});
  await p.waitForTimeout(170);
}

async function flowState(p){
  return p.evaluate(()=>{
    const inner=document.querySelector('.paper-inner');
    const ir=inner.getBoundingClientRect();
    const max=Math.max(0,inner.scrollHeight-inner.clientHeight);
    const sections=[...document.querySelectorAll('#readerPageBody .reader-flow-section')];
    const items=[...document.querySelectorAll('#readerPageBody [data-source-locator]')].map(el=>{
      const r=el.getBoundingClientRect();
      const text=String(el.textContent||'').replace(/\s+/g,' ').trim();
      return {loc:el.getAttribute('data-source-locator')||'',vn:(el.querySelector('.vn')?.textContent||'').trim(),
        top:Math.round(r.top-ir.top),bottom:Math.round(r.bottom-ir.top),
        visible:r.height>0&&r.width>0&&r.bottom>ir.top+1&&r.top<ir.bottom-1,text:text.slice(0,32)};
    });
    const line=26;
    const upper=items.find(it=>it.visible&&it.top<=line&&it.bottom>line)||items.find(it=>it.visible)||items[0]||{};
    return {scrollTop:inner.scrollTop,max,ratio:inner.scrollTop/Math.max(1,max),
      idx:(typeof readerPageIndex==='number'?readerPageIndex:null),
      sections:sections.length,count:(document.getElementById('readerPageCount')?.textContent||'').trim(),
      items,upper,last:items[items.length-1]||{}};
  });
}
async function pageState(p){
  return p.evaluate(()=>{
    const inner=document.querySelector('.paper-inner');
    const ir=inner.getBoundingClientRect();
    const items=[...document.querySelectorAll('#readerPageBody [data-source-locator]')].map(el=>{
      const r=el.getBoundingClientRect();
      return {loc:el.getAttribute('data-source-locator')||'',vn:(el.querySelector('.vn')?.textContent||'').trim(),
        visible:r.height>0&&r.width>0&&r.bottom>ir.top+1&&r.top<ir.bottom-1,
        text:String(el.textContent||'').replace(/\s+/g,' ').trim().slice(0,32)};
    });
    return {flow:document.getElementById('reader').classList.contains('flow-mode'),
      idx:(typeof readerPageIndex==='number'?readerPageIndex:null),
      count:(document.getElementById('readerPageCount')?.textContent||'').trim(),items};
  });
}
async function scrollFlowTo(ctx,target){
  const {p}=ctx;
  for(let i=0;i<140;i++){
    const st=await flowState(p);
    if(st.max<=0)return st;
    if(target==='end'){
      if(st.scrollTop>=st.max-1)return st;
      await touchDrag(ctx,Math.max(60,st.max-st.scrollTop+25));
    }else{
      const want=target*st.max;
      if(target===0.5){if(st.ratio>=0.3&&st.ratio<=0.7)return st;}
      else if(Math.abs(st.scrollTop-want)<=Math.max(4,st.max*0.03))return st;
      await touchDrag(ctx,want-st.scrollTop);
    }
  }
  return flowState(p);
}
function expectedFor(book,pos,st){
  if(pos==='end')return {vn:book.lastVerse,loc:book.lastLocator,source:'끝(마지막 절)'};
  return {vn:st.upper.vn,loc:st.upper.loc,source:'윗부분',text:st.upper.text};
}
function visibleMatch(items,book,exp){
  if(book.kind==='bible')return items.filter(it=>it.visible&&it.vn&&it.vn===exp.vn);
  return items.filter(it=>it.visible&&it.loc===exp.loc);
}
function labelOf(book,exp){
  return book.kind==='bible'?(exp.vn?`${exp.vn}절`:'(없음)'):`${String(exp.loc).split(':').slice(3).join(':')||exp.loc}`;
}

for(const v of VIEWPORTS){
  for(const font of FONTS){
    test(`#10620-1 이어 보기→쪽 보기 자리 유지 ${v.name} ${font.label}`,{timeout:900000},async t=>{
      for(const book of BOOKS){
        const ctx=await openApp(t,v);
        const {p,tap,requests}=ctx;
        await openBookUI(ctx,book);
        await setFont(ctx,font.value);
        await setViewMode(ctx,'flow');
        await scrollFlowTo(ctx,0);
        const row={book:book.key,viewport:v.name,font:font.label,positions:{}};
        const checkPage=async(pos,exp,pre)=>{
          await setViewMode(ctx,'page');
          const pg=await pageState(p);
          assert.equal(pg.flow,false,`${v.name} ${font.label} ${book.label} ${pos} 쪽 보기`);
          const hit=visibleMatch(pg.items,book,exp);
          assert.ok(hit.length>0,`${v.name} ${font.label} ${book.label} ${pos}: 이어 보기 ${labelOf(book,exp)} 이 쪽 화면에 있어야 한다. 보임=${JSON.stringify(pg.items.filter(x=>x.visible).map(x=>x.vn||x.loc))} 쪽=${JSON.stringify({idx:pg.idx,count:pg.count})} 이어=${JSON.stringify(pre?{ratio:Math.round(pre.ratio*100)/100,top:pre.scrollTop,max:pre.max,idx:pre.idx,upper:pre.upper,last:pre.last}:null)} 쪽idx=${pg.idx}`);
          row.positions[pos]={from:labelOf(book,exp),fromLoc:exp.loc,to:hit.map(x=>x.vn?`${x.vn}절`:x.loc),page:pg.count};
        };
        // 처음
        let st=await flowState(p);
        let exp=expectedFor(book,'start',st);
        assert.ok(book.kind!=='bible'||exp.vn,`${v.name} ${font.label} ${book.label} 처음 보이는 절 번호`);
        await checkPage('start',exp,st);
        // 가운데
        await setViewMode(ctx,'flow');
        await scrollFlowTo(ctx,0.5);
        st=await flowState(p);
        exp=expectedFor(book,'middle',st);
        assert.ok(book.kind!=='bible'||exp.vn,`${v.name} ${font.label} ${book.label} 가운데 보이는 절 번호`);
        await checkPage('middle',exp,st);
        // 끝
        await setViewMode(ctx,'flow');
        await scrollFlowTo(ctx,'end');
        await p.waitForTimeout(400);
        st=await flowState(p);
        assert.ok(st.max<=0||st.scrollTop>=st.max-1,`${v.name} ${font.label} ${book.label} 끝까지 내림`);
        if(st.max>0)assert.ok(st.last.visible,`${v.name} ${font.label} ${book.label} 끝에서 마지막 절 보임`);
        exp=expectedFor(book,'end',st);
        if(v.name==='390'&&font.value==='xl'){
          await openAi(ctx);
          const before=requests.length;
          await tap(p.locator('.ai-panel .quick button').first());
          await p.waitForFunction(()=>document.querySelectorAll('#chatThread .msg.ai:not(.sm-pending) .md-body').length>0,{timeout:15000});
          await p.waitForTimeout(200);
          assert.ok(requests.length>before,`${book.label} AI 요청이 나가야 한다`);
          const packet=requests.at(-1).body?.packet;
          const locs=(packet?.source_passages||[]).map(x=>String(x.canonical_locator||x.canonicalLocator||''));
          assert.ok(locs.includes(book.lastLocator),`${book.label} AI 보내는 범위에 마지막 절 ${book.lastLocator} 포함 (${JSON.stringify(locs)})`);
          row.aiLastLocator=book.lastLocator;
          await closeAi(ctx);
        }
        await checkPage('end',exp,st);
        // 쪽 보기→이어 보기→쪽 보기 3번 되풀이해도 자리가 밀리지 않음
        const cycle=[];
        for(let i=0;i<3;i++){
          await setViewMode(ctx,'flow');
          const f=await flowState(p);
          assert.ok(book.kind!=='bible'||f.last.vn===book.lastVerse||f.max<=0||f.scrollTop>=f.max-1,`${v.name} ${font.label} ${book.label} 되풀이 ${i+1} 이어 보기 끝`);
          await setViewMode(ctx,'page');
          const pg=await pageState(p);
          const hit=visibleMatch(pg.items,book,exp);
          assert.ok(hit.length>0,`${v.name} ${font.label} ${book.label} 되풀이 ${i+1}: 마지막 절 ${labelOf(book,exp)} 이 쪽 화면에 있어야 한다. 보임=${JSON.stringify(pg.items.filter(x=>x.visible).map(x=>x.vn||x.loc))}`);
          cycle.push({cycle:i+1,visible:hit.map(x=>x.vn?`${x.vn}절`:x.loc),page:pg.count});
        }
        row.cycles=cycle;
        // 이어 보기로 다시 열었을 때 자리 그대로
        await setViewMode(ctx,'flow');
        await scrollFlowTo(ctx,0.5);
        const midFlow=await flowState(p);
        const midExp={loc:midFlow.upper.loc,vn:midFlow.upper.vn,ratio:midFlow.ratio};
        const midLabel=book.kind==='bible'?`${midExp.vn}절`:midExp.loc;
        await p.waitForTimeout(300);
        await p.reload({waitUntil:'domcontentloaded'});
        await p.waitForFunction(()=>window.BookAIReady,{timeout:30000});
        await p.evaluate(()=>window.BookAIReady);
        await p.waitForTimeout(450);
        await p.waitForSelector('#library.active',{timeout:15000});
        await p.waitForTimeout(300);
        assert.match(await p.locator('#openBook').innerText(),/계속 읽기/,`${v.name} ${font.label} ${book.label} 이어 보기 다시 열기 단추`);
        await tap(p.locator('#openBook'));
        await p.waitForSelector('#reader.active',{timeout:20000});
        await p.waitForFunction(()=>document.getElementById('reader').classList.contains('flow-mode')&&document.querySelectorAll('#readerPageBody .reader-flow-section').length>0,{timeout:20000});
        await p.waitForTimeout(800);
        const reopened=await flowState(p);
        assert.ok(Math.abs(reopened.ratio-midExp.ratio)<=0.03,`${v.name} ${font.label} ${book.label} 다시 열기 비율 ${midExp.ratio} → ${reopened.ratio}`);
        assert.equal(reopened.upper.loc,midExp.loc,`${v.name} ${font.label} ${book.label} 다시 열기 윗부분 절 ${midLabel} → ${book.kind==='bible'?reopened.upper.vn+'절':reopened.upper.loc}`);
        row.reopen={saved:midLabel,reopened:book.kind==='bible'?`${reopened.upper.vn}절`:reopened.upper.loc,ratio:Math.round(reopened.ratio*100)/100};
        METRICS.fix1.push(row);
        await ctx.context.close();
      }
    });
  }
}

async function overflowVisible(p){
  return p.evaluate(()=>{
    const b=document.getElementById('smalOverflowBtn');
    if(!b)return false;
    const r=b.getBoundingClientRect();
    return getComputedStyle(b).display!=='none'&&r.width>0&&r.height>0;
  });
}
async function openFreshGenesis(ctx){
  const {p,tap}=ctx;
  await tap(p.locator('#openBook'));
  await p.waitForSelector('#index.active',{timeout:15000});
  await p.waitForTimeout(250);
  await tap(p.locator('#openChapter'));
  await p.waitForSelector('#reader.active',{timeout:20000});
  await p.waitForFunction(()=>__smCurrentReaderLabel==='창세기 1장',{timeout:15000});
  await p.waitForSelector('#readerPageBody .verse',{timeout:20000});
  await p.waitForTimeout(900);
}
async function openFeedback(ctx){
  const {p,tap}=ctx;
  if(!(await p.evaluate(()=>document.getElementById('library')?.classList.contains('active')))){
    await p.waitForSelector('#library.active',{timeout:15000});
  }
  await tap(p.locator('#libOverflow'));
  await p.waitForTimeout(200);
  const item=p.locator('#libOverflowMenu .bookai-feedback-menu-item').filter({hasText:'의견 보내기'});
  await tap(item);
  await p.waitForSelector('#bookaiFeedbackDialog[open]',{timeout:10000});
  await p.waitForTimeout(180);
}

for(const v of VIEWPORTS){
  for(const font of FONTS){
    test(`#10620-2 창 열림 동안 ⋯ 숨김 ${v.name} ${font.label}`,{timeout:300000},async t=>{
      const ctx=await openApp(t,v);
      const {p,tap}=ctx;
      await openFreshGenesis(ctx);
      await setFont(ctx,font.value);
      assert.equal(await overflowVisible(p),true,`${v.name} ${font.label} 처음 ⋯ 보임`);
      await openSettings(ctx);
      if(v.mobile){
        assert.equal(await overflowVisible(p),false,`${v.name} ${font.label} 설정 열림 동안 ⋯ 숨김`);
        await shot(ctx,`10620-fix2-settings-hidden-${font.value}`);
        await closeSettings(ctx);
        assert.equal(await overflowVisible(p),true,`${v.name} ${font.label} 설정 닫으면 ⋯ 바로 보임`);
        await tap(p.locator('#mobileDock button[data-mobile="memory"]'));
        await p.waitForFunction(()=>document.body.classList.contains('memory-open'));
        await p.waitForTimeout(200);
        assert.equal(await overflowVisible(p),false,`${v.name} ${font.label} 기억 창 열림 동안 ⋯ 숨김`);
        await shot(ctx,`10620-fix2-memory-hidden-${font.value}`);
        await tap(p.locator('.memory-rail .sheet-close'));
        await p.waitForFunction(()=>!document.body.classList.contains('memory-open'));
        assert.equal(await overflowVisible(p),true,`${v.name} ${font.label} 기억 창 닫으면 ⋯ 바로 보임`);
        await tap(p.locator('#mobileDock button[data-mobile="ai"]'));
        await p.waitForSelector('body.ai-open');
        await p.waitForTimeout(200);
        assert.equal(await overflowVisible(p),false,`${v.name} ${font.label} AI 질문 창 열림 동안 ⋯ 숨김`);
        await shot(ctx,`10620-fix2-ai-hidden-${font.value}`);
        await tap(p.locator('.ai-panel .sheet-close'));
        await p.waitForFunction(()=>!document.body.classList.contains('ai-open'));
        assert.equal(await overflowVisible(p),true,`${v.name} ${font.label} AI 질문 창 닫으면 ⋯ 바로 보임`);
      }else{
        assert.equal(await overflowVisible(p),true,`${v.name} ${font.label} PC 설정 열림 중 ⋯ 그대로`);
        await shot(ctx,`10620-fix2-pc-${font.value}`);
        await closeSettings(ctx);
        await tap(p.locator('#memoryRailTab'));
        await p.waitForFunction(()=>document.body.classList.contains('memory-open'));
        await p.waitForTimeout(200);
        assert.equal(await overflowVisible(p),true,`${v.name} ${font.label} PC 기억 창 열림 중 ⋯ 그대로`);
        await tap(p.locator('.memory-rail .sheet-close'));
        await p.waitForFunction(()=>!document.body.classList.contains('memory-open'));
        await tap(p.locator('#aiRailTab'));
        await p.waitForSelector('body.ai-open');
        await p.waitForTimeout(200);
        assert.equal(await overflowVisible(p),true,`${v.name} ${font.label} PC AI 질문 창 열림 중 ⋯ 그대로`);
        await tap(p.locator('.ai-panel .sheet-close'));
        await p.waitForFunction(()=>!document.body.classList.contains('ai-open'));
      }
      METRICS.others[`fix2-${v.name}-${font.label}`]={mobile:v.mobile};
    });

    test(`#10620-3 고른 테마 표시와 aria-pressed ${v.name} ${font.label}`,{timeout:300000},async t=>{
      const ctx=await openApp(t,v);
      const {p,tap}=ctx;
      await openFreshGenesis(ctx);
      await setFont(ctx,font.value);
      await openSettings(ctx);
      const readThemes=()=>p.evaluate(()=>[...document.querySelectorAll('.srsg-sw button')].map(b=>{
        const r=b.getBoundingClientRect();
        return {value:b.dataset.value,label:b.title,on:b.classList.contains('on'),
          pressed:b.getAttribute('aria-pressed'),after:getComputedStyle(b,'::after').content,
          bg:getComputedStyle(b).backgroundColor,w:Math.round(r.width),h:Math.round(r.height)};
      }));
      let themes=await readThemes();
      assert.equal(themes.length,5,`${v.name} ${font.label} 테마 5개`);
      assert.equal(themes.filter(x=>x.on).length,1,`${v.name} ${font.label} 고른 테마 하나 표시`);
      const selected=themes.find(x=>x.on);
      assert.equal(selected.pressed,'true',`${v.name} ${font.label} 고른 테마 aria-pressed true`);
      assert.ok(String(selected.after).includes('✓'),`${v.name} ${font.label} 고른 테마 ✓ 표시 (${selected.after})`);
      for(const x of themes.filter(x=>!x.on)){
        assert.equal(x.pressed,'false',`${v.name} ${font.label} 안 고른 테마 ${x.value} aria-pressed false`);
        assert.equal(String(x.after).includes('✓'),false,`${v.name} ${font.label} 안 고른 테마 ${x.value} ✓ 없음 (${x.after})`);
      }
      assert.equal(themes.find(x=>x.value==='dark').bg,'rgb(38, 32, 25)',`${v.name} ${font.label} 어둡게 색 견본 그대로`);
      assert.equal(themes.find(x=>x.value==='default').bg,'rgb(255, 253, 248)',`${v.name} ${font.label} 기본 색 견본 그대로`);
      await tap(p.locator('.srsg-sw button[data-value="dark"]'));
      await p.waitForTimeout(200);
      themes=await readThemes();
      const dark=themes.find(x=>x.value==='dark');
      assert.equal(dark.on,true,`${v.name} ${font.label} 어둡게 고름`);
      assert.equal(dark.pressed,'true',`${v.name} ${font.label} 어둡게 aria-pressed`);
      assert.ok(String(dark.after).includes('✓'),`${v.name} ${font.label} 어둡게 ✓ (${dark.after})`);
      assert.equal(themes.find(x=>x.value==='default').pressed,'false',`${v.name} ${font.label} 기본 물러남`);
      assert.equal(String(themes.find(x=>x.value==='default').after).includes('✓'),false,`${v.name} ${font.label} 기본 ✓ 없음`);
      assert.ok(await p.evaluate(()=>document.body.classList.contains('smr-theme-dark')),`${v.name} ${font.label} 어둡게 적용`);
      await shot(ctx,`10620-fix3-theme-${font.value}`);
      await tap(p.locator('.srsg-sw button[data-value="default"]'));
      await p.waitForTimeout(150);
      await closeSettings(ctx);
      METRICS.others[`fix3-${v.name}-${font.label}`]={selected:selected.value};
    });
  }
}

async function toIndexFromReader(ctx){
  const {p,tap}=ctx;
  await tap(p.locator('#v2ChapterChip'));
  await p.waitForSelector('#sm7573ChapterGrid',{timeout:10000});
  await tap(p.locator('.sm7573-grid-otherbooks'));
  await p.waitForSelector('#index.active',{timeout:15000});
  await p.waitForTimeout(250);
}

for(const v of VIEWPORTS){
  for(const font of FONTS){
    test(`#10620-4 책 이름으로 고르기 제목 안 잘림 ${v.name} ${font.label}`,{timeout:300000},async t=>{
      const ctx=await openApp(t,v);
      const {p,tap}=ctx;
      await openFreshGenesis(ctx);
      await setFont(ctx,font.value);
      await toIndexFromReader(ctx);
      await tap(p.locator('#bookNamePick'));
      await p.waitForSelector('#sm7573BookPicker');
      await p.waitForTimeout(200);
      const info=await p.evaluate(()=>{
        const labels=[...document.querySelectorAll('.sm7573-books-label')];
        const firstBtn=document.querySelector('.sm7573-book-btn');
        const section=labels[0]?.closest('.sm7573-books-section');
        return labels.map(label=>{
          const lr=label.getBoundingClientRect();
          const rg=document.createRange();rg.selectNodeContents(label);
          const rects=[...rg.getClientRects()].filter(r=>r.width>0&&r.height>0);
          const textTop=Math.min(...rects.map(r=>r.top)),textBottom=Math.max(...rects.map(r=>r.bottom));
          const sec=label.closest('.sm7573-books-section');
          const btn=sec?.querySelector('.sm7573-book-btn');
          const br=btn?btn.getBoundingClientRect():null;
          return {text:label.textContent.trim(),h:Math.round(lr.height*10)/10,top:Math.round(lr.top*10)/10,bottom:Math.round(lr.bottom*10)/10,
            textTop:Math.round(textTop*10)/10,textBottom:Math.round(textBottom*10)/10,
            btnTop:br?Math.round(br.top*10)/10:null,gapToButton:br?Math.round((br.top-textBottom)*10)/10:null,
            clipped:br?textBottom>br.top+0.5:false};
        });
      });
      assert.deepEqual(info.map(x=>x.text),['구약 39권','신약 27권'],`${v.name} ${font.label} 제목 글자`);
      for(const x of info){
        assert.equal(x.clipped,false,`${v.name} ${font.label} ${x.text} 글자 잘림 없음 ${JSON.stringify(x)}`);
        assert.ok(x.h>=18,`${v.name} ${font.label} ${x.text} 높이 ${x.h} (18 이상)`);
        assert.ok(x.gapToButton>=4,`${v.name} ${font.label} ${x.text} 글자 아래와 책 단추 사이 ${x.gapToButton}px (4 이상)`);
      }
      await shot(ctx,`10620-fix4-bookpicker-${font.value}`);
      METRICS.others[`fix4-${v.name}-${font.label}`]=info;
    });

    test(`#10620-5 읽던 장 표시와 닫기 오른쪽 끝 ${v.name} ${font.label}`,{timeout:300000},async t=>{
      const ctx=await openApp(t,v);
      const {p,tap}=ctx;
      const psalm=BOOKS[0];
      await openBookUI(ctx,psalm);
      await setFont(ctx,font.value);
      await p.waitForTimeout(400);
      await toIndexFromReader(ctx);
      await tap(p.locator('#bookNamePick'));
      await p.waitForSelector('#sm7573BookPicker');
      const btn=p.locator('.sm7573-book-btn',{hasText:/^시편$/});
      await btn.scrollIntoViewIfNeeded();
      await tap(btn);
      await p.waitForSelector('#sm7573ChapterGrid');
      await p.waitForTimeout(200);
      const grid=await p.evaluate(()=>{
        const g=document.getElementById('sm7573ChapterGrid');
        const card=g.querySelector('.sm7573-grid-card').getBoundingClientRect();
        const x=g.querySelector('.sm7573-grid-x').getBoundingClientRect();
        const note=g.querySelector('.sm7573-grid-reading');
        const on=g.querySelector('.sm7573-grid-cell.on');
        return {note:note?note.textContent.trim():'',noteVisible:!!(note&&note.getClientRects().length),
          onText:on?on.textContent.trim():'',x:{left:x.left,right:x.right,top:x.top,bottom:x.bottom,width:x.width,height:x.height},
          card:{left:card.left,right:card.right,width:card.width}};
      });
      assert.equal(grid.note,'읽던 장: 23장',`${v.name} ${font.label} 읽던 장 안내`);
      assert.equal(grid.noteVisible,true,`${v.name} ${font.label} 읽던 장 안내 보임`);
      assert.equal(grid.onText,'23',`${v.name} ${font.label} 고른 장 23`);
      assert.ok(grid.x.right>=grid.card.right-24,`${v.name} ${font.label} 닫기 단추 오른쪽 끝 (${JSON.stringify(grid.x)} card ${JSON.stringify(grid.card)})`);
      assert.ok(grid.x.left>grid.card.left+grid.card.width*0.5,`${v.name} ${font.label} 닫기 단추 오른쪽 절반`);
      assert.ok(grid.x.width>=44&&grid.x.height>=44,`${v.name} ${font.label} 닫기 단추 44px`);
      await shot(ctx,`10620-fix5-grid-${font.value}`);
      METRICS.others[`fix5-${v.name}-${font.label}`]=grid;
    });

    test(`#10620-6 의견 화면 정보 글자 누름과 44px ${v.name} ${font.label}`,{timeout:300000},async t=>{
      const ctx=await openApp(t,v);
      const {p,tap}=ctx;
      await openFreshGenesis(ctx);
      await setFont(ctx,font.value);
      await toLibrary(ctx,BOOKS[1]);
      await openFeedback(ctx);
      const before=await p.evaluate(()=>{
        const label=document.querySelector('.bookai-feedback-screen-label');
        const input=document.getElementById('bookaiFeedbackScreen');
        const text=document.querySelector('.bookai-feedback-screen-text');
        const lr=label.getBoundingClientRect(),ir=input.getBoundingClientRect(),tr=text.getBoundingClientRect();
        return {label:{w:lr.width,h:lr.height,top:lr.top,bottom:lr.bottom},input:{w:ir.width,h:ir.height},text:{w:tr.width,h:tr.height,top:tr.top,bottom:tr.bottom},checked:input.checked};
      });
      assert.ok(before.label.h>=44,`${v.name} ${font.label} 화면 정보 누르는 자리 높이 ${before.label.h} (44 이상)`);
      assert.ok(before.input.w>=20&&before.input.h>=20,`${v.name} ${font.label} 네모 크기 ${before.input.w}x${before.input.h}`);
      assert.equal(before.checked,false,`${v.name} ${font.label} 처음 안 켜짐`);
      await tap(p.locator('.bookai-feedback-screen-text'));
      assert.equal(await p.evaluate(()=>document.getElementById('bookaiFeedbackScreen').checked),true,`${v.name} ${font.label} 글자를 눌러도 켜짐`);
      await tap(p.locator('.bookai-feedback-screen-text'));
      assert.equal(await p.evaluate(()=>document.getElementById('bookaiFeedbackScreen').checked),false,`${v.name} ${font.label} 다시 누르면 꺼짐`);
      await tap(p.locator('.bookai-feedback-screen-text'));
      await shot(ctx,`10620-fix6-feedback-${font.value}`);
      METRICS.others[`fix6-${v.name}-${font.label}`]=before;
      await tap(p.locator('#bookaiFeedbackClose'));
      await p.waitForFunction(()=>!document.getElementById('bookaiFeedbackDialog').open);
    });
  }
}

/* #10620-7: 장 고르기의 안내 글은 읽은 기록이 있을 때만 나오고,
   책을 읽는 중에 연 고르기에서는 '지금 읽는 장' 이라고 적는다. */
test('#10620-7 읽던 장 안내와 지금 읽는 장',{timeout:300000},async t=>{
  const v=VIEWPORTS[0];
  const ctx=await openApp(t,v);
  const {p,tap}=ctx;
  const gridInfo=()=>p.evaluate(()=>{
    const g=document.getElementById('sm7573ChapterGrid');
    const note=g.querySelector('.sm7573-grid-reading');
    return {hasNote:!!note,note:note?note.textContent.trim():'',
      cardText:g.querySelector('.sm7573-grid-card').textContent,
      on:[...g.querySelectorAll('.sm7573-grid-cell.on')].map(x=>x.textContent.trim()),
      current:g.querySelectorAll('.sm7573-grid-cell[aria-current="true"]').length};
  });
  const openByName=async name=>{
    await tap(p.locator('#bookNamePick'));
    await p.waitForSelector('#sm7573BookPicker');
    const btn=p.locator('.sm7573-book-btn',{hasText:new RegExp(`^${name}$`)});
    await btn.scrollIntoViewIfNeeded();
    await tap(btn);
    await p.waitForSelector('#sm7573ChapterGrid');
    await p.waitForTimeout(220);
    return gridInfo();
  };
  const closeGrid=async()=>{
    await tap(p.locator('#sm7573ChapterGrid .sm7573-grid-x'));
    await p.waitForFunction(()=>!document.getElementById('sm7573ChapterGrid'));
  };

  await tap(p.locator('#openBook'));
  await p.waitForSelector('#index.active',{timeout:15000});
  await p.waitForTimeout(250);

  /* 기록 없는 새 손님: 읽은 적 없는 시편·룻기에는 안내도 고른 장도 없다. */
  const freshPsalms=await openByName('시편');
  assert.equal(freshPsalms.hasNote,false,`새 손님 시편 안내 없음 ${JSON.stringify(freshPsalms)}`);
  assert.equal(freshPsalms.cardText.includes('읽던 장'),false,`새 손님 시편 '읽던 장' 글자 없음 ${JSON.stringify(freshPsalms)}`);
  assert.deepEqual(freshPsalms.on,[],`새 손님 시편 고른 장 없음 ${JSON.stringify(freshPsalms)}`);
  assert.equal(freshPsalms.current,0,`새 손님 시편 aria-current 없음 ${JSON.stringify(freshPsalms)}`);
  await shot(ctx,'10620-fix7-grid-fresh-psalms');
  await closeGrid();
  const freshRuth=await openByName('룻기');
  assert.equal(freshRuth.hasNote,false,`새 손님 룻기 안내 없음 ${JSON.stringify(freshRuth)}`);
  assert.equal(freshRuth.cardText.includes('읽던 장'),false,`새 손님 룻기 '읽던 장' 글자 없음 ${JSON.stringify(freshRuth)}`);
  assert.deepEqual(freshRuth.on,[],`새 손님 룻기 고른 장 없음 ${JSON.stringify(freshRuth)}`);
  await shot(ctx,'10620-fix7-grid-fresh-ruth');
  await closeGrid();

  /* 시편 23장을 읽는다. */
  const psalm=BOOKS[0];
  const before=await openByName('시편');
  assert.deepEqual(before.on,[],`읽기 전 시편 고른 장 없음 ${JSON.stringify(before)}`);
  await tap(p.locator('#sm7573ChapterGrid .sm7573-grid-cell').nth(psalm.chapter-1));
  await p.waitForSelector('#reader.active',{timeout:20000});
  await p.waitForFunction(lbl=>__smCurrentReaderLabel===lbl,psalm.label,{timeout:15000});
  await p.waitForSelector('#readerPageBody .verse',{timeout:20000});
  await p.waitForTimeout(600);

  /* 23장을 읽는 중에 연 고르기. */
  await tap(p.locator('#v2ChapterChip'));
  await p.waitForSelector('#sm7573ChapterGrid',{timeout:10000});
  await p.waitForTimeout(220);
  const nowReading=await gridInfo();
  assert.equal(nowReading.note,'지금 읽는 장: 23장',`읽는 중 안내 ${JSON.stringify(nowReading)}`);
  assert.deepEqual(nowReading.on,['23'],`읽는 중 고른 장 ${JSON.stringify(nowReading)}`);
  await shot(ctx,'10620-fix7-grid-reading-now');
  await tap(p.locator('.sm7573-grid-otherbooks'));
  await p.waitForSelector('#index.active',{timeout:15000});
  await p.waitForTimeout(250);

  /* 읽은 뒤에 책 이름으로 시편을 다시 고른다. */
  const after=await openByName('시편');
  assert.equal(after.hasNote,true,`읽은 뒤 시편 안내 있음 ${JSON.stringify(after)}`);
  assert.equal(after.note,'읽던 장: 23장',`읽은 뒤 안내 ${JSON.stringify(after)}`);
  assert.deepEqual(after.on,['23'],`읽은 뒤 고른 장 ${JSON.stringify(after)}`);
  assert.ok(after.cardText.includes('읽던 장: 23장'),`읽은 뒤 안내 글자 ${JSON.stringify(after)}`);
  await shot(ctx,'10620-fix7-grid-read-psalms');
  await closeGrid();
  METRICS.others['fix7']={freshPsalms,freshRuth,nowReading,after};
});
