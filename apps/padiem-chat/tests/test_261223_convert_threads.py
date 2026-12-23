"""한 회원이 문서 여러 개를 한꺼번에 변환해도 다른 회원의 저장이 기다리지 않는지 본다."""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import threading

import pytest

from _support.document_convert_routes import (
    build_client, open_job, pdf_bytes, run_item, upload, wait_item_terminal,
)
from app import document_convert_routes

pytestmark = pytest.mark.no_model

HOST_THREADS = 4


async def test_many_conversions_leave_the_hosts_shared_threads_free(monkeypatch):
    monkeypatch.setattr(document_convert_routes, "PDFMD_NEW_WORK_DISABLED", False)
    asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(HOST_THREADS))
    real = document_convert_routes.convert_pdf_to_markdown
    started, release = threading.Event(), threading.Event()

    def slow(*args, **kwargs):
        started.set()
        assert release.wait(10)
        return real(*args, **kwargs)

    monkeypatch.setattr(document_convert_routes, "convert_pdf_to_markdown", slow)
    client, _app = await build_client()
    try:
        job_id = await open_job(client)
        items = []
        for index in range(HOST_THREADS + 1):
            created = await upload(
                client, job_id, pdf_bytes(texts=["page"]), name=f"f{index}.pdf")
            items.append(created.json()["items"][0]["id"])
        try:
            for item_id in items:
                assert (await run_item(client, item_id)).status_code == 202
            while not started.is_set():
                await asyncio.sleep(0.005)
            await asyncio.sleep(0.05)
            # DB 저장과 파일 저장이 쓰는 공용 스레드: 변환이 다 차지하면 여기서 멈춘다.
            assert await asyncio.wait_for(asyncio.to_thread(lambda: "saved"), 2) == "saved"
        finally:
            release.set()
        for item_id in items:
            assert (await wait_item_terminal(client, item_id))["status"] == "reviewed"
    finally:
        await client.aclose()
