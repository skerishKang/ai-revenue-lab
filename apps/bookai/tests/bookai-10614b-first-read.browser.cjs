// #10614b 브라우저 시험: 기록이 없는 새 손님, 창세기 1장 첫 쪽, first_read.
// 390x844 와 1440x900. /api/storymemory-ai 만 가짜 답으로 바꾸고 요청 본문을 본다.
const {test,before,after}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const {chromium}=require(process.env.BOOKAI_PLAYWRIGHT||'playwright');
const base=process.env.B61_BASE_URL;
const CAPTURE=process.env.B10614B_CAPTURE||'';
const VIEWPORTS=[
  {name:'390',width:390,height:844,mobile:true},
  {name:'1440',width:1440,height:900,mobile:false}
];
const ANSWER='읽은 범위만 보고 답합니다.';
const METRICS={};
let browser;
const genesis=JSON.parse(fs.readFileSync(path.join(__dirname,'../public/content/bible-web/book-GEN-chapter-001.json'),'utf8'));
const verseText=verse=>String(genesis.passages.find(p=>Number(p.locator?.verse)===verse)?.ko||'').replace(/\s+/g,' ').trim();

before(async()=>{
  assert.ok(base,'B61_BASE_URL 이 필요합니다');
  assert.ok(['localhost','127.0.0.1'].includes(new URL(base).hostname),'기대값: 로컬 시험');
  browser=await chromium.launch({headless:true,executablePath:process.env.B61_CHROME_PATH});
});
after(async()=>{
  if(CAPTURE){
    fs.mkdirSync(CAPTURE,{recursive:true});
    fs.writeFileSync(path.join(CAPTURE,'bookai-10614b-first-read-metrics.json'),JSON.stringify(METRICS,null,2));
  }
  await browser?.close();
});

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
      let body=null;
      try{body=req.postDataJSON();}catch(_){ }
      requests.push({body,bytes:Buffer.byteLength(req.postData()||'')});
      return route.fulfill({status:200,contentType:'application/json',body:JSON.stringify({ok:true,answer:ANSWER})});
    }
    return route.continue();
  });
  await p.goto(base,{waitUntil:'domcontentloaded'});
  await p.waitForFunction(()=>window.BookAIReady,{timeout:30000});
  await p.evaluate(()=>window.BookAIReady);
  await p.waitForTimeout(350);
  const tap=async locator=>{
    await locator.waitFor({state:'visible'});
    await locator.tap();
  };
  return {context,p,tap,requests,v};
}

test('#10614b-B1 새 손님 창세기 1장 첫 쪽 first_read 요청에 26절 뒤가 없다',{timeout:180000},async t=>{
  for(const v of VIEWPORTS){
    const ctx=await open(t,v);
    const {p,tap,requests}=ctx;
    METRICS[v.name]=METRICS[v.name]||{};
    await tap(p.locator('#openBook'));
    await p.waitForSelector('#index.active');
    await p.waitForTimeout(250);
    await tap(p.locator('#openChapter'));
    await p.waitForSelector('#reader.active');
    await p.waitForFunction(()=>__smCurrentReaderLabel==='창세기 1장',null,{timeout:15000});
    await p.waitForSelector('#readerPageBody .verse');
    await p.waitForTimeout(900);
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
    if(await p.evaluate(()=>document.body.classList.contains('ai-open'))===false){
      if(v.mobile)await tap(p.locator('#mobileDock button[data-mobile="ai"]'));
      else await tap(p.locator('#aiRailTab'));
      await p.waitForSelector('body.ai-open');
      await p.waitForTimeout(400);
    }
    await p.waitForFunction(()=>{const b=document.getElementById('sendBtn');return !!(b&&!b.disabled);});
    const before=requests.length;
    await p.locator('#askInput').fill('이 장에 나오는 사람들은 누구인가요?');
    await tap(p.locator('#sendBtn'));
    await p.waitForFunction(()=>document.querySelectorAll('#chatThread .msg.ai:not(.sm-pending) .md-body').length>0,null,{timeout:15000}).catch(async err=>{
      const diag=await p.evaluate(()=>({
        aiOpen:document.body.classList.contains('ai-open'),
        sendDisabled:document.getElementById('sendBtn')?.disabled,
        inputValue:document.getElementById('askInput')?.value,
        thread:document.getElementById('chatThread')?.innerText?.slice(0,500),
        activeSource:window.SMSourceUIState?.activeSourceId||null,
        mode:window.__smReadingMode?.('bible-web')||null
      }));
      console.error('DEBUG10614B',v.name,JSON.stringify(diag),'requests',requests.length);
      throw err;
    });
    await p.waitForTimeout(150);
    assert.ok(requests.length>before,`${v.name} 실제 AI 요청이 나가야 한다`);
    const sent=requests.at(-1);
    const packet=sent.body?.packet;
    const ub=packet?.unit_body;
    METRICS[v.name].firstRead={
      bytes:sent.bytes,reading_mode:packet?.reading_progress?.reading_mode,
      unitBody:ub?{kind:ub.kind,label:ub.label,coverage:ub.coverage,verse_start:ub.verse_start,verse_end:ub.verse_end,chars:ub.text.length}:null
    };
    assert.ok(packet,'요청에 packet이 있어야 한다');
    assert.equal(packet.reading_progress?.reading_mode,'first_read',`${v.name} 읽기 방식 first_read`);
    assert.ok(ub,`${v.name} unit_body가 있어야 한다`);
    assert.equal(ub.kind,'bible_chapter');
    assert.equal(ub.coverage,'partial');
    assert.ok(ub.verse_end<26,`${v.name} 첫 쪽 first_read 천장은 26절 전이어야 한다 (${ub.verse_end})`);
    assert.ok(ub.text.includes(`1 ${verseText(1)}`),`${v.name} 1절 본문 포함`);
    const packetText=JSON.stringify(packet);
    for(let verse=26;verse<=31;verse++){
      assert.ok(!ub.text.includes(`${verse} ${verseText(verse)}`),`${v.name} ${verse}절 본문 없음`);
      const locator=`bible:web:GEN:1:${verse}`;
      assert.ok(!packetText.includes(locator),`${v.name} packet에 ${verse}절 자리 없음`);
    }
    assert.ok(!/26\s+하나님이 가라사대/.test(ub.text),`${v.name} 26절 본문 글자 없음`);
  }
});
