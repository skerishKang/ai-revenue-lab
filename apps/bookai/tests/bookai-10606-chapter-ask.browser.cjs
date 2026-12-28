// #10606 브라우저 시험: 화면에 보이는 단추로 질문해 실제로 나간 요청을 확인한다.
// 390x844 휴대폰과 1440x900 데스크톱. /api/storymemory-ai만 가짜 답으로 바꾼다.
const {test,before,after}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const {chromium}=require(process.env.BOOKAI_PLAYWRIGHT||'playwright');
const base=process.env.B61_BASE_URL;
const CAPTURE=process.env.B10606_CAPTURE||'';
const ANSWER='남자와 여자를 만드셨다고 창세기 1:26-27에 나옵니다.';
const VIEWPORTS=[
  {name:'390',width:390,height:844,mobile:true},
  {name:'1440',width:1440,height:900,mobile:false}
];
const METRICS={};
let browser;

before(async()=>{
  assert.ok(base,'B61_BASE_URL 이 필요합니다');
  assert.ok(['localhost','127.0.0.1'].includes(new URL(base).hostname),'기대값: 로컬 시험');
  browser=await chromium.launch({headless:true,executablePath:process.env.B61_CHROME_PATH});
});
after(async()=>{
  if(CAPTURE){
    fs.mkdirSync(CAPTURE,{recursive:true});
    fs.writeFileSync(path.join(CAPTURE,'bookai-10606-browser-metrics.json'),JSON.stringify(METRICS,null,2));
  }
  await browser?.close();
});

function chapter(code,no){
  return JSON.parse(fs.readFileSync(path.join(__dirname,'../public/content/bible-web',`book-${code}-chapter-${String(no).padStart(3,'0')}.json`),'utf8'));
}
function aeneid(){
  return JSON.parse(fs.readFileSync(path.join(__dirname,'../public/content/aeneid/book-01.json'),'utf8'));
}

async function open(t,v){
  const context=await browser.newContext({
    viewport:{width:v.width,height:v.height},locale:'ko-KR',reducedMotion:'reduce',
    hasTouch:true,isMobile:v.mobile
  });
  t.after(()=>context.close());
  const p=await context.newPage();
  p.setDefaultTimeout(15000);
  const requests=[];
  const baseOrigin=new URL(base).origin;
  await context.route('**/*',route=>{
    const req=route.request();
    const u=new URL(req.url());
    if(u.origin!==baseOrigin)return route.abort();
    if(u.pathname==='/api/storymemory-ai'){
      const raw=req.postData()||'';
      let body=null;
      try{body=req.postDataJSON();}catch(_){ }
      requests.push({body,bytes:Buffer.byteLength(raw)});
      return route.fulfill({status:200,contentType:'application/json',body:JSON.stringify({ok:true,answer:ANSWER})});
    }
    return route.continue();
  });
  await p.goto(base,{waitUntil:'domcontentloaded'});
  await p.waitForFunction(()=>window.BookAIReady,{timeout:30000});
  await p.evaluate(()=>window.BookAIReady);
  const tap=async locator=>{
    await locator.waitFor({state:'visible'});
    await locator.tap();
  };
  return {context,p,tap,requests,v};
}

