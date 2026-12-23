"""큰 문서는 자식 프로세스가 읽는다: 답은 전과 같고, 탈이 나도 그 문서만 실패한다."""
from __future__ import annotations

import asyncio
import io
import logging
import os
import signal
import socket
import subprocess
import sys
import time
import zipfile
from pathlib import Path

import pytest
from openpyxl import Workbook
import padiem_ai_core.document_normalization as core
from padiem_ai_core.document_parser_boundary import parse_binary_document_via_authority

from app import binary_documents, document_read_child, document_read_process as process
from app import pc_file_exchange_routes as exchange
from app.document_read_threads import parse_document_off_loop, read_document_off_loop
from app.util_excel_routes import XLSX_MEDIA_TYPE

pytestmark = pytest.mark.no_model
WAIT = 60
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
LOST_WORDS = "문서 파서가 문서를 처리하지 못했습니다. 잠시 후 다시 시도해 주세요."
linux = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc")


def _xlsx(rows: int = 1) -> bytes:
    book = Workbook()
    page = book.active
    page.title = "표"
    for row in range(rows):
        page.append(["이름", row, "비고", "담당", "수량", "단가"])
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def _docx(*paragraphs: str) -> bytes:
    body = "".join(f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>" for text in paragraphs)
    space = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr("word/document.xml",
                         f"<w:document xmlns:w='{space}'><w:body>{body}</w:body></w:document>")
    return out.getvalue()


SMALL = dict(name="표.xlsx", media_type=XLSX_MEDIA_TYPE, payload=_xlsx())
#: 자식을 끝낼 때까지 다 읽히지 않을 만큼 크다.
LARGE = dict(name="큰 표.xlsx", media_type=XLSX_MEDIA_TYPE, payload=_xlsx(60_000))


@pytest.fixture
def children(monkeypatch):
    """이 시험이 띄운 자식들. 시험은 쉬는 자식 없이 시작하고, 끝나면 남기지 않는다."""
    started: list[subprocess.Popen] = []
    real = process._start_child

    def start():
        started.append(real())
        return started[-1]

    monkeypatch.setattr(process, "_start_child", start)
    monkeypatch.setattr(process, "_idle", [])
    yield started
    for child in started:
        child.kill()
        child.wait(WAIT)


async def _busy(children, count: int = 1) -> subprocess.Popen:
    """자식이 문서를 받아 읽기 시작할 때까지 기다린다."""
    until = time.monotonic() + WAIT
    while len(children) < count or _cpu_ticks(children[-1].pid) < 100:
        assert time.monotonic() < until, "the child never started reading"
        await asyncio.sleep(0.01)
    return children[-1]


def _cpu_ticks(pid: int) -> int:
    fields = Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()
    return int(fields[11]) + int(fields[12])


async def _outcome(call):
    try:
        return await asyncio.wait_for(call, WAIT)
    except Exception as exc:
        return type(exc), getattr(exc, "code", None), str(exc)


def _inline(function, **arguments):
    try:
        return function(**arguments)
    except Exception as exc:
        return type(exc), getattr(exc, "code", None), str(exc)


async def test_the_server_process_does_not_read_the_document(children, monkeypatch):
    def never(**_):
        raise AssertionError("the server read the document itself")

    monkeypatch.setattr(core, "_extract_binary_document", never)
    document = await asyncio.wait_for(parse_document_off_loop(**SMALL), WAIT)
    assert document.text.startswith("[표!A1] 이름")
    assert len(children) == 1


async def test_one_child_reads_the_next_document_too(children):
    for _ in range(3):
        await asyncio.wait_for(parse_document_off_loop(**SMALL), WAIT)
    assert len(children) == 1


def _broken_sheet() -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(_xlsx())) as source, zipfile.ZipFile(out, "w") as target:
        for name in source.namelist():
            data = source.read(name)
            target.writestr(name, data[:-40] if "sheet1.xml" in name else data)
    return out.getvalue()


OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 64


@pytest.mark.parametrize("name, media_type, payload", [
    ("표.xlsx", XLSX_MEDIA_TYPE, _xlsx(40)),
    ("글.docx", DOCX, _docx("첫 문단", "둘째 \U0001f600 문단")),
    ("글.docx", DOCX, _docx("한 문단")),
    ("글.docx", DOCX, _docx()),
    ("암호.xlsx", XLSX_MEDIA_TYPE, OLE + "EncryptedPackage".encode("utf-16-le")),
    ("깨진.xlsx", XLSX_MEDIA_TYPE, b"PK\x03\x04no"),
    ("잘린.xlsx", XLSX_MEDIA_TYPE, _broken_sheet()),
    ("빈.pdf", "application/pdf", b""),
    ("아님.pdf", "application/pdf", b"not a pdf"),
    ("이름.txt", DOCX, _docx("종류가 다름")),
], ids=["xlsx", "docx", "docx-one", "docx-empty", "encrypted", "broken", "cut-sheet", "empty",
        "wrong-magic", "wrong-suffix"])
