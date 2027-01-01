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

const CONTRAST_SELECTORS={
  ai:[
    '#reader .ai-panel .side-head strong',
    '#reader .ai-panel #aiOverflowBtn',
    '#chatThread .msg.user',
    '#chatThread .msg.ai .md-body'
  ],
  currentCollapsed:[
    '#reader .memory-rail .side-head strong',
    '#reader .memory-rail .user-memory-entry.user-memory-ai .user-memory-main b',
    '#reader .memory-rail .user-memory-entry.user-memory-ai:not(.is-open) .user-memory-body p',
    '#reader .memory-rail .user-memory-entry.user-memory-ai .user-memory-toggle',
    '#reader .memory-rail .user-memory-actions button',
    '#reader .memory-rail .user-memory-entry:not(.user-memory-ai) .user-memory-main p',
    '#reader .memory-rail .user-memory-entry:not(.user-memory-ai) .user-memory-main b',
    '#reader .memory-rail .user-memory-entry:not(.user-memory-ai) .user-memory-main small'
  ],
  currentOpen:[
    '#reader .memory-rail .user-memory-entry.user-memory-ai.is-open .user-memory-body p',
    '#reader .memory-rail .user-memory-ai.is-open .user-memory-question span',
    '#reader .memory-rail .user-memory-ai.is-open .user-memory-question b',
    '#reader .memory-rail .user-memory-ai.is-open .user-memory-jump',
    '#reader .memory-rail .user-memory-ai.is-open .user-memory-toggle',
    '#reader .memory-rail .user-memory-ai.is-open .user-memory-main b',
    '#reader .memory-rail .user-memory-ai.is-open .user-memory-actions button'
  ],
  globalCollapsed:[
    '#reader .memory-rail .side-head strong',
    '#globalMemoryOverview .global-memory-stat b',
    '#globalMemoryOverview .global-memory-stat span',
    '#globalMemoryOverview .global-context-main strong',
    '#globalMemoryOverview .global-context-main small',
    '#globalMemoryOverview .global-context-counts i',
    '#globalMemoryOverview .global-ai-entry-toggle',
    '#globalMemoryOverview .global-ai-toggle-label'
  ],
  globalOpen:[
    '#globalMemoryOverview .global-ai-entry-toggle',
    '#globalMemoryOverview .global-ai-toggle-label',
    '#globalMemoryOverview .global-ai-answer p',
    '#globalMemoryOverview .global-ai-question span',
    '#globalMemoryOverview .global-ai-question b',
    '#globalMemoryOverview .global-ai-jump',
    '#globalMemoryOverview .global-ai-entry-toggle b',
    '#globalMemoryOverview .global-ai-entry-toggle small'
  ]
};

async function contrastElements(p,selectors){
  return p.evaluate(selectors=>{
    const parse=value=>{
      const m=String(value||'').match(/rgba?\(([^)]+)\)/);
      if(!m)return {r:0,g:0,b:0,a:1};
      const v=m[1].split(',').map(x=>parseFloat(x.trim()));
      return {r:v[0],g:v[1],b:v[2],a:v.length>3?v[3]:1};
    };
    const blend=(top,bottom)=>({
      r:top.r*top.a+bottom.r*(1-top.a),
      g:top.g*top.a+bottom.g*(1-top.a),
      b:top.b*top.a+bottom.b*(1-top.a),
      a:1
    });
    const bgFor=el=>{
      const chain=[];
      for(let n=el;n;n=n.parentElement)chain.push(n);
      chain.reverse();
      let bg={r:255,g:255,b:255,a:1};
      for(const node of chain){
        const c=parse(getComputedStyle(node).backgroundColor);
        if(c.a>0)bg=blend(c,bg);
      }
      return bg;
    };
    const lum=c=>{
      const f=v=>{v/=255;return v<=.04045?v/12.92:Math.pow((v+.055)/1.055,2.4);};
      return .2126*f(c.r)+.7152*f(c.g)+.0722*f(c.b);
    };
    const ratio=(a,b)=>{const x=lum(a),y=lum(b);return (Math.max(x,y)+.05)/(Math.min(x,y)+.05);};
    const visible=el=>{
      const r=el.getBoundingClientRect(),cs=getComputedStyle(el);
      return r.width>0&&r.height>0&&cs.visibility!=='hidden'&&cs.display!=='none'&&Number(cs.opacity)>0;
    };
    const out=[];
    for(const selector of selectors){
      for(const el of document.querySelectorAll(selector)){
        if(!visible(el))continue;
        const cs=getComputedStyle(el);
        const bg=bgFor(el);
        const fg=blend(parse(cs.color),bg);
        out.push({selector,text:String(el.textContent||'').replace(/\s+/g,' ').trim().slice(0,64),
          fg:cs.color,bg:`rgb(${Math.round(bg.r)}, ${Math.round(bg.g)}, ${Math.round(bg.b)})`,
          ratio:Math.round(ratio(fg,bg)*100)/100});
      }
    }
    return out;
  },selectors);
}

