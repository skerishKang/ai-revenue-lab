"""#9124-10: 저장 바이트는 원본 그대로, 표시 단계에서만 인코딩을 판별한다."""
from __future__ import annotations

import pytest

from padiem_ai_core.output_store import OutputStore, decode_output_bytes

CP949_TEXT = "봄 공연 직캠\r\n끝 줄\r\n"
UTF16_TEXT = "봄 공연 직캠\n끝 줄\n"


def _store(tmp_path, raw: bytes) -> tuple[OutputStore, str]:
    store = OutputStore(tmp_path)
    handle = store.store(raw, owner="alice", source="command")["handle"]
    return store, handle


def _pages(store: OutputStore, handle: str, length: int = 65_536) -> str:
    parts = []
    offset = 0
    size = store.read_bytes(handle, owner="alice", offset=0, length=1 << 30)
    while offset < len(size):
        page = store.read_page(handle, owner="alice", offset=offset, length=length)
        assert page["next_offset"] > offset
        parts.append(page["content"])
        offset = page["next_offset"]
        if page["eof"]:
            break
    return "".join(parts)


def test_cp949_stdout_reads_back_as_display_text(tmp_path):
    raw = CP949_TEXT.encode("cp949")
    store, handle = _store(tmp_path, raw)
    assert _pages(store, handle) == CP949_TEXT
    assert store.read(handle, owner="alice", offset=0, length=len(raw)) == CP949_TEXT
    # 저장된 바이트는 원본 그대로다.
    assert store.read_bytes(handle, owner="alice", offset=0, length=len(raw)) == raw


def test_utf16le_with_bom_reads_back_as_display_text(tmp_path):
    raw = UTF16_TEXT.encode("utf-16")
    store, handle = _store(tmp_path, raw)
    assert _pages(store, handle) == UTF16_TEXT
    assert store.read_bytes(handle, owner="alice", offset=0, length=len(raw)) == raw


def test_utf16le_without_bom_reads_back_as_display_text(tmp_path):
    raw = UTF16_TEXT.encode("utf-16-le")
    store, handle = _store(tmp_path, raw)
    assert _pages(store, handle) == UTF16_TEXT


def test_utf16be_with_bom_reads_back_as_display_text(tmp_path):
    raw = UTF16_TEXT.encode("utf-16-be")
    raw = b"\xfe\xff" + raw
    store, handle = _store(tmp_path, raw)
    assert _pages(store, handle) == UTF16_TEXT


def test_mixed_encoding_lines_read_back_line_by_line(tmp_path):
    raw = (
        CP949_TEXT.encode("cp949")
        + "두 번째 줄은 UTF-8\n".encode("utf-8")
        + "세 번째 줄은 UTF-16\n".encode("utf-16")
    )
    store, handle = _store(tmp_path, raw)
    expected = CP949_TEXT + "두 번째 줄은 UTF-8\n세 번째 줄은 UTF-16\n"
    assert _pages(store, handle) == expected
    assert store.read_bytes(handle, owner="alice", offset=0, length=len(raw)) == raw


CLIXML_DOC = (
    "#< CLIXML\r\n"
    '<Objs Version="1.1.0.1" xmlns="http://schemas.microsoft.com/powershell/2004/04">'
    '<S S="Error">실패한 명령입니다</S></Objs>'
).encode("utf-8")


def test_clixml_stderr_is_rendered_for_display_and_kept_in_storage(tmp_path):
    raw = "실행 전 안내\r\n".encode("cp949") + CLIXML_DOC + "\r\n실행 후 안내\r\n".encode("cp949")
    store, handle = _store(tmp_path, raw)
    shown = _pages(store, handle)
    assert "실패한 명령입니다" in shown
    assert "실행 전 안내" in shown and "실행 후 안내" in shown
    assert "#< CLIXML" not in shown
    assert "<Objs" not in shown
    # 원본 바이트는 그대로 보존된다.
    assert store.read_bytes(handle, owner="alice", offset=0, length=len(raw)) == raw


def test_interleaved_stdout_stderr_order_is_preserved(tmp_path):
    raw = (
        "봄 stdout\n".encode("cp949")
        + "봄 stderr\n".encode("cp949")
        + "둘째 stdout\n".encode("utf-8")
    )
    store, handle = _store(tmp_path, raw)
    assert _pages(store, handle) == "봄 stdout\n봄 stderr\n둘째 stdout\n"
    # 짧은 페이지로 나눠 읽어도 순서와 내용이 같다.
    assert _pages(store, handle, length=7) == "봄 stdout\n봄 stderr\n둘째 stdout\n"


def test_search_hit_line_is_decoded_for_display(tmp_path):
    raw = "봄 ABC 직캠\n다른 줄\n".encode("cp949")
    store, handle = _store(tmp_path, raw)
    hits = store.search(handle, owner="alice", pattern="ABC", max_hits=5)
    assert hits == [{"offset": 3, "line": "봄 ABC 직캠"}]


def test_preview_head_tail_are_decoded_for_display(tmp_path):
    store = OutputStore(tmp_path, preview_chars=10)
    raw = ("가" * 30 + "\n").encode("cp949")
    result = store.store(raw, owner="alice", source="command")
    assert result["truncated"] is True
    assert "�" not in result["head"] + result["tail"]
    assert result["head"].startswith("가")


@pytest.mark.parametrize(
    "raw,expected",
    [
        (b"\xef\xbb\xbf" + "봄\n".encode("utf-8"), "봄\n"),
        ("봄 공연\n".encode("cp949"), "봄 공연\n"),
        ("봄 공연\n".encode("utf-16"), "봄 공연\n"),
        ("봄 공연\n".encode("utf-16-le"), "봄 공연\n"),
        ("봄 공연\n".encode("utf-8"), "봄 공연\n"),
    ],
)
def test_decode_output_bytes_detects_bom_utf16_and_cp949(raw, expected):
    assert decode_output_bytes(raw) == expected
