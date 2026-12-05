"""#7978 PR-B — the user session reports share units as candidates only.

The collector reads this user's own drive mappings, reduces each to the share
unit an owner may approve, and reports nothing else: no credential, no folder
listing, no local path. A failed or empty read is no candidate at all, which is
also what a signed-out session looks like.
"""
from __future__ import annotations

from types import SimpleNamespace

from claw_connect.user_helper_provisioning import (
    SHARE_CANDIDATES_MAX, read_share_candidates,
)


def _run(stdout: str = "", code: int = 0):
    def run(argv, **kwargs):
        return SimpleNamespace(returncode=code, stdout=stdout, stderr="")
    return run


def test_mapped_letters_become_share_units_in_the_users_own_session():
    output = (
        "Z:=//fileserver/sharename\n"
        "Y:=//fileserver/sharename\n"
        "X:=//fileserver/other\n"
    )
    assert read_share_candidates(_run(output), "powershell") == [
        "Z:=//fileserver/sharename",
        "X:=//fileserver/other",
    ]
    # The read is one short, read-only PowerShell line in this session.
    calls = []
    read_share_candidates(lambda argv, **kw: (calls.append(argv),
                                              SimpleNamespace(returncode=0, stdout=""))[1],
                          "C:/Windows/System32/WindowsPowerShell/v1.0/powershell.exe")
    assert calls and calls[0][0].endswith("powershell.exe")
    assert "-NonInteractive" in calls[0] and "-Command" in calls[0]


def test_a_mapping_inside_a_share_names_the_share_and_anything_else_is_dropped():
    output = (
        "W:=//fileserver/sharename/team/docs\n"
        "C:=//fileserver\n"
        "V:=//srv/share/../elsewhere\n"
        "user:=//srv/share\n"
        "U:=C:/work\n"
        "\n"
    )
    assert read_share_candidates(_run(output), "powershell") == [
        "W:=//fileserver/sharename",
    ]


def test_no_read_no_mapping_or_a_failure_reports_no_candidate():
    assert read_share_candidates(_run(""), "powershell") == []
    assert read_share_candidates(_run("Z:=//fileserver/sharename", code=1), "powershell") == []

    def broken(argv, **kwargs):
        raise OSError("synthetic shell failure")

    assert read_share_candidates(broken, "powershell") == []
    assert len(read_share_candidates(
        _run("\n".join(f"{chr(65 + index)}:=//fileserver/share{index}"
                       for index in range(SHARE_CANDIDATES_MAX + 4))), "powershell")) == SHARE_CANDIDATES_MAX


def test_windows_and_linux_spellings_reduce_to_the_same_share_unit():
    output = (
        r"Z:=\\fileserver\sharename\team" + "\n"
        "Z:=//fileserver/sharename/other\n"
        "Y:=//FILESERVER/ShareName\n"
    )
    assert read_share_candidates(_run(output), "powershell") == [
        "Z:=//fileserver/sharename",
    ]


def test_collect_share_candidates_without_a_shell_reports_nothing(monkeypatch):
    from claw_connect import user_helper_provisioning as provisioning

    monkeypatch.setattr(provisioning, "windows_powershell_executable", lambda: None)
    assert provisioning.collect_share_candidates() == []


def test_collect_share_candidates_absorbs_a_failed_read(monkeypatch):
    from claw_connect import user_helper_provisioning as provisioning

    def broken(argv, **kwargs):
        raise OSError("synthetic shell failure")

    monkeypatch.setattr(provisioning, "windows_powershell_executable",
                        lambda: "C:/Windows/System32/WindowsPowerShell/v1.0/powershell.exe")
    monkeypatch.setattr(provisioning, "_default_run", broken)
    assert provisioning.collect_share_candidates() == []


def test_collect_share_candidates_reads_through_the_default_runner(monkeypatch):
    from claw_connect import user_helper_provisioning as provisioning
    seen = []

    def output(argv, **kwargs):
        seen.append(list(argv))
        return SimpleNamespace(returncode=0, stdout="Q:=//fileserver/share\n")

    monkeypatch.setattr(provisioning, "windows_powershell_executable",
                        lambda: "C:/Windows/System32/WindowsPowerShell/v1.0/powershell.exe")
    monkeypatch.setattr(provisioning, "_default_run", output)
    assert provisioning.collect_share_candidates() == ["Q:=//fileserver/share"]
    assert seen and seen[0][-2] == "-Command"
