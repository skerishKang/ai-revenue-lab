"""#9422: the independent monitor corroborates the supervisor and never decides alone."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from kagent.contracts import ContractError
from kagent.local_agent_mesh_failover import (
    MeshFailoverController,
    MeshFailoverSupervisor,
)
from kagent.local_agent_mesh_monitor_input import (
    MONITOR_FRESH_SECONDS,
    monitor_inputs,
    read_monitor_verdict,
)

NOW = 1_800_000_000.0


def monitor_state(status="healthy", error="", checked=NOW - 30, schema="padiem_com2_monitor/v1"):
    return {"schema": schema, "status": status, "last_error": error, "last_check": checked}


class VerdictTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = str(Path(self.temp.name) / "monitor.json")

    def verdict(self, record=None, raw=None):
        if raw is not None:
            Path(self.path).write_text(raw, encoding="utf-8")
        elif record is not None:
            Path(self.path).write_text(json.dumps(record), encoding="utf-8")
        return read_monitor_verdict(self.path, clock=lambda: NOW)

    def test_status_mapping(self):
        self.assertEqual(self.verdict(monitor_state()), "healthy")
        self.assertEqual(self.verdict(monitor_state("pending", "chat_unreachable")), "pending")
        self.assertEqual(self.verdict(monitor_state("fault", "chat_http_503")), "fault")
        self.assertEqual(self.verdict(monitor_state("fault", "mesh_unreachable")), "mesh_fault")
        self.assertEqual(
            self.verdict(monitor_state("fault", "heartbeat_stale,mesh_http_502")), "mesh_fault")
        self.assertEqual(self.verdict(monitor_state("other")), "unknown")

    def test_only_the_heartbeat_silent_means_the_public_addresses_answered(self):
        self.assertEqual(self.verdict(monitor_state("pending", "heartbeat_stale")),
                         "heartbeat_silent")
        self.assertEqual(self.verdict(monitor_state("fault", "heartbeat_missing")),
                         "heartbeat_silent")
        self.assertEqual(self.verdict(monitor_state("fault", "heartbeat_stale,chat_http_503")),
                         "fault")
        self.assertEqual(self.verdict(monitor_state("pending", "heartbeat_stale,mesh_unreachable")),
                         "pending")
        self.assertEqual(self.verdict(monitor_state("fault", "")), "fault")
        self.assertEqual(monitor_inputs("heartbeat_silent"), (False, True))

    def test_missing_corrupt_foreign_old_or_future_verdicts_are_unknown(self):
        self.assertEqual(read_monitor_verdict(self.path, clock=lambda: NOW), "unknown")
        self.assertEqual(read_monitor_verdict("", clock=lambda: NOW), "unknown")
        self.assertEqual(self.verdict(raw="{broken"), "unknown")
        self.assertEqual(self.verdict(monitor_state(schema="other")), "unknown")
        self.assertEqual(self.verdict(monitor_state(checked=NOW - MONITOR_FRESH_SECONDS - 1)),
                         "unknown")
        self.assertEqual(self.verdict(monitor_state(checked=NOW + 5)), "unknown")
        self.assertEqual(self.verdict(monitor_state(checked=True)), "unknown")
        self.assertEqual(self.verdict(monitor_state("fault", "mesh_unreachable",
                                                    checked=NOW - MONITOR_FRESH_SECONDS - 1)),
                         "unknown")

    def test_only_a_confirmed_mesh_fault_counts_and_anything_unhealthy_holds_failback(self):
        self.assertEqual(monitor_inputs("mesh_fault"), (True, True))
        self.assertEqual(monitor_inputs("fault"), (False, True))
        self.assertEqual(monitor_inputs("pending"), (False, True))
        self.assertEqual(monitor_inputs("unknown"), (False, True))
        self.assertEqual(monitor_inputs("healthy"), (False, False))


class ControllerRuleTests(unittest.TestCase):
    def observe(self, control, *, restored=True, monitor_fault=False, holds=False,
                com2_connected=True, oracle_connected=False):
        return control.evaluate(
            com2_restored=restored, com2_device_connected=com2_connected,
            oracle_device_connected=oracle_connected, com2_heartbeat_age_seconds=0,
            monitor_fault=monitor_fault, monitor_holds_restore=holds)

    def test_a_confirmed_fault_goes_through_the_normal_confirmation_window(self):
        control = MeshFailoverController(fault_confirmations=2, initial_epoch=41)
        first = self.observe(control, monitor_fault=True)
        self.assertEqual((first.route_target, first.epoch), ("com2", 41))
        second = self.observe(control, monitor_fault=True)
        self.assertEqual(second.route_target, "oracle")

    def test_a_single_corroborated_pass_never_moves_the_route(self):
        control = MeshFailoverController(fault_confirmations=2, initial_epoch=41)
        self.observe(control, monitor_fault=True)
        recovered = self.observe(control)
        self.assertEqual((recovered.route_target, recovered.epoch), ("com2", 41))
        self.assertEqual(control.fault_streak, 0)

    def test_an_unhealthy_monitor_alone_does_not_fail_over(self):
        control = MeshFailoverController(fault_confirmations=1, initial_epoch=41)
        for _ in range(5):
            decision = self.observe(control, holds=True)
        self.assertEqual((decision.route_target, decision.epoch), ("com2", 41))

    def test_an_unhealthy_monitor_holds_failback_until_it_is_healthy_again(self):
        control = MeshFailoverController(
            initial_target="oracle", initial_route="oracle", initial_claim="oracle",
            restore_confirmations=2, initial_epoch=42)
        for _ in range(4):
            held = self.observe(control, holds=True, com2_connected=False, oracle_connected=True)
        self.assertEqual(held.route_target, "oracle")
        self.observe(control, com2_connected=False, oracle_connected=True)
        moved = self.observe(control, com2_connected=False, oracle_connected=True)
        self.assertEqual(moved.route_target, "com2")

    def test_non_boolean_inputs_are_refused(self):
        control = MeshFailoverController()
        for kwargs in ({"monitor_fault": 1}, {"monitor_holds_restore": "yes"}):
            with self.assertRaises(ContractError):
                control.evaluate(
                    com2_restored=True, com2_device_connected=True,
                    oracle_device_connected=False, **kwargs)


class _Presence:
    def connected_device_ids(self):
        return frozenset()

    def is_connected(self, target):
        return False


class SupervisorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.state, self.beat = root / "state.json", root / "beat.json"
        self.monitor = root / "monitor.json"
        self.beat.write_text(json.dumps({
            "target": "com2", "executor_alive": True, "device_connected": True,
            "ts": NOW}), encoding="utf-8")
        import os
        os.utime(self.beat, (NOW, NOW))

    def pass_once(self, path=True):
        supervisor = MeshFailoverSupervisor(
            controller=MeshFailoverController(fault_confirmations=1, initial_epoch=41),
            heartbeat_path=str(self.beat), presence=_Presence(), device_id="d",
            state_path=str(self.state), local_target="oracle", now=lambda: NOW,
            monitor_state_path=str(self.monitor) if path else None)
        return supervisor.run_once(), json.loads(self.state.read_text(encoding="utf-8"))

    def test_without_a_path_the_monitor_is_inert_and_absent_from_the_decision(self):
        self.monitor.write_text(json.dumps(monitor_state(
            "fault", "mesh_unreachable", checked=NOW)), encoding="utf-8")
        decision, saved = self.pass_once(path=False)
        self.assertEqual(decision.route_target, "com2")
        self.assertNotIn("monitor_status", saved)

    def test_a_confirmed_mesh_fault_is_recorded_and_moves_the_route_in_legacy_mode(self):
        self.monitor.write_text(json.dumps(monitor_state(
            "fault", "mesh_http_502", checked=NOW)), encoding="utf-8")
        decision, saved = self.pass_once()
        self.assertEqual(decision.route_target, "oracle")
        self.assertEqual(saved["monitor_status"], "mesh_fault")

    def test_an_absent_or_old_verdict_never_starts_a_switch(self):
        decision, saved = self.pass_once()
        self.assertEqual((decision.route_target, saved["monitor_status"]), ("com2", "unknown"))
        self.monitor.write_text(json.dumps(monitor_state(
            "fault", "mesh_unreachable", checked=NOW - 5000)), encoding="utf-8")
        decision, saved = self.pass_once()
        self.assertEqual((decision.route_target, saved["monitor_status"]), ("com2", "unknown"))

    def test_a_healthy_verdict_changes_nothing(self):
        self.monitor.write_text(json.dumps(monitor_state(checked=NOW)), encoding="utf-8")
        decision, saved = self.pass_once()
        self.assertEqual((decision.route_target, saved["monitor_status"]), ("com2", "healthy"))


class EntryPointTests(unittest.TestCase):
    def test_main_reads_the_monitor_path_and_records_the_verdict(self):
        import time
        from unittest.mock import patch

        import kagent.local_agent_mesh_failover as entry

        class Absent:
            def __init__(self, **kwargs):
                pass

            def connected_device_ids(self):
                return frozenset()

            def is_connected(self, target):
                return False

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            secret = root / "password"
            secret.write_text("synthetic", encoding="utf-8")
            beat = root / "beat.json"
            beat.write_text(json.dumps({
                "target": "com2", "executor_alive": True, "device_connected": True}),
                encoding="utf-8")
            monitor = root / "monitor.json"
            monitor.write_text(json.dumps(monitor_state(checked=time.time())), encoding="utf-8")
            env = {
                "MESH_FAILOVER_HEARTBEAT_PATH": str(beat),
                "MESH_FAILOVER_STATE_PATH": str(root / "state.json"),
                "MESH_FAILOVER_EVENTS_PATH": str(root / "events.log"),
                "MESH_FAILOVER_DEVICE_ID": "d", "MESH_FAILOVER_LOCAL_TARGET": "oracle",
                "ORACLE_MESH_MESHCTRL_JS": "synthetic", "ORACLE_MESH_URL": "wss://x.invalid",
                "ORACLE_MESH_LOGIN_USER": "synthetic", "ORACLE_MESH_PASSWORD_FILE": str(secret),
            }
            with patch.object(entry, "MeshCentralDevicePresence", Absent):
                self.assertEqual(entry.main(env), 0)
                self.assertNotIn("monitor_status", json.loads((root / "state.json").read_text("utf-8")))
                self.assertEqual(entry.main({**env, "MESH_FAILOVER_MONITOR_STATE_PATH": str(monitor)}), 0)
            saved = json.loads((root / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["monitor_status"], "healthy")


if __name__ == "__main__":
    unittest.main()
