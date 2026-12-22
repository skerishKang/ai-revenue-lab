/* #6821 후속: /auth/session 이 503(auth_unavailable)이면 화면은 지금 상태를 그대로 두고
   다음 확인 때 다시 본다. 첫 로딩 503 은 손님 화면 그대로, 로그인된 화면은 로그아웃으로 바꾸지 않는다. */
const {chromium}=require(process.env.BOOKAI_PLAYWRIGHT||'playwright');
const assert=require('node:assert/strict');
const BASE=process.env.B61_BASE_URL||'http://127.0.0.1:9085/';
(async()=>{
 const browser=await chromium.launch({headless:true,executablePath:process.env.B61_CHROME_PATH});
 try{
  // 1. 로그인된 화면에서 확인이 503 이 되어도 로그아웃으로 바뀌지 않는다.
  let sessionMode='signed-in',refreshMode='401',account='sub_lane';
  const page=await browser.newPage({viewport:{width:390,height:844}});
  const session=async r=>{
   if(sessionMode===503)return r.fulfill({status:503,contentType:'application/json',body:JSON.stringify({error:'auth_unavailable'})});
   return r.fulfill({status:200,contentType:'application/json',body:JSON.stringify({authenticated:sessionMode==='signed-in',account_id:sessionMode==='signed-in'?account:null})});
  };
  await page.route('**/auth/session',session);
  await page.route('**/auth/refresh',r=>r.fulfill({status:refreshMode==='503'?503:401,contentType:'application/json',body:JSON.stringify(refreshMode==='503'?{error:'auth_unavailable'}:{error:'not_authenticated'})}));
  await page.goto(BASE+'?view=today');
  await page.waitForFunction(()=>window.BookAISession);
  await page.evaluate(()=>window.openStoryMemoryAuth());
  await page.waitForFunction(()=>document.getElementById('authGatePrimary').textContent==='로그아웃');
  assert.equal(await page.evaluate(()=>window.BookAISession.isAuthenticated()),true);
  assert.equal(await page.locator('#authGateState b').textContent(),'PADIEM');

  sessionMode=503;
  assert.equal(await page.evaluate(()=>window.BookAISession.refresh()),true,'503 must not flip the signed-in screen');
  assert.equal(await page.locator('#authGatePrimary').textContent(),'로그아웃');
  assert.equal(await page.locator('#authGateState b').textContent(),'PADIEM');
  assert.equal(await page.evaluate(()=>window.BookAISession.getAccountId()),account);

  // 다음 확인 때 회복하면 그대로 로그인 상태다.
  sessionMode='signed-in';
  assert.equal(await page.evaluate(()=>window.BookAISession.refresh()),true);
  assert.equal(await page.locator('#authGatePrimary').textContent(),'로그아웃');

  // 확인이 다시 되어 '인증 안 됨'을 주면 그때는 로그아웃 화면으로 간다(기존 동작).
  sessionMode='signed-out';refreshMode='401';
  assert.equal(await page.evaluate(()=>window.BookAISession.refresh()),false);
  await page.waitForFunction(()=>document.getElementById('authGatePrimary').textContent==='Google로 로그인');
  await page.close();

  // 2. 첫 로딩이 503 이면 손님 화면 그대로 두고, 다음 확인 때 회복한다.
  sessionMode=503;refreshMode='503';
  const fresh=await browser.newPage({viewport:{width:390,height:844}});
  await fresh.route('**/auth/session',session);
  await fresh.route('**/auth/refresh',r=>r.fulfill({status:503,contentType:'application/json',body:JSON.stringify({error:'auth_unavailable'})}));
  await fresh.goto(BASE+'?view=today');
  await fresh.waitForFunction(()=>window.BookAISession);
  await fresh.evaluate(()=>window.openStoryMemoryAuth());
  assert.equal(await fresh.evaluate(()=>window.BookAISession.isAuthenticated()),false);
  assert.equal(await fresh.locator('#authGatePrimary').textContent(),'Google로 로그인');
  assert.equal(await fresh.locator('#authGateState b').textContent(),'기기 저장');
  sessionMode='signed-in';refreshMode='401';account='sub_lane';
  assert.equal(await fresh.evaluate(()=>window.BookAISession.refresh()),true);
  assert.equal(await fresh.locator('#authGatePrimary').textContent(),'로그아웃');
  await fresh.close();

  console.log('PASS: /auth/session 503 keeps the current screen (signed-in stays signed-in, first load stays guest) and recovers on the next check');
 } finally {await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1});
