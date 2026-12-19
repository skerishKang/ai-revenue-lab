"""#10021 — follow-ups of the private dispatch file scope (#10013).

(a) a scope a stopped run left behind is swept by the next dispatch of the account,
(b) the console script also runs in the agent's real stdin console mode,
(c) every scope check has its own load-bearing test: the scenario is refused by the
    unmodified script and runs once that one check is dropped,
(d) a PC that cannot read the wrapper's start time refuses the dispatch,
(e) a scope whose marker names a live dispatch is kept whatever its age, also once its
    script handle is closed; a marker of a pid that now has another start keeps nothing.
"""
from __future__ import annotations

import ctypes
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from uuid import uuid4

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from kagent import local_agent_meshcentral_command_port as port
from kagent import local_agent_meshcentral_private_stage as private_stage
from _powershell_console import run_console

WINDOWS = pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell and NTFS ACLs")
#: A synthetic ordinary account (never a real one): an ACE may name it without it existing.
OTHER_ACCOUNT = "S-1-5-21-1111111111-2222222222-3333333333-1001"
SCOPE_PREFIX = private_stage.DISPATCH_SCOPE_PREFIX
#: The check texts of the generated script, each exactly once in the unmodified script.
EXISTING_CHECK = "if($null -ne (pstAttr $d)){throw};"
NEW_ACL_CHECK = "pstAcl $d 16 $true;"
EMPTY_CHECK = "if([IO.Directory]::GetFileSystemEntries($d).Length){throw};"
FILE_ACL_CHECK = "pstAcl $__fp 0 $true;"
ANCESTOR_CHECK = "pstAncestors ([IO.DirectoryInfo]$base);"
START_TIME_READ = '(Get-CimInstance Win32_Process -Filter "ProcessId=$PID").CreationDate'
#: The sweep's marker checks (e), each exactly once in the unmodified script.
MARKER_PREFIX = port.PC_CANCEL_PID_FILE_PREFIX
LIVE_CHECK = "if($__swk){continue}"
MARKER_LIST = "[IO.Directory]::EnumerateFiles([IO.Path]::GetTempPath(),'" + MARKER_PREFIX + "*.pid')"
LIVENESS_READ = "Get-CimInstance Win32_Process -Filter ('ProcessId='+[uint32]$__swv[0])"
HANDLE_HELD = "$__fh.Position=0;"
HOST = "fixture-host"


def _ps_quote(value) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def _remove_tree(path: Path) -> None:
    if not path.exists():
        return
    for item in [path, *path.rglob("*")]:
        try:
            os.chmod(item, 0o700)
        except OSError:
            pass
    shutil.rmtree(path, ignore_errors=True)


def _protect_root(root: Path, tmp_path: Path) -> bool:
    """Give the fixture root a DACL holding only the principals the policy trusts.

    A new folder at the drive root inherits a modify right for every signed-in user;
    without this the ancestor check would refuse every fixture for that reason alone.
    """
    script = (
        "$ErrorActionPreference='Stop';$p=" + _ps_quote(root) + ";"
        "$a=[Security.AccessControl.DirectorySecurity]::new();"
        "$a.SetAccessRuleProtection($true,$false);"
        "foreach($s in @([Security.Principal.WindowsIdentity]::GetCurrent().User,"
        "[Security.Principal.SecurityIdentifier]::new('S-1-5-18'),"
        "[Security.Principal.SecurityIdentifier]::new('S-1-5-32-544'))){"
        "$a.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new("
        "$s,'FullControl','ContainerInherit,ObjectInherit','None','Allow'))};"
        "[IO.Directory]::SetAccessControl($p,$a);'ok'"
    )
    return run_console(script, tmp_path).stdout.strip() == b"ok"


def _grant(path: Path, sid: str, tmp_path: Path) -> None:
    """Give ``sid`` FILE_DELETE_CHILD on ``path`` alone: a write right the policy checks."""
    script = (
        "$ErrorActionPreference='Stop';$p=" + _ps_quote(path) + ";"
        "$a=[IO.Directory]::GetAccessControl($p);"
        "$s=[Security.Principal.SecurityIdentifier]::new('" + sid + "');"
        "$a.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($s,64,'Allow'));"
        "[IO.Directory]::SetAccessControl($p,$a);'ok'"
    )
    assert run_console(script, tmp_path).stdout.strip() == b"ok"


