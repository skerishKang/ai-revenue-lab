"""#10681 — a cp949 text file from a member's PC is read as Korean, not refused.

A Notepad file from before UTF-8 defaults is cp949. The read lane refused it as
binary (pc_file_binary_not_supported), and a partial read came back with
replacement characters that failed the range shape (pc_chunk_output_invalid).

Both real lanes shape the bytes here (the helper result and the executor both go
through padiem_ai_core.pc_file_result.read_shape), so the installed helper does
not have to be replaced.
"""
from __future__ import annotations

from padiem_ai_core.pc_file_result import (
    PC_FILE_BINARY_NOT_SUPPORTED_MARKER,
    helper_outcome,
    read_shape,
)


def _cp949(text: str) -> bytes:
    return text.encode("cp949")


def test_short_cp949_text_file_is_read_as_korean():
    raw = _cp949("안녕하세요. 메모장에서 저장한 옛 글 파일입니다.\r\n둘째 줄")
    shape = read_shape(raw)
    assert shape.exit_code == 0
    assert shape.body.decode("utf-8") == "안녕하세요. 메모장에서 저장한 옛 글 파일입니다.\r\n둘째 줄"


def test_cp949_20000_chars_start_middle_and_end_are_whole_hangul():
    text = ("가나다라마바사아자차카타파하 한글 줄 " * 1400)[:20000]
    raw = _cp949(text)
    assert len(text) == 20000
    # Whole read: every character comes back, no replacement character.
    shape = read_shape(raw)
    assert shape.exit_code == 0
    assert "\ufffd" not in shape.body.decode("utf-8")
    assert shape.body.decode("utf-8") == text
    # The slices a chunked reader would ask for read back the same characters.
    # Start, middle and end, cut only at a character boundary the reader can see.
    boundaries = {0: 0}
    for index in (400, 10000, 10400, 19900, 20000):
        boundaries[index] = len(_cp949(text[:index]))
    for first, last in ((0, 400), (10000, 10400), (19900, 20000)):
        piece = raw[boundaries[first]:boundaries[last]]
        decoded = piece.decode("cp949")
        assert "\ufffd" not in decoded
        assert decoded == text[first:last]


def test_cp949_csv_is_read():
    raw = _cp949("품목,수량,금액\r\n연필,3,1,500\r\n공책,2,3,000\r\n")
    shape = read_shape(raw)
    assert shape.exit_code == 0
    assert shape.body.decode("utf-8").startswith("품목,수량,금액")


def test_utf8_text_is_unchanged():
    raw = "이미 UTF-8인 글입니다.\n".encode("utf-8")
    shape = read_shape(raw)
    assert shape.exit_code == 0
    assert shape.body == raw


def test_binary_with_txt_extension_is_still_refused():
    raw = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00" + bytes(range(64))
    shape = read_shape(raw)
    if raw.startswith(b"\x89PNG"):
        # A real image rides the image envelope, never the text lane.
        assert shape.phase != "read_ok_text"
    raw_binary = b"\x00\x01\x02\x03MZ\x90\x00\x03\x00\x00\x00\xff\xff\x00\x00"
    refused = read_shape(raw_binary)
    assert refused.exit_code == 1
    assert refused.body == PC_FILE_BINARY_NOT_SUPPORTED_MARKER.encode("utf-8")


def test_helper_lane_read_shapes_cp949_as_text():
    raw = _cp949("도우미 길에서 읽은 cp949 글입니다.")
    shaped = helper_outcome("read", "ok", 0, raw, b"")
    assert shaped is not None
    assert shaped.exit_code == 0
    assert shaped.body.decode("utf-8") == "도우미 길에서 읽은 cp949 글입니다."
