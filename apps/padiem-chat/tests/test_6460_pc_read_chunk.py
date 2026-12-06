"""#6460-4: the one range-read script and the Chat-side range contract.

The builder is checked here on every platform. The executed script needs
PowerShell, so those cases run on Windows and skip elsewhere.
"""
from __future__ import annotations

import asyncio
import base64
import json
import shutil
import subprocess
import tempfile
from codecs import BOM_UTF16_BE, BOM_UTF16_LE
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from padiem_ai_core.pc_chunk_result import pc_chunk_projection

from app import oracle_mesh_read_return_routes as routes
from app.claw_pc_read_command import (
    PC_READ_CHUNK_MAX_BYTES,
    PC_READ_OFFICE_MEDIA,
    is_office_name,
    office_media_type,
    pc_read_chunk_command,
    pc_read_length,
    pc_read_offset,
)

POWERSHELL = shutil.which("powershell") or shutil.which("powershell.exe")
ROOT = "C:/Users/limone/Documents/견적"


def test_offsets_and_lengths_are_bounded():
    assert pc_read_offset(0) == 0
    assert pc_read_offset(1 << 30) == 1 << 30
    for bad in (-1, 1.5, True, "0", None, (1 << 40) + 1):
        assert pc_read_offset(bad) is None, bad
    assert pc_read_length(1) == 1
    assert pc_read_length(PC_READ_CHUNK_MAX_BYTES) == PC_READ_CHUNK_MAX_BYTES
    for bad in (0, PC_READ_CHUNK_MAX_BYTES + 1, -5, True, "5", None):
        assert pc_read_length(bad) is None, bad


def test_office_names_are_the_four_existing_formats():
    assert is_office_name("보고서.DOCX")
    assert office_media_type("보고서.docx") == PC_READ_OFFICE_MEDIA[".docx"]
    assert office_media_type("a.xlsx") == PC_READ_OFFICE_MEDIA[".xlsx"]
    assert office_media_type("a.pdf") == PC_READ_OFFICE_MEDIA[".pdf"]
    assert office_media_type("a.hwpx") == PC_READ_OFFICE_MEDIA[".hwpx"]
    assert not is_office_name("notes.txt")
    assert office_media_type("notes.txt") is None


def test_a_text_range_is_a_bounded_utf8_read():
    script = pc_read_chunk_command(
        root=ROOT, relative="큰 문서.txt", offset=1024, length=65536,
    )
    assert "\r" not in script
    assert "$offset=[int64]1024" in script and "$length=[int64]65536" in script
    assert "[IO.File]::OpenRead($path)" in script
    assert "[void]$fs.Seek($offset,[IO.SeekOrigin]::Begin)" in script
    # The cut walks whole UTF-8 sequences; a range never ends inside one.
    assert "($b -band 0xE0) -eq 0xC0" in script
    assert "($buf[$start] -band 0xC0) -eq 0x80" in script
    assert "unit='bytes'" in script
    assert "next_offset=$next" in script and "eof=$eof" in script
    assert "binary_text_rejected" in script


def test_a_document_range_uses_the_existing_parser_and_slices_text():
    script = pc_read_chunk_command(
        root=ROOT, relative="보고서.docx", offset=0, length=500,
        parser_ready=True,
    )
    assert "Get-Command python" not in script
    assert "kagent.pc_document_binary_wire" not in script
    assert "Invoke-PadiemDocumentParser" in script
    assert "padiem-document-parser.exe" in script
    assert "Get-FileHash -LiteralPath $parserPath" in script
    assert "PADIEM-PC-DOC/2" in script
    assert "$inputFile.CopyTo($stream,65536)" in script
    assert "mode='extract'" in script and "size_bytes=$size" in script
    assert "offset=$offset" in script and "length=$length" in script
    assert "[IO.File]::ReadAllBytes($path)" not in script
    assert "ToBase64String" not in script
    assert "source_limit_exceeded" in script
    # Every document format names its real media type; no new parser exists.
    for name, media in (
        ("a.docx", PC_READ_OFFICE_MEDIA[".docx"]),
        ("a.xlsx", PC_READ_OFFICE_MEDIA[".xlsx"]),
        ("a.pdf", PC_READ_OFFICE_MEDIA[".pdf"]),
        ("a.hwpx", PC_READ_OFFICE_MEDIA[".hwpx"]),
    ):
        built = pc_read_chunk_command(root=ROOT, relative=name, offset=0, length=10,
                                      parser_ready=True)
        assert media in built


