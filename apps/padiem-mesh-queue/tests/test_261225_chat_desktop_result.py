"""#9124 - the Chat host stores the answers of screen steps itself: a look, a click, a typed text and keys.

The queue, the Chat routes, the executor and both databases are the real ones (test_9124_helper_commands);
the helper is played with its own key, so an answer can be anything a PC might send. The real helper's
steps are stored both ways in test_261224_helper_desktop_e2e.
"""
from __future__ import annotations

import asyncio
import base64
from datetime import datetime, timedelta, timezone
import hashlib
import itertools
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "claw-connect"))
sys.path.insert(0, str(Path(__file__).resolve().parent / "_support"))
from app import pc_helper_result_store as direct  # noqa: E402
from app.claw_local_task_result_projection import result_message_id  # noqa: E402
from app.oracle_mesh_helper_report import PIECE_BYTES  # noqa: E402
from kagent.local_agent_oracle_mesh_executor import RESULT_PATH, OracleMeshExecutor  # noqa: E402
import pc_helper_command_store as store  # noqa: E402
from test_9124_helper_commands import CONV, OWNER, RUN, _run, make_loop  # noqa: E402,F401
from test_261224_chat_direct_result import _executor, _inbox, _receipts, _switch  # noqa: E402
from queue_helper_desktop import DesktopPc  # noqa: E402
from queue_result_cuts import cut_and_start_again, later, look  # noqa: E402

SAYS = {"X-Padiem-Device-Cancel": "1", "X-Padiem-Device-Desktop": "1"}
SCREEN = "c" * 64
JPEG = b"\xff\xd8\xff" + "그림".encode("utf-8") * 40
TYPED = "아무도-모를-글-60418"
OPS = ("capture", "click", "type", "keys")
GOLDEN = json.loads((Path(__file__).resolve().parents[3] / "packages" / "padiem-ai-core" / "tests" / "fixtures"
                     / "pc_desktop_result_261225.json").read_text("utf-8"))


def _frame(op, *, picture=JPEG):
    """The helper's answer to one step, as claw_connect.helper_desktop_wire frames it."""
    picture = picture if op == "capture" else b""
    note = "captured 1920x1080" if picture else "sent %s; screen effect not verified" % op
    header = json.dumps({"v": 1, "state": "captured" if picture else "acted", "reason": None,
                         "screen": SCREEN if picture else None, "result": {
                             "termination": "captured" if picture else "acted", "exit_code": None, "content_utf8": note,
                             "content_sha256": hashlib.sha256(picture or note.encode()).hexdigest(),
                             "content_bytes": len(picture or note)}}).encode()
    return len(header).to_bytes(4, "big") + header + picture


class Screens(DesktopPc):
    """One PC whose helper this test plays; a look that was stored is there for the clicks."""

    async def begin(self, *, on):
        _switch(self.loop, False)
        self.key = await self.loop.enrolled()
        assert await self.take() is None
        first = await self.taken("capture")
        _, seq, final = await self.report(first, _frame("capture"))
        assert (await _executor(self.loop))["ok"] is True
        assert (await self.loop.report(self.key, first, seq, final)).json()["released"] is True
        _switch(self.loop, on)
        return self

    async def take(self):
        return await self.loop.take(self.key, headers=SAYS)

    async def put(self, op, **more):
        return await (self.stage_text(TYPED, **more) if op == "type" else self.stage(
            {"capture": "desktop:capture", "click": "desktop:click\n960,540", "keys": "desktop:keys\nctrl+s"}[op], **more))

    async def taken(self, op, **more):
        job = await self.put(op, **more)
        self.job = await self.take()
        assert self.job["dispatch_id"] == job
        return job

    async def report(self, job, stdout, *, status="ok", exit_code=0):
        """The whole report, a long answer in as many pieces as the helper sends."""
        answers = [await self.loop.report(self.key, job, 1, {"kind": "started"})]
        for at in range(0, len(stdout), PIECE_BYTES):
            answers.append(await self.loop.report(self.key, job, len(answers) + 1, {
                "kind": "stdout", "data": base64.b64encode(stdout[at:at + PIECE_BYTES]).decode("ascii")}))
        final = {"kind": "final", "status": status, "exit_code": exit_code, "stdout_bytes": len(stdout),
                 "stdout_sha256": hashlib.sha256(stdout).hexdigest(), "stderr_bytes": 0,
                 "stderr_sha256": hashlib.sha256(b"").hexdigest()}
        answers.append(await self.loop.report(self.key, job, len(answers) + 1, final))
        return answers, len(answers), final

    async def kept(self, job):
        command, revision = self.loop.queue_db.execute(
            "SELECT command_id, revision_ref FROM oracle_mesh_dispatch WHERE dispatch_id=?", (job,)).fetchone()
        return await self.loop.chat.state.history_store.read_oracle_mesh_original(
            user_id=OWNER, dispatch_id=job, conversation_id=CONV,
            message_id=result_message_id(conversation_id=CONV, command_id=command, revision_ref=revision))

    async def stored(self, op, way, stdout, **how):
        """One step answered and stored by the host or by the executor, and all that is left of it."""
        told = len(self.loop.messages())
        _switch(self.loop, way == "chat")
        job = await self.taken(op)
        answers, seq, final = await self.report(job, stdout, **how)
        if way == "chat":
            assert answers[-1].json() == {"ok": True, "released": True}
            asked = len(self.loop.asked)
            assert await _executor(self.loop) is None and RESULT_PATH not in self.loop.asked[asked:]
        else:
            assert answers[-1].json()["released"] is False and (await _executor(self.loop))["ok"] is True
        assert (await self.loop.report(self.key, job, seq, final)).json() == {"ok": True, "released": True}
        assert _inbox(self.loop) == 0
        receipts = [tuple(row) for row in self.loop.queue_db.execute(
            "SELECT receipt_kind, termination, exit_code, result_sha256, result_bytes, finished_at IS NOT NULL "
            "FROM oracle_mesh_result_attempts WHERE dispatch_id=?", (job,))]
        run = tuple(self.loop.chat_db.execute(
            "SELECT status, result_summary FROM claw_run_history WHERE run_id=?", (RUN,)).fetchone())
        return {"receipts": receipts, "dispatch": self.state(job), "run": run, "kept": await self.kept(job),
                "messages": [text.replace(job, "#") for text in self.loop.messages()[told:]]}


