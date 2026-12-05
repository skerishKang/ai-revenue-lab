// #9455: the 14-or-older confirmation must survive a broken identity RPC.
// The resume step is bounded, its failure classes are logged with closed
// words, and a failed resume releases the claim so the same form can be
// submitted again without creating a second account or age row.
import test from 'node:test';
import assert from 'node:assert/strict';
import { DatabaseSync } from 'node:sqlite';
import { AuthState } from '../state.mjs';
import { AuthStateObject, createApp, withIdentityRpcTimeout } from '../worker.mjs';

const URL_BASE = 'https://auth.padiem.net';
const REDIRECT = 'https://client.example.invalid/callback';
const EMAIL = 'legacy9455@example.invalid';
const PASSWORD = 'synthetic-safe-password';
const USER_ID = 'usr_legacy9455_fixture';
const b64 = (x) => Buffer.from(x).toString('base64url');
const sum = async (x) => b64(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(x)));
const rand = () => b64(crypto.getRandomValues(new Uint8Array(32)));

function storage() {
  const db = new DatabaseSync(':memory:');
  return {
    sql: { exec(q, ...p) { const s = db.prepare(q); if (s.columns().length) { const rows = s.all(...p); return { toArray: () => rows }; } s.run(...p); return { toArray: () => [] }; } },
    transactionSync(fn) { db.exec('BEGIN'); try { const out = fn(); db.exec('COMMIT'); return out; } catch (e) { db.exec('ROLLBACK'); throw e; } },
  };
}

function captureConsoleErrors() {
  const entries = [];
  const original = console.error;
  console.error = (...args) => {
    for (const arg of args) {
      if (typeof arg !== 'string') continue;
      try { entries.push(JSON.parse(arg)); } catch { /* ignore non-json lines */ }
    }
  };
  return { entries, restore() { console.error = original; } };
}

