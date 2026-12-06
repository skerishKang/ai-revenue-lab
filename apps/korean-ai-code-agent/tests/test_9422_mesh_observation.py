"""Exercise the observer on recorded inputs, without a service or notification."""
from __future__ import annotations

import io
import json
import subprocess
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from kagent.local_agent_mesh_failover import (
    EVENT_COM2_FAULT,
    EVENT_COM2_RESTORED,
    _both_notifiers,
    command_notifier,
    events_file_notifier,
)
from kagent.local_agent_mesh_judgement import MAINTENANCE_CAP_SECONDS, maintenance_active
from kagent.local_agent_mesh_judgement import main as maintenance_main
from kagent.local_agent_mesh_observation import main as report_main
from tests.test_9422_fault_judgement import FIXTURE, Rig, _Folder, utc


def iso(stamp):
    return datetime.fromtimestamp(stamp, UTC).isoformat()


class ObservationTests(_Folder):
    def setUp(self):
        super().setUp()
        self.runs = self.root / "runs"
        self.events = self.root / "events"
        self.events.touch()
        self.incidents = self.root / "incidents"
        self.marker = str(self.root / "marker")
        self.env = {"MESH_FAILOVER_MAINTENANCE_PATH": self.marker,
                    "MESH_FAILOVER_EVENTS_PATH": str(self.events)}

    def operation(self, at, *args):
        with patch("time.time", return_value=at), redirect_stdout(io.StringIO()):
            return maintenance_main(list(args), self.env)

    def read_report(self, decision, start, end, *intervals):
        self.incidents.write_text(json.dumps({
            "reviewed_from": iso(start),
            "reviewed_until": iso(end),
            "incidents": [{"start": iso(begin), "end": iso(finish) if finish else None}
                          for begin, finish in intervals],
        }), encoding="utf-8")
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(report_main([
                "--decision", str(decision), "--runs", str(self.runs), "--runs", str(self.runs),
                "--events", str(self.events), "--incidents", str(self.incidents), "--as-of", iso(end),
            ]), 0, out.getvalue())
        return json.loads(out.getvalue()), out.getvalue()

    def test_replay_counts_actual_decisions_without_exposing_raw_inputs(self):
        data = json.loads(FIXTURE.read_text(encoding="utf-8"))
        start = utc(data["window_start"])
        begin = utc("2026-12-04T17:39:08Z")
        end = utc(data["incident"]["incident_ended"])
        finish = utc("2026-12-05T02:00:00Z")
        arrivals = [start + offset for offset in data["seconds_after_start"]]
        for period in (60, 61, 64):
            for stable in (False, True):
                with self.subTest(period=period, stable=stable):
                    new = self.root / f"run-{period}-{stable}"
                    new.mkdir()
                    self.runs = new / "runs"
                    rig = Rig(new, stability=stable, start=start, run_log=self.runs)
                    rig.drive(arrivals, finish, period=period, offset=period * 0.37)
                    private = ("private-device-name", ".".join(("192", "0", "2", "13")), str(new))
                    snapshot = rig.saved()
                    snapshot["connection_route"] = {"private": private}
                    with open(rig.state, "w", encoding="utf-8") as handle:
                        json.dump(snapshot, handle)
                    with self.runs.open("a", encoding="utf-8") as handle:
                        handle.write("diagnostic " + " ".join(private) + "\n")
                    result, raw = self.read_report(rig.state, start, finish, (begin, end))
                    row = result["incident_details"][0]
                    self.assertEqual(result["incidents_14_days"], 1)
                    self.assertEqual(row["judgements"], len(rig.faults()))
                    if stable:
                        self.assertEqual((row["judgements"], row["one_judgement"]), (1, True))
                        self.assertEqual(sum(day["returns"] for day in result["days"]), 1)
                    else:
                        self.assertIn(row["judgements"], (4, 5))
                        self.assertFalse(row["one_judgement"])
                        self.assertIn(sum(day["returns"] for day in result["days"]), (4, 5))
                    self.assertEqual(result["stop_after_second_judgement"], not stable)
                    for value in (*private, str(self.incidents), "com2", "oracle"):
                        self.assertNotIn(value, raw)

    def test_replay_marker_suppresses_fault_only_with_opt_in(self):
        data = json.loads(FIXTURE.read_text(encoding="utf-8"))
        start = utc(data["window_start"])
        began = utc("2026-12-04T17:39:08Z")
        ended = utc(data["incident"]["incident_ended"])
        finish = utc("2026-12-05T02:00:00Z")
        arrivals = [start + offset for offset in data["seconds_after_start"]]
        for stable in (False, True):
            with self.subTest(stable=stable):
                new = self.root / f"announced-{stable}"
                new.mkdir()
                self.runs = new / "runs"
                self.assertEqual(self.operation(began, "begin", "max", "deploy"), 0)
                rig = Rig(new, stability=stable, start=start, marker=self.marker, run_log=self.runs)
                rig.drive(arrivals, finish, period=61, offset=61 * 0.37)
                self.assertEqual(self.operation(began + MAINTENANCE_CAP_SECONDS, "end"), 0)
                result, _ = self.read_report(rig.state, start, finish, (began, ended))
                self.assertEqual(sum(day["judgements_during_maintenance"]
                                     for day in result["days"]), 0 if stable else 1)
                self.assertEqual(result["criteria"]["three_clean_restarts_7_days"],
                                 "pending" if stable else "fail")
                if stable:
                    self.assertEqual(len(rig.faults()), 1)
                    self.assertGreater(rig.faults()[0], began + MAINTENANCE_CAP_SECONDS)

    def test_only_the_owning_end_clears_a_marker_and_duplicates_do_not_extend_it(self):
        start = utc("2026-12-04T16:30:00Z")
        self.assertEqual(self.operation(start, "begin", "max", "deploy", "--operation-id", "one"), 0)
        self.assertEqual(self.operation(start + 60, "begin", "max", "deploy", "--operation-id", "one"), 0)
        with redirect_stderr(io.StringIO()):
            self.assertEqual(self.operation(start + 60, "begin", "max", "deploy",
                                            "--operation-id", "two"), 2)
        self.assertEqual(self.operation(start + 60, "end", "--operation-id", "two"), 0)
        self.assertTrue(maintenance_active(self.marker, start + 60))
        self.assertFalse(maintenance_active(self.marker, start + MAINTENANCE_CAP_SECONDS + 1))
        self.assertEqual(self.operation(start + 120, "end", "--operation-id", "one"), 0)
        self.assertFalse(maintenance_active(self.marker, start + 121))
        log = self.events.read_text(encoding="utf-8")
        self.assertEqual(log.count("MAINTENANCE_BEGIN"), 1)
        self.assertEqual(log.count("MAINTENANCE_END"), 1)

    def test_criteria_need_actual_coverage_and_clean_ended_markers(self):
        start = utc("2026-01-01T00:00:00Z")
        end = (datetime.fromtimestamp(start, UTC) + timedelta(days=14)).timestamp()
        duty = [end - delta * 3600 for delta in (3, 5, 7)]
        for ran in duty:
            self.assertEqual(self.operation(ran, "begin", "5", "restart"), 0)
            self.assertEqual(self.operation(ran + 180, "end"), 0)
        fault_at = end - 3600
        decision = self.root / "decision"
        decision.write_text(json.dumps({
            "schema": "padiem_mesh_failover/v1", "ts": end, "stability": True, "events": [],
        }), encoding="utf-8")
        for missing in (False, True):
            with self.subTest(missing=missing):
                with self.runs.open("w", encoding="utf-8") as handle:
                    for stamp in range(int(start), int(end), 60):
                        if missing and fault_at - 600 <= stamp < fault_at:
                            continue
                        event = (EVENT_COM2_FAULT if stamp == fault_at else EVENT_COM2_RESTORED
                                 if stamp == fault_at + 600 else "-")
                        held = int(any(ran <= stamp < ran + 180 for ran in duty))
                        handle.write(f"MESH_FAILOVER_DECISION active=private epoch=2 changed=False "
                                     f"events={event} ts={stamp} stability=1 maintenance={held} reason=ignored\n")
                result, _ = self.read_report(decision, start, end, (fault_at - 120, fault_at + 600))
                self.assertEqual(result["observed_clean_restarts_7_days"], 3)
                self.assertEqual(result["judgements_14_days"], result["incidents_14_days"])
                self.assertEqual(len(result["days"]), 14)
                expected = "pending" if missing else "pass"
                self.assertEqual(set(result["criteria"].values()), {expected})

    def test_older_event_log_contributes_counts_without_certifying_coverage(self):
        start = utc("2026-01-14T00:00:00Z")
        end = utc("2026-01-15T00:00:00Z")
        decision = self.root / "decision"
        decision.write_text(json.dumps({
            "schema": "padiem_mesh_failover/v1", "ts": end, "events": [],
        }), encoding="utf-8")
        self.runs.write_text("MESH_FAILOVER_DECISION active=private epoch=2 changed=False "
                             "events=- reason=ignored\n", encoding="utf-8")
        self.events.write_text(
            f"=== 2026-01-14T03:00:00 {EVENT_COM2_FAULT} ===\nprivate body\n"
            f"=== 2026-01-14T06:00:00 {EVENT_COM2_RESTORED} ===\nprivate body\n",
            encoding="utf-8",
        )
        result, raw = self.read_report(decision, start, end, (start + 3600, start + 5 * 3600))
        self.assertEqual(result["judgements_14_days"], 1)
        self.assertEqual(sum(day["returns"] for day in result["days"]), 1)
        self.assertEqual(set(result["criteria"].values()), {"pending"})
        self.assertNotIn("private", raw)

    def test_alert_exit_one_preserves_event_and_diagnostics_omit_command_details(self):
        private = "private-payload"
        notifier = _both_notifiers(events_file_notifier(str(self.events)),
                                   command_notifier(["fake-notifier", private]))
        err = io.StringIO()
        with redirect_stderr(err), patch("subprocess.run") as run:
            run.return_value = subprocess.CompletedProcess([], 1, private, private)
            notifier(EVENT_COM2_FAULT, "body")
            run.assert_called_once_with(
                ["fake-notifier", private, EVENT_COM2_FAULT, "body"],
                capture_output=True, text=True, timeout=60,
            )
            run.side_effect = subprocess.TimeoutExpired(["fake-notifier", private], 60)
            notifier(EVENT_COM2_FAULT, "body")
        self.assertIn("exit=1", err.getvalue())
        self.assertIn("error=TimeoutExpired", err.getvalue())
        self.assertNotIn(private, err.getvalue())
        self.assertEqual(self.events.read_text(encoding="utf-8").count(EVENT_COM2_FAULT), 2)
