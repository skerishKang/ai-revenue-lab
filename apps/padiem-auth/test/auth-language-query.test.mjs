// Common-login language selection: ?lang (allowlist) > cookie > Accept-Language > ko,
// persistence across email/Google/age/confirmation/recovery flows, and English
// fallback for allowed locales that have no translated strings in stage 1.
import test from 'node:test';
import assert from 'node:assert/strict';
import { DatabaseSync } from 'node:sqlite';
import { AuthState } from '../state.mjs';
import { createApp, AuthStateObject } from '../worker.mjs';
import { AUTH_LANGS, normalizeLang, resolveLang, resolveRequestLang } from '../skin.mjs';
import { createSkinHarness, REDIRECT, url } from './skin-harness.mjs';

const b64 = (x) => Buffer.from(x).toString('base64url');
const sum = async (x) => b64(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(x)));
const rand = () => b64(crypto.getRandomValues(new Uint8Array(32)));
const cookiesOf = (response) => response.headers.getSetCookie();
const cookieHeaderOf = (response) => cookiesOf(response).map((value) => value.split(';')[0]).join('; ');
const firstCookieOf = (response) => cookiesOf(response)[0].split(';')[0];

async function start(f, { path = '/login', client = 'brandless', lang, headers = {}, ltTheme } = {}) {
  const q = new URLSearchParams({
    client_id: client, redirect_uri: REDIRECT, state: rand(),
    code_challenge: await sum(rand()), code_challenge_method: 'S256',
  });
  if (lang !== undefined) q.set('lang', lang);
  if (ltTheme) q.set('lt_theme', ltTheme);
  const response = await f.app.fetch(new Request(`${url}${path}?${q}`, { headers }));
  return { response, html: await response.text() };
}
const formActionOf = (html, kind) => html.match(new RegExp(`action="(\\/${kind}\\/password\\?state=[^"]+)"`))[1].replaceAll('&amp;', '&');

test('the chooser uses allowlist query > cookie > Accept-Language > ko and ignores invalid input', () => {
  assert.deepEqual([...AUTH_LANGS].sort(), ['en', 'es', 'ja', 'ko', 'pt', 'th']);
  assert.equal(normalizeLang('JA'), 'ja');
  assert.equal(normalizeLang('fr'), '');
  assert.deepEqual(resolveRequestLang({ query: 'es', cookie: 'ko', acceptLanguage: 'ja' }), { locale: 'es', source: 'query' });
  assert.deepEqual(resolveRequestLang({ query: '<script>', cookie: 'ja', acceptLanguage: 'en' }), { locale: 'ja', source: 'cookie' });
  assert.deepEqual(resolveRequestLang({ query: 'fr', cookie: 'bad', acceptLanguage: 'en-US' }), { locale: 'en', source: 'header' });
  assert.deepEqual(resolveRequestLang({ acceptLanguage: '' }), { locale: 'ko', source: 'header' });
  assert.equal(resolveLang('ja-JP,ko;q=0.5'), 'ja');
  assert.equal(resolveLang('es-MX'), 'es');
  assert.equal(resolveLang('fr-FR'), 'ko');
});

