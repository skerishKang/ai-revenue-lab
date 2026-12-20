// 북AI 30일 휴지통 브라우저 시험: 로컬 정적 서버 + 가짜 기록 API만 쓴다.
const test = require('node:test');
const assert = require('node:assert/strict');
const crypto = require('node:crypto');
const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');
const { chromium } = require(process.env.BOOKAI_PLAYWRIGHT || 'playwright');

const PUBLIC = path.join(__dirname, '..', 'public');
const CHROME = process.env.BOOKAI_CHROME_PATH || undefined;
const DAY = 86400000;
const MIME = { '.html': 'text/html; charset=utf-8', '.js': 'text/javascript; charset=utf-8', '.mjs': 'text/javascript; charset=utf-8', '.css': 'text/css; charset=utf-8', '.json': 'application/json; charset=utf-8', '.png': 'image/png', '.svg': 'image/svg+xml', '.ico': 'image/x-icon', '.woff': 'font/woff', '.woff2': 'font/woff2', '.ttf': 'font/ttf' };

let browser;
test.before(async () => { browser = await chromium.launch({ headless: true, ...(CHROME ? { executablePath: CHROME } : {}) }); });
test.after(async () => { await browser?.close(); });

function startServer() {
  return new Promise((resolve) => {
    const server = http.createServer((req, res) => {
      let p;
      try { p = decodeURIComponent(new URL(req.url, 'http://127.0.0.1').pathname); } catch (_) { res.writeHead(400); res.end(); return; }
      if (p.endsWith('/')) p += 'index.html';
      const file = path.resolve(PUBLIC, '.' + p);
      if (!file.startsWith(path.resolve(PUBLIC) + path.sep)) { res.writeHead(403); res.end(); return; }
      fs.readFile(file, (err, body) => {
        if (err) { res.writeHead(404); res.end('not found'); return; }
        res.writeHead(200, { 'content-type': MIME[path.extname(file).toLowerCase()] || 'application/octet-stream' });
        res.end(body);
      });
    });
    server.listen(0, '127.0.0.1', () => resolve(server));
  });
}

function fakeRowsApi(rows) {
  function merge(incoming) {
    let accepted = 0; const kept_newer = [];
    for (const row of incoming || []) {
      let stored = JSON.parse(JSON.stringify(row));
      if (stored.payload && stored.payload.purged === true) {
        stored.payload = { _bookai: stored.payload._bookai || {}, purged: true };
        stored.deleted = true;
      }
      const old = rows.get(stored.record_id);
      if (!old) { rows.set(stored.record_id, stored); accepted++; continue; }
      if (stored.updated_at > old.updated_at) { rows.set(stored.record_id, stored); accepted++; }
      else if (old.updated_at > stored.updated_at) kept_newer.push(stored.record_id);
      else accepted++;
    }
    return { accepted, kept_newer };
  }
  return { merge };
}

async function openPage(rows, opts = {}) {
  const server = await startServer();
  const base = `http://127.0.0.1:${server.address().port}/`;
  const context = await browser.newContext({ viewport: opts.viewport || { width: 1440, height: 900 }, reducedMotion: 'reduce', locale: 'ko-KR' });
  const api = fakeRowsApi(rows);
  await context.route('**/*', async (route) => {
    const req = route.request(), url = new URL(req.url());
    if (url.hostname !== '127.0.0.1' && url.hostname !== 'localhost') return route.abort();
    if (url.pathname === '/auth/session') return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ authenticated: true, account_id: 'sub_local_trash' }) });
    if (url.pathname === '/auth/refresh') return route.fulfill({ status: 401, contentType: 'application/json', body: '{}' });
    if (url.pathname === '/auth/logout') return route.fulfill({ status: 200, contentType: 'application/json', body: '{"ok":true}' });
    if (url.pathname === '/api/bookai/records') {
      if (req.method() === 'GET') {
        const since = Number(url.searchParams.get('since') || 0), limit = Math.max(1, Number(url.searchParams.get('limit') || 500));
        const pending = [...rows.values()].filter(r => r.updated_at > since).sort((a, b) => a.updated_at - b.updated_at || a.record_id.localeCompare(b.record_id));
        const page = pending.slice(0, limit);
        return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ records: page, next_since: page.length ? page.at(-1).updated_at : since, more: pending.length > page.length }) });
      }
      if (req.method() === 'POST') {
        return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(api.merge(req.postDataJSON().records)) });
      }
    }
    return route.continue();
  });
  const page = await context.newPage();
  const errors = [];
  page.on('pageerror', (e) => errors.push(e.message));
  page.on('dialog', async (d) => { errors.push('unexpected dialog: ' + d.message()); await d.dismiss(); });
  await page.goto(base, { waitUntil: 'domcontentloaded', timeout: 30000 });
  await boot(page);
  return { context, page, server, errors };
}