@pytest.fixture
def pc(make_loop, tmp_path, monkeypatch):  # noqa: F811
    return Screens(make_loop, tmp_path, monkeypatch)


# -- both ways the same ---------------------------------------------------------------------------
def test_the_host_and_the_executor_leave_the_same_message_and_the_same_receipt(pc):
    async def run():
        await pc.begin(on=False)
        for op in OPS:
            by = {way: await pc.stored(op, way, _frame(op)) for way in ("executor", "chat")}
            assert by["chat"] == by["executor"], op
            assert by["chat"]["dispatch"] == ("done", "captured" if op == "capture" else "acted"), op
            assert len(by["chat"]["receipts"]) == len(by["chat"]["messages"]) == 1, op
            if op == "capture":
                assert by["chat"]["kept"] == (JPEG, hashlib.sha256(JPEG).hexdigest())
        await pc.loop.client.aclose()

    _run(run())


UNREADABLE = {"nothing": lambda op: b"", "plain text": lambda op: "읽을 수 없는 말".encode("utf-8"),
              "another picture": lambda op: _frame("capture")[:-1] + b"?", "cut": lambda op: _frame(op)[:60]}


def test_an_answer_nobody_can_read_is_unknown_both_ways_and_never_not_done(pc):
    async def run():
        await pc.begin(on=False)
        for answer, op in itertools.product(UNREADABLE, OPS):
            by = {way: await pc.stored(op, way, UNREADABLE[answer](op)) for way in ("executor", "chat")}
            assert by["chat"] == by["executor"] and by["chat"]["dispatch"] == ("failed", "timed_out"), (answer, op)
            message, = by["chat"]["messages"]
            assert "종료 상태: 모름" in message and "읽을 수 없는 말" not in message, (answer, op)
        await pc.loop.client.aclose()

    _run(run())


@pytest.mark.parametrize("case", GOLDEN["cases"], ids=lambda case: case["name"])
def test_the_host_and_the_executor_send_the_same_answer_to_the_same_steps(case):
    stdout, which = base64.b64decode(case["stdout"]), {name: GOLDEN[name] for name in ("dispatch_id", "node_ref")}
    job = {"nonce": GOLDEN["nonce"], "kind": "desktop", "status": case["status"], "exit_code": case["exit_code"],
           "stdout_sha256": hashlib.sha256(stdout).hexdigest(), "stderr_sha256": hashlib.sha256(b"").hexdigest()}
    sent = []

    def transport(path, payload):
        if path != RESULT_PATH:
            return 200, {"ok": True, "job": {**job, **which, "stdout_b64": case["stdout"], "stderr_b64": ""}}
        sent.append(payload)
        return 200, {"ok": True}

    executor = OracleMeshExecutor(
        chat_origin="https://chat.invalid", channel_secret="c" * 40, queue_origin="https://queue.invalid",
        read_port=type("NoRead", (), {"read_bytes": lambda *_, **__: None})(), transport=transport, helper_results=True)
    assert executor.run_once()["ok"] is True
    wire, blob = direct._result(job, which, stdout, b"")
    assert (wire, blob or b"") == (case["wire"], base64.b64decode(case["picture"]))
    if blob is None:
        assert sent == [wire]
    else:
        size = int.from_bytes(sent[0][:4], "big")
        assert (json.loads(sent[0][4:4 + size]), sent[0][4 + size:]) == (wire, blob)


