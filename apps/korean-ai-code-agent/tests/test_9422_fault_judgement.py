"""#9422: the steadier primary-fault judgement, and the 12-04..05 replay.

Time, heartbeat files, route command, fence and PC are deterministic stand-ins; no
service or tunnel is touched. The replay feeds the recorded heartbeat arrivals of the
real incident through the real supervisor, once with the old rule and once with the
steadier one.
"""
from __future__ import annotations

import datetime as dt
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace

from kagent.contracts import ContractError
from kagent.local_agent_mesh_failover import (
    MeshFailoverController,
    MeshFailoverSupervisor,
    read_heartbeat,
)
from kagent.local_agent_mesh_judgement import (
    CANCEL_STABLE_SECONDS,
    MAINTENANCE_CAP_SECONDS,
    MISSED_BEAT_SECONDS,
    SWITCH_CONFIRM_SECONDS,
    begin_maintenance,
    beat_history,
    delivery_confirmed,
    end_maintenance,
    last_miss_time,
    main as maintenance_main,
    maintenance_active,
    missed_beats,
    stability_enabled,
    stability_inputs,
)

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "mesh_fault_replay_9422.json"
DEVICE = "requested-device"
NOMINAL = 68
EPOCH = 41


def utc(text: str) -> float:
    return dt.datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()


class _Presence:
    def __init__(self, pc):
        self.pc = pc

    def connected_device_ids(self):
        return frozenset({DEVICE}) if self.pc.on == "standby" else frozenset()

    def is_connected(self, target):
        return target in self.connected_device_ids()


class _PC:
    def __init__(self):
        self.on, self._next = "primary", None

    def settle(self):
        if self._next:
            self.on, self._next = self._next, None


class _Route:
    agent_url = "synthetic"

    def __init__(self, target):
        self.target = target

    def identity(self):
        return "synthetic"

    def tunnel_arguments(self):
        return ["synthetic"]


class Rig:
    """One supervisor timer pass at a time, each in a 'fresh process' like main()."""

    def __init__(self, folder, *, stability, ordered=False, start=1_800_000_000.0,
                 marker=None, monitor=None, run_log=None):
        root = Path(folder)
        self.state, self.beat = str(root / "d.json"), str(root / "h.json")
        self.marker, self.monitor = marker, monitor
        self.run_log = run_log
        self.stability, self.ordered = stability, ordered
        self.now, self.pc = start, _PC()
        self.events, self.errors, self.route_calls = [], [], []
        self.last_beat = None

    def beat_at(self, stamp):
        Path(self.beat).write_text(json.dumps({
            "target": "com2", "executor_alive": True,
            "device_connected": self.pc.on == "primary", "ts": stamp}), encoding="utf-8")
        os.utime(self.beat, (stamp, stamp))

    def _route(self, state):
        self.route_calls.append({"route_target": state["route_target"], "epoch": state["epoch"],
                                 "at": self.now})
        self.pc._next = "primary" if state["route_target"] == "com2" else "standby"

    def saved(self):
        return read_heartbeat(self.state)

    def tick(self):
        self.pc.settle()
        previous = self.saved()
        controller = MeshFailoverController(
            initial_target=previous.get("route_target", "com2"),
            initial_route=previous.get("route_target", "com2"),
            initial_claim=previous.get("active_target"),
            pending_handoff=previous.get("handoff_pending") is True,
            fault_streak=int(previous.get("fault_streak", 0) or 0),
            restore_streak=int(previous.get("restore_streak", 0) or 0),
            initial_epoch=max(1, int(previous.get("epoch", EPOCH) or EPOCH)),
        )
        supervisor = MeshFailoverSupervisor(
            controller=controller, heartbeat_path=self.beat, presence=_Presence(self.pc),
            device_id=DEVICE, state_path=self.state, local_target="oracle",
            routes={"com2": _Route("com2"), "oracle": _Route("oracle")} if self.ordered else None,
            now=lambda: self.now, stability=self.stability, ordered_handoff=self.ordered,
            fence_check=(lambda target, epoch: True) if self.ordered else None,
            route_delivery=self._route if self.ordered else None,
            maintenance_path=self.marker, monitor_state_path=self.monitor,
        )
        try:
            with redirect_stdout(io.StringIO()):
                decision = supervisor.run_once()
        except ContractError as exc:
            self.errors.append(str(exc))
            return None
        for event in decision.events:
            self.events.append((self.now, event))
        if self.run_log is not None:
            with self.run_log.open("a", encoding="utf-8") as handle:
                handle.write(supervisor.log_line(decision) + "\n")
        return decision

    def faults(self):
        return [t for t, e in self.events if e == "COM2_FAULT"]

    def restores(self):
        return [t for t, e in self.events if e == "COM2_RESTORED"]

    def drive(self, arrivals, until, period=61.0, offset=0.0):
        """Tick every ``period`` seconds, delivering each arrival when its time has come."""
        pending = sorted(arrivals)
        index, tick = 0, arrivals[0] if arrivals else self.now
        self.now = tick + offset
        while self.now < until:
            while index < len(pending) and pending[index] <= self.now:
                self.beat_at(pending[index])
                index += 1
            self.tick()
            self.now += period


