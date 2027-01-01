// #10659 브라우저 시험: 줄로 나눈 AI 답과 휴대폰 기억 창 제목 줄.
// 360/390/1440, 글씨 기본/매우 크게, 테마 5가지(테마는 390 기본에서만).
const {test,before,after}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const {chromium}=require(process.env.BOOKAI_PLAYWRIGHT||'playwright');
const base=process.env.B61_BASE_URL;
const CAPTURE=process.env.B61_CAPTURE_DIR||'';
const ANSWER='첫 줄\n둘째 줄\n• 하나\n• 둘';
const VIEWPORTS=[
  {name:'360',width:360,height:740,mobile:true},
  {name:'390',width:390,height:844,mobile:true},
  {name:'1440',width:1440,height:900,mobile:false}
];
const FONTS=[{value:'base',label:'기본'},{value:'xl',label:'매우 크게'}];
const THEMES=['default','light','sepia','dark','glass'];

let browser;
before(async()=>{
  assert.ok(base,'B61_BASE_URL 이 필요합니다');
  assert.ok(['localhost','127.0.0.1'].includes(new URL(base).hostname),'기대값: 로컬 시험');
  browser=await chromium.launch({headless:true,executablePath:process.env.B61_CHROME_PATH});
});
after(async()=>{await browser?.close();});

