"""#9124 - the Chat host stores a helper's finished result itself, before it answers the final report.

The queue, the Chat routes, the executor and both databases are the real ones, put together by
test_9124_helper_commands; the helper is played with its own key. "Lost" and "twice" are counted in the
receipts and in the conversation.
"""
from __future__ import annotations

import asyncio
import base64
import collections
from datetime import timedelta
import hashlib
import json
import random
import re
import secrets
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "claw-connect"))
from app import pc_helper_result_store as direct  # noqa: E402
from app.history_constants import CONNECTOR_RUN_TITLE_PREFIX  # noqa: E402
from kagent.local_agent_oracle_mesh_executor import RESULT_PATH, OracleMeshExecutor  # noqa: E402
from test_9124_helper_commands import BROWSER, CONV, OUTPUT, OWNER, RUN, _run, _step, make_loop  # noqa: E402,F401

WORDS = OUTPUT.decode("utf-8").strip()
ON = {direct.HELPER_RESULTS_ENV: "on"}
SETTLED = re.compile(r"^pc_helper_result=settled by=(chat|executor) ms=(\d+) outcome=(done|failed)$", re.M)


def _switch(loop, on):
    """Turn the switch as a deploy does: what the host was doing is cut, the memory of it is gone."""
    state = getattr(loop.chat.state, "pc_helper_results", None)
    for task in list(state.tasks.values()) if state is not None else []:
        task.cancel()
    loop.chat.state.pc_helper_results = None
    if on:
        assert direct.install_pc_helper_results(loop.chat, ON)


async def _start(make_loop, *, on=True):
    loop = make_loop()
    _switch(loop, on)
    key = await loop.enrolled()
    assert await loop.take(key) is None
    return loop, key


async def _job(loop, key, *, run=None):
    dispatch_id = await loop.stage(run=run or "run_" + secrets.token_hex(16))
    assert (await loop.take(key))["dispatch_id"] == dispatch_id
    return dispatch_id


async def _until_released(loop, key, dispatch_id, seq, final, *, between=None):
    """The helper's own loop: the same final again until it hears that the result is stored."""
    for turn in range(12):
        answer = (await loop.report(key, dispatch_id, seq, final)).json()
        if answer.get("released"):
            return turn
        if between is not None:
            await between()
        await asyncio.sleep(0.01)
    raise AssertionError("never released")


async def _connector_run(loop):
    """A run an outside connector staged: it ends when its command's result is stored, and only then."""
    run = "run_" + "9" * 32
    await loop.history.record_claw_run(OWNER, run, "claw", "pc_files_query", CONNECTOR_RUN_TITLE_PREFIX + "test",
                                       "running", conversation_id=CONV)
    loop.recorded.add(run)

    def status():
        return loop.chat_db.execute("SELECT status FROM claw_run_history WHERE run_id=?", (run,)).fetchone()[0]

    return run, status


def _receipts(loop, dispatch_id=None):
    where, given = ("WHERE dispatch_id=?", (dispatch_id,)) if dispatch_id else ("", ())
    return [tuple(row) for row in loop.queue_db.execute(
        "SELECT dispatch_id, receipt_kind, finished_at IS NOT NULL FROM oracle_mesh_result_attempts " + where, given)]


def _told(loop, words=WORDS):
    return sum(words in message for message in loop.messages())


async def _executor(loop):
    return await asyncio.to_thread(loop.executor(asyncio.get_running_loop()).run_once)


def _inbox(loop):
    return loop.queue_db.execute("SELECT COUNT(*) FROM queue_helper_report_inbox").fetchone()[0]


