// Requests with no valid ?lang and no language cookie (default or
// Accept-Language only) keep the old URLs: no lang suffix on links, forms,
// fetches or resend actions, and no language cookie is written.
import test from 'node:test';
import assert from 'node:assert/strict';
import { DatabaseSync } from 'node:sqlite';
import { AuthState } from '../state.mjs';
import { createApp, AuthStateObject, identityFingerprint } from '../worker.mjs';
import { createSkinHarness, REDIRECT, EN, url } from './skin-harness.mjs';

const b64 = (x) => Buffer.from(x).toString('base64url');
const sum = async (x) => b64(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(x)));
const rand = () => b64(crypto.getRandomValues(new Uint8Array(32)));
const firstCookieOf = (response) => response.headers.getSetCookie()[0].split(';')[0];
const cookiesOf = (response) => response.headers.getSetCookie();
const formActionOf = (html, kind) => html.match(new RegExp(`action="(\\/${kind}\\/password\\?state=[^"]+)"`))[1].replaceAll('&amp;', '&');
const queryFor = async (client = 'brandless', extra = {}) => {
  const q = new URLSearchParams({
    client_id: client, redirect_uri: REDIRECT, state: rand(),
    code_challenge: await sum(rand()), code_challenge_method: 'S256',
  });
  for (const [key, value] of Object.entries(extra)) q.set(key, value);
  return q;
};
const hasLangUrl = (html) => /[?&]lang=/.test(html);
const hasLangCookie = (response) => cookiesOf(response).some((value) => value.startsWith('__Host-padiem-auth-lang='));

const languageHeaders = [{}, EN, { 'accept-language': 'ja-JP,ja;q=0.9' }];

test('login and signup without ?lang or cookie keep old links and forms for default and header languages', async () => {
  const f = await createSkinHarness();
  for (const headers of languageHeaders) {
    for (const client of ['brandless', 'lovetree-4-0']) {
      const login = await f.app.fetch(new Request(`${url}/login?${await queryFor(client)}`, { headers }));
      const loginHtml = await login.text();
      assert.equal(login.status, 200);
      assert.equal(hasLangUrl(loginHtml), false, JSON.stringify(headers));
      assert.equal(hasLangCookie(login), false);
      assert.ok(loginHtml.includes('/login/password?state='));

      const signup = await f.app.fetch(new Request(`${url}/signup?${await queryFor(client)}`, { headers }));
      const signupHtml = await signup.text();
      assert.equal(signup.status, 200);
      assert.equal(hasLangUrl(signupHtml), false, JSON.stringify(headers));
      assert.equal(hasLangCookie(signup), false);
      assert.ok(signupHtml.includes('/signup/password?state='));
    }
  }
});

test('a valid language cookie still puts lang on links and forms', async () => {
  const f = await createSkinHarness();
  const response = await f.app.fetch(new Request(`${url}/login?${await queryFor()}`, {
    headers: { cookie: '__Host-padiem-auth-lang=ja', 'accept-language': 'ko' },
  }));
  const html = await response.text();
  assert.equal(response.status, 200);
  assert.ok(html.includes('lang=ja'));
  assert.equal(hasLangCookie(response), false);
});

test('recovery, confirmation and resend links stay without lang when no language was chosen', async () => {
  const f = await createSkinHarness({ emailConfirmationEnabled: true, emailRecoveryEnabled: true, passwordFindEnabled: true });
  for (const headers of languageHeaders) {
    const confirm = await f.app.fetch(new Request(`${url}/email/confirm`, { headers }));
    const confirmHtml = await confirm.text();
    assert.equal(confirm.status, 200);
    assert.equal(hasLangUrl(confirmHtml), false);
    assert.equal(hasLangCookie(confirm), false);
    assert.ok(confirmHtml.includes('action="/email/confirm"'));
    assert.ok(confirmHtml.includes("fetch('/email/confirm'"));

    const recovery = await f.app.fetch(new Request(`${url}/password/recovery`, { headers }));
    const recoveryHtml = await recovery.text();
    assert.equal(recovery.status, 200);
    assert.equal(hasLangUrl(recoveryHtml), false);
    assert.equal(hasLangCookie(recovery), false);
    assert.ok(recoveryHtml.includes('action="/password/recovery/request"'));

    const confirmReset = await f.app.fetch(new Request(`${url}/password/recovery/confirm`, { headers }));
    const confirmResetHtml = await confirmReset.text();
    assert.equal(confirmReset.status, 200);
    assert.equal(hasLangUrl(confirmResetHtml), false);
    assert.ok(confirmResetHtml.includes('action="/password/recovery/confirm"'));
    assert.ok(confirmResetHtml.includes("fetch('/password/recovery/confirm'"));

    const login = await f.app.fetch(new Request(`${url}/login?${await queryFor()}`, { headers }));
    const loginHtml = await login.text();
    assert.equal(hasLangUrl(loginHtml), false);
    assert.ok(loginHtml.includes('href="/password/recovery"'));
  }
});

