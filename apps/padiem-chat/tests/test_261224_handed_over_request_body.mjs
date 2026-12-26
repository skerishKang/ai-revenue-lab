import test from "node:test";
import assert from "node:assert/strict";

// 작업 길 선요청이 사라져 화면은 보내기를 곧바로 채팅 스트림에 보낸다.
globalThis.window = globalThis;
await import(new URL("../static/chat-transport.js", import.meta.url));
const transport = globalThis.PadiemChatTransport;

function json(status, value) {
  return new Response(JSON.stringify(value), { status, headers: { "Content-Type": "application/json" } });
}

test("요청은 달력 번호·이전 대화·고른 스킬을 그대로 들고 채팅 길로 간다", async () => {
  const posts = [];
  globalThis.fetch = async (url, options = {}) => {
    posts.push({ url: String(url), body: JSON.parse(options.body) });
    return new Response("event: done\ndata: {\"done\":true}\n\n", {
      status: 200, headers: { "Content-Type": "text/event-stream" } });
  };
  const payload = {
    messages: [{ role: "user", content: "내일 오전 9시 치과 일정 등록해줘" }],
    calendar_turn_id: "turn-1", history_reference: "chat_" + "a".repeat(32),
    account_skill: { mode: "select", skill_id: "skl_" + "b".repeat(32) },
  };
  await transport.requestStreaming(payload, null);
  await transport.requestStreaming(payload, null);
  // 닫힌 작업 길에 먼저 묻지 않으므로 두 번 모두 채팅 스트림 한 번씩만 나간다.
  assert.deepEqual(posts.map((post) => post.url), [
    "/api/chat/stream", "/api/chat/stream"]);
  for (const { body } of posts) {
    for (const key of ["messages", "calendar_turn_id", "history_reference", "account_skill"]) {
      assert.deepEqual(body[key], payload[key], key);
    }
  }
  assert.equal(typeof posts[0].body.timezone, "string");
});
