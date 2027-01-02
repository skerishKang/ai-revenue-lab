// #10601 재현 전용 시험. 앱 코드는 고치지 않고, 두 기기가 같은 계정으로 이어 보기 자리와
// 메모를 어떻게 주고받는지 잰다. 로컬 정적 서버와 흉내 기록 API만 쓴다(키 없음).
// 가짜 기록 서버는 bookai-10601-login-sync.browser.cjs 의 server() 를 그대로 쓰고,
// 이어 보기로 읽고 스크롤하는 방법은 bookai-10572-flow-resume.browser.cjs 를 따른다.
const { test, before, after } = require('node:test');
const assert = require('node:assert/strict');
const { chromium } = require(process.env.BOOKAI_PLAYWRIGHT || 'playwright');
const fs = require('node:fs');
const path = require('node:path');

const base = process.env.B61_BASE_URL;
const CAPTURE = process.env.B61_CAPTURE_DIR || '';
const ACCOUNT = 'sub_bookai_10601_two_device';
const AI_ANSWER = '첫째, 사랑은 오래 참고 급하지 않습니다. 둘째, 사랑은 자랑하지 않고 교만하지 않습니다. 셋째, 사랑은 모든 것을 참고 모든 것을 견딥니다.';
const VIEW = {
  A: { label: 'A', width: 1440, height: 900, mobile: false },
  B: { label: 'B', width: 390, height: 844, mobile: true }
};
const BOOKS = {
  '고린도전서 13장': {
    key: '1CO13', name: '고린도전서 13장', kind: 'bible', volume: '고린도전서', chapter: 13,
    chapterCount: 16, library: '성경', locatorFragment: ':13:'
  },
  '시편 119편': {
    key: 'PSA119', name: '시편 119편', kind: 'bible', volume: '시편', chapter: 119,
    chapterCount: 150, library: '성경', locatorFragment: ':119:'
  },
  '아이네이스 1권': {
    key: 'aeneid1', name: '아이네이스 1권', kind: 'book', book: '아이네이스', unitOrdinal: 1,
    library: '아이네이스', locatorFragment: ''
  }
};

let browser;

before(async () => {
  assert.ok(base, 'B61_BASE_URL 이 필요합니다');
  assert.ok(['localhost', '127.0.0.1'].includes(new URL(base).hostname), '기대값: 로컬 시험');
  browser = await chromium.launch({ headless: true, executablePath: process.env.B61_CHROME_PATH });
});
after(async () => browser?.close());

/* bookai-10601-login-sync.browser.cjs 의 server() 와 같은 흉내 기록 서버. */
function server() {
  const rows = new Map();
  const state = { signedIn: true };
  return {
    rows, state,
    async install(context) {
      await context.route('**/auth/session', (route) => route.fulfill({
        status: 200, contentType: 'application/json',
        body: JSON.stringify({ authenticated: state.signedIn, account_id: state.signedIn ? ACCOUNT : null })
      }));
      await context.route('**/auth/refresh', (route) => route.fulfill({ status: state.signedIn ? 200 : 401, contentType: 'application/json', body: '{}' }));
      await context.route('**/auth/logout', (route) => { state.signedIn = false; return route.fulfill({ status: 200, contentType: 'application/json', body: '{}' }); });
      await context.route('**/api/bookai/records**', async (route) => {
        const request = route.request(), url = new URL(request.url());
        if (request.method() === 'POST') {
          const body = request.postDataJSON();
          let accepted = 0; const kept_newer = [];
          for (const record of body.records) {
            const old = rows.get(record.record_id);
            if (!old || record.updated_at >= old.updated_at) { rows.set(record.record_id, structuredClone(record)); accepted++; }
            else kept_newer.push(record.record_id);
          }
          return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ accepted, kept_newer }) });
        }
        const since = Number(url.searchParams.get('since') || 0);
        const limit = Math.max(1, Number(url.searchParams.get('limit') || 500));
        const pending = [...rows.values()].filter((r) => r.updated_at > since).sort((a, b) => a.updated_at - b.updated_at);
        const records = pending.slice(0, limit);
        return route.fulfill({
          status: 200, contentType: 'application/json',
          body: JSON.stringify({ records, next_since: records.length ? records.at(-1).updated_at : since, more: pending.length > records.length })
        });
      });
      await context.route('**/api/storymemory-ai', (route) => route.fulfill({
        status: 200, contentType: 'application/json',
        body: JSON.stringify({ ok: true, answer: AI_ANSWER })
      }));
    }
  };
}

async function ready(p) {
  await p.waitForFunction(() => window.BookAIReady, null, { timeout: 40000 });
  await p.evaluate(() => window.BookAIReady);
  await p.waitForFunction(() => !document.body.innerText.includes('열고 있습니다'), null, { timeout: 30000 }).catch(() => {});
  await p.waitForFunction(() => window.BookAISession?.isAuthenticated?.() === true, null, { timeout: 20000 }).catch(() => {});
  await p.waitForTimeout(400);
}

async function device(t, srv, view) {
  const context = await browser.newContext({
    viewport: { width: view.width, height: view.height },
    locale: 'ko-KR', reducedMotion: 'reduce',
    hasTouch: !!view.mobile, isMobile: !!view.mobile
  });
  t.after(() => context.close());
  const origin = new URL(base).origin;
  await context.route('**/*', (route) => {
    const u = new URL(route.request().url());
    if (u.origin !== origin) return route.abort();
    return route.continue();
  });
  await srv.install(context);
  const p = await context.newPage();
  p.setDefaultTimeout(25000);
  const errors = [];
  p.on('pageerror', (e) => errors.push(String((e && e.message) || e)));
  await p.goto(base, { waitUntil: 'domcontentloaded' });
  await ready(p);
  return { view, context, p, errors };
}

async function boot(dev) {
  await dev.p.reload({ waitUntil: 'domcontentloaded' });
  await ready(dev.p);
}

async function syncNow(dev) {
  await dev.p.evaluate(async () => {
    await BookAILocalDB.flush();
    if (window.BookAISync && typeof window.BookAISync.syncNow === 'function') await window.BookAISync.syncNow();
    await BookAILocalDB.flush();
  });
  await dev.p.waitForTimeout(250);
}

function serverHas(rows, fragment) {
  for (const row of rows.values()) if (JSON.stringify(row).includes(fragment)) return true;
  return false;
}

/* ---------- 이어 보기 : bookai-10572-flow-resume.browser.cjs 방식 ---------- */

async function enterFlow(dev, book) {
  const p = dev.p;
  if (book.kind === 'bible') {
    await p.evaluate((b) => {
      setReaderContext({ kind: 'bible', book: '성경', volume: b.volume, chapter: b.chapter, chapterCount: b.chapterCount });
      showScreen('reader');
    }, book);
    await p.waitForSelector(`#readerPageBody [data-source-locator*="${book.locatorFragment}"]`, { timeout: 40000 });
    await p.waitForFunction((frag) => {
      const s = typeof __smDynamicReaderState !== 'undefined' ? __smDynamicReaderState : null;
      return !!(s && s.mode === 'static' && Array.isArray(s.pagePassages) &&
        s.pagePassages.some((g) => (g || []).some((x) => String(x.canonicalLocator || x.sourceRef?.id || x.id || '').includes(frag))));
    }, book.locatorFragment, { timeout: 40000 });
  } else {
    await p.evaluate((b) => { setReaderContext({ kind: 'book', book: b.book, unitOrdinal: b.unitOrdinal }); showScreen('reader'); }, book);
    await p.waitForFunction(() => {
      const s = typeof __smDynamicReaderState !== 'undefined' ? __smDynamicReaderState : null;
      return !!(s && (s.mode === 'static' || s.mode === 'remote') && Array.isArray(s.passages) && s.passages.length > 0);
    }, null, { timeout: 40000 });
    await p.waitForSelector('#readerPageBody .verse', { timeout: 40000 });
  }
  await p.waitForTimeout(400);
  await p.evaluate(() => applyReaderViewMode('flow'));
  await p.waitForFunction(() => readerViewMode === 'flow' && document.querySelectorAll('#readerPageBody .reader-flow-section').length > 0, null, { timeout: 25000 });
  await p.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => r()))));
  await p.waitForTimeout(300);
}

