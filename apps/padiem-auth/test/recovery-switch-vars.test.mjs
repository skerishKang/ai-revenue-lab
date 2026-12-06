import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import worker, { createApp } from '../worker.mjs';
import { emailRecoveryEnabled } from '../email-recovery.mjs';

const ORIGIN = 'https://auth.padiem.net';
const RECOVERY = 'PADIEM_AUTH_EMAIL_RECOVERY_ENABLED';
const FIND = 'PADIEM_AUTH_PASSWORD_FIND_ENABLED';
const CONFIRMATION = 'PADIEM_AUTH_EMAIL_CONFIRMATION_ENABLED';
const SECRET = 'synthetic-password-rpc-secret-32chars';

// The [vars] of the real wrangler.toml, read the way Wrangler hands them to the
// Worker: plain strings.
function declaredVars() {
  const text = readFileSync(new URL('../wrangler.toml', import.meta.url), 'utf8');
  const section = (text.split(/^\[vars\]\s*$/m)[1] ?? '').split(/^\[/m)[0];
  const vars = {};
  for (const line of section.split('\n')) {
    const match = line.match(/^([A-Z][A-Z0-9_]*)\s*=\s*(?:"([^"]*)"|'([^']*)')\s*$/);
    if (match) vars[match[1]] = match[2] ?? match[3];
  }
  return vars;
}

test('wrangler.toml declares the two password switches and the confirmation mail switch as the string true', () => {
  const vars = declaredVars();
  assert.equal(vars[RECOVERY], 'true');
  assert.equal(vars[FIND], 'true');
  assert.equal(emailRecoveryEnabled(vars[RECOVERY]), true);
  assert.equal(emailRecoveryEnabled(vars[FIND]), true);
  assert.equal(vars[CONFIRMATION], 'true');
  assert.equal(emailRecoveryEnabled(vars[CONFIRMATION]), true);
  assert.deepEqual(Object.keys(vars).filter(name => /^PADIEM_AUTH_.*_ENABLED$/.test(name)).sort(), [RECOVERY, FIND, CONFIRMATION].sort());
});

test('the Worker entry opens the recovery path with the declared values and keeps everything else closed', async () => {
  const vars = declaredVars();
  const env = { [RECOVERY]: vars[RECOVERY], [FIND]: vars[FIND] };
  // Gate open: the entry passes the switch and only then fails on the (here absent) keys.
  assert.notEqual((await worker.fetch(new Request(ORIGIN + '/password/recovery'), env)).status, 404);
  // No switch: the path does not exist.
  assert.equal((await worker.fetch(new Request(ORIGIN + '/password/recovery'), {})).status, 404);
  // Without the confirmation switch the confirmation mail path stays closed.
  assert.equal((await worker.fetch(new Request(ORIGIN + '/email/confirm'), env)).status, 404);
  // With the declared confirmation switch the path exists (it then refuses the missing token, not 404).
  assert.notEqual((await worker.fetch(new Request(ORIGIN + '/email/confirm'), { ...env, [CONFIRMATION]: vars[CONFIRMATION] })).status, 404);
});

test('with the declared values the recovery page is served (200), without them it is 404', async () => {
  const vars = declaredVars();
  const identityKey = await crypto.subtle.importKey('raw', new Uint8Array(32).fill(7), { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']);
  const build = (recovery, find) => createApp({
    clients: {}, identityKey, emailRecoveryEnabled: recovery, passwordFindEnabled: find,
    passwordRpcSecret: SECRET, passwordRpcOrigin: 'https://chat.example.invalid',
    stateFor: () => { throw new Error('the recovery page must not touch state'); },
  });
  const on = await build(vars[RECOVERY], vars[FIND]).fetch(new Request(ORIGIN + '/password/recovery'));
  assert.equal(on.status, 200);
  assert.match(await on.text(), /<h1>비밀번호 찾기<\/h1>/);
  assert.equal((await build(undefined, undefined).fetch(new Request(ORIGIN + '/password/recovery'))).status, 404);
  // The confirmation path is independent of the recovery switches: not passed here, it stays 404.
  assert.equal((await build(vars[RECOVERY], vars[FIND]).fetch(new Request(ORIGIN + '/email/confirm'))).status, 404);
});
