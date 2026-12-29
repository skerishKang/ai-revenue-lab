// Local reader only. Each case has its own cookie jar and synthetic record server.
const assert = require('node:assert/strict');
const {chromium} = require('playwright');
const {before, after} = require('node:test');
const {randomUUID} = require('node:crypto');
const base = new URL(process.env.B61_BASE_URL);
assert.ok(['127.0.0.1','localhost'].includes(base.hostname),'기대값: 로컬 전용');
const notes = 'storymemory.userMemories.v1';
const progress = 'storymemory.readingProgress.v1';
const wait = ms => new Promise(resolve => setTimeout(resolve,ms));
let browser;
before(async()=>{
  browser = await chromium.launch({headless:true,executablePath:process.env.B61_CHROME_PATH});
});
after(async()=>browser?.close());

async function fixture(t){
  const context = await browser.newContext({locale:'ko-KR',reducedMotion:'reduce',serviceWorkers:'block'});
  t.after(async()=>{
    await context.unrouteAll({behavior:'wait'});
    await context.close();
  });
  const accounts = [null, 'sub_'+randomUUID(), 'sub_'+randomUUID()];
  const rows = accounts.map(()=>new Map());
  const state = {who:1,blocked:false,delay:0,unavailable:false,posts:[],loads:0,rows,accounts,context};
  await context.route('**/*',async route=>{
    const request = route.request();
    const url = new URL(request.url());
    if(url.origin!==base.origin)return route.abort();
    const who = state.who;
    const send = (json,status=200)=>route.fulfill({status,json});
    if(request.isNavigationRequest())state.loads++;
    if(url.pathname==='/auth/session'){
      if(state.unavailable)return send({error:'auth_unavailable'},503);
      return send({authenticated:!!who,account_id:accounts[who]});
    }
    if(url.pathname==='/auth/refresh')return send({},who?200:401);
    if(url.pathname==='/auth/logout'){
      if(state.logoutFails)return send({},503);
      state.who=0;
      return send({});
    }
    if(url.pathname!=='/api/bookai/records'){
      if(!state.legacy)return route.continue();
      const old=new URL(process.env.B61_LEGACY_URL);
      assert.equal(old.hostname,base.hostname,'기대값: 같은 로컬 호스트의 이전 판');
      return route.continue({url:new URL(url.pathname+url.search,old).href});
    }
    if(!who)return send({},401);
    const records = rows[who];
    if(request.method()==='POST'){
      const batch = request.postDataJSON().records;
      state.posts.push({who,count:batch.length});
      if(state.delay)await wait(state.delay);
      if(state.blocked)return send({},503);
      const kept_newer=[];
      for(const row of batch){
        const previous = records.get(row.record_id);
        if(previous && previous.updated_at>row.updated_at)kept_newer.push(row.record_id);
        else records.set(row.record_id,structuredClone(row));
      }
      return send({accepted:batch.length-kept_newer.length,kept_newer});
    }
    const since = Number(url.searchParams.get('since'));
    const limit = Number(url.searchParams.get('limit'));
    const all = [...records.values()].filter(row=>row.updated_at>since).sort((a,b)=>a.updated_at-b.updated_at);
    const page = all.slice(0,limit);
    return send({records:page,more:page.length<all.length,next_since:page.at(-1)?.updated_at??since});
  });
  state.open = async (page,who=state.who)=>{
    state.who=who;
    const p = page||await context.newPage();
    p.setDefaultTimeout(12000);
    await p.goto(base.href,{waitUntil:'domcontentloaded'});
    await ready(p,accounts[who]);
    return p;
  };
  return state;
}
async function ready(page,account){
  await page.waitForFunction(id=>window.BookAISession && BookAISession.getAccountId()===id &&
    window.BookAISync && !document.getElementById('bookai-startup') && document.querySelector('#libOverflow'),account);
  await page.evaluate(()=>window.BookAIReady);
}
async function logout(page){
  await page.evaluate(()=>window.openStoryMemoryAuth());
  await page.click('#authGatePrimary');
  await ready(page,null);
}
async function save(page,count=1,label='첫 기록'){
  await page.evaluate(async ({count,label,notes,progress})=>{
    const now=Date.now();
    const items=Array.from({length:count},(_,i)=>({id:crypto.randomUUID(),kind:'note',body:label+i,context:'창세기 5장',updatedAt:now}));
    BookAIStorage.setItem(notes,JSON.stringify(items));
    BookAIStorage.setItem(progress,JSON.stringify({version:1,works:{'bible-web':{
      furthest_read_locator:'bible:web:GEN:5:1',knowledge_ceiling_locator:'bible:web:GEN:5:1',
      opened_units:['bible:web:GEN:5'],updatedAt:now
    }}}));
    loadUserMemories();
    persistUnifiedStore();
    await BookAILocalDB.flush();
  },{count,label,notes,progress});
}
async function snapshot(page){
  return page.evaluate(async ({notes,progress})=>{
    await BookAILocalDB.flush();
    const raw=JSON.parse(BookAIStorage.getItem(notes)||'[]');
    const visible=document.body.innerText.includes('첫 기록');
    const copy=JSON.parse(BookAIStorage.getItem('storymemory.store.v1')||'{}');
    return {count:raw.length,shown:__smUserMemories.length,copy:(copy.memories||[]).length,
      progress:!!JSON.parse(BookAIStorage.getItem(progress)||'{}').works?.['bible-web'],visible,
      records:(await BookAILocalDB.listRecords()).length};
  },{notes,progress});
}
async function empty(p){
  const value=await snapshot(p);
  assert.deepEqual(value,{count:0,shown:0,copy:0,progress:false,visible:false,records:0},'기대값: 앞 사람 기록과 화면 사본 0개');
}
const sync=p=>p.evaluate(()=>BookAISync.syncNow());
module.exports={fixture,ready,logout,save,snapshot,empty,sync,base,notes,progress,wait};
