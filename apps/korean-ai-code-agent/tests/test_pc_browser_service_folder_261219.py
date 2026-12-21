"""#10147 follow-up: the service-account browser folder is private to SYSTEM and Administrators."""
from __future__ import annotations

import os
from pathlib import Path
import sys

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
CLAW_CONNECT = REPO_ROOT / "apps" / "claw-connect"
if str(CLAW_CONNECT) not in sys.path:
    sys.path.insert(0, str(CLAW_CONNECT))

from claw_connect import user_helper_provisioning as provisioning  # noqa: E402
from kagent import pc_browser_tools  # noqa: E402
from kagent.pc_browser_tools import PcBrowserError  # noqa: E402

SYSTEM = "S-1-5-18"
ADMINISTRATORS = "S-1-5-32-544"
USERS = "S-1-5-32-545"
EVERYONE = "S-1-1-0"
USERS_ALIASES = {USERS, "BU"}
EVERYONE_ALIASES = {EVERYONE, "WD"}
OTHER = "S-1-5-21-1111111111-2222222222-3333333333-1002"
PRIVATE = "O:SYD:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)"
LOOSE = f"O:SYD:AI(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;0x1200a9;;;{USERS})"


class FakeSecurity:
    """Minimal stand-in for the Windows calls used by the folder lock."""

    def __init__(self, *, current: str = SYSTEM, descriptors: dict[str, str] | None = None,
                 links: set[str] | None = None, fail_set: bool = False) -> None:
        self.current = current
        self.descriptors = dict(descriptors or {})
        self.links = set(links or ())
        self.fail_set = fail_set
        self.calls: list[tuple[str, str, str]] = []

    def current_user_sid(self) -> str:
        return self.current

    def is_link(self, path: str) -> bool:
        return path in self.links

    def describe(self, path: str) -> str:
        return self.descriptors[path]

    def owner_sid(self, path: str) -> str:
        return provisioning.descriptor_facts(self.describe(path))[0]

    def canonical(self, sddl: str) -> str:
        return sddl

    def create_folder(self, path: str, sddl: str) -> None:
        os.mkdir(path)
        self.calls.append(("create_folder", path, sddl))
        self.descriptors[path] = sddl

    def set_access(self, path: str, sddl: str) -> None:
        self.calls.append(("set_access", path, sddl))
        if self.fail_set:
            raise OSError("synthetic set_access failure")
        owner = self.owner_sid(path)
        self.descriptors[path] = f"O:{owner}{sddl[sddl.index('D:'):]}"


def _accounts(security: FakeSecurity, path: Path) -> set[str]:
    return {account for account, _mask, _flags in
            provisioning.descriptor_facts(security.describe(str(path)))[2]}


def test_service_folder_is_created_for_system_and_administrators_only(tmp_path):
    target = tmp_path / "PadiemClaw"
    security = FakeSecurity()
    pc_browser_tools._secure_service_folder(target, security=security, current_sid=SYSTEM)
    assert security.calls == [("create_folder", str(target), PRIVATE)]
    assert target.is_dir()
    assert _accounts(security, target) == {SYSTEM, ADMINISTRATORS}
    assert not (_accounts(security, target) & {USERS, EVERYONE})


def test_existing_loose_folder_owned_by_trusted_account_is_tightened(tmp_path):
    target = tmp_path / "PadiemClaw"
    target.mkdir()
    security = FakeSecurity(descriptors={str(target): LOOSE})
    assert USERS in _accounts(security, target)
    pc_browser_tools._secure_service_folder(target, security=security, current_sid=SYSTEM)
    assert security.calls == [("set_access", str(target), PRIVATE)]
    assert _accounts(security, target) == {SYSTEM, ADMINISTRATORS}
    assert not (_accounts(security, target) & {USERS, EVERYONE})


def test_loose_folder_owned_by_another_account_is_refused_without_change(tmp_path):
    target = tmp_path / "PadiemClaw"
    target.mkdir()
    loose_foreign = f"O:{OTHER}D:AI(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;0x1200a9;;;{USERS})"
    security = FakeSecurity(descriptors={str(target): loose_foreign})
    with pytest.raises(PcBrowserError) as refused:
        pc_browser_tools._secure_service_folder(target, security=security, current_sid=SYSTEM)
    assert refused.value.code == "browser_unavailable"
    assert security.calls == []
    assert security.describe(str(target)) == loose_foreign


@pytest.mark.parametrize("shape", ["link", "file"])
def test_link_or_non_folder_service_path_is_refused(tmp_path, shape):
    target = tmp_path / "PadiemClaw"
    if shape == "link":
        target.mkdir()
    else:
        target.write_text("not a folder", encoding="utf-8")
    links = {str(target)} if shape == "link" else set()
    security = FakeSecurity(descriptors={str(target): PRIVATE}, links=links)
    with pytest.raises(PcBrowserError) as refused:
        pc_browser_tools._secure_service_folder(target, security=security, current_sid=SYSTEM)
    assert refused.value.code == "browser_unavailable"
    assert security.calls == []


