/**
 * #9632 후속: 새로고침으로 복원한 대화에서 실패 안내 문구는 모델 맥락
 * (conversationState)에 들어가지 않는다. 그 턴의 사용자 질문은 유지한다.
 */
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");

global.window = globalThis;

const moduleCode = fs.readFileSync(
  path.join(__dirname, "..", "static", "chat-entry-module.js"), "utf8",
);
// eslint-disable-next-line no-eval
eval(moduleCode);

const STALL_COPY = "모델 응답이 멈췄습니다. 다시 시도해 주세요.";

test("restored failed assistant copy stays out of model context, user question stays", async () => {
  const appended = [];
  const rendered = [];
  global.fetch = async () => ({
    ok: true,
    json: async () => ({
      conversation: {
        id: "chat_" + "a".repeat(32),
        project_id: null,
        messages: [
          { role: "user", content: "실패한 질문" },
          { role: "assistant", content: STALL_COPY, failed: true, error_code: "model_stalled" },
          { role: "assistant", content: "정상 답변" },
        ],
      },
    }),
  });

  const deps = {
    authState: { authenticated: true },
    authViewEpoch: 1,
    inFlight: false,
    uiT: (key) => key,
    clearAttachment: () => {},
    clawConversationIds: new Set(),
    PRODUCT_CLAW: "claw",
    PRODUCT_CHAT: "chat",
    messageList: { replaceChildren: () => {}, hidden: false },
    conversationState: {
      resetProduct: () => {},
      setProduct: () => {},
      setConversationId: () => {},
      appendMessage: (message) => appended.push(message),
    },
    conversationProduct: null,
    activeProject: null,
    activeProjectFileCount: 0,
    renderProjectState: () => {},
    showConversation: () => {},
    syncApprovedMemoryVisibility: () => {},
    syncClawRunHistoryVisibility: () => {},
    addUserMessage: () => {},
    renderStoredAssistant: (text, item, retry) => rendered.push({ text, retry }),
    resumeUnfinishedPcRun: async () => {},
    closeSidebar: () => {},
    input: { focus: () => {} },
    setNote: () => { throw new Error("openSavedConversation must not fail"); },
  };

  const api = window.PadiemChatEntryModule.create(deps);
  const ok = await api.openSavedConversation("chat_" + "a".repeat(32));

  assert.equal(ok, true);
  // 사용자 질문은 맥락에 남고, 실패 안내 문구만 빠진다.
  assert.deepEqual(appended, [
    { role: "user", content: "실패한 질문" },
    { role: "assistant", content: "정상 답변" },
  ]);
  // 화면 렌더링은 실패 턴을 그대로 받는다(다시 시도 버튼은 렌더러 몫).
  assert.equal(rendered.length, 2);
  assert.equal(rendered[0].text, STALL_COPY);
  assert.deepEqual(rendered[0].retry.messages, [{ role: "user", content: "실패한 질문" }]);
});
