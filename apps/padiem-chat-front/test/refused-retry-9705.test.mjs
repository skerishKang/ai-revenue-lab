/**
 * #9705 stage 3: when COM2 is restarting, a connection-refused failure means
 * the request never reached COM2, so the front door re-sends eligible
 * requests after 0.5s, 1s, then 2s waits inside one 35s budget measured from
 * the first attempt. Anything the upstream actually answered (including
 * 5xx), a timeout, and every excluded class (answer generation, app AI,
 * book-AI records, account deletion, uploads, MCP, auth/voice/OAuth writes,
 * DELETE/OPTIONS, streaming) stays single-shot.
 *
 * All waits run on a fake clock: sleep() only advances the recorded time,
 * so the whole 35s budget is exercised without ever really waiting.
 */
import test from "node:test";
import assert from "node:assert/strict";

import { createFront as realCreateFront } from "../worker.mjs";

const createFront = (options = {}) => realCreateFront({
  ...options,
  sign: async (request) => new Headers(request.headers),
});

function fakeRetryClock() {
  const state = { t: 0, delays: [] };
  return {
    state,
    now: () => state.t,
    sleep: async (ms) => { state.delays.push(ms); state.t += ms; },
  };
}

function frontWith(clock, fetchImpl) {
  return createFront({ fetchImpl, now: clock.now, sleep: clock.sleep });
}

function refusedError() {
  const error = new Error("connect ECONNREFUSED");
  error.code = "ECONNREFUSED";
  return error;
}

function baseEnv(overrides = {}) {
  return {
    FRONT_ORIGIN: "https://host.example",
    FALLBACK_MODE: "static",
    COM2_CANONICAL: "off",
    ...overrides,
  };
}

// Records every attempt; bodies are read through a clone so the mock itself
// never consumes the forwarded body it is refusing.
function recordingFetch(respond) {
  const calls = [];
  const bodies = [];
  const impl = async (input) => {
    calls.push(input);
    bodies.push(await input.clone().text());
    return respond(input, calls.length);
  };
  impl.calls = calls;
  impl.bodies = bodies;
  return impl;
}

test("a GET refused twice is re-sent after 0.5s and 1s, then succeeds", async () => {
  const clock = fakeRetryClock();
  const fetchImpl = recordingFetch((input, attempt) => {
    if (attempt <= 2) throw refusedError();
    return new Response("conversations", { status: 200 });
  });
  const handle = frontWith(clock, fetchImpl);

  const response = await handle(new Request("https://chat.padiem.net/api/conversations"), baseEnv());

  assert.equal(response.status, 200);
  assert.equal(await response.text(), "conversations");
  assert.equal(fetchImpl.calls.length, 3);
  assert.deepEqual(clock.state.delays, [500, 1000]);
  assert.equal(clock.state.t, 1500);
});

test("a HEAD refused once (message-only refusal) is re-sent after 0.5s", async () => {
  const clock = fakeRetryClock();
  const fetchImpl = recordingFetch((input, attempt) => {
    if (attempt === 1) throw new Error("connect failed");
    return new Response(null, { status: 200 });
  });
  const handle = frontWith(clock, fetchImpl);

  const response = await handle(
    new Request("https://chat.padiem.net/api/status", { method: "HEAD" }), baseEnv());

  assert.equal(response.status, 200);
  assert.equal(fetchImpl.calls.length, 2);
  assert.deepEqual(clock.state.delays, [500]);
});

test("a small POST body is replayed byte-identical on every attempt", async () => {
  const clock = fakeRetryClock();
  const fetchImpl = recordingFetch((input, attempt) => {
    if (attempt <= 2) throw refusedError();
    return new Response("created", { status: 201 });
  });
  const handle = frontWith(clock, fetchImpl);
  const body = JSON.stringify({ name: "proj" });

  const response = await handle(new Request("https://chat.padiem.net/api/projects", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body,
  }), baseEnv());

  assert.equal(response.status, 201);
  assert.equal(fetchImpl.calls.length, 3);
  assert.deepEqual(fetchImpl.bodies, [body, body, body]);
  assert.deepEqual(clock.state.delays, [500, 1000]);
});

