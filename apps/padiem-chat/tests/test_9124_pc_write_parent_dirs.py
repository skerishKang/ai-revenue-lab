"""#9124 13번 — 검증 관리자만 등록 폴더 안 중간 폴더를 만들고 쓴다.

관리자는 깊이 3의 새 폴더에 쓸 수 있고, 응답의 created_dirs는 위에서 아래
순서다. 쓰기가 실패하면 이번에 만든 빈 폴더만 되돌린다. 회원은 만들지 않고
parent_missing으로 거절된다. 등록 폴더 밖·..·링크·정션·대소문자·짧은 이름·
UNC·드라이브 변경은 모두 거절된다. 관리자/등록 폴더 검사를 끈 변형을
시험이 잡는지도 함께 확인한다.
"""
from __future__ import annotations

import asyncio
import base64
import json
import subprocess
import sys
from pathlib import Path

import pytest

from app import member_grade_access, oracle_mesh_engine_files
from app.oracle_mesh_pc_write import PC_WRITE_ACCOUNT_PREFIX, _pc_write_command
from padiem_ai_core.pc_action_verification import (
    created_dirs_from_account, mutation_observation, verify_pc_action,
)

WINDOWS = pytest.mark.skipif(sys.platform != "win32", reason="runs Windows PowerShell")
CONTENT = "depth three\n"
ANSWER = "부모 폴더가 없습니다."


def _dispatch(monkeypatch, *, admin, root, path):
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
            "append": False, "tool_call_ref": "write-call",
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
        input=command.encode("utf-8"), capture_output=True, timeout=90,
    )
    output = proc.stdout.decode("ascii", errors="replace")
    accounts = [line[len(PC_WRITE_ACCOUNT_PREFIX):] for line in output.splitlines()
                if line.startswith(PC_WRITE_ACCOUNT_PREFIX)]
    assert len(accounts) == 1, (proc.returncode, output[-800:], proc.stderr.decode("utf-8", "replace")[-800:])
    return json.loads(base64.b64decode(accounts[0], validate=True))


@WINDOWS
def test_admin_creates_three_levels_and_reports_top_down(monkeypatch, tmp_path):
    approved = tmp_path / "approved"
    approved.mkdir()
    response, fields = _dispatch(monkeypatch, admin=True, root=str(approved),
                                 path="a/b/c/new.txt")
    assert response.status_code == 200
    account = _run(fields["command"])
    assert account["ok"] is True
    assert account["created_dirs"] == ["a", "a/b", "a/b/c"]
    assert account["rolled_back"] is False
    assert (approved / "a" / "b" / "c" / "new.txt").read_bytes() == CONTENT.encode("utf-8")


@WINDOWS
def test_member_parent_missing_fails_without_creating(monkeypatch, tmp_path):
    approved = tmp_path / "approved"
    approved.mkdir()
    response, fields = _dispatch(monkeypatch, admin=False, root=str(approved),
                                 path="m/n/new.txt")
    assert response.status_code == 200
    assert "CreateDirectory" not in fields["command"]
    account = _run(fields["command"])
    assert account["ok"] is False
    assert account["reason"] == "parent_missing"
    assert "created_dirs" not in account
    assert not (approved / "m").exists()
    # 같은 PC 계정을 검증 관리자로 판정한 변형에서는 생성 단계가 켜진다.
    _, admin_fields = _dispatch(monkeypatch, admin=True, root=str(approved),
                                path="m/n/new.txt")
    assert "[IO.Directory]::CreateDirectory($walk)" in admin_fields["command"]


def test_admin_gate_decides_whether_creation_steps_exist(monkeypatch):
    for admin, present in ((True, True), (False, False), (None, False), ("true", False)):
        _, fields = _dispatch(monkeypatch, admin=admin, root="E:/approved",
                              path="a/b/new.txt")
        assert ("[IO.Directory]::CreateDirectory($walk)" in fields["command"]) is present, admin


@WINDOWS
def test_pc_edit_still_refuses_a_missing_target_and_creates_no_parents(tmp_path):
    """pc_edit changes an existing file only; it has no new-file create mode."""
    approved = tmp_path / "approved"
    approved.mkdir()
    command = _pc_write_command(
        op="edit", root=str(approved), target=str(approved / "x" / "notes.txt"),
        relative="x/notes.txt", backup_dir=str(tmp_path / "backup"),
        old_text_b64=base64.b64encode(b"old").decode("ascii"),
        new_text_b64=base64.b64encode(b"new").decode("ascii"),
    )
    account = _run(command)
    assert account["ok"] is False
    assert account["reason"] == "path_invalid"
    assert not (approved / "x").exists()


