/* #6821 후속: /auth/session·/auth/refresh 의 503 중 본문이 {error:'auth_unavailable'} 인 것만
   "확인 불가"로 보고 화면을 지금 상태로 둔다. 그 밖의 503(service_unavailable·읽을 수 없는 본문)은
   만료·폐기된 로그인일 수 있으므로 예전처럼 닫는다. 첫 로딩의 auth_unavailable 은 손님 화면 그대로다. */
const {chromium}=require(process.env.BOOKAI_PLAYWRIGHT||'playwright');
const assert=require('node:assert/strict');
const BASE=process.env.B61_BASE_URL||'http://127.0.0.1:9085/';
const unavailable=r=>r.fulfill({status:503,contentType:'application/json',body:JSON.stringify({error:'auth_unavailable'})});
const broken=r=>r.fulfill({status:503,contentType:'application/json',body:JSON.stringify({error:'service_unavailable'})});
const unreadable=r=>r.fulfill({status:503,contentType:'text/html',body:'<html>gateway</html>'});
(async()=>{
 const browser=await chromium.launch({headless:true,executablePath:process.env.B61_CHROME_PATH});
 try{
  // 한 페이지에서 응답 모드를 바꿔 가며 시험한다.
  let sessionMode='signed-in',refreshMode='401',account='sub_lane';
  const page=await browser.newPage({viewport:{width:390,height:844}});
  const session=async r=>{
   if(sessionMode==='unavailable')return unavailable(r);
   if(sessionMode==='broken')return broken(r);
   if(sessionMode==='unreadable')return unreadable(r);
   return r.fulfill({status:200,contentType:'application/json',body:JSON.stringify({authenticated:sessionMode==='signed-in',account_id:sessionMode==='signed-in'?account:null})});
  };
  const refresh=async r=>{
   if(refreshMode==='unavailable')return unavailable(r);
   if(refreshMode==='broken')return broken(r);
   if(refreshMode==='unreadable')return unreadable(r);
   return r.fulfill({status:401,contentType:'application/json',body:JSON.stringify({error:'not_authenticated'})});
  };
  await page.route('**/auth/session',session);
  await page.route('**/auth/refresh',refresh);
  await page.route('**/auth/login',r=>r.fulfill({contentType:'text/plain',body:'login route reached'}));
  await page.goto(BASE+'?view=today');
  await page.waitForFunction(()=>window.BookAISession);
  await page.evaluate(()=>window.openStoryMemoryAuth());
  await page.waitForFunction(()=>document.getElementById('authGatePrimary').textContent==='로그아웃');
  assert.equal(await page.evaluate(()=>window.BookAISession.isAuthenticated()),true);
  const events=()=>page.evaluate(()=>window.__sessionEvents||[]);
  await page.evaluate(()=>{window.__sessionEvents=[];window.addEventListener('bookai-session',e=>window.__sessionEvents.push(e.detail.authenticated));});

  // 1. 로그인된 화면에서 확인이 503 auth_unavailable 이면 화면을 그대로 둔다.
  sessionMode='unavailable';refreshMode='unavailable';
  assert.equal(await page.evaluate(()=>window.BookAISession.refresh()),true,'auth_unavailable must not flip the signed-in screen');
  assert.equal(await page.locator('#authGatePrimary').textContent(),'로그아웃');
  assert.equal(await page.locator('#authGateState b').textContent(),'PADIEM');
  assert.equal(await page.evaluate(()=>window.BookAISession.getAccountId()),account);
  assert.deepEqual(await events(),[],'no session event while the screen is kept');

  // 다음 확인 때 회복하면 그대로 로그인 상태다.
  sessionMode='signed-in';refreshMode='401';
  assert.equal(await page.evaluate(()=>window.BookAISession.refresh()),true);
  assert.equal(await page.locator('#authGatePrimary').textContent(),'로그아웃');

  // 2. 세션이 '인증 안 됨'을 주고 refresh 가 503 auth_unavailable 이면 화면을 유지하고 다음에 회복한다.
  sessionMode='signed-out';refreshMode='unavailable';
  assert.equal(await page.evaluate(()=>window.BookAISession.refresh()),true,'refresh auth_unavailable keeps the screen');
  assert.equal(await page.locator('#authGatePrimary').textContent(),'로그아웃');
  assert.equal(await page.evaluate(()=>window.BookAISession.isAuthenticated()),true);
  sessionMode='signed-in';refreshMode='401';
  assert.equal(await page.evaluate(()=>window.BookAISession.refresh()),true);
  assert.equal(await page.locator('#authGatePrimary').textContent(),'로그아웃');

  // 3. 만료된 로그인: 세션이 '인증 안 됨'이고 refresh 가 503 service_unavailable 이면 예전처럼 로그아웃 화면.
  await page.evaluate(()=>{window.__sessionEvents=[];});
  sessionMode='signed-out';refreshMode='broken';
  assert.equal(await page.evaluate(()=>window.BookAISession.refresh()),false,'service_unavailable must close the expired login');
  await page.waitForFunction(()=>document.getElementById('authGatePrimary').textContent==='Google로 로그인');
  assert.equal(await page.locator('#authGateState b').textContent(),'기기 저장');
  assert.equal(await page.evaluate(()=>window.BookAISession.getAccountId()),null);
  assert.deepEqual(await events(),[false],'the session event tells the app the login closed');

  // 4. /auth/session 이 서비스 오류 503 이거나 본문을 읽을 수 없는 503 이면 역시 닫는다.
  for(const mode of ['broken','unreadable']){
   sessionMode='signed-in';refreshMode='401';
   await page.evaluate(()=>window.BookAISession.refresh());
   assert.equal(await page.locator('#authGatePrimary').textContent(),'로그아웃',mode);
   sessionMode=mode;
   assert.equal(await page.evaluate(()=>window.BookAISession.refresh()),false,mode);
   await page.waitForFunction(()=>document.getElementById('authGatePrimary').textContent==='Google로 로그인');
  }
  await page.close();

  // 5. 첫 로딩이 503 auth_unavailable 이면 손님 화면이 정상으로 그려지고 로그인 단추가 눌린다.
  sessionMode='unavailable';refreshMode='unavailable';
  const fresh=await browser.newPage({viewport:{width:390,height:844}});
  await fresh.route('**/auth/session',session);
  await fresh.route('**/auth/refresh',refresh);
  await fresh.route('**/auth/login',r=>r.fulfill({contentType:'text/plain',body:'login route reached'}));
  await fresh.goto(BASE+'?view=today');
  await fresh.waitForFunction(()=>window.BookAISession);
  await fresh.evaluate(()=>window.openStoryMemoryAuth());
  assert.equal(await fresh.evaluate(()=>window.BookAISession.isAuthenticated()),false);
  const primary=fresh.locator('#authGatePrimary');
  assert.equal(await primary.textContent(),'Google로 로그인');
  assert.equal(await primary.isEnabled(),true);
  assert.equal(await fresh.locator('#authGateState b').textContent(),'기기 저장');
  assert.equal(await fresh.locator('#authGateCopy').isVisible(),true);
  await Promise.all([fresh.waitForURL('**/auth/login'),primary.click()]);
  assert.ok(fresh.url().endsWith('/auth/login'),'the login button navigates while the key check is unavailable');
  // 다음 확인 때 회복하면 로그인 화면으로 바뀐다.
  const again=await browser.newPage({viewport:{width:390,height:844}});
  await again.route('**/auth/session',session);
  await again.route('**/auth/refresh',refresh);
  await again.goto(BASE+'?view=today');
  await again.waitForFunction(()=>window.BookAISession);
  assert.equal(await again.evaluate(()=>window.BookAISession.isAuthenticated()),false);
  sessionMode='signed-in';refreshMode='401';account='sub_lane';
  assert.equal(await again.evaluate(()=>window.BookAISession.refresh()),true);
  await again.evaluate(()=>window.openStoryMemoryAuth());
  assert.equal(await again.locator('#authGatePrimary').textContent(),'로그아웃');
  await again.close();
  await fresh.close();

  console.log('PASS: only 503 auth_unavailable keeps the screen; service_unavailable/unreadable 503 closes it; first load stays guest and the login button works');
 } finally {await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1});
