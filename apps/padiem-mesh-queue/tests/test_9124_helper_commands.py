"""A PC helper runs a command itself, server half: assignment, renewal, result (#9124, step six).

Real Chat routes (pairing claim, helper report, result), the real direct-door middleware and
jobs door, the real queue RPC and SQLite file, a real Chat D1 file for the conversation, and the
Mesh executor's own ``run_once`` carrying the finished job to the result route. The PC helper
is played by this test with its #9480 key. Nothing here reaches a server, a PC or a secret.
"""

from __future__ import annotations

import asyncio
import atexit
import base64
from contextlib import ExitStack, closing
from datetime import datetime, timedelta, timezone
import functools
import hashlib
import json
from pathlib import Path
import secrets
import shutil
import sys
import tempfile
from urllib.parse import urlsplit

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from starlette.applications import Starlette
from starlette.routing import Route

QUEUE = Path(__file__).resolve().parents[1]
for _path in (QUEUE, QUEUE.with_name("padiem-chat")):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))
if str(QUEUE.with_name("korean-ai-code-agent") / "src") not in sys.path:
    sys.path.append(str(QUEUE.with_name("korean-ai-code-agent") / "src"))

from schema import open_queue  # noqa: E402
from service import create_app  # noqa: E402

import pc_helper_command_store  # noqa: E402
from app.claw_pc_browser_command import pc_browser_command  # noqa: E402
from app.claw_pc_browser_routes import public_browser_receipt  # noqa: E402
from app.d1_sqlite import SqliteD1, connect  # noqa: E402
from app.direct_door import DirectDoorMiddleware  # noqa: E402
from app.history import D1HistoryStore  # noqa: E402
from app.history_constants import ORACLE_MESH_CLAIM_LEASE_SECONDS  # noqa: E402
from app.local_r2 import LocalDiskR2  # noqa: E402
from app.oracle_mesh_contract import ORACLE_MESH_CHANNEL_HEADER, ORACLE_MESH_READ_RESULT_PATH  # noqa: E402
from app.oracle_mesh_helper_report import oracle_mesh_helper_report  # noqa: E402
from app.oracle_mesh_poll import ORACLE_MESH_READ_CANCEL_POLL_PATH, oracle_mesh_read_cancel_poll  # noqa: E402
from app.oracle_mesh_result_routes import oracle_mesh_read_result  # noqa: E402
from app.pc_device_key_wire import CONNECT_PATH, jobs_message, report_message  # noqa: E402
from app.pc_device_pairing_routes import pc_pairing_claim  # noqa: E402
from app.pc_helper_door import install_pc_helper_door  # noqa: E402
from app.pc_helper_jobs import PC_HELPER_JOBS_TAKE_PATH, install_pc_helper_jobs  # noqa: E402
from app.queue_store_proxy import (  # noqa: E402
    QueueBackedPairingStore, QueueForwardingHistoryStore, QueueStoreClient,
)
from helper_inbox_routes import HELPER_FINALS_PATH  # noqa: E402
from padiem_ai_core.pc_browser_dispatch import BROWSER_COMMAND_PREFIX  # noqa: E402
from kagent.local_agent_helper_results import completed_helper_job  # noqa: E402
from kagent.local_agent_oracle_mesh_executor import RESULT_PATH, OracleMeshExecutor  # noqa: E402
from pc_helper_job_store import attempt_nonce  # noqa: E402
from test_9124_pc_device_keys import _unwrap  # noqa: E402

REGISTER = "/api/pc/pairings/claim"
REPORT = "/api/claw/connector/mesh-reads/helper-report"
DOOR_HOST, DOOR_PORT = "door.invalid", 9443
OWNER, OTHER = "usr_" + "1" * 32, "usr_" + "4" * 32
CONV, RUN = "chat_" + "2" * 32, "run_" + "3" * 32
NODE = "node//helper-direct-alpha"
SECOND_NODE = "node//helper-direct-beta"
FUTURE = "2099-01-01T00:00:00Z"
STAMP = "2026-01-01T00:00:00Z"
#: What the helper's own console printed: Korean text, as a Korean Windows profile has it.
OUTPUT = "홍길동 계정의 한글 폴더\r\n".encode("utf-8")
SWITCHES = {"MESH_QUEUE_PC_HELPER_DOOR": "on", "MESH_QUEUE_PC_HELPER_JOBS": "on"}
#: #105: what a helper that runs browser steps says at every ask.
BROWSER = {"X-Padiem-Device-Cancel": "1", "X-Padiem-Device-Browser": "1"}
JOB_FIELDS = {"dispatch_id", "attempt", "lease_until", "kind", "command_text", "operation",
              "read_only", "expires_at"}
CANCEL_FIELDS = {"cancel_poll_url", "cancel_token"}


def _run(coro):
    return asyncio.run(asyncio.wait_for(coro, timeout=60))


def _material(command="Write-Output '한글 출력'", shell="powershell"):
    return json.dumps({"shell": shell, "command": command, "cwd": None, "timeout_seconds": 0,
                       "distro": None})


def _step(op="browser_open"):
    """One browser step exactly as the server's builder makes it (#105)."""
    if op == "browser_open":
        return pc_browser_command(op, arguments={"url": "https://example.com/"})
    if op == "browser_act":
        return pc_browser_command(op, page_url="https://example.com/",
                                  arguments={"action": "click", "text": "확인"})
    return pc_browser_command(op, page_url="https://example.com/")