async function openBible(ctx){
  const {p,tap}=ctx;
  await tap(p.locator('#openBook'));
  await p.waitForSelector('#index.active');
  await p.waitForTimeout(250);
  await tap(p.locator('#openChapter'));
  await p.waitForSelector('#reader.active');
  await p.waitForFunction(()=>__smCurrentReaderLabel==='창세기 1장',null,{timeout:15000});
  await p.waitForSelector('#readerPageBody .verse');
  await p.waitForTimeout(1000);
}
async function openAeneid(ctx){
  const {p,tap}=ctx;
  await tap(p.locator('#markers .marker[aria-label="아이네이스 선택"]'));
  await p.waitForFunction(()=>document.querySelector('.book-rig.selected')?.dataset.motif==='aeneid',null,{timeout:10000});
  await p.waitForTimeout(200);
  await tap(p.locator('#openBook'));
  await p.waitForSelector('#reader.active',{timeout:15000});
  await p.waitForFunction(()=>{
    const s=typeof __smDynamicReaderState!=='undefined'?__smDynamicReaderState:null;
    return !!(s&&Array.isArray(s.passages)&&s.passages.length>0&&String(s.passages[0]?.canonicalLocator||'').startsWith('aeneid:'));
  },null,{timeout:25000});
  await p.waitForSelector('#readerPageBody [data-source-locator^="aeneid:"]');
  await p.waitForTimeout(1000);
}
async function openAi(ctx){
  const {p,tap,v}=ctx;
  if(await p.evaluate(()=>document.body.classList.contains('ai-open')))return;
  if(v.mobile)await tap(p.locator('#mobileDock button[data-mobile="ai"]'));
  else await tap(p.locator('#aiRailTab'));
  await p.waitForSelector('body.ai-open');
  await p.waitForTimeout(250);
}
async function ask(ctx,question){
  const {p,tap,requests}=ctx;
  const before=requests.length;
  await p.locator('#askInput').fill(question);
  await tap(p.locator('#sendBtn'));
  await p.waitForFunction(()=>document.querySelectorAll('#chatThread .msg.ai:not(.sm-pending) .md-body').length>0,null,{timeout:15000});
  await p.waitForTimeout(100);
  assert.ok(requests.length>before,`${ctx.v.name} 실제 AI 요청이 나가야 한다`);
  return requests.at(-1);
}
async function selectFirstVerse(ctx){
  const {p}=ctx;
  const verse=p.locator('#readerPageBody p.verse').first();
  await verse.scrollIntoViewIfNeeded();
  const b=await verse.boundingBox();
  assert.ok(b&&b.width>60&&b.height>10,'본문 절 영역이 보여야 한다');
  await p.mouse.move(b.x+4,b.y+b.height/2);
  await p.mouse.down();
  await p.mouse.move(b.x+Math.min(b.width-4,150),b.y+b.height/2,{steps:8});
  await p.mouse.up();
  await p.waitForSelector('#smalToolbar.show',{timeout:5000});
  await p.waitForTimeout(150);
  assert.ok((await p.evaluate(()=>getSelection()?.toString().trim()||'')).length>0,'글자 선택이 있어야 한다');
}
async function selectAcrossVerses(ctx){
  const {p}=ctx;
  const verses=p.locator('#readerPageBody p.verse:not(.verse-en)');
  const first=verses.nth(0),second=verses.nth(1);
  await first.scrollIntoViewIfNeeded();
  const a=await first.boundingBox(),b=await second.boundingBox();
  assert.ok(a&&b&&a.width>60&&a.height>10&&b.width>60&&b.height>10,'두 절 영역이 보여야 한다');
  await p.mouse.move(a.x+5,a.y+a.height/2);
  await p.mouse.down();
  await p.mouse.move(b.x+Math.min(b.width-5,120),b.y+b.height/2,{steps:12});
  await p.mouse.up();
  await p.waitForSelector('#selectionToolbar.show',{timeout:5000});
  await p.waitForTimeout(150);
  const quote=await p.evaluate(()=>getSelection()?.toString().trim()||'');
  assert.ok(quote.length>0,'두 절에 걸친 글자 선택이 있어야 한다');
  return quote;
}

const genesis=chapter('GEN',1);
const genesisTexts=genesis.passages.map(row=>[row.locator.verse,String(row.ko||'').replace(/\s+/g,' ').trim()]);

test('#10606-B1 성경 창세기 1장 browse: 실제 질문 요청에 unit_body 31절 한 덩어리',{timeout:180000},async t=>{
  for(const v of VIEWPORTS){
    const ctx=await open(t,v);
    const {p}=ctx;
    METRICS[v.name]=METRICS[v.name]||{};
    await openBible(ctx);
    await openAi(ctx);
    const sent=await ask(ctx,'이 장에 나오는 사람들은 누구인가요?');
    const packet=sent.body?.packet;
    METRICS[v.name].genesis={bytes:sent.bytes,unitBody:packet?.unit_body?{
      kind:packet.unit_body.kind,label:packet.unit_body.label,coverage:packet.unit_body.coverage,
      verse_start:packet.unit_body.verse_start,verse_end:packet.unit_body.verse_end,chars:packet.unit_body.text.length
    }:null,reading_mode:packet?.reading_progress?.reading_mode};
    assert.ok(packet,'요청에 packet이 있어야 한다');
    assert.ok(sent.bytes<32768,`${v.name} 요청 본문 32KB 안 (${sent.bytes})`);
    assert.equal(packet.reading_progress?.reading_mode,'browse',`${v.name} 성경 기본 읽기 방식`);
    const ub=packet.unit_body;
    assert.ok(ub,`${v.name} unit_body가 있어야 한다`);
    assert.equal(ub.kind,'bible_chapter');
    assert.equal(ub.coverage,'full');
    assert.equal(ub.verse_start,1);
    assert.equal(ub.verse_end,31);
    assert.equal(ub.label,'창세기 1:1–31, 장 전체');
    assert.match(ub.text,/^1 태초에 하나님이 천지를 창조하시니라 2 /);
    for(const [verse,text] of genesisTexts){
      assert.ok(ub.text.includes(`${verse} ${text}`),`${v.name} ${verse}절 실제 본문 포함`);
    }
  }
});