def _make_private_dir(path: Path, tmp_path: Path) -> None:
    """Create one scope folder exactly as the lane does: the account's private DACL."""
    script = (
        "$ErrorActionPreference='Stop';"
        "$sid=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value;"
        "$acl=[Security.AccessControl.DirectorySecurity]::new();"
        + private_stage.PRIVATE_SDDL
        + "$null=[IO.Directory]::CreateDirectory(" + _ps_quote(path) + ",$acl);'ok'"
    )
    assert run_console(script, tmp_path).stdout.strip() == b"ok"


def _age(path: Path, hours: float, tmp_path: Path) -> None:
    script = ("[IO.Directory]::SetLastWriteTimeUtc(" + _ps_quote(path)
              + ",[DateTime]::UtcNow.AddHours(-" + str(hours) + "));'ok'")
    assert run_console(script, tmp_path).stdout.strip() == b"ok"


def _old_scope(base: Path, dispatch_id: str, tmp_path: Path) -> Path:
    """A private scope with its staged script, two hours old: past the sweep's age."""
    scope = _scope_of(base, dispatch_id)
    _make_private_dir(scope, tmp_path)
    (scope / (SCOPE_PREFIX + dispatch_id + ".ps1")).write_bytes(b"\xef\xbb\xbfx\n")
    _age(scope, 2, tmp_path)
    return scope


def _start_time(pid: int, tmp_path: Path) -> str:
    """A process's start time exactly as a dispatch writes it into its marker."""
    script = ('[string](Get-CimInstance Win32_Process -Filter "ProcessId=' + str(pid)
              + '").CreationDate.ToFileTime()')
    value = run_console(script, tmp_path).stdout.strip().decode("ascii")
    assert value.isdigit(), value
    return value


def _current_sid(tmp_path: Path) -> str:
    """The executing account SID the private scope must grant and own."""
    value = run_console(
        "[Security.Principal.WindowsIdentity]::GetCurrent().User.Value", tmp_path
    ).stdout.strip().decode("ascii")
    assert value.startswith("S-1-5-21-"), value
    return value


def _write_marker(temp: Path, dispatch_id: str, lines) -> None:
    """A marker in the dispatch's own format: pid, host tag, then start time."""
    text = "\r\n".join(str(line) for line in lines) + "\r\n"
    (temp / (MARKER_PREFIX + dispatch_id + ".pid")).write_bytes(text.encode("ascii"))


@pytest.fixture
def scope_base(tmp_path):
    """The staging base of one dispatch scope: a protected tree at the system drive root."""
    drive = Path(os.environ.get("SystemDrive", "C:") + "\\")
    root = drive / ("padiem-10021-fixture-" + uuid4().hex[:12])
    try:
        root.mkdir()
    except OSError as failed:
        pytest.skip(f"no writable directory at the system drive root: {failed}")
    try:
        assert _protect_root(root, tmp_path)
        base = root / "base"
        base.mkdir()
        yield base
    finally:
        _remove_tree(root)


@pytest.fixture
def other_account_base(tmp_path):
    """A base whose parent grants a synthetic other account one write right."""
    drive = Path(os.environ.get("SystemDrive", "C:") + "\\")
    root = drive / ("padiem-10021-fixture-" + uuid4().hex[:12])
    try:
        root.mkdir()
    except OSError as failed:
        pytest.skip(f"no writable directory at the system drive root: {failed}")
    try:
        assert _protect_root(root, tmp_path)
        parent = root / "parent"
        base = parent / "child"
        base.mkdir(parents=True)
        _grant(parent, OTHER_ACCOUNT, tmp_path)
        yield base
    finally:
        _remove_tree(root)


def _with_base(monkeypatch, base: Path) -> None:
    monkeypatch.setattr(private_stage, "PRIVATE_BASE", "$base=" + _ps_quote(base) + ";")


def _scope_of(base: Path, dispatch_id: str) -> Path:
    return base / (SCOPE_PREFIX + private_stage.private_scope_name(dispatch_id))


def _inner(marker: Path, text: str = "LANE-RAN") -> str:
    return ("Set-Content -LiteralPath " + _ps_quote(marker) + " -Value ok;"
            "Write-Output " + _ps_quote(text))


