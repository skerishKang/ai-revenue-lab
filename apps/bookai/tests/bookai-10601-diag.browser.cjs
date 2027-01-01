// 임시 진단용. #10572 1440 아이네이스 0.4 경우에 저장 배치와 다시 연 배치를 찍는다.
const { test, before, after } = require('node:test');
const assert = require('node:assert/strict');
const { chromium } = require(process.env.BOOKAI_PLAYWRIGHT || 'playwright');
const base = process.env.B61_BASE_URL;
const ACCOUNT = 'sub_bookai_10601_diag';
let browser;
before(async () => { browser = await chromium.launch({ headless: true, executablePath: process.env.B61_CHROME_PATH }); });
after(async () => browser?.close());

function server() {
  const rows = new Map();
  return {
    rows,
    async install(context) {
      await context.route('**/auth/session', (r) => r.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ authenticated: true, account_id: ACCOUNT }) }));
      await context.route('**/auth/refresh', (r) => r.fulfill({ status: 200, contentType: 'application/json', body: '{}' }));
      await context.route('**/api/bookai/records**', async (route) => {
        const request = route.request(), url = new URL(request.url());
        if (request.method() === 'POST') {
          const body = request.postDataJSON();
          let accepted = 0; const kept_newer = [];
          for (const record of body.records) {
            const old = rows.get(record.record_id);
            if (!old || record.updated_at >= old.updated_at) { rows.set(record.record_id, structuredClone(record)); accepted++; } else kept_newer.push(record.record_id);
          }
          return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ accepted, kept_newer }) });
        }
        const since = Number(url.searchParams.get('since') || 0);
        const pending = [...rows.values()].filter((r) => r.updated_at > since).sort((a, b) => a.updated_at - b.updated_at);
        return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ records: pending, next_since: pending.length ? pending.at(-1).updated_at : since, more: false }) });
      });
    }
  };
}

const metrics = (p) => p.evaluate(() => {
  const inner = document.querySelector('.paper-inner');
  const box = inner.getBoundingClientRect();
  const line = box.top + 26;
  const hit = [...document.querySelectorAll('#readerPageBody [data-source-locator]')].filter((el) => { const r = el.getBoundingClientRect(); return r.height > 0 && r.bottom > line; })[0];
  const r = hit ? hit.getBoundingClientRect() : null;
  return {
    h: inner.scrollHeight, w: inner.clientWidth, v: inner.clientHeight, top: Math.round(inner.scrollTop),
    max: inner.scrollHeight - inner.clientHeight,
    ratio: Number((inner.scrollTop / Math.max(1, inner.scrollHeight - inner.clientHeight)).toFixed(4)),
    topLocator: hit ? hit.dataset.sourceLocator : null,
    topOffset: r ? Number(((line - r.top) / Math.max(1, r.height)).toFixed(3)) : null,
    sections: document.querySelectorAll('#readerPageBody .reader-flow-section').length,
    verses: document.querySelectorAll('#readerPageBody [data-source-locator]').length,
    notes: document.querySelectorAll('#readerPageBody .sm-verified-source-note').length,
    firstH: (() => { const el = document.querySelector('#readerPageBody [data-source-locator]'); return el ? Math.round(el.getBoundingClientRect().height) : null; })(),
    fontPx: getComputedStyle(document.querySelector('#readerPageBody [data-source-locator]') || document.body).fontSize,
    lh: getComputedStyle(document.querySelector('#readerPageBody [data-source-locator]') || document.body).lineHeight
  };
});

