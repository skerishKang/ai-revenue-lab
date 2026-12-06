// Exercise the shipped transport and both Chat error renderers together.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const staticDir = path.join(__dirname, "..", "static");
global.window = globalThis;
vm.runInThisContext(fs.readFileSync(path.join(staticDir, "chat-transport.js"), "utf8"));
const app = fs.readFileSync(path.join(staticDir, "chat-conversation-module.js"), "utf8");
const start = app.indexOf("  const FAILURE_CODE_PATTERN =");
// B7 18차+19차: the renderStreamError forwarder is gone from app.js; the
// app-owned error renderers end at renderCancelled.
const end = app.indexOf("\n  function renderCancelled(", start);
assert.ok(start >= 0 && end > start);
// #7216 R5 step 5a: renderStreamError moved into the conversation module;
// deps. prefixes strip back to the exact pre-move body this harness executes.
const conv = fs.readFileSync(path.join(staticDir, "chat-conversation-module.js"), "utf8");
const convStart = conv.indexOf("  function renderStreamError(");
const convEnd = conv.indexOf("\n  function clearAttachment(", convStart);
assert.ok(convStart >= 0 && convEnd > convStart);
const context = {
  document: {createElement: (tag) => ({tag})},
  uiT: (key) => key === "error-code-reference" ? "참고 코드" : key,
  // B7 (12차, core 등록부): sliced error renderers reach copy through the
  // registry, so mirror the same path.
  coreModule: () => ({ uiT: (key) => key === "error-code-reference" ? "참고 코드" : key }),
  MESSAGE_LIFECYCLE: {FAILED: "failed", TIMED_OUT: "timed_out"},
  PadiemChatLifecycle: {set: (article, value) => { article.state = value; }},
  window: {PadiemChatLifecycle: {applyRuntimeLabel: () => {}}},
  buildRetryBox: (message) => ({message, children: [], appendChild(child) {this.children.push(child);}}),
  revealErrorState: () => {},
};
context.deps=context;
const render = vm.runInNewContext("(function(){" + app.slice(start, end) +
  "\n" + conv.slice(convStart, convEnd).replace(/deps\./g, "") +
  "\nreturn {renderError, renderStreamError};})()", context);

for (const [code, status, expected] of [
  ["custom_credential_required", 400, "먼저 API 키를 등록해 주세요."],
  ["custom_key_invalid", 400, "API 키를 확인해 주세요."],
  ["custom_provider_auth_failed", 400, "API 키를 확인해 주세요."],
  ["byok_auth_failed", 400, "API 키를 확인해 주세요."],
  ["entitlement_unavailable", 503, "지금은 서비스를 이용할 수 없습니다. 잠시 후 다시 시도해 주세요."],
  ["invalid_request", 400, "보낸 내용을 확인할 수 없습니다. 내용을 확인한 뒤 다시 시도해 주세요."],
  ["input_too_long", 422, "보낼 수 있는 입력 길이를 넘었어요. 핵심만 남기거나 여러 메시지로 나눠 보내 주세요."],
  ["conversation_options_unavailable", 503, "대화 옵션을 확인하지 못했어요. 잠시 후 다시 시도해 주세요."],
  ["chat_pc_b54_session_expired", 401, "로그인이 오래돼 PC 연결 확인이 필요합니다. 로그아웃 후 다시 로그인해 주세요."],
  ["unknown_failure", 500, "요청을 처리하지 못했습니다. 잠시 후 다시 시도해 주세요."],
]) {
  const data = {ok: false, error: {code, message: "private provider error " + code}};
  const failure = PadiemChatTransport.errorFor(data, "unsafe fallback", status);
  assert.equal(failure.code, code);
  assert.equal(failure.terminalRecord, true);
  assert.equal(failure.message, expected);
  assert.equal(PadiemChatTransport.streamErrorMessage(data, status), expected);
  assert.ok(!failure.message.includes(code));
  for (const streaming of [false, true]) {
    const content = {
      children: [], replaceChildren() {this.children = [];},
      querySelector() {return null;}, appendChild(box) {this.children.push(box);},
    };
    const article = {querySelector: (selector) => selector === ".assistant-content" ? content : {}};
    if (streaming) {
      render.renderStreamError(article, expected, [], null, null, false, "failed", null, failure.code);
    } else {
      render.renderError(article, failure.message, [], null, null, null, false, "failed", null, failure.code);
    }
    const box = content.children[0];
    assert.equal(box.message, expected);
    assert.equal(box.children.length, 1);
    assert.equal(box.children[0].tag, "small");
    assert.equal(box.children[0].className, "error-code");
    assert.equal(box.children[0].textContent, "참고 코드: " + code);
    assert.equal(article.state, "failed");
  }
}
// Only a known attachment refusal is mapped; arbitrary suffixes stay hidden.
const encrypted = "암호화된 DOCX는 현재 붙일 수 없습니다.";
const encryptedError = PadiemChatTransport.errorFor({error: {code: "invalid_request", message: encrypted}}, "", 422);
assert.equal(encryptedError.message, encrypted);
const content = {children: [], replaceChildren() {this.children = [];}, querySelector() {return null;}, appendChild(box) {this.children.push(box);}};
const article = {querySelector: (selector) => selector === ".assistant-content" ? content : {}};
render.renderError(article, encryptedError.message, [], null, null, null, false, "failed", null, encryptedError.code);
assert.equal(content.children[0].message, encrypted);
assert.equal(content.children[0].children[0].textContent, "참고 코드: invalid_request");
assert.equal(PadiemChatTransport.streamErrorMessage({error: {code: "invalid_request", message: encrypted + " private details"}}, 422),
  "보낸 내용을 확인할 수 없습니다. 내용을 확인한 뒤 다시 시도해 주세요.");
// Stream messages must use the closed mapping, even before the first token.
const streamMod = fs.readFileSync(path.join(staticDir, "chat-streaming-module.js"), "utf8");
const streamStart = streamMod.indexOf("  async function requestStreamingAnswer(");
const streamEnd = streamMod.indexOf("\n  function cancelActiveStream(", streamStart);
const stream = streamMod.slice(streamStart, streamEnd);
assert.ok(stream.includes(": deps.chatTransport.streamErrorMessage(data);"));
assert.ok(!stream.includes("? data.error.message"));
console.log("three error cases: sentence and separate reference verified");
