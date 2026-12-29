"""Failed scan conversion retry and the administrator scan-read journey."""
from __future__ import annotations

import asyncio
import json
import threading
from types import SimpleNamespace

import pytest

from app import document_convert_routes as routes
from app import pdfmd_scan_ocr as ocr
from app import tier_order_runtime
from app.document_convert_scan import (
    ERROR_FAILURE_THRESHOLD,
)
from app.document_convert_store import markdown_object_key
from app.pdfmd_scan_ocr import PAGE_KIND_SCAN, ScanPage
from app.usage_gate import UsageDecision
from _support.document_convert_routes import (
    FakeD1,
    MemoryR2,
    build_client,
    open_job,
    pdf_bytes,
    run_item,
    upload,
    wait_item_terminal,
)

MODEL = "synthetic-scan/model"
PROOF_SECRET = "synthetic-scan-proof-" + "s" * 24
BASE_MARKDOWN = "<!-- padiem:page 1 -->\nbase one\n"


@pytest.fixture(autouse=True)
def _allowed_new_work(monkeypatch):
    monkeypatch.setattr(routes, "PDFMD_NEW_WORK_DISABLED", False)


def _plan() -> SimpleNamespace:
    page = ScanPage(
        number=1, kind=PAGE_KIND_SCAN, text_characters=0,
        image_jpeg=b"\xff\xd8\xff" + b"synthetic-image",
    )
    return SimpleNamespace(page_count=1, scan_pages=(page,))


def _base_result() -> SimpleNamespace:
    return SimpleNamespace(
        markdown=BASE_MARKDOWN, page_count=1, public_dict=lambda: {},
    )


def _failure() -> tuple[int, bytes]:
    return 503, json.dumps({"error": {"code": "upstream_unavailable"}}).encode()


