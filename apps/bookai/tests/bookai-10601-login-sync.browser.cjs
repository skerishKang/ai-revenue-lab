// #10601 로그인한 상태의 이어 읽기·로그아웃 정리. 로컬 정적 서버 + 흉내 기록 API만 쓴다(키 없음).
const { test, before, after } = require('node:test');
const assert = require('node:assert/strict');
const { chromium } = require(process.env.BOOKAI_PLAYWRIGHT || 'playwright');

const base = process.env.B61_BASE_URL;
const ACCOUNT = 'sub_bookai_10601';
let browser;

before(async () => {
  assert.ok(base, 'B61_BASE_URL 이 필요합니다');
  browser = await chromium.launch({ headless: true, executablePath: process.env.B61_CHROME_PATH });
});
after(async () => browser?.close());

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
    }
  };
}

async function open(t, { width = 1440, height = 900, mobile = false } = {}) {
  const context = await browser.newContext({ viewport: { width, height }, locale: 'ko-KR', hasTouch: mobile, isMobile: mobile });
  t.after(() => context.close());
  const p = await context.newPage();
  p.setDefaultTimeout(20000);
  return { context, p };
}

async function ready(p) {
  await p.waitForFunction(() => window.BookAIReady, null, { timeout: 30000 });
  await p.evaluate(() => window.BookAIReady);
  await p.waitForTimeout(300);
}

async function gotoChapter(p, chapter) {
  const label = await p.evaluate(() => __smCurrentReaderLabel);
  if (label === `창세기 ${chapter}장`) return;
  await p.locator('#v2ChapterChip').click();
  await p.waitForSelector('#sm7573ChapterGrid');
  if (!String(label).startsWith('창세기')) {
    await p.locator('.sm7573-grid-otherbooks').click();
    await p.waitForSelector('#index.active');
    await p.locator('#bookNamePick').click();
    await p.waitForSelector('#sm7573BookPicker');
    await p.locator('.sm7573-book-btn', { hasText: '창세기' }).first().click();
    await p.waitForSelector('#sm7573ChapterGrid');
  }
  await p.locator('#sm7573ChapterGrid .sm7573-grid-cell').nth(chapter - 1).click();
  await p.waitForFunction((l) => __smCurrentReaderLabel === l, `창세기 ${chapter}장`, { timeout: 20000 });
  await p.waitForTimeout(800);
}

async function openBible(p, chapter, mode) {
  await p.locator('#openBook').click();
  await p.waitForTimeout(500);
  if (await p.locator('body.auth-gate-open').count()) {
    await p.locator('#authGateClose').click();
    await p.waitForTimeout(300);
    await p.locator('#openBook').click();
    await p.waitForTimeout(500);
  }
  await p.waitForFunction(() => document.getElementById('reader')?.classList.contains('active') || document.getElementById('index')?.classList.contains('active'), null, { timeout: 20000 });
  if (await p.locator('#index.active').count()) await p.locator('#openChapter').click();
  await p.waitForSelector('#reader.active', { timeout: 30000 });
  await p.waitForSelector('#readerPageBody .verse');
  await p.waitForTimeout(700);
  await gotoChapter(p, chapter);
  if (mode && await p.evaluate(() => readerViewMode) !== mode) {
    await p.locator('#smalOverflowBtn').click();
    await p.locator('.srsg-btn').click();
    await p.waitForSelector('#smReaderSettingsPanel');
    await p.locator(`[data-field="viewMode"] button[data-value="${mode}"]`).click();
    await p.waitForFunction((m) => readerViewMode === m, mode);
    await p.locator('.srsg-x').click();
    await p.waitForTimeout(500);
  }
}

const sync = (p) => p.evaluate(() => BookAISync.syncNow());

