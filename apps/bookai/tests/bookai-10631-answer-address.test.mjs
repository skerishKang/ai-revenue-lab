import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import worker from '../public/_worker.js';

const source=fs.readFileSync(new URL('../public/storymemory-answer-normalize-v1.js',import.meta.url),'utf8');
const window={};
vm.runInNewContext(source,{window});
const strip=window.storyMemoryStripLeadingAddressV1;
const normalize=window.storyMemoryNormalizeCompanionAnswerV1;

test('#10631 부르는 말만 맨 앞에서 지운다',()=>{
  assert.equal(strip('독자님, 첫째 줄입니다.'),'첫째 줄입니다.');
  assert.equal(strip('독자 여러분, 안녕하세요.'),'안녕하세요.');
  assert.equal(strip('사랑하는 독자님, 답입니다.'),'답입니다.');
});

test('#10631 책 본문 인용과 다른 글은 바꾸지 않는다',()=>{
  assert.equal(strip('"독자님, 이 말은 인용입니다."'),'"독자님, 이 말은 인용입니다."');
  assert.equal(strip('태초에 하나님이 천지를 창조하시니라'),'태초에 하나님이 천지를 창조하시니라');
  assert.equal(strip('첫째 문단의 독자님, 은 그대로 둡니다.'),'첫째 문단의 독자님, 은 그대로 둡니다.');
  assert.equal(strip('여러분, 이 말은 그대로 둡니다.'),'여러분, 이 말은 그대로 둡니다.');
  assert.equal(strip('형제 여러분, 이 말도 그대로 둡니다.'),'형제 여러분, 이 말도 그대로 둡니다.');
});

test('#10631 문단 JSON을 펼친 뒤에도 맨 앞 부르는 말을 지운다',()=>{
  const raw=JSON.stringify({paragraphs:[
    {text:'독자님, 첫째 문단입니다.'},
    {text:'둘째 문단입니다.'}
  ]});
  assert.equal(normalize(raw),'첫째 문단입니다.\n\n둘째 문단입니다.');
});

const packet={version:'1',mode:'storymemory_bounded_companion',source_scope:'ceiling_filtered',
  diagnostics:{boundary_available:true,spoiler_policy:'hard_no_future'},
  co_reader_decision:{decision:'ALLOW',reason:'WITHIN_CEILING',question_class:'work'},
  reader_context:{authoritative_reader:true,current_work_key:'bible-web',current_work_title:'창세기 1장'},
  reading_progress:{furthest_read_locator:'bible:web:GEN:1:2',knowledge_ceiling_locator:'bible:web:GEN:1:2',reading_mode:'browse',opened_units:['bible:web:GEN:1']},
  source_passages:[{canonical_locator:'bible:web:GEN:1:2',sequence:1,text:'땅이 혼돈하고 공허하며',language:'ko'}]};
async function askWorker(answer){
  const originalFetch=globalThis.fetch;
  globalThis.fetch=async()=>Response.json({ok:true,answer,context_permission:{boundary_disposition:'permitted',context_filtered_count:0,context_allowed_count:1}});
  try{
    const response=await worker.fetch(new Request('https://bookai.test/api/storymemory-ai',{
      method:'POST',headers:{'content-type':'application/json',origin:'https://bookai.test'},
      body:JSON.stringify({question:'질문입니다',packet})
    }),{BOOKAI_COM2_SYNC_SECRET:'xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx'});
    return await response.json();
  }finally{globalThis.fetch=originalFetch;}
}

test('#10631 워커도 독자가 든 부르는 말만 지운다',async()=>{
  assert.equal((await askWorker('독자님, 첫째 줄입니다.')).answer,'첫째 줄입니다.');
  assert.equal((await askWorker('독자 여러분, 안녕하세요.')).answer,'안녕하세요.');
  assert.equal((await askWorker('여러분, 그대로 둡니다.')).answer,'여러분, 그대로 둡니다.');
  assert.equal((await askWorker('형제 여러분, 그대로 둡니다.')).answer,'형제 여러분, 그대로 둡니다.');
});
