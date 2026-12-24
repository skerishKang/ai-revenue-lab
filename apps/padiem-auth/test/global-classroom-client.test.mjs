// The registered global-classroom client, exactly as the Worker config carries it.
// The private halves of its keys are not here, so the signature tests put
// throwaway keys under the registered key ids; everything else is the real entry.
import test from 'node:test';
import assert from 'node:assert/strict';
import { DatabaseSync } from 'node:sqlite';
import { readFileSync } from 'node:fs';
import { AuthState } from '../state.mjs';
import { createApp, AuthStateObject } from '../worker.mjs';
import { emailAssertionField } from '../email-assertion.mjs';
import { emailConfirmationRedirectFor } from '../email-confirmation.mjs';
import { withProductBoundary } from './authority-products.mjs';
import { passPasswordAgeGate } from './google-age-gate.mjs';

const CLIENT = 'global-classroom';
const url = 'https://auth.padiem.net';
const EMAIL = 'user@example.invalid';
const PASSWORD = 'correct-horse-battery';
const PRODUCTION_KID = 'global-classroom-production-4dd11fa04a3ce171';
const PREVIEW_KID = 'global-classroom-preview-f9053bdc34aadee7';
const REVIEWED = {
  id: CLIENT,
  password_login: true,
  profile_claims: ['email', 'email_verified', 'name'],
  redirect_uris: [
    'https://global-classroom-8ff.pages.dev/auth/callback',
    'https://classroom.padiem.net/auth/callback',
    'https://auth-preview.global-classroom-8ff.pages.dev/auth/callback',
  ],
  jwks: { keys: [
    { kty: 'EC', crv: 'P-256', x: '29zfi3vxS9k1RtDAe-TwBDHR1wYIyyIVe4mLo5moIBM', y: 'PFR3j9CqA2h5guJoG7MguV51NeH12Ixhz1ABT4rOiDQ', kid: PRODUCTION_KID, alg: 'ES256', use: 'sig' },
    { kty: 'EC', crv: 'P-256', x: 'LNOh6ds6fZNX_P-M1uRwQiG6cPh0nXKdJgq-JIYMKvc', y: 'u2WysxEUHFaiR3qeeeoFycugQNJkhy4iVwKhv3VspTo', kid: PREVIEW_KID, alg: 'ES256', use: 'sig' },
  ] },
};
const registered = JSON.parse(readFileSync(new URL('../wrangler.toml', import.meta.url), 'utf8')
  .match(/^PADIEM_AUTH_CLIENTS = '''(.*)'''$/m)[1])[CLIENT];

const b64 = x => Buffer.from(x).toString('base64url');
const j64 = x => b64(JSON.stringify(x));
const sum = async x => b64(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(x)));
const rand = () => b64(crypto.getRandomValues(new Uint8Array(32)));
const pair = () => crypto.subtle.generateKey({ name: 'ECDSA', namedCurve: 'P-256' }, true, ['sign', 'verify']);

function storage() {
  const db = new DatabaseSync(':memory:');
  return { sql: { exec(q, ...p) { const stmt = db.prepare(q); if (stmt.columns().length) { const rows = stmt.all(...p); return { toArray: () => rows }; } stmt.run(...p); return { toArray: () => [] }; } },
    transactionSync(fn) { db.exec('BEGIN'); try { const out = fn(); db.exec('COMMIT'); return out; } catch (e) { db.exec('ROLLBACK'); throw e; } } };
}