async function scrollFlowTo(dev, ratio) {
  await dev.p.evaluate((r) => {
    const inner = document.querySelector('.paper-inner');
    const max = Math.max(1, inner.scrollHeight - inner.clientHeight);
    inner.scrollTop = max * r;
    inner.dispatchEvent(new Event('scroll'));
  }, ratio);
  await dev.p.waitForTimeout(700);
}

/* 화면 맨 위에 보이던 절(또는 문단)을 읽는다. */
async function topVerse(dev) {
  return dev.p.evaluate(() => {
    const inner = document.querySelector('.paper-inner');
    if (!inner) return null;
    const box = inner.getBoundingClientRect();
    const topLine = box.top + 26;
    const nodes = [...document.querySelectorAll('#readerPageBody [data-source-locator]')];
    const hit = nodes.filter((el) => { const r = el.getBoundingClientRect(); return r.height > 0 && r.bottom > topLine; })[0];
    if (!hit) return null;
    const r = hit.getBoundingClientRect();
    return {
      locator: hit.dataset.sourceLocator || '',
      verse: (hit.querySelector('.vn')?.textContent || '').trim(),
      offset: Math.min(1, Math.max(0, (topLine - r.top) / Math.max(1, r.height))),
      text: String(hit.innerText || '').replace(/\s+/g, ' ').trim().slice(0, 30)
    };
  });
}

/* 화면 맨 위 줄의 글자가 그 문단 전체 글자에서 몇 번째인지.
   같은 locator 의 조각을 모두 이어 붙인 글을 기준으로 센다. */
async function topCharPosition(dev) {
  return dev.p.evaluate(() => {
    const inner = document.querySelector('.paper-inner');
    if (!inner) return null;
    const box = inner.getBoundingClientRect();
    const topLine = box.top + 26;
    const nodes = [...document.querySelectorAll('#readerPageBody [data-source-locator]')];
    const hit = nodes.filter((el) => { const r = el.getBoundingClientRect(); return r.height > 0 && r.bottom > topLine; })[0];
    if (!hit) return null;
    const locator = hit.dataset.sourceLocator || '';
    const pieces = nodes.filter((el) => (el.dataset.sourceLocator || '') === locator);
    const lens = pieces.map((el) => String(el.textContent || '').length);
    const totalLen = lens.reduce((a, b) => a + b, 0);
    const idx = pieces.indexOf(hit);
    let before = 0;
    for (let i = 0; i < idx; i++) before += lens[i];
    const r = hit.getBoundingClientRect();
    const within = Math.min(1, Math.max(0, (topLine - r.top) / Math.max(1, r.height)));
    return {
      locator,
      chars: Math.round(before + within * (lens[idx] || 0)),
      totalLen,
      pieces: pieces.length,
      pieceIndex: idx
    };
  });
}

/* 글자 위치가 얼마나 떨어졌는지. 기준은 그 문단 글자 수의 10% 또는 80자 이하. */
function charsClose(saved, opened) {
  if (!saved || !opened) return { ok: false, diff: null, limit: null };
  const limit = Math.max(80, Math.ceil(saved.totalLen * 0.1));
  const diff = Math.abs(saved.chars - opened.chars);
  const ok = saved.locator === opened.locator && diff <= limit;
  return { ok, diff, limit };
}

/* 저장한 절이 지금 화면 안에 보이는지. */
async function verseVisible(dev, locator) {
  return dev.p.evaluate((loc) => {
    const inner = document.querySelector('.paper-inner');
    const el = document.querySelector(`#readerPageBody [data-source-locator="${loc.replace(/"/g, '\\"')}"]`);
    if (!inner || !el) return false;
    const box = inner.getBoundingClientRect();
    const r = el.getBoundingClientRect();
    return r.bottom > box.top && r.top < box.bottom;
  }, locator);
}

async function readerRatio(dev) {
  return dev.p.evaluate(() => {
    const inner = document.querySelector('.paper-inner');
    if (!inner) return null;
    const max = Math.max(1, inner.scrollHeight - inner.clientHeight);
    return inner.scrollTop / max;
  });
}

async function leaveReaderByLibraryButton(dev) {
  const p = dev.p;
  await p.waitForFunction(() => document.getElementById('reader')?.classList.contains('active'), null, { timeout: 20000 });
  await p.waitForFunction(() => !!document.getElementById('readerLibrary'), null, { timeout: 15000 });
  await p.$eval('#readerLibrary', (el) => el.click());
  await p.waitForFunction(() => document.getElementById('library')?.classList.contains('active'), null, { timeout: 20000 });
  await p.waitForTimeout(400);
}

async function resumeRecord(dev, book) {
  return dev.p.evaluate((b) => {
    const content = storyMemoryResolveContent(b.kind === 'bible' ? '성경' : b.book);
    if (!content) return null;
    const row = storyMemoryInferResumeRecord(content, b.kind === 'bible' ? b.volume : null);
    if (!row) return null;
    return {
      mode: row.mode || '', scrollRatio: Number(row.scrollRatio),
      canonicalLocator: row.canonicalLocator || row.locator || '',
      page: Number(row.page) || 0, authoritative: row.authoritative === true,
      flowAnchorLocator: String(row.flowAnchorLocator || ''),
      flowAnchorOffset: Number(row.flowAnchorOffset),
      flowLayoutHeight: Number(row.flowLayoutHeight),
      flowLayoutWidth: Number(row.flowLayoutWidth),
      flowLayoutViewport: Number(row.flowLayoutViewport)
    };
  }, book);
}

/* 서버에 올라간 기록에서 #10601 새 칸을 지워 옛 기록을 만든다. */
function stripAnchorFields(rows) {
  for (const [id, row] of rows) {
    const copy = JSON.parse(JSON.stringify(row));
    const value = copy?.payload?.value;
    if (value && typeof value === 'object') {
      delete value.flowAnchorLocator;
      delete value.flowAnchorOffset;
      delete value.flowLayoutHeight;
      delete value.flowLayoutWidth;
      delete value.flowLayoutViewport;
      delete value.flowLineHeight;
    }
    rows.set(id, copy);
  }
}

async function selectBookInLibrary(dev, title) {
  const p = dev.p;
  await p.waitForFunction(() => document.getElementById('library')?.classList.contains('active'), null, { timeout: 20000 });
  await p.evaluate((t) => {
    const idx = BOOKS.findIndex((b) => b.title === t);
    const markers = [...document.querySelectorAll('#markers .marker')];
    if (idx >= 0 && markers[idx]) markers[idx].click();
  }, title);
  await p.waitForTimeout(400);
}

async function openByContinueButton(dev, book) {
  const p = dev.p;
  await selectBookInLibrary(dev, book.library);
  /* 서재 단추가 '계속 읽기'로 바뀐 뒤에 누른다. */
  await p.waitForFunction(() => /계속 읽기/.test(document.getElementById('openBook')?.textContent || ''), null, { timeout: 15000 }).catch(() => {});
  const label = await p.$eval('#openBook', (el) => (el.textContent || '').trim());
  await p.$eval('#openBook', (el) => el.click());
  try {
    await p.waitForFunction(() => {
      const reader = document.getElementById('reader');
      const s = typeof __smDynamicReaderState !== 'undefined' ? __smDynamicReaderState : null;
      return !!(reader && reader.classList.contains('active') && s && (s.mode === 'static' || s.mode === 'remote') &&
        document.querySelectorAll('#readerPageBody .verse').length > 0);
    }, null, { timeout: 40000 });
  } catch (error) {
    const info = await p.evaluate(() => ({
      screen: document.querySelector('.screen.active')?.id || '',
      label: (document.getElementById('openBook')?.textContent || '').trim(),
      resumeReady: document.getElementById('openBook')?.dataset?.resumeReady || '',
      mode: typeof readerViewMode === 'string' ? readerViewMode : '',
      verses: document.querySelectorAll('#readerPageBody .verse').length,
      sections: document.querySelectorAll('#readerPageBody .reader-flow-section').length
    }));
    throw new Error(`계속 읽기를 눌렀는데 읽기 화면이 열리지 않음 ${JSON.stringify(info)} (${String(error && error.message).split('\n')[0]})`);
  }
  await p.waitForFunction(() => document.querySelectorAll('#readerPageBody .reader-flow-section').length > 0, null, { timeout: 15000 }).catch(() => {});
  await p.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => r()))));
  await p.waitForTimeout(900);
  return label;
}

