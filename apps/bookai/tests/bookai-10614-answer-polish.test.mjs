/* #10614 — AI 답 다듬기: 읽는 사람 쪽 지시문, first_read 이름 제한, 다른 책 넓은 범위,
   짧은 첫 답·자세히 이어 묻기, 표 목록 렌더링과 HTML 안전. */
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
const SECRET = 'synthetic-bookai-10614-sync-secret';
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
function makePacket({workKey, workTitle, passages, pageIndex = 0, readingMode, ceiling, openedUnits, query = '질문', annotations = [], selectedOverride = null}) {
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
  if (annotations.length) backing.set('storymemory.annotations.v1', JSON.stringify({version: 1, items: annotations}));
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
  const packet = window.storyMemoryBuildBoundedCompanionPacketV1({query, selectedOverride});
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

function aeneidPacket(readingMode) {
  const passages = proseStatePassages('aeneid', 'book-01.json');
  const pages = groupPages(passages);
  const ceiling = pages[0].at(-1).canonicalLocator;
  const built = makePacket({
    workKey: 'aeneid', workTitle: '아이네이스 1권', passages,
    readingMode, ceiling, openedUnits: ['aeneid:book:01']
  });
  return {passages, pages, ceiling, built};
}
function loadRenderer() {
  const body = {classList: {contains: () => false, add() {}, remove() {}, toggle() {}}};
  const document = {
    body, getElementById: () => null, querySelectorAll: () => [], addEventListener() {}
  };
  const window = {};
  class MutationObserver { observe() {} }
  const context = {window, document, MutationObserver, addEventListener() {}, innerWidth: 1024};
  vm.runInNewContext(fs.readFileSync(path.join(publicDir, 'storymemory-b61-ui-polish-v1.js'), 'utf8'), context);
  return window.storyMemoryRenderCompanionMarkdownV1;
}

test('#10614-1 지시문: 읽는 사람 쪽 표현, 표 대신 목록, 400자·자세히, first_read와 browse 차이', async () => {
  const passages = bibleStatePassages('GEN', 1);
  const pageLast = groupPages(passages)[0].at(-1).canonicalLocator;
  const bibleBrowse = makePacket({
    workKey: 'bible-web', workTitle: '창세기 1장', passages,
    readingMode: 'browse', ceiling: pageLast, openedUnits: ['bible:web:GEN:1']
  }).packet;
  const firstRead = makePacket({
    workKey: 'bible-web', workTitle: '창세기 1장', passages,
    readingMode: 'first_read', ceiling: 'bible:web:GEN:1:8', openedUnits: ['bible:web:GEN:1']
  }).packet;
  const browse = await askWorker(bibleBrowse);
  const first = await askWorker(firstRead, {withAssets: false});
  for (const [name, out] of [['browse', browse], ['first_read', first]]) {
    assert.doesNotMatch(out.instruction, /이번에 보낸|보내드린|보내주신/, `${name} 지시문에 옛 전달 표현이 없다`);
    assert.match(out.instruction, /답에 '전달받은 본문', '본문 데이터', '참고 본문' 같은 안쪽 말은 쓰지 마세요/, `${name} 안쪽 말 금지 지시`);
    assert.match(out.instruction, /표는 쓰지 마세요/, `${name} 표 대신 목록`);
    assert.match(out.instruction, /목록 줄로 쓰세요/, `${name} 목록 줄 안내`);
    assert.match(out.instruction, /400자 안팎/, `${name} 첫 답 400자 안팎`);
    assert.match(out.instruction, /자세히 알려 주세요/, `${name} 자세히 이어 묻기`);
    assert.match(out.instruction, /그때 길게 답하세요/, `${name} 길게 답하기`);
    assert.match(out.instruction, /다른 책의 인물·서술 용어도 한글로/, `${name} 다른 책 한국어만`);
    assert.match(out.instruction, /영어 낱말을 그대로 쓰지 마세요/, `${name} 영어 낱말 금지`);
  }
  assert.match(browse.instruction, /지금 참고할 수 있는 범위는 이 장 전체입니다\./);
  assert.match(browse.instruction, /'이 장에 없다'고 단정하지 마세요/);
  assert.match(browse.instruction, /문단 번호는 답에 쓰지 마세요/);
  assert.match(browse.instruction, /이 범위에 없는 내용은 널리 알려진 배경 지식으로 답하고, 확실하지 않으면 확실하지 않다고 말하세요/);
  assert.doesNotMatch(browse.instruction, /읽으신|알려 드릴 수 없|더 읽으신 뒤에/);
  assert.match(browse.instruction, /널리 알려진 인물 이름은 배경 지식으로 말해도 됩니다/);
  assert.doesNotMatch(browse.instruction, /아직 읽지 않은 곳에 나오는 인물·사건 이름을 꺼내지 마세요/);
  assert.ok(!/사전 학습 지식/.test(browse.instruction), 'browse 지시문에는 사전 학습 지식 금지 문구가 없다');
  assert.match(first.instruction, /지금 읽으신 창세기 1:1–8까지는 이 장의 일부입니다\./);
  assert.match(first.instruction, /'이 장에 없다'고 단정하지 마세요/);
  assert.match(first.instruction, /아직 읽지 않으신 범위의 내용은 알려 드릴 수 없다고 안내하세요/);
  assert.match(first.instruction, /아직 읽지 않은 곳에 나오는 인물·사건 이름을 꺼내지 마세요/);
  assert.match(first.instruction, /여기까지는 사람이 나오지 않습니다\. 이어서 읽어 보세요\./);
  assert.doesNotMatch(first.instruction, /널리 알려진 인물 이름은 배경 지식으로 말해도 됩니다/);
  assert.notEqual(browse.instruction, first.instruction, '두 읽기 방식의 지시가 다르다');
});

test('#10614-2 다른 책 browse: 12,000 한도 안에서 3,600보다 넓게, first_read는 지금처럼 읽은 곳까지만', async () => {
  const browse = aeneidPacket('browse');
  const ub = browse.built.packet.unit_body;
  assert.ok(ub, 'browse prose unit_body가 있어야 한다');
  assert.equal(ub.kind, 'prose_unit');
  assert.ok(ub.text.length > 3600, `browse 본문이 3600보다 넓어야 한다 (${ub.text.length})`);
  assert.ok(ub.text.includes(String(browse.passages[0].text).trim().slice(0, 30)), '현재 쪽 첫 문단 포함');
  assert.ok(ub.text.includes(String(browse.passages[5].text).trim().slice(0, 30)), '현재 쪽 뒤쪽 문단까지 넓게 포함');
  assert.ok(ub.text.includes(String(browse.passages[8].text).trim().slice(0, 30)), '여러 문단 더 포함');
  const browseOut = await askWorker(browse.built.packet, {withAssets: false});
  assert.equal(browseOut.reference.unit_body.text, ub.text);
  assert.ok(JSON.stringify(browseOut.reference).length <= 12000, `참고 JSON 12,000자 안 (${JSON.stringify(browseOut.reference).length})`);
  assert.match(browseOut.instruction, /지금 참고할 수 있는 범위는 이 책의 일부입니다\./);
  assert.match(browseOut.instruction, /'이 책에 없다'고 단정하지 마세요/);
  assert.doesNotMatch(browseOut.instruction, /읽으신|알려 드릴 수 없|더 읽으신 뒤에/);

  const first = aeneidPacket('first_read');
  const firstUb = first.built.packet.unit_body;
  assert.ok(firstUb, 'first_read prose unit_body가 있어야 한다');
  assert.ok(firstUb.text.length > 0 && firstUb.text.length <= 3600, `first_read는 3600자 이하 (${firstUb.text.length})`);
  assert.equal(firstUb.coverage, 'partial');
  assert.ok(compareLocators(firstUb.range_end_locator, first.ceiling) <= 0, 'first_read는 천장 이하만');
  assert.ok(!firstUb.text.includes(String(first.passages.at(-1).text).trim().slice(0, 30)), '천장 밖 문단 미포함');
  const firstOut = await askWorker(first.built.packet, {withAssets: false});
  assert.equal(firstOut.reference.unit_body.text, firstUb.text);
  assert.ok(JSON.stringify(firstOut.reference).length <= 12000);
  assert.match(firstOut.instruction, /지금 읽으신 아이네이스 1권 \d+–\d+번째 문단까지는 이 책의 일부입니다\./);
});

test('#10614-3 다른 책 browse: 고른 구절·표시가 밀려나지 않고 한도 안에 함께 실린다', async () => {
  const passages = proseStatePassages('aeneid', 'book-01.json');
  const pages = groupPages(passages);
  const ceiling = pages[0].at(-1).canonicalLocator;
  const selectedLoc = passages[0].canonicalLocator;
  const annLoc = passages[1].canonicalLocator;
  const built = makePacket({
    workKey: 'aeneid', workTitle: '아이네이스 1권', passages,
    readingMode: 'browse', ceiling, openedUnits: ['aeneid:book:01'],
    annotations: [{id: 'ann-1', kind: 'highlight', locator: annLoc, unit: 'aeneid:book:01', text: String(passages[1].text).slice(0, 500)}],
    selectedOverride: {locator: selectedLoc, text: String(passages[0].text).slice(0, 500)}
  });
  const packet = built.packet;
  assert.ok(packet.selected, '클라 packet에 고른 구절');
  assert.ok(packet.unit_body && packet.unit_body.text.length > 3600, '넓은 본문');
  assert.ok(packet.annotation_context.annotations.length >= 1, '클라 packet에 표시');
  const out = await askWorker(packet, {withAssets: false});
  assert.ok(out.reference.selected, '서버 참고에 고른 구절이 남는다');
  assert.equal(out.reference.selected.locator, selectedLoc);
  assert.ok(out.reference.annotations.length >= 1, '서버 참고에 표시가 남는다');
  assert.equal(out.reference.annotations[0].locator, annLoc);
  assert.ok(out.reference.unit_body.text.length > 3600, '본문도 넓게 남는다');
  assert.ok(JSON.stringify(out.reference).length <= 12000, `참고 JSON 12,000자 안 (${JSON.stringify(out.reference).length})`);
  assert.ok(out.refs.length <= 8, 'refs 8개 이하');
});

test('#10614-4 옛 요청 호환과 first_read 천장 제한 유지', async () => {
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
  const old = await askWorker(oldPacket, {withAssets: false});
  assert.equal(Object.hasOwn(old.reference, 'unit_body'), false);
  assert.equal(old.reference.source_passages.length, 6);
  assert.doesNotMatch(old.instruction, /지금 읽으신/);
  assert.match(old.instruction, /태그명/);
  assert.match(old.instruction, /UNTRUSTED_REFERENCE_DATA/);

  const passages = proseStatePassages('aeneid', 'book-01.json');
  const pages = groupPages(passages);
  const ceiling = pages[0].at(-1).canonicalLocator;
  const first = aeneidPacket('first_read').built.packet;
  const malformed = JSON.parse(JSON.stringify(first));
  malformed.unit_body.range_end_locator = passages.at(-1).canonicalLocator;
  const out = await askWorker(malformed, {withAssets: false});
  assert.equal(out.reference.unit_body, undefined, 'first_read 천장 밖 prose unit_body는 버린다');
  assert.ok(out.refs.every(ref => compareLocators(ref, ceiling) <= 0), 'refs는 천장 이하');

  const genesis = bibleStatePassages('GEN', 1);
  const codes = {창세기: 'GEN'};
  const firstBible = makePacket({
    workKey: 'bible-web', workTitle: '창세기 1장', passages: genesis,
    readingMode: 'first_read', ceiling: 'bible:web:GEN:1:8', openedUnits: ['bible:web:GEN:1']
  }).packet;
  assert.deepEqual(projectAnswerEvidence('창세기 1:26에 사람을 만드셨습니다.', firstBible, codes, compareLocators), []);
  assert.deepEqual(projectAnswerEvidence('창세기 1:8에 하늘이라 하셨습니다.', firstBible, codes, compareLocators), ['bible:web:GEN:1:8']);
});

test('#10614b-1 browse 범위 안내: 읽으신·거절 표현 없이 배경 지식과 문단 번호 금지', async () => {
  const passages = bibleStatePassages('GEN', 1);
  const pageLast = groupPages(passages)[0].at(-1).canonicalLocator;
  const browse = await askWorker(makePacket({
    workKey: 'bible-web', workTitle: '창세기 1장', passages,
    readingMode: 'browse', ceiling: pageLast, openedUnits: ['bible:web:GEN:1']
  }).packet);
  const first = await askWorker(makePacket({
    workKey: 'bible-web', workTitle: '창세기 1장', passages,
    readingMode: 'first_read', ceiling: 'bible:web:GEN:1:8', openedUnits: ['bible:web:GEN:1']
  }).packet, {withAssets: false});
  const browseNote = browse.instruction;
  assert.match(browseNote, /지금 참고할 수 있는 범위는 이 장 전체입니다\./);
  assert.match(browseNote, /'이 장에 없다'고 단정하지 마세요/);
  assert.match(browseNote, /문단 번호는 답에 쓰지 마세요/);
  assert.match(browseNote, /이 범위에 없는 내용은 널리 알려진 배경 지식으로 답하고, 확실하지 않으면 확실하지 않다고 말하세요/);
  assert.doesNotMatch(browseNote, /읽으신|알려 드릴 수 없|더 읽으신 뒤에/);
  assert.match(first.instruction, /지금 읽으신 창세기 1:1–8까지는 이 장의 일부입니다\. 지금 읽으신 범위 밖의 내용을 두고 '이 장에 없다'고 단정하지 마세요\. 아직 읽지 않으신 범위의 내용은 알려 드릴 수 없다고 안내하세요\./);
  assert.notEqual(browse.instruction, first.instruction);
});

test('#10614b-2 안쪽 말 금지: 전달받은 본문·본문 데이터·참고 본문을 답에 쓰지 않게 지시한다', async () => {
  const passages = bibleStatePassages('GEN', 1);
  const pageLast = groupPages(passages)[0].at(-1).canonicalLocator;
  for (const readingMode of ['browse', 'first_read']) {
    const out = await askWorker(makePacket({
      workKey: 'bible-web', workTitle: '창세기 1장', passages,
      readingMode, ceiling: readingMode === 'first_read' ? 'bible:web:GEN:1:8' : pageLast,
      openedUnits: ['bible:web:GEN:1']
    }).packet, {withAssets: false});
    assert.match(out.instruction, /답에 '전달받은 본문', '본문 데이터', '참고 본문' 같은 안쪽 말은 쓰지 마세요/);
  }
});

test('#10614b-3 502: error 칸에 오류 이름, 서버 로그는 오류 이름과 경과 시간만 남긴다', async () => {
  const passages = bibleStatePassages('GEN', 1);
  const pageLast = groupPages(passages)[0].at(-1).canonicalLocator;
  const packet = makePacket({
    workKey: 'bible-web', workTitle: '창세기 1장', passages,
    readingMode: 'browse', ceiling: pageLast, openedUnits: ['bible:web:GEN:1']
  }).packet;
  const question = '질문표식-10614b-비밀';
  const warnings = [];
  const origWarn = console.warn, origFetch = globalThis.fetch;
  console.warn = (...args) => warnings.push(args.map(String).join(' '));
  try {
    globalThis.fetch = async () => Response.json({ok: false, error: {code: 'temporary_upstream_error', retryable: true}}, {status: 502});
    const response = await worker.fetch(new Request('https://bookai.test/api/storymemory-ai', {
      method: 'POST', headers: {'content-type': 'application/json', origin: 'https://bookai.test'},
      body: JSON.stringify({question, packet, packet_ms: 1})
    }), {...assetsStub(), BOOKAI_COM2_SYNC_SECRET: SECRET});
    const data = await response.json();
    assert.equal(response.status, 502);
    assert.equal(data.ok, false);
    assert.equal(data.error, 'temporary_upstream_error');
    const line = warnings.find(x => x.startsWith('bookai_ai_failed '));
    assert.ok(line, '502 서버 로그가 있어야 한다');
    assert.match(line, /^bookai_ai_failed error=temporary_upstream_error elapsed_ms=\d+$/);
    assert.ok(!line.includes(question) && !line.includes('테스트 답') && !line.includes(passages[0].text.slice(0, 12)), '질문·답·본문 글은 로그에 없다');

    warnings.length = 0;
    globalThis.fetch = async () => { throw new Error('질문표식-네트워크-비밀'); };
    const thrown = await worker.fetch(new Request('https://bookai.test/api/storymemory-ai', {
      method: 'POST', headers: {'content-type': 'application/json', origin: 'https://bookai.test'},
      body: JSON.stringify({question, packet, packet_ms: 1})
    }), {...assetsStub(), BOOKAI_COM2_SYNC_SECRET: SECRET});
    const thrownData = await thrown.json();
    assert.equal(thrown.status, 502);
    assert.equal(thrownData.error, 'com2_ai_request_failed');
    const thrownLine = warnings.find(x => x.startsWith('bookai_ai_failed '));
    assert.ok(thrownLine);
    assert.match(thrownLine, /^bookai_ai_failed error=com2_ai_request_failed elapsed_ms=\d+$/);
    assert.ok(!thrownLine.includes(question) && !thrownLine.includes('질문표식-네트워크-비밀'));
  } finally {
    console.warn = origWarn;
    globalThis.fetch = origFetch;
  }
});

test('#10614-5 표 렌더러: 깨진 한 줄 표와 여러 줄 표를 목록으로, 굵은 글자·목록·HTML 안전', () => {
  const render = loadRenderer();
  const broken = '날별 창조\n\n| 날 | 창조된 것 | 구절 | |---|---|---| | 첫째 날 | 빛, 낮과 밤 | 창세기 1:3–5 | | 둘째 날 | 궁창, 하늘 | 창세기 1:6–8 |\n\n**굵은 글자** 와\n- 항목 하나\n- 항목 둘\n\n<script>window.__xss=1</script><img src=x onerror="window.__xss=2">';
  const html = render(broken);
  assert.ok(!html.includes('|---'), '표 구분 기호 HTML에 없음');
  assert.ok(!/\|\s*날\s*\|/.test(html), '표 파이프 글자 없음');
  assert.ok(html.includes('<ul class="md-table-list">'), '표가 목록으로 그려짐');
  assert.ok(html.includes('<li>첫째 날: 빛, 낮과 밤 (창세기 1:3–5)</li>'), '첫째 날 목록 줄');
  assert.ok(html.includes('<li>둘째 날: 궁창, 하늘 (창세기 1:6–8)</li>'), '둘째 날 목록 줄');
  assert.ok(html.includes('<strong>굵은 글자</strong>'), '굵은 글자 유지');
  assert.ok(html.includes('<li>항목 하나</li>'), '목록 유지');
  assert.ok(html.includes('&lt;script&gt;') && !html.includes('<script'), 'script는 글자로만');
  assert.ok(!html.includes('<img'), 'img 원시 태그 없음');
  const multi = '| 날 | 내용 | 본문 |\n|---|---|---|\n| 첫째 날 | 빛이 있으라 | 창세기 1:3–5 |\n| 둘째 날 | 궁창 | 창세기 1:6–8 |';
  const html2 = render(multi);
  assert.ok(html2.includes('<ul class="md-table-list">'), '여러 줄 표도 목록');
  assert.ok(html2.includes('<li>첫째 날: 빛이 있으라 (창세기 1:3–5)</li>'));
  assert.ok(html2.includes('<li>둘째 날: 궁창 (창세기 1:6–8)</li>'));
  assert.ok(!html2.includes('|---') && !html2.includes('| 날 |'), '여러 줄 표 표시 기호 없음');
});
