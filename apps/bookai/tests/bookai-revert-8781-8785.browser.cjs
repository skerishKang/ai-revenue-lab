const {test}=require('node:test'),assert=require('node:assert/strict');
const {chromium}=require(process.env.BOOKAI_PLAYWRIGHT||'playwright');
const fs=require('node:fs'),path=require('node:path');
const BASE=process.env.BOOKAI_BASE_URL||'http://127.0.0.1:14507/';
const CHROME=process.env.BOOKAI_CHROME_PATH||'C:/Program Files/Google/Chrome/Application/chrome.exe';
const CAPTURES=process.env.BOOKAI_REVERT_CAPTURE_DIR||'';
let browser;
test.before(async()=>{browser=await chromium.launch({headless:true,executablePath:CHROME});});
test.after(async()=>{await browser?.close()});
async function visit(width,screen='library'){
 const p=await browser.newPage({viewport:{width,height:width===390?844:900},reducedMotion:'reduce',deviceScaleFactor:1});
 await p.addInitScript(()=>{window.__smBibleSearchNoPrefetch=true;});
 await p.route('**/*',r=>{const h=new URL(r.request().url()).hostname;return ['127.0.0.1','localhost','fonts.googleapis.com','fonts.gstatic.com'].includes(h)?r.continue():r.abort()});
 await p.goto(BASE,{waitUntil:'domcontentloaded',timeout:30000});
 await p.locator('#library.active').waitFor({timeout:20000});
 await p.waitForTimeout(2000);
 if(screen!=='library'){
  await p.locator('#openBook').click();
  await p.locator('#index.active').waitFor({timeout:22000});
  await p.waitForTimeout(500);
 }
 return p;
}
async function snap(p,name){
 if(!CAPTURES)return;
 fs.mkdirSync(CAPTURES,{recursive:true});
 await p.waitForTimeout(450);
 await p.screenshot({path:path.join(CAPTURES,name+'.png'),animations:'disabled'});
}
const intersect=(a,b)=>!a||!b?0:Math.max(0,Math.min(a.right,b.right)-Math.max(a.left,b.left))*Math.max(0,Math.min(a.bottom,b.bottom)-Math.max(a.top,b.top));
test('#8781 재점검: 표지 큰 제목은 이전 글자 크기·굵기와 두 줄, 줄간격 1.05~1.15',async()=>{
 for(const width of [390,1440]){
  const p=await visit(width);
  try{
   const v=await p.evaluate(()=>{
    const e=document.querySelector('#library .hero-title'),c=getComputedStyle(e),r=e.getBoundingClientRect();
    const br=e.querySelector('br'),em=e.querySelector('em'),k=document.querySelector('#library .kicker').getBoundingClientRect();
    return {size:parseFloat(c.fontSize),weight:parseInt(c.fontWeight),ratio:parseFloat(c.lineHeight)/parseFloat(c.fontSize),r:r.toJSON(),br:!!br,em:em?.getBoundingClientRect().toJSON(),kickerBottom:k.bottom,scrollWidth:document.documentElement.scrollWidth};
   });
   await snap(p,'library-'+width+'-default');
   assert.ok(v.br&&v.em,'두 줄 제목 없음 '+JSON.stringify(v));
   assert.ok(v.size>=(width===390?41.5:78.5),'이전 제목 크기보다 작음 '+JSON.stringify(v));
   assert.ok(v.weight>=700,'이전 제목 굵기보다 가벼움 '+JSON.stringify(v));
   assert.ok(v.ratio>=1.05&&v.ratio<=1.15,'제목 줄간격 '+JSON.stringify(v));
   assert.ok(v.scrollWidth<=width,'화면 넘침 '+JSON.stringify(v));
   assert.ok(v.r.y>=v.kickerBottom+8,'윗줄과 간격 부족 '+JSON.stringify(v));
  }finally{await p.close();}
 }
});
test('#8781 재점검: 표지 이름은 축소하지 않고 2줄·낱말 사이만 줄바꿈',async()=>{
 for(const width of [390,1440]){
  const p=await visit(width);
  try{
   const c=await p.evaluate(()=>{
    return [...document.querySelectorAll('#shelfTrack .book-rig:not(.motion-echo) .cover-copy strong')].map(el=>{
      const text=el.innerText.replace(/\s+/g,' ').trim(),s=getComputedStyle(el);
      const rng=document.createRange();rng.selectNodeContents(el);
      const rects=[...rng.getClientRects()].filter(r=>r.width>0&&r.height>0);
      return {name:text,font:parseFloat(s.fontSize),whiteSpace:s.whiteSpace,break:s.wordBreak,
        lineYs:[...new Set(rects.map(r=>Math.round(r.top)))],rectWidth:el.getBoundingClientRect().width};
    });
   });
   assert.ok(c.length>=6,'표지 제목 수 부족 '+c.length);
   assert.ok(c.every(x=>x.break==='keep-all'),'낱말 사이만 줄바꿈 '+JSON.stringify(c));
   assert.ok(c.every(x=>x.whiteSpace!=='nowrap'),'제목 한 줄 강제 '+JSON.stringify(c));
   const spaced=c.find(x=>x.name.includes(' ')&&x.lineYs.length>=2);
   assert.ok(spaced,'이전 두 줄 표지 제목이 모두 한 줄로 축소됨 '+JSON.stringify(c));
   assert.ok(c.every(x=>x.font>=(width===390?21.5:27.5)),'이전 표지 글자보다 작음 '+JSON.stringify(c));
   await snap(p,'covers-'+width+'-default');
  }finally{await p.close();}
 }
});
test('#8785 재점검: 1440 책 10권, 390 책 3권 이상 전체가 보이고 이름 잘림 0',async()=>{
 for(const width of [390,1440]){
  const p=await visit(width,'index');
  try{
   const v=await p.evaluate(()=>{
    const rail=document.querySelector('.sm-volume-rail'),wrap=document.querySelector('#volumes');
    const box=wrap.getBoundingClientRect(),rr=rail.getBoundingClientRect();
    const items=[...wrap.querySelectorAll('.volume')].map(el=>{
      const r=el.getBoundingClientRect(),b=el.querySelector('b'),tr=b&&document.createRange();
      if(b)tr.selectNodeContents(b);
      const textR=tr?.getBoundingClientRect();
      return {name:b?.innerText,full:r.left>=box.left-1&&r.right<=box.right+1,overlap:r.right>box.left&&r.left<box.right,rect:r.toJSON(),label:textR?.toJSON(),font:b&&getComputedStyle(b).fontSize};
    });
    return {rail:rr.toJSON(),box:box.toJSON(),items,full:items.filter(x=>x.full).length,partial:items.filter(x=>x.overlap&&!x.full).map(x=>x.name)};
   });
   await snap(p,'index-books-'+width+'-default');
   assert.ok(v.full>=(width===390?3:10),'보이는 책 권 수 '+JSON.stringify({full:v.full,partial:v.partial,width:v.box.width,first:v.items.slice(0,12)}));
   const cut=v.items.filter(x=>x.full&&x.label&&(x.label.left<x.rect.left-2||x.label.right>x.rect.right+2));
   assert.equal(cut.length,0,'책 이름 잘림 '+JSON.stringify(cut));
   const clippedLabel=v.items.filter(x=>!x.full&&x.label&&x.label.right>v.box.left+1&&x.label.left<v.box.right-1);
   assert.equal(clippedLabel.length,0,'책장 양끝에서 이름 일부 보임 '+JSON.stringify(clippedLabel));
  }finally{await p.close();}
 }
});
test('#8785 재점검: 책장 화살표는 책 자리를 먹지 않으며 44px 이상',async()=>{
 for(const width of [390,1440]){
  const p=await visit(width,'index');
  try{
   const r=await p.evaluate(()=>{
    const rail=document.querySelector('.sm-volume-rail').getBoundingClientRect(),books=document.getElementById('volumes').getBoundingClientRect();
    const arrows=['#volumePrev','#volumeNext'].map(s=>{const e=document.querySelector(s),b=e.getBoundingClientRect();return {pos:getComputedStyle(e).position,w:b.width,h:b.height,x:b.x}});
    return {rail:rail.toJSON(),books:books.toJSON(),arrows};
   });
   assert.ok(r.arrows.every(x=>x.pos==='absolute'),'책장 화살표가 흐름에서 책 자리를 차지함 '+JSON.stringify(r));
   assert.ok(r.books.width>=(width===390?250:1050),'책 선택 영역 확보 실패 '+JSON.stringify(r));
   assert.ok(r.arrows.every(x=>x.w>=44&&x.h>=44),'양끝 화살표 44px '+JSON.stringify(r));
  }finally{await p.close();}
 }
});
test('#8785 재점검: 장 번호 고르기와 장 카드·점 겹침 0',async()=>{
 for(const width of [390,1440]){
  const p=await visit(width,'index');
  try{
   const r=await p.evaluate(()=>{
    const b=s=>document.querySelector(s)?.getBoundingClientRect()?.toJSON();
    return {pick:b('#chapterNumberPick'),card:b('.chapter-stack.on .paper-layer.top'),dots:b('#chapterDots'),area:b('.chapter-carousel')};
   });
   await snap(p,'index-chapter-'+width+'-default');
   assert.ok(r.pick&&r.card&&r.dots,'장 선택 필수 요소 '+JSON.stringify(r));
   assert.equal(intersect(r.pick,r.card),0,'번호 단추와 장 카드 겹침 '+JSON.stringify(r));
   assert.equal(intersect(r.pick,r.dots),0,'번호 단추와 점 줄 겹침 '+JSON.stringify(r));
  }finally{await p.close();}
 }
});
test('#8785 재점검: 390 가운데 장 카드 설명은 두 줄 이내이며 말줄임 0',async()=>{
 const p=await visit(390,'index');
 try{
  const r=await p.evaluate(()=>{
    const el=document.querySelector('.chapter-stack.on .chapter-preview'),s=getComputedStyle(el);
    const rect=el.getBoundingClientRect(),line=parseFloat(s.lineHeight);
    return {text:el.textContent.trim(),scroll:el.scrollHeight,client:el.clientHeight,clamp:s.webkitLineClamp,max:s.maxHeight,line,rect:rect.toJSON()};
  });
  assert.ok(!r.text.includes('…'),'원래 설명에 말줄임 '+JSON.stringify(r));
  assert.ok(r.scroll<=r.client+1,'설명이 잘려 보임 '+JSON.stringify(r));
  assert.ok(r.client/r.line>=1.9&&r.client/r.line<=2.15,'두 줄 설명 공간이 아님 '+JSON.stringify(r));
  await snap(p,'index-preview-390-default');
 }finally{await p.close();}
});

