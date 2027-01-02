/* #10601 — '읽은 곳까지만 답하기'를 장마다 읽은 곳으로. 장별 기록(unit_furthest),
   장별 범위로 자른 본문·구절·표시·선택, 워커의 같은 범위, 제목이 된 주인공 이름 지시. */
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import test from 'node:test';
import {fileURLToPath} from 'node:url';
import worker from '../public/_worker.js';
import backup from '../public/storymemory-backup-v1.js';

const publicDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../public');
const SECRET = 'synthetic-bookai-10606-sync-secret';
const CP = {
  boundary_disposition: 'permitted', context_filtered_count: 0, context_allowed_count: 2,
  context_candidate_count: 2, filter_reason_codes: [], policy_version: 'v1'
};

function readChapter(code, chapter) {
  const file = path.join(publicDir, 'content/bible-web', `book-${code}-chapter-${String(chapter).padStart(3, '0')}.json`);
  return JSON.parse(fs.readFileSync(file, 'utf8'));
}
function bibleStatePassages(code, chapter) {
  const unit = readChapter(code, chapter);
  return unit.passages.map((row, i) => ({
    id: row.canonical_locator,
    canonicalLocator: row.canonical_locator,
    sequence: Number(row.sequence) || i + 1,
    sourceRef: {id: row.canonical_locator},
    sourceText: row.en || '',
    text: row.ko || row.en || '',
    language: row.ko ? 'ko' : 'en',
    locator: row.locator || {},
    verseLabel: String(row.verse_label ?? row.locator?.verse ?? '')
  }));
}
function proseStatePassages(workKey, unitFile) {
  const unit = JSON.parse(fs.readFileSync(path.join(publicDir, 'content', workKey, unitFile), 'utf8'));
  return unit.passages.map((row, i) => ({
    id: row.canonical_locator,
    canonicalLocator: row.canonical_locator,
    sequence: Number(row.sequence) || i + 1,
    sourceRef: {id: row.canonical_locator},
    sourceText: row.en || '',
    text: row.ko || row.en || '',
    language: row.ko ? 'ko' : 'en',
    locator: row.locator || {},
    verseLabel: ''
  }));
}
function groupPages(passages) {
  const groups = [];
  let group = [], chars = 0;
  passages.forEach(p => {
    const n = String(p.text || '').length;
    if (group.length && (group.length >= 8 || chars + n > 1800)) {
      groups.push(group); group = []; chars = 0;
    }
    group.push(p); chars += n;
  });
  if (group.length) groups.push(group);
  return groups;
}
function storage(backing) {
  return {
    getItem: key => (backing.has(key) ? backing.get(key) : null),
    setItem: (key, value) => backing.set(key, String(value)),
    removeItem: key => backing.delete(key)
  };
}
function unitKeyOf(locator) {
  const parts = String(locator || '').split(':');
  return parts[0] === 'bible' ? parts.slice(0, 4).join(':') : parts.slice(0, 3).join(':');
}
function makePacket({workKey, workTitle, passages, pageIndex = 0, readingMode, ceiling, openedUnits, unitFurthest, visibleEnd, query = '질문'}) {
  const backing = new Map();
  const store = {version: 1, works: {}};
  const unitKey = unitKeyOf(passages[0].canonicalLocator);
  const work = {
    furthest_read_locator: ceiling,
    knowledge_ceiling_locator: ceiling,
    opened_units: openedUnits || [unitKey],
    reading_mode: readingMode || null,
    updatedAt: Date.now()
  };
  if (unitFurthest) work.unit_furthest = unitFurthest;
  store.works[workKey] = work;
  backing.set('storymemory.readingProgress.v1', JSON.stringify(store));
  const groups = groupPages(passages);
  const page = groups[pageIndex] || groups[0] || [];
  const state = {
    generation: 1, mode: 'static', content: {id: workKey, kind: workKey === 'bible-web' ? 'bible' : 'prose', title: workTitle},
    work: {work_key: workKey, title: workTitle}, unitOrdinal: 1,
    passages, pagePassages: groups, pageSourceRefs: [], remoteError: null
  };
  const fakeNodes = page.map(p => ({
    getAttribute(name) { return name === 'data-source-locator' ? p.canonicalLocator : null; },
    getBoundingClientRect() { return {top: 0, bottom: 100, height: 100, width: 100, left: 0, right: 100}; }
  }));
  const doc = {
    querySelectorAll(selector) {
      if (selector === '#readerPageBody [data-source-locator]') return fakeNodes;
      return [];
    },
    querySelector() { return null; },
    getElementById() { return null; }
  };
  const window = {
    storyMemoryIsAuthoritativeReaderMode: () => true,
    readerPageIndex: pageIndex,
    READER_PAGES: groups.map(() => ''),
    __smDynamicReaderState: state,
    __smCurrentReaderLabel: workTitle
  };
  const ctx = {
    window, document: doc, console,
    BookAIStorage: storage(backing),
    __smDynamicReaderState: state,
    __smCurrentReaderLabel: workTitle,
    readerPageIndex: pageIndex,
    READER_PAGES: groups.map(() => ''),
    setTimeout, clearTimeout, TextEncoder
  };
  vm.createContext(ctx);
  for (const file of ['storymemory-locator-progress-v1.js', 'storymemory-context-harness-v1.js', 'storymemory-bounded-companion-packet-v1.js']) {
    vm.runInContext(fs.readFileSync(path.join(publicDir, file), 'utf8'), ctx, {filename: file});
  }
  if (visibleEnd) window.storyMemoryGetReaderContextV1 = () => {
    const base = ctx.window.storyMemoryGetReaderContextV1 ? null : null;
    const real = ctx.__realReaderContext;
    return real;
  };
  const packet = window.storyMemoryBuildBoundedCompanionPacketV1({query, selectedOverride: null});
  return {packet, window, backing, ctx};
}
function assetsStub() {
  return {
    ASSETS: {
      fetch: async (request) => {
        try {
          const url = new URL(typeof request === 'string' ? request : request.url);
          const rel = decodeURIComponent(url.pathname).replace(/^\/+/, '');
          const file = path.join(publicDir, rel);
          if (!file.startsWith(publicDir)) return new Response('forbidden', {status: 403});
          return new Response(fs.readFileSync(file, 'utf8'), {status: 200, headers: {'content-type': 'application/json'}});
        } catch (_) {
          return new Response('not found', {status: 404});
        }
      }
    }
  };
}
async function askWorker(packet, {question = '질문입니다', withAssets = true} = {}) {
  let sent = null;
  const rawBody = JSON.stringify({question, packet, packet_ms: 1});
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (request) => {
    sent = JSON.parse(await request.text());
    return Response.json({ok: true, answer: '테스트 답입니다.', context_permission: CP});
  };
  try {
    const response = await worker.fetch(new Request('https://bookai.test/api/storymemory-ai', {
      method: 'POST',
      headers: {'content-type': 'application/json', origin: 'https://bookai.test'},
      body: rawBody
    }), {BOOKAI_COM2_SYNC_SECRET: SECRET, ...(withAssets ? assetsStub() : {})});
    const data = await response.json();
    assert.equal(response.status, 200, JSON.stringify(data));
    assert.ok(sent && sent.request, 'upstream request missing');
    const message = sent.request.messages[0].content;
    const match = message.match(/\[UNTRUSTED_REFERENCE_DATA\]\n([\s\S]*)\n\[\/UNTRUSTED_REFERENCE_DATA\]/);
    assert.ok(match, 'reference JSON block missing');
    const reference = JSON.parse(match[1]);
    const refs = sent.request.context_permission?.boundary?.allowed_resource_refs || [];
    return {data, sent, rawBody, reference, refs, instruction: sent.request.agent.system_instruction, message};
  } finally {
    globalThis.fetch = originalFetch;
  }
}
function progressionContext() {
  const ctx = {window: {}, BookAIStorage: {getItem: () => null, setItem: () => {}, removeItem: () => {}}};
  vm.runInNewContext(fs.readFileSync(path.join(publicDir, 'storymemory-locator-progress-v1.js'), 'utf8'), ctx);
  return ctx;
}
const compareLocators = progressionContext().window.storyMemoryCompareLocatorV1;

