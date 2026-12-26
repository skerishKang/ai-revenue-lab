const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const {renderShell}=require('../scripts/build-shell.cjs');
const read=file=>fs.readFileSync(path.join(__dirname,'../public',file),'utf8');

test('실제 화면 파일의 받기와 실행 순서',{timeout:10000},()=>{
  const source=read('index.html');
  const emitted=new Map();
  const built=renderShell(source,read,(file,text)=>emitted.set(file,text));
  const scripts=html=>Array.from(html.matchAll(/<script\b[^>]*?\bsrc="([^"]+)"/g),match=>match[1]);
  const after=scripts(built);
  assert.deepEqual(after.map(url=>url.replace(/\.[0-9a-f]{64}(?=\.m?js$)/,'')),scripts(source),'기대값: 같은 순서');
  assert.ok(after.every((url,i)=>emitted.get(url)===read(scripts(source)[i])),'기대값: 스크립트 내용 일치');
  assert.equal(new Set(after).size,(built.match(/rel="preload" as="script"/g)||[]).length,'기대값: 파일별 먼저 받기 한 번');
  const styles=Array.from(source.matchAll(/<link[^>]+rel="stylesheet" href="([^":]+\.css)"/g),match=>match[1]);
  let pos=0;
  for(const file of styles){
    const sheet=read(file);
    pos=built.indexOf(sheet,pos);
    assert.ok(pos>=0,`기대값: ${file} 내용과 적용 순서 보존`);
    pos+=sheet.length;
  }
});

test('내용이 바뀐 파일만 다른 주소를 받음',{timeout:5000},()=>{
  const html='<title>책</title><script src="a.js"></script><script src="b.js"></script>';
  const names=change=>{
    const list=[];
    renderShell(html,f=>f==='a.js'?change:f,name=>list.push(name));
    return list;
  };
  const a=names('처음');
  const b=names('다음');
  assert.notEqual(a[0],b[0],'기대값: 변경 파일은 새 주소');
  assert.equal(a[1],b[1],'기대값: 같은 파일은 같은 주소');
});