async function boot(page) {
  await page.waitForFunction(() => !!window.BookAIReady, null, { timeout: 40000 });
  await page.evaluate(() => window.BookAIReady);
  await page.waitForFunction(() => !document.body.innerText.includes('열고 있습니다'), null, { timeout: 30000 });
  await page.waitForFunction(() => window.BookAISession?.isAuthenticated?.() === true, null, { timeout: 20000 });
  await page.waitForFunction(() => !!window.BookAITrash && !!document.getElementById('mobileDock'), null, { timeout: 20000 });
  await page.waitForFunction(() => window.BookAISync?.status?.().state === 'synced', null, { timeout: 20000 }).catch(() => {});
  await page.waitForTimeout(350);
}

async function openReader(page) {
  await page.evaluate(() => openStoredMemoryContext('고린도전서 3장'));
  await page.waitForFunction(() => document.getElementById('reader')?.classList.contains('active') === true, null, { timeout: 15000 });
  await page.waitForFunction(() => document.querySelectorAll('#readerPageBody .verse').length > 0, null, { timeout: 25000 });
  await page.waitForFunction(() => window.storyMemoryIsAuthoritativeReaderMode?.() === true, null, { timeout: 15000 }).catch(() => {});
  await page.waitForTimeout(500);
}

async function openMemoryPanel(page) {
  if (await page.locator('#newFreeNote').isVisible()) return;
  await page.locator('#memoryRailTab').click();
  await page.waitForFunction(() => document.getElementById('newFreeNote')?.getClientRects().length > 0, null, { timeout: 10000 });
  await page.waitForTimeout(250);
}

async function createNote(page, body, title = '') {
  await openMemoryPanel(page);
  await page.locator('#newFreeNote').click();
  await page.waitForFunction(() => document.getElementById('memoryNoteComposer').classList.contains('open'), null, { timeout: 10000 });
  await page.locator('#memoryNoteInput').fill(body);
  await page.locator('#saveMemoryNote').click();
  await page.waitForFunction((text) => Array.from(document.querySelectorAll('#userMemoryList .user-memory-entry')).some(e => e.innerText.includes(text)), body, { timeout: 10000 });
  await page.evaluate(() => BookAILocalDB.flush());
  return await page.evaluate((text) => {
    const list = JSON.parse(BookAIStorage.getItem('storymemory.userMemories.v1') || '[]');
    return list.find(m => m.body === text)?.id || null;
  }, body);
}

async function syncNow(page) {
  await page.evaluate(async () => { await BookAILocalDB.flush(); await BookAISync.syncNow(); await BookAILocalDB.flush(); });
  await page.waitForTimeout(120);
}

async function deleteMemoryRow(page, text) {
  const row = page.locator('#userMemoryList .user-memory-entry').filter({ hasText: text }).first();
  await row.scrollIntoViewIfNeeded();
  await row.getByTitle('삭제', { exact: true }).click();
  await page.waitForTimeout(150);
}

async function openTrashPanel(page) {
  if (!(await page.locator('#memoryTrashPanel').isVisible())) {
    await page.locator('#memoryTrashOpen').click();
  }
  await page.waitForFunction(() => document.getElementById('memoryTrashPanel')?.hidden === false, null, { timeout: 10000 });
  await page.waitForTimeout(200);
}

