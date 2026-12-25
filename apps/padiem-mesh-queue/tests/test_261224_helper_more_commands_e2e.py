"""#9124 step six: read-only commands and commands with a large input, run by the helper itself, end to end.

Real helper with its real command runner, real door, real queue, real executor, real result route (see
queue_helper_pc). A large input is also run the way it was until now - the launch text that fetches the
material, through the same runner - and both must say the same.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import secrets
import shutil
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent / "_support"))

from test_9124_helper_commands import NODE, OWNER, RUN, make_loop  # noqa: E402,F401
from queue_helper_pc import PAST, SECRET, Pc, run  # noqa: E402

from app import oracle_mesh_shell_input as shell_input  # noqa: E402
from app.claw_general_pc_intent import _SHORT_READ_ONLY_QUERIES  # noqa: E402
from app.mcp_gateway_shell import build_pc_shell_user_material  # noqa: E402
from claw_connect import helper_command_input as more  # noqa: E402
from claw_connect import helper_direct_jobs as helper  # noqa: E402
from claw_connect.helper_door_client import DoorAnswer  # noqa: E402

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="the helper runs Windows shells")
SHELL_JOB = {"background": True, "operation": {"op": "shell", "detached": False}}


class Heard:
    """What one run of the helper's command runner says, and nothing sent anywhere."""

    def __init__(self, stop=None):
        self.stop, self.frames = stop or threading.Event(), []

    def send(self, frame):
        self.frames.append(frame)
        return True

    def said(self):
        streams = {name: b"".join(base64.b64decode(frame["data_b64"]) for frame in self.frames
                                  if frame["status"] == name) for name in ("stdout", "stderr")}
        last = self.frames[-1]
        return last["status"], last.get("exit_code"), streams["stdout"], streams["stderr"]


def ran(material):
    """One user request through the helper's own runner, as the executor's way runs it."""
    job = {"dispatch_id": "dsp_" + secrets.token_hex(16), "kind": "command", "read_only": False, "command_text": material}
    heard = Heard()
    helper._serve(helper.build_request(job, SECRET), heard)
    return heard.said()


def ran_the_old_way(material):
    raw = material.encode("utf-8")

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *_):
            pass

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        server.timeout = 30
        threading.Thread(target=server.handle_request, daemon=True).start()
        script = shell_input.shell_input_script(
            "http://127.0.0.1:%d/input" % server.server_port, {}, hashlib.sha256(raw).hexdigest())
        return ran(build_pc_shell_user_material({"shell": "powershell", "command": script}))


class CommandPc(Pc):
    def __init__(self, *arguments, **more_arguments):
        super().__init__(*arguments, **more_arguments)
        self.heard: list[Heard] = []
        self.ran_once = self.root / "횟수.txt"
        self.execute = self._run

    def _run(self, request, sink):
        heard, ended = Heard(sink.stop), self.shown
        self.heard.append(heard)

        class Both:
            stop = sink.stop

            def send(self, frame):
                heard.send(frame)
                if frame["status"] not in ("started", "stdout", "stderr"):
                    ended.set()                               # from here on a cut line loses the end itself
                return sink.send(frame)

        helper._serve(request, Both())
        ended.set()

    async def large(self, arguments, *, run_id=RUN):
        """Stage one large input the way Chat does: the material beside the queue, its marker in the row."""
        material = build_pc_shell_user_material(arguments)
        marker = shell_input.ShellInput(
            secrets.token_hex(16), shell_input._scope(OWNER, run_id, NODE, True),
            hashlib.sha256(material.encode("utf-8")).hexdigest(), json.loads(material)["shell"])
        await self.inputs.deposit_shell_input(
            ref=marker.ref, scope=marker.scope, marker=marker.marker(), material=material,
            callback_url="https://chat.invalid" + shell_input.SHELL_INPUT_PATH)
        return await self.loop.stage(text=marker.marker(), **SHELL_JOB), material

    @property
    def inputs(self):
        return self.loop.queue.state.pc_shell_input_store

    def kept_inputs(self):
        return list(self.inputs.directory.glob("*.json"))


