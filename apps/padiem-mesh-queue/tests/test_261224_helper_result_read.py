"""#9124 - the Chat host's read of one finished helper job, the end of a stopped one, and lost files.

The queue, the Chat routes, the executor and the internal door are the real ones, put together by
test_9124_helper_commands; the helper is played with its own key, and once by the real JobRun.
"""
from __future__ import annotations

import asyncio
import base64
from datetime import timedelta
import hashlib
import json
import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "claw-connect"))
from claw_connect import helper_direct_jobs as helper  # noqa: E402
from test_9124_helper_commands import NODE, OTHER, OWNER, OUTPUT, RUN, _run, make_loop  # noqa: E402,F401

OTHER_NODE = "node//another-pc"


async def _taken(loop, **stage):
    key = await loop.enrolled()
    assert await loop.take(key) is None
    dispatch_id = await loop.stage(**stage)
    job = await loop.take(key)
    assert job["dispatch_id"] == dispatch_id
    return key, dispatch_id, job


def _names(dispatch_id, **change):
    return {"dispatch_id": dispatch_id, "user_id": OWNER, "node_ref": NODE, "attempt": 1, **change}


async def _read(loop, dispatch_id, **change):
    return await loop.client.call("read_helper_result", **_names(dispatch_id, **change))


async def _stream(loop, dispatch_id, stream):
    data, size = b"", None
    while size is None or len(data) < size:
        part = await _read(loop, dispatch_id, stream=stream, offset=len(data))
        size, data = part["size"], data + base64.b64decode(part["data"])
    return data


def _file(loop, dispatch_id, stream="stdout"):
    return loop.queue.state.pc_helper_report_store._path(dispatch_id, stream)


# -- the read -------------------------------------------------------------------------
def test_the_read_gives_the_whole_result_with_the_nonce_the_executor_would_use(make_loop):
    async def run():
        loop = make_loop()
        key, dispatch_id, _ = await _taken(loop)
        assert await _read(loop, dispatch_id) is None                       # still running
        big = OUTPUT * 60_000                                               # more than two blocks
        pieces = [big[at:at + 256 * 1024] for at in range(0, len(big), 256 * 1024)]
        await loop.report(key, dispatch_id, 1, {"kind": "started"})
        for seq, piece in enumerate(pieces, 2):
            await loop.report(key, dispatch_id, seq, {"kind": "stdout", "data": base64.b64encode(piece).decode()})
        empty = hashlib.sha256(b"").hexdigest()
        final = {"kind": "final", "status": "ok", "exit_code": 3, "stdout_bytes": len(big),
                 "stdout_sha256": hashlib.sha256(big).hexdigest(), "stderr_bytes": 0, "stderr_sha256": empty}
        assert (await loop.report(key, dispatch_id, len(pieces) + 2, final)).json()["received"] == "accepted"
        told = await _read(loop, dispatch_id)
        assert (told["status"], told["exit_code"], told["stdout_bytes"], told["stderr_bytes"]) == ("ok", 3, len(big), 0)
        assert hashlib.sha256(told["nonce"].encode()).hexdigest() == loop.dispatch(dispatch_id)[2]
        assert await _stream(loop, dispatch_id, "stdout") == big
        assert await _stream(loop, dispatch_id, "stderr") == b""
        assert await _read(loop, dispatch_id, stream="stdout", offset=len(big) + 1) is None
        # The executor leaves it alone for one lease, then may bring it as today.
        assert await loop.commands.next_final() is None
        loop.now += timedelta(seconds=61)
        assert (await loop.commands.next_final())["nonce"] == told["nonce"]
        await loop.client.aclose()

    _run(run())


@pytest.mark.parametrize("change", [
    {"user_id": OTHER}, {"node_ref": OTHER_NODE}, {"attempt": 2}, {"attempt": 0}, {"dispatch_id": "dsp_" + "0" * 32},
    {"stream": "final"}, {"stream": "stdout", "offset": -1}, {"attempt": True}, {"user_id": ""}])
def test_another_account_pc_or_attempt_reads_nothing(make_loop, change):
    async def run():
        loop = make_loop()
        key, dispatch_id, _ = await _taken(loop)
        await loop.run_job(key, dispatch_id)
        assert await _read(loop, dispatch_id) is not None
        assert await _read(loop, **{"dispatch_id": dispatch_id, **change}) is None
        if "stream" not in change:
            assert await _read(loop, **{"dispatch_id": dispatch_id, "stream": "stdout", **change}) is None
        await loop.client.aclose()

    _run(run())