test('#10601 새로 열 때 되살린 옛 세션이 더 새 이어 읽기 기록을 덮지 않는다', { timeout: 180000 }, async (t) => {
  const srv = server();
  const B = await open(t);
  await srv.install(B.context);
  await B.p.goto(base, { waitUntil: 'domcontentloaded' }); await ready(B.p);
  // B가 창세기 3장을 읽는다(이 기기의 옛 세션).
  await openBible(B.p, 3, 'page');
  await B.p.locator('#pageTurnNext').click();
  await B.p.waitForTimeout(1200);
  await sync(B.p);
  // 다른 기기(A)가 더 나중에 창세기 4장을 이어 보기로 읽는다.
  const A = await open(t);
  await srv.install(A.context);
  await A.p.goto(base, { waitUntil: 'domcontentloaded' }); await ready(A.p);
  await openBible(A.p, 4, 'flow');
  await A.p.evaluate(() => {
    const inner = document.querySelector('#paper .paper-inner');
    inner.scrollTop = Math.round((inner.scrollHeight - inner.clientHeight) * 0.4);
    inner.dispatchEvent(new Event('scroll'));
  });
  await A.p.waitForTimeout(1500);
  await sync(A.p);
  // B가 다시 열면 A의 더 새 기록으로 열려야 한다.
  await B.p.reload({ waitUntil: 'domcontentloaded' }); await ready(B.p);
  await sync(B.p);
  await B.p.locator('#openBook').click();
  await B.p.waitForTimeout(400);
  if (await B.p.locator('#index.active').count()) await B.p.locator('#openChapter').click();
  await B.p.waitForSelector('#reader.active');
  await B.p.waitForTimeout(1200);
  const state = await B.p.evaluate(() => ({ label: __smCurrentReaderLabel, mode: readerViewMode }));
  assert.equal(state.label, '창세기 4장', `기대값: 다른 기기의 더 새 자리 (${JSON.stringify(state)})`);
  assert.equal(state.mode, 'flow', `기대값: 이어 보기 유지 (${JSON.stringify(state)})`);
});

test('#10601 로그아웃하면 이 기기의 그 사람 기록이 지워지고 다시 로그인하면 서버에서 돌아온다', { timeout: 180000 }, async (t) => {
  const srv = server();
  const { context, p } = await open(t);
  await srv.install(context);
  await p.goto(base, { waitUntil: 'domcontentloaded' }); await ready(p);
  await openBible(p, 5, 'page');
  await p.locator('#memoryRailTab').click();
  await p.waitForSelector('#userMemoryList');
  await p.locator('#newFreeNote').click();
  await p.locator('#memoryNoteInput').fill('점검 261227 로그아웃 시험 메모');
  await p.locator('#saveMemoryNote').click();
  await p.waitForTimeout(800);
  await sync(p);
  const before = await p.evaluate(async () => { await BookAILocalDB.flush(); return (JSON.parse(BookAIStorage.getItem('storymemory.userMemories.v1') || '[]')).some((m) => String(m.body || '').includes('로그아웃 시험 메모')); });
  assert.equal(before, true, '기대값: 로그인 상태에서 메모가 이 기기에 있음');
  assert.equal(srv.rows.size > 0, true, '기대값: 서버에 기록이 올라감');

  // 화면의 로그아웃 단추로 나간다.
  await p.goto(base, { waitUntil: 'domcontentloaded' }); await ready(p);
  await p.locator('#todayEntry').click({ force: true });
  await p.waitForSelector('#today.active', { timeout: 15000 });
  await p.waitForTimeout(400);
  await p.locator('#todayCloudButton').click({ force: true });
  await p.waitForFunction(() => document.body.classList.contains('auth-gate-open'), null, { timeout: 10000 });
  await p.locator('#authGatePrimary').click();
  await p.waitForFunction(() => !window.BookAISession?.isAuthenticated(), null, { timeout: 20000 });
  await p.waitForTimeout(1200);
  const cleared = await p.evaluate(async () => {
    await BookAILocalDB.flush();
    return {
      memories: JSON.parse(BookAIStorage.getItem('storymemory.userMemories.v1') || '[]').length,
      records: (await BookAILocalDB.listRecords()).length
    };
  });
  assert.equal(cleared.memories, 0, `기대값: 로그아웃하면 이 기기의 메모가 지워짐 (${JSON.stringify(cleared)})`);
  assert.equal(cleared.records, 0, `기대값: 로그아웃하면 이 기기의 기록이 지워짐 (${JSON.stringify(cleared)})`);

  // 다시 로그인하면 서버 기록이 돌아온다.
  srv.state.signedIn = true;
  await p.reload({ waitUntil: 'domcontentloaded' }); await ready(p);
  await sync(p);
  const back = await p.evaluate(async () => { await BookAILocalDB.flush(); return (JSON.parse(BookAIStorage.getItem('storymemory.userMemories.v1') || '[]')).some((m) => String(m.body || '').includes('로그아웃 시험 메모')); });
  assert.equal(back, true, '기대값: 다시 로그인하면 서버 기록이 그대로 돌아옴');
});
