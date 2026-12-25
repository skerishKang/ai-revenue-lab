"""#9124 - the Chat host stores the answers of interactive sessions itself, checked as the executor checks them.

The queue, the Chat routes, the executor and both databases are the real ones (test_9124_helper_commands);
the helper is played with its own key, so an answer can be anything a PC might send. What a real helper
answers is stored both ways in test_261224_helper_sessions_e2e and test_261224_helper_session_input_e2e.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import itertools
import json
import secrets
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "claw-connect"))
sys.path.insert(0, str(Path(__file__).resolve().parent / "_support"))
from app import pc_helper_result_store as direct  # noqa: E402
from app.claw_local_task_result_projection import result_message_id  # noqa: E402
from app.mcp_gateway_session import build_session_material, input_marker  # noqa: E402
from kagent.local_agent_oracle_mesh_executor import RESULT_PATH, OracleMeshExecutor  # noqa: E402
import pc_helper_command_store as store  # noqa: E402
from test_9124_helper_commands import CONV, OWNER, _run, make_loop  # noqa: E402,F401
from test_261224_chat_direct_result import _connector_run, _executor, _inbox, _receipts, _switch  # noqa: E402
from queue_result_cuts import CUTS, cut_and_start_again, later, look  # noqa: E402

SAYS = {"X-Padiem-Device-Cancel": "1", "X-Padiem-Device-Commands-Level": "4"}
WORDS = "세션이 한 말"
SECRET = "아무도-모를-말-52917"
FOREIGN = "f" * 32
GOLDEN = json.loads((Path(__file__).resolve().parents[3] / "packages" / "padiem-ai-core" / "tests" / "fixtures"
                     / "pc_session_result_261225.json").read_text("utf-8"))


def _said(op, session, **more):
    """A helper's answer to one operation, as claw_connect.user_session_manager words it."""
    if op == "status":
        row = {"alive": True, "ended": None, "exit_code": None, "backend": "pipe", "end_offset": 9, "idle_ms": 3,
               "input_state": "unknown"}
        head = {"v": 1, "ok": True, "code": None, "op": op, "limit": 4, "features": ["pipe"],
                "sessions": [{"session": FOREIGN, **row}, {"session": session, **row}]}
        return json.dumps(head).encode() + b"\n"
    head = {"v": 1, "ok": True, "code": None, "op": op, "session": session, "alive": op != "stop",
            "ended": "stopped" if op == "stop" else None, "exit_code": None, "offset": 0, "next_offset": 9,
            "end_offset": 9, "dropped_bytes": 0, "idle_ms": 3, "ends_with_newline": True, "backend": "pipe", **more}
    return json.dumps(head).encode() + b"\n" + WORDS.encode("utf-8") + b"\r\n"


