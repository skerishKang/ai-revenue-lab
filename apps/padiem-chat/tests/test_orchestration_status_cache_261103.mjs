import test from "node:test";
import assert from "node:assert/strict";

// #6732의 상태 확인 캐시는 작업 길 선요청 제거와 함께 사라졌다.
// 이제 보내기는 상태를 묻지 않고 /api/chat/stream 한 번으로 나가며,
// 재개·취소 경로만 그대로 남는다. 실제 static/chat-transport.js를 불러온다.
globalThis.window = globalThis;
await import(new URL("../static/chat-transport.js", import.meta.url));

const transport = globalThis.PadiemChatTransport;
const PAYLOAD = { messages: [{ role: "user", content: "안녕" }] };

function jsonResponse(body, status = 200) {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
    headers: { get: () => "application/json" },
  };
}

function sseResponse() {
  return new Response("event: done\ndata: {\"done\":true}\n\n", {
    status: 200, headers: { "Content-Type": "text/event-stream" },
  });
}

function installFetch(handler) {
  const calls = [];
  globalThis.fetch = async (url, options = {}) => {
    calls.push({ url: String(url), method: options.method || "GET" });
    return handler(String(url), options, calls.length);
  };
  return calls;
}

const statusCalls = (calls) =>
  calls.filter((call) => call.url.endsWith("/api/orchestration/status")).length;
const orchestrationCalls = (calls) =>
  calls.filter((call) => call.url.endsWith("/api/orchestration")).length;

test("two turns go straight to chat stream with no readiness probe", async () => {
  const calls = installFetch((url) => url.endsWith("/api/chat/stream")
    ? sseResponse()
    : jsonResponse({ error: { code: "unexpected", message: "x" } }, 500));
  await transport.requestStreaming(PAYLOAD, null);
  await transport.requestStreaming(PAYLOAD, null);
  assert.equal(statusCalls(calls), 0, "no status probe between turns");
  assert.equal(orchestrationCalls(calls), 0, "no closed work-lane start request");
  assert.equal(calls.filter((call) => call.url.endsWith("/api/chat/stream")).length, 2);
});

test("a 401 from chat stream surfaces directly and the next turn asks again", async () => {
  let allow = false;
  const calls = installFetch((url) => {
    if (!url.endsWith("/api/chat/stream")) {
      return jsonResponse({ error: { code: "unexpected", message: "x" } }, 500);
    }
    return allow
      ? sseResponse()
      : jsonResponse({ error: { code: "unauthorized", message: "로그인이 필요합니다." } }, 401);
  });
  await assert.rejects(() => transport.requestStreaming(PAYLOAD, null), (error) => {
    assert.equal(error.code, "unauthorized");
    return true;
  });
  allow = true;
  await transport.requestStreaming(PAYLOAD, null);
  assert.equal(statusCalls(calls), 0, "no cache to drop or re-ask");
  assert.equal(calls.filter((call) => call.url.endsWith("/api/chat/stream")).length, 2);
});

test("removed readiness helpers are no longer exported", () => {
  for (const name of [
    "orchestrationReady",
    "invalidateOrchestrationReady",
    "orchestrationStreamingEnabled",
    "requestOrchestrationStream",
    "readOrchestrationNdjson",
  ]) {
    assert.equal(Object.hasOwn(transport, name), false, name);
  }
});

test("resume and cancel remain available with their JSON bodies", async () => {
  const calls = [];
  globalThis.fetch = async (url, options = {}) => {
    calls.push({ url: String(url), method: options.method || "GET", body: options.body });
    return jsonResponse({ ok: true });
  };
  await transport.resumeOrchestration({ continuation_id: "cont_1" }, null);
  await transport.cancelOrchestration({ continuation_id: "cont_1" }, null);
  assert.deepEqual(calls.map((call) => call.url), [
    "/api/orchestration/resume", "/api/orchestration/cancel"]);
  for (const call of calls) {
    assert.equal(call.method, "POST");
    assert.deepEqual(JSON.parse(call.body), { continuation_id: "cont_1" });
  }
});
