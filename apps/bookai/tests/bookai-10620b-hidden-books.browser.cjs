// #10620 책 이름으로 고르기 — 66권 가운데 가려지는 책 없음.
// 390x844, 360x740, 1440x900. 구역이 줄어들지 않고 목록 전체가 안에서 스크롤된다.
// 단추 높이 44px 와 줄 사이 6px 은 그대로 둔다.
const {test,before,after}=require('node:test');
const assert=require('node:assert/strict');
const {chromium}=require(process.env.BOOKAI_PLAYWRIGHT||'playwright');
const base=process.env.B61_BASE_URL;
const VIEWPORTS=[
  {name:'390',width:390,height:844,mobile:true},
  {name:'360',width:360,height:740,mobile:true},
  {name:'1440',width:1440,height:900,mobile:false}
];
// 구약 마지막 줄 세 권과 신약 마지막 책. 실제로 눌러 장 고르기가 열리는지 본다.
const TAPS=['학개','스가랴','말라기','요한계시록'];
let browser;

before(async()=>{
  assert.ok(base,'B61_BASE_URL 이 필요합니다');
  assert.ok(['localhost','127.0.0.1'].includes(new URL(base).hostname),'기대값: 로컬 시험');
  browser=await chromium.launch({headless:true,executablePath:process.env.B61_CHROME_PATH});
});
after(async()=>browser?.close());

async function openApp(t,v){
  const context=await browser.newContext({
    viewport:{width:v.width,height:v.height},locale:'ko-KR',reducedMotion:'reduce',
    hasTouch:true,isMobile:v.mobile
  });
  t.after(()=>context.close());
  const p=await context.newPage();
  p.setDefaultTimeout(20000);
  await p.goto(base,{waitUntil:'domcontentloaded'});
  await p.waitForFunction(()=>window.BookAIReady,{timeout:30000});
  await p.evaluate(()=>window.BookAIReady);
  await p.waitForTimeout(300);
  const tap=async locator=>{await locator.waitFor({state:'visible'});await locator.tap();};
  return {context,p,tap,v};
}

async function openPicker(ctx){
  const {p,tap}=ctx;
  if(await p.evaluate(()=>!!document.getElementById('sm7573BookPicker')))return;
  if(!(await p.evaluate(()=>document.getElementById('index')?.classList.contains('active')))){
    await tap(p.locator('#openBook'));
    await p.waitForSelector('#index.active',{timeout:15000});
    await p.waitForTimeout(250);
  }
  await tap(p.locator('#bookNamePick'));
  await p.waitForSelector('#sm7573BookPicker',{timeout:10000});
  await p.waitForTimeout(220);
}

// 책 단추와 제목의 자리를 잰다. scroll 은 부르는 쪽이 정한다.
function measure(p){
  return p.evaluate(()=>{
    const body=document.querySelector('.sm7573-books-body');
    const br=body.getBoundingClientRect();
    const labels=[...document.querySelectorAll('.sm7573-books-label')].map(l=>{
      const r=l.getBoundingClientRect();
      const range=document.createRange();range.selectNodeContents(l);
      const rects=[...range.getClientRects()].filter(x=>x.width>0&&x.height>0);
      const textBottom=rects.length?Math.max(...rects.map(x=>x.bottom)):r.bottom;
      return {text:l.textContent.trim(),left:r.left,right:r.right,top:r.top,bottom:r.bottom,height:r.height,textBottom};
    });
    const btns=[...document.querySelectorAll('.sm7573-book-btn')].map(b=>{
      const r=b.getBoundingClientRect();
      return {name:b.dataset.volume||b.textContent.trim(),left:r.left,right:r.right,top:r.top,bottom:r.bottom,
        width:r.width,height:r.height};
    });
    const sections=[...document.querySelectorAll('.sm7573-books-section')].map(s=>{
      const r=s.getBoundingClientRect();
      const grid=s.querySelector('.sm7573-books-grid');
      const rowTops=[...new Set([...grid.querySelectorAll('.sm7573-book-btn')]
        .map(b=>Math.round(b.getBoundingClientRect().top*10)/10))].sort((a,b)=>a-b);
      return {label:s.querySelector('.sm7573-books-label')?.textContent.trim()||'',
        height:r.height,scrollHeight:s.scrollHeight,clientHeight:s.clientHeight,
        gridHeight:grid.getBoundingClientRect().height,rowTops};
    });
    return {labels,btns,sections,
      body:{left:br.left,right:br.right,top:br.top,bottom:br.bottom,
        scrollHeight:body.scrollHeight,clientHeight:body.clientHeight,scrollTop:body.scrollTop}};
  });
}

// 단추 가운데 점에 실제로 무엇이 있는지 본다.
function hitAt(p,index){
  return p.evaluate(i=>{
    const b=document.querySelectorAll('.sm7573-book-btn')[i];
    if(!b)return {name:null,hit:false,why:'단추 없음'};
    const r=b.getBoundingClientRect();
    const cx=Math.round(r.left+r.width/2),cy=Math.round(r.top+r.height/2);
    const el=document.elementFromPoint(cx,cy);
    const body=document.querySelector('.sm7573-books-body').getBoundingClientRect();
    return {name:b.dataset.volume||b.textContent.trim(),hit:!!el&&(el===b||b.contains(el)),
      hitName:el?(el.dataset?.volume||el.className||el.tagName):null,
      insideBody:r.top>=body.top-1&&r.bottom<=body.bottom+1&&r.height>0,
      center:{x:cx,y:cy},rect:{top:r.top,bottom:r.bottom,height:r.height}};
  },index);
}

