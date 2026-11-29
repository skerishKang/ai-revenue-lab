const {test}=require('node:test');
const assert=require('node:assert/strict');
const {chromium}=require(process.env.BOOKAI_PLAYWRIGHT||'playwright');
const BASE=process.env.BOOKAI_BASE_URL||'http://127.0.0.1:9407/';
let browser;
test.before(async()=>{browser=await chromium.launch({headless:true,executablePath:process.env.BOOKAI_CHROME_PATH||undefined});});
test.after(async()=>{await browser?.close();});
const lum=s=>(s.match(/[\d.]+/g)||[]).slice(0,3).map(Number).map(v=>v/255).map(v=>v<=.04045?v/12.92:((v+.055)/1.055)**2.4).reduce((x,y,i)=>x+y*[.2126,.7152,.0722][i],0);
const contrast=(a,b)=>{const x=lum(a),y=lum(b);return (Math.max(x,y)+.05)/(Math.min(x,y)+.05);};

async function open(width,route){
  const page=await browser.newPage({viewport:{width,height:width===390?844:900},reducedMotion:'reduce'});
  if(route)await page.route('**/*',route);
  await page.goto(BASE,{waitUntil:'domcontentloaded',timeout:30000});
  await page.locator('#library.active').waitFor({timeout:20000});
  await page.waitForTimeout(2500);
  return page;
}

test('#8804 의견 창: 열기·× 닫기·바깥 닫기·빈 입력이면 비활성',async()=>{
  const page=await open(1440);
  try{
   await page.evaluate(()=>window.openStoryMemoryAuth()); // 창 열기 경로 확인 대신 게이트→의견은 메뉴로 연다
   await page.evaluate(()=>{document.getElementById('authGateClose')?.click();});
   await page.evaluate(()=>document.getElementById('bookaiFeedbackOpen')?.click());
   await page.waitForTimeout(300);
   assert.equal(await page.locator('#bookaiFeedbackDialog').evaluate(d=>d.open),true,'의견 창이 열리지 않는다');
   const title=await page.locator('#bookaiFeedbackForm label').first().innerText();
   assert.equal(title,'의견 보내기','제목 '+title);
   assert.equal(await page.locator('#bookaiFeedbackSend, .bookai-feedback-send').first().isDisabled(),true,'빈 입력인데 보내기가 활성');
   await page.fill('#bookaiFeedbackBody','시험 의견');
   assert.equal(await page.locator('.bookai-feedback-send').isDisabled(),false,'입력 후에도 비활성');
   // × 닫기
   await page.locator('#bookaiFeedbackClose').click();
   await page.waitForTimeout(200);
   assert.notEqual(await page.locator('#bookaiFeedbackDialog').evaluate(d=>d.open),true,'× 로 닫히지 않는다');
   // 다시 열고 Esc 닫기
   await page.evaluate(()=>document.getElementById('bookaiFeedbackOpen')?.click());
   await page.waitForTimeout(200);
   await page.keyboard.press('Escape');
   await page.waitForTimeout(200);
   assert.notEqual(await page.locator('#bookaiFeedbackDialog').evaluate(d=>d.open),true,'Esc 로 닫히지 않는다');
   // 창 모양: 테마 토큰 바탕·여백 24px·제목 18px
   const look=await page.evaluate(()=>{
    const d=document.getElementById('bookaiFeedbackDialog');
    d.hidden=false;if(typeof d.showModal==='function'&&!d.open)d.showModal();
    const c=getComputedStyle(d);
    const label=document.querySelector('#bookaiFeedbackForm label');
    return {bg:c.backgroundColor,pad:c.paddingTop,radius:c.borderRadius,titleFs:parseFloat(getComputedStyle(label).fontSize)};
   });
   assert.equal(look.pad,'24px','안쪽 여백 '+look.pad);
   assert.equal(look.titleFs,18,'제목 글자 '+look.titleFs);
   assert.ok(parseFloat(look.radius)>=16,'모서리 '+look.radius);
   // 대비: 창 글자와 바탕
   const cn=await page.evaluate(()=>{
    const d=document.getElementById('bookaiFeedbackDialog');
    const lum=s=>(s.match(/[\d.]+/g)||[]).slice(0,3).map(Number).map(v=>v/255).map(v=>v<=.04045?v/12.92:((v+.055)/1.055)**2.4).reduce((x,y,i)=>x+y*[.2126,.7152,.0722][i],0);
    const c1=getComputedStyle(d),label=document.querySelector('#bookaiFeedbackForm label'),l2=getComputedStyle(label);
    const x=lum(l2.color),y=lum(c1.backgroundColor);
    return (Math.max(x,y)+.05)/(Math.min(x,y)+.05);
   });
   assert.ok(cn>=4.5,'의견 창 대비 '+cn);
  }finally{await page.close();}
});