class Loop:
    def __init__(self, tmp_path, queue_db, chat_db, *, commands=True, jobs=True, report=True,
                 cancel_poll=False, browser=False, chat_browser=None, writes=False,
                 files=False, sessions=False, results=False, one_trip=False):
        self.queue_db, self.chat_db = queue_db, chat_db
        self.now = datetime.now(timezone.utc).replace(microsecond=0)
        self.channel = secrets.token_hex(32)
        service = secrets.token_hex(32)
        self.queue = create_app(
            connection=queue_db, legacy_map_lane=False, channel_secret=self.channel,
            service_secret=service, pc_device_keys=True, pc_helper_door=True,
            pc_helper_jobs=jobs, helper_report=report, pc_helper_commands=commands,
            cancel_poll=cancel_poll, pc_helper_browser=browser, pc_helper_file_writes=writes,
            pc_helper_files=files, pc_helper_sessions=sessions, pc_helper_one_trip=one_trip,
            public_base_url="https://chat.invalid",
            background_jobs_directory=str(tmp_path / "background-jobs"),
            output_directory=str(tmp_path / "outputs"),
        )
        state = self.queue.state
        state.pc_device_pairing_store.device_keys._now = lambda: self.now
        state.pc_helper_door_store._now = lambda: self.now
        self.commands = state.pc_helper_command_store
        if self.commands is not None:
            self.commands._now = lambda: self.now
        self.authority = state.history_store
        self.client = QueueStoreClient(
            origin="https://queue.invalid", service_secret=service,
            client_factory=lambda **options: httpx.AsyncClient(
                transport=httpx.ASGITransport(app=self.queue), **options))
        self.history = D1HistoryStore(SqliteD1(chat_db), full_context_bucket=LocalDiskR2(tmp_path / "originals"))
        self.chat = Starlette(routes=[
            Route(REGISTER, pc_pairing_claim, methods=["POST"]),
            Route(REPORT, oracle_mesh_helper_report, methods=["POST"]),
            Route(ORACLE_MESH_READ_RESULT_PATH, oracle_mesh_read_result, methods=["POST"]),
            Route(ORACLE_MESH_READ_CANCEL_POLL_PATH, oracle_mesh_read_cancel_poll, methods=["POST"]),
        ])
        self.chat.state.pc_device_keys_enabled = True
        self.chat.state.oracle_mesh_return_source = state.oracle_mesh_return_source
        self.chat.state.queue_client = self.client
        self.chat.state.history_store = QueueForwardingHistoryStore(self.history, self.client)
        self.pairing = QueueBackedPairingStore(self.client)
        self.chat.state.pc_device_pairing_store = self.pairing
        install_pc_helper_door(self.chat, SWITCHES)
        chat_browser = browser if chat_browser is None else chat_browser
        install_pc_helper_jobs(self.chat, {**SWITCHES, **(
            {"MESH_QUEUE_PC_HELPER_BROWSER": "on"} if chat_browser else {}), **(
            {"MESH_QUEUE_PC_HELPER_FILE_WRITES": "on"} if writes else {}), **(
            {"MESH_QUEUE_PC_HELPER_FILES": "on"} if files else {}), **(
            {"MESH_QUEUE_PC_HELPER_RESULTS": "on"} if results else {}), **(
            {"MESH_QUEUE_PC_HELPER_ONE_TRIP": "on"} if one_trip else {})})
        self.door = DirectDoorMiddleware(
            self.chat, port=DOOR_PORT, doors={DOOR_HOST: {CONNECT_PATH, PC_HELPER_JOBS_TAKE_PATH}})
        self.asked: list[str] = []
        self.recorded: set[str] = set()

    @property
    def by_chat(self):
        """Whether the Chat host stores the helpers' results itself (its switch, #9124)."""
        return getattr(self.chat.state, "pc_helper_results", None) is not None

    async def landed(self, answers, executor):
        """One reported job's result is stored, by the host in its last answer or by the executor's one round."""
        said = [answer.json() for answer in answers]
        assert [one["received"] for one in said[:-1]] == ["accepted"] * (len(said) - 1)
        report = await asyncio.to_thread(executor.run_once)
        if self.by_chat:
            assert said[-1] == {"ok": True, "released": True}
            assert report is None and RESULT_PATH not in self.asked
        else:
            assert said[-1]["received"] == "accepted" and said[-1]["released"] is False
            assert report["ok"] is True, report
            assert self.asked == [HELPER_FINALS_PATH, RESULT_PATH]

    # -- the wire ---------------------------------------------------------------
    async def _post(self, app, base, path, *, peer, headers, content):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=(peer, 443)),
                                     base_url=base) as http:
            return await http.post(path, headers=headers, content=content)

    async def front(self, path, *, headers=None, content=b"", json_body=None):
        if json_body is not None:
            content = json.dumps(json_body).encode("utf-8")
            headers = {"Content-Type": "application/json", **(headers or {})}
        return await self._post(self.door, "https://chat.invalid", path, peer="192.0.2.9",
                                headers=headers or {}, content=content)

    # -- the helper, played with its #9480 key -------------------------------------
    async def enrolled(self, *, owner=OWNER, node=NODE, managed=True):
        issued = await self.pairing.issue_code(user_id=owner, issued_at=self.now)
        await self.pairing.complete_claim_from_observation(
            agent_name=issued["install_tag"], mesh_node_id=node, now=self.now)
        wrap = X25519PrivateKey.generate()
        key = _unwrap(await self.front(REGISTER, json_body={
            "code": issued["code"], "install_token": issued["install_token"],
            "device_key_wrap_public": wrap.public_key().public_bytes_raw().hex(),
        }), wrap)
        if managed:
            # The administrator's managed mark, which the direct path does not ask about.
            self.queue_db.execute(
                "UPDATE pc_device_links SET managed_at=? WHERE user_id=? AND mesh_node_id=?",
                (STAMP, owner, node))
        return key

    def _proof(self, key, text, nonce, sent_at):
        return {
            "X-Padiem-Device-Public-Key": key.public_key().public_bytes_raw().hex(),
            "X-Padiem-Device-Time": sent_at, "X-Padiem-Device-Nonce": nonce,
            "X-Padiem-Device-Proof": key.sign(text).hex(),
        }

    async def take(self, key, node=NODE, headers=None):
        body = json.dumps({"node": node}).encode("utf-8")
        sent_at, nonce = str(int(self.now.timestamp())), secrets.token_hex(16)
        headers = {**self._proof(key, jobs_message(sent_at, nonce, hashlib.sha256(body).hexdigest()),
                                 nonce, sent_at),
                   "Content-Type": "application/json", "CF-Connecting-IP": "203.0.113.7",
                   **(headers or {})}
        answer = await self._post(self.door, f"https://{DOOR_HOST}:{DOOR_PORT}",
                                  PC_HELPER_JOBS_TAKE_PATH, peer="127.0.0.1",
                                  headers=headers, content=body)
        assert answer.status_code == 200, answer.text
        return answer.json()["job"]

    async def report(self, key, dispatch_id, seq, body):
        raw = json.dumps(body).encode("utf-8")
        sent_at, nonce = str(int(self.now.timestamp())), secrets.token_hex(16)
        text = report_message(dispatch_id, seq, sent_at, nonce, hashlib.sha256(raw).hexdigest())
        headers = {**self._proof(key, text, nonce, sent_at),
                   "X-Padiem-Report-Dispatch": dispatch_id, "X-Padiem-Report-Seq": str(seq),
                   "X-Padiem-Report-Proof": key.sign(text).hex(), "Content-Type": "application/json"}
        headers.pop("X-Padiem-Device-Proof")
        return await self.front(REPORT, headers=headers, content=raw)

    async def run_job(self, key, dispatch_id, *, stdout=OUTPUT, stderr=b"", status="ok", exit_code=0):
        answers = [await self.report(key, dispatch_id, 1, {"kind": "started"})]
        seq = 2
        for kind, data in (("stdout", stdout), ("stderr", stderr)):
            if data:
                answers.append(await self.report(key, dispatch_id, seq, {
                    "kind": kind, "data": base64.b64encode(data).decode("ascii")}))
                seq += 1
        final = {"kind": "final", "status": status, "exit_code": exit_code,
                 "stdout_bytes": len(stdout), "stdout_sha256": hashlib.sha256(stdout).hexdigest(),
                 "stderr_bytes": len(stderr), "stderr_sha256": hashlib.sha256(stderr).hexdigest()}
        answers.append(await self.report(key, dispatch_id, seq, final))
        return answers, seq, final

    # -- Chat's side and the executor's -------------------------------------------
    async def stage(self, *, owner=OWNER, node=NODE, text=None, user_mode=True, read_only=False,
                    background=False, operation=None, run=RUN, tool_ref=None):
        if owner == OWNER and run not in self.recorded:
            # The run the result is written into; the queue itself trusts the forwarded owner.
            await self.history.record_claw_run(owner, run, "test", "terminal", "Test", "running",
                                               conversation_id=CONV)
            self.recorded.add(run)
        tag = secrets.token_hex(8)
        row = await self.authority.create_oracle_mesh_dispatch(
            user_id=owner, run_id=run, command_id="cmd-" + tag, request_id="request-" + tag,
            tool_request_ref=tool_ref or "tool-" + tag, revision_ref="revision-1", evidence_ref=None,
            request_fingerprint="fixture-" + tag, account_ref=owner, workspace_ref="workspace",
            device_id=node, binding_ref=None, node_ref=node, root_ref="mesh_terminal",
            path_relative="command", file_path="command", expires_at=FUTURE, kind="command",
            command_text=_material() if text is None else text, user_mode=user_mode,
            read_only=read_only, background=background, job_operation=operation,
            **({"tool_call_ref": tool_ref} if tool_ref else {}))
        return row["dispatch_id"]

    def executor(self, aloop, *, helper_results=True):
        loop = self

        class NoRead:
            def read_bytes(self, *, node_ref, file_path, timeout_seconds=30, max_bytes=None):
                raise AssertionError("the PC is never read on this path")

        def transport(path, payload):
            loop.asked.append(path)
            chat, framed = path == RESULT_PATH, isinstance(payload, bytes)
            send = loop._post(loop.door if chat else loop.queue,
                              "https://chat.invalid" if chat else "https://queue.invalid", path,
                              peer="127.0.0.1",
                              headers={ORACLE_MESH_CHANNEL_HEADER: loop.channel,
                                       "Content-Type": "application/octet-stream" if framed else "application/json"},
                              content=payload if framed else json.dumps(
                                  payload or {}, ensure_ascii=False).encode("utf-8"))
            answer = asyncio.run_coroutine_threadsafe(send, aloop).result(timeout=30)
            return answer.status_code, (answer.json() if answer.content else {})

        return OracleMeshExecutor(chat_origin="https://chat.invalid", channel_secret=loop.channel,
                                  queue_origin="https://queue.invalid", read_port=NoRead(),
                                  transport=transport, helper_results=helper_results)

    def helper_row(self, dispatch_id):
        row = self.queue_db.execute(
            "SELECT state, attempt, lease_until FROM queue_helper_jobs WHERE dispatch_id=?",
            (dispatch_id,)).fetchone()
        return None if row is None else tuple(row)

    def dispatch(self, dispatch_id):
        return tuple(self.queue_db.execute(
            "SELECT state, termination, nonce_sha256, claimed_until FROM oracle_mesh_dispatch "
            "WHERE dispatch_id=?", (dispatch_id,)).fetchone())

    def messages(self):
        return [row[0] for row in self.chat_db.execute(
            "SELECT content FROM messages WHERE conversation_id=? ORDER BY sequence_number", (CONV,))]


