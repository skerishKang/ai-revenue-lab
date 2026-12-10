"""#9422 route command: generation order, idempotency and fail-closed exits.

Every provider, presence probe and transport here is a deterministic fake.
No service, DNS, tunnel, queue or real PC is touched.
"""
from __future__ import annotations

import faulthandler
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from kagent.contracts import ContractError
from kagent.local_agent_mesh_failover import MeshFailoverController, MeshFailoverSupervisor
from kagent.local_agent_mesh_failover_wiring import configured_route_delivery
from kagent.local_agent_mesh_route_command import (
    EXIT_APPLIED,
    EXIT_INVALID,
    EXIT_NO_PROVIDER,
    EXIT_REFUSED,
    EXIT_UNVERIFIED,
    LEDGER_PATH,
    PROVIDER,
    PROVIDERS,
    main,
    read_ledger,
)

SECRET = "provider-detail-that-must-not-leak"
TEST_DEADLINE_SECONDS = 120  # tier-limit-keep: 4 시험이 멈추면 끝내는 물리 보호


class _Bounded(unittest.TestCase):
    """Every test here ends: a hang dumps the stack and stops the process."""

    def setUp(self):
        faulthandler.dump_traceback_later(TEST_DEADLINE_SECONDS, exit=True)
        self.addCleanup(faulthandler.cancel_dump_traceback_later)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.ledger = self.root / "route-ledger.json"


class _Provider:
    def __init__(self, *active):
        self.active = set(active)
        self.applied = []
        self.ledger_during_apply = []
        self.ledger_path = None
        self.apply_error = False
        self.apply_ignored = False
        self.observe_error = False

    def active_targets(self):
        if self.observe_error:
            raise OSError(f"provider unreachable {SECRET}")
        return frozenset(self.active)

    def apply(self, target):
        self.applied.append(target)
        if self.ledger_path is not None:
            self.ledger_during_apply.append(read_ledger(str(self.ledger_path)))
        if self.apply_error:
            raise RuntimeError(f"provider refused {SECRET}")
        if not self.apply_ignored:
            self.active = {target}


def _request(target, epoch, generation):
    return {"route_target": target, "epoch": epoch, "route_generation": generation}