def _run(inner: str, tmp_path: Path, *, mutate=None, dispatch_id=None):
    dispatch_id = dispatch_id or "dsp_" + uuid4().hex
    tag = dispatch_id + ":" + uuid4().hex[:16]
    script = port._file_dispatch_console_script(
        inner, dispatch_id, "fixture-host", envelope_tag=tag)
    if mutate is not None:
        script = mutate(script)
    termination, code, body = port.parse_transcript(run_console(script, tmp_path).stdout, tag)
    return termination, code, body, dispatch_id


def _replaced(script: str, needle: str, replacement: str) -> str:
    assert script.count(needle) == 1, needle
    changed = script.replace(needle, replacement, 1)
    assert changed != script
    return changed


def _assert_refused(inner: str, tmp_path: Path, marker: Path, *, mutate=None, dispatch_id=None) -> None:
    termination, code, body, dispatch_id = _run(
        inner, tmp_path, mutate=mutate, dispatch_id=dispatch_id)
    assert (termination, code) == ("exited", 1)
    assert body == port.FILE_DISPATCH_ERROR.encode("ascii")
    assert not marker.exists(), "the refused dispatch must not run the child"
    assert not (tmp_path / (SCOPE_PREFIX + dispatch_id + ".pid")).exists()


def _assert_ran(inner: str, tmp_path: Path, marker: Path, *, mutate=None, dispatch_id=None) -> None:
    termination, code, body, dispatch_id = _run(
        inner, tmp_path, mutate=mutate, dispatch_id=dispatch_id)
    assert (termination, code) == ("exited", 0), body
    assert b"LANE-RAN" in body
    assert marker.exists()
    assert not (tmp_path / (SCOPE_PREFIX + dispatch_id + ".pid")).exists()


@WINDOWS
def test_the_next_dispatch_sweeps_a_scope_a_stopped_run_left_behind(scope_base, tmp_path, monkeypatch):
    _with_base(monkeypatch, scope_base)
    stopped = "dsp_" + uuid4().hex
    stale = _scope_of(scope_base, stopped)
    _make_private_dir(stale, tmp_path)
    (stale / (SCOPE_PREFIX + stopped + ".ps1")).write_bytes(b"\xef\xbb\xbfWrite-Output 'old'\n")
    _age(stale, 2, tmp_path)
    marker = tmp_path / "next-ran"
    _assert_ran(_inner(marker), tmp_path, marker)
    assert not stale.exists(), "the scope the stopped run left must be gone"
    assert list(scope_base.iterdir()) == [], "only the swept scope was under the base"


@WINDOWS
def test_the_sweep_leaves_a_young_or_foreign_folder_alone(scope_base, tmp_path, monkeypatch):
    _with_base(monkeypatch, scope_base)
    young = scope_base / (SCOPE_PREFIX + uuid4().hex[:32])
    _make_private_dir(young, tmp_path)
    (young / (SCOPE_PREFIX + "dsp_" + uuid4().hex + ".ps1")).write_bytes(b"\xef\xbb\xbfx\n")
    foreign = scope_base / (SCOPE_PREFIX + uuid4().hex[:32])
    foreign.mkdir()  # inherited, non-private DACL: not this lane's scope
    _age(foreign, 2, tmp_path)
    uppercase = scope_base / (SCOPE_PREFIX + "A" * 32)
    _make_private_dir(uppercase, tmp_path)
    _age(uppercase, 2, tmp_path)
    lookalike = scope_base / ("padiem-stage-" + uuid4().hex[:32])
    _make_private_dir(lookalike, tmp_path)
    _age(lookalike, 2, tmp_path)
    removable = _scope_of(scope_base, "dsp_" + uuid4().hex)
    _make_private_dir(removable, tmp_path)
    _age(removable, 2, tmp_path)
    marker = tmp_path / "next-ran"
    _assert_ran(_inner(marker), tmp_path, marker)
    assert not removable.exists(), "the sweep must be active in this run"
    for folder in (young, foreign, uppercase, lookalike):
        assert folder.exists(), folder.name


