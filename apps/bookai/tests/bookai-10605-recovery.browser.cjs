const {test}=require('node:test');
const assert=require('node:assert/strict');
const {fixture,save,empty,sync,snapshot,wait}=require('./slots-fixture.cjs');
const bounded={timeout:45000};

test('로그아웃 직후 오래된 세션 응답으로 이전 계정이 다시 열리지 않음',bounded,async t=>{
  const s=await fixture(t);
  const p=await s.open();
  await save(p);
  await sync(p);
  // 로그아웃의 성공 응답과 달리 이전 조회 결과가 남은 경우다.
  await p.route('**/auth/logout',route=>route.fulfill({json:{}}));
  await p.evaluate(()=>window.openStoryMemoryAuth());
  const navigated=p.waitForEvent('domcontentloaded');
  await p.click('#authGatePrimary');
  await navigated;
  await p.waitForFunction(()=>window.BookAIReady&&window.BookAISession&&!document.getElementById('bookai-startup'));
  await wait(500);
  assert.equal(await p.locator('#todayCloudLabel').textContent(),'기기 저장','기대값: 로그아웃 직후 손님 안내');
  await empty(p);
  s.who=2;
  await p.evaluate(()=>{void BookAISession.refresh()});
  await p.waitForFunction(id=>window.BookAISession?.getAccountId()===id,s.accounts[2]);
  await empty(p);
});

test('서버가 로그아웃을 마친 순간 창을 닫아도 다음 시작은 손님 칸',bounded,async t=>{
  const s=await fixture(t);
  const p=await s.open();
  s.blocked=true;
  await save(p,3);
  const request=p.waitForRequest('**/auth/logout');
  let finish;
  const interrupted=new Promise(resolve=>{finish=resolve;});
  await p.route('**/auth/logout',async route=>{
    await interrupted;
    if(!p.isClosed())await route.abort();
  });
  await p.evaluate(()=>{
    window.openStoryMemoryAuth();
    document.getElementById('authGatePrimary').click();
  });
  await request;
  s.who=0;
  await p.close();
  finish();
  const next=await s.open();
  await empty(next);
  s.blocked=false;
  await s.open(next,1);
  await sync(next);
  assert.equal((await snapshot(next)).count,3,'기대값: 중단 전 기록은 원래 계정에만 남음');
});

test('반환 직전 탈퇴 정리가 중단돼도 다음 시작에서 옛 저장소 정리',bounded,async t=>{
  const s=await fixture(t);
  s.legacy=true;
  s.blocked=true;
  const p=await s.open();
  await save(p);
  s.legacy=false;
  await s.open(p);
  await p.evaluate(()=>BookAISync.pause());
  const interrupted=await p.evaluate(async()=>{
    const open=IDBDatabase.prototype.transaction;
    IDBDatabase.prototype.transaction=function(names,mode,...args){
      const tx=open.call(this,names,mode,...args);
      if(this.name==='bookai-local-v1'&&mode==='readwrite')queueMicrotask(()=>tx.abort());
      return tx;
    };
    try{await BookAILocalDB.clearDeletedAccount(BookAISession.getAccountId());}
    catch(_){return true;}
    return false;
  });
  assert.equal(interrupted,true,'기대값: 옛 저장소 정리 중단 재현');
  await s.open(p,0);
  await empty(p);
  const old=await p.evaluate(()=>new Promise((resolve,reject)=>{
    const req=indexedDB.open('bookai-local-v1');
    req.onerror=()=>reject(req.error);
    req.onsuccess=()=>{
      const d=req.result;
      const tx=d.transaction(['entries','records','outbox']);
      const counts=['entries','records','outbox'].map(name=>tx.objectStore(name).count());
      tx.oncomplete=()=>{d.close();resolve(counts.map(x=>x.result))};
    };
  }));
  assert.deepEqual(old,[0,0,0],'기대값: 본인 원본과 전송 대기분 정리');
});

test('저장 칸 이름과 설정에는 계정 원문과 읽은 위치가 없음',bounded,async t=>{
  const s=await fixture(t);
  const p=await s.open();
  s.blocked=true;
  await save(p);
  const state=await p.evaluate(async()=>{
    BookAIStorage.setItem('storymemory.readerSettings.v1',JSON.stringify({version:1,theme:'dark',opened_units:['private'],page:7}));
    await BookAILocalDB.flush();
    const id=BookAISession.getAccountId();
    const db=await new Promise((resolve,reject)=>{
      const req=indexedDB.open('bookai-slots-v1');
      req.onsuccess=()=>resolve(req.result);
      req.onerror=()=>reject(req.error);
    });
    const tx=db.transaction(['meta','entries']);
    const active=tx.objectStore('meta').get('active');
    const device=tx.objectStore('meta').get('device');
    const keys=tx.objectStore('entries').getAllKeys();
    await new Promise((resolve,reject)=>{
      tx.oncomplete=resolve;
      tx.onabort=()=>reject(tx.error);
    });
    db.close();
    const prefs=JSON.stringify(device.result);
    return [!JSON.stringify([active.result,keys.result,prefs]).includes(id),
      /^account:[0-9a-f]{64}$/.test(active.result.slot),prefs.includes('dark'),
      !/opened_units|canonicalLocator|furthest_read_locator/.test(prefs)&&!Object.hasOwn(JSON.parse(new Map(device.result).get('storymemory.readerSettings.v1')),'page')];
  });
  assert.deepEqual(state,[true,true,true,true],'기대값: 기기에는 선택한 설정만 공유');
});