def test_paths_are_utf8_base64_so_powershell_never_reads_them_as_ansi():
    root = "C:/Users/O'Brien/Documents"
    relative = "it's.txt"
    script = pc_read_chunk_command(root=root, relative=relative, offset=0, length=10)

    def expression(value):
        encoded = base64.b64encode(value.encode("utf-8")).decode("ascii")
        return "[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('" + encoded + "'))"

    assert "$path=" + expression(root + "/" + relative) in script
    assert "$guardRoot=" + expression(root.replace("/", "\\") + "\\") in script
    assert "$relative=" + expression(relative) in script
    assert "O'Brien" not in script and "it's.txt" not in script


def test_bad_shapes_are_refused_before_a_command_exists():
    with pytest.raises(ValueError):
        pc_read_chunk_command(root=ROOT, relative="", offset=0, length=10)
    with pytest.raises(ValueError):
        pc_read_chunk_command(root=ROOT, relative="a.txt", offset=-1, length=10)
    with pytest.raises(ValueError):
        pc_read_chunk_command(root=ROOT, relative="a.txt", offset=0, length=0)
    with pytest.raises(ValueError):
        pc_read_chunk_command(
            root=ROOT, relative="a.txt", offset=0, length=PC_READ_CHUNK_MAX_BYTES + 1,
        )
    with pytest.raises(ValueError):
        pc_read_chunk_command(root="", relative="a.txt", offset=0, length=10)


def test_range_reads_require_the_range_operation():
    assert "read_chunk" in routes._PC_FILES_OPS
    assert routes._pc_files_claim_op("read_chunk", None) == "read_chunk"
    assert routes._pc_files_claim_op("read_chunk", "content") == "read_chunk"


def _run(script: str, tmp_path: Path, *, timeout: float | None = None) -> dict:
    target = tmp_path / "read.ps1"
    target.write_text(script, encoding="utf-8-sig")
    run = subprocess.run(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(target)],
        capture_output=True,
        timeout=timeout,
    )
    assert run.returncode == 0, run.stderr.decode("utf-8", "replace")[:400]
    return json.loads(run.stdout.decode("utf-8"))


@pytest.mark.skipif(not POWERSHELL, reason="the range script runs on the PC's PowerShell")
@pytest.mark.parametrize("folder_name,file_name", [
    ("english", "sample.txt"),
    ("english", "한글문서.txt"),
    ("한글폴더", "sample.txt"),
], ids=["english", "korean-file", "korean-folder"])
@pytest.mark.parametrize("options,unit,expected,eof", [
    ({"start_line": 1, "line_count": 2}, "lines", "첫줄\nsecond line", False),
    ({"offset": 0, "length": 1024}, "bytes", "첫줄\nsecond line\n셋째줄\n", True),
], ids=["line-range", "byte-range"])
def test_english_and_korean_paths_read_ranges_on_windows_powershell(
    tmp_path, folder_name, file_name, options, unit, expected, eof,
):
    folder = tmp_path / folder_name
    folder.mkdir()
    content = "첫줄\nsecond line\n셋째줄\n"
    (folder / file_name).write_bytes(content.encode("utf-8"))
    script = pc_read_chunk_command(root=folder.as_posix(), relative=file_name, **options)
    assert folder.as_posix() not in script and file_name not in script
    assert "FromBase64String" in script
    result = _run(script, tmp_path)
    assert result["ok"] is True, result
    assert result["unit"] == unit and result["text"] == expected and result["eof"] is eof


