const {test}=require('node:test');
const assert=require('node:assert/strict');
const {fixture,ready,save,snapshot,empty,sync,logout,notes,progress,wait}=require('./slots-fixture.cjs');
const bounded={timeout:65000};

test('1 모두 올린 뒤 손님은 빈 화면, 재로그인하면 복원',bounded,async t=>{
  const s=await fixture(t);
  const p=await s.open();
  await save(p);
  await sync(p);
  assert.equal(s.rows[1].size,2,'기대값: 메모와 읽던 자리 전송');
  await logout(p);
  await empty(p);
  await s.open(p,1);
  await sync(p);
  assert.equal((await snapshot(p)).count,1,'기대값: 본인 메모 복원');
});

test('2 전송 실패 뒤 700개 격리, 돌아오면 전부 전송',bounded,async t=>{
  const s=await fixture(t);
  s.blocked=true;
  const p=await s.open();
  await save(p,700);
  await logout(p);
  assert.ok(s.posts.length,'기대값: 나가기 전 전송 시도');
  await empty(p);
  s.blocked=false;
  await s.open(p,1);
  await sync(p);
  assert.equal((await snapshot(p)).count,700,'기대값: 손실 0개');
  assert.equal(s.rows[1].size,701,'기대값: 기록 700개와 읽던 자리');
});

test('3 다음 계정에 메모와 읽던 자리 유입 없음',bounded,async t=>{
  const s=await fixture(t);
  const p=await s.open();
  await save(p);
  await logout(p);
  await s.open(p,2);
  await sync(p);
  assert.equal(s.rows[2].size,0,'기대값: 다음 사람에게 앞 사람 전송 0개');
  await empty(p);
  await save(p,1,'둘째 기록');
  assert.equal((await sync(p)).state,'synced','기대값: 새 계정 동기화');
  assert.equal(s.rows[2].size,2,'기대값: 본인 기록만 있음');
});

test('4 세션 만료 뒤 다른 계정, 이전 미전송분은 원주인만 조회',bounded,async t=>{
  const s=await fixture(t);
  const p=await s.open();
  s.blocked=true;
  await save(p);
  await sync(p);
  s.who=0;
  await p.evaluate(()=>BookAISession.refresh());
  s.who=2;
  s.blocked=false;
  await p.evaluate(()=>{void BookAISession.refresh()});
  await ready(p,s.accounts[2]);
  await empty(p);
  assert.equal((await sync(p)).state,'synced','기대값: 계정 충돌 없음');
  assert.equal(s.rows[2].size,0,'기대값: 다른 계정 전송 0개');
  await s.open(p,1);
  await sync(p);
  assert.equal(s.rows[1].size,2,'기대값: 원래 계정으로 전송');
});

test('5 손님 기록은 첫 로그인에만 이동',bounded,async t=>{
  const s=await fixture(t);
  const p=await s.open(null,0);
  await save(p);
  s.blocked=true;
  await s.open(p,1);
  assert.equal((await snapshot(p)).count,1,'기대값: 로그인한 사람 칸에 있음');
  const owned=await p.evaluate(async()=>{
    const rows=await BookAILocalDB.pending(BookAISession.getAccountId());
    return rows.map(row=>row.kind).sort();
  });
  assert.deepEqual(owned,['note','progress'],'기대값: 로그인한 사람 칸의 미전송 메모와 위치');
  await logout(p);
  await empty(p);
  s.blocked=false;
  await s.open(p,2);
  await sync(p);
  assert.equal(s.rows[2].size,0,'기대값: 손님 사본 없음');
});

test('6 기존 기기 원본 보존, 이전한 뒤에는 옛 값이 재등장하지 않음',bounded,async t=>{
  const s=await fixture(t);
  s.legacy=true;
  const p=await s.open();
  await save(p);
  await sync(p);
  s.legacy=false;
  await s.open(p,1);
  assert.equal((await snapshot(p)).count,1,'기대값: 이전한 기록 1개');
  await logout(p);
  const old=await p.evaluate(key=>new Promise((resolve,reject)=>{
    const request=indexedDB.open('bookai-local-v1');
    request.onerror=()=>reject(request.error);
    request.onsuccess=()=>{
      const db=request.result;
      const read=db.transaction('entries').objectStore('entries').get(key);
      read.onsuccess=()=>{db.close();resolve(JSON.parse(read.result||'[]').length)};
    };
  }),notes);
  assert.equal(old,1,'기대값: 옛 판으로 만든 원본 1개 보존');
  await s.open(p,0);
  await empty(p);
});

test('7 두 탭과 5초 지연, 이전 화면 사본 제거',bounded,async t=>{
  const s=await fixture(t);
  const p=await s.open();
  s.delay=5000;
  await save(p);
  const second=await s.open();
  assert.equal((await snapshot(second)).count,1,'기대값: 전환 전 같은 칸');
  await logout(p);
  await wait(750);
  await ready(second,null);
  await empty(second);
  assert.equal(s.rows[1].size,2,'기대값: 지연 전송 후에도 원래 계정에 보존');
});

test('8 읽기 설정은 기기에, 읽은 범위는 개인 칸에',bounded,async t=>{
  const s=await fixture(t);
  const p=await s.open();
  await save(p);
  await p.evaluate(async key=>{
    __smReaderSettingsV1.setTheme('sepia');
    BookAIStorage.setItem('storymemory.readerSettings.v1',JSON.stringify({...__smReaderSettingsV1.get(),fontSize:'lg',font:'serif',lineHeight:'loose'}));
    storyMemorySetReadingModeV1('bible-web','first_read');
    document.querySelector('[data-field="viewMode"] [data-value="flow"]').click();
    await BookAILocalDB.flush();
  },progress);
  await logout(p);
  await s.open(p,0);
  const values=await p.evaluate(key=>{
    const prefs=__smReaderSettingsV1.get();
    return [prefs.theme,prefs.fontSize,prefs.font,prefs.lineHeight,storyMemoryGetReadingModeV1('bible-web'),
      BookAIStorage.getItem('storymemory.viewDefault.v1'),BookAIStorage.getItem(key)];
  },progress);
  assert.deepEqual(values,['sepia','lg','serif','loose','first_read','flow',null],'기대값: 설정만 유지');
});
