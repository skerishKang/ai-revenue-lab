"""#261202: a connected member PC stays online with the periodic server-to-PC check off.

The presence beat named the devices the deployment lists and, once per 300 s per worker, the
nodes that carry a pairing tag. A paired PC the deployment does not list was refreshed only by
that tag carry, so its receipt was renewed about every 308 s while every reader accepts one for
180 s. These tests run the real providers the service loop builds, with sixteen workers on one
clock, and count how long a connected node goes without being named. No PC is asked anything:
the only source is the device table the round already reads.
"""
from __future__ import annotations

import contextlib
import io
import threading
import unittest
from unittest.mock import patch

import kagent.local_agent_mesh_failover as failover
import kagent.local_agent_oracle_mesh_executor as entry
from kagent.local_agent_oracle_mesh_executor import (
    MAX_PRESENCE_ENTRIES, POLL_PATH, OracleMeshExecutor,
)
from kagent.presence_connected_carry import PRESENCE_CONNECTED_CARRY_SECONDS, ConnectedCarry

SECRET = "deployment-channel-secret-value-261202"

MANAGED_ONE = "node//managedone@Dd2cdFixture"
MANAGED_TWO = "node//managedtwo@Dd2cdFixture"
MANAGED_THREE = "node//managedthree@Dd2cdFixture"
MEMBER = "node//memberpc@Dd2cdFixture"
BYSTANDER = "node//bystander@Dd2cdFixture"
GONE = "node//gonepc@Dd2cdFixture"
CONFIGURED = [MANAGED_ONE, MANAGED_TWO, MANAGED_THREE]
WORKERS = 16
STEP = 2.0


class _StubPort:
    def read_bytes(self, *, node_ref, file_path, timeout_seconds):  # noqa: D102
        del node_ref, file_path, timeout_seconds
        return b""


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class _Table:
    """The local server's device table; a test flips a node by changing its row."""

    def __init__(self, rows=None) -> None:
        self.rows = rows if rows is not None else [
            {"id": MANAGED_ONE, "name": "PC-ONE pd-11111111", "conn": 1},
            {"id": MANAGED_TWO, "name": "PC-TWO pd-22222222", "conn": 1},
            {"id": MANAGED_THREE, "name": "PC-THREE pd-33333333", "conn": 1},
            {"id": MEMBER, "name": "MEMBER-PC pd-44444444", "conn": 1},
            {"id": BYSTANDER, "name": "Somebody's laptop", "conn": 1},
            {"id": GONE, "name": "off", "conn": 0},
        ]
        self.runs = 0

    def listing(self):
        self.runs += 1
        return [dict(row) for row in self.rows]

    def set_conn(self, device_id, value):
        for row in self.rows:
            if row["id"] == device_id:
                row["conn"] = value


def _wired(table, device_ids, env_extra=None):
    """The providers the service loop really builds, from a captured main()."""
    captured = {}

    def factory(**kwargs):
        captured.update(kwargs)
        raise StopIteration()

    env = {
        "MESH_FAILOVER_DEVICE_ID": ",".join(device_ids),
        "ORACLE_MESH_PASSWORD_FILE": "fake",
        "ORACLE_MESH_CHANNEL_SECRET_FILE": "fake",
        "ORACLE_MESH_MESHCTRL_JS": "fake",
        "ORACLE_MESH_LOGIN_USER": "synthetic",
        "ORACLE_MESH_CHAT_ORIGIN": "https://chat.example.test",
    }
    env.update(env_extra or {})
    with patch.object(entry, "deployment_secret_password_provider", return_value=lambda: "fake"), \
         patch.object(entry, "_read_secret_file", return_value=SECRET), \
         patch.object(entry, "make_oracle_mesh_executor", side_effect=factory), \
         patch.object(failover, "MeshCentralDevicePresence", lambda **kwargs: table):
        try:
            entry.main(env)
        except StopIteration:
            pass
    return captured


