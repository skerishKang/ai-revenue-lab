"""#261202: the executor reads a whole file without ever starting the agent's file transfer.

A real PowerShell stands in for the PC: it answers the executor's one-reply command, its reparse-point walk
and every range command exactly as a PC would. The transfer client (a ``meshctrl download`` child) is made
impossible: starting any process that is not that PowerShell fails the test.
"""
from __future__ import annotations

import contextlib
import io
import os
import shutil
import subprocess
import sys

import pytest

from kagent.local_agent_mesh_range_read import CommandRangeReadPort
from kagent.local_agent_meshcentral_command_port import MeshCentralCommandOutcome
from kagent.local_agent_oracle_mesh_executor import (
    OracleMeshDispatch, OracleMeshExecutor, PC_FILE_LINK_REFUSED_MARKER, PC_FILE_NOT_FOUND_MARKER,
    PC_FILE_TOO_LARGE_MARKER, SINGLE_ROUNDTRIP_MAX_BYTES,
)

SECRET = "deployment-channel-secret-value-261202"
NODE = "k0pVCZx5VqYn8P9FW23CaqTNZWHGSlLASVKF1tqJTPRjRGBOhcTfgZbmfi$SyntheticPcOne"
_SHELL = shutil.which("powershell")
pytestmark = pytest.mark.skipif(sys.platform != "win32" or _SHELL is None,
                                reason="a real Windows PowerShell stands in for the PC")


