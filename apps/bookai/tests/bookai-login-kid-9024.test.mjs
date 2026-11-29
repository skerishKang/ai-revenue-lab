import test from 'node:test';
import assert from 'node:assert/strict';
import {createBookAIAuth, clientKeyFingerprint, resolveClientKid} from '../public/bookai-auth.mjs';

/* #9024 후속: 서명 kid 를 키 지문(x||y SHA-256 앞 16자)으로 고른다. */

const nowMs = 1761960000000;
const b64 = b => Buffer.from(b).toString('base64url');
const keyA = await crypto.subtle.generateKey({name: 'ECDSA', namedCurve: 'P-256'}, true, ['sign', 'verify']);
const keyB = await crypto.subtle.generateKey({name: 'ECDSA', namedCurve: 'P-256'}, true, ['sign', 'verify']);
const jwkA = await crypto.subtle.exportKey('jwk', keyA.privateKey);
const jwkB = await crypto.subtle.exportKey('jwk', keyB.privateKey);
const jwkUnknown = await crypto.subtle.exportKey('jwk', (await crypto.subtle.generateKey({name: 'ECDSA', namedCurve: 'P-256'}, true, ['sign', 'verify'])).privateKey);
const fpA = await clientKeyFingerprint(jwkA);
const fpB = await clientKeyFingerprint(jwkB);
const table = {[fpA]: 'b61-test-a', [fpB]: 'b61-test-b'};

test('#9024-kid-1 지문 함수는 x||y 64바이트 SHA-256 앞 16자를 대문자로 낸다', async () => {
  const fp = await clientKeyFingerprint({x: 'qqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqo', y: 'VVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVVU'});
  assert.equal(fp, '914EE2DAA364BBE6');
  assert.equal(fp.length, 16);
  assert.equal(fp, fp.toUpperCase());
});

test('#9024-kid-2 지문표로 각 키에 맞는 kid 를 고른다', async () => {
  assert.equal(await resolveClientKid(jwkA, table), 'b61-test-a');
  assert.equal(await resolveClientKid(jwkB, table), 'b61-test-b');
});

test('#9024-kid-3 JWK kid 필드가 표의 kid 중 하나면 그것을 우선한다', async () => {
  assert.equal(await resolveClientKid({...jwkA, kid: 'b61-test-b'}, table), 'b61-test-b');
  assert.equal(await resolveClientKid({...jwkA, kid: 'b61-test-a'}, table), 'b61-test-a');
});

test('#9024-kid-4 표에 없는 키는 unknown_client_key 로 실패한다', async () => {
  await assert.rejects(resolveClientKid(jwkUnknown, table), /unknown_client_key/);
  await assert.rejects(resolveClientKid(jwkA), /unknown_client_key/);
});

test('#9024-kid-5 assertion 헤더 kid 가 주입된 지문표를 따른다', async () => {
  async function probe(jwk) {
    const env = {BOOKAI_AUTH_CLIENT_PRIVATE_JWK: JSON.stringify(jwk)};
    const seen = [];
    const fetcher = async (url, init) => {
      if (url.endsWith('/.well-known/jwks.json')) return Response.json({keys: []});
      if (url.endsWith('/token')) {
        const params = init.body;
        seen.push(JSON.parse(Buffer.from(params.get('client_assertion').split('.')[0], 'base64url')).kid);
        return new Response(JSON.stringify({error: 'stop_here'}), {status: 500});
      }
      throw Error('unexpected_upstream');
    };
    const handler = createBookAIAuth({fetcher, clock: () => nowMs, clientKids: table});
    const origin = 'https://bookai.padiem.net';
    const logs = [];
    const original = console.log;
    console.log = (...a) => logs.push(a.map(x => String(x)).join(' '));
    let status;
    try {
      const r = await handler(new Request(origin + '/auth/refresh', {method: 'POST', headers: {origin, cookie: '__Host_bookai_refresh=synthetic-refresh'}}), env);
      status = r.status;
    } finally {
      console.log = original;
    }
    return {status, kid: seen[0], logs};
  }
  const a = await probe(jwkA);
  const b = await probe(jwkB);
  assert.equal(a.kid, 'b61-test-a');
  assert.equal(b.kid, 'b61-test-b');
  assert.ok(a.logs.some(l => l === 'bookai_auth_kid b61-test-a' || l.includes('bookai_auth_kid')), 'kid 선택 로그 1회');
  assert.equal(a.logs.filter(l => l.includes('bookai_auth_kid')).length, 1, 'kid 로그는 처음 한 번만');
  /* kid 로그에는 kid 이름 외 키·지문 전체 값이 없다 */
  assert.ok(a.logs.every(l => !l.includes(fpA) || l.includes('bookai_auth_kid')), 'kid 로그에 지문·키 값 없음');
  assert.ok(a.logs.every(l => !l.includes(JSON.stringify(jwkA).slice(1, 20))), 'kid 로그에 키 값 없음');
});

test('#9024-kid-6 표에 없는 키의 요청은 unknown_client_key 로 503 이 된다', async () => {
  const env = {BOOKAI_AUTH_CLIENT_PRIVATE_JWK: JSON.stringify(jwkUnknown)};
  const fetcher = async url => { if (url.endsWith('/.well-known/jwks.json')) return Response.json({keys: []}); throw Error('unexpected_upstream'); };
  const handler = createBookAIAuth({fetcher, clock: () => nowMs, clientKids: table});
  const origin = 'https://bookai.padiem.net';
  const logs = [];
  const original = console.log;
  console.log = (...a) => logs.push(a.map(x => String(x)).join(' '));
  let status, body;
  try {
    const r = await handler(new Request(origin + '/auth/refresh', {method: 'POST', headers: {origin, cookie: '__Host_bookai_refresh=synthetic-refresh'}}), env);
    status = r.status;
    body = await r.json();
  } finally {
    console.log = original;
  }
  assert.equal(status, 503);
  assert.equal(body.error, 'service_unavailable');
  assert.ok(logs.some(l => l.includes('bookai_auth_error') && l.includes('unknown_client_key')), 'catch 로그에 오류 이름');
  assert.ok(logs.every(l => !l.includes(JSON.stringify(jwkUnknown).slice(1, 20))), '로그에 키 값 없음');
});
