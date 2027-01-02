// #10601 브라우저 시험: '읽은 곳까지만 답하기'가 장마다 읽은 곳까지로 잘리는지.
// 고린도전서 16장까지 읽은 기록이 있는 사람이 창세기 1장 첫 쪽에서 묻는다.
// 390x844 와 1440x900, 쪽 보기와 이어 보기. /api/storymemory-ai 만 가짜 답으로 바꾸고 요청 본문을 본다.
const { test, before, after } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require(process.env.BOOKAI_PLAYWRIGHT || 'playwright');

const base = process.env.B61_BASE_URL;
const CAPTURE = process.env.B61_CAPTURE_DIR || '';
const VIEWPORTS = [
  { name: '390', width: 390, height: 844, mobile: true },
  { name: '1440', width: 1440, height: 900, mobile: false }
];
const MODES = ['page', 'flow'];
const ANSWER = '읽은 범위만 보고 답합니다.';
const genesis = JSON.parse(fs.readFileSync(path.join(__dirname, '../public/content/bible-web/book-GEN-chapter-001.json'), 'utf8'));
const verseText = (verse) => String(genesis.passages.find((p) => Number(p.locator?.verse) === verse)?.ko || '').replace(/\s+/g, ' ').trim();
const ROWS = [];
let browser;

before(async () => {
  assert.ok(base, 'B61_BASE_URL 이 필요합니다');
  assert.ok(['localhost', '127.0.0.1'].includes(new URL(base).hostname), '기대값: 로컬 시험');
  browser = await chromium.launch({ headless: true, executablePath: process.env.B61_CHROME_PATH });
});
after(async () => {
  if (CAPTURE) {
    fs.mkdirSync(CAPTURE, { recursive: true });
    fs.writeFileSync(path.join(CAPTURE, 'bookai-10601-first-read-range-rows.json'), JSON.stringify(ROWS, null, 2));
  }
  await browser?.close();
});

async function open(t, v) {
  const context = await browser.newContext({
    viewport: { width: v.width, height: v.height }, locale: 'ko-KR', reducedMotion: 'reduce',
    hasTouch: true, isMobile: v.mobile
  });
  t.after(() => context.close());
  const p = await context.newPage();
  p.setDefaultTimeout(20000);
  const requests = [];
  const baseOrigin = new URL(base).origin;
  await context.route('**/*', (route) => {
    const req = route.request();
    const u = new URL(req.url());
    if (u.origin !== baseOrigin) return route.abort();
    if (u.pathname === '/api/storymemory-ai') {
      let body = null;
      try { body = req.postDataJSON(); } catch (_) {}
      requests.push({ body, at: Date.now() });
      return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ ok: true, answer: ANSWER }) });
    }
    return route.continue();
  });
  await p.goto(base, { waitUntil: 'domcontentloaded' });
  await p.waitForFunction(() => window.BookAIReady, null, { timeout: 40000 });
  await p.evaluate(() => window.BookAIReady);
  await p.waitForTimeout(400);
  return { context, p, requests, v };
}

async function openGenesis(ctx) {
  const { p } = ctx;
  await p.locator('#openBook').click();
  await p.waitForSelector('#index.active', { timeout: 20000 });
  await p.waitForTimeout(250);
  await p.locator('#openChapter').click();
  await p.waitForSelector('#reader.active', { timeout: 25000 });
  await p.waitForFunction(() => __smCurrentReaderLabel === '창세기 1장', null, { timeout: 20000 });
  await p.waitForSelector('#readerPageBody .verse', { timeout: 25000 });
  await p.waitForTimeout(700);
}

async function closeAiPanel(ctx) {
  const { p } = ctx;
  if (!(await p.evaluate(() => document.body.classList.contains('ai-open')))) return;
  await p.locator('.ai-panel .sheet-close').click();
  await p.waitForFunction(() => !document.body.classList.contains('ai-open'), null, { timeout: 15000 });
  await p.waitForTimeout(200);
}