def text_of(size: int) -> bytes:
    made = b"".join(("line %07d alpha beta gamma delta\n" % index).encode() for index in range(size // 30 + 2))
    return made[:size]


class RealPc:
    """A command port whose commands run in a real PowerShell on this machine."""

    def __init__(self):
        self.scripts: list[str] = []

    def run_command(self, *, node_ref, command, timeout_seconds=None, **kwargs):
        del node_ref, timeout_seconds, kwargs
        self.scripts.append(command)
        done = subprocess.run([_SHELL, "-NoProfile", "-NonInteractive", "-Command", command],
                              capture_output=True, timeout=180)
        return MeshCentralCommandOutcome(termination="exited", exit_code=done.returncode, output=done.stdout)


def read_with(tmp_path, name, *, bound=1_000_000, unbounded=False, root=None, as_path=None, local_walk=True):
    pc = RealPc()
    executor = OracleMeshExecutor(
        chat_origin="https://chat.padiem.net", channel_secret=SECRET,
        read_port=CommandRangeReadPort(pc), command_port=pc, read_single_roundtrip=True)
    dispatch = OracleMeshDispatch(
        dispatch_id="dsp_261202_range_read", nonce="nonce-261202", node_ref=NODE,
        file_path=as_path or str(tmp_path / name), command_id="cmd.range.1",
        run_id="chat_pcq_925cfc301234567890abcdef12345678",
        granted_root=(root or str(tmp_path)) + "\\",
        **({"read_unbounded": True} if unbounded else {"max_bytes": bound}))
    stderr = io.StringIO()
    original = subprocess.Popen
    started: list[str] = []

    def only_powershell(argv, *args, **kwargs):
        # The stand-in PC is PowerShell. Any other child (node, meshctrl, a download) is the transfer client.
        name = os.path.basename(str(argv[0])).lower() if isinstance(argv, (list, tuple)) else str(argv).lower()
        started.append(name)
        if not name.startswith("powershell"):
            raise AssertionError("a child process was started: " + " ".join(map(str, argv))[:80])
        return original(argv, *args, **kwargs)

    from unittest.mock import patch

    with contextlib.redirect_stderr(stderr), contextlib.ExitStack() as stack:
        stack.enter_context(patch("subprocess.Popen", side_effect=only_powershell))
        if not local_walk:
            # The executor and the stand-in PC are one machine here, so its own walk would answer first;
            # switching it off leaves the walk that runs on the PC to decide.
            stack.enter_context(patch(
                "kagent.local_agent_oracle_mesh_executor.walk_hits_reparse_point", return_value=False))
        outcome = executor.execute(dispatch)
    assert all(name.startswith("powershell") for name in started)
    return outcome, stderr.getvalue(), pc


def test_a_small_file_still_arrives_from_the_one_reply_command(tmp_path):
    body = text_of(60_000)
    (tmp_path / "small.txt").write_bytes(body)
    outcome, trace, pc = read_with(tmp_path, "small.txt")
    assert outcome.exit_code == 0 and outcome.body == body, trace
    assert len(pc.scripts) == 1 and "path=single_roundtrip" in trace
    # It is opened allowing others to read, write, rename and delete it, and read to the very last byte.
    assert "[IO.File]::Open($target,'Open','Read','ReadWrite,Delete')" in pc.scripts[0]
    assert "ReadAllBytes" not in pc.scripts[0]


def test_a_file_between_the_one_reply_bound_and_the_member_bound_is_read_by_range_commands(tmp_path):
    body = text_of(900_000)
    assert len(body) > SINGLE_ROUNDTRIP_MAX_BYTES
    (tmp_path / "middle.txt").write_bytes(body)
    outcome, trace, pc = read_with(tmp_path, "middle.txt")
    assert outcome.exit_code == 0 and outcome.body == body
    # the one-reply command found it too large, the reparse walk ran, and one range command read the rest
    assert len(pc.scripts) == 3
    assert "PADIEM_RAN" in pc.scripts[2] and "ReadWrite,Delete" in pc.scripts[2]
    assert "phase=read_ok" in trace and "path=download" in trace


def test_an_administrators_big_file_has_no_bound_and_comes_in_several_ranges(tmp_path):
    body = text_of(9_000_000)
    (tmp_path / "big.txt").write_bytes(body)
    outcome, _trace, pc = read_with(tmp_path, "big.txt", unbounded=True)
    assert outcome.exit_code == 0 and outcome.body == body
    ranges = [script for script in pc.scripts if "PADIEM_RAN" in script]
    assert len(ranges) == 3, "9 MB is three ranges of up to 4 MiB"


def test_a_binary_file_that_is_not_text_is_refused_the_way_it_always_was(tmp_path):
    (tmp_path / "blob.bin").write_bytes(os.urandom(400_000))
    outcome, trace, _pc = read_with(tmp_path, "blob.bin")
    assert outcome.exit_code == 1 and b"binary_not_supported" in outcome.body
    assert "binary_not_supported" in trace


def test_a_file_past_the_members_bound_is_refused_whole_with_the_same_marker(tmp_path):
    (tmp_path / "over.txt").write_bytes(text_of(1_300_000))
    outcome, trace, pc = read_with(tmp_path, "over.txt", bound=1_000_000)
    assert outcome.exit_code == 1 and outcome.body == PC_FILE_TOO_LARGE_MARKER.encode("utf-8")
    assert "read_too_large" in trace
    # nothing of the file was carried: the PC only said how big it is
    assert all("PADIEM_RAN" not in script or "$max=[int64]1000000" in script for script in pc.scripts)


def test_a_file_that_is_not_there_answers_not_found_not_a_failed_download(tmp_path):
    outcome, trace, _pc = read_with(tmp_path, "gone.txt")
    assert outcome.exit_code == 1 and outcome.body == PC_FILE_NOT_FOUND_MARKER.encode("utf-8")
    assert "link_refused" not in trace


def test_a_path_through_a_junction_is_refused_before_a_byte_is_read(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_bytes(text_of(300_000))
    granted = tmp_path / "granted"
    granted.mkdir()
    link = granted / "shortcut"
    done = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)], capture_output=True)
    if done.returncode != 0:
        pytest.skip("this account cannot create a junction")
    outcome, trace, pc = read_with(
        tmp_path, "unused", root=str(granted), as_path=str(link / "secret.txt"), local_walk=False)
    assert outcome.exit_code == 1 and outcome.body == PC_FILE_LINK_REFUSED_MARKER.encode("utf-8")
    assert not any("PADIEM_RAN" in script for script in pc.scripts), "no range command was ever sent"
    assert "phase=link_refused" in trace and "reason=pc_hit" in trace