def nominal(start, stop, gap=NOMINAL):
    return [start + gap * i for i in range(int((stop - start) // gap) + 1)]


class _Folder(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)


class ModuleTests(_Folder):
    def test_switch_parse(self):
        self.assertFalse(stability_enabled({}))
        self.assertTrue(stability_enabled({"PADIEM_MESH_FAILOVER_STABILITY": "1"}))
        with self.assertRaises(ContractError):
            stability_enabled({"PADIEM_MESH_FAILOVER_STABILITY": "yes"})

    def test_beat_history_keeps_new_arrivals_only_and_stays_bounded(self):
        history = beat_history({}, 100.0)
        self.assertEqual(beat_history({"beat_arrivals": history}, 100.0), [100.0])
        self.assertEqual(beat_history({"beat_arrivals": history}, 90.0), [100.0])
        self.assertEqual(beat_history({"beat_arrivals": history}, None), [100.0])
        many = {"beat_arrivals": [float(i) for i in range(100)]}
        self.assertEqual(len(beat_history(many, 200.0)), 24)
        self.assertEqual(beat_history({"beat_arrivals": ["x", True, 5]}, 6.0), [5.0, 6.0])

    def test_a_missed_beat_is_a_gap_longer_than_a_beat_and_a_half(self):
        steady = [0, 68, 136, 204, 272]
        self.assertEqual(missed_beats(steady, 280), 0)
        self.assertIsNone(last_miss_time(steady, 280))
        gap = [0, 68, 136, 272, 340]
        self.assertEqual(missed_beats(gap, 345), 1)
        self.assertEqual(last_miss_time(gap, 345), 272)
        self.assertEqual(missed_beats(gap, 345 + 2000), 1)
        self.assertEqual(last_miss_time(steady, 272 + MISSED_BEAT_SECONDS + 1), 272 + MISSED_BEAT_SECONDS + 1)
        self.assertEqual(missed_beats([0, 120], 125), 1)
        self.assertEqual(missed_beats([0, 110], 115), 0)

    def test_maintenance_marker_is_capped_and_expires(self):
        marker = str(self.root / "marker.json")
        self.assertFalse(maintenance_active(marker, 100.0))
        self.assertFalse(maintenance_active(None, 100.0))
        begin_maintenance(marker, 10, "deploy", now=1000.0)
        self.assertTrue(maintenance_active(marker, 1000.0))
        self.assertTrue(maintenance_active(marker, 1000.0 + 600))
        self.assertFalse(maintenance_active(marker, 1000.0 + 601))
        self.assertFalse(maintenance_active(marker, 999.0))
        Path(marker).write_text(json.dumps({
            "schema": "padiem_mesh_maintenance/v1", "begin": 1000.0,
            "until": 1000.0 + 10 * 3600}), encoding="utf-8")
        self.assertTrue(maintenance_active(marker, 1000.0 + MAINTENANCE_CAP_SECONDS))
        self.assertFalse(maintenance_active(marker, 1000.0 + MAINTENANCE_CAP_SECONDS + 1))
        for broken in ("{bad", json.dumps({"schema": "x", "begin": 1, "until": 99}),
                       json.dumps({"schema": "padiem_mesh_maintenance/v1", "begin": 5, "until": 5}),
                       json.dumps({"schema": "padiem_mesh_maintenance/v1", "begin": True, "until": 9})):
            Path(marker).write_text(broken, encoding="utf-8")
            self.assertFalse(maintenance_active(marker, 6.0), broken)

    def test_announcing_is_bounded_and_ending_is_idempotent(self):
        marker = str(self.root / "marker.json")
        for minutes in (0, -1, 31, True, "5"):
            with self.assertRaises(ContractError):
                begin_maintenance(marker, minutes, "deploy")
        with self.assertRaises(ContractError):
            begin_maintenance(marker, 5, "anything")
        with self.assertRaises(ContractError):
            begin_maintenance("", 5, "deploy")
        begin_maintenance(marker, 30, "restart", now=1.0)
        end_maintenance(marker)
        end_maintenance(marker)
        self.assertFalse(Path(marker).exists())

    def test_command_line(self):
        env = {"MESH_FAILOVER_MAINTENANCE_PATH": str(self.root / "m.json")}
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(maintenance_main(["begin", "5", "deploy"], environ=env), 0)
            self.assertEqual(maintenance_main(["status"], environ=env), 0)
            self.assertEqual(maintenance_main(["end"], environ=env), 0)
        self.assertEqual(json.loads(out.getvalue().splitlines()[1]), {"active": True})
        with redirect_stderr(io.StringIO()):
            self.assertEqual(maintenance_main([], environ=env), 2)
            self.assertEqual(maintenance_main(["begin", "99", "deploy"], environ=env), 2)
            self.assertEqual(maintenance_main(["begin", "x", "deploy"], environ=env), 2)
            self.assertEqual(maintenance_main(["status"], environ={}), 0)

    def test_the_route_is_applied_for_a_crash_loop_even_with_a_fresh_beat(self):
        def decide(history, *, restored, marker=None, now=2000.0):
            _, state = stability_inputs(
                previous={"beat_arrivals": history}, now=now, restored=restored,
                arrival=history[-1] if history else None, age=now - history[-1],
                route="oracle", monitor_verdict=None, maintenance_path=marker,
                ordered=True, stale_limit=180)
            return state["delivery_ok"]

        steady = [1700.0, 1768.0, 1836.0, 1904.0, 1972.0]
        one_gap = [1500.0, 1568.0, 1636.0, 1850.0, 1918.0, 1986.0]
        loop = [1200.0, 1340.0, 1480.0, 1620.0, 1760.0, 1900.0, 1990.0]
        self.assertFalse(decide(steady, restored=True))
        self.assertFalse(decide(one_gap, restored=True))
        self.assertTrue(decide(loop, restored=True))
        self.assertTrue(decide(steady, restored=False))
        marker = str(self.root / "marker.json")
        begin_maintenance(marker, 5, "deploy", now=1990.0)
        self.assertFalse(decide(loop, restored=False, marker=marker))

    def test_second_look_before_the_route_is_applied(self):
        staged = {"stability": True, "route_target": "oracle", "handoff_staged_at": 1000.0,
                  "delivery_ok": True}
        self.assertFalse(delivery_confirmed(staged, 1000.0 + SWITCH_CONFIRM_SECONDS - 1))
        self.assertTrue(delivery_confirmed(staged, 1000.0 + SWITCH_CONFIRM_SECONDS))
        self.assertFalse(delivery_confirmed({**staged, "delivery_ok": False}, 5000.0))
        self.assertFalse(delivery_confirmed({**staged, "handoff_staged_at": None}, 5000.0))
        self.assertTrue(delivery_confirmed({**staged, "route_target": "com2", "delivery_ok": False}, 1.0))
        self.assertTrue(delivery_confirmed({"route_target": "oracle"}, 1.0))


class ControllerTests(unittest.TestCase):
    def observe(self, control, **kwargs):
        return control.evaluate(
            com2_restored=kwargs.pop("restored", False), com2_device_connected=False,
            oracle_device_connected=False, com2_heartbeat_age_seconds=0, **kwargs)

    def test_a_held_fault_window_does_not_advance(self):
        control = MeshFailoverController(fault_confirmations=2, initial_epoch=41)
        for _ in range(10):
            held = self.observe(control, fault_hold=True)
        self.assertEqual((held.route_target, control.fault_streak), ("com2", 0))
        self.observe(control)
        self.assertEqual(self.observe(control).route_target, "oracle")

    def test_a_held_fault_window_keeps_what_it_had(self):
        control = MeshFailoverController(fault_confirmations=3, initial_epoch=41)
        self.observe(control)
        self.observe(control, fault_hold=True)
        self.assertEqual(control.fault_streak, 1)

    def test_a_restore_hold_blocks_only_the_failback(self):
        control = MeshFailoverController(
            initial_target="oracle", initial_route="oracle", initial_claim="oracle",
            restore_confirmations=2, initial_epoch=42)
        for _ in range(5):
            self.assertEqual(self.observe(control, restored=True, restore_hold=True).route_target,
                             "oracle")
        self.observe(control, restored=True)
        self.assertEqual(self.observe(control, restored=True).route_target, "com2")
        steady = MeshFailoverController(fault_confirmations=1, initial_epoch=41)
        self.assertEqual(self.observe(steady, restored=True, restore_hold=True).route_target, "com2")

    def test_an_unapplied_route_is_taken_back_without_a_pending_handoff_or_epoch(self):
        def staged():
            control = MeshFailoverController(
                fault_confirmations=1, restore_confirmations=1, initial_epoch=41)
            control.evaluate(
                com2_restored=False, com2_device_connected=False, oracle_device_connected=False,
                ordered_handoff=True)
            return control

        for cancel, pending in ((True, False), (False, True)):
            control = staged()
            self.assertTrue(control.handoff_pending)
            back = control.evaluate(
                com2_restored=True, com2_device_connected=True, oracle_device_connected=False,
                com2_heartbeat_age_seconds=0, ordered_handoff=True, cancel_unapplied=cancel)
            self.assertEqual((back.route_target, back.epoch), ("com2", 41))
            self.assertEqual(control.handoff_pending, pending)

    def test_non_boolean_inputs_are_refused(self):
        control = MeshFailoverController()
        for name in ("restore_hold", "fault_hold", "cancel_unapplied"):
            with self.assertRaises(ContractError):
                control.evaluate(com2_restored=True, com2_device_connected=True,
                                 oracle_device_connected=False, **{name: 1})


class SupervisorTests(_Folder):
    def test_switch_off_leaves_the_decision_exactly_as_before(self):
        rig = Rig(self.root, stability=False)
        arrivals = nominal(rig.now, rig.now + 1200)
        rig.drive(arrivals, arrivals[-1] + 30)
        for key in ("stability", "beat_arrivals", "last_unstable_at", "fault_history",
                    "maintenance_hold", "handoff_staged_at", "delivery_ok"):
            self.assertNotIn(key, rig.saved())

    def test_switch_on_records_beats_and_nothing_else_changes_when_healthy(self):
        rig = Rig(self.root, stability=True)
        arrivals = nominal(rig.now, rig.now + 1200)
        rig.drive(arrivals, arrivals[-1] + 30)
        saved = rig.saved()
        self.assertEqual((saved["epoch"], saved["route_target"], saved["active_target"]),
                         (EPOCH, "com2", "com2"))
        self.assertEqual(rig.faults(), [])
        self.assertTrue(saved["stability"] and saved["beat_arrivals"])

    def outage(self, rig, gap, *, before=900, after=1500):
        start = rig.now
        arrivals = nominal(start, start + before) + nominal(start + before + gap,
                                                          start + before + gap + after)
        rig.drive(arrivals, arrivals[-1] + 10)
        return start + before

    def test_an_announced_restart_does_not_advance_the_fault_window(self):
        marker = str(self.root / "marker.json")
        rig = Rig(self.root, stability=True, marker=marker)
        cut = rig.now + 900
        begin_maintenance(marker, 10, "deploy", now=cut + 10)
        self.outage(rig, 360)
        self.assertEqual(rig.faults(), [])
        self.assertEqual(rig.saved()["epoch"], EPOCH)
        self.assertEqual(rig.saved()["route_target"], "com2")

    def test_without_the_announcement_the_same_gap_is_judged(self):
        rig = Rig(self.root, stability=True)
        self.outage(rig, 360)
        self.assertEqual(len(rig.faults()), 1)

    def test_an_announcement_that_never_ends_is_judged_once_it_expires(self):
        marker = str(self.root / "marker.json")
        rig = Rig(self.root, stability=True, marker=marker)
        cut = rig.now + 900
        arrivals = nominal(rig.now, cut)
        begin_maintenance(marker, 5, "restart", now=cut + 10)
        rig.drive(arrivals, cut + 1200)
        faults = rig.faults()
        self.assertEqual(len(faults), 1)
        self.assertGreater(faults[0], cut + 10 + 300)
        self.assertLess(faults[0], cut + 10 + 300 + 250)

    def test_a_staged_route_for_a_blip_is_taken_back_without_moving_anything(self):
        rig = Rig(self.root, stability=True, ordered=True)
        self.outage(rig, 330, after=2400)
        saved = rig.saved()
        self.assertEqual(len(rig.faults()), 1)
        self.assertEqual(rig.route_calls, [])
        self.assertEqual((saved["route_target"], saved["active_target"], saved["handoff_pending"]),
                         ("com2", "com2", False))
        self.assertEqual(saved["epoch"], EPOCH)
        self.assertEqual(rig.pc.on, "primary")

    def test_a_real_outage_is_applied_only_after_the_second_look(self):
        rig = Rig(self.root, stability=True, ordered=True)
        cut = rig.now + 900
        arrivals = nominal(rig.now, cut)
        rig.drive(arrivals, cut + 1500)
        staged = rig.faults()[0]
        self.assertEqual(len(rig.route_calls), 1)
        applied = rig.route_calls[0]["at"]
        self.assertGreaterEqual(applied - staged, SWITCH_CONFIRM_SECONDS)
        self.assertLess(applied - staged, SWITCH_CONFIRM_SECONDS + 130)
        self.assertEqual(rig.route_calls[0]["route_target"], "oracle")
        saved = rig.saved()
        self.assertEqual((saved["epoch"], saved["active_target"]), (EPOCH + 1, "oracle"))
        self.assertTrue(saved["handoff_delivery_attempted"] is False)

    def test_the_real_outage_is_judged_as_fast_as_before(self):
        times = {}
        for stability in (False, True):
            with tempfile.TemporaryDirectory() as folder:
                rig = Rig(folder, stability=stability)
                cut = rig.now + 900
                rig.drive(nominal(rig.now, cut), cut + 700)
                times[stability] = rig.faults()[0] - cut
        self.assertEqual(times[False], times[True])
        self.assertLess(times[True], 400)

    def test_a_silent_heartbeat_channel_with_healthy_public_paths_waits_longer(self):
        monitor = str(self.root / "monitor.json")
        rig = Rig(self.root, stability=True, monitor=monitor)
        cut = rig.now + 900
        rig.drive(nominal(rig.now, cut), cut + 100)

        def report(status, error):
            Path(monitor).write_text(json.dumps({
                "schema": "padiem_com2_monitor/v1", "status": status, "last_error": error,
                "last_check": rig.now}), encoding="utf-8")

        while rig.now < cut + 1500:
            report("pending", "heartbeat_stale")
            rig.tick()
            rig.now += 61
        silent_faults = rig.faults()
        self.assertEqual(len(silent_faults), 1)
        self.assertGreater(silent_faults[0] - cut, 600)
        self.assertEqual(rig.saved()["monitor_status"], "heartbeat_silent")

    def test_a_failing_public_mesh_is_not_waited_on(self):
        monitor = str(self.root / "monitor.json")
        rig = Rig(self.root, stability=True, monitor=monitor)
        cut = rig.now + 900
        rig.drive(nominal(rig.now, cut), cut + 100)
        while rig.now < cut + 600:
            Path(monitor).write_text(json.dumps({
                "schema": "padiem_com2_monitor/v1", "status": "fault",
                "last_error": "heartbeat_stale,mesh_unreachable", "last_check": rig.now}),
                encoding="utf-8")
            rig.tick()
            rig.now += 61
        self.assertEqual(len(rig.faults()), 1)
        self.assertLess(rig.faults()[0] - cut, 400)


class ReplayTests(unittest.TestCase):
    """The recorded incident: one real fault, judged four times and restored three times."""

    @classmethod
    def setUpClass(cls):
        data = json.loads(FIXTURE.read_text(encoding="utf-8"))
        cls.start = utc(data["window_start"])
        cls.arrivals = [cls.start + x for x in data["seconds_after_start"]]
        cls.first_fault = utc(data["incident"]["first_fault_judged"])
        cls.ended = utc(data["incident"]["last_missed_beat"])
        cls.cache = {}

    def replay(self, stability, period, *, ordered=False):
        key = (stability, period, ordered)
        if key not in self.cache:
            with tempfile.TemporaryDirectory() as folder:
                rig = Rig(folder, stability=stability, ordered=ordered,
                          start=self.start + 3600)
                rig.drive(self.arrivals, utc("2026-12-05T02:00:00Z"), period=period,
                          offset=period * 0.37)
                self.cache[key] = (rig.faults(), rig.restores(), list(rig.route_calls),
                                   dict(rig.saved()))
        return self.cache[key]

    def test_the_old_rule_flaps_inside_the_one_incident(self):
        for period in (60.0, 61.0, 64.0):
            faults, restores, _, _ = self.replay(False, period)
            self.assertGreaterEqual(len(faults), 4, period)
            self.assertGreaterEqual(len(restores), 4, period)
            self.assertLess(abs(faults[0] - self.first_fault), 90, period)

    def test_the_steadier_rule_judges_the_incident_once(self):
        for period in (60.0, 61.0, 64.0):
            faults, restores, _, _ = self.replay(True, period)
            self.assertEqual(len(faults), 1, period)
            self.assertLess(abs(faults[0] - self.first_fault), 90, period)

    def test_the_real_mesh_incident_is_still_judged_at_the_same_moment(self):
        for period in (60.0, 61.0, 64.0):
            old = self.replay(False, period)[0][0]
            new = self.replay(True, period)[0][0]
            self.assertEqual(old, new, period)

    def test_the_primary_is_restored_only_after_a_quiet_stretch_without_missed_beats(self):
        for period in (60.0, 61.0, 64.0):
            _, restores, _, _ = self.replay(True, period)
            self.assertEqual(len(restores), 1, period)
            self.assertGreaterEqual(restores[0], self.ended + 900, period)
            self.assertLess(restores[0], self.ended + 900 + 300, period)

    def test_ordered_mode_applies_one_route_for_the_incident_and_one_back(self):
        faults, restores, calls, saved = self.replay(True, 61.0, ordered=True)
        self.assertEqual(len(faults), 1)
        self.assertEqual([c["route_target"] for c in calls], ["oracle", "com2"])
        self.assertGreaterEqual(calls[0]["at"] - faults[0], SWITCH_CONFIRM_SECONDS)
        self.assertGreaterEqual(calls[1]["at"], self.ended + 900)
        self.assertEqual(saved["active_target"], "com2")
        self.assertEqual(saved["epoch"], EPOCH + 2)
        self.assertGreater(CANCEL_STABLE_SECONDS, 0)


if __name__ == "__main__":
    unittest.main()
