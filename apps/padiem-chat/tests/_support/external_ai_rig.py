"""외부 AI가 회원 PC에 파일을 저장하는 길을 처음부터 끝까지 돌린다.

외부 AI가 부르는 주소, 토큰, 승인 저장소, 연결 클래스, 엔진 프로세스, 대기열 저장소가 운영과 같은 것이다.
로그인 확인은 대역이고, PC에 간 저장 명령은 시험 폴더에서 실제로 실행한다.
"""
from __future__ import annotations

import asyncio
import base64
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from types import SimpleNamespace

import httpx
from padiem_control_plane import b54_identity_bridge

from _support import engine_over_loopback as loopback, queue_backed_command_store as stores
from _support.pc_choice_rig import DESK, Member
from app import chat_pc_drive, member_grade_access, oracle_mesh_result_routes as result_routes
from app import pc_work_context
from app.d1_sqlite import SqliteD1
from app.mcp_gateway_store import D1McpGatewayStore

OWNER = "usr_" + "a" * 32
BASE = "http://localhost:8000"
AI, PC, FOLDER = "내 글쓰기 AI", "DESK-01 · 사무실", "보고서"
SHELL = shutil.which("powershell") if os.name == "nt" else None


class ExternalAi(Member):
    """한 회원, PC 한 대, 연결된 외부 AI 하나."""

    def __init__(self, monkeypatch, tmp_path):
        for module in (stores, loopback):
            monkeypatch.setattr(module, "OWNER", OWNER)
        monkeypatch.setitem(loopback.link.__kwdefaults__, "owner", OWNER)
        self.disk = tmp_path / "disk"
        self.disk.mkdir()
        super().__init__(monkeypatch, tmp_path, names={DESK: PC}, on=[DESK], steps=[],
                         folders=[(FOLDER, str(self.disk) if SHELL else "C:\\disk")])
        links = self.app.state.pc_device_pairing_store

        async def link_for(*, user_id, mesh_node_id):
            return next((row for row in await links.links_for_owner(user_id=user_id)
                         if row["mesh_node_id"] == mesh_node_id), None)

        links.link_for = link_for
        self.gateway = D1McpGatewayStore(SqliteD1(self.db))
        self.app.state.mcp_gateway_store = self.gateway
        self.saved: list[str] = []  # PC가 실제로 실행한 명령

        async def owner(_request, uid):
            assert uid == OWNER
            return session, OWNER, stores.TENANT_WS

        session = SimpleNamespace(session_id="session.canonical.owner.1", tenant_id=stores.TENANT_WS,
                                  subject=SimpleNamespace(subject_id=OWNER))

        async def b62(_request, owner_id):
            return (stores.TENANT_WS, session) if owner_id == OWNER else (None, None)

        async def b54(_authority, owner_id):
            return SimpleNamespace(auth_session=session if owner_id == OWNER else None)

        monkeypatch.setattr(pc_work_context, "_resolve_owner_session", b62)
        monkeypatch.setattr(b54_identity_bridge, "resolve_current_b54_canonical_session", b54)

        async def member_limits(_request, _uid):
            from padiem_ai_core.pc_tool_limits import MEMBER_LIMITS
            return MEMBER_LIMITS

        monkeypatch.setattr(chat_pc_drive, "_resolve_chat_owner", owner)
        monkeypatch.setattr(member_grade_access, "verified_pc_tool_limits", member_limits)
        monkeypatch.setitem(self.app.state._state, "pc_delegation_store", _NoRules())
        for name, module in list(sys.modules.items()):
            if name.startswith("app.") and hasattr(module, "current_user_id"):
                monkeypatch.setattr(module, "current_user_id", lambda _request: OWNER)
                if hasattr(module, "auth_ready"):
                    monkeypatch.setattr(module, "auth_ready", lambda _request: True)
        self.served_at(BASE)

    def served_at(self, origin):
        """회원이 여는 주소. 승인 주소와 바꾸는 요청의 출처 확인이 이것을 쓴다."""
        self.origin = origin
        self.app.state.settings = replace(self.app.state.settings, public_base_url=origin, local_dev=True)

    async def connect(self, name=AI):
        """회원이 외부 AI에 준 토큰."""
        issued = await self.gateway.issue_token(user_id=loopback.OWNER, device_id=DESK, name=name)
        self.app.state.orchestration_bridge = self.chat.state.orchestration_bridge
        return issued["token"]

    async def call(self, token, tool, arguments):
        """외부 AI가 보내는 것과 같은 요청 하나."""
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url=BASE, timeout=60) as client:
            reply = await client.post("/api/mcp", headers={
                "Authorization": "Bearer " + token, "Accept": "application/json, text/event-stream",
                "MCP-Protocol-Version": "2025-11-25"},
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": arguments}})
        assert reply.status_code == 200, reply.text
        return reply.json()["result"]["structuredContent"]

    async def member(self, method, path, **more):
        """회원의 화면이 보내는 요청 하나."""
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url=self.origin, timeout=60) as client:
            return await client.request(method, path, headers={"Origin": self.origin, "Accept": "application/json"}, **more)

    async def answer(self, approval_id, decision="approve"):
        shown = (await self.member("GET", "/api/account/mcp/approvals/" + approval_id)).json()["approval"]
        return await self.member("POST", "/api/account/mcp/approvals/" + approval_id, json={
            "decision": decision, "request_digest": shown["request_digest"]})

    def on_disk(self):
        return {path.name: path.read_text(encoding="utf-8-sig") for path in self.disk.iterdir() if path.is_file()}

    async def finished(self, token, tool, result):
        """접수된 일을 외부 AI처럼 작업 번호로 끝까지 읽는다."""
        for _ in range(60):
            if result["status"] not in ("queued", "running"):
                return result
            await asyncio.sleep(0.05)
            result = await self.call(token, tool, {"job_id": result["job_id"]})
        raise AssertionError(result)

    async def _pc(self):
        while True:
            row = self.db.execute(
                "SELECT * FROM oracle_mesh_dispatch WHERE state='pending' AND nonce_sha256 IS NULL").fetchone()
            if row is not None:
                self.saved.append(row["command_text"])
                nonce = "nonce-" + row["dispatch_id"]
                assert await self.store.claim_oracle_mesh_dispatch(
                    dispatch_id=row["dispatch_id"], nonce_sha256=hashlib.sha256(nonce.encode()).hexdigest())
                output, code = await asyncio.to_thread(_run if SHELL else _stand_in, row["command_text"], self.disk)
                raw = output.encode()
                sent = await result_routes.oracle_mesh_read_result(stores.Request({
                    "dispatch_id": row["dispatch_id"], "nonce": nonce, "node_ref": row["node_ref"],
                    "termination": "exited", "exit_code": code, "content_utf8": output,
                    "content_sha256": hashlib.sha256(raw).hexdigest(), "content_bytes": len(raw)},
                    self.chat.state, secret=stores.SECRET))
                assert sent.status_code == 200, sent.body
            await asyncio.sleep(0.01)


