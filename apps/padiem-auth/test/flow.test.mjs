import test from 'node:test';
import assert from 'node:assert/strict';
import { createHmac, randomUUID } from 'node:crypto';
import { DatabaseSync } from 'node:sqlite';
import { AuthState } from '../state.mjs';
import { createApp, AuthStateObject, identityFingerprint } from '../worker.mjs';
import { NOT_AN_IDENTITY_PRODUCT, REGISTERED_CLIENTS, withProductBoundary } from './authority-products.mjs';
import { passGoogleAgeGate } from './google-age-gate.mjs';

const url = 'https://auth.padiem.net';
const b64 = x => Buffer.from(x).toString('base64url');
const j64 = x => b64(JSON.stringify(x));
const sum = async x => b64(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(x)));
const rand = () => b64(crypto.getRandomValues(new Uint8Array(32)));
const DELETE_RPC_SECRET = 'synthetic-account-delete-secret-32chars';
function signedDeletionRequest(accountId, {
  at = 1000,
  serviceId = randomUUID(),
  operationId = randomUUID(),
  path = '/internal/account-delete/prepare',
  secret = DELETE_RPC_SECRET
} = {}) {
  const body = Buffer.from(JSON.stringify({ account_id: accountId, operation_id: operationId }));
  const canonical = Buffer.concat([
    Buffer.from(`v2\nPOST\n${path}\n${at}\n${serviceId}\n`, 'utf8'),
    body
  ]);
  const proof = 'v2=' + createHmac('sha256', secret).update(canonical).digest('hex');
  return new Request(`${url}${path}`, {
    method: 'POST',
    headers: {
      'content-type': 'application/json',
      'x-padiem-service-at': String(at),
      'x-padiem-service-id': serviceId,
      'x-padiem-service-proof': proof
    },
    body
  });
}
function storage() {
  const db = new DatabaseSync(':memory:');
  return { sql: { exec(q, ...p) { const stmt = db.prepare(q); if (stmt.columns().length) { const rows = stmt.all(...p); return { toArray: () => rows }; } stmt.run(...p); return { toArray: () => [] }; } },
    transactionSync(fn) { db.exec('BEGIN'); try { const out = fn(); db.exec('COMMIT'); return out; } catch (e) { db.exec('ROLLBACK'); throw e; } } };
}
async function setup({ advanceDuringExchange = false, clientId = 'lovetree-4-0', profile = false, mode = 'off', accountCreatedAtClaims = false } = {}) {
  const google = await crypto.subtle.generateKey({ name: 'RSASSA-PKCS1-v1_5', modulusLength: 2048, publicExponent: new Uint8Array([1, 0, 1]), hash: 'SHA-256' }, true, ['sign', 'verify']);
  const googleJwk = await crypto.subtle.exportKey('jwk', google.publicKey); googleJwk.kid = 'google';
  const signing = await crypto.subtle.generateKey({ name: 'ECDSA', namedCurve: 'P-256' }, true, ['sign', 'verify']);
  const refreshKey = await crypto.subtle.importKey('raw', new Uint8Array(32).fill(8), 'AES-GCM', false, ['encrypt', 'decrypt']);
  const identityKey = await crypto.subtle.importKey('raw', new Uint8Array(32).fill(9), { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']);
  const publicSigning = await crypto.subtle.exportKey('jwk', signing.publicKey); publicSigning.kid = 'auth';
  const client = await crypto.subtle.generateKey({ name: 'ECDSA', namedCurve: 'P-256' }, true, ['sign', 'verify']);
  const publicClient = await crypto.subtle.exportKey('jwk', client.publicKey); publicClient.kid = 'client';
  let nonce = ''; let linked = null; let authorityCalls = 0; let registrationCalls = 0; let t = 1000;
  const authority = withProductBoundary({ async resolve_or_create_product_link(v) { authorityCalls++; linked = v; return { ok: true, link: { state: 'active', product_id: v.product_id, product_user_id: v.product_user_id, canonical_subject_id: 'sub_existing' } }; },
    async resolve_or_create_identity_subject(v) { registrationCalls++; return { ok: true, canonical_subject_id: 'sub_existing', account_created_at: 700, already_registered: true }; } });
  const objects = new Map(); const stateFor = id => { if (!objects.has(id)) { let queue = Promise.resolve(); const state = { storage: storage(), blockConcurrencyWhile(fn) { const next = queue.then(fn); queue = next.catch(() => {}); return next; } }; objects.set(id, id === 'google-account-registry' ? new AuthStateObject(state, { IDENTITY_AUTHORITY: authority, PADIEM_AUTH_ACCOUNT_ISSUER_MODE: mode }) : new AuthState(state)); } return objects.get(id); };
  const app = createApp({ clients: { [clientId]: { id: clientId, ...(profile ? {profile_claims: Array.isArray(profile) ? profile : ['email','email_verified','name','picture']} : {}), redirect_uris: ['https://lovetree.example/auth/callback'], jwks: { keys: [publicClient] } } }, googleClientId: 'google-client', googleClientSecret: 'synthetic', identityKey, refreshKey, adminSecret: 'synthetic-admin-secret', accountDeleteRpcSecret: DELETE_RPC_SECRET, signingKey: signing.privateKey, signingKid: 'auth', jwks: { keys: [publicSigning] }, stateFor, now: () => t, accountCreatedAtClaims,
    async fetcher(address, options) { assert.equal(options.redirect, 'manual'); if (address.includes('/certs')) return Response.json({ keys: [googleJwk] });
      if (advanceDuringExchange) t += 1;
      const h = j64({ alg: 'RS256', kid: 'google' }), p = j64({ iss: 'https://accounts.google.com', aud: 'google-client', sub: 'google-sub', email: 'test@example.invalid', email_verified: true, name: 'Test User', picture: '', nonce, iat: advanceDuringExchange ? t : 999, exp: 1100 });
      const input = `${h}.${p}`, sig = await crypto.subtle.sign('RSASSA-PKCS1-v1_5', google.privateKey, new TextEncoder().encode(input));
      return Response.json({ id_token: `${input}.${b64(sig)}` }); } });
  async function assertion() { const h = j64({ alg: 'ES256', kid: 'client' }), p = j64({ iss: clientId, sub: clientId, aud: `${url}/token`, iat: 1000, exp: 1100, jti: rand() });
    const input = `${h}.${p}`, sig = await crypto.subtle.sign({ name: 'ECDSA', hash: 'SHA-256' }, client.privateKey, new TextEncoder().encode(input)); return `${input}.${b64(sig)}`; }
  async function post(path, fields, extraHeaders = {}) { const params = new URLSearchParams({ client_id: clientId, client_assertion_type: 'urn:ietf:params:oauth:client-assertion-type:jwt-bearer', client_assertion: await assertion(), ...fields }); return app.fetch(new Request(`${url}${path}`, { method: 'POST', headers: extraHeaders, body: params })); }
  async function callbackResponse() { const verifier = rand(), state = rand(), redirectUri = 'https://lovetree.example/auth/callback';
    const start = new URL(`${url}/login`); for (const [k,v] of Object.entries({ client_id: clientId, redirect_uri: redirectUri, state, code_challenge: await sum(verifier), code_challenge_method: 'S256' })) start.searchParams.set(k,v);
    const begun = await app.fetch(new Request(start)); assert.equal(begun.status, 302); const googleURL = new URL(begun.headers.get('location')); nonce = googleURL.searchParams.get('nonce');
    const callback = new URL(`${url}/oauth/google/callback`); callback.searchParams.set('state', googleURL.searchParams.get('state')); callback.searchParams.set('code', 'synthetic-code');
    const cookie = begun.headers.get('set-cookie').split(';')[0];
    const gated = await app.fetch(new Request(callback, { headers: { cookie } }));
    const done = await passGoogleAgeGate((r) => app.fetch(r), gated, cookie);
    return { done, verifier, state, redirectUri }; }
  async function login() { const { done, verifier, state, redirectUri } = await callbackResponse(); assert.equal(done.status, 302);
    const target = new URL(done.headers.get('location')); assert.equal(target.searchParams.get('state'), state); assert.equal(linked.provider_subject, 'google-sub'); assert.equal(done.headers.get('location').includes('test@example.invalid'), false); assert.equal(done.headers.get('location').includes('google-sub'), false);
    return { code: target.searchParams.get('code'), verifier, redirectUri }; }
  return { app, post, login, callbackResponse, publicSigning, stateFor, setNow(value) { t = value; }, calls() { return authorityCalls; }, registrations() { return registrationCalls; }, block() { stateFor('google-account-registry').setAccountStatus({ accountId: 'sub_existing', blocked: true }); } };
}

test('a token issued after callback starts uses the current verification time', async () => {
  const f = await setup({ advanceDuringExchange: true });
  const login = await f.login();
  assert.ok(login.code);
});

test('synthetic Google login, code exchange, refresh, replay revocation and JWKS', async () => {
  const f = await setup(); const l = await f.login();
  const fields = { grant_type: 'authorization_code', code: l.code, code_verifier: l.verifier, redirect_uri: l.redirectUri };
  const results = await Promise.all([f.post('/token', fields), f.post('/token', fields)]);
  assert.deepEqual(results.map(x => x.status).sort(), [200, 400]);
  const minted = await results.find(x => x.status === 200).json();
  const parts = minted.access_token.split('.');
  const key = await crypto.subtle.importKey('jwk', f.publicSigning, { name: 'ECDSA', namedCurve: 'P-256' }, false, ['verify']);
  assert.equal(await crypto.subtle.verify({ name: 'ECDSA', hash: 'SHA-256' }, key, Buffer.from(parts[2], 'base64url'), new TextEncoder().encode(`${parts[0]}.${parts[1]}`)), true);
  assert.equal(JSON.parse(Buffer.from(parts[1], 'base64url')).exp, 1900);
  assert.equal(JSON.parse(Buffer.from(parts[1], 'base64url')).account_id, 'sub_existing');
  assert.equal(JSON.parse(Buffer.from(parts[1], 'base64url')).sub, 'sub_existing');
  assert.deepEqual(JSON.parse(Buffer.from(parts[1], 'base64url')).amr, ['google']);
  const refreshed = await f.post('/token', { grant_type: 'refresh_token', refresh_token: minted.refresh_token }); assert.equal(refreshed.status, 200);
  const firstResult = await refreshed.json();
  assert.deepEqual(JSON.parse(Buffer.from(firstResult.access_token.split('.')[1], 'base64url')).amr, ['google']);
  const within = await f.post('/token', { grant_type: 'refresh_token', refresh_token: minted.refresh_token });
  assert.equal(within.status, 200);
  assert.deepEqual(await within.json(), firstResult);
  f.setNow(1030);
  assert.equal((await f.post('/token', { grant_type: 'refresh_token', refresh_token: minted.refresh_token })).status, 400);
  assert.equal((await f.post('/token', { grant_type: 'refresh_token', refresh_token: firstResult.refresh_token })).status, 400);
  assert.equal((await f.app.fetch(new Request(`${url}/.well-known/jwks.json`))).status, 200);
});

test('B62 token exchange returns bounded correlated server timing', async () => {
  const f = await setup({ clientId: 'b62' }), l = await f.login();
  const fields = { grant_type: 'authorization_code', code: l.code, code_verifier: l.verifier, redirect_uri: l.redirectUri };
  const output = [];
  const originalLog = console.log;
  console.log = line => output.push(String(line));
  let response;
  try {
    response = await f.post('/token', fields, { 'x-request-id': 'synthetic-request-42' });
  } finally {
    console.log = originalLog;
  }
  assert.equal(response.status, 200);
  const timing = response.headers.get('server-timing');
  assert.match(timing, /^auth_client;dur=\d+\.\d{2}, auth_code;dur=\d+\.\d{2}, auth_sign;dur=\d+\.\d{2}, auth_total;dur=\d+\.\d{2}$/);
  assert.equal(output.length, 1);
  const event = JSON.parse(output[0]);
  assert.deepEqual(Object.keys(event).sort(), [
    'auth_stage', 'body_parse_ms', 'client_auth_ms', 'code_exchange_ms',
    'request_id', 'token_sign_ms', 'total_ms',
  ]);
  assert.equal(event.auth_stage, 'token_timing');
  assert.equal(event.request_id, 'synthetic-request-42');
  assert.equal(timing.includes(l.code), false);
  assert.equal(output[0].includes('google-sub'), false);
});

test('rejects non-allowlisted callback', async () => {
  const f = await setup(); const q = new URLSearchParams({ client_id: 'lovetree-4-0', redirect_uri: 'https://evil.example', state: rand(), code_challenge: rand(), code_challenge_method: 'S256' });
  assert.equal((await f.app.fetch(new Request(`${url}/login?${q}`))).status, 400);
});

test('logout requires the current refresh credential and prevents refresh', async () => {
  const f = await setup(), l = await f.login();
  const response = await f.post('/token', { grant_type: 'authorization_code', code: l.code, code_verifier: l.verifier, redirect_uri: l.redirectUri });
  const { refresh_token: refresh } = await response.json();
  const forged = refresh.split('.'); forged[2] = rand();
  assert.equal((await f.post('/logout', { refresh_token: forged.join('.') })).status, 400);
  assert.equal((await f.post('/logout', { refresh_token: refresh })).status, 200);
  assert.equal((await f.post('/token', { grant_type: 'refresh_token', refresh_token: refresh })).status, 400);
});

test('revoked authority link prevents refresh', async () => {
  const f = await setup(), l = await f.login();
  const response = await f.post('/token', { grant_type: 'authorization_code', code: l.code, code_verifier: l.verifier, redirect_uri: l.redirectUri });
  const { refresh_token: refresh } = await response.json();
  f.block();
  assert.equal((await f.post('/token', { grant_type: 'refresh_token', refresh_token: refresh })).status, 400);
});

test('first login calls authority once; known account and refresh never do', async () => {
  const f = await setup(), l = await f.login();
  assert.equal(f.calls(), 1);
  const response = await f.post('/token', { grant_type: 'authorization_code', code: l.code, code_verifier: l.verifier, redirect_uri: l.redirectUri });
  const { refresh_token: refresh } = await response.json();
  assert.equal((await f.post('/token', { grant_type: 'refresh_token', refresh_token: refresh })).status, 200);
  assert.equal(f.calls(), 1);
  await f.login();
  assert.equal(f.calls(), 1);
});

test('simultaneous first registrations serialize the authority lookup', async () => {
  const f = await setup();
  const registry = f.stateFor('google-account-registry');
  const request = { fingerprint: 'synthetic', productId: 'lovetree-4-0', userId: 'usr_synthetic', subject: 'synthetic-subject' };
  const values = await Promise.all([registry.resolveAccount(request), registry.resolveAccount(request)]);
  assert.equal(values[0].account_id, 'sub_existing');
  assert.equal(values[1].account_id, 'sub_existing');
  assert.equal(f.calls(), 1);
});

test('private account-block endpoint requires its secret and closes refresh', async () => {
  const f = await setup(), l = await f.login();
  const response = await f.post('/token', { grant_type: 'authorization_code', code: l.code, code_verifier: l.verifier, redirect_uri: l.redirectUri });
  const { refresh_token: refresh } = await response.json();
  const block = token => f.app.fetch(new Request(`${url}/internal/account-block`, { method: 'POST', headers: { authorization: token }, body: JSON.stringify({ account_id: 'sub_existing' }) }));
  assert.equal((await block('Bearer wrong')).status, 401);
  assert.equal((await block('Bearer synthetic-admin-secret')).status, 200);
  assert.equal((await block('Bearer synthetic-admin-secret')).status, 200);
  assert.equal((await f.post('/token', { grant_type: 'refresh_token', refresh_token: refresh })).status, 400);
});

test('blocking an account before its first login persists a tombstone', async () => {
  const f = await setup();
  const block = await f.app.fetch(new Request(`${url}/internal/account-block`, { method: 'POST', headers: { authorization: 'Bearer synthetic-admin-secret' }, body: JSON.stringify({ account_id: 'sub_existing' }) }));
  assert.equal(block.status, 200);
  await assert.rejects(() => f.login());
});

test('identity fingerprints are keyed and differ across secrets', async () => {
  const key = bytes => crypto.subtle.importKey('raw', new Uint8Array(32).fill(bytes), { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']);
  const a = await identityFingerprint(await key(1), 'google-sub');
  assert.equal(a, await identityFingerprint(await key(1), 'google-sub'));
  assert.notEqual(a, await identityFingerprint(await key(2), 'google-sub'));
  assert.equal(a.includes('google-sub'), false);
});

test('concurrent refresh requests return the same rotated token pair', async () => {
  const f = await setup(), l = await f.login();
  const minted = await (await f.post('/token', { grant_type: 'authorization_code', code: l.code, code_verifier: l.verifier, redirect_uri: l.redirectUri })).json();
  const params = { grant_type: 'refresh_token', refresh_token: minted.refresh_token };
  const [a, b] = await Promise.all([f.post('/token', params), f.post('/token', params)]);
  assert.equal(a.status, 200); assert.equal(b.status, 200);
  const first = await a.json(), second = await b.json();
  assert.deepEqual(first, second);
  assert.notEqual(first.refresh_token, minted.refresh_token);
  assert.equal((await f.post('/token', { grant_type: 'refresh_token', refresh_token: first.refresh_token })).status, 200);
  // Reusing anything older than the immediate predecessor is still a replay.
  assert.equal((await f.post('/token', params)).status, 400);
});

test('b62 code exchange releases profile only server side and once', async () => {
  const f = await setup({clientId: 'b62', profile: true});
  const login = await f.login();
  const fields = {grant_type:'authorization_code', code: login.code, code_verifier: login.verifier, redirect_uri: login.redirectUri};
  const response = await f.post('/token', fields);
  assert.equal(response.status, 200);
  const body = await response.json();
  assert.equal(body.account_id, 'sub_existing');
  assert.deepEqual(body.profile, {email:'test@example.invalid', email_verified:true, name:'Test User', picture:''});
  assert.equal(JSON.stringify(body).includes('google-sub'), false);
  assert.equal((await f.post('/token', fields)).status, 400);
  const refreshed = await (await f.post('/token', {grant_type:'refresh_token', refresh_token:body.refresh_token})).json();
  assert.equal('profile' in refreshed, false);
});

test('unlisted service does not receive profile', async () => {
  const f = await setup(), login = await f.login();
  const body = await (await f.post('/token', {grant_type:'authorization_code', code:login.code, code_verifier:login.verifier, redirect_uri:login.redirectUri})).json();
  assert.equal('profile' in body, false);
  assert.equal(JSON.stringify(body).includes('test@example.invalid'), false);
});

test('existing other-product account can safely add b62 without identity drift', async () => {
  const f = await setup();
  const registry = f.stateFor('google-account-registry');
  const base = {fingerprint:'test-fingerprint', userId:'usr_synthetic', subject:'synthetic-sub'};
  const first = await registry.resolveAccount({...base, productId:'lovetree-4-0'});
  const second = await registry.resolveAccount({...base, productId:'b62'});
  assert.equal(first.account_id, second.account_id);
  assert.equal(f.calls(), 2);
});

test('b62 existing account rejects a different canonical identity', async () => {
  const store = storage();
  let t = Promise.resolve();
  const state = {storage: store, blockConcurrencyWhile(fn) {const next = t.then(fn); t = next.catch(() => {}); return next;}};
  const authority = withProductBoundary({async resolve_or_create_product_link(v) {assert.equal(v.expected_canonical_subject_id, 'sub_original'); return {ok:true, link:{state:'active', product_id:v.product_id, product_user_id:v.product_user_id, canonical_subject_id:'sub_wrong'}};}});
  const registry = new AuthStateObject(state, {IDENTITY_AUTHORITY:authority});
  registry.putAccount({fingerprint:'test', accountId:'sub_original'});
  await assert.rejects(() => registry.resolveAccount({fingerprint:'test', productId:'b62', userId:'usr_test', subject:'google-sub'}));
  assert.equal(registry.accountByFingerprint('test').account_id, 'sub_original');
});

test('code profile schedules durable expiry and alarm deletes ciphertext', async () => {
  const store = storage();
  let scheduled;
  store.setAlarm = async at => { scheduled = at; };
  const state = {storage:store, blockConcurrencyWhile(fn) { return fn(); }};
  const object = new AuthStateObject(state, {});
  const expires = Math.floor(Date.now() / 1000) - 1;
  await object.createCode({digest:'d', client:'b62', redirect:'r', challenge:'c', subject:'sub_a', accountId:'sub_a', expires, encryptedProfile:'ciphertext'});
  assert.equal(scheduled, expires * 1000);
  assert.equal(store.sql.exec('SELECT * FROM code_profiles').toArray().length, 1);
  await object.alarm();
  assert.equal(store.sql.exec('SELECT * FROM code_profiles').toArray().length, 0);
});


test('signed account preparation revokes every indexed refresh session and completion stores only hash and time', async () => {
  const f = await setup();
  const login = await f.login();
  const minted = await (await f.post('/token', {
    grant_type: 'authorization_code', code: login.code,
    code_verifier: login.verifier, redirect_uri: login.redirectUri
  })).json();
  const [objectId, sessionId] = minted.refresh_token.split('.');
  const registry = f.stateFor('google-account-registry');
  assert.equal(registry.indexedAccountSessions({ accountId: 'sub_existing' }).length, 1);

  const operationId = randomUUID();
  const response = await f.app.fetch(signedDeletionRequest('sub_existing', { operationId }));
  assert.equal(response.status, 200);
  assert.deepEqual(await response.json(), { ok: true, prepared: true, revoked_sessions: 1 });
  assert.ok(registry.accountById('sub_existing'));
  assert.equal(registry.sql.exec('SELECT * FROM account_deletion_audit').toArray().length, 0);
  assert.equal(f.stateFor(objectId).sql.exec('SELECT revoked FROM sessions WHERE id=?', sessionId).toArray()[0].revoked, 1);
  assert.equal((await f.post('/token', { grant_type: 'refresh_token', refresh_token: minted.refresh_token })).status, 400);

  const completed = await f.app.fetch(signedDeletionRequest('sub_existing', {
    operationId,
    path: '/internal/account-delete/complete'
  }));
  assert.equal(completed.status, 200);
  assert.deepEqual(await completed.json(), { ok: true, deleted: true });
  assert.equal(registry.accountById('sub_existing'), null);

  const columns = registry.sql.exec('PRAGMA table_info(account_deletion_audit)').toArray().map(row => row.name).sort();
  assert.deepEqual(columns, ['account_id_hash', 'deleted_at']);
  const audit = registry.sql.exec('SELECT account_id_hash,deleted_at FROM account_deletion_audit').toArray();
  const expectedHash = [...new Uint8Array(await crypto.subtle.digest('SHA-256', new TextEncoder().encode('sub_existing')))]
    .map(x => x.toString(16).padStart(2, '0')).join('');
  assert.equal(audit.length, 1);
  assert.equal(audit[0].account_id_hash, expectedHash);
  assert.equal(audit[0].deleted_at, 1000);
});

test('account-delete RPC rejects invalid signatures, stale timestamps, and replayed service IDs', async () => {
  const f = await setup();
  await f.login();
  assert.equal((await f.app.fetch(signedDeletionRequest('sub_existing', { secret: 'wrong-secret-but-still-long-enough-000' }))).status, 401);
  assert.equal((await f.app.fetch(signedDeletionRequest('sub_existing', { at: 699 }))).status, 401);

  const serviceId = randomUUID();
  assert.equal((await f.app.fetch(signedDeletionRequest('sub_existing', { serviceId }))).status, 200);
  assert.equal((await f.app.fetch(signedDeletionRequest('sub_existing', { serviceId }))).status, 409);
});

test('session revocation failure keeps the account mapped and the service can retry then complete', async () => {
  const f = await setup();
  const login = await f.login();
  const minted = await (await f.post('/token', {
    grant_type: 'authorization_code', code: login.code,
    code_verifier: login.verifier, redirect_uri: login.redirectUri
  })).json();
  const [objectId] = minted.refresh_token.split('.');
  const sessionStore = f.stateFor(objectId);
  const original = sessionStore.forceRevokeForAccountDeletion;
  sessionStore.forceRevokeForAccountDeletion = () => { throw new Error('synthetic failure'); };

  const failed = await f.app.fetch(signedDeletionRequest('sub_existing'));
  assert.equal(failed.status, 503);
  assert.ok(f.stateFor('google-account-registry').accountById('sub_existing'));
  sessionStore.forceRevokeForAccountDeletion = (...args) => original.apply(sessionStore, args);

  const operationId = randomUUID();
  const retried = await f.app.fetch(signedDeletionRequest('sub_existing', { operationId }));
  assert.equal(retried.status, 200);
  assert.ok(f.stateFor('google-account-registry').accountById('sub_existing'));
  const completed = await f.app.fetch(signedDeletionRequest('sub_existing', {
    operationId,
    path: '/internal/account-delete/complete'
  }));
  assert.equal(completed.status, 200);
  assert.equal(f.stateFor('google-account-registry').accountById('sub_existing'), null);
});

test('signed abort releases the pending lock while preserving common login', async () => {
  const f = await setup();
  await f.login();
  const operationId = randomUUID();
  assert.equal((await f.app.fetch(signedDeletionRequest('sub_existing', { operationId }))).status, 200);
  const aborted = await f.app.fetch(signedDeletionRequest('sub_existing', {
    operationId,
    path: '/internal/account-delete/abort'
  }));
  assert.equal(aborted.status, 200);
  assert.deepEqual(await aborted.json(), { ok: true, aborted: true });
  assert.ok(f.stateFor('google-account-registry').accountById('sub_existing'));
  assert.equal(f.stateFor('google-account-registry').sql.exec('SELECT * FROM account_deletion_locks').toArray().length, 0);
});

// #7541: the first login of an account nobody has seen is the only moment the
// common login needs the identity authority to admit the client as a product.
// Every registered client is run through it against the authority's real
// product boundary, so a client the authority does not admit cannot be
// registered here without this failing.
for (const clientId of REGISTERED_CLIENTS) {
  const excluded = Object.hasOwn(NOT_AN_IDENTITY_PRODUCT, clientId);
  test(`first login of an unseen account through ${clientId} ${excluded ? 'is refused closed' : 'completes'}`, async () => {
    const f = await setup({ clientId });
    const { done } = await f.callbackResponse();
    if (excluded) {
      assert.equal(done.status, 503);
      assert.deepEqual(await done.json(), { error: 'authentication_unavailable' });
      assert.equal(f.calls(), 0);
      assert.equal(f.stateFor('google-account-registry').accountById('sub_existing'), null);
      return;
    }
    assert.equal(done.status, 302);
    assert.ok(new URL(done.headers.get('location')).searchParams.get('code'));
    assert.equal(f.calls(), 1);
  });
}

test('every identity-product exclusion names a registered client and a reason', () => {
  for (const [clientId, reason] of Object.entries(NOT_AN_IDENTITY_PRODUCT)) {
    assert.ok(REGISTERED_CLIENTS.includes(clientId), clientId);
    assert.ok(typeof reason === 'string' && reason.length > 40, clientId);
  }
});

async function exchangedPayload(f) {
  const login = await f.login();
  const response = await f.post('/token', {
    grant_type: 'authorization_code', code: login.code,
    code_verifier: login.verifier, redirect_uri: login.redirectUri,
  });
  const body = await response.json();
  return { status: response.status, body, payload: JSON.parse(Buffer.from(body.access_token.split('.')[1], 'base64url')) };
}

for (const clientId of ['lovetree-4-0', 'b61']) {
  test(`${clientId} has the same callback and token claims when account issuance is off or shadowed`, async () => {
    const off = await exchangedPayload(await setup({ clientId, mode: 'off' }));
    const shadow = await exchangedPayload(await setup({ clientId, mode: 'shadow' }));
    assert.equal(shadow.status, off.status);
    assert.deepEqual(Object.keys(shadow.body).sort(), Object.keys(off.body).sort());
    const comparable = value => { const claims = { ...value }; delete claims.sid; return claims; };
    assert.deepEqual(comparable(shadow.payload), comparable(off.payload));
    assert.equal('account_created_at' in off.payload, false);
    assert.equal('account_created_at' in shadow.payload, false);
  });
}

test('a Google login through global-classroom hands over the three registered profile fields', async () => {
  const { status, body, payload } = await exchangedPayload(await setup({ clientId: 'global-classroom', profile: ['email', 'email_verified', 'name'] }));
  assert.equal(status, 200);
  assert.equal(payload.aud, 'global-classroom');
  assert.deepEqual(body.profile, { email: 'test@example.invalid', email_verified: true, name: 'Test User' });
});

test('P7 on registers directly, while the account birthday claim remains independently gated', async () => {
  const onFixture = await setup({ clientId: 'lovetree-4-0', mode: 'on', accountCreatedAtClaims: true });
  const on = await exchangedPayload(onFixture);
  assert.equal(onFixture.registrations(), 1);
  assert.equal(on.payload.account_created_at, 700);
  assert.equal(on.payload.account_id, 'sub_existing');
  const stored = await onFixture.stateFor('google-account-registry').fetch(new Request('https://internal/accountCreatedAt', {
    method: 'POST', body: JSON.stringify({ accountId: 'sub_existing' }),
  }));
  assert.equal(stored.status, 200);
  assert.deepEqual(await stored.json(), { value: { account_created_at: 700 } });

  const off = await exchangedPayload(await setup({ clientId: 'lovetree-4-0', mode: 'on' }));
  assert.equal('account_created_at' in off.payload, false);
});