@WINDOWS
def test_the_sweep_leaves_a_scope_a_live_run_is_using(scope_base, tmp_path, monkeypatch):
    _with_base(monkeypatch, scope_base)
    live = "dsp_" + uuid4().hex
    scope = _scope_of(scope_base, live)
    _make_private_dir(scope, tmp_path)
    staged = scope / (SCOPE_PREFIX + live + ".ps1")
    staged.write_bytes(b"\xef\xbb\xbfWrite-Output 'running'\n")
    _age(scope, 2, tmp_path)
    free = _scope_of(scope_base, "dsp_" + uuid4().hex)
    _make_private_dir(free, tmp_path)
    _age(free, 2, tmp_path)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.restype = ctypes.c_void_p
    handle = kernel32.CreateFileW(str(staged), 0x80000000, 0x00000001, None, 3, 0x80, None)
    assert handle not in (None, 0xFFFFFFFFFFFFFFFF), ctypes.get_last_error()
    try:
        marker = tmp_path / "next-ran"
        _assert_ran(_inner(marker), tmp_path, marker)
        assert not free.exists(), "the sweep must be active in this run"
        assert staged.exists() and scope.exists(), "a scope in use must survive the sweep"
    finally:
        kernel32.CloseHandle(ctypes.c_void_p(handle))


@WINDOWS
def test_the_agent_stdin_console_runs_the_dispatch(scope_base, tmp_path, monkeypatch):
    _with_base(monkeypatch, scope_base)
    dispatch_id = "dsp_" + uuid4().hex
    tag = dispatch_id + ":" + uuid4().hex[:16]
    marker = tmp_path / "stdin-ran"
    script = port._file_dispatch_console_script(
        _inner(marker, "STDIN-OK"), dispatch_id, "fixture-host", envelope_tag=tag)
    done = subprocess.run(
        ["powershell", "-noprofile", "-nologo", "-command", "-"],
        input=(script + "\r\nexit\r\n").encode("utf-8"),
        capture_output=True, timeout=120, cwd=str(tmp_path),
        env={**os.environ, "TEMP": str(tmp_path), "TMP": str(tmp_path)},
    )
    termination, code, body = port.parse_transcript(done.stdout, tag)
    assert (termination, code) == ("exited", 0), done.stderr.decode("utf-8", "replace")[-400:]
    assert b"STDIN-OK" in body
    assert marker.exists()
    assert not _scope_of(scope_base, dispatch_id).exists()
    assert not (tmp_path / (SCOPE_PREFIX + dispatch_id + ".pid")).exists()


@WINDOWS
def test_existing_scope_check_is_what_refuses_a_preexisting_scope(scope_base, tmp_path, monkeypatch):
    _with_base(monkeypatch, scope_base)
    dispatch_id = "dsp_" + uuid4().hex
    scope = _scope_of(scope_base, dispatch_id)
    _make_private_dir(scope, tmp_path)
    marker = tmp_path / "child-ran"
    _assert_refused(_inner(marker), tmp_path, marker, dispatch_id=dispatch_id)
    assert scope.exists(), "the refused dispatch must leave the preexisting scope alone"
    _assert_ran(_inner(marker), tmp_path, marker, dispatch_id=dispatch_id,
                mutate=lambda s: _replaced(s, EXISTING_CHECK, ""))
    assert not scope.exists()


def _non_private_directory_creation(script: str) -> str:
    block = "$acl=[Security.AccessControl.DirectorySecurity]::new();" + private_stage.PRIVATE_SDDL
    two_aces = ("$acl=[Security.AccessControl.DirectorySecurity]::new();"
                "$acl.SetSecurityDescriptorSddlForm('O:'+$sid+'D:P(A;;FA;;;'+$sid+')(A;;FA;;;BA)');")
    return _replaced(script, block, two_aces)


@WINDOWS
def test_new_folder_acl_check_is_what_refuses_a_non_private_new_scope(scope_base, tmp_path, monkeypatch):
    _with_base(monkeypatch, scope_base)
    marker = tmp_path / "child-ran"
    _assert_refused(_inner(marker), tmp_path, marker, mutate=_non_private_directory_creation)
    _assert_ran(_inner(marker), tmp_path, marker, mutate=lambda s: _replaced(
        _non_private_directory_creation(s), NEW_ACL_CHECK, ""))