@pytest.fixture()
def pc(make_loop, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setenv("HOME", str(tmp_path))
    return CommandPc(make_loop, tmp_path, monkeypatch)


def left_over():
    return [path for path in Path(tempfile.gettempdir()).glob("padiem-input-*")]


def counted(pc, size=700_000):
    """A large command that leaves one line in a file every time it runs."""
    return {"shell": "powershell", "command": "#" + "x" * size + "\nAdd-Content -LiteralPath '%s' -Value 'ran'\n'끝'"
            % str(pc.ran_once)}


def times_run(pc):
    return len(pc.ran_once.read_text(encoding="utf-8").splitlines()) if pc.ran_once.exists() else 0


FILL = "x" * 100
CASES = {
    "powershell": {"shell": "powershell", "command": "#" + "가" * 200_000 + "\n'한글 완료'\n[Console]::Error.WriteLine('진단')\nexit 9"},
    "powershell-error": {"shell": "powershell", "command": "#" + FILL * 100 + "\nGet-Item 'Z:\\없는 것' -ErrorAction Stop\n'뒤'"},
    "powershell-parse-error": {"shell": "powershell", "command": "#" + FILL * 100 + "\nif ("},
    "cmd": {"shell": "cmd", "command": "@echo off\r\n" + ("rem " + FILL + "\r\n") * 600
            + "echo finished\r\necho diagnostic 1>&2\r\nexit /b 7\r\n"},
    "bash": {"shell": "bash", "command": "#" + FILL * 700 + "\nprintf '한글\\n'; printf 'diagnostic\\n' >&2; exit 5\n"},
    "long-folder": {"shell": "powershell", "command": "'x'", "cwd": "C:\\없는 폴더\\" + "가" * 300},
}


@pytest.mark.parametrize("name", sorted(CASES))
def test_a_large_input_says_the_same_as_it_did_over_the_old_way(pc, name):
    if name == "bash" and shutil.which("git.exe") is None:
        pytest.skip("Git for Windows is unavailable")

    async def go():
        before = left_over()
        async with pc.helper():
            job, material = await pc.large(CASES[name])
            assert pc.loop.helper_row(job)[0] in ("assigned", "leased")
            await pc.landed(job, ends=("failed", "exited"))
            old = await asyncio.to_thread(ran_the_old_way, material)
            assert len(pc.heard) == 1
            # A temporary file's own name is new in every run; everything else is the same.
            assert _nameless(pc.heard[0].said()) == _nameless(old), name
            if name in ("powershell", "cmd", "bash"):
                assert old[1] == {"powershell": 9, "cmd": 7, "bash": 5}[name] and old[2] and old[3]
            await pc.until(lambda: left_over() == before, "the input's folder removed")
            assert pc.kept_inputs() == []
    run(go())


def _nameless(said):
    import re

    return [re.sub(rb"[\w.]+(?=(\r?\n)?\\command\.)", b"<folder>", part) if isinstance(part, bytes) else part for part in said]


@pytest.mark.parametrize("command", sorted(_SHORT_READ_ONLY_QUERIES))
def test_a_read_only_command_says_the_same_as_it_did_over_the_old_way(pc, command):
    async def go():
        async with pc.helper():
            material = build_pc_shell_user_material({"command": command})
            job = await pc.loop.stage(text=material, read_only=True)
            assert pc.loop.helper_row(job)[0] in ("assigned", "leased")
            await pc.landed(job)
            (status, code, out, err), old = pc.heard[0].said(), await asyncio.to_thread(ran, material)
            assert (status, code, err) == (old[0], old[1], old[3]) == ("ok", 0, b"")
            if command == "hostname.exe":
                assert out == old[2] and out.strip()
            else:       # the free space moves between two looks; the drives do not
                assert [(row["Name"], row["Root"]) for row in _rows(out)] == [
                    (row["Name"], row["Root"]) for row in _rows(old[2])] != []
    run(go())


def _rows(out):
    value = json.loads(out.decode("utf-8"))
    return value if isinstance(value, list) else [value]


# -- never twice, and never half ---------------------------------------------------------------------------
def _third(pc, answer):
    asked = []

    def door(real, body):
        asked.append(body["offset"])
        return real() if len(asked) < 3 else answer(real)

    pc.data_door = door
    return asked


def _lease_is_over(pc, job):
    for table, column in (("oracle_mesh_dispatch", "claimed_until"), ("queue_helper_jobs", "lease_until")):
        pc.loop.queue_db.execute(f"UPDATE {table} SET {column}=? WHERE dispatch_id=?", (PAST, job))


def test_a_line_that_breaks_while_the_input_comes_runs_nothing_and_never_later(pc):
    def gone(_real):
        raise OSError("the line is gone")

    async def go():
        asked, before = _third(pc, gone), left_over()
        async with pc.helper():
            job, _ = await pc.large(counted(pc))
            await pc.until(lambda: len(asked) >= 3, "the third ask")
            _lease_is_over(pc, job)
            assert await pc.loop.authority.oldest_pending_oracle_mesh_dispatch() is None
            assert pc.loop.dispatch(job)[:2] == ("failed", "no_reply")
            pc.data_door = None                              # the line is back, the job is over
            await pc.until(lambda: left_over() == before, "the helper giving up")
            assert pc.heard == [] and times_run(pc) == 0
    run(go())


def test_a_short_break_is_ridden_out_and_the_command_runs_once(pc):
    async def go():
        left = [2]

        def shaky(real, _body):
            if left[0]:
                left[0] -= 1
                raise OSError("a moment without a line")
            return real()

        pc.data_door = shaky
        async with pc.helper():
            job, _ = await pc.large(counted(pc))
            await pc.landed(job)
            assert left == [0] and times_run(pc) == 1
    run(go())


@pytest.mark.parametrize("wrong", ["other-bytes", "refused"])
def test_an_input_that_is_not_the_one_named_is_never_run(pc, wrong):
    def answer(real):
        if wrong == "refused":
            return DoorAnswer(404, {}, b'{"ok":false}')
        said = real()
        body = json.loads(said.body)
        raw = bytearray(base64.b64decode(body["piece"]["content"]))
        raw[7] ^= 1
        body["piece"]["content"] = base64.b64encode(bytes(raw)).decode("ascii")
        return DoorAnswer(said.status, said.headers, json.dumps(body).encode("utf-8"))

    async def go():
        _third(pc, answer)
        async with pc.helper():
            job, _ = await pc.large(counted(pc))
            await pc.landed(job, ends=("failed", "exited"))
            assert pc.heard == [] and times_run(pc) == 0
            word = "digest_mismatch" if wrong == "other-bytes" else "unavailable"
            assert any("pc_shell_input_" + word in message for message in pc.loop.messages())
    run(go())


def test_a_stop_before_the_last_piece_is_a_stop(pc):
    async def go():
        waiting, let_go, before = threading.Event(), threading.Event(), left_over()

        def held(real):
            waiting.set()
            let_go.wait(20)
            return real()

        _third(pc, held)
        async with pc.helper():
            job, _ = await pc.large(counted(pc))
            await pc.until(waiting.is_set, "the third ask")
            await pc.loop.authority.cancel_oracle_mesh_dispatches_for_run(user_id=OWNER, run_id=RUN)
            let_go.set()
            await pc.until(lambda: left_over() == before, "the helper giving up")
            assert pc.heard == [] and times_run(pc) == 0 and pc.kept_inputs() == []
            assert pc.loop.dispatch(job)[1] == "cancelled"
    run(go())


def test_a_run_whose_end_is_lost_on_the_way_is_never_run_again(pc):
    async def go():
        pc.line_cut = True
        async with pc.helper():
            job, _ = await pc.large(counted(pc))
            await pc.until(pc.shown.is_set, "the command to end")
            assert times_run(pc) == 1
            _lease_is_over(pc, job)
            assert await pc.loop.authority.oldest_pending_oracle_mesh_dispatch() is None
            assert pc.loop.dispatch(job)[:2] == ("failed", "no_reply")
            await asyncio.sleep(1)                            # the helper goes on asking for its next job
            assert times_run(pc) == 1 and pc.loop.helper_row(job)[1] == 1
    run(go())


@pytest.mark.parametrize("results", [False, True], ids=["executor", "chat"])
def test_a_run_whose_end_came_but_whose_answer_is_lost_is_stored_once_and_never_run_again(
        make_loop, tmp_path, monkeypatch, results):  # noqa: F811
    monkeypatch.setenv("HOME", str(tmp_path))
    pc = CommandPc(make_loop, tmp_path, monkeypatch, results=results)
    lost = []

    async def go():
        post = pc.loop._post

        async def carried(app, base, path, **sent):
            answer = await post(app, base, path, **sent)
            if b'"final"' in (sent.get("content") or b"") and path == helper.REPORT_PATH:
                lost.append(answer.json())
                raise OSError("the answer is gone")
            return answer

        pc.loop._post = carried
        async with pc.helper():
            job, _ = await pc.large(counted(pc))
            await pc.until(lambda: lost, "the end to arrive")
            if pc.loop.by_chat:
                await pc.until(lambda: pc.loop.dispatch(job)[0] == "done", "the host to store it")
                assert not pc.loop.asked                       # no executor had a part in it
            else:
                await pc.landed(job)
            await pc.until(lambda: lost[-1].get("released") is True and len(lost) > 1, "the end sent again, and let go")
            assert pc.loop.dispatch(job)[:2] == ("done", "exited") and times_run(pc) == 1
            assert pc.loop.helper_row(job)[1] == 1
            receipts = pc.loop.queue_db.execute(
                "SELECT receipt_kind, finished_at IS NOT NULL FROM oracle_mesh_result_attempts "
                "WHERE dispatch_id=?", (job,)).fetchall()
            assert [tuple(row) for row in receipts] == [("result", 1)]
    run(go())


# -- who gets them ----------------------------------------------------------------------------------------
def test_a_helper_that_does_not_say_so_leaves_both_to_the_executor(pc):
    pc.execute = None

    async def go():
        async with pc.helper():
            large, _ = await pc.large(counted(pc))
            reads = await pc.loop.stage(text=build_pc_shell_user_material({"command": "hostname.exe"}), read_only=True,
                                        run="run_" + "7" * 32)
            assert pc.loop.helper_row(large) is None and pc.loop.helper_row(reads) is None
    run(go())


def test_a_waiting_one_goes_back_whole_when_the_helper_stops_saying_so(pc):
    async def go():
        loop, stop = pc.loop, {"X-Padiem-Device-Cancel": "1"}
        key = await loop.enrolled()
        assert await loop.take(key, headers={**stop, more.COMMANDS_LEVEL_HEADER: "2"}) is None
        large, _ = await pc.large(counted(pc))
        reads = await loop.stage(text=build_pc_shell_user_material({"command": "hostname.exe"}), read_only=True,
                                 run="run_" + "7" * 32)
        assert [loop.helper_row(job)[0] for job in (large, reads)] == ["assigned"] * 2
        assert await loop.take(key, headers=stop) is None
        assert [loop.helper_row(job)[0] for job in (large, reads)] == ["ended"] * 2
        assert len(pc.kept_inputs()) == 1                     # the executor's way still finds its input
        assert await loop.authority.oldest_pending_oracle_mesh_dispatch() is not None
        await loop.client.aclose()
    run(go())


@pytest.mark.parametrize("material", [
    {"command": "Get-ChildItem C:\\"}, {"command": "hostname.exe; Remove-Item x"}, {"command": "hostname.exe", "shell": "cmd"},
    {"command": "hostname.exe", "cwd": "C:\\"}])
def test_the_read_only_mark_on_any_other_text_is_not_believed(pc, material):
    async def go():
        async with pc.helper():
            job = await pc.loop.stage(text=build_pc_shell_user_material(material), read_only=True)
            assert pc.loop.helper_row(job) is None
    run(go())


def test_an_input_staged_for_another_run_is_not_handed_over(pc):
    async def go():
        async with pc.helper():
            job, _ = await pc.large(counted(pc), run_id="run_" + "9" * 32)
            assert pc.loop.helper_row(job) is None
    run(go())


def test_a_lost_read_only_command_is_offered_again_like_every_read(pc):
    async def go():
        loop, said = pc.loop, {"X-Padiem-Device-Cancel": "1", more.COMMANDS_LEVEL_HEADER: "2"}
        key = await loop.enrolled()
        await loop.take(key, headers=said)
        job = await loop.stage(text=build_pc_shell_user_material({"command": "hostname.exe"}), read_only=True)
        assert (await loop.take(key, headers=said))["attempt"] == 1
        assert await loop.take(key, headers=said) is None
        _lease_is_over(pc, job)
        assert (await loop.take(key, headers=said))["attempt"] == 2
        await loop.client.aclose()
    run(go())


def test_the_helpers_words_are_the_servers():
    from app import pc_helper_jobs as door

    assert more.READ_ONLY_COMMANDS == _SHORT_READ_ONLY_QUERIES
    assert (more.COMMANDS_LEVEL_HEADER, more.COMMANDS_LEVEL) == (door.COMMANDS_LEVEL_HEADER, door.MORE_COMMANDS)
    assert more.INPUT_FILE_MARK == shell_input.INPUT_FILE_MARK
    material = json.loads(shell_input.helper_shell_input_material("a" * 64))
    assert material["command"].count(more.INPUT_FILE_MARK) == 1 and "WebRequest" not in material["command"]
    for job_read_only, command, taken in ((True, "hostname.exe", True), (True, "Get-Date", False), (False, "Get-Date", True)):
        job = {"dispatch_id": "dsp_" + "1" * 32, "kind": "command", "read_only": job_read_only,
               "command_text": build_pc_shell_user_material({"command": command})}
        assert (helper.build_request(job, SECRET) is not None) is taken