# -- the picture ---------------------------------------------------------------------------------------
@pytest.mark.parametrize("way", ["executor", "chat"])
def test_a_picture_over_the_limit_is_stored_by_nobody_and_leaves_after_a_day(pc, tmp_path, way):
    """The helper makes no such picture; one that did would be refused by the same limit either way."""
    async def run():
        await pc.begin(on=way == "chat")
        told, reports = len(pc.loop.messages()), pc.loop.queue.state.pc_helper_report_store
        job = await pc.taken("capture")
        answers, *_ = await pc.report(job, _frame("capture", picture=JPEG + b"\0" * 6_000_000))
        assert answers[-1].json()["released"] is False
        if way == "executor":
            assert (await _executor(pc.loop))["ok"] is False
        assert [done for *_, done in _receipts(pc.loop, job)] == [0] and len(pc.loop.messages()) == told
        assert not [path for path in (tmp_path / "originals").rglob("*") if path.is_file() and path.stat().st_size > 1_000_000]
        reports._now = lambda: datetime.now(timezone.utc) + timedelta(days=1, minutes=1)
        await reports.prune(force=True)
        assert _inbox(pc.loop) == 0 and not list(reports.directory.iterdir())
        await pc.loop.client.aclose()

    _run(run())


def test_a_picture_leaves_the_queue_when_it_is_stored_and_after_a_day_when_it_is_not(pc):
    async def run():
        await pc.begin(on=True)
        reports = pc.loop.queue.state.pc_helper_report_store
        await pc.report(await pc.taken("capture"), _frame("capture"))
        assert _inbox(pc.loop) == 0 and not list(reports.directory.iterdir())
        _switch(pc.loop, False)
        await pc.report(await pc.taken("capture"), _frame("capture"))
        await reports.prune(force=True)
        assert _inbox(pc.loop) == 1
        reports._now = lambda: datetime.now(timezone.utc) + timedelta(days=1, minutes=1)
        await reports.prune(force=True)
        assert _inbox(pc.loop) == 0 and not list(reports.directory.iterdir())
        await pc.loop.client.aclose()

    _run(run())


def test_a_click_after_a_look_the_host_stored_carries_the_word_of_that_very_screen(pc):
    async def run():
        await pc.begin(on=True)
        pc.jobs.screens._seen.clear()                            # nothing is left of the look before
        await pc.report(await pc.taken("capture"), _frame("capture"))
        click = await pc.taken("click")
        assert pc.job["desktop_op"] == {"v": 1, "op": "click", "x": 960, "y": 540, "screen": SCREEN}
        await pc.report(click, _frame("click"))
        assert pc.state(click) == ("done", "acted")
        await pc.loop.client.aclose()

    _run(run())


# -- once ----------------------------------------------------------------------------------------------
@pytest.mark.parametrize("queue_too", [False, True], ids=["chat", "chat_and_queue"])
def test_a_host_that_stops_after_any_step_and_starts_again_stores_the_answer_once(pc, queue_too):
    async def run():
        await pc.begin(on=True)
        loop = pc.loop
        for step, op in itertools.product((
                "accept_helper_report", "read_helper_result", "consume_oracle_mesh_dispatch",
                "store_oracle_mesh_command_result", "append_step_result_message", "finish_oracle_mesh_dispatch",
                "helper_result_followed"), OPS):
            assert await pc.take() is None                       # the helper is there again
            if op == "click":                                    # a click is made on a picture the queue still knows
                await pc.report(await pc.taken("capture"), _frame("capture"))
            told, job = len(loop.messages()), await pc.taken(op)

            async def reported():
                return (await pc.report(job, _frame(op)))[0]

            assert await cut_and_start_again(loop, job, reported, step, queue_too=queue_too,
                                             others=["append_step_result_message"]), (step, op)
            assert pc.state(job) == ("done", "captured" if op == "capture" else "acted"), (step, op)
            assert len(loop.messages()) == told + 1, (step, op)
            if op == "capture":
                assert await pc.kept(job) == (JPEG, hashlib.sha256(JPEG).hexdigest()), step
                assert await pc.take() is None                   # the helper is there again
                click = await pc.put("click")
                if queue_too and step in ("finish_oracle_mesh_dispatch", "helper_result_followed"):
                    # The queue forgot the screen after the look was stored: look again, as ever.
                    assert pc.state(click) == ("failed", "not_executed"), step
                else:
                    assert (await pc.take())["desktop_op"]["screen"] == SCREEN, step
                    await pc.report(click, _frame("click"))
        await loop.client.aclose()

    _run(run())