test('?lang picks plain or brand text, sets a safe lang cookie, and never reflects invalid input', async () => {
  const f = await createSkinHarness();
  const ja = await start(f, { lang: 'ja', headers: { 'accept-language': 'ko-KR,ko;q=0.9' } });
  assert.equal(ja.response.status, 200);
  assert.ok(ja.html.includes('<html lang="en">'), 'untranslated locale paints English text');
  assert.ok(ja.html.includes('Sign in with email'));
  assert.ok(ja.html.includes('Sign in to PADIEM'));
  assert.ok(!ja.html.includes('이메일로 로그인'));
  assert.ok(ja.html.includes('lang=ja'), 'links and form carry the explicit language');
  const langCookie = cookiesOf(ja.response).find((value) => value.startsWith('__Host-padiem-auth-lang=ja;'));
  assert.ok(langCookie, 'valid ?lang is persisted in a cookie');
  assert.ok(langCookie.includes('Path=/') && langCookie.includes('Secure') && langCookie.includes('HttpOnly') && langCookie.includes('SameSite=Lax'));

  for (const lang of ['en', 'ja', 'es', 'pt', 'th']) {
    const page = await start(f, { lang, client: 'lovetree-4-0' });
    assert.ok(page.html.includes('<html lang="en">'), lang);
    assert.ok(page.html.includes('Sign in to LoveTree'), lang);
    assert.ok(!page.html.includes('LoveTree에 로그인'), lang);
  }
  const ko = await start(f, { lang: 'ko', client: 'lovetree-4-0' });
  assert.ok(ko.html.includes('<html lang="ko">'));
  assert.ok(ko.html.includes('LoveTree에 로그인'));

  // Query wins over cookie; cookie wins over Accept-Language.
  const fromQuery = await start(f, { lang: 'es', headers: { cookie: '__Host-padiem-auth-lang=ko', 'accept-language': 'ko' } });
  assert.ok(fromQuery.html.includes('Sign in to PADIEM'));
  assert.ok(cookiesOf(fromQuery.response).some((value) => value.startsWith('__Host-padiem-auth-lang=es;')));
  const fromCookie = await start(f, { headers: { cookie: '__Host-padiem-auth-lang=ja', 'accept-language': 'ko' } });
  assert.ok(fromCookie.html.includes('Sign in to PADIEM'));
  assert.equal(cookiesOf(fromCookie.response).some((value) => value.startsWith('__Host-padiem-auth-lang=')), false, 'existing cookie is not rewritten');

  // Invalid query/cookie values are ignored and never reflected or persisted.
  const evil = '"><script>alert(1)</script>';
  const injected = await start(f, { lang: evil, headers: { 'accept-language': 'ko' } });
  assert.equal(injected.response.status, 200);
  assert.ok(injected.html.includes('PADIEM 로그인'));
  assert.ok(!injected.html.includes('<script>alert(1)</script>'));
  assert.ok(!injected.html.includes(encodeURIComponent(evil)));
  assert.equal(cookiesOf(injected.response).some((value) => value.startsWith('__Host-padiem-auth-lang=')), false);
  const unsupported = await start(f, { lang: 'fr', headers: { 'accept-language': 'ko' } });
  assert.ok(!unsupported.html.includes('lang=fr'));
  assert.ok(unsupported.html.includes('PADIEM 로그인'));

  // Accept-Language keeps old unknown fallback (ko), while new allowed locales paint English.
  const headerJa = await start(f, { headers: { 'accept-language': 'ja-JP,ja;q=0.9' } });
  assert.ok(headerJa.html.includes('<html lang="en">'));
  assert.ok(headerJa.html.includes('Sign in to PADIEM'));
  const headerFr = await start(f, { headers: { 'accept-language': 'fr-FR' } });
  assert.ok(headerFr.html.includes('PADIEM 로그인'));
});

test('email signup validation, completion and resend keep ?lang through form posts without the lang cookie', async () => {
  const f = await createSkinHarness({ emailConfirmationEnabled: true });
  const begun = await start(f, { path: '/signup', lang: 'ja', headers: { 'accept-language': 'ko' } });
  assert.equal(begun.response.status, 200);
  assert.ok(begun.html.includes('<html lang="en">'));
  assert.ok(begun.html.includes('Create account'));
  const action = formActionOf(begun.html, 'signup');
  assert.ok(action.includes('lang=ja'));
  const stateCookie = firstCookieOf(begun.response);
  assert.ok(stateCookie.startsWith('__Host-padiem-auth-state='));

  const refusedRaw = await f.app.fetch(new Request(`${url}${action}`, {
    method: 'POST', headers: { 'content-type': 'application/x-www-form-urlencoded', cookie: stateCookie },
    body: new URLSearchParams({ name: '', email: 'new@example.invalid', password: 'synthetic-safe-password' }),
  }));
  const refused = await refusedRaw.text();
  assert.equal(refusedRaw.status, 200);
  assert.ok(refused.includes('<html lang="en">'));
  assert.ok(refused.includes('Please confirm you are 14 or older.'));
  assert.ok(!refused.includes('회원가입') && !refused.includes('만 14세 이상 확인'));
  assert.ok(formActionOf(refused, 'signup').includes('lang=ja'));
  assert.ok(refused.includes('lang=ja'));

  const doneRaw = await f.app.fetch(new Request(`${url}${action}`, {
    method: 'POST', headers: { 'content-type': 'application/x-www-form-urlencoded', cookie: stateCookie },
    body: new URLSearchParams({ name: '', email: 'new@example.invalid', password: 'synthetic-safe-password', age_confirm: 'yes' }),
  }));
  const done = await doneRaw.text();
  assert.equal(doneRaw.status, 200);
  assert.ok(done.includes('<html lang="en">'));
  assert.ok(done.includes('<h1>You are signed up</h1>'));
  assert.ok(!done.includes('가입했어요'));
  assert.ok(done.includes('lang=ja'), 'completion links and resend form keep the language');
  assert.equal(f.mails.length, 1);
  assert.equal(f.mails[0].lang, 'en', 'untranslated locale requests the English mail text');

  const resendAction = done.match(/<form method="post" action="([^"]+)"/)[1].replaceAll('&amp;', '&');
  assert.ok(resendAction.includes('lang=ja'));
  const handle = done.match(/name="resend" value="([^"]+)"/)[1];
  const resentRaw = await f.app.fetch(new Request(`${url}${resendAction}`, {
    method: 'POST', headers: { 'content-type': 'application/x-www-form-urlencoded' },
    body: new URLSearchParams({ resend: handle }),
  }));
  const resent = await resentRaw.text();
  assert.equal(resentRaw.status, 200);
  assert.ok(resent.includes('<html lang="en">'));
  assert.ok(resent.includes('We sent the confirmation email again.'));
  assert.ok(!resent.includes('확인 메일을 다시 보냈어요.'));
  assert.equal(f.mails.length, 2);
  assert.equal(f.mails[1].lang, 'en');
});

