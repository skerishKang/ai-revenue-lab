/* #6821 BookAI AI ask goes through the signed COM2 Chat route, not /api/apps/ai.
   All fixtures are synthetic; no real provider or model name appears here. */
import assert from 'node:assert/strict';
import test from 'node:test';
import {createHash, createHmac, generateKeyPairSync, sign as signPayload} from 'node:crypto';
import worker from '../public/_worker.js';
import {BOOKAI_ASK_URL, BOOKAI_ASK_GUEST_SUBJECT} from '../public/bookai-ask-transport.mjs';

const SECRET = 'synthetic-bookai-ask-sync-secret-' + 'x'.repeat(24);
const env = {BOOKAI_COM2_SYNC_SECRET: SECRET};
const realFetch = globalThis.fetch;
let activeFetch = null;
globalThis.fetch = (request, ...rest) => (activeFetch || realFetch)(request, ...rest);
const BASE = 'https://bookai.padiem.net';
const PACKET = {
  version: '1', mode: 'storymemory_bounded_companion', source_scope: 'ceiling_filtered',
  diagnostics: {boundary_available: true, spoiler_policy: 'hard_no_future'},
  co_reader_decision: {decision: 'ALLOW', reason: 'WITHIN_CEILING'},
  reader_context: {authoritative_reader: true, current_work_key: 'bible-web'},
  reading_progress: {furthest_read_locator: 'bible:web:ACT:9:5', knowledge_ceiling_locator: 'bible:web:ACT:9:5'},
  source_passages: [{canonical_locator: 'bible:web:ACT:9:3', text: 'A light shone around Saul.'}],
};
const CP = {boundary_disposition: 'permitted', context_filtered_count: 0, context_allowed_count: 2,
  context_candidate_count: 2, filter_reason_codes: [], policy_version: 'v1'};
const ok = (answer = 'Saul saw a light.') => Response.json({ok: true, answer, context_permission: CP});

function askRequest(extra = {}, headers = {}) {
  return new Request(BASE + '/api/storymemory-ai', {
    method: 'POST',
    headers: {'content-type': 'application/json', origin: BASE, ...headers},
    body: JSON.stringify({question: 'What happened to Saul?', packet: PACKET, ...extra}),
  });
}

function expectedSignature(request, body, subject) {
  const timestamp = request.headers.get('x-bookai-timestamp');
  assert.ok(Math.abs(Number(timestamp) - Date.now() / 1000) < 2);
  const digest = createHash('sha256').update(body).digest('hex');
  return {timestamp, expected: createHmac('sha256', SECRET)
    .update(['POST', '/api/bookai/ask', timestamp, subject, digest].join('\n')).digest('hex')};
}

function assertAskHop(request, sent, subject, {personaKeyId = null, clientIp = null} = {}) {
  assert.equal(request.url, BOOKAI_ASK_URL);
  assert.equal(request.method, 'POST');
  assert.equal(request.redirect, 'manual');
  assert.equal(request.headers.get('origin'), null);
  assert.equal(request.headers.get('cookie'), null);
  assert.equal(request.headers.get('x-padiem-ingress-credential'), null);
  assert.equal(request.headers.get('x-bookai-subject'), subject);
  const {expected} = expectedSignature(request, sent.raw, subject);
  assert.equal(request.headers.get('x-bookai-signature'), expected);
  assert.deepEqual(Object.keys(sent.json).sort(), ['client_ip', 'persona_key_id', 'request']);
  assert.equal(sent.json.persona_key_id, personaKeyId);
  assert.equal(sent.json.client_ip, clientIp);
  assert.equal(sent.json.request.app_id, 'b61');
  assert.ok(!('model_policy' in sent.json.request.agent));
  assert.ok(!('model' in sent.json.request.agent));
  assert.doesNotMatch(sent.raw, /model_policy|"model"|fixture-route|fixture-provider/i);
  assert.equal(sent.json.request.context_permission_required, true);
  assert.equal(sent.json.request.messages.length, 1);
  assert.ok(sent.json.request.messages[0].content.includes('A light shone around Saul.'));
}

test('guest asks Chat with the fixed signed guest subject and no model field', async () => {
  let sent = null;
  activeFetch = async request => {
    const raw = await request.text();
    sent = {request, raw, json: JSON.parse(raw)};
    return ok();
  };
  try {
    const response = await worker.fetch(askRequest({}, {'cf-connecting-ip': '203.0.113.9'}), env);
    const data = await response.json();
    assert.equal(response.status, 200);
    assert.equal(data.answer, 'Saul saw a light.');
    assert.equal(data.runtime, 'padiem-p01');
    assert.equal(data.transport, 'com2_p01');
    assert.deepEqual(data.context_permission, CP);
    assertAskHop(sent.request, sent, BOOKAI_ASK_GUEST_SUBJECT, {clientIp: '203.0.113.9'});
  } finally { activeFetch = null; }
});

