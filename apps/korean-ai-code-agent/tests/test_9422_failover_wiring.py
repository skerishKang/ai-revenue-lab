"""#9422: opt-in failover wiring reuses the existing supervisor state.

These tests never contact a real queue, forward owner, or remote server.
"""
from __future__ import annotations

import json
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from kagent.contracts import ContractError
from kagent.local_agent_mesh_failover import (
    MeshFailoverDecision, MeshFailoverSupervisor,
)
from kagent.local_agent_mesh_failover_wiring import (
    configured_claim_gate, configured_route_delivery,
)


def _decision(**overrides):
    result = {
        "schema": "padiem_mesh_failover/v1",
        "active_target": "oracle",
        "route_target": "oracle",
        "local_target": "oracle",
        "local_can_execute": True,
        "epoch": 33,
        "ts": 1000.0,
        "connection_route": {"target": "oracle"},
    }
    result.update(overrides)
    return result


class ClaimWiringTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "decision.json"
        self.config = {
            "PADIEM_MESH_FAILOVER_WIRING": "1",
            "MESH_FAILOVER_STATE_PATH": str(self.path),
            "MESH_FAILOVER_LOCAL_TARGET": "oracle",
        }

    def write(self, **kw):
        self.path.write_text(json.dumps(_decision(**kw)), encoding="utf-8")

    def gate(self):
        return configured_claim_gate(self.config, clock=lambda: 1001.0)

    def test_absent_flag_preserves_historical_behavior(self):
        self.assertIsNone(configured_claim_gate({}))
        self.assertIsNone(configured_claim_gate({"PADIEM_MESH_FAILOVER_WIRING": "0"}))

    def test_opt_in_requires_state_and_standby_target(self):
        with self.assertRaises(ContractError):
            configured_claim_gate({"PADIEM_MESH_FAILOVER_WIRING": "1"})
        with self.assertRaises(ContractError):
            configured_claim_gate({**self.config, "MESH_FAILOVER_LOCAL_TARGET": "com2"})
        with self.assertRaises(ContractError):
            configured_claim_gate({"PADIEM_MESH_FAILOVER_WIRING": "yes"})

    def test_refuses_missing_invalid_and_stale_decisions(self):
        gate = self.gate()
        self.assertFalse(gate())
        self.path.write_text("{broken", encoding="utf-8")
        self.assertFalse(gate())
        self.write(ts=500.0)
        self.assertFalse(gate())
        self.write(ts=1100.0)
        self.assertFalse(gate())
        self.write(ts=1000.0, schema="wrong")
        self.assertFalse(gate())

    def test_claim_requires_both_targets_and_connection(self):
        gate = self.gate()
        self.write(active_target="com2")
        self.assertFalse(gate())
        self.write(route_target="com2")
        self.assertFalse(gate())
        self.write(local_target="com2")
        self.assertFalse(gate())
        self.write(local_can_execute=False)
        self.assertFalse(gate())
        self.write(local_can_execute=None)
        self.assertFalse(gate())
        self.write()
        self.assertTrue(gate())

    def test_epoch_must_not_regress_or_be_missing(self):
        gate = self.gate()
        self.write(epoch=34)
        self.assertTrue(gate())
        self.write(epoch=33)
        self.assertFalse(gate())
        self.write(epoch=True)
        self.assertFalse(gate())
        self.write(epoch=34)
        self.assertTrue(gate())

    def test_executor_main_passes_opt_in_gate_into_existing_factory(self):
        import kagent.local_agent_oracle_mesh_executor as entry

        class StopAtFactory(Exception):
            pass

        captured = {}
        def fake_factory(**kwargs):
            captured.update(kwargs)
            raise StopAtFactory()

        env = {
            **self.config,
            "ORACLE_MESH_PASSWORD_FILE": "synthetic",
            "ORACLE_MESH_CHANNEL_SECRET_FILE": "synthetic",
            "ORACLE_MESH_MESHCTRL_JS": "synthetic",
            "ORACLE_MESH_LOGIN_USER": "synthetic",
            "ORACLE_MESH_CHAT_ORIGIN": "https://chat.example.test",
        }
        self.write()
        with (
            patch.object(entry, "deployment_secret_password_provider",
                         return_value=lambda: "not-a-secret"),
            patch.object(entry, "_read_secret_file", return_value="synthetic-secret"),
            patch.object(entry, "make_oracle_mesh_executor", side_effect=fake_factory),
        ):
            with self.assertRaises(StopAtFactory):
                entry.main(env)
        self.assertTrue(callable(captured.get("claim_gate")))
        self.assertFalse(captured["claim_gate"]())
        # The integration uses the wall clock, so a current decision opens it.
        self.write(ts=time.time())
        self.assertTrue(captured["claim_gate"]())