@functools.lru_cache(maxsize=1)
def _seed_databases():
    """Build the schema and the two test users once for every make_loop test."""
    root = Path(tempfile.mkdtemp(prefix="mesh-loop-seed-"))
    atexit.register(shutil.rmtree, root, ignore_errors=True)
    with closing(open_queue(str(root / "queue.sqlite3"))[0]):
        pass
    chat_db = connect(str(root / "chat.sqlite3"))
    try:
        for migration in sorted((QUEUE.parent / "padiem-chat" / "migrations").glob("*.sql")):
            chat_db.executescript(migration.read_text(encoding="utf-8"))
        for owner in (OWNER, OTHER):
            chat_db.execute(
                "INSERT INTO users (id,auth_provider,provider_subject,email,created_at,updated_at) "
                "VALUES (?, 'google', ?, 'test@example.invalid', ?, ?)", (owner, owner, STAMP, STAMP))
        chat_db.execute("INSERT INTO conversations (id,user_id,title,created_at,updated_at) "
                        "VALUES (?, ?, 'Test', ?, ?)", (CONV, OWNER, STAMP, STAMP))
    finally:
        chat_db.close()
    return root


@pytest.fixture
def make_loop(tmp_path):
    seed = _seed_databases()
    shutil.copyfile(seed / "queue.sqlite3", tmp_path / "queue.sqlite3")
    shutil.copyfile(seed / "chat.sqlite3", tmp_path / "chat.sqlite3")
    with ExitStack() as resources:
        queue_db = resources.enter_context(closing(open_queue(str(tmp_path / "queue.sqlite3"))[0]))
        chat_db = resources.enter_context(closing(connect(str(tmp_path / "chat.sqlite3"))))
        yield lambda **flags: Loop(tmp_path, queue_db, chat_db, **flags)