test("an always-refused GET stops inside the 35s budget and answers 503", async () => {
  const clock = fakeRetryClock();
  const fetchImpl = recordingFetch(() => { throw refusedError(); });
  const handle = frontWith(clock, fetchImpl);

  const response = await handle(new Request("https://chat.padiem.net/api/conversations"), baseEnv());

  assert.equal(response.status, 503);
  assert.equal(response.headers.get("x-padiem-front"), "read_fallback_static");
  // 0.5s, 1s, then 2s waits starting at 0.5/1.5/3.5s...; the next 2s wait
  // after the attempt at 33.5s would pass 35s, so it is never taken.
  assert.deepEqual(clock.state.delays, [500, 1000, ...Array(16).fill(2000)]);
  assert.equal(fetchImpl.calls.length, 19);
  assert.equal(clock.state.t, 33500);
  assert.ok(clock.state.t <= 35000, "the budget must never be exceeded");
});

test("an always-refused canonical write answers 503 and never reaches the legacy Worker", async () => {
  const clock = fakeRetryClock();
  let legacyCalls = 0;
  const fetchImpl = recordingFetch(() => { throw refusedError(); });
  const handle = frontWith(clock, fetchImpl);

  const response = await handle(new Request("https://chat.padiem.net/api/projects", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: "{}",
  }), baseEnv({
    FALLBACK_MODE: "service",
    COM2_CANONICAL: "writes",
    CHAT_WORKER: { fetch: async () => { legacyCalls += 1; return new Response("legacy"); } },
  }));

  assert.equal(response.status, 503);
  assert.equal(response.headers.get("x-padiem-front"), "write_com2_canonical_refused");
  assert.equal(legacyCalls, 0);
  assert.equal(fetchImpl.calls.length, 19);
  assert.deepEqual(clock.state.delays, [500, 1000, ...Array(16).fill(2000)]);
  assert.ok(clock.state.t <= 35000, "the budget must never be exceeded");
});

test("a 5xx answer from COM2 passes through and is never re-sent", async () => {
  const clock = fakeRetryClock();
  const fetchImpl = recordingFetch(() => new Response('{"error":"component unavailable"}', {
    status: 503,
    headers: { "content-type": "application/json" },
  }));
  const handle = frontWith(clock, fetchImpl);

  const response = await handle(new Request("https://chat.padiem.net/api/conversations"), baseEnv());

  assert.equal(response.status, 503);
  assert.equal(await response.text(), '{"error":"component unavailable"}');
  assert.equal(response.headers.get("x-padiem-front"), null);
  assert.equal(fetchImpl.calls.length, 1);
  assert.deepEqual(clock.state.delays, []);
});

test("a non-refusal transport failure is never re-sent", async () => {
  const clock = fakeRetryClock();
  const fetchImpl = recordingFetch(() => { throw new Error("socket hang up"); });
  const handle = frontWith(clock, fetchImpl);

  const response = await handle(new Request("https://chat.padiem.net/api/conversations"), baseEnv());

  assert.equal(response.status, 502);
  assert.equal(fetchImpl.calls.length, 1);
  assert.deepEqual(clock.state.delays, []);
});

const jsonPost = (path, body = "{}") => () => new Request("https://chat.padiem.net" + path, {
  method: "POST",
  headers: { "content-type": "application/json" },
  body,
});

