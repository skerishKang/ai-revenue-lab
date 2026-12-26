const {test,before,after}=require('node:test');
const assert=require('node:assert/strict');
const {chromium}=require('playwright');
const base=process.env.B61_BASE_URL;
let browser;
before(async()=>{
  assert.ok(['localhost','127.0.0.1'].includes(new URL(base).hostname),'기대값: 로컬에서만 실행');
  browser=await chromium.launch({headless:true,executablePath:process.env.B61_CHROME_PATH});
});
after(async()=>browser?.close());
async function open(t){
  const p=await browser.newPage({viewport:{width:1440,height:900}});
  t.after(()=>p.close());
  p.setDefaultTimeout(10000);
  await p.route('**/*',route=>new URL(route.request().url()).origin===new URL(base).origin?route.continue():route.abort());
  return p;
}
async function ready(p){
  await p.goto(base);
  await p.evaluate(()=>window.BookAIReady);
  await p.waitForSelector('#libOverflow');
}
test('먼저 받기와 원래 실행 순서',{timeout:30000},async t=>{
  const p=await open(t);
  await p.addInitScript(()=>{
    const replace=Element.prototype.replaceWith;
    window.order=[];
    Element.prototype.replaceWith=function(...next){
      if(this.matches('script[data-bookai-script]')){
        window.expected??=Array.from(document.querySelectorAll('script[data-bookai-script]'));
        window.order.push(window.expected.indexOf(this));
      }
      return replace.apply(this,next);
    };
  });
  await ready(p);
  const stats=await p.evaluate(()=>{
    const js=expected.filter(node=>node.src).map(node=>node.src);
    const timing=performance.getEntriesByType('resource').filter(r=>js.includes(r.name));
    const first=Math.min(...timing.map(r=>r.responseEnd));
    return {count:expected.length,order,overlap:timing.filter(r=>r.startTime<first).length,
      received:js.every(url=>timing.some(r=>r.name===url))};
  });
  assert.deepEqual(stats.order,Array.from({length:stats.count},(_,i)=>i),'기대값: 인라인 포함 실행 순서 일치');
  assert.ok(stats.received&&stats.overlap>1,'기대값: 병렬 다운로드와 누락 0개');
});
test('서재와 고전에서 색인 0개, 성경에서 검색',{timeout:45000},async t=>{
  const p=await open(t);
  const index=[];
  p.on('request',req=>{if(req.url().includes('/search-index/'))index.push(req.url())});
  await ready(p);
  // 서재 복원 도중 숨은 읽기 화면에 본문이 들어와도 색인을 받지 않는다.
  await p.evaluate(()=>setReaderContext({kind:'bible',volume:'고린도전서',chapter:14,book:'성경'}));
  await p.waitForSelector('#readerPageBody [data-source-locator*="1CO:14:"]',{state:'attached'});
  await p.waitForSelector('#library.active');
  await p.waitForTimeout(5400);
  assert.deepEqual(index,[],'기대값: 서재 색인 0개');
  await p.evaluate(()=>{setReaderContext({kind:'book',book:'아이네이스',unitOrdinal:1});showScreen('reader')});
  await p.waitForSelector('#readerPageBody [data-source-locator^="aeneid:"]');
  await p.waitForTimeout(3500);
  assert.deepEqual(index,[],'기대값: 고전 색인 0개');
  await p.evaluate(()=>setReaderContext({kind:'bible',volume:'고린도전서',chapter:14,book:'성경'}));
  await p.waitForSelector('#readerPageBody [data-source-locator*="1CO:14:"]');
  // 검색 중 유휴 작업이 시작돼도 같은 자료를 두 번 받지 않아야 한다.
  await p.route('**/search-index/shard-*.json',async route=>{
    await new Promise(resolve=>setTimeout(resolve,1150));
    await route.continue();
  });
  await p.click('#bibleSearchPanel summary');
  await p.fill('#bibleSearchInput','태초에');
  await p.press('#bibleSearchInput','Enter');
  await p.waitForSelector('.bible-search-result');
  assert.equal(index.length,13,'기대값: 목록 1개와 조각 12개만 요청');
  assert.equal(new Set(index).size,13,'기대값: 중복 주소 0개');
});
test('손님 5분, 다른 창 로그인과 복귀',{timeout:35000},async t=>{
  const p=await open(t);
  const calls=[];
  let signedIn=false;
  await p.route('**/auth/session',route=>{
    calls.push('session');
    return route.fulfill({json:{authenticated:signedIn}});
  });
  await p.route('**/auth/refresh',route=>{
    calls.push('refresh');
    return route.fulfill({status:401,json:{authenticated:false}});
  });
  await p.clock.install();
  await ready(p);
  await p.waitForFunction(()=>window.BookAISession&&!BookAISession.isAuthenticated());
  await p.waitForTimeout(400);
  calls.length=0;
  for(let i=0;i<10;i++)await p.clock.fastForward(30000);
  await p.waitForTimeout(350);
  assert.deepEqual(calls,[],'기대값: 5분 동안 주기 확인 0회');
  signedIn=true;
  await p.evaluate(()=>window.dispatchEvent(new Event('focus')));
  await p.waitForSelector('#bookaiAccountDot');
  assert.equal(await p.locator('#todayCloudLabel').textContent(),'로그인됨','기대값: 복귀 후 로그인 상태');
});