# -- the whole round ------------------------------------------------------------------
@pytest.mark.parametrize("results", [False, True], ids=["executor", "chat"])
def test_a_command_goes_to_the_helper_runs_and_its_result_lands_once(make_loop, results):
    async def run():
        aloop = asyncio.get_running_loop()
        loop = make_loop(results=results)
        key = await loop.enrolled()
        assert await loop.take(key) is None          # the helper is there, nothing to do yet
        dispatch_id = await loop.stage()
        assert loop.helper_row(dispatch_id)[:2] == ("assigned", 0)
        # The executor's own claim cannot have it while it is the helper's.
        assert not await loop.authority.claim_oracle_mesh_dispatch(
            dispatch_id=dispatch_id, nonce_sha256=hashlib.sha256(b"executor").hexdigest())
        job = await loop.take(key)
        assert (job["dispatch_id"], job["attempt"], job["command_text"]) == (dispatch_id, 1, _material())
        # Reports keep the claim alive: pull it close, report, and it moves a lease on.
        loop.queue_db.execute("UPDATE oracle_mesh_dispatch SET claimed_until=? WHERE dispatch_id=?",
                              ((datetime.now(timezone.utc) + timedelta(seconds=2)).isoformat(), dispatch_id))
        answers, seq, final = await loop.run_job(key, dispatch_id)
        renewed = datetime.fromisoformat(loop.dispatch(dispatch_id)[3].replace("Z", "+00:00"))
        assert renewed > datetime.now(timezone.utc) + timedelta(seconds=ORACLE_MESH_CLAIM_LEASE_SECONDS - 10)
        assert loop.helper_row(dispatch_id)[2] == loop.dispatch(dispatch_id)[3]
        # The executor carries it to the result route, through its own submit, or the host has stored it.
        executor = loop.executor(aloop)
        await loop.landed(answers, executor)
        state, termination, nonce_sha256, _ = loop.dispatch(dispatch_id)
        assert (state, termination) == ("done", "exited")
        link = loop.queue_db.execute("SELECT link_id FROM queue_helper_jobs WHERE dispatch_id=?",
                                     (dispatch_id,)).fetchone()[0]
        assert nonce_sha256 == hashlib.sha256(attempt_nonce(dispatch_id, 1, link).encode()).hexdigest()
        assert any(OUTPUT.decode("utf-8").strip() in message for message in loop.messages())
        # The helper's next copy of its final hears that it may let go; nothing is offered again.
        again = await loop.report(key, dispatch_id, seq, final)
        assert again.json() == {"ok": True, "released": True}
        assert await asyncio.to_thread(executor.run_once) is None
        assert loop.asked[-1] != RESULT_PATH
        await loop.client.aclose()

    _run(run())


def test_a_background_shell_job_goes_to_the_helper_as_well(make_loop):
    async def run():
        loop = make_loop()
        key = await loop.enrolled()
        await loop.take(key)
        dispatch_id = await loop.stage(background=True, operation={"op": "shell", "detached": True})
        assert loop.helper_row(dispatch_id)[0] == "assigned"
        job = await loop.take(key)
        assert job["dispatch_id"] == dispatch_id and job["operation"] == {"op": "shell", "detached": True}
        await loop.client.aclose()

    _run(run())


# -- what stays with the Mesh executor --------------------------------------------------
@pytest.mark.parametrize("staged", [
    {"read_only": True},                                      # only the two fixed texts are read-only
    {"background": True, "operation": {"op": "session"}},     # a session lives in the helper's memory
    {"text": _material(shell="whoami")},                      # not one of the three shells
    {"text": "pc-shell-input:v1:" + "a" * 64},                # a large input passed by reference
    {"text": "Write-Output plain"},                           # not the helper's request at all
    {"user_mode": False},                                     # a SYSTEM command
])
def test_commands_the_helper_does_not_run_itself_stay_with_the_executor(make_loop, staged):
    async def run():
        loop = make_loop()
        key = await loop.enrolled()
        await loop.take(key)
        dispatch_id = await loop.stage(**staged)
        assert loop.helper_row(dispatch_id) is None
        assert await loop.take(key) is None
        await loop.client.aclose()

    _run(run())


def test_a_pc_whose_helper_is_not_there_keeps_its_commands_on_the_executor(make_loop):
    async def run():
        loop = make_loop()
        key = await loop.enrolled()
        first = await loop.stage()                  # never asked: not there
        assert loop.helper_row(first) is None
        await loop.take(key)
        loop.now += timedelta(seconds=ORACLE_MESH_CLAIM_LEASE_SECONDS + 1)
        second = await loop.stage(run="run_" + "5" * 32)  # asked, but more than a lease ago
        assert loop.helper_row(second) is None
        assert not await loop.authority.claim_oracle_mesh_dispatch(
            dispatch_id=second, nonce_sha256=hashlib.sha256(b"executor").hexdigest())
        assert await loop.authority.claim_oracle_mesh_dispatch(
            dispatch_id=first, nonce_sha256=hashlib.sha256(b"executor-first").hexdigest())
        assert not await loop.authority.claim_oracle_mesh_dispatch(
            dispatch_id=second, nonce_sha256=hashlib.sha256(b"executor").hexdigest())
        loop.queue_db.execute("UPDATE oracle_mesh_dispatch SET state='done' WHERE dispatch_id=?", (first,))
        assert await loop.authority.claim_oracle_mesh_dispatch(
            dispatch_id=second, nonce_sha256=hashlib.sha256(b"executor").hexdigest())
        await loop.client.aclose()

    _run(run())


def test_a_pc_without_the_managed_mark_gets_its_commands_too(make_loop):
    async def run():
        loop = make_loop()
        key = await loop.enrolled(managed=False)
        await loop.take(key)
        dispatch_id = await loop.stage()
        assert loop.helper_row(dispatch_id)[0] == "assigned"
        assert not await loop.authority.claim_oracle_mesh_dispatch(
            dispatch_id=dispatch_id, nonce_sha256=hashlib.sha256(b"executor").hexdigest())
        assert (await loop.take(key))["dispatch_id"] == dispatch_id
        await loop.client.aclose()

    _run(run())


def test_two_commands_for_one_pc_run_side_by_side_because_the_helper_holds_no_console(make_loop):
    async def run():
        loop = make_loop()
        key = await loop.enrolled()
        await loop.take(key)
        first = await loop.stage()
        second = await loop.stage(run="run_" + "6" * 32)
        assert loop.helper_row(first)[0] == loop.helper_row(second)[0] == "assigned"
        taken = {(await loop.take(key))["dispatch_id"], (await loop.take(key))["dispatch_id"]}
        assert taken == {first, second}
        assert [loop.helper_row(job)[0] for job in (first, second)] == ["leased", "leased"]
        released = loop.queue_db.execute(
            "SELECT COUNT(*) FROM queue_background_dispatch WHERE dispatch_id IN (?,?) "
            "AND console_released=1 AND console_released_at IS NOT NULL", (first, second)).fetchone()[0]
        assert released == 2
        await loop.client.aclose()

    _run(run())


def test_without_the_commands_switch_a_take_keeps_the_console_rule(make_loop):
    assert make_loop(commands=False).queue.state.pc_helper_job_store.release_console is False
    assert make_loop().queue.state.pc_helper_job_store.release_console is True