# -- on and off -------------------------------------------------------------------------
def test_the_final_is_answered_with_stored_and_the_executor_has_nothing_to_do(make_loop, capsys):
    async def run():
        loop, key = await _start(make_loop)
        dispatch_id = await _job(loop, key)
        answers, seq, final = await loop.run_job(key, dispatch_id)
        assert answers[-1].json() == {"ok": True, "released": True}
        assert loop.dispatch(dispatch_id)[:2] == ("done", "exited")
        assert _receipts(loop) == [(dispatch_id, "result", 1)] and _told(loop) == 1
        assert _inbox(loop) == 0 and not list(loop.queue.state.pc_helper_report_store.directory.iterdir())
        assert await _executor(loop) is None and RESULT_PATH not in loop.asked
        # The answer may be lost: the same final is answered the same way, and nothing is stored again.
        assert (await loop.report(key, dispatch_id, seq, final)).json() == {"ok": True, "released": True}
        assert len(_receipts(loop)) == 1 and _told(loop) == 1
        await loop.client.aclose()

    _run(run())
    (who, waited, outcome), = SETTLED.findall(capsys.readouterr().out)
    assert (who, outcome) == ("chat", "done") and int(waited) < 60_000


def test_off_the_host_asks_the_queue_for_nothing_and_the_executor_brings_it(make_loop, capsys):
    async def run():
        loop, key = await _start(make_loop, on=False)
        asked, real = [], loop.client.call

        async def call(method, **arguments):
            asked.append(method)
            return await real(method, **arguments)

        loop.client.call = call
        dispatch_id = await _job(loop, key)
        answers, seq, final = await loop.run_job(key, dispatch_id)
        assert answers[-1].json() == {"ok": True, "received": "accepted", "next_seq": seq + 1, "released": False}
        assert "read_helper_result" not in asked and loop.dispatch(dispatch_id)[0] == "pending"
        assert (await _executor(loop))["ok"] is True
        assert (await loop.report(key, dispatch_id, seq, final)).json() == {"ok": True, "released": True}
        assert len(_receipts(loop)) == 1 and _told(loop) == 1
        await loop.client.aclose()

    _run(run())
    assert [who for who, _, _ in SETTLED.findall(capsys.readouterr().out)] == ["executor"]


@pytest.mark.parametrize("value, on", [("", False), ("off", False), ("true", False), ("on", True), (" ON ", True)])
def test_the_switch_is_off_unless_it_says_on(value, on):
    app = type("App", (), {"state": type("State", (), {})()})()
    assert direct.install_pc_helper_results(app, {direct.HELPER_RESULTS_ENV: value}) is on
    assert hasattr(app.state, "pc_helper_results") is on


def test_the_wait_line_names_nobody_and_shows_nothing_of_the_result(make_loop, capsys):
    async def run():
        loop, key = await _start(make_loop)
        dispatch_id = await _job(loop, key)
        await loop.run_job(key, dispatch_id, status="error", exit_code=7)
        await loop.client.aclose()
        return dispatch_id

    dispatch_id = _run(run())
    line, = [line for line in capsys.readouterr().out.splitlines() if line.startswith("pc_helper_result=")]
    assert SETTLED.fullmatch(line) and "outcome=failed" in line
    assert not any(word in line for word in (dispatch_id, OWNER, RUN, WORDS, "node"))


# -- every sort of work ------------------------------------------------------------------------
def test_a_browser_step_is_stored_by_the_host_too(make_loop):
    async def run():
        loop = make_loop(cancel_poll=True, browser=True)
        _switch(loop, True)
        key = await loop.enrolled()
        assert await loop.take(key, headers=BROWSER) is None
        dispatch_id = await loop.stage(text=_step(), user_mode=False, tool_ref="pc_browser:browser_open:" + "0" * 8)
        assert (await loop.take(key, headers=BROWSER))["dispatch_id"] == dispatch_id
        shown = b'{"ok":true,"url":"https://example.com/","title":"' + "보기".encode() + b'"}'
        answers, *_ = await loop.run_job(key, dispatch_id, stdout=shown)
        assert answers[-1].json() == {"ok": True, "released": True}
        assert loop.dispatch(dispatch_id)[0] == "done" and len(_receipts(loop)) == 1
        assert await _executor(loop) is None and RESULT_PATH not in loop.asked
        await loop.client.aclose()

    _run(run())


CORE = Path(__file__).resolve().parents[3] / "packages" / "padiem-ai-core" / "tests" / "fixtures"
CASES = [{"kind": "command", "status": "ok", "exit_code": 0, **case} for case in json.loads(
    (CORE / "pc_result_text_261224.json").read_text("utf-8"))["cases"]] + json.loads(
    (CORE / "pc_file_result_261224.json").read_text("utf-8"))["cases"]


