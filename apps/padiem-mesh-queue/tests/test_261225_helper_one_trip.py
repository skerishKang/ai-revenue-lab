"""#9124: the stop state comes with the job, and a short job's reports come in one request.

The queue, the Chat routes, the door, the executor and both databases are the real ones, put together by
test_9124_helper_commands; the helper is played with its own key, because no helper speaks this yet. What it
has to do is section 27 of PADIEM_PC_HELPER_DIRECT_9124.md. One test goes through several jobs on one PC:
putting the server together is what takes the time.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import itertools
import json
from pathlib import Path
import random
import secrets
import sys
from urllib.parse import urlsplit

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "claw-connect"))
import pc_helper_one_trip as one_trip  # noqa: E402
from claw_connect import helper_direct_jobs as todays_helper  # noqa: E402
from test_9124_helper_commands import CANCEL_FIELDS, JOB_FIELDS, OUTPUT, OWNER, _run, make_loop  # noqa: E402,F401

OLD = {"X-Padiem-Device-Cancel": "1"}
NEW = {**OLD, "X-Padiem-Device-One-Trip": "1"}
WARNING = "경고\r\n".encode("utf-8")
NOTHING = hashlib.sha256(b"").hexdigest()


async def _loop(make_loop, **flags):  # noqa: F811
    loop = make_loop(**{"cancel_poll": True, "one_trip": True, **flags})
    key = await loop.enrolled()
    assert await loop.take(key, headers=NEW) is None
    return loop, key


async def _stop(loop, run):
    await loop.authority.cancel_oracle_mesh_dispatches_for_run(user_id=OWNER, run_id=run)


async def _staged(loop):
    run = "run_" + secrets.token_hex(16)
    return await loop.stage(run=run), run


async def _taken(loop, key, headers=None):
    dispatch_id, run = await _staged(loop)
    job = await loop.take(key, headers=headers or NEW)
    assert job["dispatch_id"] == dispatch_id
    return job, run


def _over(loop, job):
    """The job is over for the queue, so the next one finds the PC as the first one did."""
    loop.queue_db.execute("UPDATE oracle_mesh_dispatch SET state='failed' WHERE dispatch_id=?", (job["dispatch_id"],))


async def _waiting(loop, key):
    """A take that waits at the door, as a helper's does while it has nothing to do."""
    asking = asyncio.create_task(loop.take(key, headers={**NEW, "X-Padiem-Device-Wait": "1"}))
    while not len(loop.queue.state.pc_helper_job_store.waiting):
        await asyncio.sleep(0.01)
    return asking


async def _strict(loop, job):
    """What the stop read before a start says today."""
    answer = await loop.front(urlsplit(job["cancel_poll_url"]).path, json_body={
        "dispatch_id": job["dispatch_id"], "token": job["cancel_token"], "strict": True})
    return answer.json().get("cancelled") if answer.status_code == 200 else None


def _piece(kind, data, **more):
    return {"kind": kind, "data": base64.b64encode(data).decode("ascii"), **more}


def _final(stdout=b"", stderr=b"", status="ok", exit_code=0, **more):
    return {"kind": "final", "status": status, "exit_code": exit_code, "stdout_bytes": len(stdout),
            "stdout_sha256": hashlib.sha256(stdout).hexdigest(), "stderr_bytes": len(stderr),
            "stderr_sha256": hashlib.sha256(stderr).hexdigest(), **more}


def _short(attempt=1):
    """All a short command has to say."""
    return [{"kind": "started", "attempt": attempt}, _piece("stdout", OUTPUT, attempt=attempt),
            _piece("stderr", WARNING, attempt=attempt), _final(OUTPUT, WARNING, attempt=attempt)]


def _bundle(reports):
    """The reports' own bodies, each as it would be sent alone."""
    return {"kind": "bundle", "reports": [json.dumps(report) for report in reports]}


def _inbox(loop, job, *, times=False):
    row = loop.queue_db.execute(
        "SELECT * FROM queue_helper_report_inbox WHERE dispatch_id=?", (job["dispatch_id"],)).fetchone()
    return None if row is None else {
        name: row[name] for name in row.keys() if name != "dispatch_id" and (times or not name.endswith("_at"))}


