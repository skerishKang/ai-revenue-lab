"""Offline contract checks for the B54 deploy gate's read-only diagnostics."""
from __future__ import annotations

import importlib.util
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[2]
MODULE = ROOT / ".github/scripts/b54_engine_gate_diagnostics.py"
spec = importlib.util.spec_from_file_location("b54_engine_gate_diagnostics", MODULE)
assert spec is not None and spec.loader is not None
diag = importlib.util.module_from_spec(spec)
spec.loader.exec_module(diag)
SHA = "d7aa573d6d79781a008813082baa40cc54f788d4"


class DiagnosticsTest(unittest.TestCase):
    def test_command_failed_after_runner_started(self):
        data = {"jobs": [
            {"name": "deploy-production-engine", "conclusion": "failure",
             "started_at": "2026-12-03T03:26:06Z",
             "steps": [
                 {"name": "Premutation exact-main and account assertions", "conclusion": "success"},
                 {"name": "Deploy engine to production", "conclusion": "failure"}]},
            {"name": "smoke-idempotency", "conclusion": "skipped"},
        ]}
        lines = diag.render(data, target_sha=SHA, outcomes={
            "deploy-production-engine": "failure", "smoke-idempotency": "skipped",
            "rollback-production-engine": "skipped"})
        self.assertIn("B54_GATE_TARGET_SHA=" + SHA, lines)
        self.assertIn("B54_GATE_FAILURE=job:deploy-production-engine "
                      "step:Deploy_engine_to_production reason:STEP_FAILURE", lines)
        self.assertNotIn("B54_GATE_FAILURE=NONE", lines)

    def test_no_runner_and_no_steps_never_guesses_the_cause(self):
        lines = diag.render({"jobs": [
            {"name": "rollback-production-engine", "conclusion": "cancelled",
             "started_at": None, "steps": []}]}, target_sha=SHA, outcomes={
                 "deploy-production-engine": "skipped",
                 "smoke-idempotency": "skipped", "rollback-production-engine": "cancelled"})
        self.assertIn("B54_GATE_FAILURE=job:rollback-production-engine "
                      "step:UNRECORDED reason:JOB_NOT_STARTED", lines)
        self.assertNotIn("runner_offline", " ".join(lines))

    def test_success_and_skips_do_not_create_fake_failures(self):
        lines = diag.render({"jobs": [
            {"name": "deploy-production-engine", "conclusion": "success"},
            {"name": "smoke-idempotency", "conclusion": "success"},
            {"name": "rollback-production-engine", "conclusion": "skipped"}]},
            target_sha=SHA, outcomes={"deploy-production-engine": "success",
                                     "smoke-idempotency": "success",
                                     "rollback-production-engine": "skipped"})
        self.assertIn("B54_GATE_FAILURE=NONE", lines)

    def test_missing_jobs_metadata_fails_closed_as_unknown(self):
        lines = diag.render({"jobs": []}, target_sha=SHA, outcomes={
            "deploy-production-engine": "failure", "smoke-idempotency": "skipped",
            "rollback-production-engine": "skipped"})
        self.assertIn("B54_GATE_FAILURE=job:deploy-production-engine "
                      "step:UNRECORDED reason:JOBS_API_INCOMPLETE", lines)
        self.assertEqual(diag.render(None, target_sha=SHA, outcomes={}),
                         ["B54_GATE_DIAGNOSTIC=INVALID_JOBS_API"])

    def test_no_untrusted_api_fields_or_bad_target_are_printed(self):
        private = "private-material-never-published"
        lines = diag.render({"jobs": [
            {"name": "deploy-production-engine", "conclusion": "failure",
             "started_at": "yes",
             "steps": [{"name": chr(36) + "{{ secrets.TOKEN }} " + private,
                        "conclusion": "failure"}],
             "hidden": private}]}, target_sha="not-a-sha-" + private,
             outcomes={"deploy-production-engine": "failure"})
        self.assertIn("B54_GATE_TARGET_SHA=INVALID", lines)
        self.assertIn("B54_GATE_FAILURE=job:deploy-production-engine "
                      "step:UNRECORDED reason:STEP_FAILURE", lines)
        self.assertNotIn(private, "\n".join(lines))

    def test_only_diagnostic_jobs_added_no_change_to_protected_deploy(self):
        workflow = (ROOT / ".github/workflows/b54-engine-production-deploy-gate.yml").read_text(encoding="utf-8")
        self.assertIn("  diagnostic-dispatch:", workflow)
        self.assertIn("  diagnostic-outcome:", workflow)
        self.assertIn("    needs: [deploy-production-engine, smoke-idempotency, rollback-production-engine]", workflow)
        self.assertIn("    if: " + chr(36) + "{{ always() }}", workflow)
        self.assertIn("      actions: read", workflow)
        self.assertIn("/attempts/" + chr(36) + "{GITHUB_RUN_ATTEMPT}/jobs", workflow)
        self.assertIn("b54_engine_gate_diagnostics.py", workflow)
        self.assertIn("    environment: production", workflow)
        self.assertIn("  cancel-in-progress: false", workflow)
        self.assertIn("  queue: max", workflow)
        self.assertIn("uv run pywrangler deploy --keep-vars", workflow)


if __name__ == "__main__":
    unittest.main()