@pytest.mark.parametrize("case", CASES, ids=lambda case: case["name"])
def test_the_host_and_the_executor_send_the_same_result_to_the_same_steps(case):
    """The receipt is recognised by these bytes, so they must be equal for every sort of output."""
    def whole(parts):
        return b"".join(base64.b64decode(piece) * count for piece, count in parts)

    stdout = whole(case["stdout"])
    stderr = whole(case["stderr"]) if isinstance(case["stderr"], list) else base64.b64decode(case["stderr"])
    which = {"dispatch_id": "dsp_" + "a" * 32, "node_ref": "node//golden"}
    job = {"nonce": "b" * 64, "status": case["status"], "exit_code": case["exit_code"], "kind": case["kind"]}
    for name, data in (("stdout", stdout), ("stderr", stderr)):
        job[name + "_sha256"] = hashlib.sha256(data).hexdigest()
    sent = []

    def transport(path, payload):
        if path != RESULT_PATH:
            told = {name: value for name, value in job.items() if name != "kind" or value != "command"}
            return 200, {"ok": True, "job": {**told, **which, "stdout_b64": base64.b64encode(stdout).decode(),
                                            "stderr_b64": base64.b64encode(stderr).decode()}}
        sent.append(payload)
        return 200, {"ok": True}

    executor = OracleMeshExecutor(
        chat_origin="https://chat.invalid", channel_secret="c" * 40, queue_origin="https://queue.invalid",
        read_port=type("NoRead", (), {"read_bytes": lambda *_, **__: None})(), transport=transport, helper_results=True)
    assert executor.run_once()["ok"] is True
    wire, blob = direct._result(job, which, stdout, stderr)
    if blob is None:
        assert sent == [wire]
    else:
        size = int.from_bytes(sent[0][:4], "big")
        assert (json.loads(sent[0][4:4 + size]), sent[0][4 + size:]) == (wire, blob)


# -- two at once ----------------------------------------------------------------------------
@pytest.mark.parametrize("first", ["chat", "executor", "together"])
def test_two_who_bring_one_result_leave_one_receipt_one_message_and_one_end(make_loop, first):
    async def run():
        loop, key = await _start(make_loop, on=False)
        for round_ in range(5):
            dispatch_id = await _job(loop, key)
            _, seq, final = await loop.run_job(key, dispatch_id, stdout=b"%d " % round_ + OUTPUT)
            _switch(loop, True)
            names = await loop.commands.result_of(dispatch_id)
            loop.commands._host_read.clear()
            taken = await loop.commands.next_final()            # the executor holds the result already
            assert taken["dispatch_id"] == dispatch_id

            async def handed_over():
                return taken

            loop.commands.next_final, real = handed_over, loop.commands.next_final
            by_chat = lambda: direct._store(loop.chat, dispatch_id, names)
            if first == "chat":
                assert await by_chat() is True
                assert (await _executor(loop))["ok"] is True
            elif first == "executor":
                # The host read it before the executor's end: hold the end back until it has.
                read = await loop.client.call("read_helper_result", dispatch_id=dispatch_id, user_id=OWNER,
                                              node_ref=names["node_ref"], attempt=1)
                assert read is not None
                assert (await _executor(loop))["ok"] is True
                assert await by_chat() is False                  # nothing left to read
            else:
                stored, report = await asyncio.gather(by_chat(), _executor(loop))
                assert report["ok"] is True, report
            loop.commands.next_final = real
            _switch(loop, False)
            assert _receipts(loop, dispatch_id) == [(dispatch_id, "result", 1)]
            assert _told(loop, "%d %s" % (round_, WORDS)) == 1
            assert loop.dispatch(dispatch_id)[0] == "done"
            assert (await loop.report(key, dispatch_id, seq, final)).json()["released"] is True
        await loop.client.aclose()

    _run(run())