def test_another_accounts_command_for_the_same_pc_is_never_handed_to_this_helper(make_loop):
    async def run():
        loop = make_loop()
        key = await loop.enrolled()
        await loop.take(key)
        dispatch_id = await loop.stage(owner=OTHER)
        assert loop.helper_row(dispatch_id) is None
        assert await loop.take(key) is None
        await loop.client.aclose()

    _run(run())


def test_a_report_for_a_job_the_executor_runs_renews_nothing(make_loop):
    async def run():
        loop = make_loop()
        key = await loop.enrolled()
        dispatch_id = await loop.stage()            # helper not there: the executor's
        assert await loop.authority.claim_oracle_mesh_dispatch(
            dispatch_id=dispatch_id, nonce_sha256=hashlib.sha256(b"executor").hexdigest())
        before = loop.dispatch(dispatch_id)[3]
        answer = await loop.report(key, dispatch_id, 1, {"kind": "started"})
        assert answer.json()["received"] == "accepted"
        assert loop.dispatch(dispatch_id)[3] == before
        assert loop.helper_row(dispatch_id) is None
        await loop.client.aclose()

    _run(run())


# -- the finals route ---------------------------------------------------------------------
@pytest.mark.parametrize("results", [False, True], ids=["executor", "chat"])
def test_a_final_is_handed_out_once_a_lease_and_only_whole(make_loop, results):
    async def run():
        loop = make_loop(results=results)

        async def away(**_):
            raise RuntimeError("the host cannot store it")

        loop.history.store_oracle_mesh_command_result = away     # so what is left is the executor's
        key = await loop.enrolled()
        await loop.take(key)
        dispatch_id = await loop.stage()
        await loop.take(key)
        assert await loop.commands.next_final() is None          # nothing reported yet
        _, _, final = await loop.run_job(key, dispatch_id, stderr=b"oops", status="error", exit_code=3)
        if loop.by_chat:                                         # the host has read it: one lease is its own
            assert await loop.commands.next_final() is None
            loop.now += timedelta(seconds=ORACLE_MESH_CLAIM_LEASE_SECONDS + 1)
        job = await loop.commands.next_final()
        assert (job["dispatch_id"], job["status"], job["exit_code"]) == (dispatch_id, "error", 3)
        assert base64.b64decode(job["stdout_b64"]) == OUTPUT and base64.b64decode(job["stderr_b64"]) == b"oops"
        assert await loop.commands.next_final() is None          # handed out: not again this lease
        loop.now += timedelta(seconds=ORACLE_MESH_CLAIM_LEASE_SECONDS + 1)
        assert (await loop.commands.next_final())["dispatch_id"] == dispatch_id
        # Bytes that no longer match the final are never handed out.
        loop.now += timedelta(seconds=ORACLE_MESH_CLAIM_LEASE_SECONDS + 1)
        stored = loop.queue.state.pc_helper_report_store._path(dispatch_id, "stdout")
        stored.write_bytes(b"X" * len(OUTPUT))
        assert await loop.commands.next_final() is None
        await loop.client.aclose()

    _run(run())


def test_the_finals_route_takes_only_the_channel_secret(make_loop):
    async def run():
        loop = make_loop()
        for secret, status in ((None, 403), ("wrong-" + "x" * 20, 403), (loop.channel, 200)):
            headers = {"Content-Type": "application/json"}
            if secret:
                headers[ORACLE_MESH_CHANNEL_HEADER] = secret
            answer = await loop._post(loop.queue, "https://queue.invalid", HELPER_FINALS_PATH,
                                      peer="127.0.0.1", headers=headers, content=b"{}")
            assert answer.status_code == status
        assert answer.json() == {"ok": True, "job": None}
        await loop.client.aclose()

    _run(run())


# -- switched off ---------------------------------------------------------------------------
def test_switched_off_nothing_is_assigned_renewed_or_routed(make_loop):
    async def run():
        aloop = asyncio.get_running_loop()
        loop = make_loop(commands=False)
        assert loop.commands is None and loop.authority.helper_commands is None
        assert loop.queue.state.pc_helper_report_store.helper_commands is None
        assert HELPER_FINALS_PATH not in {route.path for route in loop.queue.routes}
        key = await loop.enrolled()
        await loop.take(key)
        dispatch_id = await loop.stage()
        assert loop.helper_row(dispatch_id) is None
        executor = loop.executor(aloop, helper_results=False)
        assert await asyncio.to_thread(completed_helper_job, executor) is None
        assert loop.asked == []
        await loop.client.aclose()

    _run(run())


@pytest.mark.parametrize("flags, reason", [
    ({"jobs": False}, "helper_jobs_off"),
    ({"report": False}, "helper_report_off"),
])
def test_without_the_table_or_the_inbox_the_switch_says_one_line_and_stays_off(make_loop, capsys, flags, reason):
    loop = make_loop(**flags)
    assert loop.commands is None
    assert f"pc_helper_commands=off reason={reason}" in capsys.readouterr().out


def test_the_installer_keeps_a_prior_value_and_writes_off_for_a_new_install():
    script = (QUEUE / "deploy" / "install.sh").read_text(encoding="utf-8")
    assert "PC_HELPER_COMMANDS=$(grep -s '^MESH_QUEUE_PC_HELPER_COMMANDS=' \"$ROOT/queue.env\"" in script
    assert "PC_HELPER_COMMANDS=${PC_HELPER_COMMANDS:-off}" in script
    assert "MESH_QUEUE_PC_HELPER_COMMANDS=$PC_HELPER_COMMANDS" in script


def test_the_command_rule_is_the_helpers_own_request_shape():
    assert pc_helper_command_store.HELPER_SHELLS == {"powershell", "cmd", "bash"}
    base = {"kind": "command", "user_mode": True, "read_only": False, "command_text": _material()}
    assert pc_helper_command_store.direct_command(base, None)
    assert pc_helper_command_store.direct_command(base, {"op": "shell", "detached": False})
    extra = json.dumps({**json.loads(_material()), "job_control": {}})
    assert not pc_helper_command_store.direct_command({**base, "command_text": extra}, None)
    assert not pc_helper_command_store.direct_command({**base, "command_text": _material(command="")}, None)
    assert not pc_helper_command_store.direct_command({**base, "kind": "read"}, None)


# -- browser steps on the helper's own path (#105) ---------------------------------------------
#: The browser child's own answer, the one document the step prints.
REPLY = json.dumps({"ok": True, "result": {"state": "clicked"}}, separators=(",", ":")).encode("utf-8")


