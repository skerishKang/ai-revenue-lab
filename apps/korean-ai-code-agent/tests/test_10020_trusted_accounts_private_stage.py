"""#10020 — a named trusted account is not "another account" for the private staging checks.

The checks of #10013 (dispatch file lane) and #9994 (browser staging) walk the
profile of the executing account top-down and refuse any write right held by
another principal.  One PC shared by two local accounts of the same person
grants that other account the same profile rights, so both lanes refused every
command there.  The deployment setting names those accounts; without it
nothing changes, and an account not named there is refused exactly as before.
"""
from __future__ import annotations

import base64
import os
from pathlib import Path
import secrets
import shutil
import sys
from uuid import uuid4

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from kagent import local_agent_meshcentral_command_port as port
from kagent import local_agent_meshcentral_private_stage as private_stage
from kagent import local_agent_meshcentral_staged_command as staged
from _powershell_console import run_console

WINDOWS = pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell and NTFS ACLs")
#: One principal the policy never trusts on its own, standing in for the other local account.
OTHER_ACCOUNT = "S-1-5-11"
#: A well-known group that is not the executing account and is not named by the setting.
NOT_NAMED = "S-1-5-32-546"
SETTING = private_stage.TRUSTED_ACCOUNTS_ENV
UNRESOLVED_NAME = "NO-SUCH-PC\\no-such-user"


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


class _Profile:
    """One fixture profile: ``parent`` grants ``OTHER_ACCOUNT`` a write right."""

    def __init__(self, root: Path, parent: Path, child: Path):
        self.root = root
        self.parent = parent
        self.child = child

    @property
    def swapped(self) -> Path:
        """The same path reached through a directory junction: a swap the policy must refuse."""
        return self.root / "alias" / "child"


@pytest.fixture
def other_account_profile(tmp_path):
    """A profile-like tree at the system drive root whose parent names another account.

    It is not placed under a real profile: the PC this runs on may already carry
    the second account that #10020 is about, which would refuse there regardless.
    """
    drive = Path(os.environ.get("SystemDrive", "C:") + "\\")
    root = drive / ("padiem-private-stage-" + uuid4().hex[:12])
    parent = root / "parent"
    child = parent / "child"
    try:
        child.mkdir(parents=True)
    except OSError as failed:
        pytest.skip(f"no writable directory at the system drive root: {failed}")
    grant = (
        "$ErrorActionPreference='Stop';$p=" + _ps_quote(parent) + ";"
        "$a=[IO.Directory]::GetAccessControl($p);"
        "$s=[Security.Principal.SecurityIdentifier]::new('" + OTHER_ACCOUNT + "');"
        "$a.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($s,64,'Allow'));"
        "[IO.Directory]::SetAccessControl($p,$a);'ok'"
    )
    completed = run_console(grant, tmp_path)
    assert completed.stdout.strip() == b"ok"
    alias = root / "alias"
    made = run_console(
        "$null=New-Item -ItemType Junction -Path " + _ps_quote(alias)
        + " -Target " + _ps_quote(parent), tmp_path)
    assert made.stdout.strip() == b""
    assert os.lstat(root / "alias").st_file_attributes & 0x400  # FILE_ATTRIBUTE_REPARSE_POINT
    profile = _Profile(root, parent, child)
    yield profile
    junction = root / "alias"
    if junction.exists():
        junction.rmdir()  # The junction itself, never its target tree.
    _remove_tree(root)


def _command_lane(tmp_path, base: Path, monkeypatch) -> str:
    """Run the dispatch file lane against ``base``; return its verdict word."""
    monkeypatch.setattr(private_stage, "PRIVATE_BASE", "$base=" + _ps_quote(base) + ";")
    dispatch_id = "dsp_" + uuid4().hex
    tag = dispatch_id + ":" + uuid4().hex[:16]
    script = port._file_dispatch_console_script(
        "Write-Output 'LANE-RAN'", dispatch_id, "fixture-host", envelope_tag=tag)
    termination, code, body = port.parse_transcript(run_console(script, tmp_path).stdout, tag)
    assert termination == "exited"
    if body == port.FILE_DISPATCH_ERROR.encode("ascii"):
        return "refused"
    assert code == 0 and b"LANE-RAN" in body
    return "allowed"


def _browser_lane(tmp_path, base: Path, monkeypatch) -> str:
    """Run the browser staging round against ``base``; return its verdict word."""
    monkeypatch.setattr(staged, "_BROWSER_BASE", "$base=" + _ps_quote(base) + ";")
    token = secrets.token_urlsafe(16)
    prepared = run_console(staged._browser_prepare(token), tmp_path)
    reply = prepared.stdout.decode("utf-8", "replace").strip()
    if reply == staged.STAGE_OK + "scope":
        removed = run_console(staged._browser_remove(token, 0), tmp_path)
        assert removed.stdout.decode("utf-8", "replace").strip() == staged.STAGE_OK + "removed"
        return "allowed"
    assert reply == staged.STAGE_ERROR + "scope"
    return "refused"


def test_empty_setting_is_the_policy_of_today():
    assert private_stage.trusted_accounts({}) == ()
    assert private_stage.private_policy_for_deployment({}) == private_stage.PRIVATE_POLICY
    assert private_stage.private_policy_for_deployment({SETTING: " , "}) == private_stage.PRIVATE_POLICY