def test_non_system_account_cannot_use_the_locked_service_folder(tmp_path):
    target = tmp_path / "PadiemClaw"
    security = FakeSecurity(current=OTHER)
    with pytest.raises(PcBrowserError) as refused:
        pc_browser_tools._secure_service_folder(target, security=security)
    assert refused.value.code == "browser_unavailable"
    assert security.calls == []


def test_failed_tightening_or_unverified_result_is_refused(tmp_path):
    target = tmp_path / "PadiemClaw"
    target.mkdir()
    failing = FakeSecurity(descriptors={str(target): LOOSE}, fail_set=True)
    with pytest.raises(PcBrowserError) as first:
        pc_browser_tools._secure_service_folder(target, security=failing, current_sid=SYSTEM)
    assert first.value.code == "browser_unavailable"

    class StuckLoose(FakeSecurity):
        def set_access(self, path: str, sddl: str) -> None:
            self.calls.append(("set_access", path, sddl))

    stuck = StuckLoose(descriptors={str(target): LOOSE})
    with pytest.raises(PcBrowserError) as second:
        pc_browser_tools._secure_service_folder(target, security=stuck, current_sid=SYSTEM)
    assert second.value.code == "browser_unavailable"
    assert _accounts(stuck, target) & {USERS}


def test_prepare_dirs_uses_locked_service_folders_and_leaves_user_path_unchanged(tmp_path, monkeypatch):
    program_data = tmp_path / "ProgramData"
    program_data.mkdir()
    monkeypatch.setenv("SystemRoot", str(tmp_path / "Windows"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Windows" / "System32" / "config" / "systemprofile" / "AppData" / "Local"))
    monkeypatch.setenv("ProgramData", str(program_data))
    secured: list[Path] = []

    def fake_secure(path: Path) -> None:
        secured.append(path)
        path.mkdir()

    monkeypatch.setattr(pc_browser_tools, "_secure_service_folder", fake_secure)
    pc_browser_tools._prepare_browser_dirs()
    root = program_data / "PadiemClaw"
    assert secured == [root, root / "browser-work-profile", root / "browser-output"]
    assert all(path.is_dir() for path in secured)

    local = tmp_path / "Users" / "member" / "AppData" / "Local"
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    secured.clear()
    monkeypatch.setattr(pc_browser_tools, "_secure_service_folder",
                        lambda path: pytest.fail("the user path must not call the service lock"))
    pc_browser_tools._prepare_browser_dirs()
    assert (local / "PadiemClaw" / "browser-work-profile").is_dir()
    assert (local / "PadiemClaw" / "browser-output").is_dir()
    assert secured == []


def _assert_private_windows(security, path: Path) -> None:
    owner, protected, entries = provisioning.descriptor_facts(security.describe(str(path)))
    assert owner in (SYSTEM, ADMINISTRATORS)
    assert protected is True
    assert entries == frozenset({
        (SYSTEM, 0x1F01FF, frozenset({"OI", "CI"})),
        (ADMINISTRATORS, 0x1F01FF, frozenset({"OI", "CI"})),
    })
    assert all(sid not in USERS_ALIASES | EVERYONE_ALIASES for sid, _mask, _flags in entries)


@pytest.mark.skipif(sys.platform != "win32", reason="real Windows ACL APIs are only available on Windows")
def test_real_windows_service_folder_is_private_and_repairs_loose_folder(tmp_path):
    security = provisioning.WindowsSecurity()
    me = security.current_user_sid()
    program_data = tmp_path / "ProgramData"
    program_data.mkdir()
    root = program_data / "PadiemClaw"
    profile = root / "browser-work-profile"
    loose = program_data / "LooseBrowser"
    created = [profile, root, loose]
    try:
        pc_browser_tools._secure_service_folder(root, current_sid=SYSTEM)
        _assert_private_windows(security, root)
        pc_browser_tools._secure_service_folder(profile, current_sid=SYSTEM)
        _assert_private_windows(security, profile)

        security.create_folder(
            str(loose),
            f"O:{SYSTEM}D:AI(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;0x1200a9;;;{USERS})",
        )
        before = provisioning.descriptor_facts(security.describe(str(loose)))[2]
        assert any(sid in USERS_ALIASES for sid, _mask, _flags in before)
        pc_browser_tools._secure_service_folder(loose, current_sid=SYSTEM)
        _assert_private_windows(security, loose)
    finally:
        for target in created:
            if os.path.lexists(target):
                try:
                    security.set_access(str(target), f"O:{me}D:P(A;OICI;FA;;;{me})")
                except OSError:
                    pass
