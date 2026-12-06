"""#9422: the primary's claim lease and the standby's matching fence proof.

Every clock, file and decision here is a deterministic stand-in. No service,
queue, tunnel or real PC is touched.
"""
from __future__ import annotations

import io
import json
import tempfile
import time
import unittest
from pathlib import Path

from kagent.contracts import ContractError
from kagent.local_agent_mesh_failover_wiring import configured_claim_gate
from kagent.local_agent_mesh_ordered_handoff import configured_fence_check
from kagent.local_agent_mesh_primary_lease import (
    FENCE_MARGIN_SECONDS,
    GRANT_DELIVERY_SECONDS,
    LEASE_SECONDS,
    apply_grant,
    issue_grant,
    lease_expiry_fence,
    ledger_path_for,
    main as lease_main,
    primary_lease_gate,
    primary_may_hold,
)

PROOF_SECONDS = LEASE_SECONDS + GRANT_DELIVERY_SECONDS + FENCE_MARGIN_SECONDS


def decision(**overrides):
    record = {
        "schema": "padiem_mesh_failover/v1", "active_target": "com2",
        "route_target": "com2", "epoch": 41, "handoff_pending": False,
        "local_target": "oracle", "local_can_execute": False,
    }
    record.update(overrides)
    return record


class _Files(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.state = str(Path(self.temp.name) / "decision.json")
        self.lease = str(Path(self.temp.name) / "lease.json")

    def write_decision(self, **overrides):
        Path(self.state).write_text(json.dumps(decision(**overrides)), encoding="utf-8")

    def ledger(self):
        return json.loads(Path(ledger_path_for(self.state)).read_text(encoding="utf-8"))


class GrantIssueTests(_Files):
    def test_primary_active_decision_grants_and_ledgers_the_issue_time(self):
        self.write_decision()
        grant = issue_grant(self.state, clock=lambda: 5000.0)
        self.assertEqual((grant["holder"], grant["epoch"]), ("com2", 41))
        self.assertEqual(grant["lease_seconds"], LEASE_SECONDS)
        ledger = self.ledger()
        self.assertEqual((ledger["last_grant_at"], ledger["last_grant_epoch"]), (5000.0, 41))

    def test_every_other_decision_revokes_and_leaves_the_ledger_alone(self):
        self.write_decision()
        issue_grant(self.state, clock=lambda: 5000.0)
        for overrides in (
            {"handoff_pending": True, "active_target": None},
            {"active_target": "oracle", "route_target": "oracle"},
            {"route_target": "oracle"},
            {"schema": "other"},
            {"epoch": 0},
            {"epoch": True},
        ):
            self.write_decision(**overrides)
            grant = issue_grant(self.state, clock=lambda: 9999.0)
            self.assertIsNone(grant["holder"], overrides)
        self.assertEqual(self.ledger()["last_grant_at"], 5000.0)

    def test_missing_or_corrupt_decision_revokes(self):
        self.assertIsNone(issue_grant(self.state)["holder"])
        Path(self.state).write_text("{broken", encoding="utf-8")
        self.assertIsNone(issue_grant(self.state)["holder"])
        self.assertFalse(Path(ledger_path_for(self.state)).exists())

    def test_lease_duration_is_bounded_by_the_staleness_window(self):
        self.write_decision()
        for bad in (0, -1, 181, True, "90"):
            with self.assertRaises(ContractError):
                issue_grant(self.state, lease_seconds=bad)

    def test_a_stale_decision_does_not_revoke_a_working_primary(self):
        self.write_decision(ts=1.0)
        self.assertTrue(primary_may_hold(json.loads(Path(self.state).read_text("utf-8"))))
        self.assertEqual(issue_grant(self.state)["holder"], "com2")


class GrantApplyTests(_Files):
    def grant(self, **overrides):
        record = {"schema": "padiem_mesh_primary_lease/v1", "holder": "com2",
                  "epoch": 41, "lease_seconds": 90}
        record.update(overrides)
        return record

    def test_apply_stamps_the_primary_clock_not_the_standby_clock(self):
        record = apply_grant(self.lease, self.grant(issued_at=1.0), clock=lambda: 777.0)
        self.assertEqual(record["applied_at"], 777.0)
        self.assertNotIn("issued_at", json.loads(Path(self.lease).read_text("utf-8")))

    def test_epoch_never_goes_backwards(self):
        apply_grant(self.lease, self.grant(epoch=42), clock=lambda: 1.0)
        with self.assertRaises(ContractError):
            apply_grant(self.lease, self.grant(epoch=41), clock=lambda: 2.0)
        self.assertEqual(json.loads(Path(self.lease).read_text("utf-8"))["epoch"], 42)
        apply_grant(self.lease, self.grant(epoch=42, holder=None), clock=lambda: 3.0)

    def test_malformed_grants_are_refused(self):
        for bad in (
            {}, self.grant(schema="x"), self.grant(holder="oracle"),
            self.grant(epoch=-1), self.grant(epoch=True),
            self.grant(lease_seconds=0), self.grant(lease_seconds=181),
            self.grant(lease_seconds=True), "not a mapping",
        ):
            with self.assertRaises(ContractError, msg=str(bad)):
                apply_grant(self.lease, bad)
        self.assertFalse(Path(self.lease).exists())


class PrimaryGateTests(_Files):
    def gate(self, now):
        return primary_lease_gate({"MESH_PRIMARY_LEASE_PATH": self.lease},
                                  clock=lambda: now[0])

    def apply(self, at, **overrides):
        record = {"schema": "padiem_mesh_primary_lease/v1", "holder": "com2",
                  "epoch": 41, "lease_seconds": 90}
        record.update(overrides)
        apply_grant(self.lease, record, clock=lambda: at)

    def test_path_is_required(self):
        with self.assertRaises(ContractError):
            primary_lease_gate({})

    def test_closed_without_a_lease_and_on_a_corrupt_one(self):
        now = [100.0]
        gate = self.gate(now)
        self.assertFalse(gate())
        Path(self.lease).write_text("{broken", encoding="utf-8")
        self.assertFalse(gate())

    def test_opens_while_fresh_and_closes_when_the_lease_runs_out(self):
        now = [100.0]
        gate = self.gate(now)
        self.apply(100.0)
        self.assertTrue(gate())
        now[0] = 100.0 + LEASE_SECONDS
        self.assertTrue(gate())
        now[0] = 100.0 + LEASE_SECONDS + 0.5
        self.assertFalse(gate())

    def test_a_lease_stamped_in_the_future_never_opens(self):
        now = [100.0]
        self.apply(200.0)
        self.assertFalse(self.gate(now)())

    def test_a_revoke_closes_at_once_and_a_regrant_needs_the_next_epoch(self):
        now = [100.0]
        gate = self.gate(now)
        self.apply(100.0, epoch=41)
        self.assertTrue(gate())
        now[0] = 101.0
        self.apply(101.0, epoch=42, holder=None)
        self.assertFalse(gate())
        now[0] = 102.0
        self.apply(102.0, epoch=43)
        self.assertTrue(gate())

    def test_an_older_epoch_replayed_onto_the_file_cannot_reopen(self):
        now = [100.0]
        gate = self.gate(now)
        self.apply(100.0, epoch=43)
        self.assertTrue(gate())
        Path(self.lease).write_text(json.dumps({
            "schema": "padiem_mesh_primary_lease/v1", "holder": "com2",
            "epoch": 41, "lease_seconds": 90, "applied_at": 100.0,
        }), encoding="utf-8")
        self.assertFalse(gate())

    def test_a_tampered_lease_duration_cannot_hold_the_gate_open(self):
        now = [100.0]
        Path(self.lease).write_text(json.dumps({
            "schema": "padiem_mesh_primary_lease/v1", "holder": "com2",
            "epoch": 41, "lease_seconds": 10 ** 9, "applied_at": 100.0,
        }), encoding="utf-8")
        self.assertFalse(self.gate(now)())


class FenceProofTests(_Files):
    def verify(self, now):
        return lease_expiry_fence(self.state, clock=lambda: now[0])

    def ledger_at(self, issued, lease_seconds=LEASE_SECONDS):
        Path(ledger_path_for(self.state)).write_text(json.dumps({
            "schema": "padiem_mesh_primary_grants/v1", "last_grant_at": issued,
            "last_grant_epoch": 41, "lease_seconds": lease_seconds,
        }), encoding="utf-8")

    def test_no_ledger_proves_nothing(self):
        self.write_decision(active_target=None, handoff_pending=True, route_target="oracle")
        self.assertFalse(self.verify([10_000.0])("oracle", 41))

    def test_proof_waits_for_lease_delivery_and_margin(self):
        self.write_decision(active_target=None, handoff_pending=True, route_target="oracle")
        self.ledger_at(1000.0)
        now = [1000.0 + PROOF_SECONDS - 0.5]
        verify = self.verify(now)
        self.assertFalse(verify("oracle", 41))
        now[0] = 1000.0 + PROOF_SECONDS
        self.assertTrue(verify("oracle", 41))

    def test_proof_is_refused_while_the_decision_still_grants_the_primary(self):
        self.write_decision()
        self.ledger_at(1000.0)
        self.assertFalse(self.verify([10_000.0])("oracle", 41))

    def test_failback_is_proven_only_by_a_fresh_decision_that_closes_the_standby(self):
        stamp = 10_000.0
        staged = {"active_target": None, "handoff_pending": True,
                  "route_target": "com2", "ts": stamp}
        self.write_decision(**staged)
        self.assertTrue(self.verify([stamp + 30])("com2", 41))
        for overrides in (
            {"active_target": "oracle", "route_target": "oracle", "handoff_pending": False},
            {"active_target": "oracle"},
            {"handoff_pending": False},
            {"route_target": "oracle"},
            {"schema": "other"},
            {"ts": stamp - 5000},
            {"ts": stamp + 500},
        ):
            self.write_decision(**{**staged, **overrides})
            self.assertFalse(self.verify([stamp + 30])("com2", 41), overrides)
        self.write_decision(**staged)
        self.assertFalse(self.verify([stamp + 30])("com2", 0))
        self.assertFalse(self.verify([stamp + 30])("elsewhere", 41))

    def test_backwards_clock_and_tampered_ledger_fail_closed(self):
        self.write_decision(active_target=None, handoff_pending=True, route_target="oracle")
        self.ledger_at(5000.0)
        self.assertFalse(self.verify([1000.0])("oracle", 41))
        self.ledger_at(1000.0, lease_seconds=1)
        Path(ledger_path_for(self.state)).write_text("[]", encoding="utf-8")
        self.assertFalse(self.verify([10_000.0])("oracle", 41))
        self.ledger_at(1000.0, lease_seconds=10 ** 9)
        self.assertFalse(self.verify([10 ** 12])("oracle", 41))
        self.assertFalse(self.verify([10_000.0])("oracle", 0))


class WiringTests(_Files):
    def test_defaults_are_unchanged(self):
        self.assertIsNone(configured_claim_gate({}))
        self.assertIsNone(configured_claim_gate({"PADIEM_MESH_PRIMARY_LEASE": "0"}))
        env = {"PADIEM_MESH_FAILOVER_WIRING": "1", "MESH_FAILOVER_STATE_PATH": self.state,
               "MESH_FAILOVER_LOCAL_TARGET": "com2"}
        with self.assertRaises(ContractError):
            configured_claim_gate(env)

    def test_a_host_is_the_standby_or_the_primary_never_both(self):
        with self.assertRaises(ContractError):
            configured_claim_gate({
                "PADIEM_MESH_PRIMARY_LEASE": "1", "PADIEM_MESH_FAILOVER_WIRING": "1",
                "MESH_PRIMARY_LEASE_PATH": self.lease,
            })
        with self.assertRaises(ContractError):
            configured_claim_gate({"PADIEM_MESH_PRIMARY_LEASE": "yes"})
        with self.assertRaises(ContractError):
            configured_claim_gate({"PADIEM_MESH_PRIMARY_LEASE": "1"})

    def test_primary_flag_returns_the_lease_gate(self):
        gate = configured_claim_gate(
            {"PADIEM_MESH_PRIMARY_LEASE": "1", "MESH_PRIMARY_LEASE_PATH": self.lease})
        self.assertFalse(gate())
        apply_grant(self.lease, {"schema": "padiem_mesh_primary_lease/v1",
                                 "holder": "com2", "epoch": 1, "lease_seconds": 90})
        self.assertTrue(gate())

    def test_fence_mode_validation_and_default(self):
        closed = configured_fence_check({})
        self.assertFalse(closed("oracle", 41))
        with self.assertRaises(ContractError):
            configured_fence_check({"PADIEM_MESH_FENCE_MODE": "other"})
        with self.assertRaises(ContractError):
            configured_fence_check({"PADIEM_MESH_FENCE_MODE": "primary_lease"})

    def test_lease_fence_alone_and_together_with_an_approved_command(self):
        self.write_decision(active_target=None, handoff_pending=True, route_target="oracle")
        Path(ledger_path_for(self.state)).write_text(json.dumps({
            "schema": "padiem_mesh_primary_grants/v1", "last_grant_at": 1.0,
            "last_grant_epoch": 41, "lease_seconds": LEASE_SECONDS,
        }), encoding="utf-8")
        env = {"PADIEM_MESH_FENCE_MODE": "primary_lease",
               "MESH_FAILOVER_STATE_PATH": self.state}
        alone = configured_fence_check(env)
        self.assertTrue(alone("oracle", 41))
        self.assertFalse(alone("com2", 41))
        self.write_decision(active_target=None, handoff_pending=True,
                            route_target="com2", ts=time.time())
        self.assertTrue(alone("com2", 41))
        self.write_decision(active_target=None, handoff_pending=True, route_target="oracle")

        class Result:
            def __init__(self, code):
                self.returncode = code

        calls = []

        def runner(argv, **kwargs):
            calls.append((argv, json.loads(kwargs["input"])))
            return Result(self.exit_code)

        both = configured_fence_check(
            {**env, "PADIEM_MESH_FENCE_COMMAND": str(Path(self.temp.name).resolve() / "fence")},
            runner=runner)
        self.exit_code = 1
        self.assertFalse(both("oracle", 41))
        self.exit_code = 0
        self.assertTrue(both("oracle", 41))
        self.assertEqual(calls[-1][1], {"route_target": "oracle", "epoch": 41})
        self.exit_code = 1
        self.write_decision(active_target=None, handoff_pending=True,
                            route_target="com2", ts=time.time())
        self.assertFalse(both("com2", 41))
        self.exit_code = 0
        self.assertTrue(both("com2", 41))


class ExecutorEntryTests(_Files):
    def test_executor_main_hands_the_lease_gate_to_the_existing_factory(self):
        from unittest.mock import patch

        import kagent.local_agent_oracle_mesh_executor as entry

        class StopAtFactory(Exception):
            pass

        captured = {}

        def fake_factory(**kwargs):
            captured.update(kwargs)
            raise StopAtFactory()

        env = {
            "PADIEM_MESH_PRIMARY_LEASE": "1", "MESH_PRIMARY_LEASE_PATH": self.lease,
            "ORACLE_MESH_PASSWORD_FILE": "synthetic",
            "ORACLE_MESH_CHANNEL_SECRET_FILE": "synthetic",
            "ORACLE_MESH_MESHCTRL_JS": "synthetic", "ORACLE_MESH_LOGIN_USER": "synthetic",
            "ORACLE_MESH_CHAT_ORIGIN": "https://chat.example.test",
        }
        with (
            patch.object(entry, "deployment_secret_password_provider",
                         return_value=lambda: "not-a-secret"),
            patch.object(entry, "_read_secret_file", return_value="synthetic-secret"),
            patch.object(entry, "make_oracle_mesh_executor", side_effect=fake_factory),
        ):
            with self.assertRaises(StopAtFactory):
                entry.main(env)
        gate = captured["claim_gate"]
        self.assertFalse(gate())
        apply_grant(self.lease, {"schema": "padiem_mesh_primary_lease/v1", "holder": "com2",
                                 "epoch": 41, "lease_seconds": 90})
        self.assertTrue(gate())

    def test_executor_without_any_switch_gets_no_gate(self):
        from unittest.mock import patch

        import kagent.local_agent_oracle_mesh_executor as entry

        class StopAtFactory(Exception):
            pass

        captured = {}

        def fake_factory(**kwargs):
            captured.update(kwargs)
            raise StopAtFactory()

        env = {"ORACLE_MESH_PASSWORD_FILE": "synthetic",
               "ORACLE_MESH_CHANNEL_SECRET_FILE": "synthetic",
               "ORACLE_MESH_MESHCTRL_JS": "synthetic", "ORACLE_MESH_LOGIN_USER": "synthetic",
               "ORACLE_MESH_CHAT_ORIGIN": "https://chat.example.test"}
        with (
            patch.object(entry, "deployment_secret_password_provider",
                         return_value=lambda: "not-a-secret"),
            patch.object(entry, "_read_secret_file", return_value="synthetic-secret"),
            patch.object(entry, "make_oracle_mesh_executor", side_effect=fake_factory),
        ):
            with self.assertRaises(StopAtFactory):
                entry.main(env)
        self.assertIsNone(captured["claim_gate"])


class CommandLineTests(_Files):
    def run_cli(self, args, env, text=""):
        return lease_main(args, environ=env, stdin=io.StringIO(text))

    def test_grant_apply_status_round_trip(self):
        self.write_decision()
        env = {"MESH_FAILOVER_STATE_PATH": self.state, "MESH_PRIMARY_LEASE_PATH": self.lease}
        import contextlib
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(self.run_cli(["grant"], env), 0)
        grant = json.loads(out.getvalue())
        self.assertEqual(grant["holder"], "com2")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(self.run_cli(["apply"], env, json.dumps(grant)), 0)
            self.assertEqual(self.run_cli(["status"], env), 0)
        status = json.loads(out.getvalue().splitlines()[-1])
        self.assertEqual((status["holder"], status["epoch"], status["valid"]), ("com2", 41, True))

    def test_bad_usage_oversize_and_garbage_are_refused(self):
        env = {"MESH_PRIMARY_LEASE_PATH": self.lease}
        import contextlib
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(self.run_cli([], env), 2)
            self.assertEqual(self.run_cli(["other"], env), 2)
            self.assertEqual(self.run_cli(["apply"], env, "x" * 5000), 2)
            self.assertEqual(self.run_cli(["apply"], env, "not json"), 2)
            self.assertEqual(self.run_cli(["grant"], {}), 2)
        self.assertFalse(Path(self.lease).exists())


if __name__ == "__main__":
    unittest.main()
