"""#9422 ordered MeshCentral route and claim epoch handoff regressions.

All transport, fencing and presence observations are deterministic fakes.
No service, DNS, tunnel, queue or real PC is touched.
"""
from __future__ import annotations

import json
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from kagent.contracts import ContractError
from kagent.local_agent_mesh_failover import (
    MeshFailoverController,
    MeshFailoverSupervisor,
)
from kagent.local_agent_mesh_failover_wiring import configured_claim_gate
from kagent.local_agent_mesh_ordered_handoff import configured_fence_check


class _Presence:
    def __init__(self, *devices):
        self.ids = set(devices)

    def connected_device_ids(self):
        return frozenset(self.ids)

    def is_connected(self, target):
        return target in self.ids


class _Route:
    agent_url = "synthetic"

    def __init__(self, target):
        self.target = target

    def identity(self):
        return "synthetic-route"

    def tunnel_arguments(self):
        return ["synthetic"]


class OrderedControllerTests(unittest.TestCase):
    def test_fault_stages_route_without_epoch_even_when_device_is_connected(self):
        control = MeshFailoverController(fault_confirmations=1, initial_epoch=33)
        first = control.evaluate(
            com2_restored=False, com2_device_connected=False,
            oracle_device_connected=True, oracle_connected_count=1,
            ordered_handoff=True,
        )
        self.assertEqual(first.route_target, "oracle")
        self.assertIsNone(first.active_target)
        self.assertEqual(first.epoch, 33)
        self.assertTrue(control.handoff_pending)
        waiting = control.evaluate(
            com2_restored=False, com2_device_connected=False,
            oracle_device_connected=True, oracle_connected_count=1,
            ordered_handoff=True, route_acknowledged=False,
        )
        self.assertEqual(waiting.epoch, 33)
        self.assertIsNone(waiting.active_target)

    def test_acknowledgement_without_reconnection_cannot_advance_epoch(self):
        control = MeshFailoverController(fault_confirmations=1, initial_epoch=33)
        control.evaluate(
            com2_restored=False, com2_device_connected=False,
            oracle_device_connected=False, ordered_handoff=True,
        )
        without_count = control.evaluate(
            com2_restored=False, com2_device_connected=False,
            oracle_device_connected=True, oracle_connected_count=0,
            ordered_handoff=True, route_acknowledged=True,
        )
        self.assertEqual((without_count.epoch, without_count.active_target), (33, None))
        committed = control.evaluate(
            com2_restored=False, com2_device_connected=False,
            oracle_device_connected=True, oracle_connected_count=1,
            ordered_handoff=True, route_acknowledged=True,
        )
        self.assertEqual((committed.epoch, committed.active_target), (34, "oracle"))
        self.assertFalse(control.handoff_pending)

    def test_minimum_connected_devices_is_enforced_without_new_maximum(self):
        control = MeshFailoverController(fault_confirmations=1, initial_epoch=33)
        control.evaluate(
            com2_restored=False, com2_device_connected=False,
            oracle_device_connected=False, ordered_handoff=True,
        )
        one = control.evaluate(
            com2_restored=False, com2_device_connected=False,
            oracle_device_connected=True, oracle_connected_count=1,
            minimum_connected_devices=2,
            ordered_handoff=True, route_acknowledged=True,
        )
        self.assertEqual(one.epoch, 33)
        many = control.evaluate(
            com2_restored=False, com2_device_connected=False,
            oracle_device_connected=True, oracle_connected_count=2,
            minimum_connected_devices=2,
            ordered_handoff=True, route_acknowledged=True,
        )
        self.assertEqual(many.epoch, 34)

    def test_recovery_requires_route_ack_then_primary_device_reconnect(self):
        control = MeshFailoverController(
            initial_epoch=34, initial_target="oracle",
            initial_claim="oracle", fault_confirmations=1,
            restore_confirmations=1,
        )
        staged = control.evaluate(
            com2_restored=True, com2_device_connected=True,
            oracle_device_connected=True, oracle_connected_count=1,
            com2_connected_count=1, ordered_handoff=True,
            com2_heartbeat_age_seconds=0,
        )
        self.assertEqual((staged.route_target, staged.epoch, staged.active_target),
                         ("com2", 34, None))
        disconnected = control.evaluate(
            com2_restored=True, com2_device_connected=False,
            oracle_device_connected=True, oracle_connected_count=1,
            com2_connected_count=0, ordered_handoff=True,
            route_acknowledged=True, com2_heartbeat_age_seconds=0,
        )
        self.assertEqual((disconnected.epoch, disconnected.active_target), (34, None))
        restored = control.evaluate(
            com2_restored=True, com2_device_connected=True,
            oracle_device_connected=False, com2_connected_count=1,
            ordered_handoff=True, route_acknowledged=True,
            com2_heartbeat_age_seconds=0,
        )
        self.assertEqual((restored.epoch, restored.active_target), (35, "com2"))

    def test_bad_thresholds_fail_closed(self):
        control = MeshFailoverController(fault_confirmations=1)
        with self.assertRaises(ContractError):
            control.evaluate(
                com2_restored=False, com2_device_connected=False,
                oracle_device_connected=False, ordered_handoff=True,
                minimum_connected_devices=0,
            )


class OrderedSupervisorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.state = Path(self.temp.name) / "state.json"
        self.heartbeat = Path(self.temp.name) / "beat.json"
        self.heartbeat.write_text(json.dumps({
            "target": "com2", "executor_alive": False,
            "device_connected": False, "ts": time.time(),
        }), encoding="utf-8")
        self.presence = _Presence()
        self.delivery_calls = []
        self.fence_calls = []

    def supervisor(self, *, fenced=True, delivery_failure=False,
                   controller=None, minimum=1):
        def check(target, epoch):
            self.fence_calls.append((target, epoch))
            return fenced

        def deliver(state):
            self.delivery_calls.append(state.copy())
            if delivery_failure:
                raise ContractError("route transport unavailable")

        return MeshFailoverSupervisor(
            controller=controller or MeshFailoverController(
                fault_confirmations=1, initial_epoch=33
            ),
            heartbeat_path=str(self.heartbeat),
            presence=self.presence,
            device_id="requested-device",
            state_path=str(self.state),
            local_target="oracle",
            routes={"com2": _Route("com2"), "oracle": _Route("oracle")},
            ordered_handoff=True,
            fence_check=check,
            route_delivery=deliver,
            minimum_connected_devices=minimum,
        )

    def saved(self):
        return json.loads(self.state.read_text(encoding="utf-8"))

    def test_missing_fence_proof_refuses_route_and_epoch(self):
        supervisor = self.supervisor(fenced=False)
        with self.assertRaises(ContractError):
            supervisor.run_once()
        self.assertEqual(self.delivery_calls, [])
        self.assertEqual(self.saved()["epoch"], 33)
        self.assertIsNone(self.saved()["active_target"])
        self.assertFalse(self.saved()["handoff_route_acked"])

    def test_delivery_failure_stays_unclaimed_at_old_epoch(self):
        supervisor = self.supervisor(delivery_failure=True)
        with self.assertRaises(ContractError):
            supervisor.run_once()
        self.assertEqual(len(self.delivery_calls), 1)
        self.assertEqual(self.delivery_calls[0]["epoch"], 33)
        self.assertEqual(self.delivery_calls[0]["route_target"], "oracle")
        self.assertIsNone(self.delivery_calls[0]["active_target"])
        self.assertFalse(self.saved()["handoff_route_acked"])
        self.assertEqual(self.saved()["epoch"], 33)

    def test_connected_device_before_route_ack_cannot_claim(self):
        self.presence.ids.add("requested-device")
        supervisor = self.supervisor(delivery_failure=True)
        with self.assertRaises(ContractError):
            supervisor.run_once()
        self.assertEqual(self.saved()["epoch"], 33)
        self.assertIsNone(self.saved()["active_target"])

    def test_delivery_ack_and_next_presence_tick_are_distinct(self):
        supervisor = self.supervisor()
        first = supervisor.run_once()
        self.assertEqual(first.epoch, 33)
        self.assertTrue(self.saved()["handoff_route_acked"])
        self.assertIsNone(self.saved()["active_target"])
        second = supervisor.run_once()
        self.assertEqual(second.epoch, 33)
        self.assertEqual(len(self.delivery_calls), 1)
        self.presence.ids.add("requested-device")
        third = supervisor.run_once()
        self.assertEqual((third.epoch, third.active_target), (34, "oracle"))
        self.assertEqual(self.saved()["handoff_verified_epoch"], 34)
        self.assertFalse(self.saved()["handoff_pending"])
        gate = configured_claim_gate({
            "PADIEM_MESH_FAILOVER_WIRING": "1",
            "PADIEM_MESH_FAILOVER_ROUTE_DELIVERY": "1",
            "MESH_FAILOVER_STATE_PATH": str(self.state),
            "MESH_FAILOVER_LOCAL_TARGET": "oracle",
        })
        self.assertTrue(gate())

    def test_timer_restart_keeps_persisted_ack_but_never_skips_fence_check(self):
        first = self.supervisor()
        first.run_once()
        self.assertTrue(self.saved()["handoff_route_acked"])
        saved = self.saved()
        self.presence.ids.add("requested-device")
        restarted = self.supervisor(controller=MeshFailoverController(
            fault_confirmations=1, initial_target=saved["route_target"],
            initial_route=saved["route_target"],
            initial_claim=saved["active_target"],
            initial_epoch=saved["epoch"],
            pending_handoff=saved["handoff_pending"],
            fault_streak=saved["fault_streak"],
        ))
        decision = restarted.run_once()
        self.assertEqual(decision.epoch, 34)
        self.assertEqual(len(self.delivery_calls), 1)

    def test_fence_lost_after_route_ack_does_not_grant_claim(self):
        permit = {"allowed": True}
        supervisor = self.supervisor()
        supervisor.fence_check = lambda _target, _epoch: permit["allowed"]
        supervisor.run_once()
        self.presence.ids.add("requested-device")
        permit["allowed"] = False
        with self.assertRaises(ContractError):
            supervisor.run_once()
        self.assertEqual(self.saved()["epoch"], 33)
        self.assertIsNone(self.saved()["active_target"])

    def test_minimum_presence_two_requires_two_connected_ids(self):
        supervisor = self.supervisor(minimum=2)
        supervisor.run_once()
        self.presence.ids.add("requested-device")
        second = supervisor.run_once()
        self.assertEqual(second.epoch, 33)
        self.presence.ids.add("second-device")
        third = supervisor.run_once()
        self.assertEqual(third.epoch, 34)

    def test_failback_supervisor_waits_for_primary_reconnect_after_ack(self):
        self.presence.ids.add("requested-device")
        self.heartbeat.write_text(json.dumps({
            "target": "com2", "executor_alive": True,
            "device_connected": False, "ts": time.time(),
        }), encoding="utf-8")
        control = MeshFailoverController(
            fault_confirmations=1, restore_confirmations=1,
            initial_target="oracle", initial_route="oracle",
            initial_claim="oracle", initial_epoch=34,
        )
        supervisor = self.supervisor(controller=control)
        route_only = supervisor.run_once()
        self.assertEqual((route_only.route_target, route_only.epoch), ("com2", 34))
        self.assertIsNone(route_only.active_target)
        self.assertTrue(self.saved()["handoff_route_acked"])
        not_yet = supervisor.run_once()
        self.assertEqual((not_yet.epoch, not_yet.active_target), (34, None))
        self.heartbeat.write_text(json.dumps({
            "target": "com2", "executor_alive": True,
            "device_connected": True, "ts": time.time(),
        }), encoding="utf-8")
        returned = supervisor.run_once()
        self.assertEqual((returned.epoch, returned.active_target), (35, "com2"))
        self.assertEqual(self.saved()["handoff_verified_epoch"], 35)
        self.assertEqual(len(self.delivery_calls), 1)