class RouteCommandTests(_Bounded):
    def run_command(self, request, provider=None, environ=None):
        env = {LEDGER_PATH: str(self.ledger)} if environ is None else environ
        registry = {}
        if provider is not None:
            env = {**env, PROVIDER: "fake"}
            registry = {"fake": lambda _env: provider}
        text = request if isinstance(request, str) else json.dumps(request)
        out = io.StringIO()
        code = main(env, stdin=io.StringIO(text), stdout=out, providers=registry)
        lines = out.getvalue().splitlines()
        self.assertEqual(len(lines), 1, "the command prints exactly one line")
        return code, json.loads(lines[0]), out.getvalue()

    def stored(self):
        return json.loads(self.ledger.read_text(encoding="utf-8"))

    def test_no_provider_ships(self):
        self.assertEqual(PROVIDERS, {})

    def test_without_provider_nothing_changes_and_exit_is_not_zero(self):
        code, out, _ = self.run_command(_request("oracle", 33, 1))
        self.assertEqual(code, EXIT_NO_PROVIDER)
        self.assertEqual(out["result"], "not_applied")
        self.assertIn("would apply", out["reason"])
        self.assertFalse(self.ledger.exists())

    def test_unapproved_provider_name_is_refused(self):
        out = io.StringIO()
        code = main({LEDGER_PATH: str(self.ledger), PROVIDER: "any-transport"},
                    stdin=io.StringIO(json.dumps(_request("oracle", 33, 1))), stdout=out)
        self.assertEqual(code, EXIT_INVALID)
        self.assertFalse(self.ledger.exists())

    def test_first_intent_is_recorded_as_attempted_before_apply(self):
        provider = _Provider("com2")
        provider.ledger_path = self.ledger
        code, out, _ = self.run_command(_request("oracle", 33, 1), provider)
        self.assertEqual((code, out["result"]), (EXIT_APPLIED, "applied"))
        self.assertEqual(provider.applied, ["oracle"])
        during = provider.ledger_during_apply[0]
        self.assertEqual((during.route_generation, during.applied), (1, False))
        self.assertEqual(self.stored()["state"], "applied")

    def test_same_epoch_round_trip_is_applied_in_generation_order(self):
        provider = _Provider("com2")
        for request in (_request("oracle", 33, 1), _request("com2", 33, 2),
                        _request("oracle", 33, 3)):
            code, _, _ = self.run_command(request, provider)
            self.assertEqual(code, EXIT_APPLIED, request)
        self.assertEqual(provider.applied, ["oracle", "com2", "oracle"])

    def test_late_or_replayed_intent_is_refused(self):
        provider = _Provider("com2")
        for generation, target in ((1, "oracle"), (2, "com2"), (3, "oracle")):
            self.run_command(_request(target, 33, generation), provider)
        for late in (_request("oracle", 33, 1), _request("com2", 33, 2)):
            code, out, _ = self.run_command(late, provider)
            self.assertEqual((code, out["result"]), (EXIT_REFUSED, "refused"), late)
        self.assertEqual(len(provider.applied), 3)
        self.assertEqual(self.stored()["route_generation"], 3)

    def test_one_generation_cannot_name_two_routes(self):
        provider = _Provider("com2")
        self.run_command(_request("oracle", 33, 1), provider)
        for other in (_request("com2", 33, 1), _request("oracle", 34, 1)):
            code, _, _ = self.run_command(other, provider)
            self.assertEqual(code, EXIT_REFUSED, other)
        self.assertEqual(provider.applied, ["oracle"])

    def test_epoch_never_goes_back(self):
        provider = _Provider("com2")
        self.run_command(_request("oracle", 34, 5), provider)
        code, out, _ = self.run_command(_request("com2", 33, 6), provider)
        self.assertEqual(code, EXIT_REFUSED)
        self.assertIn("epoch", out["reason"])

    def test_same_request_is_reverified_without_a_second_apply(self):
        provider = _Provider("com2")
        self.run_command(_request("oracle", 33, 1), provider)
        code, out, _ = self.run_command(_request("oracle", 33, 1), provider)
        self.assertEqual(code, EXIT_APPLIED)
        self.assertIn("already active", out["reason"])
        self.assertEqual(provider.applied, ["oracle"])

    def test_same_request_is_applied_again_when_the_route_drifted(self):
        provider = _Provider("com2")
        self.run_command(_request("oracle", 33, 1), provider)
        provider.active = {"com2"}
        code, _, _ = self.run_command(_request("oracle", 33, 1), provider)
        self.assertEqual(code, EXIT_APPLIED)
        self.assertEqual(provider.applied, ["oracle", "oracle"])

    def test_failed_apply_still_blocks_older_generations(self):
        provider = _Provider("com2")
        provider.apply_error = True
        code, _, _ = self.run_command(_request("oracle", 33, 2), provider)
        self.assertEqual(code, EXIT_UNVERIFIED)
        self.assertEqual((self.stored()["route_generation"], self.stored()["state"]),
                         (2, "attempted"))
        provider.apply_error = False
        code, _, _ = self.run_command(_request("com2", 33, 1), provider)
        self.assertEqual(code, EXIT_REFUSED)
        code, _, _ = self.run_command(_request("oracle", 33, 2), provider)
        self.assertEqual(code, EXIT_APPLIED)
        self.assertEqual(self.stored()["state"], "applied")

    def test_two_active_routes_are_never_touched(self):
        provider = _Provider("com2", "oracle")
        code, out, _ = self.run_command(_request("oracle", 33, 1), provider)
        self.assertEqual((code, out["result"]), (EXIT_UNVERIFIED, "refused"))
        self.assertEqual(provider.applied, [])
        self.assertFalse(self.ledger.exists())

    def test_unverified_application_is_not_success(self):
        provider = _Provider("com2")
        provider.apply_ignored = True
        code, _, _ = self.run_command(_request("oracle", 33, 1), provider)
        self.assertEqual(code, EXIT_UNVERIFIED)
        self.assertEqual(self.stored()["state"], "attempted")

    def test_provider_errors_never_reach_the_output(self):
        provider = _Provider("com2")
        provider.observe_error = True
        code, _, text = self.run_command(_request("oracle", 33, 1), provider)
        self.assertEqual(code, EXIT_UNVERIFIED)
        self.assertNotIn(SECRET, text)
        provider.observe_error = False
        provider.apply_error = True
        code, _, text = self.run_command(_request("oracle", 33, 1), provider)
        self.assertEqual(code, EXIT_UNVERIFIED)
        self.assertNotIn(SECRET, text)

    def test_malformed_requests_are_refused_before_any_effect(self):
        provider = _Provider("com2")
        for bad in (
            {"route_target": "oracle", "epoch": 33},
            _request("oracle", True, 1),
            _request("oracle", 0, 1),
            _request("oracle", 33, -1),
            _request("oracle", 33, True),
            _request("oracle", 33, "1"),
            _request("primary", 33, 1),
            {**_request("oracle", 33, 1), "extra": 1},
            "not json",
        ):
            code, out, _ = self.run_command(bad, provider)
            self.assertEqual((code, out["result"]), (EXIT_INVALID, "invalid"), bad)
        self.assertEqual(provider.applied, [])
        self.assertFalse(self.ledger.exists())

    def test_ledger_path_must_be_absolute(self):
        for env in ({}, {LEDGER_PATH: "route-ledger.json"}):
            code, _, _ = self.run_command(_request("oracle", 33, 1), environ=env)
            self.assertEqual(code, EXIT_INVALID)

    def test_damaged_ledger_is_never_overwritten(self):
        provider = _Provider("com2")
        for damaged in ("{not json", json.dumps({"schema": "other", "epoch": 1})):
            self.ledger.write_text(damaged, encoding="utf-8")
            code, _, _ = self.run_command(_request("oracle", 33, 1), provider)
            self.assertEqual(code, EXIT_INVALID)
            self.assertEqual(self.ledger.read_text(encoding="utf-8"), damaged)
        self.assertEqual(provider.applied, [])

    @unittest.skipIf(os.name == "nt", "POSIX file modes")
    def test_ledger_is_private(self):
        self.run_command(_request("oracle", 33, 1), _Provider("com2"))
        self.assertEqual(self.ledger.stat().st_mode & 0o777, 0o600)

    def test_command_line_without_provider_exits_three(self):
        env = {**os.environ, LEDGER_PATH: str(self.ledger),
               "PYTHONPATH": os.pathsep.join(p for p in sys.path if p)}
        env.pop(PROVIDER, None)
        result = subprocess.run(
            [sys.executable, "-m", "kagent.local_agent_mesh_route_command"],
            input=json.dumps(_request("oracle", 33, 1)), text=True,
            capture_output=True, env=env, timeout=TEST_DEADLINE_SECONDS,
        )
        self.assertEqual(result.returncode, EXIT_NO_PROVIDER, result.stderr)
        self.assertEqual(json.loads(result.stdout)["result"], "not_applied")
        self.assertFalse(self.ledger.exists())


