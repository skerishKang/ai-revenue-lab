"""한 회원의 큰 문서를 읽는 동안에도 서버가 다른 요청에 답하는지 본다."""
from __future__ import annotations

import asyncio
import io
import threading

import pytest
from openpyxl import Workbook
from padiem_ai_core.document_normalization import (
    DocumentNormalizationError, read_xlsx_table,
)

from app import binary_documents, document_read_threads
from app.document_read_threads import parse_document_off_loop, read_document_off_loop
from app.util_excel_routes import XLSX_MEDIA_TYPE

pytestmark = pytest.mark.no_model


def _xlsx() -> bytes:
    book = Workbook()
    book.active.append(["이름", "값"])
    book.active.append(["가", 1])
    stream = io.BytesIO()
    book.save(stream)
    return stream.getvalue()


def _attachment() -> dict:
    return {"type": "document", "name": "표.xlsx", "media_type": XLSX_MEDIA_TYPE,
            "raw_bytes": _xlsx()}


async def test_the_server_keeps_answering_while_an_attachment_is_read(monkeypatch):
    real = document_read_threads.parse_binary_document_via_authority
    reading, others_ran = threading.Event(), threading.Event()

    def slow(**arguments):
        reading.set()
        # 읽기가 이벤트 루프를 잡고 있으면 아래 신호는 영영 오지 않는다.
        assert others_ran.wait(5), "문서를 읽는 동안 서버의 다른 일이 돌지 못했다"
        return real(**arguments)

    monkeypatch.setattr(document_read_threads, "parse_binary_document_via_authority", slow)
    attachment = asyncio.create_task(
        binary_documents.parse_binary_document_item_async(_attachment()))
    while not reading.is_set():
        await asyncio.sleep(0.005)
    others_ran.set()
    assert "가" in (await attachment).text


async def test_reads_use_their_own_threads():
    """공용 스레드 묶음에는 모든 회원의 DB 저장이 함께 있다."""
    name = await read_document_off_loop(lambda: threading.current_thread().name)
    assert name.startswith("document-read")


async def test_a_refused_document_still_answers_with_its_own_code():
    with pytest.raises(DocumentNormalizationError):
        await parse_document_off_loop(name="표.xlsx", media_type=XLSX_MEDIA_TYPE, payload=b"PK\x03\x04no")


async def test_the_excel_table_read_answers_the_same_off_the_loop():
    arguments = dict(name="표.xlsx", media_type=XLSX_MEDIA_TYPE, payload=_xlsx(), sheet_index=0)
    assert await read_document_off_loop(read_xlsx_table, **arguments) == read_xlsx_table(**arguments)
