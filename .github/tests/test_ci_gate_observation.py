"""Contract for the non-blocking CI observation verdict."""
import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch

PATH = Path(__file__).resolve().parents[1] / "scripts" / "ci_gate_observation.py"
SPEC = importlib.util.spec_from_file_location("ci_gate_observation", PATH)
if SPEC is None or SPEC.loader is None:
    raise RuntimeError("observation module not found")
module = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(module)


class VerdictTest(unittest.TestCase):
    def test_workflow_is_observational_and_does_not_expose_credentials(self):
        workflow = (PATH.parents[1] / "workflows" / "ci-gate-observation.yml").read_text(encoding="utf-8")
        self.assertIn("continue-on-error: true", workflow)
        self.assertIn("persist-credentials: false", workflow)
        self.assertNotIn("GITHUB_TOKEN", workflow)
        self.assertIn("if: ${{ always() }}", workflow)

    def test_selected_success(self):
        self.assertEqual(module.verdict([{"selected": True, "status": "completed", "conclusion": "success"}]), "success")

    def test_selected_failure_and_cancelled(self):
        for conclusion in ("failure", "cancelled"):
            with self.subTest(conclusion=conclusion):
                self.assertEqual(module.verdict([{"selected": True, "status": "completed", "conclusion": conclusion}]), conclusion)

    def test_pending_or_missing_never_passes(self):
        for row in ({"selected": True, "status": "in_progress", "conclusion": None},
                    {"selected": True}, {"selected": None}, {}):
            with self.subTest(row=row):
                self.assertEqual(module.verdict([row]), "incomplete")
        self.assertEqual(module.verdict([]), "incomplete")

    def test_only_evidenced_nonselection_is_skipped(self):
        row = {"selected": False, "reason": "unchanged paths"}
        self.assertEqual(module.verdict([row]), "skipped")
        self.assertEqual(module.verdict([{"selected": False}]), "incomplete")
        self.assertEqual(module.verdict([{"selected": True, "status": "completed", "conclusion": "skipped"}]), "incomplete")

    def test_failure_not_masked_by_success_or_pending(self):
        rows = [{"selected": True, "status": "completed", "conclusion": "success"},
                {"selected": True, "status": "completed", "conclusion": "failure"},
                {"selected": None}]
        self.assertEqual(module.verdict(rows), "failure")
        self.assertEqual(module.evidence_status(rows), "incomplete")

    def test_completeness_is_distinct_from_failure(self):
        self.assertEqual(module.evidence_status([]), "incomplete")
        self.assertEqual(module.evidence_status([{"selected": True, "status": "completed", "conclusion": "failure"}]), "complete")
        self.assertEqual(module.evidence_status([{"selected": False, "reason": "path does not match"}]), "complete")

    def test_head_and_attempt_filter(self):
        prs = [{"number": 44}]
        runs = [{"head_sha": "right", "run_attempt": 1, "id": 1, "pull_requests": prs},
                {"head_sha": "right", "run_attempt": 2, "id": 1, "pull_requests": prs},
                {"head_sha": "right", "run_attempt": 9, "id": 3, "pull_requests": [{"number": 45}]},
                {"head_sha": "right", "run_attempt": 9, "id": 4, "pull_requests": []},
                {"head_sha": "wrong", "run_attempt": 9, "id": 2, "pull_requests": prs}]
        self.assertEqual(module.latest_run(runs, "right", 44)["run_attempt"], 2)
        self.assertIsNone(module.latest_run(runs, "missing", 44))


    def test_snapshot_includes_jobs_and_does_not_trust_skipped(self):
        def fake_pages(path, key):
            if key == "workflow_runs":
                return [{"id": 10, "run_attempt": 2, "head_sha": "abc", "pull_requests": [{"number": 44}], "status": "completed", "conclusion": "success"}]
            self.assertIn("/attempts/2/jobs", path)
            return [{"name": "plan", "status": "completed", "conclusion": "success"},
                    {"name": "other", "status": "completed", "conclusion": "skipped"}]
        with patch.object(module, "fetch_pages", side_effect=fake_pages):
            rows = module.snapshot("owner/repo", "abc", 44)
        self.assertEqual(len(rows), len(module.WORKFLOWS) * 3)
        self.assertEqual(module.verdict(rows), "incomplete")
        self.assertTrue(any(row.get("job") == "other" and row["selected"] is None for row in rows))

    def test_snapshot_api_failure_and_absence_are_incomplete(self):
        with patch.object(module, "fetch_pages", side_effect=OSError("offline")):
            self.assertEqual(module.verdict(module.snapshot("owner/repo", "abc", 44)), "incomplete")
        with patch.object(module, "fetch_pages", return_value=[]):
            self.assertEqual(module.verdict(module.snapshot("owner/repo", "abc", 44)), "incomplete")


if __name__ == "__main__":
    unittest.main()