async function shot(dev, name) {
  if (!CAPTURE) return;
  fs.mkdirSync(CAPTURE, { recursive: true });
  await dev.p.screenshot({ path: path.join(CAPTURE, name), animations: 'disabled' });
}

/* ---------- (가) 이어 보기 자리 ---------- */

const CAPTURE_BOOKS = new Set(['고린도전서 13장', '시편 119편']);

function caseList() {
  const list = [];
  for (const name of ['고린도전서 13장', '시편 119편', '아이네이스 1권']) {
    for (const ratio of [0.4, 0.8]) {
      for (const dir of ['A→B', 'B→A']) list.push({ book: name, ratio, dir, kind: 'cross' });
    }
  }
  /* 같은 기기에서 글자 크기를 바꿔 다시 열기. 저장과 열기의 크기가 서로 다르다. */
  list.push({ book: '시편 119편', ratio: 0.8, dir: 'A→A 기본→매우 크게', kind: 'font-up' });
  list.push({ book: '시편 119편', ratio: 0.8, dir: 'A→A 매우 크게→기본', kind: 'font-down' });
  list.push({ book: '시편 119편', ratio: 0.8, dir: 'A→B(작은 기기 글자 매우 크게)', kind: 'font-cross' });
  return list;
}

async function setFontSize(dev, value) {
  const p = dev.p;
  if (!(await p.evaluate(() => document.body.classList.contains('smr-open')))) {
    await p.locator('#smalOverflowBtn').click();
    await p.locator('.srsg-btn').click();
    await p.waitForSelector('#smReaderSettingsPanel');
    await p.waitForTimeout(250);
  }
  await p.locator(`.srsg-seg[data-field="fontSize"] button[data-value="${value}"]`).click();
  await p.waitForTimeout(600);
  if (await p.evaluate(() => document.body.classList.contains('smr-open'))) {
    await p.locator('.srsg-x').click();
    await p.waitForFunction(() => !document.body.classList.contains('smr-open'), null, { timeout: 10000 }).catch(() => {});
    await p.waitForTimeout(250);
  }
}

async function flowHeight(dev) {
  return dev.p.evaluate(() => document.querySelector('.paper-inner').scrollHeight);
}

/* 기본 크기로 저장 → 나가기 → 화면 설정에서 글자를 가장 크게 바꾸기 → '계속 읽기'로 열기.
   글자를 바꾸면 본문 높이가 달라지고, 그 자리에서 맨 위에 보이는 절이 다시 열었을 때도
   맨 위에 있어야 한다. 반대(가장 크게 저장 → 기본으로 열기)도 같은 방법으로 잰다. */
async function runFontCase(t, srv, item, index) {
  const book = BOOKS[item.book];
  const row = {
    no: index + 1, book: book.name, ratio: item.ratio, dir: item.dir,
    saved: null, opened: null, savedRatio: null, savedLocator: null,
    afterRatio: null, afterLocator: null, onServer: null,
    same: null, note: '', capture: [], heightSave: null, heightOpen: null
  };
  let dev = null;
  try {
    dev = await device(t, srv, VIEW.A);
    await enterFlow(dev, book);
    if (item.kind === 'font-down') await setFontSize(dev, 'xl');
    await scrollFlowTo(dev, item.ratio);
    row.saved = await topVerse(dev);
    row.savedRatio = await readerRatio(dev);
    row.heightSave = await flowHeight(dev);
    const record = await resumeRecord(dev, book);
    row.savedLocator = record ? record.canonicalLocator : '';
    row.savedRatioSaved = record ? record.scrollRatio : null;
    await leaveReaderByLibraryButton(dev);
    await syncNow(dev);
    row.onServer = row.savedLocator ? serverHas(srv.rows, row.savedLocator) : false;
    /* 기준은 바꾸기 전 맨 위 절이다. 글자를 바꾼 직후에도, 다시 연 뒤에도 그 절이어야 한다. */
    await boot(dev);
    await openByContinueButton(dev, book);
    row.beforeFont = await topVerse(dev);
    const fontTag = item.kind === 'font-up' ? 'base-to-xl' : 'xl-to-base';
    await shot(dev, `10601-font-${fontTag}-before.png`);
    row.capture.push(`10601-font-${fontTag}-before.png`);
    await setFontSize(dev, item.kind === 'font-up' ? 'xl' : 'base');
    await dev.p.waitForTimeout(400);
    row.afterFont = await topVerse(dev);
    row.heightOpen = await flowHeight(dev);
    await shot(dev, `10601-font-${fontTag}-after.png`);
    row.capture.push(`10601-font-${fontTag}-after.png`);
    await leaveReaderByLibraryButton(dev);
    await syncNow(dev);
    await boot(dev);
    await openByContinueButton(dev, book);
    row.opened = await topVerse(dev);
    row.afterRatio = await readerRatio(dev);
    await shot(dev, `10601-font-${fontTag}-reopened.png`);
    row.capture.push(`10601-font-${fontTag}-reopened.png`);
    const after = await resumeRecord(dev, book);
    row.afterLocator = after ? after.canonicalLocator : '';
    const keptAfterChange = !!(row.beforeFont && row.afterFont && row.beforeFont.locator === row.afterFont.locator);
    const judged = await judgeOpened(dev, row.beforeFont, row.opened);
    Object.assign(row, judged);
    row.same = keptAfterChange && (row.pass || row.same);
    row.pass = row.same;
    if (!keptAfterChange) {
      row.endException = false;
      row.note = `글자를 바꾼 직후 맨 위 절이 밀림: ${verseText(row.beforeFont)} → ${verseText(row.afterFont)}`;
    }
  } catch (error) {
    row.note = `못 잼: ${String((error && error.message) || error).split('\n')[0]}`;
    row.same = false;
    row.pass = false;
  } finally {
    if (dev && dev.errors && dev.errors.length) row.note += ` | 화면 오류 ${dev.errors[0].split('\n')[0]}`;
  }
  return row;
}

/* 다른 기기의 글자를 가장 크게 바꿔 둔 뒤 이어 보기로 연다. 저장한 배치와 여는 배치가
   기기 너비와 글자 크기 두 가지로 달라진다. */
async function runFontCrossCase(t, srv, item, index) {
  const book = BOOKS[item.book];
  const row = {
    no: index + 1, book: book.name, ratio: item.ratio, dir: item.dir,
    saved: null, opened: null, savedRatio: null, savedLocator: null,
    afterRatio: null, afterLocator: null, onServer: null,
    same: null, note: '', capture: [], heightSave: null, heightOpen: null
  };
  let src = null, dst = null;
  try {
    dst = await device(t, srv, VIEW.B);
    await openReaderByButton(dst);
    await setFontSize(dst, 'xl');
    await leaveReaderByLibraryButton(dst);
    src = await device(t, srv, VIEW.A);
    await enterFlow(src, book);
    await scrollFlowTo(src, item.ratio);
    row.saved = await topVerse(src);
    row.savedRatio = await readerRatio(src);
    row.heightSave = await flowHeight(src);
    const record = await resumeRecord(src, book);
    row.savedLocator = record ? record.canonicalLocator : '';
    row.savedRatioSaved = record ? record.scrollRatio : null;
    await leaveReaderByLibraryButton(src);
    await syncNow(src);
    row.onServer = row.savedLocator ? serverHas(srv.rows, row.savedLocator) : false;
    await syncNow(dst);
    await openByContinueButton(dst, book);
    row.opened = await topVerse(dst);
    row.afterRatio = await readerRatio(dst);
    row.heightOpen = await flowHeight(dst);
    const after = await resumeRecord(dst, book);
    row.afterLocator = after ? after.canonicalLocator : '';
    Object.assign(row, await judgeOpened(dst, row.saved, row.opened));
  } catch (error) {
    row.note = `못 잼: ${String((error && error.message) || error).split('\n')[0]}`;
    row.same = false;
    row.pass = false;
  } finally {
    for (const d of [src, dst]) {
      if (d && d.errors && d.errors.length) row.note += ` | 화면 오류 ${d.errors[0].split('\n')[0]}`;
    }
  }
  return row;
}

