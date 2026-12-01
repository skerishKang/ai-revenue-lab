const{test}=require('node:test');
const assert=require('node:assert/strict');
const{chromium}=require(process.env.BOOKAI_PLAYWRIGHT||'playwright');
const BASE=process.env.BOOKAI_BASE_URL||'http://127.0.0.1:9085/';
let browser;
test.before(async()=>{browser=await chromium.launch({headless:true})});
test.after(async()=>{await browser?.close()});
async function open(width,authenticated=false){
 const page=await browser.newPage({viewport:{width,height:width===390?844:900},reducedMotion:'reduce',locale:'ko-KR'});
 await page.route('**/auth/session*',r=>r.fulfill({status:200,contentType:'application/json',body:JSON.stringify({authenticated,account_id:authenticated?'esc-test-user':null,user:authenticated?{name:'시험'}:null})}));
 await page.route('**/auth/refresh',r=>r.fulfill({status:401,body:''}));
 await page.route('**/api/site-feedback',r=>r.abort());
 await page.goto(BASE,{waitUntil:'domcontentloaded',timeout:60000});
 await page.locator('#bookai-startup').waitFor({state:'detached',timeout:45000});
 return page;
}
for(const width of [1440,390]){
 test('#8804 Esc feedback from real reader overflow and focus '+width,async()=>{
  const page=await open(width);
  try{
   await page.locator('#openBook').click();
   await page.locator('#index.active').waitFor();
   await page.evaluate(()=>{renderVolumes('new',{preserve:false});applyVolumeSelection('고린도전서',document.querySelector('[data-volume="고린도전서"]'))});
   await page.locator('#openChapter').click();await page.locator('#reader.active').waitFor();
   await page.locator('#smalOverflowBtn').click();
   await page.locator('#smalOverflowMenu .bookai-feedback-menu-item').click();
   const d=page.locator('#bookaiFeedbackDialog');
   await d.waitFor({state:'visible'});
   assert.equal(await page.locator('.bookai-feedback-send').isDisabled(),true);
   await page.keyboard.press('Escape');
   await d.waitFor({state:'hidden',timeout:4000});
   assert.deepEqual(await d.evaluate(el=>({open:el.open,hidden:el.hidden})),{open:false,hidden:true});
   assert.equal(await page.evaluate(()=>document.activeElement?.id),'smalOverflowBtn');
   assert.equal(await page.locator('#reader.active').count(),1,'Escape exited the reader');
  }finally{await page.close()}
 });
 test('#8804 Esc native account deletion and focus '+width,async()=>{
  const page=await open(width,true);
  try{
   await page.evaluate(()=>document.getElementById('todayEntry').click());
   await page.locator('#today.active').waitFor();
   await page.locator('#todayCloudButton').click();
   await page.locator('#authGateSheet').waitFor({state:'visible'});
   await page.locator('#bookaiDeleteEntry').waitFor({state:'visible'});
   await page.locator('#bookaiDeleteEntry').click();
   const d=page.locator('#bookaiDeleteDialog');
   await d.waitFor({state:'visible'});
   await page.keyboard.press('Escape');
   await d.waitFor({state:'hidden',timeout:4000});
   assert.equal(await d.evaluate(el=>el.open),false);
   assert.equal(await page.evaluate(()=>document.activeElement?.id),'todayCloudButton');
  }finally{await page.close()}
 });
 test('#8804 Esc nonnative auth gate and focus '+width,async()=>{
  const page=await open(width);
  try{
   await page.evaluate(()=>document.getElementById('todayEntry').click());
   await page.locator('#today.active').waitFor();
   await page.locator('#todayCloudButton').click();
   await page.locator('#authGateSheet').waitFor({state:'visible'});
   await page.keyboard.press('Escape');
   await page.waitForFunction(()=>!document.body.classList.contains('auth-gate-open'),null,{timeout:4000});
   assert.equal(await page.locator('#authGateSheet').getAttribute('aria-hidden'),'true');
   assert.equal(await page.evaluate(()=>document.activeElement?.id),'todayCloudButton');
  }finally{await page.close()}
 });
}
test('#8804 390 load failure paragraph keeps Korean words together',async()=>{
 const page=await open(390);
 try{
  await page.locator('#openBook').click();await page.locator('#index.active').waitFor();
  await page.evaluate(()=>{renderVolumes('new',{preserve:false});applyVolumeSelection('고린도전서',document.querySelector('[data-volume="고린도전서"]'))});
  await page.locator('#openChapter').click();await page.locator('#reader.active').waitFor();
  await page.evaluate(()=>{window.__smDynamicReaderState={...window.__smDynamicReaderState,mode:'fallback',passages:[],pagePassages:[],remoteError:'TEST'};READER_PAGES.length=0;window.renderReaderPage(0)});
  await page.locator('.sm-content-failure p').waitFor({state:'visible'});
  assert.equal(await page.locator('.sm-content-failure p').evaluate(e=>getComputedStyle(e).wordBreak),'keep-all');
 }finally{await page.close()}
});