function overlaps(a,b){
  return a.left<b.right-0.5&&b.left<a.right-0.5&&a.top<b.bottom-0.5&&b.top<a.bottom-0.5;
}

for(const v of VIEWPORTS){
  test(`#10620-B 책 이름 66권 모두 눌림 ${v.name}`,{timeout:900000},async t=>{
    const ctx=await openApp(t,v);
    const {p}=ctx;
    await openPicker(ctx);
    const start=await measure(p);
    assert.equal(start.btns.length,66,`${v.name} 책 단추 66개`);
    assert.deepEqual(start.labels.map(x=>x.text),['구약 39권','신약 27권'],`${v.name} 제목 두 개`);

    // 구역은 줄어들지 않는다. 목록 전체가 안에서 스크롤된다.
    for(const sec of start.sections){
      assert.ok(sec.scrollHeight-sec.clientHeight<=1,
        `${v.name} ${sec.label} 구역이 줄어들지 않는다 (scroll ${Math.round(sec.scrollHeight)} / client ${Math.round(sec.clientHeight)})`);
    }
    const contentHeight=start.sections.reduce((n,s)=>n+s.scrollHeight,0);
    assert.ok(start.body.scrollHeight>=contentHeight-8,
      `${v.name} 목록 전체가 안에서 스크롤된다 (body scroll ${start.body.scrollHeight}, 구역 합 ${Math.round(contentHeight)})`);

    // 제목은 어느 단추와도 겹치지 않고, 제목 아래에 단추가 붙어 있다.
    for(const label of start.labels){
      const hit=start.btns.filter(b=>overlaps(label,b));
      assert.equal(hit.length,0,`${v.name} 제목 '${label.text}' 이 단추와 겹치지 않는다 ${JSON.stringify(hit.map(x=>x.name))}`);
    }
    for(const sec of start.sections){
      const label=start.labels.find(l=>l.text===sec.label);
      const firstBtn=start.btns.find(b=>b.top>=label.bottom-0.5);
      assert.ok(firstBtn,`${v.name} ${sec.label} 아래에 책 단추가 있다`);
      assert.ok(firstBtn.top-label.textBottom>=4,`${v.name} ${sec.label} 제목 글자 아래 여백 ${Math.round((firstBtn.top-label.textBottom)*10)/10}px (4 이상)`);
    }

    // 단추 높이 44px, 줄 사이 6px 은 그대로다.
    for(const b of start.btns){
      assert.ok(Math.abs(b.height-44)<=0.5,`${v.name} ${b.name} 단추 높이 ${Math.round(b.height*10)/10} (44)`);
    }
    for(const sec of start.sections){
      for(let i=1;i<sec.rowTops.length;i++){
        const gap=sec.rowTops[i]-sec.rowTops[i-1]-44;
        assert.ok(Math.abs(gap-6)<=1,`${v.name} ${sec.label} 줄 사이 ${Math.round(gap*10)/10}px (6)`);
      }
    }

    // 66권을 하나씩 화면에 보이게 스크롤한 뒤 단추 가운데 점을 본다.
    const blocked=[];
    for(let i=0;i<66;i++){
      const btn=p.locator('.sm7573-book-btn').nth(i);
      await btn.scrollIntoViewIfNeeded();
      await p.waitForTimeout(20);
      const r=await hitAt(p,i);
      if(!r.hit||!r.insideBody)blocked.push(r);
    }
    assert.equal(blocked.length,0,
      `${v.name} 66권 모두 단추 가운데를 눌렀을 때 그 책 (가려진 책 ${blocked.length}: ${JSON.stringify(blocked.map(x=>x.name))})`);
    t.diagnostic(`${v.name} 눌리는 책 66/66`);

    // 학개·스가랴·말라기·요한계시록은 실제로 눌러 장 고르기가 열린다.
    const want=await p.evaluate(names=>{
      const out={};
      names.forEach(n=>{out[n]=Number((typeof VOLUME_CHAPTERS!=='undefined'&&VOLUME_CHAPTERS[n])||0)});
      return out;
    },TAPS);
    const opened=[];
    for(const name of TAPS){
      await openPicker(ctx);
      const btn=p.locator('.sm7573-book-btn',{hasText:new RegExp(`^${name}$`)});
      await btn.scrollIntoViewIfNeeded();
      await p.waitForTimeout(40);
      await ctx.tap(btn);
      await p.waitForSelector('#sm7573ChapterGrid',{timeout:10000});
      await p.waitForTimeout(150);
      const grid=await p.evaluate(()=>{
        const g=document.getElementById('sm7573ChapterGrid');
        return {title:g.querySelector('.sm7573-grid-head strong')?.textContent.trim()||'',
          count:g.querySelector('.sm7573-grid-count')?.textContent.trim()||'',
          cells:[...g.querySelectorAll('.sm7573-grid-cell')].map(x=>x.textContent.trim())};
      });
      assert.equal(grid.title,name,`${v.name} ${name} 장 고르기 열림 (${grid.title})`);
      assert.equal(grid.cells.length,want[name],`${v.name} ${name} 장 단추 ${want[name]}개 (${grid.cells.length})`);
      assert.equal(grid.count,`${want[name]}장`,`${v.name} ${name} 장 수 표시 (${grid.count})`);
      opened.push({name,chapters:grid.cells.length});
      await ctx.tap(p.locator('#sm7573ChapterGrid .sm7573-grid-x'));
      await p.waitForFunction(()=>!document.getElementById('sm7573ChapterGrid'));
      await p.waitForTimeout(120);
    }
    t.diagnostic(`${v.name} 눌러서 열린 책 ${JSON.stringify(opened)}`);
  });
}