async function closeTrashPanel(page) {
  if (await page.locator('#memoryTrashPanel').isVisible()) await page.locator('#memoryTrashClose').click();
  await page.waitForTimeout(150);
}

async function waitFor(fn, timeout = 6000, label = 'condition') {
  const end = Date.now() + timeout;
  while (Date.now() < end) { if (await fn()) return; await new Promise(r => setTimeout(r, 80)); }
  throw new Error('Timed out: ' + label);
}

function recordSummary(rows) { return [...rows.values()]; }

test('지우기→휴지통 표시·안내 줄 되돌리기, 지운 것은 목록·개수·검색에서 빠진다', async () => {
  const rows = new Map();
  const { page, context, server, errors } = await openPage(rows);
  try {
    await openReader(page);
    const noteText = '휴지통 시험 메모 A';
    await createNote(page, noteText);
    await syncNow(page);
    await deleteMemoryRow(page, noteText);
    const toast = page.locator('#bookaiTrashToast');
    await toast.waitFor({ state: 'visible', timeout: 5000 });
    const toastText = await toast.innerText();
    assert.match(toastText, /휴지통 시험 메모 A/);
    assert.match(toastText, /휴지통으로 옮겼어요/);
    assert.match(toastText, /되돌리기/);
    assert.equal(await page.locator('#userMemoryList').innerText().then(t => t.includes(noteText)), false, '목록에서 빠져야 한다');
    await page.locator('#memorySearchInput').fill(noteText);
    await page.waitForTimeout(200);
    assert.equal(await page.locator('.memory-rail').innerText().then(t => t.includes(noteText)), false, '검색에도 나오면 안 된다');
    await page.locator('#memorySearchInput').fill('');
    await openTrashPanel(page);
    const item = page.locator('#memoryTrashList .memory-trash-item').filter({ hasText: noteText }).first();
    await item.waitFor({ timeout: 5000 });
    const itemText = await item.innerText();
    assert.match(itemText, /지운 날/);
    assert.match(itemText, /일 남음/);
    assert.match(itemText, /되돌리기/);
    assert.match(itemText, /완전히 지우기/);
    assert.equal(await page.locator('#memoryTrashList .memory-trash-item').count(), 1);
    assert.equal(await page.locator('#memoryTrashOpen').getAttribute('aria-label'), '휴지통 열기');
    // 안내 줄의 되돌리기
    await page.locator('#bookaiTrashToastAction').click();
    await waitFor(async () => (await page.evaluate(async () => { await BookAILocalDB.flush(); return JSON.parse(BookAIStorage.getItem('storymemory.userMemories.v1') || '[]').some(m => m.body === '휴지통 시험 메모 A'); })), 5000, 'toast undo restores note');
    await waitFor(async () => (await page.locator('#memoryTrashList .memory-trash-item').count()) === 0, 5000, 'trash empty after undo');
    await closeTrashPanel(page);
    assert.equal(await page.locator('#userMemoryList').innerText().then(t => t.includes('휴지통 시험 메모 A')), true, '되돌린 메모가 목록에 돌아와야 한다');
    // 단건 삭제에는 확인창이 없어야 하고, 휴지통 비우기 확인창에는 개수가 있어야 한다.
    await deleteMemoryRow(page, '휴지통 시험 메모 A');
    assert.equal(await page.locator('#bookaiTrashConfirm').isVisible(), false, '단건 삭제에는 확인창이 없어야 한다');
    await openTrashPanel(page);
    await page.locator('#memoryTrashEmpty').click();
    const emptyConfirm = page.locator('#bookaiTrashConfirm');
    await emptyConfirm.waitFor({ state: 'visible', timeout: 5000 });
    assert.match(await emptyConfirm.innerText(), /휴지통의 기록 1개/);
    await emptyConfirm.locator('#bookaiTrashConfirmOk').click();
    await waitFor(async () => (await page.locator('#memoryTrashList .memory-trash-item').count()) === 0, 5000, 'empty trash clears list');
    const gone = await page.evaluate(() => JSON.parse(BookAIStorage.getItem('storymemory.userMemories.v1') || '[]').some(m => m.body === '휴지통 시험 메모 A'));
    assert.equal(gone, false);
    assert.deepEqual(errors, []);
  } finally { await context.close(); server.close(); }
});