@WINDOWS
def test_the_created_scope_folder_grants_only_the_executing_user_account(
    scope_base, tmp_path, monkeypatch,
):
    """The unmodified lane creates the dispatch folder with that account alone."""
    _with_base(monkeypatch, scope_base)
    dispatch_id = "dsp_" + uuid4().hex
    scope = _scope_of(scope_base, dispatch_id)
    marker = tmp_path / "scope-acl"
    inner = (
        "$scope=Split-Path -Parent $PSCommandPath;"
        "$acl=[IO.Directory]::GetAccessControl($scope,'Owner,Access');"
        "$sd=[Security.AccessControl.RawSecurityDescriptor]::new("
        "$acl.GetSecurityDescriptorBinaryForm(),0);"
        "$ace=@($sd.DiscretionaryAcl);"
        "$row=@($scope,$sd.Owner.Value,[int]$sd.ControlFlags,$ace.Count,"
        "[int]$ace[0].AceType,[int]$ace[0].AceFlags,"
        "[int]$ace[0].AccessMask,$ace[0].SecurityIdentifier.Value) -join '|';"
        "Set-Content -LiteralPath " + _ps_quote(marker) + " -Value $row -Encoding utf8;"
        "Write-Output 'ACL-OK'"
    )
    termination, code, body, returned_id = _run(inner, tmp_path, dispatch_id=dispatch_id)
    assert returned_id == dispatch_id
    assert (termination, code) == ("exited", 0), body
    assert b"ACL-OK" in body
    fields = marker.read_text(encoding="utf-8-sig").strip().split("|")
    sid = _current_sid(tmp_path)
    assert fields[0] == str(scope)
    assert fields[1] == sid, "the scope owner must be the executing account"
    assert int(fields[2]) & 4096 == 4096, "the scope DACL must block inheritance"
    assert fields[3] == "1", "the scope DACL must hold exactly the account ACE"
    assert fields[4:] == ["0", "0", "2032127", sid], (
        "the scope must grant FullControl to the executing account only"
    )
    assert not scope.exists()


@WINDOWS
def test_empty_folder_check_is_what_refuses_a_non_empty_new_scope(scope_base, tmp_path, monkeypatch):
    _with_base(monkeypatch, scope_base)
    marker = tmp_path / "child-ran"

    def with_stray(script: str) -> str:
        return _replaced(
            script, NEW_ACL_CHECK,
            NEW_ACL_CHECK + "[IO.File]::WriteAllText(($d+'\\stray.txt'),'x');")

    _assert_refused(_inner(marker), tmp_path, marker, mutate=with_stray)
    _assert_ran(_inner(marker), tmp_path, marker,
                mutate=lambda s: _replaced(with_stray(s), EMPTY_CHECK, ""))


def _break_file_acl(script: str) -> str:
    grant = ("$__fa=[IO.File]::GetAccessControl($__fp);"
             "$__fa.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new("
             "[Security.Principal.SecurityIdentifier]::new('S-1-5-18'),'Read','Allow'));"
             "[IO.File]::SetAccessControl($__fp,$__fa);")
    return _replaced(script, FILE_ACL_CHECK, grant + FILE_ACL_CHECK)


@WINDOWS
def test_file_acl_check_is_what_refuses_a_non_private_staged_script(scope_base, tmp_path, monkeypatch):
    _with_base(monkeypatch, scope_base)
    marker = tmp_path / "child-ran"
    _assert_refused(_inner(marker), tmp_path, marker, mutate=_break_file_acl)
    _assert_ran(_inner(marker), tmp_path, marker,
                mutate=lambda s: _replaced(_break_file_acl(s), FILE_ACL_CHECK, ""))


@WINDOWS
def test_ancestor_check_is_what_refuses_a_granted_parent(other_account_base, tmp_path, monkeypatch):
    _with_base(monkeypatch, other_account_base)
    marker = tmp_path / "child-ran"
    _assert_refused(_inner(marker), tmp_path, marker)
    _assert_ran(_inner(marker), tmp_path, marker,
                mutate=lambda s: _replaced(s, ANCESTOR_CHECK, ""))


@WINDOWS
def test_a_missing_start_time_refuses_the_dispatch_and_leaves_nothing(scope_base, tmp_path, monkeypatch):
    _with_base(monkeypatch, scope_base)
    marker = tmp_path / "child-ran"
    _assert_refused(_inner(marker), tmp_path, marker,
                    mutate=lambda s: _replaced(s, START_TIME_READ, "$(throw 'cim-unavailable')"))
    assert list(scope_base.iterdir()) == [], "no scope may be left by the refused dispatch"


