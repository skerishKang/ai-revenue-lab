"""Durable output transfer through the real queue RPC, without a listening socket."""
from __future__ import annotations

import asyncio
import base64
from contextlib import redirect_stdout
import hashlib
import json
import logging
import os
from pathlib import Path
import subprocess
import sys
import threading
import tracemalloc
from types import SimpleNamespace

import pytest
from starlette.requests import Request

QUEUE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(QUEUE))
sys.path.insert(0, str(QUEUE.parent / "padiem-chat"))

from app.queue_store_proxy import QueueForwardingHistoryStore, QueueUnavailable
from internal_store import QUEUE_SERVICE_SECRET_HEADER, make_internal_handler
import pc_output_store as output_fs
from pc_output_store import PC_OUTPUT_METHODS, PcOutputStore
from padiem_ai_core.output_store import PC_OUTPUT_PART_BYTES


OWNER = dict(user_id="fixture-user", subject_id="fixture-subject",
             run_id="fixture-run", device_id="fixture-device")
SERVICE_PROOF = "test-queue-only-service-proof"
_MEMORY_PEAK_LIMIT = 3_000_000


def _proxy(store):
    handler = make_internal_handler(
        state=store, service_secret=SERVICE_PROOF,
        resolvers={method: lambda state: state for method in PC_OUTPUT_METHODS},
    )
    class Client:
        async def call(self, method, **arguments):
            body = json.dumps({"method": method, "arguments": arguments}).encode("utf-8")
            assert len(body) < 1_000_000

            async def receive():
                return {"type": "http.request", "body": body}

            headers = [(QUEUE_SERVICE_SECRET_HEADER.lower().encode(), SERVICE_PROOF.encode()),
                       (b"content-length", str(len(body)).encode())]
            response = await handler(Request({"type": "http", "headers": headers}, receive))
            wire = json.loads(response.body)
            if response.status_code != 200:
                raise QueueUnavailable(wire["error"]["code"])
            return wire["result"]

    return QueueForwardingHistoryStore(SimpleNamespace(), Client())


