"""#9124 files: a part of a PDF, Excel or Word file, read by the helper and the server's parser, end to end.

Real helper, real door, real queue, real executor, real result route (see queue_helper_pc). The same
command text is also run as it is in Windows PowerShell, the old way, and what the server keeps must
be what that command printed.
"""
from __future__ import annotations

import io
import json
import os
import secrets
import subprocess
import sys
import tempfile
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

HERE = Path(__file__).resolve()
REPO = HERE.parents[3]
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parent / "_support"))

from test_9124_helper_commands import CONV, OWNER, make_loop  # noqa: E402,F401
from queue_helper_pc import Pc, run  # noqa: E402

from app import document_read_process  # noqa: E402
from app.claw_local_task_result_projection import result_message_id  # noqa: E402
from app.claw_pc_read_command import pc_read_chunk_command  # noqa: E402
from app.oracle_mesh_pc_walk import search_pc_page  # noqa: E402
from app.pc_file_direct import find_header  # noqa: E402
from app.pc_file_find_command import _seed_search_command, _sweep_command  # noqa: E402
from claw_connect import helper_document_parser as parser  # noqa: E402
from claw_connect import helper_file_whole as whole  # noqa: E402
from padiem_ai_core import pc_file_op_wire as wire  # noqa: E402
from padiem_ai_core.pc_tool_limits import ADMIN_LIMITS, MEMBER_LIMITS  # noqa: E402

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="the helper reads files on a local Windows drive")
SOURCES = (REPO / "packages" / "padiem-ai-core", REPO / "apps" / "korean-ai-code-agent" / "src")


def _pdf(*pages):
    """A small PDF with one line of text on each page."""
    kids = " ".join("%d 0 R" % (4 + 2 * index) for index in range(len(pages)))
    bodies = ["<< /Type /Catalog /Pages 2 0 R >>",
              "<< /Type /Pages /Kids [%s] /Count %d >>" % (kids, len(pages)),
              "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    for index, text in enumerate(pages):
        drawn = "BT /F1 12 Tf 20 100 Td (%s) Tj ET" % text
        bodies.append("<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 200] /Contents %d 0 R "
                      "/Resources << /Font << /F1 3 0 R >> >> >>" % (5 + 2 * index))
        bodies.append("<< /Length %d >>\nstream\n%s\nendstream" % (len(drawn), drawn))
    out, places = b"%PDF-1.4\n", []
    for number, body in enumerate(bodies, 1):
        places.append(len(out))
        out += ("%d 0 obj\n%s\nendobj\n" % (number, body)).encode("ascii")
    table = "xref\n0 %d\n0000000000 65535 f \n" % (len(bodies) + 1)
    table += "".join("%010d 00000 n \n" % place for place in places)
    tail = "trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(bodies) + 1, len(out))
    return out + (table + tail).encode("ascii")


def _xlsx():
    from openpyxl import Workbook

    book, out = Workbook(), io.BytesIO()
    book.active.title = "실적 & 계획"
    for row in range(1, 30):
        book.active.append(["항목 %d" % row, row * 10, "=B%d*2" % row])
    book.create_sheet("한 칸")["A1"] = "하나"
    book.create_sheet("빈 시트")
    book.save(out)
    return out.getvalue()


def _docx():
    space = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    lines = "".join("<w:p><w:r><w:t>%d번째 문단 😀 글</w:t></w:r></w:p>" % index for index in range(40))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr("[Content_Types].xml", '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                         '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-'
                         'officedocument.wordprocessingml.document.main+xml"/></Types>')
        archive.writestr("word/document.xml", "<w:document %s><w:body>%s</w:body></w:document>" % (space, lines))
    return out.getvalue()


FILES = {"보고서.pdf": _pdf("Page one", "Page two", "Page three"), "표.xlsx": _xlsx(), "글.docx": _docx(),
         "깨진.pdf": b"not a pdf at all", "깨진.xlsx": b"PK\x03\x04 broken", "옛 표.xlsx": bytes.fromhex("d0cf11e0a1b11ae1") * 80,
         "빈.pdf": b""}
CASES = {
    "pdf-pages": ("보고서.pdf", {"page": 1, "page_count": 2}), "pdf-last": ("보고서.pdf", {"page": 3, "page_count": 10}),
    "pdf-past-the-end": ("보고서.pdf", {"page": 9, "page_count": 1}),
    "pdf-characters": ("보고서.pdf", {"offset": 0, "length": 12}),
    "xlsx-cells": ("표.xlsx", {"sheet": "실적 & 계획", "cell_range": "A1:C5"}),
    "xlsx-admin-cells": ("표.xlsx", {"sheet": "실적 & 계획", "cell_range": "A1:C900", "selection_unbounded": True}),
    "xlsx-no-such-sheet": ("표.xlsx", {"sheet": "없음", "cell_range": "A1:B2"}),
    "docx-first": ("글.docx", {"offset": 0, "length": 50}), "docx-next": ("글.docx", {"offset": 50, "length": 1000}),
    "docx-past-the-end": ("글.docx", {"offset": 100_000, "length": 5}),
    "broken-pdf": ("깨진.pdf", {"page": 1, "page_count": 1}), "broken-xlsx": ("깨진.xlsx", {"offset": 0, "length": 5}),
    "empty-pdf": ("빈.pdf", {"page": 1, "page_count": 1}),
    "no-file": ("없음.pdf", {"page": 1, "page_count": 1}),
    "over-the-bound": ("표.xlsx", {"offset": 0, "length": 5, "source_max_bytes": 10}),
    "sheets": ("표.xlsx", {"xlsx_list": True}), "sheets-old-format": ("옛 표.xlsx", {"xlsx_list": True}),
    "sheets-over-the-bound": ("표.xlsx", {"xlsx_list": True, "source_max_bytes": 10}),
}


def printed(command):
    """What the command prints when Windows PowerShell runs it: the old way, on this PC."""
    environment = {**os.environ, "PYTHONPATH": os.pathsep.join(map(str, SOURCES)), "PYTHONUTF8": "1",
                   "PATH": os.path.dirname(sys.executable) + os.pathsep + os.environ["PATH"]}
    environment.pop("PSModulePath", None)
    with tempfile.TemporaryDirectory() as folder:
        script = Path(folder) / "read.ps1"
        # A console that is set to UTF-8 (as the CI runner's is) makes .NET put three marker bytes in front of what
        # this command feeds its parser, which then refuses it. A PC's own console has no such marker.
        plain = "[Console]::InputEncoding = New-Object Text.UTF8Encoding $false\n"
        script.write_text(plain + command, encoding="utf-8-sig")
        done = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                               "-File", str(script)], capture_output=True, env=environment, timeout=60)
    return done.stdout.decode("utf-8")