def test_a_result_the_host_cannot_store_reaches_the_executor_after_one_lease(make_loop, capsys):
    async def run():
        loop, key = await _start(make_loop)
        async def down(**_):
            raise RuntimeError("the original store is away")

        loop.history.store_oracle_mesh_command_result, real = down, loop.history.store_oracle_mesh_command_result
        dispatch_id = await _job(loop, key)
        answers, seq, final = await loop.run_job(key, dispatch_id)
        assert answers[-1].json()["released"] is False
        for _ in range(3):                                       # 20, 40 and 60 seconds: the host tries again
            assert await _executor(loop) is None
            loop.now += timedelta(seconds=20)
            assert (await loop.report(key, dispatch_id, seq, final)).json()["released"] is False
        loop.history.store_oracle_mesh_command_result = real
        _switch(loop, False)
        loop.now += timedelta(seconds=1)
        assert (await _executor(loop))["ok"] is True
        assert _receipts(loop) == [(dispatch_id, "result", 1)] and _told(loop) == 1
        await loop.client.aclose()

    _run(run())
    assert [who for who, _, _ in SETTLED.findall(capsys.readouterr().out)] == ["executor"]


# -- cut after every step -----------------------------------------------------------------------
STEPS = ["read_helper_result", "consume_oracle_mesh_dispatch", "store_oracle_mesh_command_result",
         "store_oracle_mesh_stream_bytes", "append_command_result", "finish_oracle_mesh_dispatch", "seal_run_terminal"]


@pytest.mark.parametrize("queue_too", [False, True], ids=["chat", "chat_and_queue"])
@pytest.mark.parametrize("step", STEPS)
def test_a_host_that_dies_after_any_step_ends_the_job_as_if_it_had_not(make_loop, step, queue_too):
    async def run():
        loop, key = await _start(make_loop)
        run_id, status = await _connector_run(loop)
        dispatch_id = await _job(loop, key, run=run_id)
        cut = []

        def dying(real, name):
            async def call(*given, **named):
                result = await real(*given, **named)
                if name == step and not cut:
                    cut.append(name)
                    raise asyncio.CancelledError                 # past every handler, as a stopped process is
                return result
            return call

        remote = loop.client.call

        async def call(method, **arguments):
            return await dying(lambda **named: remote(method, **named), method)(**arguments)

        loop.client.call = call
        for name in STEPS:
            if hasattr(type(loop.history), name) and name.startswith(("store_", "append_", "seal_")):
                setattr(loop.history, name, dying(getattr(loop.history, name), name))
        answers, seq, final = await loop.run_job(key, dispatch_id)
        assert cut == [step] and answers[-1].json().get("released") is not True
        _switch(loop, True)
        if queue_too:                                           # what a queue keeps in memory only
            loop.commands._offered.clear(), loop.commands._host_read.clear()
        assert await _until_released(loop, key, dispatch_id, seq, final) <= 1
        assert loop.dispatch(dispatch_id)[:2] == ("done", "exited")
        assert _receipts(loop) == [(dispatch_id, "result", 1)] and _told(loop) == 1
        assert status() == "completed"
        await loop.client.aclose()

    _run(run())


def test_a_result_the_executor_sends_again_after_its_end_still_closes_the_run(make_loop):
    async def run():
        loop, key = await _start(make_loop, on=False)
        run_id, status = await _connector_run(loop)
        dispatch_id = await _job(loop, key, run=run_id)
        await loop.run_job(key, dispatch_id)
        real, cut = loop.history.seal_connector_run, []

        async def dying(**fields):
            if not cut:
                cut.append(1)
                raise asyncio.CancelledError
            return await real(**fields)

        loop.history.seal_connector_run = dying
        executor = loop.executor(asyncio.get_running_loop())
        first = await asyncio.to_thread(executor.run_once)
        assert first["ok"] is False and executor.resend_pending and loop.dispatch(dispatch_id)[0] == "done"
        assert (await asyncio.to_thread(executor.run_once))["ok"] is True
        assert status() == "completed" and len(_receipts(loop)) == 1 and _told(loop) == 1
        await loop.client.aclose()

    _run(run())