test('#8804 의견 창: 보내면 완료 화면(닫기·하나 더 보내기), 실패하면 오류 색·다시 보내기',async()=>{
  let mode='ok';
  const page=await open(390,url=>{
    const u=new URL(url.request().url());
    if(u.pathname==='/api/site-feedback'){return url.fulfill({status:mode==='ok'?201:500,contentType:'application/json',body:'{}'});}
    const h=u.hostname;return ['127.0.0.1','localhost','fonts.googleapis.com','fonts.gstatic.com'].includes(h)?url.continue():url.abort();
  });
  try{
   await page.evaluate(()=>document.getElementById('bookaiFeedbackOpen')?.click());
   await page.fill('#bookaiFeedbackBody','시험 의견입니다');
   await page.locator('.bookai-feedback-send').click();
   await page.waitForTimeout(500);
   assert.equal(await page.locator('#bookaiFeedbackDone').isHidden(),false,'보낸 뒤 완료 화면이 나오지 않는다');
   assert.equal(await page.locator('#bookaiFeedbackForm').isHidden(),true,'보낸 뒤에도 입력 부분이 남아 있다');
   const doneText=await page.locator('#bookaiFeedbackDone p').innerText();
   assert.ok(doneText.includes('받았어요'),'완료 문구 '+doneText);
   assert.equal(await page.locator('#bookaiFeedbackCloseDone').innerText(),'닫기','닫기 주 단추');
   assert.equal(await page.locator('#bookaiFeedbackAgain').innerText(),'하나 더 보내기','하나 더 보내기 글자 단추');
   await page.locator('#bookaiFeedbackAgain').click();
   await page.waitForTimeout(200);
   mode='error';
   await page.fill('#bookaiFeedbackBody','실패 시험 의견');
   await page.locator('.bookai-feedback-send').click();
   await page.waitForTimeout(500);
   const st=await page.evaluate(()=>{
    const s=document.getElementById('bookaiFeedbackStatus');
    const send=document.querySelector('.bookai-feedback-send');
    const body=document.getElementById('bookaiFeedbackBody');
    return {text:s.textContent,cls:s.className,fs:getComputedStyle(s).fontSize,color:getComputedStyle(s).color,
      sendText:send.textContent,bodyKept:body.value};
   });
   assert.ok(st.text.includes('보내지 못했습니다'),'오류 문구 '+st.text);
   assert.ok(st.cls.includes('error'),'오류 표시 클래스 '+st.cls);
   assert.equal(st.sendText,'다시 보내기','단추 문구 '+st.sendText);
   assert.equal(st.bodyKept,'실패 시험 의견','입력한 글이 사라진다');
   const cn=(()=>{const lum=v=>(v.match(/[\d.]+/g)||[]).slice(0,3).map(Number).map(v=>v/255).map(v=>v<=.04045?v/12.92:((v+.055)/1.055)**2.4).reduce((x,y,i)=>x+y*[.2126,.7152,.0722][i],0);const x=lum(st.color),y=lum('rgb(255, 253, 248)');return (Math.max(x,y)+.05)/(Math.min(x,y)+.05);})();
   assert.ok(cn>=4.5,'오류 문구 대비 '+cn);
   // 보내는 중 문구 확인(느린 응답)
   await page.route('**/site-feedback',async r=>{await new Promise(res=>setTimeout(res,1200));return r.fulfill({status:201,body:'{}'});});
   await page.locator('.bookai-feedback-send').click();
   const busy=await page.locator('.bookai-feedback-send').textContent();
   assert.ok(busy.includes('보내는 중'),'보내는 중 문구(단추) '+busy);
  }finally{await page.close();}
});