async function runCase(t, srv, item, index) {
  const book = BOOKS[item.book];
  const [from, to] = item.dir.split('→');
  if (item.kind === 'font-cross') return runFontCrossCase(t, srv, item, index);
  if (item.kind !== 'cross') return runFontCase(t, srv, item, index);
  const row = {
    no: index + 1, book: book.name, ratio: item.ratio, dir: item.dir,
    saved: null, opened: null, savedRatio: null, savedLocator: null,
    afterRatio: null, afterLocator: null, onServer: null, continueLabel: null,
    same: null, note: '', capture: []
  };
  let src = null, dst = null;
  try {
    src = await device(t, srv, VIEW[from]);
    await enterFlow(src, book);
    await scrollFlowTo(src, item.ratio);
    row.saved = await topVerse(src);
    row.savedChars = await topCharPosition(src);
    row.savedRatio = await readerRatio(src);
    const record = await resumeRecord(src, book);
    row.savedLocator = record ? record.canonicalLocator : '';
    row.savedRatioSaved = record ? record.scrollRatio : null;
    if (CAPTURE_BOOKS.has(book.name) && item.ratio === 0.8) {
      const name = `10601-saved-${book.key}-${Math.round(item.ratio * 100)}-${item.dir.replace('→', 'to')}.png`;
      await shot(src, name);
      row.capture.push(name);
    }
    await leaveReaderByLibraryButton(src);
    await syncNow(src);
    row.onServer = row.savedLocator ? serverHas(srv.rows, row.savedLocator) : false;

    dst = await device(t, srv, VIEW[to]);
    await syncNow(dst);
    row.continueLabel = await openByContinueButton(dst, book);
    row.afterMode = await dst.p.evaluate(() => readerViewMode);
    row.opened = await topVerse(dst);
    row.openedChars = await topCharPosition(dst);
    row.afterRatio = await readerRatio(dst);
    const after = await resumeRecord(dst, book);
    row.afterLocator = after ? after.canonicalLocator : '';
    if (CAPTURE_BOOKS.has(book.name) && item.ratio === 0.8) {
      const name = `10601-opened-${book.key}-${Math.round(item.ratio * 100)}-${item.dir.replace('→', 'to')}.png`;
      await shot(dst, name);
      row.capture.push(name);
    }
    if (book.kind === 'book') {
      /* 글로 쓴 책은 같은 locator 가 여러 조각으로 나뉘므로 글자 위치로 판정한다. */
      const judged = charsClose(row.savedChars, row.openedChars);
      row.same = judged.ok;
      row.pass = judged.ok;
      row.endException = false;
      row.charDiff = judged.diff;
      row.charLimit = judged.limit;
      if (!judged.ok) row.note = `글자 위치 차이 ${judged.diff} (기준 ${judged.limit} 이하)`;
    } else {
      Object.assign(row, await judgeOpened(dst, row.saved, row.opened));
    }
  } catch (error) {
    row.note = `못 잼: ${String((error && error.message) || error).split('\n')[0]}`;
    row.same = false;
    row.pass = false;
    try { if (dst) await shot(dst, `10601-error-${book.key}-${index + 1}.png`); } catch (_) {}
  } finally {
    for (const d of [src, dst]) {
      if (d && d.errors && d.errors.length) row.note += ` | 화면 오류 ${d.errors[0].split('\n')[0]}`;
    }
  }
  return row;
}

/* 기대값: 저장한 절과 연 절이 같다.
   장 끝 예외(결정): 맨 아래까지 내려가 더 내릴 수 없고 저장한 절이 화면에 보이면 통과한다.
   그 밖의 경우에는 쓰지 않는다. */
async function judgeOpened(dev, saved, opened) {
  const same = !!(saved && opened && saved.locator && saved.locator === opened.locator);
  if (same) return { same: true, endException: false, pass: true };
  const ratio = await readerRatio(dev);
  const atEnd = Number.isFinite(ratio) && ratio >= 0.999;
  const visible = saved && saved.locator ? await verseVisible(dev, saved.locator) : false;
  const endException = atEnd && visible;
  const note = endException ? '본문 끝이라 더 내릴 수 없음 · 저장한 절이 화면에 보임' : (visible ? '' : '저장한 절이 화면에 없음');
  return { same: false, endException, pass: endException, savedVisible: visible, atEnd, note };
}

function verseText(verse) {
  if (!verse) return '(없음)';
  const num = verse.verse ? `${verse.verse}절 ` : '';
  return `${num}${verse.locator}`;
}

test('#10601 (가) 두 기기 이어 보기 자리 · 12가지 + 글자 크기 3가지 = 15줄', { timeout: 2400000 }, async (t) => {
  const rows = [];
  for (const [i, item] of caseList().entries()) {
    const srv = server();
    rows.push(await runCase(t, srv, item, i));
  }
  console.log('#10601 이어 보기 표');
  console.log('번호 | 책 | 자리 | 방향 | 저장한 절(화면 맨 위) | 연 절(화면 맨 위) | 저장 scrollRatio | 저장 canonicalLocator | 연 뒤 scrollRatio | 본문 높이 저장→열기 | 조각 저장→열기 | 글자 저장→열기 | 같음 | 비고');
  for (const row of rows) {
    console.log([
      row.no, row.book, `${Math.round(row.ratio * 100)}%`, row.dir,
      verseText(row.saved), verseText(row.opened),
      row.savedRatioSaved === null ? '-' : Number(row.savedRatioSaved).toFixed(4),
      row.savedLocator || '-',
      row.afterRatio === null ? '-' : Number(row.afterRatio).toFixed(4),
      row.heightSave == null ? '-' : `${row.heightSave}→${row.heightOpen ?? '-'}`,
      row.savedChars ? `${row.savedChars.pieces}→${row.openedChars ? row.openedChars.pieces : '-'}` : '-',
      row.savedChars ? `${row.savedChars.chars}→${row.openedChars ? row.openedChars.chars : '-'} (차이 ${row.charDiff == null ? '-' : row.charDiff}, 기준 ${row.charLimit == null ? '-' : row.charLimit})` : '-',
      row.same ? '같음' : (row.endException ? '끝 예외(통과)' : '다름'),
      row.note || (row.onServer ? '서버에 기록 있음' : '서버 기록 없음')
    ].join(' | '));
  }
  const differ = rows.filter((r) => !r.pass);
  const exceptions = rows.filter((r) => r.endException);
  console.log(`#10601 이어 보기 통과 ${rows.length - differ.length} / ${rows.length} · 장 끝 예외 ${exceptions.length}줄 · 어긋남 ${differ.length}`);
  for (const row of rows.filter((r) => r.endException)) console.log(`#10601 장 끝 예외 ${row.no} | ${row.book} ${Math.round(row.ratio * 100)}% ${row.dir} | 저장 ${verseText(row.saved)} | 맨 위 ${verseText(row.opened)}`);
  for (const row of differ) {
    console.log(`#10601 어긋남 ${row.no} | ${row.book} ${Math.round(row.ratio * 100)}% ${row.dir} | 저장 ${verseText(row.saved)} | 열림 ${verseText(row.opened)} | ${row.note}`);
  }
  assert.equal(differ.length, 0, `기대값: 저장한 절과 연 절이 같다 (어긋남 ${differ.length}/${rows.length})`);
});

/* ---------- (가2) 번갈아 열기 ---------- */