def _new_run():
    return "run_" + secrets.token_hex(16)


async def stage_step(loop, op="browser_open", **options):
    """A browser step as Chat's browser route stages it: console mode, its own reference."""
    return await loop.stage(text=_step(op), user_mode=False,
                            tool_ref="pc_browser:%s:call-%s" % (op, secrets.token_hex(4)), **options)


def _console_released(loop, dispatch_id):
    row = loop.queue_db.execute(
        "SELECT console_released FROM queue_background_dispatch WHERE dispatch_id=?",
        (dispatch_id,)).fetchone()
    return bool(row[0]) if row is not None and row[0] is not None else False


@pytest.mark.parametrize("results", [False, True], ids=["executor", "chat"])
def test_a_browser_step_goes_to_a_helper_that_runs_them_and_its_result_lands_once(make_loop, results):
    async def run():
        aloop = asyncio.get_running_loop()
        loop = make_loop(cancel_poll=True, browser=True, results=results)
        key = await loop.enrolled()
        assert await loop.take(key, headers=BROWSER) is None
        dispatch_id = await stage_step(loop, "browser_act")
        assert loop.helper_row(dispatch_id)[:2] == ("assigned", 0)
        # The executor neither polls nor claims it while it is the helper's.
        assert await loop.authority.oldest_pending_oracle_mesh_dispatch() is None
        assert not await loop.authority.claim_oracle_mesh_dispatch(
            dispatch_id=dispatch_id, nonce_sha256=hashlib.sha256(b"executor").hexdigest())
        job = await loop.take(key, headers=BROWSER)
        assert set(job) == JOB_FIELDS | CANCEL_FIELDS | {"browser_op"}
        assert (job["dispatch_id"], job["attempt"], job["browser_op"]) == (dispatch_id, 1, "browser_act")
        assert (job["kind"], job["read_only"], job["operation"]) == ("command", False, None)
        # The builder's own bytes: the bundle check, the pinned hash and the broker Job ride along.
        assert job["command_text"] == _step("browser_act")
        assert job["command_text"].startswith(BROWSER_COMMAND_PREFIX)
        # A step keeps the PC's console line: one browser step per PC at a time, as on the console.
        assert _console_released(loop, dispatch_id) is False
        answers, seq, final = await loop.run_job(key, dispatch_id, stdout=REPLY)
        executor = loop.executor(aloop)
        await loop.landed(answers, executor)
        assert loop.dispatch(dispatch_id)[:2] == ("done", "exited")
        # The browser route reads the stored original exactly as for a console step.
        owned = await loop.chat.state.history_store.get_oracle_mesh_dispatch_for_owner(
            user_id=OWNER, dispatch_id=dispatch_id)
        assert await public_browser_receipt(loop.chat.state.history_store, OWNER, owned,
                                            "browser_act") == json.loads(REPLY)
        again = await loop.report(key, dispatch_id, seq, final)
        assert again.json() == {"ok": True, "released": True}
        assert await asyncio.to_thread(executor.run_once) is None
        assert loop.asked[-1] != RESULT_PATH
        await loop.client.aclose()

    _run(run())


@pytest.mark.parametrize("op", ["browser_open", "browser_read", "browser_screenshot", "browser_act"])
def test_each_browser_op_is_handed_over_and_named(make_loop, op):
    async def run():
        loop = make_loop(cancel_poll=True, browser=True)
        key = await loop.enrolled()
        await loop.take(key, headers=BROWSER)
        operation = {"op": "browser_act", "action": "click"} if op == "browser_act" else None
        dispatch_id = await stage_step(loop, op, operation=operation)
        job = await loop.take(key, headers=BROWSER)
        assert (job["dispatch_id"], job["browser_op"], job["command_text"]) == (dispatch_id, op, _step(op))
        assert job["operation"] == operation
        await loop.client.aclose()

    _run(run())


@pytest.mark.parametrize("queue_on, chat_on", [(False, False), (True, False), (False, True)])
def test_with_either_browser_switch_off_a_browser_step_stays_with_the_executor(make_loop, queue_on, chat_on):
    async def run():
        loop = make_loop(cancel_poll=True, browser=queue_on, chat_browser=chat_on)
        key = await loop.enrolled()
        assert await loop.take(key, headers=BROWSER) is None
        dispatch_id = await stage_step(loop)
        assert loop.helper_row(dispatch_id) is None
        assert await loop.take(key, headers=BROWSER) is None
        found = await loop.authority.oldest_pending_oracle_mesh_dispatch()
        assert (found["dispatch_id"], found["user_mode"]) == (dispatch_id, 0)
        # A command still goes to the helper, and its answer has exactly today's fields.
        command = await loop.stage(run=_new_run())
        job = await loop.take(key, headers=BROWSER)
        assert job["dispatch_id"] == command and set(job) == JOB_FIELDS | CANCEL_FIELDS
        assert await loop.authority.claim_oracle_mesh_dispatch(
            dispatch_id=dispatch_id, nonce_sha256=hashlib.sha256(b"executor").hexdigest())
        await loop.client.aclose()

    _run(run())


@pytest.mark.parametrize("headers", [{}, {"X-Padiem-Device-Cancel": "1"}, {"X-Padiem-Device-Browser": "1"}])
def test_a_helper_that_did_not_say_it_runs_browser_steps_never_gets_one(make_loop, headers):
    async def run():
        loop = make_loop(cancel_poll=True, browser=True)
        key = await loop.enrolled()
        assert await loop.take(key, headers=headers) is None
        dispatch_id = await stage_step(loop)
        assert loop.helper_row(dispatch_id) is None
        assert await loop.take(key, headers=headers) is None
        assert (await loop.authority.oldest_pending_oracle_mesh_dispatch())["dispatch_id"] == dispatch_id
        await loop.client.aclose()

    _run(run())


def test_the_browser_word_counts_only_with_the_queues_stop_read(make_loop, capsys):
    async def run():
        loop = make_loop(browser=True)                 # no public stop read: no browser steps
        assert loop.queue.state.pc_helper_job_store.browser_jobs is False
        assert "pc_helper_browser=off reason=cancel_poll_off" in capsys.readouterr().out
        key = await loop.enrolled()
        await loop.take(key, headers=BROWSER)
        dispatch_id = await stage_step(loop)
        assert loop.helper_row(dispatch_id) is None
        await loop.client.aclose()

    _run(run())