async function setup({ behavior = { kind: 'ok' }, timeoutMs = null, storeFailure = false } = {}) {
  const signing = await crypto.subtle.generateKey({ name: 'ECDSA', namedCurve: 'P-256' }, true, ['sign', 'verify']);
  const client = await crypto.subtle.generateKey({ name: 'ECDSA', namedCurve: 'P-256' }, true, ['sign', 'verify']);
  const publicClient = await crypto.subtle.exportKey('jwk', client.publicKey); publicClient.kid = 'client';
  const publicSigning = await crypto.subtle.exportKey('jwk', signing.publicKey); publicSigning.kid = 'auth';
  const refreshKey = await crypto.subtle.importKey('raw', new Uint8Array(32).fill(8), 'AES-GCM', false, ['encrypt', 'decrypt']);
  const identityKey = await crypto.subtle.importKey('raw', new Uint8Array(32).fill(9), { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']);
  const authority = {
    calls: 0,
    async resolve_or_create_product_link(v) {
      authority.calls += 1;
      if (behavior.kind === 'hang') return new Promise(() => {});
      if (behavior.kind === 'throw') throw Object.assign(new Error('synthetic'), { name: behavior.name || 'Error' });
      if (behavior.kind === 'bad') {
        return { ok: true, link: { state: 'pending', product_id: v.product_id, product_user_id: v.product_user_id, canonical_subject_id: 'sub_legacy' } };
      }
      return { ok: true, link: { state: 'active', product_id: v.product_id, product_user_id: v.product_user_id, canonical_subject_id: 'sub_legacy' } };
    },
  };
  const env = { IDENTITY_AUTHORITY: authority };
  if (timeoutMs) env.PADIEM_AUTH_IDENTITY_RPC_TIMEOUT_MS = String(timeoutMs);
  let storeFailureFired = false;
  const objects = new Map();
  const stateFor = (id) => {
    if (!objects.has(id)) {
      let queue = Promise.resolve();
      const state = { storage: storage(), blockConcurrencyWhile(fn) { const next = queue.then(fn); queue = next.catch(() => {}); return next; } };
      objects.set(id, id === 'google-account-registry' ? new AuthStateObject(state, env) : new AuthState(state));
    }
    const object = objects.get(id);
    if (!storeFailure || id !== 'google-age-confirmation' || storeFailureFired) return object;
    return new Proxy(object, {
      get(target, prop) {
        if (prop === 'readAgeConfirmation') {
          return async () => {
            storeFailureFired = true;
            throw Object.assign(new Error('synthetic store'), { name: 'SyntheticStoreError' });
          };
        }
        const value = Reflect.get(target, prop, target);
        return typeof value === 'function' ? value.bind(target) : value;
      },
    });
  };
  const app = createApp({
    clients: { b62: { id: 'b62', password_login: true, redirect_uris: [REDIRECT], jwks: { keys: [publicClient] } } },
    googleClientId: 'google-client', googleClientSecret: 'synthetic', identityKey, refreshKey,
    adminSecret: 'synthetic-admin-secret', accountDeleteRpcSecret: 'synthetic-account-delete-secret-32chars',
    passwordRpcSecret: 'synthetic-password-rpc-secret-32chars-min', passwordRpcOrigin: 'https://chat.example.invalid',
    signingKey: signing.privateKey, signingKid: 'auth', jwks: { keys: [publicSigning] }, stateFor, now: () => 1000,
    async fetcher(address) {
      const path = new URL(String(address)).pathname;
      if (path !== '/internal/password-register' && path !== '/internal/password-verify') throw new Error('unexpected fetch ' + address);
      return Response.json({ ok: true, product_user_id: USER_ID, credential_epoch: '2026-11-12T00:00:00+00:00' });
    },
  });
  async function post(path, fields) {
    const begun = await app.fetch(new Request(`${URL_BASE}${path}?${new URLSearchParams({ client_id: 'b62', redirect_uri: REDIRECT, state: rand(), code_challenge: await sum(rand()), code_challenge_method: 'S256' })}`));
    const html = await begun.text();
    const action = html.match(/action="(\/(?:login|signup)\/password\?state=[^"]+)"/)[1].replaceAll('&amp;', '&');
    const cookie = begun.headers.get('set-cookie').split(';')[0];
    const raw = await app.fetch(new Request(`${URL_BASE}${action}`, {
      method: 'POST', headers: { 'content-type': 'application/x-www-form-urlencoded', cookie }, body: new URLSearchParams(fields),
    }));
    return { raw, cookie };
  }
  return { app, post, stateFor, authority, behavior, registry: () => stateFor('google-account-registry') };
}

async function beginGate(f) {
  await f.post('/signup', { name: '', email: EMAIL, password: PASSWORD, age_confirm: 'yes' });
  const registry = f.registry();
  const row = registry.sql.exec('SELECT account_id FROM google_accounts').toArray()[0];
  registry.sql.exec('UPDATE google_accounts SET age_confirmed_at=NULL WHERE account_id=?', row.account_id);
  const first = await f.post('/login', { email: EMAIL, password: PASSWORD });
  const html = await first.raw.text();
  assert.equal(first.raw.status, 200, 'the gate is shown');
  const handle = html.match(/name="handle" value="([^"]+)"/)[1];
  return { handle, cookie: first.cookie, accountId: row.account_id };
}

async function confirm(f, handle, cookie) {
  return f.app.fetch(new Request(`${URL_BASE}/age-confirm/password`, {
    method: 'POST', headers: { 'content-type': 'application/x-www-form-urlencoded', cookie },
    body: new URLSearchParams({ handle, age_confirm: 'yes' }),
  }));
}

const completeRows = (f) => f.stateFor('google-age-confirmation').sql.exec('SELECT COUNT(*) AS n FROM age_confirmations WHERE claimed=1 AND result IS NOT NULL').toArray()[0].n;

test('the bound rejects a promise that never answers', async () => {
  await assert.rejects(withIdentityRpcTimeout(new Promise(() => {}), 20), (error) => error.name === 'IdentityRpcTimeout');
});

test('the normal gate still resumes to the service', async () => {
  const f = await setup();
  const gate = await beginGate(f);
  const done = await confirm(f, gate.handle, gate.cookie);
  assert.equal(done.status, 302, 'login resumes to the original service');
  assert.notEqual(f.registry().ageConfirmedAt({ accountId: gate.accountId }), null);
  assert.equal(completeRows(f), 1);
});

const setBehavior = (f, behavior) => Object.assign(f.behavior, { kind: 'ok', name: undefined }, behavior);

