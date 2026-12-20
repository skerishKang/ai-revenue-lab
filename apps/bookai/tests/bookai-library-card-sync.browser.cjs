// #6471 후속: 동기화가 읽던 위치를 바꾸면 서재 카드 문구도 새 위치로 다시 그려야 한다.
// 로컬 정적 서버와 가짜 기록 API만 쓴다. 운영 계정·네트워크에 쓰지 않는다.
const test = require('node:test');
const assert = require('node:assert/strict');
const crypto = require('node:crypto');
const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');
const { chromium } = require(process.env.BOOKAI_PLAYWRIGHT || 'playwright');

const PUBLIC = path.join(__dirname, '..', 'public');
const CAPTURE = process.env.BOOKAI_CAPTURE_PATH || '';
const CHROME = process.env.BOOKAI_CHROME_PATH || undefined;
const RESUME_KEY = 'storymemory.readerResume.' + encodeURIComponent('bible:1cor');
const OLD_RECORD = {
  exactResumeSchema: 1,
  contentId: 'bible:1cor',
  contentTitle: '고린도전서',
  readerKind: 'bible',
  bibleVolume: '고린도전서',
  bibleChapter: 1,
  unitOrdinal: 1,
  mode: 'page',
  page: 2,
  scrollRatio: 0,
  sourcePassageId: null,
  canonicalLocator: 'bible:web:1CO:1:20',
  sourceSequence: 1,
  authoritative: true,
  context: '고린도전서 1장',
  updatedAt: 1700000000000,
};
const NEW_RECORD = {
  ...OLD_RECORD,
  bibleChapter: 3,
  page: 1,
  canonicalLocator: 'bible:web:1CO:3:10',
  sourceSequence: 28408,
  unitPageCount: 3,
  context: '고린도전서 3장',
  updatedAt: 1800000000000,
};

const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.mjs': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.png': 'image/png',
  '.svg': 'image/svg+xml',
  '.ico': 'image/x-icon',
  '.woff': 'font/woff',
  '.woff2': 'font/woff2',
  '.ttf': 'font/ttf',
};

function recordFromValue(value) {
  const recordId = 'bookai-' + crypto.createHash('sha256').update(RESUME_KEY + '\nvalue').digest('hex');
  return {
    record_id: recordId,
    book_id: 'bible-web',
    locator: value.canonicalLocator,
    kind: 'progress',
    payload: { _bookai: { key: RESUME_KEY, mode: 'value', slot: 'value' }, value },
    updated_at: value.updatedAt,
    deleted: false,
  };
}

function startStaticServer() {
  return new Promise((resolve) => {
    const server = http.createServer((req, res) => {
      let pathname;
      try {
        pathname = decodeURIComponent(new URL(req.url, 'http://127.0.0.1').pathname);
      } catch (_) {
        res.writeHead(400); res.end('bad request'); return;
      }
      if (pathname.endsWith('/')) pathname += 'index.html';
      const filePath = path.resolve(PUBLIC, '.' + pathname);
      if (!filePath.startsWith(path.resolve(PUBLIC) + path.sep)) {
        res.writeHead(403); res.end('forbidden'); return;
      }
      fs.readFile(filePath, (error, body) => {
        if (error) { res.writeHead(404); res.end('not found'); return; }
        res.writeHead(200, { 'content-type': MIME[path.extname(filePath).toLowerCase()] || 'application/octet-stream' });
        res.end(body);
      });
    });
    server.listen(0, '127.0.0.1', () => resolve(server));
  });
}