test('signup completion and resend keep old actions for an Accept-Language-only signup', async () => {
  const f = await createSkinHarness({ emailConfirmationEnabled: true });
  const begun = await f.app.fetch(new Request(`${url}/signup?${await queryFor('brandless')}`, { headers: EN }));
  const begunHtml = await begun.text();
  assert.equal(begun.status, 200);
  assert.equal(hasLangUrl(begunHtml), false);
  const action = formActionOf(begunHtml, 'signup');
  assert.equal(hasLangUrl(action), false);
  const stateCookie = firstCookieOf(begun);

  const doneRaw = await f.app.fetch(new Request(`${url}${action}`, {
    method: 'POST', headers: { 'content-type': 'application/x-www-form-urlencoded', cookie: stateCookie, ...EN },
    body: new URLSearchParams({ name: '', email: 'new@example.invalid', password: 'synthetic-safe-password', age_confirm: 'yes' }),
  }));
  const done = await doneRaw.text();
  assert.equal(doneRaw.status, 200);
  assert.equal(hasLangUrl(done), false);
  assert.ok(done.includes('action="/signup/confirmation/resend"'));

  const handle = done.match(/name="resend" value="([^"]+)"/)[1];
  const resent = await f.app.fetch(new Request(`${url}/signup/confirmation/resend`, {
    method: 'POST', headers: { 'content-type': 'application/x-www-form-urlencoded', ...EN },
    body: new URLSearchParams({ resend: handle }),
  }));
  const resentHtml = await resent.text();
  assert.equal(resent.status, 200);
  assert.equal(hasLangUrl(resentHtml), false);
});