def _files(loop, job):
    directory = loop.queue.state.pc_helper_report_store.directory
    found = directory.glob(job["dispatch_id"] + ".*") if directory.is_dir() else []
    return {path.suffix[1:]: path.read_bytes() for path in found}


def _receipts(loop, job):
    return [tuple(row) for row in loop.queue_db.execute(
        "SELECT receipt_kind, termination, exit_code, result_sha256, result_bytes, finished_at IS NOT NULL "
        "FROM oracle_mesh_result_attempts WHERE dispatch_id=?", (job["dispatch_id"],))]


# -- the stop state with the job ------------------------------------------------------------------
@pytest.mark.parametrize("queue", [True, False], ids=["queue-on", "queue-off"])
def test_only_a_helper_that_says_so_and_both_switches_change_the_answer(make_loop, queue):
    async def run():
        loop = make_loop(cancel_poll=True, one_trip=queue)
        key = await loop.enrolled()
        changed = []
        for chat, headers in itertools.product((True, False), (NEW, OLD, {"X-Padiem-Device-One-Trip": "1"}, {})):
            loop.chat.state.pc_helper_one_trip_enabled = chat
            assert await loop.take(key, headers=headers) is None
            job, _ = await _taken(loop, key, headers or {"X-Nothing": "1"})
            cancel = CANCEL_FIELDS if "X-Padiem-Device-Cancel" in headers else set()
            if queue and chat and headers == NEW:
                changed.append(job)
                assert set(job) == JOB_FIELDS | cancel | {"one_trip"}
                assert job["one_trip"] == {"good_for": one_trip.STOP_GOOD_FOR, "cancelled": False}
            else:                                                # what every helper of today knows how to read
                assert set(job) == JOB_FIELDS | cancel, (chat, headers)
                assert set(job) in (todays_helper._JOB_FIELDS, todays_helper._JOB_FIELDS | todays_helper._JOB_CANCEL_FIELDS)
            _over(loop, job)
        assert len(changed) == (1 if queue else 0)
        # Even a queue that says the word to everybody: this host passes it on to nobody who did not ask.
        real = loop.client.call

        async def to_everybody(method, **arguments):
            answer = await real(method, **arguments)
            if method == "take_pc_helper_job" and isinstance(answer.get("job"), dict):
                answer["job"]["one_trip"] = {"good_for": one_trip.STOP_GOOD_FOR, "cancelled": False}
            return answer

        loop.client.call = to_everybody
        for chat, headers in itertools.product((True, False), (NEW, OLD, {"X-Padiem-Device-One-Trip": "1"}, {})):
            loop.chat.state.pc_helper_one_trip_enabled = chat
            job, _ = await _taken(loop, key, headers or {"X-Nothing": "1"})
            assert ("one_trip" in job) is (chat and headers == NEW), (chat, headers)
            _over(loop, job)
        await loop.client.aclose()

    _run(run())


def test_a_job_stopped_before_it_is_handed_over_is_not_handed_over(make_loop):
    async def run():
        loop, key = await _loop(make_loop)
        jobs = loop.queue.state.pc_helper_job_store
        real = jobs._take
        for held in (False, True):
            run_id = "run_" + secrets.token_hex(16)
            asking = await _waiting(loop, key) if held else None

            async def stopped_first(link_id, run_id=run_id):
                await _stop(loop, run_id)
                return await real(link_id)

            jobs._take = stopped_first
            dispatch_id = await loop.stage(run=run_id)
            assert await (asking if held else loop.take(key, headers=NEW)) is None, held
            assert loop.dispatch(dispatch_id)[1:3] == ("cancelled", None), held
            jobs._take = real
        await loop.client.aclose()

    _run(run())