class _Presence:
    def __init__(self):
        self.ids = set()

    def connected_device_ids(self):
        return frozenset(self.ids)

    def is_connected(self, target):
        return target in self.ids


class _Route:
    agent_url = "synthetic"

    def __init__(self, target):
        self.target = target

    def identity(self):
        return self.target

    def tunnel_arguments(self):
        return ()


class _SupervisorFixture(_Bounded):
    def setUp(self):
        super().setUp()
        self.state = self.root / "state.json"
        self.heartbeat_file = self.root / "beat.json"
        self.presence = _Presence()
        self.calls = []

    def heartbeat(self, *, alive, device):
        self.heartbeat_file.write_text(json.dumps({
            "target": "com2", "executor_alive": alive,
            "device_connected": device, "ts": time.time(),
        }), encoding="utf-8")

    def saved(self):
        return json.loads(self.state.read_text(encoding="utf-8"))

    def supervisor(self, *, ordered=True, controller=None, deliver=None):
        def record(state):
            self.calls.append((state["route_target"], state["epoch"],
                               state.get("route_generation")))
        return MeshFailoverSupervisor(
            controller=controller or MeshFailoverController(
                fault_confirmations=1, restore_confirmations=1, initial_epoch=33),
            heartbeat_path=str(self.heartbeat_file), presence=self.presence,
            device_id="requested-device", state_path=str(self.state),
            local_target="oracle",
            routes={"com2": _Route("com2"), "oracle": _Route("oracle")},
            ordered_handoff=ordered,
            fence_check=(lambda _t, _e: True) if ordered else None,
            route_delivery=(deliver or record) if ordered else None,
        )

    def restarted(self):
        saved = self.saved()
        return self.supervisor(controller=MeshFailoverController(
            fault_confirmations=1, restore_confirmations=1,
            initial_target=saved["route_target"], initial_route=saved["route_target"],
            initial_claim=saved["active_target"], initial_epoch=saved["epoch"],
            pending_handoff=saved["handoff_pending"],
        ))


