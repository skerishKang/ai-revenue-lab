"""#9124 step eight: the PC's name, asked as the signed-in user instead of SYSTEM, end to end.

The command is the one Chat itself builds for the turn. It goes through the real queue to the real
helper code, or to the real executor when no helper asks. The SYSTEM answer it is held against comes
from the server's own SYSTEM wrapper, run by this PC's PowerShell. No installed helper is touched.
"""
from __future__ import annotations

import asyncio
import base64
import json
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent / "_support"))

from test_9124_helper_commands import NODE, OWNER, make_loop  # noqa: E402,F401
from queue_helper_pc import PAST, SECRET, Pc, run  # noqa: E402

from app import chat_pc_command as chat_lane  # noqa: E402
from app import oracle_mesh_read_return_routes as mesh  # noqa: E402
from app import pc_owner_link  # noqa: E402
from claw_connect import helper_direct_jobs as helper  # noqa: E402
from kagent.local_agent_meshcentral_command_port import _wrap  # noqa: E402
from kagent.local_agent_meshcentral_envelope import parse_transcript  # noqa: E402

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="the helper runs Windows shells")
ASKED = "hostname.exe"
RUNS = ["run_" + digit * 32 for digit in "567"]


class Turn:
    """Chat's store, as far as sending one command goes."""

    async def begin_chat_stream_turn(self, **_fields):
        return "chat_" + "c" * 32

    async def update_claw_run_status(self, *_arguments):
        return True


async def sent_by_chat(monkeypatch, *, linked=True, command=ASKED):
    """What Chat hands to the dispatch lane for a legacy map account, with or without a confirmed link."""
    calls = []

    async def lane(_request, *, command, wire, **more):
        calls.append(dict(text=command, user_mode=more.get("user_mode", False), read_only=more["read_only"]))
        return SimpleNamespace(status_code=200)

    async def links_for_owner(*, user_id):
        return [{"user_id": user_id, "mesh_node_id": NODE, "state": "active", "device_kind": "pc"}] if linked else []

    monkeypatch.setattr(mesh, "dispatch_oracle_mesh_command_intent", lane)
    monkeypatch.setattr(pc_owner_link, "command_map_has_owner_row", lambda *_: True)
    state = SimpleNamespace(pc_device_pairing_store=SimpleNamespace(links_for_owner=links_for_owner))
    answer = await chat_lane.dispatch_chat_pc_command(
        SimpleNamespace(app=SimpleNamespace(state=state)), uid=OWNER, raw={}, user_text="내 PC hostname 알려줘",
        command=command, conversation_id=None, store=Turn(),
        pc_context={"pc_tools": {"device_id": NODE}, "subject_id": "s", "workspace_id": "w"})
    assert answer.status_code == 200 and len(calls) == 1
    return calls[0]


class Console:
    """The PC as the executor's old way reaches it: SYSTEM's shell, and the helper's own runner behind its pipe."""

    def __init__(self, material=None, reply=None):
        self.material, self.reply, self.ran = material, reply, []

    def run_command(self, **asked):
        self.ran.append("user" if "NamedPipeClientStream" in asked["command"] else "system")
        if self.ran[-1] == "system":
            wrapped = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _wrap(asked["command"])],
                                     capture_output=True, timeout=60, check=True)
            ending, code, output = parse_transcript(wrapped.stdout + b"\n")
            return SimpleNamespace(termination=ending, exit_code=code, output=output, line_blocked=0, line_cleared=0)
        output = self.reply if self.reply is not None else self._helper(asked["dispatch_id"])
        return SimpleNamespace(termination="exited", exit_code=0, output=output, line_blocked=0, line_cleared=0)

    def _helper(self, dispatch_id):
        frames = []
        job = {"dispatch_id": dispatch_id, "kind": "command", "read_only": True, "command_text": self.material}
        sink = SimpleNamespace(stop=threading.Event(), send=lambda frame: frames.append(frame) or True)
        helper._serve(helper.build_request(job, SECRET), sink)
        said = {name: b"".join(base64.b64decode(frame["data_b64"]) for frame in frames if frame["status"] == name)
                for name in ("stdout", "stderr")}
        return json.dumps({"request_id": "req_" + dispatch_id.removeprefix("dsp_"), "status": frames[-1]["status"],
                           "exit_code": frames[-1]["exit_code"],
                           "stdout_b64": base64.b64encode(said["stdout"]).decode("ascii"),
                           "stderr_b64": base64.b64encode(said["stderr"]).decode("ascii")}).encode("utf-8")


async def by_the_old_way(loop, job, console):
    executor = loop.executor(asyncio.get_running_loop())
    executor._command_port = console
    for _ in range(20):
        await asyncio.to_thread(executor.run_once)
        if loop.dispatch(job)[0] != "pending":
            return
    raise AssertionError("the executor never ran it")


