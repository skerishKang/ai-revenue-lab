import test from "node:test";
import assert from "node:assert/strict";

// #6742: 서버 NDJSON 리더. 실제 static/chat-transport.js를 그대로 불러온다.
// 작업 길 선요청 전용이던 readOrchestrationNdjson은 지워졌고, 남은 readSseEvents가
// 같은 NDJSON 정규화를 맡는다. 보내기 직행은 /api/chat/stream(SSE)만 받는다.
globalThis.window = globalThis;
await import(new URL("../static/chat-transport.js", import.meta.url));

const transport = globalThis.PadiemChatTransport;

function ndjsonResponse(chunks) {
  const encoder = new TextEncoder();
  let index = 0;
  return {
    ok: true,
    status: 200,
    headers: { get: () => "application/x-ndjson" },
    body: {
      getReader() {
        return {
          async read() {
            if (index >= chunks.length) return { done: true, value: undefined };
            return { done: false, value: encoder.encode(chunks[index++]) };
          },
          releaseLock() {},
        };
      },
    },
  };
}

test("one NDJSON line is one frame, even when a line is split across chunks", async () => {
  const frames = [];
  await transport.readSseEvents(
    ndjsonResponse(['{"type":"meta","str', 'eam":true}\n{"type":"delta","text":"안"}\n']),
    (frame) => { frames.push(frame); return false; },
  );
  assert.deepEqual(frames.map((frame) => frame.event), ["meta", "delta"]);
  assert.equal(JSON.parse(frames[1].data).delta, "안");
});

test("a frame handler can stop the reader", async () => {
  const frames = [];
  await transport.readSseEvents(
    ndjsonResponse(['{"type":"meta"}\n', '{"type":"delta","text":"무시"}\n']),
    (frame) => { frames.push(frame); return true; },
  );
  assert.deepEqual(frames.map((frame) => frame.event), ["meta"]);
});

test("a trailing line without a newline is still delivered", async () => {
  const frames = [];
  await transport.readSseEvents(
    ndjsonResponse(['{"type":"done","done":true}']),
    (frame) => { frames.push(frame); return false; },
  );
  assert.equal(frames.length, 1);
  assert.equal(JSON.parse(frames[0].data).done, true);
});

test("requestStreaming sends chat stream directly without work-lane probe or stream flag", async () => {
  const calls = [];
  globalThis.fetch = async (url, options = {}) => {
    calls.push({ url: String(url), headers: options.headers || {}, body: options.body });
    return new Response("event: done\ndata: {\"done\":true}\n\n", {
      status: 200, headers: { "Content-Type": "text/event-stream" },
    });
  };
  const response = await transport.requestStreaming({ messages: [] }, null);
  assert.equal(response.headers.get("content-type").startsWith("text/event-stream"), true);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url.endsWith("/api/chat/stream"), true);
  assert.equal(calls[0].headers.Accept, "text/event-stream");
  assert.equal(Object.hasOwn(JSON.parse(calls[0].body), "stream"), false);
});

test("the removed orchestration switch no longer changes the chat stream request shape", async () => {
  globalThis.PADIEM_CHAT_ORCHESTRATION_STREAM = false;
  const calls = [];
  globalThis.fetch = async (url, options = {}) => {
    calls.push({ url: String(url), headers: options.headers || {}, body: options.body });
    return new Response("event: done\ndata: {\"done\":true}\n\n", {
      status: 200, headers: { "Content-Type": "text/event-stream" },
    });
  };
  try {
    const response = await transport.requestStreaming({ messages: [] }, null);
    assert.equal(response.headers.get("content-type").startsWith("text/event-stream"), true);
    assert.equal(calls.length, 1);
    assert.equal(calls[0].url.endsWith("/api/chat/stream"), true);
    assert.equal(calls[0].headers.Accept, "text/event-stream");
    assert.equal(Object.hasOwn(JSON.parse(calls[0].body), "stream"), false);
  } finally {
    delete globalThis.PADIEM_CHAT_ORCHESTRATION_STREAM;
  }
});

