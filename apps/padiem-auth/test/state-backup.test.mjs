import test from 'node:test';
import assert from 'node:assert/strict';
import { DatabaseSync } from 'node:sqlite';
import { mkdtempSync, readFileSync, statSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { AuthState } from '../state.mjs';
import { createApp, AuthStateObject } from '../worker.mjs';
import { backupOptions } from '../tools/backup-auth-state.mjs';
import { restoreOptions } from '../tools/restore-auth-state.mjs';
import { fetchAuthStateBackup as fetchBackup, restoreEmailConfirmationAdoption as restoreWithTool } from '../tools/auth-state-backup.mjs';
import { restoreSnapshotSql, snapshotSql, verifyAuthStateBackup } from '../state-backup.mjs';

const ORIGIN = 'https://auth.padiem.net';
const plain = value => JSON.parse(JSON.stringify(value));
const ADMIN = 'synthetic-admin-secret-at-least-32-bytes';
const SENSITIVE = 'synthetic-password-hash-and-token-value';
const EPOCH = '2026-11-12T00:00:00+00:00';

function sqlStorage() {
  const database = new DatabaseSync(':memory:');
  let transactions = 0;
  return { database,
    storage: {
      sql: {
        exec(query, ...parameters) {
          const statement = database.prepare(query);
          if (statement.columns().length) return { toArray: () => statement.all(...parameters) };
          statement.run(...parameters);
          return { toArray: () => [] };
        },
      },
      transactionSync(operation) { transactions++; database.exec('BEGIN'); try { const result = operation(); database.exec('COMMIT'); return result; } catch (error) { database.exec('ROLLBACK'); throw error; } },
    },
    transactionCount: () => transactions };
}

async function fixture({ adminSecret = ADMIN } = {}) {
  const registryStore = sqlStorage();
  const registry = new AuthStateObject({ storage: registryStore.storage, blockConcurrencyWhile: operation => operation() }, { PADIEM_AUTH_EMAIL_CONFIRMATION_ENABLED: true });
  const stores = new Map([['google-account-registry', registryStore]]);
  const objects = new Map([['google-account-registry', registry]]);
  for (const name of ['google-age-confirmation', 'password-login-gate', 'client-assertion-replay']) {
    const store = sqlStorage();
    stores.set(name, store);
    objects.set(name, new AuthState({ storage: store.storage }));
  }
  registry.putAccount({ fingerprint: 'synthetic-identity-fingerprint', accountId: 'sub_synthetic', accountCreatedAt: 900, ageConfirmedAt: 950, productUserId: 'usr_synthetic', now: 1000 });
  registry.recordPasswordCredentialEpoch({ fingerprint: 'synthetic-identity-fingerprint', epoch: EPOCH });
  objects.get('google-age-confirmation').createAgeConfirmation({ handleDigest: 'synthetic-handle', browserDigest: 'synthetic-browser', payload: SENSITIVE, expires: 1600, now: 1000 });
  objects.get('password-login-gate').loginFailureBudget({ source: SENSITIVE, day: 1, charge: true });
  const signing = await crypto.subtle.generateKey({ name: 'ECDSA', namedCurve: 'P-256' }, true, ['sign']);
  const publicSigning = await crypto.subtle.exportKey('jwk', signing.publicKey); publicSigning.kid = 'auth';
  const identityKey = await crypto.subtle.importKey('raw', new Uint8Array(32).fill(8), { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']);
  const refreshKey = await crypto.subtle.importKey('raw', new Uint8Array(32).fill(9), 'AES-GCM', false, ['encrypt', 'decrypt']);
  const app = createApp({ clients: {}, googleClientId: 'synthetic', googleClientSecret: 'synthetic', identityKey, refreshKey,
    adminSecret, signingKey: signing.privateKey, signingKid: 'auth', jwks: { keys: [publicSigning] },
    stateFor: name => objects.get(name), now: () => 1000 });
  return { app, registry, registryStore, objects, stores,
    async all() { return (await objects.get('google-account-registry').exportStateBackup()).snapshot; },
    close() { for (const store of stores.values()) store.database.close(); } };
}

function request(app, path, { secret = ADMIN, body = {} } = {}) {
  return app.fetch(new Request(ORIGIN + path, { method: 'POST', headers: { 'content-type': 'application/json', ...(secret ? { authorization: `Bearer ${secret}` } : {}) }, body: JSON.stringify(body) }));
}

async function exportResponse(f) {
  const response = await request(f.app, '/internal/admin/state-export');
  assert.equal(response.status, 200);
  assert.equal(response.headers.get('cache-control'), 'no-store');
  const bundle = await response.json();
  assert.deepEqual(await verifyAuthStateBackup(bundle, ADMIN), { objects: bundle.objects.length, tables: bundle.manifest.table_count, rows: bundle.manifest.row_count, sha256: bundle.manifest.sha256, signature_valid: true });
  assert.equal(bundle.objects.filter(object => object.name === 'google-account-registry').length, 1);
  return bundle;
}

function registryProjection(bundle) {
  const object = bundle.objects.find(object => object.name === 'google-account-registry');
  return object.snapshot;
}

test('admin secret is fail-closed, and export is a singleton-wide transaction with a valid signature', async t => {
  const missing = await fixture({ adminSecret: null });
  t.after(() => missing.close());
  assert.equal((await request(missing.app, '/internal/admin/state-export')).status, 404);
  const f = await fixture();
  t.after(() => f.close());
  for (const secret of [null, '', `Bearer ${'x'.repeat(40)}`]) assert.equal((await request(f.app, '/internal/admin/state-export', { secret })).status, 401);
  const transactionsBefore = f.registryStore.transactionCount();
  const bundle = await exportResponse(f);
  assert.equal(f.registryStore.transactionCount(), transactionsBefore + 1, 'all registry rows share one read transaction');
  const snapshot = snapshotSql(f.registry.sql);
  assert.deepEqual(plain(registryProjection(bundle)), plain(snapshot), 'the captured transaction equals source rows');
  assert.equal(snapshot.tables.email_confirmations.length, 0);
  assert.equal(snapshot.tables.google_accounts[0].age_confirmed_at, 950);
  assert.ok(snapshot.schema.some(entry => entry.type === 'table' && entry.name === 'password_credential_epochs'));
  const age = bundle.objects.find(object => object.name === 'google-age-confirmation');
  assert.equal(age.snapshot.tables.age_confirmations[0].payload, SENSITIVE);
  assert.equal(bundle.manifest.sha256.length, 64);
  assert.equal(bundle.manifest.signature.length, 64);
});

test('export follows the registry session index and includes the referenced login object', async t => {
  const f = await fixture();
  t.after(() => f.close());
  const objectId = 'O'.repeat(43), sessionId = 'S'.repeat(43);
  f.registry.indexAccountSession({ accountId: 'sub_synthetic', objectId, sessionId, expires: 3000, now: 1000 });
  const store = sqlStorage();
  f.stores.set(objectId, store);
  const sessionObject = new AuthStateObject({ storage: store.storage, blockConcurrencyWhile: operation => operation() }, {});
  f.objects.set(objectId, sessionObject);
  sessionObject.createSession({ id: sessionId, client: 'b62', subject: 'sub_synthetic', accountId: 'sub_synthetic', expires: 3000, digest: SENSITIVE, amr: 'pwd' });
  const bundle = await exportResponse(f);
  assert.equal(bundle.objects.length, 5);
  const included = bundle.objects.find(object => object.name === objectId);
  assert.ok(included);
  assert.equal(included.snapshot.tables.sessions[0].id, sessionId);
  assert.equal(included.snapshot.tables.refresh_tokens[0].digest, SENSITIVE);
});

test('tool dry-run prints only aggregates, --save writes exact bytes at 0600, and tampering is refused', async t => {
  const f = await fixture();
  const temp = mkdtempSync(join(tmpdir(), 'auth-backup-'));
  t.after(() => { f.close(); rmSync(temp, { recursive: true, force: true }); });
  const target = join(temp, 'nested', 'before.json');
  const dry = await fetchBackup({ secret: ADMIN, fetcher: (address, options) => f.app.fetch(new Request(address, options)) });
  assert.equal(dry.saved, false);
  assert.equal(dry.signature_valid, true);
  assert.ok(dry.rows > 0 && dry.tables > 0);
  for (const value of [SENSITIVE, 'synthetic-password-fingerprint', 'synthetic-password-hash-and-token-value']) assert.ok(!JSON.stringify(dry).includes(value));
  const saved = await fetchBackup({ secret: ADMIN, target, fetcher: (address, options) => f.app.fetch(new Request(address, options)) });
  assert.equal(saved.saved, true);
  assert.equal(saved.file_mode, 0o600);
  const bundle = JSON.parse(readFileSync(target, 'utf8'));
  assert.equal(saved.sha256, bundle.manifest.sha256);
  if (process.platform !== 'win32') {
    assert.equal(statSync(target).mode & 0o777, 0o600);
    assert.equal(statSync(join(temp, 'nested')).mode & 0o777, 0o700);
  }
  await assert.rejects(() => fetchBackup({ secret: ADMIN, target, fetcher: (address, options) => f.app.fetch(new Request(address, options)) }), /backup_file_exists/);
  assert.equal(backupOptions([]).target, null);
  assert.deepEqual(restoreOptions(['--file', 'before.json']), { origin: 'https://auth.padiem.net', file: 'before.json', apply: false });
  bundle.objects[0].snapshot.tables.google_accounts[0].account_id = 'sub_tampered';
  await assert.rejects(() => verifyAuthStateBackup(bundle, ADMIN), /backup_signature_invalid/);
});

test('export -> backfill -> bounded rollback reproduces the exact registry, including age and credential state', async t => {
  const f = await fixture();
  t.after(() => f.close());
  const before = await exportResponse(f);
  const beforeRegistry = before.objects.find(object => object.name === 'google-account-registry');
  const beforeSignature = beforeRegistry.snapshot;
  const dry = await request(f.app, '/internal/admin/state-restore/email-confirmation-adoption', { body: { backup: before } });
  assert.deepEqual(await dry.json(), { ok: true, apply: false, removed: 0, conflict: 0 });
  const applied = await request(f.app, '/internal/email-confirmation/backfill', { body: { apply: true } });
  assert.equal((await applied.json()).updated, 1);
  assert.equal(f.registry.sql.exec('SELECT COUNT(*) AS count FROM email_confirmations').toArray()[0].count, 1);
  const restored = await restoreWithTool({ secret: ADMIN, file: null, apply: true, fetcher: (address, options) => f.app.fetch(new Request(address, options)) }).catch(error => error);
  assert.equal(restored.message, 'backup_target_required');
  const rollback = await request(f.app, '/internal/admin/state-restore/email-confirmation-adoption', { body: { apply: true, backup: before } });
  assert.deepEqual(await rollback.json(), { ok: true, apply: true, removed: 1, conflict: 0 });
  assert.equal(f.registry.sql.exec('SELECT COUNT(*) AS count FROM email_confirmations').toArray()[0].count, 0);
  const after = await f.all();
  assert.deepEqual(plain(after), plain(beforeSignature));
  const exportedAgain = await exportResponse(f);
  assert.equal(exportedAgain.manifest.sha256, before.manifest.sha256, 'deterministic export after exact rollback');
});

test('changed preexisting confirmation refuses selective rollback before any write', async t => {
  const f = await fixture();
  t.after(() => f.close());
  f.registry.sql.exec('INSERT INTO email_confirmations(fingerprint,epoch,confirmed_at) VALUES(?,?,?)', 'synthetic-identity-fingerprint', EPOCH, 1000);
  const before = await exportResponse(f);
  assert.equal(before.objects[0].snapshot.tables.email_confirmations.length, 1);
  const rollback = await request(f.app, '/internal/admin/state-restore/email-confirmation-adoption', { body: { apply: true, backup: before } });
  assert.equal(rollback.status, 200);
  const backfill = await request(f.app, '/internal/email-confirmation/backfill', { body: { apply: true } });
  assert.equal((await backfill.json()).updated, 0);
  f.registry.sql.exec("UPDATE email_confirmations SET epoch='different-credential-epoch' WHERE fingerprint='synthetic-identity-fingerprint'");
  const beforeRows = f.registry.sql.exec('SELECT * FROM email_confirmations').toArray();
  const refused = await request(f.app, '/internal/admin/state-restore/email-confirmation-adoption', { body: { apply: true, backup: before } });
  assert.equal((await refused.json()).conflict, 1);
  assert.deepEqual(f.registry.sql.exec('SELECT * FROM email_confirmations').toArray(), beforeRows);
  const badSignature = await request(f.app, '/internal/admin/state-restore/email-confirmation-adoption', { body: { apply: true, backup: { ...before, manifest: { ...before.manifest, signature: '0'.repeat(64) } } } });
  assert.equal(badSignature.status, 400);
});

test('full staging/stopped-service restore matches every row, and schema drift refuses deletion', async t => {
  const f = await fixture();
  t.after(() => f.close());
  const before = await exportResponse(f);
  const snapshot = before.objects.find(object => object.name === 'google-account-registry').snapshot;
  await request(f.app, '/internal/email-confirmation/backfill', { body: { apply: true } });
  assert.notDeepEqual(plain(snapshotSql(f.registry.sql)), plain(snapshot));
  assert.deepEqual(restoreSnapshotSql(f.registry.sql, snapshot), { tables: snapshot.schema.filter(entry => entry.type === 'table').length, rows: snapshot.table_rows });
  assert.deepEqual(plain(snapshotSql(f.registry.sql)), plain(snapshot));
  f.registry.sql.exec('CREATE TABLE future_schema (value TEXT)');
  f.registry.sql.exec("INSERT INTO future_schema VALUES ('must_not_be_deleted')");
  assert.throws(() => restoreSnapshotSql(f.registry.sql, snapshot), /backup_schema_changed/);
  assert.equal(f.registry.sql.exec('SELECT value FROM future_schema').toArray()[0].value, 'must_not_be_deleted');
});