test('두 번째 브라우저: 휴지통 되돌리기는 다시 나타나고 완전히 지우기는 전파된다', async () => {
  const rows = new Map();
  const A = await openPage(rows), B = await openPage(rows);
  try {
    const noteText = '다른 기기 메모';
    await openReader(A.page); await openReader(B.page);
    await createNote(A.page, noteText);
    const noteId = await A.page.evaluate(() => JSON.parse(BookAIStorage.getItem('storymemory.userMemories.v1') || '[]').find(m => m.body === '다른 기기 메모').id);
    await syncNow(A.page);
    await syncNow(B.page);
    await openMemoryPanel(B.page);
    await waitFor(async () => (await B.page.locator('#userMemoryList').innerText()).includes(noteText), 5000, 'B receives note');
    // A 지우기 → B에서 목록에서 사라지고 B 휴지통 목록에 나타남
    await deleteMemoryRow(A.page, noteText);
    await syncNow(A.page);
    await syncNow(B.page);
    await waitFor(async () => !(await B.page.locator('#userMemoryList').innerText()).includes(noteText), 5000, 'B removes deleted note');
    await openTrashPanel(B.page);
    await waitFor(async () => (await B.page.locator('#memoryTrashList .memory-trash-item').count()) === 1, 5000, 'B sees trash item');
    await closeTrashPanel(B.page);
    // A 휴지통에서 되돌리기 → B에 같은 id로 다시 나타남
    await openTrashPanel(A.page);
    await A.page.locator('#memoryTrashList .memory-trash-item').first().locator('[data-trash-restore]').click();
    await waitFor(async () => (await A.page.locator('#memoryTrashList .memory-trash-item').count()) === 0, 5000, 'A trash emptied by restore');
    await syncNow(A.page);
    await syncNow(B.page);
    await waitFor(async () => (await B.page.locator('#userMemoryList').innerText()).includes(noteText), 5000, 'B sees restored note');
    const restoredId = await B.page.evaluate(() => JSON.parse(BookAIStorage.getItem('storymemory.userMemories.v1') || '[]').find(m => m.body === '다른 기기 메모')?.id);
    assert.equal(restoredId, noteId, '복원은 같은 id로 돌아와야 한다');
    // 다시 지우고 A에서 완전히 지우기 → 서버 원문 제거 + B에도 없음
    await closeTrashPanel(A.page);
    await openMemoryPanel(A.page);
    await deleteMemoryRow(A.page, noteText);
    await openTrashPanel(A.page);
    await A.page.locator('#memoryTrashList .memory-trash-item').first().locator('[data-trash-purge]').click();
    const confirm = A.page.locator('#bookaiTrashConfirm');
    await confirm.waitFor({ state: 'visible', timeout: 5000 });
    const confirmText = await confirm.innerText();
    assert.match(confirmText, /다른 기기 메모/);
    assert.match(confirmText, /완전히 지우기/);
    await confirm.locator('#bookaiTrashConfirmOk').click();
    await waitFor(async () => (await A.page.locator('#memoryTrashList .memory-trash-item').count()) === 0, 5000, 'A trash empty after purge');
    await syncNow(A.page);
    assert.equal([...rows.values()].some(r => JSON.stringify(r).includes(noteText)), false, '서버에 원문이 남으면 안 된다');
    const marker = [...rows.values()].find(r => r.deleted === true && r.payload?.purged === true);
    assert.ok(marker, '서버에 purged 표식이 있어야 한다');
    await syncNow(B.page);
    await waitFor(async () => !(await B.page.locator('#userMemoryList').innerText()).includes(noteText), 5000, 'B removes purged note');
    await openTrashPanel(B.page);
    await waitFor(async () => (await B.page.locator('#memoryTrashList .memory-trash-item').count()) === 0, 5000, 'B trash has no purged entry');
    const bRecords = await B.page.evaluate(async () => await BookAILocalDB.listRecords());
    assert.equal(JSON.stringify(bRecords).includes(noteText), false, 'B 로컬에도 원문이 남으면 안 된다');
    assert.deepEqual(A.errors, []); assert.deepEqual(B.errors, []);
  } finally { await A.context.close(); await B.context.close(); A.server.close(); B.server.close(); }
});

