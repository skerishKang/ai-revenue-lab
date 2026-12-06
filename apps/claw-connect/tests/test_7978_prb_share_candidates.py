"""#7978 PR-B — the user session reports share units as candidates only.

The collector reads this user's own drive mappings, reduces each to the share
unit an owner may approve, and reports nothing else: no credential, no folder
listing, no local path. A failed or empty read is no candidate at all, which is
also what a signed-out session looks like.

The helper runs the read again on the 30-second tick it already has for update
notices and writes the list only when it changed. The file is UTF-8 so a Korean
share name survives PowerShell 5.1 and a cp949 console.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from claw_connect.user_helper_provisioning import (
    SHARE_CANDIDATES_MAX, SHARE_CANDIDATES_SCRIPT, read_share_candidates,
)
from claw_connect.user_helper_share_candidates import (
    SHARE_FILE_NAME, share_candidate_refresh, share_candidates_path,
    write_share_candidates,
)

SHELL = shutil.which("powershell")
windows_only = pytest.mark.skipif(sys.platform != "win32" or SHELL is None,
                                  reason="reads mappings with Windows PowerShell")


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
        return SimpleNamespace(returncode=0, stdout=b"Q:=//fileserver/share\n")

    monkeypatch.setattr(provisioning, "windows_powershell_executable",
                        lambda: "C:/Windows/System32/WindowsPowerShell/v1.0/powershell.exe")
    monkeypatch.setattr(provisioning, "_default_run", output)
    assert provisioning.collect_share_candidates() == ["Q:=//fileserver/share"]
    assert seen and seen[0][-2] == "-Command"


# -- the file the helper refreshes on its existing notice tick -------------------

def test_the_refresh_writes_once_and_only_when_the_list_changes(tmp_path):
    target = tmp_path / "Padiem" / SHARE_FILE_NAME
    reads = [["Z:=//fileserver/sharename"]]
    refresh = share_candidate_refresh(read=lambda: reads[0], path=target)
    assert refresh() is True
    first = target.read_bytes()
    assert json.loads(first.decode("utf-8"))["share_candidates"] == reads[0]
    assert refresh() is False
    assert target.read_bytes() == first

    # A different order is the same list; an added or removed drive is not.
    reads[0] = ["Z:=//fileserver/sharename", "Y:=//fileserver/other"]
    assert refresh() is True
    reads[0] = ["Y:=//fileserver/other", "Z:=//fileserver/sharename"]
    assert refresh() is False
    reads[0] = ["Z:=//fileserver/sharename", "X:=//fileserver/new"]
    assert refresh() is True
    reads[0] = ["Z:=//fileserver/sharename"]
    assert refresh() is True


def test_a_korean_share_name_is_stored_as_its_utf8_bytes(tmp_path):
    target = tmp_path / "Padiem" / SHARE_FILE_NAME
    unit = "Z:=//fileserver/한글공유"
    assert write_share_candidates(target, [unit]) is True
    raw = target.read_bytes()
    assert "한글공유".encode("utf-8") in raw
    assert json.loads(raw.decode("utf-8"))["share_candidates"] == [unit]
    # Rewriting the same list leaves the bytes alone.
    before = target.read_bytes()
    assert write_share_candidates(target, [unit]) is False
    assert target.read_bytes() == before


def test_a_failed_read_keeps_the_previous_file_and_never_raises(tmp_path):
    target = tmp_path / "Padiem" / SHARE_FILE_NAME

    def broken():
        raise OSError("synthetic read failure")

    assert share_candidate_refresh(read=broken, path=target)() is False
    assert not target.exists()
    assert share_candidate_refresh(read=lambda: ["Z:=//fileserver/share"],
                                   path=target)() is True
    before = target.read_bytes()
    assert share_candidate_refresh(read=broken, path=target)() is False
    assert target.read_bytes() == before


def test_the_background_tick_never_blocks_and_never_overlaps(tmp_path):
    target = tmp_path / "Padiem" / SHARE_FILE_NAME
    entered, release = threading.Event(), threading.Event()

    def slow():
        entered.set()
        assert release.wait(5)
        return ["Z:=//fileserver/share"]

    refresh = share_candidate_refresh(read=slow, path=target, background=True)
    assert refresh() is True
    assert entered.wait(2)
    assert refresh() is False  # one read at a time
    release.set()
    for _ in range(200):
        if target.exists():
            break
        time.sleep(0.01)
    assert json.loads(target.read_text(encoding="utf-8"))["share_candidates"] == [
        "Z:=//fileserver/share"]


def test_the_file_lives_under_the_users_local_appdata(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert share_candidates_path() == tmp_path / "Padiem" / SHARE_FILE_NAME


@windows_only
def test_real_powershell_5_keeps_a_korean_share_name_byte_for_byte():
    # The production script declares its own output encoding; without it a Korean
    # console writes cp949 bytes and the UTF-8 decode cannot recover the name.
    assert "[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false);" in SHARE_CANDIDATES_SCRIPT
    line = ("Write-Output ('Z:=' + [char]92 + [char]92 + 'fileserver' + [char]92 + "
            "[char]0xD55C + [char]0xAE00 + [char]0xACF5 + [char]0xC720)")
    script = "[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false);" + line

    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

    def run(argv, **kwargs):
        return subprocess.run([*argv[:-1], script], capture_output=True,
                              text=False, timeout=30, creationflags=flags)

    # The helper is windowed: prove the encoding survives with no console at all.
    assert read_share_candidates(run, SHELL) == ["Z:=//fileserver/한글공유"]
    # The production script itself runs in this PowerShell without a failure.
    done = subprocess.run([SHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy",
                           "Bypass", "-Command", SHARE_CANDIDATES_SCRIPT],
                          capture_output=True, text=False, timeout=30,
                          creationflags=flags)
    assert done.returncode == 0
