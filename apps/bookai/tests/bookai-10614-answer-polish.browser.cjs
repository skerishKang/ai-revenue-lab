// #10614 브라우저 시험: 표·굵은 글자·목록·script 가 든 가짜 답이 화면에서
// 목록으로 그려지고 HTML 이 실행되지 않는지, 저장한 AI 기억을 다시 열어도 같은지 본다.
// 390x844 휴대폰과 1440x900 데스크톱. /api/storymemory-ai 만 가짜 답으로 바꾼다.
const {test,before,after}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const {chromium}=require(process.env.BOOKAI_PLAYWRIGHT||'playwright');
const base=process.env.B61_BASE_URL;
const CAPTURE=process.env.B10614_CAPTURE||'';
const ANSWER=[
  '첫째 날부터 여섯째 날까지의 창조를 표로 정리하면 다음과 같습니다.',
  '',
  '| 날 | 창조된 것 | 구절 | |---|---|---| | 첫째 날 | 빛, 낮과 밤 | 창세기 1:3–5 | | 둘째 날 | 궁창, 하늘 | 창세기 1:6–8 | | 여섯째 날 | 짐승과 사람 | 창세기 1:24–31 |',
  '',
  '**핵심**은 여섯째 날에 사람을 만드셨다는 점입니다.',
  '',
  '- 첫째 날: 빛',
  '- 여섯째 날: 사람',
  '',
  '마지막 문단까지 그대로 보입니다.',
  '<script>window.__bookai10614xss=1</script><img src=x onerror="window.__bookai10614xss=2">'
].join('\n');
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
    fs.writeFileSync(path.join(CAPTURE,'bookai-10614-browser-metrics.json'),JSON.stringify(METRICS,null,2));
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
  const baseOrigin=new URL(base).origin;
  let sent=null;
  await context.route('**/*',route=>{
    const req=route.request();
    const u=new URL(req.url());
    if(u.origin!==baseOrigin)return route.abort();
    if(u.pathname==='/api/storymemory-ai'){
      try{sent=req.postDataJSON();}catch(_){sent=null;}
      return route.fulfill({status:200,contentType:'application/json',body:JSON.stringify({ok:true,answer:ANSWER})});
    }
    return route.continue();
  });
  const ready=async()=>{
    await p.waitForFunction(()=>window.BookAIReady,{timeout:30000});
    await p.evaluate(()=>window.BookAIReady);
    await p.waitForTimeout(350);
  };
  await p.goto(base,{waitUntil:'domcontentloaded'});
  await ready();
  const tap=async locator=>{
    await locator.waitFor({state:'visible'});
    await locator.tap();
  };
  return {context,p,tap,v,ready,getSent:()=>sent};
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
  await p.waitForTimeout(900);
}
async function openAi(ctx){
  const {p,tap,v}=ctx;
  if(await p.evaluate(()=>document.body.classList.contains('ai-open')))return;
  if(v.mobile)await tap(p.locator('#mobileDock button[data-mobile="ai"]'));
  else await tap(p.locator('#aiRailTab'));
  await p.waitForSelector('body.ai-open');
  await p.waitForTimeout(250);
}
async function openMemory(ctx){
  const {p,tap,v}=ctx;
  if(await p.evaluate(()=>document.body.classList.contains('memory-open')))return;
  if(v.mobile)await tap(p.locator('#mobileDock button[data-mobile="memory"]'));
  else await tap(p.locator('#memoryRailTab'));
  await p.waitForFunction(()=>document.body.classList.contains('memory-open'),null,{timeout:5000});
  await p.waitForTimeout(250);
}
async function ask(ctx,question){
  const {p,tap,getSent}=ctx;
  await p.locator('#askInput').fill(question);
  await tap(p.locator('#sendBtn'));
  await p.waitForFunction(()=>document.querySelectorAll('#chatThread .msg.ai:not(.sm-pending) .md-body').length>0,null,{timeout:15000});
  await p.waitForTimeout(150);
  assert.ok(getSent()&&getSent().packet,'실제 AI 요청에 packet이 있어야 한다');
  return p.evaluate(()=>{
    const msgs=[...document.querySelectorAll('#chatThread .msg.ai:not(.sm-pending)')];
    const last=msgs[msgs.length-1];
    const md=last.querySelector('.md-body');
    const txt=el=>el?String(el.innerText||el.textContent||'').replace(/\r/g,'').trim():'';
    return {
      answer:txt(md),
      bodyText:document.body.innerText,
      scriptCount:md.querySelectorAll('script').length,
      imgCount:md.querySelectorAll('img').length,
      strongs:[...md.querySelectorAll('strong')].map(x=>txt(x)),
      tableItems:[...md.querySelectorAll('ul.md-table-list li')].map(x=>txt(x)),
      listItems:[...md.querySelectorAll('li')].map(x=>txt(x)),
      xss:window.__bookai10614xss
    };
  });
}
function checkRendered(v,name,data){
  assert.equal(data.scriptCount,0,`${v.name} ${name} script 요소 없음`);
  assert.equal(data.imgCount,0,`${v.name} ${name} img 요소 없음`);
  assert.equal(data.xss,undefined,`${v.name} ${name} script/img 실행 안 됨`);
  assert.ok(!data.answer.includes('|---'),`${v.name} ${name} 답 글자에 |--- 없음`);
  assert.ok(!/\|\s*날\s*\|/.test(data.answer),`${v.name} ${name} 표 파이프 글자 없음`);
  assert.ok(data.answer.includes('첫째 날: 빛, 낮과 밤 (창세기 1:3–5)'),`${v.name} ${name} 표가 목록 줄로 보임: ${data.answer.slice(0,300)}`);
  assert.ok(data.answer.includes('둘째 날: 궁창, 하늘 (창세기 1:6–8)'),`${v.name} ${name} 둘째 날 목록 줄`);
  assert.ok(data.answer.includes('여섯째 날: 짐승과 사람 (창세기 1:24–31)'),`${v.name} ${name} 여섯째 날 목록 줄`);
  assert.ok(data.strongs.includes('핵심'),`${v.name} ${name} 굵은 글자 표시 ${JSON.stringify(data.strongs)}`);
  assert.ok(data.tableItems.length>=3,`${v.name} ${name} 표 목록 항목 ${data.tableItems.length}`);
  assert.ok(data.listItems.some(x=>x.includes('첫째 날: 빛'))&&data.listItems.some(x=>x.includes('여섯째 날: 사람')),`${v.name} ${name} 일반 목록 유지 ${JSON.stringify(data.listItems)}`);
  assert.ok(data.answer.includes('마지막 문단까지 그대로 보입니다.'),`${v.name} ${name} 답 끝까지 보임`);
}