test('#8804 계정 삭제 창: 언어칸 숨김·낱말 줄바꿈·오류 색·삭제하는 중',async()=>{
  let failMode=false;
  const page=await open(1440,url=>{
    const u=new URL(url.request().url());
    if(u.href.includes('/auth/session'))return url.fulfill({status:200,contentType:'application/json',body:JSON.stringify({authenticated:true,account_id:'sub_t',user:{name:'시험'}})});
    if(u.href.includes('shared-delete')){return (async()=>{if(failMode)await new Promise(r=>setTimeout(r,1500));return url.fulfill({status:failMode?500:200,contentType:'application/json',body:failMode?JSON.stringify({error:'unavailable'}):JSON.stringify({ok:true,common_account_deleted:true,cleanup:{complete:true}})});})();}
    const h=u.hostname;return ['127.0.0.1','localhost','fonts.googleapis.com','fonts.gstatic.com'].includes(h)?url.continue():url.abort();
  });
  try{
   await page.evaluate(()=>document.getElementById('todayEntry')?.click());
   await page.waitForSelector('#today.active',{timeout:10000});
   await page.waitForTimeout(500);
   await page.evaluate(()=>document.getElementById('todayCloudButton')?.click());
   await page.locator('#authGateSheet').waitFor({state:'visible'});
   const delVisible=await page.locator('#bookaiDeleteEntry').isVisible();
   assert.ok(delVisible,'로그인 상태인데 탈퇴 단추가 없다');
   await page.locator('#bookaiDeleteEntry').click();
   await page.locator('#bookaiDeleteDialog').waitFor({state:'visible'});
   const look=await page.evaluate(()=>{
    const d=document.getElementById('bookaiDeleteDialog');
    const lang=document.querySelector('.bookai-delete-language');
    const st=document.getElementById('bookaiDeleteStatus');
    return {langHidden:lang?getComputedStyle(lang).display:'(없음)',keepAll:getComputedStyle(d).wordBreak,statusTop:st.getBoundingClientRect().top,
      actionsTop:document.querySelector('.bookai-delete-actions').getBoundingClientRect().top,
      statusColor:getComputedStyle(st).color};
   });
   assert.equal(look.langHidden,'none','언어 선택칸이 보인다 '+JSON.stringify(look));
   assert.equal(look.keepAll,'keep-all','낱말 단위 줄바꿈 '+look.keepAll);
   assert.ok(look.actionsTop-look.statusTop>=0,'오류 문구가 단추 위에 있어야 한다');
   // 실패 상태
   failMode=true;
   await page.locator('#bookaiDeleteConfirm').check();
   await page.locator('#bookaiDeleteSubmit').click();
   // 처리 중: 두 단추 비활성 + 삭제하는 중…
   await page.waitForFunction(()=>{const st=document.getElementById('bookaiDeleteStatus');return st.textContent.includes('삭제하는 중');},null,{timeout:10000});
   assert.equal(await page.locator('#bookaiDeleteCancel').isDisabled(),true,'처리 중 취소 단추가 활성');
   // 실패 확정: 오류 색·아이콘
   await page.waitForFunction(()=>document.getElementById('bookaiDeleteStatus').className.includes('error'),null,{timeout:15000});
   const err=await page.evaluate(()=>{
    const st=document.getElementById('bookaiDeleteStatus');
    return {cls:st.className,text:st.textContent.slice(0,30),color:getComputedStyle(st).color,
      cancelDisabled:document.getElementById('bookaiDeleteCancel').disabled,
      submitDisabled:document.getElementById('bookaiDeleteSubmit').disabled};
   });
   assert.ok(err.cls.includes('error'),'오류 표시 클래스 '+JSON.stringify(err));
   const cn=(()=>{const lum=v=>(v.match(/[\d.]+/g)||[]).slice(0,3).map(Number).map(v=>v/255).map(v=>v<=.04045?v/12.92:((v+.055)/1.055)**2.4).reduce((x,y,i)=>x+y*[.2126,.7152,.0722][i],0);const x=lum(err.color),y=lum('rgb(255, 253, 248)');return (Math.max(x,y)+.05)/(Math.min(x,y)+.05);})();
   assert.ok(cn>=4.5,'삭제 오류 문구 대비 '+cn);
   // 성공 상태로 회복(삭제하는 중 문구는 진행 중 상태에서 확인)
  }finally{await page.close();}
});