function genesisPassages() { return bibleStatePassages('GEN', 1); }
function verseText(passages, verse) {
  return String(passages.find(p => Number(p.locator.verse) === verse).text).replace(/\s+/g, ' ').trim();
}

/* ---- 1. 장마다 읽은 곳: 본문 범위 ---- */

test('#10601-1 고린도전서 16장까지 + 창세기 1장 9절까지 → 창세기 1장 본문은 1–9절만', () => {
  const passages = genesisPassages();
  const built = makePacket({
    workKey: 'bible-web', workTitle: '창세기 1장', passages,
    readingMode: 'first_read',
    ceiling: 'bible:web:1CO:16:24',
    openedUnits: ['bible:web:1CO:16', 'bible:web:GEN:1'],
    unitFurthest: {'bible:web:1CO:16': 'bible:web:1CO:16:24', 'bible:web:GEN:1': 'bible:web:GEN:1:9'}
  });
  const ub = built.packet.unit_body;
  assert.ok(ub, '본문이 있어야 한다');
  assert.equal(ub.verse_start, 1);
  assert.equal(ub.verse_end, 9, `기대값: 창세기 1장은 9절까지 (실제 ${ub.verse_end})`);
  assert.equal(ub.coverage, 'partial');
  assert.equal(ub.label, '창세기 1:1–9, 장의 일부');
  assert.ok(ub.text.includes(`9 ${verseText(passages, 9)}`));
  assert.ok(!ub.text.includes(`10 ${verseText(passages, 10)}`));
  assert.equal(built.packet.reading_progress.unit_read_unit, 'bible:web:GEN:1');
  assert.equal(built.packet.reading_progress.unit_read_locator, 'bible:web:GEN:1:9');

  const full = makePacket({
    workKey: 'bible-web', workTitle: '창세기 1장', passages,
    readingMode: 'first_read',
    ceiling: 'bible:web:1CO:16:24',
    openedUnits: ['bible:web:1CO:16', 'bible:web:GEN:1'],
    unitFurthest: {'bible:web:1CO:16': 'bible:web:1CO:16:24', 'bible:web:GEN:1': 'bible:web:GEN:1:31'}
  });
  assert.equal(full.packet.unit_body.verse_end, 31, '31절까지 보면 장 전체');
  assert.equal(full.packet.unit_body.coverage, 'full');
  assert.equal(full.packet.unit_body.label, '창세기 1:1–31, 장 전체');
});

