"""#9124: a running job's page is answered in the coordinates of its finished output.

A job run through the PC helper leaves the helper's whole JSON reply (stdout_b64 ...) in the job folder, but
the finished output the server keeps is the unwrapped bytes. A page of the folder file was therefore a page
of the envelope: its offsets, next_offset and committed_bytes did not continue into the finished output.
The executor now unwraps the envelope: the pages answer with the real output bytes, and reading page by
page then reading on after the job ends has no gap and no overlap. The PC is a stub that answers the page
script from a held file; every exchange is counted.
"""
from __future__ import annotations

import base64
from contextlib import nullcontext
import json
import re

import pytest

from kagent.local_agent_meshcentral_command_port import MeshCentralCommandOutcome
from kagent.local_agent_output_page import output_page_outcome, run_output_page
from kagent.local_agent_output_page_envelope import envelope_range_line
from kagent.local_agent_user_helper_outcome import parse_user_helper_outcome
from padiem_ai_core.pc_detached_page import PART_PREFIX, page_text, parse_detached_output_page

JOB = "dsp_" + "e" * 32
OUTPUT = b"".join(b"%d\r\n" % n for n in range(1, 31))  # one number a line, 30 lines: 111 bytes
CHAT_STYLE_PAGE = 40


def envelope(output=OUTPUT, **fields):
    reply = {"request_id": "req_" + "a" * 32, "status": "ok", "exit_code": 0,
             "stdout_b64": base64.b64encode(output).decode("ascii"), "stderr_b64": "",
             "truncated": False, "error_code": None, "duration_ms": 31000}
    reply.update(fields)
    return json.dumps(reply, separators=(",", ":")).encode("ascii") + b"\r\n"


class _Pc:
    """The PC's page script, answered from the bytes the job folder holds."""

    def __init__(self, held):
        self.held, self.calls = held, []

    def run_command(self, **options):
        self.calls.append(options)
        script = options["command"]
        pos = int(re.search(r"\$pos=(\d+)", script)[1])
        cap = int(re.search(r"\$cap=(\d+)", script)[1])
        found = re.search(r"\[int64\](\d+),\$total", script)
        whole = int(found[1]) if found else 0
        if "PADIEM_DETACHED_ENVELOPE" in script and self.held[:14] == b'{"request_id":':
            # The script hands over the reply when it fits in one exchange, else the asked part of its
            # value (the real script is held to envelope_range_line by a PowerShell test).
            line = envelope_range_line(self.held, pos, cap) if (
                "PADIEM_DETACHED_ENVELOPE_RANGE" in script and len(self.held) > whole) else None
            if line is not None:
                return MeshCentralCommandOutcome("exited", 0, line)
            return MeshCentralCommandOutcome(
                "exited", 0, b"PADIEM_DETACHED_ENVELOPE:%d:" % len(self.held)
                + base64.b64encode(self.held[:whole]))
        if pos > len(self.held):
            return MeshCentralCommandOutcome("exited", 0, b"PADIEM_DETACHED_PART_GAP")
        part = self.held[pos:pos + cap]
        return MeshCentralCommandOutcome(
            "exited", 0, PART_PREFIX + b"%d:%d:" % (pos, len(self.held)) + base64.b64encode(part))


class _Executor:
    def __init__(self, port):
        self._command_port = port

    def _console_lock(self, node_ref):
        return nullcontext()


class _Dispatch:
    node_ref = "node//pc"

    def __init__(self, offset, length):
        self.output_page = {"job_id": JOB, "offset": offset, "length": length}


def page_of(held, offset, length):
    """One page as the server reads it: (text bytes, first offset, next offset, committed)."""
    outcome = output_page_outcome(_Executor(_Pc(held)), _Dispatch(offset, length))
    assert outcome.termination == "exited"
    data, committed = parse_detached_output_page(outcome.body, offset)
    text, first, following = page_text(data, offset)
    return text.encode("utf-8"), first, following, committed


def read_all(held, length=CHAT_STYLE_PAGE):
    offset, joined, committed = 0, b"", None
    for _ in range(100):
        data, first, following, committed = page_of(held, offset, length)
        assert first == offset, "a page starts where the last one ended"
        joined += data
        if following >= committed:
            break
        offset = following
    return joined, committed


def test_the_finished_output_of_the_envelope_is_the_expected_bytes():
    assert parse_user_helper_outcome(envelope()).body == OUTPUT and len(OUTPUT) == 111


def test_pages_of_a_running_helper_job_are_the_output_bytes_in_finished_coordinates():
    joined, committed = read_all(envelope())
    assert joined == OUTPUT and committed == len(OUTPUT)


def test_a_read_that_continues_after_the_job_ended_has_no_gap_and_no_overlap():
    held = envelope()
    first = page_of(held, 0, 64)
    assert first[1:] == (0, 64, 111)
    # The job ends; the server now serves the same coordinates from its stored output.
    finished = parse_user_helper_outcome(held).body
    assert first[0] + finished[first[2]:] == OUTPUT
    assert page_of(held, 111, 64)[0] == b"" and page_of(held, 111, 64)[2:] == (111, 111)


def test_a_small_page_in_the_middle_is_cut_from_the_output_not_the_envelope():
    data, first, following, committed = page_of(envelope(), 50, 20)
    assert (data, first, following, committed) == (OUTPUT[50:70], 50, 70, 111)


def test_an_envelope_still_being_written_answers_no_bytes_yet():
    held = envelope()[:90]
    data, first, following, committed = page_of(held, 0, 64)
    assert (data, first, following) == (b"", 0, 0) and committed == 0


def test_a_helper_refusal_is_the_same_bytes_the_finished_read_returns():
    held = envelope(status="refused", error_code="user_session_unavailable", stdout_b64="")
    expected = parse_user_helper_outcome(held).body
    joined, committed = read_all(held, 64)
    assert joined == expected and committed == len(expected)


def test_an_envelope_larger_than_one_exchange_is_read_through():
    big = bytes(range(33, 127)) * 2000  # 188,000 bytes, three exchanges of envelope at least
    held = envelope(big)
    data, first, following, committed = page_of(held, 100_000, 100)
    assert (data, first, following, committed) == (big[100_000:100_100], 100_000, 100_100, len(big))


def test_a_job_that_writes_plain_output_is_still_answered_as_before():
    plain = b"line one\r\nline two\r\nline three\r\n"
    assert read_all(plain, 10)[0] == plain
    port = _Pc(plain)
    outcome = output_page_outcome(_Executor(port), _Dispatch(0, 10))
    assert outcome.body == run_output_page(_Executor(_Pc(plain)), node_ref="n",
                                           page={"job_id": JOB, "offset": 0, "length": 10})[2]
    assert len(port.calls) == 1


def test_a_page_beyond_the_end_is_refused_like_before():
    outcome = output_page_outcome(_Executor(_Pc(envelope())), _Dispatch(5000, 10))
    assert outcome.body == b"PADIEM_DETACHED_PART_GAP"
