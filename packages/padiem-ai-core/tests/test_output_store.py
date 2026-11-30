import os
import time

import pytest

import padiem_ai_core.output_store as output_store
from padiem_ai_core.output_store import OutputStore


def test_store_retains_full_output_and_returns_hermes_preview(tmp_path):
    store = OutputStore(tmp_path, preview_chars=10)
    result = store.store("0123456789abcdef", owner="alice", source="command")
    assert result == {"handle": result["handle"], "size": 16, "head": "0123",
                      "tail": "abcdef", "truncated": True}
    assert store.read(result["handle"], owner="alice", offset=0, length=100) == "0123456789abcdef"
    short = store.store("짧음", owner="alice", source="command")
    assert (short["size"], short["head"], short["tail"], short["truncated"]) == (6, "짧음", "", False)


def test_read_byte_ranges_at_utf8_boundaries(tmp_path):
    store = OutputStore(tmp_path)
    handle = store.store("A한글B", owner="alice", source="command")["handle"]
    assert store.read(handle, owner="alice", offset=0, length=8) == "A한글B"
    assert store.read(handle, owner="alice", offset=2, length=5) == "글"
    assert store.read(handle, owner="alice", offset=1, length=2) == ""
    assert store.read(handle, owner="alice", offset=4, length=3) == "글"


@pytest.mark.parametrize("length", [1, 2, 3, 4, 5, 6])
def test_cursor_pages_reassemble_utf8_without_skipping_or_repeating_bytes(tmp_path, length):
    store = OutputStore(tmp_path)
    original = "A한글🙂Z한"
    raw = original.encode("utf-8")
    handle = store.store(raw, owner="alice", source="command")["handle"]
    offset = 0
    restored = []
    for unused in raw:
        page = store.read_page(handle, owner="alice", offset=offset, length=length)
        assert page == store.read_page(handle, owner="alice", offset=offset, length=length)
        assert page["offset"] == offset < page["next_offset"]
        assert page["next_offset"] == offset + page["bytes_returned"]
        assert page["committed_bytes"] == len(raw)
        assert page["content"].encode("utf-8") == raw[offset:page["next_offset"]]
        assert page["eof"] is (page["next_offset"] == len(raw))
        restored.append(page["content"])
        offset = page["next_offset"]
        if page["eof"]:
            break
    assert "".join(restored) == original


def test_cursor_recovers_unaligned_and_past_end_positions(tmp_path):
    store = OutputStore(tmp_path)
    handle = store.store("A한🙂Z", owner="alice", source="command")["handle"]
    assert store.read_page(handle, owner="alice", offset=2, length=1) == {
        "content": "🙂", "offset": 4, "bytes_returned": 4, "next_offset": 8,
        "committed_bytes": 9, "eof": False,
    }
    assert store.read_page(handle, owner="alice", offset=10**40, length=90_000) == {
        "content": "", "offset": 9, "bytes_returned": 0, "next_offset": 9,
        "committed_bytes": 9, "eof": True,
    }


def test_cursor_counts_source_bytes_for_replacement_text(tmp_path):
    store = OutputStore(tmp_path)
    handle = store.store(b"\x80X\xf0\x9f", owner="alice", source="command")["handle"]
    first = store.read_page(handle, owner="alice", offset=0, length=1)
    assert first["content"] == "�" and first["bytes_returned"] == first["next_offset"] == 1
    last = store.read_page(handle, owner="alice", offset=2, length=2)
    assert last["content"] == "�" and last["bytes_returned"] == 2
    assert last["next_offset"] == 4 and last["eof"] is True


def test_search_reports_byte_offsets_and_limits(tmp_path):
    store = OutputStore(tmp_path)
    handle = store.store("한글 찾기\n찾기 또 찾기\n", owner="alice", source="command")["handle"]
    assert store.search(handle, owner="alice", pattern="찾기", max_hits=2) == [
        {"offset": 7, "line": "한글 찾기"},
        {"offset": 14, "line": "찾기 또 찾기"},
    ]
    assert store.search(handle, owner="alice", pattern="없음", max_hits=1) == []
    assert store.search(handle, owner="alice", pattern="찾기", max_hits=0) == []


def test_wrong_owner_cannot_read_or_search(tmp_path):
    store = OutputStore(tmp_path)
    handle = store.store("secret", owner="alice", source="command")["handle"]
    with pytest.raises(FileNotFoundError):
        store.read(handle, owner="bob", offset=0, length=10)
    with pytest.raises(FileNotFoundError):
        store.search(handle, owner="bob", pattern="secret", max_hits=1)


def test_expired_output_is_removed_on_next_operation(tmp_path):
    now = time.time()
    store = OutputStore(tmp_path, retention_seconds=60, clock=lambda: now)
    old = store.store("old", owner="alice", source="command")["handle"]
    old_path = store._path(old, "alice")
    os.utime(old_path, (now - 61, now - 61))
    fresh = store.store("new", owner="alice", source="command")["handle"]
    assert not old_path.exists()
    assert not old_path.with_suffix(".json").exists()
    assert store.read(fresh, owner="alice", offset=0, length=10) == "new"


def test_module_interface_uses_configured_directory(monkeypatch, tmp_path):
    monkeypatch.setenv("PADIEM_OUTPUT_STORE_DIR", str(tmp_path))
    result = output_store.store(b"test", owner="alice", source="command")
    assert output_store.read(result["handle"], owner="alice", offset=0, length=4) == "test"
    assert output_store.search(result["handle"], owner="alice", pattern="test", max_hits=1)[0]["offset"] == 0