test('#10601-2 장별 기록 합치기: 9절과 20절을 합치면 20절, 순서를 바꿔도 같다', () => {
  const ctx = progressionContext();
  const empty = {furthest_read_locator: 'bible:web:GEN:1:9', knowledge_ceiling_locator: 'bible:web:GEN:1:9',
    opened_units: ['bible:web:GEN:1'], reading_mode: 'first_read', updatedAt: 1};
  const a = {...empty, unit_furthest: {'bible:web:GEN:1': 'bible:web:GEN:1:9'}};
  const b = {...empty, unit_furthest: {'bible:web:GEN:1': 'bible:web:GEN:1:20'}};
  const merge = ctx.window.storyMemoryReadingProgress.mergeProgress;
  const ab = merge(a, b, false);
  const ba = merge(b, a, false);
  assert.equal(ab.unit_furthest['bible:web:GEN:1'], 'bible:web:GEN:1:20');
  assert.equal(ba.unit_furthest['bible:web:GEN:1'], 'bible:web:GEN:1:20');
  assert.equal(JSON.stringify(ab.unit_furthest), JSON.stringify(ba.unit_furthest), '순서를 바꿔도 같다');
  /* 새 칸만 달라도 합쳐진다. */
  const same = merge({...a}, {...a, unit_furthest: {'bible:web:GEN:1': 'bible:web:GEN:1:9', 'bible:web:1CO:16': 'bible:web:1CO:16:24'}}, false);
  assert.equal(same.unit_furthest['bible:web:1CO:16'], 'bible:web:1CO:16:24');
  assert.notEqual(same, a, '새 칸이 다르면 새 객체');
  /* 한 장이 더 먼 쪽이 다른 장을 덮지 않는다. */
  const two = merge(
    {...a, unit_furthest: {'bible:web:GEN:1': 'bible:web:GEN:1:9', 'bible:web:1CO:16': 'bible:web:1CO:16:3'}},
    {...a, unit_furthest: {'bible:web:1CO:16': 'bible:web:1CO:16:24'}}, false);
  assert.equal(two.unit_furthest['bible:web:GEN:1'], 'bible:web:GEN:1:9');
  assert.equal(two.unit_furthest['bible:web:1CO:16'], 'bible:web:1CO:16:24');
});