def _workers(captured, count, sent, with_connected=True):
    def transport(path, payload):
        sent.append((path, payload))
        return 200, {"ok": True, "dispatch": None}

    return [
        OracleMeshExecutor(
            chat_origin="https://chat.example.test", channel_secret=SECRET,
            read_port=_StubPort(), transport=transport,
            presence_provider=captured["presence_provider"],
            pairing_provider=captured["pairing_provider"],
            connected_provider=captured["connected_provider"] if with_connected else None,
            presence_round_begin=captured["presence_round_begin"],
        )
        for _ in range(count)
    ]


class _Run:
    """Sixteen workers polling every two seconds on one fake clock."""

    def __init__(self, table, device_ids=None, with_connected=True, env_extra=None):
        self.table = table
        self.clock = _Clock()
        self.sent = []
        self.beats = []  # (time, {device_id: entry})
        self._patch = patch("time.monotonic", self.clock)
        self._patch.start()
        captured = _wired(table, device_ids or CONFIGURED, env_extra)
        self.workers = _workers(captured, WORKERS, self.sent, with_connected)

    def stop(self):
        self._patch.stop()

    def tick(self):
        self.clock.now += STEP
        for worker in self.workers:
            before = len(self.sent)
            worker.run_once()
            for path, payload in self.sent[before:]:
                if path == POLL_PATH and isinstance(payload, dict):
                    self.beats.append((self.clock.now, {e["device_id"]: e for e in payload["presence"]}))

    def run(self, seconds):
        for _ in range(int(seconds / STEP)):
            self.tick()

    def named_times(self, device_id, connected=True):
        return [t for t, by_id in self.beats
                if device_id in by_id and by_id[device_id]["connected"] is connected]


def _max_gap(times, start, end):
    marks = [start] + [t for t in times if start <= t <= end] + [end]
    return max(b - a for a, b in zip(marks, marks[1:]))


class TestConnectedPcsRideTheBeat(unittest.TestCase):
    def setUp(self):
        self.run_ = _Run(_Table(), env_extra={"MESH_QUEUE_PC_PROBE": "off"})
        self.addCleanup(self.run_.stop)

    def test_a_member_pc_the_deployment_does_not_list_is_named_well_inside_180_seconds(self):
        self.run_.run(1800)
        start, end = 1000.0 + STEP, self.run_.clock.now
        times = self.run_.named_times(MEMBER)
        self.assertTrue(times, "the member PC is named")
        gap = _max_gap(times, start, end)
        self.assertLess(gap, 60.0, "no gap near the 180 s a reader accepts, was %.0f s" % gap)
        self.assertLessEqual(gap, PRESENCE_CONNECTED_CARRY_SECONDS + 2 * STEP)

    def test_it_is_one_name_per_interval_for_all_workers_not_one_per_worker(self):
        self.run_.run(600)
        times = self.run_.named_times(MEMBER)
        # The tag carry names it as well, once per 300 s per worker (sixteen at once).
        # Outside those moments the connected source names it once per interval.
        window = [t for t in times if 40.0 < t - 1000.0 < 280.0]
        self.assertGreaterEqual(len(window), 6)
        self.assertLessEqual(len(window), 12, "a node is not named by every worker every poll")

    def test_an_unlisted_untagged_connected_pc_is_named_by_id_and_connection_only(self):
        self.run_.run(120)
        entries = [by_id[BYSTANDER] for _t, by_id in self.run_.beats if BYSTANDER in by_id]
        self.assertTrue(entries)
        for item in entries:
            self.assertEqual(set(item), {"device_id", "connected"},
                             "a name is private text about somebody's machine")
            self.assertIs(item["connected"], True)

    def test_a_node_that_was_never_connected_is_never_named(self):
        self.run_.run(300)
        self.assertEqual(self.run_.named_times(GONE, True) + self.run_.named_times(GONE, False), [])

    def test_a_pc_that_disconnects_is_named_offline_at_the_next_beat_and_back_online_when_it_returns(self):
        self.run_.run(100)
        self.run_.table.set_conn(MEMBER, 0)
        cut = self.run_.clock.now
        self.run_.run(60)
        offline = self.run_.named_times(MEMBER, connected=False)
        self.assertTrue(offline, "the server row turns offline without waiting for the receipt to age")
        self.assertLessEqual(offline[0] - cut, STEP * 2)
        self.assertEqual(len([t for t in offline if t > cut]), len(offline))
        self.assertEqual(len(set(offline)), len(offline))
        # Named as gone once by the connected source (the tag carry may add its own).
        self.assertLessEqual(len(offline), WORKERS + 1)
        back = self.run_.clock.now
        self.run_.table.set_conn(MEMBER, 1)
        self.run_.run(10)
        online_again = [t for t in self.run_.named_times(MEMBER, connected=True) if t > back]
        self.assertTrue(online_again)
        self.assertLessEqual(online_again[0] - back, STEP * 2)

    def test_the_listed_devices_still_ride_every_beat(self):
        self.run_.run(60)
        for _t, by_id in self.run_.beats:
            self.assertTrue({MANAGED_ONE, MANAGED_TWO, MANAGED_THREE} <= set(by_id))

    def test_the_beat_line_does_not_follow_the_interval(self):
        # One worker, five minutes: the journal line is written when the carried state
        # changes, and naming a connected node again every interval is not a change.
        def lines(with_connected):
            table = _Table()
            clock = _Clock()
            sent = []
            with patch("time.monotonic", clock):
                captured = _wired(table, CONFIGURED)
                worker = _workers(captured, 1, sent, with_connected)[0]
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    for _ in range(150):
                        clock.now += STEP
                        worker.run_once()
            return [line for line in out.getvalue().splitlines()
                    if "presence_beat at=" in line and "summary" not in line]

        self.assertEqual(len(lines(True)), len(lines(False)))


