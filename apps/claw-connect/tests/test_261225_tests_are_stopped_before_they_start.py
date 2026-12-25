"""A test that would change a real scheduled task, service or install folder is stopped before it does anything.

The gate inside a test's PowerShell (test_261225_tests_cannot_change_real_tasks.py) is the second guard. The first
one is here: what a test is about to start, and what it is about to write, is looked at before it happens. No real
name is tried below. Where the guard has to take a name or a folder for a real one, the test tells it so for that
test only, with a temporary name and a folder of its own.
"""
from __future__ import annotations

import base64
import os
import shutil
import subprocess
import uuid
from pathlib import Path

import pytest

import real_pc_gate as gate
import real_pc_guard as guard
from real_pc_trial import SECONDS, SHELL, not_a_tests_name, shell, temporary, windows_only


@pytest.fixture
def made_up_real(monkeypatch) -> str:
    """A temporary name that the guard is told is a real task, and a real service named after it."""
    name = not_a_tests_name()
    monkeypatch.setattr(guard, "REAL_TASKS", (name,))
    monkeypatch.setattr(guard, "REAL_SERVICES", ("Padiem Guard Trial " + name,))
    return name


@pytest.fixture
def made_up_place(tmp_path, monkeypatch) -> Path:
    """A folder of the test's own that the guard is told is a real install folder. One file is already in it."""
    place = tmp_path / "ProgramData" / not_a_tests_name()
    place.mkdir(parents=True)
    (place / "kept.txt").write_text("kept", encoding="utf-8")
    monkeypatch.setattr(guard, "REAL_PLACES", (place,))
    return place


def _canary_script(folder: Path, body: str, encoding: str = "utf-8") -> tuple[Path, Path]:
    canary = folder / ("started-" + uuid.uuid4().hex + ".txt")
    script = folder / ("driver-" + uuid.uuid4().hex + ".ps1")
    script.write_text("[IO.File]::WriteAllText('" + str(canary) + "', 'started')\n" + body, encoding=encoding)
    return script, canary


@windows_only
def test_a_script_that_names_a_real_task_is_stopped_before_it_starts(tmp_path, made_up_real):
    for body in (gate.GATE + "function Stop-ScheduledTask { 'STAND-IN' }\nStop-ScheduledTask -TaskName '" + made_up_real + "'\n",
                 gate.GATE + "schtasks.exe /End /TN '\\Padiem\\" + made_up_real + "'\n",
                 gate.GATE + "Stop-Service -Name 'Padiem Guard Trial " + made_up_real + "'\n"):
        for encoding in ("utf-8", "utf-8-sig", "utf-16"):
            script, canary = _canary_script(tmp_path, body, encoding)
            with pytest.raises(guard.RealPcChangeRefused, match=gate.REFUSED):
                shell(script)
            assert not canary.exists()
    # The same script under a temporary name starts, and its stand-in answers.
    script, canary = _canary_script(tmp_path, gate.GATE + "function Stop-ScheduledTask { 'STAND-IN' }\n"
                                    "Stop-ScheduledTask -TaskName '" + temporary() + "'\n")
    assert "STAND-IN" in shell(script).stdout and canary.exists()


@windows_only
def test_a_script_without_the_gate_is_stopped_before_it_starts(tmp_path):
    change = "Stop-ScheduledTask -TaskName '" + temporary() + "'\n"
    script, canary = _canary_script(tmp_path, "function Stop-ScheduledTask { 'STAND-IN' }\n" + change)
    with pytest.raises(guard.RealPcChangeRefused, match="without the test gate"):
        shell(script)
    assert not canary.exists()
    # The change may sit in a script the started one names, wherever that one is, or in one handed to it.
    for folder in ("beside", "elsewhere"):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "part.ps1").write_text(change, encoding="utf-8")
    for body in (". (Join-Path $PSScriptRoot 'part.ps1')\n", ". $PSScriptRoot\\part.ps1\n",
                 ". '" + str(tmp_path / "elsewhere" / "part.ps1") + "'\n"):
        script, canary = _canary_script(tmp_path / "beside", body)
        with pytest.raises(guard.RealPcChangeRefused, match="without the test gate"):
            shell(script)
        assert not canary.exists()
    script, canary = _canary_script(tmp_path, "param([string] $Part)\n")
    with pytest.raises(guard.RealPcChangeRefused, match="without the test gate"):
        shell(script, str(tmp_path / "elsewhere" / "part.ps1"))
    assert not canary.exists()
    # With the gate at its head the same script starts, and the change it holds is refused inside.
    script, canary = _canary_script(tmp_path / "beside", gate.GATE + "try { . (Join-Path $PSScriptRoot 'part.ps1') }"
                                    " catch { Write-Output ('refused:' + $_.Exception.Message) }\n")
    assert "refused:" + gate.REFUSED in shell(script).stdout and canary.exists()


