"""Profile-only user receipts, selective retention and nonfatal cleanup."""
from __future__ import annotations

import json
import os
from pathlib import Path
import time
from types import SimpleNamespace

import pytest

from claw_connect import helper_job_cleanup, user_command_admission, user_helper_provisioning


REQUEST = SimpleNamespace(request_id="req_" + "a" * 32)


def test_user_record_contains_only_minimal_fields(tmp_path):
    admission = user_command_admission.UserCommandAdmission(tmp_path / "jobs")
    assert admission.admit(REQUEST)["state"] == "accepted"
    assert admission.fence_start(REQUEST)
    admission.record_started(REQUEST)
    admission.finish(REQUEST, status="ok", exit_code=0)
    record = json.loads(next((tmp_path / "jobs").glob("*.json")).read_text())
    assert set(record) == {"job_id", "state", "accepted_at", "started_at", "finished_at", "exit_code"}
    assert (record["state"], record["exit_code"]) == ("done", 0)


@pytest.mark.skipif(os.name != "nt", reason="Windows ACLs are part of the contract")
def test_profile_jobs_folder_is_user_only(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    admission = user_command_admission.production_admission()
    if admission is None:
        directory = tmp_path / "Padiem" / "helper-jobs"
        try:
            user_command_admission._ensure_user_only_folder(directory)
        except (OSError, ValueError) as error:
            details = {"stage_error": type(error).__name__, "winerror": getattr(error, "winerror", None)}
            if directory.is_dir():
                security = user_helper_provisioning.WindowsSecurity()
                try:
                    sid = security.current_user_sid()
                    owner, protected, entries = user_helper_provisioning.descriptor_facts(
                        security.describe(str(directory)))
                    details.update(owner_matches=(owner == sid), protected=protected,
                                   foreign_aces=sum(account != sid for account, _, _ in entries),
                                   ace_count=len(entries))
                except (OSError, ValueError) as inspection_error:
                    details["inspection_error"] = type(inspection_error).__name__
            pytest.fail(f"user-only folder setup diagnostics: {details}")
    assert admission is not None
    assert admission.directory == tmp_path / "Padiem" / "helper-jobs"
    security = user_helper_provisioning.WindowsSecurity()
    _, protected, entries = user_helper_provisioning.descriptor_facts(
        security.describe(str(admission.directory)))
    expected = user_helper_provisioning.user_only_folder_sddl(security.current_user_sid())
    expected_entries = user_helper_provisioning.descriptor_facts(security.canonical(expected))[2]
    assert security.owner_sid(str(admission.directory)) == security.current_user_sid()
    assert protected
    assert entries == expected_entries


def test_windows_added_ace_and_group_owner_are_replaced_before_acl_check(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    user_sid = "S-1-5-21-1-2-3-1000"
    system_sid = "S-1-5-18"
    state = {"sddl": "", "owner": "S-1-5-32-544"}
    calls = []

    class AddedAceSecurity:
        def current_user_sid(self):
            return user_sid

        def is_link(self, _path):
            return False

        def create_folder(self, _path, sddl):
            calls.append("create")
            state["sddl"] = sddl + f"(A;OICI;FA;;;{system_sid})"

        def set_access(self, _path, sddl):
            calls.append("replace")
            state["sddl"] = sddl

        def set_owner(self, _path, sddl):
            calls.append("owner")
            assert sddl.startswith(f"O:{user_sid}D:")
            state["owner"] = user_sid

        def owner_sid(self, _path):
            return state["owner"]

        def canonical(self, sddl):
            return sddl

        def describe(self, _path):
            return f"O:{state['owner']}D:PAI" + state["sddl"].split("D:PAI", 1)[1]

    monkeypatch.setattr(user_helper_provisioning, "WindowsSecurity", AddedAceSecurity)
    assert user_command_admission.production_admission() is not None
    assert calls == ["create", "replace", "owner"]


def test_windows_sddl_local_administrator_alias_is_normalized(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    user_sid = "S-1-5-21-1-2-3-500"
    state = {"sddl": ""}

    class AliasedSecurity:
        def current_user_sid(self):
            return user_sid

        def is_link(self, _path):
            return False

        def create_folder(self, _path, sddl):
            state["sddl"] = self.canonical(sddl)

        def set_access(self, _path, sddl):
            state["sddl"] = self.canonical(sddl)

        def canonical(self, sddl):
            return sddl.replace(user_sid, "LA")

        def owner_sid(self, _path):
            return user_sid

        def describe(self, _path):
            return state["sddl"]

        def set_owner(self, _path, _sddl):
            pytest.fail("already-current numeric owner must not be reset")

    monkeypatch.setattr(user_helper_provisioning, "WindowsSecurity", AliasedSecurity)
    assert user_command_admission.production_admission() is not None


def test_profile_admission_failure_returns_none(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))

    class DeniedSecurity:
        def current_user_sid(self):
            return "S-1-5-21-1-2-3-1000"

        def create_folder(self, _path, _sddl):
            raise PermissionError("denied")

    monkeypatch.setattr(user_helper_provisioning, "WindowsSecurity", DeniedSecurity)
    assert user_command_admission.production_admission() is None


def _receipt(root, name, state, finished):
    path = root / name
    path.write_text(json.dumps({"job_id": path.stem, "state": state, "finished_at": finished}))
    log_name = name.removesuffix(".attempt.json") + ".log" if name.endswith(".attempt.json") else path.stem + ".log"
    (root / log_name).write_text("fixture")
    return path, root / log_name


def test_cleanup_removes_only_old_terminal_records_with_their_logs(tmp_path):
    now = 1_000_000.0
    old = now - helper_job_cleanup.RETENTION_SECONDS - 1
    recent = now - 1
    old_done = _receipt(tmp_path, "dsp_" + "1" * 32 + ".json", "done", old)
    old_system = _receipt(tmp_path, "dsp_" + "2" * 32 + ".attempt.json", "failed", old)
    old_legacy = _receipt(tmp_path, "job_" + "3" * 32 + ".json", "killed", old)
    keep_running = _receipt(tmp_path, "dsp_" + "4" * 32 + ".json", "running", old)
    keep_accepted = _receipt(tmp_path, "dsp_" + "5" * 32 + ".json", "accepted", old)
    keep_starting = _receipt(tmp_path, "dsp_" + "6" * 32 + ".json", "starting", old)
    keep_recent = _receipt(tmp_path, "dsp_" + "7" * 32 + ".json", "done", recent)
    removed = helper_job_cleanup.cleanup_helper_jobs(tmp_path, now=now)
    assert removed == 6
    for pair in (old_done, old_system, old_legacy):
        assert all(not path.exists() for path in pair)
    for pair in (keep_running, keep_accepted, keep_starting, keep_recent):
        assert all(path.exists() for path in pair)


def test_cleanup_failure_is_nonfatal(tmp_path, monkeypatch):
    receipt, log = _receipt(tmp_path, "dsp_" + "1" * 32 + ".json", "done", 0)

    def denied(_path):
        raise PermissionError("denied")

    monkeypatch.setattr(Path, "unlink", denied)
    assert helper_job_cleanup.cleanup_helper_jobs(tmp_path, now=1_000_000) == 0
    assert receipt.exists() and log.exists()


def test_cleanup_runs_at_start_and_daily(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(helper_job_cleanup, "cleanup_helper_jobs", lambda directory: calls.append(directory))
    monkeypatch.setattr(helper_job_cleanup, "CLEANUP_INTERVAL_SECONDS", 0.05)
    stop = helper_job_cleanup.schedule_helper_job_cleanup(tmp_path)
    deadline = time.monotonic() + 2
    try:
        while len(calls) < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert len(calls) >= 2
    finally:
        stop.set()
        stop.wait(1)


def test_uninstall_removes_profile_job_receipts():
    source = (Path(__file__).resolve().parents[1] / "install_user_helper.ps1").read_text(encoding="utf-8")
    assert "Stop-HelperTask" in source
    assert "Padiem\\helper-jobs" in source
    assert "Remove-Item -LiteralPath $jobs -Recurse -Force" in source
