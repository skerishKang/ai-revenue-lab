// 보내기가 작업 길 상태를 묻지 않고 /api/chat/stream으로 직행한다.
// 게스트·알 수 없는 세션·로그인 세션 모두 상태 조회 없이 한 번만 보낸다.
// Owner decision 2026-11-05: the Chat fallback refuses a guest with
// 401 login_required instead of reaching an anonymous Free answer.
import test from "node:test";
import assert from "node:assert/strict";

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
const streamCalls = (calls) =>
  calls.filter((call) => call.url.endsWith("/api/chat/stream")).length;

function setSession(auth) {
  globalThis.PadiemProductCapabilities = {
    get: () => ({ deployment: {}, auth }),
  };
}

test("a signed-out guest sends once without an orchestration status probe", async () => {
  const calls = installFetch((url) => url.endsWith("/api/chat/stream")
    ? jsonResponse({ error: { code: "login_required", message: "AI 대화를 사용하려면 로그인이 필요합니다." } }, 401)
    : jsonResponse({ orchestration_ready: false, authenticated: false }));
  setSession({ loaded: true, ready: true, authenticated: false, sessionState: "guest" });
  // The login refusal reaches the caller directly, without a status round trip.
  await assert.rejects(() => transport.requestStreaming(PAYLOAD, null), (error) => {
    assert.equal(error.code, "login_required");
    return true;
  });
  assert.equal(statusCalls(calls), 0);
  assert.equal(streamCalls(calls), 1);
  delete globalThis.PadiemProductCapabilities;
});

test("an unknown session sends directly without an orchestration status probe", async () => {
  const calls = installFetch((url) => url.endsWith("/api/chat/stream")
    ? sseResponse()
    : jsonResponse({ error: { code: "unexpected", message: "x" } }, 500));
  delete globalThis.PadiemProductCapabilities;
  await transport.requestStreaming(PAYLOAD, null);
  assert.equal(statusCalls(calls), 0, "no session still asks only chat stream");
  assert.equal(streamCalls(calls), 1);
});

test("a signed-in session also sends directly without an orchestration status probe", async () => {
  const calls = installFetch((url) => url.endsWith("/api/chat/stream")
    ? sseResponse()
    : jsonResponse({ error: { code: "unexpected", message: "x" } }, 500));
  setSession({ loaded: true, ready: true, authenticated: true, sessionState: "signed_in" });
  await transport.requestStreaming(PAYLOAD, null);
  assert.equal(statusCalls(calls), 0, "signed-in session does not probe status");
  assert.equal(streamCalls(calls), 1);
  delete globalThis.PadiemProductCapabilities;
});
