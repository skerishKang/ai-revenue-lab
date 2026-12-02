"""#261202: a PC file is read with ordinary commands, so a read can never keep the owner from saving it.

The Mesh agent's file transfer opens a file with read-only sharing and closes it only when the last block
has gone out. A transfer that is cut short leaves it open inside the agent until the agent restarts, and
the owner can no longer save, rename or delete the file (found on a managed PC and on this one: nine files
were still held). The read port the executor uses is now ``CommandRangeReadPort``: one command per range, the
file opened allowing others to read, write, rename and delete it, closed in the same statement, in a process
that ends with the command.

These tests pin: the shape of the command and its reply; the port's assembly, retry and refusal rules with a
simulated PC; the real command in Windows PowerShell; and, with real file handles, that the file can be
saved, renamed and deleted while a read has it open and after a read was cut off, where the transfer's
way of opening it cannot be.
"""
from __future__ import annotations

import base64
import contextlib
import gzip
import hashlib
import io
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from kagent import local_agent_mesh_range_read as range_module
from kagent.local_agent_mesh_range_read import (
    GZIP_MIN_BYTES, RANGE_ATTEMPTS, RANGE_CHUNK_BYTES, RANGE_MARKER, RANGE_MIN_CHUNK_BYTES, RANGE_RESTARTS,
    CommandRangeReadPort, parse_range_reply, range_read_script,
)
from kagent.local_agent_meshcentral_command_port import MeshCentralCommandOutcome
from kagent.local_agent_meshcentral_private_reader import (
    MeshCentralReadRefused, MeshCentralReadRequestRefused, MeshCentralReadTimeout, MeshCentralReadTooLarge,
)

NODE = "k0pVCZx5VqYn8P9FW23CaqTNZWHGSlLASVKF1tqJTPRjRGBOhcTfgZbmfi$SyntheticPcOne"
PATH = "C:/Users/someone/Documents/보고서 'a' (최종).txt"
_SHELL = shutil.which("powershell")
windows_only = pytest.mark.skipif(sys.platform != "win32" or _SHELL is None,
                                  reason="runs the real command in Windows PowerShell")


# -- a simulated PC: it answers the script the way the real command does ------------------------

def _fields(script: str):
    path = base64.b64decode(re.search(r"FromBase64String\('([A-Za-z0-9+/=]+)'\)", script).group(1)).decode("utf-8")
    off, length, limit = (int(value) for value in re.search(
        r"\$off=\[int64\](\d+);\$len=\[int64\](\d+);\$max=\[int64\](-?\d+)", script).groups())
    return path, off, length, (None if limit < 0 else limit)


def reply_for(data: bytes, off: int, length: int, limit, *, stamp: int = 1, compress: bool = True) -> bytes:
    size = len(data)
    if limit is not None and size > limit:
        return ("%stoo_large:%d\r\n" % (RANGE_MARKER, size)).encode()
    if off > size:
        return (RANGE_MARKER + "out_of_range\r\n").encode()
    chunk = data[off:off + length]
    wire, encoding = chunk, "raw"
    if compress and len(chunk) >= GZIP_MIN_BYTES:
        packed = gzip.compress(chunk)
        if len(packed) * 100 <= len(chunk) * 90:
            wire, encoding = packed, "gz"
    return ("%s%d:%d:%d:%d:%s:%d:%s\r\n%s\r\n" % (
        RANGE_MARKER, size, stamp, off, len(chunk), encoding, len(wire), hashlib.sha256(chunk).hexdigest(),
        base64.b64encode(wire).decode("ascii"))).encode()


class SimulatedPc:
    """Serves files from memory and records every command it was sent."""

    def __init__(self, files=None, *, stamp=1):
        self.files = dict(files or {})
        self.stamp = stamp
        self.scripts: list[str] = []
        self.script_hook = None
        self.queue: list = []   # scripted outcomes (MeshCentralCommandOutcome) served before the simulation

    def run_command(self, *, node_ref, command, timeout_seconds=None, **kwargs):
        del node_ref, kwargs
        self.scripts.append(command)
        if self.queue:
            return self.queue.pop(0)
        path, off, length, limit = _fields(command)
        if self.script_hook is not None:
            self.script_hook(self)
        if path not in self.files:
            return _outcome((RANGE_MARKER + "not_found\r\n").encode())
        return _outcome(reply_for(self.files[path], off, length, limit, stamp=self.stamp))