def test_a_stop_in_the_moment_of_the_handing_over_is_told_with_the_job_and_nothing_runs(make_loop):
    """The claim is made, and the stop comes before the answer leaves."""
    async def run():
        loop, key = await _loop(make_loop)
        real = loop.authority.claim_for_helper_link
        for held in (False, True):
            run_id = "run_" + secrets.token_hex(16)
            asking = await _waiting(loop, key) if held else None

            async def stopped_right_after(run_id=run_id, **asked):
                lease = await real(**asked)
                await _stop(loop, run_id)
                return lease

            loop.authority.claim_for_helper_link = stopped_right_after
            dispatch_id = await loop.stage(run=run_id)
            job = await (asking if held else loop.take(key, headers=NEW))
            loop.authority.claim_for_helper_link = real
            assert job["dispatch_id"] == dispatch_id and job["one_trip"]["cancelled"] is True, held
            assert await _strict(loop, job) is True              # the read of today would have said the same
            # The helper starts nothing and says so; that is the job's end.
            answer = await loop.report(key, dispatch_id, 1, _final(status="cancelled", exit_code=None, attempt=1))
            assert answer.status_code == 200
            assert (await asyncio.to_thread(loop.executor(asyncio.get_running_loop()).run_once))["ok"] is True
            assert [row[0] for row in _receipts(loop, job)] == ["cancel_ack"], held
            assert loop.dispatch(dispatch_id)[1] == "cancelled"
        await loop.client.aclose()

    _run(run())


def test_a_stop_after_the_handing_over_is_told_with_the_first_word_of_the_helper(make_loop):
    async def run():
        loop, key = await _loop(make_loop)
        job, run_id = await _taken(loop, key)
        assert job["one_trip"]["cancelled"] is False
        started, more = {"kind": "started", "attempt": 1}, {"kind": "running", "attempt": 1}
        before = await loop.report(key, job["dispatch_id"], 1, _bundle([started]))
        assert before.json() == {"ok": True, "received": "accepted", "next_seq": 2, "released": False, "cancelled": False}
        await _stop(loop, run_id)
        after = await loop.report(key, job["dispatch_id"], 2, _bundle([more]))
        assert after.json() == {"ok": True, "received": "accepted", "next_seq": 3, "released": False, "cancelled": True}
        # An answer that was lost is asked for again and says it too; a report sent alone is answered as ever.
        again = await loop.report(key, job["dispatch_id"], 2, _bundle([more]))
        assert again.json() == {"ok": True, "received": "duplicate", "next_seq": 3, "released": False, "cancelled": True}
        alone = await loop.report(key, job["dispatch_id"], 3, more)
        assert alone.json() == {"ok": True, "received": "accepted", "next_seq": 4, "released": False}
        await loop.client.aclose()

    _run(run())


def test_what_the_queue_cannot_read_is_not_told_and_the_helper_asks_as_before(make_loop, caplog):
    async def run():
        loop, key = await _loop(make_loop)
        real = loop.authority.oracle_mesh_dispatch_cancellation

        async def unreadable(**_):
            raise RuntimeError("private words of the store")

        loop.authority.oracle_mesh_dispatch_cancellation = unreadable
        job, _ = await _taken(loop, key)
        assert job["one_trip"] == {"good_for": one_trip.STOP_GOOD_FOR}
        answer = await loop.report(key, job["dispatch_id"], 1, _bundle([{"kind": "started", "attempt": 1}]))
        assert answer.json() == {"ok": True, "received": "accepted", "next_seq": 2, "released": False}
        loop.authority.oracle_mesh_dispatch_cancellation = real
        assert await _strict(loop, job) is False
        # A job whose time is over is not known to the stop read either.
        loop.queue_db.execute("UPDATE oracle_mesh_dispatch SET expires_at='2020-01-01T00:00:00Z' WHERE dispatch_id=?",
                              (job["dispatch_id"],))
        assert await one_trip.stop_state(loop.authority, job["dispatch_id"]) == {} and await _strict(loop, job) is None
        await loop.client.aclose()

    _run(run())
    assert "pc_helper_one_trip=stop_unread error=RuntimeError" in caplog.text
    assert "private words" not in caplog.text


