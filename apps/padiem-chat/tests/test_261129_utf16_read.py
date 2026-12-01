"""#30: UTF-16 text logs are text, and a byte range still lands on whole letters.

Windows PowerShell 5.1 writes ``>``/``Out-File`` output as UTF-16LE, so a log
with ``FF FE`` at its head used to be refused as binary. The range script now
reads the BOM, decodes with that encoding and answers UTF-8 text with byte
offsets:

* a range starts on an even byte and stops on a code unit, so a letter is never
  split in half;
* a trailing high surrogate (the first half of an emoji) is left for the next
  range;
* a file without a BOM keeps the unchanged UTF-8 rule, and a real binary is
  still refused.

The builder is checked on every platform; the executed script needs the PC's
PowerShell and skips elsewhere.
"""
from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from app.claw_pc_read_command import pc_read_chunk_command

POWERSHELL = shutil.which("powershell") or shutil.which("powershell.exe")

KOREAN = "빌드 로그\n두 번째 줄\n셋째 줄 😀 끝\n"


def _command(tmp_path, name: str, *, offset: int, length: int) -> str:
    return pc_read_chunk_command(
        root=str(tmp_path).replace("\\", "/"), relative=name,
        offset=offset, length=length,
    )


def _run(script: str, tmp_path) -> dict:
    target = tmp_path / "read.ps1"
    # The BOM on the script itself is #17's rule: PowerShell 5.1 needs it to
    # read a non-ASCII script as UTF-8.
    target.write_text(script, encoding="utf-8-sig")
    run = subprocess.run(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(target)],
        capture_output=True,
    )
    assert run.returncode == 0, run.stderr.decode("utf-8", "replace")[:400]
    return json.loads(run.stdout.decode("utf-8"))


def test_the_script_names_the_three_text_boms():
    script = pc_read_chunk_command(
        root="C:/work", relative="build.log", offset=0, length=100,
    )
    # EF BB BF, FF FE and FE FF are recognised before any decoding happens.
    assert "-eq 239" in script and "-eq 187" in script and "-eq 191" in script
    assert "-eq 255" in script and "-eq 254" in script
    assert "[Text.Encoding]::Unicode" in script
    assert "[Text.Encoding]::BigEndianUnicode" in script
    assert "utf16_offset_unaligned" in script
    assert "[char]::IsHighSurrogate" in script
    # The BOM-less binary refusal did not move.
    assert "binary_text_rejected" in script


@pytest.mark.skipif(not POWERSHELL, reason="the range script runs on the PC's PowerShell")
def test_a_utf16le_bom_file_reads_as_text_in_whole_letters(tmp_path):
    data = b"\xff\xfe" + KOREAN.encode("utf-16-le")
    (tmp_path / "build.log").write_bytes(data)
    seen, offset, answer = [], 0, None
    for _ in range(200):
        answer = _run(_command(tmp_path, "build.log", offset=offset, length=9), tmp_path)
        assert answer["ok"] is True, answer
        assert answer["encoding"] == "utf-16-le"
        seen.append(answer["text"])
        offset = answer["next_offset"]
        if answer["eof"]:
            break
    assert "".join(seen) == KOREAN
    assert offset == len(data)
    # No range ever ended inside a code unit or a surrogate pair.
    for part in seen:
        assert len(part.encode("utf-16-le")) % 2 == 0


@pytest.mark.skipif(not POWERSHELL, reason="the range script runs on the PC's PowerShell")
def test_a_utf16be_bom_file_reads_as_text(tmp_path):
    data = b"\xfe\xff" + KOREAN.encode("utf-16-be")
    (tmp_path / "log.txt").write_bytes(data)
    first = _run(_command(tmp_path, "log.txt", offset=0, length=64), tmp_path)
    assert first["ok"] is True and first["encoding"] == "utf-16-be"
    assert first["text"] == KOREAN[:len(first["text"])]
    rest = first["text"]
    while not first["eof"]:
        cursor = first["next_offset"]
        first = _run(_command(tmp_path, "log.txt", offset=cursor, length=64), tmp_path)
        assert first["ok"] is True and cursor < first["next_offset"] <= len(data)
        rest += first["text"]
    assert first["next_offset"] == len(data)
    assert rest == KOREAN


@pytest.mark.skipif(not POWERSHELL, reason="the range script runs on the PC's PowerShell")
def test_a_utf8_bom_is_a_signature_not_the_first_character(tmp_path):
    data = b"\xef\xbb\xbf" + "가나다\n".encode("utf-8")
    (tmp_path / "utf8.txt").write_bytes(data)
    first = _run(_command(tmp_path, "utf8.txt", offset=0, length=9), tmp_path)
    assert first["ok"] is True
    assert not first["text"].startswith("\ufeff")
    assert "가" in first["text"]
    # The three signature bytes are consumed, so the next range continues on
    # a character boundary.
    assert first["next_offset"] == 9
    next_page = _run(_command(tmp_path, "utf8.txt", offset=first["next_offset"], length=9), tmp_path)
    assert first["text"] + next_page["text"] == data.decode("utf-8-sig")
    assert next_page["next_offset"] == len(data) and next_page["eof"] is True


@pytest.mark.skipif(not POWERSHELL, reason="the range script runs on the PC's PowerShell")
def test_an_odd_offset_on_utf16_is_a_clear_error(tmp_path):
    (tmp_path / "log.txt").write_bytes(b"\xff\xfe" + KOREAN.encode("utf-16-le"))
    answer = _run(_command(tmp_path, "log.txt", offset=1, length=40), tmp_path)
    assert answer["ok"] is False
    assert answer["error"] == "utf16_offset_unaligned"
    assert "UTF-16" in answer["message"]


@pytest.mark.skipif(not POWERSHELL, reason="the range script runs on the PC's PowerShell")
def test_a_bomless_binary_is_still_refused(tmp_path):
    (tmp_path / "blob.bin").write_bytes(b"\x00\x01\x02\x03\x00\xff" * 4)
    answer = _run(_command(tmp_path, "blob.bin", offset=0, length=64), tmp_path)
    assert answer["ok"] is False
    assert answer["error"] == "binary_text_rejected"