async function openSettings(ctx) {
  const { p } = ctx;
  if (await p.evaluate(() => document.body.classList.contains('smr-open'))) return;
  /* AI 패널이 열려 있으면 읽기 도구 단추를 가린다. 먼저 닫는다. */
  await closeAiPanel(ctx);
  await p.locator('#smalOverflowBtn').click();
  await p.waitForTimeout(150);
  await p.locator('.srsg-btn').click();
  await p.waitForSelector('#smReaderSettingsPanel');
  await p.waitForFunction(() => document.body.classList.contains('smr-open'));
  await p.waitForTimeout(150);
}
async function closeSettings(ctx) {
  const { p } = ctx;
  if (!(await p.evaluate(() => document.body.classList.contains('smr-open')))) return;
  await p.locator('.srsg-x').click();
  await p.waitForFunction(() => !document.body.classList.contains('smr-open'));
  await p.waitForTimeout(200);
}
async function setReadingMode(ctx, mode) {
  const { p } = ctx;
  await openSettings(ctx);
  await p.locator(`#smReaderSettingsPanel [data-field="readingMode"] button[data-value="${mode}"]`).click();
  await p.waitForTimeout(250);
  await closeSettings(ctx);
}
async function setViewMode(ctx, mode) {
  const { p } = ctx;
  await openSettings(ctx);
  await p.locator(`#smReaderSettingsPanel [data-field="viewMode"] button[data-value="${mode}"]`).click();
  await p.waitForFunction((m) => readerViewMode === m, mode, { timeout: 15000 });
  await p.waitForTimeout(400);
  await closeSettings(ctx);
}

/* 화면 위 책 본문에서 보이는 마지막 절 번호 */
async function visibleLastVerse(p) {
  return p.evaluate(() => {
    const inner = document.querySelector('.paper-inner');
    if (!inner) return null;
    const box = inner.getBoundingClientRect();
    const nums = [];
    for (const el of document.querySelectorAll('#readerPageBody .verse')) {
      const r = el.getBoundingClientRect();
      if (!(r.height > 0)) continue;
      if (r.bottom <= box.top + 4 || r.top >= box.bottom - 4) continue;
      const n = Number(String(el.querySelector('.vn')?.textContent || '').trim());
      if (Number.isFinite(n) && n > 0) nums.push(n);
    }
    return nums.length ? Math.max(...nums) : null;
  });
}

async function ask(ctx, question) {
  const { p, requests, v } = ctx;
  if (!(await p.evaluate(() => document.body.classList.contains('ai-open')))) {
    if (v.mobile) await p.locator('#mobileDock button[data-mobile="ai"]').click();
    else await p.locator('#aiRailTab').click();
    await p.waitForSelector('body.ai-open', { timeout: 15000 });
    await p.waitForTimeout(300);
  }
  await p.waitForFunction(() => { const b = document.getElementById('sendBtn'); return !!(b && !b.disabled); });
  const before = requests.length;
  const count = await p.evaluate(() => document.querySelectorAll('#chatThread .msg.ai:not(.sm-pending)').length);
  await p.locator('#askInput').fill(question);
  await p.locator('#sendBtn').click();
  await p.waitForFunction((n) => document.querySelectorAll('#chatThread .msg.ai:not(.sm-pending)').length > n, count, { timeout: 30000 });
  await p.waitForTimeout(300);
  assert.ok(requests.length > before, '실제 AI 요청이 나가야 한다');
  return requests.at(-1).body;
}

/* 고린도전서 16장 끝까지 읽은 것으로 기록한다. */
async function readFirstCorinthians16(ctx) {
  const { p } = ctx;
  await p.evaluate(() => { setReaderContext({ kind: 'bible', book: '성경', volume: '고린도전서', chapter: 16, chapterCount: 16 }); showScreen('reader'); });
  await p.waitForFunction(() => __smCurrentReaderLabel === '고린도전서 16장', null, { timeout: 25000 });
  await p.waitForSelector('#readerPageBody .verse', { timeout: 25000 });
  await p.waitForTimeout(500);
  await p.evaluate(() => {
    if (window.storyMemoryAdvanceReadingProgressV1) window.storyMemoryAdvanceReadingProgressV1('bible-web', 'bible:web:1CO:16:24');
  });
  await p.waitForTimeout(250);
}

async function backToGenesis(ctx, mode) {
  const { p } = ctx;
  await p.evaluate(() => { setReaderContext({ kind: 'bible', book: '성경', volume: '창세기', chapter: 1, chapterCount: 50 }); showScreen('reader'); });
  await p.waitForFunction(() => __smCurrentReaderLabel === '창세기 1장', null, { timeout: 25000 });
  await p.waitForSelector('#readerPageBody .verse', { timeout: 25000 });
  await p.waitForTimeout(600);
  await setViewMode(ctx, mode);
  await p.evaluate(() => {
    const inner = document.querySelector('.paper-inner');
    if (inner) { inner.scrollTop = 0; inner.dispatchEvent(new Event('scroll')); }
  });
  await p.waitForTimeout(600);
}

async function turnPage(ctx, mode) {
  const { p } = ctx;
  if (mode === 'page') {
    /* AI 패널이 열려 있으면 단추를 가리므로 화면의 다음 쪽 단추를 그대로 누른다. */
    await p.$eval('#pageTurnNext', (el) => el.click());
  } else {
    await p.evaluate(() => {
      const inner = document.querySelector('.paper-inner');
      const max = Math.max(1, inner.scrollHeight - inner.clientHeight);
      inner.scrollTop = Math.min(max, inner.scrollTop + inner.clientHeight * 0.9);
      inner.dispatchEvent(new Event('scroll'));
    });
  }
  await p.waitForTimeout(800);
}

