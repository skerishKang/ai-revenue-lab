"""#9124 17: 원본 조각 공급은 순서대로 이어지고, 빠지거나 겹치면 거부한다.

한 답은 자기 ``offset`` 부터 ``next_offset`` 전까지의 원본을 모두 담아야 한다.
구간이 비면(누락) 모델이 읽지 못한 바이트를 완료된 것처럼 넘기게 되고, 앞으로
되돌아가면(중복) 같은 원본을 두 번 읽은 것으로 계산된다. 둘 다 결과가 아니라
거부다. 64 MiB 쪽·16 MiB Office 파일 자체를 끝까지 읽는 시험은 PC 수신부
(``kagent``) 시험에 있고, 여기서는 그 답이 Chat 경계에서 어떻게 판정되는지를
고정한다.
"""
from __future__ import annotations

import json
from codecs import BOM_UTF16_LE

import pytest

from app.claw_pc_read_command import PC_READ_OFFSET_MAX, pc_read_chunk_command
from padiem_ai_core.pc_chunk_result import pc_chunk_projection
from padiem_ai_core.pc_tool_limits import ADMIN_LIMITS, MEMBER_LIMITS
from padiem_ai_core.tool_runtime import ToolHandlerError


def _answer(**overrides) -> str:
    answer = {
        "ok": True, "unit": "bytes", "size_bytes": 100, "offset": 0,
        "next_offset": 10, "length_bytes": 10, "eof": False, "text": "abcdefghij",
    }
    answer.update(overrides)
    return json.dumps(answer)


def _project(answer: str, *, offset: int = 0, **selectors) -> dict:
    return pc_chunk_projection(answer, offset=offset, length=10, **selectors)


def _refused(answer: str, **selectors) -> str:
    with pytest.raises(ToolHandlerError) as caught:
        _project(answer, **selectors)
    return caught.value.code


def test_bytes_after_a_missing_range_are_refused():
    # 10바이트를 보내고 50바이트 지점을 다음 시작으로 알린 답: 10~49가 사라졌다.
    assert _refused(_answer(next_offset=50, length_bytes=50)) == "pc_chunk_output_invalid"


def test_bytes_served_twice_are_refused():
    # 열 바이트를 보내면서 다음 시작을 5로 되돌린 답: 5~9가 두 번 읽힌다.
    assert _refused(_answer(next_offset=5, length_bytes=5)) == "pc_chunk_output_invalid"


def test_document_characters_after_a_missing_range_are_refused():
    answer = json.dumps({
        "ok": True, "unit": "chars", "size_bytes": 400, "text_chars": 100,
        "offset": 0, "next_offset": 50, "eof": False, "text": "가나다라마",
    })
    assert _refused(answer) == "pc_chunk_output_invalid"


def test_document_characters_served_twice_are_refused():
    answer = json.dumps({
        "ok": True, "unit": "chars", "size_bytes": 400, "text_chars": 100,
        "offset": 0, "next_offset": 2, "eof": False, "text": "가나다라마",
    })
    assert _refused(answer) == "pc_chunk_output_invalid"


def test_eof_before_the_end_of_the_source_is_refused():
    # 원본이 100바이트인데 10바이트에서 eof 라고 하면 나머지 90바이트는 사라진다.
    assert _refused(_answer(eof=True)) == "pc_chunk_output_invalid"


def test_eof_at_the_end_of_the_source_is_accepted():
    result = _project(_answer(size_bytes=10, next_offset=10, eof=True))
    assert result["eof"] is True and result["next_cursor"] is None
    assert result["text"] == "abcdefghij"


def test_contiguous_utf8_chunk_is_accepted():
    result = _project(_answer())
    assert result["next_offset"] == 10 and result["has_more"] is True
    assert result["next_cursor"] == 10


