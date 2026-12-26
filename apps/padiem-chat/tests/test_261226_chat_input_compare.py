"""두 채팅 주소의 입력 거절. 여기 적힌 상태, 코드, 문구, 순서는 회원이 받는 그대로이고 어느 쪽도 바뀌면 안 된다."""
from __future__ import annotations

import asyncio

import pytest

from _support.input_compare import INPUTS, PATHS, observe

pytestmark = pytest.mark.no_model


def refused(status, code, message, why=None, *, usage=0):
    return {"status": status, "error": (code, message), "written_down": [why] if why else [],
            "model": 0, "usage": usage, "saved": 0, "pc": 0}


def answered(*, model=1, usage=1):
    return {"status": 200, "error": None, "written_down": [], "model": model, "usage": usage, "saved": 2, "pc": 0}


SAME = {
    "plain": answered(),
    "at-the-limit": answered(),
    "declared-too-large": refused(413, "request_too_large", "요청이 너무 큽니다."),
    "really-too-large": refused(413, "request_too_large", "요청이 너무 큽니다."),
    "bad-length": refused(422, "invalid_request", "요청 형식이 올바르지 않습니다.", "content_length_invalid"),
    "not-utf8": refused(422, "invalid_request", "요청 형식이 올바르지 않습니다.", "utf8_decode"),
    "not-json": refused(422, "invalid_request", "요청 형식이 올바르지 않습니다.", "json_decode"),
    "not-an-object": refused(422, "invalid_request", "요청 형식이 올바르지 않습니다.", "body_not_object"),
    "unknown-field": refused(422, "invalid_request", "지원하지 않는 요청 항목이 있습니다.", "unsupported_key:extra"),
    "old-screen": refused(422, "stale_chat_client", "화면이 오래되었습니다. 새로고침이 필요합니다.", "stale_client"),
    "no-messages": refused(422, "invalid_request", "대화 내용은 1개 이상 보내 주세요.", "messages_empty"),
    "attachments-not-a-list": refused(422, "invalid_request", "첨부 파일 형식이 올바르지 않습니다.", "attachment_invalid"),
    "unknown-attachment": refused(422, "invalid_request", "현재는 사진과 TXT, Markdown, CSV, JSON, PDF, DOCX, PPTX, XLSX 문서만 첨부할 수 있습니다.", "attachment_invalid"),
    "text-and-bytes": refused(422, "invalid_request", "문서는 텍스트 또는 바이너리 데이터 중 하나만 보낼 수 있습니다.", "attachment_invalid"),
    "wrong-bytes": refused(422, "invalid_request", "사진 형식과 실제 파일 내용이 일치하지 않습니다.", "attachment_invalid"),
    "somebody-elses-file": refused(422, "invalid_request", "파일 서버가 아직 연결되지 않았습니다.", "attachment_invalid"),
    "file-without-login": refused(422, "invalid_request", "파일 첨부를 사용하려면 로그인이 필요합니다.", "attachment_invalid"),
    "photo-and-tool": refused(422, "invalid_request", "현재는 사진 첨부와 웹 도구를 한 요청에서 함께 사용할 수 없습니다.", "image_with_tool"),
    "own-model-with-document": refused(422, "invalid_request", "PADIEM Custom은 현재 텍스트 대화만 지원합니다.", "custom_with_tool_or_attachment"),
    "own-model-without-login": refused(401, "unauthorized", "PADIEM Custom을 사용하려면 로그인이 필요합니다."),
    "project-without-login": refused(401, "unauthorized", "프로젝트를 사용하려면 로그인이 필요합니다."),
    "bad-conversation": refused(422, "invalid_request", "conversation_id 형식이 올바르지 않습니다.", "conversation_or_project_id_invalid"),
    "unknown-tier": refused(422, "invalid_request", "지원하지 않는 AI 등급입니다.", "unknown_product_tier"),
    "a-key-in-plain-text": answered(model=0, usage=0),
}
# (완성 주소, 스트림). 스트림은 첨부와 도구를 받지 않고, 이진 본문을 풀지 않으며, PC 세션 글은 스트림만 받는다.
STILL_DIFFERENT = {
    "own-file": (
        answered(),
        refused(422, "streaming_unsupported", "스트리밍 채팅은 현재 일반 텍스트 질문만 지원합니다.", "streaming_unsupported")),
    "frame-too-short": (
        refused(422, "invalid_request", "요청 형식이 올바르지 않습니다.", "value_error"),
        refused(422, "invalid_request", "요청 형식이 올바르지 않습니다.", "json_decode")),
    "frame-header-too-big": (
        refused(422, "invalid_request", "요청 형식이 올바르지 않습니다.", "value_error"),
        refused(422, "invalid_request", "요청 형식이 올바르지 않습니다.", "utf8_decode")),
    "frame-with-two": (
        refused(422, "invalid_request", "요청 형식이 올바르지 않습니다.", "value_error"),
        refused(422, "invalid_request", "요청 형식이 올바르지 않습니다.", "utf8_decode")),
    "frame-with-other-type": (
        refused(422, "invalid_request", "요청 형식이 올바르지 않습니다.", "value_error"),
        refused(422, "invalid_request", "요청 형식이 올바르지 않습니다.", "utf8_decode")),
    "frame-that-is-no-photo": (
        refused(422, "invalid_request", "Invalid image bytes", "attachment_invalid"),
        refused(422, "invalid_request", "요청 형식이 올바르지 않습니다.", "utf8_decode")),
    "deep-research": (
        refused(503, "deep_research_unavailable", "심층 리서치를 현재 사용할 수 없습니다."),
        refused(422, "streaming_unsupported", "스트리밍 채팅은 현재 일반 텍스트 질문만 지원합니다.", "streaming_unsupported")),
    "document-without-login": (
        refused(401, "login_required", "AI 대화를 사용하려면 로그인이 필요합니다."),
        refused(422, "streaming_unsupported", "스트리밍 채팅은 현재 일반 텍스트 질문만 지원합니다.", "streaming_unsupported")),
    "photo-no-model-reads": (
        refused(503, "image_model_unavailable", "현재 선택된 AI 모델은 사진 입력을 지원하지 않습니다. 사진 지원 모델이 준비되면 다시 이용해 주세요."),
        refused(422, "streaming_unsupported", "스트리밍 채팅은 현재 일반 텍스트 질문만 지원합니다.", "streaming_unsupported")),
    "photo-no-model-reads-without-login": (
        refused(503, "image_model_unavailable", "현재 선택된 AI 모델은 사진 입력을 지원하지 않습니다. 사진 지원 모델이 준비되면 다시 이용해 주세요."),
        refused(422, "streaming_unsupported", "스트리밍 채팅은 현재 일반 텍스트 질문만 지원합니다.", "streaming_unsupported")),
    "higher-tier-with-document": (
        answered(),
        refused(422, "streaming_unsupported", "스트리밍 채팅은 현재 일반 텍스트 질문만 지원합니다.", "streaming_unsupported")),
    "administrator-tier": (
        refused(503, "admin_unavailable", "관리자 확인 기능을 사용할 수 없습니다."),
        refused(422, "streaming_unsupported", "스트리밍 채팅은 현재 일반 텍스트 질문만 지원합니다.", "streaming_unsupported")),
    "session-start": (
        refused(422, "pc_session_chat_route_required", "PC 세션 요청은 Chat의 실시간 대화 또는 Claw에서 보내 주세요."),
        refused(404, "pc_session_disabled", "PC 세션 요청을 확인하지 못했습니다. 같은 대화에서 다시 확인해 주세요.", usage=1)),
    "session-broken": (
        refused(422, "pc_session_chat_route_required", "PC 세션 요청은 Chat의 실시간 대화 또는 Claw에서 보내 주세요."),
        refused(422, "pc_session_bad_request", "PC 세션 요청을 확인하지 못했습니다. 같은 대화에서 다시 확인해 주세요.")),
    "a-key-in-the-text": (
        answered(model=0, usage=0),
        refused(422, "streaming_unsupported", "스트리밍 채팅은 현재 일반 텍스트 질문만 지원합니다.", "streaming_unsupported")),
}


@pytest.mark.parametrize("name", INPUTS)
def test_every_input_is_answered_the_same_as_before(monkeypatch, name):
    assert set(SAME) | set(STILL_DIFFERENT) == set(INPUTS) and not set(SAME) & set(STILL_DIFFERENT)
    expected = (SAME[name],) * 2 if name in SAME else STILL_DIFFERENT[name]
    found = tuple(asyncio.run(asyncio.wait_for(observe(monkeypatch, name, path), timeout=15)) for path in PATHS)
    assert found == expected
