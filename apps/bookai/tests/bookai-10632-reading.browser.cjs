const {test} = require('node:test');
const assert = require('node:assert/strict');
const {fixture, logout, progress, sync} = require('./slots-fixture.cjs');

const chapters = [1, 2, 3, 4, 5, 6];
const unit = n => `bible:web:GEN:${n}`;
const work = 'bible-web';
const find = rows => [...rows].find(row => row.payload._bookai.key === progress);
const remote = s => find(s.rows[1].values());
const pause = p => p.evaluate(() => BookAISync.pause());
async function send(p) {
  await p.evaluate(() => BookAISync.resume());
  assert.equal((await sync(p)).state, 'synced');
}
async function read(p, n) {
  if (await p.locator('#reader.active').count()) {
    await p.click('#v2ChapterChip');
  } else {
    await p.click('#openBook');
    await p.click('#index.active #chapterNumberPick');
  }
  await p.locator('#sm7573ChapterGrid .sm7573-grid-cell').nth(n - 1).click();
  await p.waitForSelector(`#reader.active [data-source-locator*="GEN:${n}:"]`);
  await p.waitForFunction(key => storyMemoryGetOpenedUnitsV1('bible-web').includes(key), unit(n));
  await p.evaluate(() => BookAILocalDB.flush());
}
async function seed(s, p, change = {}) {
  const [row] = await p.evaluate(({progress, work, value}) => BookAIRecords.records(progress,
    JSON.stringify({version:1, works:{[work]:value}})), {progress, work, value:{
    opened_units:chapters.map(unit), reading_mode:'first_read', updatedAt:Date.now() - 60000,
    furthest_read_locator:`${unit(6)}:1`, knowledge_ceiling_locator:`${unit(6)}:1`, ...change
  }});
  s.rows[1].set(row.record_id, row);
  return row;
}
async function check(s, pages, expected, exact = false) {
  const server = remote(s);
  const values = [server?.payload.value];
  assert.equal(server?.deleted, false);
  for (const p of pages) {
    const row = find(await p.evaluate(() => BookAILocalDB.listRecords()));
    assert.equal(row?.deleted, false);
    values.push(row.payload.value, await p.evaluate(k => storyMemoryGetReadingProgressV1(k), work));
  }
  for (const v of values) {
    assert.deepEqual([...v.opened_units].sort(), expected.map(unit).sort());
    if (exact) {
      assert.equal(v.furthest_read_locator, `${unit(6)}:1`);
      assert.equal(v.knowledge_ceiling_locator, `${unit(6)}:1`);
      assert.equal(v.reading_mode, 'first_read');
    }
  }
}
async function login(t, n) {
  const s = await fixture(t);
  const p = await s.open(null, 0);
  const original = await seed(s, p);
  const sent = [];
  p.on('request', req => {
    if (req.method() === 'POST' && req.url().endsWith('/api/bookai/records')) {
      const row = find(req.postDataJSON().records);
      if (row) sent.push(row.updated_at);
    }
  });
  await read(p, n);
  const guest = find(await p.evaluate(() => BookAILocalDB.listRecords()));
  await s.open(p, 1);
  assert.equal((await sync(p)).state, 'synced');
  return {s, p, original, guest, sent};
}
test('가. 손님이 1장을 열어도 계정의 여섯 장과 6:1, 읽기 방식을 유지한다', {timeout:60000}, async t => {
  const {s, p, sent} = await login(t, 1);
  await check(s, [p], chapters, true);
  assert.deepEqual(sent, []);
});
test('나. 새로 연 8장을 합쳐 두 기록보다 새 시각으로 한 번만 보낸다', {timeout:60000}, async t => {
  const {s, p, guest, original, sent} = await login(t, 8);
  await check(s, [p], [...chapters, 8]);
  assert.equal(remote(s).payload.value.reading_mode, 'first_read');
  assert.equal(sent.length, 1);
  assert.ok(sent[0] > Math.max(guest.updated_at, original.updated_at));
});
async function pair(t, skew = 0) {
  const s = await fixture(t);
  const other = await fixture(t);
  other.rows[1] = s.rows[1];
  other.accounts[1] = s.accounts[1];
  const a = await s.open();
  const b = await other.open();
  for (const p of [a, b]) {
    assert.equal((await sync(p)).state, 'synced');
    await pause(p);
  }
  if (skew) await b.clock.setFixedTime(new Date(Date.now() - skew));
  await read(a, 3);
  await read(b, 9);
  assert.equal(remote(s), undefined);
  return {s, other, a, b};
}
for (const [name, skew] of [['다. 두 기기', 0], ['라. 한 시간 늦은 기기', 3600000]]) {
  test(`${name}에서 서로 받기 전에 연 두 장을 양쪽에 보존한다`, {timeout:60000}, async t => {
    const {s, a, b} = await pair(t, skew);
    await send(a);
    const before = remote(s).updated_at;
    const second = find(await b.evaluate(() => BookAILocalDB.listRecords()));
    if (skew) assert.ok(second.updated_at < before);
    await send(b);
    await send(a);
    await check(s, [a, b], [3, 9]);
    assert.ok(remote(s).updated_at > Math.max(before, second.updated_at));
    assert.match(remote(s).payload.value.furthest_read_locator, /GEN:9:/);
  });
}
async function deletedProgress(t) {
  const s = await fixture(t);
  const p = await s.open(null, 0);
  const original = await seed(s, p);
  await s.open(p, 1);
  await send(p);
  const other = await fixture(t);
  other.accounts[1] = s.accounts[1];
  other.rows[1] = s.rows[1];
  const b = await other.open();
  await send(b);
  await check(s, [p, b], chapters, true);
  await pause(b);
  await p.evaluate(k => storyMemoryResetReadingProgressV1(k), work);
  await send(p);
  const deletion = remote(s);
  assert.equal(deletion.deleted, true);
  assert.ok(deletion.updated_at > original.updated_at);
  await send(b);
  for (const page of [p, b]) {
    const row = find(await page.evaluate(() => BookAILocalDB.listRecords()));
    assert.equal(row.deleted, true);
    assert.equal(row.updated_at, deletion.updated_at);
    assert.equal(await page.evaluate(k => storyMemoryGetReadingProgressV1(k), work), null);
  }
  return {s, p, b, deletion};
}
test('마. 새 삭제가 다른 기기의 옛 목록을 이긴다', {timeout:60000}, async t => {
  const {s, p, b, deletion} = await deletedProgress(t);
  await send(p);
  await send(b);
  assert.equal(remote(s).deleted, true);
  assert.equal(remote(s).updated_at, deletion.updated_at);
});
test('마. 삭제 뒤에 새로 연 장이 두 기기와 서버에 남는다', {timeout:60000}, async t => {
  const {s, p, b, deletion} = await deletedProgress(t);
  await read(p, 2);
  await send(p);
  await send(b);
  await check(s, [p, b], [2]);
  assert.ok(remote(s).updated_at > deletion.updated_at);
});
test('바. 수렴 후 세 차례씩 다시 동기화해도 전송이 없다', {timeout:60000}, async t => {
  const {s, other, a, b} = await pair(t);
  await send(a);
  await send(b);
  await send(a);
  const count = () => s.posts.length + other.posts.length;
  const before = count();
  assert.ok(before > 0);
  for (let i = 0; i < 3; i++) {
    await send(a);
    await send(b);
  }
  assert.equal(count(), before);
});
test('사. 다른 계정에는 앞 계정의 장이 섞이지 않는다', {timeout:60000}, async t => {
  const s = await fixture(t);
  const p = await s.open();
  await read(p, 3);
  await send(p);
  await logout(p);
  await s.open(p, 2);
  await read(p, 8);
  await send(p);
  assert.deepEqual(remote(s).payload.value.opened_units, [unit(3)]);
  assert.deepEqual(find(s.rows[2].values()).payload.value.opened_units, [unit(8)]);
  assert.deepEqual(await p.evaluate(k => storyMemoryGetOpenedUnitsV1(k), work), [unit(8)]);
});
test('아. 목록이 배열이 아니어도 앱이 열리고 장을 읽을 수 있다', {timeout:60000}, async t => {
  const s = await fixture(t);
  const p = await s.open(null, 0);
  await seed(s, p, {opened_units:{}});
  await s.open(p, 1);
  await send(p);
  await read(p, 8);
  await send(p);
  await check(s, [p], [8]);
});
test('같은 계정의 두 탭에서 한쪽이 먼저 저장해도 다른 쪽이 덮지 않는다', {timeout:60000}, async t => {
  const s = await fixture(t);
  const a = await s.open();
  const b = await s.open();
  await pause(a);
  await pause(b);
  await read(a, 3);
  await read(b, 9);
  await send(b);
  await send(a);
  await check(s, [a, b], [3, 9]);
});
