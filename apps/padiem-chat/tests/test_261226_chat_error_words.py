"""Known Chat error codes explain what the person can do next, without echoing server text."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

import locale_bundle
from _support.plain_korean_error_copy_source import transport as transport_source

STATIC = Path(__file__).resolve().parents[1] / "static"

EXPECTED = {
    "unauthorized": "로그인이 필요해요. 로그인한 뒤 다시 시도해 주세요.",
    "chat_pc_login_expired": "로그인이 오래됐어요. 다시 로그인한 뒤 시도해 주세요.",
    "tier_not_available": "지금 이용 등급에서는 쓸 수 없어요. 다른 AI 등급을 골라 주세요.",
    "request_too_large": "보낸 파일이나 글이 너무 커요. 줄여서 다시 보내 주세요.",
    "project_not_found": "프로젝트를 찾을 수 없어요. 프로젝트를 다시 골라 주세요.",
    "conversation_not_found": "대화를 찾을 수 없어요. 새 대화에서 다시 보내 주세요.",
    "project_files_unavailable": "프로젝트 파일을 읽지 못했어요. 잠시 후 다시 시도해 주세요.",
    "history_unavailable": "지난 대화를 읽지 못했어요. 잠시 후 다시 시도해 주세요.",
    "conversation_context_incomplete": "지난 대화를 이어서 읽을 수 없어요. 새 대화에서 다시 물어봐 주세요.",
    "model_context_transport_limit": "대화가 너무 길어졌어요. 새 대화에서 이어서 물어봐 주세요.",
    "image_model_unavailable": "지금은 사진을 읽을 수 없어요. 사진을 빼고 다시 보내 주세요.",
    "deep_research_unavailable": "지금은 심층 리서치를 쓸 수 없어요. 잠시 후 다시 시도해 주세요.",
    "upstream_busy": "지금 요청이 많아요. 잠시 후 다시 시도해 주세요.",
    "malformed_upstream": "답변이 중간에 끊겼어요. 다시 시도해 주세요.",
    "stream_error": "답변이 중간에 끊겼어요. 다시 시도해 주세요.",
    "connector_tool_unsupported": "연결된 앱의 일을 끝내지 못했어요. 잠시 후 다시 시도해 주세요.",
    "connector_tool_unavailable": "연결된 앱의 일을 끝내지 못했어요. 잠시 후 다시 시도해 주세요.",
    "connector_tool_arguments_invalid": "연결된 앱의 일을 끝내지 못했어요. 잠시 후 다시 시도해 주세요.",
    "chat_pc_selection_revoked": "고른 PC가 바뀌었어요. PC를 다시 골라 주세요.",
    "chat_pc_selection_stale": "고른 PC가 바뀌었어요. PC를 다시 골라 주세요.",
    "chat_pc_target_mismatch": "고른 PC가 바뀌었어요. PC를 다시 골라 주세요.",
    "chat_pc_target_unavailable": "PC에 연결하지 못했어요. PC가 켜져 있는지 확인한 뒤 다시 시도해 주세요.",
    "chat_pc_files_unavailable": "PC에 연결하지 못했어요. PC가 켜져 있는지 확인한 뒤 다시 시도해 주세요.",
    "continuation_expired": "이어서 할 수 있는 시간이 지났어요. 처음부터 다시 요청해 주세요.",
}
DEFAULT = "요청을 처리하지 못했습니다. 잠시 후 다시 시도해 주세요."
DEFAULT_UNAVAILABLE = "지금은 서비스를 이용할 수 없습니다. 잠시 후 다시 시도해 주세요."
SECRET = "SERVER_PRIVATE_TEXT_MUST_NOT_APPEAR"
STOPPED = "모델 응답이 멈췄습니다. 다시 시도해 주세요."
MODEL_ROUTE_NOT_READY = "지금 이 요청을 처리할 수 있는 모델이 준비되어 있지 않습니다. 관리자에게 알려졌습니다."

KOREAN = {
    "stream-error-stale-client": "화면이 오래되었습니다. 새로고침한 뒤 다시 시도해 주세요.",
    "stream-error-pc-b54-session-expired": "로그인이 오래돼 PC 연결 확인이 필요합니다. 로그아웃 후 다시 로그인해 주세요.",
    "stream-error-model-response-stopped": "모델 응답이 멈췄습니다. 다시 시도해 주세요.",
    "stream-error-response-late": "응답이 늦어 답변을 만들지 못했습니다. 다시 시도해 주세요.",
    "stream-error-model-unavailable": "선택한 모델이 없어 등급 기본 모델로 바꿨습니다. 다시 시도해 주세요.",
    "stream-error-api-key-required": "먼저 API 키를 등록해 주세요.",
    "stream-error-api-key-invalid": "API 키를 확인해 주세요.",
    "stream-error-hwpx-no-content": "HWPX 파일에서 읽을 내용을 찾지 못했습니다.",
    "stream-error-hwpx-no-text": "HWPX 파일에서 읽을 글자를 찾지 못했습니다. 이미지나 표는 일부 읽지 못할 수 있습니다.",
    "stream-error-hwpx-format": "HWPX 파일 형식을 확인해 주세요.",
    "stream-error-encrypted-document": "암호화된 문서라 열 수 없습니다. 암호를 풀고 다시 올려 주세요.",
    "stream-error-encrypted-docx": "암호화된 DOCX는 현재 붙일 수 없습니다.",
    "stream-error-encrypted-pdf": "암호화된 PDF는 현재 붙일 수 없습니다.",
    "stream-error-encrypted-pptx": "암호화된 PPTX는 현재 붙일 수 없습니다.",
    "stream-error-encrypted-xlsx": "암호화된 XLSX는 현재 붙일 수 없습니다.",
    "stream-error-encrypted-file": "암호화된 문서는 현재 붙일 수 없습니다.",
    "stream-error-input-schema-rejected": "보낸 내용을 확인할 수 없습니다. 내용을 확인한 뒤 다시 시도해 주세요.",
    "stream-error-input-too-long": "보낼 수 있는 입력 길이를 넘었어요. 핵심만 남기거나 여러 메시지로 나눠 보내 주세요.",
    "stream-error-conversation-options-unavailable": "대화 옵션을 확인하지 못했어요. 잠시 후 다시 시도해 주세요.",
    "stream-error-answer-load-failed": "답변을 불러오지 못했습니다. 다시 시도해 주세요.",
    "stream-error-model-route-not-ready": "지금 이 요청을 처리할 수 있는 모델이 준비되어 있지 않습니다. 관리자에게 알려졌습니다.",
    "stream-error-service-unavailable": "지금은 서비스를 이용할 수 없습니다. 잠시 후 다시 시도해 주세요.",
    "stream-error-request-failed": "요청을 처리하지 못했습니다. 잠시 후 다시 시도해 주세요.",
    "stream-error-login-required": "로그인이 필요해요. 로그인한 뒤 다시 시도해 주세요.",
    "stream-error-login-expired": "로그인이 오래됐어요. 다시 로그인한 뒤 시도해 주세요.",
    "stream-error-tier-not-available": "지금 이용 등급에서는 쓸 수 없어요. 다른 AI 등급을 골라 주세요.",
    "stream-error-request-too-large": "보낸 파일이나 글이 너무 커요. 줄여서 다시 보내 주세요.",
    "stream-error-project-not-found": "프로젝트를 찾을 수 없어요. 프로젝트를 다시 골라 주세요.",
    "stream-error-conversation-not-found": "대화를 찾을 수 없어요. 새 대화에서 다시 보내 주세요.",
    "stream-error-project-files-unavailable": "프로젝트 파일을 읽지 못했어요. 잠시 후 다시 시도해 주세요.",
    "stream-error-history-unavailable": "지난 대화를 읽지 못했어요. 잠시 후 다시 시도해 주세요.",
    "stream-error-conversation-context-incomplete": "지난 대화를 이어서 읽을 수 없어요. 새 대화에서 다시 물어봐 주세요.",
    "stream-error-model-context-transport-limit": "대화가 너무 길어졌어요. 새 대화에서 이어서 물어봐 주세요.",
    "stream-error-image-model-unavailable": "지금은 사진을 읽을 수 없어요. 사진을 빼고 다시 보내 주세요.",
    "stream-error-deep-research-unavailable": "지금은 심층 리서치를 쓸 수 없어요. 잠시 후 다시 시도해 주세요.",
    "stream-error-upstream-busy": "지금 요청이 많아요. 잠시 후 다시 시도해 주세요.",
    "stream-error-stream-interrupted": "답변이 중간에 끊겼어요. 다시 시도해 주세요.",
    "stream-error-connector-tool-failed": "연결된 앱의 일을 끝내지 못했어요. 잠시 후 다시 시도해 주세요.",
    "stream-error-pc-selection-changed": "고른 PC가 바뀌었어요. PC를 다시 골라 주세요.",
    "stream-error-pc-unavailable": "PC에 연결하지 못했어요. PC가 켜져 있는지 확인한 뒤 다시 시도해 주세요.",
    "stream-error-continuation-expired": "이어서 할 수 있는 시간이 지났어요. 처음부터 다시 요청해 주세요.",
}

#: (error code, server message, status, locale key). SECRET proves the server text is never echoed.
CASES = [
    ("stale_chat_client", SECRET, 400, "stream-error-stale-client"),
    ("chat_pc_b54_session_expired", SECRET, 401, "stream-error-pc-b54-session-expired"),
    ("upstream_timeout", STOPPED, 504, "stream-error-model-response-stopped"),
    ("upstream_timeout", SECRET, 504, "stream-error-response-late"),
    ("empty_upstream_answer", SECRET, 502, "stream-error-response-late"),
    ("model_unavailable", SECRET, 400, "stream-error-model-unavailable"),
    ("custom_credential_required", SECRET, 400, "stream-error-api-key-required"),
    ("custom_key_invalid", SECRET, 400, "stream-error-api-key-invalid"),
    ("custom_provider_auth_failed", SECRET, 400, "stream-error-api-key-invalid"),
    ("byok_auth_failed", SECRET, 400, "stream-error-api-key-invalid"),
    ("invalid_request", "HWPX 파일에서 읽을 내용을 찾지 못했습니다.", 422, "stream-error-hwpx-no-content"),
    ("invalid_request", "HWPX 파일에서 읽을 글자를 찾지 못했습니다. 이미지나 표는 일부 읽지 못할 수 있습니다.", 422, "stream-error-hwpx-no-text"),
    ("invalid_request", "HWPX 파일 형식을 확인해 주세요.", 422, "stream-error-hwpx-format"),
    ("invalid_request", "암호화된 문서라 열 수 없습니다. 암호를 풀고 다시 올려 주세요.", 422, "stream-error-encrypted-document"),
    ("invalid_request", "암호화된 DOCX는 현재 붙일 수 없습니다.", 422, "stream-error-encrypted-docx"),
    ("invalid_request", "암호화된 PDF는 현재 붙일 수 없습니다.", 422, "stream-error-encrypted-pdf"),
    ("invalid_request", "암호화된 PPTX는 현재 붙일 수 없습니다.", 422, "stream-error-encrypted-pptx"),
    ("invalid_request", "암호화된 XLSX는 현재 붙일 수 없습니다.", 422, "stream-error-encrypted-xlsx"),
    ("invalid_request", "암호화된 문서는 현재 붙일 수 없습니다.", 422, "stream-error-encrypted-file"),
    ("invalid_request", SECRET, 422, "stream-error-input-schema-rejected"),
    ("input_schema_rejected", SECRET, 422, "stream-error-input-schema-rejected"),
    ("input_too_long", SECRET, 422, "stream-error-input-too-long"),
    ("conversation_options_unavailable", SECRET, 503, "stream-error-conversation-options-unavailable"),
    ("orchestration_not_applicable", SECRET, 409, "stream-error-answer-load-failed"),
    ("provider_server_error", MODEL_ROUTE_NOT_READY, 502, "stream-error-model-route-not-ready"),
    ("provider_route_error", MODEL_ROUTE_NOT_READY, 502, "stream-error-model-route-not-ready"),
    ("provider_server_error", SECRET, 502, "stream-error-service-unavailable"),
    ("provider_route_error", SECRET, 502, "stream-error-request-failed"),
    ("entitlement_unavailable", SECRET, 503, "stream-error-service-unavailable"),
    ("live_abuse_gate_unavailable", SECRET, 503, "stream-error-service-unavailable"),
    ("orchestration_unavailable", SECRET, 503, "stream-error-service-unavailable"),
    ("ai_chat_unavailable", SECRET, 503, "stream-error-service-unavailable"),
    ("engine_not_configured", SECRET, 503, "stream-error-service-unavailable"),
    ("unauthorized", SECRET, 401, "stream-error-login-required"),
    ("chat_pc_login_expired", SECRET, 401, "stream-error-login-expired"),
    ("tier_not_available", SECRET, 403, "stream-error-tier-not-available"),
    ("request_too_large", SECRET, 413, "stream-error-request-too-large"),
    ("project_not_found", SECRET, 404, "stream-error-project-not-found"),
    ("conversation_not_found", SECRET, 404, "stream-error-conversation-not-found"),
    ("project_files_unavailable", SECRET, 503, "stream-error-project-files-unavailable"),
    ("history_unavailable", SECRET, 503, "stream-error-history-unavailable"),
    ("conversation_context_incomplete", SECRET, 409, "stream-error-conversation-context-incomplete"),
    ("model_context_transport_limit", SECRET, 400, "stream-error-model-context-transport-limit"),
    ("image_model_unavailable", SECRET, 400, "stream-error-image-model-unavailable"),
    ("deep_research_unavailable", SECRET, 503, "stream-error-deep-research-unavailable"),
    ("upstream_busy", SECRET, 503, "stream-error-upstream-busy"),
    ("malformed_upstream", SECRET, 502, "stream-error-stream-interrupted"),
    ("stream_error", SECRET, 502, "stream-error-stream-interrupted"),
    ("connector_tool_unsupported", SECRET, 400, "stream-error-connector-tool-failed"),
    ("connector_tool_unavailable", SECRET, 400, "stream-error-connector-tool-failed"),
    ("connector_tool_arguments_invalid", SECRET, 400, "stream-error-connector-tool-failed"),
    ("chat_pc_selection_revoked", SECRET, 409, "stream-error-pc-selection-changed"),
    ("chat_pc_selection_stale", SECRET, 409, "stream-error-pc-selection-changed"),
    ("chat_pc_target_mismatch", SECRET, 409, "stream-error-pc-selection-changed"),
    ("chat_pc_target_unavailable", SECRET, 503, "stream-error-pc-unavailable"),
    ("chat_pc_files_unavailable", SECRET, 503, "stream-error-pc-unavailable"),
    ("continuation_expired", SECRET, 409, "stream-error-continuation-expired"),
]
DEFAULTS = [
    ({"error": {"code": "unknown_future_code", "message": SECRET}}, 400, "stream-error-request-failed"),
    ({"error": {"code": "continuation_identity_mismatch", "message": SECRET}}, 409, "stream-error-request-failed"),
    ({"error": {"code": "continuation_unavailable", "message": SECRET}}, 409, "stream-error-request-failed"),
    ({"error": {"message": SECRET}}, 503, "stream-error-service-unavailable"),
    ({}, 503, "stream-error-service-unavailable"),
]
#: Codes that read the server message: an arbitrary server string must never come back.
SERVER_MESSAGE_PROBES = [
    ("upstream_timeout", 504, "stream-error-response-late"),
    ("empty_upstream_answer", 502, "stream-error-response-late"),
    ("invalid_request", 422, "stream-error-input-schema-rejected"),
    ("provider_server_error", 502, "stream-error-service-unavailable"),
    ("provider_route_error", 502, "stream-error-request-failed"),
    ("model_unavailable", 400, "stream-error-model-unavailable"),
    ("tier_not_available", 403, "stream-error-tier-not-available"),
    ("history_unavailable", 503, "stream-error-history-unavailable"),
    ("conversation_context_incomplete", 409, "stream-error-conversation-context-incomplete"),
    ("unknown_future_code", 400, "stream-error-request-failed"),
]

SCRIPT = r"""
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const assert = require("node:assert/strict");
const staticDir = process.argv[2];
const data = JSON.parse(process.argv[3]);
const sandbox = {};
sandbox.window = sandbox;
vm.runInNewContext(fs.readFileSync(path.join(staticDir, "chat-transport.js"), "utf8"), sandbox);
const transport = sandbox.PadiemChatTransport;
const secret = "SERVER_PRIVATE_TEXT_MUST_NOT_APPEAR";
for (const [code, expected] of Object.entries(data.expected)) {
  const actual = transport.streamErrorMessage({error: {code, message: secret}}, 400);
  assert.equal(actual, expected, code);
  assert(!actual.includes(secret), code);
}
assert.equal(transport.streamErrorMessage({error: {code: "unknown_future_code", message: secret}}, 400), data.fallback);
assert.equal(transport.streamErrorMessage({error: {code: "continuation_identity_mismatch", message: secret}}, 409), data.fallback);
assert.equal(transport.streamErrorMessage({error: {code: "continuation_unavailable", message: secret}}, 409), data.fallback);
console.log("ok");
"""
SCREEN_SCRIPT = r"""
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const assert = require("node:assert/strict");
const staticDir = process.argv[2];
const data = JSON.parse(process.argv[3]);
const scenario = data.scenario;
const transportSource = fs.readFileSync(path.join(staticDir, "chat-transport.js"), "utf8");
const localeChatSource = fs.readFileSync(path.join(staticDir, "locale-chat.js"), "utf8");
const localeSource = fs.readFileSync(path.join(staticDir, "locale.js"), "utf8");