@pytest.mark.skipif(not POWERSHELL, reason="the range script runs on the PC's PowerShell")
@pytest.mark.parametrize("data, offset, length, expected, next_offset", [
    (b"abcdEFG", 1, 2, "bc", 3),
    ("a\U0001f499end".encode("utf-8"), 0, 2, "a\U0001f499", 5),
], ids=["ascii", "utf8-crosses-end"])
def test_byte_lookahead_only_finishes_a_character_in_the_requested_range(
    tmp_path, data, offset, length, expected, next_offset,
):
    (tmp_path / "sample.txt").write_bytes(data)
    result = _run(pc_read_chunk_command(root=tmp_path.as_posix(), relative="sample.txt",
                                        offset=offset, length=length), tmp_path)
    assert result["ok"] is True and result["text"] == expected
    assert result["next_offset"] == next_offset and result["eof"] is False


@pytest.mark.skipif(not POWERSHELL, reason="writes and reads an actual Windows PowerShell file")
@pytest.mark.parametrize("encoding,ps_encoding,bom", [
    ("utf-16-le", "Unicode", BOM_UTF16_LE),
    ("utf-16-be", "BigEndianUnicode", BOM_UTF16_BE),
])
def test_utf16_powershell_file_reads_to_eof_without_splitting_a_pair(
    tmp_path, encoding, ps_encoding, bom,
):
    prefix = "가나다라마바사"
    text = prefix + "\U0001f600" + "아자차카타파하\r\n끝"
    encoded = base64.b64encode(text.encode("utf-8")).decode("ascii")
    _run(
        "$ErrorActionPreference='Stop'\n"
        f"$text=[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{encoded}'))\n"
        "$text | Out-File -LiteralPath (Join-Path $PSScriptRoot 'sample.txt') "
        f"-Encoding {ps_encoding} -NoNewline\n"
        "'{}'",
        tmp_path, timeout=30,
    )
    content = (tmp_path / "sample.txt").read_bytes()
    assert content == bom + text.encode(encoding)
    length = len((prefix + "\U0001f600").encode(encoding)) - len(bom)
    assert length == 16  # The first requested range ends after the high surrogate.
    offset = 0
    chunks = []
    for _ in content:
        raw = _run(pc_read_chunk_command(root=tmp_path.as_posix(), relative="sample.txt",
                                         offset=offset, length=length), tmp_path, timeout=30)
        projected = pc_chunk_projection(json.dumps(raw), offset=offset, length=length)
        assert raw["length_bytes"] == len(projected["text"].encode(encoding))
        assert projected["encoding"] == encoding
        assert projected["next_offset"] > offset
        chunks.append(projected["text"])
        offset = projected["next_offset"]
        if projected["eof"]:
            break
    assert offset == len(content)
    assert chunks[0] == prefix
    assert chunks[1].startswith("\U0001f600")
    assert "".join(chunks) == text

    pair_start = len(bom) + len(prefix.encode(encoding))
    too_short = _run(pc_read_chunk_command(root=tmp_path.as_posix(), relative="sample.txt",
                                           offset=pair_start, length=len(bom)), tmp_path, timeout=30)
    assert too_short["ok"] is False and too_short["error"] == "no_complete_character"
    low_half = _run(pc_read_chunk_command(root=tmp_path.as_posix(), relative="sample.txt",
                                          offset=pair_start + len(bom), length=length),
                    tmp_path, timeout=30)
    assert low_half == {"ok": False, "error": "encoding_unsupported"}


@pytest.mark.skipif(not POWERSHELL, reason="the range script runs on the PC's PowerShell")
@pytest.mark.parametrize("data, offset", [
    pytest.param(b"", 0, id="empty"),
    pytest.param(b"seed", 4, id="utf8-at-end"),
    pytest.param(b"\xff\xfe" + "seed".encode("utf-16-le"), 10, id="utf16-at-end"),
    pytest.param(b"\xff\xfe", 0, id="utf16-signature-only"),
])
def test_empty_byte_ranges_return_verified_eof(tmp_path, data, offset):
    (tmp_path / "sample.txt").write_bytes(data)
    result = _run(pc_read_chunk_command(root=tmp_path.as_posix(), relative="sample.txt",
                                        offset=offset, length=12), tmp_path)
    assert result == {
        "ok": True, "unit": "bytes", "size_bytes": len(data), "offset": offset,
        "length_bytes": len(data) - offset, "next_offset": len(data), "eof": True, "text": "",
    }


