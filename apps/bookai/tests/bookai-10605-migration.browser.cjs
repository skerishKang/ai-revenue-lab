const {test}=require('node:test');
const assert=require('node:assert/strict');
const {fixture,save,snapshot,empty,sync,logout}=require('./slots-fixture.cjs');
const bounded={timeout:60000};

async function opened(t){
  const s=await fixture(t);
  s.legacy=true;
  s.blocked=true;
  const p=await s.open();
  assert.equal(await p.evaluate(()=>typeof BookAILocalDB.selectAccount),'undefined','기대값: 기존 판에서 생성');
  await save(p);
  // 실제 구판의 첫 저장 시 붙는 동기화 메타데이터도 전송 전에 확정한다.
  await p.evaluate(async()=>{
    ensureLocalSyncIdentities();
    await BookAILocalDB.flush();
  });
  await sync(p);
  s.legacy=false;
  return {p,s};
}
async function counts(p){
  return p.evaluate(async()=>{
    await BookAILocalDB.flush();
    const marks=__smAnnotationLayerV1.list();
    const memories=__smUserMemories;
    const works=JSON.parse(BookAIStorage.getItem('storymemory.readingProgress.v1')||'{}').works;
    const trash=BookAITrash.refreshTrashGroups(await BookAILocalDB.listRecords());
    return [memories.filter(m=>m.kind==='note').length,marks.filter(m=>m.kind==='highlight').length,
      marks.filter(m=>m.kind==='underline').length,memories.filter(m=>m.kind==='ai').length,
      Object.keys(works||{}).length,Object.keys(__smRecallState).length,trash.length];
  });
}
async function legacyKeys(p){
  return p.evaluate(()=>new Promise((resolve,reject)=>{
    const req=indexedDB.open('bookai-local-v1');
    req.onerror=()=>reject(req.error);
    req.onsuccess=()=>{
      const db=req.result;
      const tx=db.transaction(['entries','records','outbox','meta']);
      const all=['entries','records','outbox'].map(name=>tx.objectStore(name).count());
      const marks=tx.objectStore('meta').getAllKeys();
      tx.oncomplete=()=>{
        db.close();
        resolve([...all.map(q=>q.result),marks.result.some(key=>key.startsWith('deleted:'))]);
      };
    };
  }));
}

test('옛 판에서 만든 일곱 종류와 미전송분을 두 번 열고 재로그인',bounded,async t=>{
  const {p,s}=await opened(t);
  s.blocked=false;
  await sync(p);
  assert.equal(s.rows[1].size,2,'기대값: 두 항목은 먼저 전송 완료');
  s.blocked=true;
  await p.evaluate(async()=>{
    const data=[{kind:'note',body:'두 번째 메모'},{kind:'ai',body:'저장한 답'},{kind:'note',body:'휴지통 대상'}];
    const items=data.map(row=>createUserMemory({...row,context:'창세기 5장'}));
    deleteUserMemory(items.at(-1).id);
    applyRecallRating(items[0],'good');
    const marks=['highlight','underline'].map((kind,i)=>({kind,id:crypto.randomUUID(),start:0,end:2,
      text:'구절',locator:`bible:web:GEN:5:${i+1}`,color:'mint',createdAt:Date.now()}));
    __smAnnotationStoreModuleV1.save(marks);
    __smAnnotationLayerV1.reload();
    persistUnifiedStore();
    await BookAILocalDB.flush();
  });
  const before=await counts(p);
  const pending=await p.evaluate(async()=>(await BookAILocalDB.pending(BookAISession.getAccountId())).length);
  assert.ok(pending>0,'기대값: 옛 판 미전송 기록 있음');
  assert.equal(pending,5,'기대값: 먼저 보낸 두 항목 외에 다섯 항목 대기');
  assert.deepEqual(before,[2,1,1,1,1,1,1],'기대값: 옛 판 일곱 종류');
  const originals=await legacyKeys(p);
  await s.open(p);
  const moved=await counts(p);
  assert.equal(await p.evaluate(async()=>(await BookAILocalDB.pending(BookAISession.getAccountId())).length),pending,
    '기대값: 전송한 것과 아직 안 보낸 것 구분 유지');
  assert.deepEqual(moved,before,'기대값: 이전 직후 종류별 동일');
  await s.open(p);
  assert.deepEqual(await counts(p),before,'기대값: 두 번째 이전 중복 0개');
  assert.deepEqual(await legacyKeys(p),originals,'기대값: 옛 판 저장소 보존');
  await logout(p);
  await empty(p);
  s.blocked=false;
  await s.open(p,1);
  await sync(p);
  const back=await counts(p);
  assert.deepEqual(back,before,'기대값: 다시 로그인한 후에도 동일');
  assert.equal(await p.evaluate(async()=>(await BookAILocalDB.pending(BookAISession.getAccountId())).length),0,'기대값: 대기분 전송 완료');
  console.log('종류별 수',JSON.stringify({before,moved,back,pending}));
  await logout(p);
  await empty(p);
  await s.open(p,1);
  await sync(p);
  assert.deepEqual(await counts(p),before,'기대값: 정상 로그아웃 뒤에도 복습과 휴지통 복원');
});

