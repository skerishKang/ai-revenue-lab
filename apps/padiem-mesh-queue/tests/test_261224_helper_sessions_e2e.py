"""#9124: opening, reading, stopping and the status of an interactive session on the helper's own path.

Everything is asked both ways of the same store (see queue_helper_sessions), and cut off where an
answer can be lost.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import base64
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent / "_support"))

from test_9124_helper_commands import make_loop  # noqa: E402,F401
from queue_helper_pc import PAST, run  # noqa: E402
from queue_helper_sessions import NODE, OWNER, SessionPc  # noqa: E402

from app import pc_helper_jobs as door  # noqa: E402
from claw_connect import helper_command_input as more  # noqa: E402
from claw_connect import helper_session_ops as ops  # noqa: E402

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="the helper of these tests is a Windows one")
OTHER = "usr_" + "4" * 32
SAYS = {"X-Padiem-Device-Cancel": "1", more.COMMANDS_LEVEL_HEADER: str(ops.SESSIONS_LEVEL)}


@pytest.fixture(params=[False, True], ids=["executor", "chat"])
def pc(request, make_loop, tmp_path, monkeypatch):  # noqa: F811
    """Whoever stores what the helper answered: the executor, or the Chat host with its switch on."""
    made = SessionPc(make_loop, tmp_path, monkeypatch, results=request.param)
    yield made
    made.store.shutdown()


def _still(answer):
    """An answer without how long ago the last look was."""
    told = {key: value for key, value in answer.items() if key != "idle_ms"}
    if "sessions" in told:
        told["sessions"] = [_still(row) for row in told["sessions"]]
    return told


def _live(pc):
    return [name for name, session in pc.store._sessions.items() if session.alive]


@pytest.fixture()
def nobody_stores(make_loop, tmp_path, monkeypatch):  # noqa: F811
    """The same PC for what does not end with a stored answer, or looks at one still in the queue."""
    made = SessionPc(make_loop, tmp_path, monkeypatch)
    yield made
    made.store.shutdown()


# -- both ways, one session -----------------------------------------------------------------------------
@pytest.mark.parametrize("opened, used", [("direct", "pipe"), ("pipe", "direct"), ("direct", "direct")])
def test_a_session_opened_one_way_is_read_and_stopped_the_other(pc, opened, used):
    async def go():
        async with pc.helper():
            start = await pc.ask("start", way=opened, terminal=False, wait_ms=5000)
            session = start["session"]
            assert (start["alive"], start["output"].strip(), _live(pc)) == (True, "ready", [session])
            read = {way: await pc.ask("read", way=way, session=session, offset=0) for way in (used, opened)}
            assert _still(read[used]) == _still(read[opened]) and read[used]["output"].strip() == "ready"
            states = {way: await pc.ask("status", way=way, session=session) for way in (used, opened)}
            assert _still(states[used]) == _still(states[opened]) and states[used]["sessions"][0]["alive"] is True
            ended = await pc.ask("stop", way=used, session=session)
            assert (ended["alive"], ended["ended"]) == (False, "stopped") and _live(pc) == []
            # A second stop, either way, finds it stopped and says the same.
            for way in (used, opened):
                assert _still(await pc.ask("stop", way=way, session=session)) == _still(ended)
            assert (await pc.ask("read", way=opened, session=session, offset=0))["ended"] == "stopped"
    run(go())


@pytest.mark.parametrize("op, fields", [
    ("read", {"session": "e" * 32}), ("stop", {"session": "e" * 32}),        # a session that is gone
    ("read", {"offset": 10 ** 6}), ("read", {"wait_ms": 10 ** 6}), ("start", {"shell": "sh"})])
def test_a_refusal_says_the_same_either_way(pc, op, fields):
    async def go():
        async with pc.helper():
            fields.setdefault("session", (await pc.ask("start", terminal=False, wait_ms=5000))["session"])
            named = None if op == "start" else fields.pop("session")
            if named == "e" * 32:
                _opened_long_ago(pc, named)
            fields.pop("session", None)
            told = []
            for way in ("direct", "pipe"):
                answer = _still(await pc.ask(op, way=way, session=named, **fields))
                told.append((answer["status"], answer.get("code"), answer.get("output", "")))
            assert told[0] == told[1], told
    run(go())


def _opened_long_ago(pc, session, owner=OWNER, node=NODE):
    """The row of a start whose session this helper does not hold any more."""
    row = pc.loop.queue_db.execute("SELECT * FROM oracle_mesh_dispatch LIMIT 1")
    names = [column[0] for column in row.description]
    values = dict(zip(names, row.fetchone()))
    values.update(dispatch_id="dsp_" + session, run_id="run_" + session, command_id="c" + session, user_id=owner,
                  node_ref=node, state="done", nonce_sha256=None)
    pc.loop.queue_db.execute("INSERT INTO oracle_mesh_dispatch (%s) VALUES (%s)" % (
        ",".join(values), ",".join("?" * len(values))), tuple(values.values()))
    pc.loop.queue_db.execute("INSERT INTO queue_background_dispatch(dispatch_id, background, job_operation_json) "
                             "VALUES (?,1,?)", ("dsp_" + session, json.dumps({"op": "session"})))


# -- one start, one session --------------------------------------------------------------------------------
def _lease_is_over(pc, job):
    for table, column in (("oracle_mesh_dispatch", "claimed_until"), ("queue_helper_jobs", "lease_until")):
        pc.loop.queue_db.execute(f"UPDATE {table} SET {column}=? WHERE dispatch_id=?", (PAST, job))


def test_a_start_whose_answer_is_lost_leaves_one_session_that_is_still_reached(pc):
    async def go():
        pc.line_cut = True
        pc.shown.set()                                       # from here on no report gets through
        async with pc.helper():
            job = await pc.put("start", terminal=False, wait_ms=0)
            await pc.until(lambda: _live(pc), "the session")
            _lease_is_over(pc, job)
            assert await pc.loop.authority.oldest_pending_oracle_mesh_dispatch() is None
            assert pc.loop.dispatch(job)[:2] == ("failed", "no_reply")
            await asyncio.sleep(1)                            # the helper goes on asking for its next job
            assert _live(pc) == [job[4:]] and pc.pipe.served == [] and pc.loop.helper_row(job)[1] == 1
            pc.line_cut = False
            ended = await pc.ask("stop", session=job[4:])
            assert ended["ended"] == "stopped" and _live(pc) == []
    run(go())


def test_the_same_start_taken_twice_opens_one(pc):
    """Even a server that handed a start out twice gets one session: this helper starts a job once."""
    class Jobs:
        def cancel_state(self, _job):
            return "running"

        def report(self, _dispatch, _seq, _body):
            return "released", None, None

    from claw_connect import helper_direct_jobs as direct

    class Door:
        def now(self):
            return 1_700_000_000

    import threading

    stop = threading.Event()
    one = direct.DirectHelper(door=Door(), jobs=Jobs(), secret=b"s", limit=2, execute=direct._refuse, sessions=pc.store)
    material = json.dumps({"shell": "session", "cwd": str(pc.root), "timeout_seconds": 0, "distro": None, "command": base64.b64encode(
        json.dumps({"v": 1, "op": "start", "terminal": False, "wait_ms": 0}).encode()).decode()})
    for attempt in (1, 2):
        one._start({"dispatch_id": "dsp_" + "5" * 32, "attempt": attempt, "lease_until": 1_700_000_060, "kind": "command",
                    "command_text": material, "operation": None, "read_only": False,
                    "expires_at": "2099-01-01T00:00:00Z"}, stop)
        for _ in range(200):
            if one.finished == attempt:
                break
            stop.wait(0.05)
    assert one.finished == 2 and _live(pc) == ["5" * 32]


# -- whose session ---------------------------------------------------------------------------------------
@pytest.mark.parametrize("whose", ["another-owners", "another-pcs", "nobodys", "not-a-session"])
@pytest.mark.parametrize("op", ["read", "stop", "status"])
def test_a_session_that_is_not_this_owners_on_this_pc_is_not_handed_over(nobody_stores, capsys, whose, op):
    pc = nobody_stores

    async def go():
        async with pc.helper():
            session = (await pc.ask("start", terminal=False, wait_ms=5000))["session"]
            if whose in ("another-owners", "another-pcs"):
                column, value = {"another-owners": ("user_id", OTHER), "another-pcs": ("node_ref", "node//other")}[whose]
                pc.loop.queue_db.execute(f"UPDATE oracle_mesh_dispatch SET {column}=? WHERE dispatch_id=?",
                                         (value, "dsp_" + session))
            elif whose == "nobodys":
                session = "9" * 32
            else:
                pc.loop.queue_db.execute("UPDATE queue_background_dispatch SET job_operation_json='{\"op\":\"shell\"}' "
                                         "WHERE dispatch_id=?", ("dsp_" + session,))
            capsys.readouterr()
            pc.loop.commands.sessions = True
            text = {"status": {"v": 1, "op": op}}.get(op, {"v": 1, "op": op, "session": session})
            from app.mcp_gateway_session import build_session_material
            job = await pc.loop.stage(text=build_session_material(text, session_scope=session if op == "status" else None),
                                      run="run_" + "8" * 32)
            assert pc.loop.helper_row(job) is None
            assert "reason=not_this_accounts_session" in capsys.readouterr().out
    run(go())


def test_an_answer_about_another_session_is_refused_and_not_stored(pc, monkeypatch):
    """What a helper sends is checked as it was over the pipe, whatever it says."""
    real = pc.store.handle_command

    def foreign(command, **more_arguments):
        answer = real(command, **more_arguments)
        answer.header["session"] = "f" * 32
        return type(answer)(header=answer.header, output=b"somebody else's words")

    async def go():
        async with pc.helper():
            session = (await pc.ask("start", terminal=False, wait_ms=5000))["session"]
            monkeypatch.setattr(pc.store, "handle_command", foreign)
            told = []
            for way in ("direct", "pipe"):
                job = await pc.put("read", way=way, session=session)
                await pc.settled(job)
                told.append((pc.loop.dispatch(job)[:2], await pc.stored(job)))
            assert told[0] == told[1] and b"somebody" not in told[0][1]
            assert not any("somebody" in message for message in pc.loop.messages())
    run(go())


def test_a_status_shows_one_session_of_the_several_on_the_pc(pc):
    async def go():
        async with pc.helper():
            first = (await pc.ask("start", terminal=False, wait_ms=5000))["session"]
            second = (await pc.ask("start", way="pipe", terminal=False, wait_ms=5000))["session"]
            job = await pc.put("status", session=first)
            await pc.settled(job)
            kept = (await pc.stored(job)).decode()
            assert first in kept and second not in kept
            assert not any(second in message for message in pc.loop.messages() if first in message)
    run(go())


def test_a_sessions_answer_is_given_to_the_host_with_the_operation_it_answers(nobody_stores):
    pc = nobody_stores

    async def go():
        async with pc.helper():
            job = await pc.put("start", terminal=False, wait_ms=0)
            await pc.until(lambda: pc.loop.queue_db.execute(
                "SELECT 1 FROM queue_helper_report_inbox WHERE dispatch_id=? AND final_json IS NOT NULL", (job,)).fetchone(),
                "the answer in the inbox")
            names = await pc.loop.commands.result_of(job)
            names.pop("tool_call_ref")
            told = await pc.loop.commands.read_helper_result(dispatch_id=job, **names)
            asked = json.loads(base64.b64decode(told["session"]["command"]))
            assert (told["kind"], asked["op"], told["session"]["scope"]) == ("session", "start", None)
    run(go())


@pytest.mark.parametrize("op, days", [("read", 1), ("start", 7)])
def test_a_sessions_answer_is_offered_to_the_host_and_leaves_in_its_time(nobody_stores, op, days):
    """What only asked leaves after a day; a session that was opened is kept as long as PC outputs are."""
    pc = nobody_stores

    async def go():
        async with pc.helper():
            opened = (await pc.ask("start", way="pipe", terminal=False, wait_ms=5000))["session"]
            job = await pc.put(op, **({"session": opened} if op == "read" else {"terminal": False, "wait_ms": 0}))

            def kept():
                return pc.loop.queue_db.execute(
                    "SELECT 1 FROM queue_helper_report_inbox WHERE dispatch_id=? AND final_json IS NOT NULL", (job,)).fetchone()

            await pc.until(kept, "the answer in the inbox")
            commands, reports = pc.loop.commands, pc.loop.queue.state.pc_helper_report_store
            later = datetime.now(timezone.utc)
            commands._now = reports._now = lambda: later + timedelta(hours=2)
            assert [(row["dispatch_id"], row["stored"]) for row in (await commands.waiting_helper_results())["results"]] == [(job, False)]
            await reports.prune(force=True)
            assert kept()
            reports._now = lambda: later + timedelta(days=days, hours=-1)
            await reports.prune(force=True)
            assert kept()
            reports._now = lambda: later + timedelta(days=days, hours=1)
            await reports.prune(force=True)
            assert not kept()
    run(go())


# -- the switch and the helper's word ----------------------------------------------------------------------
def test_with_the_switch_off_every_session_stays_on_the_old_way(pc, capsys):
    async def go():
        async with pc.helper():
            pc.loop.queue.state.pc_helper_job_store.sessions = False
            start = await pc.ask("start", way="pipe", terminal=False, wait_ms=5000)
            assert start["alive"] is True and len(pc.pipe.served) == 1
            assert "reason=sessions_switch_off" in capsys.readouterr().out
    run(go())


@pytest.mark.parametrize("says", [{"X-Padiem-Device-Cancel": "1"}, {**SAYS, more.COMMANDS_LEVEL_HEADER: "2"},
                                  {more.COMMANDS_LEVEL_HEADER: "3"}])
def test_a_waiting_one_goes_back_when_the_helper_stops_saying_so(nobody_stores, says):
    pc = nobody_stores

    async def go():
        loop = pc.loop
        key = await loop.enrolled()
        assert await loop.take(key, headers=SAYS) is None
        job = await pc.put("start", terminal=False)
        assert loop.helper_row(job)[0] == "assigned"
        assert await loop.take(key, headers=says) is None
        assert loop.helper_row(job)[0] == "ended"
        assert (await loop.authority.oldest_pending_oracle_mesh_dispatch())["dispatch_id"] == job
        await loop.client.aclose()
    run(go())


def test_the_helper_is_handed_no_scope_and_nothing_it_does_not_know(nobody_stores):
    pc = nobody_stores

    async def go():
        loop = pc.loop
        key = await loop.enrolled()
        await loop.take(key, headers=SAYS)
        opened = await pc.put("start", terminal=False)
        job = await loop.take(key, headers=SAYS)
        assert job["dispatch_id"] == opened and ops.session_request(job)["request_id"] == "req_" + opened[4:]
        await pc.put("status", session=opened[4:])
        job = await loop.take(key, headers=SAYS)
        assert set(json.loads(job["command_text"])) == {"shell", "command", "cwd", "timeout_seconds", "distro"}
        await loop.client.aclose()
    run(go())


def test_the_helpers_words_are_the_servers():
    import pc_helper_sessions as queue_side

    assert ops.SESSIONS_LEVEL == queue_side.LEVEL_SESSION_INPUT == door.SESSION_INPUTS
    assert queue_side.LEVEL_SESSIONS == door.SESSION_COMMANDS
    assert ops.SERVED == queue_side._SERVED


def test_the_installer_keeps_a_prior_value_and_writes_off_for_a_new_install():
    script = (Path(__file__).resolve().parents[1] / "deploy" / "install.sh").read_text(encoding="utf-8")
    assert "PC_HELPER_SESSIONS=$(grep -s '^MESH_QUEUE_PC_HELPER_SESSIONS=' \"$ROOT/queue.env\"" in script
    assert "PC_HELPER_SESSIONS=${PC_HELPER_SESSIONS:-off}" in script
    assert "MESH_QUEUE_PC_HELPER_SESSIONS=$PC_HELPER_SESSIONS" in script
