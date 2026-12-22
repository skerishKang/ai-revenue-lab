"""Output-store cleanup runs behind requests and keeps old files expiring."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import os
import time
from pathlib import Path

from pc_output_store import PcOutputStore

OWNER = dict(user_id="fixture-user", subject_id="fixture-subject",
             run_id="fixture-run", device_id="fixture-device")


def _meta(data):
    return {"source": "pc_tool", "size": len(data),
            "sha256": hashlib.sha256(data).hexdigest()}


def test_begin_does_not_wait_for_slow_upload_cleanup_and_old_files_are_removed(
        tmp_path, monkeypatch):
    async def run():
        store = PcOutputStore(tmp_path)
        store.store.retention_seconds = 60
        directory = tmp_path / "uploads" / ("a" * 64)
        directory.mkdir(parents=True)
        old = directory / ("b" * 64 + ".part")
        old_json = old.with_suffix(".json")
        old.write_bytes(b"old")
        old_json.write_text("{}", encoding="utf-8")
        old_time = time.time() - 120
        os.utime(old, (old_time, old_time))
        os.utime(old_json, (old_time, old_time))

        real_glob = Path.glob
        globs = []

        def slow_glob(self, pattern):
            if self == tmp_path / "uploads":
                time.sleep(0.2)
                globs.append(pattern)
            return real_glob(self, pattern)

        data = b"fresh output"
        with monkeypatch.context() as patch:
            patch.setattr(Path, "glob", slow_glob)
            started = time.monotonic()
            begun = await store.begin_pc_output(**OWNER, **_meta(data))
            elapsed = time.monotonic() - started
            assert begun["offset"] == 0
            assert elapsed < 0.5, elapsed
            first_task = store._cleanup_task
            assert first_task is not None
            other = await store.begin_pc_output(
                **OWNER, source="pc_tool", size=4, sha256=hashlib.sha256(b"next").hexdigest())
            assert other["offset"] == 0
            assert store._cleanup_task is first_task
            await first_task
        assert len(globs) == 4
        assert not old.exists() and not old_json.exists()

    asyncio.run(asyncio.wait_for(run(), timeout=10))


def test_the_same_result_stored_twice_keeps_one_copy(tmp_path):
    async def run():
        store = PcOutputStore(tmp_path)
        data = b"same result"
        meta = _meta(data)
        first = await store.begin_pc_output(**OWNER, **meta)
        await store.append_pc_output(
            **OWNER, upload_id=first["upload_id"], offset=0,
            data=base64.b64encode(data).decode("ascii"))
        ref = await store.finish_pc_output(**OWNER, upload_id=first["upload_id"])
        await asyncio.gather(*list(store._receipt_tasks))
        again = await store.begin_pc_output(**OWNER, **meta)
        assert again == {"output_ref": ref}
        if store._cleanup_task is not None:
            await store._cleanup_task
        bins = list((tmp_path / "outputs").glob("*/*.bin"))
        assert len(bins) == 1
        assert bins[0].read_bytes() == data

    asyncio.run(asyncio.wait_for(run(), timeout=10))
