// CGI-1 headless Chrome: representative-approved homepage checks & 8 full-section captures.
// node website/test/design-home-1128-visual.cjs --phase=before|after
const fs=require('fs'),path=require('path'),http=require('http'),puppeteer=require('puppeteer');
const root=path.resolve(__dirname,'../..');
const phase=(process.argv.find(x=>x.startsWith('--phase='))||'--phase=before').split('=')[1];
if(!['before','after'].includes(phase))throw Error('Invalid --phase');
const dir=path.join(root,'docs','screenshots','design-home-1128',phase);fs.mkdirSync(dir,{recursive:true});
const mime={'.html':'text/html; charset=utf-8','.css':'text/css; charset=utf-8','.js':'application/javascript; charset=utf-8','.json':'application/json','.png':'image/png','.jpg':'image/jpeg','.svg':'image/svg+xml','.webp':'image/webp','.woff2':'font/woff2'};
const server=http.createServer((req,res)=>{try{const u=decodeURIComponent(new URL(req.url,'http://127.0.0.1').pathname),f=path.resolve(root,'.'+u);if(!f.startsWith(root+path.sep)){res.writeHead(403);res.end('forbidden');return}const file=fs.statSync(f).isDirectory()?path.join(f,'index.html'):f;res.writeHead(200,{'Content-Type':mime[path.extname(file).toLowerCase()]||'application/octet-stream','Cache-Control':'no-store'});fs.createReadStream(file).pipe(res)}catch(e){res.writeHead(404);res.end('not found')}});
const sleep=t=>new Promise(r=>setTimeout(r,t));
const result={phase,runner:'CGI-1 headless Chrome localhost checkout',checks:[],snapshots:[],metrics:{},productionApiRequests:0,externalRequestsBlocked:0,localGets:0};
const check=(name,ok,value,width)=>{result.checks.push({name,width,pass:!!ok,value});console.log((ok?'PASS ':'FAIL ')+width+' '+name+' '+JSON.stringify(value))};
async function capture(page,sel,name){
 const el=await page.$(sel);if(!el)throw Error('No section '+sel);
 await page.evaluate(s=>{const e=document.querySelector(s);e.scrollIntoView({block:'start',behavior:'instant'});const header=document.querySelector('.site-head');if(header)header.style.position='static'},sel);
 await sleep(120);
 const full=path.join(dir,name);
 await el.screenshot({path:full,captureBeyondViewport:true,animations:'disabled'});
 const data=fs.readFileSync(full);
 const bounds=await el.boundingBox();
 const w=data.readUInt32BE(16),h=data.readUInt32BE(20);
 if(data.subarray(0,8).toString('hex')!=='89504e470d0a1a0a'||data.length<5000||Math.abs(h-bounds.height)>3)throw Error('Invalid/clipped screenshot '+name);
 result.snapshots.push({file:name,width:w,height:h,bytes:data.length});
 console.log('SCREENSHOT '+name+' '+w+'x'+h);
}
async function test(){
 await new Promise(r=>server.listen(0,'127.0.0.1',r));
 const browser=await puppeteer.launch({headless:true,executablePath:'C:/Program Files/Google/Chrome/Application/chrome.exe',args:['--no-sandbox','--disable-extensions','--disable-background-networking']});
 try{
 for(const width of [1440,390]){
  const page=await browser.newPage();
  await page.setViewport({width,height:width===1440?900:844,deviceScaleFactor:1});
  await page.setCacheEnabled(false);
  await page.setRequestInterception(true);
  page.on('request',req=>{const u=new URL(req.url());if(u.pathname==='/api'||u.pathname.startsWith('/api/')){result.productionApiRequests++;req.abort().catch(()=>{});return}if(!['GET','HEAD'].includes(req.method())||u.hostname!=='127.0.0.1'){result.externalRequestsBlocked++;req.abort().catch(()=>{});return}result.localGets++;req.continue().catch(()=>{})});
  await page.goto('http://127.0.0.1:'+server.address().port+'/website/index.html',{waitUntil:'domcontentloaded',timeout:45000});
  await page.waitForFunction(()=>document.querySelectorAll('#brandGrid li').length>35&&/종/.test(document.querySelector('#brandNote')?.textContent||''),{timeout:22000});
  await page.evaluate(async()=>{await document.fonts.ready;document.documentElement.style.scrollBehavior='auto'});
  const brands=await page.evaluate(()=>{
   const li=[...document.querySelectorAll('#brandGrid li')],names=li.map(x=>String(x.querySelector('a')?.firstChild?.nodeValue||'').trim().toUpperCase()),note=document.querySelector('#brandNote')?.textContent?.trim(),button=document.querySelector('#brandMore'),count=+(note?.match(/(\d+)종/)||[])[1];
   return {total:li.length,nnnn:names.filter(x=>x==='NNNN').length,displayedCount:count,note,moreText:button?.textContent||'',moreExpanded:button?.getAttribute('aria-expanded'),nameSample:names.slice(0,5)};
  });
  result.metrics['brand-'+width]=brands;
  check('NNNN absent from rendered brand list',brands.nnnn===0,brands,width);
  check('Brand count reflects rendered list',brands.displayedCount===brands.total&&brands.moreText.includes(brands.total+'종'),brands,width);
  const consult=await page.evaluate(()=>{
   const panel=document.querySelector('#consult'),duplicate=panel.querySelector('.consult-contact'),grid=panel.querySelector('.consult-grid'),prep=panel.querySelector('.consult-prep'),action=[...panel.querySelectorAll('.consult-actions a')],contact=document.querySelector('.support-grid .panel:first-child');
   const g=grid?.getBoundingClientRect(),p=prep?.getBoundingClientRect();
   return {duplicateRows:duplicate?.querySelectorAll('li').length||0,duplicateExists:!!duplicate,contactLabels:[...contact.querySelectorAll('.contact-list .k')].map(e=>e.textContent.trim()),actions:action.map(e=>e.textContent.trim().replace(/\s+/g,' ')),prepExists:!!prep,prepTitle:prep?.querySelector('h4')?.textContent?.trim(),prepWidth:p?.width,gridWidth:g?.width,emptyWidthPx:g&&p?Math.round((g.width-p.width)*100)/100:null};
  });
  result.metrics['consult-'+width]=consult;
  check('Consult duplicate phone/email/hours rows absent',consult.duplicateRows===0&&!consult.duplicateExists,consult,width);
  check('Consult retains prep/action buttons and CONTACT detail',consult.prepExists&&consult.actions.length===3&&consult.actions.some(x=>x.includes('전화 상담 062) 576-8100'))&&consult.actions.some(x=>x.includes('이메일로 상담 요청'))&&consult.actions.some(x=>x.includes('장비 구매'))&&['TEL','이메일','상담 시간'].every(x=>consult.contactLabels.includes(x)),consult,width);
  check('Consult preparation area fills formerly blank grid space',consult.emptyWidthPx!==null&&consult.emptyWidthPx<=24,{gridWidth:consult.gridWidth,prepWidth:consult.prepWidth,emptyWidthPx:consult.emptyWidthPx},width);
  const phones=await page.evaluate(()=>{
   const content=document.body.innerText,privacy=window.CGI_COMPANY?.legal?.privacyOfficer?.phone||'',anchors=[...document.querySelectorAll('a[href^="tel:"]')].map(a=>a.getAttribute('href'));
   const bad=[...content.matchAll(/\b(?:062[-]576[-]8100|061[-]801[-]8100)\b/g)].map(x=>x[0]);
   return {oldText:bad,privacy,hasPrimary:content.includes('062) 576-8100'),hasSecondary:content.includes('061) 801-8100'),telPrimary:anchors.includes('tel:0625768100'),telSecondary:anchors.includes('tel:0618018100')};
  });
  result.metrics['phone-'+width]=phones;
  check('All visible phone labels standardized, tel values unchanged',phones.oldText.length===0&&phones.hasPrimary&&phones.hasSecondary&&phones.telPrimary&&phones.telSecondary,phones,width);
  const dots=await page.evaluate(()=>{
   const year=document.querySelector('#historyRecent li'),item=document.querySelector('.timeline-full .tl-items li');
   return {yearDot:year?getComputedStyle(year,'::before').backgroundColor:null,itemDot:item?getComputedStyle(item,'::before').backgroundColor:null};
  });
  result.metrics['historyDots-'+width]=dots;
  // The green year dot is intentional; CTO requested gray only for an item bullet.
  check('History year dot stays green, item bullet gray',dots.yearDot==='rgb(7, 145, 58)'&&dots.itemDot==='rgb(156, 163, 160)',dots,width);
  const more=await page.$('#brandMore');if(more){await more.click();await sleep(100)}
  await capture(page,'#products','brands-'+width+'-full-light.png');
  await capture(page,'#support','consult-'+width+'-full-light.png');
  await page.close();
 }
 fs.writeFileSync(path.join(dir,'measurements.json'),JSON.stringify(result,null,2)+'\n');
 const failed=result.checks.filter(x=>!x.pass).length;
 console.log('RESULT',JSON.stringify({phase,passed:result.checks.length-failed,failed,images:result.snapshots.length,localGets:result.localGets,productionApiRequests:result.productionApiRequests,externalBlocked:result.externalRequestsBlocked}));
 if(failed)process.exitCode=1;
 }finally{await browser.close();server.close()}
}
test().catch(e=>{console.error('FATAL '+(e.stack||e));server.close();process.exitCode=2});
