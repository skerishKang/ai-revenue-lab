// #9475 follow-up: a password login ends in passwordEmailConfirmed, a
// read-only lookup of an already recorded confirmation. The DO wire must
// answer it even while the signup mail switch is off; the earlier tests
// injected stateFor directly and never crossed AuthStateObject.fetch's
// switch gate, which is what returned 404 and turned logins into
// authentication_unavailable in production.
import test from 'node:test';
import assert from 'node:assert/strict';
import { createHash, createHmac } from 'node:crypto';
import { DatabaseSync } from 'node:sqlite';
import { AuthStateObject, createApp, passwordIdentityFingerprint, stateBindingFor } from '../worker.mjs';
import { withProductBoundary } from './authority-products.mjs';
import { passPasswordAgeGate } from './google-age-gate.mjs';

const url = 'https://auth.padiem.net';
const REDIRECT = 'https://lovetree.example/auth/callback';
const EPOCH = '2026-11-12T00:00:00+00:00';
const PASSWORD = 'correct-horse-battery';
const SECRET = 'synthetic-password-rpc-secret-32chars-min';
const b64 = x => Buffer.from(x).toString('base64url');
const j64 = x => b64(JSON.stringify(x));
const sum = async x => b64(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(x)));
const rand = () => b64(crypto.getRandomValues(new Uint8Array(32)));
const sha = value => createHash('sha256').update(value).digest('hex');
const userFor = email => 'usr_' + sha(`password:${email}`).slice(0, 32);
const EMAIL = 'user@example.invalid';
const NEW_EMAIL = 'new@example.invalid';

function storage() {
  const db = new DatabaseSync(':memory:');
  return { sql: { exec(q, ...p) { const stmt = db.prepare(q); if (stmt.columns().length) { const rows = stmt.all(...p); return { toArray: () => rows }; } stmt.run(...p); return { toArray: () => [] }; } },
    transactionSync(fn) { db.exec('BEGIN'); try { const out = fn(); db.exec('COMMIT'); return out; } catch (e) { db.exec('ROLLBACK'); throw e; } } };
}

// A DO namespace whose stubs are the real AuthStateObject.fetch, so every
// state call crosses the actual wire and its switch gates.
function durableStateFor(env) {
  const objects = new Map();
  const objectFor = (name) => {
    if (!objects.has(name)) {
      const state = { id: 'synthetic', storage: { ...storage(), async setAlarm() {} }, blockConcurrencyWhile(fn) { return fn(); } };
      objects.set(name, new AuthStateObject(state, env));
    }
    return objects.get(name);
  };
  const namespace = {
    idFromName: (name) => name,
    get: (name) => ({ fetch: (url, init) => objectFor(name).fetch(new Request(url, init)) }),
  };
  return { stateFor: stateBindingFor({ AUTH_STATE: namespace }), registry: objectFor('google-account-registry') };
}

