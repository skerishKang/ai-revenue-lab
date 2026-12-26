// #10462 작은 고침 5개: 문구(문서가·책장 순서), 장 카드 도장, 서재 메뉴 겹침·간격,
// 처음 연 서재의 '새로 시작' 표가 책 표지에 가리지 않는지.
const {test,before,after}=require('node:test');
const assert=require('node:assert/strict');
const {chromium}=require('playwright');
const zlib=require('node:zlib');
const base=process.env.B61_BASE_URL;
// 화면 그림(PNG)을 픽셀 값으로 펴서 비교한다. 그림을 보지 않아도 같고 다름을 숫자로 판정한다.
function pixels(png){
  let off=8,width=0,height=0,colorType=0,idat=[];
  while(off<png.length){
    const len=png.readUInt32BE(off),type=png.toString('ascii',off+4,off+8),body=png.subarray(off+8,off+8+len);
    if(type==='IHDR'){width=body.readUInt32BE(0);height=body.readUInt32BE(4);colorType=body[9];}
    if(type==='IDAT')idat.push(body);
    off+=12+len;
  }
  const bpp=colorType===6?4:colorType===2?3:colorType===0?1:4;
  const raw=zlib.inflateSync(Buffer.concat(idat));
  const stride=width*bpp,out=Buffer.alloc(stride*height);
  for(let y=0;y<height;y++){
    const f=raw[y*(stride+1)],src=raw.subarray(y*(stride+1)+1,y*(stride+1)+1+stride),dst=out.subarray(y*stride,(y+1)*stride),prev=y?out.subarray((y-1)*stride,y*stride):null;
    for(let x=0;x<stride;x++){
      const a=x>=bpp?dst[x-bpp]:0,b=prev?prev[x]:0,c=prev&&x>=bpp?prev[x-bpp]:0;
      let v=src[x];
      if(f===1)v=(v+a)&255;else if(f===2)v=(v+b)&255;else if(f===3)v=(v+((a+b)>>1))&255;
      else if(f===4){const pa=Math.abs(b-c),pb=Math.abs(a-c),pc=Math.abs(a+b-2*c);v=(v+(pa<=pb&&pa<=pc?a:pb<=pc?b:c))&255;}
      dst[x]=v;
    }
  }
  return {width,height,bpp,data:out};
}
function pixelDiff(a,b){
  if(a.width!==b.width||a.height!==b.height||a.bpp!==b.bpp)return -1;
  let n=0;
  for(let i=0;i<a.data.length;i+=a.bpp){
    if(Math.abs(a.data[i]-b.data[i])>2||Math.abs(a.data[i+1]-b.data[i+1])>2||Math.abs(a.data[i+2]-b.data[i+2])>2)n++;
  }
  return n;
}
const SIZES=[[1440,900],[820,1180],[390,844]];
let browser;
before(async()=>{
  assert.ok(['localhost','127.0.0.1'].includes(new URL(base).hostname),'기대값: 로컬 화면');
  browser=await chromium.launch({headless:true,executablePath:process.env.B61_CHROME_PATH});
});
after(async()=>browser?.close());

async function open(t,width,height){
  const context=await browser.newContext({viewport:{width,height},locale:'ko-KR'});
  t.after(()=>context.close());
  const p=await context.newPage();
  p.setDefaultTimeout(10000);
  await p.goto(base);
  await p.waitForFunction(()=>window.BookAIReady,{timeout:20000});
  await p.evaluate(()=>window.BookAIReady);
  await p.evaluate(()=>{renderLibrary()});
  await p.waitForSelector('#libOverflow',{state:'attached'});
  return p;
}
async function rect(p,selector){
  return await p.evaluate(s=>{
    const el=document.querySelector(s);if(!el)return null;
    const b=el.getBoundingClientRect();
    return {x:b.x,y:b.y,w:b.width,h:b.height,right:b.right,bottom:b.bottom};
  },selector);
}
function overlapPx(a,b){
  const x=Math.max(0,Math.min(a.right,b.right)-Math.max(a.x,b.x));
  const y=Math.max(0,Math.min(a.bottom,b.bottom)-Math.max(a.y,b.y));
  return Math.round(x*y*100)/100;
}