test('#10614-B1 표·굵은 글자·목록·script 답: 화면에 표시 기호 없고 실행 안 됨',{timeout:180000},async t=>{
  for(const v of VIEWPORTS){
    const ctx=await open(t,v);
    const {p}=ctx;
    METRICS[v.name]=METRICS[v.name]||{};
    await openBible(ctx);
    await openAi(ctx);
    const data=await ask(ctx,'이 장은 어떤 내용인가요?');
    METRICS[v.name].answer={chars:data.answer.length,tableItems:data.tableItems.length,strongs:data.strongs,scriptCount:data.scriptCount,xss:data.xss===undefined?'none':String(data.xss)};
    checkRendered(v,'답',data);
    assert.ok(!data.bodyText.includes('|---'),`${v.name} 화면 전체 글자에 |--- 없음`);
  }
});

test('#10614-B2 기억에 저장한 AI 답을 다시 열어도 같은 목록으로 보이고 실행 안 됨',{timeout:180000},async t=>{
  for(const v of VIEWPORTS){
    const ctx=await open(t,v);
    const {p,tap,ready}=ctx;
    METRICS[v.name]=METRICS[v.name]||{};
    await openBible(ctx);
    await openAi(ctx);
    await ask(ctx,'이 장은 어떤 내용인가요?');
    const save=p.locator('#chatThread .msg.ai:not(.sm-pending) .save-ai-memory').last();
    await tap(save);
    await p.waitForFunction(()=>[...document.querySelectorAll('#chatThread .save-ai-memory')].some(b=>/기억 저장됨/.test(b.textContent||'')),null,{timeout:5000});
    await p.waitForTimeout(450);
    await p.reload({waitUntil:'domcontentloaded'});
    await ready();
    await p.waitForFunction(()=>window.BookAIReady,{timeout:30000});
    await tap(p.locator('#openBook'));
    await p.waitForFunction(()=>document.getElementById('reader').classList.contains('active')||document.getElementById('index').classList.contains('active'),null,{timeout:15000});
    if(await p.locator('#index.active').count())await tap(p.locator('#openChapter'));
    await p.waitForSelector('#reader.active');
    await p.waitForFunction(()=>__smCurrentReaderLabel==='창세기 1장',null,{timeout:15000});
    await p.waitForSelector('#readerPageBody .verse');
    await p.waitForTimeout(800);
    await openMemory(ctx);
    const entry=p.locator('#userMemoryList .user-memory-entry').filter({hasText:'첫째 날'}).first();
    await entry.waitFor({state:'visible',timeout:10000});
    const data=await entry.evaluate(el=>{
      const body=el.querySelector('.user-memory-body')||el;
      const txt=el2=>el2?String(el2.innerText||el2.textContent||'').replace(/\r/g,'').trim():'';
      return {
        answer:txt(body),
        bodyText:document.body.innerText,
        scriptCount:el.querySelectorAll('script').length,
        imgCount:el.querySelectorAll('img').length,
        strongs:[...el.querySelectorAll('strong')].map(x=>txt(x)),
        tableItems:[...el.querySelectorAll('ul.md-table-list li')].map(x=>txt(x)),
        listItems:[...el.querySelectorAll('li')].map(x=>txt(x)),
        xss:window.__bookai10614xss,
        hasBody:!!el.querySelector('.user-memory-body')
      };
    });
    METRICS[v.name].saved={hasBody:data.hasBody,chars:data.answer.length,tableItems:data.tableItems.length,strongs:data.strongs,scriptCount:data.scriptCount,xss:data.xss===undefined?'none':String(data.xss)};
    assert.equal(data.hasBody,true,`${v.name} 저장된 AI 기억이 본문 렌더러를 쓴다`);
    checkRendered(v,'저장된 대화',data);
    assert.ok(!data.bodyText.includes('|---'),`${v.name} 다시 연 화면 전체 글자에 |--- 없음`);
  }
});