class Sessions:
    """One PC with a session open on it, whose helper this test plays."""

    async def begin(self, make_loop, *, on):
        self.loop = make_loop(cancel_poll=True, sessions=True)
        _switch(self.loop, False)
        self.key = await self.loop.enrolled()
        assert await self.loop.take(self.key, headers=SAYS) is None
        opening = await self.taken("start")
        self.session = opening[4:]
        _, seq, final = await self.loop.run_job(self.key, opening, stdout=_said("start", self.session))
        assert (await _executor(self.loop))["ok"] is True
        assert (await self.loop.report(self.key, opening, seq, final)).json()["released"] is True
        _switch(self.loop, on)
        return self

    async def taken(self, op, *, run=None, secret=None):
        """One operation staged as Chat stages it, in the helper's hands."""
        loop, run = self.loop, run or "run_" + secrets.token_hex(16)
        if run not in loop.recorded:
            await loop.history.record_claw_run(OWNER, run, "web", "pc_session", "Test", "running", conversation_id=CONV)
            loop.recorded.add(run)
        operation = {"v": 1, "op": op, **({"session": self.session} if op not in ("start", "status") else {}),
                     **({"terminal": False} if op == "start" else {}), **({"wait_ms": 0} if op == "input" else {}),
                     **({"secret": True} if secret else {})}
        marker = None
        if op == "input":
            ref, text = secrets.token_hex(16), secret or "보이는 말"
            await loop.queue.state.desktop_text_store.deposit_desktop_text(ref=ref, text=text)
            marker = input_marker(text, ref, secret=bool(secret))
        job = await loop.stage(
            text=build_session_material(operation, marker=marker, session_scope=self.session if op == "status" else None),
            run=run, **({"background": True, "operation": {"op": "session"}} if op == "start" else {}))
        assert (await loop.take(self.key, headers=SAYS))["dispatch_id"] == job
        return job

    def answer(self, op, job, **more):
        return _said(op, job[4:] if op == "start" else self.session, **more)

    async def kept(self, job):
        command, revision = self.loop.queue_db.execute(
            "SELECT command_id, revision_ref FROM oracle_mesh_dispatch WHERE dispatch_id=?", (job,)).fetchone()
        stored = await self.loop.chat.state.history_store.read_oracle_mesh_original(
            user_id=OWNER, dispatch_id=job, conversation_id=CONV,
            message_id=result_message_id(conversation_id=CONV, command_id=command, revision_ref=revision))
        return stored[0]

    async def left(self, job):
        """All that one stored answer leaves, without the job's own number."""
        nameless = lambda text: text.replace(job[4:], "#").replace(self.session, "@")
        receipts = [tuple(row) for row in self.loop.queue_db.execute(
            "SELECT receipt_kind, termination, exit_code, result_bytes, finished_at IS NOT NULL "
            "FROM oracle_mesh_result_attempts WHERE dispatch_id=?", (job,))]
        run = self.loop.queue_db.execute("SELECT run_id FROM oracle_mesh_dispatch WHERE dispatch_id=?", (job,)).fetchone()[0]
        ended = tuple(self.loop.chat_db.execute(
            "SELECT status, result_summary FROM claw_run_history WHERE run_id=?", (run,)).fetchone())
        return {"receipts": receipts, "dispatch": self.loop.dispatch(job)[:2], "run": ended,
                "kept": nameless((await self.kept(job)).decode("utf-8")),
                "messages": [nameless(text) for text in self.loop.messages()[self.told:]]}

    async def stored(self, op, way, **how):
        """One operation answered and stored by the host or by the executor, and what is left of it."""
        self.told = len(self.loop.messages())
        _switch(self.loop, way == "chat")
        job = await self.taken(op)
        how.setdefault("stdout", self.answer(op, job))
        answers, seq, final = await self.loop.run_job(self.key, job, **how)
        if way == "chat":
            assert answers[-1].json() == {"ok": True, "released": True}
            asked = len(self.loop.asked)
            assert await _executor(self.loop) is None and RESULT_PATH not in self.loop.asked[asked:]
        else:
            assert answers[-1].json()["released"] is False and (await _executor(self.loop))["ok"] is True
        assert (await self.loop.report(self.key, job, seq, final)).json() == {"ok": True, "released": True}
        return await self.left(job)


# -- both ways the same ---------------------------------------------------------------------------
def test_the_host_and_the_executor_leave_the_same_message_and_the_same_receipt(make_loop):
    async def run():
        pc = await Sessions().begin(make_loop, on=False)
        for op in ("start", "read", "input", "stop", "status"):
            by = {way: await pc.stored(op, way) for way in ("executor", "chat")}
            assert by["chat"] == by["executor"], op
            assert by["chat"]["dispatch"] == ("done", "exited") and len(by["chat"]["receipts"]) == 1, op
            assert len(by["chat"]["messages"]) == 1 and _inbox(pc.loop) == 0, op
            assert (WORDS in by["chat"]["messages"][0]) is (op != "status"), op
        await pc.loop.client.aclose()

    _run(run())


REFUSED = {
    "another session": lambda: {"stdout": _said("read", FOREIGN)},
    "plain text": lambda: {"stdout": WORDS.encode()},
    "words of its own": lambda: {"stdout": _said("read", FOREIGN, code=WORDS)},
    "an error": lambda: {"stdout": b"", "stderr": WORDS.encode(), "status": "error", "exit_code": None},
}