function element() {
  const attrs = {};
  return {
    dataset: {}, style: {}, hidden: false, textContent: "", append() {},
    addEventListener() {}, setAttribute(k, v) { attrs[k] = v; },
    getAttribute(k) { return Object.prototype.hasOwnProperty.call(attrs, k) ? attrs[k] : null; },
  };
}

function localeContext(lang) {
  const search = lang === "en" ? "?lang=en" : "";
  const ctx = {
    console, URL, URLSearchParams, setTimeout, clearTimeout,
    CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init && init.detail; } },
    document: {
      readyState: "complete", documentElement: { lang: "ko" }, body: null, title: "",
      getElementById: () => null, querySelector: () => null, querySelectorAll: () => [],
      createElement: element, addEventListener() {},
    },
    location: { search, href: "https://chat.example.test/" + search, assign() {} },
    history: { replaceState() {} },
    addEventListener() {}, dispatchEvent() {},
    localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    MutationObserver: class { observe() {} },
  };
  ctx.window = ctx;
  ctx.globalThis = ctx;
  vm.createContext(ctx);
  vm.runInContext(localeChatSource, ctx);
  vm.runInContext(localeSource, ctx);
  vm.runInContext(transportSource, ctx);
  assert.equal(ctx.__padiemLocale.getCurrent(), lang, "locale boot");
  return ctx;
}