test('email login validation errors and back links follow the submitted language', async () => {
  const f = await createSkinHarness();
  const begun = await start(f, { path: '/login', lang: 'es' });
  assert.ok(begun.html.includes('<html lang="en">'));
  assert.ok(begun.html.includes('Sign in with email'));
  const action = formActionOf(begun.html, 'login');
  assert.ok(action.includes('lang=es'));
  const stateCookie = firstCookieOf(begun.response);
  const failedRaw = await f.app.fetch(new Request(`${url}${action}`, {
    method: 'POST', headers: { 'content-type': 'application/x-www-form-urlencoded', cookie: stateCookie },
    body: new URLSearchParams({ email: '', password: '' }),
  }));
  const failed = await failedRaw.text();
  assert.equal(failedRaw.status, 200);
  assert.ok(failed.includes('<html lang="en">'));
  assert.ok(failed.includes('Enter your email address and password.'));
  assert.ok(!failed.includes('이메일 주소와 비밀번호를 입력해 주세요.'));
  assert.ok(formActionOf(failed, 'login').includes('lang=es'));
  assert.ok(failed.includes('lang=es'));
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
  return { app, setNonce: (value) => { nonce = value; } };
}

test('Google login round trip and the age gate keep the chosen language from server state', async () => {
  const g = await googleFlow();
  const q = new URLSearchParams({
    client_id: 'lovetree-4-0', redirect_uri: REDIRECT, state: rand(),
    code_challenge: await sum(rand()), code_challenge_method: 'S256', lang: 'ja',
  });
  const begun = await g.app.fetch(new Request(`${url}/login/google?${q}`, { headers: { 'accept-language': 'ko' } }));
  assert.equal(begun.status, 302);
  const googleUrl = new URL(begun.headers.get('location'));
  assert.equal(googleUrl.origin, 'https://accounts.google.com');
  assert.equal(googleUrl.searchParams.get('state').split('.').length, 2);
  g.setNonce(googleUrl.searchParams.get('nonce'));
  const stateCookie = firstCookieOf(begun); // deliberately drop the lang cookie
  const cb = new URL(`${url}/oauth/google/callback`);
  cb.searchParams.set('state', googleUrl.searchParams.get('state'));
  cb.searchParams.set('code', 'synthetic-code');
  const gateRaw = await g.app.fetch(new Request(cb, { headers: { cookie: stateCookie, 'accept-language': 'ko' } }));
  const gate = await gateRaw.text();
  assert.equal(gateRaw.status, 200);
  assert.ok(gate.includes('<html lang="en">'));
  assert.ok(gate.includes('Confirm your age'));
  assert.ok(gate.includes('Continue with Google') || gate.includes('Confirm and continue'));
  assert.ok(!gate.includes('나이 확인') && !gate.includes('LoveTree에 로그인'));
  assert.ok(gate.includes('action="/age-confirm/google?lang=ja"'));

  const handle = gate.match(/name="handle" value="([^"]+)"/)[1];
  const gateCookie = firstCookieOf(gateRaw);
  // Post without ?lang and without Accept-Language: the stored gate record keeps ja.
  const refusedRaw = await g.app.fetch(new Request(`${url}/age-confirm/google`, {
    method: 'POST', headers: { 'content-type': 'application/x-www-form-urlencoded', cookie: gateCookie },
    body: new URLSearchParams({ handle }),
  }));
  const refused = await refusedRaw.text();
  assert.equal(refusedRaw.status, 200);
  assert.ok(refused.includes('<html lang="en">'));
  assert.ok(refused.includes('Please confirm you are 14 or older.'));
  assert.ok(!refused.includes('만 14세 이상 확인에 체크해 주세요.'));
  const confirmed = await g.app.fetch(new Request(`${url}/age-confirm/google`, {
    method: 'POST', headers: { 'content-type': 'application/x-www-form-urlencoded', cookie: gateCookie },
    body: new URLSearchParams({ handle, age_confirm: 'yes' }),
  }));
  assert.equal(confirmed.status, 302);
  assert.equal(new URL(confirmed.headers.get('location')).origin + new URL(confirmed.headers.get('location')).pathname, REDIRECT);
});

