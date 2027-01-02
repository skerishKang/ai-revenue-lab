// #10601 이어 보기 기록에 새로 더한 칸(맨 위 절·절 안 위치·본문 배치)이
// 기록 동기화 모양과 백업을 지나도 그대로 남는지 확인한다. 서버와 DB는 쓰지 않는다.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const backup = require('../public/storymemory-backup-v1.js');

const PUBLIC = path.join(__dirname, '..', 'public');
const RESUME_KEY = 'storymemory.readerResume.bible%3A1cor%3A13';

function loadRecords() {
  const source = fs.readFileSync(path.join(PUBLIC, 'bookai-records.js'), 'utf8');
  const sandbox = { crypto: globalThis.crypto, TextEncoder, console };
  sandbox.window = sandbox;
  vm.createContext(sandbox);
  vm.runInContext(source, sandbox);
  return sandbox.BookAIRecords;
}

function store(seed = {}) {
  const m = new Map(Object.entries(seed));
  return {
    get length() { return m.size; },
    key(i) { return [...m.keys()][i] ?? null; },
    getItem(k) { return m.has(k) ? m.get(k) : null; },
    setItem(k, v) { m.set(k, String(v)); },
    removeItem(k) { m.delete(k); }
  };
}

const record = {
  contentId: 'bible:1cor',
  contentTitle: '성경',
  mode: 'flow',
  page: 3,
  scrollRatio: 0.8,
  canonicalLocator: 'bible:web:1CO:13:1',
  flowAnchorLocator: 'bible:web:1CO:13:4',
  flowAnchorOffset: 0.3125,
  flowLayoutHeight: 18422,
  flowLayoutWidth: 704,
  flowLayoutViewport: 812,
  flowLineHeight: 38.9,
  authoritative: true,
  updatedAt: 1767200000000
};

(async () => {
  const BookAIRecords = loadRecords();
  const rows = await BookAIRecords.records(RESUME_KEY, JSON.stringify(record));
  assert.equal(rows.length, 1, '기대값: 이어 보기 기록 하나가 동기화 모양이 된다');
  const value = rows[0].payload.value;
  for (const field of ['flowAnchorLocator', 'flowAnchorOffset', 'flowLayoutHeight', 'flowLayoutWidth', 'flowLayoutViewport', 'flowLineHeight']) {
    assert.equal(value[field], record[field], `기대값: 동기화 모양에 ${field} 가 남는다`);
  }
  assert.equal(value.scrollRatio, record.scrollRatio, '기대값: scrollRatio 는 그대로 남는다');
  assert.equal(value.canonicalLocator, record.canonicalLocator, '기대값: canonicalLocator 는 그대로 남는다');
  /* 기록 왕복(JSON 직렬화)에서도 잃지 않는다. */
  const round = JSON.parse(JSON.stringify(rows[0]));
  assert.equal(round.payload.value.flowAnchorLocator, record.flowAnchorLocator);
  assert.equal(round.payload.value.flowLayoutHeight, record.flowLayoutHeight);

  const source = store({ [RESUME_KEY]: JSON.stringify(record), 'storymemory.authBridgeState.v1': 'SECRET' });
  const snapshot = backup.snapshot(source);
  assert.equal(Object.keys(snapshot.data).includes(RESUME_KEY), true, '기대값: 백업에 이어 보기 기록이 들어간다');
  const target = store({});
  backup.restore(target, JSON.stringify(snapshot));
  const restored = JSON.parse(target.getItem(RESUME_KEY));
  for (const field of ['flowAnchorLocator', 'flowAnchorOffset', 'flowLayoutHeight', 'flowLayoutWidth', 'flowLayoutViewport', 'flowLineHeight']) {
    assert.equal(restored[field], record[field], `기대값: 백업을 되돌린 뒤에도 ${field} 가 남는다`);
  }
  assert.equal(JSON.stringify(snapshot).includes('SECRET'), false, '기대값: 비밀 값은 백업에 없다');
  console.log('PASS: #10601 새 칸이 동기화 모양과 백업을 지나도 남는다');
})();
