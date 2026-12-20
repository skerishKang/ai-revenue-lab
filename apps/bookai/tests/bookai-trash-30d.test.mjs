// 북AI 30일 휴지통 순수 계약 시험: purged 표식은 원문 없이 삭제를 적용하고,
// 휴지통 훅과 백업 복원 위임이 실제 소스에 연결돼 있는지 확인한다.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const recordsSrc = readFileSync(new URL('../public/bookai-records.js', import.meta.url), 'utf8');
const indexSrc = readFileSync(new URL('../public/index.html', import.meta.url), 'utf8');
const annUiSrc = readFileSync(new URL('../public/storymemory-annotation-ui-v1.js', import.meta.url), 'utf8');
const trashSrc = readFileSync(new URL('../public/bookai-trash-30d.js', import.meta.url), 'utf8');
const serverSrc = readFileSync(new URL('../../padiem-chat/app/bookai_records.py', import.meta.url), 'utf8');
const purgeSrc = readFileSync(new URL('../../padiem-chat/app/expired_purge.py', import.meta.url), 'utf8');

function loadRecords() {
  const window = { crypto: globalThis.crypto };
  vm.runInNewContext(recordsSrc, { window, crypto: globalThis.crypto, TextEncoder, Uint8Array, JSON, Date, Promise });
  return window.BookAIRecords;
}

const KEY = 'storymemory.userMemories.v1';
const META = { key: KEY, mode: 'array', slot: 'mem-1' };

test('완전히 지우기 purged 표식은 유효하고 원문 없이 배열에서 항목을 제거한다', () => {
  const R = loadRecords();
  const base = '[]';
  const active = { record_id: 'r1', book_id: 'bible-web', locator: 'bible:web:1CO:3:1', kind: 'note', updated_at: 10, deleted: false, payload: { _bookai: META, value: { id: 'mem-1', body: '원문' } } };
  const purged = { ...active, updated_at: 20, deleted: true, payload: { _bookai: META, purged: true } };
  assert.equal(R.valid(active), true);
  assert.equal(R.valid(purged), true);
  assert.equal(R.isPurgedRecord(purged), true);
  const entries = new Map([[KEY, base]]);
  R.apply(active, entries);
  assert.match(entries.get(KEY), /원문/);
  R.apply(purged, entries);
  assert.equal(entries.get(KEY), '[]');
  assert.equal(R.valid({ ...purged, deleted: false }), false, 'purged 표식은 deleted:true여야 한다');
});

test('삭제 훅·휴지통 UI·확인창·백업 복원 위임이 연결돼 있다', () => {
  assert.match(indexSrc, /bookai-trash-30d\.css/);
  assert.match(indexSrc, /bookai-trash-30d\.js/);
  assert.match(indexSrc, /window\.BookAITrash\?\.memoTrashed\(existing\)/);
  assert.match(indexSrc, /window\.BookAITrash\?\.legacyAnnotationTrashed\(existing\)/);
  assert.match(indexSrc, /BookAITrash\.openBackupRestore\(text\)/);
  assert.match(annUiSrc, /BookAITrash\.annotationTrashed\(it\)/);
  assert.match(annUiSrc, /BookAITrash\.bookmarkTrashed\(ex,memorySnapshot\)/);
  assert.match(trashSrc, /휴지통으로 옮겼어요/);
  assert.match(trashSrc, /복원 되돌리기/);
  assert.match(trashSrc, /완전히 지우기/);
  assert.match(trashSrc, /휴지통 비우기/);
  assert.match(trashSrc, /모든 기기의 기록이 바뀝니다/);
  assert.doesNotMatch(trashSrc, new RegExp('!' + 'important'));
});

test('컴2 정기 비우기는 30일 지난 deleted=1 행만 실제 DELETE 한다', () => {
  assert.match(serverSrc, /async def purge_expired_bookai_records\(/);
  assert.match(serverSrc, /DELETE FROM bookai_records WHERE rowid IN \(/);
  assert.match(serverSrc, /deleted = 1 AND updated_at < \?/);
  assert.match(purgeSrc, /purge_expired_bookai_records/);
  assert.match(purgeSrc, /deleted_bookai_records/);
});