# -- the switch, while jobs run --------------------------------------------------------------------
def test_turning_the_switch_while_jobs_run_loses_nothing_and_tells_nothing_twice(make_loop, capsys):
    turns = random.Random(261224)
    total = 40

    async def run():
        loop, key = await _start(make_loop, on=False)
        stop, turned = asyncio.Event(), collections.Counter()

        async def switching():
            on = False
            while not stop.is_set():
                on = not on
                _switch(loop, on)
                turned[on] += 1
                await asyncio.sleep(turns.uniform(0, 0.08))

        async def carrying():
            while not stop.is_set():
                await _executor(loop)
                loop.commands._now = lambda ahead=turns.choice((0, 0, 61)): loop.now + timedelta(seconds=ahead)
                await asyncio.sleep(0.01)

        async def one(index):
            dispatch_id = ids[index]
            _, seq, final = await loop.run_job(key, dispatch_id, stdout=b"job-%03d " % index + OUTPUT)
            for _ in range(400):
                if (await loop.report(key, dispatch_id, seq, final)).json().get("released"):
                    return
                await asyncio.sleep(0.02)
            raise AssertionError("never released")

        ids = []
        others = [asyncio.create_task(switching()), asyncio.create_task(carrying())]
        for start in range(0, total, 4):
            for _ in range(4):
                ids.append(await _job(loop, key))
            await asyncio.gather(*(one(index) for index in range(start, start + 4)))
        stop.set()
        await asyncio.gather(*others)
        assert min(turned.values()) > 5
        assert sorted(_receipts(loop)) == sorted((job, "result", 1) for job in ids)
        assert {loop.dispatch(job)[0] for job in ids} == {"done"}
        assert [_told(loop, "job-%03d " % index) for index in range(total)] == [1] * total
        await loop.client.aclose()

    _run(run())
    by = collections.Counter(who for who, _, _ in SETTLED.findall(capsys.readouterr().out))
    assert sum(by.values()) == total and min(by["chat"], by["executor"]) > 0, by


# -- stop ---------------------------------------------------------------------------------------
@pytest.mark.parametrize("ends", ["cancelled", "ok"])
def test_a_stop_before_the_result(make_loop, ends):
    async def run():
        loop, key = await _start(make_loop)
        dispatch_id = await _job(loop, key, run=RUN)
        await loop.authority.cancel_oracle_mesh_dispatches_for_run(user_id=OWNER, run_id=RUN)
        answers, seq, final = await loop.run_job(
            key, dispatch_id, status=ends, exit_code=0 if ends == "ok" else None)
        assert await _until_released(loop, key, dispatch_id, seq, {**final, "attempt": 1}) == 0
        assert loop.dispatch(dispatch_id)[1] == "cancelled" and _inbox(loop) == 0
        # A result that came after the stop is kept as an original and never told in the conversation.
        assert _receipts(loop) == [(dispatch_id, "cancel_ack" if ends == "cancelled" else "result", 1)]
        assert _told(loop) == (1 if ends == "cancelled" else 0)
        await loop.client.aclose()

    _run(run())


def test_a_stop_after_the_result_changes_nothing(make_loop):
    async def run():
        loop, key = await _start(make_loop)
        dispatch_id = await _job(loop, key, run=RUN)
        await loop.run_job(key, dispatch_id)
        await loop.authority.cancel_oracle_mesh_dispatches_for_run(user_id=OWNER, run_id=RUN)
        assert loop.dispatch(dispatch_id)[:2] == ("done", "exited") and _told(loop) == 1
        await loop.client.aclose()

    _run(run())


# -- time and memory ------------------------------------------------------------------------------
def test_a_slow_store_is_answered_as_taken_and_goes_on_once(make_loop, monkeypatch):
    async def run():
        monkeypatch.setattr(direct, "ANSWER_WITHIN", 0.3)
        loop, key = await _start(make_loop)
        dispatch_id = await _job(loop, key)
        go, reads, real = asyncio.Event(), [], loop.client.call

        async def call(method, **arguments):
            if method == "read_helper_result" and "stream" not in arguments:
                reads.append(1)
                await go.wait()
            return await real(method, **arguments)

        loop.client.call = call
        began = asyncio.get_running_loop().time()
        answers, seq, final = await loop.run_job(key, dispatch_id)
        assert answers[-1].json()["released"] is False
        assert (await loop.report(key, dispatch_id, seq, final)).json()["released"] is False
        assert asyncio.get_running_loop().time() - began < 5 and reads == [1]      # one storing, two waits
        go.set()
        assert await _until_released(loop, key, dispatch_id, seq, final) <= 1
        assert len(_receipts(loop)) == 1 and _told(loop) == 1
        await loop.client.aclose()

    _run(run())


