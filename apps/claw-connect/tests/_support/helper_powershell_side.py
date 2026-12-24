"""The helper and the server's own PowerShell on the same folder, for the parity tests of #9124 files."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

from claw_connect import helper_file_ops as ops

POWERSHELL = shutil.which("powershell.exe")
#: What differs by nature: ids, clocks, and columns only one side has.
BY_NATURE = ("next_cursor", "search_id", "expires_utc", "peak_working_set_bytes", "peak_buffer_chars", "skipped_folders")


def spell(path) -> str:
    return str(path).replace("\\", "/")


def powershell(script: str, base: Path, *, empty=None):
    target = base / "legacy-run.ps1"
    target.write_bytes(b"\xef\xbb\xbf" + ("[Console]::OutputEncoding=New-Object Text.UTF8Encoding $false\n"
                                           + script).encode("utf-8"))
    run = subprocess.run([POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(target)],
                         capture_output=True, timeout=120)
    said = run.stdout.decode("utf-8").strip()
    return empty if empty is not None and not said else json.loads(said)


def helper(op: dict):
    return json.loads(ops.run_file_op({"v": 1, **op}).decode("utf-8"))


def attrib(flags: str, path) -> None:
    subprocess.run(["attrib", *flags.split(), str(path)], check=True, capture_output=True)


def junction(link, target) -> bool:
    return subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True).returncode == 0


def both_pages(base, first_command, next_command, op, *, apart=(), same=lambda page: page):
    """Every page both ways, side by side; each pair must be the same."""
    def plain(page):
        return {key: value for key, value in page.items() if key not in (*BY_NATURE, *apart)}

    legacy_cursor = mine_cursor = None
    for number in range(60):
        legacy = powershell(first_command() if legacy_cursor is None else next_command(legacy_cursor), base)
        mine = helper({**op, "cursor": mine_cursor})
        ours, theirs = plain(same(mine)), plain(same(legacy))
        rows = [pair for pair in zip(ours.get("entries", ()), theirs.get("entries", ())) if pair[0] != pair[1]]
        assert ours == theirs, (number, rows, {key: (ours.get(key), theirs.get(key)) for key in {**ours, **theirs}
                                               if key != "entries" and ours.get(key) != theirs.get(key)})
        assert (mine["next_cursor"] is None) == (legacy["next_cursor"] is None)
        yield mine
        legacy_cursor, mine_cursor = legacy["next_cursor"], mine["next_cursor"]
        if mine_cursor is None:
            return
    raise AssertionError("the pages never end")