test('#10601 (가2) 번갈아 열기 : A 저장 → B 열기 → B 저장 → A 열기 → A 저장 → B 열기', { timeout: 1500000 }, async (t) => {
  const srv = server();
  const book = BOOKS['고린도전서 13장'];
  const A = await device(t, srv, VIEW.A);
  const B = await device(t, srv, VIEW.B);
  const plan = [
    { saveOn: 'A', openOn: 'B', ratio: 0.3 },
    { saveOn: 'B', openOn: 'A', ratio: 0.6 },
    { saveOn: 'A', openOn: 'B', ratio: 0.9 }
  ];
  const rows = [];
  for (const [i, item] of plan.entries()) {
    const saveDev = item.saveOn === 'A' ? A : B;
    const openDev = item.openOn === 'A' ? A : B;
    const row = { step: i + 1, dir: `${item.saveOn}→${item.openOn}`, ratio: item.ratio, saved: null, opened: null, same: null, note: '' };
    try {
      await enterFlow(saveDev, book);
      await scrollFlowTo(saveDev, item.ratio);
      row.saved = await topVerse(saveDev);
      await leaveReaderByLibraryButton(saveDev);
      await syncNow(saveDev);
      await syncNow(openDev);
      if (await openDev.p.evaluate(() => document.getElementById('reader')?.classList.contains('active'))) {
        await leaveReaderByLibraryButton(openDev);
      }
      await openByContinueButton(openDev, book);
      row.opened = await topVerse(openDev);
      row.same = !!(row.saved && row.opened && row.saved.locator && row.saved.locator === row.opened.locator);
    } catch (error) {
      row.note = `못 잼: ${String((error && error.message) || error).split('\n')[0]}`;
      row.same = false;
      row.pass = false;
    row.pass = false;
    }
    rows.push(row);
  }
  console.log('#10601 번갈아 열기 표');
  console.log('번호 | 방향 | 자리 | 저장한 절 | 연 절 | 같음 | 비고');
  for (const row of rows) {
    console.log([row.step, row.dir, `${Math.round(row.ratio * 100)}%`, verseText(row.saved), verseText(row.opened), row.same ? '같음' : '다름', row.note].join(' | '));
  }
  const differ = rows.filter((r) => !r.same);
  console.log(`#10601 번갈아 열기 어긋남 ${differ.length} / ${rows.length}`);
  assert.equal(differ.length, 0, `기대값: 번갈아 열어도 저장한 절로 열린다 (어긋남 ${differ.length}/${rows.length})`);
});

/* ---------- (가3) 스크롤 비용 ---------- */

test('#10601 (가3) 시편 119편 스크롤 한 번에 드는 시간', { timeout: 900000 }, async (t) => {
  const srv = server();
  const dev = await device(t, srv, VIEW.A);
  const book = BOOKS['시편 119편'];
  await enterFlow(dev, book);
  await scrollFlowTo(dev, 0.4);
  const result = await dev.p.evaluate(() => {
    const inner = document.querySelector('.paper-inner');
    const max = Math.max(1, inner.scrollHeight - inner.clientHeight);
    const steps = 60;
    const rounds = [];
    for (let round = 0; round < 5; round++) {
      const start = performance.now();
      for (let i = 0; i < steps; i++) {
        inner.scrollTop = max * (i / (steps - 1));
        inner.dispatchEvent(new Event('scroll'));
      }
      rounds.push(performance.now() - start);
    }
    const sorted = [...rounds].sort((a, b) => a - b);
    return {
      rounds, median: sorted[2], steps,
      height: inner.scrollHeight,
      verses: document.querySelectorAll('#readerPageBody [data-source-locator]').length
    };
  });
  console.log(`#10601 스크롤 비용 | 시편 119편 | 절 ${result.verses}개 | 본문높이 ${result.height} | ${result.steps}스텝 중앙값 ${result.median.toFixed(2)}ms | 한 스텝 ${(result.median / result.steps).toFixed(3)}ms | 라운드 ${result.rounds.map((r) => r.toFixed(1)).join(', ')}`);
});

/* ---------- (가2b) 스크롤 없이 번갈아 열기 ---------- */

test('#10601 (가2b) 스크롤 없이 번갈아 열기 : B 저장 → A, B, A, B 로 열고 스크롤 없이 나간다', { timeout: 1500000 }, async (t) => {
  const lines = [];
  for (const name of ['고린도전서 13장', '시편 119편']) {
    const srv = server();
    const book = BOOKS[name];
    const A = await device(t, srv, VIEW.A);
    const B = await device(t, srv, VIEW.B);
    await enterFlow(B, book);
    await scrollFlowTo(B, 0.8);
    const saved = await topVerse(B);
    await leaveReaderByLibraryButton(B);
    await syncNow(B);
    const first = await resumeRecord(B, book);
    const firstAnchor = first ? first.flowAnchorLocator : '';
    lines.push(`${book.name} 처음 저장 | 맨 위 ${verseText(saved)} | 저장된 flowAnchorLocator ${firstAnchor}`);
    for (const which of ['A', 'B', 'A', 'B']) {
      const dev = which === 'A' ? A : B;
      await syncNow(dev);
      await openByContinueButton(dev, book);
      const opened = await topVerse(dev);
      const record = await resumeRecord(dev, book);
      const anchorNow = record ? record.flowAnchorLocator : '';
      const anchorKept = !!firstAnchor && anchorNow === firstAnchor;
      const topOk = which === 'B' ? !!(opened && saved && opened.locator === saved.locator) : null;
      lines.push(`${book.name} ${which} 열기 | 맨 위 ${verseText(opened)} | flowAnchorLocator ${anchorNow} | 처음과 같음 ${anchorKept ? '맞음' : '어긋남'}${topOk === null ? '' : ` | 처음 절이 맨 위 ${topOk ? '맞음' : '어긋남'}`}`);
      await leaveReaderByLibraryButton(dev);
      await syncNow(dev);
      const afterLeave = await resumeRecord(dev, book);
      const keepAfterLeave = !!firstAnchor && afterLeave && afterLeave.flowAnchorLocator === firstAnchor;
      if (!keepAfterLeave) lines.push(`${book.name} ${which} 나간 뒤 | flowAnchorLocator ${afterLeave ? afterLeave.flowAnchorLocator : '-'} | 어긋남`);
      if (!anchorKept || !keepAfterLeave || topOk === false) {
        lines.push(`#10601 어긋남 ${book.name} ${which}`);
      }
    }
    assert.equal(A.errors.length + B.errors.length, 0, '기대값: 화면 오류 없음');
  }
  console.log('#10601 스크롤 없이 번갈아 열기 표');
  for (const line of lines) console.log(line);
  const wrong = lines.filter((l) => l.includes('어긋남'));
  console.log(`#10601 스크롤 없이 번갈아 열기 어긋남 ${wrong.length}`);
  assert.equal(wrong.length, 0, `기대값: 스크롤하지 않고 열고 나가도 저장한 절이 그대로다 (어긋남 ${wrong.length})\n${wrong.join('\n')}`);
});

/* ---------- (가4) 긴 문단 중간 ---------- */

test('#10601 (가4) 긴 문단 중간에서 저장하고 다른 기기에서 열기', { timeout: 1200000 }, async (t) => {
  const rowsChars = [];
  const wrong = [];
  for (const dir of ['A→B', 'B→A']) {
    const srv = server();
    const book = BOOKS['아이네이스 1권'];
    const [from, to] = dir.split('→');
    const src = await device(t, srv, VIEW[from]);
    await enterFlow(src, book);
    const placed = await src.p.evaluate(() => {
      const inner = document.querySelector('.paper-inner');
      const nodes = [...document.querySelectorAll('#readerPageBody [data-source-locator]')];
      let best = null;
      for (const el of nodes) {
        const r = el.getBoundingClientRect();
        if (!best || r.height > best.height) best = { el, height: r.height };
      }
      if (!best) return null;
      const innerTop = inner.getBoundingClientRect().top;
      const top = best.el.getBoundingClientRect().top - innerTop + inner.scrollTop;
      const max = Math.max(0, inner.scrollHeight - inner.clientHeight);
      const wanted = top + best.height * 0.5 - 26;
      inner.scrollTop = Math.min(max, Math.max(0, wanted));
      inner.dispatchEvent(new Event('scroll'));
      return { locator: best.el.dataset.sourceLocator || '', height: best.height, clamped: wanted > max };
    });
    await src.p.waitForTimeout(800);
    const savedChars = await topCharPosition(src);
    await leaveReaderByLibraryButton(src);
    await syncNow(src);
    const dst = await device(t, srv, VIEW[to]);
    await syncNow(dst);
    await openByContinueButton(dst, book);
    const openedChars = await topCharPosition(dst);
    const judged = charsClose(savedChars, openedChars);
    rowsChars.push(`${dir} | 문단 ${savedChars ? savedChars.locator : '-'} 높이 ${placed ? Math.round(placed.height) : '-'} | 조각 ${savedChars ? savedChars.pieces : '-'}→${openedChars ? openedChars.pieces : '-'} | 글자 ${savedChars ? savedChars.chars : '-'}→${openedChars ? openedChars.chars : '-'} (문단 ${savedChars ? savedChars.totalLen : '-'}자) | 차이 ${judged.diff} | 기준 ${judged.limit} | ${judged.ok ? '맞음' : '어긋남'}`);
    if (!judged.ok) wrong.push(dir);
  }
  console.log('#10601 문단 중간 표');
  console.log('방향 | 문단 | 조각 | 글자 위치 | 차이 | 기준 | 결과');
  for (const line of rowsChars) console.log(line);
  console.log(`#10601 문단 중간 어긋남 ${wrong.length} / ${rowsChars.length}`);
  assert.equal(wrong.length, 0, `기대값: 문단 안 글자 위치 차이가 기준 이하 (어긋남 ${wrong.length} / ${rowsChars.length})`);
});