async function contrastCase(t,v,theme){
  const ctx=await openApp(t,v);
  ctx.font='base';
  ctx.theme=theme;
  const {p,tap}=ctx;
  await openGenesis1(ctx);
  await setTheme(ctx,theme);
  await openAi(ctx);
  await ask(ctx);
  const results=[];
  results.push(...await contrastElements(p,CONTRAST_SELECTORS.ai));
  const saveBtn=p.locator('#chatThread .msg.ai:not(.sm-pending) .save-ai-memory').last();
  await tap(saveBtn);
  await p.waitForFunction(()=>[...document.querySelectorAll('#chatThread .save-ai-memory')].some(b=>/기억 저장됨/.test(b.textContent||'')),null,{timeout:5000});
  await p.waitForTimeout(200);
  await closeAi(ctx);
  await p.evaluate(()=>{
    createUserMemory({kind:'note',context:__smCurrentReaderLabel,body:'메모 줄 대비 확인'});
    renderUserMemoryList();
  });
  await openMemory(ctx);
  results.push(...await contrastElements(p,CONTRAST_SELECTORS.currentCollapsed));
  await tap(p.locator('#userMemoryList .user-memory-entry.user-memory-ai .user-memory-toggle').first());
  await p.waitForFunction(()=>document.querySelector('#userMemoryList .user-memory-entry.user-memory-ai')?.classList.contains('is-open'),null,{timeout:5000});
  results.push(...await contrastElements(p,CONTRAST_SELECTORS.currentOpen));
  if(v.name==='390')await shot(ctx,'contrast-current');
  await tap(p.locator('[data-memory-scope="global"]'));
  await p.waitForFunction(()=>document.querySelectorAll('#globalMemoryOverview .global-context-card').length>0,null,{timeout:10000});
  results.push(...await contrastElements(p,CONTRAST_SELECTORS.globalCollapsed));
  await tap(p.locator('#globalMemoryOverview .global-ai-entry-toggle').filter({hasText:'첫 줄'}).first());
  await p.waitForFunction(()=>[...document.querySelectorAll('#globalMemoryOverview .global-ai-entry-detail')].some(el=>!el.hidden),null,{timeout:5000});
  results.push(...await contrastElements(p,CONTRAST_SELECTORS.globalOpen));
  if(v.name==='390')await shot(ctx,'contrast-global');
  const lowest=results.reduce((a,b)=>b.ratio<a.ratio?b:a,{ratio:99,selector:'none',text:''});
  console.log(`CONTRAST ${theme} ${v.name} lowest=${lowest.ratio} selector=${lowest.selector} text=${lowest.text}`);
  const bad=results.filter(x=>x.ratio<4.5);
  assert.equal(bad.length,0,`${theme} ${v.name} 대비 4.5:1 아래 ${JSON.stringify(bad)}`);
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
for(const theme of THEMES){
  for(const v of [VIEWPORTS[1],VIEWPORTS[2]]){
    test(`#10659 대비 ${theme} ${v.name}`,{timeout:180000},async t=>{
      await contrastCase(t,v,theme);
    });
  }
}