function streamResponse(records, contentType = "application/x-ndjson", signal = null) {
  const encoder = new TextEncoder();
  let index = 0;
  let cancelCount = 0;
  const chunks = records.map((record) => encoder.encode(record));
  return {
    ok: true,
    status: 200,
    headers: { get: () => contentType },
    get cancelCount() { return cancelCount; },
    body: {
      getReader() {
        return {
          async read() {
            if (index < chunks.length) return { done: false, value: chunks[index++] };
            if (signal?.aborted) throw new DOMException("Aborted", "AbortError");
            return { done: true, value: undefined };
          },
          async cancel() { cancelCount += 1; },
          releaseLock() {},
          get cancelCount() { return cancelCount; },
        };
      },
    },
  };
}

function jsonReply(body) {
  return { ok: true, status: 200, headers: { get: () => "application/json" }, json: async () => body };
}

test("fake NDJSON server streams each delta and maps status, tool and completion records", async () => {
  // 보내기 직행은 SSE만 받으므로 NDJSON 정규화는 남은 리더 계약을 직접 실행해 본다.
  const server = streamResponse([
    '{"type":"meta","stream":true}\n',
    '{"type":"event","event":{"kind":"tool_started","event_id":"private-1"}}\n',
    '{"type":"tool","tool":{"id":"web_search","name":"private tool name"}}\n',
    '{"type":"thought_summary","summary":"safe summary"}\n',
    '{"type":"delta","text":"길게 "}\n',
    '{"type":"delta","text":"도착"}\n',
    '{"type":"done","done":true,"conversation_id":"chat_1"}\n',
  ]);
  const seen = [];
  let answer = "";
  await transport.readSseEvents(server, (frame) => {
    seen.push(frame.event);
    if (frame.event === "delta") answer += JSON.parse(frame.data).delta;
    return false;
  });
  assert.equal(answer, "길게 도착");
  assert.deepEqual(seen, ["meta", "orchestration_event", "tool", "thought_summary", "delta", "delta", "done"]);
});

test("a mid-stream error maps to the existing Korean timeout and error copy", async () => {
  for (const [code, expected] of [
    // #9632 후속: 시간 초과 문구는 늦음/멈춤/모델 없음으로 구분한다.
    ["upstream_timeout", "응답이 늦어 답변을 만들지 못했습니다. 다시 시도해 주세요."],
    ["invalid_engine_stream", "요청을 처리하지 못했습니다. 잠시 후 다시 시도해 주세요."],
  ]) {
    const response = streamResponse([
      '{"type":"delta","text":"일부"}\n',
      JSON.stringify({ type: "error", code }) + "\n",
    ]);
    const events = [];
    await transport.readSseEvents(response, (frame) => { events.push(frame); return false; });
    assert.deepEqual(events.map((frame) => frame.event), ["delta", "error"]);
    const errorData = JSON.parse(events[1].data);
    assert.equal(errorData.error.code, code);
    assert.equal(transport.streamErrorMessage(errorData), expected);
  }
});

test("a malformed NDJSON line rejects and cancels the reader", async () => {
  const response = streamResponse(["not-json\n"]);
  await assert.rejects(
    () => transport.readSseEvents(response, () => false),
    SyntaxError,
  );
  assert.equal(response.cancelCount, 1);
});

test("abort stops reading and leaves the received partial answer available", async () => {
  const controller = new AbortController();
  let cancelled = false;
  const response = streamResponse([
    '{"type":"delta","text":"남길 부분"}\n',
  ], "application/x-ndjson", controller.signal);
  const originalReader = response.body.getReader;
  response.body.getReader = () => {
    const reader = originalReader();
    return { ...reader, async read() {
      const item = await reader.read();
      if (!item.done && controller.signal.aborted) throw new DOMException("Aborted", "AbortError");
      return item;
    }, async cancel() { cancelled = true; } };
  };
  let answer = "";
  await assert.rejects(() => transport.readSseEvents(response, (frame) => {
    if (frame.event === "delta") {
      answer += JSON.parse(frame.data).delta;
      controller.abort();
    }
    return false;
  }), (error) => error.name === "AbortError");
  assert.equal(answer, "남길 부분");
  assert.equal(cancelled, true);
});

