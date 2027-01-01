"""#270101 markdown table -> .xlsx through claw.pc.write_file.

The converter tests reopen the workbook to compare stored values; the write
tests run the real Chat and Engine code with the existing PC change rig and
only the last PC step substituted when a shell is unavailable.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
from io import BytesIO

import pytest
from openpyxl import Workbook, load_workbook

from _support.pc_change_rig import Changing, DESK, DONE, FOLDER, step
from _support.pc_owner_crosscheck import verified_4139_owner  # noqa: F401
from app.markdown_xlsx import MarkdownTableError, markdown_tables_to_xlsx

pytestmark = pytest.mark.no_model

PATH = FOLDER + "/견적.xlsx"
OUTSIDE = "C:/Windows/밖.xlsx"
TABLE = (
    "| 업체 | 합계 | 전화 | 번호 | 날짜 | 수량 | 수식 |\n"
    "| --- | ---: | --- | --- | --- | --- | --- |\n"
    "| 에이 | 1,250,000 | 010-1234-5678 | 007 | 2027-01-01 | 5개 | =1+1 |\n"
    "| 비 | -3,000 | 02-000-0000 | 0 | 2027-02-02 | 3개 | +2+2 |\n"
)
TWO_TABLES = (
    "첫 표입니다.\n\n"
    "| 업체 | 합계 |\n| --- | ---: |\n| 에이 | 100 |\n\n"
    "둘째 표입니다.\n\n"
    "| 달 | 건수 |\n| --- | --- |\n| 1월 | 4 |\n| 2월 | 5 |\n"
)


def _reopen(raw: bytes):
    book = load_workbook(BytesIO(raw), data_only=False)
    return book


def _run_ask(pc, text, yes_text=None):
    async def scene():
        async with pc.running():
            asked, last = await pc.ask(text)
            first = (asked, dict(last))
            before = {"saved": list(pc.saved), "went": list(pc.went_to())}
            second = None
            if yes_text is not None and last.get("turn_status") == "needs_confirmation":
                said, done = await pc.ask(yes_text, last["conversation_id"])
                second = (said, dict(done))
            return first, before, second

    return asyncio.run(asyncio.wait_for(scene(), 120))


def _write_steps(content, path=PATH):
    return [step("write", path=path, content=content), step("write", path=path, content=content), *[DONE] * 4]


def test_markdown_table_values_and_formula_text_round_trip():
    raw = markdown_tables_to_xlsx(TABLE)
    book = _reopen(raw)
    try:
        assert book.sheetnames == ["표1"]
        sheet = book["표1"]
        values = [[cell.value for cell in row] for row in sheet.iter_rows()]
        assert values[0] == ["업체", "합계", "전화", "번호", "날짜", "수량", "수식"]
        assert values[1] == ["에이", 1250000, "010-1234-5678", "007", "2027-01-01", "5개", "=1+1"]
        assert values[2] == ["비", -3000, "02-000-0000", 0, "2027-02-02", "3개", "+2+2"]
        assert sheet["B2"].data_type == "n" and sheet["B3"].data_type == "n"
        assert sheet["C2"].data_type == "s" and sheet["D2"].data_type == "s"
        assert sheet["E2"].data_type == "s" and sheet["F2"].data_type == "s"
        assert sheet["G2"].data_type == "s" and sheet["G3"].data_type == "s"
    finally:
        book.close()


def test_two_tables_become_two_sheets_without_totals():
    raw = markdown_tables_to_xlsx(TWO_TABLES)
    book = _reopen(raw)
    try:
        assert book.sheetnames == ["표1", "표2"]
        assert [[c.value for c in row] for row in book["표1"].iter_rows()] == [
            ["업체", "합계"], ["에이", 100],
        ]
        assert [[c.value for c in row] for row in book["표2"].iter_rows()] == [
            ["달", "건수"], ["1월", 4], ["2월", 5],
        ]
    finally:
        book.close()


def test_missing_or_broken_table_is_refused():
    with pytest.raises(MarkdownTableError) as missing:
        markdown_tables_to_xlsx("표가 없는 보통 글입니다.")
    assert missing.value.code == "no_table"
    with pytest.raises(MarkdownTableError) as mismatch:
        markdown_tables_to_xlsx("| A | B |\n| --- | --- |\n| 1 |\n")
    assert mismatch.value.code == "table_shape_invalid"
    with pytest.raises(MarkdownTableError):
        markdown_tables_to_xlsx("| A | B |\n| -- | --- |\n| 1 | 2 |")


def test_write_file_saves_xlsx_and_reopens_equal(monkeypatch, tmp_path):
    pc = Changing(monkeypatch, tmp_path, "write", _write_steps(TABLE))
    first, before, second = _run_ask(pc, f"`{PATH}`에 견적 표를 저장해줘", "네")
    assert first[1]["turn_status"] == "needs_confirmation"
    assert before["saved"] == [] and before["went"] == []
    assert second is not None and second[1]["turn_status"] == "complete", second
    raw = (pc.disk / "견적.xlsx").read_bytes()
    assert raw[:2] == b"PK"
    book = _reopen(raw)
    try:
        assert [[c.value for c in row] for row in book["표1"].iter_rows()][1] == [
            "에이", 1250000, "010-1234-5678", "007", "2027-01-01", "5개", "=1+1",
        ]
    finally:
        book.close()
    assert len(pc.saved) == 1 and pc.went_to() == [DESK]
    encoded = pc.saved[0].split("$payload = [Convert]::FromBase64String('")[1].split("'", 1)[0]
    assert hashlib.sha256(base64.b64decode(encoded)).hexdigest() == hashlib.sha256(raw).hexdigest()


def test_write_file_two_tables_creates_two_sheets(monkeypatch, tmp_path):
    pc = Changing(monkeypatch, tmp_path, "write", _write_steps(TWO_TABLES))
    first, before, second = _run_ask(pc, f"`{PATH}`에 표 두 개를 저장해줘", "네")
    assert first[1]["turn_status"] == "needs_confirmation" and before["saved"] == []
    assert second is not None and second[1]["turn_status"] == "complete", second
    book = _reopen((pc.disk / "견적.xlsx").read_bytes())
    try:
        assert book.sheetnames == ["표1", "표2"]
        assert book["표1"]["A2"].value == "에이"
        assert book["표2"]["A3"].value == "2월"
    finally:
        book.close()


def test_no_table_does_not_save_or_dispatch(monkeypatch, tmp_path):
    pc = Changing(monkeypatch, tmp_path, "write", _write_steps("표가 아닌 글만 있습니다."))
    first, before, second = _run_ask(pc, f"`{PATH}`에 글을 저장해줘", "네")
    assert first[1]["turn_status"] == "needs_confirmation" and before["saved"] == []
    assert not (pc.disk / "견적.xlsx").exists()
    assert pc.saved == [] and pc.went_to() == []
    if second is not None:
        assert second[1]["turn_status"] != "complete", second
        assert "표" in second[1].get("answer", "") or "표" in second[0]



@pytest.mark.parametrize("name", ("문서.pdf", "문서.hwp", "문서.hwpx", "문서.pptx"))
def test_unsupported_format_writes_are_refused(monkeypatch, tmp_path, name):
    path = FOLDER + "/" + name
    pc = Changing(monkeypatch, tmp_path, "write", _write_steps(TABLE, path=path))
    first, before, second = _run_ask(pc, f"`{path}`에 표를 저장해줘", "네")
    assert first[1]["turn_status"] == "needs_confirmation" and before["saved"] == []
    assert "만들 수 없어요" in first[0]
    assert "워드 문서(.docx)로 저장할까요?" in first[0]
    assert pc.saved == [] and pc.went_to() == []
    assert not (pc.disk / name).exists()
    assert not (pc.disk / (name.rsplit(".", 1)[0] + ".docx")).exists()
    if second is not None:
        assert second[1]["turn_status"] != "complete", second
        assert "만들 수 없" in second[0]

def test_outside_folder_is_refused_with_zero_dispatches(monkeypatch, tmp_path):
    pc = Changing(monkeypatch, tmp_path, "write", _write_steps(TABLE, path=OUTSIDE))
    _first, before, second = _run_ask(pc, f"`{OUTSIDE}`에 견적 표를 저장해줘", "네")
    assert before["saved"] == [] and before["went"] == []
    assert pc.saved == []
    assert pc.went_to() == []
    assert not (pc.disk / "견적.xlsx").exists()
    assert not (pc.disk / "밖.xlsx").exists()
    if second is not None:
        assert second[1]["turn_status"] != "complete", second


def test_no_answer_does_not_save(monkeypatch, tmp_path):
    pc = Changing(monkeypatch, tmp_path, "write", _write_steps(TABLE))
    first, before, second = _run_ask(pc, f"`{PATH}`에 견적 표를 저장해줘", "아니요")
    assert first[1]["turn_status"] == "needs_confirmation"
    assert before["saved"] == [] and before["went"] == []
    assert second is not None
    assert pc.saved == []
    assert pc.went_to() == []
    assert not (pc.disk / "견적.xlsx").exists()


def test_existing_same_name_xlsx_is_replaced_with_backup(monkeypatch, tmp_path):
    pc = Changing(monkeypatch, tmp_path, "write", _write_steps(TWO_TABLES))
    old = Workbook()
    old.active["A1"] = "이전 값"
    old_bytes = BytesIO()
    old.save(old_bytes)
    old.close()
    previous = old_bytes.getvalue()
    (pc.disk / "견적.xlsx").write_bytes(previous)
    first, before, second = _run_ask(pc, f"`{PATH}`에 표 두 개를 저장해줘", "네")
    assert first[1]["turn_status"] == "needs_confirmation" and before["saved"] == []
    assert second is not None and second[1]["turn_status"] == "complete", second
    raw = (pc.disk / "견적.xlsx").read_bytes()
    assert raw != previous
    book = _reopen(raw)
    try:
        assert book.sheetnames == ["표1", "표2"]
    finally:
        book.close()
    assert "padiem-backup" in pc.saved[0]


def test_plain_text_write_is_unchanged(monkeypatch, tmp_path):
    pc = Changing(monkeypatch, tmp_path, "write", _write_steps("새 글", path=FOLDER + "/메모.txt"))
    first, before, second = _run_ask(pc, f"`{FOLDER}/메모.txt`에 새 글이라고 저장해줘", "네")
    assert first[1]["turn_status"] == "needs_confirmation" and before["saved"] == []
    assert second is not None and second[1]["turn_status"] == "complete", second
    assert (pc.disk / "메모.txt").read_bytes() == "새 글".encode("utf-8")
    assert len(pc.saved) == 1
