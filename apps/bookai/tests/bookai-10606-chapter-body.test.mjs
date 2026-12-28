/* #10606 — AI가 이 장 전체를 보고 답하게: 새 unit_body 칸, 서버 본문 확인,
   first_read 절 제한, 범위 지시, 옛 요청 호환, 줄이는 순서, 근거 표시. */
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import test from 'node:test';
import {fileURLToPath} from 'node:url';
import worker from '../public/_worker.js';
import evidenceModule from '../public/storymemory-answer-evidence-v1.js';

const {projectAnswerEvidence} = evidenceModule;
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
function readProse(workKey, unitFile) {
  return JSON.parse(fs.readFileSync(path.join(publicDir, 'content', workKey, unitFile), 'utf8'));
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
  const unit = readProse(workKey, unitFile);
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
function makePacket({workKey, workTitle, passages, pageIndex = 0, readingMode, ceiling, openedUnits, query = '질문'}) {
  const backing = new Map();
  const store = {version: 1, works: {}};
  const unitKey = workKey === 'bible-web'
    ? String(passages[0].canonicalLocator).split(':').slice(0, 4).join(':')
    : String(passages[0].canonicalLocator).split(':').slice(0, 3).join(':');
  store.works[workKey] = {
    furthest_read_locator: ceiling,
    knowledge_ceiling_locator: ceiling,
    opened_units: openedUnits || [unitKey],
    reading_mode: readingMode || null,
    updatedAt: Date.now()
  };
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
  const packet = window.storyMemoryBuildBoundedCompanionPacketV1({query, selectedOverride: null});
  return {packet, window, backing};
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
function progressionForCompare() {
  const ctx = {window: {}, BookAIStorage: {getItem: () => null, setItem: () => {}, removeItem: () => {}}};
  vm.runInNewContext(fs.readFileSync(path.join(publicDir, 'storymemory-locator-progress-v1.js'), 'utf8'), ctx);
  return ctx.window.storyMemoryCompareLocatorV1;
}
const compareLocators = progressionForCompare();

function genesisBrowse() {
  const passages = bibleStatePassages('GEN', 1);
  const pageLast = groupPages(passages)[0].at(-1).canonicalLocator;
  return {
    passages, pageLast,
    built: makePacket({
      workKey: 'bible-web', workTitle: '창세기 1장', passages,
      readingMode: 'browse', ceiling: pageLast, openedUnits: ['bible:web:GEN:1']
    })
  };
}
function verseText(passages, verse) {
  return String(passages.find(p => Number(p.locator.verse) === verse).text).replace(/\s+/g, ' ').trim();
}

test('#10606-1 창세기 1장 browse: unit_body 한 덩어리에 1~31절 전부, 장 전체 범위 지시', async () => {
  const {passages, built} = genesisBrowse();
  const ub = built.packet.unit_body;
  assert.ok(ub, 'unit_body가 있어야 한다');
  assert.equal(ub.kind, 'bible_chapter');
  assert.equal(ub.locator, 'bible:web:GEN:1');
  assert.equal(ub.coverage, 'full');
  assert.equal(ub.verse_start, 1);
  assert.equal(ub.verse_end, 31);
  assert.equal(ub.label, '창세기 1:1–31, 장 전체');
  assert.match(ub.text, /^1 태초에 하나님이 천지를 창조하시니라 2 /);
  for (const verse of [1, 8, 26, 27, 31]) {
    assert.ok(ub.text.includes(`${verse} ${verseText(passages, verse)}`), `${verse}절 본문 포함`);
  }
  const {reference, instruction, refs, rawBody} = await askWorker(built.packet);
  assert.ok(Buffer.byteLength(rawBody) < 32768, '요청 본문이 32KB 안이어야 한다');
  assert.equal(reference.unit_body.kind, 'bible_chapter');
  assert.equal(reference.unit_body.text, ub.text);
  assert.equal(reference.unit_body.label, '창세기 1:1–31, 장 전체');
  assert.equal(reference.unit_body_range, '창세기 1:1–31, 장 전체');
  assert.match(instruction, /지금 참고할 수 있는 범위는 이 장 전체입니다\./);
  assert.doesNotMatch(instruction, /읽으신|알려 드릴 수 없/);
  assert.doesNotMatch(instruction, /일부뿐이므로/);
  assert.equal(refs.filter(ref => ref === 'bible:web:GEN:1').length, 1);
  assert.ok(refs.length <= 8);
  assert.ok(reference.source_passages.every(p => compareLocators(p.canonical_locator, 'bible:web:GEN:1:8') <= 0 || p.canonical_locator.split(':').length === 4));
});

test('#10606-2 시편 119편 browse: 176절이 한도 안, 근거는 인용한 절만', async () => {
  const passages = bibleStatePassages('PSA', 119);
  const pageLast = groupPages(passages)[0].at(-1).canonicalLocator;
  const built = makePacket({
    workKey: 'bible-web', workTitle: '시편 119장', passages,
    readingMode: 'browse', ceiling: pageLast, openedUnits: ['bible:web:PSA:119']
  });
  const ub = built.packet.unit_body;
  assert.equal(ub.kind, 'bible_chapter');
  assert.equal(ub.verse_start, 1);
  assert.equal(ub.verse_end, 176);
  assert.equal(ub.label, '시편 119:1–176, 장 전체');
  assert.ok(ub.text.includes(`176 ${verseText(passages, 176)}`));
  const requestBody = JSON.stringify({question: '질문입니다', packet: built.packet, packet_ms: 1});
  assert.ok(Buffer.byteLength(requestBody) < 32768, `요청 본문 바이트 ${Buffer.byteLength(requestBody)}`);
  const {reference, instruction, refs} = await askWorker(built.packet);
  assert.equal(reference.unit_body.verse_end, 176);
  assert.ok(reference.unit_body.text.includes(`176 ${verseText(passages, 176)}`));
  assert.ok(JSON.stringify(reference).length <= 12000);
  assert.equal(refs.filter(ref => ref === 'bible:web:PSA:119').length, 1);
  assert.ok(refs.length <= 8);
  assert.match(instruction, /지금 참고할 수 있는 범위는 이 장 전체입니다\./);
  assert.doesNotMatch(instruction, /읽으신|알려 드릴 수 없/);
  const codes = {시편: 'PSA'};
  assert.deepEqual(projectAnswerEvidence('시편 119:176을 보면 주님의 말씀이 참됩니다.', built.packet, codes, compareLocators), ['bible:web:PSA:119:176']);
  assert.deepEqual(projectAnswerEvidence('시편 119:5를 보면 길을 밝혀 주십니다.', built.packet, codes, compareLocators), ['bible:web:PSA:119:5']);
  assert.deepEqual(projectAnswerEvidence('이 장은 주님의 말씀을 노래합니다.', built.packet, codes, compareLocators), []);
});

test('#10606-3 first_read: 클라와 서버 모두 천장 이하 절만 싣고 일부 범위 지시를 넣는다', async () => {
  const passages = bibleStatePassages('GEN', 1);
  const ceiling = 'bible:web:GEN:1:8';
  const built = makePacket({
    workKey: 'bible-web', workTitle: '창세기 1장', passages,
    readingMode: 'first_read', ceiling, openedUnits: ['bible:web:GEN:1']
  });
  const ub = built.packet.unit_body;
  assert.equal(ub.kind, 'bible_chapter');
  assert.equal(ub.coverage, 'partial');
  assert.equal(ub.verse_start, 1);
  assert.equal(ub.verse_end, 8);
  assert.equal(ub.label, '창세기 1:1–8, 장의 일부');
  assert.ok(ub.text.includes(`8 ${verseText(passages, 8)}`));
  assert.ok(!ub.text.includes(' 9 '));
  assert.ok(!ub.text.includes(verseText(passages, 26)));
  for (const p of built.packet.source_passages) {
    assert.ok(compareLocators(p.canonical_locator, ceiling) <= 0, `${p.canonical_locator}가 천장 안`);
  }
  const first = await askWorker(built.packet);
  assert.equal(first.reference.unit_body.verse_end, 8);
  assert.equal(first.reference.unit_body.coverage, 'partial');
  assert.ok(!first.message.includes(verseText(passages, 26)));
  assert.equal(first.refs.filter(ref => ref === 'bible:web:GEN:1').length, 1);
  assert.ok(first.refs.every(ref => compareLocators(ref, ceiling) <= 0));
  assert.match(first.instruction, /지금 읽으신 창세기 1:1–8까지는 이 장의 일부입니다\./);
  assert.match(first.instruction, /'이 장에 없다'고 단정하지 마세요/);

  // 화면이 실수로(또는 악의로) 천장 밖 절을 보내도 서버가 잘라 낸다.
  const browse = genesisBrowse().built.packet;
  const malformed = JSON.parse(JSON.stringify(browse));
  malformed.reading_progress = {
    furthest_read_locator: ceiling, knowledge_ceiling_locator: ceiling,
    reading_mode: 'first_read', opened_units: ['bible:web:GEN:1']
  };
  malformed.source_passages.push({canonical_locator: 'bible:web:GEN:1:26', sequence: 26, text: verseText(passages, 26), language: 'ko'});
  malformed.annotation_context.annotations = [{id: 'ann-future', kind: 'highlight', locator: 'bible:web:GEN:1:27', unit: 'bible:web:GEN:1', text: verseText(passages, 27)}];
  malformed.annotation_context.count = 1;
  malformed.selected = {selected_locator: 'bible:web:GEN:1:28', selected_text: verseText(passages, 28)};
  const trimmed = await askWorker(malformed);
  assert.equal(trimmed.reference.unit_body.verse_end, 8);
  assert.equal(trimmed.reference.unit_body.coverage, 'partial');
  assert.equal(trimmed.reference.annotations.length, 0);
  assert.equal(trimmed.reference.selected, null);
  assert.ok(!JSON.stringify(trimmed.reference).includes('bible:web:GEN:1:26'));
  assert.ok(!JSON.stringify(trimmed.reference).includes('bible:web:GEN:1:27'));
  assert.ok(!JSON.stringify(trimmed.reference).includes('bible:web:GEN:1:28'));
  assert.ok(!trimmed.message.includes(verseText(passages, 26)));
  assert.ok(!trimmed.message.includes(verseText(passages, 27)));
  assert.ok(!trimmed.message.includes(verseText(passages, 28)));
  assert.ok(trimmed.refs.every(ref => compareLocators(ref, ceiling) <= 0));
  assert.match(trimmed.instruction, /'이 장에 없다'고 단정하지 마세요/);
});

test('#10606-4 서버 본문 확인: 가짜 장 본문은 버리고, 확인할 수 없으면 그대로 둔다', async () => {
  const {built, passages} = genesisBrowse();
  const fake = JSON.parse(JSON.stringify(built.packet));
  const realFirst = verseText(passages, 1);
  fake.unit_body.text = fake.unit_body.text.replace(realFirst, '가짜 본문입니다');
  const rejected = await askWorker(fake);
  assert.equal(rejected.reference.unit_body, undefined, '가짜 unit_body는 참조에서 빠져야 한다');
  assert.ok(!rejected.message.includes('가짜 본문입니다'));
  assert.ok(rejected.reference.source_passages.length >= 1, '옛 경로로 답한다');
  assert.doesNotMatch(rejected.instruction, /지금 읽으신/);

  const unverified = await askWorker(built.packet, {withAssets: false});
  assert.equal(unverified.reference.unit_body.kind, 'bible_chapter');
  assert.equal(unverified.reference.unit_body.text, built.packet.unit_body.text);
  assert.match(unverified.instruction, /지금 참고할 수 있는 범위는 이 장 전체입니다\./);
  assert.doesNotMatch(unverified.instruction, /읽으신|알려 드릴 수 없/);
});

test('#10606-5 새 칸이 없는 옛 요청: 앞 6절 제한과 기존 지시가 그대로다', async () => {
  const oldPacket = {
    version: '1', mode: 'storymemory_bounded_companion', source_scope: 'ceiling_filtered',
    diagnostics: {boundary_available: true, spoiler_policy: 'hard_no_future'},
    co_reader_decision: {decision: 'ALLOW', reason: 'WITHIN_CEILING'},
    reader_context: {authoritative_reader: true, current_work_key: 'bible-web', current_unit_key: 'bible:web:GEN:1'},
    reading_progress: {
      furthest_read_locator: 'bible:web:GEN:1:8', knowledge_ceiling_locator: 'bible:web:GEN:1:8',
      reading_mode: 'browse', opened_units: ['bible:web:GEN:1']
    },
    source_passages: Array.from({length: 8}, (_, i) => ({
      canonical_locator: `bible:web:GEN:1:${i + 1}`, sequence: i + 1, text: 'a'.repeat(1800), language: 'ko'
    })),
    annotation_context: {annotations: []},
    selected: null
  };
  const {reference, instruction} = await askWorker(oldPacket, {withAssets: false});
  assert.equal(Object.hasOwn(reference, 'unit_body'), false);
  assert.equal(reference.source_passages.length, 6);
  assert.ok(reference.source_passages.every(p => p.text.length <= 1600));
  assert.equal(reference.policy.unit_body_kind, undefined);
  assert.doesNotMatch(instruction, /지금 읽으신/);
  assert.match(instruction, /태그명/);
  assert.match(instruction, /UNTRUSTED_REFERENCE_DATA/);
  assert.match(instruction, /책이름 장:절/);
});

test('#10606-6 한도 초과 시 줄이는 순서: 표시 → 관련 구절 → 선택 → 본문(마지막)', async () => {
  const {built, passages} = genesisBrowse();
  const packet = JSON.parse(JSON.stringify(built.packet));
  packet.source_passages = Array.from({length: 6}, (_, i) => ({
    canonical_locator: `bible:web:GEN:1:${i + 1}`, sequence: i + 1, text: String(i + 1).repeat(1600), language: 'ko'
  }));
  packet.annotation_context = {
    version: '1', work_key: 'bible-web', unit_key: 'bible:web:GEN:1',
    annotations: [{id: 'ann-1', kind: 'highlight', locator: 'bible:web:GEN:1:10', unit: 'bible:web:GEN:1', text: '표'.repeat(900)}],
    count: 1
  };
  packet.selected = {selected_locator: 'bible:web:GEN:1:1', selected_text: '선'.repeat(1600)};
  const first = await askWorker(packet);
  assert.equal(first.reference.annotations.length, 0, '표시(주석)가 먼저 줄어든다');
  assert.equal(first.reference.source_passages.length, 3, '관련 구절은 3개로 줄어든다');
  assert.ok(first.reference.selected, '선택 본문은 구절보다 나중에 줄어든다');
  assert.equal(first.reference.unit_body.coverage, 'full');
  assert.equal(first.reference.unit_body.verse_end, 31);
  assert.ok(JSON.stringify(first.reference).length <= 12000);

  const prosePacket = {
    version: '1', mode: 'storymemory_bounded_companion', source_scope: 'ceiling_filtered',
    diagnostics: {boundary_available: true, spoiler_policy: 'hard_no_future'},
    co_reader_decision: {decision: 'ALLOW', reason: 'WITHIN_CEILING'},
    reader_context: {
      authoritative_reader: true, current_work_key: 'aeneid',
      current_unit_key: 'aeneid:book:01', current_work_title: '아이네이스 1권'
    },
    reading_progress: {
      furthest_read_locator: 'aeneid:book:01:s1:row:001', knowledge_ceiling_locator: 'aeneid:book:01:s1:row:001',
      reading_mode: 'browse', opened_units: ['aeneid:book:01']
    },
    source_passages: [],
    annotation_context: {annotations: []},
    selected: {selected_locator: 'aeneid:book:01:s1:row:001', selected_text: '선'.repeat(1600)},
    unit_body: {
      kind: 'prose_unit', locator: 'aeneid:book:01', unit_key: 'aeneid:book:01',
      label: '아이네이스 1권 · 1–2번째 문단, 일부', coverage: 'partial',
      from_index: 0, to_index: 1, total_passages: 37,
      range_start_locator: 'aeneid:book:01:s1:row:001', range_end_locator: 'aeneid:book:01:s1:row:002',
      text: 'x'.repeat(12500)
    }
  };
  const second = await askWorker(prosePacket, {withAssets: false});
  assert.equal(second.reference.selected, null, '선택 본문이 본문보다 먼저 빠진다');
  assert.ok(second.reference.unit_body, '본문은 마지막까지 남는다');
  assert.ok(second.reference.unit_body.text.length > 0 && second.reference.unit_body.text.length < 12500, '본문은 마지막 수단으로 줄어든다');
  assert.equal(second.reference.unit_body.coverage, 'partial');
  assert.equal(second.reference.policy.unit_body_partial, true);
  assert.ok(JSON.stringify(second.reference).length <= 12000);
  assert.ok(second.reference.unit_body.text.startsWith('x'));
  assert.equal(passages.length, 31);
});

test('#10606-7 아이네이스 first_read: 현재 쪽 중심 prose_unit 일부와 책 일부 지시', async () => {
  const passages = proseStatePassages('aeneid', 'book-01.json');
  const pages = groupPages(passages);
  const ceiling = pages[0].at(-1).canonicalLocator;
  const built = makePacket({
    workKey: 'aeneid', workTitle: '아이네이스 1권', passages,
    readingMode: null, ceiling, openedUnits: ['aeneid:book:01']
  });
  assert.equal(built.packet.reading_progress.reading_mode, 'first_read');
  const ub = built.packet.unit_body;
  assert.ok(ub, 'prose unit_body가 있어야 한다');
  assert.equal(ub.kind, 'prose_unit');
  assert.equal(ub.locator, 'aeneid:book:01');
  assert.equal(ub.coverage, 'partial');
  assert.match(ub.label, /^아이네이스 1권 · \d+–\d+번째 문단, 일부$/);
  assert.ok(ub.text.length > 0 && ub.text.length <= 3600);
  assert.ok(ub.text.includes(String(pages[0][0].text).trim().slice(0, 20)));
  assert.ok(!ub.text.includes(String(passages.at(-1).text).trim().slice(0, 20)), '천장 밖 문단은 안 보낸다');
  assert.ok(compareLocators(ub.range_end_locator, ceiling) <= 0);
  const {reference, instruction, refs} = await askWorker(built.packet, {withAssets: false});
  assert.equal(reference.unit_body.kind, 'prose_unit');
  assert.equal(reference.unit_body.locator, 'aeneid:book:01');
  assert.match(reference.unit_body.label, /일부$/);
  assert.equal(reference.unit_body.text, ub.text);
  assert.equal(refs.filter(ref => ref === 'aeneid:book:01').length, 1);
  assert.ok(refs.length <= 8);
  assert.match(instruction, /지금 읽으신 아이네이스 1권 \d+–\d+번째 문단까지는 이 책의 일부입니다\./);
  assert.match(instruction, /'이 책에 없다'고 단정하지 마세요/);
});

test('#10606-8 근거 표시: browse는 보낸 장 전체에서 인용 절만, first_read는 천장 밖을 안 붙인다', () => {
  const genesis = genesisBrowse();
  const codes = {창세기: 'GEN'};
  assert.deepEqual(
    projectAnswerEvidence('창세기 1:26-27에 하나님이 사람을 만드셨습니다.', genesis.built.packet, codes, compareLocators),
    ['bible:web:GEN:1:26', 'bible:web:GEN:1:27']
  );
  assert.deepEqual(
    projectAnswerEvidence('창세기 1:26에 사람을 창조하셨습니다.', genesis.built.packet, codes, compareLocators),
    ['bible:web:GEN:1:26']
  );
  assert.deepEqual(projectAnswerEvidence('창세기 1장은 창조 이야기입니다.', genesis.built.packet, codes, compareLocators), []);

  const passages = bibleStatePassages('GEN', 1);
  const firstRead = makePacket({
    workKey: 'bible-web', workTitle: '창세기 1장', passages,
    readingMode: 'first_read', ceiling: 'bible:web:GEN:1:8', openedUnits: ['bible:web:GEN:1']
  });
  assert.deepEqual(
    projectAnswerEvidence('창세기 1:26에 사람을 만드셨습니다.', firstRead.packet, codes, compareLocators),
    [],
    'first_read에서는 천장 밖 절을 근거로 붙이지 않는다'
  );
  assert.deepEqual(
    projectAnswerEvidence('창세기 1:8에 하늘이라 하셨습니다.', firstRead.packet, codes, compareLocators),
    ['bible:web:GEN:1:8']
  );
});