/* ---------- (가7) 여러 조각으로 나뉜 긴 문단 ---------- */

/* 여러 조각짜리 문단의 마지막 조각을 화면 맨 위에 둔다. */
async function placeLastPiece(dev, pick) {
  return dev.p.evaluate((pickIndex) => {
    const inner = document.querySelector('.paper-inner');
    const nodes = [...document.querySelectorAll('#readerPageBody [data-source-locator]')];
    const groups = new Map();
    for (const el of nodes) {
      const loc = el.dataset.sourceLocator || '';
      if (!loc) continue;
      if (!groups.has(loc)) groups.set(loc, []);
      groups.get(loc).push(el);
    }
    const multi = [...groups.entries()].filter(([, els]) => els.length >= 2).map(([loc, els]) => ({ loc, els }));
    if (!multi.length) return null;
    const chosen = multi[Math.min(pickIndex, multi.length - 1)];
    const last = chosen.els[chosen.els.length - 1];
    const innerTop = inner.getBoundingClientRect().top;
    const top = last.getBoundingClientRect().top - innerTop + inner.scrollTop;
    const h = last.getBoundingClientRect().height;
    const max = Math.max(0, inner.scrollHeight - inner.clientHeight);
    const wanted = top + Math.min(10, h * 0.2) - 26;
    inner.scrollTop = Math.min(max, Math.max(0, wanted));
    inner.dispatchEvent(new Event('scroll'));
    return { locator: chosen.loc, pieces: chosen.els.length, height: h, clamped: wanted > max };
  }, pick);
}

test('#10601 (가7) 여러 조각으로 나뉜 긴 문단의 마지막 조각에서 저장하고 다른 기기에서 열기', { timeout: 1800000 }, async (t) => {
  const book = BOOKS['아이네이스 1권'];
  const rows = [];
  const wrong = [];
  const push = (row) => {
    rows.push(row);
    if (!row.ok) wrong.push(row);
  };

  /* 1) 양쪽 방향, 문단 2개씩 */
  for (const dir of ['A→B', 'B→A']) {
    for (let pick = 0; pick < 2; pick++) {
      const srv = server();
      const [from, to] = dir.split('→');
      const src = await device(t, srv, VIEW[from]);
      await enterFlow(src, book);
      const placed = await placeLastPiece(src, pick);
      await src.p.waitForTimeout(800);
      const savedChars = await topCharPosition(src);
      const savedVerse = await topVerse(src);
      const capName = `10601-pieces-saved-${dir.replace('→', 'to')}-${pick + 1}.png`;
      await shot(src, capName);
      await leaveReaderByLibraryButton(src);
      await syncNow(src);
      const dst = await device(t, srv, VIEW[to]);
      await syncNow(dst);
      await openByContinueButton(dst, book);
      const openedChars = await topCharPosition(dst);
      const openedVerse = await topVerse(dst);
      await shot(dst, `10601-pieces-opened-${dir.replace('→', 'to')}-${pick + 1}.png`);
      const judged = charsClose(savedChars, openedChars);
      const enoughPieces = !!(savedChars && savedChars.pieces >= 2);
      push({
        kind: '조각 저장→열기', dir, locator: savedChars ? savedChars.locator : '-',
        savedPieces: savedChars ? savedChars.pieces : 0, openedPieces: openedChars ? openedChars.pieces : 0,
        savedChars: savedChars ? savedChars.chars : '-', openedChars: openedChars ? openedChars.chars : '-',
        totalLen: savedChars ? savedChars.totalLen : '-', diff: judged.diff, limit: judged.limit,
        savedTop: verseText(savedVerse), openedTop: verseText(openedVerse),
        ok: judged.ok && enoughPieces,
        note: enoughPieces ? '' : `저장할 때 조각이 ${savedChars ? savedChars.pieces : 0}개라 여러 조각 문단이 아님`
      });
    }
  }

  /* 2) 같은 자리에서 글자를 가장 크게 바꾼 직후와 다시 연 뒤 */
  {
    const srv = server();
    const src = await device(t, srv, VIEW.A);
    await enterFlow(src, book);
    await placeLastPiece(src, 0);
    await src.p.waitForTimeout(800);
    const savedChars = await topCharPosition(src);
    await leaveReaderByLibraryButton(src);
    await syncNow(src);
    const dst = await device(t, srv, VIEW.B);
    await syncNow(dst);
    await openByContinueButton(dst, book);
    const before = await topCharPosition(dst);
    await setFontSize(dst, 'xl');
    await dst.p.waitForTimeout(500);
    const after = await topCharPosition(dst);
    const h1 = await flowHeight(dst);
    await leaveReaderByLibraryButton(dst);
    await syncNow(dst);
    await boot(dst);
    await openByContinueButton(dst, book);
    const reopened = await topCharPosition(dst);
    const h2 = await flowHeight(dst);
    const j1 = charsClose(savedChars, after);
    const j2 = charsClose(savedChars, reopened);
    push({
      kind: '글자 크게 직후', dir: 'A→B', locator: savedChars ? savedChars.locator : '-',
      savedPieces: savedChars ? savedChars.pieces : 0, openedPieces: after ? after.pieces : 0,
      savedChars: savedChars ? savedChars.chars : '-', openedChars: after ? after.chars : '-',
      totalLen: savedChars ? savedChars.totalLen : '-', diff: j1.diff, limit: j1.limit,
      savedTop: '-', openedTop: `높이 ${h1}`, ok: j1.ok && (savedChars ? savedChars.pieces >= 2 : false),
      note: j1.ok ? '' : '글자를 바꾼 직후 자리가 밀림'
    });
    push({
      kind: '글자 크게 다시 연 뒤', dir: 'A→B', locator: savedChars ? savedChars.locator : '-',
      savedPieces: savedChars ? savedChars.pieces : 0, openedPieces: reopened ? reopened.pieces : 0,
      savedChars: savedChars ? savedChars.chars : '-', openedChars: reopened ? reopened.chars : '-',
      totalLen: savedChars ? savedChars.totalLen : '-', diff: j2.diff, limit: j2.limit,
      savedTop: '-', openedTop: `높이 ${h2}`, ok: j2.ok,
      note: j2.ok ? '' : '다시 연 뒤 자리가 밀림'
    });
    for (const d of [src, dst]) if (d.errors.length) push({ kind: '화면 오류', dir: '-', ok: false, note: d.errors[0].split('\n')[0] });
  }

  /* 3) 같은 자리에서 스크롤 없이 A, B, A, B 로 열기 */
  {
    const srv = server();
    const A = await device(t, srv, VIEW.A);
    const B = await device(t, srv, VIEW.B);
    await enterFlow(B, book);
    await placeLastPiece(B, 0);
    await B.p.waitForTimeout(800);
    const savedChars = await topCharPosition(B);
    await leaveReaderByLibraryButton(B);
    await syncNow(B);
    for (const which of ['A', 'B', 'A', 'B']) {
      const dev = which === 'A' ? A : B;
      await syncNow(dev);
      await openByContinueButton(dev, book);
      const openedChars = await topCharPosition(dev);
      const judged = charsClose(savedChars, openedChars);
      await leaveReaderByLibraryButton(dev);
      await syncNow(dev);
      push({
        kind: `스크롤 없이 ${which} 열기`, dir: 'B→' + which, locator: savedChars ? savedChars.locator : '-',
        savedPieces: savedChars ? savedChars.pieces : 0, openedPieces: openedChars ? openedChars.pieces : 0,
        savedChars: savedChars ? savedChars.chars : '-', openedChars: openedChars ? openedChars.chars : '-',
        totalLen: savedChars ? savedChars.totalLen : '-', diff: judged.diff, limit: judged.limit,
        savedTop: '-', openedTop: '-', ok: judged.ok, note: judged.ok ? '' : '스크롤 없이 열었는데 자리가 밀림'
      });
    }
  }

  console.log('#10601 여러 조각 문단 표');
  console.log('경우 | 방향 | 문단 | 조각 저장→열기 | 글자 저장→열기 (문단 글자) | 차이 | 기준 | 결과 | 비고');
  for (const row of rows) {
    console.log([row.kind, row.dir, row.locator, `${row.savedPieces}→${row.openedPieces}`, `${row.savedChars}→${row.openedChars} (${row.totalLen})`, row.diff, row.limit, row.ok ? '맞음' : '어긋남', row.note].join(' | '));
  }
  console.log(`#10601 여러 조각 문단 어긋남 ${wrong.length} / ${rows.length}`);
  assert.equal(wrong.length, 0, `기대값: 여러 조각 문단도 같은 글자 자리로 열린다 (어긋남 ${wrong.length})\n${wrong.map((r) => `${r.kind} ${r.dir} ${r.locator} ${r.savedChars}→${r.openedChars} ${r.note}`).join('\n')}`);
});

