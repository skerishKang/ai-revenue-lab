"""Saving an attachment into a folder that is not there yet, with the PC's own commands run for real."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

from app import mcp_pc_attachment as transfer
from app import oracle_mesh_read_return_routes as routes

from _support.multi_tool_result_storage import NODE, _dispatch_arguments
from _support.pc_attachment_save import PcSave, _ResultRequest, attached

HAS_POWERSHELL = os.name == "nt" and bool(shutil.which("powershell"))
BODY = b"PK\x03\x04" + bytes(range(256)) * 300


class RealCommandPc(PcSave):
    """The PC runs each command the server built and reports exactly what it printed."""

    def __init__(self, monkeypatch, root):
        super().__init__(monkeypatch, confirm_writes=True)
        self.root, self.commands, self.accounts = root, [], []

        async def folders(request, *, selected_device_id, **_kwargs):
            return {"authorized": True, "roots": [{"label": "작업", "path": str(root)}],
                    "target": {"node_ref": NODE, "device_id": selected_device_id}}, None

        monkeypatch.setattr(routes, "_engine_pc_files_target", folders)
        monkeypatch.setattr(transfer, "_dispatch", self._run)

    async def _run(self, request, *, command, run_id, device_id, trusted_owner, target,
                   call_ref, job_operation=None):
        suffix = str(len(self.commands) + 1)
        self.commands.append(call_ref.rsplit(":", 1)[-1])
        arguments = _dispatch_arguments(call_ref, suffix=suffix, command="Write-Output part")
        arguments.update(run_id=run_id)
        row = await self.store.create_oracle_mesh_dispatch(**arguments, job_operation=job_operation)
        nonce = "nonce-" + suffix
        assert await self.store.claim_oracle_mesh_dispatch(
            dispatch_id=row["dispatch_id"],
            nonce_sha256=hashlib.sha256(nonce.encode()).hexdigest()) is True
        script = Path(tempfile.mkdtemp(prefix="attach-folder-")) / "step.ps1"
        script.write_text(command, encoding="utf-8-sig")
        done = await asyncio.to_thread(
            subprocess.run, ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy",
                             "Bypass", "-File", str(script)], capture_output=True, timeout=90)
        text = done.stdout.decode("utf-8", "replace")
        self.accounts += [json.loads(base64.b64decode(line.split("=", 1)[1]))
                          for line in text.splitlines() if line.startswith("PADIEM_PC_ACCOUNT=")]
        self.outputs[row["dispatch_id"]] = text
        raw = text.encode("utf-8")
        await routes.oracle_mesh_read_result(_ResultRequest({
            "dispatch_id": row["dispatch_id"], "nonce": nonce, "node_ref": NODE,
            "termination": "no_exit_code", "exit_code": None, "content_utf8": text,
            "content_sha256": hashlib.sha256(raw).hexdigest(), "content_bytes": len(raw),
        }, self.request.app.state))
        return {"dispatch_id": row["dispatch_id"], "device_id": device_id, "expires_at": None}, None


def _save(pc, folder):
    async def turn():
        asked = await pc.ask(f"붙인 파일을 내 PC {folder}에 저장해 줘", attached("attachment.docx", BODY))
        assert asked["turn_status"] == "needs_confirmation", asked
        assert pc.commands == []
        return await pc.reply()

    return asyncio.run(turn())


@pytest.mark.skipif(not HAS_POWERSHELL, reason="real PowerShell roundtrip needs Windows PowerShell")
@pytest.mark.parametrize("depth", [("saved-attachments",), ("받은것", "2027")], ids=["one", "two"])
def test_one_yes_makes_the_missing_folder_and_saves_the_same_bytes(monkeypatch, tmp_path, depth):
    folder = tmp_path.joinpath(*depth)
    pc = RealCommandPc(monkeypatch, tmp_path)
    done = _save(pc, folder)
    assert done["turn_status"] == "complete", (done, pc.accounts)
    saved = folder / "attachment.docx"
    assert hashlib.sha256(saved.read_bytes()).hexdigest() == hashlib.sha256(BODY).hexdigest()
    assert pc.commands[0] == "folder" and pc.commands[-1] == "commit", pc.commands
    assert [path.name for path in folder.iterdir()] == ["attachment.docx"]


@pytest.mark.skipif(not HAS_POWERSHELL, reason="real PowerShell roundtrip needs Windows PowerShell")
def test_same_name_in_the_folder_is_left_as_it_was(monkeypatch, tmp_path):
    folder = tmp_path / "saved-attachments"
    folder.mkdir()
    (folder / "attachment.docx").write_bytes(b"old bytes")
    pc = RealCommandPc(monkeypatch, tmp_path)
    done = _save(pc, folder)
    assert done["turn_status"] == "needs_confirmation", (done, pc.accounts)
    assert "덮어쓰지 않았어요" in done["answer"]
    assert (folder / "attachment.docx").read_bytes() == b"old bytes"


@pytest.mark.parametrize("folder,parts", [
    ("D:\문서\saved-attachments", ["folder", "0", "commit"]),
    ("D:\문서\\", ["0", "commit"]),
], ids=["below-the-folder", "the-folder-itself"])
def test_the_folder_step_is_sent_first_and_only_below_the_allowed_folder(monkeypatch, folder, parts):
    pc = PcSave(monkeypatch, confirm_writes=True)
    sent = []
    original = pc._dispatch

    async def dispatch(request, *, call_ref, **kwargs):
        sent.append(call_ref.rsplit(":", 1)[-1])
        return await original(request, call_ref=call_ref, **kwargs)

    monkeypatch.setattr(transfer, "_dispatch", dispatch)

    async def turn():
        await pc.ask(f"이 파일을 내 PC {folder}에 저장해 줘", attached("보고서.txt"))
        return await pc.reply()

    done = asyncio.run(turn())
    assert done["turn_status"] == "complete", done
    assert sent == parts