def test_no_job_that_was_stopped_before_its_answer_left_is_ever_started(make_loop):
    """Sixty takes with a stop thrown in at any moment around each of them."""
    turns, count = random.Random(261225), {"told": 0, "started": 0, "none": 0}

    async def run():
        loop, key = await _loop(make_loop)
        order, moment = {}, itertools.count()
        cancel, state = loop.authority.cancel_oracle_mesh_dispatches_for_run, loop.authority.oracle_mesh_dispatch_cancellation

        async def read(**asked):
            for _ in range(turns.randrange(0, 60)):              # the queue is busy between the claim and the read
                await asyncio.sleep(0)
            said = await state(**asked)
            order[asked["dispatch_id"], "read"] = next(moment)
            return said

        loop.authority.oracle_mesh_dispatch_cancellation = read
        for _ in range(60):
            dispatch_id, run_id = await _staged(loop)

            async def stopping():
                for _ in range(turns.randrange(0, 200)):
                    await asyncio.sleep(0)
                await cancel(user_id=OWNER, run_id=run_id)
                order[dispatch_id, "stopped"] = next(moment)

            async def asking():
                for _ in range(turns.randrange(0, 60)):
                    await asyncio.sleep(0)
                return await loop.take(key, headers=NEW)

            job, _ = await asyncio.gather(asking(), stopping())
            if job is None:                                      # stopped before anybody had it: nobody gets it
                count["none"] += 1
                continue
            assert job["dispatch_id"] == dispatch_id
            stopped_first = order[dispatch_id, "stopped"] < order[dispatch_id, "read"]
            assert job["one_trip"]["cancelled"] is stopped_first
            count["told" if stopped_first else "started"] += 1
            if not stopped_first:
                # It was started; the stop that came later is in the answer to the helper's first word.
                answer = await loop.report(key, dispatch_id, 1, _bundle([{"kind": "started", "attempt": 1}]))
                assert answer.json()["cancelled"] is True
            _over(loop, job)
        await loop.client.aclose()

    _run(run())
    assert sum(count.values()) == 60 and all(count.values()), count


# -- several reports in one request ------------------------------------------------------------------
@pytest.mark.parametrize("results", [False, True], ids=["executor", "chat"])
def test_a_short_command_takes_two_requests_and_leaves_what_six_left(make_loop, results):
    async def run():
        loop, key = await _loop(make_loop, results=results)
        asked, real = [], loop._post

        async def counted(app, base, path, **sent):
            if app is loop.door and not path.endswith("mesh-reads/result"):
                asked.append(path)
            return await real(app, base, path, **sent)

        loop._post = counted
        left, trips = {}, {}
        for way in ("alone", "together"):
            told = len(loop.messages())
            asked.clear()
            job, _ = await _taken(loop, key)
            reports = _short()
            if way == "alone":
                assert await _strict(loop, job) is False
                answers = [await loop.report(key, job["dispatch_id"], seq, report) for seq, report in enumerate(reports, 1)]
            else:
                assert job["one_trip"]["cancelled"] is False
                answers = [await loop.report(key, job["dispatch_id"], 1, _bundle(reports))]
            trips[way] = len(asked)
            if results:
                assert answers[-1].json() == {"ok": True, "released": True}
            else:
                assert answers[-1].json() == {"ok": True, "received": "accepted", "next_seq": 5, "released": False}
                inbox = _inbox(loop, job), _files(loop, job)
                assert (await asyncio.to_thread(loop.executor(asyncio.get_running_loop()).run_once))["ok"] is True
                left.setdefault("inbox", []).append(inbox)
            left[way] = (_receipts(loop, job), loop.dispatch(job["dispatch_id"])[:2],
                         [text.replace(job["dispatch_id"], "#") for text in loop.messages()[told:]])
        assert left["alone"] == left["together"] and left["alone"][1] == ("done", "exited")
        assert len(left["alone"][0]) == len(left["alone"][2]) == 1
        if not results:
            assert left["inbox"][0] == left["inbox"][1]          # the row to the last digest, and every byte
        assert trips == {"alone": 6, "together": 2}
        await loop.client.aclose()

    _run(run())


async def _nothing_taken(loop, key, job, before, *, seq=1):
    """What the inbox holds is what it held, and the same reports sent alone are taken from there on."""
    assert (_inbox(loop, job, times=True), _files(loop, job)) == before
    for place, report in enumerate(_short(), 1):
        if place >= seq:
            answer = await loop.report(key, job["dispatch_id"], place, report)
            assert answer.json()["received"] == "accepted", (place, answer.text)
    assert _files(loop, job) == {"stdout": OUTPUT, "stderr": WARNING}