function bareContext() {
  const ctx = {};
  ctx.window = ctx;
  vm.runInNewContext(transportSource, ctx);
  return ctx;
}

function items() { return data.cases.concat(data.defaults); }
function expected(lang, key) { return lang === "en" ? data.english[key] : data.korean[key]; }
function checkAll(transport, lang) {
  for (const [payload, status, key] of items()) {
    const actual = transport.streamErrorMessage(payload, status);
    assert.equal(actual, expected(lang, key), lang + " " + key + " " + JSON.stringify(payload));
    assert.ok(!actual.includes(data.secret), "secret leaked " + lang + " " + key);
  }
}

if (scenario === "locale") {
  for (const lang of ["ko", "en"]) checkAll(localeContext(lang).PadiemChatTransport, lang);
} else if (scenario === "missing") {
  checkAll(bareContext().PadiemChatTransport, "ko");
  const partial = {};
  partial.window = partial;
  vm.runInNewContext(localeChatSource, partial);
  vm.runInNewContext(transportSource, partial);
  checkAll(partial.PadiemChatTransport, "ko");
  const noText = bareContext();
  noText.__padiemLocale = { text: () => undefined };
  checkAll(noText.PadiemChatTransport, "ko");
  noText.__padiemLocale = { text: (key) => key };
  checkAll(noText.PadiemChatTransport, "ko");
} else if (scenario === "unknown") {
  for (const lang of ["ko", "en"]) {
    const transport = localeContext(lang).PadiemChatTransport;
    for (const [payload, status, key] of data.defaults) {
      assert.equal(transport.streamErrorMessage(payload, status), expected(lang, key), "default " + lang + " " + key);
    }
  }
} else if (scenario === "server") {
  for (const lang of ["ko", "en"]) {
    const transport = localeContext(lang).PadiemChatTransport;
    for (const [payload, status, key] of data.probes) {
      const actual = transport.streamErrorMessage(payload, status);
      assert.equal(actual, expected(lang, key), "probe " + lang + " " + key);
      assert.ok(!actual.includes(data.secret), "server text echoed " + lang + " " + key);
    }
  }
  const transport = bareContext().PadiemChatTransport;
  for (const [payload, status, key] of data.probes) {
    const actual = transport.streamErrorMessage(payload, status);
    assert.equal(actual, data.korean[key], "probe ko " + key);
    assert.ok(!actual.includes(data.secret), "server text echoed ko " + key);
  }
} else {
  throw new Error("unknown scenario " + scenario);
}
console.log("ok");
"""


def test_known_codes_show_local_copy_and_unknown_keeps_default():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not available")
    with tempfile.TemporaryDirectory() as tmp:
        script = Path(tmp) / "error-words.cjs"
        script.write_text(SCRIPT, encoding="utf-8", newline="\n")
        completed = subprocess.run(
            [node, str(script), str(STATIC), json.dumps({"expected": EXPECTED, "fallback": DEFAULT}, ensure_ascii=False)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
        )
    assert completed.returncode == 0, completed.stderr


def _run_screen(scenario: str) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not available")
    english = locale_bundle.keys("en")
    payload = {
        "scenario": scenario,
        "secret": SECRET,
        "korean": KOREAN,
        "english": {key: english.get(key, "") for key in KOREAN},
        "cases": [
            [{"error": {"code": code, "message": message}}, status, key]
            for code, message, status, key in CASES
        ],
        "defaults": DEFAULTS,
        "probes": [
            [{"error": {"code": code, "message": SECRET}}, status, key]
            for code, status, key in SERVER_MESSAGE_PROBES
        ],
    }
    with tempfile.TemporaryDirectory() as tmp:
        script = Path(tmp) / "error-screen.cjs"
        script.write_text(SCREEN_SCRIPT, encoding="utf-8", newline="\n")
        completed = subprocess.run(
            [node, str(script), str(STATIC), json.dumps(payload, ensure_ascii=False)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
        )
    assert completed.returncode == 0, completed.stderr


def test_korean_screen_shows_korean_and_english_screen_shows_english():
    english = locale_bundle.keys("en")
    for key, korean in KOREAN.items():
        assert isinstance(english.get(key), str) and english[key].strip(), key
        assert english[key] != korean, key
    _run_screen("locale")


def test_missing_locale_file_falls_back_to_korean():
    _run_screen("missing")


def test_unknown_code_shows_default_copy():
    _run_screen("unknown")


def test_server_sent_message_is_not_shown():
    _run_screen("server")


def test_every_stream_error_key_exists_in_ko_and_en():
    used = set(re.findall(r'"(stream-error-[a-z0-9-]+)"', transport_source()))
    assert used == set(KOREAN)
    ko = locale_bundle.keys("ko")
    en = locale_bundle.keys("en")
    for key, korean in KOREAN.items():
        assert ko.get(key) == korean, key
        assert isinstance(en.get(key), str) and en[key].strip(), key