async function openApp(t,v){
  const context=await browser.newContext({
    viewport:{width:v.width,height:v.height},locale:'ko-KR',reducedMotion:'reduce',
    hasTouch:true,isMobile:v.mobile
  });
  t.after(()=>context.close());
  const p=await context.newPage();
  p.setDefaultTimeout(20000);
  const origin=new URL(base).origin;
  await context.route('**/*',route=>{
    const u=new URL(route.request().url());
    if(u.origin!==origin)return route.abort();
    if(u.pathname==='/api/storymemory-ai'){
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
  return {context,p,tap,v};
}

async function shot(ctx,name){
  if(!CAPTURE)return;
  fs.mkdirSync(CAPTURE,{recursive:true});
  await ctx.p.screenshot({path:path.join(CAPTURE,`10659-${ctx.v.name}-${ctx.font||'base'}-${ctx.theme||'default'}-${name}.png`),animations:'disabled'});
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
  await p.waitForTimeout(450);
  await closeSettings(ctx);
  await p.waitForTimeout(200);
}
async function setTheme(ctx,theme){
  const {p,tap}=ctx;
  if(theme==='default')return;
  await openSettings(ctx);
  await tap(p.locator(`.srsg-sw button[data-value="${theme}"]`));
  await p.waitForTimeout(450);
  await closeSettings(ctx);
  await p.waitForTimeout(200);
}
async function openGenesis1(ctx){
  const {p,tap}=ctx;
  await tap(p.locator('#openBook'));
  await p.waitForFunction(()=>document.getElementById('index')?.classList.contains('active')||document.getElementById('reader')?.classList.contains('active'),null,{timeout:15000});
  if(await p.evaluate(()=>document.getElementById('index')?.classList.contains('active'))){
    await p.waitForTimeout(250);
    await tap(p.locator('#bookNamePick'));
    await p.waitForSelector('#sm7573BookPicker');
    const btn=p.locator('.sm7573-book-btn',{hasText:/^창세기$/});
    await btn.scrollIntoViewIfNeeded();
    await tap(btn);
    await p.waitForSelector('#sm7573ChapterGrid');
    await tap(p.locator('#sm7573ChapterGrid .sm7573-grid-cell').nth(0));
  }
  await p.waitForSelector('#reader.active',{timeout:20000});
  await p.waitForFunction(()=>__smCurrentReaderLabel==='창세기 1장',{timeout:15000});
  await p.waitForSelector('#readerPageBody .verse',{timeout:20000});
  await p.waitForTimeout(550);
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
  await p.waitForFunction(()=>!document.body.classList.contains('ai-open'),null,{timeout:10000});
  await p.waitForTimeout(200);
}
async function openMemory(ctx){
  const {p,tap,v}=ctx;
  if(await p.evaluate(()=>document.body.classList.contains('memory-open')))return;
  if(v.mobile)await tap(p.locator('#mobileDock button[data-mobile="memory"]'));
  else await tap(p.locator('#memoryRailTab'));
  await p.waitForSelector('body.memory-open',{timeout:10000});
  await p.waitForTimeout(250);
}
async function ask(ctx){
  const {p,tap}=ctx;
  await p.locator('#askInput').fill('이 장의 흐름을 단계별로 자세히 설명해 주세요.');
  await tap(p.locator('#sendBtn'));
  await p.waitForFunction(()=>[...document.querySelectorAll('#chatThread .msg.ai:not(.sm-pending) .md-body')]
    .some(el=>String(el.innerText||'').includes('첫 줄')),null,{timeout:15000});
  await p.waitForTimeout(200);
}
async function checkLines(ctx,label){
  const {p}=ctx;
  await openAi(ctx);
  await ask(ctx);
  const result=await p.evaluate(()=>{
    const msg=[...document.querySelectorAll('#chatThread .msg.ai:not(.sm-pending)')].at(-1);
    const md=msg.querySelector('.md-body');
    const paragraph=[...md.querySelectorAll('p')].find(el=>String(el.textContent||'').includes('첫 줄'));
    const tops=[];
    const walker=document.createTreeWalker(paragraph,NodeFilter.SHOW_TEXT);
    let node;
    while(node=walker.nextNode()){
      if(!String(node.textContent||'').trim())continue;
      const range=document.createRange();
      range.selectNodeContents(node);
      for(const rect of range.getClientRects())if(rect.height>0)tops.push(Math.round(rect.top));
    }
    const bullets=[...md.querySelectorAll('ul li')].map(li=>String(li.textContent||'').trim());
    return {tops:[...new Set(tops)],bullets,html:md.innerHTML};
  });
  assert.ok(result.tops.length>=2,`${label} 줄로 나눈 답이 여러 높이에 있음 ${JSON.stringify(result)}`);
  assert.ok(Math.max(...result.tops)-Math.min(...result.tops)>5,`${label} 줄 높이가 실제로 다름 ${JSON.stringify(result)}`);
  assert.deepEqual(result.bullets,['하나','둘'],`${label} 가운뎃점 글머리가 목록으로 그려짐`);
  await shot(ctx,'lines');
}

async function checkMemoryHead(ctx,label){
  const {p,tap,v}=ctx;
  await closeAi(ctx);
  await p.evaluate(()=>{
    for(let i=0;i<24;i++)createUserMemory({kind:'note',context:__smCurrentReaderLabel,body:'머리글 확인용 기억 '+i});
    renderUserMemoryList();
  });
  await openMemory(ctx);
  const rail=p.locator('#reader .memory-rail');
  const box=await rail.boundingBox();
  assert.ok(box,`${label} 기억 창이 보임`);
  await p.mouse.move(box.x+box.width/2,box.y+box.height/2);
  await p.mouse.wheel(0,900);
  await p.waitForTimeout(250);
  await p.mouse.wheel(0,900);
  await p.waitForTimeout(250);
  const result=await p.evaluate(()=>{
    const head=document.querySelector('#reader .memory-rail .side-head');
    const r=head.getBoundingClientRect();
    const points=[0.1,0.3,0.5,0.7].map(fx=>{
      const x=r.left+r.width*fx,y=r.top+r.height*0.55;
      const hit=document.elementFromPoint(x,y);
      return {x:Math.round(x),y:Math.round(y),inside:!!hit&&(hit===head||head.contains(hit)),hit:hit?`${hit.tagName}.${String(hit.className||'')}`:null};
    });
    const close=document.querySelector('#reader .memory-rail .side-head .sheet-close');
    const cr=close?.getBoundingClientRect();
    const closeHit=cr?document.elementFromPoint(cr.left+cr.width/2,cr.top+cr.height/2):null;
    return {points,allInside:points.every(x=>x.inside),background:getComputedStyle(head).backgroundColor,
      closeOk:!!close&&!!closeHit&&(closeHit===close||close.contains(closeHit))};
  });
  if(v.mobile){
    assert.equal(result.allInside,true,`${label} 스크롤 뒤 제목 줄 여러 점이 제목 줄 위에 있음 ${JSON.stringify(result)}`);
    assert.notEqual(result.background,'rgba(0, 0, 0, 0)',`${label} 제목 줄에 가리는 바탕색이 있음`);
    assert.equal(result.closeOk,true,`${label} 닫기 단추가 제목 줄 위에서 눌린다`);
  }
  await shot(ctx,'head');
  if(v.mobile){
    await tap(p.locator('#reader .memory-rail .side-head .sheet-close'));
    await p.waitForFunction(()=>!document.body.classList.contains('memory-open'),null,{timeout:5000});
  }
}

async function runCase(t,v,font,theme='default'){
  const ctx=await openApp(t,v);
  ctx.font=font.value;
  ctx.theme=theme;
  await openGenesis1(ctx);
  await setFont(ctx,font.value);
  await setTheme(ctx,theme);
  const label=`${v.name} ${font.label} ${theme}`;
  await checkLines(ctx,label);
  await checkMemoryHead(ctx,label);
  console.log(`#10659 ${label}: OK`);
}

for(const v of VIEWPORTS){
  for(const font of FONTS){
    test(`#10659 줄바꿈과 기억 창 제목 ${v.name} ${font.label}`,{timeout:180000},async t=>{
      await runCase(t,v,font,'default');
    });
  }
}
for(const theme of THEMES){
  test(`#10659 기억 창 제목 테마 ${theme} 390 기본`,{timeout:180000},async t=>{
    await runCase(t,VIEWPORTS[1],FONTS[0],theme);
  });
}