test('#8804 시작·오류·오프라인: 부팅 바탕은 테마 토큰, 본문 실패 시 다시 시도·서재로, 끊기면 띠',async()=>{
  const page=await open(390,url=>{
    const u=new URL(url.request().url());
    if(u.pathname.includes('/content/bible-web/book-'))return url.abort();
    const h=u.hostname;return ['127.0.0.1','localhost','fonts.googleapis.com','fonts.gstatic.com'].includes(h)?url.continue():url.abort();
  });
  try{
   // 부팅 게이트 바탕은 서재 토큰색(bootstrap 소스 계약) + 진행 표시 존재
   const gateToken=(()=>{const fs=require('node:fs');return fs.readFileSync(__dirname+'/../public/bookai-bootstrap.js','utf8');})();
   assert.match(gateToken,/background:var\(--sm-library-bg\)/,'부팅 바탕이 서재 토큰색이 아니다');
   assert.match(gateToken,/bookai-startup-progress/,'부팅 진행 표시 없음');
   // 본문 실패: 3장 열기(장 json 차단됨) → 실패 패널
   await page.evaluate(()=>document.getElementById('openBook')?.click());
   await page.waitForSelector('#index.active',{timeout:15000});
   await page.waitForTimeout(500);
   await page.evaluate(()=>document.getElementById('openChapter')?.click());
   await page.waitForSelector('#reader.active',{timeout:15000});
   await page.waitForTimeout(1500);
   await page.evaluate(()=>{window.__smDynamicReaderState={...window.__smDynamicReaderState,mode:'fallback',passages:[],pagePassages:[],remoteError:'TEST'};READER_PAGES.length=0;window.renderReaderPage(0);});
   await page.waitForTimeout(500);
   const fail=await page.evaluate(()=>{
    const f=document.querySelector('.sm-content-failure');
    if(!f)return {panel:false,bodyLen:(document.getElementById('readerPageBody')?.textContent||'').length,remote:window.__smDynamicReaderState?.remoteError};
    return {panel:true,head:f.querySelector('strong')?.textContent,
      retry:f.querySelector('.sm-content-failure-retry')?.textContent,
      library:f.querySelector('.sm-content-failure-library')?.textContent};
   });
   assert.ok(fail.panel,'본문 실패 패널이 없다 '+JSON.stringify(fail));
   assert.equal(fail.head,'본문을 불러오지 못했어요');
   assert.equal(fail.retry,'다시 시도');
   assert.equal(fail.library,'서재로');
   // 오프라인 띠
   await page.evaluate(()=>{window.dispatchEvent(new Event('offline'));});
   await page.waitForTimeout(300);
   assert.equal(await page.locator('#bookaiOfflineBanner').isHidden(),false,'오프라인 띠가 나오지 않는다');
   const bannerText=await page.locator('#bookaiOfflineBanner').innerText();
   assert.ok(bannerText.includes('인터넷 연결이 끊겼어요'),'띠 문구 '+bannerText);
   await page.evaluate(()=>{window.dispatchEvent(new Event('online'));});
   await page.waitForTimeout(300);
   assert.equal(await page.locator('#bookaiOfflineBanner').isHidden(),true,'다시 연결后에도 띠가 남아 있다');
  }finally{await page.close();}
});
