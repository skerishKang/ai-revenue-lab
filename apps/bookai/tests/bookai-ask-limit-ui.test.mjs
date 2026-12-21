/* #6821: the AI panel turns the Chat daily limit answer into one notice line
   plus the same grade label Chat shows. */
import assert from 'node:assert/strict';
import test from 'node:test';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';

const source = readFileSync(new URL('../public/storymemory-companion-adapter-v1.js', import.meta.url), 'utf8');
const packet = {
  version: '1', mode: 'storymemory_bounded_companion', source_scope: 'ceiling_filtered',
  diagnostics: {boundary_available: true}, co_reader_decision: {decision: 'ALLOW'},
};

function loadAdapter(responsePayload, status = 429) {
  const element = () => ({onclick: null, disabled: false, textContent: '', setAttribute() {}, removeAttribute() {},
    classList: {remove() {}, add() {}}, append() {}, querySelector: () => null});
  const elements = {sendBtn: element(), askInput: element(), selectionChip: element(), selectionChipMeta: element()};
  const document = {getElementById: id => elements[id] || null, querySelector: () => null, querySelectorAll: () => []};
  const window = {storyMemoryBuildBoundedCompanionPacketV1: () => packet};
  const context = {
    window, document, console, setTimeout, clearTimeout, AbortController, Promise,
    sendChat() {}, askPreset() {},
    fetch: async () => ({ok: status >= 200 && status < 300, status,
      headers: {get: () => 'application/json'}, json: async () => responsePayload}),
  };
  vm.runInNewContext(source, context);
  return window;
}

test('limit answer is one line with the Chat grade label (429 worker JSON shape)', async () => {
  const window = loadAdapter({ok: false, error: 'bookai_ask_limit_reached', tier: 'free', tier_label: 'Padiem Free'});
  const result = await window.storyMemoryRequestCompanionV1('질문입니다');
  assert.equal(result.ok, false);
  assert.equal(result.error, 'bookai_ask_limit_reached');
  assert.equal(result.answer, '오늘 AI 질문을 다 썼어요 · Padiem Free');
});

test('limit answer accepts an object error and shows another Chat grade label', async () => {
  const window = loadAdapter({ok: false, error: {code: 'bookai_ask_limit_reached', retryable: false},
    tier: 'pro', tier_label: 'Padiem Pro'});
  const result = await window.storyMemoryRequestCompanionV1('질문입니다');
  assert.equal(result.answer, '오늘 AI 질문을 다 썼어요 · Padiem Pro');
});

test('missing tier label still shows the notice line alone', async () => {
  const window = loadAdapter({ok: false, error: 'bookai_ask_limit_reached'});
  const result = await window.storyMemoryRequestCompanionV1('질문입니다');
  assert.equal(result.answer, '오늘 AI 질문을 다 썼어요');
});
