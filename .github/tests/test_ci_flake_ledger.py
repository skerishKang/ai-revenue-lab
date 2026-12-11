"""Contract tests for the CI flake ledger script (#9770 step 1).

The ledger records main-branch jobs whose conclusion keeps alternating.
These tests pin the record-only rules: cancelled runs stay out, a single
broken stretch is not a candidate, and the workflow itself carries no
rerun or cancellation machinery.
"""
import importlib.util
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / ".github" / "scripts" / "ci_flake_ledger.py"
WORKFLOW = ROOT / ".github" / "workflows" / "ci-flake-ledger.yml"

_spec = importlib.util.spec_from_file_location("ci_flake_ledger", SCRIPT)
assert _spec is not None and _spec.loader is not None
ledger = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ledger)


def _run(run_id, conclusion="success", branch="main", path=".github/workflows/x.yml", created="2026-12-01T00:00:00Z"):
    return {
        "id": run_id,
        "head_branch": branch,
        "conclusion": conclusion,
        "name": "X",
        "path": path,
        "created_at": created,
    }


def _job(name, conclusion, started_at):
    return {"name": name, "conclusion": conclusion, "started_at": started_at}


def _series(conclusions, job_name="job-a"):
    runs = []
    jobs = {}
    for index, conclusion in enumerate(conclusions):
        run_id = 1000 + index
        runs.append(_run(run_id, created=f"2026-12-{index + 1:02d}T00:00:00Z"))
        jobs[str(run_id)] = [
            _job(job_name, conclusion, f"2026-12-{index + 1:02d}T00:01:00Z")
        ]
    return runs, jobs


class TestBuildRows(unittest.TestCase):
    def test_alternating_job_is_a_candidate(self):
        runs, jobs = _series(["success", "failure", "success", "failure"])
        rows, scanned = ledger.build_rows(runs, jobs)
        self.assertEqual(scanned, 4)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["success"], 2)
        self.assertEqual(rows[0]["failure"], 2)
        self.assertEqual(rows[0]["transitions"], 3)

    def test_cancelled_runs_are_excluded(self):
        runs, jobs = _series(["success", "success", "failure"])
        runs.append(_run(2000, conclusion="cancelled", created="2026-12-04T00:00:00Z"))
        jobs["2000"] = [_job("job-a", "failure", "2026-12-04T00:01:00Z")]
        rows, scanned = ledger.build_rows(runs, jobs)
        self.assertEqual(scanned, 3)
        self.assertEqual(rows, [])

    def test_non_main_runs_are_excluded(self):
        runs, jobs = _series(["success", "failure", "success", "failure"])
        for run in runs:
            run["head_branch"] = "some-feature-branch"
        rows, scanned = ledger.build_rows(runs, jobs)
        self.assertEqual(rows, [])
        self.assertEqual(scanned, 0)

    def test_one_broken_stretch_is_not_a_candidate(self):
        runs, jobs = _series(["success", "success", "failure", "failure"])
        rows, _ = ledger.build_rows(runs, jobs)
        self.assertEqual(rows, [])

    def test_always_failing_job_is_not_a_candidate(self):
        runs, jobs = _series(["failure", "failure", "failure"])
        rows, _ = ledger.build_rows(runs, jobs)
        self.assertEqual(rows, [])


class TestSelectTargetWorkflows(unittest.TestCase):
    def test_failure_run_selects_workflow(self):
        runs = [_run(1), _run(2, conclusion="failure")]
        self.assertEqual(ledger.select_target_workflows(runs), {".github/workflows/x.yml"})

    def test_all_success_workflow_is_not_selected(self):
        runs = [_run(1), _run(2)]
        self.assertEqual(ledger.select_target_workflows(runs), set())

    def test_alternating_run_conclusions_select_workflow(self):
        runs = [
            _run(1),
            _run(2, conclusion="failure", created="2026-12-02T00:00:00Z"),
            _run(3, created="2026-12-03T00:00:00Z"),
        ]
        self.assertEqual(ledger.select_target_workflows(runs), {".github/workflows/x.yml"})

    def test_cancelled_runs_do_not_select_workflow(self):
        runs = [_run(1), _run(2, conclusion="cancelled")]
        self.assertEqual(ledger.select_target_workflows(runs), set())


class TestRenderMarkdown(unittest.TestCase):
    def test_table_lists_candidate(self):
        rows = [
            {
                "workflow_path": ".github/workflows/x.yml",
                "workflow_name": "X",
                "job": "job-a",
                "success": 3,
                "failure": 2,
                "transitions": 3,
                "total": 5,
            }
        ]
        text = ledger.render_markdown(
            rows,
            {"main_runs": 10, "target_workflows": 1, "jobs_scanned": 20},
            "2026-12-01T00:00:00Z",
            "2026-12-08T00:00:00Z",
        )
        self.assertIn(".github/workflows/x.yml", text)
        self.assertIn("job-a", text)
        self.assertIn("Record only", text)

    def test_empty_window_says_no_candidates(self):
        text = ledger.render_markdown(
            [],
            {"main_runs": 0, "target_workflows": 0, "jobs_scanned": 0},
            "2026-12-01T00:00:00Z",
            "2026-12-08T00:00:00Z",
        )
        self.assertIn("No candidates", text)


class TestLedgerWorkflow(unittest.TestCase):
    def test_workflow_is_manual_and_daily_only(self):
        document = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
        events = document.get("on", document.get(True))
        self.assertEqual(set(events), {"workflow_dispatch", "schedule"})
        self.assertEqual(len(events["schedule"]), 1)

    def test_workflow_records_only(self):
        text = WORKFLOW.read_text(encoding="utf-8")
        self.assertNotIn("gh run rerun", text)
        self.assertNotIn("rerun-failed-jobs", text)
        document = yaml.safe_load(text)
        self.assertEqual(document["concurrency"]["cancel-in-progress"], False)
        job = document["jobs"]["ledger"]
        self.assertIn("timeout-minutes", job)
        self.assertEqual(document["permissions"]["actions"], "read")


if __name__ == "__main__":
    unittest.main()
