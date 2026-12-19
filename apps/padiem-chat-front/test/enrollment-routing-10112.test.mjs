import assert from 'node:assert/strict';
import test from 'node:test';
import {createFront} from '../worker.mjs';

// #10112: the front switch is default OFF. When enabled, only the three
// Android enrollment paths go to the Chat Worker which already owns the
// canonical Identity/Broker bindings; every other path keeps the COM2 proxy.
const ORIGIN = 'https://chat-com2.padiem.net';
const ENROLLMENT_PATHS = [
  '/api/claw/connector/android-enrollment/challenge',
  '/api/claw/connector/enrollments/redeem',
  '/api/claw/connector/android-enrollment/disconnect',
];
const sign = async (request) => new Headers(request.headers);
const BODY = '{"device_id":"device.android.10112"}';

function env(overrides = {}) {
  return {
    FRONT_ORIGIN: ORIGIN,
    FALLBACK_MODE: 'static',
    COM2_CANONICAL: 'writes',
    HEALTH_TTL_MS: '10000',
    UPSTREAM_TIMEOUT_MS: '8000',
    ...overrides,
  };
}

function enrollmentRequest(path, extraHeaders = {}) {
  return new Request('https://chat.padiem.net' + path, {
    method: 'POST',
    headers: {
      'content-type': 'application/json',
      cookie: 'padiem_session=owner-session',
      origin: 'https://chat.padiem.net',
      ...extraHeaders,
    },
    body: BODY,
  });
}

test('switch absent or not enabled keeps every enrollment path on the COM2 proxy', async () => {
  for (const value of [undefined, 'disabled', 'true', 'off', true]) {
    const forwarded = [];
    const workerCalls = [];
    const handle = createFront({
      sign,
      fetchImpl: async (request) => {
        forwarded.push({
          url: request.url,
          method: request.method,
          cookie: request.headers.get('cookie'),
          body: await request.text(),
        });
        return Response.json({via: 'com2'});
      },
    });
    const overrides = {
      CHAT_WORKER: {
        fetch: async (request) => {
          workerCalls.push(request.url);
          return Response.json({via: 'worker'});
        },
      },
    };
    if (value !== undefined) overrides.PADIEM_FRONT_ENROLLMENT_TO_WORKER = value;
    const currentEnv = env(overrides);
    for (const path of ENROLLMENT_PATHS) {
      const response = await handle(enrollmentRequest(path), currentEnv);
      assert.equal(response.status, 200);
      assert.equal((await response.json()).via, 'com2');
    }
    assert.equal(forwarded.length, ENROLLMENT_PATHS.length);
    assert.equal(workerCalls.length, 0);
    for (const call of forwarded) {
      assert.equal(call.url.startsWith(ORIGIN + '/api/claw/connector/'), true);
      assert.equal(call.method, 'POST');
      assert.equal(call.cookie, 'padiem_session=owner-session');
      assert.equal(call.body, BODY);
    }
  }
});

test('switch enabled sends only the three enrollment paths to the Chat Worker', async () => {
  const forwarded = [];
  const workerCalls = [];
  const handle = createFront({
    sign,
    fetchImpl: async (request) => {
      forwarded.push({url: request.url, body: await request.text()});
      return Response.json({via: 'com2'});
    },
  });
  const currentEnv = env({
    PADIEM_FRONT_ENROLLMENT_TO_WORKER: 'enabled',
    CHAT_WORKER: {
      fetch: async (request) => {
        workerCalls.push({
          url: request.url,
          method: request.method,
          cookie: request.headers.get('cookie'),
          origin: request.headers.get('origin'),
          body: await request.text(),
        });
        return Response.json({via: 'worker'}, {status: 200});
      },
    },
  });
  for (const path of ENROLLMENT_PATHS) {
    const response = await handle(enrollmentRequest(path), currentEnv);
    assert.equal(response.status, 200);
    assert.equal((await response.json()).via, 'worker');
    assert.equal(response.headers.get('x-frame-options'), 'DENY');
  }
  assert.equal(workerCalls.length, ENROLLMENT_PATHS.length);
  assert.equal(forwarded.length, 0);
  for (let index = 0; index < ENROLLMENT_PATHS.length; index += 1) {
    const call = workerCalls[index];
    assert.equal(call.url, 'https://chat.padiem.net' + ENROLLMENT_PATHS[index]);
    assert.equal(call.method, 'POST');
    assert.equal(call.cookie, 'padiem_session=owner-session');
    assert.equal(call.origin, 'https://chat.padiem.net');
    assert.equal(call.body, BODY);
  }

  // Other paths and path prefixes never enter the enrollment Worker route.
  const otherPaths = [
    '/api/conversations',
    '/api/claw/connector/enrollments/issue',
    '/api/claw/connector/android-enrollment/challenge/extra',
    '/api/claw/connector/enrollments/redeem/extra',
    '/api/claw/connector/android-enrollment/disconnect/',
  ];
  for (const path of otherPaths) {
    await handle(enrollmentRequest(path), currentEnv);
  }
  assert.equal(workerCalls.length, ENROLLMENT_PATHS.length);
  assert.equal(forwarded.length, otherPaths.length);
  assert.equal(forwarded.every((call) => call.url.startsWith(ORIGIN + '/')), true);
});

test('switch enabled without the Chat Worker binding answers 503 without proxying', async () => {
  let forwarded = 0;
  const handle = createFront({
    sign,
    fetchImpl: async () => {
      forwarded += 1;
      return Response.json({via: 'com2'});
    },
  });
  const response = await handle(
    enrollmentRequest(ENROLLMENT_PATHS[0]),
    env({PADIEM_FRONT_ENROLLMENT_TO_WORKER: 'enabled'}),
  );
  assert.equal(response.status, 503);
  assert.equal((await response.json()).error.code, 'enrollment_worker_unbound');
  assert.equal(forwarded, 0);
});

test('switch enabled keeps a Worker transport failure bounded and never proxies', async () => {
  let forwarded = 0;
  const handle = createFront({
    sign,
    fetchImpl: async () => {
      forwarded += 1;
      return Response.json({via: 'com2'});
    },
  });
  const response = await handle(
    enrollmentRequest(ENROLLMENT_PATHS[1]),
    env({
      PADIEM_FRONT_ENROLLMENT_TO_WORKER: 'enabled',
      CHAT_WORKER: {fetch: async () => { throw new Error('binding failed'); }},
    }),
  );
  assert.equal(response.status, 502);
  assert.equal((await response.json()).error.code, 'enrollment_worker_transport_failed');
  assert.equal(forwarded, 0);
});
