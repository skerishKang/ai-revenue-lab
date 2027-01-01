"""#9124 desktop: screen steps from the queue to the helper's hands and back, with the line cut everywhere.

The one thing these tests hold: a click, a text or a combo is pressed once or not at all, whatever ends in
between, and what nobody can know is said as unknown. Only the Windows layer is a stand-in.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sys
import threading

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent / "_support"))

from test_9124_helper_commands import OUTPUT, OWNER, RUN, make_loop  # noqa: E402,F401  (the fixture)
from queue_helper_desktop import DesktopPc, run as _run  # noqa: E402

SECRET_TEXT = "비밀 글 😀 7391"
UNKNOWN, UNDONE = ("failed", "no_reply"), ("failed", "not_executed")


@pytest.fixture(params=[False, True], ids=["executor", "chat"])
def pc(request, make_loop, tmp_path, monkeypatch):  # noqa: F811
    """Whoever stores what the helper answered: the executor, or the Chat host with its switch on."""
    return DesktopPc(make_loop, tmp_path, monkeypatch, results=request.param)


def _presses(pc):
    """Buttons and keys that went down."""
    return [event for event in pc.win.pressed() if not event[2]]


async def _never_again(pc, job, presses, ends):
    """Nobody is given the step any more, on either path, and it was pressed exactly so often."""
    assert await pc.for_the_executor() is None
    assert pc.state(job) == ends
    async with pc.helper():
        seen = len(pc.jobs_seen)
        await asyncio.sleep(0.6)
        assert len(pc.jobs_seen) == seen
    assert len(_presses(pc)) == presses


INPUTS = {
    "click": (lambda pc: pc.stage("desktop:click\n960,540"), 1),
    "keys": (lambda pc: pc.stage("desktop:keys\nctrl+s"), 2),
    "type": (lambda pc: pc.stage_text("가나"), 2),
}


@pytest.fixture(params=sorted(INPUTS))
def an_input(request):
    return INPUTS[request.param]


def test_a_look_a_click_a_text_and_a_combo_are_done_once_and_land(pc, capfd, caplog):
    async def go():
        async with pc.helper():
            look = await pc.look()
            for stage, count in ((pc.stage("desktop:click\n960,540"), 1), (pc.stage_text(SECRET_TEXT), None),
                                 (pc.stage("desktop:keys\nctrl+s"), 2)):
                before = len(_presses(pc))
                job = await stage
                await pc.landed(job, ("done", "acted"))
                assert count is None or len(_presses(pc)) - before == count
                assert await pc.for_the_executor() is None
            assert [job["desktop_op"]["op"] for job in pc.jobs_seen] == ["capture", "click", "type", "keys"]
            assert all(job["command_text"] is None and job["kind"] == "desktop" for job in pc.jobs_seen)
            assert pc.jobs_seen[1]["desktop_op"]["screen"] == pc.win.layouts[-1].monitor_token(
                next(item for item in pc.win.layouts[-1].monitors if item.primary))
            messages = pc.loop.messages()
            assert "연결된 PC: 화면 캡처" in messages[0] and look in messages[0]
            assert "연결된 PC: 마우스 클릭" in messages[1] and "PC에 입력을 보냈습니다" in messages[1]
            assert not any("COM1" in message or "릴레이" in message for message in messages)
            # The picture does not stay on the queue's disk, and the text is in no table, file or log.
            assert not [path for path in Path(pc.jobs.history.helper_reports.directory).glob(look + "*")]
            assert not any(SECRET_TEXT in str(tuple(row)) for table in (
                "oracle_mesh_dispatch", "queue_helper_jobs", "queue_helper_report_inbox", "queue_background_dispatch")
                for row in pc.loop.queue_db.execute("SELECT * FROM " + table))
            assert not any(SECRET_TEXT in message for message in messages)
            out, err = capfd.readouterr()
            for private in (SECRET_TEXT, "960,540", "ctrl+s"):
                assert private not in out + err + caplog.text
    _run(go())


@pytest.mark.parametrize("results", [False, True], ids=["executor", "chat"])
def test_scroll_flows_from_server_through_the_helper_once(results, make_loop, tmp_path, monkeypatch):
    pc = DesktopPc(make_loop, tmp_path, monkeypatch, results=results)
    async def go():
        async with pc.helper():
            look = await pc.look()
            job = await pc.stage("desktop:scroll\n960,540,down,2")
            await pc.landed(job, ("done", "acted"))
            assert any(event == ("wheel", -240, False) for event in pc.win.sent)
            assert pc.jobs_seen[-1]["desktop_op"] == {
                "v": 1, "op": "scroll", "x": 960, "y": 540, "direction": "down", "steps": 2,
                "screen": pc.win.layouts[-1].monitor_token(
                    next(item for item in pc.win.layouts[-1].monitors if item.primary)),
            }
            assert pc.loop.messages()[-1].find("스크롤") >= 0
            assert look
    _run(go())


@pytest.mark.parametrize("op,button,count", [("click", "left", 2), ("double_click", "left", 4), ("right_click", "right", 2)])
@pytest.mark.parametrize("results", [False, True], ids=["executor", "chat"])
def test_added_clicks_flow_with_exact_buttons_and_count(op, button, count, results, make_loop, tmp_path, monkeypatch):
    pc = DesktopPc(make_loop, tmp_path, monkeypatch, results=results)
    async def go():
        async with pc.helper():
            look = await pc.look()
            before = len(_presses(pc))
            job = await pc.stage(f"desktop:{op}\n960,540")
            await pc.landed(job, ("done", "acted"))
            events = [event for event in pc.win.sent if event[0] == "button"]
            assert len(events) == count
            assert [event[1:] for event in events] == [
                (button, False), (button, True)
            ] * (2 if op == "double_click" else 1)
            assert pc.jobs_seen[-1]["desktop_op"] == {
                "v": 1, "op": op, "x": 960, "y": 540,
                "screen": pc.win.layouts[-1].monitor_token(
                    next(item for item in pc.win.layouts[-1].monitors if item.primary)),
            }
            assert look
    _run(go())


@pytest.mark.parametrize("results", [False, True], ids=["executor", "chat"])
def test_old_helper_refuses_scroll_but_keeps_old_click_path(results, make_loop, tmp_path, monkeypatch):
    pc = DesktopPc(make_loop, tmp_path, monkeypatch, results=results)
    async def go():
        async with pc.helper(desktop_actions=False):
            await pc.look()
            before = len(pc.win.pressed())
            scroll = await pc.stage("desktop:scroll\n960,540,up,1")
            await pc.landed(scroll, ("failed", "helper_update_required"))
            assert len(pc.win.pressed()) == before
            for op in ("double_click", "right_click"):
                rejected = await pc.stage(f"desktop:{op}\n960,540")
                await pc.landed(rejected, ("failed", "helper_update_required"))
                assert len(pc.win.pressed()) == before
                row = pc.loop.queue_db.execute(
                    "SELECT termination FROM oracle_mesh_dispatch WHERE dispatch_id=?", (rejected,)
                ).fetchone()
                assert row[0] == "helper_update_required"
            row = pc.loop.queue_db.execute(
                "SELECT termination FROM oracle_mesh_dispatch WHERE dispatch_id=?", (scroll,)
            ).fetchone()
            assert row[0] == "helper_update_required"
            click = await pc.stage("desktop:click\n960,540")
            await pc.landed(click, ("done", "acted"))
            assert len(pc.win.pressed()) == before + 2
    _run(go())


@pytest.mark.parametrize("change", ["layout", "outside"])
def test_scroll_does_not_roll_when_layout_or_point_is_invalid(change, make_loop, tmp_path, monkeypatch):
    pc = DesktopPc(make_loop, tmp_path, monkeypatch)
    async def go():
        async with pc.helper():
            await pc.look()
            if change == "layout":
                from desktop_stand_in import Layout, monitor
                pc.win.layouts.append(Layout((monitor(0, 0, 1600, 900, primary=True),)))
            coord = "65535,65535" if change == "outside" else "960,540"
            before = len([event for event in pc.win.sent if event[0] == "wheel"])
            job = await pc.stage(f"desktop:scroll\n{coord},up,1")
            await pc.landed(job, ("failed", "not_executed"))
            assert len([event for event in pc.win.sent if event[0] == "wheel"]) == before
    _run(go())


def test_taken_scroll_with_lost_answer_is_not_rolled_again(make_loop, tmp_path, monkeypatch):
    pc = DesktopPc(make_loop, tmp_path, monkeypatch)
    async def go():
        async with pc.helper():
            await pc.look()
            def lose_answer(job, body, answer):
                if b"final" in body:
                    raise OSError("response lost")
            pc.after_report = lose_answer
            job = await pc.stage("desktop:scroll\n960,540,down,1")
            await pc.until(lambda: any(event[0] == "wheel" for event in pc.win.sent), "the wheel stand-in")
            await pc.until(lambda: pc.final_there(job), "the final result")
            count = len([event for event in pc.win.sent if event[0] == "wheel"])
        pc.after_report = lambda job, body, answer: None
        pc.lapse(job)
        await _never_again(pc, job, 1, ("failed", "no_reply"))
        assert len([event for event in pc.win.sent if event[0] == "wheel"]) == count == 1
    _run(go())


@pytest.mark.parametrize("queue_on,chat_on", [(False, False), (True, False), (False, True)])
def test_with_either_half_of_the_switch_off_every_step_stays_on_the_old_path(
        make_loop, tmp_path, monkeypatch, capfd, queue_on, chat_on):  # noqa: F811
    async def go():
        pc = DesktopPc(make_loop, tmp_path, monkeypatch, queue_on=queue_on, chat_on=chat_on)
        async with pc.helper():
            capfd.readouterr()
            job = await pc.stage("desktop:click\n1,2")
            assert pc.loop.helper_row(job) is None
            assert await pc.for_the_executor() == job and pc.jobs_seen == []
            if not queue_on:
                assert "kind=other reason=not_a_direct_command" in capfd.readouterr().out
    _run(go())


def test_a_helper_that_does_not_say_it_runs_screen_steps_never_gets_one(pc):
    async def go():
        async with pc.helper(desktop=False):
            for op in ("desktop:capture", "desktop:click\n1,2", "desktop:keys\nenter"):
                job = await pc.stage(op)
                assert pc.loop.helper_row(job) is None and await pc.for_the_executor() == job
                await pc.loop.authority.cancel_oracle_mesh_dispatches_for_run(user_id=OWNER, run_id=RUN)
            assert pc.jobs_seen == []
    _run(go())


def test_without_the_public_stop_read_the_switch_says_one_line_and_stays_off(
        make_loop, tmp_path, monkeypatch, capfd):  # noqa: F811
    pc = DesktopPc(make_loop, tmp_path, monkeypatch, cancel_poll=False)
    assert pc.jobs.desktop_jobs is False
    assert "pc_helper_desktop=off reason=cancel_poll_off" in capfd.readouterr().out


# -- the line cut at each place ------------------------------------------------------

def test_the_answer_with_the_step_is_lost_right_after_the_take(pc, an_input):
    """Chat, the queue or the line ends after the queue gave the step away: nobody knows, nobody repeats."""
    async def go():
        stage, _ = an_input
        async with pc.helper():
            await pc.look()

            def cut(job):
                raise OSError("the line is gone")

            pc.after_take = cut
            job = await stage(pc)
            await pc.until(lambda: len(pc.jobs_seen) == 2, "the take")
        pc.after_take = lambda job: None
        pc.lapse(job)
        await _never_again(pc, job, 0, UNKNOWN)
    _run(go())


def test_the_helper_ends_right_after_the_press(pc, an_input):
    async def go():
        stage, presses = an_input

        def gone(body):
            raise OSError("the process is gone")

        async with pc.helper():
            await pc.look()
            pc.before_report = gone
            job = await stage(pc)
            await pc.until(lambda: len(_presses(pc)) == presses, "the press")
        pc.before_report = lambda body: None
        # The next helper asks while the lease still runs, and after it ran out.
        async with pc.helper():
            await asyncio.sleep(0.5)
            assert len(pc.jobs_seen) == 2
        pc.lapse(job)
        await _never_again(pc, job, presses, UNKNOWN)
    _run(go())


def test_the_answer_to_the_result_is_lost_and_it_is_sent_again_but_not_pressed_again(pc, an_input):
    async def go():
        stage, presses = an_input
        finals = []

        async with pc.helper():
            look = await pc.look()

            def first_is_lost(job, body, answer):
                # The look's own last answer may still be on its way to the helper: it is not the one to lose.
                if job != look and b"final" in body:
                    finals.append((job, body, json.loads(answer.body).get("released")))
                    if len(finals) == 1:
                        raise OSError("the line is gone")

            pc.after_report = first_is_lost
            job = await stage(pc)
            await pc.landed(job, ("done", "acted"))
            # The step can be done before the helper has lost the answer: wait until it lost it, sent the very
            # same report again and heard that it may let go.
            await pc.until(lambda: len(finals) > 1 and finals[-1][2] is True, "the result sent again and let go")
            assert {(sent, body) for sent, body, _ in finals} == {(job, finals[0][1])}
            assert len(_presses(pc)) == presses and len(pc.jobs_seen) == 2
            assert len(pc.loop.messages()) == 2
        await _never_again(pc, job, presses, ("done", "acted"))
    _run(go())


def test_the_queue_starts_again_while_the_step_is_being_done(pc, an_input):
    async def go():
        stage, presses = an_input
        began, go_on = threading.Event(), threading.Event()
        async with pc.helper():
            await pc.look()

            def hold():
                began.set()
                assert go_on.wait(20)

            pc.before_step = hold
            job = await stage(pc)
            await pc.until(began.is_set, "the step begins")
            pc.restart_queue()
            assert await pc.for_the_executor() is None
            go_on.set()
            await pc.landed(job, ("done", "acted"))
        pc.before_step = lambda: None
        await _never_again(pc, job, presses, ("done", "acted"))
    _run(go())


def test_the_queue_starts_again_before_anybody_took_the_step(pc, an_input):
    """A step that waited for the helper is not given to the executor by the next process."""
    async def go():
        stage, _ = an_input
        async with pc.helper():
            await pc.look()
        pc.jobs._asked[next(iter(pc.jobs._asked))] = int(pc.loop.now.timestamp())
        job = await stage(pc)
        assert pc.loop.helper_row(job)[0] == "assigned"
        pc.restart_queue()
        await _never_again(pc, job, 0, UNDONE)
    _run(go())


def test_the_queue_starts_again_with_the_helpers_path_off_and_the_executor_still_does_not_get_it(pc, an_input):
    async def go():
        stage, _ = an_input
        async with pc.helper():
            await pc.look()
        job = await stage(pc)
        assert pc.loop.helper_row(job)[0] == "assigned"
        pc.restart_queue(pc_helper_jobs=False, pc_helper_commands=False, pc_helper_desktop=False)
        assert await pc.for_the_executor() is None
        assert pc.state(job) == UNDONE and pc.win.sent == []
    _run(go())


# -- stop ------------------------------------------------------------------------------

async def _stop(pc):
    await pc.loop.authority.cancel_oracle_mesh_dispatches_for_run(user_id=OWNER, run_id=RUN)


def test_stop_before_the_take(pc, an_input):
    async def go():
        stage, _ = an_input
        async with pc.helper():
            await pc.look()
        job = await stage(pc)
        assert pc.loop.helper_row(job)[0] == "assigned"
        await _stop(pc)
        await _never_again(pc, job, 0, ("failed", "cancelled"))
    _run(go())


def test_stop_after_the_take_and_before_the_press(pc, an_input):
    async def go():
        stage, _ = an_input
        began, go_on = threading.Event(), threading.Event()
        async with pc.helper():
            await pc.look()

            def hold():
                began.set()
                assert go_on.wait(20)

            pc.before_step = hold
            job = await stage(pc)
            await pc.until(began.is_set, "the step begins")
            await _stop(pc)
            go_on.set()
            await pc.until(lambda: pc.final_there(job) or pc.state(job)[0] != "pending", "the helper's answer")
            if not pc.loop.by_chat:
                await asyncio.to_thread(pc.loop.executor(asyncio.get_running_loop()).run_once)
            await pc.until(lambda: pc.state(job)[0] != "pending", "the step ended")
            assert pc.state(job)[0] == "failed"
        pc.before_step = lambda: None
        await _never_again(pc, job, 0, pc.state(job))
    _run(go())


def test_a_step_that_was_cut_short_is_unknown_to_the_member(pc):
    async def go():
        async with pc.helper():
            pc.win.accept = {2: 0}                      # Windows takes the first character only
            job = await pc.stage_text("가나다")
            await pc.landed(job, ("failed", "timed_out"))
            message = pc.loop.messages()[-1]
            assert "종료 상태: 모름" in message and "Windows가 입력을 다 받지 않았습니다." in message
            pressed = len(_presses(pc))
        await _never_again(pc, job, pressed, ("failed", "timed_out"))
    _run(go())


# -- who may have a step -----------------------------------------------------------------

def test_an_input_whose_helper_went_away_ends_undone_and_a_look_goes_back(pc):
    async def go():
        async with pc.helper():
            pass
        keys, look = await pc.stage("desktop:keys\nenter"), await pc.stage("desktop:capture")
        assert pc.loop.helper_row(keys)[0] == pc.loop.helper_row(look)[0] == "assigned"
        pc.jobs._asked.clear()
        assert await pc.for_the_executor() == look
        assert pc.state(keys) == UNDONE and pc.win.sent == []
    _run(go())


def test_an_input_of_a_paused_link_ends_undone(pc):
    async def go():
        async with pc.helper():
            pass
        job = await pc.stage("desktop:keys\nenter")
        pc.loop.queue_db.execute("UPDATE pc_device_links SET paused_at='2026-12-24T00:00:00Z'")
        assert await pc.for_the_executor() is None
        assert pc.state(job) == UNDONE
    _run(go())


def test_a_step_never_goes_to_another_members_helper(pc):
    async def go():
        async with pc.helper():
            job = await pc.stage("desktop:keys\nenter", owner="usr_" + "9" * 32, run_id="run_" + "9" * 32)
            assert pc.loop.helper_row(job) is None
            await asyncio.sleep(0.4)
            assert pc.jobs_seen == [] and pc.win.sent == []
    _run(go())


def test_a_click_needs_a_look_of_the_same_run_that_is_still_known(pc):
    async def go():
        async with pc.helper():
            blind = await pc.stage("desktop:click\n5,5")
            assert pc.state(blind) == UNDONE              # never looked: look first
            await pc.look()
            other_run = await pc.stage("desktop:click\n5,5", run_id="run_" + "7" * 32)
            assert pc.state(other_run) == UNDONE
            pc.jobs.screens._seen.clear()                 # the queue's memory is gone
            forgotten = await pc.stage("desktop:click\n5,5")
            assert pc.state(forgotten) == UNDONE
            await pc.look()
            await pc.landed(await pc.stage("desktop:click\n5,5"), ("done", "acted"))
        pc.jobs._asked.clear()                            # the helper is gone; its picture's point is nobody else's
        late = await pc.stage("desktop:click\n5,5")
        assert pc.state(late) == UNDONE and await pc.for_the_executor() is None
        assert len(_presses(pc)) == 1
    _run(go())


@pytest.mark.parametrize("reader", ["host", "executor"])
def test_a_look_is_known_to_its_click_once_somebody_has_it_to_store(make_loop, tmp_path, monkeypatch, reader):  # noqa: F811
    async def go():
        pc = DesktopPc(make_loop, tmp_path, monkeypatch)      # nobody stores by itself here
        async with pc.helper():
            look = await pc.stage("desktop:capture")
            await pc.until(lambda: pc.final_there(look), "the helper's answer")
            commands = pc.loop.commands
            assert pc.jobs.screens.of(look) is None
            if reader == "host":
                names = await commands.result_of(look)
                names.pop("tool_call_ref")
                assert (await commands.read_helper_result(dispatch_id=look, **names))["kind"] == "desktop"
            else:
                assert (await commands.next_final())["kind"] == "desktop"
            assert pc.jobs.screens.of(look) == pc.win.layouts[-1].monitor_token(
                next(item for item in pc.win.layouts[-1].monitors if item.primary))
    _run(go())


def test_a_look_the_executor_took_keeps_its_click_with_the_executor(pc):
    async def go():
        look = await pc.stage("desktop:capture")           # no helper yet
        assert await pc.loop.authority.claim_oracle_mesh_dispatch(dispatch_id=look, nonce_sha256="a" * 64)
        pc.loop.queue_db.execute("UPDATE oracle_mesh_dispatch SET state='done' WHERE dispatch_id=?", (look,))
        async with pc.helper():
            job = await pc.stage("desktop:click\n5,5")
            assert pc.loop.helper_row(job) is None and await pc.for_the_executor() == job
    _run(go())


def test_a_text_that_is_not_there_any_more_is_never_handed_out(pc):
    async def go():
        async with pc.helper():
            pass
        job = await pc.stage_text("한 번만")
        pc.loop.queue.state.desktop_text_store._entries.clear()
        async with pc.helper():
            await pc.until(lambda: pc.state(job) == UNDONE, "the step ended")
            assert pc.jobs_seen == [] and pc.win.sent == []
    _run(go())


def test_a_text_leaves_the_queue_with_its_one_taker(pc):
    async def go():
        async with pc.helper():
            await pc.landed(await pc.stage_text("한 번만"), ("done", "acted"))
            assert pc.jobs_seen[-1]["desktop_text"] == "한 번만"
            assert pc.loop.queue.state.desktop_text_store._entries == {}
    _run(go())


def test_two_inputs_for_one_pc_are_done_one_after_the_other(pc):
    async def go():
        began, go_on = threading.Event(), threading.Event()

        def hold():
            began.set()
            assert go_on.wait(20)

        pc.before_step = hold
        async with pc.helper():
            first, second = await pc.stage("desktop:keys\na"), await pc.stage("desktop:keys\nb")
            await pc.until(began.is_set, "the first begins")
            await asyncio.sleep(0.5)
            assert len(pc.jobs_seen) == 1 and pc.loop.helper_row(second)[0] == "assigned"
            go_on.set()
            await pc.landed(first, ("done", "acted"))
            await pc.landed(second, ("done", "acted"))
            assert len(_presses(pc)) == 2
    _run(go())


def test_commands_go_their_way_beside_screen_steps(pc):
    async def go():
        async with pc.helper():
            await pc.look()
            command = await pc.loop.stage(run="run_" + "7" * 32)
            assert pc.loop.helper_row(command) is not None
            assert OUTPUT and "desktop_op" not in (await _taken(pc, command))
    _run(go())


async def _taken(pc, command):
    await pc.until(lambda: any(job["dispatch_id"] == command for job in pc.jobs_seen), "the command is taken")
    return next(job for job in pc.jobs_seen if job["dispatch_id"] == command)


def test_the_installer_keeps_a_prior_value_and_writes_off_for_a_new_install():
    text = (Path(__file__).resolve().parents[1] / "deploy" / "install.sh").read_text(encoding="utf-8")
    assert "PC_HELPER_DESKTOP=${PC_HELPER_DESKTOP:-off}" in text
    assert "MESH_QUEUE_PC_HELPER_DESKTOP=$PC_HELPER_DESKTOP" in text