def test_what_does_not_pass_the_check_is_kept_as_the_executors_refusal_and_never_as_it_came(make_loop):
    async def run():
        pc = await Sessions().begin(make_loop, on=False)
        for op, answer in itertools.product(("read", "input", "status"), REFUSED):
            by = {way: await pc.stored(op, way, **REFUSED[answer]()) for way in ("executor", "chat")}
            assert by["chat"] == by["executor"] and by["chat"]["dispatch"][0] == "failed", (op, answer)
            kept = json.loads(by["chat"]["kept"])
            assert set(kept) == {"ok", "error_code"} and kept["ok"] is False, (op, answer)
            assert not any(word in text for word in (WORDS, FOREIGN)
                           for text in (by["chat"]["kept"], *by["chat"]["messages"])), (op, answer)
        await pc.loop.client.aclose()

    _run(run())


def test_a_status_keeps_the_one_session_that_was_asked_about(make_loop, tmp_path):
    async def run():
        pc = await Sessions().begin(make_loop, on=True)
        left = await pc.stored("status", "chat")
        assert [row["session"] for row in json.loads(left["kept"])["sessions"]] == ["@"]
        for name in ("queue_db", "chat_db"):
            getattr(pc.loop, name).execute("PRAGMA wal_checkpoint(TRUNCATE)")
        assert not [path.name for path in tmp_path.rglob("*") if path.is_file() and FOREIGN.encode() in path.read_bytes()]
        await pc.loop.client.aclose()

    _run(run())


@pytest.mark.parametrize("case", GOLDEN["cases"], ids=lambda case: case["name"])
def test_the_host_and_the_executor_send_the_same_answer_to_the_same_steps(case):
    stdout, stderr = base64.b64decode(case["stdout"]), base64.b64decode(case["stderr"])
    which = {"dispatch_id": GOLDEN["dispatch_id"], "node_ref": "node//golden"}
    job = {"nonce": "b" * 64, "kind": "session", **{name: case[name] for name in ("status", "exit_code", "session")},
           "stdout_sha256": hashlib.sha256(stdout).hexdigest(), "stderr_sha256": hashlib.sha256(stderr).hexdigest()}
    sent = []

    def transport(path, payload):
        if path != RESULT_PATH:
            return 200, {"ok": True, "job": {**job, **which, "stdout_b64": case["stdout"], "stderr_b64": case["stderr"]}}
        sent.append(payload)
        return 200, {"ok": True}

    executor = OracleMeshExecutor(
        chat_origin="https://chat.invalid", channel_secret="c" * 40, queue_origin="https://queue.invalid",
        read_port=type("NoRead", (), {"read_bytes": lambda *_, **__: None})(), transport=transport, helper_results=True)
    assert executor.run_once()["ok"] is True
    assert [(wire, None) for wire in sent] == [direct._result(job, which, stdout, stderr)]


# -- once ----------------------------------------------------------------------------------------------
@pytest.mark.parametrize("queue_too", [False, True], ids=["chat", "chat_and_queue"])
def test_a_host_that_stops_after_any_step_and_starts_again_stores_the_answer_once(make_loop, queue_too):
    async def run():
        pc = await Sessions().begin(make_loop, on=True)
        loop = pc.loop
        for step, op in itertools.product((step for step in CUTS if step != "store_oracle_mesh_stream_bytes"), ("start", "input")):
            told = len(loop.messages())
            assert await loop.take(pc.key, headers=SAYS) is None      # the helper is there again
            run_id, status = await _connector_run(loop, "run_" + secrets.token_hex(16))
            job = await pc.taken(op, run=run_id)

            async def reported():
                return (await loop.run_job(pc.key, job, stdout=pc.answer(op, job)))[0]

            assert await cut_and_start_again(loop, job, reported, step, queue_too=queue_too), (step, op)
            assert loop.dispatch(job)[:2] == ("done", "exited") and status() == "completed", (step, op)
            assert sum(WORDS in text for text in loop.messages()[told:]) == 1, (step, op)
        await loop.client.aclose()

    _run(run())