@WINDOWS
def test_a_missing_registered_root_is_never_created(tmp_path):
    missing = tmp_path / "missing-root"
    command = _pc_write_command(
        op="write", root=str(missing), target=str(missing / "a" / "new.txt"),
        relative="a/new.txt", backup_dir=str(tmp_path / "backup"),
        content_b64=base64.b64encode(CONTENT.encode("utf-8")).decode("ascii"),
        allow_create_parents=True,
    )
    account = _run(command)
    assert account["ok"] is False
    assert not missing.exists()


@WINDOWS
def test_write_failure_rolls_back_only_the_new_empty_folders(tmp_path):
    approved = tmp_path / "approved"
    approved.mkdir()
    keep = approved / "keep"
    keep.mkdir()
    # 'CON' is a reserved name: CreateDirectory fails after x and x/y exist.
    target = str(approved) + "/x/y/CON/new.txt"
    command = _pc_write_command(
        op="write", root=str(approved), target=target, relative="x/y/CON/new.txt",
        backup_dir=str(tmp_path / "backup"),
        content_b64=base64.b64encode(CONTENT.encode("utf-8")).decode("ascii"),
        allow_create_parents=True,
    )
    account = _run(command)
    assert account["ok"] is False
    assert account["created_dirs"] == ["x", "x/y"]
    assert account["rolled_back"] is True
    assert not (approved / "x").exists()
    assert keep.is_dir()


def test_registered_root_rules_refuse_outside_forms(monkeypatch):
    for path in (
        "../outside/new.txt",
        "a/../../outside/new.txt",
        "C:/Windows/new.txt",
        "//server/share/new.txt",
        "a/./b.txt",
        "a:b.txt",
    ):
        response, fields = _dispatch(monkeypatch, admin=True,
                                     root="E:/approved", path=path)
        assert response.status_code == 422, path
        assert fields == {}, path


@WINDOWS
def test_pc_guard_refuses_outside_dotdot_case_drive_unc_and_junction(tmp_path):
    approved = tmp_path / "approved"
    approved.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    case_sibling = tmp_path / "APPROVED2"
    case_sibling.mkdir()
    junction_source = outside
    subprocess.run(
        ["cmd.exe", "/d", "/c", "mklink", "/J", str(approved / "link"), str(junction_source)],
        capture_output=True, check=True, timeout=10,
    )

    def command_for(target):
        return _pc_write_command(
            op="write", root=str(approved), target=target, relative="a/b/new.txt",
            backup_dir=str(tmp_path / "backup"),
            content_b64=base64.b64encode(CONTENT.encode("utf-8")).decode("ascii"),
            allow_create_parents=True,
        )

    cases = {
        "outside": str(outside / "a" / "b" / "new.txt"),
        "dotdot": str(approved) + "/x/../../outside/a/b/new.txt",
        "case": str(case_sibling / "a" / "b" / "new.txt"),
        "drive": "Z:/padiem-9124-13/a/b/new.txt",
        "unc": "//server/share/padiem-9124-13/a/b/new.txt",
        "junction": str(approved / "link" / "a" / "b" / "new.txt"),
    }
    for label, target in cases.items():
        account = _run(command_for(target))
        assert account["ok"] is False, label
    assert not (outside / "a").exists()
    assert not (case_sibling / "a").exists()
    assert not (approved / "x").exists()


@WINDOWS
def test_short_name_form_is_not_accepted_as_the_approved_root(tmp_path):
    approved = tmp_path / "approved"
    approved.mkdir()
    probe = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-nologo", "-Command",
         "$f=(New-Object -ComObject Scripting.FileSystemObject).GetFolder('" +
         str(approved).replace("'", "''") + "'); $f.ShortPath"],
        capture_output=True, text=True, timeout=30,
    )
    short = probe.stdout.strip().splitlines()[-1] if probe.returncode == 0 else ""
    if not short or short.lower() == str(approved).lower():
        pytest.skip("8.3 short names are not available on this volume")
    command = _pc_write_command(
        op="write", root=str(approved), target=short + "/a/b/new.txt",
        relative="a/b/new.txt", backup_dir=str(tmp_path / "backup"),
        content_b64=base64.b64encode(CONTENT.encode("utf-8")).decode("ascii"),
        allow_create_parents=True,
    )
    account = _run(command)
    assert account["ok"] is False
    assert not (approved / "a").exists()


