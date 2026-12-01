"""#261201: the presence beat writes its journal line on a change, not on every poll.

The beat itself is still sent on every poll; these tests count only the journal
lines. Quiet polls write one line in total, a changed state writes one more, each
summary window writes one summary line, and KAGENT_PRESENCE_BEAT_LOG=poll restores
one line per beat.
"""
from __future__ import annotations

import io
import os
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from kagent.local_agent_oracle_mesh_executor import PRESENCE_BEAT_SUMMARY_SECONDS, OracleMeshExecutor

SECRET = "deployment-channel-secret-value-261201"
NODE_ONE = "node/abcd/nodeone@Dd2cdXxSOwp"
NODE_TWO = "node/abcd/nodetwo@Dd2cdXxSOwp"
BEAT_LINE = "presence_beat at="
SUMMARY_LINE = "presence_beat summary at="


class _StubPort:
    def read_bytes(self, *, node_ref, file_path, timeout_seconds):  # noqa: D102
        del node_ref, file_path, timeout_seconds
        return b""


class _Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def _executor(rows, *, mode=None, clock=None):
    executor = OracleMeshExecutor(
        chat_origin="https://chat.example.test", channel_secret=SECRET,
        read_port=_StubPort(),
        transport=lambda path, payload: (200, {"ok": True, "dispatch": None}),
        presence_provider=lambda: [dict(row) for row in rows["value"]],
        presence_beat_log=mode,
    )
    if clock is not None:
        executor._beat_clock = clock
        executor._beat_window_at = clock()
    return executor


def _rows(connected_one=True):
    return [
        {"device_id": NODE_ONE, "connected": connected_one},
        {"device_id": NODE_TWO, "connected": True},
    ]


def _polls(executor, count, *, clock=None, step=0.0):
    """Run the beat-building path count times; return (beats sent, journal output)."""
    out = io.StringIO()
    sent = 0
    with redirect_stdout(out):
        for _ in range(count):
            if executor._poll_payload() is not None:
                sent += 1
            if clock is not None:
                clock.now += step
    return sent, out.getvalue().splitlines()


class PresenceBeatLogTests(unittest.TestCase):
    def test_a_quiet_run_writes_one_line_and_every_beat_is_still_sent(self):
        rows = {"value": _rows()}
        executor = _executor(rows, clock=_Clock())
        sent, lines = _polls(executor, 500)
        self.assertEqual(sent, 500, "the beat travels on every poll")
        self.assertEqual(len([line for line in lines if BEAT_LINE in line]), 1)
        self.assertEqual(len([line for line in lines if SUMMARY_LINE in line]), 0)

    def test_a_changed_state_writes_one_more_line(self):
        rows = {"value": _rows()}
        executor = _executor(rows, clock=_Clock())
        _polls(executor, 100)
        rows["value"] = _rows(connected_one=False)
        sent, lines = _polls(executor, 100)
        self.assertEqual(sent, 100)
        self.assertEqual(len([line for line in lines if BEAT_LINE in line]), 1)

    def test_each_summary_window_writes_one_summary_line(self):
        rows = {"value": _rows()}
        clock = _Clock()
        executor = _executor(rows, clock=clock)
        sent, lines = _polls(executor, int(2 * PRESENCE_BEAT_SUMMARY_SECONDS) + 1,
                             clock=clock, step=1.0)
        self.assertEqual(len([line for line in lines if SUMMARY_LINE in line]), 2)
        self.assertEqual(len([line for line in lines if BEAT_LINE in line]), 1)
        summary = [line for line in lines if SUMMARY_LINE in line][0]
        self.assertIn("polls=", summary)
        self.assertIn("changes=", summary)
        self.assertIn("nodes=2", summary)
        self.assertNotIn(NODE_ONE, summary, "no device id is ever printed")

    def test_poll_mode_writes_a_line_per_beat_as_before(self):
        rows = {"value": _rows()}
        executor = _executor(rows, mode="poll", clock=_Clock())
        sent, lines = _polls(executor, 50)
        self.assertEqual(sent, 50)
        self.assertEqual(len([line for line in lines if BEAT_LINE in line]), 50)

    def test_the_environment_switch_selects_poll_mode(self):
        rows = {"value": _rows()}
        with patch.dict(os.environ, {"KAGENT_PRESENCE_BEAT_LOG": "poll"}):
            executor = _executor(rows, clock=_Clock())
        sent, lines = _polls(executor, 3)
        self.assertEqual(len([line for line in lines if BEAT_LINE in line]), 3)

    def test_the_default_is_the_quieter_mode(self):
        rows = {"value": _rows()}
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("KAGENT_PRESENCE_BEAT_LOG", None)
            executor = _executor(rows, clock=_Clock())
        self.assertEqual(executor._beat_log_mode, "changes")


if __name__ == "__main__":
    unittest.main()