async function googleFlow() {
  const google = await crypto.subtle.generateKey({ name: 'RSASSA-PKCS1-v1_5', modulusLength: 2048, publicExponent: new Uint8Array([1, 0, 1]), hash: 'SHA-256' }, true, ['sign', 'verify']);
  const googleJwk = await crypto.subtle.exportKey('jwk', google.publicKey); googleJwk.kid = 'google';
  const signing = await crypto.subtle.generateKey({ name: 'ECDSA', namedCurve: 'P-256' }, true, ['sign', 'verify']);
  const clientKey = await crypto.subtle.generateKey({ name: 'ECDSA', namedCurve: 'P-256' }, true, ['sign', 'verify']);
  const publicClient = await crypto.subtle.exportKey('jwk', clientKey.publicKey); publicClient.kid = 'client';
  const publicSigning = await crypto.subtle.exportKey('jwk', signing.publicKey); publicSigning.kid = 'auth';
  const refreshKey = await crypto.subtle.importKey('raw', new Uint8Array(32).fill(8), 'AES-GCM', false, ['encrypt', 'decrypt']);
  const identityKey = await crypto.subtle.importKey('raw', new Uint8Array(32).fill(9), { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']);
  const db = new DatabaseSync(':memory:');
  const storage = () => ({
    sql: { exec(q, ...p) { const s = db.prepare(q); if (s.columns().length) { const rows = s.all(...p); return { toArray: () => rows }; } s.run(...p); return { toArray: () => [] }; } },
    transactionSync(fn) { db.exec('BEGIN'); try { const out = fn(); db.exec('COMMIT'); return out; } catch (e) { db.exec('ROLLBACK'); throw e; } },
  });
  const authority = { async resolve_or_create_product_link(v) { return { ok: true, link: { state: 'active', product_id: v.product_id, product_user_id: v.product_user_id, canonical_subject_id: 'sub_google_lang' } }; } };
  const objects = new Map();
  const stateFor = (id) => {
    if (!objects.has(id)) {
      const state = { storage: storage(), blockConcurrencyWhile(fn) { return fn(); } };
      objects.set(id, id === 'google-account-registry' ? new AuthStateObject(state, { IDENTITY_AUTHORITY: authority }) : new AuthState(state));
    }
    return objects.get(id);
  };
  let nonce = '';
  const app = createApp({
    clients: { 'lovetree-4-0': { id: 'lovetree-4-0', redirect_uris: [REDIRECT], jwks: { keys: [publicClient] } } },
    googleClientId: 'google-client', googleClientSecret: 'synthetic', identityKey, refreshKey,
    signingKey: signing.privateKey, signingKid: 'auth', jwks: { keys: [publicSigning] }, stateFor, now: () => 1000,
    async fetcher(address) {
      if (String(address).includes('/certs')) return Response.json({ keys: [googleJwk] });
      if (String(address).includes('/oauth2.googleapis.com/token')) {
        const header = b64(JSON.stringify({ alg: 'RS256', kid: 'google' }));
        const payload = b64(JSON.stringify({ iss: 'https://accounts.google.com', aud: 'google-client', sub: 'google-subject-lang', nonce, iat: 999, exp: 1100 }));
        const input = `${header}.${payload}`;
        const signature = await crypto.subtle.sign('RSASSA-PKCS1-v1_5', google.privateKey, new TextEncoder().encode(input));
        return Response.json({ id_token: `${input}.${b64(signature)}` });
      }
      throw new Error('unexpected fetch ' + address);
    },
  });
  return {
    app, setNonce: (value) => { nonce = value; },
    async seedDeleted() {
      const fingerprint = await identityFingerprint(identityKey, 'google-subject-lang');
      stateFor('google-account-registry').sql.exec('INSERT INTO identity_deletion_tombstone(fingerprint, deleted_at) VALUES(?,?)', fingerprint, 900);
    },
  };
}

async function googleBegin(g, headers) {
  const q = new URLSearchParams({
    client_id: 'lovetree-4-0', redirect_uri: REDIRECT, state: rand(),
    code_challenge: await sum(rand()), code_challenge_method: 'S256',
  });
  const begun = await g.app.fetch(new Request(`${url}/login/google?${q}`, { headers }));
  assert.equal(begun.status, 302);
  assert.equal(hasLangCookie(begun), false);
  const googleUrl = new URL(begun.headers.get('location'));
  g.setNonce(googleUrl.searchParams.get('nonce'));
  const cb = new URL(`${url}/oauth/google/callback`);
  cb.searchParams.set('state', googleUrl.searchParams.get('state'));
  cb.searchParams.set('code', 'synthetic-code');
  return { cb, stateCookie: firstCookieOf(begun) };
}

test('Google age gate and deletion pages keep old URLs when only Accept-Language or default applies', async () => {
  const g = await googleFlow();
  const { cb, stateCookie } = await googleBegin(g, { 'accept-language': 'ja-JP,ja;q=0.9' });
  const gateRaw = await g.app.fetch(new Request(cb, { headers: { cookie: stateCookie, 'accept-language': 'ja-JP,ja;q=0.9' } }));
  const gate = await gateRaw.text();
  assert.equal(gateRaw.status, 200);
  assert.equal(hasLangUrl(gate), false);
  assert.ok(gate.includes('action="/age-confirm/google"'));
  const handle = gate.match(/name="handle" value="([^"]+)"/)[1];
  const gateCookie = firstCookieOf(gateRaw);
  const refusedRaw = await g.app.fetch(new Request(`${url}/age-confirm/google`, {
    method: 'POST', headers: { 'content-type': 'application/x-www-form-urlencoded', cookie: gateCookie, 'accept-language': 'ja-JP,ja;q=0.9' },
    body: new URLSearchParams({ handle }),
  }));
  const refused = await refusedRaw.text();
  assert.equal(refusedRaw.status, 200);
  assert.equal(hasLangUrl(refused), false);
  assert.ok(refused.includes('action="/age-confirm/google"'));

  await g.seedDeleted();
  const deletedFlow = await googleBegin(g, {});
  const deletedRaw = await g.app.fetch(new Request(deletedFlow.cb, { headers: { cookie: deletedFlow.stateCookie } }));
  const deleted = await deletedRaw.text();
  assert.ok(deletedRaw.status === 403);
  assert.equal(hasLangUrl(deleted), false);
  assert.ok(deleted.includes('href="/privacy"'));
  assert.ok(deleted.includes('href="/terms"'));
});

test('deleted Google account page keeps old links when Accept-Language is Korean', async () => {
  const g = await googleFlow();
  await g.seedDeleted();
  const { cb, stateCookie } = await googleBegin(g, { 'accept-language': 'ko-KR,ko;q=0.9' });
  const deletedRaw = await g.app.fetch(new Request(cb, { headers: { cookie: stateCookie, 'accept-language': 'ko-KR,ko;q=0.9' } }));
  const deleted = await deletedRaw.text();
  assert.equal(deletedRaw.status, 403);
  assert.equal(hasLangUrl(deleted), false);
  assert.ok(deleted.includes('href="/privacy"'));
  assert.ok(deleted.includes('href="/terms"'));
});