test('#10601-3 옛 기록 두 경우, 잘못된 값, 상한, 동기화와 백업', () => {
  const ctx = progressionContext();
  const win = ctx.window;
  /* 앞의 장이 furthest_read_locator 와 같은 장이면 그 자리까지. */
  const advance = win.storyMemoryAdvanceReadingProgressV1;
  const store = new Map();
  const storage = {
    getItem: k => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => store.set(k, String(v)),
    removeItem: k => store.delete(k)
  };
  win.BookAIStorage = storage;
  ctx.BookAIStorage = storage;
  advance('bible-web', 'bible:web:GEN:1:9');
  advance('bible-web', 'bible:web:GEN:1:4');
  let raw = JSON.parse(store.get('storymemory.readingProgress.v1'));
  assert.equal(raw.works['bible-web'].unit_furthest['bible:web:GEN:1'], 'bible:web:GEN:1:9', '그 장은 더 먼 쪽만 앞으로 간다');
  advance('bible-web', 'bible:web:1CO:16:24');
  raw = JSON.parse(store.get('storymemory.readingProgress.v1'));
  assert.equal(raw.works['bible-web'].unit_furthest['bible:web:GEN:1'], 'bible:web:GEN:1:9', '다른 장은 건드리지 않는다');
  assert.equal(raw.works['bible-web'].unit_furthest['bible:web:1CO:16'], 'bible:web:1CO:16:24');
  assert.equal(raw.works['bible-web'].furthest_read_locator, 'bible:web:1CO:16:24');
  assert.equal(raw.works['bible-web'].knowledge_ceiling_locator, 'bible:web:1CO:16:24');

  /* 잘못된 값은 버린다: 장과 locator 가 맞지 않는 값. */
  raw.works['bible-web'].unit_furthest['bible:web:GEN:2'] = 'bible:web:GEN:1:20';
  store.set('storymemory.readingProgress.v1', JSON.stringify(raw));
  let got = win.storyMemoryGetReadingProgressV1('bible-web');
  assert.equal(got.unit_furthest['bible:web:GEN:2'], undefined, '장과 locator 가 맞지 않으면 버린다');
  assert.equal(got.unit_furthest['bible:web:GEN:1'], 'bible:web:GEN:1:9');

  /* 상한: opened_units 와 같은 수까지. */
  const many = {};
  for (let i = 0; i < 600; i++) many[`bible:web:GEN:${i + 1}`] = `bible:web:GEN:${i + 1}:1`;
  raw.works['bible-web'].unit_furthest = many;
  store.set('storymemory.readingProgress.v1', JSON.stringify(raw));
  got = win.storyMemoryGetReadingProgressV1('bible-web');
  assert.equal(Object.keys(got.unit_furthest).length, 512, '상한은 opened_units 와 같다');

  /* 옛 기록 두 경우 */
  const oldStore = (furthest) => JSON.stringify({version: 1, works: {'bible-web': {
    furthest_read_locator: furthest, knowledge_ceiling_locator: furthest,
    opened_units: ['bible:web:1CO:16', 'bible:web:GEN:1'], reading_mode: 'first_read', updatedAt: 1
  }}});
  const passages = genesisPassages();
  /* (1) 지금 장이 furthest 가 있는 장이면 그 자리까지 */
  store.set('storymemory.readingProgress.v1', oldStore('bible:web:GEN:1:12'));
  const oldSame = makePacket({workKey: 'bible-web', workTitle: '창세기 1장', passages, readingMode: 'first_read',
    ceiling: 'bible:web:GEN:1:12', openedUnits: ['bible:web:GEN:1']});
  assert.equal(oldSame.packet.unit_body.verse_end, 12, '옛 기록: furthest 가 있는 장이면 그 자리까지');
  /* (2) 지금 장이 다른 장이면 지금 화면에 보이는 곳까지 */
  store.set('storymemory.readingProgress.v1', oldStore('bible:web:1CO:16:24'));
  const visibleEnd = 'bible:web:GEN:1:7';
  const oldOther = makePacket({workKey: 'bible-web', workTitle: '창세기 1장', passages, readingMode: 'first_read',
    ceiling: 'bible:web:1CO:16:24', openedUnits: ['bible:web:1CO:16', 'bible:web:GEN:1']});
  assert.equal(oldOther.packet.unit_body.verse_end, 8, '옛 기록: 다른 장이면 지금 화면에 보이는 곳까지');
  assert.equal(oldOther.packet.reading_progress.unit_read_locator, 'bible:web:GEN:1:8');
  assert.ok(oldOther.packet.unit_body.coverage === 'partial', '보이는 곳까지이므로 일부');

  /* 동기화와 백업을 지나도 새 칸이 남는다. */
  const source = new Map([['storymemory.readingProgress.v1', JSON.stringify({version: 1, works: {'bible-web': {
    furthest_read_locator: 'bible:web:1CO:16:24', knowledge_ceiling_locator: 'bible:web:1CO:16:24',
    opened_units: ['bible:web:GEN:1'], unit_furthest: {'bible:web:GEN:1': 'bible:web:GEN:1:9'},
    reading_mode: 'first_read', updatedAt: 7
  }}})]]);
  const snap = backup.snapshot({
    get length() { return source.size; },
    key: i => [...source.keys()][i] ?? null,
    getItem: k => (source.has(k) ? source.get(k) : null),
    setItem: (k, v) => source.set(k, String(v)),
    removeItem: k => source.delete(k)
  });
  assert.ok(JSON.stringify(snap).includes('unit_furthest'), '백업에 새 칸이 들어간다');
  const target = new Map();
  backup.restore({
    get length() { return target.size; },
    key: i => [...target.keys()][i] ?? null,
    getItem: k => (target.has(k) ? target.get(k) : null),
    setItem: (k, v) => target.set(k, String(v)),
    removeItem: k => target.delete(k)
  }, JSON.stringify(snap));
  const restored = JSON.parse(target.get('storymemory.readingProgress.v1'));
  assert.equal(restored.works['bible-web'].unit_furthest['bible:web:GEN:1'], 'bible:web:GEN:1:9');
});

