"""Known Chat error codes explain what the person can do next, without echoing server text."""
from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parents[1] / "static"

EXPECTED = {
    "unauthorized": "로그인이 필요해요. 로그인한 뒤 다시 시도해 주세요.",
    "chat_pc_login_expired": "로그인이 오래됐어요. 다시 로그인한 뒤 시도해 주세요.",
    "tier_not_available": "지금 등급에서는 쓸 수 없어요. 다른 모델을 골라 주세요.",
    "request_too_large": "보낸 파일이나 글이 너무 커요. 줄여서 다시 보내 주세요.",
    "project_not_found": "프로젝트를 찾을 수 없어요. 프로젝트를 다시 골라 주세요.",
    "conversation_not_found": "대화를 찾을 수 없어요. 새 대화에서 다시 보내 주세요.",
    "project_files_unavailable": "프로젝트 파일을 읽지 못했어요. 잠시 후 다시 시도해 주세요.",
    "history_unavailable": "지난 대화를 읽지 못했어요. 잠시 후 다시 시도해 주세요.",
    "conversation_context_incomplete": "지난 대화를 읽지 못했어요. 잠시 후 다시 시도해 주세요.",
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