def test_a_replaced_attempts_result_is_not_read_under_either_attempt(make_loop):
    async def run():
        loop = make_loop()
        key, dispatch_id, _ = await _taken(loop)
        await loop.run_job(key, dispatch_id)
        # The job is taken again: its row names attempt 2, the files are still attempt 1's.
        loop.queue_db.execute("UPDATE queue_helper_jobs SET attempt=2 WHERE dispatch_id=?", (dispatch_id,))
        assert await _read(loop, dispatch_id) is None and await _read(loop, dispatch_id, attempt=2) is None
        await loop.client.aclose()

    _run(run())


def test_only_the_service_secret_opens_the_read_and_a_stored_result_is_not_read_again(make_loop):
    async def run():
        loop = make_loop()
        key, dispatch_id, _ = await _taken(loop)
        await loop.run_job(key, dispatch_id)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=loop.queue), base_url="https://queue.invalid") as http:
            for headers in ({}, {"X-Padiem-Queue-Secret": "wrong" * 8}, {"X-Oracle-Mesh-Channel": loop.channel}):
                answer = await http.post("/internal/store", headers=headers, json={
                    "method": "read_helper_result", "arguments": _names(dispatch_id)})
                assert answer.status_code == 403
        assert (await asyncio.to_thread(loop.executor(asyncio.get_running_loop()).run_once))["ok"] is True
        assert await _read(loop, dispatch_id) is None
        await loop.client.aclose()

    _run(run())


def test_the_answer_to_the_final_names_the_job_for_the_reader_and_the_pc_does_not_see_it(make_loop):
    async def run():
        loop = make_loop()
        key, dispatch_id, _ = await _taken(loop)
        heard = []
        real = loop.client.call

        async def call(method, **arguments):
            result = await real(method, **arguments)
            if method == "accept_helper_report":
                heard.append(result)
            return result

        loop.client.call = call
        answers, seq, final = await loop.run_job(key, dispatch_id)
        again = await loop.report(key, dispatch_id, seq, final)
        names = {"user_id": OWNER, "node_ref": NODE, "attempt": 1, "tool_call_ref": None}
        assert [answer.get("result_of") for answer in heard] == [None] * (seq - 1) + [names, names]
        for answer in (answers[-1], again):
            assert set(answer.json()) == {"ok", "received", "next_seq", "released"}
        assert (await _read(loop, dispatch_id, attempt=heard[-1]["result_of"]["attempt"]))["status"] == "ok"
        await loop.client.aclose()

    _run(run())


# -- a stopped job ----------------------------------------------------------------------
def test_a_stopped_job_is_released_once_its_stop_is_stored_and_is_not_offered_again(make_loop):
    async def run():
        loop = make_loop()
        key, dispatch_id, _ = await _taken(loop)
        await loop.authority.cancel_oracle_mesh_dispatches_for_run(user_id=OWNER, run_id=RUN)
        answers, seq, final = await loop.run_job(key, dispatch_id, status="cancelled", exit_code=None)
        final = {**final, "attempt": 1}
        waiting = (await loop.report(key, dispatch_id, seq, {**final, "attempt": 1})).json()
        assert waiting.get("released") is not True                          # not stored yet
        assert (await asyncio.to_thread(loop.executor(asyncio.get_running_loop()).run_once))["ok"] is True
        kinds = loop.queue_db.execute("SELECT receipt_kind FROM oracle_mesh_result_attempts "
                                      "WHERE dispatch_id=? AND finished_at IS NOT NULL", (dispatch_id,)).fetchall()
        assert [tuple(row) for row in kinds] == [("cancel_ack",)]
        loop.now += timedelta(seconds=61)
        assert await loop.commands.next_final() is None and await _read(loop, dispatch_id) is None
        for _ in range(2):      # the first answer may be lost on the way
            assert (await loop.report(key, dispatch_id, seq, final)).json() == {"ok": True, "released": True}
        assert not _file(loop, dispatch_id).exists()
        await loop.client.aclose()

    _run(run())