def _success(content: str, model: str = MODEL) -> tuple[int, bytes]:
    return 200, json.dumps({
        "model": model,
        "choices": [{"message": {"content": content}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 18},
    }).encode()


async def _scan_client(monkeypatch, opener):
    monkeypatch.setenv("PADIEM_PDFMD_SCAN_OCR_ENABLED", "true")
    monkeypatch.setenv("PADIEM_B14_SERVICE_PROOF_SECRET", PROOF_SECRET)
    monkeypatch.delenv("PADIEM_CHAT_SCAN_READ_ENABLED", raising=False)
    d1 = FakeD1()
    r2 = MemoryR2()
    client, app = await build_client(d1=d1, r2=r2)

    async def model_for(request, grade):
        return MODEL

    monkeypatch.setattr(routes, "b66_grade_model_id_for_request", model_for)
    monkeypatch.setattr(routes, "b66_grade_image_model_ids", lambda grade: ())
    monkeypatch.setattr(routes, "plan_scan_pages", lambda **kwargs: _plan())
    monkeypatch.setattr(routes, "convert_pdf_to_markdown", lambda **kwargs: _base_result())
    monkeypatch.setattr(ocr, "_urlopen", opener)
    return client, app, d1, r2


async def _failed_scan(monkeypatch, opener):
    client, app, d1, r2 = await _scan_client(monkeypatch, opener)
    job_id = await open_job(client)
    created = await upload(
        client, job_id, pdf_bytes(texts=[""]), name="scan.pdf",
    )
    assert created.status_code == 201, created.text
    item_id = created.json()["items"][0]["id"]
    assert (await run_item(client, item_id)).status_code == 202
    failed = await wait_item_terminal(client, item_id)
    assert failed["status"] == "failed"
    assert failed["error_code"] == ERROR_FAILURE_THRESHOLD
    assert failed["has_markdown"] is True
    return client, app, d1, r2, job_id, item_id


def _markdown(client, item_id: str):
    return client.get(f"/api/document-conversions/items/{item_id}/markdown")


def _detail(client, item_id: str):
    return client.get(f"/api/document-conversions/items/{item_id}")


async def _scan_rows(d1: FakeD1, item_id: str) -> list[dict]:
    return [dict(row) for row in d1.conn.execute(
        "SELECT page_number, status, attempts, error_code, markdown_key, completed_at "
        "FROM document_convert_scan_pages WHERE item_id = ? ORDER BY page_number",
        (item_id,),
    ).fetchall()]


@pytest.mark.asyncio
async def test_failed_scan_retry_starts_from_beginning_and_finishes(monkeypatch):
    responses = [_failure(), _success("새 판독 글")]
    calls: list[dict] = []

    def opener(request, _timeout):
        calls.append(json.loads(request.data.decode("utf-8")))
        return responses.pop(0)

    client, app, d1, r2, job_id, item_id = await _failed_scan(monkeypatch, opener)
    try:
        retry = await run_item(client, item_id)
        assert retry.status_code == 202, retry.text
        assert retry.json()["item"]["status"] == "working"
        assert retry.json()["item"]["has_markdown"] is False
        ran = await wait_item_terminal(client, item_id)
        assert ran["status"] == "reviewed"
        assert ran["has_markdown"] is True
        assert ran["error_code"] is None
        downloaded = await _markdown(client, item_id)
        assert downloaded.status_code == 200
        assert "새 판독 글" in downloaded.text
        assert "base one" not in downloaded.text
        assert [row["status"] for row in await _scan_rows(d1, item_id)] == ["ok"]
        assert len(calls) == 2
        assert r2.objects[markdown_object_key(
            "usr_" + "a" * 32, job_id, item_id)].decode("utf-8").find("새 판독 글") >= 0
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_failed_scan_retry_can_fail_again_and_be_clicked_again(monkeypatch):
    responses = [_failure(), _failure(), _success("세 번째에 읽음")]
    calls: list[int] = []

    def opener(request, _timeout):
        calls.append(1)
        return responses.pop(0)

    client, app, d1, r2, job_id, item_id = await _failed_scan(monkeypatch, opener)
    try:
        first_retry = await run_item(client, item_id)
        assert first_retry.status_code == 202, first_retry.text
        failed_again = await wait_item_terminal(client, item_id)
        assert failed_again["status"] == "failed"
        assert failed_again["error_code"] == ERROR_FAILURE_THRESHOLD
        assert failed_again["has_markdown"] is True

        second_retry = await run_item(client, item_id)
        assert second_retry.status_code == 202, second_retry.text
        ran = await wait_item_terminal(client, item_id)
        assert ran["status"] == "reviewed"
        assert "세 번째에 읽음" in (await _markdown(client, item_id)).text
        assert len(calls) == 3
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_two_retry_clicks_run_the_conversion_once(monkeypatch):
    entered = threading.Event()
    release = threading.Event()
    calls = {"count": 0}

    def opener(request, _timeout):
        calls["count"] += 1
        if calls["count"] == 1:
            return _failure()
        entered.set()
        release.wait(5)
        return _success("한 번만 읽음")

    responses = None
    client, app, d1, r2, job_id, item_id = await _failed_scan(monkeypatch, opener)
    try:
        first, second = await asyncio.gather(
            run_item(client, item_id), run_item(client, item_id),
        )
        assert first.status_code == 202 and second.status_code == 202
        deadline = asyncio.get_event_loop().time() + 5
        while not entered.is_set():
            assert asyncio.get_event_loop().time() < deadline
            await asyncio.sleep(0.01)
        release.set()
        ran = await wait_item_terminal(client, item_id)
        assert ran["status"] == "reviewed"
        assert calls["count"] == 2  # one failed first run + one successful retry
        assert "한 번만 읽음" in (await _markdown(client, item_id)).text
    finally:
        release.set()
        await client.aclose()


@pytest.mark.asyncio
async def test_finished_scan_item_run_keeps_returning_200_without_restart(monkeypatch):
    responses = [_success("처음 읽음")]
    calls: list[int] = []

    def opener(request, _timeout):
        calls.append(1)
        return responses.pop(0)

    client, app, d1, r2 = await _scan_client(monkeypatch, opener)
    try:
        job_id = await open_job(client)
        created = await upload(
            client, job_id, pdf_bytes(texts=[""]), name="scan.pdf",
        )
        item_id = created.json()["items"][0]["id"]
        assert (await run_item(client, item_id)).status_code == 202
        ran = await wait_item_terminal(client, item_id)
        assert ran["status"] == "reviewed"

        again = await run_item(client, item_id)
        assert again.status_code == 200
        assert again.json()["item"]["status"] == "reviewed"
        assert len(calls) == 1
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_retry_refused_by_daily_limit_leaves_the_failed_item_unchanged(monkeypatch):
    responses = [_failure()]

    def opener(request, _timeout):
        return responses.pop(0)

    client, app, d1, r2, job_id, item_id = await _failed_scan(monkeypatch, opener)
    try:
        before_item = (await _detail(client, item_id)).json()
        before_job = (await client.get(f"/api/document-conversions/{job_id}")).json()
        before_rows = await _scan_rows(d1, item_id)
        before_objects = dict(r2.objects)

        class _Deny:
            async def authorize_conversion(self, *, user_id, grade):
                return UsageDecision(
                    allowed=False, code="conversion_quota_exhausted",
                    status_code=429, subject_type="user", bucket_type="conversion_day",
                    count=1, limit=1,
                )

        app.state.usage_gate = _Deny()
        app.state.usage_gate_enforced = True
        refused = await run_item(client, item_id)
        assert refused.status_code == 429
        assert refused.json()["error"]["code"] == "conversion_quota_exhausted"
        assert (await _detail(client, item_id)).json() == before_item
        assert (await client.get(f"/api/document-conversions/{job_id}")).json() == before_job
        assert await _scan_rows(d1, item_id) == before_rows
        assert r2.objects == before_objects
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_retry_refused_by_page_limit_leaves_the_failed_item_unchanged(monkeypatch):
    responses = [_failure()]

    def opener(request, _timeout):
        return responses.pop(0)

    client, app, d1, r2, job_id, item_id = await _failed_scan(monkeypatch, opener)
    try:
        before_item = (await _detail(client, item_id)).json()
        before_job = (await client.get(f"/api/document-conversions/{job_id}")).json()
        monkeypatch.setattr(routes, "_conversion_policy_value", lambda *args: 0)
        refused = await run_item(client, item_id)
        assert refused.status_code == 422
        assert refused.json()["error"]["code"] == "document_page_limit"
        assert (await _detail(client, item_id)).json() == before_item
        assert (await client.get(f"/api/document-conversions/{job_id}")).json() == before_job
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_text_pdf_failure_and_retry_still_work(monkeypatch):
    monkeypatch.delenv("PADIEM_PDFMD_SCAN_OCR_ENABLED", raising=False)
    client, app = await build_client()
    calls = {"count": 0}

    def convert(**_kwargs):
        calls["count"] += 1
        if calls["count"] == 1:
            raise RuntimeError("conversion failed once")
        return SimpleNamespace(
            markdown="<!-- padiem:page 1 -->\n글자 본문\n",
            page_count=1,
            public_dict=lambda: {},
        )

    monkeypatch.setattr(routes, "convert_pdf_to_markdown", convert)
    try:
        job_id = await open_job(client)
        created = await upload(
            client, job_id, pdf_bytes(texts=["text page"]), name="text.pdf",
        )
        item_id = created.json()["items"][0]["id"]
        assert (await run_item(client, item_id)).status_code == 202
        failed = await wait_item_terminal(client, item_id)
        assert failed["status"] == "failed"
        assert failed["error_code"] == "convert_failed"

        retry = await run_item(client, item_id)
        assert retry.status_code == 202, retry.text
        ran = await wait_item_terminal(client, item_id)
        assert ran["status"] == "reviewed"
        assert "글자 본문" in (await _markdown(client, item_id)).text
        assert calls["count"] == 2
    finally:
        await client.aclose()


# ---------------------------------------------------------------- administrator

class _AdminMemberStore:
    async def is_google_admin(self, user_id):
        return True

    async def runtime_access(self, user_id):
        return {"status": "approved", "tier": "FREE"}


class _OrderSource:
    async def fetch(self) -> dict:
        return {
            "ok": True,
            "effective": {
                grade: {
                    "order": [f"synthetic-scan/{grade}-text"],
                    "image_order": [f"synthetic-scan/{grade}-image"],
                }
                for grade in ("free", "plus", "pro", "max", "admin")
            },
        }


@pytest.mark.asyncio
async def test_admin_scan_pdf_goes_from_grade_to_served_model_check(monkeypatch):
    monkeypatch.setenv("PADIEM_PDFMD_SCAN_OCR_ENABLED", "true")
    monkeypatch.setenv("PADIEM_B14_SERVICE_PROOF_SECRET", PROOF_SECRET)
    monkeypatch.delenv("PADIEM_CHAT_SCAN_READ_ENABLED", raising=False)
    tier_order_runtime.reset()
    r2 = MemoryR2()
    client, app = await build_client(r2=r2)
    app.state.b66_member_admin_store = _AdminMemberStore()
    app.state.b14_tier_order_source = _OrderSource()
    requests: list[dict] = []

    def provider(request, _timeout):
        payload = json.loads(request.data.decode("utf-8"))
        requests.append(payload)
        return _success("관리자 판독 글", model="synthetic-scan/admin-image")

    monkeypatch.setattr(ocr, "_urlopen", provider)
    try:
        job_id = await open_job(client)
        created = await upload(
            client, job_id, pdf_bytes(texts=[""]), name="admin-scan.pdf",
        )
        item_id = created.json()["items"][0]["id"]
        started = await run_item(client, item_id)
        assert started.status_code == 202, started.text
        ran = await wait_item_terminal(client, item_id)
        assert ran["status"] == "reviewed", ran
        assert ran["has_markdown"] is True
        assert "관리자 판독 글" in (await _markdown(client, item_id)).text
        assert requests and requests[0]["business14"] == {"product_tier": "admin"}
        assert "reasoning_effort" not in requests[0]
    finally:
        tier_order_runtime.reset()
        await client.aclose()