test('#10606-B2 아이네이스 1권 first_read: 현재 쪽 중심 prose_unit 일부',{timeout:180000},async t=>{
  const unit=aeneid();
  const firstText=String(unit.passages[0].ko||unit.passages[0].en||'').trim();
  for(const v of VIEWPORTS){
    const ctx=await open(t,v);
    const {p}=ctx;
    METRICS[v.name]=METRICS[v.name]||{};
    await openAeneid(ctx);
    await openAi(ctx);
    const sent=await ask(ctx,'이 권에 나오는 인물은 누구인가요?');
    const packet=sent.body?.packet;
    METRICS[v.name].aeneid={bytes:sent.bytes,unitBody:packet?.unit_body?{
      kind:packet.unit_body.kind,label:packet.unit_body.label,coverage:packet.unit_body.coverage,
      from_index:packet.unit_body.from_index,to_index:packet.unit_body.to_index,chars:packet.unit_body.text.length
    }:null,reading_mode:packet?.reading_progress?.reading_mode};
    assert.ok(packet,'요청에 packet이 있어야 한다');
    assert.ok(sent.bytes<32768,`${v.name} 요청 본문 32KB 안 (${sent.bytes})`);
    assert.equal(packet.reading_progress?.reading_mode,'first_read',`${v.name} 아이네이스 기본 읽기 방식`);
    const ub=packet.unit_body;
    assert.ok(ub,`${v.name} prose unit_body가 있어야 한다`);
    assert.equal(ub.kind,'prose_unit');
    assert.equal(ub.coverage,'partial');
    assert.match(ub.label,/^아이네이스.* · \d+–\d+번째 문단, 일부$/);
    assert.ok(ub.text.length>0&&ub.text.length<=3600,`${v.name} 본문 길이 ${ub.text.length}`);
    assert.ok(ub.text.includes(firstText.slice(0,25)),`${v.name} 첫 문단 포함`);
    assert.ok(!ub.text.includes(String(unit.passages.at(-1).ko||unit.passages.at(-1).en||'').trim().slice(0,25)),`${v.name} 천장 밖 마지막 문단 미포함`);
  }
});

test('#10606-B3 고른 구절: 여러 절을 고른 뒤 보이는 AI 질문 단추로 보내면 selected 포함',{timeout:180000},async t=>{
  for(const v of VIEWPORTS){
    const ctx=await open(t,v);
    const {p,tap}=ctx;
    METRICS[v.name]=METRICS[v.name]||{};
    await openBible(ctx);
    const quote=await selectAcrossVerses(ctx);
    const aiBtn=p.locator('#selectionToolbar .seltool[data-act="ai"]');
    await tap(aiBtn);
    await p.waitForSelector('body.ai-open');
    await p.waitForSelector('#selectionChip.show');
    const norm=s=>String(s||'').replace(/\s+/g,' ').trim();
    assert.ok(norm(await p.locator('#selectionChipText').innerText()).includes(norm(quote).slice(0,20)),`${v.name} 고른 구절 칩 표시`);
    const sent=await ask(ctx,'고른 구절을 설명해 주세요');
    const packet=sent.body?.packet;
    METRICS[v.name].selected={bytes:sent.bytes,quoteChars:quote.length,selected:packet?.selected||null,
      unitBody:packet?.unit_body?{kind:packet.unit_body.kind,verse_end:packet.unit_body.verse_end}:null};
    assert.ok(packet,'요청에 packet이 있어야 한다');
    assert.ok(packet.selected,`${v.name} selected가 있어야 한다`);
    assert.match(packet.selected.selected_locator,/^bible:web:GEN:1:\d+$/,`${v.name} 고른 구절 자리`);
    assert.ok(String(packet.selected.selected_text||'').length>0,`${v.name} 고른 구절 글자`);
    assert.equal(packet.unit_body?.kind,'bible_chapter',`${v.name} 고른 구절이 있어도 장 본문 유지`);
    assert.equal(packet.unit_body?.verse_end,31);
  }
});

