import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from _support.document_convert_routes import INTRUDER, OWNER, FakeD1, MemoryR2, build_client, open_job, pdf_bytes, run_item, upload
from app.document_convert_store import markdown_object_key, scan_page_image_key, scan_page_markdown_key

BASE = "/api/document-conversions"


@pytest.mark.asyncio
async def test_trashing_bundle_does_not_delete_original():
    """Local SQLite contains only synthetic data; objects stay in memory."""
    d1, objects = FakeD1(), MemoryR2()
    client, app = await build_client(d1=d1, r2=objects)
    app.state.pdfmd_com2_ready = True
    async with client:
        job = await open_job(client)
        created = await upload(client, job, pdf_bytes(texts=["test PDF"]), name="test.pdf")
        assert created.status_code == 201
        before = dict(objects.objects)
        assert before
        assert (await client.delete(f"{BASE}/{job}")).status_code == 200
        assert objects.objects == before
        assert (await client.get(f"{BASE}/{job}")).status_code == 404


@pytest.mark.asyncio
async def test_item_and_bundle_restore_keep_independent_delete_state():
    d1, objects = FakeD1(), MemoryR2()
    client, app = await build_client(d1=d1, r2=objects)
    app.state.pdfmd_com2_ready = True
    async with client:
        job = await open_job(client)
        pdf = pdf_bytes(texts=["test PDF"])
        created = await upload(client, job, pdf, name="individual.pdf")
        item = created.json()["items"][0]["id"]
        url = f"{BASE}/items/{item}"
        assert (await client.delete(url)).json()["job"]["item_count"] == 0
        assert (await client.get(f"{url}/original")).status_code == 404
        assert (await client.get(BASE)).json()["jobs"] == []
        assert (await client.delete(f"{BASE}/{job}")).status_code == 200
        trash = (await client.get(f"{BASE}/trash")).json()
        assert [entry["id"] for entry in trash["jobs"]] == [job]
        assert not trash["items"]
        assert (await client.post(f"{url}/restore")).status_code == 404
        assert (await client.post(f"{BASE}/{job}/restore")).status_code == 204
        assert (await client.get(url)).status_code == 404
        assert [entry["id"] for entry in (await client.get(f"{BASE}/trash")).json()["items"]] == [item]
        assert (await client.post(f"{url}/restore")).status_code == 204
        assert (await client.get(f"{url}/original")).content == pdf
        assert (await client.get(BASE)).json()["jobs"][0]["item_count"] == 1


@pytest.mark.asyncio
async def test_ambiguous_purge_keeps_claim_and_retries_without_restoring():
    class InterruptedDelete(MemoryR2):
        fail_once = True

        async def delete(self, key):
            await super().delete(key)
            if self.fail_once:
                self.fail_once = False
                raise TimeoutError

    d1, objects = FakeD1(), InterruptedDelete()
    client, app = await build_client(d1=d1, r2=objects)
    intruder, _ = await build_client(d1=d1, r2=objects, user_id=INTRUDER)
    app.state.pdfmd_com2_ready = True
    async with client, intruder:
        job = await open_job(client)
        created = await upload(client, job, pdf_bytes(texts=["test PDF"]), name="test.pdf")
        item = created.json()["items"][0]["id"]
        url = f"{BASE}/items/{item}"
        assert (await client.delete(url)).status_code == 200
        assert (await intruder.post(f"{url}/restore")).status_code == 404
        assert (await intruder.delete(f"{url}/permanent")).status_code == 404
        assert (await intruder.get(f"{BASE}/trash")).json() == {"jobs": [], "items": []}
        assert objects.objects
        ledger = app.state.document_convert_store
        await ledger.ensure_scan_pages(OWNER, item, [(1, "scan")])
        for key in (markdown_object_key(OWNER, job, item), scan_page_image_key(OWNER, job, item, 1),
                    scan_page_markdown_key(OWNER, job, item, 1)):
            await objects.put(key, b"staged")
        assert (await client.delete(f"{url}/permanent")).status_code == 503
        items = (await client.get(f"{BASE}/trash")).json()["items"]
        assert items[0]["id"] == item and items[0]["purging_at"]
        assert (await client.post(f"{url}/restore")).status_code == 404
        assert (await client.delete(f"{BASE}/{job}")).status_code == 200
        counts = await ledger.trash.expire(objects, batch_size=10, dry_run=False)
        assert counts == {"jobs": 0, "items": 1, "failed": 0}
        assert not objects.objects
        assert not d1.conn.execute("SELECT 1 FROM document_convert_items WHERE id=?", (item,)).fetchone()


