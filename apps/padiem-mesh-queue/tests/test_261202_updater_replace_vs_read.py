"""#261202: the updater replaces its script and the status file while the server reads them.

The updater's own functions (Move-Atomic, Write-AtomicJson) run here in real Windows PowerShell, against
a file that somebody else holds open in one of two ways:

* the way the agent's file transfer opens a file (read access, others may only read). A transfer that
  was cut short keeps the file open like this until the agent restarts, and every replacement then
  ends, after its 19.5 s of retries, with the line the failing PC logged:
  step=replace result=failed exception=IOException hresult=0x80070020;
* the way the server's read command opens it now (others may read, write, rename and delete). The
  replacement goes through at once, however long the file is held.

The last test runs the real read command in a loop beside real replacements. Nothing here touches a
scheduled task, a registry key or a folder outside the test's own temporary one.
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import sys

import pytest

from app.pc_helper_update import _UPDATE_SCRIPT
from kagent.local_agent_mesh_helper_command import HELPER_COMMAND_SCRIPT, parse_helper_files

_SHELL = shutil.which("powershell")
pytestmark = pytest.mark.skipif(sys.platform != "win32" or not _SHELL,
                                reason="file sharing and Move-Item semantics need Windows PowerShell")

#: How the agent's file transfer holds a file (measured on the agent's own program): read, share read.
TRANSFER = "'Open', 'Read', 'Read'"
#: How the read command opens one: taken from the command itself, so the two cannot drift apart.
COMMAND = re.search(r"\[IO\.File\]::Open\(\([^)]*\), ('Open', 'Read', '[A-Za-z,]+')\)", HELPER_COMMAND_SCRIPT).group(1)
_LOG_LINE = re.compile(r"^\S+ step=(?P<step>[a-z_]+) result=(?P<result>[a-z_]+) "
                       r"exception=(?P<exc>[A-Za-z]+) hresult=0x(?P<hr>[0-9a-f]{8})$")


def _q(path) -> str:
    return "'" + str(path).replace("'", "''") + "'"


def _functions() -> str:
    start = _UPDATE_SCRIPT.index("$script:Trusted = ")
    end = _UPDATE_SCRIPT.index("function Get-UpdateFailureCode")
    return _UPDATE_SCRIPT[start:end]


def _run(script: str, **kwargs):
    return subprocess.run([_SHELL, "-NoProfile", "-NonInteractive", "-Command", script],
                          capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=240, **kwargs)


def _held(tmp_path, target, how, call):
    # The holder never lets go. Start-Sleep only counts, so the 19.5 s of retries take no real time.
    return ("$ErrorActionPreference = 'Stop'\n$script:Root = " + _q(tmp_path) + "\n" + _functions() + f"""
