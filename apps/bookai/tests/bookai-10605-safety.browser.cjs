const {test}=require('node:test');
const assert=require('node:assert/strict');
const {fixture,ready,save,logout,empty,sync,snapshot,notes,wait,base}=require('./slots-fixture.cjs');
const bounded={timeout:45000};

// Intercept real IDB requests, not the adapter's return values. A fresh document
// then replays against exactly the same durable origin as the interrupted one.
async function interrupt(page,step){
  await page.addInitScript(action=>{
    if(sessionStorage.getItem('interrupted'))return;
    const open=IDBDatabase.prototype.transaction;
    let seen=0;
    IDBDatabase.prototype.transaction=function(names,mode,...extra){
      const tx=open.call(this,names,mode,...extra);
      if(++seen===action){
        sessionStorage.setItem('interrupted',`${seen}:${this.name}:${mode}`);
        queueMicrotask(()=>tx.abort());
      }
      return tx;
    };
    if(action==='quota'){
      const put=IDBObjectStore.prototype.put;
      IDBObjectStore.prototype.put=function(...args){
        if(this.transaction.db.name==='bookai-slots-v1'&&this.name==='outbox'){
          sessionStorage.setItem('interrupted','quota');
          throw new DOMException('저장 공간 부족','QuotaExceededError');
        }
        return put.apply(this,args);
      };
    }
  },step);
}
for(const step of [1,2,3,4,5,'quota']){
  test(`이전 중 중단 ${step}: 원본 보존과 재시작`,bounded,async t=>{
    const s=await fixture(t);
    s.legacy=true;
    s.blocked=true;
    const p=await s.open();
    await save(p,3);
    await sync(p);
    s.legacy=false;
    await interrupt(p,step);
    await p.goto(base.href);
    await p.waitForFunction(()=>sessionStorage.getItem('interrupted')&&window.BookAIReady);
    assert.equal(await p.evaluate(()=>window.BookAIReady),false,'기대값: 불완전한 저장소로 화면을 시작하지 않음');
    assert.equal(await p.evaluate(()=>typeof window.BookAIStorage),'undefined','기대값: 실패 후 이전 칸을 노출하지 않음');
    const phase=await p.evaluate(()=>sessionStorage.getItem('interrupted'));
    console.log('중단점',phase);
    await s.open(p);
    assert.equal((await snapshot(p)).count,3,'기대값: 재시작 후 원본 메모 3개');
    assert.equal(await p.evaluate(async()=>(await BookAILocalDB.pending(BookAISession.getAccountId())).length),4,'기대값: 미전송 네 항목 복구');
    await s.open(p);
    assert.equal((await snapshot(p)).records,4,'기대값: 다시 열어도 네 항목');
  });
}

test('확인 일시 중단과 오프라인 시작, 복귀 뒤 반복 이동 없음',bounded,async t=>{
  const s=await fixture(t);
  const p=await s.open();
  s.blocked=true;
  await save(p,2);
  s.unavailable=true;
  assert.equal(await p.evaluate(()=>BookAISession.refresh()),true,'기대값: 일시 장애로 로그인 유지');
  const loads=s.loads;
  await p.reload();
  await ready(p,null);
  assert.equal((await snapshot(p)).count,2,'기대값: 인증 확인 전 마지막 칸');
  await p.route('**/auth/session',route=>route.abort('internetdisconnected'));
  await p.reload();
  await ready(p,null);
  assert.equal((await snapshot(p)).count,2,'기대값: 오프라인에서도 본인 기록');
  await p.unroute('**/auth/session');
  s.unavailable=false;
  s.blocked=false;
  await p.evaluate(()=>BookAISession.refresh());
  await sync(p);
  assert.equal(s.rows[1].size,3,'기대값: 회복 후 다시 올림');
  assert.equal(s.loads,loads+2,'기대값: 명시적 새로고침 두 번뿐');
  s.who=2;
  await p.evaluate(()=>{void BookAISession.refresh()});
  await ready(p,s.accounts[2]);
  await p.evaluate(()=>BookAISession.refresh());
  await wait(400);
  assert.equal(s.loads,loads+3,'기대값: 바뀔 때 한 번만 다시 열림');
  await empty(p);
});

test('로그아웃 동시 새 메모, 미전송분 확인과 칸 정리는 한 트랜잭션',bounded,async t=>{
  const s=await fixture(t);
  const p=await s.open();
  await save(p);
  await sync(p);
  let release;
  const gate=new Promise(resolve=>{release=resolve});
  const hit=p.waitForRequest('**/auth/logout');
  await p.route('**/auth/logout',async route=>{
    await gate;
    return route.fallback();
  });
  const leaving=logout(p);
  await hit;
  await p.evaluate(()=>{
    createUserMemory({kind:'note',body:'나가는 순간 메모'});
    persistUnifiedStore();
  });
  release();
  await leaving;
  await empty(p);
  await s.open(p,1);
  await sync(p);
  const rows=[...s.rows[1].values()].map(r=>r.payload.value.body).filter(Boolean);
  assert.deepEqual(rows.sort(),['나가는 순간 메모','첫 기록0'].sort(),'기대값: 두 메모 모두 원래 계정으로 전송');
});

test('알림을 못 받은 탭도 앞 칸에 기록을 다시 쓰지 못함',bounded,async t=>{
  const s=await fixture(t);
  const p=await s.open();
  await save(p);
  await sync(p);
  const stale=await s.context.newPage();
  await stale.addInitScript(()=>{
    Object.defineProperty(window,'BroadcastChannel',{value:undefined});
    for(const name of ['storage','pageshow','visibilitychange','focus']){
      window.addEventListener(name,e=>e.stopImmediatePropagation(),true);
    }
  });
  await s.open(stale);
  await logout(p);
  const rejected=await stale.evaluate(async key=>{
    try{
      BookAIStorage.setItem(key,JSON.stringify([{id:crypto.randomUUID(),body:'늦은 사본'}]));
      await BookAILocalDB.flush();
      return false;
    }catch(_){return true;}
  },notes);
  assert.equal(rejected,true,'기대값: 오래된 세대의 트랜잭션 중단');
  await s.open(p,2);
  await empty(p);
  await s.open(p,1);
  await sync(p);
  assert.equal((await snapshot(p)).count,1,'기대값: 늦은 사본 없음');
});

test('로그아웃 응답 실패 시 아직 열린 계정 기록을 지우지 않음',bounded,async t=>{
  const s=await fixture(t);
  const p=await s.open();
  await save(p);
  s.logoutFails=true;
  await p.evaluate(()=>window.openStoryMemoryAuth());
  await p.click('#authGatePrimary');
  await p.waitForFunction(()=>document.getElementById('authGateCopy').textContent.includes('로그아웃하지 못했습니다'));
  assert.equal((await snapshot(p)).count,1,'기대값: 실패한 로그아웃은 원래 계정 유지');
});

test('쿠키가 다른 사람으로 바뀐 상태에서 이전 기록 전송 금지',bounded,async t=>{
  const s=await fixture(t);
  const p=await s.open();
  await sync(p);
  s.who=2;
  await save(p);
  await sync(p);
  assert.equal(s.rows[2].size,0,'기대값: 확인 전 새 계정에 전송 0개');
  await p.evaluate(()=>{void BookAISession.refresh()});
  await ready(p,s.accounts[2]);
  await empty(p);
  await s.open(p,1);
  await sync(p);
  assert.equal(s.rows[1].size,2,'기대값: 원래 기록은 남음');
});