async function setup({ realKeys = false } = {}) {
  const signing = await pair(), production = await pair(), preview = await pair(), foreign = await pair();
  const refreshKey = await crypto.subtle.importKey('raw', new Uint8Array(32).fill(8), 'AES-GCM', false, ['encrypt', 'decrypt']);
  const identityKey = await crypto.subtle.importKey('raw', new Uint8Array(32).fill(9), { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']);
  const publicSigning = await crypto.subtle.exportKey('jwk', signing.publicKey); publicSigning.kid = 'auth';
  const client = structuredClone(registered);
  if (!realKeys) for (const [kid, key] of [[PRODUCTION_KID, production], [PREVIEW_KID, preview]]) {
    const { x, y } = await crypto.subtle.exportKey('jwk', key.publicKey);
    Object.assign(client.jwks.keys.find(item => item.kid === kid), { x, y });
  }
  const linked = [];
  const authority = withProductBoundary({ async resolve_or_create_product_link(v) { linked.push(v); return { ok: true, link: { state: 'active', product_id: v.product_id, product_user_id: v.product_user_id, canonical_subject_id: 'sub_classroom' } }; } });
  const objects = new Map();
  const stateFor = id => { if (!objects.has(id)) { let queue = Promise.resolve(); const state = { storage: storage(), blockConcurrencyWhile(fn) { const next = queue.then(fn); queue = next.catch(() => {}); return next; } }; objects.set(id, id === 'google-account-registry' ? new AuthStateObject(state, { IDENTITY_AUTHORITY: authority }) : new AuthState(state)); } return objects.get(id); };
  const app = createApp({
    clients: { [CLIENT]: client }, googleClientId: 'google-client', googleClientSecret: 'synthetic', identityKey, refreshKey,
    adminSecret: 'synthetic-admin-secret', accountDeleteRpcSecret: 'synthetic-account-delete-secret-32chars',
    passwordRpcSecret: 'synthetic-password-rpc-secret-32chars-min', passwordRpcOrigin: 'https://chat.padiem.net',
    signingKey: signing.privateKey, signingKid: 'auth', jwks: { keys: [publicSigning] }, stateFor, now: () => 1000,
    async fetcher(address) {
      assert.equal(new URL(address).pathname, '/internal/password-verify');
      return Response.json({ ok: true, product_user_id: 'usr_classroom000000000000000000000', credential_epoch: '2026-11-12T00:00:00+00:00' });
    },
  });
  async function start(redirectUri) {
    const verifier = rand(), state = rand();
    const q = new URLSearchParams({ client_id: CLIENT, redirect_uri: redirectUri, state, code_challenge: await sum(verifier), code_challenge_method: 'S256' });
    return { verifier, state, response: await app.fetch(new Request(url + '/login?' + q)) };
  }
  // One whole first login by email, ending with the code at the callback.
  async function login(redirectUri) {
    const { verifier, state, response } = await start(redirectUri);
    assert.equal(response.status, 200);
    const html = await response.text(), cookie = response.headers.get('set-cookie').split(';')[0];
    const formState = decodeURIComponent(html.match(/\/login\/password\?state=([A-Za-z0-9._%-]+)/)[1]);
    const raw = await app.fetch(new Request(url + '/login/password?state=' + encodeURIComponent(formState), { method: 'POST', headers: { 'content-type': 'application/x-www-form-urlencoded', cookie }, body: new URLSearchParams({ email: EMAIL, password: PASSWORD }) }));
    const done = await passPasswordAgeGate(r => app.fetch(r), raw, cookie, url);
    assert.equal(done.status, 302);
    const target = new URL(done.headers.get('location'));
    assert.equal(target.origin + target.pathname, redirectUri);
    assert.equal(target.searchParams.get('state'), state);
    return { code: target.searchParams.get('code'), verifier, redirectUri };
  }
  async function exchange({ code, verifier, redirectUri }, { kid, key }) {
    const input = j64({ alg: 'ES256', kid }) + '.' + j64({ iss: CLIENT, sub: CLIENT, aud: url + '/token', iat: 1000, exp: 1100, jti: rand() });
    const signature = b64(await crypto.subtle.sign({ name: 'ECDSA', hash: 'SHA-256' }, key.privateKey, new TextEncoder().encode(input)));
    return app.fetch(new Request(url + '/token', { method: 'POST', body: new URLSearchParams({ client_id: CLIENT, client_assertion_type: 'urn:ietf:params:oauth:client-assertion-type:jwt-bearer', client_assertion: input + '.' + signature, grant_type: 'authorization_code', code, code_verifier: verifier, redirect_uri: redirectUri }) }));
  }
  return { start, login, exchange, linked, production, preview, foreign };
}

test('the registered client is exactly the reviewed one, with public keys only', async () => {
  assert.deepEqual(registered, REVIEWED);
  for (const key of registered.jwks.keys) {
    assert.equal('d' in key, false);
    await crypto.subtle.importKey('jwk', key, { name: 'ECDSA', namedCurve: 'P-256' }, false, ['verify']);
  }
});

test('a first login at every registered callback gets an account number and three profile fields', async () => {
  for (const redirectUri of REVIEWED.redirect_uris) {
    const f = await setup();
    const response = await f.exchange(await f.login(redirectUri), { kid: PRODUCTION_KID, key: f.production });
    assert.equal(response.status, 200);
    const body = await response.json();
    assert.deepEqual(f.linked.map(item => item.product_id), [CLIENT]);
    assert.equal(body.account_id, 'sub_classroom');
    assert.equal(JSON.parse(Buffer.from(body.access_token.split('.')[1], 'base64url')).aud, CLIENT);
    // Nobody confirmed this mailbox: the client can only know that from the flag.
    assert.deepEqual(body.profile, { email: EMAIL, email_verified: false, name: '' });
    assert.equal('email_assertion' in body, false);
  }
});

test('a callback that differs by one character is refused', async () => {
  const f = await setup();
  for (const uri of REVIEWED.redirect_uris) {
    assert.equal((await f.start(uri)).response.status, 200);
    const variants = [uri + '/', uri + '?', uri.slice(0, -1), uri.replace('https:', 'http:'), uri.replace('/auth/', '/Auth/'), uri.replace('classroom', 'classr0om')];
    for (const wrong of variants) {
      const { response } = await f.start(wrong);
      assert.equal(response.status, 400, wrong);
      assert.deepEqual(await response.json(), { error: 'invalid_request' });
    }
  }
  // The exchange holds the same line as the login start.
  const login = await f.login(REVIEWED.redirect_uris[1]);
  const moved = await f.exchange({ ...login, redirectUri: login.redirectUri + '/' }, { kid: PRODUCTION_KID, key: f.production });
  assert.equal(moved.status, 400);
});

test('the production and preview keys are accepted and any other key is refused', async () => {
  const f = await setup();
  for (const [kid, key] of [[PRODUCTION_KID, f.production], [PREVIEW_KID, f.preview]]) {
    assert.equal((await f.exchange(await f.login(REVIEWED.redirect_uris[0]), { kid, key })).status, 200, kid);
  }
  for (const [kid, key] of [[PRODUCTION_KID, f.foreign], [PREVIEW_KID, f.foreign], ['unregistered', f.production],
    [PRODUCTION_KID, f.preview], [PREVIEW_KID, f.production]]) {
    const refused = await f.exchange(await f.login(REVIEWED.redirect_uris[0]), { kid, key });
    assert.equal(refused.status, 401, kid);
    assert.deepEqual(await refused.json(), { error: 'invalid_client' });
  }
});

test('a foreign key cannot sign under the real registered key ids', async () => {
  const f = await setup({ realKeys: true });
  for (const kid of [PRODUCTION_KID, PREVIEW_KID]) {
    assert.equal((await f.exchange(await f.login(REVIEWED.redirect_uris[0]), { kid, key: f.foreign })).status, 401, kid);
  }
});

test('the client carries none of the permissions reserved for other products', async () => {
  assert.equal(emailConfirmationRedirectFor(registered), null);
  assert.deepEqual(await emailAssertionField({ clientId: CLIENT, secret: 'x'.repeat(48), profile: { email: EMAIL, email_verified: true, name: '' }, sub: 'sub_classroom', now: 1000 }), {});
});