test('책갈피는 책갈피+메모 묶음으로 같은 id 복원, 예전 annotations.v2도 같은 휴지통', async () => {
  const rows = new Map();
  const { page, context, server, errors } = await openPage(rows);
  try {
    await openReader(page);
    const before = await page.evaluate(() => {
      const reader = document.getElementById('reader');
      if (!reader) return null;
      window.__smAnnotationLayerV1.toggleBookmark();
      return true;
    });
    assert.ok(before);
    await page.evaluate(() => BookAILocalDB.flush());
    const added = await page.evaluate(() => ({
      anns: JSON.parse(BookAIStorage.getItem('storymemory.annotations.v1') || '{"items":[]}').items,
      mems: JSON.parse(BookAIStorage.getItem('storymemory.userMemories.v1') || '[]'),
    }));
    const ann = added.anns.find(x => x.kind === 'bookmark'), mem = added.mems.find(x => x.subtype === 'bookmark');
    assert.ok(ann && mem, '책갈피 항목과 책갈피 메모가 생겨야 한다');
    // 즉시 실행 취소도 같은 id로 둘 다 돌아와야 한다.
    await page.evaluate(() => window.__smAnnotationLayerV1.toggleBookmark());
    await page.waitForTimeout(120);
    await page.evaluate(() => window.__smAnnotationLayerV1.undo());
    await page.waitForTimeout(180);
    const undone = await page.evaluate(() => ({
      anns: JSON.parse(BookAIStorage.getItem('storymemory.annotations.v1') || '{"items":[]}').items,
      mems: JSON.parse(BookAIStorage.getItem('storymemory.userMemories.v1') || '[]'),
    }));
    assert.ok(undone.anns.some(x => x.id === ann.id && x.kind === 'bookmark'), '즉시 실행 취소 책갈피 id');
    assert.ok(undone.mems.some(x => x.id === mem.id && x.subtype === 'bookmark'), '즉시 실행 취소 책갈피 메모 id');
    await page.evaluate(() => window.__smAnnotationLayerV1.toggleBookmark());
    await page.waitForTimeout(180);
    const toast = await page.locator('#bookaiTrashToast').innerText();
    assert.match(toast, /책갈피/); assert.match(toast, /되돌리기/);
    await openMemoryPanel(page);
    await openTrashPanel(page);
    assert.equal(await page.locator('#memoryTrashList .memory-trash-item').count(), 1, '책갈피와 메모는 한 묶음이어야 한다');
    await page.locator('#memoryTrashList [data-trash-restore]').click();
    await waitFor(async () => (await page.locator('#memoryTrashList .memory-trash-item').count()) === 0, 5000, 'bookmark bundle restored');
    const after = await page.evaluate(() => ({
      anns: JSON.parse(BookAIStorage.getItem('storymemory.annotations.v1') || '{"items":[]}').items,
      mems: JSON.parse(BookAIStorage.getItem('storymemory.userMemories.v1') || '[]'),
    }));
    assert.ok(after.anns.some(x => x.id === ann.id && x.kind === 'bookmark'), '책갈피 id가 같아야 한다');
    assert.ok(after.mems.some(x => x.id === mem.id && x.subtype === 'bookmark'), '책갈피 메모 id가 같아야 한다');
    await closeTrashPanel(page);
    // 예전 annotations.v2 삭제 경로
    const legacyId = await page.evaluate(() => {
      const ann = recordAnnotation('hl-yellow', '레거시 표시 시험', { page: 0, verse: '1', source: '고린도전서 3장 · 1절' });
      return ann && ann.id;
    });
    assert.ok(legacyId);
    await page.waitForTimeout(120);
    await page.evaluate((id) => deleteAnnotation(id), legacyId);
    await page.waitForTimeout(180);
    assert.match(await page.locator('#bookaiTrashToast').innerText(), /레거시 표시 시험/);
    await openMemoryPanel(page);
    await openTrashPanel(page);
    await waitFor(async () => (await page.locator('#memoryTrashList').innerText()).includes('레거시 표시 시험'), 5000, 'legacy annotation in trash');
    await page.locator('#memoryTrashList .memory-trash-item').filter({ hasText: '레거시 표시 시험' }).locator('[data-trash-restore]').click();
    await waitFor(async () => !(await page.locator('#memoryTrashList').innerText()).includes('레거시 표시 시험'), 5000, 'legacy annotation restored');
    const legacyBack = await page.evaluate(() => JSON.parse(BookAIStorage.getItem('storymemory.annotations.v2') || '[]').map(a => a.id));
    assert.ok(legacyBack.includes(legacyId), '예전 표시도 같은 휴지통에서 복원돼야 한다');
    assert.deepEqual(errors, []);
  } finally { await context.close(); server.close(); }
});