def test_a_waiting_browser_step_goes_back_when_its_helper_stops_saying_so(make_loop):
    async def run():
        loop = make_loop(cancel_poll=True, browser=True)
        key = await loop.enrolled()
        await loop.take(key, headers=BROWSER)
        dispatch_id = await stage_step(loop)
        assert loop.helper_row(dispatch_id)[0] == "assigned"
        # An older helper asks now, without the browser word: it is not handed the step, and
        # the step goes back to the executor untouched.
        assert await loop.take(key, headers={"X-Padiem-Device-Cancel": "1"}) is None
        assert loop.helper_row(dispatch_id)[:2] == ("ended", 0)
        assert loop.dispatch(dispatch_id)[2] is None
        assert (await loop.authority.oldest_pending_oracle_mesh_dispatch())["dispatch_id"] == dispatch_id
        assert await loop.authority.claim_oracle_mesh_dispatch(
            dispatch_id=dispatch_id, nonce_sha256=hashlib.sha256(b"executor").hexdigest())
        await loop.client.aclose()

    _run(run())


def test_a_waiting_browser_step_goes_back_when_its_helper_stops_asking(make_loop):
    async def run():
        loop = make_loop(cancel_poll=True, browser=True)
        key = await loop.enrolled()
        await loop.take(key, headers=BROWSER)
        dispatch_id = await stage_step(loop)
        assert await loop.authority.oldest_pending_oracle_mesh_dispatch() is None
        assert loop.helper_row(dispatch_id)[0] == "assigned"
        loop.now += timedelta(seconds=ORACLE_MESH_CLAIM_LEASE_SECONDS + 1)
        # The executor's own poll sweeps it back after one lease without an ask.
        assert (await loop.authority.oldest_pending_oracle_mesh_dispatch())["dispatch_id"] == dispatch_id
        assert loop.helper_row(dispatch_id)[0] == "ended"
        await loop.client.aclose()

    _run(run())


def test_a_taken_browser_step_is_never_sent_twice(make_loop):
    async def run():
        loop = make_loop(cancel_poll=True, browser=True)
        key = await loop.enrolled()
        await loop.take(key, headers=BROWSER)
        dispatch_id = await stage_step(loop)
        assert (await loop.take(key, headers=BROWSER))["dispatch_id"] == dispatch_id
        past = "2026-01-01T00:00:00.000Z"
        loop.queue_db.execute("UPDATE oracle_mesh_dispatch SET claimed_until=? WHERE dispatch_id=?",
                              (past, dispatch_id))
        loop.queue_db.execute("UPDATE queue_helper_jobs SET lease_until=? WHERE dispatch_id=?",
                              (past, dispatch_id))
        # No answer within the lease is "result unknown", never a second send (#7562, #9994).
        assert await loop.take(key, headers=BROWSER) is None
        assert loop.dispatch(dispatch_id)[:2] == ("failed", "no_reply")
        assert await loop.authority.oldest_pending_oracle_mesh_dispatch() is None
        await loop.client.aclose()

    _run(run())


def test_with_the_browser_switch_on_commands_are_handed_over_exactly_as_before(make_loop):
    async def run():
        loop = make_loop(cancel_poll=True, browser=True)
        key = await loop.enrolled()
        await loop.take(key, headers=BROWSER)
        first = await loop.stage()
        assert loop.helper_row(first)[:2] == ("assigned", 0)
        job = await loop.take(key, headers=BROWSER)
        assert job["dispatch_id"] == first and set(job) == JOB_FIELDS | CANCEL_FIELDS
        assert _console_released(loop, first) is True
        # A helper that never heard of browser steps keeps taking commands.
        await loop.take(key)
        second = await loop.stage(run=_new_run())
        assert loop.helper_row(second)[:2] == ("assigned", 0)
        job = await loop.take(key)
        assert job["dispatch_id"] == second and set(job) == JOB_FIELDS
        await loop.client.aclose()

    _run(run())


def test_a_browser_step_never_goes_to_another_accounts_or_another_pcs_helper(make_loop):
    async def run():
        loop = make_loop(cancel_poll=True, browser=True)
        mine = await loop.enrolled()
        theirs = await loop.enrolled(owner=OTHER, node=SECOND_NODE)
        my_other_pc = await loop.enrolled(node=SECOND_NODE)
        for key, node in ((mine, NODE), (theirs, SECOND_NODE), (my_other_pc, SECOND_NODE)):
            assert await loop.take(key, node=node, headers=BROWSER) is None
        dispatch_id = await stage_step(loop)                          # this account, this PC
        assert await loop.take(theirs, node=SECOND_NODE, headers=BROWSER) is None
        assert await loop.take(my_other_pc, node=SECOND_NODE, headers=BROWSER) is None
        assert (await loop.take(mine, headers=BROWSER))["dispatch_id"] == dispatch_id
        # Another account's step for a PC this account's helper asks for is never assigned to it.
        foreign = await stage_step(loop, owner=OTHER, node=NODE)
        assert loop.helper_row(foreign) is None
        assert await loop.take(mine, headers=BROWSER) is None
        await loop.client.aclose()

    _run(run())


def test_only_the_helper_holding_a_browser_step_may_report_for_it(make_loop):
    async def run():
        loop = make_loop(cancel_poll=True, browser=True)
        mine = await loop.enrolled()
        theirs = await loop.enrolled(owner=OTHER, node=SECOND_NODE)
        my_other_pc = await loop.enrolled(node=SECOND_NODE)
        await loop.take(mine, headers=BROWSER)
        dispatch_id = await stage_step(loop)
        assert (await loop.take(mine, headers=BROWSER))["dispatch_id"] == dispatch_id
        for key in (theirs, my_other_pc):
            assert (await loop.report(key, dispatch_id, 1, {"kind": "started"})).status_code == 404
        answer = await loop.report(mine, dispatch_id, 1, {"kind": "started"})
        assert answer.status_code == 200 and answer.json()["received"] == "accepted"
        # Let that step lapse, then: a console step the executor holds is never reported into,
        # not even by this PC's own helper.
        past = "2026-01-01T00:00:00.000Z"
        loop.queue_db.execute("UPDATE oracle_mesh_dispatch SET claimed_until=? WHERE dispatch_id=?",
                              (past, dispatch_id))
        assert await loop.take(mine, headers=BROWSER) is None
        loop.now += timedelta(seconds=ORACLE_MESH_CLAIM_LEASE_SECONDS + 1)
        console = await stage_step(loop, run=_new_run())
        assert loop.helper_row(console) is None
        assert await loop.authority.claim_oracle_mesh_dispatch(
            dispatch_id=console, nonce_sha256=hashlib.sha256(b"executor").hexdigest())
        nonces = "SELECT COUNT(*) FROM pc_device_key_nonces"
        before = loop.queue_db.execute(nonces).fetchone()[0]
        assert (await loop.report(mine, console, 1, {"kind": "started"})).status_code == 404
        # Refused at the signature check itself (no nonce spent), and by the inbox on its own.
        assert loop.queue_db.execute(nonces).fetchone()[0] == before
        inbox = loop.queue.state.pc_helper_report_store
        assert await inbox._accept(console, 1, "0" * 64, "started", b"", None) == {"outcome": "unknown"}
        await loop.client.aclose()

    _run(run())