class TestTheSourceIsBoundedAndIsolated(unittest.TestCase):
    def test_a_failing_connected_source_costs_only_its_own_entries(self):
        sent = []

        def transport(path, payload):
            sent.append((path, payload))
            return 200, {"ok": True, "dispatch": None}

        def broken(room):
            raise RuntimeError("table unreadable")

        worker = OracleMeshExecutor(
            chat_origin="https://chat.example.test", channel_secret=SECRET,
            read_port=_StubPort(), transport=transport,
            presence_provider=lambda: [{"device_id": MANAGED_ONE, "connected": True}],
            connected_provider=broken,
        )
        worker.run_once()
        self.assertEqual([e["device_id"] for e in sent[0][1]["presence"]], [MANAGED_ONE])

    def test_a_connected_source_may_not_name_a_node_or_widen_the_entry(self):
        sent = []

        def transport(path, payload):
            sent.append((path, payload))
            return 200, {"ok": True, "dispatch": None}

        worker = OracleMeshExecutor(
            chat_origin="https://chat.example.test", channel_secret=SECRET,
            read_port=_StubPort(), transport=transport,
            presence_provider=lambda: [{"device_id": MANAGED_ONE, "connected": True}],
            connected_provider=lambda room: [
                {"device_id": MEMBER, "connected": True, "agent_name": "private text"},
                {"device_id": MANAGED_ONE, "connected": False},
                {"device_id": "bad id with spaces", "connected": True},
                {"device_id": BYSTANDER, "connected": True, "extra": 1},
            ],
        )
        worker.run_once()
        by_id = {e["device_id"]: e for e in sent[0][1]["presence"]}
        self.assertEqual(set(by_id), {MANAGED_ONE, MEMBER})
        self.assertEqual(by_id[MANAGED_ONE], {"device_id": MANAGED_ONE, "connected": True})
        self.assertEqual(by_id[MEMBER], {"device_id": MEMBER, "connected": True})

    def test_more_connected_nodes_than_one_beat_holds_are_all_named_in_turn(self):
        rows = [{"id": "node//extra%02d@Dd2cdFixture" % n, "name": "x", "conn": 1} for n in range(14)]
        table = _Table(rows=[{"id": MANAGED_ONE, "name": "m", "conn": 1}] + rows)
        run = _Run(table, device_ids=[MANAGED_ONE])
        self.addCleanup(run.stop)
        run.run(120)
        for beat_time, by_id in run.beats:
            self.assertLessEqual(len(by_id), MAX_PRESENCE_ENTRIES)
        for row in rows:
            times = run.named_times(row["id"])
            self.assertTrue(times, "%s is named" % row["id"])
            self.assertLess(_max_gap(times, 1000.0 + STEP, run.clock.now), 80.0)