/* ---------- (가5) 새 칸이 없는 옛 기록 ---------- */

test('#10601 (가5) 새 칸이 없는 옛 기록은 비율로 연다', { timeout: 900000 }, async (t) => {
  const srv = server();
  const book = BOOKS['시편 119편'];
  const src = await device(t, srv, VIEW.A);
  await enterFlow(src, book);
  await scrollFlowTo(src, 0.4);
  const saved = await topVerse(src);
  const before = await resumeRecord(src, book);
  await leaveReaderByLibraryButton(src);
  await syncNow(src);
  stripAnchorFields(srv.rows);
  const dst = await device(t, srv, VIEW.B);
  await syncNow(dst);
  const beforeOpen = await resumeRecord(dst, book);
  const noAnchor = beforeOpen ? !beforeOpen.flowAnchorLocator : true;
  await openByContinueButton(dst, book);
  const opened = await topVerse(dst);
  const ratio = await readerRatio(dst);
  const storedRatio = before ? before.scrollRatio : NaN;
  const ratioKept = Number.isFinite(storedRatio) && Math.abs(ratio - storedRatio) <= 0.02;
  console.log(`#10601 옛 기록 | 저장 비율 ${Number(storedRatio).toFixed(4)} | 연 뒤 비율 ${Number(ratio).toFixed(4)} | 새 칸 없음 ${noAnchor} | 저장한 절 ${verseText(saved)} | 연 절 ${verseText(opened)}`);
  assert.equal(noAnchor, true, '기대값: 새 칸이 없는 기록');
  assert.equal(ratioKept, true, `기대값: 옛 기록은 비율로 연다 (저장 ${storedRatio} → 연 뒤 ${ratio})`);
});

/* ---------- (가6) 휴대폰 방향 ---------- */

test('#10601 (가6) 휴대폰 방향을 돌렸다가 되돌려도 같은 절', { timeout: 900000 }, async (t) => {
  const srv = server();
  const book = BOOKS['고린도전서 13장'];
  const dev = await device(t, srv, { label: 'P', width: 390, height: 844, mobile: false });
  await enterFlow(dev, book);
  await scrollFlowTo(dev, 0.5);
  const before = await topVerse(dev);
  const h0 = await flowHeight(dev);
  await dev.p.setViewportSize({ width: 844, height: 390 });
  await dev.p.waitForTimeout(1000);
  const turned = await topVerse(dev);
  const h1 = await flowHeight(dev);
  await dev.p.setViewportSize({ width: 390, height: 844 });
  await dev.p.waitForTimeout(1000);
  const back = await topVerse(dev);
  const h2 = await flowHeight(dev);
  console.log(`#10601 방향 | 390×844 본문높이 ${h0} 맨 위 ${verseText(before)} | 844×390 높이 ${h1} 맨 위 ${verseText(turned)} | 되돌림 높이 ${h2} 맨 위 ${verseText(back)}`);
  assert.equal(turned && before ? turned.locator : 'x', before ? before.locator : 'y', '기대값: 방향을 돌려도 같은 절');
  assert.equal(back && before ? back.locator : 'x', before ? before.locator : 'y', '기대값: 되돌려도 같은 절');
});

/* ---------- (나) 메모 : 화면에 보이는 단추만 누른다 ---------- */

async function openReaderByButton(dev) {
  const p = dev.p;
  await p.waitForFunction(() => document.getElementById('library')?.classList.contains('active') ||
    document.getElementById('reader')?.classList.contains('active') ||
    document.getElementById('index')?.classList.contains('active'), null, { timeout: 25000 });
  if (!(await p.evaluate(() => document.getElementById('reader')?.classList.contains('active')))) {
    if (await p.evaluate(() => document.getElementById('library')?.classList.contains('active'))) {
      await p.$eval('#openBook', (el) => el.click());
    }
    await p.waitForFunction(() => document.getElementById('index')?.classList.contains('active') ||
      document.getElementById('reader')?.classList.contains('active'), null, { timeout: 20000 });
    if (await p.evaluate(() => document.getElementById('index')?.classList.contains('active'))) {
      await p.waitForTimeout(400);
      await p.$eval('#openChapter', (el) => el.click());
    }
  }
  await p.waitForFunction(() => document.getElementById('reader')?.classList.contains('active'), null, { timeout: 30000 });
  await p.waitForSelector('#readerPageBody .verse', { timeout: 30000 });
  await p.waitForTimeout(700);
}

async function openMemoryPanel(dev) {
  const p = dev.p;
  if (await p.evaluate(() => document.body.classList.contains('memory-open'))) return;
  if (dev.view.mobile) await p.locator('#mobileDock button[data-mobile="memory"]').click();
  else await p.locator('#memoryRailTab').click();
  await p.waitForSelector('body.memory-open', { timeout: 20000 });
  await p.waitForTimeout(350);
}

async function openTrashPanel(dev) {
  const p = dev.p;
  await openMemoryPanel(dev);
  if (!(await p.locator('#memoryTrashPanel').isVisible())) await p.locator('#memoryTrashOpen').click();
  await p.waitForFunction(() => document.getElementById('memoryTrashPanel')?.hidden === false, null, { timeout: 15000 });
  await p.waitForTimeout(250);
}

async function closeTrashPanel(dev) {
  const p = dev.p;
  if (await p.locator('#memoryTrashPanel').isVisible()) await p.locator('#memoryTrashClose').click();
  await p.waitForTimeout(200);
}

async function createNote(dev, text) {
  const p = dev.p;
  await openMemoryPanel(dev);
  await p.locator('#newFreeNote').click();
  await p.waitForFunction(() => document.getElementById('memoryNoteComposer')?.classList.contains('open'), null, { timeout: 15000 });
  await p.locator('#memoryNoteInput').fill(text);
  await p.locator('#saveMemoryNote').click();
  await p.waitForFunction((tx) => [...document.querySelectorAll('#userMemoryList .user-memory-entry')]
    .some((e) => e.innerText.includes(tx)), text, { timeout: 20000 });
  await p.evaluate(() => BookAILocalDB.flush());
  await p.waitForTimeout(300);
}

async function memoryRow(dev, text) {
  const row = dev.p.locator('#userMemoryList .user-memory-entry').filter({ hasText: text }).first();
  await row.waitFor({ state: 'visible', timeout: 20000 });
  await row.scrollIntoViewIfNeeded();
  return row;
}

async function editNote(dev, oldText, newText) {
  const p = dev.p;
  const row = await memoryRow(dev, oldText);
  await row.getByTitle('편집', { exact: true }).click();
  await p.waitForFunction(() => document.getElementById('memoryNoteComposer')?.classList.contains('open'), null, { timeout: 15000 });
  await p.locator('#memoryNoteInput').fill(newText);
  await p.locator('#saveMemoryNote').click();
  await p.waitForTimeout(1200);
}

async function deleteRow(dev, text) {
  const p = dev.p;
  const row = await memoryRow(dev, text);
  await row.getByTitle('삭제', { exact: true }).click();
  await p.waitForTimeout(600);
}

