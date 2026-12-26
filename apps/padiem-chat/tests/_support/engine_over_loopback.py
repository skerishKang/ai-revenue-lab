"""Chat과 엔진을 서로 다른 프로세스로 두고 PC 차례 하나를 끝까지 돌리는 시험 도구.

Chat의 저장소(큐 대리인이 감싼 D1), 서명 확인, 범위 고정, 명령 넣기, 결과 받기와 엔진의 도구 규칙은 실제 것이다.
엔진은 운영에서 쓰는 ``LocalChatServiceBinding``으로 Chat을 부른다. 모델의 답과 PC만 대역이다.
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace

import httpx
import uvicorn
from padiem_ai_engine_client import PadiemAiEngineClient
from starlette.applications import Starlette
from starlette.routing import Route

from _support import queue_backed_command_store as stores
from app import chat_pc_drive, oracle_mesh_result_routes as result_routes, pc_delegation_routes
from app import oracle_mesh_read_return_routes as mesh
from app.d1_sqlite import SqliteD1
from app.local_engine_transport import LocalEngineHttpTransport
from app.local_r2 import LocalDiskR2
from app.canonical_orchestration_bridge import CanonicalSubjectB62EngineOrchestrationBridge
from app.orchestration_bridge import D1OrchestrationStateStore
from app.task_modes import get_task_mode

ENGINE = Path(__file__).resolve().parents[3] / "padiem-ai-engine"
OWNER = stores.OWNER
CHOSEN, OTHER, STRANGERS = ("node//" + letter * 64 for letter in "cos")
PROOF, EDGE = "engine-proof-for-tests-" + "a" * 20, "edge-proof-for-tests-" + "b" * 20
DRIVES = json.dumps([{"Name": "C", "Root": "C:\\", "Used": 1, "Free": 2}, {"Name": "D", "Root": "D:\\", "Used": 3, "Free": 4}])
LISTING = json.dumps({"offset": 0, "total": 1, "has_more": False, "target_is_file": False, "items": [
    {"Name": "견적서.xlsx", "Length": 12, "Modified": "2026-12-01T00:00:00.0000000Z", "PSIsContainer": False}]})

#: 엔진 프로세스. 모델의 단계는 표준 입력으로 받은 글을 차례로 답한다.
ENGINE_PROCESS = r'''
import asyncio, json, sys
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import uvicorn
from app.claw_pc_query_step_driver import build_chat_pc_query_tool_binding, build_live_pc_query_driver
from app.execution_admission import TrustedExecutionAdmission
from app.execution_admission_service import AdmissionBoundOrchestrationEngineService
from app.local_runtime import LocalChatServiceBinding, LocalRequest
plan = json.loads(sys.stdin.readline())
steps, prompts, sleep = list(plan["steps"]), [], asyncio.sleep
asyncio.sleep = lambda seconds, *rest: sleep(min(seconds, 0.02), *rest)
class Model:
    async def execute(self, request):
        prompts.append(request.messages[0]["content"])
        return SimpleNamespace(answer=json.dumps(steps.pop(0), ensure_ascii=False))
    async def run(self, _request):
        raise AssertionError("a PC turn never takes the plain model lane")
class Admission:
    def resolve_admission(self, asked):
        now = datetime.now(timezone.utc)
        return TrustedExecutionAdmission(
            decision_id="adm_1", app_id=asked.app_id, subject_id=asked.subject_id, capability=asked.capability,
            allowed=True, authority_ref="control-plane:entitlement:run", policy_revision="policy:1",
            issued_at=now - timedelta(minutes=1), expires_at=now + timedelta(minutes=5),
            request_fingerprint=asked.request_fingerprint)
class Once:
    async def begin(self, **_):
        return None
    async def commit(self, **_):
        return None
    complete = abort = commit
chat = LocalChatServiceBinding(plan["chat"], values={"PADIEM_COM2_EDGE_SECRET_FILE": plan["edge_file"]})
signed = {"service": chat, "request_factory": LocalRequest, "secret": plan["proof"]}
def driver(model_id, model_policy, task_type, optimize_for, tool_arguments=None, **more):
    return build_live_pc_query_driver(b14_client=Model(), model_id=model_id, model_policy=model_policy,
        task_type=task_type, optimize_for=optimize_for, tool_arguments=tool_arguments, **signed, **more)
binding = build_chat_pc_query_tool_binding(**signed)
service = AdmissionBoundOrchestrationEngineService(
    runtime_factory=lambda app_id: Model(), b14_service_bound=True, admission_adapter=Admission(),
    idempotency_adapter=Once(), tool_binding_resolver=lambda app_id: binding if app_id == "padiem-chat" else None,
    pc_query_step_driver_factory=driver)
async def app(scope, receive, send):
    if scope["path"] == "/prompts":
        status, body = 200, prompts
    else:
        raw, more = b"", True
        while more:
            part = await receive()
            raw, more = raw + part.get("body", b""), part.get("more_body", False)
        answer = await service.orchestrate_payload(json.loads(raw))
        status, body = answer.status_code, answer.body
    await send({"type": "http.response.start", "status": status, "headers": [(b"content-type", b"application/json")]})
    await send({"type": "http.response.body", "body": json.dumps(body, ensure_ascii=False).encode()})
async def main():
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="error", lifespan="off"))
    running = asyncio.ensure_future(server.serve())
    while not server.started:
        await sleep(0.01)
    print("PORT %d" % server.servers[0].sockets[0].getsockname()[1], flush=True)
    await running
asyncio.run(main())
'''


class _Links:
    def __init__(self, links):
        self.links = links

    async def links_for_owner(self, *, user_id):
        return [dict(link) for link in self.links if link["user_id"] == user_id]

    async def list_helper_update_preferences(self, *, user_id):
        return [{"link_id": link["link_id"], "mesh_node_id": link["mesh_node_id"]}
                for link in self.links if link["user_id"] == user_id]


def link(node, *, owner=OWNER, roots=("D:",)):
    return {"user_id": owner, "link_id": "link-" + node[-1], "mesh_node_id": node, "label": "PC", "state": "active",
            "roots": [{"root_ref": "root-" + path[0], "label": path, "path": path, "state": "active"} for path in roots]}


class _Owner:
    """로그인 확인의 대역. 한 회원만 안다."""

    async def resolve_product_user_for_subject(self, *, product_id, canonical_subject_id):
        assert (product_id, canonical_subject_id) == ("b62", OWNER)
        return OWNER

    async def resolve_current_auth_session(self, *, product_id, product_user_id):
        assert product_user_id == OWNER
        return SimpleNamespace(session_id="session.canonical.owner.1", product_id="b62", tenant_id=stores.TENANT_WS,
                               subject=SimpleNamespace(subject_id=OWNER), is_active=lambda *, now: True)

    async def resolve_connector_owner_scope(self, *, session_id):
        return {"account_ref": stores.ACCOUNT, "workspace_ref": stores.WORKSPACE}


def _queue_outputs(root, history):
    """긴 결과를 나누어 두는 큐의 저장소. 큐가 쓰는 코드를 그대로 쓴다."""
    queue = str(ENGINE.parent / "padiem-mesh-queue")
    if queue not in sys.path:
        sys.path.append(queue)
    from pc_output_store import PcOutputStore

    class Rows:
        async def get_pc_output_dispatch_for_owner(self, **asked):
            """큐의 줄에는 어느 PC로 갔는지가 함께 있다."""
            row = await history.get_oracle_mesh_dispatch_for_owner(**asked)
            target = await history.db.prepare(
                "SELECT device_id FROM oracle_mesh_dispatch WHERE dispatch_id=? AND user_id=?").bind(
                    asked["dispatch_id"], asked["user_id"]).first()
            return row and {**row, **target}

    return PcOutputStore(root, history_store=Rows())


class _Subject:
    async def resolve_subject_id(self, *, product_user_id):
        return OWNER


class Turn:
    """PC 차례들. ``steps``는 엔진의 모델이 차례로 고르는 단계다."""

    def __init__(self, monkeypatch, tmp_path, *, steps, links=None, chosen=CHOSEN):
        stores.setup_auth(monkeypatch)
        self.steps, self.chosen, self.edge_file = steps, chosen, tmp_path / "edge"
        self.edge_file.write_text(EDGE, encoding="utf-8")
        self.edge_file.chmod(0o600)
        self.db = stores.new_connection()
        self.store, inner = stores.wrapped_store(self.db)
        inner.full_context_bucket = LocalDiskR2(tmp_path / "originals")
        self.store._client.outputs = _queue_outputs(tmp_path / "outputs", inner)
        state = stores.app_state(self.store)
        state.pc_device_pairing_store = _Links(
            links if links is not None else [link(CHOSEN), link(OTHER), link(STRANGERS, owner="usr-somebody-else")])
        state.control_plane_identity_authority = _Owner()
        state.claw_engine_desktop_secret = PROOF
        state.oracle_mesh_return_source = mesh.build_oracle_mesh_return_source([{
            "account_ref": owner, "device_id": node, "node_ref": node, "root_ref": "fixture",
            "path_relative": "a.txt", "file_path": "D:/a.txt", "command_exec": True,
        } for owner, node in ((OWNER, CHOSEN), (OWNER, OTHER), ("usr-somebody-else", STRANGERS))],
            stores.SECRET, mesh.EXECUTION_MODE_MESH)
        self.chat = Starlette(routes=[
            Route("/internal/chat/engine-pc-files", mesh.oracle_mesh_engine_chat_files_call, methods=["POST"]),
            Route("/internal/chat/engine-pc-drive", mesh.oracle_chat_engine_pc_drive_call, methods=["POST"])])
        for name, value in vars(state).items():
            setattr(self.chat.state, name, value)
        self.commands, self.prompts = [], []
        self.results: dict[str, str] = {}  # 명령의 종류마다 PC가 돌려줄 글. 없으면 늘 같은 목록이다.
        #: 드라이브, 목록, 찾기는 PowerShell 자체 명령이라 메시로 오면 잘 끝나도 종료 번호가 없다.
        #: 번호를 주면 그 번호로 끝난 것이고, 도우미가 직접 한 일은 0이다. 파일 읽기는 늘 번호가 있다.
        self.exit_code: int | None = None
        self.termination: str | None = None  # 다르게 끝난 경우. 없으면 번호가 있고 없음을 따른다.

        async def no_delegation(*_args):
            return None

        monkeypatch.setattr(pc_delegation_routes, "load_pc_delegation", no_delegation)

    async def _pc(self):
        """켜져 있는 PC. 자기 앞으로 온 명령을 한 번씩만 하고 결과를 보낸다."""
        while True:
            row = self.db.execute(
                "SELECT * FROM oracle_mesh_dispatch WHERE state='pending' AND nonce_sha256 IS NULL").fetchone()
            if row is not None:
                command = row["command_text"] or ""
                kind = "drives" if command == chat_pc_drive.CHAT_PC_DRIVE_COMMAND else "list" if row["kind"] == "command" else "read"
                self.commands.append((kind, row["node_ref"]))
                nonce = "nonce-" + row["dispatch_id"]
                assert await self.store.claim_oracle_mesh_dispatch(
                    dispatch_id=row["dispatch_id"], nonce_sha256=hashlib.sha256(nonce.encode()).hexdigest())
                output = self.results.get(kind) or (DRIVES if kind == "drives" else LISTING)
                raw = output.encode()
                code = 0 if kind == "read" and self.exit_code is None else self.exit_code
                sent = await result_routes.oracle_mesh_read_result(stores.Request({
                    "dispatch_id": row["dispatch_id"], "nonce": nonce, "node_ref": row["node_ref"],
                    "termination": self.termination or ("no_exit_code" if code is None else "exited"),
                    "exit_code": code, "content_utf8": output,
                    "content_sha256": hashlib.sha256(raw).hexdigest(), "content_bytes": len(raw)},
                    self.chat.state, secret=stores.SECRET))
                assert sent.status_code == 200, sent.body
            await asyncio.sleep(0.01)

    @contextlib.asynccontextmanager
    async def running(self):
        server = uvicorn.Server(uvicorn.Config(self.chat, host="127.0.0.1", port=0, log_level="error", lifespan="off"))
        serving = asyncio.ensure_future(server.serve())
        while not server.started:
            await asyncio.sleep(0.01)
        chat = "http://127.0.0.1:%d" % server.servers[0].sockets[0].getsockname()[1]
        apps = ENGINE.parent
        engine = await asyncio.create_subprocess_exec(
            sys.executable, "-c", ENGINE_PROCESS, cwd=ENGINE, stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, limit=2 ** 22,
            env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONPATH": os.pathsep.join(map(str, (
                ENGINE, apps / "korean-ai-code-agent" / "src", apps.parent / "packages" / "padiem-ai-core",
                apps.parent / "packages" / "padiem-control-plane", Path(uvicorn.__file__).parents[1])))})
        engine.stdin.write(json.dumps({
            "steps": self.steps, "chat": chat, "edge_file": str(self.edge_file), "proof": PROOF}).encode() + b"\n")
        await engine.stdin.drain()
        said, port = [], None
        while port is None:
            line = (await asyncio.wait_for(engine.stdout.readline(), timeout=60)).decode(errors="replace")
            said.append(line)
            assert line, "".join(said)
            port = int(line.split()[1]) if line.startswith("PORT ") else None

        async def listen():
            while line := await engine.stdout.readline():
                said.append(line.decode(errors="replace"))

        reading, pc = asyncio.ensure_future(listen()), asyncio.ensure_future(self._pc())
        origin = "http://127.0.0.1:%d" % port
        self.chat.state.orchestration_bridge = CanonicalSubjectB62EngineOrchestrationBridge(
            client=PadiemAiEngineClient(transport=LocalEngineHttpTransport(origin), app_id="padiem-chat",
                                        caller_id="b62-chat", credential="x" * 40),
            store=D1OrchestrationStateStore(SqliteD1(self.db)), canonical_subject_resolver=_Subject())
        try:
            yield
            async with httpx.AsyncClient() as client:
                self.prompts = (await client.get(origin + "/prompts")).json()
        finally:
            pc.cancel()
            engine.kill()
            await engine.wait()
            await asyncio.gather(pc, reading, return_exceptions=True)
            server.should_exit = True
            await serving
            self.engine_log = "".join(said)

    async def ask(self, text, *, first_choice, conversation_id=None, transcript=""):
        """첫 모델이 ``first_choice`` 도구를 고른 다음부터의 실제 길."""
        request = SimpleNamespace(app=self.chat, state=SimpleNamespace(), headers={}, scope={})
        return await chat_pc_drive._execute_chat_pc_files_lane(
            request, store=self.store, uid=OWNER, subject_id=OWNER, workspace_id=stores.TENANT_WS, user_text=text,
            skill=get_task_mode("auto"), model_id="test-model", conversation_id=conversation_id, device_id=self.chosen,
            additional_system_context="Recent conversation:\n" + transcript,
            agent_plan=chat_pc_drive.chat_pc_plan_for_tool(first_choice))

    def runs(self):
        return [(row["action"], row["status"]) for row in self.db.execute(
            "SELECT action, status FROM claw_run_history ORDER BY rowid")]

    def scopes(self):
        import re
        return [json.loads(found) for found in re.findall(r"pc_scope_admission=(\{.*\})", self.engine_log)]

    def answers(self):
        return [row["content"] for row in self.db.execute(
            "SELECT content FROM messages WHERE role='assistant' ORDER BY sequence_number")
                if "<!--pc_scope:" not in row["content"]]


__all__ = ["CHOSEN", "LISTING", "OTHER", "OWNER", "STRANGERS", "Turn", "link"]
