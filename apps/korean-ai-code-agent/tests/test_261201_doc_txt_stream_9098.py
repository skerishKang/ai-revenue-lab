"""#9098: original documents and verified TXT cross one-record transfer limits."""
from __future__ import annotations

import hashlib
import json
import struct
from io import BytesIO
from types import SimpleNamespace

import pytest

from padiem_ai_core.pc_tool_limits import ADMIN_LIMITS, MEMBER_LIMITS, READ_MAX_BYTES_MEMBER
from kagent import pc_document_binary_wire as wire
from kagent.local_agent_verified_text_result import (
    ContinuedTextResult, MAX_VERIFIED_TEXT_RESULT_BYTES, TEXT_PART_BYTES,
    VerifiedTextResultRefused, build_verified_text_result,
)

CORRELATION = {
    "command_id": "cmd.9098",
    "run_id": "run.9098",
    "request_fingerprint": "a" * 64,
}


def test_v2_document_receiver_spools_more_than_member_source_limit(monkeypatch):
    # Keep parsing a tiny fake text: this test proves every declared source byte
    # reaches the temporary file, not PDF/ZIP decoding (already tested elsewhere).
    seen = []
    size = READ_MAX_BYTES_MEMBER + 1

    def extract(*, payload, **kwargs):
        assert kwargs["ooxml_member_max_bytes"] is None
        payload.seek(0, 2)
        seen.append(payload.tell())
        return SimpleNamespace(text="계속 읽기 완료")

    monkeypatch.setattr(wire, "extract_binary_document", extract)
    header = json.dumps({
        "mode": "extract", "size_bytes": size, "name": "source.docx",
        "media_type": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "offset": 0, "length": 100,
    }).encode("utf-8")
    raw = BytesIO(wire.STREAM_MAGIC + struct.pack("!I",len(header)) + header + b"x" * size)
    result = wire.parse_binary(raw)
    assert seen == [size]
    assert result["ok"] is True and result["size_bytes"] == size
    assert result["unit"] == "chars"
    assert result["text"] == "계속 읽기 완료"
    assert result["eof"] is True


def test_verified_text_parts_preserve_every_byte_and_sha_after_768():
    raw = b"".join(b"line-%05d\n" % index for index in range(10_000))
    result = build_verified_text_result(
        **CORRELATION, content=raw, max_bytes=ADMIN_LIMITS.read_max_bytes,
    )
    assert len(raw) > TEXT_PART_BYTES * 2 > MAX_VERIFIED_TEXT_RESULT_BYTES
    assert isinstance(result, ContinuedTextResult)
    parts = list(result.part_payloads())
    assert len(parts) == 3
    assert [p["offset"] for p in parts] == [0, TEXT_PART_BYTES, TEXT_PART_BYTES * 2]
    assert parts[0]["eof"] is False and parts[1]["eof"] is False
    assert parts[-1]["eof"] is True
    assert sum(p["part_bytes"] for p in parts) == len(raw)
    assert all(p["total_bytes"] == len(raw) for p in parts)
    assert all(p["total_sha256"] == hashlib.sha256(raw).hexdigest() for p in parts)


def test_member_total_limit_remains_and_admin_can_exceed_it():
    assert MEMBER_LIMITS.read_max_bytes == 20_000_000
    assert ADMIN_LIMITS.read_max_bytes is None
    too_large = b"a" * (MEMBER_LIMITS.read_max_bytes + 1)
    with pytest.raises(VerifiedTextResultRefused):
        build_verified_text_result(
            **CORRELATION, content=too_large, max_bytes=MEMBER_LIMITS.read_max_bytes,
        )
    admin = build_verified_text_result(
        **CORRELATION, content=too_large, max_bytes=ADMIN_LIMITS.read_max_bytes,
    )
    assert isinstance(admin, ContinuedTextResult)
    assert admin.content_bytes == len(too_large)
    assert admin.content_sha256 == hashlib.sha256(too_large).hexdigest()


def test_one_record_default_does_not_silently_widen():
    with pytest.raises(VerifiedTextResultRefused):
        build_verified_text_result(**CORRELATION, content=b"a" * 769)
