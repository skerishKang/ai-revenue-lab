// #10601 휴대폰 화면 두 곳: 책 이름 고르기의 줄 사이·안쪽 스크롤, 이어 보기 맨 아래 ⋯ 단추 겹침.
const { test, before, after } = require('node:test');
const assert = require('node:assert/strict');
const { chromium } = require(process.env.BOOKAI_PLAYWRIGHT || 'playwright');

const base = process.env.B61_BASE_URL;
const ACCOUNT = 'sub_bookai_10601_layout';
let browser;

before(async () => {
  assert.ok(base, 'B61_BASE_URL 이 필요합니다');
  browser = await chromium.launch({ headless: true, executablePath: process.env.B61_CHROME_PATH });
});
after(async () => browser?.close());

async function open(t, width, height, mobile) {
  const context = await browser.newContext({ viewport: { width, height }, locale: 'ko-KR', hasTouch: mobile, isMobile: mobile });
  t.after(() => context.close());
  await context.route('**/auth/session', (route) => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ authenticated: true, account_id: ACCOUNT }) }));
  await context.route('**/auth/refresh', (route) => route.fulfill({ status: 200, contentType: 'application/json', body: '{}' }));
  await context.route('**/api/bookai/records**', (route) => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ records: [], next_since: 0, more: false }) }));
  const p = await context.newPage();
  p.setDefaultTimeout(20000);
  await p.goto(base, { waitUntil: 'domcontentloaded' });
  await p.waitForFunction(() => window.BookAIReady, null, { timeout: 30000 });
  await p.evaluate(() => window.BookAIReady);
  await p.waitForTimeout(400);
  return p;
}

async function toPicker(p) {
  await p.locator('#openBook').click();
  await p.waitForSelector('#index.active');
  await p.waitForTimeout(250);
  await p.locator('#bookNamePick').click();
  await p.waitForSelector('#sm7573BookPicker');
  await p.waitForTimeout(300);
}

test('#10601 책 이름 고르기: 단추 줄 사이 6px 이상, 44px 유지, 휴대폰은 안에서 스크롤', { timeout: 120000 }, async (t) => {
  for (const [w, h, mobile] of [[390, 844, true], [1440, 900, false]]) {
    const p = await open(t, w, h, mobile);
    await toPicker(p);
    const info = await p.evaluate(() => {
      const grid = document.querySelector('.sm7573-books-grid');
      const card = document.querySelector('.sm7573-books-card');
      const body = document.querySelector('.sm7573-books-body');
      const btns = [...document.querySelectorAll('.sm7573-book-btn')];
      const rows = new Map();
      for (const b of btns) {
        const r = b.getBoundingClientRect();
        if (!rows.has(Math.round(r.top))) rows.set(Math.round(r.top), r);
      }
      const tops = [...rows.keys()].sort((a, b) => a - b);
      let minRowGap = Infinity;
      for (let i = 1; i < tops.length; i++) minRowGap = Math.min(minRowGap, tops[i] - tops[i - 1]);
      const heights = btns.map((b) => Math.round(b.getBoundingClientRect().height));
      const cs = body ? getComputedStyle(body) : null;
      return {
        count: btns.length,
        minRowGap: Number.isFinite(minRowGap) ? minRowGap : null,
        gridRowGap: grid ? parseFloat(getComputedStyle(grid).rowGap) : null,
        minHeight: Math.min(...heights),
        scrollable: body ? { overflowY: cs.overflowY, sh: body.scrollHeight, h: body.clientHeight } : null,
        cardInView: card ? card.getBoundingClientRect().bottom <= innerHeight + 0.5 : null
      };
    });
    assert.equal(info.count, 66, `${w} 66권`);
    assert.ok(info.gridRowGap >= 6, `${w} 줄 사이 ${info.gridRowGap}px (6 이상)`);
    assert.ok(info.minHeight >= 44, `${w} 단추 높이 ${info.minHeight}px`);
    assert.ok(info.cardInView, `${w} 카드가 화면 안`);
    if (mobile) {
      assert.equal(info.scrollable.overflowY, 'auto', `${w} 안쪽 스크롤`);
      assert.ok(info.scrollable.sh > info.scrollable.h, `${w} 66권이 한 화면보다 길어 안에서 스크롤 (${JSON.stringify(info.scrollable)})`);
    }
  }
});

test('#10601 이어 보기의 맨 아래: 둥근 ⋯ 단추가 다음 장 단추를 덮지 않는다', { timeout: 120000 }, async (t) => {
  for (const [w, h, mobile] of [[390, 844, true], [1440, 900, false]]) {
    const p = await open(t, w, h, mobile);
    await p.locator('#openBook').click();
    await p.waitForTimeout(500);
    if (await p.locator('body.auth-gate-open').count()) {
      await p.locator('#authGateClose').click();
      await p.waitForTimeout(300);
      await p.locator('#openBook').click();
      await p.waitForTimeout(500);
    }
    await p.waitForFunction(() => document.getElementById('reader')?.classList.contains('active') || document.getElementById('index')?.classList.contains('active'), null, { timeout: 20000 });
    if (await p.locator('#index.active').count()) {
      await p.locator('#openChapter').click();
    }
    await p.waitForSelector('#reader.active', { timeout: 30000 });
    await p.waitForSelector('#readerPageBody .verse');
    await p.waitForTimeout(800);
    if (await p.evaluate(() => readerViewMode) !== 'flow') {
      await p.locator('#smalOverflowBtn').click();
      await p.locator('.srsg-btn').click();
      await p.waitForSelector('#smReaderSettingsPanel');
      await p.locator('[data-field="viewMode"] button[data-value="flow"]').click();
      await p.waitForFunction(() => readerViewMode === 'flow');
      await p.locator('.srsg-x').click();
      await p.waitForTimeout(700);
    }
    await p.evaluate(() => {
      const inner = document.querySelector('#paper .paper-inner');
      inner.scrollTop = inner.scrollHeight;
      inner.dispatchEvent(new Event('scroll'));
    });
    await p.waitForTimeout(900);
    const geometry = await p.evaluate(() => {
      const link = document.querySelector('#readerPageBody > .sm7573-next-chapter');
      const btn = document.getElementById('smalOverflowBtn');
      if (!link || !btn) return null;
      const a = link.getBoundingClientRect(), b = btn.getBoundingClientRect();
      const overlapX = Math.min(a.right, b.right) - Math.max(a.left, b.left);
      const overlapY = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
      return { link: { l: Math.round(a.left), r: Math.round(a.right), t: Math.round(a.top), b: Math.round(a.bottom) }, btn: { l: Math.round(b.left), r: Math.round(b.right), t: Math.round(b.top), b: Math.round(b.bottom) }, overlapX, overlapY, overlap: overlapX > 0 && overlapY > 0 };
    });
    assert.ok(geometry, `${w} 다음 장 단추와 ⋯ 단추가 있음`);
    assert.equal(geometry.overlap, false, `${w} 겹침 없음 (${JSON.stringify(geometry)})`);
  }
});