test('동시에 열린 옛 탭의 신규·수정 항목만 반영하고 새 판에서 쓴 것은 유지',bounded,async t=>{
  const {s,p:old}=await opened(t);
  const p=await s.open();
  await p.evaluate(async()=>{
    createUserMemory({kind:'note',body:'새 판 메모'});
    await BookAILocalDB.flush();
  });
  await old.evaluate(async()=>{
    updateUserMemory(__smUserMemories[0].id,{body:'옛 탭에서 나중에 고침'});
    createUserMemory({kind:'note',body:'옛 탭 추가'});
    await BookAILocalDB.flush();
  });
  await s.open(p);
  assert.deepEqual(await p.evaluate(()=>__smUserMemories.map(m=>m.body).sort()),
    ['새 판 메모','옛 탭에서 나중에 고침','옛 탭 추가'].sort(),'기대값: 원본과 양쪽 변경 셋');
  await p.evaluate(async()=>{
    const row=__smUserMemories.find(m=>m.body==='옛 탭에서 나중에 고침');
    updateUserMemory(row.id,{body:'가장 최근 변경'});
    await BookAILocalDB.flush();
  });
  await s.open(p);
  assert.ok(await p.evaluate(()=>__smUserMemories.some(m=>m.body==='가장 최근 변경')),'기대값: 옛 판의 낡은 값 재적용 없음');
  s.legacy=true;
  await s.open(old);
  assert.equal((await snapshot(old)).count,2,'기대값: 이전 판에는 이전 판 기록만 남음');
});

test('손님 이전은 단 한 번, 다른 사람과 합쳐지지 않음',bounded,async t=>{
  const s=await fixture(t);
  s.legacy=true;
  const p=await s.open(null,0);
  await save(p,2);
  s.legacy=false;
  await s.open(p,0);
  assert.equal((await snapshot(p)).count,2,'기대값: 주인 없는 기록은 손님');
  await s.open(p,1);
  await sync(p);
  await logout(p);
  await s.open(p,0);
  await empty(p);
  await save(p,1,'새 손님');
  await s.open(p,2);
  await sync(p);
  assert.equal(s.rows[1].size,3,'기대값: 처음 로그인한 사람 기록만 3개');
  assert.equal(s.rows[2].size,2,'기대값: 다음 로그인에는 새 손님 기록만');
  assert.ok(!JSON.stringify([...s.rows[2].values()]).includes('첫 기록'),'기대값: 다른 사람의 글 0개');
});

test('탈퇴는 해당 칸과 옛 원본을 지우고 다른 계정은 보존',bounded,async t=>{
  const {s,p}=await opened(t);
  await s.open(p,2);
  await save(p,2,'둘째');
  await s.open(p,1);
  await p.evaluate(()=>BookAISync.pause());
  assert.equal(await p.evaluate(()=>BookAILocalDB.clearDeletedAccount(BookAISession.getAccountId())),true,'기대값: 삭제 커밋');
  assert.deepEqual(await legacyKeys(p),[0,0,0,true],'기대값: 옛 원본 삭제와 삭제 표시 보존');
  await s.open(p,0);
  await empty(p);
  await s.open(p,2);
  assert.equal((await snapshot(p)).count,2,'기대값: 무관한 계정은 보존');
});