async def test_the_answer_and_the_refusal_are_the_same(children, name, media_type, payload):
    arguments = dict(name=name, media_type=media_type, payload=payload)
    expected = _inline(parse_binary_document_via_authority, **arguments)
    assert await _outcome(parse_document_off_loop(**arguments)) == expected
    # 파일로 받은 원본(프로젝트 파일)도 같다.
    assert await _outcome(parse_document_off_loop(
        **{**arguments, "payload": io.BytesIO(payload)})) == expected
    assert len(children) == 1, "a refused document must not cost the child"


async def test_the_excel_table_and_the_pc_reference_read_the_same(children):
    table = dict(SMALL, sheet_index=0)
    assert await read_document_off_loop(core.read_xlsx_table, **table) == core.read_xlsx_table(**table)
    missing = dict(SMALL, sheet_index=9)
    assert await _outcome(read_document_off_loop(core.read_xlsx_table, **missing)) == _inline(
        core.read_xlsx_table, **missing)
    for name, content in (("a.docx", _docx("참고 글")), ("a.docx", b"PK\x03\x04no"), ("a.bin", b"\0\xff")):
        assert await read_document_off_loop(
            exchange._reference_text, name, content) == exchange._reference_text(name, content)
    assert len(children) == 1


@linux
async def test_a_killed_child_fails_only_its_own_document(children, caplog):
    item = {"type": "document", "name": LARGE["name"], "media_type": XLSX_MEDIA_TYPE,
            "raw_bytes": LARGE["payload"]}
    reading = asyncio.create_task(binary_documents.parse_binary_document_item_async(item))
    (await _busy(children)).kill()
    with caplog.at_level(logging.WARNING, "padiem.document_read_process"):
        with pytest.raises(binary_documents.BinaryDocumentValidationError) as refused:
            await asyncio.wait_for(reading, WAIT)
    assert str(refused.value) == LOST_WORDS
    assert "child_lost" in caplog.text and LARGE["name"] not in caplog.text
    assert "이름" in (await asyncio.wait_for(parse_document_off_loop(**SMALL), WAIT)).text


@linux
async def test_a_child_that_ended_while_idle_costs_no_document(children):
    await parse_document_off_loop(**SMALL)
    children[0].kill()
    children[0].wait(WAIT)
    assert "이름" in (await asyncio.wait_for(parse_document_off_loop(**SMALL), WAIT)).text
    assert len(children) == 2


@linux
async def test_a_document_that_runs_out_of_memory_fails_alone(children):
    import resource

    await parse_document_off_loop(**SMALL)
    used = int(Path(f"/proc/{children[0].pid}/statm").read_text().split()[0]) * resource.getpagesize()
    resource.prlimit(children[0].pid, resource.RLIMIT_AS, (used + 4_000_000, used + 4_000_000))
    with pytest.raises(core.DocumentNormalizationError) as refused:
        await asyncio.wait_for(parse_document_off_loop(**LARGE), WAIT)
    assert refused.value.code == "isolated_parser_internal_error"
    assert children[0].poll() is not None
    assert "이름" in (await asyncio.wait_for(parse_document_off_loop(**SMALL), WAIT)).text


def _covered_by_a_closed_file(**_):
    archive = io.BytesIO()
    archive.close()
    try:
        raise MemoryError
    finally:
        archive.tell()


def _covered_by_a_refusal(**_):
    try:
        raise MemoryError
    except Exception as exc:
        raise core.DocumentNormalizationError("xlsx_invalid", "XLSX could not be parsed safely.") from exc


@pytest.mark.parametrize("parser", [_covered_by_a_closed_file, _covered_by_a_refusal])
def test_running_out_of_memory_is_never_blamed_on_the_document(monkeypatch, parser):
    """읽는 코드가 다른 예외로 덮어도 자식은 끝난다(그 문서는 "잠시 후 다시"로 실패한다)."""
    monkeypatch.setattr(core, "read_xlsx_table", parser)
    with pytest.raises(MemoryError):
        document_read_child._read(core.__name__, "read_xlsx_table", (), {})


async def test_each_caller_gets_the_failure_it_already_answers(children, monkeypatch):
    def cannot_start():
        raise OSError("no memory for a new process")

    monkeypatch.setattr(process, "_start_child", cannot_start)
    with pytest.raises(exchange._ReferenceExtractionUnavailable):
        await read_document_off_loop(exchange._reference_text, "a.docx", _docx("글"))
    # 엑셀 검토는 문서를 탓하는 거절(422)이 아니라 "잠시 후 다시"(503)로 답해야 한다.
    with pytest.raises(process.DocumentReadLost):
        await read_document_off_loop(core.read_xlsx_table, **SMALL)