test('30일 지난 묘비는 로컬에서 지워지고 활성 기록은 남는다(시계 조작)', async () => {
  const rows = new Map();
  const { page, context, server, errors } = await openPage(rows);
  try {
    await openReader(page); await openMemoryPanel(page);
    const deadText = '30일 지난 묘비 시험', liveText = '살아 있는 메모';
    await createNote(page, deadText);
    await createNote(page, liveText);
    await deleteMemoryRow(page, deadText);
    await page.evaluate(() => BookAILocalDB.flush());
    const tomb = await page.evaluate(async () => (await BookAILocalDB.listRecords()).find(r => r.deleted === true && JSON.stringify(r.payload).includes('30일 지난 묘비 시험')));
    assert.ok(tomb, '묘비가 있어야 한다');
    const kept = await page.evaluate(async (at) => await window.BookAITrash.cleanupLocal(at), tomb.updated_at + 29 * 86400000);
    assert.equal(kept.purged, 0, '29일에는 아직 남는다');
    const removed = await page.evaluate(async (at) => await window.BookAITrash.cleanupLocal(at), tomb.updated_at + 31 * 86400000);
    assert.equal(removed.purged, 1, '31일 뒤 묘비가 지워져야 한다');
    const records = await page.evaluate(async () => await BookAILocalDB.listRecords());
    assert.equal(records.some(r => r.record_id === tomb.record_id), false, '만료 묘비가 RECORDS에서 사라져야 한다');
    assert.equal(records.some(r => r.deleted === false && JSON.stringify(r.payload).includes(liveText)), true, '활성 기록은 남아야 한다');
    // 30일 지난 복원 전 자동 백업도 같은 정리에서 사라진다.
    await page.evaluate(async (now) => {
      BookAIStorage.setItem(window.BookAITrash.autoBackupKey, JSON.stringify({ version: 1, createdAt: now - 31 * 86400000, expiresAt: now - 86400000, snapshot: { format: 'storymemory-backup', version: 1, data: {} } }));
      await BookAILocalDB.flush();
    }, tomb.updated_at);
    await page.evaluate(async (at) => await window.BookAITrash.cleanupLocal(at), tomb.updated_at);
    assert.equal(await page.evaluate(() => BookAIStorage.getItem(window.BookAITrash.autoBackupKey)), null, '만료 자동 백업은 지워져야 한다');
    assert.deepEqual(errors, []);
  } finally { await context.close(); server.close(); }
});

