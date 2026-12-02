"""#9124 item 11 part 2: page frames and whole-character cuts for a running detached job."""

from __future__ import annotations

import base64

import pytest

from padiem_ai_core.pc_detached_page import (
    PAGE_MAX_BYTES,
    PART_PREFIX,
    DetachedPageError,
    page_text,
    parse_detached_output_page,
    utf8_window,
    valid_page_request,
)


def _frame(offset: int, committed: int, data: bytes) -> bytes:
    return PART_PREFIX + str(offset).encode() + b":" + str(committed).encode() + b":" + base64.b64encode(data)


def test_parse_returns_page_bytes_and_committed_count():
    assert parse_detached_output_page(_frame(2, 5, b"abc"), 2) == (b"abc", 5)


def test_parse_refuses_a_frame_at_another_offset():
    with pytest.raises(DetachedPageError):
        parse_detached_output_page(_frame(2, 5, b"abc"), 1)


def test_parse_refuses_fewer_committed_bytes_than_the_page_carries():
    with pytest.raises(DetachedPageError):
        parse_detached_output_page(_frame(2, 4, b"abc"), 2)


@pytest.mark.parametrize("raw", [
    PART_PREFIX + b"2:5:YQ==" .replace(b"2:5", b"+2:5"),
    PART_PREFIX + b" 2:5:YQ==",
    PART_PREFIX + b"2:05:YQ==",
    PART_PREFIX + b"2:5:???",
    PART_PREFIX + b"2:5",
    b"PADIEM_DETACHED_PART_GAP",
    b"nothing here",
])
def test_parse_refuses_malformed_frames(raw):
    with pytest.raises(DetachedPageError):
        parse_detached_output_page(raw, 2)


def test_parse_refuses_a_page_larger_than_the_transport_limit():
    data = b"a" * (PAGE_MAX_BYTES + 1)
    with pytest.raises(DetachedPageError):
        parse_detached_output_page(_frame(0, len(data), data), 0)


def test_page_requests_are_bounded_non_negative_integers():
    assert valid_page_request(0, 1)
    assert valid_page_request(10, PAGE_MAX_BYTES)
    for offset, length in ((-1, 1), (0, 0), (0, PAGE_MAX_BYTES + 1), (True, 1), (0, True), ("0", 1)):
        assert not valid_page_request(offset, length)


def test_whole_characters_pass_through_unchanged():
    assert page_text("한글 abc".encode(), 0) == ("한글 abc", 0, len("한글 abc".encode()))


def test_a_character_cut_at_the_end_waits_for_the_next_page():
    raw = "한글".encode()  # 6 bytes, cut after the first 4
    text, first, nxt = page_text(raw[:4], 0)
    assert (text, first, nxt) == ("한", 0, 3)


def test_a_page_that_starts_inside_a_character_skips_its_tail():
    raw = "한글".encode()
    text, first, nxt = page_text(raw[1:], 1)  # the caller asked from byte 1
    assert (text, first, nxt) == ("글", 3, 6)


def test_every_split_reassembles_the_same_text():
    text = "가나🙂다 abc\n라마"
    raw = text.encode("utf-8")
    for length in range(1, 9):
        pieces, offset = [], 0
        while offset < len(raw):
            page, first, nxt = page_text(raw[offset:offset + length], offset)
            assert first >= offset and nxt >= first
            pieces.append(page)
            if nxt == offset:
                # Not enough bytes for one whole character yet: the next page is longer.
                assert length < 4
                offset += 0
                length = length + 1
                continue
            offset = nxt
        assert "".join(pieces) == text, length


def test_invalid_utf8_is_refused_not_replaced():
    with pytest.raises(DetachedPageError):
        page_text(b"\xff\xfeabc", 0)


def test_utf8_window_only_drops_continuations_at_the_front_and_an_unfinished_lead_at_the_back():
    assert utf8_window(b"") == (0, 0)
    assert utf8_window("ab".encode()) == (0, 2)
    assert utf8_window("가".encode()[1:]) == (2, 2)
    assert utf8_window("가".encode()[:2]) == (0, 0)