test("an immediate resend after cancellation completes as a second request", async () => {
  let postCount = 0;
  const urls = [];
  globalThis.fetch = async (url, options = {}) => {
    urls.push(String(url));
    postCount += 1;
    if (postCount === 1) {
      return streamResponse(['event: delta\ndata: {"delta":"partial"}\n\n'], "text/event-stream", options.signal);
    }
    return streamResponse([
      'event: delta\ndata: {"delta":"second answer"}\n\n',
      'event: done\ndata: {"done":true}\n\n',
    ], "text/event-stream", options.signal);
  };

  const firstController = new AbortController();
  const firstResponse = await transport.requestStreaming({ messages: [] }, firstController.signal);
  let partial = "";
  await assert.rejects(() => transport.readSseEvents(firstResponse, (frame) => {
    if (frame.event === "delta") {
      partial += JSON.parse(frame.data).delta;
      firstController.abort();
    }
    return false;
  }), (error) => error.name === "AbortError");
  assert.equal(partial, "partial");

  const secondResponse = await transport.requestStreaming({ messages: [] }, new AbortController().signal);
  const secondEvents = [];
  let secondAnswer = "";
  await transport.readSseEvents(secondResponse, (frame) => {
    secondEvents.push(frame.event);
    if (frame.event === "delta") secondAnswer += JSON.parse(frame.data).delta;
    return false;
  });
  assert.equal(postCount, 2);
  assert.deepEqual(urls, ["/api/chat/stream", "/api/chat/stream"]);
  assert.equal(secondAnswer, "second answer");
  assert.deepEqual(secondEvents, ["delta", "done"]);
});

test("long answers are accumulated without truncating NDJSON deltas", async () => {
  const part = "가나다라마바사".repeat(12000);
  const expected = part + part + part;
  const response = streamResponse([
    JSON.stringify({ type: "delta", text: part }) + "\n",
    JSON.stringify({ type: "delta", text: part }) + "\n",
    JSON.stringify({ type: "delta", text: part }) + "\n",
    '{"type":"done","done":true}\n',
  ]);
  let answer = "";
  await transport.readSseEvents(response, (frame) => {
    if (frame.event === "delta") answer += JSON.parse(frame.data).delta;
    return false;
  });
  assert.equal(answer.length, expected.length);
  assert.equal(answer, expected);
});

test("thought frames keep their own event and never join the answer", async () => {
  const response = streamResponse([
    '{"type":"meta","stream":true}\n',
    '{"type":"thought","text":"생각 "}\n',
    '{"ok":true,"thought_delta":{"delta":"조각"}}\n',
    '{"type":"delta","text":"답"}\n',
    '{"type":"done","done":true}\n',
  ]);
  const frames = [];
  let answer = "";
  await transport.readSseEvents(response, (frame) => {
    frames.push(frame);
    if (frame.event === "delta") answer += JSON.parse(frame.data).delta;
    return false;
  });

  assert.equal(answer, "답");
  assert.deepEqual(frames.map((frame) => frame.event), ["meta", "thought", "thought", "delta", "done"]);
  assert.equal(JSON.parse(frames[1].data).text, "생각 ");
  assert.equal(JSON.parse(frames[2].data).text, "조각");
});

test("an SSE thought frame is relayed under its own event name", async () => {
  const response = streamResponse([
    'event: thought\ndata: {"text":"생각"}\n\n',
    'event: delta\ndata: {"delta":"답"}\n\n',
    'event: done\ndata: {"done":true}\n\n',
  ], "text/event-stream");
  const events = [];
  await transport.readSseEvents(response, (frame) => { events.push(frame); return false; });

  assert.deepEqual(events.map((frame) => frame.event), ["thought", "delta", "done"]);
  assert.deepEqual(JSON.parse(events[0].data), { text: "생각" });
});