test('email confirmation and password find pages and POST answers follow ?lang', async () => {
  const f = await createSkinHarness({ emailConfirmationEnabled: true, emailRecoveryEnabled: true, passwordFindEnabled: true });
  const confirm = await f.app.fetch(new Request(`${url}/email/confirm?lang=ja`));
  const confirmHtml = await confirm.text();
  assert.equal(confirm.status, 200);
  assert.ok(confirmHtml.includes('<html lang="en">'));
  assert.ok(confirmHtml.includes('<h1>Confirm your email</h1>'));
  assert.ok(confirmHtml.includes('action="/email/confirm?lang=ja"'));
  assert.ok(confirmHtml.includes("fetch('/email/confirm?lang=ja'"));
  assert.ok(cookiesOf(confirm).some((value) => value.startsWith('__Host-padiem-auth-lang=ja;')));
  const confirmPost = await f.app.fetch(new Request(`${url}/email/confirm?lang=ja`, {
    method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ token: 'x' }),
  }));
  const confirmBody = await confirmPost.json();
  assert.equal(confirmPost.status, 400);
  assert.equal(confirmBody.message, 'This link is invalid or can no longer be used. Your account keeps working without it.');

  const recover = await f.app.fetch(new Request(`${url}/password/recovery?lang=ja`));
  const recoverHtml = await recover.text();
  assert.equal(recover.status, 200);
  assert.ok(recoverHtml.includes('<html lang="en">'));
  assert.ok(recoverHtml.includes('<h1>Reset your password</h1>'));
  assert.ok(recoverHtml.includes('action="/password/recovery/request?lang=ja"'));
  const recoverPost = await f.app.fetch(new Request(`${url}/password/recovery/request?lang=ja`, {
    method: 'POST', headers: { 'cf-connecting-ip': '192.0.2.7' }, body: new URLSearchParams({ email: 'owner@example.invalid' }),
  }));
  const recoverAnswer = await recoverPost.text();
  assert.equal(recoverPost.status, 202);
  assert.ok(recoverAnswer.includes('<html lang="en">'));
  assert.ok(recoverAnswer.includes('If an account uses this email, we will send a link to set a new password.'));
  assert.ok(!recoverAnswer.includes('이 이메일로 가입한 계정이 있으면'));

  const confirmPage = await f.app.fetch(new Request(`${url}/password/recovery/confirm?lang=es`));
  const confirmPageHtml = await confirmPage.text();
  assert.ok(confirmPageHtml.includes('<html lang="en">'));
  assert.ok(confirmPageHtml.includes('<h1>Reset your password</h1>'));
  assert.ok(confirmPageHtml.includes('action="/password/recovery/confirm?lang=es"'));
  const confirmAnswer = await f.app.fetch(new Request(`${url}/password/recovery/confirm?lang=ja`, {
    method: 'POST', headers: { 'content-type': 'application/json' }, body: '{"token":1}',
  }));
  assert.equal(confirmAnswer.status, 400);
  assert.equal((await confirmAnswer.json()).message, 'This link is invalid or can no longer be used. Please request a new one.');
});
