// The screen an email signup lands on names the confirmation mail only when the
// switch is on and the registry actually reserved a mail. It offers the same
// reservation again through the existing hourly source budget, and never puts
// the full address in the page.
import test from 'node:test';
import assert from 'node:assert/strict';
import { createSkinHarness, url, EN } from './skin-harness.mjs';
import { confirmationTokenDigest } from '../email-confirmation.mjs';
import { SIGNUP_COMPLETE_DELAY_SECONDS } from '../signup-complete.mjs';
import { createApp } from '../worker.mjs';

const IP = { 'cf-connecting-ip': '192.0.2.7' };
const NOTICE_KO = '확인 메일을 보냈어요. 메일함에서 링크를 눌러 주세요. (7일 동안 쓸 수 있어요) 누르지 않아도 계정은 그대로 쓸 수 있어요.';
const NOTICE_EN = 'We sent you a confirmation email. Please open the link in it. (Valid for 7 days) You can keep using your account even without confirming.';
const AUTO_KO = `${SIGNUP_COMPLETE_DELAY_SECONDS}초 뒤 자동으로 이동합니다.`;
const AUTO_EN = `You will be taken back in ${SIGNUP_COMPLETE_DELAY_SECONDS} seconds.`;
const RESEND_KO = '메일이 안 왔나요? 다시 보내기';

test('switch on and a reserved mail show the Korean notice, the masked address and the resend button', async () => {
  const f = await createSkinHarness({ emailConfirmationEnabled: true });
  const { response, html } = await f.signup('minji.kim@example.com', 'b62', {}, IP);
  assert.equal(response.status, 200);
  assert.ok(html.includes(NOTICE_KO));
  assert.ok(html.includes('<p class="done-mail">'));
  assert.ok(html.includes('<p class="done-email">mi***@example.com</p>'));
  assert.ok(!html.includes('minji.kim'), 'the full address is never written');
  assert.ok(!html.includes('minji'), 'not even the local part');
  assert.ok(html.includes(RESEND_KO));
  assert.ok(html.includes('action="/signup/confirmation/resend"'));
  assert.ok(html.includes('name="resend" value="'));
  assert.ok(!html.includes('!important'));
  // The screen waits for the person: no timed refresh, no countdown line, and
  // the primary return button is the only way out.
  assert.ok(!html.includes('http-equiv="refresh"'));
  assert.ok(!html.includes(AUTO_KO));
  assert.ok(html.includes('<a class="btn primary" href="'));
  assert.equal(f.mails.length, 1);
  assert.equal(f.mails[0].email, 'minji.kim@example.com');
  assert.equal(f.mails[0].lang, 'ko');
});

test('the switch off keeps the screen and sends nothing', async () => {
  const f = await createSkinHarness();
  const { response, html } = await f.signup('minji.kim@example.com', 'b62', {}, IP);
  assert.equal(response.status, 200);
  for (const marker of ['class="done-mail"', NOTICE_KO, '누르지 않아도 계정은 그대로 쓸 수 있어요.', RESEND_KO, '/signup/confirmation/resend', 'name="resend"']) {
    assert.ok(!html.includes(marker), marker);
  }
  // Without a mail notice the screen keeps returning on its own after five
  // seconds, exactly as before.
  assert.ok(html.includes('http-equiv="refresh"'));
  assert.equal(html.match(/<meta http-equiv="refresh" content="([^"]+)">/)[1].split(';')[0], String(SIGNUP_COMPLETE_DELAY_SECONDS));
  assert.ok(html.includes(AUTO_KO));
  assert.equal(f.mails.length, 0);
});

test('the notice and the resend button follow the browser language', async () => {
  const f = await createSkinHarness({ emailConfirmationEnabled: true });
  const { html } = await f.signup('minji.kim@example.com', 'brandless', {}, { ...IP, ...EN });
  assert.ok(html.includes(NOTICE_EN));
  assert.ok(html.includes('Didn&#39;t get the email? Send it again'), 'the apostrophe is escaped in the button label');
  assert.ok(html.includes('mi***@example.com'));
  assert.ok(!html.includes('확인 메일을 보냈어요.'));
  assert.ok(!html.includes('http-equiv="refresh"') && !html.includes(AUTO_EN));
});

test('a refused reservation shows no notice and no resend button', async () => {
  const f = await createSkinHarness({ emailConfirmationEnabled: true });
  const pages = [];
  for (let i = 0; i < 4; i += 1) pages.push((await f.signup(`person${i}@example.com`, 'b62', {}, IP)).html);
  // The existing source budget admits three mails per hour; the fourth screen
  // repeats today's completion page without promising a mail.
  assert.equal(f.mails.length, 3);
  assert.ok(!pages[3].includes('class="done-mail"'));
  assert.ok(!pages[3].includes(NOTICE_KO));
  assert.ok(!pages[3].includes('name="resend"'));
});

