// #10631 브라우저 시험: 저장한 AI 답 다시 보기, 긴 답 첫 줄과 저장 단추, 현재 읽기, 부르는 말.
// 390x844 와 1440x900 · 글씨 '기본'과 '매우 크게'. 화면에 보이는 단추로 움직인다.
const {test,before,after}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const {chromium}=require(process.env.BOOKAI_PLAYWRIGHT||'playwright');
const base=process.env.B61_BASE_URL;
const CAPTURE=process.env.B61_CAPTURE_DIR||'';

const VIEWPORTS=[
  {name:'390',width:390,height:844,mobile:true},
  {name:'1440',width:1440,height:900,mobile:false}
];
const FONTS=[{value:'base',label:'기본'},{value:'xl',label:'매우 크게'}];
const BASE_FONT={'390':16,'1440':17};
const QUESTION='이 장에서 가장 중요한 것은 무엇인가요?';
const FIRST_LINE='첫째, 이 장은 창조의 시작과 사람에게 주어진 책임을 보여 줍니다.';
const LONG_PARTS=[
  FIRST_LINE,
  '둘째, 빛과 어둠을 나누시고 하늘과 땅을 질서 있게 만드신 장면이 이어집니다. 이 부분은 긴 답에서 첫 줄이 화면 위쪽에 보이는지, 끝까지 내렸을 때 저장 단추가 입력칸에 가리지 않는지 확인하기 위한 문단입니다.',
  '셋째, 바다와 땅과 식물과 해와 달과 별과 물고기와 새와 육지 동물과 사람이 차례로 등장합니다. 이 문단은 답 길이를 800자가 넘게 만들기 위해 충분히 길게 적었습니다.',
  '넷째, 사람은 하나님의 형상대로 지음을 받았고 땅을 다스리는 책임을 맡았습니다. 이 문단도 저장한 답 전체가 다시 열었을 때 빠짐없이 보이는지 확인하는 데 씁니다.',
  '다섯째, 일곱째 날에는 일을 마치시고 쉬셨습니다. 마지막 문단까지 저장한 기억에서 그대로 다시 보여야 합니다.'
];
const EXPECTED_ANSWER=LONG_PARTS.join('\n\n');
const RAW_ANSWER='독자님, '+EXPECTED_ANSWER;
const FIRST_TEXT='첫째, 이 장은 창조의 시작과 사람에게 주어진 책임을 보여 줍니다.';
const norm=value=>String(value||'').replace(/\s+/g,' ').trim();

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
  const baseOrigin=new URL(base).origin;
  await context.route('**/*',route=>{
    const req=route.request();
    const u=new URL(req.url());
    if(u.origin!==baseOrigin)return route.abort();
    if(u.pathname==='/api/storymemory-ai'){
      return route.fulfill({status:200,contentType:'application/json',body:JSON.stringify({ok:true,answer:RAW_ANSWER})});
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
  await p.locator('#askInput').fill(QUESTION);
  await tap(p.locator('#sendBtn'));
  await p.waitForFunction(text=>[...document.querySelectorAll('#chatThread .msg.ai:not(.sm-pending) .md-body')]
    .some(el=>String(el.innerText||'').includes(text)),FIRST_TEXT.slice(0,12),{timeout:15000});
  await p.waitForTimeout(200);
}
async function shot(ctx,name){
  if(!CAPTURE)return;
  fs.mkdirSync(CAPTURE,{recursive:true});
  await ctx.p.screenshot({path:path.join(CAPTURE,`10631-${ctx.v.name}-${ctx.font||'base'}-${name}.png`),animations:'disabled'});
}
async function jumpDiagnostics(p,selector){
  return p.evaluate(sel=>{
    const button=document.querySelector(sel);
    const rect=el=>{const b=el.getBoundingClientRect();return {left:b.left,top:b.top,right:b.right,bottom:b.bottom,width:b.width,height:b.height};};
    const scrollables=[];
    let el=button?.parentElement;
    while(el){
      const cs=getComputedStyle(el);
      if(el.scrollHeight>el.clientHeight+1||/(auto|scroll)/.test((cs.overflowY||'')+' '+(cs.overflow||''))){
        scrollables.push({tag:el.tagName,id:el.id,className:String(el.className||''),scrollTop:el.scrollTop,clientHeight:el.clientHeight,scrollHeight:el.scrollHeight,overflow:cs.overflow,overflowY:cs.overflowY,rect:rect(el)});
      }
      el=el.parentElement;
    }
    const r=button?.getBoundingClientRect();
    const hit=r?document.elementFromPoint(r.left+r.width/2,r.top+r.height/2):null;
    const b=button?rect(button):null;
    const visible=!!(b&&b.right>0&&b.left<innerWidth&&b.bottom>0&&b.top<innerHeight);
    return {ok:!!button&&!!hit&&(hit===button||button.contains(hit)),visible,button:b,hit:hit?String(hit.className||hit.tagName||''):null,viewport:{width:innerWidth,height:innerHeight},scrollables};
  },selector);
}
async function swipeMemoryRail(ctx){
  const {p,v}=ctx;
  const box=await p.locator('#reader .memory-rail').boundingBox();
  if(!box)return;
  if(v.mobile){
    if(!ctx.cdp)ctx.cdp=await ctx.context.newCDPSession(p);
    const x=Math.round(box.x+box.width/2);
    const y0=Math.round(box.y+box.height*0.78);
    const y1=Math.round(box.y+box.height*0.22);
    await ctx.cdp.send('Input.dispatchTouchEvent',{type:'touchStart',touchPoints:[{x,y:y0,id:1}]});
    for(let i=1;i<=7;i++)await ctx.cdp.send('Input.dispatchTouchEvent',{type:'touchMove',touchPoints:[{x,y:Math.round(y0+(y1-y0)*i/7),id:1}]});
    await ctx.cdp.send('Input.dispatchTouchEvent',{type:'touchEnd',touchPoints:[]});
  }else{
    await p.mouse.move(box.x+box.width/2,box.y+box.height/2);
    await p.mouse.wheel(0,1400);
  }
  await p.waitForTimeout(200);
}
async function revealJump(ctx,selector){
  let diag=await jumpDiagnostics(ctx.p,selector);
  console.log(`MEMORY_JUMP_DIAG before ${selector} ${JSON.stringify(diag)}`);
  for(let i=0;i<14&&!diag.ok;i++){
    await swipeMemoryRail(ctx);
    diag=await jumpDiagnostics(ctx.p,selector);
  }
  console.log(`MEMORY_JUMP_DIAG after ${selector} ${JSON.stringify(diag)}`);
  return diag;
}
async function chatLayout(p){
  return p.evaluate(()=>{
    const t=document.getElementById('chatThread');
    const tr=t.getBoundingClientRect();
    const users=[...t.querySelectorAll('.msg.user')];
    const q=users[users.length-1];
    const answers=[...t.querySelectorAll('.msg.ai:not(.sm-pending)')];
    const a=answers[answers.length-1];
    const md=a.querySelector('.md-body');
    const qr=q.getBoundingClientRect(), ar=md.getBoundingClientRect();
    const norm=value=>String(value||'').replace(/\s+/g,' ').trim();
    return {
      questionVisible:qr.top>=tr.top-1&&qr.bottom<=tr.bottom+1,
      answerTopVisible:ar.top>=tr.top-1&&ar.top<tr.bottom-1,
      answerText:norm(md.innerText),
      rawText:md.innerText,
      chatFont:parseFloat(getComputedStyle(md).fontSize)
    };
  });
}
async function overlapWithMemoryActions(entry){
  return entry.evaluate(el=>{
    const body=el.querySelector('.user-memory-body');
    const first=body?.querySelector('p,li')||body?.firstElementChild||body;
    const r=e=>{const b=e.getBoundingClientRect();return {left:b.left,top:b.top,right:b.right,bottom:b.bottom,width:b.width,height:b.height};};
    const firstRect=first?r(first):null;
    const buttons=[...el.querySelectorAll('.user-memory-actions button')].map(r);
    const hit=(a,b)=>!!a&&!!b&&!(a.right<=b.left||a.left>=b.right||a.bottom<=b.top||a.top>=b.bottom);
    return {first:firstRect,buttons,overlaps:buttons.some(b=>hit(firstRect,b))};
  });
}
async function verifySavedInCurrent(ctx,expected,chatFont){
  const {p}=ctx;
  await closeAi(ctx);
  await openMemory(ctx);
  const notice=await p.locator('#annotationGlobalNotice').innerText().catch(()=> '');
  assert.ok(!notice.includes('이 장에는 아직 없습니다'),`${ctx.v.name} 현재 읽기에 빈 안내가 없음`);
  const entry=p.locator('#userMemoryList .user-memory-entry.user-memory-ai').filter({hasText:'첫째, 이 장은'}).first();
  await entry.waitFor({state:'visible',timeout:10000});
  const collapsedOverlap=await overlapWithMemoryActions(entry);
  assert.equal(collapsedOverlap.overlaps,false,`${ctx.v.name} 접힌 답 첫 줄이 ✎·× 단추와 겹치지 않음 ${JSON.stringify(collapsedOverlap)}`);
  const toggle=entry.locator('.user-memory-toggle');
  assert.equal((await toggle.innerText()).trim(),'전체 보기',`${ctx.v.name} 접힌 답은 전체 보기`);
  await toggle.click();
  await p.waitForFunction(el=>el.classList.contains('is-open'),await entry.elementHandle(),{timeout:5000});
  assert.equal((await toggle.innerText()).trim(),'접기',`${ctx.v.name} 펼친 답은 접기`);
  const expandedOverlap=await overlapWithMemoryActions(entry);
  assert.equal(expandedOverlap.overlaps,false,`${ctx.v.name} 펼친 답 첫 줄이 ✎·× 단추와 겹치지 않음 ${JSON.stringify(expandedOverlap)}`);
  const saved=await entry.evaluate(el=>{
    const body=el.querySelector('.user-memory-body');
    const p=body?.querySelector('p')||body;
    const q=el.querySelector('.user-memory-question');
    const qText=q?.querySelector('span')||q;
    const jump=el.querySelector('.user-memory-jump');
    const toggle=el.querySelector('.user-memory-toggle');
    const r=e=>{const b=e.getBoundingClientRect();return {height:b.height,width:b.width};};
    return {
      body:String(body?.innerText||'').replace(/\s+/g,' ').trim(),
      question:q?String(q.innerText||'').trim():'',
      bodyFont:parseFloat(getComputedStyle(p).fontSize),
      questionFont:parseFloat(getComputedStyle(qText).fontSize),
      jumpH:r(jump).height,
      toggleH:r(toggle).height,
      hasJump:!!jump&&jump.getBoundingClientRect().width>0
    };
  });
  assert.equal(saved.body,expected,`${ctx.v.name} 저장한 답 글이 받은 답과 같음`);
  assert.ok(saved.question.includes(QUESTION),`${ctx.v.name} 저장한 질문이 함께 보임`);
  assert.equal(saved.hasJump,true,`${ctx.v.name} 본문으로 가기 단추가 펼침 안에 있음`);
  assert.equal(saved.bodyFont,chatFont,`${ctx.v.name} 펼친 답 글씨가 대화창 답과 같음`);
  assert.equal(saved.questionFont,chatFont,`${ctx.v.name} 펼친 질문 글씨가 대화창 답과 같음`);
  assert.ok(saved.jumpH>=44,`${ctx.v.name} 본문으로 가기 단추 높이 44px 이상 (${saved.jumpH})`);
  assert.ok(saved.toggleH>=44,`${ctx.v.name} 펼치는 단추 높이 44px 이상 (${saved.toggleH})`);
  await shot(ctx,'current-open');
  const currentHit=await revealJump(ctx,'#userMemoryList .user-memory-jump');
  assert.equal(currentHit.ok,true,`${ctx.v.name} 현재 읽기 본문으로 가기 가운데 elementFromPoint 가 그 단추 ${JSON.stringify(currentHit)}`);
  const jump=entry.locator('.user-memory-jump');
  if(await jump.count())await jump.click();
  await p.waitForSelector('#reader.active',{timeout:10000});
  if(ctx.v.mobile)await p.waitForFunction(()=>!document.body.classList.contains('memory-open'),null,{timeout:5000});
  return entry;
}
async function verifyGlobal(ctx,expected,chatFont){
  const {p,tap}=ctx;
  await openMemory(ctx);
  await tap(p.locator('[data-memory-scope="global"]'));
  await p.waitForFunction(()=>document.querySelectorAll('#globalMemoryOverview .global-context-card').length>0,null,{timeout:10000});
  const toggle=p.locator('#globalMemoryOverview .global-ai-entry-toggle').filter({hasText:'첫째, 이 장은'}).first();
  await toggle.waitFor({state:'visible',timeout:10000});
  assert.match(await toggle.innerText(),/전체 보기/,`${ctx.v.name} 전체 기억 접힌 답은 전체 보기`);
  await toggle.click();
  await p.waitForFunction(()=>[...document.querySelectorAll('#globalMemoryOverview .global-ai-entry-detail')].some(el=>!el.hidden),null,{timeout:5000});
  assert.match(await toggle.innerText(),/접기/,`${ctx.v.name} 전체 기억 펼친 답은 접기`);
  const data=await p.evaluate(()=>{
    const entry=[...document.querySelectorAll('#globalMemoryOverview .global-ai-entry')].find(el=>el.innerText.includes('첫째, 이 장은'));
    if(!entry)return null;
    const detail=entry.querySelector('.global-ai-entry-detail');
    const ans=detail.querySelector('.global-ai-answer');
    const p=ans?.querySelector('p')||ans;
    const q=detail.querySelector('.global-ai-question');
    const qText=q?.querySelector('span')||q;
    const jump=detail.querySelector('.global-ai-jump');
    const toggle=entry.querySelector('.global-ai-entry-toggle');
    const r=e=>{const b=e.getBoundingClientRect();return {height:b.height,width:b.width};};
    return {
      hidden:detail.hidden,
      body:String(ans?.innerText||'').replace(/\s+/g,' ').trim(),
      q:String(q?.innerText||'').trim(),
      jump:!!jump,
      bodyFont:parseFloat(getComputedStyle(p).fontSize),
      questionFont:parseFloat(getComputedStyle(qText).fontSize),
      jumpH:r(jump).height,
      toggleH:r(toggle).height
    };
  });
  assert.ok(data&&!data.hidden,`${ctx.v.name} 전체 기억에서 답이 그 자리에서 펼쳐짐`);
  assert.equal(data.body,expected,`${ctx.v.name} 전체 기억에서 답 전체가 보임`);
  assert.ok(data.q.includes(QUESTION),`${ctx.v.name} 전체 기억에서 저장한 질문이 함께 보임`);
  assert.equal(data.jump,true,`${ctx.v.name} 전체 기억 안에 본문으로 가기 단추가 있음`);
  assert.equal(data.bodyFont,chatFont,`${ctx.v.name} 전체 기억 펼친 답 글씨가 대화창 답과 같음`);
  assert.equal(data.questionFont,chatFont,`${ctx.v.name} 전체 기억 펼친 질문 글씨가 대화창 답과 같음`);
  assert.ok(data.jumpH>=44,`${ctx.v.name} 전체 기억 본문으로 가기 높이 44px 이상 (${data.jumpH})`);
  assert.ok(data.toggleH>=44,`${ctx.v.name} 전체 기억 펼치는 단추 높이 44px 이상 (${data.toggleH})`);
  await shot(ctx,'global-open');
  const jumpDiag=await revealJump(ctx,'#globalMemoryOverview .global-ai-jump');
  assert.equal(jumpDiag.ok,true,`${ctx.v.name} 전체 기억 본문으로 가기 가운데 elementFromPoint 가 그 단추 ${JSON.stringify(jumpDiag)}`);
  try{
    await p.locator('#globalMemoryOverview .global-ai-jump').first().click();
  }catch(error){
    throw new Error(`${error.message}\nGLOBAL_JUMP_DIAG ${JSON.stringify(jumpDiag)}`);
  }
  await p.waitForSelector('#reader.active',{timeout:10000});
}

async function runCase(t,v,font){
  const ctx=await openApp(t,v);
  ctx.font=font.value;
  const {p}=ctx;
  await openGenesis1(ctx);
  await setFont(ctx,font.value);
  await openAi(ctx);
  await ask(ctx);
  const layout=await chatLayout(p);
  assert.ok(layout.questionVisible,`${v.name} ${font.label} 답이 오면 내 질문이 창 위쪽에 보임`);
  assert.ok(layout.answerTopVisible,`${v.name} ${font.label} 답의 첫 줄이 창 위쪽에 보임`);
  assert.ok(!layout.rawText.trim().startsWith('독자님'),`${v.name} ${font.label} 답이 부르는 말로 시작하지 않음`);
  assert.equal(layout.answerText,norm(EXPECTED_ANSWER),`${v.name} ${font.label} 받은 답 글 그대로`);
  if(font.value==='xl')assert.ok(layout.chatFont>BASE_FONT[v.name],`${v.name} 매우 크게에서 글씨가 더 커짐 ${layout.chatFont}`);
  await shot(ctx,'answer-arrived');

  await p.evaluate(()=>{const t=document.getElementById('chatThread');t.scrollTop=t.scrollHeight;});
  await p.waitForTimeout(120);
  await shot(ctx,'answer-bottom');
  const bottom=await p.evaluate(()=>{
    const thread=document.getElementById('chatThread');
    const msg=[...document.querySelectorAll('#chatThread .msg.ai:not(.sm-pending)')].at(-1);
    const save=msg.querySelector('.save-ai-memory');
    const ask=document.querySelector('.ai-panel .ask');
    const r=e=>{const b=e.getBoundingClientRect();return {top:b.top,bottom:b.bottom,left:b.left,right:b.right,width:b.width,height:b.height};};
    const sr=save.getBoundingClientRect();
    const hit=document.elementFromPoint(sr.left+sr.width/2,sr.top+sr.height/2);
    return {save:r(save),thread:r(thread),ask:r(ask),hitIsSave:!!hit&&(hit===save||save.contains(hit)),hitClass:String(hit?.className||'')};
  });
  assert.ok(bottom.save.top>=bottom.thread.top-0.5&&bottom.save.bottom<=bottom.thread.bottom+0.5,
    `${v.name} ${font.label} 끝까지 내리면 저장 단추가 답 영역 안에 있음`);
  assert.ok(bottom.save.bottom<=bottom.ask.top+0.5,
    `${v.name} ${font.label} 저장 단추가 입력칸에 가리지 않음`);
  assert.equal(bottom.hitIsSave,true,`${v.name} ${font.label} 저장 단추 가운데 elementFromPoint 가 그 단추 (${bottom.hitClass})`);
  const saveBtn=p.locator('#chatThread .msg.ai:not(.sm-pending) .save-ai-memory').last();
  await ctx.tap(saveBtn);
  await p.waitForFunction(()=>[...document.querySelectorAll('#chatThread .save-ai-memory')].some(b=>/기억 저장됨/.test(b.textContent||'')),null,{timeout:5000});
  await p.waitForTimeout(250);

  await verifySavedInCurrent(ctx,norm(EXPECTED_ANSWER),layout.chatFont);
  await verifyGlobal(ctx,norm(EXPECTED_ANSWER),layout.chatFont);

  await p.reload({waitUntil:'domcontentloaded'});
  await p.waitForFunction(()=>window.BookAIReady,{timeout:30000});
  await p.evaluate(()=>window.BookAIReady);
  await openGenesis1(ctx);
  await openMemory(ctx);
  const reopened=p.locator('#userMemoryList .user-memory-entry.user-memory-ai').filter({hasText:'첫째, 이 장은'}).first();
  await reopened.waitFor({state:'visible',timeout:10000});
  await reopened.locator('.user-memory-toggle').click();
  const body=await reopened.locator('.user-memory-body').innerText();
  assert.equal(norm(body),norm(EXPECTED_ANSWER),`${v.name} ${font.label} 새로 열어도 저장한 답 전체가 같음`);

  await p.evaluate(()=>{
    const key='storymemory.userMemories.v1';
    const rows=JSON.parse(BookAIStorage.getItem(key)||'[]');
    rows.push({id:'legacy-ai-10631',kind:'ai',title:'옛 AI 답',body:'옛 저장 답 전체를 여기에서 봅니다.',source:'창세기 1장',context:'창세기 1장',createdAt:Date.now()-1000,updatedAt:Date.now()-1000});
    BookAIStorage.setItem(key,JSON.stringify(rows));
    loadUserMemories();
    renderUserMemoryList();
  });
  const legacy=p.locator('#userMemoryList .user-memory-entry.user-memory-ai').filter({hasText:'옛 저장 답 전체'}).first();
  await legacy.waitFor({state:'visible',timeout:10000});
  await legacy.locator('.user-memory-toggle').click();
  const legacyData=await legacy.evaluate(el=>({
    body:String(el.querySelector('.user-memory-body')?.innerText||'').trim(),
    hasJump:!!el.querySelector('.user-memory-jump'),
    hasQuestion:!!el.querySelector('.user-memory-question')
  }));
  assert.ok(legacyData.body.includes('옛 저장 답 전체'),`${v.name} ${font.label} 옛 AI 기억도 열림`);
  assert.equal(legacyData.hasJump,true,`${v.name} ${font.label} 옛 AI 기억에도 본문으로 가기 단추`);
  assert.equal(legacyData.hasQuestion,false,`${v.name} ${font.label} 옛 AI 기억에는 질문이 없어도 열림`);

  await p.evaluate(()=>{
    const locator=document.querySelector('#readerPageBody [data-source-locator]')?.getAttribute('data-source-locator')||null;
    __smAnnotations.push({id:'legacy-highlight-10631',seq:999999,context:__smCurrentReaderLabel,page:Number(readerPageIndex||0),
      verse:'1',source:__smCurrentReaderLabel+' · 페이지 1',text:'빛',type:'hl-mint',locator});
    saveAnnotations();
    renderAnnotationMemoryList();
  });
  const ann=p.locator('#annotationMemoryList .annotation-memory-entry').first();
  await ann.waitFor({state:'visible',timeout:10000});
  await ann.click();
  await p.waitForSelector('#reader.active',{timeout:10000});
  console.log(`#10631 ${v.name} ${font.label}: chat=${layout.chatFont}px`);
}

for(const v of VIEWPORTS){
  for(const font of FONTS){
    test(`#10631-1 저장한 답·긴 답 화면·현재 읽기·부르는 말 ${v.name} ${font.label}`,{timeout:900000},async t=>{
      await runCase(t,v,font);
    });
  }
}
