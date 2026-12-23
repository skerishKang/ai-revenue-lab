"""수식이 없는 시트는 한 번만 읽고, 읽은 글은 전과 같다."""
from __future__ import annotations

import io
import re
import zipfile

import openpyxl
import pytest

import padiem_ai_core.document_normalization as core

SHEET = "xl/worksheets/sheet1.xml"


def _book(*sheets: list[list]) -> bytes:
    book = openpyxl.Workbook()
    book.remove(book.active)
    for number, rows in enumerate(sheets, 1):
        page = book.create_sheet(f"시트{number}")
        for row in rows:
            page.append(row)
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def _first_sheet(payload: bytes, change) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(payload)) as source, zipfile.ZipFile(out, "w") as target:
        for name in source.namelist():
            data = source.read(name)
            target.writestr(name, change(data) if name == SHEET else data)
    return out.getvalue()


@pytest.fixture
def loads(monkeypatch):
    seen = []
    real = openpyxl.load_workbook

    def counted(*args, **kwargs):
        seen.append(kwargs["data_only"])
        return real(*args, **kwargs)

    monkeypatch.setattr(openpyxl, "load_workbook", counted)
    return seen


def test_a_workbook_without_formulas_is_read_once(loads):
    text = core._extract_xlsx_text(_book([["이름", 1, None, True]], [["둘째", 2.5]]))
    assert text == "[시트1!A1] 이름\n[시트1!B1] 1\n[시트1!D1] TRUE\n[시트2!A1] 둘째\n[시트2!B1] 2.5"
    assert loads == [True]


def test_a_formula_in_any_sheet_still_shows_its_text_and_its_value(loads):
    payload = _book([["=A2*2", "글"], [3]], [["둘째"]])
    payload = _first_sheet(payload, lambda xml: re.sub(rb"</f><v ?/?>(</v>)?", b"</f><v>6</v>", xml))
    assert core._extract_xlsx_text(payload) == (
        "[시트1!A1] =A2*2 => 6\n[시트1!B1] 글\n[시트1!A2] 3\n[시트2!A1] 둘째")
    assert loads == [True, False]


def test_a_text_cell_that_begins_like_a_formula_reads_as_before(loads):
    payload = _first_sheet(_book([["자리"]]), lambda xml: re.sub(
        rb'<c r="A1".*?</c>', '<c r="A1" t="str"><v>=수식 아님</v></c>'.encode(), xml))
    assert core._extract_xlsx_text(payload) == "[시트1!A1] =수식 아님 => =수식 아님"
    assert loads == [True]


def _prefixed(xml: bytes) -> bytes:
    return re.sub(rb"<(/?)(?=[a-z])", rb"<\1x:", xml).replace(b"xmlns=", b"xmlns:x=")


def _utf16(xml: bytes) -> bytes:
    body = re.sub(r"^<\?xml.*?\?>\s*", "", xml.decode("utf-8"))
    return ('<?xml version="1.0" encoding="UTF-16"?>' + body).encode("utf-16")


@pytest.mark.parametrize("change", [_prefixed, _utf16], ids=["namespace-prefix", "utf-16"])
def test_a_formula_is_found_however_the_sheet_is_written(change):
    payload = _first_sheet(_book([["=1+1"]]), change)
    assert core._extract_xlsx_text(payload) == "[시트1!A1] =1+1 => (no cached value)"


def test_a_formula_tag_split_between_two_blocks_is_found():
    xml = b"<sheetData>....<f>1</f>"
    for cut in range(len(xml)):
        assert core._may_hold_formula(block for block in (xml[:cut], xml[cut:]))
    assert not core._may_hold_formula(block for block in (b"<row><c><v>f</v>", b"</c></row>"))