// Classes that must stay single-shot even on a refused connection. Each
// case uses a fresh front door so origin health never leaks between them.
const excludedCases = [
  ["answer generation", jsonPost("/api/chat/stream", '{"messages":[]}')],
  ["chat continue answer", jsonPost("/api/chat/continue", '{"conversation_id":"chat_' + "a".repeat(32) + '"}')],
  ["book-AI ask answer", jsonPost("/api/bookai/ask", '{"messages":[]}')],
  ["app AI", jsonPost("/api/apps/ai", '{"app_id":"b61"}')],
  ["book-AI records read", () => new Request("https://chat.padiem.net/api/bookai/records")],
  ["book-AI records write", jsonPost("/api/bookai/records", '{"records":[]}')],
  ["account deletion", jsonPost("/api/account/delete", '{"confirm":true}')],
  ["DELETE method", () => new Request("https://chat.padiem.net/api/projects/proj_1", { method: "DELETE" })],
  ["tus upload", () => new Request("https://chat.padiem.net/api/projects/proj_1/files/tus/up_1", {
    method: "PATCH",
    headers: { "content-type": "application/offset+octet-stream", "upload-offset": "3" },
    body: "chunk",
    duplex: "half",
  })],
  ["multipart upload", () => new Request("https://chat.padiem.net/api/projects/proj_1/files", {
    method: "POST",
    headers: { "content-type": "multipart/form-data; boundary=----front-test" },
    body: "------front-test\r\ncontent-disposition: form-data; name=\"file\"\r\n\r\nbytes\r\n------front-test--\r\n",
  })],
  ["MCP tool call", jsonPost("/api/mcp")],
  ["auth write", jsonPost("/api/auth/login")],
  ["voice STT write", jsonPost("/api/voice/transcribe")],
  ["OAuth write", jsonPost("/oauth/token")],
  ["OPTIONS", () => new Request("https://chat.padiem.net/api/projects", { method: "OPTIONS" })],
  ["streaming accept", () => new Request("https://chat.padiem.net/api/chat/stream", {
    headers: { accept: "text/event-stream" },
  })],
];

for (const [name, makeRequest] of excludedCases) {
  test(`excluded class is never re-sent: ${name}`, async () => {
    const clock = fakeRetryClock();
    const fetchImpl = recordingFetch(() => { throw refusedError(); });
    const handle = frontWith(clock, fetchImpl);

    const response = await handle(makeRequest(), baseEnv());

    assert.equal(response.status, 503, name);
    assert.equal(fetchImpl.calls.length, 1, `${name} must be sent exactly once`);
    assert.deepEqual(clock.state.delays, [], `${name} must never wait to retry`);
  });
}

test("the answer-generation refusal keeps its upstream_refused answer", async () => {
  for (const [path, body] of [
    ["/api/chat/stream", '{"messages":[{"role":"user","content":"hi"}]}'],
    ["/api/chat/continue", '{"conversation_id":"chat_' + "a".repeat(32) + '"}'],
  ]) {
    const clock = fakeRetryClock();
    const fetchImpl = recordingFetch(() => { throw refusedError(); });
    const handle = frontWith(clock, fetchImpl);

    const response = await handle(jsonPost(path, body)(), baseEnv());

    assert.equal(response.status, 503, path);
    assert.match(await response.text(), /upstream_refused/, path);
    assert.equal(fetchImpl.calls.length, 1, path);
  }
});

test("a write body at the replay bound (65536 bytes) is still replayable", async () => {
  const clock = fakeRetryClock();
  const fetchImpl = recordingFetch((input, attempt) => {
    if (attempt === 1) throw refusedError();
    return new Response("saved", { status: 200 });
  });
  const handle = frontWith(clock, fetchImpl);
  const body = "b".repeat(65536);

  const response = await handle(new Request("https://chat.padiem.net/api/projects/proj_1/settings", {
    method: "PUT",
    headers: { "content-type": "application/json" },
    body,
  }), baseEnv());

  assert.equal(response.status, 200);
  assert.equal(fetchImpl.calls.length, 2);
  assert.deepEqual(fetchImpl.bodies.map((seen) => seen.length), [65536, 65536]);
  assert.deepEqual(clock.state.delays, [500]);
});

test("a write body over the replay bound streams once and is never re-sent", async () => {
  const clock = fakeRetryClock();
  const fetchImpl = recordingFetch(() => { throw refusedError(); });
  const handle = frontWith(clock, fetchImpl);
  const body = "a".repeat(65537);

  const response = await handle(new Request("https://chat.padiem.net/api/projects", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body,
  }), baseEnv({ COM2_CANONICAL: "writes" }));

  assert.equal(response.status, 503);
  assert.equal(fetchImpl.calls.length, 1);
  assert.deepEqual(fetchImpl.bodies.map((seen) => seen.length), [65537]);
  assert.deepEqual(clock.state.delays, []);
});