test('#10601 장마다 읽은 곳: 창세기 1장 첫 쪽은 보인 절까지, 쪽을 넘기면 늘고, 전체에서 답하기는 31절', { timeout: 1200000 }, async (t) => {
  for (const v of VIEWPORTS) {
    for (const mode of MODES) {
      const ctx = await open(t, v);
      const { p } = ctx;
      await openGenesis(ctx);
      await setReadingMode(ctx, 'first_read');
      await readFirstCorinthians16(ctx);
      await backToGenesis(ctx, mode);

      const visible1 = await visibleLastVerse(p);
      const sent1 = await ask(ctx, '이 장에 나오는 사람들은 누구인가요?');
      const ub1 = sent1?.packet?.unit_body;
      const prog1 = sent1?.packet?.reading_progress;
      ROWS.push({ view: v.name, mode, step: '첫 쪽', visible: visible1, verse_end: ub1?.verse_end, coverage: ub1?.coverage, unit_read: prog1?.unit_read_locator });

      assert.ok(ub1, `${v.name} ${mode}: 첫 쪽 요청에 unit_body가 있어야 한다`);
      assert.equal(sent1.packet.reading_progress.reading_mode, 'first_read', `${v.name} ${mode}: 처음 읽어요 모드`);
      assert.equal(ub1.kind, 'bible_chapter');
      assert.equal(ub1.verse_start, 1, `${v.name} ${mode}: 1절부터`);
      assert.equal(ub1.verse_end, visible1, `${v.name} ${mode}: 화면에 보인 마지막 절까지 (보인 ${visible1}, 보낸 ${ub1.verse_end})`);
      assert.ok(ub1.verse_end < 31, `${v.name} ${mode}: 31절 전체가 아니어야 한다`);
      assert.ok(!ub1.text.includes(`31 ${verseText(31)}`), `${v.name} ${mode}: 31절 본문 없음`);
      assert.ok(ub1.text.includes(`1 ${verseText(1)}`), `${v.name} ${mode}: 1절 본문 포함`);
      assert.equal(ub1.coverage, 'partial', `${v.name} ${mode}: 장의 일부`);
      assert.match(ub1.label, /장의 일부$/, `${v.name} ${mode}: 범위 이름표가 일부`);

      await turnPage(ctx, mode);
      const visible2 = await visibleLastVerse(p);
      const sent2 = await ask(ctx, '이 장에 나오는 사람들은 누구인가요?');
      const ub2 = sent2?.packet?.unit_body;
      ROWS.push({ view: v.name, mode, step: '쪽 넘긴 뒤', visible: visible2, verse_end: ub2?.verse_end, coverage: ub2?.coverage });
      assert.ok(ub2, `${v.name} ${mode}: 쪽 넘긴 뒤에도 unit_body가 있어야 한다`);
      assert.equal(ub2.verse_end, visible2, `${v.name} ${mode}: 넘긴 뒤 보인 마지막 절까지 (보인 ${visible2}, 보낸 ${ub2.verse_end})`);
      assert.ok(ub2.verse_end > ub1.verse_end, `${v.name} ${mode}: 쪽을 넘기면 범위가 늘어난다 (${ub1.verse_end} → ${ub2.verse_end})`);

      await setReadingMode(ctx, 'browse');
      const sent3 = await ask(ctx, '이 장에 나오는 사람들은 누구인가요?');
      const ub3 = sent3?.packet?.unit_body;
      ROWS.push({ view: v.name, mode, step: '전체에서 답하기', verse_end: ub3?.verse_end, coverage: ub3?.coverage });
      assert.ok(ub3, `${v.name} ${mode}: 전체에서 답하기에도 unit_body가 있어야 한다`);
      assert.equal(sent3.packet.reading_progress.reading_mode, 'browse', `${v.name} ${mode}: 찾아보며 읽기 모드`);
      assert.equal(ub3.verse_end, 31, `${v.name} ${mode}: 전체에서 답하기는 31절 전체`);
      assert.ok(ub3.text.includes(`31 ${verseText(31)}`), `${v.name} ${mode}: 31절 본문 포함`);
    }
  }
  console.log('#10601 처음 읽어요 범위 표');
  console.log('화면 | 보기 | 단계 | 보인 마지막 절 | 보낸 verse_end | coverage | unit_read_locator');
  for (const row of ROWS) {
    console.log([row.view, row.mode, row.step, row.visible ?? '-', row.verse_end ?? '-', row.coverage ?? '-', row.unit_read ?? '-'].join(' | '));
  }
});