test('central login signs with the BookAI account subject and never forwards the browser cookie', async () => {
  const {publicKey, privateKey} = generateKeyPairSync('ec', {namedCurve: 'P-256'});
  const jwk = publicKey.export({format: 'jwk'});
  const kid = 'synthetic-kid';
  const b64 = value => Buffer.from(typeof value === 'string' ? value : JSON.stringify(value))
    .toString('base64').replace(/=/g, '').replace(/\+/g, '-').replace(/\//g, '_');
  const now = Math.floor(Date.now() / 1000);
  const head = b64({alg: 'ES256', typ: 'JWT', kid});
  const body = b64({iss: 'https://auth.padiem.net', aud: 'b61', token_use: 'access', iat: now, exp: now + 300,
    sub: 'sub_login_fixture', account_id: 'sub_member_fixture', sid: 'sid_fixture'});
  const signature = signPayload('sha256', Buffer.from(head + '.' + body), {key: privateKey, dsaEncoding: 'ieee-p1363'})
    .toString('base64').replace(/=/g, '').replace(/\+/g, '-').replace(/\//g, '_');
  const token = head + '.' + body + '.' + signature;
  let sent = null;
  activeFetch = async input => {
    const url = typeof input === 'string' ? input : input.url;
    if (url === 'https://auth.padiem.net/.well-known/jwks.json') {
      return Response.json({keys: [{...jwk, kid, alg: 'ES256', use: 'sig'}]});
    }
    assert.equal(url, BOOKAI_ASK_URL);
    const raw = await input.text();
    sent = {request: input, raw, json: JSON.parse(raw)};
    return ok();
  };
  try {
    const response = await worker.fetch(askRequest({}, {cookie: '__Host_bookai_session=' + token}), env);
    assert.equal(response.status, 200);
    assertAskHop(sent.request, sent, 'sub_member_fixture', {clientIp: null});
  } finally { activeFetch = null; }
});

test('a broken persona-key cookie is refused instead of downgraded to guest', async () => {
  let called = 0;
  activeFetch = async () => { called += 1; return ok(); };
  try {
    const response = await worker.fetch(askRequest({}, {cookie: '__Host_bookai_persona=not-a-token'}), env);
    assert.equal(response.status, 401);
    assert.equal((await response.json()).error, 'persona_key_invalid');
    assert.equal(called, 0);
  } finally { activeFetch = null; }
});

test('a key check that cannot be completed answers 503 auth_unavailable and never falls back to guest', async () => {
  const {privateKey} = generateKeyPairSync('ec', {namedCurve: 'P-256'});
  const personaEnv = {...env, BOOKAI_AUTH_CLIENT_PRIVATE_JWK: JSON.stringify(privateKey.export({format: 'jwk'}))};
  let askCalls = 0, checkMode = 'down';
  activeFetch = async request => {
    const url = typeof request === 'string' ? request : request.url;
    if (url.endsWith('/api/bookai/persona-key/login')) {
      return Response.json({ok: true, subject: 'sub_persona_fixture', key_id: 'pkey_' + 'a'.repeat(32), display_name: '시험 고객'});
    }
    if (url.endsWith('/api/bookai/persona-key/check')) {
      if (checkMode === 'down') throw new Error('network down');
      if (checkMode === '500') return Response.json({error: {code: 'auth_storage_error'}}, {status: 500});
      if (checkMode === 'revoked') return Response.json({live: false});
      if (checkMode === 'odd') return new Response('<html>gateway</html>', {status: 200, headers: {'content-type': 'text/html'}});
      return Response.json({live: true});
    }
    if (url === BOOKAI_ASK_URL) { askCalls += 1; return ok(); }
    throw new Error('unexpected upstream ' + url);
  };
  try {
    const login = await worker.fetch(new Request(BASE + '/api/auth/persona-key', {method: 'POST',
      headers: {'content-type': 'application/json', origin: BASE},
      body: JSON.stringify({key: 'pak_' + 'k'.repeat(40)})}), personaEnv);
    assert.equal(login.status, 200);
    const cookie = login.headers.getSetCookie().map(v => v.split(';')[0])
      .find(v => v.startsWith('__Host_bookai_persona='));
    assert.ok(cookie);
    for (const mode of ['down', '500', 'odd']) {
      checkMode = mode;
      const response = await worker.fetch(askRequest({}, {cookie}), personaEnv);
      assert.equal(response.status, 503, mode);
      assert.deepEqual(await response.json(), {ok: false, error: 'auth_unavailable', retryable: true});
    }
    assert.equal(askCalls, 0, 'a question is not sent to Chat while the key cannot be checked');
    checkMode = 'revoked';
    const revoked = await worker.fetch(askRequest({}, {cookie}), personaEnv);
    assert.equal(revoked.status, 401);
    assert.equal((await revoked.json()).error, 'persona_key_invalid');
    assert.equal(askCalls, 0);
    checkMode = 'live';
    const live = await worker.fetch(askRequest({}, {cookie}), personaEnv);
    assert.equal(live.status, 200);
    assert.equal(askCalls, 1);
  } finally { activeFetch = null; }
});

test('the Chat daily limit reaches the browser with its tier label and no model name', async () => {
  activeFetch = async () => Response.json({
    ok: false, error: {code: 'bookai_ask_limit_reached', retryable: false},
    tier: 'free', tier_label: 'Padiem Free',
  }, {status: 429});
  try {
    const response = await worker.fetch(askRequest(), env);
    const data = await response.json();
    assert.equal(response.status, 429);
    assert.deepEqual(data, {ok: false, error: 'bookai_ask_limit_reached', retryable: false,
      tier: 'free', tier_label: 'Padiem Free'});
    assert.doesNotMatch(JSON.stringify(data), /model|provider/i);
  } finally { activeFetch = null; }
});

test('missing sync secret fails closed before any fetch', async () => {
  activeFetch = async () => { throw new Error('must not fetch'); };
  try {
    const response = await worker.fetch(askRequest(), {});
    assert.equal(response.status, 503);
    assert.equal((await response.json()).error, 'com2_ai_credential_unavailable');
  } finally { activeFetch = null; }
});

test('a malformed upstream answer still fails closed through finalizeAnswer', async () => {
  activeFetch = async () => Response.json({ok: true, answer: 'Answer', context_permission: {...CP, context_filtered_count: 1}});
  try {
    const response = await worker.fetch(askRequest(), env);
    assert.equal(response.status, 502);
    assert.equal((await response.json()).error, 'engine_permission_projection_invalid');
  } finally { activeFetch = null; }
});

test('reading-mode instructions, plot folding and tag-name discipline stay in BookAI', async () => {
  let instruction = '';
  activeFetch = async request => {
    const sent = JSON.parse(await request.text());
    instruction = sent.request.agent.system_instruction;
    return ok('땅은 아직 질서가 없고 비어 있었습니다.');
  };
  try {
    const simple = await worker.fetch(askRequest(), env);
    assert.equal(simple.status, 200);
    assert.match(instruction, /태그명/);
    assert.match(instruction, /사전 학습 지식/);
    assert.doesNotMatch(instruction, /model_policy|"model"/i);
  } finally { activeFetch = null; }

  const firstReadPacket = {...PACKET,
    reading_progress: {furthest_read_locator: 'bible:web:GEN:37:31', knowledge_ceiling_locator: 'bible:web:GEN:37:31',
      reading_mode: 'first_read', opened_units: ['bible:web:GEN:37']},
    co_reader_decision: {decision: 'ALLOW', reason: 'WITHIN_CEILING', question_class: 'plot'},
    reader_context: {authoritative_reader: true, current_work_key: 'bible-web', current_unit_key: 'bible:web:GEN:37'}};
  let foldInstruction = '';
  activeFetch = async request => {
    foldInstruction = JSON.parse(await request.text()).request.agent.system_instruction;
    return Response.json({ok: true, answer: JSON.stringify({paragraphs: [
      {text: '네, 요셉은 형들을 다시 만납니다. 이집트에서 자신을 드러냅니다.', citations: ['창세기 45:4']},
      {text: '지금 읽은 창세기 37장에서는 요셉이 형들에게 팔립니다.', citations: ['창세기 37:28']},
    ]}), context_permission: CP});
  };
  try {
    const response = await worker.fetch(new Request(BASE + '/api/storymemory-ai', {
      method: 'POST', headers: {'content-type': 'application/json', origin: BASE},
      body: JSON.stringify({question: '요셉은 형들을 다시 만나나요?', packet: firstReadPacket}),
    }), env);
    const data = await response.json();
    assert.equal(response.status, 200);
    assert.ok(data.answer.includes('팔립니다'));
    assert.ok(!data.answer.includes('다시 만납니다'));
    assert.equal(data.spoiler_folds.length, 1);
    assert.deepEqual(data.spoiler_folds[0].books, ['창세기 45장']);
    assert.equal(data.reading_mode, 'first_read');
    assert.match(foldInstruction, /태그명/);
    assert.match(foldInstruction, /처음 읽어요/);
    assert.match(foldInstruction, /paragraphs/);
    assert.match(foldInstruction, /사전 학습 지식/);
  } finally { activeFetch = null; }
});

test('fenced/broken JSON answers and browse-mode outside books keep the old finalize rules', async () => {
  const firstReadPacket = {...PACKET,
    reading_progress: {furthest_read_locator: 'bible:web:GEN:37:31', knowledge_ceiling_locator: 'bible:web:GEN:37:31',
      reading_mode: 'first_read', opened_units: ['bible:web:GEN:37']},
    co_reader_decision: {decision: 'ALLOW', reason: 'WITHIN_CEILING', question_class: 'plot'},
    reader_context: {authoritative_reader: true, current_work_key: 'bible-web', current_unit_key: 'bible:web:GEN:37'}};
  const firstReadRequest = () => new Request(BASE + '/api/storymemory-ai', {
    method: 'POST', headers: {'content-type': 'application/json', origin: BASE},
    body: JSON.stringify({question: '요셉은 형들을 다시 만나나요?', packet: firstReadPacket}),
  });
  const fencedAnswer = '```json\n' + JSON.stringify({paragraphs: [
    {text: '네, 요셉은 형들을 다시 만납니다. 이집트에서 자신을 드러냅니다.', citations: ['창세기 45:4']},
    {text: '지금 읽은 창세기 37장에서는 요셉이 형들에게 팔립니다.', citations: ['창세기 37:28']},
  ]}) + '\n```';
  activeFetch = async () => Response.json({ok: true, answer: fencedAnswer, context_permission: CP});
  try {
    const fenced = await (await worker.fetch(firstReadRequest(), env)).json();
    assert.equal(fenced.ok, true);
    assert.ok(!fenced.answer.includes('```'));
    assert.ok(!fenced.answer.includes('"paragraphs"'));
    assert.ok(fenced.answer.includes('팔립니다'));
    assert.equal(fenced.spoiler_folds.length, 1);
    assert.deepEqual(fenced.spoiler_folds[0].books, ['창세기 45장']);
  } finally { activeFetch = null; }

  const brokenAnswer = '{"paragraphs":[{"text":"네, 요셉은 형들을 다시 만납니다';
  activeFetch = async () => Response.json({ok: true, answer: brokenAnswer, context_permission: CP});
  try {
    const broken = await (await worker.fetch(firstReadRequest(), env)).json();
    assert.equal(broken.ok, true);
    assert.ok(broken.answer.startsWith('{"paragraphs"'));
    assert.equal(broken.spoiler_folds.length, 0);
  } finally { activeFetch = null; }

  const browsePacket = {...PACKET,
    reading_progress: {furthest_read_locator: 'bible:web:ACT:9:5', knowledge_ceiling_locator: 'bible:web:ACT:9:5',
      reading_mode: 'browse', opened_units: ['bible:web:ACT:9']},
    co_reader_decision: {decision: 'ALLOW', reason: 'WITHIN_CEILING', question_class: 'plot'}};
  let browseInstruction = '';
  activeFetch = async request => {
    browseInstruction = JSON.parse(await request.text()).request.agent.system_instruction;
    return Response.json({ok: true, answer: '요셉은 형들을 다시 만납니다(창세기 45:4).', context_permission: CP});
  };
  try {
    const response = await worker.fetch(new Request(BASE + '/api/storymemory-ai', {
      method: 'POST', headers: {'content-type': 'application/json', origin: BASE},
      body: JSON.stringify({question: '요셉은 형들을 다시 만나나요?', packet: browsePacket}),
    }), env);
    const data = await response.json();
    assert.equal(response.status, 200);
    assert.ok(data.answer.includes('다시 만납니다'));
    assert.equal(data.spoiler_folds, undefined);
    assert.deepEqual(data.outside_books, ['창세기 45장']);
    assert.match(browseInstruction, /태그명/);
    assert.match(browseInstruction, /배경 지식/);
    assert.ok(!/paragraphs/.test(browseInstruction));
    assert.ok(!/사전 학습 지식/.test(browseInstruction));
  } finally { activeFetch = null; }
});
