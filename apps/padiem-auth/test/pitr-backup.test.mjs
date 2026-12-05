import test from 'node:test';
import assert from 'node:assert/strict';
import { DatabaseSync } from 'node:sqlite';
import { mkdtempSync, readFileSync, rmSync, statSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { createApp, AuthStateObject } from '../worker.mjs';
import { captureBookmarkMarker, loadBookmarkMarker, rollbackConfirmationAdoption, pitrRestore } from '../tools/pitr.mjs';
import { emailConfirmationBackfill } from '../tools/backfill-email-confirmations.mjs';
import { restoreOptions } from '../tools/backfill-operators.mjs';

const ORIGIN = 'https://auth.padiem.net';
const ADMIN = 'synthetic-admin-secret-at-least-32-bytes';
const EPOCH = '2026-11-12T00:00:00+00:00';
const BOOKMARK = '0000007b-0000b26e-00001538-0c3e87bb37b3db5cc52eedb93cd3b96b';
const SECRET_TOKEN = 'synthetic-password-hash-or-raw-token';

function store({ pitr = true } = {}) {
  const database = new DatabaseSync(':memory:');
  const restored = [];
  let aborted = 0;
  const sql = { exec(query, ...values) {
    const statement = database.prepare(query);
    if (statement.columns().length) return { toArray: () => statement.all(...values) };
    statement.run(...values);
    return { toArray: () => [] };
  } };
  const storage = {
    sql,
    transactionSync(operation) { database.exec('BEGIN'); try { const result = operation(); database.exec('COMMIT'); return result; } catch (error) { database.exec('ROLLBACK'); throw error; } },
    async getCurrentBookmark() { if (!pitr) throw new Error('unsupported_in_local'); return BOOKMARK; },
    async onNextSessionRestoreBookmark(bookmark) { restored.push(bookmark); return `undo-${bookmark}`; },
  };
  return { database, storage, restored, aborted: () => aborted,
    state: { storage, async abort() { aborted++; } } };
}

async function fixture({ adminSecret = ADMIN, pitr = true } = {}) {
  const backing = store({ pitr });
  const registry = new AuthStateObject(backing.state, { PADIEM_AUTH_EMAIL_CONFIRMATION_ENABLED: true });
  registry.putAccount({ fingerprint: 'synthetic-identity', accountId: 'sub_synthetic', ageConfirmedAt: 950, now: 1000 });
  registry.recordPasswordCredentialEpoch({ fingerprint: 'synthetic-identity', epoch: EPOCH });
  const signing = await crypto.subtle.generateKey({ name: 'ECDSA', namedCurve: 'P-256' }, true, ['sign']);
  const publicSigning = await crypto.subtle.exportKey('jwk', signing.publicKey); publicSigning.kid = 'auth';
  const identityKey = await crypto.subtle.importKey('raw', new Uint8Array(32).fill(8), { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']);
  const refreshKey = await crypto.subtle.importKey('raw', new Uint8Array(32).fill(9), 'AES-GCM', false, ['encrypt', 'decrypt']);
  const app = createApp({ clients: {}, googleClientId: 'synthetic', googleClientSecret: 'synthetic', identityKey, refreshKey,
    adminSecret, signingKey: signing.privateKey, signingKid: 'auth', jwks: { keys: [publicSigning] },
    stateFor: () => registry, now: () => 1000, defer: async work => work });
  const fetcher = (address, options) => app.fetch(new Request(address, options));
  return { app, registry, backing, fetcher, close() { backing.database.close(); } };
}

function adminRequest(f, path, { secret = ADMIN, body = {} } = {}) {
  return f.app.fetch(new Request(ORIGIN + path, { method: 'POST', headers: { 'content-type': 'application/json', ...(secret ? { authorization: `Bearer ${secret}` } : {}) }, body: JSON.stringify(body) }));
}

test('admin authorization, real PITR method names, and a 0600 metadata-only marker', async t => {
  const missing = await fixture({ adminSecret: null });
  t.after(() => missing.close());
  assert.equal((await adminRequest(missing, '/internal/admin/pitr/bookmark')).status, 404);
  const f = await fixture();
  const temp = mkdtempSync(join(tmpdir(), 'pitr-backup-'));
  t.after(() => { f.close(); rmSync(temp, { recursive: true, force: true }); });
  for (const secret of [null, 'Bearer incorrect-admin-secret-that-is-long']) assert.equal((await adminRequest(f, '/internal/admin/pitr/bookmark', { secret })).status, 401);
  const file = join(temp, 'marker.json');
  const before = await captureBookmarkMarker({ secret: ADMIN, file, fetcher: f.fetcher });
  assert.deepEqual(before, { captured: true, saved: true });
  const marker = JSON.parse(readFileSync(file, 'utf8'));
  assert.equal(marker.object, 'google-account-registry');
  assert.equal(marker.bookmark, BOOKMARK);
  assert.equal(marker.confirmation_run_id, null);
  assert.equal(marker.confirmed_at, null);
  assert.equal(Object.keys(marker).sort().join(','), 'bookmark,confirmation_run_id,confirmed_at,object,purpose,sha256');
  assert.ok(!JSON.stringify(marker).includes(SECRET_TOKEN));
  if (process.platform !== 'win32') {
    assert.equal(statSync(file).mode & 0o777, 0o600);
    assert.equal(statSync(temp).mode & 0o777, 0o700);
  }
  assert.deepEqual(await captureBookmarkMarker({ secret: ADMIN, file, fetcher: f.fetcher }), { captured: true, reused: true });
  const { writeFileSync } = await import('node:fs');
  writeFileSync(file, JSON.stringify({ ...marker, sha256: '0'.repeat(64) }));
  await assert.rejects(() => captureBookmarkMarker({ secret: ADMIN, file, fetcher: f.fetcher }), /bookmark_marker_invalid/);
  const withoutPitr = await fixture({ pitr: false });
  t.after(() => withoutPitr.close());
  assert.equal((await adminRequest(withoutPitr, '/internal/admin/pitr/bookmark')).status, 503);
});

test('apply is blocked without a bookmark, adoption rollback is exact, and later changes are refused', async t => {
  const f = await fixture();
  const temp = mkdtempSync(join(tmpdir(), 'pitr-backfill-'));
  t.after(() => { f.close(); rmSync(temp, { recursive: true, force: true }); });
  f.registry.sql.exec("INSERT INTO age_confirmations VALUES ('handle','browser',?,1700,0,NULL)", SECRET_TOKEN);
  const file = join(temp, 'before.json');
  await captureBookmarkMarker({ secret: ADMIN, file, fetcher: f.fetcher });
  const beforeRows = f.registry.sql.exec('SELECT COUNT(*) AS count FROM email_confirmations').toArray()[0].count;
  await assert.rejects(() => emailConfirmationBackfill({ secret: ADMIN, apply: true, bookmarkFile: join(temp, 'absent.json'), fetcher: f.fetcher }), /ENOENT/);
  for (const body of [{ apply: true }, { apply: true, pitrBookmark: BOOKMARK }, { apply: true, confirmationRunId: crypto.randomUUID() }]) {
    assert.equal((await adminRequest(f, '/internal/email-confirmation/backfill', { body })).status, 400);
  }
  assert.equal(f.registry.sql.exec('SELECT COUNT(*) AS count FROM email_confirmations').toArray()[0].count, 0);
  const applied = await emailConfirmationBackfill({ secret: ADMIN, apply: true, bookmarkFile: file, fetcher: f.fetcher });
  assert.equal(applied.updated, 1);
  const marker = await loadBookmarkMarker(file, { adoptionRequired: true });
  assert.equal(marker.confirmation_run_id, applied.confirmation_run_id);
  assert.equal(marker.confirmed_at, 1000);
  assert.equal(beforeRows, 0);
  const inserted = f.registry.sql.exec('SELECT * FROM email_confirmations').toArray();
  assert.equal(inserted.length, 1);
  assert.equal(inserted[0].adoption_id, applied.confirmation_run_id);
  assert.equal(inserted[0].confirmed_at, 1000);
  assert.equal(f.registry.sql.exec('SELECT age_confirmed_at FROM google_accounts').toArray()[0].age_confirmed_at, 950);
});

test('selective rollback keeps manual confirmations, prevents replacement drift and is idempotent per run marker', async t => {
  const f = await fixture();
  const temp = mkdtempSync(join(tmpdir(), 'pitr-rollback-'));
  t.after(() => { f.close(); rmSync(temp, { recursive: true, force: true }); });
  const file = join(temp, 'before.json');
  await captureBookmarkMarker({ secret: ADMIN, file, fetcher: f.fetcher });
  f.registry.sql.exec('INSERT INTO email_confirmations(fingerprint,epoch,confirmed_at) VALUES(?,?,?)', 'manual-existing', EPOCH, 999);
  const applied = await emailConfirmationBackfill({ secret: ADMIN, apply: true, bookmarkFile: file, fetcher: f.fetcher });
  assert.equal(applied.updated, 1);
  const dry = await rollbackConfirmationAdoption({ secret: ADMIN, file, fetcher: f.fetcher });
  assert.deepEqual(dry, { removed: 1, conflict: 0, apply: false });
  assert.equal(f.registry.sql.exec('SELECT COUNT(*) AS count FROM email_confirmations').toArray()[0].count, 2);
  const rolled = await rollbackConfirmationAdoption({ secret: ADMIN, file, apply: true, fetcher: f.fetcher });
  assert.deepEqual(rolled, { removed: 1, conflict: 0, apply: true });
  const remaining = f.registry.sql.exec('SELECT * FROM email_confirmations').toArray();
  assert.equal(remaining.length, 1);
  assert.equal(remaining[0].fingerprint, 'manual-existing');
  assert.equal(remaining[0].adoption_id, null);
  const again = await rollbackConfirmationAdoption({ secret: ADMIN, file, apply: true, fetcher: f.fetcher });
  assert.deepEqual(again, { removed: 0, conflict: 0, apply: true });
  const secondMarkerFile = join(temp, 'before-other-run.json');
  await captureBookmarkMarker({ secret: ADMIN, file: secondMarkerFile, fetcher: f.fetcher });
  const another = await emailConfirmationBackfill({ secret: ADMIN, apply: true, bookmarkFile: secondMarkerFile, fetcher: f.fetcher });
  assert.equal(another.updated, 1);
  assert.notEqual(another.confirmation_run_id, applied.confirmation_run_id);
  f.registry.sql.exec('UPDATE email_confirmations SET confirmed_at=2001 WHERE adoption_id=?', another.confirmation_run_id);
  const refused = await rollbackConfirmationAdoption({ secret: ADMIN, file: secondMarkerFile, apply: true, fetcher: f.fetcher });
  assert.deepEqual(refused, { removed: 0, conflict: 1, apply: true });
  assert.equal(f.registry.sql.exec('SELECT * FROM email_confirmations WHERE adoption_id=? AND confirmed_at=2001', another.confirmation_run_id).toArray().length, 1);
});

test('PITR reservation uses onNextSessionRestoreBookmark and abort, with an undo bookmark but no row export', async t => {
  const f = await fixture();
  const temp = mkdtempSync(join(tmpdir(), 'pitr-restore-'));
  t.after(() => { f.close(); rmSync(temp, { recursive: true, force: true }); });
  const file = join(temp, 'before.json');
  await captureBookmarkMarker({ secret: ADMIN, file, fetcher: f.fetcher });
  assert.deepEqual(await pitrRestore({ secret: ADMIN, file, fetcher: f.fetcher }), { apply: false, marker_valid: true });
  assert.deepEqual(f.backing.restored, []);
  const result = await pitrRestore({ secret: ADMIN, file, apply: true, fetcher: f.fetcher });
  assert.equal(result.scheduled, true);
  assert.equal(result.undo_bookmark, `undo-${BOOKMARK}`);
  assert.equal(result.restart_required, true);
  assert.deepEqual(f.backing.restored, [BOOKMARK]);
  assert.equal(f.backing.aborted(), 1);
  assert.equal((await adminRequest(f, '/internal/admin/pitr/restore', { secret: 'Bearer incorrect-admin-secret-that-is-long', body: { bookmark: BOOKMARK, apply: true } })).status, 401);
  for (const body of [{ bookmark: BOOKMARK }, { bookmark: null }, { bookmark: BOOKMARK, apply: false }]) {
    assert.equal((await adminRequest(f, '/internal/admin/pitr/restore', { body })).status, 400);
  }
  assert.deepEqual(restoreOptions(['--file', 'before.json', '--pitr', '--apply']), { origin: 'https://auth.padiem.net', file: 'before.json', apply: true, fullPitr: true });
});