test('#9028 CTO 후속: 390·1440 신약·구약 모든 책 등 제목과 장·약칭은 각각 한 줄, 이름 11px 이상',async()=>{
 for(const width of [390,1440]){
  const page=await visit(width,'index');
  try{
   for(const testament of ['new','old']){
    await page.evaluate(t=>renderVolumes(t,{preserve:false}),testament);
    await page.waitForTimeout(320);
    const books=await page.locator('#volumes .volume').evaluateAll(els=>els.map(el=>{
      const name=el.querySelector('b'),meta=el.querySelector('small');
      function inspect(e){
       const style=getComputedStyle(e),r=e.getBoundingClientRect(),range=document.createRange();
       range.selectNodeContents(e);
       const lines=[...range.getClientRects()].filter(a=>a.width>0&&a.height>0);
       return {text:e.textContent.trim(),font:parseFloat(style.fontSize),whiteSpace:style.whiteSpace,break:style.wordBreak,
        lineCount:lines.length,client:e.clientWidth,scroll:e.scrollWidth,
        textRight:lines.length?Math.max(...lines.map(a=>a.right)):0,right:r.right};
      }
      return {volume:el.dataset.volume,selected:el.classList.contains('on'),name:inspect(name),meta:inspect(meta)};
    }));
    assert.ok(books.length>20,width+'/'+testament+' 책 수 부족');
    for(const book of books){
     assert.ok(book.name.font>=11,width+'/'+testament+' 책 이름 글자 11px 미만 '+JSON.stringify(book));
     assert.equal(book.name.lineCount,1,width+'/'+testament+' 이름 음절 갈라짐 '+JSON.stringify(book));
     assert.equal(book.meta.lineCount,1,width+'/'+testament+' 장·약칭 갈라짐 '+JSON.stringify(book));
     assert.ok(book.name.scroll<=book.name.client+1,width+'/'+testament+' 이름 잘림 '+JSON.stringify(book));
     assert.ok(book.meta.scroll<=book.meta.client+1,width+'/'+testament+' 장·약칭 잘림 '+JSON.stringify(book));
     assert.match(book.meta.text,/^\d+장(?: · (?:신약|구약))?$/,width+'/'+testament+' 장·약칭 형태 '+JSON.stringify(book));
    }
    for(const name of ['고린도전서','데살로니가전서','갈라디아서','데살로니가후서']){
     const row=books.find(b=>b.volume===name);
     if(testament==='new'){assert.ok(row,'긴 책 이름 누락 '+name);assert.equal(row.name.lineCount,1,width+'/'+name+' 이름 분리');}
    }
   }
  }finally{await page.close();}
 }
});

