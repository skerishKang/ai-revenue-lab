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
import re
import secrets
import shutil
import subprocess
import sys
from types import SimpleNamespace
from uuid import uuid4

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from kagent import local_agent_meshcentral_command_port as port
from kagent import local_agent_meshcentral_private_stage as private_stage
from kagent import local_agent_meshcentral_staged_command as staged
import _powershell_console as console
from _powershell_console import run_console

WINDOWS = pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell and NTFS ACLs")
#: The machine part of the synthetic local accounts below. No PC has it, and an ACE may
#: still name an account of it, so nothing here depends on the accounts of the test PC.
MACHINE = "S-1-5-21-1111111111-2222222222-3333333333-"
#: One ordinary account the policy never trusts on its own, standing in for the other
#: local account of the same person.
OTHER_ACCOUNT = MACHINE + "1001"
#: Another ordinary account that is not the one granted on the fixture profile.
NOT_NAMED = MACHINE + "1002"
#: Everyone, Authenticated Users and Users: one server line naming any of them would
#: switch the ancestor check off on every PC, so they are never trusted (#10020 review).
GROUP_SIDS = ("S-1-1-0", "S-1-5-11", "S-1-5-32-545")
SETTING = private_stage.TRUSTED_ACCOUNTS_ENV
UNRESOLVED_NAME = "NO-SUCH-PC\\no-such-user"
#: Two node ids no PC has, in the shape the command port sends as ``--id``.
DEVICE = "fixture$pc$A1"
OTHER_DEVICE = "fixture$pc$B2"
#: One entry per PC: the account named for one PC must never reach the other.
PER_DEVICE = DEVICE + "=" + OTHER_ACCOUNT + "," + OTHER_DEVICE + "=" + NOT_NAMED
#: A PC as a pairing link may name it (#5172 composed form, default domain): the direct path
#: (#9124) finds the PC by this link text, and the dispatch's node_ref is the same text.
DIRECT_NODE = "node//" + "Fx$9@" * 12 + "Abcd"
DISPATCH = "dsp_" + "ef56" * 8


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


def _grant(path: Path, sid: str, tmp_path) -> None:
    """Give ``sid`` FILE_DELETE_CHILD on ``path`` alone: a write right the policy checks."""
    grant = (
        "$ErrorActionPreference='Stop';$p=" + _ps_quote(path) + ";"
        "$a=[IO.Directory]::GetAccessControl($p);"
        "$s=[Security.Principal.SecurityIdentifier]::new('" + sid + "');"
        "$a.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($s,64,'Allow'));"
        "[IO.Directory]::SetAccessControl($p,$a);'ok'"
    )
    assert run_console(grant, tmp_path).stdout.strip() == b"ok"