test('a·b 문구: 문서재·서재순 0개, 문서가·책장 순서 유지',{timeout:60000},async t=>{
  const p=await open(t,1440,900);
  const screens=[];
  await p.click('#libOverflow');
  await p.waitForSelector('#libOverflowMenu.open');
  screens.push(['library+menu',await p.innerText('body')]);
  for(const id of ['today','index','reader']){
    await p.evaluate(s=>{document.getElementById('libOverflow')?.click?.();showScreen(s)},id);
    await p.waitForTimeout(250);
    screens.push([id,await p.innerText('body')]);
  }
  for(const [name,text] of screens){
    assert.equal((text.match(/문서재/g)||[]).length,0,`기대값: ${name} 문서재 0개`);
    assert.equal((text.match(/서재순/g)||[]).length,0,`기대값: ${name} 서재순 0개`);
  }
  assert.match(screens.find(([n])=>n==='index')[1],/하나의 긴 문서가 아니라/,'기대값: 문서가 아니라');
  const menu=await p.evaluate(()=>document.getElementById('libOverflowMenu')?.textContent||'');
  await p.evaluate(()=>showScreen('library'));
  await p.click('#libOverflow');
  await p.waitForSelector('#libOverflowMenu.open');
  const order=await p.evaluate(()=>{
    const btn=document.getElementById('libraryOrderToggle');
    return btn?btn.textContent.replace(/\s+/g,' ').trim():'';
  });
  const orderParts=await p.evaluate(()=>({
    label:document.querySelector('#libraryOrderToggle .sm-menu-label')?.textContent.trim(),
    state:document.querySelector('#libraryOrderToggle .sm-menu-state')?.textContent.trim()
  }));
  assert.equal(order,'책장 순서 기본','기대값: #10538 책장 순서 상태 글자는 점 없이 기본');
  assert.deepEqual(orderParts,{label:'책장 순서',state:'기본'},'기대값: #10538 이름·상태 분리');
  assert.ok(menu!==undefined);
});

test('c 장 카드 도장: 낙관 글자가 한 줄이고 도장 안쪽',{timeout:60000},async t=>{
  const p=await open(t,1440,900);
  await p.evaluate(()=>{showScreen('index');renderVolumes('new')});
  await p.waitForSelector('.chapter-stack.on .paper-seal');
  for(const [width,height] of [[1440,900],[820,1180]]){
    await p.setViewportSize({width,height});
    await p.waitForTimeout(600);
    const seals=await p.evaluate(()=>{
      const out=[];
      for(const seal of document.querySelectorAll('.paper-seal')){
        const b=seal.getBoundingClientRect();
        if(b.width<8||b.height<8)continue;
        const range=document.createRange();range.selectNodeContents(seal);
        const lines=range.getClientRects();
        const t=range.getBoundingClientRect();
        out.push({
          text:seal.textContent.trim(),
          lines:lines.length,
          box:[b.left,b.top,b.right,b.bottom],
          textBox:[t.left,t.top,t.right,t.bottom],
          fontSize:parseFloat(getComputedStyle(seal).fontSize),
          active:!!seal.closest('.chapter-stack.on')
        });
      }
      return out;
    });
    const active=seals.filter(s=>s.active);
    assert.equal(active.length,1,`기대값: ${width} 가운데 장 도장 1개`);
    for(const s of seals){
      assert.equal(s.lines,1,`기대값: ${width} '${s.text}' 도장 글자 한 줄 (lines=${s.lines})`);
      assert.ok(s.textBox[0]>=s.box[0]&&s.textBox[1]>=s.box[1]&&s.textBox[2]<=s.box[2]&&s.textBox[3]<=s.box[3],
        `기대값: ${width} 도장 글자 상자가 도장 상자 안 (${JSON.stringify(s.textBox)} ⊄ ${JSON.stringify(s.box)})`);
    }
  }
});