WRONG = {
    "empty": lambda good: [], "piece that is no base64": lambda good: [good[0], {**good[1], "data": "?"}, *good[2:]],
    "empty piece": lambda good: [good[0], {**good[1], "data": ""}, *good[2:]],
    "unknown sort": lambda good: [*good[:3], {"kind": "later", "attempt": 1}],
    "end in the middle": lambda good: [good[0], good[3], good[1], good[2]],
    "two ends": lambda good: [*good, good[3]], "two attempts": lambda good: [*good[:3], {**good[3], "attempt": 2}],
    "one without its attempt": lambda good: [{"kind": "started"}, *good[1:]],
    "a bundle in it": lambda good: [good[0], _bundle(good[1:])]}


def test_one_wrong_report_and_none_of_them_is_taken(make_loop):
    """Nine ways of being wrong, as a job's first word and after one report was taken."""
    async def run():
        loop, key = await _loop(make_loop)
        for taken, wrong in itertools.product((0, 1), WRONG):
            job, _ = await _taken(loop, key)
            if taken:
                assert (await loop.report(key, job["dispatch_id"], 1, _short()[0])).status_code == 200
            before = _inbox(loop, job, times=True), _files(loop, job)
            answer = await loop.report(key, job["dispatch_id"], 1 + taken, _bundle(WRONG[wrong](_short())))
            assert (answer.status_code, answer.json()["error"]["code"]) == (400, "helper_report_invalid"), wrong
            await _nothing_taken(loop, key, job, before, seq=1 + taken)
            _over(loop, job)
        await loop.client.aclose()

    _run(run())


NOT_BUNDLES = [
    {"kind": "bundle"}, {"kind": "bundle", "reports": None}, {"kind": "bundle", "reports": "started"},
    {"kind": "bundle", "reports": [{"kind": "started"}]}, {"kind": "bundle", "reports": ["\ud800"]},
    {"kind": "bundle", "reports": ['{"kind":"started"}'], "attempt": 1}, {"reports": ['{"kind":"started"}']},
    {"kind": "started", "reports": ['{"kind":"started"}']}, ['{"kind":"started"}']]


def test_what_is_not_a_bundle_is_refused(make_loop):
    async def run():
        loop, key = await _loop(make_loop)
        job, _ = await _taken(loop, key)
        for body in NOT_BUNDLES:
            answer = await loop.report(key, job["dispatch_id"], 1, body)
            assert answer.status_code == 400 and _inbox(loop, job) is None, body
        await loop.client.aclose()

    _run(run())


def test_what_would_leave_half_of_the_output_leaves_none_of_it(make_loop):
    """An end that does not fit its output, and output over the disk guard: as for reports sent alone, but whole."""
    async def run():
        loop, key = await _loop(make_loop)
        good = _short()
        for how in ("bytes", "digest"):
            job, _ = await _taken(loop, key)
            bad = {**good[3], "stdout_bytes": 1} if how == "bytes" else {**good[3], "stderr_sha256": NOTHING}
            answer = await loop.report(key, job["dispatch_id"], 1, _bundle([*good[:3], bad]))
            assert (answer.status_code, answer.json()["next_seq"]) == (409, 1), how
            assert answer.json()["error"]["code"] == "helper_report_output_mismatch"
            row = _inbox(loop, job)
            assert (row["next_seq"], row["stdout_bytes"], row["stderr_bytes"], row["final_json"]) == (1, 0, 0, None)
            assert row["refused"] == "output_mismatch" and _files(loop, job) == {}, how
            _over(loop, job)
        loop.queue.state.pc_helper_report_store.job_bytes = len(OUTPUT) + 1      # the second piece does not fit
        job, _ = await _taken(loop, key)
        answer = await loop.report(key, job["dispatch_id"], 1, _bundle(good))
        assert (answer.status_code, answer.json()["next_seq"]) == (413, 1) and _files(loop, job) == {}
        await loop.client.aclose()

    _run(run())