def _registers(name: str) -> str:
    return ("try { Register-ScheduledTask -TaskName '" + name + "' -Action (New-ScheduledTaskAction -Execute 'cmd.exe') }"
            " catch { Write-Output ('refused:' + $_.Exception.Message) }; "
            "Write-Output ('registered=' + @(Get-ScheduledTask -TaskName '" + name + "' -ErrorAction SilentlyContinue).Count)")


@windows_only
def test_a_command_text_gets_the_gate_and_one_that_names_a_real_task_does_not_start(made_up_real):
    text = _registers(temporary())
    for how in (["-Command", text], [text], ["-EncodedCommand", base64.b64encode(text.encode("utf-16-le")).decode("ascii")]):
        done = subprocess.run([SHELL, "-NoProfile", "-NonInteractive", *how], capture_output=True, text=True,
                              errors="replace", timeout=SECONDS)
        assert "refused:" + gate.REFUSED in done.stdout and "registered=0" in done.stdout, done.stdout + done.stderr
    with pytest.raises(guard.RealPcChangeRefused, match=made_up_real):
        subprocess.run([SHELL, "-NoProfile", "-Command", "Disable-ScheduledTask -TaskName '" + made_up_real + "'"],
                       capture_output=True, timeout=SECONDS)
    with pytest.raises(guard.RealPcChangeRefused, match=made_up_real):
        subprocess.run(["some-other-name", "-NoProfile", "-Command", "Disable-ScheduledTask -TaskName '" + made_up_real + "'"],
                       executable=SHELL, capture_output=True, timeout=SECONDS)
    with pytest.raises(guard.RealPcChangeRefused):
        subprocess.run(iter(["schtasks", "/End", "/TN", made_up_real]), capture_output=True, timeout=SECONDS)
    # A command text that changes no task and no service is handed on word for word.
    plain = [SHELL, "-NoProfile", "-Command", "Get-ScheduledTask -TaskName '" + made_up_real + "'"]
    assert guard.checked(plain) is plain


@windows_only
def test_lines_written_to_a_powershell_get_the_gate_and_ones_that_name_a_real_task_are_never_read(tmp_path, made_up_real):
    reads_lines = [SHELL, "-NoProfile", "-NonInteractive", "-Command", "-"]
    for lines in (_registers(temporary()) + "\n", (_registers(temporary()) + "\n").encode("utf-8")):
        done = subprocess.run(reads_lines, input=lines, capture_output=True, text=isinstance(lines, str), timeout=SECONDS)
        out = done.stdout if isinstance(done.stdout, str) else done.stdout.decode("utf-8", "replace")
        assert "refused:" + gate.REFUSED in out and "registered=0" in out, out
    canary = tmp_path / "read.txt"
    lines = "[IO.File]::WriteAllText('" + str(canary) + "', 'read')\nDisable-ScheduledTask -TaskName '" + made_up_real + "'\n"
    with pytest.raises(guard.RealPcChangeRefused, match=made_up_real):
        subprocess.run(reads_lines, input=lines, capture_output=True, text=True, timeout=SECONDS)
    assert not canary.exists()
    plain = "Write-Output 'no task here'\n"
    assert guard.checked_input(plain) is plain