def test_the_queue_counts_the_browser_word_only_with_the_stop_opt_in_and_its_switch(make_loop):
    async def run():
        loop = make_loop(cancel_poll=True, browser=True)
        jobs = loop.queue.state.pc_helper_job_store
        epoch = int(loop.now.timestamp())

        async def verified(*, work, **_):
            return (await work("link-under-test", epoch))[0]

        async def nothing_waiting(link_id):
            return None

        jobs.door.guarded, jobs._take = verified, nothing_waiting

        async def says(**options):
            await jobs.take_pc_helper_job(node=NODE, body_sha256="0" * 64, device_proof={}, **options)
            return jobs.present("link-under-test", browser=True)

        assert await says(cancel_opt_in=True, browser_opt_in=True) is True
        assert await says(cancel_opt_in=False, browser_opt_in=True) is False
        assert await says(cancel_opt_in=True) is False
        fields, jobs.cancel_fields = jobs.cancel_fields, None
        assert await says(cancel_opt_in=True, browser_opt_in=True) is False
        jobs.cancel_fields, jobs.browser_jobs = fields, False
        assert await says(cancel_opt_in=True, browser_opt_in=True) is False
        assert await jobs.take_pc_helper_job(node=NODE, body_sha256="0" * 64, device_proof={},
                                             browser_opt_in="1") == {"outcome": "unknown"}
        await loop.client.aclose()

    _run(run())


def test_only_a_step_the_browser_builder_made_is_handed_over(make_loop):
    async def run():
        loop = make_loop(cancel_poll=True, browser=True)
        key = await loop.enrolled()
        await loop.take(key, headers=BROWSER)
        step = _step("browser_read")
        forged = (step + ";whoami", step.replace("browser_child_bundle_invalid", "x", 1),
                  BROWSER_COMMAND_PREFIX + "'e30='));whoami")
        for number, text in enumerate(forged):
            dispatch_id = await loop.stage(text=text, user_mode=False,
                                           tool_ref="pc_browser:browser_read:f%d" % number)
            assert loop.helper_row(dispatch_id) is None
        # The right bytes under another op's reference, or a user-mode copy, are not a step either.
        assert loop.helper_row(await loop.stage(
            text=step, user_mode=False, tool_ref="pc_browser:browser_open:c2")) is None
        assert loop.helper_row(await loop.stage(
            text=step, user_mode=True, tool_ref="pc_browser:browser_read:c3")) is None
        assert loop.helper_row(await loop.stage(
            text=step, user_mode=False, tool_ref="pc_browser:browser_read:c4", read_only=True)) is None
        await loop.client.aclose()

    _run(run())


def test_the_browser_rule_is_the_builders_own_bytes():
    step = _step("browser_act")
    base = {"kind": "command", "user_mode": False, "read_only": False,
            "tool_request_ref": "pc_browser:browser_act:call-1", "command_text": step}
    assert pc_helper_command_store.browser_job(base, None, False)
    assert pc_helper_command_store.browser_job(base, {"op": "browser_act", "action": "click"}, False)
    assert not pc_helper_command_store.browser_job(base, None, True)
    assert not pc_helper_command_store.browser_job(base, {"op": "shell", "detached": False}, False)
    for change in ({"user_mode": True}, {"read_only": True}, {"kind": "read"},
                   {"tool_request_ref": "pc_browser:browser_read:call-1"},
                   {"tool_request_ref": "tool-1"}, {"tool_request_ref": "pc_browser:browser_act:a b"},
                   {"command_text": step + " "}, {"command_text": None}):
        assert not pc_helper_command_store.browser_job({**base, **change}, None, False), change


def test_the_stop_read_before_a_browser_step_is_a_confirmed_answer(make_loop):
    async def run():
        loop = make_loop(cancel_poll=True, browser=True)
        key = await loop.enrolled()
        await loop.take(key, headers=BROWSER)
        dispatch_id = await stage_step(loop)
        job = await loop.take(key, headers=BROWSER)
        path = urlsplit(job["cancel_poll_url"]).path
        ask = {"dispatch_id": dispatch_id, "token": job["cancel_token"]}
        for body in (ask, {**ask, "strict": True}):
            answer = await loop.front(path, json_body=body)
            assert answer.status_code == 200 and answer.json() == {"ok": True, "cancelled": False}

        class Unreadable:
            async def oracle_mesh_dispatch_cancellation(self, **_):
                raise RuntimeError("the store cannot be read")

        class Unclear:
            async def oracle_mesh_dispatch_cancellation(self, **_):
                return "maybe"

        for store in (Unreadable(), Unclear(), object()):
            loop.chat.state.history_store = store
            plain = await loop.front(path, json_body=ask)
            assert plain.status_code == 200 and plain.json() == {"ok": True, "cancelled": False}
            strict = await loop.front(path, json_body={**ask, "strict": True})
            assert strict.status_code == 503
            assert strict.json() == {"ok": False, "error": {"code": "oracle_mesh_cancel_unavailable"}}
        wrong = await loop.front(path, json_body={**ask, "token": "0" * 64, "strict": True})
        assert wrong.status_code == 404
        await loop.client.aclose()

    _run(run())


def test_without_the_commands_the_browser_switch_says_one_line_and_stays_off(make_loop, capsys):
    loop = make_loop(commands=False, cancel_poll=True, browser=True)
    assert loop.queue.state.pc_helper_job_store.browser_jobs is False
    assert "pc_helper_browser=off reason=helper_commands_off" in capsys.readouterr().out


def test_the_installer_keeps_a_prior_browser_value_and_writes_off_for_a_new_install():
    script = (QUEUE / "deploy" / "install.sh").read_text(encoding="utf-8")
    assert "PC_HELPER_BROWSER=$(grep -s '^MESH_QUEUE_PC_HELPER_BROWSER=' \"$ROOT/queue.env\"" in script
    assert "PC_HELPER_BROWSER=${PC_HELPER_BROWSER:-off}" in script
    assert "MESH_QUEUE_PC_HELPER_BROWSER=$PC_HELPER_BROWSER" in script