def test_the_host_and_the_executor_who_bring_one_answer_together_leave_one(make_loop):
    async def run():
        pc = await Sessions().begin(make_loop, on=False)
        loop = pc.loop
        for op in ("start", "read", "input", "stop") * 2:
            told, job = len(loop.messages()), await pc.taken(op)
            _, seq, final = await loop.run_job(pc.key, job, stdout=pc.answer(op, job))
            _switch(loop, True)
            names, taken = await loop.commands.result_of(job), await loop.commands.next_final()
            assert taken["dispatch_id"] == job

            async def handed_over():
                return taken

            loop.commands.next_final, real = handed_over, loop.commands.next_final
            _, report = await asyncio.gather(direct._store(loop.chat, job, names), _executor(loop))
            loop.commands.next_final = real
            assert report["ok"] is True, report
            _switch(loop, False)
            assert _receipts(loop, job) == [(job, "result", 1)] and len(loop.messages()) == told + 1
            assert (await loop.report(pc.key, job, seq, final)).json()["released"] is True
        await loop.client.aclose()

    _run(run())


# -- an older one on the other side -------------------------------------------------------------------------
def test_beside_an_older_queue_or_an_older_host_the_executor_brings_it_and_nothing_is_lost(make_loop, monkeypatch):
    async def run(older, pc):
        loop, told = pc.loop, len(pc.loop.messages())
        job = await pc.taken("input")
        answers, seq, final = await loop.run_job(pc.key, job, stdout=pc.answer("input", job))
        assert answers[-1].json()["released"] is False and _receipts(loop, job) == [], older
        if older == "chat":                                      # it has read it, so the executor waits one lease
            assert await _executor(loop) is None
            later(loop)
            await look(loop)
            assert _receipts(loop, job) == []
        assert (await _executor(loop))["ok"] is True, older
        assert (await loop.report(pc.key, job, seq, final)).json() == {"ok": True, "released": True}
        assert _receipts(loop, job) == [(job, "result", 1)] and len(loop.messages()) == told + 1, older

    async def both():
        pc = await Sessions().begin(make_loop, on=True)
        with monkeypatch.context() as patch:
            patch.setattr(store, "HOST_KINDS", store.HOST_KINDS - {"session"})
            await run("queue", pc)
        real = direct._result
        monkeypatch.setattr(direct, "_result", lambda job, *more: None if job["kind"] == "session" else real(job, *more))
        await run("chat", pc)
        await pc.loop.client.aclose()

    _run(both())


# -- unseen ----------------------------------------------------------------------------------------------------
def test_a_secret_input_leaves_nothing_of_itself_whatever_the_pc_answers(make_loop, tmp_path, caplog, capsys):
    """The PC here is a bad one: it says the secret back in an answer that is not the one asked for."""
    forms = {SECRET.encode("utf-8"), base64.b64encode(SECRET.encode("utf-8")), json.dumps(SECRET).strip('"').encode(),
             hashlib.sha256(SECRET.encode("utf-8")).hexdigest()[:8].encode()}

    def unseen(ending):
        printed = capsys.readouterr()
        kept = {path.name: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}
        kept["log"] = (caplog.text + printed.out + printed.err).encode("utf-8")
        assert any(name.endswith("sqlite3") for name in kept)
        for name, data in kept.items():
            assert not [form for form in forms if form in data], (ending, name)

    async def run():
        caplog.set_level("DEBUG")
        pc = await Sessions().begin(make_loop, on=True)
        loop = pc.loop
        for ending in ("stored", "refused", "left"):
            job = await pc.taken("input", secret=SECRET)
            if ending == "left":
                async def down(**_):
                    raise RuntimeError("the original store is away")
                loop.history.store_oracle_mesh_command_result, real = down, loop.history.store_oracle_mesh_command_result
            answer = pc.answer("input", job) if ending == "stored" else ("PS> " + SECRET).encode("utf-8")
            await loop.run_job(pc.key, job, stdout=answer)
            if ending == "left":
                assert _receipts(loop, job) and _inbox(loop) == 1
                loop.history.store_oracle_mesh_command_result = real
                _switch(loop, True)
                later(loop)
                assert await look(loop) is None
            assert loop.dispatch(job)[0] == ("done" if ending == "stored" else "failed") and _inbox(loop) == 0, ending
            for name in ("queue_db", "chat_db"):
                getattr(loop, name).execute("PRAGMA wal_checkpoint(TRUNCATE)")
            unseen(ending)
        await loop.client.aclose()

    _run(run())
