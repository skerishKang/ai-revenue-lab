const {test}=require('node:test');
const assert=require('node:assert/strict');
const {fixture,save,logout,sync,ready,empty,snapshot,notes,wait}=require('./slots-fixture.cjs');
const bounded={timeout:45000};

test('다른 탭이 먼저 접수한 메모의 준비가 늦어져도 보존',bounded,async t=>{
  const s=await fixture(t);
  const p=await s.open();
  await save(p);
  await sync(p);
  const other=await s.open();
  await other.evaluate(()=>BookAISync.pause());
  await other.evaluate(async key=>{
    const digest=crypto.subtle.digest.bind(crypto.subtle);
    let begin;
    const started=new Promise(resolve=>{begin=resolve;});
    const hold=new Promise(resolve=>{window.continueWrite=resolve;});
    crypto.subtle.digest=async function(...args){
      begin();
      await hold;
      return digest(...args);
    };
    const rows=JSON.parse(BookAIStorage.getItem(key));
    rows.push({id:crypto.randomUUID(),kind:'note',body:'두 번째 탭의 메모',updatedAt:Date.now()});
    BookAIStorage.setItem(key,JSON.stringify(rows));
    await started;
  },notes);
  const closed=p.waitForResponse('**/auth/logout');
  const leaving=logout(p);
  await closed;
  await wait(150);
  await other.evaluate(()=>window.continueWrite?.()).catch(error=>{
    if(!/navigation|context was destroyed/.test(error.message))throw error;
  });
  await leaving;
  await ready(other,null);
  await empty(p);
  await empty(other);
  await s.open(p,1);
  await sync(p);
  assert.equal((await snapshot(p)).count,2,'기대값: 전환 전 두 탭에서 접수한 메모 2개');
  assert.equal([...s.rows[1].values()].filter(x=>x.kind==='note').length,2,'기대값: 서버에 두 메모');
});

test('전송 완료한 칸의 세 저장소에서 사본 제거, 손님 칸으로 재유입 없음',bounded,async t=>{
  const s=await fixture(t);
  const p=await s.open();
  await save(p,4);
  await sync(p);
  await logout(p);
  const counts=await p.evaluate(()=>new Promise((resolve,reject)=>{
    const req=indexedDB.open('bookai-slots-v1');
    req.onerror=()=>reject(req.error);
    req.onsuccess=()=>{
      const db=req.result;
      const names=['entries','records','outbox'];
      const tx=db.transaction(names);
      const all=names.map(name=>tx.objectStore(name).getAllKeys());
      tx.oncomplete=()=>{
        db.close();
        resolve(all.map(keys=>keys.result.filter(key=>!key.startsWith('guest/')).length));
      };
    };
  }));
  assert.deepEqual(counts,[0,0,0],'기대값: 모두 올라간 계정 칸 0개');
  await s.open(p,0);
  await empty(p);
});

test('손님 기록과 기존 계정의 대기 기록을 합치고 양쪽 원본을 확인',bounded,async t=>{
  const s=await fixture(t);
  const p=await s.open();
  s.blocked=true;
  await save(p,2);
  await logout(p);
  await save(p,1,'이어서 쓴 손님');
  await s.open(p,1);
  const rows=await p.evaluate(key=>JSON.parse(BookAIStorage.getItem(key)).map(row=>row.body),notes);
  assert.deepEqual(rows.sort(),['첫 기록0','첫 기록1','이어서 쓴 손님0'].sort(),'기대값: 두 칸 메모 3개 보존');
  await logout(p);
  await empty(p);
  await s.open(p,2);
  await empty(p);
});