class _NoRules:
    """미리 맡긴 일이 없는 회원."""

    async def load(self, _owner):
        return {"version": 1, "rules": []}


def _stand_in(command, disk):
    """PC의 셸이 없는 곳에서 이어쓰기 하나를 같은 답으로 대신한다."""
    found = (re.search(r"\$%s = [^;]*?FromBase64String\('([^']*)'\)" % name, command) for name in ("target", "payload"))
    target, added = (base64.b64decode(one[1]) for one in found)
    target = target.decode()
    path = disk / Path(target).name
    if ("throw 'padiem target exists'" in command.split("$verification")[0] and path.is_file()):
        account = {"ok": False, "op": "write", "reason": "target_exists", "target": target,
                   "backup": None, "bytes": 0,
                   "verification": {"version": 1, "status": "observed"}}
        return "PADIEM_PC_ACCOUNT=" + base64.b64encode(json.dumps(account).encode()).decode(), 0
    path.write_bytes((path.read_bytes() if path.exists() else b"") + added)
    raw = path.read_bytes()
    account = {"ok": True, "op": "write", "reason": "", "target": target, "backup": None, "bytes": len(raw), "verification": {
        "version": 1, "status": "observed", "source_exists": True, "target_exists": True, "target_is_file": True,
        "target_bytes": len(raw), "target_sha256": hashlib.sha256(raw).hexdigest(), "backup_exists": None, "backup_is_file": None,
        "append_bytes": len(added), "append_sha256": hashlib.sha256(added).hexdigest()}}
    return "PADIEM_PC_ACCOUNT=" + base64.b64encode(json.dumps(account).encode()).decode(), 0


def _run(command, disk):
    folder = disk.parent
    # 바꾸기 전 내용은 드라이브 맨 위에 백업된다. 시험은 자기 폴더 밖에 아무것도 만들지 않는다.
    command, moved = re.subn(r"\$backupDir = '[^']*'", lambda _found: "$backupDir = '%s'" % (folder / "backup"), command)
    assert moved, "the command names its backup folder"
    script = folder / "command.ps1"
    script.write_text("[Console]::OutputEncoding = New-Object Text.UTF8Encoding $false\n" + command + "\n", encoding="utf-8-sig")
    done = subprocess.run([SHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script)],
                          capture_output=True, timeout=60)
    return done.stdout.decode("utf-8", "replace").strip(), done.returncode


__all__ = ["AI", "BASE", "ExternalAi", "FOLDER", "OWNER", "PC", "SHELL"]