class Counted(Pc):
    """The helper's real command runner, counting what it runs."""

    def __init__(self, *arguments):
        super().__init__(*arguments)
        self.ran = []
        self.execute = self._run

    def _run(self, request, sink):
        self.ran.append(request)
        helper._serve(request, sink)
        self.shown.set()


@pytest.fixture()
def pc(make_loop, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setenv("HOME", str(tmp_path))
    return Counted(make_loop, tmp_path, monkeypatch)


def lines(message):
    """A message's lines. A program's own last line end is kept for a user command and not by SYSTEM's wrapper."""
    return [line for line in message.splitlines() if line]


def rows(loop):
    return [tuple(row) for row in loop.queue_db.execute(
        "SELECT COALESCE(user_mode,0), state FROM oracle_mesh_dispatch ORDER BY created_at, dispatch_id")]


def test_the_answer_is_the_same_as_system_gave_whichever_way_it_goes(pc, monkeypatch):
    async def go():
        before, now = await sent_by_chat(monkeypatch, linked=False), await sent_by_chat(monkeypatch)
        assert before == dict(text=ASKED, user_mode=False, read_only=True)
        assert (now["user_mode"], now["read_only"]) == (True, True)
        console = Console(now["text"])
        for run_id, asked in zip(RUNS, (before, now)):         # nothing on this PC asks for jobs yet
            job = await pc.loop.stage(run=run_id, **asked)
            assert pc.loop.helper_row(job) is None
            await by_the_old_way(pc.loop, job, console)
            assert pc.loop.dispatch(job)[:2] == ("done", "exited")
        assert console.ran == ["system", "user"]
        async with pc.helper():
            job = await pc.loop.stage(run=RUNS[2], **now)
            assert pc.loop.helper_row(job)[0] in ("assigned", "leased")
            await pc.landed(job)
        assert len(pc.ran) == 1
        system, old_way, new_way = pc.loop.messages()
        assert old_way == new_way
        assert lines(system) == lines(new_way)
        assert "명령: hostname.exe" in lines(system) and "종료 코드: 0" in lines(system)
        name = subprocess.run([ASKED], capture_output=True, timeout=30, check=True).stdout.decode().strip()
        assert lines(system)[-3:] == ["--- 출력 1/1 시작 ---", name, "--- 출력 끝 ---"]
    run(go())


@pytest.mark.parametrize("refusal,word", [
    (b"user_session_unavailable: no pipe", "user_session_unavailable"),
    (b"access", "액세스가 거부되었습니다"),
])
def test_a_user_command_that_fails_says_why_and_is_not_run_as_system(pc, monkeypatch, refusal, word):
    async def go():
        now = await sent_by_chat(monkeypatch)
        job = await pc.loop.stage(run=RUNS[0], **now)
        if refusal == b"access":
            reply = json.dumps({"request_id": "req_" + job.removeprefix("dsp_"), "status": "ok", "exit_code": 5,
                                "stdout_b64": "", "stderr_b64": base64.b64encode(word.encode("utf-8")).decode("ascii")})
            console = Console(reply=reply.encode("utf-8"))
        else:
            console = Console(reply=refusal)
        await by_the_old_way(pc.loop, job, console)
        executor = pc.loop.executor(asyncio.get_running_loop())
        executor._command_port = console
        assert await asyncio.to_thread(executor.run_once) is None
        assert console.ran and set(console.ran) == {"user"}
        assert len(rows(pc.loop)) == 1 and rows(pc.loop)[0][0] == 1
        (message,) = pc.loop.messages()
        assert word in message and "종료 코드: 0" not in lines(message)
    run(go())


def test_one_question_runs_once(pc, monkeypatch):
    async def go():
        now = await sent_by_chat(monkeypatch)
        async with pc.helper():
            job = await pc.loop.stage(run=RUNS[0], **now)
            await pc.landed(job)
            await asyncio.sleep(1)                             # the helper goes on asking for its next job
            console = Console(now["text"])
            executor = pc.loop.executor(asyncio.get_running_loop())
            executor._command_port = console
            await asyncio.to_thread(executor.run_once)
            for table, column in (("oracle_mesh_dispatch", "claimed_until"), ("queue_helper_jobs", "lease_until")):
                pc.loop.queue_db.execute(f"UPDATE {table} SET {column}=? WHERE dispatch_id=?", (PAST, job))
            assert await pc.loop.authority.oldest_pending_oracle_mesh_dispatch() is None
        assert (len(pc.ran), console.ran, pc.loop.helper_row(job)[1]) == (1, [], 1)
        assert len(pc.loop.messages()) == 1
    run(go())
