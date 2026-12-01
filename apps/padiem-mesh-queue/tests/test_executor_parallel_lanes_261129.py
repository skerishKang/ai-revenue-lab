"""Executor lane scheduling, unclaimed TTL and per-device capacity contracts.

These tests use production QueueHistoryStore and real SQLite statements.
No imports from other test modules; every stored row is self-contained.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import hashlib
import sqlite3
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
CHAT = ROOT.parents[1] / "apps" / "padiem-chat"
sys.path.insert(0, str(CHAT))
sys.path.insert(0, str(ROOT))

from app.d1_sqlite import SqliteD1  # noqa: E402
from app.history import D1HistoryStore  # noqa: E402
from background_history import MAX_ACTIVE_PER_DEVICE, QueueHistoryStore  # noqa: E402
from schema import apply  # noqa: E402


def _iso(moment):
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _store(store_class=QueueHistoryStore, **options):
    db = sqlite3.connect(":memory:", isolation_level=None)
    db.row_factory = sqlite3.Row
    apply(db)
    return db, store_class(SqliteD1(db), **options)


def _stage(db, number, *, device="device-a", node="node-a", kind="command",
           read_only=False, seconds_ago=0, ttl_seconds=60, command_text='echo sample'):
    created = datetime.now(timezone.utc) - timedelta(seconds=seconds_ago)
    expires = created + timedelta(seconds=ttl_seconds)
    dispatch_id = "dsp_" + format(number, "032x")
    db.execute(
        "INSERT INTO oracle_mesh_dispatch (dispatch_id, user_id, run_id, "
        "command_id, tool_request_ref, request_id, revision_ref, evidence_ref, "
        "request_fingerprint, account_ref, workspace_ref, device_id, binding_ref, "
        "node_ref, root_ref, path_relative, file_path, kind, command_text, state, "
        "expires_at, created_at, read_only) VALUES (" + ",".join("?" * 23) + ")",
        (dispatch_id, "owner-a", "run-" + str(number), "cmd-" + str(number),
         "tool-" + str(number), "req-" + str(number), "rev-" + str(number),
         "evid-" + str(number), "fingerprint-" + str(number),
         "acct-a", "ws-a", device, "bind-a", node, "C:", "file.txt",
         "C:/file.txt", kind, command_text if kind == "command" else None,
         "pending", _iso(expires), _iso(created), int(read_only)),
    )
    return dispatch_id


def test_read_only_claim_is_first_while_long_commands_hold_the_lane():
    db, store = _store()
    try:
        job = _stage(db, 1, device="long-pc", node="node-long", kind="command")
        assert asyncio.run(store.claim_oracle_mesh_dispatch(
            dispatch_id=job, nonce_sha256="active-command"))
        old = _stage(db, 7, device="other-pc", node="node-other", kind="command")
        read = _stage(db, 8, device="long-pc", node="node-long",
                      kind="command", read_only=True)
        # list/search are read-only commands; short-only workers never take old.
        assert asyncio.run(store.oldest_pending_oracle_mesh_dispatch(
            short_only=True))["dispatch_id"] == read
        assert asyncio.run(store.oldest_pending_oracle_mesh_dispatch())[
            "dispatch_id"] == read
        assert asyncio.run(store.claim_oracle_mesh_dispatch(
            dispatch_id=read, nonce_sha256="read-claim"))
        assert asyncio.run(store.oldest_pending_oracle_mesh_dispatch())[
            "dispatch_id"] == old
    finally:
        db.close()


def test_unclaimed_expiry_starts_at_first_claim_and_lease_stays_60_seconds():
    db, store = _store()
    try:
        job = _stage(db, 40, seconds_ago=180, ttl_seconds=57, kind="read")
        before = db.execute("SELECT expires_at, claimed_until FROM oracle_mesh_dispatch "
                            "WHERE dispatch_id=?", (job,)).fetchone()
        assert datetime.fromisoformat(before["expires_at"].replace("Z", "+00:00")) < datetime.now(timezone.utc)
        assert before["claimed_until"] is None
        assert asyncio.run(store.oldest_pending_oracle_mesh_dispatch())["dispatch_id"] == job
        assert asyncio.run(store.claim_oracle_mesh_dispatch(
            dispatch_id=job, nonce_sha256="new-lease"))
        row = db.execute("SELECT expires_at, claimed_until FROM oracle_mesh_dispatch "
                         "WHERE dispatch_id=?", (job,)).fetchone()
        now = datetime.now(timezone.utc)
        expiry = datetime.fromisoformat(row["expires_at"].replace("Z", "+00:00"))
        lease = datetime.fromisoformat(row["claimed_until"].replace("Z", "+00:00"))
        assert 54 < (expiry - now).total_seconds() <= 58
        assert 57 < (lease - now).total_seconds() <= 61
        assert not asyncio.run(store.claim_oracle_mesh_dispatch(
            dispatch_id=job, nonce_sha256="duplicate"))
    finally:
        db.close()


def test_eight_live_claims_per_device_leave_capacity_for_other_devices():
    db, store = _store()
    try:
        for number in range(1, MAX_ACTIVE_PER_DEVICE + 1):
            job = _stage(db, number, device="busy-pc", node="busy-node",
                         kind="read", read_only=True)
            assert asyncio.run(store.claim_oracle_mesh_dispatch(
                dispatch_id=job, nonce_sha256="active-" + str(number)))
        queued = _stage(db, 100, device="busy-pc", node="busy-node", kind="read")
        other = _stage(db, 101, device="free-pc", node="free-node", kind="read")
        assert not asyncio.run(store.claim_oracle_mesh_dispatch(
            dispatch_id=queued, nonce_sha256="capacity-denied"))
        assert asyncio.run(store.oldest_pending_oracle_mesh_dispatch())[
            "dispatch_id"] == other
        assert asyncio.run(store.claim_oracle_mesh_dispatch(
            dispatch_id=other, nonce_sha256="other-accepted"))
        db.execute("UPDATE oracle_mesh_dispatch SET state='done' "
                   "WHERE dispatch_id=?", ("dsp_" + format(1, "032x"),))
        assert asyncio.run(store.claim_oracle_mesh_dispatch(
            dispatch_id=queued, nonce_sha256="capacity-freed"))
    finally:
        db.close()


class _Originals(dict):
    def put(self, key, data, **_metadata):
        self[key] = data


@pytest.mark.parametrize("store_class", [QueueHistoryStore, D1HistoryStore])
def test_three_overlapping_shell_requests_execute_and_return_each_output(store_class):
    db, store = _store(store_class, full_context_bucket=_Originals())
    expected = (b"par-A", b"par-B", b"par-C")
    starts = [asyncio.Event() for _ in expected]
    releases = [asyncio.Event() for _ in expected]
    turns = [asyncio.Event() for _ in expected]
    running = set()
    jobs = [
        _stage(db, index, seconds_ago=100 - index, command_text=output.decode())
        for index, output in enumerate(expected)
    ]
    if store_class is QueueHistoryStore:
        db.executemany(
            "INSERT INTO queue_background_dispatch (dispatch_id, background) VALUES (?, 1)",
            [(job,) for job in jobs],
        )

    async def worker(index):
        await turns[index].wait()
        pending = await store.oldest_pending_oracle_mesh_dispatch()
        job = jobs[index]
        assert pending["dispatch_id"] == job
        nonce = f"claim-{index}"
        assert await store.claim_oracle_mesh_dispatch(
            dispatch_id=job, nonce_sha256=hashlib.sha256(nonce.encode()).hexdigest(),
        )

        # A child waits for input so the two other workers have a real window
        # to poll and try to claim while this command is still executing.
        assert not running
        running.add(job)
        child = await asyncio.create_subprocess_exec(
            sys.executable, "-c", "import sys; input(); print(sys.argv[1], end='')",
            pending["command_text"], stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
        )
        starts[index].set()
        try:
            await releases[index].wait()
            output, _ = await child.communicate(b"finish\n")
            assert child.returncode == 0
        finally:
            if child.returncode is None:
                child.kill()
                await child.wait()
            running.remove(job)

        result = await store.consume_oracle_mesh_dispatch(
            dispatch_id=job, nonce=nonce, node_ref="node-a",
        )
        assert result["claim"] == "first"
        digest = hashlib.sha256(output).hexdigest()
        assert await store.record_oracle_mesh_first_result(
            dispatch_id=job, content_sha256=digest, content_bytes=len(output),
            termination="exited", exit_code=0,
        )
        scope = dict(user_id="owner-a", dispatch_id=job, conversation_id="chat_" + "a" * 32,
                     message_id="msg_" + format(index, "032x"))
        await store.store_oracle_mesh_command_result(
            **scope, raw=output.decode(), expected_sha256=digest, expected_bytes=len(output),
        )
        assert await store.finish_oracle_mesh_dispatch(dispatch_id=job, outcome="done")
        return (await store.read_oracle_mesh_original(**scope))[0]

    async def run():
        async with asyncio.TaskGroup() as group:
            workers = [group.create_task(worker(index)) for index in range(len(jobs))]
            for index, job in enumerate(jobs):
                turns[index].set()
                await asyncio.wait_for(starts[index].wait(), timeout=10)
                assert running == {job}
                later_jobs = jobs[index + 1:]
                if later_jobs:
                    competing_polls = await asyncio.gather(*(
                        store.oldest_pending_oracle_mesh_dispatch() for _ in later_jobs
                    ))
                    assert competing_polls == [None] * len(later_jobs)
                    competing_claims = await asyncio.gather(*(
                        store.claim_oracle_mesh_dispatch(
                            dispatch_id=later_job, nonce_sha256="competing-claim",
                        ) for later_job in later_jobs
                    ))
                    assert competing_claims == [False] * len(later_jobs)
                    for later_job in later_jobs:
                        row = db.execute(
                            "SELECT state, nonce_sha256 FROM oracle_mesh_dispatch WHERE dispatch_id=?",
                            (later_job,),
                        ).fetchone()
                        assert tuple(row) == ("pending", None)
                releases[index].set()
                await workers[index]
        assert tuple(worker.result() for worker in workers) == expected

    try:
        asyncio.run(run())
    finally:
        db.close()