@WINDOWS
def test_scope_guard_is_what_stops_creation_outside_the_root(tmp_path):
    approved = tmp_path / "approved"
    approved.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    target = str(outside / "a" / "b" / "new.txt")
    command = _pc_write_command(
        op="write", root=str(approved), target=target, relative="a/b/new.txt",
        backup_dir=str(tmp_path / "backup"),
        content_b64=base64.b64encode(CONTENT.encode("utf-8")).decode("ascii"),
        allow_create_parents=True,
    )
    account = _run(command)
    assert account["ok"] is False
    assert not (outside / "a").exists()
    # 변형: 승인 루트를 임시 상위 폴더로 바꾸면 같은 명령이 밖에 만든다.
    # (원래 검사가 사라졌다면 이 시험의 위 단언이 실패한다는 증거다.)
    literal = str(approved).rstrip("\\/") + "\\"
    assert "$guardRoot = '" + literal + "';" in command
    mutated = command.replace(
        "$guardRoot = '" + literal + "';",
        "$guardRoot = '" + str(tmp_path).rstrip("\\/") + "\\';", 1,
    )
    if mutated == command:
        pytest.skip("guard root literal shape changed; mutation not applicable")
    mutated_account = _run(mutated)
    assert mutated_account["ok"] is True
    assert (outside / "a" / "b" / "new.txt").is_file()


def test_observation_carries_created_dirs_order_and_audit_count():
    account = {
        "ok": True, "op": "write", "reason": None, "target": "x",
        "backup": None, "bytes": 3, "created_dirs": ["a", "a/b", "a/b/c"],
        "rolled_back": False,
        "verification": {"version": 1, "status": "observed", "source_exists": True,
                         "target_exists": True, "target_is_file": True},
    }
    verification = {"status": "verified", "operation": "write",
                    "reason": "postconditions_match"}
    observed = mutation_observation(verification=verification, account=account)
    assert observed["created_dirs"] == ["a", "a/b", "a/b/c"]
    assert observed["audit"] == {"created_dirs_count": 3}
    payload = json.loads(observed["output"])
    assert payload["created_dirs"] == ["a", "a/b", "a/b/c"]


def test_parent_missing_observation_and_verifier_reason():
    account = {"ok": False, "op": "write", "reason": "parent_missing",
               "target": "x", "backup": None, "bytes": 0,
               "verification": {"version": 1, "status": "observed",
                                "source_exists": False, "target_exists": False,
                                "target_is_file": False}}
    verification = verify_pc_action(
        operation="write", path="x", extra={}, account=account,
        state="done", termination="exited", exit_code=0,
    )
    assert verification["status"] == "failed"
    assert verification["reason"] == "parent_missing"
    observed = mutation_observation(verification=verification, account=account)
    assert observed["answer"] == ANSWER
    assert json.loads(observed["output"])["answer"] == ANSWER


def test_created_dirs_sanitizer_keeps_only_relative_segments():
    assert created_dirs_from_account({"created_dirs": ["a", "a/b", "a\\b"]}) == ["a", "a/b", "a/b"]
    for bad in (["C:/x"], ["/abs"], ["a/../b"], ["a//b"], [123], [""]):
        assert created_dirs_from_account({"created_dirs": bad}) == [], bad


@pytest.mark.asyncio
async def test_audit_records_created_dir_count():
    from _support.mcp_gateway_account import issued, setup

    db, owner, _other, store = setup()
    migrations = Path(__file__).resolve().parents[1] / "migrations"
    db.conn.executescript(
        (migrations / "158_mcp_audit_created_dirs.sql").read_text(encoding="utf-8")
    )
    token, identity = await issued(store, owner)
    await store.audit(identity=identity, tool_name="pc_write",
                      arguments={"path": "a/b/new.txt", "content": "x"},
                      status="completed", created_dirs_count=3)
    row = db.conn.execute(
        "SELECT created_dirs_count FROM padiem_mcp_audit WHERE tool_name='pc_write'"
    ).fetchone()
    assert row[0] == 3