test('백업 복원: 사실대로 확인·복원 전 자동 백업·빠진 항목 휴지통·복원 되돌리기', async () => {
  const rows = new Map();
  const { page, context, server, errors } = await openPage(rows);
  try {
    await openReader(page);
    await createNote(page, '복원 전 메모');
    await syncNow(page);
    const backupItem = { id: 'mem-backup-1', seq: 1, kind: 'note', context: '고린도전서 3장', page: 1, source: '고린도전서 3장 · 페이지 2', quote: '', body: '백업 메모', title: '백업 메모', question: '', createdAt: Date.now() + 10, updatedAt: Date.now() + 10 };
    const backup = { format: 'storymemory-backup', version: 1, data: { 'storymemory.userMemories.v1': JSON.stringify([backupItem]) } };
    const input = page.locator('#smBackupFile');
    await input.setInputFiles({ name: 'backup.json', mimeType: 'application/json', buffer: Buffer.from(JSON.stringify(backup)) });
    const confirm = page.locator('#bookaiTrashConfirm');
    await confirm.waitFor({ state: 'visible', timeout: 5000 });
    const text = await confirm.innerText();
    assert.match(text, /모든 기기의 기록이 바뀝니다/);
    assert.match(text, /바뀌는 항목 2개/);
    await confirm.locator('#bookaiTrashConfirmCancel').click();
    assert.equal(await page.evaluate(() => JSON.parse(BookAIStorage.getItem('storymemory.userMemories.v1') || '[]').some(m => m.body === '복원 전 메모')), true, '취소하면 그대로여야 한다');
    await input.setInputFiles({ name: 'backup.json', mimeType: 'application/json', buffer: Buffer.from(JSON.stringify(backup)) });
    await confirm.waitFor({ state: 'visible', timeout: 5000 });
    await Promise.all([
      page.waitForNavigation({ waitUntil: 'domcontentloaded', timeout: 30000 }),
      confirm.locator('#bookaiTrashConfirmOk').click(),
    ]);
    await boot(page);
    const after = await page.evaluate(() => ({
      mems: JSON.parse(BookAIStorage.getItem('storymemory.userMemories.v1') || '[]').map(m => m.body),
      auto: JSON.parse(BookAIStorage.getItem('storymemory.autoBackup.preRestore.v1') || 'null'),
    }));
    assert.deepEqual(after.mems, ['백업 메모'], '복원 뒤 백업 값이어야 한다');
    assert.ok(after.auto && after.auto.expiresAt > Date.now(), '복원 전 자동 백업이 저장돼야 한다');
    assert.equal(await page.locator('#smBackupUndoRestore').evaluate(el => el.hidden), false, '복원 되돌리기 단추가 보여야 한다');
    await syncNow(page);
    // 첫 복원에서 빠진 '복원 전 메모'가 바로 묶비가 아니라 휴지통에 있어야 한다.
    await openReader(page); await openMemoryPanel(page); await openTrashPanel(page);
    await waitFor(async () => (await page.locator('#memoryTrashList').innerText()).includes('복원 전 메모'), 5000, 'dropped pre-restore note in trash');
    await closeTrashPanel(page);
    await page.evaluate(() => window.openStoryMemoryAuth());
    await page.waitForFunction(() => document.body.classList.contains('auth-gate-open'), null, { timeout: 5000 });
    await page.locator('#smBackupUndoRestore').click();
    await confirm.waitFor({ state: 'visible', timeout: 5000 });
    assert.match(await confirm.innerText(), /복원 되돌리기/);
    await Promise.all([
      page.waitForNavigation({ waitUntil: 'domcontentloaded', timeout: 30000 }),
      confirm.locator('#bookaiTrashConfirmOk').click(),
    ]);
    await boot(page);
    const back = await page.evaluate(() => ({
      mems: JSON.parse(BookAIStorage.getItem('storymemory.userMemories.v1') || '[]').map(m => m.body),
      auto: BookAIStorage.getItem('storymemory.autoBackup.preRestore.v1'),
    }));
    assert.deepEqual(back.mems, ['복원 전 메모'], '복원 되돌리기 뒤 원래 값이어야 한다');
    assert.equal(back.auto, null, '자동 백업은 되돌린 뒤 소비된다');
    // 복원 때문에 빠진 항목은 휴지통에 가야 한다(첫 복원에서 복원 전 메모, 되돌리기에서 백업 메모).
    await openReader(page); await openMemoryPanel(page); await openTrashPanel(page);
    await waitFor(async () => (await page.locator('#memoryTrashList').innerText()).includes('백업 메모'), 5000, 'dropped backup note in trash');
    // 30일 보관 자동 백업도 지워지는지 시계로 확인
    await page.evaluate(() => BookAILocalDB.flush());
    assert.deepEqual(errors, []);
  } finally { await context.close(); server.close(); }
});
