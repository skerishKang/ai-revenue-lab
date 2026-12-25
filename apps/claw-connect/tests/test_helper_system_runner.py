"""Admission, packaging and real LocalSystem process-tree isolation."""
from __future__ import annotations

import base64
import ctypes
from datetime import datetime, timezone
import os
from pathlib import Path
import subprocess
import sys
import time
from unittest.mock import patch
import uuid

if __name__ != "__main__":
    import pytest

APP_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = APP_ROOT.parents[1]
for source in (APP_ROOT, REPO_ROOT / "apps" / "korean-ai-code-agent" / "src",
               REPO_ROOT / "packages" / "padiem-ai-core"):
    if str(source) not in sys.path:
        sys.path.insert(0, str(source))

from claw_connect import helper_system_runner as system  # noqa: E402
from claw_connect.user_session_helper import system_executable, windows_powershell_executable  # noqa: E402
from kagent.local_agent import LocalAgentDeviceProfile, LocalAgentPlatform, LocalCommandRequest, LocalRoot  # noqa: E402
from kagent.windows_job_object import windows_process_is_alive  # noqa: E402
from kagent.windows_local_executor import (  # noqa: E402
    DeterministicFakeWindowsExecutionAuthorizationPort,
    WindowsExecutableProfile,
    WindowsSubprocessLocalAgentRuntime,
)


_FIRST = "dsp_" + "a" * 32
_SECOND = "dsp_" + "b" * 32
_NONCE = "c" * 32
_OWNER = "fixture-owner"
_SYSTEM_ACCESS = "O:SYD:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)"


def _wait_for(condition, timeout, failure):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return
        time.sleep(0.05)
    raise AssertionError(failure)


def _powershell_literal(value):
    return "'" + str(value).replace("'", "''") + "'"


def _run_as_system(scratch, executable, arguments, *, expected=0):
    """Use one disposable task, following the helper's existing SYSTEM CI opt-in."""
    if sys.platform != "win32" or not (
        os.environ.get("GITHUB_ACTIONS", "").lower() == "true"
        or os.environ.get("PADIEM_TEST_ALLOW_LOCAL_SYSTEM_TASK") == "1"
    ):
        pytest.skip("the real SYSTEM test requires Windows Actions or local test opt-in")
    if not ctypes.windll.shell32.IsUserAnAdmin():
        pytest.skip("the real SYSTEM test requires an elevated Windows test process")
    ps, scheduler = windows_powershell_executable(), system_executable("schtasks.exe")
    assert ps and scheduler
    task = "PadiemHelperSystemTest-" + uuid.uuid4().hex
    result = scratch / "status.txt"
    errors = scratch / "errors.txt"
    action = (
        "$p=Start-Process -FilePath " + _powershell_literal(executable)
        + " -ArgumentList " + _powershell_literal(subprocess.list2cmdline(arguments))
        + " -RedirectStandardError " + _powershell_literal(errors)
        + " -PassThru -Wait -WindowStyle Hidden; "
        + "[IO.File]::WriteAllText(" + _powershell_literal(result) + ",[string]$p.ExitCode)"
    )
    encoded = base64.b64encode(action.encode("utf-16-le")).decode("ascii")
    # This one task is the test's own; any other real task command in the same PowerShell is refused
    # (tests/_support/real_pc_gate.py). Imported here: this file also runs as a plain script, without the tests' setup.
    from real_pc_gate import gate_line

    register = (
        gate_line(task)
        + "$ErrorActionPreference='Stop'; "
        + "$a=New-ScheduledTaskAction -Execute " + _powershell_literal(ps)
        + " -Argument '-NoProfile -NonInteractive -EncodedCommand " + encoded + "'; "
        + "$p=New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest; "
        + "$s=New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::FromSeconds(55)); "
        + "Register-ScheduledTask -TaskName " + _powershell_literal(task)
        + " -Action $a -Principal $p -Settings $s | Out-Null"
    )
    try:
        subprocess.run([ps, "-NoProfile", "-NonInteractive", "-Command", register],
                       capture_output=True, check=True, timeout=20)
        subprocess.run([scheduler, "/Run", "/TN", task], capture_output=True, check=True, timeout=15)
        _wait_for(lambda: result.exists() and bool(result.read_text().strip()), 50, "SYSTEM task did not report")
        code = int(result.read_text())
        assert code == expected, (code, errors.read_text(errors="replace")[-1000:] if errors.exists() else "")
    finally:
        subprocess.run([scheduler, "/End", "/TN", task], capture_output=True, timeout=15)
        subprocess.run([scheduler, "/Delete", "/TN", task, "/F"], capture_output=True, timeout=15)


def test_token_refusal_precedes_install_access(monkeypatch):
    class OtherToken:
        def current_user_sid(self):
            return "S-1-5-21-1-2-3-1000"

    def unexpected(*args):
        pytest.fail("install state was inspected before token admission")

    monkeypatch.setattr(system, "WindowsSecurity", OtherToken)
    monkeypatch.setattr(system, "_installed_parent", unexpected)
    assert system.main(["--check"]) == system.SYSTEM_REFUSED


