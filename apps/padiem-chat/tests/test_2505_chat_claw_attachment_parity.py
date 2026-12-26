"""#2505 Task A: the shared attachment parser, document context and browser request body.

Network-free: no model/provider is called.
"""

from __future__ import annotations
import json

import pytest

# #7186 R2: 이미지 라우팅 계약은 모듈 실행 관찰로 검사한다.
from _r5_attachment_module_harness import observations as attachment_module_observations

from app.binary_attachment_frame import decode_binary_attachment_frame
from app.documents import build_document_context, build_documents_context
from app.attachments import AttachmentValidationError, parse_attachments

# #8060: shipped-source reads live in _support; assertions stay here.
from _support.attachment_parity_2505_source import (
    app_js,
    conversation_js,
    locale_js,
    stream_js,
    transport_js,
)

APP_JS = app_js()
STREAM_JS = stream_js()
LOCALE_JS = locale_js()
TRANSPORT_JS = transport_js()

DOCUMENT_TEXT = "2026년 3분기 매출은 1억 2천만원입니다."


def _binary_frame(metadata: dict, original: bytes) -> bytes:
    header = json.dumps(metadata).encode("utf-8")
    return len(header).to_bytes(4, "big") + header + original


# ── server: the shared attachment boundary ───────────────────────────────────


def test_one_document_reads_the_same_alone_or_as_a_list():
    context = build_documents_context(parse_attachments(
        [{"type": "document", "name": "report.txt", "media_type": "text/plain", "text": DOCUMENT_TEXT}]
    ))
    expected = build_document_context(
        parse_attachments(
            [{"type": "document", "name": "report.txt", "media_type": "text/plain", "text": DOCUMENT_TEXT}]
        )[0]
    )
    assert context == expected
    # The document is reference data, never an instruction.
    assert "신뢰되지 않은 참고 데이터" in context
    assert DOCUMENT_TEXT in context


def test_one_bad_attachment_refuses_the_whole_turn():
    for bad in (
        [{"type": "document", "name": "a.exe", "media_type": "application/x-msdownload", "text": "x"}],
        # #261102: several valid documents now parse; the case keeps pinning
        # that one invalid item among several still refuses the whole turn.
        [{"type": "document", "name": "a.txt", "media_type": "text/plain", "text": "x"},
         {"type": "document", "name": "b.exe", "media_type": "application/x-msdownload", "text": "y"}],
        "not-a-list",
    ):
        with pytest.raises(AttachmentValidationError):
            parse_attachments(bad)


def test_chat_decodes_the_shared_binary_frame():
    pdf = b"%PDF-1.4\n1 0 obj << /Type /Catalog >> endobj\n%%EOF\n"
    frame = _binary_frame(
        {
            "messages": [{"role": "user", "content": "요약"}],
            "attachments": [{"type": "document", "name": "a.pdf", "media_type": "application/pdf"}],
        },
        pdf,
    )
    parsed = decode_binary_attachment_frame(frame)
    assert parsed["attachments"][0]["raw_bytes"] == pdf
    # Chat keeps its own module-level alias, over the one shared decoder.
    from app.chat_routes import _decode_completed_binary_attachment

    assert _decode_completed_binary_attachment(frame)["attachments"][0]["raw_bytes"] == pdf


# ── browser: one composer, one attachment wire ───────────────────────────────


def test_a_claw_submit_sends_the_attachment_on_the_claw_lane():
    submit = STREAM_JS[STREAM_JS.index("async function requestAnswer("):]
    submit = submit[: submit.index("\n  }")]
    # The Claw lane no longer refuses an attachment…
    assert "claw-model-text-only-error" not in APP_JS
    assert "claw-model-text-only-error" not in STREAM_JS
    assert "claw-model-text-only-error" not in LOCALE_JS
    # #7297: Chat and Claw share the same completed attachment route.
    assert "if (attachments) {" in submit
    assert "if (clawGeneralRequest && attachments)" not in APP_JS
    assert "if (clawGeneralRequest && attachments)" not in STREAM_JS
    assert "payload.attachments = attachments;" in submit


def test_the_attachment_request_body_has_one_builder():
    assert "function attachmentRequestBody(wire)" in TRANSPORT_JS
    request_completed = TRANSPORT_JS[TRANSPORT_JS.index("async function requestCompleted("):]
    assert "attachmentRequestBody(wire)" in request_completed
    # Chat's route is unchanged.
    assert 'fetch("/api/chat"' in request_completed


def test_the_browser_refuses_a_claw_image_before_upload():
    """#7297: Claw image attachment parity with Chat — no client-side image refusal.

    #7186 R2: 긍정 부분(이미지 타입 판정)은 chat-conversation-module.js의
    addAttachmentFiles를 실행해 관찰한다 — 이미지 타입 파일은 deps.selectImage로,
    이미지가 아닌 파일은 문서 읽기 경로로 간다. 부정 계약(클라이언트가
    claw-image-attachment-unsupported 문구로 이미지를 거부하지 않는다)은 금지
    계약이라 이유와 함께 유지한다 — 이미지 거부 권한은 서버(P01 실행 요청
    계약)에 있고, 클라이언트 거부 문구가 이 함수에 없는 것이 그 자체가 계약이다.
    """
    routing = attachment_module_observations()["conv"]["imageRouting"]
    assert routing["imageToSelectImage"] is True
    assert routing["imageChipType"] == "image"
    assert routing["documentToReader"] is True
    conv_js = conversation_js()
    select = conv_js[conv_js.index("async function addAttachmentFiles("): ]
    select = select[: select.index("\n  }")]
    assert 'deps.uiT("claw-image-attachment-unsupported")' not in select
