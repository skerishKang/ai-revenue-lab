import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const source=fs.readFileSync(new URL('../public/storymemory-b61-ui-polish-v1.js',import.meta.url),'utf8');
const body={classList:{contains:()=>false,add(){},remove(){},toggle(){}}};
const document={body,getElementById:()=>null,querySelectorAll:()=>[],addEventListener(){}};
const window={};
class MutationObserver{observe(){}}
const context={window,document,MutationObserver,addEventListener(){},innerWidth:1024};
vm.runInNewContext(source,context);
const render=window.storyMemoryRenderCompanionMarkdownV1;

test('#10659 한 문단 안의 줄바꿈은 화면에서도 줄을 나눈다',()=>{
  assert.equal(
    render('첫째 날: 빛, 낮과 밤 (창세기 1:3–5)\n둘째 날: 궁창과 하늘 (창세기 1:6–8)'),
    '<p>첫째 날: 빛, 낮과 밤 (창세기 1:3–5)<br>둘째 날: 궁창과 하늘 (창세기 1:6–8)</p>'
  );
  assert.equal(
    render('> 인용 첫 줄\n> 인용 둘째 줄'),
    '<blockquote>인용 첫 줄<br>인용 둘째 줄</blockquote>'
  );
});

test('#10659 가운뎃점 글머리 줄은 - 목록과 같은 목록으로 그린다',()=>{
  assert.equal(render('• 하나\n• 둘'),'<ul><li>하나</li><li>둘</li></ul>');
  assert.equal(render('· 하나\n· 둘'),'<ul><li>하나</li><li>둘</li></ul>');
});

test('#10659 빈 줄 문단·목록·표·제목·굵은 글씨는 지금과 같다',()=>{
  assert.equal(render('첫 문단\n\n둘째 문단'),'<p>첫 문단</p><p>둘째 문단</p>');
  assert.equal(render('- 하나\n- 둘'),'<ul><li>하나</li><li>둘</li></ul>');
  assert.equal(render('1. 하나\n2. 둘'),'<ol><li>하나</li><li>둘</li></ol>');
  assert.equal(render('| 항목 | 내용 |\n| --- | --- |\n| 하나 | 둘 |'),'<ul class="md-table-list"><li>하나: 둘</li></ul>');
  assert.equal(render('# 제목'),'<p># 제목</p>');
  assert.equal(render('**굵게**'),'<p><strong>굵게</strong></p>');
});

test('#10659 HTML 글자는 태그가 아니라 글자로만 보인다',()=>{
  const out=render('<script>alert(1)</script>\n<img src=x onerror=alert(2)>');
  assert.equal(out,'<p>&lt;script&gt;alert(1)&lt;/script&gt;<br>&lt;img src=x onerror=alert(2)&gt;</p>');
  assert.ok(!out.includes('<script>'));
  assert.ok(!out.includes('<img '));
});