test('#10601 진단: 같은 기기에서 0.4로 저장하고 다시 열기', async (t) => {
  const srv = server();
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: 'ko-KR', reducedMotion: 'reduce' });
  t.after(() => context.close());
  await srv.install(context);
  const p = await context.newPage();
  p.setDefaultTimeout(25000);
  await p.goto(base, { waitUntil: 'domcontentloaded' });
  await p.waitForFunction(() => window.BookAIReady, null, { timeout: 40000 });
  await p.evaluate(() => window.BookAIReady);
  await p.waitForTimeout(400);
  await p.evaluate(() => { setReaderContext({ kind: 'book', book: '아이네이스', unitOrdinal: 1 }); showScreen('reader'); });
  await p.waitForFunction(() => {
    const s = typeof __smDynamicReaderState !== 'undefined' ? __smDynamicReaderState : null;
    return !!(s && (s.mode === 'static' || s.mode === 'remote') && Array.isArray(s.passages) && s.passages.length > 0);
  }, null, { timeout: 40000 });
  await p.waitForSelector('#readerPageBody .verse', { timeout: 40000 });
  await p.waitForTimeout(400);
  await p.evaluate(() => applyReaderViewMode('flow'));
  await p.waitForFunction(() => readerViewMode === 'flow' && document.querySelectorAll('#readerPageBody .reader-flow-section').length > 0, null, { timeout: 25000 });
  await p.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => r()))));
  await p.waitForTimeout(300);
  await p.evaluate(() => {
    const inner = document.querySelector('.paper-inner');
    const max = Math.max(1, inner.scrollHeight - inner.clientHeight);
    inner.scrollTop = max * 0.4;
    inner.dispatchEvent(new Event('scroll'));
  });
  await p.waitForTimeout(700);
  await p.evaluate(() => saveReaderProgress());
  await p.waitForTimeout(300);
  const savedMetrics = await metrics(p);
  const savedRecord = await p.evaluate(() => {
    const content = storyMemoryResolveContent('아이네이스');
    const row = storyMemoryInferResumeRecord(content, null);
    return row ? { scrollRatio: row.scrollRatio, flowAnchorLocator: row.flowAnchorLocator, flowAnchorOffset: row.flowAnchorOffset, flowLayoutHeight: row.flowLayoutHeight, flowLayoutWidth: row.flowLayoutWidth, flowLayoutViewport: row.flowLayoutViewport, canonicalLocator: row.canonicalLocator } : null;
  });
  console.log('#10601 DIAG 저장 ' + JSON.stringify({ savedMetrics, savedRecord }));
  await p.$eval('#readerLibrary', (el) => el.click());
  await p.waitForFunction(() => document.getElementById('library')?.classList.contains('active'), null, { timeout: 20000 });
  await p.waitForTimeout(400);
  await p.reload({ waitUntil: 'domcontentloaded' });
  await p.waitForFunction(() => window.BookAIReady, null, { timeout: 40000 });
  await p.evaluate(() => window.BookAIReady);
  await p.waitForTimeout(400);
  await p.evaluate(() => {
    const idx = BOOKS.findIndex((b) => b.title === '아이네이스');
    const markers = [...document.querySelectorAll('#markers .marker')];
    if (idx >= 0 && markers[idx]) markers[idx].click();
  });
  await p.waitForTimeout(400);
  await p.waitForFunction(() => /계속 읽기/.test(document.getElementById('openBook')?.textContent || ''), null, { timeout: 15000 }).catch(() => {});
  await p.$eval('#openBook', (el) => el.click());
  await p.waitForFunction(() => {
    const reader = document.getElementById('reader');
    const s = typeof __smDynamicReaderState !== 'undefined' ? __smDynamicReaderState : null;
    return !!(reader && reader.classList.contains('active') && s && (s.mode === 'static' || s.mode === 'remote') && document.querySelectorAll('#readerPageBody .verse').length > 0);
  }, null, { timeout: 40000 });
  await p.waitForFunction(() => document.querySelectorAll('#readerPageBody .reader-flow-section').length > 0, null, { timeout: 15000 }).catch(() => {});
  await p.waitForTimeout(900);
  const openedMetrics = await metrics(p);
  const openedRecord = await p.evaluate(() => {
    const content = storyMemoryResolveContent('아이네이스');
    const row = storyMemoryInferResumeRecord(content, null);
    return row ? { scrollRatio: row.scrollRatio, flowAnchorLocator: row.flowAnchorLocator, flowAnchorOffset: row.flowAnchorOffset, flowLayoutHeight: row.flowLayoutHeight } : null;
  });
  console.log('#10601 DIAG 열기 ' + JSON.stringify({ openedMetrics, openedRecord }));
  assert.ok(true);
});