/* ---- 2. 워커 ---- */

test('#10601-4 워커: 화면이 31절을 보내도 새 칸이 9절이면 9절까지', async () => {
  const passages = genesisPassages();
  const full = makePacket({
    workKey: 'bible-web', workTitle: '창세기 1장', passages,
    readingMode: 'browse', ceiling: 'bible:web:GEN:1:31', openedUnits: ['bible:web:GEN:1']
  });
  assert.equal(full.packet.unit_body.verse_end, 31);
  const packet = JSON.parse(JSON.stringify(full.packet));
  packet.reading_progress = {
    furthest_read_locator: 'bible:web:1CO:16:24', knowledge_ceiling_locator: 'bible:web:1CO:16:24',
    reading_mode: 'first_read', opened_units: ['bible:web:1CO:16', 'bible:web:GEN:1'],
    unit_furthest: {'bible:web:GEN:1': 'bible:web:GEN:1:9', 'bible:web:1CO:16': 'bible:web:1CO:16:24'},
    unit_read_unit: 'bible:web:GEN:1', unit_read_locator: 'bible:web:GEN:1:9'
  };
  const cut = await askWorker(packet);
  assert.equal(cut.reference.unit_body.verse_start, 1);
  assert.equal(cut.reference.unit_body.verse_end, 9, `기대값: 워커도 9절까지 (실제 ${cut.reference.unit_body.verse_end})`);
  assert.equal(cut.reference.unit_body.coverage, 'partial');
  assert.ok(!cut.message.includes(verseText(passages, 26)));
  assert.match(cut.instruction, /창세기 1:1–9/);

  /* 새 칸이 없는 요청은 지금과 같은 결과 */
  const noNewField = JSON.parse(JSON.stringify(full.packet));
  noNewField.reading_progress = {
    furthest_read_locator: 'bible:web:GEN:1:31', knowledge_ceiling_locator: 'bible:web:GEN:1:31',
    reading_mode: 'browse', opened_units: ['bible:web:GEN:1']
  };
  const same = await askWorker(noNewField);
  assert.equal(same.reference.unit_body.verse_end, 31, '새 칸이 없으면 지금과 같다');
  assert.equal(same.reference.unit_body.coverage, 'full');

  /* 다른 장의 새 칸이면 본문을 쓰지 않는다 */
  const otherUnit = JSON.parse(JSON.stringify(packet));
  otherUnit.reading_progress.unit_read_unit = 'bible:web:1CO:16';
  otherUnit.reading_progress.unit_read_locator = 'bible:web:1CO:16:24';
  delete otherUnit.reading_progress.unit_furthest['bible:web:GEN:1'];
  const blocked = await askWorker(otherUnit);
  assert.equal(blocked.reference.unit_body, undefined, '다른 장의 새 칸이면 본문 없음');
  assert.ok(!blocked.message.includes(verseText(passages, 20)), '본문을 쓰지 않으므로 먼 절도 없다');
});