@pytest.mark.parametrize("raw, expected", [
    ("S-1-5-11", ("S-1-5-11",)),
    (" S-1-5-11 , S-1-5-11 ", ("S-1-5-11",)),
    ("S-1-5-11,,S-1-5-32-546", ("S-1-5-11", "S-1-5-32-546")),
])
def test_named_sids_are_read_in_order_without_repeats(raw, expected):
    assert private_stage.trusted_accounts({SETTING: raw}) == expected


def test_named_sid_joins_the_trusted_principals_only():
    policy = private_stage.private_policy((OTHER_ACCOUNT,))
    assert policy != private_stage.PRIVATE_POLICY
    head = "$trusted=@($sid,'S-1-5-18','S-1-5-32-544',"
    trusted = head + "'S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464','" + OTHER_ACCOUNT + "');"
    assert trusted in policy
    # Only that list changed: the rest of the policy is byte for byte the same.
    assert policy.replace(",'" + OTHER_ACCOUNT + "'", "") == private_stage.PRIVATE_POLICY


def test_unresolved_entry_is_ignored_and_logged_without_its_value(capsys):
    assert private_stage.trusted_accounts({SETTING: UNRESOLVED_NAME + "," + OTHER_ACCOUNT}) == (OTHER_ACCOUNT,)
    logged = capsys.readouterr().err
    assert "trusted_account_ignored position=0" in logged
    assert UNRESOLVED_NAME not in logged and "no-such-user" not in logged


def test_text_that_is_no_account_never_reaches_the_policy():
    raw = "'); throw 'injected"
    assert private_stage.trusted_accounts({SETTING: raw}) == ()
    assert "injected" not in private_stage.private_policy_for_deployment({SETTING: raw})
    assert private_stage.private_policy((raw,)) == private_stage.PRIVATE_POLICY


@WINDOWS
def test_account_name_of_this_user_resolves_to_its_sid(tmp_path):
    name = os.environ["COMPUTERNAME"] + "\\" + os.environ["USERNAME"]
    resolved = private_stage.trusted_accounts({SETTING: name})
    current = run_console(
        "[Security.Principal.WindowsIdentity]::GetCurrent().User.Value", tmp_path
    ).stdout.decode("ascii").strip()
    assert resolved == (current,)


def test_both_lanes_embed_the_same_policy(monkeypatch):
    monkeypatch.setenv(SETTING, OTHER_ACCOUNT)
    expected = private_stage.private_policy_for_deployment()
    assert OTHER_ACCOUNT in expected
    dispatch_id = "dsp_" + "cd34" * 8
    command = port._file_dispatch_console_script("whoami", dispatch_id, "fixture-host")
    assert expected in command
    assert expected in staged._browser_prepare(secrets.token_urlsafe(16))
    monkeypatch.delenv(SETTING)
    assert private_stage.PRIVATE_POLICY in port._file_dispatch_console_script(
        "whoami", dispatch_id, "fixture-host")
    assert private_stage.PRIVATE_POLICY in staged._browser_prepare(secrets.token_urlsafe(16))


@WINDOWS
@pytest.mark.parametrize("setting, swapped, expected", [
    ("", False, "refused"),               # 빈 목록이면 거부
    (OTHER_ACCOUNT, False, "allowed"),    # 목록에 있으면 허용
    (NOT_NAMED, False, "refused"),        # 목록에 없는 계정이면 거부
    (OTHER_ACCOUNT, True, "refused"),     # 바꿔치기는 목록과 상관없이 거부
])
def test_both_lanes_reach_the_same_verdict(
    other_account_profile, tmp_path, monkeypatch, setting, swapped, expected,
):
    monkeypatch.setenv(SETTING, setting)
    base = other_account_profile.swapped if swapped else other_account_profile.child
    assert _command_lane(tmp_path, base, monkeypatch) == expected
    assert _browser_lane(tmp_path, base, monkeypatch) == expected


@WINDOWS
def test_disk_swap_is_refused_even_when_the_account_is_named(other_account_profile, tmp_path, monkeypatch):
    """The named account passes the profile check; a swapped script is still refused."""
    monkeypatch.setenv(SETTING, OTHER_ACCOUNT)
    monkeypatch.setattr(private_stage, "PRIVATE_BASE", "$base=" + _ps_quote(other_account_profile.child) + ";")
    marker = tmp_path / "swapped-ran"
    swapped = (
        "Set-Content -LiteralPath " + _ps_quote(marker) + " -Value swapped\n"
        "Write-Output 'SWAPPED-RAN'\n"
    ).encode("utf-8-sig")
    injection = "[IO.File]::WriteAllBytes($__fp,[Convert]::FromBase64String('" + \
        base64.b64encode(swapped).decode("ascii") + "'));"
    dispatch_id = "dsp_" + uuid4().hex
    tag = dispatch_id + ":" + uuid4().hex[:16]
    script = port._file_dispatch_console_script("Write-Output 'ORIGINAL'", dispatch_id, "fixture-host",
                                                envelope_tag=tag)
    needle = "}finally{$f.Dispose()};"
    assert script.count(needle) == 1
    script = script.replace(needle, needle + injection, 1)
    termination, code, body = port.parse_transcript(run_console(script, tmp_path).stdout, tag)
    assert (termination, code) == ("exited", 1)
    assert body == port.FILE_DISPATCH_ERROR.encode("ascii")
    assert not marker.exists()