async function askOnce(dev, question) {
  const p = dev.p;
  if (!(await p.evaluate(() => document.body.classList.contains('ai-open')))) {
    await p.locator('#aiRailTab').click();
    await p.waitForSelector('body.ai-open', { timeout: 20000 });
    await p.waitForTimeout(300);
  }
  await p.locator('#askInput').fill(question);
  await p.locator('#sendBtn').click();
  await p.waitForFunction((head) => [...document.querySelectorAll('#chatThread .msg.ai:not(.sm-pending) .md-body')]
    .some((el) => String(el.innerText || '').includes(head)), AI_ANSWER.slice(0, 14), { timeout: 40000 });
  await p.waitForTimeout(700);
  /* 화면에 보이는 기억 저장 단추를 누른다. */
  await p.locator('#chatThread .msg.ai:not(.sm-pending) .save-ai-memory').last().click();
  await p.waitForFunction(() => [...document.querySelectorAll('#chatThread .save-ai-memory')]
    .some((b) => /기억 저장됨/.test(b.textContent || '')), null, { timeout: 15000 });
  await p.waitForTimeout(400);
  if (await p.evaluate(() => document.body.classList.contains('ai-open'))) {
    await p.locator('.ai-panel .sheet-close').click();
    await p.waitForFunction(() => !document.body.classList.contains('ai-open'), null, { timeout: 15000 });
    await p.waitForTimeout(300);
  }
}

async function memoryBodies(dev) {
  return dev.p.evaluate(async () => {
    await BookAILocalDB.flush();
    return JSON.parse(BookAIStorage.getItem('storymemory.userMemories.v1') || '[]')
      .map((m) => ({ id: m.id, kind: m.kind, body: String(m.body || ''), title: String(m.title || '') }));
  });
}

async function listShows(dev, text) {
  const all = await dev.p.evaluate(() => [...document.querySelectorAll('#userMemoryList .user-memory-entry')]
    .map((e) => e.innerText.replace(/\s+/g, ' ')));
  return all.filter((t) => t.includes(text));
}

async function afterReload(dev) {
  await boot(dev);
  await syncNow(dev);
  await openReaderByButton(dev);
  await openMemoryPanel(dev);
}

test('#10601 (나) 두 기기 메모 고치기·지우기·되살리기 (저장한 AI 답 포함)', { timeout: 1500000 }, async (t) => {
  const srv = server();
  const A = await device(t, srv, VIEW.A);
  const B = await device(t, srv, VIEW.B);
  const lines = [];
  const say = (name, ok, detail = '') => {
    lines.push(`${name} | ${ok ? '맞음' : '어긋남'} | ${detail}`);
    return ok;
  };
  const first = '두 기기 메모 261228 처음 글';
  const fixed = '두 기기 메모 261228 고친 글';
  const aiHead = '첫째, 사랑은 오래 참고';

  await openReaderByButton(A);
  await openReaderByButton(B);
  await createNote(A, first);
  await syncNow(A);
  await syncNow(B);
  await openReaderByButton(B);
  await openMemoryPanel(B);
  const seenOnB = (await listShows(B, first)).length;
  say('A 메모가 B에 보임', seenOnB === 1, `목록 ${seenOnB}개`);

  /* B 에서 고치고 A 를 새로고침한다. */
  await editNote(B, first, fixed);
  await syncNow(B);
  await afterReload(A);
  const fixedRows = await listShows(A, '두 기기 메모 261228');
  const bodiesAfterEdit = await memoryBodies(A);
  const edited = bodiesAfterEdit.filter((m) => m.body.includes('두 기기 메모 261228'));
  say('B에서 고친 글이 A 새로고침 뒤 보임', fixedRows.some((r) => r.includes(fixed)), `보인 줄 ${fixedRows.length}개`);
  say('A에 두 개로 늘지 않음', edited.length === 1, `같은 메모 ${edited.length}개`);

  /* A 에서 지우고 B 를 새로고침하면 사라지고 휴지통에 있다. */
  await deleteRow(A, fixed);
  await syncNow(A);
  await afterReload(B);
  const goneOnB = await listShows(B, fixed);
  say('A에서 지우면 B 목록에서 사라짐', goneOnB.length === 0, `남은 줄 ${goneOnB.length}개`);
  await openTrashPanel(B);
  const inTrashB = await B.p.locator('#memoryTrashList .memory-trash-item').filter({ hasText: fixed }).count();
  say('A에서 지운 메모가 B 휴지통에 있음', inTrashB >= 1, `휴지통 줄 ${inTrashB}개`);

  /* B 에서 되살리고 A 를 새로고침하면 돌아온다. */
  if (inTrashB >= 1) {
    await B.p.locator('#memoryTrashList .memory-trash-item').filter({ hasText: fixed }).first()
      .locator('[data-trash-restore]').click();
    await B.p.waitForTimeout(900);
  }
  await closeTrashPanel(B);
  await syncNow(B);
  await afterReload(A);
  const backOnA = await listShows(A, fixed);
  say('B에서 되살리면 A 새로고침 뒤 돌아옴', backOnA.length === 1, `보인 줄 ${backOnA.length}개`);

  /* 저장한 AI 답 1개도 같은 방법으로 지우기와 되살리기를 한다. */
  await askOnce(A, '고린도전서 13장에서 사랑은 어떤 것인가요?');
  await syncNow(A);
  await openMemoryPanel(A);
  const aiRows = await A.p.locator('#userMemoryList .user-memory-entry.user-memory-ai').count();
  say('저장한 AI 답이 A 기억 목록에 있음', aiRows >= 1, `AI 답 줄 ${aiRows}개`);
  await syncNow(B);
  await afterReload(B);
  const aiOnB = await listShows(B, aiHead);
  say('저장한 AI 답이 B에도 보임', aiOnB.length >= 1, `보인 줄 ${aiOnB.length}개`);

  const aiRowA = A.p.locator('#userMemoryList .user-memory-entry.user-memory-ai').filter({ hasText: aiHead }).first();
  if (await aiRowA.count()) {
    await aiRowA.scrollIntoViewIfNeeded();
    await aiRowA.getByTitle('삭제', { exact: true }).click();
    await A.p.waitForTimeout(700);
  }
  await syncNow(A);
  await afterReload(B);
  const aiGoneB = await listShows(B, aiHead);
  say('AI 답을 A에서 지우면 B 목록에서 사라짐', aiGoneB.length === 0, `남은 줄 ${aiGoneB.length}개`);
  await openTrashPanel(B);
  const trashItems = B.p.locator('#memoryTrashList .memory-trash-item');
  const trashCount = await trashItems.count();
  const trashTexts = [];
  for (let i = 0; i < trashCount; i++) {
    trashTexts.push(String(await trashItems.nth(i).innerText()).replace(/\s+/g, ' ').slice(0, 80));
  }
  console.log(`#10601 B 휴지통 ${trashCount}줄: ${JSON.stringify(trashTexts)}`);
  const aiTrashIndex = trashTexts.findIndex((t) => t.includes(aiHead) || t.includes('AI'));
  say('지운 AI 답이 B 휴지통에 있음', aiTrashIndex >= 0, `휴지통 ${trashCount}줄`);
  if (aiTrashIndex >= 0) {
    await trashItems.nth(aiTrashIndex).locator('[data-trash-restore]').click();
    await B.p.waitForTimeout(1000);
  }
  await closeTrashPanel(B);
  await syncNow(B);
  await afterReload(A);
  const aiBackA = await listShows(A, aiHead);
  say('AI 답을 B에서 되살리면 A 새로고침 뒤 돌아옴', aiBackA.length >= 1, `보인 줄 ${aiBackA.length}개`);

  console.log('#10601 메모 표');
  console.log('확인 | 결과 | 자세히');
  for (const line of lines) console.log(line);
  const wrong = lines.filter((l) => l.includes('| 어긋남 |'));
  console.log(`#10601 메모 어긋남 ${wrong.length} / ${lines.length}`);
  assert.equal(wrong.length, 0, `기대값: 두 기기 메모가 고치기·지우기·되살리기를 그대로 따라간다 (어긋남 ${wrong.length}/${lines.length})\n${wrong.join('\n')}`);
});