@pytest.fixture
def other_account_profile(tmp_path):
    """A profile-like tree at the system drive root whose parent names another account.

    It is not placed under a real profile: the PC this runs on may already carry
    the second account that #10020 is about, which would refuse there regardless.
    A new folder at the drive root inherits a modify right for every signed-in user
    (Authenticated Users), so the root gets a protected DACL holding only the
    principals the policy already trusts; the one account granted on ``parent`` is
    then the only difference the policy can see.
    """
    drive = Path(os.environ.get("SystemDrive", "C:") + "\\")
    root = drive / ("padiem-private-stage-" + uuid4().hex[:12])
    parent = root / "parent"
    child = parent / "child"
    try:
        root.mkdir()
    except OSError as failed:
        pytest.skip(f"no writable directory at the system drive root: {failed}")
    try:
        protect = (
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
        assert run_console(protect, tmp_path).stdout.strip() == b"ok"
        child.mkdir(parents=True)
        _grant(parent, OTHER_ACCOUNT, tmp_path)
        alias = root / "alias"
        made = run_console(
            "$null=New-Item -ItemType Junction -Path " + _ps_quote(alias)
            + " -Target " + _ps_quote(parent), tmp_path)
        assert made.stdout.strip() == b""
        assert os.lstat(root / "alias").st_file_attributes & 0x400  # FILE_ATTRIBUTE_REPARSE_POINT
        yield _Profile(root, parent, child)
    finally:
        junction = root / "alias"
        if os.path.lexists(junction):
            junction.rmdir()  # The junction itself, never its target tree.
        _remove_tree(root)


def _command_lane(tmp_path, base: Path, monkeypatch, node_ref=None) -> str:
    """Run the dispatch file lane against ``base``; return its verdict word."""
    monkeypatch.setattr(private_stage, "PRIVATE_BASE", "$base=" + _ps_quote(base) + ";")
    dispatch_id = "dsp_" + uuid4().hex
    tag = dispatch_id + ":" + uuid4().hex[:16]
    script = port._file_dispatch_console_script(
        "Write-Output 'LANE-RAN'", dispatch_id, "fixture-host", envelope_tag=tag, node_ref=node_ref)
    termination, code, body = port.parse_transcript(run_console(script, tmp_path).stdout, tag)
    assert termination == "exited"
    if body == port.FILE_DISPATCH_ERROR.encode("ascii"):
        return "refused"
    assert code == 0 and b"LANE-RAN" in body
    return "allowed"


def _browser_lane(tmp_path, base: Path, monkeypatch, node_ref=None) -> str:
    """Run the browser staging round against ``base``; return its verdict word."""
    monkeypatch.setattr(staged, "_BROWSER_BASE", "$base=" + _ps_quote(base) + ";")
    token = secrets.token_urlsafe(16)
    prepared = run_console(staged._browser_prepare(token, node_ref), tmp_path)
    reply = prepared.stdout.decode("utf-8", "replace").strip()
    if reply == staged.STAGE_OK + "scope":
        removed = run_console(staged._browser_remove(token, 0, node_ref), tmp_path)
        assert removed.stdout.decode("utf-8", "replace").strip() == staged.STAGE_OK + "removed"
        return "allowed"
    assert reply == staged.STAGE_ERROR + "scope"
    return "refused"


def test_empty_setting_is_the_policy_of_today():
    assert private_stage.trusted_accounts({}) == ()
    assert private_stage.private_policy_for_deployment({}) == private_stage.PRIVATE_POLICY
    assert private_stage.private_policy_for_deployment({SETTING: " , "}) == private_stage.PRIVATE_POLICY


@pytest.mark.parametrize("raw, expected", [
    (OTHER_ACCOUNT, (OTHER_ACCOUNT,)),
    (" " + OTHER_ACCOUNT + " , " + OTHER_ACCOUNT + " ", (OTHER_ACCOUNT,)),
    (OTHER_ACCOUNT + ",," + NOT_NAMED, (OTHER_ACCOUNT, NOT_NAMED)),
])
def test_named_sids_are_read_in_order_without_repeats(raw, expected):
    assert private_stage.trusted_accounts({SETTING: raw}) == expected


def test_group_sids_are_refused_and_only_their_position_is_logged(capsys):
    raw = ",".join(GROUP_SIDS)
    assert private_stage.trusted_accounts({SETTING: raw}) == ()
    assert private_stage.private_policy_for_deployment({SETTING: raw}) == private_stage.PRIVATE_POLICY
    logged = capsys.readouterr().err
    for position in range(len(GROUP_SIDS)):
        assert f"trusted_account_ignored position={position}" in logged
    assert "S-1-" not in logged
    # The policy drops them as well, whoever calls it.
    assert private_stage.private_policy(GROUP_SIDS) == private_stage.PRIVATE_POLICY


def test_a_group_next_to_an_account_leaves_only_the_account():
    raw = ",".join((*GROUP_SIDS, OTHER_ACCOUNT))
    assert private_stage.trusted_accounts({SETTING: raw}) == (OTHER_ACCOUNT,)
    policy = private_stage.private_policy_for_deployment({SETTING: raw})
    assert all("'" + sid + "'" not in policy for sid in ("S-1-1-0", "S-1-5-11", "S-1-5-32-545"))
    assert policy == private_stage.private_policy((OTHER_ACCOUNT,))


@pytest.mark.parametrize("rid", ["500", "501", "503", "513", "999"])
def test_built_in_account_rids_are_refused(rid):
    sid = MACHINE + rid
    assert private_stage.trusted_accounts({SETTING: sid}) == ()
    assert private_stage.private_policy((sid,)) == private_stage.PRIVATE_POLICY


@pytest.mark.parametrize("rid", ["1000", "1001", "4294967295"])
def test_ordinary_account_rids_are_trusted(rid):
    sid = MACHINE + rid
    assert private_stage.trusted_accounts({SETTING: sid}) == (sid,)
    assert ",'" + sid + "');" in private_stage.private_policy((sid,))


@pytest.mark.parametrize("sid", [
    "S-1-5-21-1111111111-2222222222-1001",                 # two machine parts
    "S-1-5-21-1111111111-2222222222-3333333333-4-1001",    # four machine parts
    "S-1-5-80-1111111111-2222222222-3333333333-1001",      # a service SID
    "S-1-5-32-1001",                                        # a built-in domain alias
    "s-1-5-21-1111111111-2222222222-3333333333-1001",      # not as Windows prints it
])
def test_other_sid_shapes_are_refused(sid):
    assert private_stage.trusted_accounts({SETTING: sid}) == ()
    assert private_stage.private_policy((sid,)) == private_stage.PRIVATE_POLICY


@pytest.mark.parametrize("sid", [
    MACHINE + "\uff11\uff10\uff10\uff11",                          # full-width RID 1001
    MACHINE + "\u0661\u0660\u0660\u0661",                          # Arabic-Indic RID 1001
    MACHINE + "\u06f1\u06f0\u06f0\u06f1",                          # extended Arabic-Indic
    "S-1-5-21-\uff11\uff11-2222222222-3333333333-1001",             # full-width machine part
    "S-1-5-21-1111111111-\u0662\u0662-3333333333-1001",             # Arabic-Indic machine part
])
def test_non_ascii_digits_are_refused(sid):
    # int() reads these digits, so only the ASCII-only pattern keeps them out.
    assert int("\uff11\uff10\uff10\uff11") == 1001 and int("\u0661\u0660\u0660\u0661") == 1001
    assert private_stage.trusted_accounts({SETTING: sid}) == ()
    assert private_stage.private_policy((sid,)) == private_stage.PRIVATE_POLICY


def test_named_sid_joins_the_trusted_principals_only():
    policy = private_stage.private_policy((OTHER_ACCOUNT,))
    assert policy != private_stage.PRIVATE_POLICY
    head = "$trusted=@($sid,'S-1-5-18','S-1-5-32-544',"
    trusted = head + "'S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464','" + OTHER_ACCOUNT + "');"
    assert trusted in policy
    # Only that list changed: the rest of the policy is byte for byte the same.
    assert policy.replace(",'" + OTHER_ACCOUNT + "'", "") == private_stage.PRIVATE_POLICY


def test_name_entry_is_ignored_and_logged_without_its_value(capsys):
    assert private_stage.trusted_accounts({SETTING: UNRESOLVED_NAME + "," + OTHER_ACCOUNT}) == (OTHER_ACCOUNT,)
    logged = capsys.readouterr().err
    assert "trusted_account_ignored position=0" in logged
    assert UNRESOLVED_NAME not in logged and "no-such-user" not in logged


def test_text_that_is_no_account_never_reaches_the_policy():
    raw = "'); throw 'injected"
    assert private_stage.trusted_accounts({SETTING: raw}) == ()
    assert "injected" not in private_stage.private_policy_for_deployment({SETTING: raw})
    assert private_stage.private_policy((raw,)) == private_stage.PRIVATE_POLICY


@pytest.mark.parametrize("name", [
    # On Windows this is the account running the test: a name lookup would find it.
    os.environ.get("COMPUTERNAME", "PADIEM-PC") + "\\" + (os.environ.get("USERNAME") or "padiem"),
    ".\\Administrator",
    "padiem-user@example.test",
    "Everyone",
])
def test_account_names_are_ignored_never_resolved(name, capsys):
    # The setting is read on the server, so a name could only resolve against the server.
    assert not hasattr(private_stage, "_lookup_sid")
    assert private_stage.trusted_accounts({SETTING: name}) == ()
    assert private_stage.private_policy_for_deployment({SETTING: name}) == private_stage.PRIVATE_POLICY
    logged = capsys.readouterr().err
    assert "trusted_account_ignored position=0" in logged
    assert name not in logged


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


@pytest.mark.parametrize("node, expected", [
    (DEVICE, (OTHER_ACCOUNT,)),
    (OTHER_DEVICE, (NOT_NAMED,)),
    (" " + DEVICE + "\n", (OTHER_ACCOUNT,)),  # the command port sends it stripped as --id
])
def test_a_device_entry_counts_only_on_its_own_device(node, expected):
    assert private_stage.trusted_accounts({SETTING: PER_DEVICE}, node) == expected
    assert private_stage.private_policy_for_deployment({SETTING: PER_DEVICE}, node) == \
        private_stage.private_policy(expected)


@pytest.mark.parametrize("node", [
    None, "", "fixture$pc$C3", DEVICE.upper(), DEVICE[:-1], DEVICE + "0", DEVICE + "=" + OTHER_ACCOUNT,
])
def test_an_entry_for_another_device_leaves_the_policy_of_today(node):
    # Byte for byte the policy with nothing configured: no other PC's account mixes in.
    raw = DEVICE + "=" + OTHER_ACCOUNT
    assert private_stage.trusted_accounts({SETTING: raw}, node) == ()
    assert private_stage.private_policy_for_deployment({SETTING: raw}, node) == private_stage.PRIVATE_POLICY


def test_a_bare_sid_counts_on_every_device_and_is_reported_once(monkeypatch, capsys):
    monkeypatch.setattr(private_stage, "_legacy_reported", False)
    raw = OTHER_ACCOUNT + "," + DEVICE + "=" + NOT_NAMED
    for node in (DEVICE, OTHER_DEVICE, None, DEVICE):
        expected = (OTHER_ACCOUNT, NOT_NAMED) if node == DEVICE else (OTHER_ACCOUNT,)
        assert private_stage.trusted_accounts({SETTING: raw}, node) == expected
        assert private_stage.private_policy_for_deployment({SETTING: raw}, node) == \
            private_stage.private_policy(expected)
    logged = capsys.readouterr().err
    assert logged.count("trusted_account_legacy_format") == 1
    assert "trusted_account_legacy_format positions=0 fix=prefix_node_id" in logged
    assert "S-1-" not in logged and DEVICE not in logged
    assert "trusted_account_ignored" not in logged


def test_entries_with_a_node_id_are_not_reported_as_the_first_format(monkeypatch, capsys):
    monkeypatch.setattr(private_stage, "_legacy_reported", False)
    assert private_stage.trusted_accounts({SETTING: PER_DEVICE}, DEVICE) == (OTHER_ACCOUNT,)
    assert private_stage.trusted_accounts({SETTING: PER_DEVICE}, OTHER_DEVICE) == (NOT_NAMED,)
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize("device", [
    "fixture pc",        # a space
    "fixture'pc",        # a quote that would close a PowerShell literal
    "fixture);pc",       # statement separators
    "fixture/pc",        # a path separator outside the composed node/<domain>/<id> form
    "node/a/b/c",        # a second path separator inside it
    "fixture#pc",        # a character outside the PC identity grammar
    "fixture\u0661",     # an Arabic-Indic digit
    "fixture\uff21",     # a full-width letter
    "fixture=pc",        # a second separator
    "a" * 129,           # longer than a bare PC id
])
def test_a_node_id_with_other_characters_is_ignored(device, capsys):
    raw = device + "=" + OTHER_ACCOUNT
    assert private_stage.trusted_accounts({SETTING: raw}, device) == ()
    assert private_stage.private_policy_for_deployment({SETTING: raw}, device) == private_stage.PRIVATE_POLICY
    logged = capsys.readouterr().err
    assert "trusted_account_ignored position=0" in logged
    assert OTHER_ACCOUNT not in logged and device not in logged


@pytest.mark.parametrize("node, expected", [
    (DIRECT_NODE, (OTHER_ACCOUNT,)),
    (DIRECT_NODE[len("node//"):], (NOT_NAMED,)),  # the bare spelling is another entry
    ("node/other/" + DIRECT_NODE[len("node//"):], ()),
])
def test_a_composed_node_id_names_exactly_its_own_pc(node, expected):
    # A pairing link may hold the composed form, so a dispatch's node_ref may too (#5172).
    raw = DIRECT_NODE + "=" + OTHER_ACCOUNT + "," + DIRECT_NODE[len("node//"):] + "=" + NOT_NAMED
    assert private_stage.trusted_accounts({SETTING: raw}, node) == expected
    assert private_stage.private_policy_for_deployment({SETTING: raw}, node) == private_stage.private_policy(expected)


@pytest.mark.parametrize("sid", [
    *GROUP_SIDS, MACHINE + "500", MACHINE + "999", MACHINE + "\uff11\uff10\uff10\uff11",
    "s-1-5-21-1111111111-2222222222-3333333333-1001", UNRESOLVED_NAME, "", "'); throw 'injected",
])
def test_a_device_entry_keeps_every_sid_check(sid, capsys):
    raw = DEVICE + "=" + sid
    assert private_stage.trusted_accounts({SETTING: raw}, DEVICE) == ()
    assert private_stage.private_policy_for_deployment({SETTING: raw}, DEVICE) == private_stage.PRIVATE_POLICY
    assert "trusted_account_ignored position=0" in capsys.readouterr().err


def _lane_scripts(token: str, node_ref=None) -> list[str]:
    """The dispatch file script and every browser staging script, for one PC."""
    return [
        port._file_dispatch_console_script("whoami", DISPATCH, "fixture-host", node_ref=node_ref),
        staged._browser_prepare(token, node_ref),
        staged._browser_put(token, 0, "QQ==", 0, node_ref),
        staged._browser_loader(token, 1, 4, 4, 1, "0" * 64, node_ref),
        staged._browser_remove(token, 1, node_ref),
    ]


@pytest.mark.parametrize("setting", ["", " , ", OTHER_DEVICE + "=" + OTHER_ACCOUNT])
def test_without_an_entry_for_the_device_both_lanes_send_the_scripts_of_today(monkeypatch, setting):
    token = secrets.token_urlsafe(16)
    monkeypatch.delenv(SETTING, raising=False)
    today = _lane_scripts(token)
    monkeypatch.setenv(SETTING, setting)
    assert _lane_scripts(token, DEVICE) == today
    assert all(private_stage.PRIVATE_POLICY in script for script in today)


@pytest.mark.parametrize("node, expected", [
    (DEVICE, (OTHER_ACCOUNT,)),
    (OTHER_DEVICE, (NOT_NAMED,)),
    (None, ()),
])
def test_both_lanes_embed_the_policy_of_the_device_they_address(monkeypatch, node, expected):
    monkeypatch.setenv(SETTING, PER_DEVICE)
    policy = private_stage.private_policy(expected)
    for script in _lane_scripts(secrets.token_urlsafe(16), node):
        assert policy in script
        for sid in {OTHER_ACCOUNT, NOT_NAMED} - set(expected):
            assert sid not in script


def _fixture_port(run):
    return port.MeshCentralCliCommandPort(
        meshctrl_js="unused.js", url="wss://example.invalid", login_user="fixture",
        password_provider=lambda: "fixture", command_runner=run, host_tag="test",
    )


def test_the_command_port_sends_the_policy_of_the_pc_it_addresses(monkeypatch):
    monkeypatch.setenv(SETTING, PER_DEVICE)
    sent = []

    def run(argv, **_):
        sent.append(argv)
        return SimpleNamespace(returncode=0, stdout=b"")

    _fixture_port(run).run_command(
        node_ref=OTHER_DEVICE, command="whoami", dispatch_id=DISPATCH, deliver_as_file=True)
    (argv,) = sent
    assert argv[argv.index("--id") + 1] == OTHER_DEVICE
    wrapped = argv[argv.index("--run") + 1]
    assert private_stage.private_policy((NOT_NAMED,)) in wrapped
    assert OTHER_ACCOUNT not in wrapped


def test_a_direct_path_pc_keeps_its_entry_when_its_job_runs_on_the_mesh_path(monkeypatch):
    """#9124: the job the helper does not take runs on the Mesh path under the same node_ref.

    The queue gives the helper a job only where the link's mesh_node_id equals the dispatch's
    node_ref, so the PC the direct path knows is named by that text. The helper runs its own
    jobs without these checks; a user-mode job it leaves to the Mesh executor goes out as the
    file delivery below (the user-mode runner's call), and that PC's entry is the one applied.
    """
    monkeypatch.setenv(SETTING, DIRECT_NODE + "=" + OTHER_ACCOUNT + "," + DEVICE + "=" + NOT_NAMED)
    sent = []

    def run(argv, **_):
        sent.append(argv)
        return SimpleNamespace(returncode=0, stdout=b"")

    _fixture_port(run).run_command(
        node_ref=DIRECT_NODE, command="whoami", timeout_seconds=None, dispatch_id=DISPATCH,
        deliver_as_file=True)
    (argv,) = sent
    assert argv[argv.index("--id") + 1] == DIRECT_NODE
    wrapped = argv[argv.index("--run") + 1]
    assert private_stage.private_policy((OTHER_ACCOUNT,)) in wrapped
    assert NOT_NAMED not in wrapped


def test_every_browser_staging_round_carries_the_policy_of_the_pc_it_addresses(monkeypatch):
    monkeypatch.setenv(SETTING, PER_DEVICE)
    fixture = _fixture_port(lambda *_, **__: pytest.fail("a staged round reached the official client"))
    send = fixture.run_command
    rounds = []

    def staged_round(**kwargs):
        script = kwargs["command"]
        rounds.append((kwargs["node_ref"], script))
        if kwargs.get("browser_job_required"):  # the loader: a failed load, so the cleanup runs too
            return SimpleNamespace(termination="exited", exit_code=1, output=b"PADIEM_STAGE_ERROR:digest")
        ack = "removed" if "removed'" in script else re.search(r"'PADIEM_STAGE_OK:(\w+)'", script)[1]
        return SimpleNamespace(termination="exited", exit_code=0, output=("PADIEM_STAGE_OK:" + ack).encode("ascii"))

    monkeypatch.setattr(fixture, "run_command", staged_round)
    send(node_ref=DEVICE, command="Write-Output '" + "x" * 9000 + "'", dispatch_id=DISPATCH,
         browser_job_required=True, stage_oversize=True, session_lane=False, cancel_probe=lambda: False)
    policy = private_stage.private_policy((OTHER_ACCOUNT,))
    assert len(rounds) >= 4  # the scope, at least one piece, the loader and the cleanup
    assert "STAGE_OK:scope'" in rounds[0][1] and "removed'" in rounds[-1][1]
    for node, script in rounds:
        assert node == DEVICE
        assert policy in script and NOT_NAMED not in script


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
@pytest.mark.parametrize("setting, node, expected", [
    (DEVICE + "=" + OTHER_ACCOUNT, DEVICE, "allowed"),        # 맞는 기기에서만 허용
    (DEVICE + "=" + OTHER_ACCOUNT, OTHER_DEVICE, "refused"),  # 다른 기기에서는 거부
    (OTHER_DEVICE + "=" + OTHER_ACCOUNT, DEVICE, "refused"),  # 다른 기기 항목은 섞이지 않는다
    (OTHER_ACCOUNT, OTHER_DEVICE, "allowed"),                 # 옛 형식은 모든 기기에 적용
    (DIRECT_NODE + "=" + OTHER_ACCOUNT, DIRECT_NODE, "allowed"),                # node//<id> 링크 형식
    (DIRECT_NODE + "=" + OTHER_ACCOUNT, DIRECT_NODE[len("node//"):], "refused"),  # 다른 글자는 다른 PC
])
def test_both_lanes_trust_an_account_only_on_its_own_device(
    other_account_profile, tmp_path, monkeypatch, setting, node, expected,
):
    monkeypatch.setenv(SETTING, setting)
    base = other_account_profile.child
    assert _command_lane(tmp_path, base, monkeypatch, node) == expected
    assert _browser_lane(tmp_path, base, monkeypatch, node) == expected


@WINDOWS
def test_a_console_round_that_timed_out_never_answers_the_next_round(tmp_path, monkeypatch):
    """#10025 CI: a setup script that outlived its round answered the next test's round.

    The late answer (an exception about the first test's already removed folder) was read
    as the second test's result. A console whose round timed out is never used again.
    """
    monkeypatch.setattr(console, "_ROUND_SECONDS", 1)
    with pytest.raises(subprocess.TimeoutExpired):
        run_console("Start-Sleep -Seconds 3;[Console]::Error.WriteLine('late answer')", tmp_path)
    monkeypatch.setattr(console, "_ROUND_SECONDS", 30)
    assert run_console("'next round'", tmp_path).stdout.strip() == b"next round"


@WINDOWS
def test_a_named_group_does_not_lift_its_own_write_right(other_account_profile, tmp_path, monkeypatch):
    """Everyone may write on the parent; naming it next to the account changes nothing."""
    _grant(other_account_profile.parent, "S-1-1-0", tmp_path)
    monkeypatch.setenv(SETTING, OTHER_ACCOUNT + ",S-1-1-0")
    base = other_account_profile.child
    assert _command_lane(tmp_path, base, monkeypatch) == "refused"
    assert _browser_lane(tmp_path, base, monkeypatch) == "refused"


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