class Reader(Pc):
    def command(self, name, **part):
        return pc_read_chunk_command(root=self.folder, relative=name, **part)

    async def answered(self, command):
        """One staged read, carried to the result route: its row's state and what the server keeps."""
        job = await self.loop.stage(text=command, user_mode=False, read_only=True,
                                    tool_ref="step-" + secrets.token_hex(4))
        assert self.loop.helper_row(job)[0] in ("assigned", "leased")
        await self.landed(job)
        ids = self.loop.queue_db.execute("SELECT command_id, revision_ref FROM oracle_mesh_dispatch WHERE dispatch_id=?",
                                         (job,)).fetchone()
        return (await self.loop.chat.state.history_store.read_oracle_mesh_original(
            user_id=OWNER, dispatch_id=job, conversation_id=CONV, message_id=result_message_id(
                conversation_id=CONV, command_id=ids[0], revision_ref=ids[1])))[0].decode("utf-8")


@pytest.fixture()
def pc(make_loop, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setenv(wire.SWITCH_ENV, "on")
    reader = Reader(make_loop, tmp_path, monkeypatch, files=True)
    for name, data in FILES.items():
        (reader.root / name).write_bytes(data)
    yield reader
    while document_read_process._idle:
        document_read_process._end(document_read_process._idle.pop())


@pytest.mark.parametrize("kind", [".pdf", ".xlsx", ".docx"])
def test_every_part_is_the_one_the_old_command_prints(pc, kind, monkeypatch):
    if kind == ".xlsx":
        # On Windows the reading child stops while it loads openpyxl (its other thread is waiting on standard
        # input), for a chat attachment just as here. The server is Linux; here this one is read in a thread.
        monkeypatch.setattr(document_read_process, "readable_by_name", lambda _function: False)
    asked = {name: pc.command(file, **part) for name, (file, part) in CASES.items() if file.endswith(kind)}
    assert all(command.startswith(wire.HEADER_OPEN) for command in asked.values())
    with ThreadPoolExecutor() as pool:
        old = dict(zip(asked, pool.map(printed, asked.values())))

    async def go():
        async with pc.helper():
            for name, command in asked.items():
                mine, theirs = json.loads(await pc.answered(command)), json.loads(old[name])
                for sheet in theirs.get("sheets", ()):         # one cell: openpyxl wrote A1:A1, Excel writes A1
                    first, _, last = sheet["range"].partition(":")
                    sheet["range"] = first if first == last else sheet["range"]
                assert mine == theirs, name
                assert mine["ok"] is (name in ("pdf-pages", "pdf-last", "pdf-characters", "xlsx-cells",
                                               "xlsx-admin-cells", "docx-first", "docx-next", "sheets")), name
    run(go())


def test_what_the_helper_may_not_hand_over_is_said_in_the_commands_own_line(pc, monkeypatch):
    async def go():
        async with pc.helper():
            for word, said in (("access_denied", "access_denied"), ("changed_during_read", "source_changed"),
                               ("link_refused", "link_refused"), ("read_failed", "read_failed")):
                monkeypatch.setattr(whole, "_open", lambda *_a, _word=word, **_k: (_ for _ in ()).throw(
                    whole.FileOpRefused(_word)))
                answer = json.loads(await pc.answered(pc.command("보고서.pdf", page=1, page_count=1)))
                assert answer == {"ok": False, "error": said}
    run(go())


def test_a_parser_that_dies_over_the_file_is_said_and_the_next_read_works(pc, monkeypatch):
    real = document_read_process.DocumentRead.run
    monkeypatch.setattr(document_read_process.DocumentRead, "run",
                        lambda _self: (_ for _ in ()).throw(document_read_process.DocumentReadLost()))

    async def go():
        async with pc.helper():
            command = pc.command("보고서.pdf", page=1, page_count=1)
            assert json.loads(await pc.answered(command)) == {"ok": False, "error": "parse_failed"}
            monkeypatch.setattr(document_read_process.DocumentRead, "run", real)
            assert json.loads(await pc.answered(command))["pages"][0]["text"] == "Page one"
    run(go())


def test_nothing_of_the_file_stays_with_the_server_only_the_part_that_was_read(pc, tmp_path):
    held, disk = tmp_path / "executor", pc.loop.executor
    held.mkdir()

    def with_its_own_folder(*args, **more):
        executor = disk(*args, **more)
        executor._pending_dir = str(held)
        return executor

    pc.loop.executor = with_its_own_folder
    marks = {"보고서.pdf": b"/Type /Catalog", "깨진.pdf": b"not a pdf at all", "글.docx": b"word/document.xml"}

    async def go():
        async with pc.helper():
            for name in marks:
                part = {"page": 1, "page_count": 1} if name.endswith(".pdf") else {"offset": 0, "length": 5}
                await pc.answered(pc.command(name, **part))
            assert list(held.iterdir()) == []
            assert [path for path in tmp_path.rglob("dsp_*") if path.suffix in (".stdout", ".stderr")] == []
            kept = [path for path in tmp_path.rglob("*") if path.is_file() and pc.root not in path.parents]
            assert any(path.suffix == ".sqlite3" for path in kept)
            for path in kept:
                body = path.read_bytes()
                assert not [name for name, mark in marks.items() if mark in body], path
    run(go())


def _with_a_note(pc):
    (pc.root / "하위").mkdir()
    (pc.root / "하위" / "메모.txt").write_bytes("첫 줄\n여기 Page two 가 있다\n".encode("utf-8"))
    return [{"label": "문서", "path": pc.folder}]


@pytest.mark.parametrize("limits", [ADMIN_LIMITS, MEMBER_LIMITS], ids=["admin", "member"])
def test_a_search_inside_files_goes_the_whole_way(pc, monkeypatch, limits):
    monkeypatch.setattr(parser, "parser_command", lambda: [sys.executable, "-P", "-m", "kagent.pc_document_binary_wire"])
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(map(str, SOURCES)))
    monkeypatch.setattr("claw_connect.helper_file_walk.HIDDEN_SYSTEM_LINK", 0x400)      # the test folder lies in a hidden one
    roots = _with_a_note(pc)
    command = search_pc_page(payload={}, roots=roots, query="page two", mode="content", limits=limits, owner=OWNER,
                             device="d", legacy_device="d", request_ref="r", approved=roots)

    async def go():
        async with pc.helper():
            page = json.loads(await pc.answered(command))
            assert {row["path"]: row["line"] for row in page["entries"] if row["content_state"] == "matched"} == {
                "보고서.pdf": None, "하위\\메모.txt": 2}
            assert page["office"] == "parser" and page["truncation_reason"] == "content_deferred"
    run(go())


def test_the_panels_search_goes_the_whole_way(pc):
    roots = _with_a_note(pc)

    async def go():
        async with pc.helper():
            first = json.loads(await pc.answered(
                find_header(roots=roots, folder=None, term="메모") + _seed_search_command(roots, "메모")))
            assert [(row["Name"], row["PSIsContainer"]) for row in first] == [("하위", True)]
            below = pc.folder + "/하위"
            rows = json.loads(await pc.answered(
                find_header(roots=roots, folder=below, term="메모") + _sweep_command(below, "메모")))
            assert [row["FullName"] for row in rows] == [str(pc.root / "하위" / "메모.txt")]
    run(go())


def test_switched_off_the_command_is_the_one_it_always_was(pc, monkeypatch):
    led = {name: pc.command(file, **part) for name, (file, part) in CASES.items()}
    monkeypatch.delenv(wire.SWITCH_ENV)
    for name, (file, part) in CASES.items():
        plain = pc.command(file, **part)
        assert not plain.startswith(wire.HEADER_OPEN) and led[name].endswith(plain) and led[name] != plain, name