def test_only_a_few_results_are_in_memory_at_a_time(make_loop):
    async def run():
        loop, key = await _start(make_loop)
        jobs = [await _job(loop, key) for _ in range(8)]
        inside, peak, real = set(), [0], loop.client.call

        async def call(method, **arguments):
            if method == "read_helper_result":
                inside.add(arguments["dispatch_id"])
                peak[0] = max(peak[0], len(inside))
                await asyncio.sleep(0.05)
            result = await real(method, **arguments)
            if method == "finish_oracle_mesh_dispatch":
                inside.discard(arguments["dispatch_id"])
            return result

        loop.client.call = call
        await asyncio.gather(*(loop.run_job(key, job) for job in jobs))
        assert peak[0] == direct.AT_ONCE and len(_receipts(loop)) == 8
        await loop.client.aclose()

    _run(run())


def test_a_twenty_megabyte_result_is_stored_whole(make_loop):
    async def run():
        loop, key = await _start(make_loop)
        dispatch_id = await _job(loop, key)
        loop.history.mesh_command_output_max_bytes = None        # as the host runs it
        big = (OUTPUT * 600_000)[:len(OUTPUT) * (20_000_000 // len(OUTPUT))]
        await loop.report(key, dispatch_id, 1, {"kind": "started"})
        at = range(0, len(big), 256 * 1024)
        for seq, start in enumerate(at, 2):
            await loop.report(key, dispatch_id, seq, {
                "kind": "stdout", "data": base64.b64encode(big[start:start + 256 * 1024]).decode()})
        final = {"kind": "final", "status": "ok", "exit_code": 0, "stdout_bytes": len(big),
                 "stdout_sha256": hashlib.sha256(big).hexdigest(), "stderr_bytes": 0,
                 "stderr_sha256": hashlib.sha256(b"").hexdigest()}
        await _until_released(loop, key, dispatch_id, len(at) + 2, final, between=lambda: asyncio.sleep(1))
        digest, size = loop.queue_db.execute(
            "SELECT result_sha256, result_bytes FROM oracle_mesh_result_attempts").fetchone()
        assert (digest, size) == (hashlib.sha256(big).hexdigest(), len(big))
        await loop.client.aclose()

    _run(run())


# -- what this host leaves alone ----------------------------------------------------------------
def test_a_sort_of_result_it_does_not_know_goes_to_the_executor_without_a_wait(make_loop, monkeypatch):
    import pc_helper_command_store as store

    async def run():
        loop, key = await _start(make_loop)
        monkeypatch.setattr(store, "final_kind", lambda row: {"kind": "desktop"})
        dispatch_id = await _job(loop, key)
        answers, *_ = await loop.run_job(key, dispatch_id)
        assert answers[-1].json()["released"] is False and _receipts(loop) == []
        assert (await loop.commands.next_final())["kind"] == "desktop"
        await loop.client.aclose()

    _run(run())


@pytest.mark.parametrize("queue", ["without_the_read", "without_the_name"])
def test_an_older_queue_leaves_every_result_to_the_executor(make_loop, queue):
    async def run():
        loop, key = await _start(make_loop)
        real = loop.commands.read_helper_result

        async def older(**arguments):
            if queue == "without_the_read":
                raise TypeError("no such method")
            told = await real(**arguments)
            return {name: value for name, value in told.items() if name != "names_storer"}

        loop.commands.read_helper_result = older
        dispatch_id = await _job(loop, key)
        answers, seq, final = await loop.run_job(key, dispatch_id)
        assert answers[-1].json()["released"] is False and _receipts(loop) == []
        loop.now += timedelta(seconds=61)
        assert (await _executor(loop))["ok"] is True
        assert (await loop.report(key, dispatch_id, seq, final)).json()["released"] is True
        assert _told(loop) == 1
        await loop.client.aclose()

    _run(run())
