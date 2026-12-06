"""#9422 isolated failover rehearsal: takeover, old owner stops, failback, no double run.

The real supervisor, controller, claim gates, primary lease, fence proof and the
executor's own ``run_once`` / ``_run_claimed`` run unchanged. Only the clock, the
queue server, the PC, the route command and the MeshCentral presence are
deterministic stand-ins, so no service, tunnel, queue or real PC is touched and
nothing here depends on wall-clock time.
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from collections import Counter
from contextlib import nullcontext
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from kagent import local_agent_queue_failover as queue_failover
from kagent.contracts import ContractError
from kagent.local_agent_mesh_failover import (
    MeshFailoverController,
    MeshFailoverSupervisor,
    read_heartbeat,
)
from kagent.local_agent_mesh_failover_wiring import (
    configured_claim_gate,
    configured_route_delivery,
)
from kagent.local_agent_mesh_primary_lease import (
    apply_grant,
    issue_grant,
    lease_expiry_fence,
    primary_lease_gate,
)
from kagent.local_agent_oracle_mesh_executor import (
    ROUND_IDLE,
    ROUND_SKIPPED,
    ROUND_WORKED,
    OracleMeshDispatch,
    OracleMeshExecutionOutcome,
    OracleMeshExecutor,
)

DEVICE = "requested-device"
START_EPOCH = 41
STEP = 15
MINUTE = 60


class Clock:
    def __init__(self, start: float = 1_800_000_000.0):
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class Route:
    agent_url = "synthetic"

    def __init__(self, target):
        self.target = target

    def identity(self):
        return "synthetic-route"

    def tunnel_arguments(self):
        return ["synthetic"]


class PC:
    """The agent follows the route that was applied, and reconnects a minute later."""

    def __init__(self):
        self.connected_to = "primary"
        self._next = None

    def route_applied(self, target):
        self._next = "primary" if target == "com2" else "standby"

    def settle(self):
        if self._next is not None:
            self.connected_to, self._next = self._next, None


class StandbyPresence:
    def __init__(self, pc):
        self.pc = pc

    def connected_device_ids(self):
        return frozenset({DEVICE}) if self.pc.connected_to == "standby" else frozenset()

    def is_connected(self, target):
        return target in self.connected_device_ids()


class Queue:
    """A claim server: every dispatch goes to exactly one poller, nonce-bound."""

    def __init__(self, clock):
        self.clock = clock
        self.rows = {}
        self.results = {}

    def add(self, name, text="mutating command"):
        self.rows[name] = {"state": "pending", "owner": None, "text": text,
                           "created": self.clock(), "nonce": None}

    def claim(self, who):
        for name, row in self.rows.items():
            if row["state"] == "pending":
                row.update(state="claimed", owner=who, nonce=f"{name}-{who}")
                return OracleMeshDispatch(
                    dispatch_id=name, nonce=row["nonce"], node_ref="node",
                    file_path="path", command_id="cmd", run_id="run", kind="command",
                    command_text=row["text"],
                    created_at=datetime.fromtimestamp(
                        row["created"], timezone.utc).isoformat())
        return None

    def lapse(self, name):
        """The server's own claim lease ran out: the unfinished claim is handed out again."""
        self.rows[name].update(state="pending", owner=None, nonce=None)

    def finish(self, who, dispatch, outcome):
        row = self.rows[dispatch.dispatch_id]
        if row["owner"] != who or row["nonce"] != dispatch.nonce:
            return {"ok": False}
        row["state"] = "done"
        self.results[dispatch.dispatch_id] = (who, outcome.termination, outcome.body)
        return {"ok": True}


class RehearsalExecutor(OracleMeshExecutor):
    """The real run_once and _run_claimed; only the I/O around them is replaced."""

    def __init__(self, name, gate, queue, executed):
        self.name, self._claim_gate = name, gate
        self.queue, self.executed = queue, executed
        self._pending, self.last_round, self.resent = None, None, 0

    def _completed_background(self):
        return None

    def poll_once(self):
        return self.queue.claim(self.name)

    def execute(self, dispatch):
        self.executed.append((self.name, dispatch.dispatch_id))
        return OracleMeshExecutionOutcome(termination="completed", exit_code=0, body=b"done")

    def submit(self, dispatch, outcome):
        return self.queue.finish(self.name, dispatch, outcome)

    def resend_pending_result(self):
        self.resent += 1
        self._pending = None
        return {"ok": True}

    def _ack_background_delivery(self, dispatch, report):
        pass

    def start_lease_renewal(self, dispatch):
        return None

    def _mark_active(self, dispatch):
        pass

    def _clear_active(self, dispatch):
        pass

    def _node_execution_lock(self, dispatch):
        return nullcontext()

    def _trace_command(self, *args, **kwargs):
        pass

    def _with_line_observations(self, report):
        return report


