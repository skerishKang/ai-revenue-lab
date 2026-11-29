import test from 'node:test';
import assert from 'node:assert/strict';
import {createVerifier} from '../public/bookai-auth-verify.mjs';
import {createBookAIAuth} from '../public/bookai-auth.mjs';

/* #9024 로그인 콜백 시계 여유와 오류 이름 로그만 검사한다. 전체 회귀는 기존 bookai-auth.test.mjs와 CI가 담당. */

const enc = new TextEncoder();
const nowMs = 1761960000000;
const now = Math.floor(nowMs / 1000);
const b64 = b => Buffer.from(b).toString('base64url');
const authKey = await crypto.subtle.generateKey({name: 'ECDSA', namedCurve: 'P-256'}, true, ['sign', 'verify']);
const clientKey = await crypto.subtle.generateKey({name: 'ECDSA', namedCurve: 'P-256'}, true, ['sign', 'verify']);
const privateJwk = await crypto.subtle.exportKey('jwk', clientKey.privateKey);
privateJwk.kid = 'b61-bookai-6affe050'; /* #9024 후속: 합성 키에 등록된 kid 를 표기해 kid 우선 경로를 쓴다 */
const pub = await crypto.subtle.exportKey('jwk', authKey.publicKey);
pub.kid = 'test-auth'; pub.alg = 'ES256'; pub.use = 'sig';

async function signToken(claims) {
  const h = b64(JSON.stringify({alg: 'ES256', typ: 'JWT', kid: 'test-auth'}));
  const p = b64(JSON.stringify(claims));
  const s = b64(await crypto.subtle.sign({name: 'ECDSA', hash: 'SHA-256'}, authKey.privateKey, enc.encode(h + '.' + p)));
  return h + '.' + p + '.' + s;
}
const baseClaims = over => ({iss: 'https://auth.padiem.net', aud: 'b61', token_use: 'access', sub: 'subject', account_id: 'sub_test', sid: 'session', ...over});
const makeVerifier = () => createVerifier({
  audience: 'b61',
  fetcher: async url => { if (url.endsWith('/.well-known/jwks.json')) return Response.json({keys: [pub]}); throw Error('unexpected_upstream'); },
  clock: () => nowMs,
});

test('#9024-1 iat가 now+5인 토큰은 통과한다(시계 차이 60초 여유)', async () => {
  const verify = makeVerifier();
  const token = await signToken(baseClaims({iat: now + 5, exp: now + 5 + 600}));
  const who = await verify(token);
  assert.equal(who.subject, 'subject');
});

test('#9024-2 iat가 now+120인 토큰은 거절한다(여유 60초 초과)', async () => {
  const verify = makeVerifier();
  const token = await signToken(baseClaims({iat: now + 120, exp: now + 120 + 600}));
  await assert.rejects(verify(token), /invalid_claims/);
});

test('#9024-3 만료된 토큰은 그대로 거절한다(exp <= now)', async () => {
  const verify = makeVerifier();
  const token = await signToken(baseClaims({iat: now - 900, exp: now - 1}));
  await assert.rejects(verify(token), /invalid_claims/);
});

test('#9024-4 만료 검사 경계는 그대로다(exp > iat + 900)', async () => {
  const verify = makeVerifier();
  const token = await signToken(baseClaims({iat: now, exp: now + 901}));
  await assert.rejects(verify(token), /invalid_claims/);
});

test('#9024-5 마지막 catch 로그는 오류 이름만 담고 토큰·쿠키·키·코드 값을 담지 않는다', async () => {
  const CODE = 'synthetic-code-9024-should-not-be-logged';
  const REFRESH = 'synthetic-refresh-9024-should-not-be-logged';
  const env = {BOOKAI_AUTH_CLIENT_PRIVATE_JWK: JSON.stringify(privateJwk), BOOKAI_COM2_SYNC_SECRET: 'synthetic-test-secret'};
  const fetcher = async url => {
    if (url.endsWith('/.well-known/jwks.json')) return Response.json({keys: [pub]});
    if (url.endsWith('/token')) return new Response(JSON.stringify({error: 'upstream_down'}), {status: 500});
    throw Error('unexpected_upstream');
  };
  const handler = createBookAIAuth({fetcher, clock: () => nowMs});
  const origin = 'https://bookai.padiem.net';

  const login = await handler(new Request(origin + '/auth/login'), env);
  assert.equal(login.status, 302);
  const state = new URL(login.headers.get('location')).searchParams.get('state');
  const stateCookie = login.headers.getSetCookie()[0].split(';')[0];

  const logs = [];
  const original = console.log;
  console.log = (...args) => logs.push(args.map(a => String(a)).join(' '));
  let callbackResponse, refreshResponse;
  try {
    callbackResponse = await handler(new Request(origin + '/auth/callback?state=' + state + '&code=' + CODE, {headers: {cookie: stateCookie}}), env);
    refreshResponse = await handler(new Request(origin + '/auth/refresh', {method: 'POST', headers: {origin, cookie: '__Host_bookai_refresh=' + REFRESH}}), env);
  } finally {
    console.log = original;
  }

  /* 응답은 고치지 않는다: service_unavailable 503 그대로 */
  assert.equal(callbackResponse.status, 503);
  assert.equal((await callbackResponse.json()).error, 'service_unavailable');
  assert.equal(refreshResponse.status, 503);
  assert.equal((await refreshResponse.json()).error, 'service_unavailable');

  /* 로그는 오류 이름을 남긴다(kid 선택 로그는 오류 줄과 별도) */
  const errorLogs = logs.filter(l => l.includes('bookai_auth_error'));
  assert.ok(errorLogs.length >= 2, 'catch마다 한 줄 로그');
  const joined = logs.join('\n');
  assert.ok(errorLogs.every(l => l.includes('bookai_auth_error')), '로그 접두어');
  assert.ok(joined.includes('bookai_auth_kid') && logs.filter(l => l.includes('bookai_auth_kid')).length === 1, 'kid 선택 로그는 처음 한 번만');
  assert.ok(joined.includes('/auth/callback') && joined.includes('/auth/refresh'), '경로 표시');
  assert.ok(joined.includes('exchange_failed'), '오류 이름 표시');
  assert.ok(joined.includes('500'), 'exchange 실패 상태 코드 표시');

  /* 비밀값은 절대 남지 않는다 */
  for (const secret of [CODE, REFRESH, JSON.stringify(privateJwk), privateJwk.d]) {
    assert.ok(!joined.includes(secret), '로그에 비밀값 없음: ' + secret.slice(0, 12) + '…');
  }
});