class FencingVerifierTests(unittest.TestCase):
    def test_without_command_is_always_closed(self):
        self.assertFalse(configured_fence_check({})("oracle", 33))

    def test_approved_command_receives_only_target_and_current_epoch(self):
        calls = []
        def runner(argv, **kwargs):
            calls.append((argv, kwargs))
            return SimpleNamespace(returncode=0)
        checker = configured_fence_check({
            "PADIEM_MESH_FENCE_COMMAND": str(Path(tempfile.gettempdir()) / "fence-verifier"),
        }, runner=runner)
        self.assertTrue(checker("oracle", 33))
        self.assertEqual(json.loads(calls[0][1]["input"]),
                         {"route_target": "oracle", "epoch": 33})

    def test_verifier_failure_cannot_grant_claim(self):
        path = str(Path(tempfile.gettempdir()) / "fence-verifier")
        checker = configured_fence_check({
            "PADIEM_MESH_FENCE_COMMAND": path,
        }, runner=lambda *_a, **_kw: SimpleNamespace(returncode=1))
        self.assertFalse(checker("oracle", 33))
        with self.assertRaises(ContractError):
            configured_fence_check({"PADIEM_MESH_FENCE_COMMAND": "relative"})

    def test_missing_epoch_proof_fails_closed_when_both_opt_ins_are_enabled(self):
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder) / "decision.json"
            state.write_text(json.dumps({
                "schema": "padiem_mesh_failover/v1",
                "active_target": "oracle", "route_target": "oracle",
                "local_target": "oracle", "local_can_execute": True,
                "epoch": 34, "ts": time.time(),
            }), encoding="utf-8")
            gate = configured_claim_gate({
                "PADIEM_MESH_FAILOVER_WIRING": "1",
                "PADIEM_MESH_FAILOVER_ROUTE_DELIVERY": "1",
                "MESH_FAILOVER_STATE_PATH": str(state),
                "MESH_FAILOVER_LOCAL_TARGET": "oracle",
            })
            self.assertFalse(gate())

    def test_malformed_route_opt_in_never_bypasses_claim_proof(self):
        with self.assertRaises(ContractError):
            configured_claim_gate({
                "PADIEM_MESH_FAILOVER_WIRING": "1",
                "PADIEM_MESH_FAILOVER_ROUTE_DELIVERY": "yes",
                "MESH_FAILOVER_STATE_PATH": "synthetic",
                "MESH_FAILOVER_LOCAL_TARGET": "oracle",
            })


if __name__ == "__main__":
    unittest.main()