@WINDOWS
def test_a_marker_naming_a_live_dispatch_keeps_its_scope_whatever_its_age(scope_base, tmp_path, monkeypatch):
    """No script handle is held here: the marker alone decides, by pid and start time."""
    _with_base(monkeypatch, scope_base)
    started = _start_time(os.getpid(), tmp_path)
    marked = {
        "live": (os.getpid(), HOST, started),
        "untimed": (os.getpid(), HOST),
        "reused": (os.getpid(), HOST, int(started) - 1),
    }
    scopes = {}
    for kind, lines in marked.items():
        dispatch_id = "dsp_" + uuid4().hex
        _write_marker(tmp_path, dispatch_id, lines)
        scopes[kind] = _old_scope(scope_base, dispatch_id, tmp_path)
    scopes["unmarked"] = _old_scope(scope_base, "dsp_" + uuid4().hex, tmp_path)
    marker = tmp_path / "next-ran"
    _assert_ran(_inner(marker), tmp_path, marker,
                mutate=lambda s: _replaced(s, MARKER_LIST, "$(throw 'temp-unreadable')"))
    assert all(scope.exists() for scope in scopes.values()), "unreadable markers keep every scope"
    _assert_ran(_inner(marker), tmp_path, marker,
                mutate=lambda s: _replaced(s, LIVENESS_READ, "$(throw 'cim-unavailable')"))
    assert not scopes["unmarked"].exists(), "the sweep must be active in this run"
    for kind in marked:
        assert scopes[kind].exists(), "an unreadable process keeps the " + kind + " scope"
    _assert_ran(_inner(marker), tmp_path, marker)
    assert scopes["live"].exists() and scopes["untimed"].exists()
    assert not scopes["reused"].exists(), "a pid that now has another start keeps nothing"
    _assert_ran(_inner(marker), tmp_path, marker, mutate=lambda s: _replaced(s, LIVE_CHECK, ""))
    assert not scopes["live"].exists() and not scopes["untimed"].exists()


@WINDOWS
def test_a_running_dispatch_keeps_its_scope_after_its_script_handle_closed(scope_base, tmp_path, monkeypatch):
    """A real dispatch whose script was read and its handle closed, still running."""
    _with_base(monkeypatch, scope_base)
    free = _old_scope(scope_base, "dsp_" + uuid4().hex, tmp_path)  # also warms the fixture console
    started, release = tmp_path / "a-started", tmp_path / "a-release"
    inner = ("Set-Content -LiteralPath " + _ps_quote(started) + " -Value ok\n"
             "for ($i = 0; $i -lt 1200 -and -not (Test-Path -LiteralPath " + _ps_quote(release)
             + "); $i++) { Start-Sleep -Milliseconds 100 }\nWrite-Output 'A-DONE'")
    running = "dsp_" + uuid4().hex
    tag = running + ":" + uuid4().hex[:16]
    script = _replaced(port._file_dispatch_console_script(inner, running, HOST, envelope_tag=tag),
                       HANDLE_HELD, HANDLE_HELD + "$__fh.Dispose();$__fh=$null;")
    console = subprocess.Popen(
        ["powershell", "-noprofile", "-nologo", "-command", "-"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=str(tmp_path),
        env={**os.environ, "TEMP": str(tmp_path), "TMP": str(tmp_path)},
    )
    try:
        console.stdin.write((script + "\r\nexit\r\n").encode("utf-8"))
        console.stdin.close()
        deadline = time.monotonic() + 120
        while not started.exists():
            assert console.poll() is None and time.monotonic() < deadline, "the dispatch never started"
            time.sleep(0.1)
        scope = _scope_of(scope_base, running)
        _age(scope, 2, tmp_path)
        marker = tmp_path / "next-ran"
        _assert_ran(_inner(marker), tmp_path, marker)
        assert not free.exists(), "the sweep must be active in this run"
        assert scope.exists(), "the running dispatch's scope must survive with its handle closed"
        _assert_ran(_inner(marker), tmp_path, marker, mutate=lambda s: _replaced(s, LIVE_CHECK, ""))
        assert not scope.exists(), "without the marker check the same scope is removed"
        release.write_text("go", encoding="ascii")
        out, err = console.communicate(timeout=120)
    finally:
        if console.poll() is None:
            console.kill()
            console.communicate()
    termination, code, body = port.parse_transcript(out, tag)
    assert (termination, code) == ("exited", 0), err.decode("utf-8", "replace")[-400:]
    assert b"A-DONE" in body
    assert not (tmp_path / (MARKER_PREFIX + running + ".pid")).exists()