async function setup({ confirm = false } = {}) {
  const signing = await crypto.subtle.generateKey({ name: 'ECDSA', namedCurve: 'P-256' }, true, ['sign', 'verify']);
  const refreshKey = await crypto.subtle.importKey('raw', new Uint8Array(32).fill(8), 'AES-GCM', false, ['encrypt', 'decrypt']);
  const identityKey = await crypto.subtle.importKey('raw', new Uint8Array(32).fill(9), { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']);
  const publicSigning = await crypto.subtle.exportKey('jwk', signing.publicKey); publicSigning.kid = 'auth';
  const clientKey = await crypto.subtle.generateKey({ name: 'ECDSA', namedCurve: 'P-256' }, true, ['sign', 'verify']);
  const publicClient = await crypto.subtle.exportKey('jwk', clientKey.publicKey); publicClient.kid = 'client';
  const calls = [], mails = [];
  const authority = withProductBoundary({ async resolve_or_create_product_link(v) {
    return { ok: true, link: { state: 'active', product_id: v.product_id, product_user_id: v.product_user_id, canonical_subject_id: `sub_${v.product_user_id.slice(4)}` } };
  } });
  const env = { IDENTITY_AUTHORITY: authority, PADIEM_AUTH_EMAIL_CONFIRMATION_ENABLED: confirm ? 'true' : 'false' };
  const { stateFor, registry } = durableStateFor(env);
  const app = createApp({
    clients: { b62: { id: 'b62', password_login: true, profile_claims: ['email', 'email_verified', 'name', 'picture'], redirect_uris: [REDIRECT], jwks: { keys: [publicClient] } } },
    googleClientId: 'google-client', googleClientSecret: 'synthetic', identityKey, refreshKey,
    adminSecret: 'synthetic-admin-secret-32chars-minimum',
    passwordRpcSecret: SECRET, passwordRpcOrigin: 'https://chat.padiem.net', emailConfirmationEnabled: confirm,
    signingKey: signing.privateKey, signingKid: 'auth', jwks: { keys: [publicSigning] },
    stateFor, now: () => 1000, defer: async work => work,
    async fetcher(address, options) {
      const path = new URL(address).pathname, body = Buffer.from(options.body), h = options.headers;
      const canonical = Buffer.concat([Buffer.from(`v2\nPOST\n${path}\n${h['x-padiem-service-at']}\n${h['x-padiem-service-id']}\n`, 'utf8'), body]);
      assert.equal(h['x-padiem-service-proof'], 'v2=' + createHmac('sha256', SECRET).update(canonical).digest('hex'));
      const payload = JSON.parse(body.toString());
      if (path === '/internal/email-confirmation/send') {
        calls.push({ path, payload });
        const token = b64(createHash('sha256').update(`link-${mails.length}`).digest());
        mails.push({ to: payload.email, token });
        return Response.json({ ok: true, token_digest: sha('padiem-email-confirmation:v1\0' + token) });
      }
      calls.push({ path, payload: { ...payload, password: undefined } });
      if (path === '/internal/password-verify' && payload.email === EMAIL && payload.password === PASSWORD) {
        return Response.json({ ok: true, product_user_id: userFor(EMAIL), credential_epoch: EPOCH });
      }
      if (path === '/internal/password-register' && payload.password === PASSWORD) {
        return Response.json({ ok: true, product_user_id: userFor(payload.email), credential_epoch: EPOCH });
      }
      return Response.json({ error: { code: 'invalid_credentials' } }, { status: 401 });
    },
  });
  async function assertion() {
    const input = `${j64({ alg: 'ES256', kid: 'client' })}.${j64({ iss: 'b62', sub: 'b62', aud: `${url}/token`, iat: 1000, exp: 1100, jti: rand() })}`;
    return `${input}.${b64(await crypto.subtle.sign({ name: 'ECDSA', hash: 'SHA-256' }, clientKey.privateKey, new TextEncoder().encode(input)))}`;
  }
  // One whole login or signup, ending in the profile the service receives.
  async function enter(kind, email) {
    const verifier = rand();
    const q = new URLSearchParams({ client_id: 'b62', redirect_uri: REDIRECT, state: rand(), code_challenge: await sum(verifier), code_challenge_method: 'S256' });
    const form = await app.fetch(new Request(`${url}/${kind}?${q}`));
    const action = (await form.text()).match(new RegExp(`action="(/${kind}/password\\?state=[^"]+)"`))[1];
    const cookie = form.headers.get('set-cookie').split(';')[0];
    const raw = await app.fetch(new Request(url + action, { method: 'POST',
      headers: { 'content-type': 'application/x-www-form-urlencoded', cookie, 'cf-connecting-ip': '192.0.2.7' },
      body: new URLSearchParams({ name: '', email, password: PASSWORD, age_confirm: 'yes' }) }));
    const response = await passPasswordAgeGate((r) => app.fetch(r), raw, cookie, url);
    const text = await response.text();
    const location = response.headers.get('location') || text.match(/href="(https:[^"]+)"/)?.[1].replaceAll('&amp;', '&');
    if (!location) return { response, text };
    const code = new URL(location).searchParams.get('code');
    const params = new URLSearchParams({ client_id: 'b62', client_assertion_type: 'urn:ietf:params:oauth:client-assertion-type:jwt-bearer', client_assertion: await assertion(), grant_type: 'authorization_code', code, code_verifier: verifier, redirect_uri: REDIRECT });
    const tokens = await (await app.fetch(new Request(`${url}/token`, { method: 'POST', body: params }))).json();
    return { response, text, profile: tokens.profile };
  }
  // Seeds one already recorded confirmation the way a backfill would. Any
  // wire call first, so the lazy schema (email_confirmations) exists.
  async function seedConfirmation(email) {
    await stateFor('google-account-registry').accountCreatedAt({ accountId: 'sub_seed' });
    const fingerprint = await passwordIdentityFingerprint(identityKey, email);
    registry.sql.exec('INSERT INTO email_confirmations(fingerprint,epoch,confirmed_at) VALUES(?,?,?)', fingerprint, EPOCH, 999);
  }
  return { app, enter, calls, mails, stateFor, identityKey, seedConfirmation };
}

test('with the signup mail switch off, a password login still reads the recorded confirmation', async () => {
  const f = await setup({ confirm: false });
  // Without a record the profile keeps email_verified false, and the login
  // itself succeeds end to end.
  const plain = await f.enter('login', EMAIL);
  assert.equal(plain.response.status, 302);
  assert.equal(plain.profile.email_verified, false);
  // A backfill-written confirmation makes the same login claim a verified mail.
  await f.seedConfirmation(EMAIL);
  const confirmed = await f.enter('login', EMAIL);
  assert.equal(confirmed.response.status, 302);
  assert.equal(confirmed.profile.email_verified, true);
  // The mail flow stays off: no send call happened, and the confirm link route is closed.
  assert.deepEqual(f.calls.filter(call => call.path === '/internal/email-confirmation/send'), []);
  const pressed = await f.app.fetch(new Request(`${url}/email/confirm`, { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ token: 't'.repeat(43) }) }));
  assert.equal(pressed.status, 404);
});

test('with the signup mail switch on, the same two logins give the same answers', async () => {
  const f = await setup({ confirm: true });
  const plain = await f.enter('login', EMAIL);
  assert.equal(plain.response.status, 302);
  assert.equal(plain.profile.email_verified, false);
  await f.seedConfirmation(EMAIL);
  const confirmed = await f.enter('login', EMAIL);
  assert.equal(confirmed.response.status, 302);
  assert.equal(confirmed.profile.email_verified, true);
});

test('a password signup succeeds with the switch off and with the switch on', async () => {
  const off = await setup({ confirm: false });
  const offResult = await off.enter('signup', NEW_EMAIL);
  assert.equal(offResult.response.status, 200);
  assert.equal(offResult.profile.email_verified, false);
  assert.deepEqual(off.calls.filter(call => call.path === '/internal/email-confirmation/send'), []);
  const on = await setup({ confirm: true });
  const onResult = await on.enter('signup', NEW_EMAIL);
  assert.equal(onResult.response.status, 200);
  assert.deepEqual(on.calls.filter(call => call.path === '/internal/email-confirmation/send').length, 1);
});
