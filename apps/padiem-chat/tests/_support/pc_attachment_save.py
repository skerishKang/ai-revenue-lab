"""공용 시험 준비 — 첨부 저장: 실제 기록 저장소와 실제 결과 경로, PC만 대역.

첨부·연결된 PC·등록 폴더는 대역이고, 대기 행·확인·디스패치·결과 저장은
실제 저장소(SQLite 위의 D1 대역)와 실제 결과 경로를 그대로 쓴다.
"""
from __future__ import annotations

import base64
import hashlib
import json
from types import SimpleNamespace

from app import chat_attachment_pc_confirm as confirm
from app import chat_attachment_pc_save as save
from app import mcp_pc_attachment as transfer
from app import oracle_mesh_read_return_routes as routes

from _support.multi_tool_result_storage import (
    ACCOUNT, CONVERSATION, NODE, OWNER, SECRET, _database, _dispatch_arguments, _messages, _store,
)

FIRST_PC = "device-1"
OTHER_PC = "device-2"
ROOTS = [
    {"label": "문서", "path": "D:/문서"},
    {"label": "바탕화면", "path": "C:/Users/owner/Desktop"},
]


def attached(name: str, body: bytes = b"hello", *, numbered: bool = True):
    file_id = "file_" + hashlib.md5((name + str(len(body))).encode()).hexdigest() if numbered else None
    return SimpleNamespace(name=name, body=body, file_id=file_id)


class _ResultRequest:
    def __init__(self, data, state):
        self.app = SimpleNamespace(state=state)
        self._raw = json.dumps(data).encode("utf-8")
        self.headers = {
            "content-type": "application/json", "content-length": str(len(self._raw)),
            routes.ORACLE_MESH_CHANNEL_HEADER: SECRET,
        }

    async def body(self):
        return self._raw