test('resend reserves one more mail for the same account and keeps the existing hourly budget', async () => {
  const f = await createSkinHarness({ emailConfirmationEnabled: true });
  const first = await f.signup('minji.kim@example.com', 'b62', {}, IP);
  assert.equal(f.mails.length, 1);
  const tokenRows = () => f.stateObjects.get('google-account-registry').sql.exec('SELECT * FROM email_confirmation_tokens').toArray();

  const second = await f.resend(first.html, IP);
  assert.equal(second.response.status, 200);
  assert.ok(second.html.includes('확인 메일을 다시 보냈어요.'));
  assert.ok(second.html.includes(NOTICE_KO));
  assert.ok(!second.html.includes('http-equiv="refresh"'), 'the resend answer also waits for the person');
  assert.ok(!second.html.includes(AUTO_KO));
  assert.equal(f.mails.length, 2);
  assert.equal(f.mails[1].email, f.mails[0].email);
  assert.equal(f.mails[1].lang, f.mails[0].lang);
  assert.equal(f.mails[1].product_user_id, f.mails[0].product_user_id);
  assert.notEqual(f.mails[1].token, f.mails[0].token, 'a resend mints a new link');
  assert.equal(tokenRows().length, 1, 'only the newest link stays usable');
  assert.equal(tokenRows()[0].token_digest, await confirmationTokenDigest(f.mails[1].token));

  const third = await f.resend(first.html, IP);
  assert.equal(third.response.status, 200);
  assert.equal(f.mails.length, 3, 'the third mail in the hour is still admitted');

  const fourth = await f.resend(first.html, IP);
  assert.equal(fourth.response.status, 200);
  assert.equal(f.mails.length, 3, 'the existing per-source hourly budget refuses it');
  assert.ok(fourth.html.includes('지금은 다시 보낼 수 없어요. 잠시 후 다시 시도해 주세요.'));
  assert.ok(fourth.html.includes(RESEND_KO), 'the button stays available for a later attempt');
});

test('a tampered resend value is refused without sending or naming an account', async () => {
  const f = await createSkinHarness({ emailConfirmationEnabled: true });
  const first = await f.signup('minji.kim@example.com', 'b62', {}, IP);
  assert.equal(f.mails.length, 1);
  const response = await f.app.fetch(new Request(`${url}/signup/confirmation/resend`, {
    method: 'POST', headers: { 'content-type': 'application/x-www-form-urlencoded', ...IP },
    body: new URLSearchParams({ resend: `${first.html.match(/name="resend" value="([^"]+)"/)[1].slice(0, -2)}xx` }),
  }));
  assert.equal(response.status, 400);
  const html = await response.text();
  assert.ok(html.includes('안내가 만료되었어요. 다시 로그인해 주세요.'));
  assert.equal(f.mails.length, 1);
});

test('a Google sign-in returns straight to the service and never renders the mail notice', async () => {
  const google = await crypto.subtle.generateKey({ name: 'RSASSA-PKCS1-v1_5', modulusLength: 2048, publicExponent: new Uint8Array([1, 0, 1]), hash: 'SHA-256' }, true, ['sign', 'verify']);
  const googleJwk = await crypto.subtle.exportKey('jwk', google.publicKey); googleJwk.kid = 'google';
  const refreshKey = await crypto.subtle.importKey('raw', new Uint8Array(32).fill(8), 'AES-GCM', false, ['encrypt', 'decrypt']);
  const identityKey = await crypto.subtle.importKey('raw', new Uint8Array(32).fill(9), { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']);
  const opaque = 'a'.repeat(43), browser = 'c'.repeat(43);
  const nonce = 'synthetic-nonce';
  const b64 = (x) => Buffer.from(x).toString('base64url');
  const j64 = (x) => b64(JSON.stringify(x));
  const redirectTo = 'https://service.example.invalid/callback';
  const registry = {
    async ageConfirmedAt() { return 1000; },
    async identityIsDeleted() { return false; },
    async pendingChatAccountDeletions() { return []; },
    async resolveAccount() { return { state: 'active', account_id: 'sub_existing' }; },
  };
  const session = {
    async consumeLogin() {
      return { client: 'b62', redirect: redirectTo, service_state: 'service-state', service_challenge: opaque, google_nonce: nonce, google_verifier: opaque };
    },
    async createCode() {},
  };
  const app = createApp({
    clients: { b62: { id: 'b62', redirect_uris: [redirectTo] } },
    googleClientId: 'google-client', googleClientSecret: 'synthetic', identityKey, refreshKey,
    passwordRpcSecret: 'synthetic-password-rpc-secret-32chars-min', passwordRpcOrigin: 'https://chat.example.invalid',
    emailConfirmationEnabled: true,
    stateFor: (id) => id === 'google-account-registry' ? registry : session, now: () => 1000,
    async fetcher(address) {
      if (String(address).includes('/certs')) return Response.json({ keys: [googleJwk] });
      const header = j64({ alg: 'RS256', kid: 'google' });
      const payload = j64({ iss: 'https://accounts.google.com', aud: 'google-client', sub: 'google-sub', nonce, iat: 999, exp: 1100 });
      const input = `${header}.${payload}`;
      const signature = await crypto.subtle.sign('RSASSA-PKCS1-v1_5', google.privateKey, new TextEncoder().encode(input));
      return Response.json({ id_token: `${input}.${b64(signature)}` });
    },
  });
  const callback = new URL(`${url}/oauth/google/callback`);
  callback.searchParams.set('state', `${opaque}.${opaque}`);
  callback.searchParams.set('code', 'synthetic-code');
  const response = await app.fetch(new Request(callback, { headers: { cookie: `__Host-padiem-auth-state=${browser}` } }));
  assert.equal(response.status, 302);
  assert.equal(await response.text(), '');
  assert.equal(new URL(response.headers.get('location')).searchParams.get('state'), 'service-state');
  assert.ok(!response.headers.get('location').includes('done-mail'));
});