class Rehearsal(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.clock = Clock()
        self.state = str(root / "decision.json")
        self.heartbeat = str(root / "heartbeat.json")
        self.lease = str(root / "primary-lease.json")
        self.pc = PC()
        self.presence = StandbyPresence(self.pc)
        self.primary_alive, self.link_up = True, True
        self.executor_alive = True
        self.route_calls, self.errors, self.elapsed = [], [], 0
        self.monitor_path = str(root / "monitor.json")
        self.monitor = None
        self.monitor_configured = False
        self.owners = []
        self.executed = []
        self.queue = Queue(self.clock)
        self.standby_env = {
            "PADIEM_MESH_FAILOVER_WIRING": "1",
            "PADIEM_MESH_FAILOVER_ROUTE_DELIVERY": "1",
            "MESH_FAILOVER_STATE_PATH": self.state,
            "MESH_FAILOVER_LOCAL_TARGET": "oracle",
        }
        self.primary_gate = primary_lease_gate(
            {"MESH_PRIMARY_LEASE_PATH": self.lease}, clock=self.clock)
        self.standby_gate = configured_claim_gate(self.standby_env, clock=self.clock)
        self.primary_exec = RehearsalExecutor(
            "primary", self.primary_gate, self.queue, self.executed)
        self.standby_exec = RehearsalExecutor(
            "standby", self.standby_gate, self.queue, self.executed)
        self.route_delivery = configured_route_delivery(
            {**self.standby_env,
             "PADIEM_MESH_ROUTE_COMMAND": str(Path(self.temp.name).resolve() / "route")},
            runner=self.route_runner)
        Path(self.state).write_text(json.dumps({
            "schema": "padiem_mesh_failover/v1", "active_target": "com2",
            "route_target": "com2", "epoch": START_EPOCH, "local_target": "oracle",
            "local_can_execute": False, "handoff_pending": False, "ts": self.clock(),
        }), encoding="utf-8")

    # -- stand-ins -------------------------------------------------------
    def route_runner(self, argv, **kwargs):
        payload = json.loads(kwargs["input"])
        self.route_calls.append(payload)
        self.pc.route_applied(payload["route_target"])
        return SimpleNamespace(returncode=0)

    def fence(self, target, epoch):
        if target == "oracle":
            return lease_expiry_fence(self.state, clock=self.clock)(target, epoch)
        # Failback: the approved verifier proves the standby cannot claim any more.
        gate = configured_claim_gate(self.standby_env, clock=self.clock)
        return not gate()

    def saved(self):
        return read_heartbeat(self.state)

    def deliver_heartbeat(self):
        """Primary -> standby: the beat, then the standby's grant as its acknowledgement."""
        beat = {"target": "com2", "executor_alive": self.executor_alive,
                "device_connected": self.pc.connected_to == "primary",
                "ts": self.clock()}
        Path(self.heartbeat).write_text(json.dumps(beat), encoding="utf-8")
        os.utime(self.heartbeat, (self.clock(), self.clock()))
        apply_grant(self.lease, issue_grant(self.state, clock=self.clock), clock=self.clock)

    def write_monitor(self):
        """The independent monitor's own state file; absent means no verdict."""
        if self.monitor is None:
            return
        status, error = self.monitor
        Path(self.monitor_path).write_text(json.dumps({
            "schema": "padiem_com2_monitor/v1", "status": status,
            "last_error": error, "last_check": self.clock()}), encoding="utf-8")

    def supervise(self):
        self.write_monitor()
        previous = self.saved()
        controller = MeshFailoverController(
            initial_target=previous.get("route_target", "com2"),
            initial_route=previous.get("route_target", "com2"),
            initial_claim=previous.get("active_target"),
            pending_handoff=previous.get("handoff_pending") is True,
            fault_streak=int(previous.get("fault_streak", 0) or 0),
            restore_streak=int(previous.get("restore_streak", 0) or 0),
            initial_epoch=max(1, int(previous.get("epoch", 1) or 1)),
        )
        supervisor = MeshFailoverSupervisor(
            controller=controller, heartbeat_path=self.heartbeat,
            presence=self.presence, device_id=DEVICE, state_path=self.state,
            local_target="oracle",
            routes={"com2": Route("com2"), "oracle": Route("oracle")},
            ordered_handoff=True, fence_check=self.fence,
            route_delivery=self.route_delivery, now=self.clock,
            monitor_state_path=(
                self.monitor_path if self.monitor or self.monitor_configured else None))
        try:
            supervisor.run_once()
        except ContractError as exc:
            self.errors.append(str(exc))

    def poll(self):
        with patch.dict(queue_failover.is_prior_claim.__kwdefaults__, {"clock": self.clock}):
            if self.primary_alive:
                with patch.dict(os.environ, {}, clear=False):
                    for key in self.standby_env:
                        os.environ.pop(key, None)
                    self.primary_exec.run_once()
            with patch.dict(os.environ, self.standby_env):
                self.standby_exec.run_once()

    def play(self, seconds, *, executor_alive=True):
        self.executor_alive = executor_alive
        for _ in range(seconds // STEP):
            self.clock.advance(STEP)
            self.elapsed += STEP
            if self.elapsed % MINUTE == 0:
                self.pc.settle()
                if self.primary_alive and self.link_up:
                    self.deliver_heartbeat()
                self.supervise()
            self.poll()
            primary, standby = self.primary_gate(), self.standby_gate()
            self.assertFalse(primary and standby, "both hosts may claim at t=%s" % self.clock())
            self.owners.append(("primary" if primary else "standby" if standby else "none",
                                self.clock()))

    def play_until(self, condition, limit=3600, **kwargs):
        for _ in range(limit // MINUTE):
            self.play(MINUTE, **kwargs)
            if condition():
                return
        self.fail("condition not reached; last decision %r" % self.saved())

    def takeover_committed(self):
        return self.saved().get("active_target") == "oracle"

    def failback_committed(self):
        return self.saved().get("active_target") == "com2" and self.saved()["epoch"] > START_EPOCH + 1

    def reach_takeover(self):
        """Five healthy minutes, then the primary dies and the standby takes over."""
        self.play(5 * MINUTE)
        self.primary_alive = False
        self.play_until(self.takeover_committed)

    def first_owner_time(self, owner, after=0.0):
        return next(t for who, t in self.owners if who == owner and t > after)


class NormalOperationTests(Rehearsal):
    def test_only_the_primary_claims_while_it_is_healthy(self):
        self.play(2 * MINUTE)
        self.queue.add("D0")
        self.play(MINUTE)
        self.assertEqual(self.executed, [("primary", "D0")])
        self.assertEqual(self.saved()["epoch"], START_EPOCH)
        self.assertEqual(self.saved()["active_target"], "com2")
        self.assertTrue(self.primary_gate())
        self.assertFalse(self.standby_gate())
        self.assertEqual(self.standby_exec.last_round, ROUND_SKIPPED)
        self.assertEqual(self.primary_exec.last_round, ROUND_IDLE)


class TakeoverOnAStaleHeartbeatTests(Rehearsal):
    def test_stale_heartbeat_stages_the_route_before_any_epoch_is_committed(self):
        self.play(5 * MINUTE)
        self.primary_alive = False
        self.play_until(lambda: self.saved().get("handoff_pending") is True)
        staged = self.saved()
        self.assertEqual((staged["route_target"], staged["active_target"]), ("oracle", None))
        self.assertEqual(staged["epoch"], START_EPOCH)
        self.assertFalse(self.primary_gate() or self.standby_gate())

    def test_full_takeover_bumps_the_epoch_once_and_points_the_pc_at_the_standby(self):
        self.play(5 * MINUTE)
        last_beat = self.clock()
        self.primary_alive = False
        self.play_until(self.takeover_committed)
        done = self.saved()
        self.assertEqual((done["epoch"], done["route_target"], done["active_target"]),
                         (START_EPOCH + 1, "oracle", "oracle"))
        self.assertEqual(done["handoff_verified_epoch"], START_EPOCH + 1)
        self.assertEqual(done["connection_route"]["target"], "oracle")
        self.assertEqual(self.route_calls,
                         [{"route_target": "oracle", "epoch": START_EPOCH}])
        self.assertEqual(self.pc.connected_to, "standby")
        self.assertTrue(self.standby_gate())
        self.assertFalse(self.primary_gate())
        lease_closed = last_beat + 90
        opened = self.first_owner_time("standby")
        self.assertGreater(opened, lease_closed + 30)

    def test_a_partitioned_primary_keeps_polling_but_its_gate_is_already_shut(self):
        self.play(5 * MINUTE)
        self.link_up = False
        self.play_until(self.takeover_committed)
        self.queue.add("D1")
        self.play(MINUTE)
        self.assertEqual(self.executed, [("standby", "D1")])
        self.assertEqual(self.primary_exec.last_round, ROUND_SKIPPED)
        self.assertEqual(self.queue.results["D1"][0], "standby")


class TakeoverOfALivePrimaryTests(Rehearsal):
    def test_the_lease_is_withdrawn_and_the_standby_waits_for_the_proof(self):
        self.play(5 * MINUTE)
        self.play_until(self.takeover_committed, executor_alive=False)
        first_error = self.errors[0]
        self.assertIn("not confirmed fenced", first_error)
        self.assertEqual(self.saved()["epoch"], START_EPOCH + 1)
        closed = self.first_owner_time("none", after=self.elapsed * 0)
        self.assertFalse(self.primary_gate())
        self.assertTrue(self.standby_gate())
        self.assertLess(closed, self.first_owner_time("standby"))
        self.assertEqual(Counter(self.executed), Counter())

    def test_no_instant_has_both_hosts_open_through_takeover_and_failback(self):
        self.reach_takeover()
        self.primary_alive = True
        self.play_until(self.failback_committed)
        self.play(3 * MINUTE)
        self.assertTrue(self.primary_gate())
        self.assertFalse(self.standby_gate())
        owners = [who for who, _ in self.owners]
        held = [who for who in owners if who != "none"]
        self.assertEqual((held[0], held[-1]), ("primary", "primary"))
        first_standby = owners.index("standby")
        last_primary_before = max(i for i, who in enumerate(owners[:first_standby]) if who == "primary")
        self.assertIn("none", owners[last_primary_before:first_standby])
        back = max(i for i, who in enumerate(owners) if who == "standby")
        self.assertIn("none", owners[back:])


class OldOwnerStopsAcceptingTests(Rehearsal):
    def test_returning_primary_stays_shut_until_failback_commits(self):
        self.reach_takeover()
        self.primary_alive = True
        epoch_after_takeover = self.saved()["epoch"]
        seen_shut = 0
        for _ in range(2):
            self.play(MINUTE)
            if self.saved()["active_target"] == "oracle":
                seen_shut += 1
                self.assertFalse(self.primary_gate())
                self.assertTrue(self.standby_gate())
        self.assertEqual(seen_shut, 2)
        self.assertEqual(self.saved()["epoch"], epoch_after_takeover)

    def test_failback_is_automatic_after_the_restore_window_and_ordered(self):
        self.reach_takeover()
        self.primary_alive = True
        self.route_calls.clear()
        self.play_until(self.failback_committed)
        done = self.saved()
        self.assertEqual((done["epoch"], done["route_target"], done["active_target"]),
                         (START_EPOCH + 2, "com2", "com2"))
        self.assertEqual(self.route_calls, [{"route_target": "com2", "epoch": START_EPOCH + 1}])
        self.assertEqual(self.pc.connected_to, "primary")
        self.play(2 * MINUTE)
        self.assertTrue(self.primary_gate())
        self.assertFalse(self.standby_gate())
        self.queue.add("D3")
        self.play(MINUTE)
        self.assertEqual(self.queue.results["D3"][0], "primary")

    def test_the_standby_gate_closes_the_moment_failback_is_staged(self):
        self.reach_takeover()
        self.primary_alive = True
        self.play_until(lambda: self.saved().get("handoff_pending") is True)
        self.assertEqual(self.saved()["route_target"], "com2")
        self.assertFalse(self.standby_gate())
        self.assertFalse(self.primary_gate())

    def test_a_held_result_still_resends_while_the_gate_is_closed(self):
        self.play(2 * MINUTE)
        self.assertFalse(self.standby_gate())
        self.standby_exec._pending = (SimpleNamespace(dispatch_id="held", background=False), None)
        self.queue.add("D5")
        self.standby_exec.run_once()
        self.assertEqual(self.standby_exec.resent, 1)
        self.assertEqual(self.queue.rows["D5"]["state"], "pending")


class NoDoubleExecutionTests(Rehearsal):
    def test_work_claimed_before_the_epoch_is_never_run_again_by_the_standby(self):
        self.play(2 * MINUTE)
        self.queue.add("D0")
        self.play(MINUTE)
        self.queue.add("INFLIGHT")
        claimed = self.queue.claim("primary")
        self.assertEqual(claimed.dispatch_id, "INFLIGHT")
        self.primary_alive = False
        self.queue.add("WAITING")
        self.play_until(self.takeover_committed)
        self.queue.lapse("INFLIGHT")
        self.queue.add("FRESH")
        self.play(2 * MINUTE)
        executed = Counter(self.executed)
        self.assertEqual(executed[("primary", "D0")], 1)
        self.assertEqual(executed[("standby", "FRESH")], 1)
        self.assertEqual(sum(1 for _, name in self.executed if name == "INFLIGHT"), 0)
        self.assertEqual(sum(1 for _, name in self.executed if name == "WAITING"), 0)
        for name in ("INFLIGHT", "WAITING"):
            who, termination, body = self.queue.results[name]
            self.assertEqual((who, termination), ("standby", "no_reply"))
            self.assertIn("실제로 바뀌었는지", body.decode("utf-8"))
        self.assertTrue(all(count == 1 for count in executed.values()))

    def test_every_dispatch_runs_at_most_once_across_takeover_and_failback(self):
        self.play(2 * MINUTE)
        names = []
        for index in range(3):
            names.append(f"A{index}")
            self.queue.add(names[-1])
            self.play(10)
        self.primary_alive = False
        self.play_until(self.takeover_committed)
        for index in range(3):
            names.append(f"B{index}")
            self.queue.add(names[-1])
            self.play(10)
        self.primary_alive = True
        self.play_until(self.failback_committed)
        self.play(3 * MINUTE)
        for index in range(3):
            names.append(f"C{index}")
            self.queue.add(names[-1])
            self.play(10)
        self.play(MINUTE)
        counts = Counter(name for _, name in self.executed)
        self.assertTrue(counts and all(count == 1 for count in counts.values()), counts)
        self.assertEqual({who for who, name in self.executed if name.startswith("B")}, {"standby"})
        self.assertEqual({who for who, name in self.executed if name.startswith("C")}, {"primary"})
        self.assertEqual(set(self.queue.results), set(names))


class MonitorCorroborationTests(Rehearsal):
    def test_a_confirmed_public_mesh_fault_takes_the_ordered_path_with_a_healthy_heartbeat(self):
        self.play(5 * MINUTE)
        self.monitor = ("fault", "mesh_unreachable")
        self.play_until(self.takeover_committed)
        self.assertEqual(self.route_calls, [{"route_target": "oracle", "epoch": START_EPOCH}])
        self.assertEqual(self.saved()["epoch"], START_EPOCH + 1)
        self.assertEqual(self.saved()["monitor_status"], "mesh_fault")
        self.assertFalse(self.primary_gate())
        self.assertTrue(self.standby_gate())

    def test_a_pending_or_chat_only_verdict_never_starts_a_takeover(self):
        self.play(5 * MINUTE)
        for verdict in (("pending", "mesh_unreachable"), ("fault", "chat_http_503")):
            self.monitor = verdict
            self.play(10 * MINUTE)
        self.assertEqual((self.saved()["epoch"], self.saved()["active_target"]),
                         (START_EPOCH, "com2"))
        self.assertTrue(self.primary_gate())
        self.assertEqual(self.route_calls, [])

    def test_a_configured_but_silent_monitor_holds_failback_not_takeover(self):
        self.monitor_configured = True
        self.reach_takeover()
        self.primary_alive = True
        self.play(10 * MINUTE)
        self.assertEqual(self.saved()["active_target"], "oracle")
        self.assertEqual(self.saved()["monitor_status"], "unknown")
        self.assertFalse(self.primary_gate())

    def test_failback_waits_for_a_healthy_monitor(self):
        self.reach_takeover()
        self.primary_alive = True
        self.monitor = ("pending", "chat_unreachable")
        self.play(10 * MINUTE)
        self.assertEqual((self.saved()["route_target"], self.saved()["active_target"]),
                         ("oracle", "oracle"))
        self.assertFalse(self.primary_gate())
        self.monitor = ("healthy", "")
        self.play_until(self.failback_committed)
        self.assertEqual(self.saved()["active_target"], "com2")


class TimerPassEntryPointTests(unittest.TestCase):
    """One real timer pass through main() with every opt-in switch set."""

    def test_main_stages_the_route_and_delivers_only_target_and_epoch(self):
        import time
        import kagent.local_agent_mesh_failover as controller_module
        import kagent.local_agent_mesh_failover_wiring as wiring

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            state, beat = root / "decision.json", root / "heartbeat.json"
            secret = root / "password"
            secret.write_text("synthetic", encoding="utf-8")
            old = time.time() - 1000
            beat.write_text(json.dumps({
                "target": "com2", "executor_alive": True, "device_connected": True,
                "ts": old}), encoding="utf-8")
            os.utime(beat, (old, old))
            state.write_text(json.dumps({
                "schema": "padiem_mesh_failover/v1", "active_target": "com2",
                "route_target": "com2", "epoch": START_EPOCH, "ts": old,
                "fault_streak": 1}), encoding="utf-8")
            Path(str(state) + ".primary-grants").write_text(json.dumps({
                "schema": "padiem_mesh_primary_grants/v1", "last_grant_at": old,
                "last_grant_epoch": START_EPOCH, "lease_seconds": 90}), encoding="utf-8")
            env = {
                "MESH_FAILOVER_HEARTBEAT_PATH": str(beat),
                "MESH_FAILOVER_STATE_PATH": str(state),
                "MESH_FAILOVER_EVENTS_PATH": str(root / "events.log"),
                "MESH_FAILOVER_DEVICE_ID": DEVICE,
                "MESH_FAILOVER_LOCAL_TARGET": "oracle",
                "MESH_FAILOVER_COM2_TUNNEL_HOST": "synthetic-a",
                "MESH_FAILOVER_ORACLE_TUNNEL_HOST": "synthetic-b",
                "MESH_FAILOVER_COM2_TUNNEL_USER": "synthetic",
                "MESH_FAILOVER_ORACLE_TUNNEL_USER": "synthetic",
                "MESH_FAILOVER_COM2_TUNNEL_KEY": "synthetic-key-name",
                "MESH_FAILOVER_ORACLE_TUNNEL_KEY": "synthetic-key-name",
                "ORACLE_MESH_MESHCTRL_JS": "synthetic",
                "ORACLE_MESH_URL": "wss://synthetic.invalid",
                "ORACLE_MESH_LOGIN_USER": "synthetic",
                "ORACLE_MESH_PASSWORD_FILE": str(secret),
                "PADIEM_MESH_FAILOVER_ROUTE_DELIVERY": "1",
                "PADIEM_MESH_ROUTE_COMMAND": str(root.resolve() / "route"),
                "PADIEM_MESH_FENCE_MODE": "primary_lease",
            }
            calls = []

            def runner(argv, **kwargs):
                calls.append(json.loads(kwargs["input"]))
                return SimpleNamespace(returncode=0)

            class Absent:
                def __init__(self, **kwargs):
                    pass

                def connected_device_ids(self):
                    return frozenset()

                def is_connected(self, target):
                    return False

            with patch.object(controller_module, "MeshCentralDevicePresence", Absent), \
                    patch.object(wiring.subprocess, "run", runner):
                self.assertEqual(controller_module.main(env), 0)
            saved = json.loads(state.read_text(encoding="utf-8"))
            self.assertEqual((saved["route_target"], saved["active_target"]), ("oracle", None))
            self.assertEqual(saved["epoch"], START_EPOCH)
            self.assertTrue(saved["handoff_pending"] and saved["handoff_route_acked"])
            self.assertEqual(calls, [{"route_target": "oracle", "epoch": START_EPOCH}])


if __name__ == "__main__":
    unittest.main()