test('#10606-B4 형광펜: 표시가 있어도 unit_body와 annotation_context 함께',{timeout:180000},async t=>{
  for(const v of VIEWPORTS){
    const ctx=await open(t,v);
    const {p,tap}=ctx;
    METRICS[v.name]=METRICS[v.name]||{};
    await openBible(ctx);
    await selectFirstVerse(ctx);
    await tap(p.locator('#smalToolbar .smal-dot').first());
    await p.waitForSelector('#readerPageBody mark.smal',{timeout:5000});
    await p.waitForTimeout(350);
    await openAi(ctx);
    const sent=await ask(ctx,'이 장은 어떤 내용인가요?');
    const packet=sent.body?.packet;
    const anns=packet?.annotation_context?.annotations||[];
    METRICS[v.name].highlight={bytes:sent.bytes,annotations:anns.length,first:anns[0]?{locator:anns[0].locator,kind:anns[0].kind,chars:String(anns[0].text||'').length}:null,
      unitBody:packet?.unit_body?{kind:packet.unit_body.kind,verse_end:packet.unit_body.verse_end}:null};
    assert.ok(packet,'요청에 packet이 있어야 한다');
    assert.ok(anns.length>=1,`${v.name} 형광펜 표시가 요청에 있어야 한다`);
    assert.match(anns[0].locator,/^bible:web:GEN:1:\d+$/);
    assert.equal(anns[0].kind,'highlight');
    assert.ok(String(anns[0].text||'').length>0);
    assert.equal(packet.unit_body?.kind,'bible_chapter',`${v.name} 표시가 있어도 장 본문 유지`);
    assert.equal(packet.unit_body?.verse_end,31);
  }
});

test('#10606-B5 성경 first_read 설정: 보이는 설정 단추로 바꾸면 안 읽은 절이 요청에 없다',{timeout:180000},async t=>{
  for(const v of VIEWPORTS){
    const ctx=await open(t,v);
    const {p,tap}=ctx;
    METRICS[v.name]=METRICS[v.name]||{};
    await openBible(ctx);
    await tap(p.locator('#smalOverflowBtn'));
    await p.waitForTimeout(200);
    await tap(p.locator('.srsg-btn'));
    await p.waitForSelector('#smReaderSettingsPanel');
    await p.waitForFunction(()=>document.body.classList.contains('smr-open'));
    await p.waitForTimeout(200);
    await tap(p.locator('#smReaderSettingsPanel [data-field="readingMode"] button[data-value="first_read"]'));
    await p.waitForTimeout(250);
    await tap(p.locator('.srsg-x'));
    await p.waitForFunction(()=>!document.body.classList.contains('smr-open'));
    await p.waitForTimeout(250);
    await openAi(ctx);
    const sent=await ask(ctx,'이 장에 나오는 사람들은 누구인가요?');
    const packet=sent.body?.packet;
    const ub=packet?.unit_body;
    METRICS[v.name].firstRead={bytes:sent.bytes,reading_mode:packet?.reading_progress?.reading_mode,
      unitBody:ub?{kind:ub.kind,label:ub.label,coverage:ub.coverage,verse_end:ub.verse_end,chars:ub.text.length}:null};
    assert.ok(packet,'요청에 packet이 있어야 한다');
    assert.equal(packet.reading_progress?.reading_mode,'first_read',`${v.name} 설정한 읽기 방식`);
    assert.ok(ub,`${v.name} first_read unit_body가 있어야 한다`);
    assert.equal(ub.kind,'bible_chapter');
    assert.equal(ub.coverage,'partial');
    assert.ok(ub.verse_end>=1&&ub.verse_end<31,`${v.name} 읽은 곳까지만 보냄 (${ub.verse_end})`);
    assert.equal(ub.label,`창세기 1:1–${ub.verse_end}, 장의 일부`);
    assert.ok(ub.text.includes(`1 ${genesisTexts[0][1]}`),`${v.name} 읽은 1절 본문 포함`);
    const packetText=JSON.stringify(packet);
    for(let verse=ub.verse_end+1;verse<=31;verse++){
      assert.ok(!ub.text.includes(` ${verse} `),`${v.name} 안 읽은 ${verse}절 번호 없음`);
      assert.ok(!ub.text.includes(genesisTexts[verse-1][1]),`${v.name} 안 읽은 ${verse}절 본문 없음`);
      const needle=`bible:web:GEN:1:${verse}"`;
      const hit=packetText.indexOf(needle);
      assert.ok(hit<0,`${v.name} packet 전체에 ${verse}절 자리 없음: ${packetText.slice(Math.max(0,hit-160),hit+80)}`);
    }
    for(const sp of packet.source_passages||[]){
      const m=String(sp.canonical_locator||'').match(/^bible:web:GEN:1:(\d+)$/);
      if(m)assert.ok(Number(m[1])<=ub.verse_end,`${v.name} 근거 구절도 ${ub.verse_end}절 이하 ${sp.canonical_locator}`);
    }
  }
});