class RouteWiringTests(unittest.TestCase):
    def test_route_delivery_is_off_by_default(self):
        self.assertIsNone(configured_route_delivery({}))
        self.assertIsNone(configured_route_delivery({"PADIEM_MESH_FAILOVER_ROUTE_DELIVERY": "0"}))

    def test_route_delivery_needs_an_explicit_executable(self):
        with self.assertRaises(ContractError):
            configured_route_delivery({"PADIEM_MESH_FAILOVER_ROUTE_DELIVERY": "1"})
        with self.assertRaises(ContractError):
            configured_route_delivery({
                "PADIEM_MESH_FAILOVER_ROUTE_DELIVERY": "1",
                "PADIEM_MESH_ROUTE_COMMAND": "relative-command",
            })

    def test_only_target_and_epoch_reach_the_forward_owner(self):
        calls = []
        def runner(args, **kw):
            calls.append((args, kw))
            return SimpleNamespace(returncode=0)
        command = str(Path(tempfile.gettempdir()) / "approved-forward-delivery")
        deliver = configured_route_delivery({
            "PADIEM_MESH_FAILOVER_ROUTE_DELIVERY": "1",
            "PADIEM_MESH_ROUTE_COMMAND": command,
        }, runner=runner)
        self.assertIsNotNone(deliver)
        result = _decision(connection_route={
            "target": "oracle",
            "identity": "private",
            "tunnel_arguments": ["-i", "sensitive-path"],
        })
        deliver(result)
        self.assertEqual(calls[0][0], [command])
        self.assertEqual(json.loads(calls[0][1]["input"]),
                         {"route_target": "oracle", "epoch": 33})
        self.assertNotIn("sensitive-path", calls[0][1]["input"])

    def test_missing_route_and_failed_transport_refuse(self):
        command = str(Path(tempfile.gettempdir()) / "approved-forward-delivery")
        deliver = configured_route_delivery({
            "PADIEM_MESH_FAILOVER_ROUTE_DELIVERY": "1",
            "PADIEM_MESH_ROUTE_COMMAND": command,
        }, runner=lambda *a, **kw: subprocess.CompletedProcess(a, 1))
        with self.assertRaises(ContractError):
            deliver(_decision(connection_route=None))
        with self.assertRaises(ContractError):
            deliver(_decision())

    def test_existing_supervisor_delivers_persisted_route_each_round(self):
        class Controller:
            fault_streak = 0
            restore_streak = 0
            def heartbeat_is_stale(self, age):
                return False
            def evaluate(self, **kw):
                return MeshFailoverDecision(
                    active_target="oracle", route_target="oracle", epoch=34,
                    changed=False, events=(), reason="already active",
                )

        class Presence:
            def is_connected(self, _device):
                return True

        class Route:
            target = "oracle"
            agent_url = "wss://example.test/agent.ashx"
            def identity(self):
                return "route-id"
            def tunnel_arguments(self):
                return ["-N"]

        observed = []
        with tempfile.TemporaryDirectory() as tmp:
            state = str(Path(tmp) / "state.json")
            hb = str(Path(tmp) / "heartbeat.json")
            Path(hb).write_text(json.dumps({
                "target": "com2", "executor_alive": False,
                "device_connected": False, "ts": time.time(),
            }), encoding="utf-8")
            supervisor = MeshFailoverSupervisor(
                controller=Controller(), heartbeat_path=hb,
                presence=Presence(), device_id="synthetic",
                state_path=state, local_target="oracle",
                routes={"oracle": Route()},
                route_delivery=lambda item: observed.append(item.copy()),
            )
            supervisor.run_once()
            supervisor.run_once()
            self.assertEqual(len(observed), 2)
            self.assertEqual(observed[0]["epoch"], 34)
            self.assertEqual(observed[0]["route_target"], "oracle")
            self.assertEqual(observed[0]["connection_route"]["target"], "oracle")


    def test_failed_route_delivery_does_not_hide_a_transition_event(self):
        class Controller:
            fault_streak = 1
            restore_streak = 0
            def heartbeat_is_stale(self, age):
                return False
            def evaluate(self, **kw):
                return MeshFailoverDecision(
                    active_target=None, route_target="oracle", epoch=35,
                    changed=True, events=("ORACLE_ACTIVE",), reason="fault",
                )

        class Presence:
            def is_connected(self, _device):
                return False

        class Route:
            target = "oracle"
            agent_url = "wss://example.test/agent.ashx"
            def identity(self):
                return "route-id"
            def tunnel_arguments(self):
                return ["-N"]

        notices = []
        with tempfile.TemporaryDirectory() as tmp:
            hb = str(Path(tmp) / "heartbeat.json")
            state = str(Path(tmp) / "state.json")
            Path(hb).write_text(json.dumps({
                "target": "com2", "executor_alive": False,
                "device_connected": False, "ts": time.time(),
            }), encoding="utf-8")

            def refused(_state):
                raise ContractError("transport unavailable")

            supervisor = MeshFailoverSupervisor(
                controller=Controller(), heartbeat_path=hb,
                presence=Presence(), device_id="synthetic",
                state_path=state, local_target="oracle",
                routes={"oracle": Route()},
                notifier=lambda event, message: notices.append(event),
                route_delivery=refused,
            )
            with self.assertRaises(ContractError):
                supervisor.run_once()
            self.assertEqual(notices, ["ORACLE_ACTIVE"])
            self.assertEqual(json.loads(Path(state).read_text())["epoch"], 35)


if __name__ == "__main__":
    unittest.main()