class SupervisorGenerationTests(_SupervisorFixture):
    def test_round_trip_within_one_epoch_carries_growing_generations(self):
        supervisor = self.supervisor()
        for alive in (False, True, False):
            self.heartbeat(alive=alive, device=False)
            supervisor.run_once()
        self.assertEqual(self.calls, [("oracle", 33, 1), ("com2", 33, 2), ("oracle", 33, 3)])

    def test_ack_and_commit_passes_keep_the_generation(self):
        supervisor = self.supervisor()
        self.heartbeat(alive=False, device=False)
        supervisor.run_once()
        supervisor.run_once()
        self.assertEqual(self.saved()["route_generation"], 1)
        self.presence.ids.add("requested-device")
        committed = supervisor.run_once()
        self.assertEqual((committed.epoch, committed.active_target), (34, "oracle"))
        self.assertEqual(self.saved()["route_generation"], 1)
        self.assertEqual(len(self.calls), 1)

    def test_generation_survives_a_timer_restart(self):
        self.heartbeat(alive=False, device=False)
        self.supervisor().run_once()
        self.heartbeat(alive=True, device=False)
        self.restarted().run_once()
        self.assertEqual(self.calls, [("oracle", 33, 1), ("com2", 33, 2)])

    def test_default_off_decision_file_is_unchanged(self):
        self.heartbeat(alive=False, device=False)
        self.supervisor(ordered=False).run_once()
        self.assertNotIn("route_generation", self.saved())


class RouteDeliveryPayloadTests(_Bounded):
    def deliver(self, calls):
        def runner(argv, **kwargs):
            calls.append(json.loads(kwargs["input"]))
            return SimpleNamespace(returncode=0)
        return configured_route_delivery({
            "PADIEM_MESH_FAILOVER_ROUTE_DELIVERY": "1",
            "PADIEM_MESH_ROUTE_COMMAND": str(self.root / "route-command"),
        }, runner=runner)

    def state(self, **extra):
        return {"schema": "padiem_mesh_failover/v1", "route_target": "oracle",
                "epoch": 33, "connection_route": {"target": "oracle"}, **extra}

    def test_generation_is_forwarded_when_present(self):
        calls = []
        self.deliver(calls)(self.state(route_generation=4))
        self.assertEqual(calls, [_request("oracle", 33, 4)])

    def test_bad_generation_never_reaches_the_command(self):
        calls = []
        deliver = self.deliver(calls)
        for bad in (True, -1, "1", None):
            with self.assertRaises(ContractError):
                deliver(self.state(route_generation=bad))
        self.assertEqual(calls, [])


class SupervisorWithRouteCommandTests(_SupervisorFixture):
    """The supervisor's delivery and the route command, wired as on the standby."""

    def delivery(self, provider):
        environ = {LEDGER_PATH: str(self.ledger)}
        registry = {}
        if provider is not None:
            environ[PROVIDER] = "fake"
            registry = {"fake": lambda _env: provider}

        def runner(argv, **kwargs):
            code = main(environ, stdin=io.StringIO(kwargs["input"]),
                        stdout=io.StringIO(), providers=registry)
            return SimpleNamespace(returncode=code)
        return configured_route_delivery({
            "PADIEM_MESH_FAILOVER_ROUTE_DELIVERY": "1",
            "PADIEM_MESH_ROUTE_COMMAND": str(self.root / "route-command"),
        }, runner=runner)

    def test_round_trip_is_applied_and_a_replay_is_refused(self):
        provider = _Provider("com2")
        supervisor = self.supervisor(deliver=self.delivery(provider))
        for alive in (False, True, False):
            self.heartbeat(alive=alive, device=False)
            supervisor.run_once()
            self.assertTrue(self.saved()["handoff_route_acked"])
        self.assertEqual(provider.applied, ["oracle", "com2", "oracle"])
        replay = main({LEDGER_PATH: str(self.ledger), PROVIDER: "fake"},
                      stdin=io.StringIO(json.dumps(_request("oracle", 33, 1))),
                      stdout=io.StringIO(), providers={"fake": lambda _env: provider})
        self.assertEqual(replay, EXIT_REFUSED)

    def test_without_provider_the_route_is_never_acknowledged(self):
        supervisor = self.supervisor(deliver=self.delivery(None))
        self.heartbeat(alive=False, device=False)
        with self.assertRaises(ContractError):
            supervisor.run_once()
        saved = self.saved()
        self.assertEqual((saved["epoch"], saved["active_target"]), (33, None))
        self.assertFalse(saved["handoff_route_acked"])
        self.assertFalse(self.ledger.exists())


if __name__ == "__main__":
    unittest.main()