test('동기화가 읽던 위치를 바꾸면 서재 카드가 새 장으로 다시 그려진다', async () => {
  const server = await startStaticServer();
  const base = `http://127.0.0.1:${server.address().port}/`;
  const browser = await chromium.launch({ headless: true, ...(CHROME ? { executablePath: CHROME } : {}) });
  let releasePull;
  const pullGate = new Promise((resolve) => { releasePull = resolve; });
  try {
    const context = await browser.newContext({
      viewport: { width: 1440, height: 900 },
      reducedMotion: 'reduce',
      locale: 'ko-KR',
    });
    const rows = new Map([[recordFromValue(NEW_RECORD).record_id, recordFromValue(NEW_RECORD)]]);
    const recordRequests = [];
    await context.route('**/*', async (route) => {
      const request = route.request();
      const url = new URL(request.url());
      if (url.hostname !== '127.0.0.1' && url.hostname !== 'localhost') return route.abort();
      if (url.pathname === '/auth/session') {
        return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ authenticated: true, account_id: 'sub_local_library_card' }) });
      }
      if (url.pathname === '/auth/refresh') {
        return route.fulfill({ status: 401, contentType: 'application/json', body: '{}' });
      }
      if (url.pathname === '/auth/logout') {
        return route.fulfill({ status: 200, contentType: 'application/json', body: '{"ok":true}' });
      }
      if (url.pathname === '/api/bookai/records') {
        recordRequests.push(request.method());
        if (request.method() === 'GET') {
          await pullGate;
          const since = Number(url.searchParams.get('since') || 0);
          const pending = [...rows.values()]
            .filter((row) => row.updated_at > since)
            .sort((a, b) => a.updated_at - b.updated_at || a.record_id.localeCompare(b.record_id));
          return route.fulfill({
            status: 200,
            contentType: 'application/json',
            body: JSON.stringify({ records: pending, next_since: pending.length ? pending.at(-1).updated_at : since, more: false }),
          });
        }
        if (request.method() === 'POST') {
          const body = request.postDataJSON();
          let accepted = 0;
          const kept_newer = [];
          for (const row of body.records || []) {
            const old = rows.get(row.record_id);
            if (!old || row.updated_at >= old.updated_at) { rows.set(row.record_id, row); accepted++; }
            else kept_newer.push(row.record_id);
          }
          return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ accepted, kept_newer }) });
        }
      }
      return route.continue();
    });
    await context.addInitScript(({ key, value }) => {
      try {
        if (location.hostname !== '127.0.0.1') return;
        if (!localStorage.getItem(key)) localStorage.setItem(key, JSON.stringify(value));
      } catch (_) {}
    }, { key: RESUME_KEY, value: OLD_RECORD });

    const page = await context.newPage();
    const pageErrors = [];
    page.on('pageerror', (error) => pageErrors.push(error.message));
    await page.goto(base, { waitUntil: 'domcontentloaded', timeout: 30000 });
    await page.waitForSelector('#library.active', { timeout: 20000 });
    await page.waitForFunction(() => typeof window.storyMemorySyncLibraryContinueCard === 'function'
      && window.BookAISession?.isAuthenticated?.(), null, { timeout: 20000 });
    const initial = await page.evaluate(() => ({
      note: document.getElementById('libNote')?.textContent || '',
      progress: document.getElementById('libProgressText')?.textContent || '',
      open: document.getElementById('openBook')?.textContent || '',
    }));
    releasePull();
    await page.waitForFunction(() => window.BookAISync?.status?.().state === 'synced', null, { timeout: 20000 });
    await page.waitForFunction(() => (document.getElementById('libNote')?.textContent || '').includes('고린도전서 3장'), null, { timeout: 5000 }).catch(() => {});
    await page.waitForTimeout(400);
    const after = await page.evaluate(() => ({
      note: document.getElementById('libNote')?.textContent || '',
      progress: document.getElementById('libProgressText')?.textContent || '',
      open: document.getElementById('openBook')?.textContent || '',
      resumeReady: document.getElementById('openBook')?.dataset?.resumeReady || '',
    }));
    if (CAPTURE) {
      fs.mkdirSync(path.dirname(CAPTURE), { recursive: true });
      await page.screenshot({ path: CAPTURE, animations: 'disabled' });
    }
    console.log('LIBRARY_CARD_INITIAL=' + JSON.stringify(initial));
    console.log('LIBRARY_CARD_AFTER_SYNC=' + JSON.stringify(after));
    console.log('RECORD_REQUESTS=' + JSON.stringify(recordRequests));
    assert.match(initial.note, /고린도전서 1장/, '동기화 전에는 로컬의 옛 장을 보여야 한다: ' + JSON.stringify(initial));
    assert.match(after.note, /고린도전서 3장/, '동기화 뒤 서재 카드가 새 장으로 바뀌어야 한다: ' + JSON.stringify(after));
    assert.match(after.note, /2\/3쪽/, '새 읽던 위치의 쪽수를 보여야 한다: ' + JSON.stringify(after));
    assert.equal(after.resumeReady, 'true', '다시 읽기 단추가 최신 위치로 준비돼야 한다');
    assert.equal(pageErrors.length, 0, '페이지 오류: ' + pageErrors.join('; '));
    await context.close();
  } finally {
    releasePull();
    await browser.close();
    await new Promise((resolve) => server.close(resolve));
  }
});
