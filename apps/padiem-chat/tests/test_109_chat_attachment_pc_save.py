"""#109 — chat attachment save to PC: chunked transfer, hash check, refusals."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import mcp_pc_attachment as attachment_tool
from app.local_r2 import ThreadedLocalDiskR2
from app.oracle_mesh_pc_attachment import (
    ATTACHMENT_CHUNK_BYTES,
    attachment_chunks_at,
    attachment_chunk_command,
    attachment_commit_command,
    attachment_temp_path,
)
from app.oracle_mesh_pc_write import PC_WRITE_ACCOUNT_PREFIX
from app.tus_chat_attachment import ChatAttachmentStore

PDF = b"%PDF-1.4\n% synthetic pdf\n"
PNG = b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 548
TEXT = "대화 첨부 텍스트\n둘째 줄\n".encode("utf-8")
HAS_POWERSHELL = os.name == "nt" and bool(shutil.which("powershell"))


def _store_and_request():
    bucket = ThreadedLocalDiskR2(tempfile.mkdtemp(prefix="attachment-save-r2-"))
    store = ChatAttachmentStore(bucket)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        chat_attachment_store=store,
    )))
    return store, bucket, request


async def _save_attachment(store, user_id: str, name: str, media_type: str, body: bytes) -> str:
    path = Path(tempfile.mkdtemp(prefix="attachment-save-src-")) / "body"
    path.write_bytes(body)
    saved = await store.save(user_id=user_id, name=name, media_type=media_type, source_path=path)
    return saved["attachment_id"]


async def _seed_image(bucket, user_id: str, name: str, media_type: str, body: bytes) -> str:
    attachment_id = "file_" + "0123456789abcdef0123456789abcdef"
    base = f"chat-attachments/{user_id}/{attachment_id}"
    await bucket.put(base + "/body", body)
    meta = {
        "attachment_id": attachment_id,
        "user_id": user_id,
        "name": name,
        "media_type": media_type,
        "size_bytes": len(body),
        "sha256": hashlib.sha256(body).hexdigest(),
        "conversation_id": None,
    }
    await bucket.put(base + "/meta.json", json.dumps(meta).encode("utf-8"))
    return attachment_id


def _account(stdout: bytes) -> dict:
    lines = [
        line for line in stdout.decode("utf-8", "replace").splitlines()
        if line.startswith(PC_WRITE_ACCOUNT_PREFIX)
    ]
    assert lines, stdout.decode("utf-8", "replace")
    return json.loads(base64.b64decode(lines[-1][len(PC_WRITE_ACCOUNT_PREFIX):]).decode("utf-8"))


def _run_command(command: str) -> dict:
    script = Path(tempfile.mkdtemp(prefix="attachment-save-ps1-")) / "step.ps1"
    script.write_text(command, encoding="utf-8-sig")
    done = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
         "-File", str(script)],
        capture_output=True, timeout=90,
    )
    assert done.returncode == 0, done.stderr.decode("utf-8", "replace")
    return _account(done.stdout)


def _run_transfer(root: Path, target: Path, data: bytes, *, expected_sha: str | None = None,
                  relative: str | None = None) -> tuple[dict, str]:
    backup = root / ".padiem-backup"
    backup.mkdir(exist_ok=True)
    token = "0123456789abcdef"
    for offset, chunk in attachment_chunks_at(data):
        account = _run_command(attachment_chunk_command(
            root=str(root), target=str(target), backup_dir=str(backup), token=token,
            offset=offset, chunk_b64=base64.b64encode(chunk).decode("ascii"),
        ))
        assert account["ok"] is True, account
    final = _run_command(attachment_commit_command(
        root=str(root), target=str(target), backup_dir=str(backup),
        relative=relative or target.name, token=token,
        expected_bytes=len(data),
        expected_sha256=expected_sha or hashlib.sha256(data).hexdigest(),
    ))
    return final, token


@pytest.mark.skipif(not HAS_POWERSHELL, reason="real PowerShell roundtrip needs Windows PowerShell")
@pytest.mark.parametrize("name,data", [
    ("notes.txt", TEXT), ("report.pdf", PDF), ("capture.png", PNG),
], ids=["text", "pdf", "png"])
def test_text_pdf_and_png_roundtrip_with_sha256_and_backup(tmp_path, name, data):
    root = tmp_path / "granted"
    root.mkdir()
    target = root / name
    target.write_bytes(b"old bytes to keep")
    final, token = _run_transfer(root, target, data, relative=name)
    assert final["ok"] is True, final
    assert target.read_bytes() == data
    assert final["verification"]["status"] == "observed"
    assert final["verification"]["target_bytes"] == len(data)
    assert final["verification"]["target_sha256"] == hashlib.sha256(data).hexdigest()
    backups = list((root / ".padiem-backup").glob("*-" + name))
    assert len(backups) == 1 and backups[0].read_bytes() == b"old bytes to keep"
    assert not Path(attachment_temp_path(str(target), token)).exists()


@pytest.mark.skipif(not HAS_POWERSHELL, reason="real PowerShell roundtrip needs Windows PowerShell")
def test_hash_mismatch_leaves_target_unchanged_and_deletes_temp(tmp_path):
    root = tmp_path / "granted"
    root.mkdir()
    target = root / "report.pdf"
    target.write_bytes(b"original target")
    data = b"%PDF-1.4\n% synthetic bytes with a wrong expected digest\n"
    final, token = _run_transfer(root, target, data, expected_sha="0" * 64)
    assert final["ok"] is False
    assert final["reason"] == "attachment_verify_failed"
    assert target.read_bytes() == b"original target"
    assert not Path(attachment_temp_path(str(target), token)).exists()
    assert list((root / ".padiem-backup").iterdir()) == []


def test_chunking_uses_64kib_raw_pieces_and_one_final_command():
    data = b"x" * (ATTACHMENT_CHUNK_BYTES + 17)
    pieces = attachment_chunks_at(data)
    assert [offset for offset, _ in pieces] == [0, ATTACHMENT_CHUNK_BYTES]
    assert [len(chunk) for _, chunk in pieces] == [ATTACHMENT_CHUNK_BYTES, 17]


def test_large_chunk_command_fits_the_pr10121_dispatch_file_delivery():
    from kagent.local_agent_meshcentral_command_port import _file_dispatch_console_script
    root = r"C:\Users\owner\Documents"
    target = root + "\\" + "a" * 64 + ".pdf"
    command = attachment_chunk_command(
        root=root, target=target, backup_dir=r"C:\.padiem-backup\2026-12-19",
        token="0123456789abcdef", offset=0,
        chunk_b64=base64.b64encode(b"z" * ATTACHMENT_CHUNK_BYTES).decode("ascii"),
    )
    wrapped = _file_dispatch_console_script(command, "dsp_" + "a" * 32, None)
    lines = wrapped.splitlines()
    assert lines and max(len(line.encode("utf-8")) for line in lines) <= 65_535
    assert len(wrapped.encode("utf-8")) + 1 <= 131_072
    assert any(line.startswith("$__s+='") for line in lines)


async def test_owner_loads_text_pdf_and_png_but_foreign_attachment_is_refused():
    store, bucket, request = _store_and_request()
    text_id = await _save_attachment(store, "user_a", "notes.txt", "text/plain", TEXT)
    pdf_id = await _save_attachment(store, "user_a", "report.pdf", "application/pdf", PDF)
    png_id = await _seed_image(bucket, "user_a", "capture.png", "image/png", PNG)
    for attachment_id, expected in ((text_id, TEXT), (pdf_id, PDF), (png_id, PNG)):
        loaded, failure = await attachment_tool._load_attachment(request, "user_a", attachment_id)
        assert failure is None, failure
        assert loaded["body"] == expected
    for foreign_id in (text_id, pdf_id, png_id, "file_" + "0" * 32):
        loaded, failure = await attachment_tool._load_attachment(request, "user_b", foreign_id)
        assert loaded is None
        assert failure["code"] == "attachment_not_found"


async def test_attachment_over_existing_max_upload_bytes_is_refused(monkeypatch):
    store, _bucket, request = _store_and_request()
    attachment_id = await _save_attachment(store, "user_a", "big.txt", "text/plain", b"0123456789")
    monkeypatch.setenv("PADIEM_TUS_MAX_UPLOAD_BYTES", "9")
    loaded, failure = await attachment_tool._load_attachment(request, "user_a", attachment_id)
    assert loaded is None
    assert failure["code"] == "attachment_too_large"


async def test_magic_mismatch_refuses_png_that_is_not_png():
    _store, bucket, request = _store_and_request()
    png_id = await _seed_image(bucket, "user_a", "fake.png", "image/png", b"not a png")
    loaded, failure = await attachment_tool._load_attachment(request, "user_a", png_id)
    assert loaded is None
    assert failure["code"] == "attachment_invalid"


async def test_tool_queues_chunk_and_commit_and_returns_job_id(monkeypatch):
    """The public helper queues the chunk and commit dispatches in order."""
    store, _bucket, request = _store_and_request()
    attachment_id = await _save_attachment(store, "user_a", "notes.txt", "text/plain", TEXT)
    calls = []
    monkeypatch.setattr(attachment_tool, "_write_confirmation_required", lambda *a, **k: _false())
    monkeypatch.setattr(attachment_tool, "_resolve_target", _fake_target)
    monkeypatch.setattr(attachment_tool, "_stage_run", _fake_stage_run)
    monkeypatch.setattr(attachment_tool, "dispatch_oracle_mesh_command_intent", _capture_dispatch(calls))
    result = await attachment_tool.execute_pc_write_attachment(
        request, uid="user_a", device_id="dev_fixture", token_id="token_fixture",
        session=SimpleNamespace(), subject_id="subject_fixture", workspace_id="ws_fixture",
        arguments={"path": "notes.txt", "chat_attachment_id": attachment_id},
        approval_id=None, new_run_id=lambda: "run_fixture", append_notice=None,
    )
    assert result["status"] == "queued"
    assert result["job_id"] == "dsp_" + f"{2:032x}"
    assert len(calls) == 2
    assert "Get-FileHash" not in calls[0]["command"]
    assert "attachment_chunk" in calls[0]["command"]
    assert "attachment_verify_failed" in calls[1]["command"]
    assert "Get-FileHash" in calls[1]["command"]
    assert calls[1]["job_operation"] == {
        "op": "write", "mode": "attachment", "attachment_id": attachment_id,
        "expected_bytes": len(TEXT), "expected_sha256": hashlib.sha256(TEXT).hexdigest(),
        "path": "notes.txt",
    }


async def _false():
    return False


async def _fake_target(request, **kwargs):
    return {
        "root": r"C:\granted", "relative": kwargs["path"],
        "target_path": r"C:\granted" + "\\" + kwargs["path"], "target": {"node_ref": "node_fixture"},
    }, None


async def _fake_stage_run(request, *, uid, workspace_id, token_id, new_run_id):
    return "run_fixture", "conv_fixture", None


def _capture_dispatch(calls):
    async def _dispatch(request, **kwargs):
        calls.append(kwargs)
        payload = {"ok": True, "dispatch": {
            "dispatch_id": "dsp_" + f"{len(calls):032x}",
            "expires_at": "2026-12-19T00:00:00.000Z",
            "device_id": kwargs["wire"]["device_id"],
        }}
        return SimpleNamespace(status_code=200, body=json.dumps(payload).encode("utf-8"))
    return _dispatch


async def test_foreign_attachment_denies_the_tool_before_any_dispatch(monkeypatch):
    store, _bucket, request = _store_and_request()
    attachment_id = await _save_attachment(store, "user_a", "notes.txt", "text/plain", TEXT)
    calls = []
    monkeypatch.setattr(attachment_tool, "_write_confirmation_required", lambda *a, **k: _false())
    monkeypatch.setattr(attachment_tool, "_resolve_target", _fake_target)
    monkeypatch.setattr(attachment_tool, "dispatch_oracle_mesh_command_intent", _capture_dispatch(calls))
    result = await attachment_tool.execute_pc_write_attachment(
        request, uid="user_b", device_id="dev_fixture", token_id="token_fixture",
        session=SimpleNamespace(), subject_id="subject_fixture", workspace_id="ws_fixture",
        arguments={"path": "notes.txt", "chat_attachment_id": attachment_id},
        approval_id=None, new_run_id=lambda: "run_fixture", append_notice=None,
    )
    assert result["status"] == "failed" and result["code"] == "attachment_not_found"
    assert calls == []


async def test_member_needs_approval_while_admin_runs_immediately(monkeypatch):
    store, _bucket, request = _store_and_request()
    attachment_id = await _save_attachment(store, "user_a", "notes.txt", "text/plain", TEXT)
    calls = []
    monkeypatch.setattr(attachment_tool, "_resolve_target", _fake_target)
    monkeypatch.setattr(attachment_tool, "_stage_run", _fake_stage_run)
    monkeypatch.setattr(attachment_tool, "dispatch_oracle_mesh_command_intent", _capture_dispatch(calls))
    monkeypatch.setattr(attachment_tool, "_write_confirmation_required", lambda *a, **k: _true())
    blocked = await attachment_tool.execute_pc_write_attachment(
        request, uid="user_a", device_id="dev_fixture", token_id="token_fixture",
        session=SimpleNamespace(), subject_id="subject_fixture", workspace_id="ws_fixture",
        arguments={"path": "notes.txt", "chat_attachment_id": attachment_id},
        approval_id=None, new_run_id=lambda: "run_fixture", append_notice=None,
    )
    assert blocked["status"] == "confirmation_required" and calls == []
    monkeypatch.setattr(attachment_tool, "_write_confirmation_required", lambda *a, **k: _false())
    allowed = await attachment_tool.execute_pc_write_attachment(
        request, uid="user_a", device_id="dev_fixture", token_id="token_fixture",
        session=SimpleNamespace(), subject_id="subject_fixture", workspace_id="ws_fixture",
        arguments={"path": "notes.txt", "chat_attachment_id": attachment_id},
        approval_id=None, new_run_id=lambda: "run_fixture", append_notice=None,
    )
    assert allowed["status"] == "queued" and len(calls) == 2


async def _true():
    return True


def _account_line(account: dict) -> str:
    raw = json.dumps(account, separators=(",", ":")).encode("utf-8")
    return PC_WRITE_ACCOUNT_PREFIX + base64.b64encode(raw).decode("ascii")


async def test_resume_compares_pc_account_digest_and_length_with_expected(monkeypatch):
    expected_sha = hashlib.sha256(TEXT).hexdigest()
    row = {
        "dispatch_id": "dsp_" + "a" * 32, "user_id": "user_a", "device_id": "dev_fixture",
        "kind": "command", "state": "done", "run_id": "run_fixture",
        "job_operation": {"op": "write", "mode": "attachment", "expected_bytes": len(TEXT),
                          "expected_sha256": expected_sha},
    }

    class Store:
        async def get_pc_output_dispatch_for_owner(self, *, user_id, dispatch_id):
            return dict(row)

    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(history_store=Store())))

    async def output(request, *, uid, private_row):
        return _account_line({
            "ok": True, "op": "write", "reason": None, "backup": None,
            "verification": {"status": "observed", "target_sha256": expected_sha,
                             "target_bytes": len(TEXT)},
        }), {"run_id": "run_fixture"}

    monkeypatch.setattr(attachment_tool, "_dispatch_output", output)
    result = await attachment_tool._resume_attachment_job(
        request, uid="user_a", device_id="dev_fixture", token_id="token_fixture",
        job_id=row["dispatch_id"], append_notice=None,
    )
    assert result["status"] == "completed"
    assert result["output"]["sha256"] == expected_sha
    assert result["output"]["bytes"] == len(TEXT)

    async def wrong_digest(request, *, uid, private_row):
        return _account_line({
            "ok": True, "op": "write", "reason": None, "backup": None,
            "verification": {"status": "observed", "target_sha256": "0" * 64,
                             "target_bytes": len(TEXT)},
        }), {"run_id": "run_fixture"}

    monkeypatch.setattr(attachment_tool, "_dispatch_output", wrong_digest)
    refused = await attachment_tool._resume_attachment_job(
        request, uid="user_a", device_id="dev_fixture", token_id="token_fixture",
        job_id=row["dispatch_id"], append_notice=None,
    )
    assert refused["status"] == "failed"
    assert refused["code"] == "attachment_verification_failed"


def test_mcp_execution_routes_write_attachment_without_engine_call(monkeypatch):
    import asyncio
    from app import mcp_gateway_execution as execution
    from _support.mcp_gateway_execution import PRINCIPAL, harness

    request, transport, _history, _calls = harness(monkeypatch)
    dispatch_calls = []

    async def loaded(request, uid, attachment_id):
        return {"meta": {}, "body": TEXT, "size": len(TEXT),
                "sha256": hashlib.sha256(TEXT).hexdigest(),
                "media_type": "text/plain", "name": "notes.txt"}, None

    monkeypatch.setattr(attachment_tool, "_write_confirmation_required", lambda *a, **k: _false())
    monkeypatch.setattr(attachment_tool, "_load_attachment", loaded)
    monkeypatch.setattr(attachment_tool, "_resolve_target", _fake_target)
    monkeypatch.setattr(
        attachment_tool, "dispatch_oracle_mesh_command_intent", _capture_dispatch(dispatch_calls),
    )
    result = asyncio.run(execution.execute_mcp_pc_tool(
        request, PRINCIPAL, "pc_write_attachment",
        {"path": "notes.txt", "chat_attachment_id": "file_" + "1" * 32},
    ))
    assert result["status"] == "queued", result
    assert result["job_id"] == "dsp_" + f"{2:032x}"
    assert len(dispatch_calls) == 2
    assert transport.calls == []


def test_template_arguments_are_closed_and_job_continuation_is_alone():
    from app.mcp_gateway_execution import _TOOLS
    from app.mcp_gateway_transport import _static_tool_definitions, validate_tool_arguments

    assert _TOOLS["pc_write_attachment"][2] == {"path", "chat_attachment_id", "job_id"}
    tools = {tool["name"]: tool for tool in _static_tool_definitions()}
    tool = tools["pc_write_attachment"]
    assert set(tool["inputSchema"]["properties"]) == {
        "path", "chat_attachment_id", "job_id", "device",
    }
    assert tool["annotations"]["destructiveHint"] is True
    assert validate_tool_arguments(
        "pc_write_attachment", {"path": "notes.txt", "chat_attachment_id": "file_" + "1" * 32},
    )
    assert validate_tool_arguments("pc_write_attachment", {"job_id": "dsp_" + "1" * 32})
    assert not validate_tool_arguments(
        "pc_write_attachment",
        {"path": "notes.txt", "chat_attachment_id": "file_" + "1" * 32, "job_id": "dsp_" + "1" * 32},
    )
    assert not validate_tool_arguments("pc_write_attachment", {"path": "notes.txt"})