@pytest.mark.asyncio
async def test_expiry_dry_run_and_exact_cutoff():
    d1, objects = FakeD1(), MemoryR2()
    client, app = await build_client(d1=d1, r2=objects)
    app.state.pdfmd_com2_ready = True
    async with client:
        old, recent = [await open_job(client) for _ in range(2)]
        for job in (old, recent):
            assert (await upload(client, job, pdf_bytes(texts=["test PDF"]), name="test.pdf")).status_code == 201
            assert (await client.delete(f"{BASE}/{job}")).status_code == 200
        now = datetime.now(timezone.utc)
        d1.conn.execute("UPDATE document_convert_jobs SET deleted_at=? WHERE id=?",
                        ((now - timedelta(days=30)).isoformat(), old))
        trash = app.state.document_convert_store.trash
        assert await trash.expire(objects, batch_size=10, dry_run=True, now=now) == {"jobs": 1, "items": 0, "failed": 0}
        assert len(objects.objects) == 2
        assert await trash.expire(objects, batch_size=10, dry_run=False, now=now) == {"jobs": 1, "items": 0, "failed": 0}
        assert len(objects.objects) == 1
        assert all(recent in key for key in objects.objects)
        assert (await client.post(f"{BASE}/{recent}/restore")).status_code == 204


@pytest.mark.asyncio
async def test_legacy_schema_serves_reads_without_falling_back_to_immediate_delete():
    d1, objects = FakeD1(trash=False), MemoryR2()
    client, app = await build_client(d1=d1, r2=objects)
    app.state.pdfmd_com2_ready = True
    async with client:
        job = await open_job(client)
        pdf = pdf_bytes(texts=["test PDF"])
        item = (await upload(client, job, pdf, name="test.pdf")).json()["items"][0]["id"]
        assert (await client.get(BASE)).json()["jobs"][0]["id"] == job
        assert (await client.get(f"{BASE}/{job}")).json()["items"][0]["id"] == item
        assert (await client.delete(f"{BASE}/{job}")).status_code == 503
        assert (await client.get(f"{BASE}/items/{item}/original")).content == pdf


@pytest.mark.asyncio
async def test_delayed_upload_reserves_its_key_and_blocks_bundle_trash():
    entered, resume = asyncio.Event(), asyncio.Event()

    class PausedPut(MemoryR2):
        async def put(self, key, body, **kwargs):
            entered.set()
            await resume.wait()
            await super().put(key, body, **kwargs)

    d1, objects = FakeD1(), PausedPut()
    client, app = await build_client(d1=d1, r2=objects)
    app.state.pdfmd_com2_ready = True
    async with client:
        job = await open_job(client)
        pending = asyncio.create_task(upload(client, job, pdf_bytes(texts=["test PDF"]), name="test.pdf"))
        try:
            await asyncio.wait_for(entered.wait(), timeout=5)
            assert (await client.get(f"{BASE}/{job}")).json()["items"] == []
            assert (await client.delete(f"{BASE}/{job}")).status_code == 409
        finally:
            resume.set()
            result = await pending
        assert result.status_code == 201
        assert (await client.delete(f"{BASE}/{job}")).status_code == 200
        assert (await client.delete(f"{BASE}/{job}/permanent")).status_code == 204
        assert not objects.objects


@pytest.mark.asyncio
async def test_upload_timeout_after_put_leaves_a_durable_cleanup_record():
    class InterruptedPut(MemoryR2):
        async def put(self, key, body, **kwargs):
            await super().put(key, body, **kwargs)
            raise TimeoutError

    d1, objects = FakeD1(), InterruptedPut()
    client, app = await build_client(d1=d1, r2=objects)
    app.state.pdfmd_com2_ready = True
    async with client:
        job = await open_job(client)
        assert (await upload(client, job, pdf_bytes(texts=["test PDF"]), name="test.pdf")).status_code == 503
        assert objects.objects
        assert (await client.get(f"{BASE}/{job}")).json()["items"] == []
        assert (await client.get(f"{BASE}/trash")).json()["items"] == []
        ledger = app.state.document_convert_store
        assert await ledger.trash.expire(objects, batch_size=10, dry_run=False) == {"jobs": 0, "items": 1, "failed": 0}
        assert not objects.objects


@pytest.mark.asyncio
async def test_ambiguous_completion_does_not_erase_trashed_markdown(monkeypatch):
    d1, objects = FakeD1(), MemoryR2()
    client, app = await build_client(d1=d1, r2=objects)
    app.state.pdfmd_com2_ready = True
    async with client:
        job = await open_job(client)
        created = await upload(client, job, pdf_bytes(texts=["recoverable Markdown"]), name="test.pdf")
        item = created.json()["items"][0]["id"]
        completed = asyncio.Event()
        ledger = app.state.document_convert_store
        complete = ledger.complete_item

        async def commit_then_lose_reply(*args, **kwargs):
            await complete(*args, **kwargs)
            if kwargs["markdown_key"]:
                result = await client.delete(f"{BASE}/{job}")
                assert result.status_code == 200
                completed.set()
                raise TimeoutError

        monkeypatch.setattr(ledger, "complete_item", commit_then_lose_reply)
        assert (await run_item(client, item)).status_code == 202
        await asyncio.wait_for(completed.wait(), timeout=5)
        assert (await client.post(f"{BASE}/{job}/restore")).status_code == 204
        assert (await client.get(f"{BASE}/{job}")).json()["job"]["status"] == "reviewed"
        result = await client.get(f"{BASE}/items/{item}/markdown")
        assert result.status_code == 200
        assert "recoverable Markdown" in result.text
