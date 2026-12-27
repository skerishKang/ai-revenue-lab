// #10586 휴대폰에서 막히는 것 9개 + #10583 활동 카드 절 표기.
// 390×844 터치와 1440×900 에서 화면에 보이는 단추와 실제 터치로만 움직인다.
const {test,before,after}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const {chromium}=require(process.env.BOOKAI_PLAYWRIGHT||'playwright');
const base=process.env.B61_BASE_URL;
const CAPTURE=process.env.B61_CAPTURE_DIR||'';
const AI_ANSWER=Array.from({length:10},(_,i)=>`${i+1}. 이 장의 본문은 처음 하늘과 땅을 만드신 이야기로 시작하며, 사람을 지으시고 쉬게 하신 내용을 담고 있습니다.`).join('\n\n')+'\n\n10. 마지막 문단까지 글자를 잘라 내지 않고 모두 보여 줍니다.';
const VIEWPORTS=[{name:'390',width:390,height:844,mobile:true},{name:'1440',width:1440,height:900,mobile:false}];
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
    fs.writeFileSync(path.join(CAPTURE,'metrics.json'),JSON.stringify(METRICS,null,2));
  }
  await browser?.close();
});

async function open(t,v,opts={}){
  const context=await browser.newContext({viewport:{width:v.width,height:v.height},locale:'ko-KR',reducedMotion:'reduce',hasTouch:true,isMobile:v.mobile});
  t.after(()=>context.close());
  if(opts.init)await context.addInitScript(opts.init,opts.initArg);
  const p=await context.newPage();
  p.setDefaultTimeout(15000);
  const baseOrigin=new URL(base).origin;
  await p.route('**/*',route=>{
    const u=new URL(route.request().url());
    if(u.origin!==baseOrigin)return route.abort();
    if(opts.aiAnswer&&u.pathname==='/api/storymemory-ai')return route.fulfill({status:200,contentType:'application/json',body:JSON.stringify({ok:true,answer:AI_ANSWER})});
    return route.continue();
  });
  await p.goto(base,{waitUntil:'domcontentloaded'});
  await p.waitForFunction(()=>window.BookAIReady,{timeout:30000});
  await p.evaluate(()=>window.BookAIReady);
  const cdp=await context.newCDPSession(p);
  const tap=async locator=>{
    await locator.waitFor({state:'visible'});
    await locator.tap();
  };
  return {context,p,cdp,tap,v};
}
async function shot(p,v,name){
  if(!CAPTURE)return;
  fs.mkdirSync(CAPTURE,{recursive:true});
  await p.screenshot({path:path.join(CAPTURE,`${name}-${v.name}.png`)});
}
async function openReader(ctx,opts={}){
  const {p,tap}=ctx;
  await tap(p.locator('#openBook'));
  await p.waitForSelector('#index.active');
  await p.waitForTimeout(250);
  await tap(p.locator('#openChapter'));
  await p.waitForSelector('#reader.active');
  await p.waitForSelector('#readerPageBody .verse');
  await p.waitForTimeout(1100);
  return opts;
}
async function chooseChapter(ctx,book,chapter,chapterLabel){
  const {p,tap}=ctx;
  await tap(p.locator('#bookNamePick'));
  await p.waitForSelector('#sm7573BookPicker');
  const bookBtn=p.locator('.sm7573-book-btn',{hasText:new RegExp(`^${book}$`)});
  await bookBtn.scrollIntoViewIfNeeded();
  await tap(bookBtn);
  await p.waitForSelector('#sm7573ChapterGrid');
  await tap(p.locator('#sm7573ChapterGrid .sm7573-grid-cell').nth(chapter-1));
  await p.waitForSelector('#reader.active');
  await p.waitForFunction(lbl=>__smCurrentReaderLabel===lbl,chapterLabel,{timeout:15000});
  await p.waitForTimeout(900);
}
async function toLibrary(ctx){
  const {p,tap}=ctx;
  await tap(p.locator('#v2ChapterChip'));
  await p.waitForSelector('#sm7573ChapterGrid');
  await tap(p.locator('.sm7573-grid-otherbooks'));
  await p.waitForSelector('#index.active');
  await p.waitForTimeout(200);
  await tap(p.locator('#index [data-back="library"]'));
  await p.waitForSelector('#library.active');
  await p.waitForTimeout(300);
}
async function openAi(ctx){
  const {p,tap,v}=ctx;
  if(await p.evaluate(()=>document.body.classList.contains('ai-open')))return;
  if(v.mobile)await tap(p.locator('#mobileDock button[data-mobile="ai"]'));
  else await tap(p.locator('#aiRailTab'));
  await p.waitForSelector('body.ai-open');
  await p.waitForTimeout(250);
}
async function closeAi(ctx){
  const {p,tap}=ctx;
  if(!(await p.evaluate(()=>document.body.classList.contains('ai-open'))))return;
  await tap(p.locator('.ai-panel .sheet-close'));
  await p.waitForFunction(()=>!document.body.classList.contains('ai-open'));
  await p.waitForTimeout(200);
}
async function openSettings(ctx){
  const {p,tap}=ctx;
  await tap(p.locator('#smalOverflowBtn'));
  await p.waitForTimeout(200);
  await tap(p.locator('.srsg-btn'));
  await p.waitForSelector('#smReaderSettingsPanel');
  await p.waitForFunction(()=>document.body.classList.contains('smr-open'));
  await p.waitForTimeout(200);
}
async function closeSettings(ctx){
  const {p,tap}=ctx;
  await tap(p.locator('.srsg-x'));
  await p.waitForFunction(()=>!document.body.classList.contains('smr-open'));
  await p.waitForTimeout(200);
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
function touchSwipe(ctx,x1,y1,x2,y2){
  const {cdp,p}=ctx;
  return (async()=>{
    await cdp.send('Input.dispatchTouchEvent',{type:'touchStart',touchPoints:[{x:x1,y:y1,id:1}]});
    for(let i=1;i<=6;i++){
      await cdp.send('Input.dispatchTouchEvent',{type:'touchMove',touchPoints:[{x:x1+(x2-x1)*i/6,y:y1+(y2-y1)*i/6,id:1}]});
      await p.waitForTimeout(12);
    }
    await cdp.send('Input.dispatchTouchEvent',{type:'touchEnd',touchPoints:[]});
  })();
}
async function pageCount(p){
  return (await p.locator('#readerPageCount').innerText()).trim();
}
async function waitPageChange(p,before,timeout=4000){
  try{
    await p.waitForFunction(prev=>document.getElementById('readerPageCount').textContent.trim()!==prev,before,{timeout});
    return true;
  }catch(_){return false;}
}
async function swipeGeometry(p,which){
  return p.evaluate(which=>{
    const stack=document.getElementById('paperStack').getBoundingClientRect();
    const vs=[...document.querySelectorAll('#readerPageBody .verse')];
    let y=stack.top+stack.height*0.45;
    const el=vs.find(v=>{const r=v.getBoundingClientRect();return r.top>stack.top+40&&r.bottom<stack.bottom-20&&r.width>80&&r.height>8;});
    if(el){const r=el.getBoundingClientRect();y=Math.min(Math.max(r.top+r.height/2,stack.top+45),stack.bottom-45);}
    let sx=stack.left+stack.width/2;
    if(which==='edgeLeft')sx=stack.right-6;
    if(which==='edgeRight')sx=stack.left+6;
    return {sx,y,left:stack.left,right:stack.right,top:stack.top,bottom:stack.bottom,width:stack.width,height:stack.height};
  },which);
}

test('#10586-1 다른 책 화면 책 이름으로 고르기 · 창세기 2장에서 시편 23편까지 6번 안에 · 단추 44px',{timeout:120000},async t=>{
  for(const v of VIEWPORTS){
    const ctx=await open(t,v);
    const {p,tap}=ctx;
    METRICS[v.name]=METRICS[v.name]||{};
    await tap(p.locator('#openBook'));
    await p.waitForSelector('#index.active');
    await p.waitForTimeout(250);
    const idxBtn=await p.locator('#bookNamePick').evaluate(b=>({text:b.textContent.trim(),h:b.getBoundingClientRect().height,w:b.getBoundingClientRect().width}));
    assert.equal(idxBtn.text,'책 이름으로 고르기',`${v.name} 단추 이름`);
    assert.ok(idxBtn.h>=44,`${v.name} 책 이름으로 고르기 높이 ${idxBtn.h}`);
    await chooseChapter(ctx,'창세기',2,'창세기 2장');
    // 여기부터 시편 23편까지 누른 횟수를 센다.
    let taps=0;
    await tap(p.locator('#v2ChapterChip'));taps++;
    await p.waitForSelector('#sm7573ChapterGrid');
    await tap(p.locator('.sm7573-grid-otherbooks'));taps++;
    await p.waitForSelector('#index.active');await p.waitForTimeout(200);
    await tap(p.locator('#bookNamePick'));taps++;
    await p.waitForSelector('#sm7573BookPicker');
    const picker=await p.evaluate(()=>{
      const bs=[...document.querySelectorAll('.sm7573-book-btn')];
      const vp={w:innerWidth,h:innerHeight};
      const rects=bs.map(b=>{const r=b.getBoundingClientRect();return {t:b.textContent,x:r.x,y:r.y,w:r.width,h:r.height,right:r.right,bottom:r.bottom}});
      const card=document.querySelector('.sm7573-books-card').getBoundingClientRect();
      const bodyEl=document.querySelector('.sm7573-books-body');
      const bodyRect=bodyEl?bodyEl.getBoundingClientRect():card;
      return {count:bs.length,labels:[...document.querySelectorAll('.sm7573-books-label')].map(x=>x.textContent.trim()),
        minH:Math.min(...rects.map(r=>r.h)),minW:Math.min(...rects.map(r=>r.w)),
        textOverflow:bs.filter(b=>b.scrollWidth>b.clientWidth+1).length,
        outside:rects.filter(r=>r.x<-0.5||r.y<-0.5||r.right>vp.w+0.5||r.bottom>vp.h+0.5).length,
        /* #10601: 390×844 에서 66권이 한 화면에 안 들어가면 카드 안에서 스크롤한다(이슈 지시). */
        outsideCard:rects.filter(r=>r.x<bodyRect.left-0.5||r.right>bodyRect.right+0.5).length,
        bodyScrolls:!!bodyEl&&bodyEl.scrollHeight>bodyEl.clientHeight+1,
        card:{top:card.top,bottom:card.bottom,left:card.left,right:card.right,height:card.height,width:card.width},viewport:vp};
    });
    METRICS[v.name].bookPicker=picker;
    await p.waitForTimeout(250);
    await shot(p,v,'book-picker');
    assert.equal(picker.count,66,`${v.name} 구약 39 + 신약 27 = 66권`);
    assert.deepEqual(picker.labels,['구약 39권','신약 27권'],`${v.name} 구약·신약 묶음`);
    assert.ok(picker.minH>=44,`${v.name} 책 단추 최소 높이 ${picker.minH}`);
    assert.equal(picker.textOverflow,0,`${v.name} 책 이름 넘침`);
    assert.equal(picker.outsideCard,0,`${v.name} 카드 밖 책 단추`);
    if(picker.outside>0)assert.equal(picker.bodyScrolls,true,`${v.name} 화면 밖 단추는 카드 안 스크롤로 닿을 수 있어야 한다`);
    else assert.equal(picker.outside,0,`${v.name} 화면 밖 책 단추`);
    assert.ok(picker.card.top>=-0.5&&picker.card.bottom<=v.height+0.5,`${v.name} 책 고르기 카드가 한 화면 안 ${JSON.stringify(picker.card)}`);
    const psalmBtn=p.locator('.sm7573-book-btn',{hasText:/^시편$/});
    await psalmBtn.scrollIntoViewIfNeeded();
    await tap(psalmBtn);taps++;
    await p.waitForSelector('#sm7573ChapterGrid');
    const grid=await p.evaluate(()=>{
      const cs=[...document.querySelectorAll('#sm7573ChapterGrid .sm7573-grid-cell')];
      const rs=cs.map(c=>c.getBoundingClientRect());
      return {count:cs.length,title:document.querySelector('#sm7573ChapterGrid .sm7573-grid-head strong').textContent,minH:Math.min(...rs.map(r=>r.height)),minW:Math.min(...rs.map(r=>r.width))};
    });
    assert.equal(grid.title,'시편',`${v.name} 고른 책 격자`);
    assert.equal(grid.count,150,`${v.name} 시편 150장`);
    assert.ok(grid.minH>=44&&grid.minW>=44,`${v.name} 장 칸 44px 이상 ${grid.minH}/${grid.minW}`);
    await tap(p.locator('#sm7573ChapterGrid .sm7573-grid-cell').nth(22));taps++;
    await p.waitForSelector('#reader.active');
    await p.waitForFunction(()=>__smCurrentReaderLabel==='시편 23장',{timeout:15000});
    await p.waitForTimeout(700);
    METRICS[v.name].tapsFromGenesis2ToPsalm23=taps;
    assert.ok(taps<=6,`${v.name} 창세기 2장에서 시편 23편까지 ${taps}번`);
    assert.equal(await p.evaluate(()=>__smCurrentReaderLabel),'시편 23장',`${v.name} 도착 장`);
  }
});

test('#10586-2 읽기 설정의 보기 방식 · 읽던 절 유지 · 새로 열어도 유지',{timeout:120000},async t=>{
  for(const v of VIEWPORTS){
    const ctx=await open(t,v);
    const {p,tap}=ctx;
    METRICS[v.name]=METRICS[v.name]||{};
    await openReader(ctx);
    const first=await pageCount(p);
    await tap(p.locator('#pageTurnNext'));
    assert.ok(await waitPageChange(p,first),`${v.name} 다음 쪽으로 넘어감`);
    await p.waitForTimeout(900);
    const marker=await p.evaluate(()=>{
      const inner=document.querySelector('#paper .paper-inner').getBoundingClientRect();
      const el=[...document.querySelectorAll('#readerPageBody .verse')].find(v=>{const r=v.getBoundingClientRect();return r.height>8&&r.bottom>inner.top&&r.top<inner.bottom;});
      return {text:(el?.textContent||'').replace(/\s+/g,' ').trim().slice(0,28),page:document.getElementById('readerPageCount').textContent.trim(),label:__smCurrentReaderLabel};
    });
    assert.ok(marker.text.length>=8,`${v.name} 넘긴 쪽 본문 표시`);
    await openSettings(ctx);
    const panelInfo=await p.evaluate(()=>{
      const panel=document.getElementById('smReaderSettingsPanel');
      const rect=panel.getBoundingClientRect();
      const view=panel.querySelector('[data-field="viewMode"]');
      const row=view?.closest('.srsg-row');
      const textLineCount=el=>{
        const tn=[...el.childNodes].filter(n=>n.nodeType===3&&n.textContent.trim());
        const texts=tn.length?tn:[el];
        const tops=new Set();
        texts.forEach(n=>{const rg=document.createRange();rg.selectNodeContents(n);[...rg.getClientRects()].filter(r=>r.width>0&&r.height>0).forEach(r=>tops.add(Math.round(r.top)));});
        return Math.max(1,tops.size);
      };
      const buttons=[...panel.querySelectorAll('.srsg-seg button,.srsg-sw button')].filter(b=>!b.closest('[data-field="readingMode"]')).map(b=>{
        const r=b.getBoundingClientRect(),cs=getComputedStyle(b);
        return {text:b.textContent.trim(),w:Math.round(r.width*10)/10,h:Math.round(r.height*10)/10,lines:textLineCount(b),font:parseFloat(cs.fontSize),
          overflow:b.scrollWidth>b.clientWidth+1||b.scrollHeight>b.clientHeight+1,outside:r.left<rect.left-0.5||r.right>rect.right+0.5};
      });
      return {rect:{x:rect.x,y:rect.y,w:rect.width,h:rect.height},scrollHeight:panel.scrollHeight,overflowX:panel.scrollWidth>panel.clientWidth+1,
        viewTexts:view?[...view.querySelectorAll('button')].map(b=>b.textContent.trim()):[],
        help:row?.querySelector('.srsg-desc')?.textContent||'',
        buttons};
    });
    METRICS[v.name].readingSettings=panelInfo;
    await shot(p,v,'reading-settings');
    assert.deepEqual(panelInfo.viewTexts,['쪽 보기','이어 보기'],`${v.name} 보기 방식 두 단추`);
    assert.equal(panelInfo.help,'이어 보기는 아래로 내려 가며 읽습니다.',`${v.name} 보기 방식 도움말`);
    assert.equal(panelInfo.overflowX,false,`${v.name} 설정 가로 넘침`);
    assert.ok(panelInfo.buttons.every(b=>b.lines===1&&!b.overflow&&!b.outside),`${v.name} 설정 단추 한 줄·칸 안 ${JSON.stringify(panelInfo.buttons.filter(b=>b.lines!==1||b.overflow||b.outside))}`);
    assert.ok(panelInfo.buttons.every(b=>b.h>=44),`${v.name} 설정 단추 높이 44 이상`);
    await tap(p.locator('[data-field="viewMode"] button[data-value="flow"]'));
    await p.waitForFunction(()=>readerViewMode==='flow'&&document.getElementById('reader').classList.contains('flow-mode'));
    await closeSettings(ctx);
    await p.waitForTimeout(800);
    const inFlow=await p.evaluate(snippet=>{
      const inner=document.querySelector('#paper .paper-inner').getBoundingClientRect();
      const el=[...document.querySelectorAll('#readerPageBody .verse')].find(x=>x.textContent.replace(/\s+/g,' ').trim().includes(snippet));
      if(!el)return {found:false,mode:readerViewMode};
      const r=el.getBoundingClientRect();
      const toolbar=document.querySelector('.reader-toolbar,[data-reader-view]');
      return {found:true,mode:readerViewMode,flowClass:document.getElementById('reader').classList.contains('flow-mode'),
        visible:r.bottom>inner.top&&r.top<inner.bottom&&r.height>0,top:r.top,bottom:r.bottom,innerTop:inner.top,innerBottom:inner.bottom,
        scrollTop:document.querySelector('#paper .paper-inner').scrollTop,label:__smCurrentReaderLabel,
        toolbarVisible:toolbar?window.getComputedStyle(toolbar).display!=='none'&&!!toolbar.getClientRects().length:false};
    },marker.text);
    assert.ok(inFlow.found&&inFlow.mode==='flow'&&inFlow.flowClass,`${v.name} 이어 보기 전환 ${JSON.stringify(inFlow)}`);
    assert.ok(inFlow.visible,`${v.name} 바꾸면 읽던 절이 화면에 있음 ${JSON.stringify(inFlow)}`);
    assert.equal(inFlow.toolbarVisible,false,`${v.name} 숨긴 도구 막대를 다시 꺼내지 않음`);
    await p.reload({waitUntil:'domcontentloaded'});
    await p.waitForFunction(()=>window.BookAIReady,{timeout:30000});
    await p.evaluate(()=>window.BookAIReady);
    await p.waitForTimeout(400);
    assert.match(await p.locator('#openBook').innerText(),/계속 읽기/,`${v.name} 기록이 있으면 계속 읽기`);
    await tap(p.locator('#openBook'));
    await p.waitForSelector('#reader.active');
    await p.waitForFunction(()=>readerViewMode==='flow'&&document.getElementById('reader').classList.contains('flow-mode'),{timeout:15000});
    await p.waitForTimeout(900);
    const reopened=await p.evaluate(snippet=>{
      const inner=document.querySelector('#paper .paper-inner').getBoundingClientRect();
      const el=[...document.querySelectorAll('#readerPageBody .verse')].find(x=>x.textContent.replace(/\s+/g,' ').trim().includes(snippet));
      if(!el)return {found:false,mode:readerViewMode,label:__smCurrentReaderLabel};
      const r=el.getBoundingClientRect();
      return {found:true,mode:readerViewMode,label:__smCurrentReaderLabel,visible:r.bottom>inner.top&&r.top<inner.bottom&&r.height>0,scrollTop:document.querySelector('#paper .paper-inner').scrollTop,top:r.top,bottom:r.bottom,innerTop:inner.top,innerBottom:inner.bottom};
    },marker.text);
    assert.equal(reopened.mode,'flow',`${v.name} 새로 열어도 이어 보기`);
    assert.equal(reopened.label,'창세기 1장',`${v.name} 새로 열어도 책·장`);
    assert.ok(reopened.found&&reopened.visible,`${v.name} 새로 열어도 읽던 절 자리 유지 ${JSON.stringify(reopened)}`);
  }
});

test('#10586-3 진짜 터치로 100px 밀기 · 가장자리 시작 포함 · 위아래·글자 선택은 안 넘어감',{timeout:120000},async t=>{
  for(const v of VIEWPORTS){
    const ctx=await open(t,v);
    const {p,cdp}=ctx;
    METRICS[v.name]=METRICS[v.name]||{};
    await openReader(ctx);
    assert.equal(await p.evaluate(()=>readerViewMode),'page',`${v.name} 쪽 보기로 시작`);
    const g=await swipeGeometry(p,'center');
    assert.ok(g.right-g.left>=280,`${v.name} 본문 폭`);
    // 1) 본문 가운데에서 왼쪽 100px → 다음 쪽
    let before=await pageCount(p);
    await touchSwipe(ctx,g.sx,g.y,g.sx-100,g.y);
    assert.ok(await waitPageChange(p,before),`${v.name} 가운데 왼쪽 100px 다음 쪽 (${before})`);
    await p.waitForTimeout(900);
    // 2) 가운데에서 오른쪽 100px → 앞 쪽
    before=await pageCount(p);
    await touchSwipe(ctx,g.sx,g.y,g.sx+100,g.y);
    assert.ok(await waitPageChange(p,before),`${v.name} 가운데 오른쪽 100px 앞 쪽 (${before})`);
    await p.waitForTimeout(900);
    // 3) 오른쪽 가장자리(turn-zone)에서 왼쪽 100px → 다음 쪽
    const geL=await swipeGeometry(p,'edgeLeft');
    before=await pageCount(p);
    await touchSwipe(ctx,geL.sx,geL.y,geL.sx-100,geL.y);
    assert.ok(await waitPageChange(p,before),`${v.name} 오른쪽 가장자리 왼쪽 100px 다음 쪽`);
    await p.waitForTimeout(900);
    // 4) 왼쪽 가장자리에서 오른쪽 100px → 앞 쪽
    const geR=await swipeGeometry(p,'edgeRight');
    before=await pageCount(p);
    await touchSwipe(ctx,geR.sx,geR.y,geR.sx+100,geR.y);
    assert.ok(await waitPageChange(p,before),`${v.name} 왼쪽 가장자리 오른쪽 100px 앞 쪽`);
    await p.waitForTimeout(900);
    // 5) 위아래로 밀기 → 안 넘어감
    const gv=await swipeGeometry(p,'center');
    before=await pageCount(p);
    await touchSwipe(ctx,gv.sx,gv.y,gv.sx+10,gv.y+96);
    await p.waitForTimeout(700);
    assert.equal(await pageCount(p),before,`${v.name} 위아래로 밀면 안 넘어감`);
    // 6) 글자를 고른 상태에서 왼쪽으로 밀기 → 안 넘어감
    await p.waitForTimeout(300);
    await selectFirstVerse(ctx);
    before=await pageCount(p);
    const gs=await swipeGeometry(p,'center');
    await touchSwipe(ctx,gs.sx,gs.y,gs.sx-100,gs.y);
    await p.waitForTimeout(700);
    assert.equal(await pageCount(p),before,`${v.name} 글자를 고를 때는 안 넘어감`);
    METRICS[v.name].swipe={centerLeft:true,centerRight:true,edgeLeft:true,edgeRight:true,verticalIgnored:true,selectionIgnored:true,stackWidth:Math.round(g.width)};
  }
});

test('#10586-4 작은 글씨 확대 · 메모 단추 44px · AI 답 글자 따라감 · 답 끝 가리지 않음 · 의견 입력 16px',{timeout:150000},async t=>{
  for(const v of VIEWPORTS){
    const ctx=await open(t,v,{aiAnswer:true});
    const {p,tap}=ctx;
    METRICS[v.name]=METRICS[v.name]||{};
    await openReader(ctx);
    // 1) 글자 고를 때 뜨는 도구: 색 점 4개 이름과 44px 누르는 자리
    await selectFirstVerse(ctx);
    const toolbar=await p.evaluate(()=>{
      const bar=document.getElementById('smalToolbar');
      const r=bar.getBoundingClientRect();
      const dots=[...bar.querySelectorAll('.smal-dot')].map(b=>{const br=b.getBoundingClientRect(),cs=getComputedStyle(b);return {name:b.textContent.trim(),aria:b.getAttribute('aria-label'),w:Math.round(br.width*10)/10,h:Math.round(br.height*10)/10,font:parseFloat(cs.fontSize),overflow:b.scrollWidth>b.clientWidth+1||b.scrollHeight>b.clientHeight+1};});
      return {rect:{left:r.left,right:r.right,top:r.top,bottom:r.bottom,width:r.width,height:r.height},dots,viewportWidth:innerWidth,withinViewport:r.left>=-0.5&&r.right<=innerWidth+0.5&&r.top>=-0.5&&r.bottom<=innerHeight+0.5};
    });
    METRICS[v.name].selectionToolbar=toolbar;
    await shot(p,v,'selection-toolbar');
    assert.deepEqual(toolbar.dots.map(d=>d.name),['노랑','초록','분홍','파랑'],`${v.name} 색 점 이름`);
    assert.ok(toolbar.dots.every(d=>d.h>=44&&d.w>=44&&!d.overflow),`${v.name} 색 점 누르는 자리 44px 이상 ${JSON.stringify(toolbar.dots)}`);
    assert.ok(toolbar.withinViewport,`${v.name} 선택 도구가 화면 안 ${JSON.stringify(toolbar.rect)}`);
    // 2) 메모 창: 입력 16px 이상, 취소·저장 14px 이상, 누르는 자리 44px 이상
    await tap(p.locator('#smalToolbar .smal-memo-btn'));
    await p.waitForSelector('#smalPop.show');
    await p.locator('#smalPopNote').fill('테스트 메모');
    const memo=await p.evaluate(()=>{
      const pop=document.getElementById('smalPop');
      const ta=document.getElementById('smalPopNote');
      const pr=pop.getBoundingClientRect();
      const btns=[...pop.querySelectorAll('.smal-pop-actions button')].filter(b=>b.getClientRects().length&&getComputedStyle(b).display!=='none').map(b=>{const r=b.getBoundingClientRect();return {text:b.textContent.trim(),font:parseFloat(getComputedStyle(b).fontSize),h:Math.round(r.height*10)/10,w:Math.round(r.width*10)/10,overflow:b.scrollWidth>b.clientWidth+1||b.scrollHeight>b.clientHeight+1};});
      return {textareaFont:parseFloat(getComputedStyle(ta).fontSize),textareaH:Math.round(ta.getBoundingClientRect().height*10)/10,buttons:btns,rect:{left:pr.left,right:pr.right,top:pr.top,bottom:pr.bottom,width:pr.width,height:pr.height},withinViewport:pr.left>=-0.5&&pr.right<=innerWidth+0.5&&pr.top>=-0.5&&pr.bottom<=innerHeight+0.5};
    });
    METRICS[v.name].memoPopup=memo;
    await shot(p,v,'memo-popup');
    assert.ok(memo.textareaFont>=16,`${v.name} 메모 입력 글자 ${memo.textareaFont}px`);
    assert.ok(memo.buttons.length>=2&&memo.buttons.every(b=>b.font>=14&&b.h>=44&&!b.overflow),`${v.name} 메모 취소·저장 ${JSON.stringify(memo.buttons)}`);
    assert.ok(memo.withinViewport,`${v.name} 메모 창 화면 안 ${JSON.stringify(memo.rect)}`);
    await tap(p.locator('#smalPopSave'));
    await p.waitForFunction(()=>!document.getElementById('smalPop').classList.contains('show'));
    await p.waitForTimeout(400);
    const badge=await p.evaluate(()=>{
      const b=document.querySelector('#readerPageBody .smal-badge')||document.querySelector('.smal-badge');
      if(!b)return null;
      const r=b.getBoundingClientRect();
      return {w:Math.round(r.width*10)/10,h:Math.round(r.height*10)/10,visible:r.width>0&&r.height>0,before:getComputedStyle(b,'::before').width};
    });
    METRICS[v.name].memoBadge=badge;
    assert.ok(badge&&badge.w>=44&&badge.h>=44&&badge.visible,`${v.name} 메모 보기 누르는 자리 44px 이상 ${JSON.stringify(badge)}`);
    await tap(p.locator('.smal-badge').first());
    await p.waitForSelector('#smalPop.show');
    assert.match(await p.locator('#smalPopNote').inputValue(),/테스트 메모/,`${v.name} 메모 보기 단추로 메모 창 열림`);
    await tap(p.locator('#smalPop .smal-pop-cancel'));
    await p.waitForFunction(()=>!document.getElementById('smalPop').classList.contains('show'));
    // 3) AI 답: 긴 답 전체, 설정 글자 크기 따라감, 답 끝의 기억에 저장이 입력줄에 가리지 않음
    await openAi(ctx);
    await tap(p.locator('.ai-panel .quick button').first());
    await p.waitForSelector('#chatThread .msg.ai:not(.sm-pending) .md-body',{timeout:15000});
    await p.waitForFunction(()=>[...document.querySelectorAll('#chatThread .msg.ai .md-body')].some(el=>el.innerText.includes('마지막 문단까지')),null,{timeout:10000});
    await p.waitForTimeout(400);
    const baseFont=await p.evaluate(()=>parseFloat(getComputedStyle(document.querySelector('#chatThread .msg.ai .md-body')).fontSize));
    const threadBox=await p.locator('#chatThread').boundingBox();
    await p.mouse.move(threadBox.x+threadBox.width/2,threadBox.y+threadBox.height/2);
    await p.mouse.wheel(0,6000);
    await p.waitForTimeout(250);
    await p.mouse.wheel(0,6000);
    await p.waitForTimeout(450);
    const bottom=await p.evaluate(()=>{
      const msg=[...document.querySelectorAll('#chatThread .msg.ai')].at(-1);
      const md=msg.querySelector('.md-body');
      const save=msg.querySelector('.save-ai-memory');
      const lastP=md.lastElementChild||md;
      const thread=document.getElementById('chatThread');
      const ask=document.querySelector('.ai-panel .ask');
      const r=e=>{const b=e.getBoundingClientRect();return {top:b.top,bottom:b.bottom,left:b.left,right:b.right,height:b.height,width:b.width};};
      const sr=r(save),tr=r(thread),ar=r(ask),lr=r(lastP);
      return {saveFont:parseFloat(getComputedStyle(save).fontSize),save:sr,thread:tr,ask:ar,lastP:lr,
        text:md.innerText,scroll:{top:thread.scrollTop,max:Math.max(0,thread.scrollHeight-thread.clientHeight)},
        coveredByAsk:sr.bottom>ar.top+0.5,insideThread:sr.top>=tr.top-0.5&&sr.bottom<=tr.bottom+0.5,lastInside:lr.bottom<=tr.bottom+0.5&&lr.top>=tr.top-0.5};
    });
    await shot(p,v,'ai-bottom');
    assert.ok(bottom.text.includes('마지막 문단까지')&&(bottom.text.match(/이 장의 본문은 처음 하늘과 땅을/g)||[]).length>=10,`${v.name} AI 답 글자를 잘라 내지 않음`);
    assert.ok(bottom.saveFont>=14,`${v.name} 기억에 저장 글자 ${bottom.saveFont}px`);
    assert.equal(bottom.coveredByAsk,false,`${v.name} 답 끝 기억에 저장이 입력줄에 가리지 않음 ${JSON.stringify({save:bottom.save,thread:bottom.thread,ask:bottom.ask})}`);
    assert.ok(bottom.insideThread,`${v.name} 답 끝 기억에 저장이 답 영역 안 ${JSON.stringify({save:bottom.save,thread:bottom.thread})}`);
    assert.ok(bottom.lastInside,`${v.name} 마지막 문단이 답 끝에서 보임 ${JSON.stringify({last:bottom.lastP,thread:bottom.thread})}`);
    METRICS[v.name].aiAnswer={baseFont,saveFont:bottom.saveFont,saveRect:bottom.save,threadRect:bottom.thread,askRect:bottom.ask,coveredByAsk:bottom.coveredByAsk,insideThread:bottom.insideThread,lastInside:bottom.lastInside};
    await closeAi(ctx);
    await openSettings(ctx);
    await tap(p.locator('.srsg-seg[data-field="fontSize"] button[data-value="xl"]'));
    await p.waitForTimeout(250);
    await closeSettings(ctx);
    await openAi(ctx);
    const bigFont=await p.evaluate(()=>parseFloat(getComputedStyle(document.querySelector('#chatThread .msg.ai .md-body')).fontSize));
    METRICS[v.name].aiAnswer.bigFont=bigFont;
    assert.ok(bigFont>baseFont+1,`${v.name} AI 답 글자가 읽기 설정을 따라감 ${baseFont} → ${bigFont}`);
    await closeAi(ctx);
    // 4) 의견 입력칸 16px 이상
    await toLibrary(ctx);
    await tap(p.locator('#libOverflow'));
    await p.waitForTimeout(200);
    await tap(p.locator('#libOverflowMenu .bookai-feedback-menu-item').filter({hasText:'의견 보내기'}));
    await p.waitForSelector('#bookaiFeedbackDialog[open]');
    await p.waitForTimeout(150);
    const fb=await p.evaluate(()=>{const ta=document.getElementById('bookaiFeedbackBody');const r=ta.getBoundingClientRect();return {font:parseFloat(getComputedStyle(ta).fontSize),w:r.width,h:r.height};});
    METRICS[v.name].feedbackTextarea=fb;
    assert.ok(fb.font>=16,`${v.name} 의견 입력칸 글자 ${fb.font}px`);
    await tap(p.locator('#bookaiFeedbackClose'));
    await p.waitForFunction(()=>!document.getElementById('bookaiFeedbackDialog').open);
  }
});

test('#10586-5 기억 창 0개일 때 전체 기억 안내와 이동',{timeout:120000},async t=>{
  for(const v of VIEWPORTS){
    const ctx=await open(t,v);
    const {p,tap}=ctx;
    METRICS[v.name]=METRICS[v.name]||{};
    await openReader(ctx);
    await selectFirstVerse(ctx);
    await tap(p.locator('#smalToolbar .smal-dot').first());
    await p.waitForTimeout(400);
    await tap(p.locator('#v2ChapterChip'));
    await p.waitForSelector('#sm7573ChapterGrid');
    await tap(p.locator('#sm7573ChapterGrid .sm7573-grid-cell').nth(1));
    await p.waitForSelector('#reader.active');
    await p.waitForFunction(()=>__smCurrentReaderLabel==='창세기 2장',{timeout:15000});
    await p.waitForTimeout(900);
    if(v.mobile)await tap(p.locator('#mobileDock button[data-mobile="memory"]'));
    else await tap(p.locator('#memoryRailTab'));
    await p.waitForFunction(()=>document.body.classList.contains('memory-open'),{timeout:5000});
    await p.waitForTimeout(400);
    const link=p.locator('.annotation-global-memory-link');
    await link.waitFor({state:'visible'});
    const info=await p.evaluate(()=>{
      const b=document.querySelector('.annotation-global-memory-link');
      const r=b.getBoundingClientRect();
      const rail=document.querySelector('.memory-rail').getBoundingClientRect();
      const rg=document.createRange();rg.selectNodeContents(b);
      const lines=new Set([...rg.getClientRects()].filter(x=>x.width>0&&x.height>0).map(x=>Math.round(x.top))).size;
      return {text:b.textContent.trim(),h:Math.round(r.height*10)/10,w:Math.round(r.width*10)/10,lines,overflow:b.scrollWidth>b.clientWidth+1||b.scrollHeight>b.clientHeight+1,rect:{left:r.left,right:r.right,top:r.top,bottom:r.bottom},rail:{left:rail.left,right:rail.right,top:rail.top,bottom:rail.bottom},inside:r.left>=rail.left-0.5&&r.right<=rail.right+0.5&&r.top>=rail.top-0.5&&r.bottom<=rail.bottom+0.5};
    });
    METRICS[v.name].memoryEmpty=info;
    await shot(p,v,'memory-empty');
    assert.equal(info.text,'이 장에는 아직 없습니다. 전체 기억 1개 보기',`${v.name} 기억 창 안내 글자`);
    assert.ok(info.h>=44,`${v.name} 전체 기억 보기 누르는 자리 ${info.h}px`);
    assert.equal(info.lines,1,`${v.name} 전체 기억 보기 단추 한 줄 ${JSON.stringify(info)}`);
    assert.equal(info.overflow,false,`${v.name} 전체 기억 보기 단추 넘침 ${JSON.stringify(info)}`);
    assert.ok(info.inside,`${v.name} 기억 창 안 안내 ${JSON.stringify(info)}`);
    await tap(link);
    await p.waitForTimeout(400);
    const moved=await p.evaluate(()=>{
      const overview=document.getElementById('globalMemoryOverview');
      const r=overview.getBoundingClientRect();
      const scope=[...document.querySelectorAll('#memoryScopeToggle [data-memory-scope]')].map(b=>({scope:b.dataset.memoryScope,on:b.classList.contains('on')}));
      return {globalScope:document.body.classList.contains('global-memory-scope'),overviewShown:overview.classList.contains('show')&&r.width>0&&r.height>0,
        linkVisible:!!document.querySelector('.annotation-global-memory-link')?.getClientRects().length,summary:document.querySelector('.global-memory-summary')?.innerText.replace(/\s+/g,' ').trim()||'',scope};
    });
    assert.equal(moved.globalScope,true,`${v.name} 전체 기억으로 이동`);
    assert.equal(moved.overviewShown,true,`${v.name} 전체 기억 요약 보임`);
    assert.equal(moved.linkVisible,false,`${v.name} 전체 기억으로 간 뒤 안내 단추 숨김`);
    assert.match(moved.summary,/1\s*기억/,`${v.name} 전체 기억 1개 요약 ${moved.summary}`);
    assert.equal(moved.scope.find(s=>s.scope==='global')?.on,true,`${v.name} 전체 기억 고름`);
  }
});

test('#10586-6 어려운 말 바꾸기 · 단추 한 줄 유지 · 저장된 설정 값 보존',{timeout:120000},async t=>{
  const preset={version:1,font:'serif',fontSize:'xl',lineHeight:'tight',theme:'glass',englishMode:'compact',verseNumbers:false};
  for(const v of VIEWPORTS){
    const ctx=await open(t,v,{init:p=>{try{localStorage.setItem('storymemory.readerSettings.v1',JSON.stringify(p));}catch(_){}},initArg:preset});
    const {p,tap}=ctx;
    METRICS[v.name]=METRICS[v.name]||{};
    await openReader(ctx);
    await openSettings(ctx);
    const s=await p.evaluate(()=>{
      const panel=document.getElementById('smReaderSettingsPanel');
      const pr=panel.getBoundingClientRect();
      const lines=el=>{
        const tn=[...el.childNodes].filter(n=>n.nodeType===3&&n.textContent.trim());
        const texts=tn.length?tn:[el];const tops=new Set();
        texts.forEach(n=>{const rg=document.createRange();rg.selectNodeContents(n);[...rg.getClientRects()].filter(r=>r.width>0&&r.height>0).forEach(r=>tops.add(Math.round(r.top)));});
        return Math.max(1,tops.size);
      };
      const buttons=[...panel.querySelectorAll('.srsg-seg button,.srsg-sw button')].filter(b=>!b.closest('[data-field="readingMode"]')).map(b=>{
        const r=b.getBoundingClientRect();
        return {field:b.closest('[data-field]')?.dataset.field,text:b.textContent.trim(),w:Math.round(r.width*10)/10,h:Math.round(r.height*10)/10,lines:lines(b),overflow:b.scrollWidth>b.clientWidth+1||b.scrollHeight>b.clientHeight+1,outside:r.left<pr.left-0.5||r.right>pr.right+0.5};
      });
      const active={};
      panel.querySelectorAll('.srsg-seg,.srsg-sw').forEach(seg=>{active[seg.dataset.field]=[...seg.querySelectorAll('button[aria-pressed="true"]')].map(b=>(b.querySelector('.srsg-opt-lb')?.textContent||b.textContent).trim());});
      return {text:panel.innerText,labels:[...panel.querySelectorAll('.srsg-label')].map(x=>x.textContent.trim()),active,buttons,settings:window.__smReaderSettingsV1.get(),
        bodyClass:document.body.className};
    });
    METRICS[v.name].settingsWords=s;
    const oldWords=['산세리프','시스템','세리프','줄 간격','세피아','글래스','찾아보며 읽기','처음 읽어요','읽기 방식'];
    for(const w of oldWords)assert.equal(s.text.includes(w),false,`${v.name} 설정에 옛 낱말 ${w}`);
    for(const w of ['고딕체','기기 글꼴','명조체','줄 사이','읽기 화면 테마','누런 종이','유리','AI가 답하는 범위','전체에서 답하기','읽은 곳까지만 답하기'])assert.ok(s.text.includes(w),`${v.name} 새 낱말 ${w}`);
    assert.deepEqual(s.active.font,['명조체'],`${v.name} 저장된 글꼴 명조체`);
    assert.deepEqual(s.active.theme,['유리'],`${v.name} 저장된 테마 유리`);
    assert.deepEqual(s.active.fontSize,['매우 크게'],`${v.name} 저장된 글자 크기`);
    assert.deepEqual(s.active.lineHeight,['좁게'],`${v.name} 저장된 줄 사이`);
    assert.deepEqual(s.active.englishMode,['영어 작게'],`${v.name} 저장된 영어`);
    assert.deepEqual(s.active.verseNumbers,['숨김'],`${v.name} 저장된 절 번호`);
    assert.deepEqual(s.active.readingMode,['전체에서 답하기'],`${v.name} 저장된 AI 범위`);
    assert.ok(s.buttons.every(b=>b.lines===1&&!b.overflow&&!b.outside&&b.h>=44),`${v.name} 설정 단추 한 줄·칸 안·44px ${JSON.stringify(s.buttons.filter(b=>b.lines!==1||b.overflow||b.outside||b.h<44))}`);
    for(const k of ['font','fontSize','lineHeight','theme','englishMode','verseNumbers'])assert.equal(s.settings[k],preset[k],`${v.name} 저장된 값 ${k} 그대로`);
    await closeSettings(ctx);
    await toLibrary(ctx);
    await tap(p.locator('#libOverflow'));
    await p.waitForTimeout(250);
    const menu=await p.evaluate(()=>[...document.querySelectorAll('#libOverflowMenu > *')].map(e=>e.textContent.trim()));
    assert.ok(menu.includes('읽기 화면 테마'),`${v.name} 서재 메뉴 읽기 화면 테마 ${JSON.stringify(menu)}`);
    assert.equal(menu.includes('테마'),false,`${v.name} 서재 메뉴 옛 테마 없음`);
    await tap(p.locator('#libOverflowMenu .sm-library-theme-item'));
    await p.waitForSelector('#smThemePicker');
    const picker=await p.evaluate(()=>{
      const pick=document.getElementById('smThemePicker');
      const pr=pick.getBoundingClientRect();
      const lines=el=>{const rg=document.createRange();rg.selectNodeContents(el);const tops=new Set([...rg.getClientRects()].filter(r=>r.width>0&&r.height>0).map(r=>Math.round(r.top)));return Math.max(1,tops.size);};
      return {aria:pick.getAttribute('aria-label'),options:[...pick.querySelectorAll('button')].map(b=>{const r=b.getBoundingClientRect();return {text:b.textContent.trim(),checked:b.getAttribute('aria-checked'),lines:lines(b),overflow:b.scrollWidth>b.clientWidth+1||b.scrollHeight>b.clientHeight+1,outside:r.right>innerWidth+0.5||r.left<-0.5};}),settings:window.__smReaderSettingsV1.get()};
    });
    METRICS[v.name].themePicker=picker;
    assert.equal(picker.aria,'읽기 화면 테마',`${v.name} 테마 고르기 이름`);
    assert.deepEqual(picker.options.map(o=>o.text),['기본','밝게','누런 종이','어둡게','유리'],`${v.name} 테마 이름`);
    assert.equal(picker.options.find(o=>o.text==='유리')?.checked,'true',`${v.name} 저장된 유리 테마 표시`);
    assert.ok(picker.options.every(o=>o.lines===1&&!o.overflow&&!o.outside),`${v.name} 테마 단추 한 줄·칸 안 ${JSON.stringify(picker.options)}`);
    for(const k of ['font','fontSize','lineHeight','theme','englishMode','verseNumbers'])assert.equal(picker.settings[k],preset[k],`${v.name} 테마 고르기 뒤 저장된 값 ${k} 그대로`);
  }
});

test('#10586-7 기록이 없으면 창세기 1장 · 기록이 있으면 그 자리 그대로',{timeout:120000},async t=>{
  for(const v of VIEWPORTS){
    const ctx=await open(t,v);
    const {p,tap}=ctx;
    await tap(p.locator('#openBook'));
    await p.waitForSelector('#index.active');
    await p.waitForTimeout(350);
    const fresh=await p.evaluate(()=>({label:document.getElementById('resumeReadingLabel').textContent.trim(),volume:document.querySelector('.volume.on')?.dataset.volume||'',cta:document.getElementById('openChapter').textContent.trim(),chapter:document.getElementById('chapterTitle')?.textContent.trim()||''}));
    assert.equal(fresh.label,'창세기 1장',`${v.name} 기록 없을 때 이어 읽기 글자 ${JSON.stringify(fresh)}`);
    assert.equal(fresh.volume,'창세기',`${v.name} 기록 없을 때 고른 책`);
    assert.match(fresh.cta,/1장/,`${v.name} 기록 없을 때 읽기 단추 ${fresh.cta}`);
    await tap(p.locator('#openChapter'));
    await p.waitForSelector('#reader.active');
    await p.waitForFunction(()=>__smCurrentReaderLabel==='창세기 1장',{timeout:15000});
    await p.waitForTimeout(700);
    assert.match(await p.locator('#readerPageBody').innerText(),/태초에/,`${v.name} 창세기 1장 본문`);
    // 기록이 생긴 뒤에는 그 자리를 그대로 연다.
    await tap(p.locator('#v2ChapterChip'));
    await p.waitForSelector('#sm7573ChapterGrid');
    await tap(p.locator('.sm7573-grid-otherbooks'));
    await p.waitForSelector('#index.active');await p.waitForTimeout(250);
    await chooseChapter(ctx,'시편',23,'시편 23장');
    await p.reload({waitUntil:'domcontentloaded'});
    await p.waitForFunction(()=>window.BookAIReady,{timeout:30000});
    await p.evaluate(()=>window.BookAIReady);
    await p.waitForTimeout(400);
    assert.match(await p.locator('#openBook').innerText(),/계속 읽기/,`${v.name} 기록이 있으면 계속 읽기`);
    await tap(p.locator('#openBook'));
    await p.waitForSelector('#reader.active');
    await p.waitForFunction(()=>__smCurrentReaderLabel==='시편 23장',{timeout:15000});
    await p.waitForTimeout(600);
    assert.equal(await p.evaluate(()=>__smCurrentReaderLabel),'시편 23장',`${v.name} 기록이 있으면 그 자리 그대로`);
  }
});

test('#10586-8 질문 예시 3개 · 인물·장소 질문 앞에 · 이 페이지 근거만 정리 뺌',{timeout:120000},async t=>{
  const baseQuestions=['이 장은 어떤 내용인가요?','어려운 말을 쉽게 풀어 주세요','이 장에서 기억할 구절은 무엇인가요?'];
  for(const v of VIEWPORTS){
    const ctx=await open(t,v);
    const {p,tap}=ctx;
    METRICS[v.name]=METRICS[v.name]||{};
    await openReader(ctx);
    await openAi(ctx);
    const plain=await p.evaluate(()=>({labels:[...document.querySelectorAll('.ai-panel .quick button')].map(b=>b.textContent.trim()),old:document.querySelector('.ai-panel').innerText.includes('이 페이지 근거만 정리')}));
    assert.deepEqual(plain.labels,baseQuestions,`${v.name} 창세기 1장 예시 3개`);
    assert.equal(plain.old,false,`${v.name} 이 페이지 근거만 정리 없음`);
    await closeAi(ctx);
    await tap(p.locator('#v2ChapterChip'));
    await p.waitForSelector('#sm7573ChapterGrid');
    await tap(p.locator('.sm7573-grid-otherbooks'));
    await p.waitForSelector('#index.active');
    await p.waitForTimeout(250);
    await chooseChapter(ctx,'사도행전',9,'사도행전 9장');
    await openAi(ctx);
    const acts=await p.evaluate(()=>({labels:[...document.querySelectorAll('.ai-panel .quick button')].map(b=>b.textContent.trim()),count:document.querySelectorAll('.ai-panel .quick button').length,old:document.querySelector('.ai-panel').innerText.includes('이 페이지 근거만 정리')}));
    METRICS[v.name].questions={genesis1:plain.labels,acts9:acts.labels};
    assert.equal(acts.count,5,`${v.name} 인물·장소 2 + 예시 3 = 5`);
    assert.ok(/^(사울|예수|아나니아|다메섹)/.test(acts.labels[0])&&/(누구|어디)인가요\?$/.test(acts.labels[0]),`${v.name} 인물·장소 질문이 앞에 ${acts.labels[0]}`);
    assert.ok(/(누구|어디)인가요\?$/.test(acts.labels[1]),`${v.name} 인물·장소 질문 두 번째 ${acts.labels[1]}`);
    assert.equal(acts.labels.includes('이 페이지 근거만 정리'),false,`${v.name} 옛 예시 없음`);
    assert.deepEqual(acts.labels.slice(-3),baseQuestions,`${v.name} 예시 3개는 언제나 보임`);
  }
});

test('#10586-9 #10583 활동 카드 N절 · 숫자 가운뎃점 숫자 0개 · 다른 책 문단 004 그대로',{timeout:120000},async t=>{
  for(const v of VIEWPORTS){
    const ctx=await open(t,v);
    const {p,tap}=ctx;
    await tap(p.locator('#openBook'));
    await p.waitForSelector('#index.active');await p.waitForTimeout(250);
    await chooseChapter(ctx,'고린도전서',13,'고린도전서 13장');
    await p.waitForSelector('#readerPageBody [data-source-locator*="1CO:13:"]');
    const first=await pageCount(p);
    await tap(p.locator('#pageTurnNext'));
    assert.ok(await waitPageChange(p,first),`${v.name} 고린도전서 13장 다음 쪽`);
    await p.waitForTimeout(900);
    await toLibrary(ctx);
    await tap(p.locator('#todayEntry'));
    await p.waitForSelector('#today.active');
    await p.waitForTimeout(500);
    const cards=await p.evaluate(()=>[...document.querySelectorAll('#todayThreadList .sm-activity-card')].map(e=>e.innerText.replace(/\s+/g,' ').trim()));
    const bibleCard=cards.find(c=>c.includes('고린도전서 13장'));
    assert.ok(bibleCard,`${v.name} 오늘 활동 카드에 고린도전서 13장 ${JSON.stringify(cards)}`);
    assert.match(bibleCard,/고린도전서 13장 · 페이지 2 \/ \d+ · \d+절/,`${v.name} 활동 카드 ${bibleCard}`);
    assert.equal(bibleCard.includes('13 · '),false,`${v.name} 성경 카드에 13 · 숫자 0개 ${bibleCard}`);
    const labels=await p.evaluate(()=>({
      other:storyMemoryResumeLocatorLabel({canonicalLocator:'book:aeneid:1:row:4'}),
      bibleColon:storyMemoryResumeLocatorLabel({canonicalLocator:'bible:web:1CO:13:5'}),
      bibleVerse:storyMemoryResumeLocatorLabel({canonicalLocator:'bible:web:1CO:13:verse:5'})
    }));
    assert.equal(labels.other,'문단 004',`${v.name} 다른 책 문단 004 그대로`);
    assert.equal(labels.bibleColon,'5절',`${v.name} 성경 locator 끝 절`);
    assert.equal(labels.bibleVerse,'5절',`${v.name} 성경 verse locator 절`);
    METRICS[v.name]=METRICS[v.name]||{};
    METRICS[v.name].activityCard=bibleCard;
  }
});