def _utf8_sample(size: int) -> bytes:
    block = ("가나다라마바사 " * 512).encode("utf-8")
    return (block * (size // len(block) + 1))[:size]


@pytest.mark.skipif(not POWERSHELL, reason="the range script runs on the PC's PowerShell")
def test_a_small_file_reads_end_to_end_on_character_boundaries(tmp_path):
    data = ("가" * 20 + "abc" + "나" * 20).encode("utf-8")
    (tmp_path / "sample.txt").write_bytes(data)
    first = _run(pc_read_chunk_command(
        root=str(tmp_path).replace("\\", "/"), relative="sample.txt",
        offset=0, length=10,
    ), tmp_path)
    assert first["ok"] is True and first["unit"] == "bytes"
    assert first["size_bytes"] == len(data)
    # 10 bytes cannot hold a whole Korean character plus one more, so the
    # answer stops at the last complete character and says where it stopped.
    assert first["next_offset"] == len(first["text"].encode("utf-8"))
    assert first["next_offset"] <= 13
    assert first["eof"] is False
    rest = []
    offset = first["next_offset"]
    while not first["eof"] and len(rest) < 20:
        first = _run(pc_read_chunk_command(
            root=str(tmp_path).replace("\\", "/"), relative="sample.txt",
            offset=offset, length=7,
        ), tmp_path)
        rest.append(first["text"])
        offset = first["next_offset"]
    text = None
    assert offset == len(data)


@pytest.mark.skipif(not POWERSHELL, reason="the range script runs on the PC's PowerShell")
def test_a_hundred_megabyte_file_reads_head_middle_and_tail(tmp_path):
    path = tmp_path / "huge.txt"
    block = _utf8_sample(1024 * 1024)
    with path.open("wb") as handle:
        for _ in range(100):
            handle.write(block)
    size = path.stat().st_size
    assert size >= 100 * 1024 * 1024
    root = str(tmp_path).replace("\\", "/")

    head = _run(pc_read_chunk_command(
        root=root, relative="huge.txt", offset=0, length=65_536,
    ), tmp_path)
    assert head["ok"] is True and head["size_bytes"] == size
    assert head["offset"] == 0 and head["eof"] is False
    assert 65_536 <= head["next_offset"] <= 65_539
    assert len(head["text"].encode("utf-8")) == head["next_offset"]

    middle = _run(pc_read_chunk_command(
        root=root, relative="huge.txt", offset=size // 2, length=4096,
    ), tmp_path)
    assert middle["ok"] is True and middle["offset"] == size // 2
    # The requested offset can land inside a character; the answer starts at
    # the next whole character and never returns a broken one.
    assert middle["next_offset"] > size // 2
    assert isinstance(middle["text"], str)

    tail = _run(pc_read_chunk_command(
        root=root, relative="huge.txt", offset=size - 1000, length=4096,
    ), tmp_path)
    assert tail["ok"] is True and tail["eof"] is True
    assert tail["next_offset"] == size


def test_a_drive_only_root_walks_from_the_drive_root():
    # "C:"는 C 드라이브 루트가 아니라 그 드라이브의 현재 폴더다. 가드가 그 뜻으로
    # 조각을 이어 붙이면 엉뚱한 경로를 훑는다(11-05 09:22 SYSTEM은 System32였다).
    for root in ("C:", "C:/", "C:\\"):
        script = pc_read_chunk_command(root=root, relative="Windows/win.ini",
                                       offset=0, length=64)
        encoded = base64.b64encode(b"C:\\").decode("ascii")
        expected = "$guardRoot=[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('" + encoded + "'))"
        assert expected in script, root


@pytest.mark.skipif(POWERSHELL is None, reason="PowerShell 없음")
def test_a_plain_file_reads_from_each_drive_root(tmp_path):
    if Path("C:/Windows/win.ini").is_file():
        for root in ("C:", "C:/", "C:\\"):
            answer = _run(pc_read_chunk_command(
                root=root, relative="Windows/win.ini", offset=0, length=64), tmp_path)
            assert answer.get("ok") is True, (root, answer)

    drive = Path("D:/")
    if not drive.exists():
        return
    try:
        folder = Path(tempfile.mkdtemp(dir=str(drive)))
    except OSError:
        return
    try:
        (folder / "plain.txt").write_text("D 드라이브 평범한 파일", encoding="utf-8")
        answer = _run(pc_read_chunk_command(
            root="D:", relative=folder.name + "/plain.txt", offset=0, length=64), tmp_path)
        assert answer.get("ok") is True, answer
        assert answer.get("text") == "D 드라이브 평범한 파일"
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def _parser_ready_world(monkeypatch, *, parser_sha="b" * 64, age=5, helper_sha="a" * 64):
    from app import pc_helper_rollout as rollout
    from app import pc_helper_version_routes as versions
    from app.pc_document_parser_ready import paired_document_parser_ready

    now = datetime.now(timezone.utc)
    offer = {
        "version": "0.3.0-rc1", "sha256": "a" * 64,
        "parser_sha256": "b" * 64,
        "parser_download_url": "https://downloads.padiem.net/pc-helper/0.3.0-rc1/padiem-document-parser.exe",
        "release_manifest_sha256": "c" * 64,
        "release_manifest_url": "https://downloads.padiem.net/pc-helper/0.3.0-rc1/pc-helper-manifest.json",
    }
    manifest = {**offer, "download_url": "https://downloads.padiem.net/pc-helper/0.3.0-rc1/padiem-user-helper.exe"}

    async def selected(*args, **kwargs):
        return offer

    monkeypatch.setattr(versions, "helper_manifest", lambda state: manifest)
    async def document_offers(*args, **kwargs):
        return await selected(*args, **kwargs), None

    monkeypatch.setattr(rollout, "device_offer", selected)
    monkeypatch.setattr(rollout, "device_document_offers", document_offers)
    observed = {
        "task_present": True, "install_dir_present": True, "pipe_open": True,
        "interactive_session": True, "helper_build": helper_sha[:12],
        "helper_sha256": helper_sha, "helper_version": offer["version"],
        "helper_status_present": True, "parser_sha256": parser_sha,
        "release_manifest_sha256": offer["release_manifest_sha256"],
    }
    row = {
        "device_id": "node//parser-ready", "state": observed,
        "helper_sha256": helper_sha, "helper_version": offer["version"],
        "received_at": (now - timedelta(seconds=age)).isoformat(),
    }

    class Store:
        async def load_helper_ready(self, *, device_id, include_versions):
            assert device_id == "node//parser-ready" and include_versions is True
            return row

    return paired_document_parser_ready, SimpleNamespace(mesh_device_drive_store=Store()), now, row


def test_paired_parser_ready_requires_fresh_exact_helper_and_parser_digests(monkeypatch):
    ready, state, now, _row = _parser_ready_world(monkeypatch)
    assert asyncio.run(ready(state, device_id="node//parser-ready", now=now)) is True


@pytest.mark.parametrize("override", [
    {"parser_sha": "d" * 64},
    {"parser_sha": None},
    {"age": 181},
    {"helper_sha": "e" * 64},
])
def test_paired_parser_ready_falls_back_for_missing_stale_or_mismatched_reports(monkeypatch, override):
    ready, state, now, _row = _parser_ready_world(monkeypatch, **override)
    assert asyncio.run(ready(state, device_id="node//parser-ready", now=now)) is False


def test_paired_parser_ready_fails_closed_when_the_report_store_is_unavailable(monkeypatch):
    ready, state, now, _row = _parser_ready_world(monkeypatch)

    class Broken:
        async def load_helper_ready(self, **kwargs):
            raise RuntimeError("store unavailable")

    state.mesh_device_drive_store = Broken()
    assert asyncio.run(ready(state, device_id="node//parser-ready", now=now)) is False


def test_paired_parser_logs_mismatched_offer_fields_without_hashes(monkeypatch, caplog):
    ready, state, now, row = _parser_ready_world(monkeypatch, parser_sha="d" * 64)
    row["helper_version"] = row["state"]["helper_version"] = "0.3.0-rc2"
    with caplog.at_level("INFO", logger="app.pc_document_parser_ready"):
        assert asyncio.run(ready(state, device_id="node//parser-ready", now=now)) is False
    assert "row_helper_version" in caplog.text
    assert "observed_helper_version" in caplog.text
    assert "observed_parser_sha256" in caplog.text
    assert "d" * 64 not in caplog.text
    assert "node//parser-ready" not in caplog.text