test('#9028 CTO 후속: 읽기 기록이 있는 책도 등 아래 장 수만 한 줄로 표시',async()=>{
 const page=await visit(390,'index');
 try{
  const result=await page.evaluate(()=>{
   const old=window.bibleVolumeResumeRecord;
   window.bibleVolumeResumeRecord=(v)=>v==='고린도전서'?{bibleChapter:3}:old(v);
   try{
    renderVolumes('new',{preserve:false});
    const small=document.querySelector('#volumes [data-volume="고린도전서"] small');
    const s=getComputedStyle(small),range=document.createRange();range.selectNodeContents(small);
    return {label:small.textContent.trim(),font:parseFloat(s.fontSize),lines:[...range.getClientRects()].filter(r=>r.width>0).length,scroll:small.scrollWidth,client:small.clientWidth};
   }finally{window.bibleVolumeResumeRecord=old;}
  });
  assert.match(result.label,/^\d+장(?: · 신약)?$/,'읽던 책의 등 아래에는 장 번호와 선택적 약칭만 '+JSON.stringify(result));
  assert.equal(result.lines,1,'읽던 책의 등 아래 줄 분리 '+JSON.stringify(result));
  assert.ok(result.scroll<=result.client+1,'읽던 책의 등 아래 잘림 '+JSON.stringify(result));
 }finally{await page.close();}
});
