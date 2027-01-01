import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import worker from '../public/_worker.js';

const normalizeSource=fs.readFileSync(new URL('../public/storymemory-answer-normalize-v1.js',import.meta.url),'utf8');
const window={};
vm.runInNewContext(normalizeSource,{window});
const strip=window.storyMemoryStripLeadingThoughtSummaryV1;
const normalize=window.storyMemoryNormalizeCompanionAnswerV1;

const REAL_SUMMARY='생각 요약: 창세기 1장의 천지창조 흐름을 엿새 동안의 창조 단계에 맞춰 짧은 목록으로 정리합니다.';
const BODY='첫째 날에는 빛이 있게 하시고 낮과 밤을 나누셨습니다.\n\n둘째 날에는 하늘이 있게 하셨습니다.';

test('#10656 맨 앞 생각 요약 문단만 지우고 뒤 답은 한 글자도 바꾸지 않는다',()=>{
  for(const lead of [
    REAL_SUMMARY+'\n\n',
    '**생각 요약**\n\n',
    '**생각 요약:** 요약입니다.\n\n',
    '# 생각 요약\n\n',
    '생각 요약\n\n',
    '생각 요약： 요약입니다.\n\n'
  ]){
    const raw=lead+BODY;
    assert.equal(strip(raw),BODY,lead);
  }
});

test('#10656 빈 줄이 없거나 가운데·인용문 안이면 지우지 않는다',()=>{
  const noBlank=REAL_SUMMARY+'\n'+BODY;
  assert.equal(strip(noBlank),noBlank);
  const middle=BODY+'\n\n생각 요약: 이것은 답 가운데입니다.';
  assert.equal(strip(middle),middle);
  const quoted='"생각 요약: 인용문 안입니다."\n\n'+BODY;
  assert.equal(strip(quoted),quoted);
  const phrase='생각 요약이라는 말이 든 보통 답입니다.';
  assert.equal(strip(phrase),phrase);
});

test('#10656 생각 요약만 있으면 빈 답이 된다',()=>{
  assert.equal(strip(REAL_SUMMARY),'');
  assert.equal(strip(REAL_SUMMARY+'\n\n'),'');
  assert.equal(strip('생각 요약\n\n'),'');
});

test('#10656 문단 JSON의 첫 문단이 생각 요약이면 근거와 함께 그 문단만 뺀다',()=>{
  const raw=JSON.stringify({paragraphs:[
    {text:'생각 요약: 요약 문단입니다.',citations:[]},
    {text:'첫째 문단입니다.',citations:['창세기 1:3']},
    {text:'둘째 문단입니다.',citations:['창세기 1:5']}
  ]});
  assert.equal(normalize(raw),'첫째 문단입니다. (창세기 1:3)\n\n둘째 문단입니다. (창세기 1:5)');
  assert.equal(normalize(JSON.stringify({paragraphs:[{text:'생각 요약: 요약만 있습니다.'}]})),null);
});

const PACKET={
  version:'1',mode:'storymemory_bounded_companion',source_scope:'ceiling_filtered',
  diagnostics:{boundary_available:true,spoiler_policy:'hard_no_future'},
  co_reader_decision:{decision:'ALLOW',reason:'WITHIN_CEILING',question_class:'work'},
  reader_context:{authoritative_reader:true,current_work_key:'bible-web',current_work_title:'창세기 1장',current_unit_key:'bible:web:GEN:1'},
  reading_progress:{furthest_read_locator:'bible:web:GEN:1:2',knowledge_ceiling_locator:'bible:web:GEN:1:2',reading_mode:'browse',opened_units:['bible:web:GEN:1']},
  source_passages:[{canonical_locator:'bible:web:GEN:1:2',sequence:1,text:'땅이 혼돈하고 공허하며',language:'ko'}]
};

async function askWorker(answer,packet=PACKET){
  const originalFetch=globalThis.fetch;
  globalThis.fetch=async()=>Response.json({ok:true,answer,context_permission:{boundary_disposition:'permitted',context_filtered_count:0,context_allowed_count:1}});
  try{
    const response=await worker.fetch(new Request('https://bookai.test/api/storymemory-ai',{
      method:'POST',headers:{'content-type':'application/json',origin:'https://bookai.test'},
      body:JSON.stringify({question:'질문입니다',packet})
    }),{BOOKAI_COM2_SYNC_SECRET:'x'.repeat(48),ASSETS:{fetch:async()=>new Response('assets')}});
    return {response,payload:await response.json()};
  }finally{globalThis.fetch=originalFetch;}
}

test('#10656 워커도 맨 앞 생각 요약 문단만 지움',async()=>{
  const {payload}=await askWorker(REAL_SUMMARY+'\n\n'+BODY);
  assert.equal(payload.answer,BODY);
  const quoted='"생각 요약: 인용문입니다."\n\n'+BODY;
  assert.equal((await askWorker(quoted)).payload.answer,quoted);
});

test('#10656 워커: 생각 요약만 있으면 빈 답 실패를 탄다',async()=>{
  const {response,payload}=await askWorker(REAL_SUMMARY);
  assert.equal(response.status,502);
  assert.equal(payload.ok,false);
  assert.equal(payload.error,'ingress_invalid_response');
});

test('#10656 워커: JSON 첫 문단 생각 요약은 접기 문단을 밀지 않는다',async()=>{
  const firstRead={...PACKET,
    co_reader_decision:{decision:'ALLOW',reason:'WITHIN_CEILING',question_class:'plot'},
    reading_progress:{furthest_read_locator:'bible:web:GEN:1:2',knowledge_ceiling_locator:'bible:web:GEN:1:2',reading_mode:'first_read',opened_units:['bible:web:GEN:1']}
  };
  const answer=JSON.stringify({paragraphs:[
    {text:'생각 요약: 요약 문단입니다.',citations:[]},
    {text:'첫째 날 빛이 있었습니다.',citations:['창세기 1:3']},
    {text:'둘째 날 하늘이 있었습니다.',citations:['창세기 2:1']}
  ]});
  const {payload}=await askWorker(answer,firstRead);
  assert.ok(!String(payload.answer).includes('생각 요약'));
  assert.ok(String(payload.answer).includes('첫째 날 빛이 있었습니다.'));
  assert.equal(payload.spoiler_folds.length,1);
  assert.ok(String(payload.spoiler_folds[0].text).includes('둘째 날 하늘이 있었습니다.'));
});
