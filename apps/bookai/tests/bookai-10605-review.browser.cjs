const {test}=require('node:test');
const assert=require('node:assert/strict');
const {fixture,ready,save,empty,sync,snapshot,notes,base}=require('./slots-fixture.cjs');
const bounded={timeout:60000};
const notice='로그아웃을 확인하는 중입니다. 인터넷에 연결되면 기록이 다시 보입니다.';

test('위치 한 건의 변경은 다른 메모와 미전송 목록을 읽거나 쓰지 않음',bounded,async t=>{
  const s=await fixture(t);
  const p=await s.open(null,0);
  await save(p,700);
  const result=await p.evaluate(async()=>{
    await new Promise(resolve=>setTimeout(resolve,250));
    const accesses=[];
    const store=IDBObjectStore.prototype;
    const key='storymemory.readerProgress.'+encodeURIComponent('창세기 5장');
    const id=await BookAIRecords.recordId(key,'value');
    const original={};
    for(const op of ['get','getAll','getAllKeys','openCursor','put','delete','clear']){
      original[op]=store[op];
      store[op]=function(...args){
        if(['entries','records','outbox'].includes(this.name)){
          const rowKey=JSON.stringify(op==='put'?args[1]:args[0]);
          accesses.push({store:this.name,op,target:!!rowKey?.includes(this.name==='entries'?key:id)});
        }
        return original[op].apply(this,args);
      };
    }
    try{
      BookAIStorage.setItem(key,JSON.stringify({page:7,context:'창세기 5장'}));
      await BookAILocalDB.flush();
      await new Promise(resolve=>setTimeout(resolve,200));
    }finally{Object.assign(store,original);}
    const rows=await BookAILocalDB.listRecords();
    return {accesses,saved:rows.find(row=>row.record_id===id)?.payload.value.page,
      notes:rows.filter(row=>row.kind==='note').length};
  });
  assert.equal(result.saved,7,'기대값: 마지막 위치까지 커밋');
  assert.equal(result.notes,700,'기대값: 메모 700개 유지');
  assert.deepEqual(result.accesses.filter(x=>!x.target),[],'기대값: 다른 기록·칸 전체 접근 0회');
  assert.deepEqual(result.accesses.filter(x=>x.op==='put').map(x=>x.store).sort(),
    ['entries','outbox','records'],'기대값: 위치와 해당 기록·대기분 각 1회');
});

for(const source of ['records','outbox','localStorage','invalid-id']){
  test(`기존 ${source}에 정상 5개와 손상 1개가 섞여도 두 번 열림`,bounded,async t=>{
    const s=await fixture(t);
    s.who=0;
    const p=await s.context.newPage();
    const reports=[];
    p.on('console',msg=>{
      if(msg.type()==='warning'&&msg.text().startsWith('bookai_legacy_skipped'))reports.push(msg.text());
    });
    await p.goto(new URL('/bookai-records.js',base).href);
    await p.addScriptTag({url:'/bookai-records.js'});
    await p.evaluate(async({source,notes})=>{
      const rows=Array.from({length:5},(_,i)=>({id:crypto.randomUUID(),body:'정상 '+i,kind:'note',updatedAt:Date.now()}));
      if(source==='localStorage'||source==='invalid-id'){
        rows.splice(2,0,source==='invalid-id'?{id:{toString:null}}:['잘못된 자료']);
        localStorage.setItem(notes,JSON.stringify(rows));
        return;
      }
      const records=await BookAIRecords.records(notes,JSON.stringify(rows));
      const req=indexedDB.open('bookai-local-v1',2);
      req.onupgradeneeded=()=>{
        for(const name of ['entries','records','outbox','meta'])req.result.createObjectStore(name);
      };
      await new Promise((resolve,reject)=>{
        req.onerror=()=>reject(req.error);
        req.onsuccess=()=>{
          const db=req.result;
          const tx=db.transaction(source,'readwrite');
          const store=tx.objectStore(source);
          for(const row of records)store.put(row,row.record_id);
          store.put({payload:{value:'잘못된 자료'}},'bad');
          tx.oncomplete=()=>{db.close();resolve()};
          tx.onabort=()=>reject(tx.error);
        };
      });
    },{source,notes});
    for(const pass of [1,2]){
      await p.goto(base.href);
      await p.waitForFunction(()=>window.BookAIReady!==undefined);
      assert.equal(await p.evaluate(()=>BookAIReady),true,`기대값: ${pass}번째 부팅 완료`);
      await ready(p,null);
      const got=await snapshot(p);
      assert.equal(got.shown,5,'기대값: 정상 메모 5개 표시');
      assert.equal(got.count,5,'기대값: 잘못된 자료는 새 칸에 없음');
      assert.equal(got.records,5,'기대값: 중복 없음');
    }
    const kept=await p.evaluate(async({source,notes})=>{
      if(source==='localStorage'||source==='invalid-id')return JSON.parse(localStorage.getItem(notes)).length;
      return new Promise((resolve,reject)=>{
        const request=indexedDB.open('bookai-local-v1');
        request.onerror=()=>reject(request.error);
        request.onsuccess=()=>{
          const db=request.result;
          const count=db.transaction(source).objectStore(source).count();
          count.onsuccess=()=>{db.close();resolve(count.result)};
        };
      });
    },{source,notes});
    assert.equal(kept,6,'기대값: 옛 원본 6개 보존');
    assert.ok(reports.length&&reports.every(line=>line==='bookai_legacy_skipped 1'),'기대값: 건너뛴 수 1만 기록');
  });
}