def test_the_host_and_the_executor_who_bring_one_answer_together_leave_one(pc):
    async def run():
        await pc.begin(on=False)
        loop = pc.loop
        for op in OPS * 2:
            told, job = len(loop.messages()), await pc.taken(op)
            _, seq, final = await pc.report(job, _frame(op))
            _switch(loop, True)
            names, handed = await loop.commands.result_of(job), await loop.commands.next_final()
            assert handed["dispatch_id"] == job

            async def handed_over():
                return handed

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
def test_beside_an_older_queue_or_an_older_host_the_executor_brings_it_and_nothing_is_lost(pc, monkeypatch):
    async def run(older, op):
        loop, told = pc.loop, len(pc.loop.messages())
        assert await pc.take() is None                           # the helper is there again
        job = await pc.taken(op)
        answers, seq, final = await pc.report(job, _frame(op))
        assert answers[-1].json()["released"] is False and _receipts(loop, job) == [], (older, op)
        if older == "chat":                                      # it has read it, so the executor waits one lease
            assert await _executor(loop) is None
            later(loop)
            await look(loop)
            assert _receipts(loop, job) == []
        assert (await _executor(loop))["ok"] is True, (older, op)
        assert (await loop.report(pc.key, job, seq, final)).json() == {"ok": True, "released": True}
        assert _receipts(loop, job) == [(job, "result", 1)] and len(loop.messages()) == told + 1, (older, op)

    async def both():
        await pc.begin(on=True)
        with monkeypatch.context() as patch:
            patch.setattr(store, "HOST_KINDS", store.HOST_KINDS - {"desktop"})
            for op in ("capture", "type"):
                await run("queue", op)
        real = direct._result
        monkeypatch.setattr(direct, "_result", lambda job, *more: None if job["kind"] == "desktop" else real(job, *more))
        for op in ("capture", "type"):
            await run("chat", op)
        await pc.loop.client.aclose()

    _run(both())


# -- unseen ----------------------------------------------------------------------------------------------------
def test_a_typed_text_leaves_nothing_of_itself_whatever_the_pc_answers(pc, tmp_path, caplog, capsys):
    """The PC here is a bad one: it says the text back in an answer nobody can read."""
    forms = {TYPED.encode("utf-8"), base64.b64encode(TYPED.encode("utf-8")), json.dumps(TYPED).strip('"').encode(),
             TYPED.encode("utf-16-le")}

    def unseen(ending):
        printed = capsys.readouterr()
        kept = {path.name: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}
        kept["log"] = (caplog.text + printed.out + printed.err).encode("utf-8")
        assert any(name.endswith("sqlite3") for name in kept)
        for name, data in kept.items():
            assert not [form for form in forms if form in data], (ending, name)

    async def run():
        caplog.set_level("DEBUG")
        await pc.begin(on=True)
        loop = pc.loop
        for ending in ("stored", "said back", "left"):
            job = await pc.taken("type")
            assert pc.job["desktop_text"] == TYPED
            if ending == "left":
                async def down(**_):
                    raise RuntimeError("the original store is away")
                loop.history.store_oracle_mesh_command_result, real = down, loop.history.store_oracle_mesh_command_result
            await pc.report(job, _frame("type") if ending == "stored" else ("PS> " + TYPED).encode("utf-8"))
            if ending == "left":
                assert _inbox(loop) == 1
                loop.history.store_oracle_mesh_command_result = real
                _switch(loop, True)
                later(loop)
                assert await look(loop) is None
            assert pc.state(job) == (("done", "acted") if ending == "stored" else ("failed", "timed_out")), ending
            assert _inbox(loop) == 0, ending
            for name in ("queue_db", "chat_db"):
                getattr(loop, name).execute("PRAGMA wal_checkpoint(TRUNCATE)")
            unseen(ending)
        await loop.client.aclose()

    _run(run())