@linux
async def test_a_cancelled_read_ends_its_child_and_no_other(children):
    await parse_document_off_loop(**SMALL)
    first = asyncio.create_task(parse_document_off_loop(**LARGE))
    second = asyncio.create_task(parse_document_off_loop(**LARGE))
    await _busy(children, 2)
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    cancelled = [child for child in children if _ended(child)]
    assert len(cancelled) == 1
    assert (await asyncio.wait_for(second, WAIT)).text.startswith("[표!A1]")
    assert "이름" in (await asyncio.wait_for(parse_document_off_loop(**SMALL), WAIT)).text


def _ended(child: subprocess.Popen) -> bool:
    try:
        return Path(f"/proc/{child.pid}/stat").read_text().rpartition(")")[2].split()[0] == "Z"
    except FileNotFoundError:
        return True


@linux
async def test_the_child_gets_no_secret_and_no_connection(children, monkeypatch):
    monkeypatch.setenv("PADIEM_CHAT_SESSION_SECRET", "must-not-travel")
    with socket.create_server(("127.0.0.1", 0)) as listening:
        listening.set_inheritable(True)
        await parse_document_off_loop(**SMALL)
        home = Path(f"/proc/{children[0].pid}")
        names = {entry.partition(b"=")[0].decode() for entry in
                 (home / "environ").read_bytes().split(b"\0") if entry}
        assert names <= {*process._CHILD_ENV_NAMES, "PYTHONUTF8", "PYTHONPATH"}
        opened = {number.name: os.readlink(number) for number in (home / "fd").iterdir()}
        assert set(opened) == {"0", "1", "2"}
        assert opened["0"].startswith("pipe:") and opened["1"].startswith("pipe:")
        assert opened["2"] == "/dev/null"


_SERVER = """
import asyncio, sys
from app import document_read_process as process
from app.document_read_threads import parse_document_off_loop
real = process._start_child
def start():
    child = real()
    print(child.pid, flush=True)
    return child
process._start_child = start
payload = open(sys.argv[1], "rb").read()
asyncio.run(parse_document_off_loop(
    name="a.xlsx", media_type=sys.argv[2], payload=payload))
"""


@linux
async def test_no_child_outlives_the_server(tmp_path):
    document = tmp_path / "a.xlsx"
    document.write_bytes(LARGE["payload"])
    server = subprocess.Popen(
        [sys.executable, "-c", _SERVER, str(document), XLSX_MEDIA_TYPE], stdout=subprocess.PIPE,
        env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)})
    try:
        pid = int(server.stdout.readline())
        until = time.monotonic() + WAIT
        while _cpu_ticks(pid) < 100:
            assert time.monotonic() < until
            await asyncio.sleep(0.01)
        # 서비스를 멈추는 신호에는 읽던 문서를 놓지 않는다. 서버가 끝나면 함께 끝난다.
        os.kill(pid, signal.SIGTERM)
        await asyncio.sleep(0.2)
        assert Path(f"/proc/{pid}").exists()
        server.kill()
        while Path(f"/proc/{pid}").exists():
            assert time.monotonic() < until, "the child outlived the server"
            await asyncio.sleep(0.01)
    finally:
        server.kill()
        server.wait(WAIT)
        server.stdout.close()


def test_the_server_starts_without_a_child():
    code = ("import sys, app.local_cpython, app.document_read_threads as t; "
            "assert t._pool is None and 'app.document_read_process' not in sys.modules")
    subprocess.run([sys.executable, "-c", code], check=True, timeout=WAIT,
                   env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)})


async def test_a_reader_failure_leaves_its_place_in_the_server_log(children, caplog):
    with caplog.at_level(logging.WARNING, "padiem.document_read_child"):
        outcome = await _outcome(parse_document_off_loop(
            name="잘린.xlsx", media_type=XLSX_MEDIA_TYPE, payload=_broken_sheet()))
    assert outcome[0].__name__ == "ParseError"
    assert '"stage":"read","exception":"ParseError"' in caplog.text and "잘린" not in caplog.text


def test_what_the_reader_logged_reaches_the_server_log(monkeypatch, caplog):
    read = process.DocumentRead(exchange._reference_text, (), {})
    monkeypatch.setattr(read, "_ask", lambda: ("value", "글", [("padiem.x", logging.WARNING, "one line")]))
    with caplog.at_level(logging.WARNING, "padiem.x"):
        assert read.run() == "글"
    assert caplog.record_tuples == [("padiem.x", logging.WARNING, "one line")]


def test_an_answer_can_only_build_documents_and_exceptions():
    import pickle

    failure = pickle.dumps(exchange._ReferenceExtractionUnavailable())
    assert type(process._Answer(io.BytesIO(failure)).load()) is exchange._ReferenceExtractionUnavailable
    with pytest.raises(pickle.UnpicklingError):
        process._Answer(io.BytesIO(pickle.dumps(subprocess.Popen))).load()