def test_a_job_that_ended_by_itself_still_waits_for_its_own_result_after_a_stop_note(make_loop):
    async def run():
        loop = make_loop()
        key, dispatch_id, _ = await _taken(loop)
        _, seq, final = await loop.run_job(key, dispatch_id)
        loop.queue_db.execute(
            "INSERT INTO oracle_mesh_result_attempts (dispatch_id,nonce_sha256,user_id,run_id,command_id,revision_ref,"
            "account_ref,workspace_ref,device_id,node_ref,root_ref,kind,receipt_kind,finished_at) "
            "SELECT dispatch_id,nonce_sha256,user_id,run_id,command_id,revision_ref,account_ref,workspace_ref,device_id,"
            "node_ref,root_ref,kind,'cancel_ack','2026-01-01T00:00:00Z' FROM oracle_mesh_dispatch WHERE dispatch_id=?",
            (dispatch_id,))
        assert (await loop.report(key, dispatch_id, seq, final)).json()["released"] is False
        assert (await loop.commands.next_final())["dispatch_id"] == dispatch_id
        await loop.client.aclose()

    _run(run())


# -- a file that lost its end ------------------------------------------------------------
def _harm(path, how):
    data = path.read_bytes()
    if how == "gone":
        path.unlink()
    else:
        path.write_bytes({"shorter": data[:-1], "empty": b"", "zeros": b"\0" * len(data)}[how])


@pytest.mark.parametrize("how", ["shorter", "empty", "gone", "zeros"])
def test_a_harmed_file_is_never_stored_and_the_helper_sends_it_all_again(make_loop, how):
    async def run():
        loop = make_loop()
        aloop = asyncio.get_running_loop()
        key, dispatch_id, job = await _taken(loop)
        harmed = []

        class Jobs:
            def report(self, dispatch_id, seq, body):
                reply = asyncio.run_coroutine_threadsafe(
                    loop.report(key, dispatch_id, seq, json.loads(body)), aloop).result(30)
                payload = reply.json()
                if payload.get("released"):
                    return "released", None, None
                if payload.get("ok"):
                    return "accepted", payload["next_seq"], None
                return payload["error"]["code"].removeprefix("helper_report_"), payload.get("next_seq"), None

        def execute(request, sink):
            sink.send({"status": "started"})
            for part in (OUTPUT, OUTPUT * 2):
                sink.send({"status": "stdout", "data_b64": base64.b64encode(part).decode()})
            sink.send({"status": "ok", "exit_code": 0})

        async def between():
            """What happens at the queue while the helper waits to ask again."""
            if not harmed:
                await asyncio.to_thread(_harm, _file(loop, dispatch_id), how)
                harmed.append(how)
                assert await _read(loop, dispatch_id) is None
                assert await loop.commands.next_final() is None             # nothing wrong is ever handed out
                return
            report = await asyncio.to_thread(loop.executor(aloop).run_once)
            assert report["ok"] is True, report

        run_ = helper.JobRun(
            {**job, "lease_until": None}, jobs=Jobs(), execute=execute, request=object(), clock=lambda: 0,
            wait=lambda seconds: asyncio.run_coroutine_threadsafe(between(), aloop).result(60) and False)
        assert await asyncio.wait_for(asyncio.to_thread(run_.run), 60) == "released"
        assert harmed == [how] and loop.dispatch(dispatch_id)[:2] == ("done", "exited")
        stored = [message for message in loop.messages() if OUTPUT.decode("utf-8").strip() in message]
        assert len(stored) == 1 and stored[0].count(OUTPUT.decode("utf-8").strip()) == 3
        await loop.client.aclose()

    _run(run())


def test_a_file_harmed_before_the_final_is_asked_for_again_instead_of_refused(make_loop):
    async def run():
        loop = make_loop()
        key, dispatch_id, _ = await _taken(loop)
        await loop.report(key, dispatch_id, 1, {"kind": "started", "attempt": 1})
        piece = {"kind": "stdout", "data": base64.b64encode(OUTPUT).decode(), "attempt": 1}
        await loop.report(key, dispatch_id, 2, piece)
        _harm(_file(loop, dispatch_id), "shorter")
        digest, empty = hashlib.sha256(OUTPUT).hexdigest(), hashlib.sha256(b"").hexdigest()
        final = {"kind": "final", "status": "ok", "exit_code": 0, "stdout_bytes": len(OUTPUT), "attempt": 1,
                 "stdout_sha256": digest, "stderr_bytes": 0, "stderr_sha256": empty}
        answer = await loop.report(key, dispatch_id, 3, final)
        assert answer.status_code == 409 and answer.json()["next_seq"] == 1
        for seq, body in ((1, {"kind": "started", "attempt": 1}), (2, piece), (3, final)):
            assert (await loop.report(key, dispatch_id, seq, body)).json()["received"] == "accepted"
        assert await _stream(loop, dispatch_id, "stdout") == OUTPUT
        await loop.client.aclose()

    _run(run())