def test_installed_bundle_rejects_writable_dependency(tmp_path):
    parent = tmp_path / "Padiem"
    bundle = parent / system.SYSTEM_BUNDLE
    libraries = bundle / system.SYSTEM_LIBRARIES
    libraries.mkdir(parents=True)
    image = bundle / system.SYSTEM_IMAGE
    image.touch()
    dll = libraries / "fixture.dll"
    dll.touch()

    class Security:
        writable = False

        def is_link(self, path):
            return False

        def owner_sid(self, path):
            return system.SYSTEM_SID

        def describe(self, path):
            if self.writable and Path(path) == dll:
                return _SYSTEM_ACCESS + "(A;;FA;;;WD)"
            return _SYSTEM_ACCESS

    security = Security()
    system._verify_bundle(security, parent, image, libraries)
    security.writable = True
    with pytest.raises(PermissionError, match="acl_untrusted"):
        system._verify_bundle(security, parent, image, libraries)
    with pytest.raises(PermissionError, match="installed_bundle_required"):
        system._verify_bundle(security, parent, image, bundle / "temporary-extraction")


def _run_system_tree_fixture(scratch):
    security = system._require_system()
    parent = scratch / "Padiem"
    bundle = parent / system.SYSTEM_BUNDLE
    libraries = bundle / system.SYSTEM_LIBRARIES
    for path in (parent, bundle, libraries):
        security.create_folder(str(path), _SYSTEM_ACCESS)
    image = bundle / system.SYSTEM_IMAGE
    image.touch()
    python = sys.executable
    profiles = (WindowsExecutableProfile(profile_ref="fixture-python", executable_path=python),)
    device = LocalAgentDeviceProfile(
        device_id="fixture-pc", workspace_ref="fixture-workspace",
        platform=LocalAgentPlatform.WINDOWS,
        roots=(LocalRoot(root_ref="test-root", windows_path=str(scratch)),),
    )
    runtime = WindowsSubprocessLocalAgentRuntime(
        device=device, executable_profiles=profiles,
        authorization_port=DeterministicFakeWindowsExecutionAuthorizationPort(
            capability_refs=("process.execute",),
        ),
    )
    with (
        patch.object(system, "_install_parent", return_value=parent),
        patch.object(sys, "frozen", True, create=True),
        patch.object(sys, "executable", str(image)),
        patch.object(sys, "_MEIPASS", str(libraries), create=True),
    ):
        runner = system.SystemJobRunner(runtime, max_concurrent=2)

    desc = "import os,time;from pathlib import Path;Path('descendant.pid').write_text(str(os.getpid()));time.sleep(22)"
    first_code = f"import subprocess,time,sys;subprocess.Popen([sys.executable,'-c',{desc!r}]);time.sleep(22)"
    second_code = (
        "import time,sys\n"
        "from pathlib import Path\n"
        "Path('second-started').touch()\n"
        "end=time.monotonic()+22\n"
        "while not Path('finish-second').exists() and time.monotonic()<end: time.sleep(.05)\n"
        "assert Path('finish-second').exists()\n"
        "print('second-own-output', flush=True)\n"
        "sys.exit(7)\n"
    )

    def start(job_id, code, user_mode=False):
        request = LocalCommandRequest(
            request_id="req_" + job_id[4:], run_id="fixture-run",
            device_id="fixture-pc", root_ref="test-root", cwd_relative=".",
            argv=(python, "-c", code), requested_at=datetime.now(timezone.utc),
        )
        return runner.start(request, job_owner=_OWNER, dispatch_id=job_id, nonce=_NONCE, user_mode=user_mode)

    try:
        try:
            start(_FIRST, first_code, user_mode=True)
        except PermissionError:
            pass
        else:
            raise AssertionError("user-mode request entered the SYSTEM runner")
        assert start(_FIRST, first_code)["job_id"] == _FIRST
        assert start(_SECOND, second_code)["job_id"] == _SECOND
        descendant = scratch / "descendant.pid"
        _wait_for(lambda: descendant.exists() and (scratch / "second-started").exists(),
                  6, "both trees did not start together")
        pid = int(descendant.read_text())
        assert windows_process_is_alive(pid)
        assert runner.status(_FIRST)["state"] == runner.status(_SECOND)["state"] == "running"
        assert runner.stop(_FIRST)
        _wait_for(lambda: runner.status(_FIRST)["state"] == "killed", 7, "first tree did not stop")
        assert not windows_process_is_alive(pid)
        assert runner.status(_SECOND)["state"] == "running"
        (scratch / "finish-second").touch()
        _wait_for(lambda: runner.status(_SECOND)["exit_code"] is not None, 7, "second job did not finish")
        assert runner.status(_SECOND)["exit_code"] == 7
        assert runner.output(_SECOND, 0, 100).strip() == "second-own-output"
    finally:
        for dispatch_id in (_FIRST, _SECOND):
            try:
                runner.stop(dispatch_id)
            except KeyError:
                pass


def test_system_jobs_overlap_and_stop_only_their_own_tree(tmp_path):
    _run_as_system(tmp_path, sys.executable, [str(Path(__file__).resolve()), str(tmp_path)])


def test_packaged_system_helper_token_gate(tmp_path):
    executable = os.environ.get("PADIEM_SYSTEM_HELPER_EXE")
    if not executable:
        pytest.skip("requires the built SYSTEM helper bundle")
    image = Path(executable)
    assert image.is_file() and (image.parent / system.SYSTEM_LIBRARIES).is_dir()
    if system.WindowsSecurity().current_user_sid() == system.SYSTEM_SID:
        pytest.skip("the negative probe needs a non-SYSTEM caller")
    limited = subprocess.run([str(image), "--check-token"], timeout=12)
    assert limited.returncode == system.SYSTEM_REFUSED
    _run_as_system(tmp_path, image, ["--check-token"])
    outside = tmp_path / "relocated-check"
    outside.mkdir()
    _run_as_system(outside, image, ["--check"], expected=system.SYSTEM_REFUSED)


if __name__ == "__main__":
    _run_system_tree_fixture(Path(sys.argv[1]))