def test_a_queue_that_breaks_in_the_middle_took_nothing_and_no_byte_twice(make_loop):
    """The second file cannot be written, or everything but the row is: the same bundle is sent again."""
    async def run():
        loop, key = await _loop(make_loop)
        reports = loop.queue.state.pc_helper_report_store
        for breaks, at in (("_put", 2), ("_save", 1)):
            job, _ = await _taken(loop, key)
            real, calls = getattr(reports, breaks), []

            def broken(*given, real=real, calls=calls, at=at, **named):
                calls.append(1)
                if len(calls) == at:
                    raise OSError("no room")
                return real(*given, **named)

            setattr(reports, breaks, broken)
            answer = await loop.report(key, job["dispatch_id"], 1, _bundle(_short()))
            assert answer.status_code == 503 and _inbox(loop, job) is None, breaks
            answer = await loop.report(key, job["dispatch_id"], 1, _bundle(_short()))
            assert answer.json()["received"] == "accepted", breaks
            assert _files(loop, job) == {"stdout": OUTPUT, "stderr": WARNING}, breaks
            delattr(reports, breaks)
            _over(loop, job)
        await loop.client.aclose()

    _run(run())


def test_the_numbers_and_digests_of_a_bundle_are_those_of_its_reports(make_loop):
    async def run():
        loop, key = await _loop(make_loop)
        job, _ = await _taken(loop, key)
        good = _short()

        async def said(seq, body):
            answer = (await loop.report(key, job["dispatch_id"], seq, body)).json()
            return answer.get("received") or answer["error"]["code"].removeprefix("helper_report_"), answer["next_seq"]

        assert await said(2, _bundle(good[1:3])) == ("out_of_order", 1) and _inbox(loop, job) is None
        assert await said(1, _bundle(good[:2])) == ("accepted", 3)
        assert _inbox(loop, job)["last_sha256"] == hashlib.sha256(json.dumps(good[1]).encode()).hexdigest()
        # Any of them alone, or the same bundle, is known again; another body under the newest number is not.
        assert await said(2, good[1]) == await said(1, good[0]) == await said(1, _bundle(good[:2])) == ("duplicate", 3)
        other = _piece("stdout", b"other", attempt=1)
        assert await said(2, other) == await said(1, _bundle([good[0], other])) == ("conflict", 3)
        # One that begins with what is here already adds only the rest, and not when what is here was another.
        before = _inbox(loop, job, times=True), _files(loop, job)
        assert await said(2, _bundle([other, good[2]])) == ("conflict", 3)
        assert (_inbox(loop, job, times=True), _files(loop, job)) == before
        assert await said(2, _bundle(good[1:3])) == ("accepted", 4)
        assert _files(loop, job) == {"stdout": OUTPUT, "stderr": WARNING}
        assert await said(4, _bundle([{"kind": "running", "attempt": 1}, good[3]])) == ("accepted", 6)
        assert await said(5, good[3]) == ("duplicate", 6)
        assert await said(6, _bundle([{"kind": "running", "attempt": 1}])) == ("closed", 6)
        assert await said(1, _bundle([{**report, "attempt": 2} for report in good])) == ("stale_attempt", 6)
        await loop.client.aclose()

    _run(run())


def test_a_bundle_from_the_beginning_replaces_a_file_that_was_lost(make_loop):
    async def run():
        loop, key = await _loop(make_loop)
        job, _ = await _taken(loop, key)
        assert (await loop.report(key, job["dispatch_id"], 1, _bundle(_short()))).json()["received"] == "accepted"
        loop.queue.state.pc_helper_report_store._path(job["dispatch_id"], "stdout").write_bytes(b"\0" * len(OUTPUT))
        answer = await loop.report(key, job["dispatch_id"], 1, _bundle(_short()))
        assert answer.json()["received"] == "accepted" and _files(loop, job) == {"stdout": OUTPUT, "stderr": WARNING}
        await loop.client.aclose()

    _run(run())


