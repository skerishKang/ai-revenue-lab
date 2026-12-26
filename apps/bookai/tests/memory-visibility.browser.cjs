const {chromium}=require('playwright');const assert=require('node:assert/strict');
(async()=>{const b=await chromium.launch({headless:true,executablePath:process.env.B61_CHROME_PATH});try{
for(const width of [390,1440]){
const p=await b.newPage({viewport:{width,height:844}});
await p.goto(process.env.B61_BASE_URL||'http://127.0.0.1:18780/',{waitUntil:'load'});
await p.waitForFunction(()=>window.BookAIReady&&typeof __smV319RefreshMemoryRail==='function');
await p.evaluate(()=>window.BookAIReady);
await p.evaluate(()=>{
  setReaderContext({kind:'bible',book:'성경',volume:'사도행전',chapter:9,chapterCount:28});
  showScreen('reader');
});
await p.waitForSelector('#readerPageBody [data-source-locator*="ACT:9:"]');
await p.waitForFunction(()=>storyMemoryIsAuthoritativeReaderMode());
const out=await p.evaluate(()=>{
 __smCurrentReaderLabel='사도행전 9장';
 READER_PAGES=['<p>첫 페이지</p>','<p>바울</p>'];
 readerPageIndex=0;
 const key='storymemory.pinnedEntities.v1';
 function snapshot(){
   __smV319RefreshMemoryRail();
   const el=document.querySelector('.system-memory[data-memory-key="바울"]');
   return {state:__smV319MemoryDistance('바울').state,count:document.querySelectorAll('.system-memory[data-memory-key="바울"]').length,
     display:el?.style.display,pinned:el?.dataset.memoryPinned};
 }
 BookAIStorage.removeItem(key);
 const future=snapshot();
 BookAIStorage.setItem(key,JSON.stringify(['바울']));
 const pinned=snapshot();
 BookAIStorage.removeItem(key);
 readerPageIndex=1;
 const seen=snapshot();
 __smCurrentReaderLabel='창세기 1장';
 READER_PAGES=['<p>태초</p>'];
 readerPageIndex=0;
 const other=snapshot();
 return {future,pinned,seen,other};
});
// 장별 목록은 갱신할 때마다 교체되며 읽기 전과 다른 책의 카드는 아예 만들지 않는다.
assert.equal(out.future.state,'future','기대값: 읽기 전');
assert.equal(out.future.count,0,'기대값: 읽기 전 노출 0개');
assert.deepEqual(out.pinned,{state:'future',count:1,display:'',pinned:'true'},'기대값: 직접 고정한 카드만 표시');
assert.deepEqual(out.seen,{state:'seen',count:1,display:'',pinned:'false'},'기대값: 읽은 카드는 1개');
assert.equal(out.other.state,'unknown','기대값: 다른 책에서는 미확인');
assert.equal(out.other.count,0,'기대값: 다른 책 노출 0개');
await p.close()}
console.log('PASS: unread, pinned, read and unrelated states at 390/1440');
}finally{await b.close()}})().catch(e=>{console.error(e);process.exitCode=1});