def _outcome(output: bytes, termination: str = "exited") -> MeshCentralCommandOutcome:
    return MeshCentralCommandOutcome(
        termination=termination, exit_code=0 if termination == "exited" else None, output=output)


class Line:
    """A console line and an exchange counter in one: each use is one range on the PC's console."""

    def __init__(self):
        self.entered: list[str] = []
        self.exchanges: list[tuple[str, str]] = []

    def line(self, node):
        self.entered.append(node)
        return contextlib.nullcontext()

    def exchange(self, kind, node):
        self.exchanges.append((kind, node))
        return contextlib.nullcontext()


def port_over(pc, *, chunk=RANGE_CHUNK_BYTES, line=None):
    line = line or Line()
    # The port counts its exchanges with the module's own console_exchange; the test swaps it for a recorder.
    mp = pytest.MonkeyPatch()
    mp.setattr(range_module, "console_exchange", line.exchange)
    ACTIVE_PATCHES.append(mp)
    return CommandRangeReadPort(pc, chunk_bytes=chunk, console_line=line.line), line


ACTIVE_PATCHES: list = []


@pytest.fixture(autouse=True)
def _undo_patches():
    yield
    while ACTIVE_PATCHES:
        ACTIVE_PATCHES.pop().undo()


def body_of(size: int, seed: int = 7) -> bytes:
    made = b"".join(("line %07d alpha beta gamma delta %d\n" % (index, seed)).encode() for index in range(size // 30 + 2))
    assert len(made) >= size
    return made[:size]


# -- the command ---------------------------------------------------------------------------------

def test_the_command_is_one_ascii_line_in_single_quotes_and_opens_the_file_for_sharing():
    script = range_read_script(file_path=PATH, offset=0, length=4096, max_bytes=None)
    assert "\n" not in script and '"' not in script and script.isascii()
    # The path travels as base64 of its UTF-8 bytes, never as text a legacy code page could change.
    assert "보고서" not in script and "FromBase64String('" in script
    # Read access; others keep read, write and delete (rename and replace need delete).
    assert script.count("[IO.File]::Open(") == 1
    assert "[IO.File]::Open($path,'Open','Read','ReadWrite,Delete')" in script
    # The handle is closed in the same statement, whatever happens inside it.
    assert "finally{$fs.Dispose()}" in script
    # The size is the open file's own: a directory entry can describe the file this name had a moment ago
    # (a read of a file being replaced once answered an empty body for a 300 KB file).
    assert "$fs.Length" in script and "Get-Item" not in script
    # Nothing is hashed, compressed or printed while the file is still open.
    assert script.index("finally{$fs.Dispose()}") < script.index("ComputeHash") < script.index("GzipStream")
    lowered = script.lower()
    # Nothing that opens the file so that it cannot be replaced, and no file transfer.
    for forbidden in ("openread", "readallbytes", "readalltext", "get-content", "streamreader", "download",
                      "meshctrl", "copy-item", "set-content", "out-file", "remove-item", "move-item"):
        assert forbidden not in lowered, forbidden
    # The answer's marker is spelled in two pieces, so the console echoing the script is never an answer.
    assert RANGE_MARKER not in script and "'PADIEM_RAN'+'GE='" in script


@pytest.mark.parametrize("bad", [
    dict(file_path="", offset=0, length=1, max_bytes=None), dict(file_path=PATH, offset=-1, length=1, max_bytes=None),
    dict(file_path=PATH, offset=0, length=0, max_bytes=None), dict(file_path=PATH, offset=True, length=1, max_bytes=None),
])
def test_a_command_is_never_built_from_values_it_did_not_check(bad):
    with pytest.raises(ValueError):
        range_read_script(**bad)


def test_the_numbers_come_from_integers_and_the_limit_is_minus_one_without_a_bound():
    script = range_read_script(file_path=PATH, offset=12, length=34, max_bytes=None)
    assert "$off=[int64]12;$len=[int64]34;$max=[int64]-1" in script
    assert "$max=[int64]1000000" in range_read_script(file_path=PATH, offset=0, length=1, max_bytes=1_000_000)


# -- the reply -----------------------------------------------------------------------------------

def test_a_raw_and_a_compressed_range_both_read_back_as_the_bytes():
    data = body_of(50_000)
    for compress in (False, True):
        verdict, part, size = parse_range_reply(reply_for(data, 100, 20_000, None, compress=compress))
        assert verdict == "part" and size == len(data)
        assert part.data == data[100:20_100] and part.offset == 100 and part.stamp == 1
    packed = reply_for(data, 0, 40_000, None)
    assert b":gz:" in packed and len(packed) < 10_000, "text compresses"
    assert b":raw:" in reply_for(os.urandom(5000), 0, 5000, None), "random bytes do not"


def test_a_console_that_wraps_the_long_line_is_read_as_one_body():
    data = body_of(30_000)
    reply = reply_for(data, 0, 30_000, None).decode()
    head, tail = reply.split("\r\n", 1)
    wrapped = head + "\r\n" + "\r\n".join(tail.strip()[i:i + 80] for i in range(0, len(tail.strip()), 80))
    verdict, part, _ = parse_range_reply(wrapped.encode())
    assert verdict == "part" and part.data == data


@pytest.mark.parametrize("word,size", [("not_found", None), ("too_large:777", 777), ("out_of_range", None), ("error", None)])
def test_the_answers_the_pc_gives_instead_of_bytes_carry_no_bytes(word, size):
    verdict, part, found = parse_range_reply((RANGE_MARKER + word + "\r\n").encode())
    assert verdict == word.split(":")[0] and part is None and found == size


def _tampered():
    data = body_of(10_000)
    good = reply_for(data, 0, 10_000, None, compress=False).decode()
    head, payload = good.split("\r\n", 1)
    fields = head[len(RANGE_MARKER):].split(":")
    return data, head, payload, fields


def test_a_reply_that_is_not_exactly_the_bytes_it_describes_is_unverified_never_a_shorter_body():
    data, head, payload, fields = _tampered()
    wrong_digest = ":".join(fields[:-1] + ["0" * 64])
    short_length = ":".join(fields[:3] + [str(len(data) + 5)] + fields[4:])
    wire_lies = ":".join(fields[:5] + [str(int(fields[5]) + 1), fields[6]])
    for bad in (
        b"", b"nothing of ours", None, "text",
        (RANGE_MARKER + wrong_digest + "\r\n" + payload).encode(),
        (RANGE_MARKER + short_length + "\r\n" + payload).encode(),
        (RANGE_MARKER + wire_lies + "\r\n" + payload).encode(),
        (head + "\r\n" + payload[:-12]).encode(),                      # truncated payload
        (head + "\r\n" + "!!not base64!!").encode(),
        (RANGE_MARKER + "9:9:9\r\n").encode(),                          # a header of the wrong shape
    ):
        assert parse_range_reply(bad)[0] == "unverified", bad


def test_a_compressed_payload_cannot_inflate_past_what_its_header_says():
    data = b"A" * 200_000
    chunk = data[:50]
    bomb = gzip.compress(data)
    header = "%s%d:1:0:%d:gz:%d:%s\r\n" % (RANGE_MARKER, len(data), len(chunk), len(bomb), hashlib.sha256(chunk).hexdigest())
    assert parse_range_reply((header + base64.b64encode(bomb).decode()).encode())[0] == "unverified"
    # a range that reaches past the file's own size is not an answer either
    honest = reply_for(data[:100], 0, 100, None, compress=False).decode()
    assert parse_range_reply(honest.encode())[0] == "part"
    reply = honest.replace(RANGE_MARKER + "100:1:0:100:", RANGE_MARKER + "50:1:0:100:")
    assert reply != honest and parse_range_reply(reply.encode())[0] == "unverified"


# -- the port, with a simulated PC ---------------------------------------------------------------

def test_one_command_reads_a_file_and_every_command_takes_the_pcs_console_line():
    data = body_of(900_000)
    pc = SimulatedPc({PATH: data})
    port, line = port_over(pc)
    assert port.read_bytes(node_ref=NODE, file_path=PATH, timeout_seconds=30, max_bytes=1_000_000) == data
    assert len(pc.scripts) == 1
    assert line.entered == [NODE] and line.exchanges == [("read", NODE)]


def test_a_file_larger_than_one_range_is_read_as_several_in_order_and_joined_exactly():
    data = body_of(1_000_003)
    pc = SimulatedPc({PATH: data})
    port, line = port_over(pc, chunk=300_000)
    assert port.read_bytes(node_ref=NODE, file_path=PATH, timeout_seconds=30, max_bytes=None) == data
    offsets = [_fields(script)[1] for script in pc.scripts]
    assert offsets == [0, 300_000, 600_000, 900_000]
    assert len(line.exchanges) == 4, "each range is its own exchange on the PC's console line"


def test_an_empty_file_is_an_empty_body_and_a_missing_one_is_not_found():
    pc = SimulatedPc({PATH: b""})
    port, _ = port_over(pc)
    assert port.read_bytes(node_ref=NODE, file_path=PATH, timeout_seconds=30) == b""
    with pytest.raises(FileNotFoundError):
        port.read_bytes(node_ref=NODE, file_path=PATH + ".nope", timeout_seconds=30)


def test_a_file_past_the_bound_is_refused_whole_and_nothing_of_it_is_fetched():
    pc = SimulatedPc({PATH: body_of(5000)})
    port, _ = port_over(pc)
    with pytest.raises(MeshCentralReadTooLarge):
        port.read_bytes(node_ref=NODE, file_path=PATH, timeout_seconds=30, max_bytes=4999)
    assert len(pc.scripts) == 1 and "$max=[int64]4999" in pc.scripts[0]
    assert port.read_bytes(node_ref=NODE, file_path=PATH, timeout_seconds=30, max_bytes=5000) == body_of(5000)


def test_a_file_that_changes_between_ranges_is_read_again_and_never_spliced():
    first, second = body_of(40_000, 1), body_of(40_000, 2)
    pc = SimulatedPc({PATH: first})
    calls = {"n": 0}

    def change_after_the_first_range(simulated):
        calls["n"] += 1
        if calls["n"] == 2:                    # between range one and range two
            simulated.files[PATH] = second
            simulated.stamp = 2

    pc.script_hook = change_after_the_first_range
    port, _ = port_over(pc, chunk=15_000)
    body = port.read_bytes(node_ref=NODE, file_path=PATH, timeout_seconds=30)
    assert body == second, "the second version whole, not a mix"
    assert calls["n"] > 3


def test_a_file_that_never_stops_changing_is_refused_after_the_restarts():
    pc = SimulatedPc({PATH: body_of(40_000)})
    state = {"stamp": 1}

    def always_different(simulated):
        state["stamp"] += 1
        simulated.stamp = state["stamp"]

    pc.script_hook = always_different
    port, _ = port_over(pc, chunk=15_000)
    with pytest.raises(MeshCentralReadRefused, match="kept changing"):
        port.read_bytes(node_ref=NODE, file_path=PATH, timeout_seconds=30)
    assert len(pc.scripts) <= (RANGE_RESTARTS + 1) * 3


def test_a_command_that_fails_is_asked_again_with_half_the_bytes_and_then_the_read_succeeds():
    data = body_of(3_000_000)
    pc = SimulatedPc({PATH: data})
    pc.queue = [_outcome(b"", "timed_out"), _outcome(b"garbage"), ]
    port, line = port_over(pc, chunk=2_000_000)
    assert port.read_bytes(node_ref=NODE, file_path=PATH, timeout_seconds=30) == data
    lengths = [_fields(script)[2] for script in pc.scripts[:3]]
    assert lengths == [2_000_000, 1_000_000, 500_000]


def test_a_command_that_never_answers_ends_as_a_stall_or_a_refusal_after_a_bounded_number_of_asks():
    pc = SimulatedPc({PATH: b"x"})
    pc.queue = [_outcome(b"", "timed_out")] * 10
    port, _ = port_over(pc)
    with pytest.raises(MeshCentralReadTimeout):
        port.read_bytes(node_ref=NODE, file_path=PATH, timeout_seconds=30)
    assert len(pc.scripts) == RANGE_ATTEMPTS
    pc = SimulatedPc({PATH: b"x"})
    pc.queue = [_outcome(b"noise")] * 10
    port, _ = port_over(pc)
    with pytest.raises(MeshCentralReadRefused):
        port.read_bytes(node_ref=NODE, file_path=PATH, timeout_seconds=30)
    assert len(pc.scripts) == RANGE_ATTEMPTS
    lengths = [_fields(script)[2] for script in pc.scripts]
    assert lengths == [RANGE_CHUNK_BYTES, RANGE_CHUNK_BYTES // 2, RANGE_CHUNK_BYTES // 4] and min(lengths) >= RANGE_MIN_CHUNK_BYTES


def test_the_request_is_checked_before_any_command_is_sent():
    pc = SimulatedPc({PATH: b"x"})
    port, _ = port_over(pc)
    for call in (
        dict(node_ref="not a ref!", file_path=PATH), dict(node_ref=NODE, file_path=""),
        dict(node_ref=NODE, file_path=PATH, timeout_seconds="30"), dict(node_ref=NODE, file_path=PATH, max_bytes=0),
        dict(node_ref=NODE, file_path=PATH, max_bytes=True), dict(node_ref=NODE, file_path="a\nb"),
    ):
        with pytest.raises(MeshCentralReadRequestRefused):
            port.read_bytes(**{"timeout_seconds": 30, **call})
    assert pc.scripts == []
    with pytest.raises(ValueError):
        CommandRangeReadPort(object())
    with pytest.raises(ValueError):
        CommandRangeReadPort(pc, chunk_bytes=0)


def test_the_port_has_no_way_to_start_a_file_transfer():
    # It is built from a command port alone: no client path, no credential, no download child.
    pc = SimulatedPc({PATH: body_of(2000)})
    port, _ = port_over(pc)
    assert not any(hasattr(port, name) for name in ("_meshctrl_js", "_popen_factory", "_password_provider", "_work_dir"))
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(subprocess, "Popen", lambda *a, **k: (_ for _ in ()).throw(AssertionError("a child was started")))
        patch.setattr(subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(AssertionError("a child was run")))
        assert port.read_bytes(node_ref=NODE, file_path=PATH, timeout_seconds=30) == body_of(2000)


# -- the real command in Windows PowerShell --------------------------------------------------------

def run_script(script: str, **kwargs):
    return subprocess.run([_SHELL, "-NoProfile", "-NonInteractive", "-Command", script], capture_output=True,
                          timeout=180, **kwargs)


@windows_only
def test_the_real_command_reads_text_binary_empty_missing_and_korean_paths(tmp_path):
    text = tmp_path / "한글 파일 'a' (1).txt"
    text.write_bytes(body_of(300_000))
    blob = tmp_path / "random.bin"
    blob.write_bytes(os.urandom(70_000))
    empty = tmp_path / "empty.txt"
    empty.write_bytes(b"")
    expected = {text: text.read_bytes(), blob: blob.read_bytes(), empty: b""}
    for path, content in expected.items():
        out = run_script(range_read_script(file_path=str(path), offset=0, length=1_000_000, max_bytes=None)).stdout
        verdict, part, size = parse_range_reply(out)
        assert verdict == "part" and part.data == content and size == len(content), path.name
        assert (b":gz:" in out) == (path == text), "text is compressed, random bytes are sent as they are"
    # a range in the middle
    out = run_script(range_read_script(file_path=str(text), offset=1234, length=5678, max_bytes=None)).stdout
    assert parse_range_reply(out)[1].data == text.read_bytes()[1234:1234 + 5678]
    # not there, a folder, and over the bound
    for path, limit, word in ((tmp_path / "nope.txt", None, "not_found"), (tmp_path, None, "not_found"), (text, 1000, "too_large")):
        out = run_script(range_read_script(file_path=str(path), offset=0, length=10, max_bytes=limit)).stdout
        assert parse_range_reply(out)[0] == word


@windows_only
def test_the_real_command_through_the_port_reads_a_file_of_several_ranges(tmp_path):
    path = tmp_path / "big.txt"
    path.write_bytes(body_of(2_500_000))

    class RealPc:
        calls = 0

        def run_command(self, *, node_ref, command, timeout_seconds=None, **kwargs):
            self.calls += 1
            done = run_script(command)
            return _outcome(done.stdout)

    pc = RealPc()
    port, _ = port_over(pc, chunk=1_000_000)
    assert port.read_bytes(node_ref=NODE, file_path=str(path), timeout_seconds=60, max_bytes=None) == path.read_bytes()
    assert pc.calls == 3


# -- real file handles: saved, renamed and deleted while a read has it open, and after one was cut off ----

def open_expression(script: str) -> str:
    """The exact file-open the command uses, taken from the command so the two cannot drift apart."""
    return re.search(r"\[IO\.File\]::Open\(\$path,('Open','Read','[A-Za-z,]+')\)", script).group(1)


def holder(path, how, tmp_path):
    """A PowerShell process that has the file open the way a read does and keeps it until told to let go."""
    ready, release = tmp_path / "ready.flag", tmp_path / "release.flag"
    ready.unlink(missing_ok=True)
    release.unlink(missing_ok=True)
    script = (
        "$p='%s';$f=[IO.File]::Open($p,%s);[IO.File]::WriteAllText('%s','1');"
        "while(-not (Test-Path -LiteralPath '%s')){Start-Sleep -Milliseconds 20};$f.Dispose()"
    ) % (str(path).replace("'", "''"), how, str(ready), str(release))
    child = subprocess.Popen([_SHELL, "-NoProfile", "-NonInteractive", "-Command", script],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.monotonic() + 60
    while not ready.exists():
        assert time.monotonic() < deadline and child.poll() is None, "the holder did not open the file"
        time.sleep(0.02)
    return child, release


def owner_actions(path):
    """What the owner does meanwhile: save over it, rename it, delete it. Each returns True when it worked."""
    results = {}
    try:
        with open(path, "ab") as saved:
            saved.write(b"saved by the owner\n")
        results["save"] = True
    except OSError:
        results["save"] = False
    moved = path.with_name(path.name + ".renamed")
    try:
        os.replace(path, moved)
        results["rename"] = True
        os.replace(moved, path)
    except OSError:
        results["rename"] = False
    try:
        os.remove(path)
        results["delete"] = True
    except OSError:
        results["delete"] = False
    return results


@windows_only
def test_while_a_read_has_the_file_open_the_owner_can_save_rename_and_delete_it(tmp_path):
    how = open_expression(range_read_script(file_path=PATH, offset=0, length=1, max_bytes=None))
    assert how == "'Open','Read','ReadWrite,Delete'"
    target = tmp_path / "owner.txt"
    target.write_bytes(body_of(10_000))
    child, release = holder(target, how, tmp_path)
    try:
        assert owner_actions(target) == {"save": True, "rename": True, "delete": True}
    finally:
        release.write_text("1")
        child.wait(timeout=60)


@windows_only
def test_the_agent_transfers_way_of_opening_the_file_blocks_all_three_which_is_what_this_replaces(tmp_path):
    # The control: read access with read-only sharing, which is how the agent opens a file it transfers.
    target = tmp_path / "held.txt"
    target.write_bytes(body_of(10_000))
    child, release = holder(target, "'Open','Read','Read'", tmp_path)
    try:
        assert owner_actions(target) == {"save": False, "rename": False, "delete": False}
    finally:
        release.write_text("1")
        child.wait(timeout=60)
    # Once the holder is gone the file is free again: here the holder ends by itself, an agent never does.
    assert owner_actions(target) == {"save": True, "rename": True, "delete": True}


@windows_only
def test_a_read_that_is_cut_off_leaves_the_file_free_to_save_rename_and_delete(tmp_path):
    target = tmp_path / "cut.bin"
    with open(target, "wb") as handle:
        for _ in range(48):
            handle.write(os.urandom(4_194_304))          # 192 MB: a read of it takes seconds
    script = range_read_script(file_path=str(target), offset=0, length=300_000_000, max_bytes=None)
    child = subprocess.Popen([_SHELL, "-NoProfile", "-NonInteractive", "-Command", script],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(1.2)
    still_running = child.poll() is None
    child.kill()
    child.wait(timeout=60)
    assert still_running, "the read was cut while it was running"
    assert owner_actions(target) == {"save": True, "rename": True, "delete": True}


@windows_only
def test_reads_running_over_and_over_never_keep_the_owner_from_replacing_the_file(tmp_path):
    target = tmp_path / "busy.txt"
    bodies = [body_of(300_000, 1), body_of(300_000, 2)]
    target.write_bytes(bodies[0])
    # The new versions are written first and left alone for a moment, so a virus scanner looking at a file
    # that was just created is not what this test measures.
    pending = []
    for index in range(60):
        candidate = tmp_path / ("next-%d.txt" % index)
        candidate.write_bytes(bodies[index % 2])
        pending.append(candidate)
    time.sleep(2)
    script = range_read_script(file_path=str(target), offset=0, length=1_000_000, max_bytes=None)
    stop = threading.Event()
    seen: list[bytes] = []

    def reading():
        while not stop.is_set():
            out = run_script(script).stdout
            verdict, part, _ = parse_range_reply(out)
            if verdict == "part":
                seen.append(part.data)

    reader = threading.Thread(target=reading, daemon=True)
    reader.start()
    try:
        for index, candidate in enumerate(pending):
            # The owner's "safe save": the old file steps aside, the new one takes its name, the old is removed.
            # Each step needs the file to be renamed or deleted while a read may have it open.
            aside = tmp_path / ("old-%d.txt" % index)
            os.rename(target, aside)
            os.rename(candidate, target)
            os.remove(aside)
            time.sleep(0.02)
    finally:
        stop.set()
        reader.join(timeout=120)
    assert seen, "the reads really ran beside the saves"
    odd = [item for item in seen if item not in bodies]
    detail = [(len(item), any(body.startswith(item) for body in bodies), item[:30]) for item in odd[:3]]
    assert not odd, "every read saw one whole version, never a mix: %r of %d reads" % (detail, len(seen))