async function uncertain(t){
  const s=await fixture(t);
  s.blocked=true;
  const p=await s.open();
  await save(p,2);
  await p.route('**/auth/logout',route=>route.abort('internetdisconnected'));
  await p.evaluate(()=>window.openStoryMemoryAuth());
  await p.click('#authGatePrimary');
  await p.waitForFunction(()=>document.getElementById('authGateCopy')?.textContent.includes('로그아웃하지 못했습니다'));
  s.unavailable=true;
  await p.reload();
  await ready(p,null);
  await empty(p);
  const banner=p.getByText(notice,{exact:true});
  assert.ok(await banner.isVisible(),'기대값: 응답이 사라진 경우 서재에 확인 중 안내');
  await p.reload();
  await ready(p,null);
  assert.ok(await banner.isVisible(),'기대값: 확인 전 두 번째로 열어도 안내 유지');
  await save(p,1,'확인 중 메모');
  return {p,s,banner};
}

test('통신 단절 뒤 같은 계정 복귀와 확인 중 쓴 메모',bounded,async t=>{
  const {s,p,banner}=await uncertain(t);
  s.blocked=false;
  s.unavailable=false;
  await p.evaluate(()=>window.dispatchEvent(new Event('online')));
  await ready(p,s.accounts[1]);
  await sync(p);
  assert.equal(await banner.isVisible(),false,'기대값: 본인 확인 후 안내 종료');
  assert.equal((await snapshot(p)).count,3,'기대값: 원래 메모 2개와 새 메모 1개');
  const sent=[...s.rows[1].values()].filter(row=>row.kind==='note').map(row=>row.payload.value.body);
  assert.deepEqual(sent.sort(),['첫 기록0','첫 기록1','확인 중 메모0'].sort(),'기대값: 같은 계정에 세 메모 복구');
});

test('로그아웃 완료로 확인되면 손님 칸을 유지하고 안내만 종료',bounded,async t=>{
  const {s,p,banner}=await uncertain(t);
  s.who=0;
  s.unavailable=false;
  await p.evaluate(()=>BookAISession.refresh());
  assert.equal(await banner.isVisible(),false,'기대값: 손님 확인 뒤 안내 종료');
  await s.open(p,0);
  assert.equal(await banner.isVisible(),false,'기대값: 새로 열어도 확인 완료');
  assert.equal((await snapshot(p)).count,1,'기대값: 앞 계정 기록은 0개, 손님 메모만 1개');
});