def test_the_answer_to_the_whole_job_is_lost_and_the_same_bundle_is_let_go_and_stored_once(make_loop):
    async def run():
        loop, key = await _loop(make_loop, results=True)
        told, (job, _) = len(loop.messages()), await _taken(loop, key)
        for body in (_bundle(_short()), _bundle(_short()), _short()[3]):      # the last one alone, as a helper keeps asking
            seq = 4 if body["kind"] == "final" else 1
            assert (await loop.report(key, job["dispatch_id"], seq, body)).json() == {"ok": True, "released": True}
        assert len(_receipts(loop, job)) == 1 and len(loop.messages()) == told + 1
        await loop.client.aclose()

    _run(run())


# -- off, and older ones on the other side ------------------------------------------------------------
def test_switched_off_a_bundle_is_no_report_and_the_reports_alone_go_on(make_loop):
    """The switch went off while the helper had the job: it hears 400 and sends the very same reports alone."""
    async def run():
        loop, key = await _loop(make_loop)
        job, _ = await _taken(loop, key)
        loop.queue.state.pc_helper_report_store.bundles = False
        answer = await loop.report(key, job["dispatch_id"], 1, _bundle(_short()))
        assert (answer.status_code, answer.json()["error"]["code"]) == (400, "helper_report_invalid")
        await _nothing_taken(loop, key, job, (None, {}))
        await loop.client.aclose()

    _run(run())


def test_a_queue_from_before_this_is_asked_without_the_word_and_still_waits(make_loop):
    async def run():
        loop, key = await _loop(make_loop)
        jobs = loop.queue.state.pc_helper_job_store
        real, waited = jobs.take_pc_helper_job, []

        async def older(*, node, body_sha256, device_proof, cancel_opt_in=False, wait=0):
            waited.append(wait)
            return await real(node=node, body_sha256=body_sha256, device_proof=device_proof,
                              cancel_opt_in=cancel_opt_in, wait=wait)

        jobs.take_pc_helper_job = older
        for wait in ({}, {"X-Padiem-Device-Wait": "1"}):
            dispatch_id, _ = await _staged(loop)
            job = await loop.take(key, headers={**NEW, **wait})
            assert job["dispatch_id"] == dispatch_id and set(job) == JOB_FIELDS | CANCEL_FIELDS
            _over(loop, job)
        assert waited == [0, 1]
        await loop.client.aclose()

    _run(run())


def test_without_its_ground_the_switch_says_one_line_and_stays_off(make_loop, capsys):
    for flags, off in (({"commands": False}, True), ({"cancel_poll": False}, True), ({}, False)):
        loop = make_loop(**{"cancel_poll": True, "one_trip": True, **flags})
        said = "pc_helper_one_trip=off reason=helper_commands_or_cancel_poll_off" in capsys.readouterr().out
        assert said is off, flags
        assert loop.queue.state.pc_helper_job_store.one_trip is not off
        assert loop.queue.state.pc_helper_report_store.bundles is not off


def test_a_word_of_another_shape_is_not_passed_on():
    from app.pc_helper_one_trip_door import one_trip_field

    good = {"good_for": 5, "cancelled": True}
    assert one_trip_field({"one_trip": good}) == {"one_trip": good}
    assert one_trip_field({"one_trip": {"good_for": 5}}) == {"one_trip": {"good_for": 5}}
    for word in (None, {}, {"cancelled": False}, {"good_for": 0}, {"good_for": True}, {"good_for": "5"},
                 {"good_for": 5, "cancelled": None}, {"good_for": 5, "cancelled": 0}, {**good, "more": 1}):
        assert one_trip_field({"one_trip": word}) == {}, word


def test_the_installer_keeps_a_prior_value_and_writes_off_for_a_new_install():
    script = (Path(__file__).resolve().parents[1] / "deploy" / "install.sh").read_text(encoding="utf-8")
    assert "PC_HELPER_ONE_TRIP=$(grep -s '^MESH_QUEUE_PC_HELPER_ONE_TRIP=' \"$ROOT/queue.env\"" in script
    assert "PC_HELPER_ONE_TRIP=$" "{PC_HELPER_ONE_TRIP:-off}" in script
    assert "MESH_QUEUE_PC_HELPER_ONE_TRIP=$PC_HELPER_ONE_TRIP" in script
