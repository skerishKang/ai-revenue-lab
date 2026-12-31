import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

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
});

test('#10631 문단 JSON을 펼친 뒤에도 맨 앞 부르는 말을 지운다',()=>{
  const raw=JSON.stringify({paragraphs:[
    {text:'독자님, 첫째 문단입니다.'},
    {text:'둘째 문단입니다.'}
  ]});
  assert.equal(normalize(raw),'첫째 문단입니다.\n\n둘째 문단입니다.');
});
