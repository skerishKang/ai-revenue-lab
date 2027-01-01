"""#270102 markdown answer -> real .docx through claw.pc.write_file.

The converter tests inspect the OOXML package and reopen it with the canonical
text extractor. The write tests run the real Chat and Engine code with the
existing PC change rig and only the last PC step substituted when a shell is
unavailable.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import xml.etree.ElementTree as ET
from io import BytesIO
from zipfile import ZipFile

import pytest

from _support.pc_change_rig import Changing, DESK, DONE, FOLDER, step
from _support.pc_owner_crosscheck import verified_4139_owner  # noqa: F401
from app import oracle_mesh_engine_files as engine_files
from kagent.document_export import markdown_to_docx_bytes
from padiem_ai_core.document_normalization import extract_docx_text

pytestmark = pytest.mark.no_model

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
PATH = FOLDER + "/납품 일정 안내문.docx"
ANSWER = """# 납품 일정 안내문

안녕하세요, **거래처 담당자님**. 납품 일정을 아래와 같이 안내드립니다.

다음 주 납품 일정은 다음과 같습니다.
1. 1월 5일: 샘플 납품
2. 1월 8일: 본 납품

- 장소: 거래처 물류센터
- 담당: 영업팀

| 구분 | 날짜 | 수량 |
| --- | --- | ---: |
| 샘플 | 1월 5일 | 10박스 |
| 본 납품 | 1월 8일 | 50박스 |
"""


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


def _paragraph_text(paragraph):
    return "".join(node.text or "" for node in paragraph.iter(W + "t"))


def _style(paragraph):
    node = paragraph.find(f"{W}pPr/{W}pStyle")
    return None if node is None else node.get(W + "val")


def _num_id(paragraph):
    node = paragraph.find(f"{W}pPr/{W}numPr/{W}numId")
    return None if node is None else node.get(W + "val")


def _parts(raw):
    with ZipFile(BytesIO(raw)) as archive:
        assert archive.testzip() is None
        names = set(archive.namelist())
        return {
            "names": names,
            "document": ET.fromstring(archive.read("word/document.xml")),
            "styles": ET.fromstring(archive.read("word/styles.xml")),
            "numbering": ET.fromstring(archive.read("word/numbering.xml")),
            "content_types": archive.read("[Content_Types].xml").decode("utf-8"),
            "rels": archive.read("word/_rels/document.xml.rels").decode("utf-8"),
        }


def test_markdown_to_docx_keeps_title_paragraph_bold_lists_table_and_korean_font():
    raw = markdown_to_docx_bytes(ANSWER)
    parts = _parts(raw)
    assert {
        "[Content_Types].xml", "_rels/.rels", "word/document.xml",
        "word/styles.xml", "word/numbering.xml", "word/_rels/document.xml.rels",
    } <= parts["names"]
    assert "/word/styles.xml" in parts["content_types"]
    assert "/word/numbering.xml" in parts["content_types"]
    assert "styles.xml" in parts["rels"] and "numbering.xml" in parts["rels"]

    document = parts["document"]
    paragraphs = document.findall(f".//{W}p")
    title = next(p for p in paragraphs if _style(p) == "Title")
    assert _paragraph_text(title) == "납품 일정 안내문"
    assert _style(next(p for p in paragraphs if "다음 주 납품 일정" in _paragraph_text(p))) is None

    body = next(p for p in paragraphs if "거래처 담당자님" in _paragraph_text(p))
    runs = list(body.iter(W + "r"))
    bold_texts = [
        "".join(node.text or "" for node in run.iter(W + "t"))
        for run in runs if run.find(f"{W}rPr/{W}b") is not None
    ]
    assert bold_texts == ["거래처 담당자님"]
    assert _paragraph_text(body) == "안녕하세요, 거래처 담당자님. 납품 일정을 아래와 같이 안내드립니다."

    assert [p for p in paragraphs if _num_id(p) == "2"] and len([p for p in paragraphs if _num_id(p) == "2"]) == 2
    assert len([p for p in paragraphs if _num_id(p) == "1"]) == 2
    assert "1월 5일: 샘플 납품" in [_paragraph_text(p) for p in paragraphs]
    assert "장소: 거래처 물류센터" in [_paragraph_text(p) for p in paragraphs]

    tables = document.findall(f".//{W}tbl")
    assert len(tables) == 1
    rows = []
    for row in tables[0].findall(f"{W}tr"):
        rows.append([" ".join(_paragraph_text(p) for p in cell.findall(f"{W}p")) for cell in row.findall(f"{W}tc")])
    assert rows == [
        ["구분", "날짜", "수량"],
        ["샘플", "1월 5일", "10박스"],
        ["본 납품", "1월 8일", "50박스"],
    ]

    fonts = list(parts["styles"].iter(W + "rFonts"))
    assert any(node.get(W + "eastAsia") == "맑은 고딕" for node in fonts)
    assert any(node.get(W + "ascii") == "Malgun Gothic" for node in fonts)
    style_ids = {node.get(W + "styleId") for node in parts["styles"].iter(W + "style")}
    assert {"Normal", "Title", "Heading1", "Heading2", "Heading3", "ListParagraph"} <= style_ids
    formats = {node.get(W + "val") for node in parts["numbering"].iter(W + "numFmt")}
    assert {"bullet", "decimal"} <= formats

    reopened = extract_docx_text(raw)
    assert "납품 일정 안내문" in reopened
    assert "거래처 담당자님" in reopened
    assert "샘플 | 1월 5일 | 10박스" in reopened
    assert "본 납품 | 1월 8일 | 50박스" in reopened


def test_write_file_saves_docx_card_shows_name_folder_format_and_reopens(monkeypatch, tmp_path):
    pc = Changing(monkeypatch, tmp_path, "write", _write_steps(ANSWER))
    request = f"거래처에 보낼 납품 일정 안내문을 써서 {FOLDER}에 워드로 저장해 줘"
    first, before, second = _run_ask(pc, request, "네")
    assert first[1]["turn_status"] == "needs_confirmation"
    assert before["saved"] == [] and before["went"] == []
    assert f"`{PATH}` 파일을 저장할까요?" in first[0]
    assert "파일 이름: 납품 일정 안내문" in first[0]
    assert "폴더: 보고서" in first[0]
    assert "형식: 워드 문서(.docx)" in first[0]
    assert second is not None and second[1]["turn_status"] == "complete", second

    raw = (pc.disk / "납품 일정 안내문.docx").read_bytes()
    assert raw[:2] == b"PK"
    reopened = extract_docx_text(raw)
    assert "납품 일정 안내문" in reopened
    assert "본 납품 | 1월 8일 | 50박스" in reopened
    assert len(pc.saved) == 1 and pc.went_to() == [DESK]
    encoded = pc.saved[0].split("$payload = [Convert]::FromBase64String('")[1].split("'", 1)[0]
    assert hashlib.sha256(base64.b64decode(encoded)).hexdigest() == hashlib.sha256(raw).hexdigest()


def test_existing_same_name_docx_is_replaced_with_backup(monkeypatch, tmp_path):
    steps = [step("write", path=PATH, content=ANSWER)] * 4 + [DONE] * 4
    pc = Changing(monkeypatch, tmp_path, "write", steps)
    previous = b"previous non-word file"
    target = pc.disk / "납품 일정 안내문.docx"
    target.write_bytes(previous)
    snapshots = {}

    async def scene():
        async with pc.running():
            request = f"거래처에 보낼 납품 일정 안내문을 써서 {FOLDER}에 워드로 저장해 줘"
            first = await pc.ask(request)
            snapshots["first"] = (len(pc.saved), target.read_bytes())
            second = await pc.ask("네", first[1]["conversation_id"])
            snapshots["second"] = (len(pc.saved), target.read_bytes())
            third = await pc.ask("네", first[1]["conversation_id"])
            snapshots["third"] = len(pc.saved)
            return first, second, third

    first, second, third = asyncio.run(asyncio.wait_for(scene(), 120))
    assert first[1]["turn_status"] == "needs_confirmation" and snapshots["first"] == (0, previous)
    assert second[1]["turn_status"] == "needs_confirmation", second
    assert "같은 이름의 파일이 이미 있어요." in second[0] and PATH in second[0]
    assert snapshots["second"] == (1, previous)
    assert third[1]["turn_status"] == "complete", third
    raw = target.read_bytes()
    assert raw != previous and raw[:2] == b"PK"
    assert "납품 일정 안내문" in extract_docx_text(raw)
    assert "padiem-backup" in pc.saved[-1] and snapshots["third"] == 2


@pytest.mark.parametrize("name", ("안내문.pdf", "안내문.hwp", "안내문.hwpx", "안내문.pptx"))
def test_unsupported_format_offers_word_before_saving(monkeypatch, tmp_path, name):
    original = FOLDER + "/" + name
    suggested = FOLDER + "/안내문.docx"
    steps = [
        step("write", path=original, content=ANSWER),
        step("write", path=suggested, content=ANSWER),
        *[DONE] * 4,
    ]
    pc = Changing(monkeypatch, tmp_path, "write", steps)
    first, before, second = _run_ask(pc, f"`{original}`에 안내문을 저장해줘", "네")
    assert first[1]["turn_status"] == "needs_confirmation"
    assert before["saved"] == [] and before["went"] == []
    assert "만들 수 없어요" in first[0]
    assert f"대신 `{suggested}` 파일을 워드 문서(.docx)로 저장할까요?" in first[0]
    assert "파일 이름: 안내문" in first[0]
    assert "폴더: 보고서" in first[0]
    assert "형식: 워드 문서(.docx)" in first[0]
    assert second is not None and second[1]["turn_status"] == "complete", second
    assert not (pc.disk / name).exists()
    raw = (pc.disk / "안내문.docx").read_bytes()
    assert raw[:2] == b"PK"
    assert "납품 일정 안내문" in extract_docx_text(raw)
    assert len(pc.saved) == 1


@pytest.mark.parametrize("name, suggested, label", (
    ("안내문.doc", "안내문.docx", "워드 문서(.docx)"),
    ("안내문.xls", "안내문.xlsx", "엑셀 문서(.xlsx)"),
    ("안내문.ppt", "안내문.docx", "워드 문서(.docx)"),
    ("안내문.odt", "안내문.docx", "워드 문서(.docx)"),
    ("안내문.rtf", "안내문.docx", "워드 문서(.docx)"),
    ("안내문.zip", "안내문.docx", "워드 문서(.docx)"),
    ("안내문.png", "안내문.docx", "워드 문서(.docx)"),
    ("안내문.jpg", "안내문.docx", "워드 문서(.docx)"),
    ("안내문.mp3", "안내문.docx", "워드 문서(.docx)"),
))
def test_other_binary_write_formats_refuse_and_recommend_same_way(name, suggested, label):
    encoded, append, error = engine_files._file_write_content(
        {"op": "write", "path": FOLDER + "/" + name, "content": "안내문"}, None,
    )
    assert encoded is None and append is False and error is not None and error.status_code == 422
    body = error.body.decode("utf-8")
    assert "파일은 만들 수 없어요" in body
    assert FOLDER + "/" + suggested in body and label in body


@pytest.mark.parametrize("name", ("메모.txt", "메모.md", "표.csv", "안내.html", "자료.json"))
def test_plain_text_write_formats_still_write_as_before(name):
    content = "이름,값\n가,1\n" if name.endswith(".csv") else "새 글"
    encoded, append, error = engine_files._file_write_content(
        {"op": "write", "path": FOLDER + "/" + name, "content": content}, None,
    )
    assert error is None and append is False and encoded
    assert base64.b64decode(encoded).endswith(content.encode("utf-8"))


def test_xls_format_offers_xlsx_before_saving(monkeypatch, tmp_path):
    table = "| 업체 | 합계 |\n| --- | --- |\n| 가나상사 | 100 |"
    original = FOLDER + "/견적.xls"
    suggested = FOLDER + "/견적.xlsx"
    steps = [
        step("write", path=original, content=table),
        step("write", path=suggested, content=table),
        *[DONE] * 4,
    ]
    pc = Changing(monkeypatch, tmp_path, "write", steps)
    first, before, second = _run_ask(pc, f"`{original}`에 견적 표를 저장해줘", "네")
    assert first[1]["turn_status"] == "needs_confirmation" and before["saved"] == []
    assert "예전 엑셀 문서(.xls) 형식이라 만들 수 없어요" in first[0]
    assert f"대신 `{suggested}` 파일을 엑셀 문서(.xlsx)로 저장할까요?" in first[0]
    assert "파일 이름: 견적" in first[0] and "형식: 엑셀 문서(.xlsx)" in first[0]
    assert second is not None and second[1]["turn_status"] == "complete", second
    assert not (pc.disk / "견적.xls").exists()
    assert (pc.disk / "견적.xlsx").read_bytes()[:2] == b"PK"
    assert len(pc.saved) == 1