def test_character_boundary_at_the_start_of_a_named_offset_is_allowed():
    # 모델이 글자 중간 바이트를 가리키면 PC 는 최대 3바이트를 건너뛰고 시작한다.
    result = _project(_answer(offset=1, next_offset=12, length_bytes=11), offset=1)
    assert result["offset"] == 1 and result["next_offset"] == 12


@pytest.mark.parametrize("encoding", [None, "utf-8"])
def test_utf8_finishes_a_character_that_started_inside_the_range(encoding):
    text = "x" * 9 + "\U0001f600"
    result = _project(_answer(encoding=encoding, text=text, length_bytes=13, next_offset=13))
    assert result["text"] == text
    assert result["next_offset"] == 13


@pytest.mark.parametrize("encoding", ["utf-16-le", "utf-16-be"])
@pytest.mark.parametrize("offset", [0, 20])
def test_utf16_ranges_count_in_the_declared_encoding(encoding, offset):
    text = "가나다라마"
    payload_bytes = len(text.encode(encoding))
    next_offset = offset + payload_bytes + (len(BOM_UTF16_LE) if offset == 0 else 0)
    result = _project(_answer(text=text, encoding=encoding, offset=offset,
                              length_bytes=payload_bytes, next_offset=next_offset), offset=offset)
    assert result["text"] == text
    assert result["encoding"] == encoding
    assert result["next_cursor"] == next_offset


@pytest.mark.parametrize("overrides", [
    {"length_bytes": 6},
    {"length_bytes": 10},
    {"next_offset": 8},
    {"next_offset": 12},
    {"offset": 0, "next_offset": 8},
    {"offset": 3, "next_offset": 11},
    {"eof": True},
    {"text": "가나다라마바", "length_bytes": 12, "next_offset": 14},
    {"text": "\ud800", "length_bytes": 2, "next_offset": 4},
], ids=["short-declaration", "long-declaration", "overlap", "gap", "missing-bom",
        "unaligned", "premature-eof", "request-overrun", "unpaired-surrogate"])
def test_utf16_ranges_refuse_inconsistent_lengths_and_cursors(overrides):
    fields = {"encoding": "utf-16-le", "text": "가나다라", "length_bytes": 8,
              "offset": 2, "next_offset": 10}
    fields.update(overrides)
    assert _refused(_answer(**fields), offset=fields["offset"]) == "pc_chunk_output_invalid"


@pytest.mark.parametrize("encoding", ["cp949", "utf-16", ["utf-16-le"]])
def test_unknown_chunk_encodings_are_refused(encoding):
    assert _refused(_answer(encoding=encoding)) == "pc_chunk_output_invalid"


def test_document_character_chunk_counts_surrogate_pairs_as_two_units():
    answer = json.dumps({
        "ok": True, "unit": "chars", "size_bytes": 400, "text_chars": 40,
        "offset": 0, "next_offset": 4, "eof": False, "text": "a\U0001f600b",
    })
    result = _project(answer)
    assert result["next_offset"] == 4 and result["text"] == "a\U0001f600b"


def test_member_source_bound_stops_at_the_grade_table_and_admin_has_none():
    member = pc_read_chunk_command(
        root="E:/approved", relative="big.pdf", offset=0, length=65536,
        source_max_bytes=MEMBER_LIMITS.read_max_bytes,
    )
    admin = pc_read_chunk_command(
        root="E:/approved", relative="big.pdf", offset=0, length=65536,
        source_max_bytes=ADMIN_LIMITS.read_max_bytes,
    )
    assert MEMBER_LIMITS.read_max_bytes == 20_000_000
    assert "if($size -gt [int64]20000000){" in member
    assert "source_limit_exceeded" in member
    assert ADMIN_LIMITS.read_max_bytes is None
    assert "source_limit_exceeded" not in admin


def test_reviewed_seek_address_guard_is_not_a_grade_value():
    # 17a: 1 << 40 은 관리자에게도 남는 signed seek 방어선이지 등급 상한이 아니다.
    assert PC_READ_OFFSET_MAX == 1 << 40
    assert ADMIN_LIMITS.read_max_bytes is None