class TestConnectedCarryRules(unittest.TestCase):
    def setUp(self):
        self.clock = _Clock()
        self.carry = ConnectedCarry(interval=30.0, clock=self.clock)

    def rows(self, **conn):
        return [{"device_id": key, "connected": bool(value)} for key, value in conn.items()]

    def test_first_sight_names_each_connected_node_once(self):
        first = self.carry.due(self.rows(a=1, b=1, c=0))
        self.assertEqual(sorted(e["device_id"] for e in first), ["a", "b"])
        self.assertEqual(self.carry.due(self.rows(a=1, b=1, c=0)), [])

    def test_a_node_is_named_again_after_the_interval(self):
        self.carry.due(self.rows(a=1))
        self.clock.now += 29.9
        self.assertEqual(self.carry.due(self.rows(a=1)), [])
        self.clock.now += 0.2
        self.assertEqual(self.carry.due(self.rows(a=1)), [{"device_id": "a", "connected": True}])

    def test_skipped_devices_are_left_to_their_own_path(self):
        self.assertEqual(self.carry.due(self.rows(a=1, b=1), skip=["a"]),
                         [{"device_id": "b", "connected": True}])

    def test_a_disconnected_node_is_named_gone_once_and_returns_at_once(self):
        self.carry.due(self.rows(a=1))
        self.assertEqual(self.carry.due(self.rows(a=0)), [{"device_id": "a", "connected": False}])
        self.assertEqual(self.carry.due(self.rows(a=0)), [])
        self.assertEqual(self.carry.due(self.rows(a=1)), [{"device_id": "a", "connected": True}])

    def test_a_node_that_leaves_the_table_is_named_gone_once(self):
        self.carry.due(self.rows(a=1))
        self.assertEqual(self.carry.due([]), [{"device_id": "a", "connected": False}])
        self.assertEqual(self.carry.due([]), [])

    def test_rows_that_are_not_nodes_are_ignored(self):
        junk = [None, "text", {"device_id": "", "connected": True},
                {"device_id": "has space", "connected": True},
                {"device_id": "x" * 300, "connected": True}, {"connected": True}]
        self.assertEqual(self.carry.due(junk), [])

    def test_the_limit_keeps_the_rest_due_and_sends_the_oldest_first(self):
        rows = self.rows(a=1, b=1, c=1)
        first = self.carry.due(rows, limit=2)
        self.assertEqual(len(first), 2)
        second = self.carry.due(rows, limit=2)
        self.assertEqual(len(second), 1, "the node left out is still due")
        self.assertEqual(second[0]["device_id"],
                         ({"a", "b", "c"} - {e["device_id"] for e in first}).pop())
        self.assertEqual(self.carry.due(rows, limit=0), [])

    def test_workers_asking_at_the_same_moment_name_a_node_once_between_them(self):
        results = []
        gate = threading.Barrier(WORKERS)

        def ask():
            gate.wait()
            results.append(self.carry.due(self.rows(a=1)))

        threads = [threading.Thread(target=ask) for _ in range(WORKERS)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sum(len(r) for r in results), 1)


if __name__ == "__main__":
    unittest.main()
