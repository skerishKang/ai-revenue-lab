"""One PC whose sessions are reached both ways: over the direct path and over the executor's pipe.

The store and its programs are real (user_session_manager over a small echo program). The direct way is
the real helper, door, queue and result route of queue_helper_pc. The old way is the executor's own code
from its poll to its answer check; only the PowerShell client and the pipe between them are played here.
"""
from __future__ import annotations

import asyncio
import base64
import json
import secrets
import sys
from types import SimpleNamespace

from test_9124_helper_commands import CONV, NODE, OWNER

from app.claw_local_task_result_projection import result_message_id
from app.mcp_gateway_session import build_session_material, project_session_reply
from claw_connect import helper_direct_jobs as helper
from claw_connect import user_session_manager as store
from queue_helper_pc import Pc

ECHO = r"""
import sys
print("ready", flush=True)
for line in sys.stdin:
    print("got:" + line.rstrip("\r\n"), flush=True)
"""


def new_store(**options):
    return store.SessionManager(
        argv_builder=lambda *_a, **_k: [sys.executable, "-X", "utf8", "-u", "-c", ECHO],
        backends={"pipe": store.PipeBackend}, settle_ms=60, reaper_interval=None, **options)


class Pipe:
    """The executor's command port, answered by the store as the helper's pipe answers it."""

    def __init__(self, sessions):
        self.sessions, self.requests, self.served = sessions, [], []

    def build(self, **request):
        self.requests.append(request)
        return "client"

    def run_command(self, **_):
        request = self.requests[-1]
        self.served.append(request["request_id"])
        answer = self.sessions.handle_command(request["command"], request_id=request["request_id"], cwd=request["cwd"])
        frame = {"status": "ok", "request_id": request["request_id"], "exit_code": answer.exit_code,
                 "stdout_b64": base64.b64encode(answer.to_body()).decode(), "stderr_b64": ""}
        return SimpleNamespace(termination="exited", exit_code=0, output=json.dumps(frame).encode(),
                               line_blocked=0, line_cleared=0)


class SessionPc(Pc):
    def __init__(self, make_loop, tmp_path, monkeypatch, *, manager=None, results=False):
        self.store = manager or new_store()
        super().__init__(make_loop, tmp_path, monkeypatch, sessions=self.store, results=results)
        self.execute, self.pipe = helper._refuse, Pipe(self.store)
        self.loop.queue.state.settings.mcp_pc_session_enabled = True
        self.receipts = str(tmp_path / "receipts")

    async def put(self, op, *, way="direct", session=None, owner=OWNER, marker=None, material=None, **fields):
        """Stage one operation as Chat does; ``way`` "pipe" keeps it from the helper."""
        operation = {"v": 1, "op": op, **({"session": session} if session and op != "status" else {}), **fields}
        text = material or build_session_material(operation, marker=marker, session_scope=session if op == "status" else None)
        self.loop.commands.sessions = way == "direct"
        try:
            job = await self.loop.stage(
                text=text, owner=owner, run="run_" + secrets.token_hex(16),
                **({"background": True, "operation": {"op": "session"}} if op == "start" else {}))
        finally:
            self.loop.commands.sessions = True
        assert (self.loop.helper_row(job) is not None) is (way == "direct"), self.loop.helper_row(job)
        return job

    def carrier(self):
        executor = self.loop.executor(asyncio.get_running_loop())
        executor._session_enabled, executor._command_port = True, self.pipe
        executor._pending_dir = self.receipts
        executor.build_user_helper_pipe_client_ps = self.pipe.build
        executor.start_lease_renewal = lambda _dispatch: None
        return executor

    async def settled(self, job):
        executor = self.carrier()
        for _ in range(400):
            await asyncio.to_thread(executor.run_once)
            if self.loop.dispatch(job)[0] not in ("pending", "received"):
                return self.loop.dispatch(job)[:2]
            await asyncio.sleep(0.03)
        raise AssertionError("never: %r" % (self.loop.dispatch(job),))

    async def stored(self, job):
        """The answer's bytes as the server keeps them."""
        command, revision = self.loop.queue_db.execute(
            "SELECT command_id, revision_ref FROM oracle_mesh_dispatch WHERE dispatch_id=?", (job,)).fetchone()
        kept = await self.loop.chat.state.history_store.read_oracle_mesh_original(
            user_id=OWNER, dispatch_id=job, conversation_id=CONV,
            message_id=result_message_id(conversation_id=CONV, command_id=command, revision_ref=revision))
        return kept[0]

    async def ask(self, op, **more):
        """One whole operation: staged, served, carried, stored, and read as Chat shows it."""
        job = await self.put(op, **more)
        await self.settled(job)
        session = job[4:] if op == "start" else more["session"]
        return project_session_reply((await self.stored(job)).decode("utf-8"), op=op, session_id=session)


__all__ = ["ECHO", "NODE", "OWNER", "Pipe", "SessionPc", "new_store"]