test('d 서재 ⋯ 메뉴: 오늘 단추·계정 동그라미와 겹침 0, 1440 손님 간격 12~16px',{timeout:60000},async t=>{
  const p=await open(t,1440,900);
  for(const [width,height] of SIZES){
    await p.setViewportSize({width,height});
    await p.waitForTimeout(580);
    const today=await rect(p,'#todayEntry');
    const ov=await rect(p,'#libOverflow');
    if(width===1440){
      const gap=Math.round(ov.x-today.right);
      assert.ok(gap>=12&&gap<=16,`기대값: 1440 손님 간격 12~16px (실측 ${gap}px)`);
    }
    await p.click('#libOverflow');
    await p.waitForSelector('#libOverflowMenu.open');
    const menu=await rect(p,'#libOverflowMenu');
    assert.equal(overlapPx(today,menu),0,`기대값: ${width} 메뉴와 오늘 단추 겹침 0px`);
    assert.equal(overlapPx(ov,menu),0,`기대값: ${width} 메뉴와 ⋯ 단추 겹침 0px`);
    assert.ok(menu.y>=today.bottom,`기대값: ${width} 메뉴가 오늘 단추 아래에서 시작 (menu.y=${menu.y}, today.bottom=${today.bottom})`);
    await p.click('#libOverflow');
    await p.waitForTimeout(150);
  }
  // 로그인 흉내: bookai-login-ui.js 와 같이 ⋯ 왼쪽에 계정 동그라미를 둔다.
  await p.setViewportSize({width:1440,height:900});
  await p.evaluate(()=>{
    const ov=document.getElementById('libOverflow');
    const dot=document.createElement('span');
    dot.id='bookaiAccountDot';dot.className='bookai-account-dot';
    ov.parentNode.insertBefore(dot,ov);
  });
  await p.waitForTimeout(200);
  const today=await rect(p,'#todayEntry');
  const dot=await rect(p,'#bookaiAccountDot');
  assert.equal(overlapPx(today,dot),0,'기대값: 로그인 흉내 계정 동그라미와 오늘 단추 겹침 0px');
  await p.click('#libOverflow');
  await p.waitForSelector('#libOverflowMenu.open');
  const menu=await rect(p,'#libOverflowMenu');
  assert.equal(overlapPx(today,menu),0,'기대값: 로그인 흉내 메뉴와 오늘 단추 겹침 0px');
  await p.screenshot({path:process.env.B61_CAPTURE_DIR?require('node:path').join(process.env.B61_CAPTURE_DIR,'d-menu-1440.png'):undefined});
});

test('e 처음 연 서재: 새로 시작 표가 책 앞에 온전히 (1440·820 새로 열기 다섯 번)',{timeout:240000},async t=>{
  for(const [width,height] of [[1440,900],[820,1180]]){
    for(let round=1;round<=5;round++){
      const p=await open(t,width,height);
      await p.waitForSelector('.book-rig.selected[data-motif="bible"] .book-reading-state',{state:'attached',timeout:15000});
      await p.waitForFunction(()=>!document.getElementById('library').classList.contains('book-moving'),{timeout:15000});
      await p.waitForTimeout(300);
      const data=await p.evaluate(()=>{
        const rig=document.querySelector('.book-rig.selected[data-motif="bible"]');
        const badge=rig.querySelector('.book-reading-state');
        const front=rig.querySelector('.book-front');
        const b=badge.getBoundingClientRect(),f=front.getBoundingClientRect();
        return {
          text:badge.textContent.trim(),
          badge:{x:b.x,y:b.y,w:b.width,h:b.height,right:b.right,bottom:b.bottom},
          front:{x:f.x,y:f.y,w:f.width,h:f.height,right:f.right,bottom:f.bottom}
        };
      });
      assert.match(data.text,/새로 시작/,`기대값: ${width} ${round}번째 표 문구`);
      assert.ok(data.badge.w>=50&&data.badge.h>=20,`기대값: ${width} ${round}번째 표 보임`);
      assert.ok(data.badge.bottom<=data.front.y+0.5,
        `기대값: ${width} ${round}번째 표가 책 표지와 겹치지 않고 위에 (badge.bottom=${data.badge.bottom}, front.top=${data.front.y})`);
      const clip={x:Math.round(data.badge.x+3),y:Math.round(data.badge.y+3),width:Math.round(data.badge.w-6),height:Math.round(data.badge.h-6)};
      const shot=async()=>pixels(await p.screenshot({clip}));
      let a=await shot(),a2=await shot();
      for(let i=0;i<6&&pixelDiff(a,a2)>0;i++){a=a2;a2=await shot();}
      assert.equal(pixelDiff(a,a2),0,`기대값: ${width} ${round}번째 기준 그림 고정`);
      await p.evaluate(()=>{document.querySelector('.book-rig.selected[data-motif="bible"] .book-front').style.visibility='hidden';});
      await p.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
      let b=await shot(),b2=await shot();
      for(let i=0;i<6&&pixelDiff(b,b2)>0;i++){b=b2;b2=await shot();}
      assert.equal(pixelDiff(a,b),0,`기대값: ${width} ${round}번째 표 안쪽 픽셀이 표지 숨긴 그림과 같음 (표가 가려지지 않음)`);
      await p.evaluate(()=>{document.querySelector('.book-rig.selected[data-motif="bible"] .book-front').style.visibility='';});
    }
  }
});
