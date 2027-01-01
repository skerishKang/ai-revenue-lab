const {test}=require('node:test');
const assert=require('node:assert/strict');
const {fixture,base}=require('./slots-fixture.cjs');

const ROUNDS=Math.max(1,Number(process.env.BOOKAI_LOCK_ROUNDS)||150);
const ACCOUNT_TIMEOUT=Math.max(60000,ROUNDS*9000+30000);
const ORDER_TRIALS=400;
const LOCK='bookai-slots-v1';

function withTimeout(promise,ms,label){
  let timer;
  return Promise.race([
    promise,
    new Promise((_,reject)=>{timer=setTimeout(()=>reject(Error(label||'timeout')),ms);}),
  ]).finally(()=>clearTimeout(timer));
}

test('계정을 바꿔 새로 열 때 멈춤 0',{timeout:ACCOUNT_TIMEOUT},async t=>{
  const s=await fixture(t);
  const page=await s.context.newPage();
  page.setDefaultTimeout(9000);
  let hangs=0;
  for(let round=0;round<ROUNDS;round++){
    const who=round%2===0?1:2;
    s.who=who;
    try{
      await withTimeout((async()=>{
        await page.goto(base.href,{waitUntil:'domcontentloaded'});
        await page.waitForFunction(id=>window.BookAISession &&
          BookAISession.getAccountId()===id && !document.getElementById('bookai-startup'),
          s.accounts[who]);
      })(),9000,'hang_timeout');
    }catch(error){
      if(!/hang_timeout/.test(error.message))throw error;
      hangs++;
      let lockCounts={held:null,pending:null};
      try{
        lockCounts=await withTimeout(page.evaluate(async()=>{
          const state=await navigator.locks?.query?.();
          return {held:state?.held?.length??null,pending:state?.pending?.length??null};
        }),2000,'query_timeout');
      }catch(_){}
      console.log('멈춤',round+1,'번째 전환: held',lockCounts.held,'pending',lockCounts.pending);
    }
  }
  console.log('계정 전환',ROUNDS,'번, 멈춤',hangs,'번');
  await page.close().catch(()=>{});
  assert.equal(hangs,0,'기대값: 계정을 바꿔 새로 열 때 멈춤 0');
});

function blankPage(context){
  return context.newPage().then(async page=>{
    await page.route('**/*',route=>route.fulfill({
      status:200,contentType:'text/html; charset=utf-8',
      body:'<!doctype html><meta charset="utf-8"><title>lock probe</title>',
    }));
    await page.goto(base.href,{waitUntil:'domcontentloaded'});
    return page;
  });
}

async function measureOrder(page,warm){
  return page.evaluate(async ({name,warm})=>{
    const pauses=count=>new Promise(resolve=>{
      if(count<=0){resolve();return;}
      const channel=new MessageChannel();
      channel.port1.onmessage=()=>{channel.port1.close();resolve();};
      channel.port2.postMessage(0);
    });
    if(warm)await navigator.locks.request(name+'-ready',()=>{});
    const order=[];
    const requests=[];
    for(let i=0;i<4;i++){
      requests.push(navigator.locks.request(name,{mode:'shared'},()=>{order.push('s'+i);}));
      if(i<3){
        const count=Math.floor(Math.random()*8);
        for(let pause=0;pause<count;pause++)await pauses(1);
      }
    }
    requests.push(navigator.locks.request(name,{mode:'exclusive'},()=>{order.push('x');}));
    await Promise.all(requests);
    return order;
  },{name:LOCK,warm});
}

async function countOrderChanges(context,warm){
  let changes=0;
  for(let trial=0;trial<ORDER_TRIALS;trial++){
    const page=await blankPage(context);
    try{
      const order=await measureOrder(page,warm);
      if(order.at(-1)!=='x')changes++;
    }finally{
      await page.close().catch(()=>{});
    }
  }
  return changes;
}

test('새 문서에서 잠금을 처음 쓸 때 다른 이름 잠금을 먼저 쓴 뒤 순서가 지켜짐',{timeout:900000},async t=>{
  const s=await fixture(t);
  const withoutWarm=await countOrderChanges(s.context,false);
  const withWarm=await countOrderChanges(s.context,true);
  console.log('잠금 순서 바뀜 — 먼저 쓴 잠금 없음:',withoutWarm,'/',ORDER_TRIALS,
    '다른 이름 잠금 먼저 쓴 뒤:',withWarm,'/',ORDER_TRIALS);
  assert.equal(withWarm,0,'기대값: 다른 이름 잠금을 먼저 쓴 뒤 순서 바뀜 0');
});