def test_how_a_powershell_is_handed_its_script_is_read_the_way_powershell_reads_it():
    for words, expected in ((["-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "x.ps1", "-Register"], ("file", 5)),
                            (["-nop", "-w", "hidden", "-c", "Get-Date"], ("command", 5)),
                            (["-e", "AAAA"], ("encoded", 2)), (["-ec", "AAAA"], ("encoded", 2)),
                            (["-ex", "Bypass", "-encodedarguments", "AAAA", "-f", "y.ps1"], ("file", 6)),
                            (["-OutputFormat", "Text", "-InputFormat", "None", "-File", "z.ps1"], ("file", 6)),
                            (["-NoProfile", "-Command", "-"], ("stdin", 3)), (["-noprofile", "-nologo", "-command", "-"], ("stdin", 4)),
                            (["-"], ("stdin", 1)), (["-NoProfile"], ("stdin", 2)), (["Get-Date"], ("command", 1))):
        assert guard.handed(["powershell.exe"] + words) == expected, words
    assert guard.handed(["pwsh", "-NoLogo", "x.ps1"], "pwsh") == ("file", 2)


def test_what_counts_as_a_change_is_found_the_same_way_in_a_long_text_and_a_short_one():
    changing = ("Stop-ScheduledTask x", "unregister-scheduledtask", "Register-ScheduledTask", "Set-ScheduledTask -TaskName x",
                "schtasks /Query", "schtasks.exe", "New-Object -ComObject Schedule.Service", "sc.exe stop x", "net stop x",
                "net1.exe   start y", "NET\tSTOP x", "Restart-Service 'a'", "New-Service", "Suspend-Service", "Remove-Service")
    reading = ("Get-ScheduledTask", "New-ScheduledTaskAction", "xStop-ScheduledTask", "Stop-ScheduledTasks", "myschtasks", "disc.exe",
               "internet stop", "dotnet stop", "net use", "Get-Service", "Start-ServiceX", "a-Service", "")
    for text in changing:
        assert guard.changes(text) and guard.changes("x" * (1 << 20) + "\n" + text + "\n" + "y" * (1 << 20)), text
    for text in reading:
        assert not guard.changes(text) and not guard.changes("x" * (1 << 20) + "\n" + text + "\n" + "y" * (1 << 20)), text


def test_a_script_of_many_megabytes_is_looked_at_without_delay(tmp_path):
    """A command the PC tools send can carry a whole file. Looking at it must take no time worth the name."""
    import time
    (tmp_path / "part.ps1").write_text("Stop-ScheduledTask -TaskName '" + temporary() + "'\n", encoding="utf-8")
    payload = "A" * (1 << 23)
    lines = "$body = '" + payload + "'\n" + payload + ".cs\n. '" + str(tmp_path / "part.ps1") + "'\n"
    started = time.monotonic()
    looked_at = guard.checked_input(lines)
    assert time.monotonic() - started < SECONDS
    assert looked_at.startswith(gate.gate_line()) and looked_at.endswith(lines)
    plain = "$body = '" + payload + "'\n"
    assert guard.checked_input(plain) is plain


def test_the_task_and_service_tools_are_held_to_a_tests_own_names(made_up_real):
    own = temporary()
    for words in (["schtasks", "/Change", "/TN", "\\Padiem\\" + made_up_real, "/DISABLE"],
                  ["schtasks.exe", "/Delete", "/TN", not_a_tests_name(), "/F"],
                  ["schtasks", "/Run"],
                  [r"C:\Windows\System32\sc.exe", "stop", not_a_tests_name()],
                  ["sc", "\\\\localhost", "delete", not_a_tests_name()],
                  ["sc", "config", "Padiem Guard Trial " + made_up_real, "start=", "disabled"],
                  ["net", "stop", not_a_tests_name()], ["net1.exe", "start", not_a_tests_name()],
                  ["cmd.exe", "/c", "schtasks /End /TN " + made_up_real],
                  ["cmd", "/c", "sc.exe stop SomethingElse"]):
        with pytest.raises(guard.RealPcChangeRefused):
            guard.checked(words)
    for words in (["schtasks", "/Query", "/TN", "\\Padiem\\" + made_up_real], ["schtasks", "/End", "/TN", "\\x\\" + own],
                  ["sc", "query", not_a_tests_name()], ["sc.exe", "stop", own], ["net", "use"],
                  ["cmd", "/c", "schtasks /End /TN " + own]):
        assert guard.checked(words) is words
    with pytest.raises(guard.RealPcChangeRefused):
        guard.checked("schtasks /End /TN " + made_up_real)
    with pytest.raises(guard.RealPcChangeRefused):
        subprocess.run(["schtasks", "/End", "/TN", "\\PadiemGuardTrial\\" + made_up_real], capture_output=True, timeout=SECONDS)
    with pytest.raises(guard.RealPcChangeRefused):
        os.system("schtasks /End /TN \\PadiemGuardTrial\\" + made_up_real)


def test_a_program_that_knows_a_real_task_is_not_built_without_the_sandbox(tmp_path, made_up_real):
    source = 'const string Task = "' + made_up_real + '"; Process.Start("schtasks.exe", "/End /TN " + Task);'
    (tmp_path / "Raw.cs").write_text(source, encoding="utf-8")
    with pytest.raises(guard.RealPcChangeRefused, match="without the sandbox"):
        guard.checked(["csc.exe", "/nologo", "Raw.cs"], cwd=tmp_path)
    with pytest.raises(guard.RealPcChangeRefused, match="without the sandbox"):
        guard.checked(["powershell.exe", "-File", str(tmp_path / "missing.ps1"), str(tmp_path / "Raw.cs")])
    with pytest.raises(guard.RealPcChangeRefused, match="without the sandbox"):
        guard.checked(["powershell.exe", "-Command", "Add-Type -Path '" + str(tmp_path / "Raw.cs") + "'"])
    (tmp_path / "Raw.cs").write_text("// " + gate.MARK + "\n" + source, encoding="utf-8")
    words = ["csc.exe", "/nologo", "Raw.cs"]
    assert guard.checked(words, cwd=tmp_path) is words


def test_nothing_is_written_into_a_real_install_folder(tmp_path, made_up_place):
    kept, source = made_up_place / "kept.txt", tmp_path / "source.txt"
    source.write_text("new", encoding="utf-8")
    for change in (lambda: kept.write_text("changed", encoding="utf-8"), lambda: (made_up_place / "new.txt").open("x"),
                   lambda: kept.open("r+"), lambda: os.open(str(kept), os.O_WRONLY), lambda: os.remove(kept),
                   lambda: os.replace(kept, tmp_path / "moved.txt"), lambda: os.replace(source, made_up_place / "moved.txt"),
                   lambda: (made_up_place / "sub").mkdir(), lambda: shutil.rmtree(made_up_place),
                   lambda: shutil.copyfile(source, made_up_place / "copied.txt"), lambda: shutil.move(str(kept), str(tmp_path))):
        with pytest.raises(guard.RealPcChangeRefused, match="install folder"):
            change()
    assert [path.name for path in made_up_place.iterdir()] == ["kept.txt"] and kept.read_text(encoding="utf-8") == "kept"
    # Reading there, and copying out of it, is allowed. So is writing to a folder whose name only begins the same.
    shutil.copyfile(kept, tmp_path / "copy-of-kept.txt")
    Path(str(made_up_place) + "-other").mkdir()


def test_the_real_folders_are_lent_only_on_a_throwaway_runner_with_nothing_installed(made_up_place, monkeypatch):
    new = made_up_place / "staged.txt"
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    with guard.throwaway_runner() as lent:
        assert lent is False
        with pytest.raises(guard.RealPcChangeRefused, match="install folder"):
            new.write_text("staged", encoding="utf-8")
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    with guard.throwaway_runner() as lent:
        assert lent is True
        new.write_text("staged", encoding="utf-8")
        new.unlink()
    with pytest.raises(guard.RealPcChangeRefused, match="install folder"):
        new.write_text("after", encoding="utf-8")
    # A folder that holds an installed helper is never lent, whatever the runner says it is.
    with guard.throwaway_runner():
        (made_up_place / "helper-status.json").write_text("{}", encoding="utf-8")
    with guard.throwaway_runner() as lent:
        assert lent is False
        with pytest.raises(guard.RealPcChangeRefused, match="install folder"):
            new.write_text("staged", encoding="utf-8")
    assert not new.exists()


def test_a_program_of_the_installed_helper_is_not_started(made_up_place):
    program = made_up_place / "padiem-user-helper.exe"
    with pytest.raises(guard.RealPcChangeRefused, match="installed helper"):
        subprocess.run([str(program), "--version"], capture_output=True, timeout=SECONDS)
    with pytest.raises(guard.RealPcChangeRefused, match="installed helper"):
        subprocess.run('"' + str(program) + '" --version', capture_output=True, timeout=SECONDS)
    with pytest.raises(guard.RealPcChangeRefused, match="installed helper"):
        subprocess.run(["powershell.exe", "-NoProfile", "-File", str(made_up_place / "update.ps1")], capture_output=True,
                       timeout=SECONDS)
    if hasattr(os, "startfile"):
        with pytest.raises(guard.RealPcChangeRefused):
            os.startfile(str(program))