def _metadata(data):
    return {"source": "pc_tool", "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}


async def _append(store, upload_id, offset, data):
    return await store.append_pc_output(
        **OWNER, upload_id=upload_id, offset=offset, data=base64.b64encode(data).decode("ascii"))


def _memory_logger_counts():
    root = logging.getLogger()
    counts = {"root": len(root.handlers)}
    for name in ("asyncio", "app", "app.queue_store_proxy", "internal_store", "pc_output_store"):
        logger = root.manager.loggerDict.get(name)
        counts[name] = len(logger.handlers) if isinstance(logger, logging.Logger) else 0
    return counts


def _memory_failure_details(snapshot, thread_names, logger_counts):
    lines = [
        f"threads at start: {thread_names!r}",
        "logger handlers at start: " + ", ".join(f"{name}={count}" for name, count in logger_counts.items()),
        "top live allocations at end (up to 15):",
    ]
    root = QUEUE.parents[1]
    for stat in snapshot.statistics("lineno")[:15]:
        frame = stat.traceback[0]
        path = Path(frame.filename)
        label = path.relative_to(root).as_posix() if path.is_relative_to(root) else path.name
        lines.append(f"  {label}:{frame.lineno}: {stat.size} bytes")
    return "\n".join(lines)


def _measure_nine_megabyte_transfer(tmp_path):
    text = "head\n" + "01234\n" * 1_500_000 + "tail\n"
    size = len(text)  # All ASCII, so the existing read RPC can use fixed offsets.
    expected = hashlib.sha256(text.encode("utf-8")).digest()
    assert size > 8_000_000
    job = "dsp_" + "1" * 32

    async def dispatch_pin(*, user_id, dispatch_id):
        assert user_id == OWNER["user_id"] and dispatch_id == job
        return {"run_id": OWNER["run_id"], "device_id": OWNER["device_id"], "state": "done",
                "result_bytes": size, "result_sha256": expected.hex()}

    history = SimpleNamespace(get_pc_output_dispatch_for_owner=dispatch_pin)

    async def transfer():
        proxy = _proxy(PcOutputStore(tmp_path, history_store=history))
        ref = await proxy.store_pc_output(**OWNER, dispatch_id=job, content=text)
        assert ref["size"] == size and ref["truncated"]
        assert ref["head"].startswith("head\n") and ref["tail"].endswith("tail\n")
        # Recreate the queue and the Chat proxy before reading back the file.
        proxy = _proxy(PcOutputStore(tmp_path, history_store=history))
        digest = hashlib.sha256()
        count = 0
        for offset in range(0, size, PC_OUTPUT_PART_BYTES):
            length = min(size - offset, PC_OUTPUT_PART_BYTES)
            page = await proxy.read_pc_output(**OWNER, handle=ref["handle"], offset=offset, length=length)
            block = page["content"].encode("utf-8")
            assert page["offset"] == offset and len(block) == length
            digest.update(block)
            count += len(block)
        assert count == size and digest.digest() == expected
        assert await proxy.store_pc_output(**OWNER, dispatch_id=job, content=text) == ref

    thread_names = tuple(thread.name for thread in threading.enumerate())
    logger_counts = _memory_logger_counts()
    details = None
    tracemalloc.start()
    try:
        asyncio.run(asyncio.wait_for(transfer(), timeout=45))
        peak = tracemalloc.get_traced_memory()[1]
        # The snapshot is taken after reading the peak and only for a failure.
        if peak >= _MEMORY_PEAK_LIMIT:
            details = _memory_failure_details(tracemalloc.take_snapshot(), thread_names, logger_counts)
    finally:
        tracemalloc.stop()
    if details is not None:
        print(details, file=sys.stderr)
    return {"extra_peak": peak, "output_size": size}


def test_nine_megabytes_store_and_read_through_rpc_with_bounded_memory(tmp_path):
    # Prior tests can expand CPython's process-wide intern table during tracing.
    # Measure the same transfer in a fresh interpreter, not a warmed pytest process.
    env = os.environ.copy()
    # Direct script execution must retain assertions and start tracing only in the probe.
    env.pop("PYTHONOPTIMIZE", None)
    env.pop("PYTHONTRACEMALLOC", None)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONPATH"] = str(QUEUE.parents[1] / "packages" / "padiem-ai-core")
    child = subprocess.run(
        [sys.executable, str(Path(__file__).resolve()), str(tmp_path)],
        env=env, capture_output=True, encoding="utf-8", timeout=60,
    )
    assert child.returncode == 0, child.stderr
    result = json.loads(child.stdout)
    peak, size = result["extra_peak"], result["output_size"]
    print(f"extra peak {peak} bytes for output size {size}")
    assert peak < _MEMORY_PEAK_LIMIT, (
        f"extra peak {peak} bytes for output size {size}\n" + child.stderr
    )


def test_upload_resumes_after_data_write_without_checkpoint(tmp_path, monkeypatch):
    async def transfer():
        original = "aa한🙂-end".encode("utf-8")
        meta = _metadata(original)
        store = PcOutputStore(tmp_path)
        upload_id = (await store.begin_pc_output(**OWNER, **meta))["upload_id"]
        assert await _append(store, upload_id, 0, original[:3]) == {"offset": 3}

        write_state = output_fs.write_output_state

        def lose_checkpoint(path, record):
            if path.suffix == ".json" and record.get("offset") == 7:
                raise OSError("fixture interrupted before checkpoint")
            write_state(path, record)

        with monkeypatch.context() as patch:
            patch.setattr(output_fs, "write_output_state", lose_checkpoint)
            with pytest.raises(OSError, match="before checkpoint"):
                await _append(store, upload_id, 3, b"xxxx")
        staged = next(tmp_path.glob("uploads/*/*.part"))
        assert staged.stat().st_size == 7
        assert json.loads(staged.with_suffix(".json").read_text(encoding="utf-8"))["offset"] == 3

        store = PcOutputStore(tmp_path)
        assert await store.begin_pc_output(**OWNER, **meta) == {"upload_id": upload_id, "offset": 3}
        for offset, content in ((2, original[2:5]), (4, original[4:6])):
            with pytest.raises(ValueError, match="offset mismatch"):
                await _append(store, upload_id, offset, content)
        with pytest.raises(ValueError, match="part mismatch"):
            await _append(store, upload_id, 0, b"xyz")
        assert await _append(store, upload_id, 0, original[:3]) == {"offset": 3}
        with pytest.raises(ValueError, match="integrity"):
            await store.finish_pc_output(**OWNER, upload_id=upload_id)

        def remaining(offset):
            assert offset == 3  # Within the first Korean character, in byte space.
            yield original[offset:]

        proxy = _proxy(store)
        ref = await proxy.store_pc_output_parts(**OWNER, parts_at=remaining, **meta)
        assert ref["size"] == len(original) and ref["head"].encode("utf-8") == original
        assert await _append(store, upload_id, 0, original[:3]) == {"offset": 3}
        with pytest.raises(ValueError, match="part mismatch"):
            await _append(store, upload_id, 0, b"xyz")
        assert next(tmp_path.glob("outputs/*/*.bin")).stat().st_size == len(original)

    asyncio.run(asyncio.wait_for(transfer(), timeout=10))


def test_restart_after_verified_rename_recovers_same_output_handle(tmp_path, monkeypatch):
    async def transfer():
        original = b"verified staged output"
        meta = _metadata(original)
        store = PcOutputStore(tmp_path)
        upload = await store.begin_pc_output(**OWNER, **meta)
        upload_id = upload["upload_id"]
        await _append(store, upload_id, 0, original)
        def stop_before_deferred_receipts(*args):
            raise OSError("fixture interrupted after rename")

        with monkeypatch.context() as patch:
            patch.setattr(store, "_schedule_finish_receipts", stop_before_deferred_receipts)
            with pytest.raises(OSError, match="after rename"):
                await store.finish_pc_output(**OWNER, upload_id=upload_id)
        assert not list(tmp_path.glob("uploads/*/*.part"))
        assert len(list(tmp_path.glob("outputs/*/*.bin"))) == 1

        store = PcOutputStore(tmp_path)
        assert await store.begin_pc_output(**OWNER, **meta) == {
            "upload_id": upload_id, "offset": len(original),
        }
        ref = await store.finish_pc_output(**OWNER, upload_id=upload_id)
        assert ref["handle"] == upload_id and ref["head"].encode("utf-8") == original
        assert await store.finish_pc_output(**OWNER, upload_id=upload_id) == ref
        await asyncio.gather(*list(store._receipt_tasks))
        assert await store.begin_pc_output(**OWNER, **meta) == {"output_ref": ref}
        assert len(list(tmp_path.glob("outputs/*/*.bin"))) == 1

    asyncio.run(asyncio.wait_for(transfer(), timeout=10))


def test_verification_does_not_block_other_accounts(tmp_path, monkeypatch):
    async def transfer():
        store = PcOutputStore(tmp_path)
        data = b"command result"
        upload = await store.begin_pc_output(**OWNER, **_metadata(data))
        await _append(store, upload["upload_id"], 0, data)
        commit = store.store.commit_staged
        verifying, proceed = threading.Event(), threading.Event()

        def paused_commit(*args, **kwargs):
            verifying.set()
            if not proceed.wait(timeout=3):
                raise TimeoutError("verification blocked queue progress")
            return commit(*args, **kwargs)

        monkeypatch.setattr(store.store, "commit_staged", paused_commit)
        pending = asyncio.create_task(store.finish_pc_output(**OWNER, upload_id=upload["upload_id"]))
        try:
            assert await asyncio.to_thread(verifying.wait, 2)
            other = {**OWNER, "user_id": "other-fixture-user"}
            begun = await asyncio.wait_for(store.begin_pc_output(**other, **_metadata(data)), timeout=2)
            assert begun["offset"] == 0
        finally:
            proceed.set()
            result = await asyncio.wait_for(pending, timeout=3)
        assert result["head"].encode("utf-8") == data

    asyncio.run(asyncio.wait_for(transfer(), timeout=10))


def test_full_length_wrong_digest_never_publishes_a_handle(tmp_path):
    async def transfer():
        store = PcOutputStore(tmp_path)
        upload_id = (await store.begin_pc_output(**OWNER, **_metadata(b"abc")))["upload_id"]
        assert await _append(store, upload_id, 0, b"abd") == {"offset": 3}
        with pytest.raises(ValueError, match="integrity"):
            await store.finish_pc_output(**OWNER, upload_id=upload_id)
        assert not list(tmp_path.glob("outputs/*/*.bin"))
        assert not list(tmp_path.glob("uploads/*/*.done"))

    asyncio.run(asyncio.wait_for(transfer(), timeout=10))


def test_legacy_upload_without_offset_can_still_finish(tmp_path):
    async def transfer():
        data = b"old queue part"
        store = PcOutputStore(tmp_path)
        directory = store._directory(store._owner(**OWNER), user_id=OWNER["user_id"])
        legacy_id = "f" * 64
        (directory / (legacy_id + ".part")).write_bytes(data[:4])
        (directory / (legacy_id + ".json")).write_text(
            json.dumps({**_metadata(data), "cache_key": "a" * 64}), encoding="utf-8")
        assert await _append(store, legacy_id, 4, data[4:]) == {"offset": len(data)}
        ref = await store.finish_pc_output(**OWNER, upload_id=legacy_id)
        assert ref["size"] == len(data) and ref["head"].encode("utf-8") == data

    asyncio.run(asyncio.wait_for(transfer(), timeout=10))


def test_result_body_is_durable_before_deferred_receipts_and_stage_times_are_logged(
        tmp_path, monkeypatch, capsys):
    async def transfer():
        original = b"result body that must survive before receipts"
        store = PcOutputStore(tmp_path)
        upload = await store.begin_pc_output(**OWNER, **_metadata(original))
        await _append(store, upload["upload_id"], 0, original)
        schedule = store._schedule_finish_receipts
        deferred = []
        monkeypatch.setattr(store, "_schedule_finish_receipts", lambda *args: deferred.append(args))
        ref = await store.finish_pc_output(**OWNER, upload_id=upload["upload_id"])
        # Do not drain here: the answer itself must already expose the exact body.
        assert await store.read_pc_output(
            **OWNER, handle=ref["handle"], offset=0, length=len(original)) == {
                "handle": ref["handle"], "length": len(original), "content": original.decode(),
                "offset": 0, "bytes_returned": len(original), "next_offset": len(original),
                "committed_bytes": len(original), "eof": True}
        assert not list(tmp_path.glob("uploads/*/*.done"))
        assert len(deferred) == 1
        schedule(*deferred[0])
        await asyncio.gather(*list(store._receipt_tasks))
        await asyncio.sleep(0)
        lines = capsys.readouterr().out.splitlines()
        foreground = next(line for line in lines if line.startswith("pc_output_finish "))
        receipt = next(line for line in lines if line.startswith("pc_output_finish_receipt "))
        for field in ("verification_ms=", "commit_staged_ms=", "fsync_ms=", "receipt_ms="):
            assert field in foreground
        assert "deferred=1" in foreground and "outcome=ok" in foreground
        assert "outcome=ok" in receipt and "receipt_ms=" in receipt
        assert original.decode() not in "\n".join(lines)

    asyncio.run(asyncio.wait_for(transfer(), timeout=10))


def test_deferred_receipt_failure_never_removes_the_result(tmp_path, monkeypatch, capsys):
    async def transfer():
        original = b"readable despite receipt failure"
        store = PcOutputStore(tmp_path)
        upload = await store.begin_pc_output(**OWNER, **_metadata(original))
        await _append(store, upload["upload_id"], 0, original)
        real_state = output_fs.write_output_state

        def lose_ref(path, record):
            if path.suffix == ".ref":
                raise OSError("fixture deferred receipt failure")
            return real_state(path, record)

        monkeypatch.setattr(output_fs, "write_output_state", lose_ref)
        ref = await store.finish_pc_output(**OWNER, upload_id=upload["upload_id"])
        restarted = PcOutputStore(tmp_path)
        assert restarted.store.read_bytes(
            ref["handle"], owner=restarted._owner(**OWNER), offset=0, length=len(original)) == original
        await asyncio.gather(*list(store._receipt_tasks))
        await asyncio.sleep(0)
        log = capsys.readouterr().out
        assert "pc_output_finish_receipt outcome=error" in log
        assert "exception=OSError" in log
        assert original.decode() not in log

    asyncio.run(asyncio.wait_for(transfer(), timeout=10))


if __name__ == "__main__":
    with redirect_stdout(sys.stderr):
        measurement = _measure_nine_megabyte_transfer(Path(sys.argv[1]))
    print(json.dumps(measurement))
