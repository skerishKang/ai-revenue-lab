"""Verified admin writes may create missing subfolders in the existing grant."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

from app import member_grade_access, oracle_mesh_engine_files
from app.oracle_mesh_pc_write import PC_WRITE_ACCOUNT_PREFIX, _pc_write_command


WINDOWS = pytest.mark.skipif(sys.platform != "win32", reason="runs Windows PowerShell")
CONTENT = "first line\n\ud55c\uae00\n"


def _dispatch(monkeypatch, *, admin, root, path, append=False):
    monkeypatch.setattr(member_grade_access, "_PC_TOOL_LIMITS_CACHE", {})
    captured = {}

    async def resolve_admin(request, uid):
        assert uid == "verified-owner"
        return admin

    async def workspace(request, uid, session):
        return "test-workspace"

    async def dispatch(request, **fields):
        captured.update(fields)
        return oracle_mesh_engine_files._response({"ok": True})

    monkeypatch.setattr(member_grade_access, "is_model_admin", resolve_admin)
    monkeypatch.setattr(oracle_mesh_engine_files, "_dispatch_workspace_id", workspace)
    monkeypatch.setattr(oracle_mesh_engine_files, "dispatch_oracle_mesh_command_intent", dispatch)
    response, _ = asyncio.run(oracle_mesh_engine_files._engine_pc_files_call_dispatch(
        object(), payload={
            "run_id": "write-run", "op": "write", "path": path, "content": CONTENT,
            "append": append, "tool_call_ref": "write-call",
        },
        requested_mode="dispatch", mode="dispatch", scope_claim={"ops": ["write"]},
        roots=[{"label": "approved", "path": root}], selected="device",
        session=object(), uid="verified-owner", target={},
    ))
    return response, captured


def _run(command):
    assert "\n" not in command and "\r" not in command
    proc = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-nologo", "-command", "-"],
        input=command.encode("utf-8"), capture_output=True, timeout=25, check=True,
    )
    output = proc.stdout.decode("ascii", errors="replace")
    accounts = [line[len(PC_WRITE_ACCOUNT_PREFIX):] for line in output.splitlines()
                if line.startswith(PC_WRITE_ACCOUNT_PREFIX)]
    assert len(accounts) == 1
    return json.loads(base64.b64decode(accounts[0], validate=True))


@pytest.mark.parametrize("admin,has_creation_step", [
    (True, True), (False, False), (None, False), ("true", False),
])
def test_dispatch_only_allows_verified_admin_to_create_parents(
    monkeypatch, admin, has_creation_step,
):
    response, fields = _dispatch(monkeypatch, admin=admin, root="E:", path="a/b/new.txt")
    assert response.status_code == 200
    assert ("[IO.Directory]::CreateDirectory($walk)" in fields["command"]) is has_creation_step


def test_dispatch_refuses_unregistered_target_even_for_admin(monkeypatch):
    response, fields = _dispatch(
        monkeypatch, admin=True, root="E:/approved", path="../outside/a/b/new.txt",
    )
    assert response.status_code == 422
    assert fields == {}


@WINDOWS
@pytest.mark.parametrize("append", [False, True])
def test_admin_dispatch_creates_two_missing_folders_and_verifies_bytes(monkeypatch, tmp_path, append):
    # Exercise the same drive root form received for a registered drive.
    path = tmp_path / "a" / "b" / "new.txt"
    drive_root = tmp_path.drive + "/"
    relative = path.relative_to(drive_root).as_posix()
    assert not path.parent.parent.exists()
    response, fields = _dispatch(
        monkeypatch, admin=True, root=tmp_path.drive, path=relative, append=append,
    )
    assert response.status_code == 200
    account = _run(fields["command"])
    assert account["ok"] is True
    assert account["backup"] is None
    expected = CONTENT.encode("utf-8")
    assert path.read_bytes() == expected
    verification = account["verification"]
    assert verification["target_bytes"] == len(expected)
    assert verification["target_sha256"] == hashlib.sha256(expected).hexdigest()
    if append:
        assert verification["append_bytes"] == len(expected)
        assert verification["append_sha256"] == verification["target_sha256"]


def _command(root, relative, backup, *, admin=True):
    return _pc_write_command(
        op="write", root=root.as_posix(), target=(root / relative).as_posix(),
        relative=relative, backup_dir=str(backup),
        content_b64=base64.b64encode(CONTENT.encode("utf-8")).decode("ascii"),
        allow_create_parents=admin,
    )


@WINDOWS
def test_existing_file_is_backed_up_even_when_parent_creation_is_allowed(tmp_path):
    target = tmp_path / "same.txt"
    before = b"original\r\n"
    target.write_bytes(before)
    account = _run(_command(tmp_path, "same.txt", tmp_path / "backup"))
    assert account["ok"] is True
    assert Path(account["backup"]).read_bytes() == before
    assert target.read_bytes() == CONTENT.encode("utf-8")


@WINDOWS
def test_subfolders_are_not_created_through_a_reparse_point(tmp_path):
    approved = tmp_path / "approved"
    approved.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    subprocess.run(
        ["cmd.exe", "/d", "/c", "mklink", "/J", str(approved / "link"), str(outside)],
        capture_output=True, check=True, timeout=10,
    )
    account = _run(_command(approved, "link/a/b/new.txt", tmp_path / "backup"))
    assert account["ok"] is False
    assert account["reason"]
    assert not (outside / "a").exists()
    assert not (tmp_path / "backup").exists()
