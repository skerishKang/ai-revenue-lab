const {test}=require('node:test');
const assert=require('node:assert/strict');
const {fixture,ready}=require('./slots-fixture.cjs');

const bounded={timeout:180000};
const LOCK='bookai-slots-v1';

function withTimeout(promise,ms,label){
  let timer;
  return Promise.race([
    promise,
    new Promise((_,reject)=>{timer=setTimeout(()=>reject(Error(label||'timeout')),ms);}),
  ]).finally(()=>clearTimeout(timer));
}

test('계정을 여러 번 바꿔 열어도 멈춤 0',bounded,async t=>{
  const s=await fixture(t);
  let hangs=0;
  for(let round=0;round<30;round++){
    let page;
    try{
      page=await withTimeout(s.open(undefined,0),15000,'open_timeout');
      await withTimeout(page.evaluate(async value=>{
        const key='storymemory.userMemories.v1';
        const rows=JSON.parse(BookAIStorage.getItem(key)||'[]');
        rows.push({id:crypto.randomUUID(),kind:'note',body:'계정 바꿈 '+value,context:'창세기 1장',updatedAt:Date.now()});
        BookAIStorage.setItem(key,JSON.stringify(rows));
        await BookAILocalDB.bindAccount('sub_lock_'+value);
      },round),8000,'switch_timeout');
    }catch(error){
      if(!/timeout/.test(error.message))throw error;
      hangs++;
    }finally{
      await page?.close().catch(()=>{});
    }
  }
  assert.equal(hangs,0,'기대값: 계정 전환 반복 중 멈춤 0');
});

test('다른 이름 잠금을 먼저 쓴 뒤에도 잠금 순서가 지켜짐',bounded,async t=>{
  const s=await fixture(t);
  const page=await s.open(undefined,0);
  const result=await page.evaluate(async lock=>{
    const wait=ms=>new Promise(resolve=>setTimeout(resolve,ms));
    await navigator.locks.request(lock+'-ready',()=>{});
    let orderViolations=0,stalls=0;
    for(let i=0;i<400;i++){
      let exclusiveStarted=false,releaseShared;
      const hold=new Promise(resolve=>{releaseShared=resolve;});
      const shared=navigator.locks.request(lock,{mode:'shared'},async()=>{
        await hold;
      });
      const exclusive=navigator.locks.request(lock,{mode:'exclusive'},()=>{
        exclusiveStarted=true;
      });
      await wait(0);
      if(exclusiveStarted)orderViolations++;
      releaseShared();
      try{
        await Promise.race([
          Promise.all([shared,exclusive]),
          wait(2000).then(()=>{throw Error('lock_timeout');}),
        ]);
      }catch(error){
        stalls++;
        break;
      }
    }
    return {orderViolations,stalls};
  },LOCK);
  assert.deepEqual(result,{orderViolations:0,stalls:0},'기대값: 다른 이름 잠금 선사용 뒤 순서 위반 0, 멈춤 0');
});