class PcSave:
    """One owner with two PCs. ``answers`` says which file names the PC finishes at once."""

    def __init__(self, monkeypatch, *, confirm_writes: bool, answers=lambda name: True,
                 inline: bool = False):
        self.connection = _database()
        self.store = _store(self.connection)
        self.selected = FIRST_PC
        self.online = {FIRST_PC, OTHER_PC}
        self.answers = answers
        self.files: dict[str, SimpleNamespace] = {}
        self.outputs: dict[str, str] = {}
        self.sent: list[dict] = []
        self.late: list[dict] = []
        self.request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
            history_store=self.store, control_plane_identity_authority=None,
            oracle_mesh_return_source=routes.build_oracle_mesh_return_source(
                [{"account_ref": ACCOUNT, "device_id": FIRST_PC, "node_ref": NODE,
                  "root_ref": "meshcentral_private_trial",
                  "path_relative": "meshcentral-padiem-trial.txt",
                  "file_path": "C:/meshcentral-padiem-trial.txt", "command_exec": True}],
                SECRET, routes.EXECUTION_MODE_MESH,
            ),
        )))

        async def owner(request, uid):
            return SimpleNamespace(session_id="sess"), "sub_1", "ws_" + "e" * 12

        async def chosen_pc(request, **_kwargs):
            return {"subject_id": "sub_1", "workspace_id": "ws_" + "e" * 12,
                    "pc_tools": {"device_id": self.selected, "allowed_scopes": ["files_write"]}}

        async def work_context(request, **kwargs):
            return SimpleNamespace(execution_device_id=kwargs.get("execution_device_id"))

        async def readiness(request, session, *, device_id, **_kwargs):
            return (True, "ready") if device_id in self.online else (False, "device_offline")

        async def folders(request, *, selected_device_id, **_kwargs):
            return {"authorized": True, "roots": [dict(root) for root in ROOTS],
                    "target": {"node_ref": NODE, "device_id": selected_device_id}}, None

        async def load(request, uid, attachment):
            number = (attachment.get("attachment_id") if isinstance(attachment, dict)
                      else attachment.file_id)
            if isinstance(attachment, dict):
                attachment = self.files.get(number)
            if attachment is None:
                return None
            return {"name": attachment.name, "media_type": "text/plain", "body": attachment.body,
                    "size": len(attachment.body), "attachment_id": number,
                    "sha256": hashlib.sha256(attachment.body).hexdigest()}

        async def must_confirm(request, uid):
            return confirm_writes

        async def output(request, *, uid, private_row):
            return self.outputs.get(private_row["dispatch_id"]), {}

        monkeypatch.setattr(save, "_resolve_chat_owner", owner)
        monkeypatch.setattr(save, "resolve_chat_pc_stream_context", chosen_pc)
        if not inline:
            monkeypatch.setattr(save, "_load_save_attachment", load)
        monkeypatch.setattr(save, "_default_wait_seconds", lambda request: 0.3)
        monkeypatch.setattr(save, "RESULT_POLL_SECONDS", 0.01)
        monkeypatch.setattr(confirm, "resolve_pc_work_context", work_context)
        monkeypatch.setattr(confirm, "pc_execution_readiness", readiness)
        monkeypatch.setattr(routes, "_engine_pc_files_target", folders)
        monkeypatch.setattr(transfer, "_write_confirmation_required", must_confirm)
        monkeypatch.setattr(transfer, "_dispatch", self._dispatch)
        monkeypatch.setattr(transfer, "_dispatch_output", output)

    async def _dispatch(self, request, *, command, run_id, device_id, trusted_owner, target,
                        call_ref, job_operation=None):
        suffix = str(len(self.outputs) + len(self.late) + len(self.sent) + 1)
        arguments = _dispatch_arguments(call_ref, suffix=suffix, command="Write-Output part")
        arguments.update(run_id=run_id)
        row = await self.store.create_oracle_mesh_dispatch(**arguments, job_operation=job_operation)
        nonce = "nonce-" + suffix
        assert await self.store.claim_oracle_mesh_dispatch(
            dispatch_id=row["dispatch_id"],
            nonce_sha256=hashlib.sha256(nonce.encode()).hexdigest()) is True
        part = {"dispatch_id": row["dispatch_id"], "nonce": nonce, "run_id": run_id,
                "device_id": device_id, "operation": job_operation}
        if job_operation is None:
            await self.report(part)
        else:
            self.sent.append(part)
            if self.answers(job_operation["path"]):
                await self.report(part)
            else:
                self.late.append(part)
        return {"dispatch_id": row["dispatch_id"], "device_id": device_id, "expires_at": None}, None

    async def report(self, part, *, ok: bool = True, reason: str | None = None) -> int:
        """The PC's own signed result for one command, through the real route."""
        operation = part["operation"] or {}
        account = {"ok": ok, "op": "write", "verification": {
            "status": "observed", "target_sha256": operation.get("expected_sha256"),
            "target_bytes": operation.get("expected_bytes")} if ok else {"status": "unavailable"}}
        if reason:
            account["reason"] = reason
        text = "PADIEM_PC_ACCOUNT=" + base64.b64encode(
            json.dumps(account).encode()).decode() + "\n"
        self.outputs[part["dispatch_id"]] = text
        raw = text.encode("utf-8")
        response = await routes.oracle_mesh_read_result(_ResultRequest({
            "dispatch_id": part["dispatch_id"], "nonce": part["nonce"], "node_ref": NODE,
            "termination": "no_exit_code", "exit_code": None, "content_utf8": text,
            "content_sha256": hashlib.sha256(raw).hexdigest(), "content_bytes": len(raw),
        }, self.request.app.state))
        return response.status_code

    async def ask(self, text, *files, raw=None):
        """One attachment turn, exactly as the Chat route hands it over."""
        from app.chat_attachment_links import record_attachment

        # Numbered fixture files represent completed uploads, including their ledger rows.
        self.files.update({item.file_id: item for item in files if item.file_id})
        for item in files:
            if item.file_id:
                await record_attachment(self.store.db, attachment_id=item.file_id, user_id=OWNER,
                                        size_bytes=len(item.body))
        response = await save.maybe_pc_save_response(
            self.request, store=self.store, uid=OWNER, raw=raw or {}, user_text=text,
            attachments=list(files), conversation_id=CONVERSATION, history_use=None)
        return json.loads(response.body)

    async def reply(self, text="네"):
        response = await confirm.pending_attachment_response(
            self.request, uid=OWNER, user_text=text, conversation_id=CONVERSATION)
        return None if response is None else json.loads(response.body)

    def saved_paths(self):
        return [part["operation"]["path"] for part in self.sent]

    def waiting_cards(self):
        return [dict(row) for row in self.connection.execute(
            "SELECT run_id, status, result_summary FROM claw_run_history "
            "WHERE action='pc_command' AND status='waiting_approval'")]

    def run_status(self, run_id):
        return self.connection.execute(
            "SELECT status FROM claw_run_history WHERE run_id=?", (run_id,)).fetchone()[0]

    def shown(self):
        return _messages(self.connection)


__all__ = ["CONVERSATION", "FIRST_PC", "OTHER_PC", "OWNER", "PcSave", "attached"]