test('an RPC that never answers is cut by the bound and the same form retries', async () => {
  const f = await setup({ timeoutMs: 30 });
  const capture = captureConsoleErrors();
  const gate = await beginGate(f);
  setBehavior(f, { kind: 'hang' });
  const failed = await confirm(f, gate.handle, gate.cookie);
  capture.restore();
  assert.equal(failed.status, 503, 'fail-closed');
  assert.ok(capture.entries.some((e) => e.auth_stage === 'identity_authority_rpc_error' && e.outcome === 'timeout'), 'timeout is named');
  assert.ok(capture.entries.some((e) => e.auth_stage === 'age_confirm_resume_failed'), 'resume stage is named');

  f.behavior.kind = 'ok';
  const retried = await confirm(f, gate.handle, gate.cookie);
  assert.equal(retried.status, 302, 'the released form completes on retry');
  assert.equal(f.registry().sql.exec('SELECT COUNT(*) AS n FROM google_accounts').toArray()[0].n, 1, 'one account');
  assert.equal(f.stateFor('google-age-confirmation').sql.exec('SELECT COUNT(*) AS n FROM age_confirmations').toArray()[0].n, 1, 'one age row');
  assert.equal(completeRows(f), 1);
});

test('a dropped connection is logged as disconnected and the form retries', async () => {
  const f = await setup();
  const capture = captureConsoleErrors();
  const gate = await beginGate(f);
  setBehavior(f, { kind: 'throw', name: 'NetworkConnectionLost' });
  const failed = await confirm(f, gate.handle, gate.cookie);
  capture.restore();
  assert.equal(failed.status, 503);
  assert.ok(capture.entries.some((e) => e.auth_stage === 'identity_authority_rpc_error' && e.outcome === 'disconnected'));

  f.behavior.kind = 'ok';
  assert.equal((await confirm(f, gate.handle, gate.cookie)).status, 302);
});

test('a rejected link result is named a rejection and stays retryable', async () => {
  const f = await setup();
  const capture = captureConsoleErrors();
  const gate = await beginGate(f);
  setBehavior(f, { kind: 'bad' });
  const failed = await confirm(f, gate.handle, gate.cookie);
  capture.restore();
  assert.equal(failed.status, 503);
  const rejected = capture.entries.find((e) => e.auth_stage === 'identity_authority_rejected');
  assert.ok(rejected, 'the rejection names its closed code');
  assert.equal(rejected.code, 'link_shape_mismatch');
  assert.equal(rejected.expected_subject_sent, true);

  f.behavior.kind = 'ok';
  assert.equal((await confirm(f, gate.handle, gate.cookie)).status, 302);
});

test('an RPC error keeps the form answerable', async () => {
  const f = await setup();
  const gate = await beginGate(f);
  setBehavior(f, { kind: 'throw', name: 'Error' });
  assert.equal((await confirm(f, gate.handle, gate.cookie)).status, 503);
  f.behavior.kind = 'ok';
  assert.equal((await confirm(f, gate.handle, gate.cookie)).status, 302);
});

test('a store failure is named with its stage and the form stays answerable', async () => {
  const f = await setup({ storeFailure: true });
  const capture = captureConsoleErrors();
  const gate = await beginGate(f);
  const failed = await confirm(f, gate.handle, gate.cookie);
  capture.restore();
  assert.equal(failed.status, 503);
  assert.ok(capture.entries.some((e) => e.auth_stage === 'age_confirm_store_failed'));
  assert.equal((await confirm(f, gate.handle, gate.cookie)).status, 302);
});

test('the state object logs the failing method and the error name only', async () => {
  const capture = captureConsoleErrors();
  try {
    const object = new AuthStateObject({ storage: storage(), blockConcurrencyWhile: (fn) => fn() }, {});
    const response = await object.fetch(new Request('https://internal/putAccount', { method: 'POST', body: JSON.stringify({}) }));
    assert.equal(response.status, 500);
    const line = capture.entries.find((e) => e.auth_stage === 'auth_state_failure');
    assert.ok(line, 'the state failure is logged');
    assert.equal(line.action, 'putAccount');
    assert.ok(typeof line.error === 'string' && line.error.length <= 64);
    assert.ok(!('message' in line), 'no exception message is logged');
  } finally {
    capture.restore();
  }
});