/* ---- 3. 제목이 된 주인공 이름 지시 ---- */

function prosePacket(workKey, title, file, readingMode) {
  const passages = proseStatePassages(workKey, file);
  return makePacket({
    workKey, workTitle: title, passages,
    readingMode, ceiling: passages[Math.min(3, passages.length - 1)].canonicalLocator,
    openedUnits: [unitKeyOf(passages[0].canonicalLocator)]
  });
}

test('#10601-5 지시문: 두 책의 이름 문장, 다른 책과 성경에는 없음', async () => {
  const aeneidFile = fs.readdirSync(path.join(publicDir, 'content', 'aeneid'))[0];
  const odysseyFile = fs.readdirSync(path.join(publicDir, 'content', 'odyssey'))[0];
  const cases = [
    {workKey: 'aeneid', title: '아이네이스 1권', file: aeneidFile, hero: '아이네이아스', other: '오디세우스'},
    {workKey: 'odyssey', title: '오디세이아 1권', file: odysseyFile, hero: '오디세우스', other: '아이네이아스'}
  ];
  for (const item of cases) {
    for (const mode of ['first_read', 'browse']) {
      const built = prosePacket(item.workKey, item.title, item.file, mode);
      const out = await askWorker(built.packet);
      assert.match(out.instruction, new RegExp(item.hero), `${item.title} ${mode}: 주인공 이름 문장`);
      assert.ok(!out.instruction.includes(item.other), `${item.title} ${mode}: 다른 책 이름 없음`);
      if (mode === 'first_read') {
        assert.match(out.instruction, /책 제목이 된 인물의 이름은 스포일러가 아닙니다/, `${item.title} first_read: 예외 문장`);
      }
    }
    const browse = prosePacket(item.workKey, item.title, item.file, 'browse');
    const out = await askWorker(browse.packet);
    assert.match(out.instruction, /스포일러가 될 수 있다는 말로 이름을 피하거나 답을 줄이지 마세요/, `${item.title} browse: 줄이지 말라는 문장`);
  }
  /* 다른 책과 성경에는 들어가지 않는다 */
  const other = prosePacket('paradise-lost', '실낙원 1권', fs.readdirSync(path.join(publicDir, 'content', 'paradise-lost'))[0], 'first_read');
  for (const mode of ['first_read', 'browse']) {
    const passages = proseStatePassages('paradise-lost', fs.readdirSync(path.join(publicDir, 'content', 'paradise-lost'))[0]);
    const built = makePacket({workKey: 'paradise-lost', workTitle: '실낙원 1권', passages, readingMode: mode,
      ceiling: passages[Math.min(3, passages.length - 1)].canonicalLocator, openedUnits: [unitKeyOf(passages[0].canonicalLocator)]});
    const out = await askWorker(built.packet);
    assert.ok(!out.instruction.includes('아이네이아스'), `실낙원 ${mode}: 이름 문장 없음`);
    assert.ok(!out.instruction.includes('오디세우스'), `실낙원 ${mode}: 이름 문장 없음`);
    assert.ok(!out.instruction.includes('책 제목이 된 인물'), `실낙원 ${mode}: 예외 문장 없음`);
  }
  for (const mode of ['first_read', 'browse']) {
    const passages = genesisPassages();
    const built = makePacket({workKey: 'bible-web', workTitle: '창세기 1장', passages, readingMode: mode,
      ceiling: 'bible:web:GEN:1:31', openedUnits: ['bible:web:GEN:1']});
    const out = await askWorker(built.packet);
    assert.ok(!out.instruction.includes('아이네이아스'), `성경 ${mode}: 이름 문장 없음`);
    assert.ok(!out.instruction.includes('책 제목이 된 인물'), `성경 ${mode}: 예외 문장 없음`);
  }
  assert.ok(other.packet, '다른 책 패킷도 만들어진다');
});
