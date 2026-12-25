"""#9124: text and keys typed into an interactive session on the helper's own path: once, in order, unseen.

Everything is real but the PC's pipe (see queue_helper_sessions). The program behind the session writes
down every line it was given, so what reached it is counted there and not in any answer.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import secrets
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent / "_support"))

from test_9124_helper_commands import make_loop  # noqa: E402,F401
from queue_helper_pc import PAST, run  # noqa: E402
from queue_helper_sessions import OWNER, SessionPc  # noqa: E402

from app.mcp_gateway_session import build_session_material, input_marker  # noqa: E402
from claw_connect import helper_command_input as more  # noqa: E402
from claw_connect.helper_door_client import DoorAnswer  # noqa: E402

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="the helper of these tests is a Windows one")
SAYS = {"X-Padiem-Device-Cancel": "1", more.COMMANDS_LEVEL_HEADER: "4"}


class TypedPc(SessionPc):
    @property
    def texts(self):
        return self.loop.queue.state.desktop_text_store

    async def type(self, session, text=None, *, way="direct", secret=False, parts=None, forget=False, **fields):
        """Stage one input the way Chat does: the text apart, its marker in the row."""
        refs = []
        for part in ([] if text is None else parts or [text]):
            refs.append(secrets.token_hex(16))
            if not forget:
                await self.texts.deposit_desktop_text(ref=refs[-1], text=part)
        marker = input_marker(text, refs if parts else refs[0], secret=secret) if refs else None
        fields.setdefault("wait_ms", 5000)
        return await self.put("input", way=way, session=session, marker=marker, **fields,
                              **({"secret": True} if secret else {}))

    async def typed(self, session, text=None, **more_arguments):
        from app.mcp_gateway_session import project_session_reply

        job = await self.type(session, text, **more_arguments)
        await self.settled(job)
        return project_session_reply((await self.stored(job)).decode("utf-8"), op="input", session_id=session)

    def lines(self, session):
        """What the program was given, line by line, from its own echo."""
        kept = self.store._sessions[session].buffer
        text = kept.read(0, kept.end_offset).data.decode("utf-8")
        return [line[4:] for line in text.replace("\r\n", "\n").split("\n") if line.startswith("got:")]


@pytest.fixture(params=[False, True], ids=["executor", "chat"])
def pc(request, make_loop, tmp_path, monkeypatch):  # noqa: F811
    """Whoever stores what the helper answered: the executor, or the Chat host with its switch on."""
    made = TypedPc(make_loop, tmp_path, monkeypatch, results=request.param)
    yield made
    made.store.shutdown()


async def opened(pc, way="direct"):
    return (await pc.ask("start", way=way, terminal=False, wait_ms=5000))["session"]


def _held(pc):
    return pc.loop.queue.state.pc_helper_job_store.session_texts._held


def _lease_is_over(pc, job):
    for table, column in (("oracle_mesh_dispatch", "claimed_until"), ("queue_helper_jobs", "lease_until")):
        pc.loop.queue_db.execute(f"UPDATE {table} SET {column}=? WHERE dispatch_id=?", (PAST, job))


# -- the same as over the old way ----------------------------------------------------------------------
@pytest.mark.parametrize("opening", ["direct", "pipe"])
def test_text_and_keys_say_the_same_either_way_and_arrive_once(pc, opening):
    async def go():
        async with pc.helper():
            session = await opened(pc, opening)
            for typed in ({"text": "한글 입력"}, {"text": "두 줄\n한 번에"}, {"key": "enter"}, {"text": "글과", "key": "enter"},
                          {"text": "가려야 할 말", "secret": True}, {"text": "안 끝난", "enter": False}, {"key": "up"}):
                told = {}
                for way in ("direct", "pipe"):
                    answer = await pc.typed(session, way=way, **typed)
                    told[way] = {key: value for key, value in answer.items()
                                 if key not in ("idle_ms", "offset", "next_offset", "end_offset", "committed_bytes")}
                    if typed.get("enter") is False:
                        await pc.typed(session, way=way, key="enter")
                assert told["direct"] == told["pipe"], typed
            lines = pc.lines(session)
            assert lines.count("한글 입력") == 2 and lines.count("두 줄") == lines.count("한 번에") == 2
            assert lines.count("안 끝난") == 2 and not any("가려야" in line for line in lines)
    run(go())


def test_a_long_text_arrives_whole_as_one_line_and_once(pc):
    async def go():
        async with pc.helper():
            session = await opened(pc)
            text = "".join("%05d가나다" % number for number in range(5000))           # 40,000 letters, two deposits
            answer = await pc.typed(session, text, parts=[text[:20000], text[20000:]])
            assert answer["ok"] is True
            await pc.until(lambda: pc.lines(session) and pc.lines(session)[-1] == text, "the whole line")
            assert pc.lines(session) == [text] and _held(pc) == {}
    run(go())


@pytest.mark.parametrize("state", ["ended", "gone"])
def test_an_input_to_a_session_that_is_over_says_the_same_either_way(pc, state):
    async def go():
        async with pc.helper():
            session = await opened(pc)
            await pc.ask("stop", session=session)
            if state == "gone":
                pc.store._sessions.clear()
            told = [await pc.typed(session, "늦은 말", way=way) for way in ("direct", "pipe")]
            assert told[0]["code"] == told[1]["code"] == {"ended": "pc_session_ended", "gone": "pc_session_not_found"}[state]
    run(go())


# -- once: cut off at every place ------------------------------------------------------------------------
def _refused(pc, job):
    assert pc.loop.dispatch(job)[0] == "failed"


def test_a_line_that_breaks_before_the_text_came_types_nothing_and_never_later(pc):
    async def go():
        async with pc.helper():
            session, asked = await opened(pc), []

            def gone(_real, body):
                asked.append(body["offset"])
                raise OSError("the line is gone")

            pc.data_door = gone
            job = await pc.type(session, "사라질 말")
            await pc.until(lambda: asked, "the first ask")
            _lease_is_over(pc, job)
            assert await pc.loop.authority.oldest_pending_oracle_mesh_dispatch() is None
            assert pc.loop.dispatch(job)[:2] == ("failed", "no_reply")
            pc.data_door = None                                  # the line is back, the job is over
            await asyncio.sleep(1)
            assert pc.lines(session) == [] and pc.pipe.served == [] and _held(pc) == {}
            assert (await pc.typed(session, "다음 말"))["ok"] is True and pc.lines(session) == ["다음 말"]
    run(go())


def test_an_answer_with_the_text_that_was_lost_on_the_way_is_asked_for_again(pc):
    async def go():
        async with pc.helper():
            session, lost = await opened(pc), [0]

            def shaky(real, body):
                answer = real()
                if body["offset"] == 0 and lost[0] < 2:
                    lost[0] += 1
                    raise OSError("the answer never came")
                return answer

            pc.data_door = shaky
            assert (await pc.typed(session, "두 번 물은 말"))["ok"] is True
            assert lost == [2] and pc.lines(session) == ["두 번 물은 말"] and _held(pc) == {}
    run(go())


@pytest.mark.parametrize("wrong", ["longer", "other-letters", "refused", "nothing-deposited"])
def test_a_text_that_is_not_the_one_named_never_reaches_the_program(pc, wrong):
    async def go():
        async with pc.helper():
            session = await opened(pc)

            def answer(real, _body):
                if wrong == "refused":
                    return DoorAnswer(404, {}, b'{"ok":false}')
                said = real()
                body = json.loads(said.body)
                if "piece" in body:
                    raw = b"wrong" if wrong == "other-letters" else b"right!"
                    body["piece"].update(content=base64.b64encode(raw).decode(), size=len(raw))
                return DoorAnswer(said.status, said.headers, json.dumps(body).encode())

            if wrong != "nothing-deposited":
                pc.data_door = answer
            answer = await pc.typed(session, "right", forget=wrong == "nothing-deposited")
            assert answer["code"] == "pc_session_input_uncertain" and pc.lines(session) == []
    run(go())


def test_a_secret_is_checked_by_its_lengths_and_its_digest_is_told_to_nobody(pc):
    async def go():
        async with pc.helper():
            session, word = await opened(pc), "비밀번호7"
            digest = hashlib.sha256(word.encode()).hexdigest()

            def other(real, _body):
                said = real()
                body = json.loads(said.body)
                if "piece" in body:
                    raw = (word + "!").encode()
                    body["piece"].update(content=base64.b64encode(raw).decode(), size=len(raw))
                return DoorAnswer(said.status, said.headers, json.dumps(body).encode())

            pc.data_door = other
            answer = await pc.typed(session, word, secret=True)
            assert answer["code"] == "pc_session_input_uncertain" and pc.lines(session) == []
            rows = pc.loop.queue_db.execute("SELECT command_text FROM oracle_mesh_dispatch").fetchall()
            assert not any(digest[:8] in row[0] for row in rows)
    run(go())


def test_a_stop_before_the_text_is_here_types_nothing(pc):
    async def go():
        async with pc.helper():
            session, waiting, let_go = await opened(pc), threading.Event(), threading.Event()

            def held(real, _body):
                waiting.set()
                let_go.wait(20)
                return real()

            pc.data_door = held
            job = await pc.type(session, "멈춘 말")
            await pc.until(waiting.is_set, "the first ask")
            run_id = pc.loop.queue_db.execute(
                "SELECT run_id FROM oracle_mesh_dispatch WHERE dispatch_id=?", (job,)).fetchone()[0]
            await pc.loop.authority.cancel_oracle_mesh_dispatches_for_run(user_id=OWNER, run_id=run_id)
            let_go.set()
            pc.data_door = None
            await pc.settled(job)
            assert pc.lines(session) == [] and _held(pc) == {}
    run(go())


def test_an_input_whose_answer_is_lost_is_typed_once_and_never_again(pc):
    async def go():
        async with pc.helper():
            session = await opened(pc)
            pc.shown.set()
            pc.line_cut = True                                   # from here on no report gets through
            job = await pc.type(session, "한 번만", wait_ms=0)
            await pc.until(lambda: pc.lines(session), "the line")
            _lease_is_over(pc, job)
            assert await pc.loop.authority.oldest_pending_oracle_mesh_dispatch() is None
            assert pc.loop.dispatch(job)[:2] == ("failed", "no_reply")
            await asyncio.sleep(1)
            assert pc.lines(session) == ["한 번만"] and pc.pipe.served == [] and pc.loop.helper_row(job)[1] == 1
    run(go())


# -- in order ------------------------------------------------------------------------------------------------
def test_inputs_of_one_session_arrive_in_the_order_they_were_sent(pc):
    """Eight at once, some of them slow to be fetched, into two sessions."""
    async def go():
        async with pc.helper():
            first, second = await opened(pc), await opened(pc)
            turn = [0]

            def uneven(real, _body):
                turn[0] += 1
                if turn[0] % 3 == 1:
                    threading.Event().wait(0.4)
                return real()

            pc.data_door = uneven
            jobs = [(await pc.type(session, "%d번째" % number, wait_ms=0)) for number in range(8) for session in (first, second)]
            for job in jobs:
                await pc.settled(job)
            await pc.until(lambda: len(pc.lines(first)) == len(pc.lines(second)) == 8, "all of them")
            assert pc.lines(first) == pc.lines(second) == ["%d번째" % number for number in range(8)]
    run(go())


@pytest.mark.parametrize("first_way, then_way", [("direct", "pipe"), ("pipe", "direct"), ("direct", "direct")])
def test_the_next_input_waits_for_the_one_before_whichever_way_either_goes(pc, first_way, then_way):
    async def go():
        loop = pc.loop
        key = await loop.enrolled()
        await loop.take(key, headers=SAYS)
        opening = await pc.put("start", terminal=False)
        assert (await loop.take(key, headers=SAYS))["dispatch_id"] == opening
        loop.queue_db.execute("UPDATE oracle_mesh_dispatch SET state='done' WHERE dispatch_id=?", (opening,))
        session = opening[4:]

        async def give(way):
            if way == "direct":
                return (await loop.take(key, headers=SAYS) or {}).get("dispatch_id")
            row = await loop.authority.oldest_pending_oracle_mesh_dispatch()
            if row is None:
                return None
            nonce = hashlib.sha256(secrets.token_bytes(8)).hexdigest()
            return row["dispatch_id"] if await loop.authority.claim_oracle_mesh_dispatch(
                dispatch_id=row["dispatch_id"], nonce_sha256=nonce) else None

        one = await pc.type(session, "먼저", way=first_way)
        two = await pc.type(session, "다음", way=then_way)
        if first_way != then_way:
            assert await give(then_way) is None                  # nobody took the first one yet
        assert await give(first_way) == one
        assert await give(then_way) is None                      # it is being typed
        assert not await loop.authority.claim_oracle_mesh_dispatch(dispatch_id=two, nonce_sha256="d" * 64)
        if first_way == "direct":                                 # on the old way it holds the PC's console, as ever
            other = await loop.stage(run="run_" + "7" * 32)
            assert await give("direct") == other                  # a plain command is not held back by a waiting input
        loop.queue_db.execute("UPDATE oracle_mesh_dispatch SET state='done' WHERE dispatch_id=?", (one,))
        assert await give(then_way) == two
        await loop.client.aclose()
    run(go())


def test_an_input_nobody_took_in_its_time_does_not_hold_the_next_one_for_good(pc):
    async def go():
        loop = pc.loop
        key = await loop.enrolled()
        await loop.take(key, headers=SAYS)
        opening = await pc.put("start", terminal=False)
        assert (await loop.take(key, headers=SAYS))["dispatch_id"] == opening
        session = opening[4:]
        one, two = await pc.type(session, "지난 말"), await pc.type(session, "다음 말")
        loop.queue_db.execute("UPDATE oracle_mesh_dispatch SET termination='cancelled' WHERE dispatch_id=?", (one,))
        loop.queue_db.execute("UPDATE queue_helper_jobs SET state='ended' WHERE dispatch_id=?", (one,))
        assert (await loop.take(key, headers=SAYS))["dispatch_id"] == two
        await loop.client.aclose()
    run(go())


# -- unseen ----------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("ending", ["typed", "lost", "never-asked"])
def test_a_secret_is_in_no_row_no_record_and_no_file(pc, tmp_path, caplog, capsys, ending):
    word = "아무도-모를-말-83127"
    forms = {word.encode("utf-8"), base64.b64encode(word.encode("utf-8")), json.dumps(word).strip('"').encode(),
             word.encode("utf-16-le"), hashlib.sha256(word.encode("utf-8")).hexdigest()[:8].encode()}

    async def go():
        caplog.set_level("DEBUG")
        async with pc.helper():
            session = await opened(pc)
            if ending == "never-asked":
                pc.data_door = lambda _real, _body: DoorAnswer(404, {}, b'{"ok":false}')
            if ending == "lost":
                pc.shown.set()
                pc.line_cut = True
            job = await pc.type(session, word, secret=True, wait_ms=500)
            if ending == "lost":
                await pc.until(lambda: pc.store._sessions[session].buffer.end_offset > 8, "the masked echo")
                assert _held(pc) == {}                             # gone as soon as the helper had it
                _lease_is_over(pc, job)
                await pc.loop.authority.oldest_pending_oracle_mesh_dispatch()
            else:
                await pc.settled(job)
                await pc.loop.queue.state.pc_helper_job_store.sweep()
                assert _held(pc) == {}
        pc.loop.queue_db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        pc.loop.chat_db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        kept = {path.name: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}
        printed = capsys.readouterr()
        kept["log"] = (caplog.text + printed.out + printed.err).encode("utf-8")
        assert any(name.endswith("sqlite3") for name in kept) and len(kept) > 3
        for name, data in kept.items():
            assert not [form for form in forms if form in data], name
    run(go())