$script:clock = 0
$script:hold = [IO.File]::Open({_q(target)}, {how})
function Start-Sleep {{ param([int]$Milliseconds) $script:clock += $Milliseconds }}
try {{
    {call}
    "done clock=$script:clock"
}} catch {{
    "threw clock=$script:clock"
}} finally {{
    $script:hold.Dispose()
}}
""")


def _last(out) -> str:
    lines = out.stdout.strip().splitlines()
    return lines[-1] if lines else out.stderr[-300:]


def _log(tmp_path):
    log = tmp_path / "updater.log"
    return log.read_text(encoding="utf-8").splitlines() if log.exists() else []


def _script_files(tmp_path):
    target, source = tmp_path / "update.ps1", tmp_path / "update.new"
    target.write_text("old", encoding="utf-8")
    source.write_text("new", encoding="utf-8")
    return target, source, hashlib.sha256(b"new").hexdigest()


def test_the_command_does_not_open_a_file_the_way_the_transfer_does():
    assert COMMAND == "'Open', 'Read', 'ReadWrite,Delete'" and COMMAND != TRANSFER


def test_a_file_left_open_by_a_cut_transfer_fails_the_replacement_with_the_line_the_pc_logged(tmp_path):
    target, source, digest = _script_files(tmp_path)
    out = _run(_held(tmp_path, target, TRANSFER,
                     f"Move-Atomic -source {_q(source)} -target {_q(target)} -expectedHash '{digest}'"))
    assert out.returncode == 0, out.stderr
    assert _last(out) == "threw clock=19500"  # every retry was spent
    assert target.read_text(encoding="utf-8") == "old"
    lines = _log(tmp_path)
    assert len(lines) == 1, lines
    line = _LOG_LINE.match(lines[0])
    assert line and (line["step"], line["result"], line["exc"], line["hr"]) == (
        "replace", "failed", "IOException", "80070020")


def test_a_file_the_read_command_holds_is_replaced_at_once(tmp_path):
    target, source, digest = _script_files(tmp_path)
    out = _run(_held(tmp_path, target, COMMAND,
                     f"Move-Atomic -source {_q(source)} -target {_q(target)} -expectedHash '{digest}'"))
    assert out.returncode == 0, out.stderr
    assert _last(out) == "done clock=0"  # not one retry
    assert target.read_text(encoding="utf-8") == "new"
    assert _log(tmp_path) == [] and not (tmp_path / "update.ps1.stage").exists()


def test_the_status_file_is_the_same_stuck_behind_a_cut_transfer_and_free_behind_the_command(tmp_path):
    status = tmp_path / "helper-status.json"
    status.write_text('{"old":1}', encoding="utf-8")
    stuck = _run(_held(tmp_path, status, TRANSFER, f"Write-AtomicJson {_q(status)} @{{ ok = 1 }}"))
    assert stuck.returncode == 0, stuck.stderr
    assert _last(stuck).startswith("threw clock=")
    assert status.read_text(encoding="utf-8") == '{"old":1}'
    for leftover in tmp_path.glob("helper-status.json.*"):
        leftover.unlink()
    free = _run(_held(tmp_path, status, COMMAND, f"Write-AtomicJson {_q(status)} @{{ ok = 1 }}"))
    assert free.returncode == 0, free.stderr
    assert _last(free) == "done clock=0"
    assert '"ok":1' in status.read_text(encoding="utf-8").replace(" ", "")


def test_the_real_read_command_running_beside_real_replacements_stops_none_of_them(tmp_path):
    data = tmp_path / "ProgramData"
    folder = data / "PadiemHelperUpdater"
    folder.mkdir(parents=True)
    (data / "Padiem").mkdir()
    (data / "Padiem" / "helper-status.json").write_text('{"status":"installed"}', encoding="utf-8")
    target = folder / "update.ps1"
    bodies = [("A" * 51090).encode(), ("B" * 51090).encode()]
    target.write_bytes(bodies[0])
    sources = []
    for index, body in enumerate(bodies):
        source = tmp_path / f"candidate-{index}.new"
        source.write_bytes(body)
        sources.append((source, hashlib.sha256(body).hexdigest()))
    reader = tmp_path / "reader.ps1"
    # The command's own file statements, exactly as the server sends them, again and again until the
    # replacements are done (its slow first half, the process table, is left out so the reads come as
    # fast as they can and are certain to fall on top of the replacements).
    file_half = HELPER_COMMAND_SCRIPT[HELPER_COMMAND_SCRIPT.index("$f = [ordered]"):]
    assert "[IO.File]::Open(" in file_half and "update.ps1" in file_half
    reader.write_text("$ErrorActionPreference = 'SilentlyContinue'; $w = [string]$env:windir; "
                      "while (-not (Test-Path -LiteralPath " + _q(tmp_path / "stop") + ")) { "
                      + file_half + " if ($f.updater_source_sha256) { "
                      + "[IO.File]::WriteAllText((Join-Path " + _q(tmp_path) + " ('seen-' + $f.updater_source_sha256)), '') } }", encoding="utf-8")
    printed_to = tmp_path / "reader.out"  # a file, not a pipe: a full pipe would stop the reader
    with printed_to.open("wb") as sink:
        reading = subprocess.Popen(
            [_SHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(reader)],
            stdout=sink, stderr=subprocess.DEVNULL, env=dict(os.environ, ProgramData=str(data)))
    try:
        rounds = 40
        script = ("$ErrorActionPreference = 'Stop'\n$script:Root = " + _q(folder) + "\n" + _functions() + f"""
$script:retries = 0
function Start-Sleep {{ param([int]$Milliseconds) $script:retries++ }}
$sources = @({", ".join(_q(source) for source, _ in sources)})
$hashes = @({", ".join("'" + digest + "'" for _, digest in sources)})
$seenRoot = {_q(tmp_path)}
while (-not (Test-Path -LiteralPath (Join-Path $seenRoot ('seen-' + $hashes[0])))) {{ [Threading.Thread]::Sleep(40) }}
Start-Sleep -Milliseconds 0; $script:retries = 0
for ($i = 1; $i -le {rounds}; $i++) {{
    $marker = Join-Path $seenRoot ('seen-' + $hashes[$i % 2])
    Remove-Item -LiteralPath $marker -Force -ErrorAction SilentlyContinue
    Move-Atomic -source $sources[$i % 2] -target {_q(target)} -expectedHash $hashes[$i % 2]
    do {{ [Threading.Thread]::Sleep(40) }} until (Test-Path -LiteralPath $marker)
}}
"replaced={rounds} retries=$script:retries"
""")
        out = _run(script)
    finally:
        (tmp_path / "stop").write_text("", encoding="utf-8")
        try:
            reading.wait(timeout=60)
        except subprocess.TimeoutExpired:
            reading.kill()
            reading.wait()
    printed = printed_to.read_bytes()
    assert out.returncode == 0, out.stderr
    assert _last(out) == f"replaced={rounds} retries=0", out.stdout[-400:]
    assert _log(folder) == []
    # The reader really was reading that file all the while: many reads, and it saw both bodies.
    seen = []
    for line in printed.splitlines():
        files = parse_helper_files(line + b"\n")
        if files and files["updater_source_sha256"]:
            seen.append(files["updater_source_sha256"])
    assert len(seen) >= rounds and {digest for _, digest in sources} <= set(seen), len(seen)
