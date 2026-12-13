"""Contract for the non-blocking CI observation verdict."""
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
from contextlib import redirect_stderr, redirect_stdout
import unittest
from unittest.mock import MagicMock, patch

PATH = Path(__file__).resolve().parents[1] / "scripts" / "ci_gate_observation.py"
SPEC = importlib.util.spec_from_file_location("ci_gate_observation", PATH)
if SPEC is None or SPEC.loader is None:
    raise RuntimeError("observation module not found")
module = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(module)


class VerdictTest(unittest.TestCase):
    def test_workflow_is_observational_and_scopes_credentials(self):
        workflow = (PATH.parents[1] / "workflows" / "ci-gate-observation.yml").read_text(encoding="utf-8")
        self.assertIn("continue-on-error: true", workflow)
        self.assertIn("persist-credentials: false", workflow)
        self.assertIn("actions: read", workflow)
        self.assertIn("contents: read", workflow)
        self.assertIn("GITHUB_TOKEN: ${{ github.token }}", workflow)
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
            if key == "artifacts":
                return []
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

    def test_api_sends_bearer_only_when_available(self):
        for value in ("dummy-credential", ""):
            with self.subTest(has_value=bool(value)), patch.dict(os.environ, {"GITHUB_TOKEN": value}):
                opener = MagicMock()
                opener.open.return_value = io.BytesIO(b'{"total_count": 0, "jobs": []}')
                with patch.object(module.urllib.request, "build_opener", return_value=opener) as builder:
                    self.assertEqual(module.fetch_pages("/example", "jobs"), [])
                self.assertIsInstance(builder.call_args.args[0], module.NoRedirect)
                header = opener.open.call_args.args[0].get_header("Authorization")
                self.assertEqual(header, f"Bearer {value}" if value else None)
        opener = MagicMock()
        opener.open.return_value = io.BytesIO(b'{"total_count": 0, "jobs": []}')
        with patch.dict(os.environ, {}, clear=True), patch.object(
            module.urllib.request, "build_opener", return_value=opener
        ):
            self.assertEqual(module.fetch_pages("/example", "jobs"), [])
        self.assertIsNone(opener.open.call_args.args[0].get_header("Authorization"))

    def test_redirect_never_forwards_credentials(self):
        handler = module.NoRedirect()
        self.assertIsNone(handler.redirect_request(None, None, 302, "redirect", {}, "https://elsewhere.invalid/"))

    def test_api_error_never_discloses_credential(self):
        fake = "dummy-credential"
        with tempfile.TemporaryDirectory() as directory:
            event = Path(directory) / "event.json"
            summary = Path(directory) / "summary.md"
            event.write_text(json.dumps({"pull_request": {"head": {"sha": "abc"}, "number": 44}}))
            env = {"GITHUB_TOKEN": fake, "GITHUB_EVENT_PATH": str(event),
                   "GITHUB_STEP_SUMMARY": str(summary), "GITHUB_REPOSITORY": "owner/repo"}
            out, err = io.StringIO(), io.StringIO()
            opener = MagicMock()
            opener.open.side_effect = RuntimeError(fake)
            with patch.dict(os.environ, env), patch.object(
                module.urllib.request, "build_opener", return_value=opener
            ), redirect_stdout(out), redirect_stderr(err):
                module.main()
            for text in (out.getvalue(), err.getvalue(), summary.read_text(encoding="utf-8")):
                self.assertNotIn(fake, text)
            self.assertIn("incomplete", summary.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
