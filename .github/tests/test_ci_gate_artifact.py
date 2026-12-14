import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "ci_gate_artifact.py"


class ArtifactTests(unittest.TestCase):
    def run_writer(self, event, checks, kind="plan", updates=None, event_text=None, existing=None):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            event_path = root / "event.json"
            output = root / "artifact.json"
            event_path.write_text(event_text if event_text is not None else json.dumps(event), encoding="utf-8")
            if existing is not None:
                output.write_text(json.dumps(existing), encoding="utf-8")
            env = os.environ.copy()
            env.update({
                "GITHUB_EVENT_PATH": str(event_path),
                "GITHUB_REPOSITORY": "owner/repo",
                "GITHUB_RUN_ID": "100",
                "GITHUB_RUN_ATTEMPT": "2",
                "GITHUB_SHA": "fallback-sha",
                "CI_GATE_WORKFLOW": "ci.yml",
                "CI_GATE_KIND": kind,
                "CI_GATE_CHECKS_JSON": json.dumps(checks),
            })
            if updates:
                for key, value in updates.items():
                    if value is None:
                        env.pop(key, None)
                    else:
                        env[key] = value
            completed = subprocess.run(
                [sys.executable, str(SCRIPT), str(output)], env=env,
                text=True, capture_output=True, check=False,
            )
            artifact = json.loads(output.read_text(encoding="utf-8")) if output.exists() else None
            return completed, artifact

    def test_plan_artifact_uses_pr_identity(self):
        checks = [{"check_id": "lint", "selected": True, "reason": "changed"}]
        completed, artifact = self.run_writer(
            {"pull_request": {"number": 42, "head": {"sha": "head-sha"}}}, checks,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(artifact, {
            "schema_version": 1, "kind": "plan", "repository": "owner/repo",
            "pr_number": 42, "head_sha": "head-sha", "workflow": "ci.yml",
            "run_id": 100, "run_attempt": 2, "checks": checks,
        })

    def test_result_kind_is_rejected_without_overwriting_output(self):
        old = {"old": True}
        for checks in ([], [{"check_id": "unit", "result": "success", "instance": "0"}],
                       [{"check_id": "unit", "selected": True, "reason": "scope"}]):
            with self.subTest(checks=checks):
                completed, artifact = self.run_writer({}, checks, kind="result", existing=old)
                self.assertNotEqual(completed.returncode, 0)
                self.assertEqual(artifact, old)

    def test_plan_without_pr_uses_fallback_identity(self):
        checks = [{"check_id": "unit", "selected": True, "reason": "scope"}]
        completed, artifact = self.run_writer({}, checks)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(artifact, {
            "schema_version": 1, "kind": "plan", "repository": "owner/repo",
            "pr_number": None, "head_sha": "fallback-sha", "workflow": "ci.yml",
            "run_id": 100, "run_attempt": 2, "checks": checks,
        })

    def test_plan_matrix_instances_are_validated_and_preserved(self):
        base = {"check_id": "matrix", "selected": True, "reason": "scope"}
        good = {**base, "expected_instances": ["0", "1"]}
        completed, artifact = self.run_writer({}, [good])
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(artifact["checks"], [good])
        for invalid in ([], ["0", "0"], [""], [0], "0"):
            with self.subTest(instances=invalid):
                completed, artifact = self.run_writer({}, [{**base, "expected_instances": invalid}])
                self.assertNotEqual(completed.returncode, 0)
                self.assertIsNone(artifact)

    def test_empty_checks_list_is_valid(self):
        completed, artifact = self.run_writer({}, [])
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(artifact["checks"], [])

    def test_invalid_checks_fail_closed(self):
        cases = [
            ("plan", {}), ("plan", [None]),
            ("plan", [{"check_id": "", "selected": True, "reason": "ok"}]),
            ("plan", [{"check_id": "x", "selected": 1, "reason": "ok"}]),
            ("plan", [{"check_id": "x", "selected": True, "reason": "  "}]),
            ("plan", [{"check_id": "x", "selected": True}]),
            ("plan", [{"check_id": "x", "selected": True, "reason": "ok", "extra": 1}]),
            ("plan", [{"check_id": "x", "selected": True, "reason": "ok"}] * 2),
            ("plan", [{"check_id": "x", "result": "success", "instance": "0"}]),
            ("plan", [{"check_id": "x", "selected": True, "reason": "ok", "result": "success"}]),
            ("plan", [{"check_id": "x", "selected": True, "reason": "ok", "instance": "0"}]),
            ("plan", [{"check_id": "x", "selected": True, "reason": "ok", "expected_instances": None}]),
        ]
        for kind, checks in cases:
            with self.subTest(kind=kind, checks=checks):
                completed, artifact = self.run_writer({}, checks, kind=kind)
                self.assertNotEqual(completed.returncode, 0)
                self.assertIsNone(artifact)

    def test_invalid_environment_and_json_fail_without_disclosure(self):
        cases = [
            {"CI_GATE_KIND": "other"}, {"GITHUB_REPOSITORY": ""},
            {"CI_GATE_WORKFLOW": " "}, {"GITHUB_SHA": ""},
            {"GITHUB_RUN_ID": "0"}, {"GITHUB_RUN_ID": "1.0"},
            {"GITHUB_RUN_ATTEMPT": "-1"},
            {"CI_GATE_CHECKS_JSON": "secret-value{"},
            {"CI_GATE_CHECKS_JSON": '[{"check_id":"x","check_id":"x","selected":true,"reason":"ok"}]'},
            {"GITHUB_EVENT_PATH": "secret-value"},
        ]
        for updates in cases:
            with self.subTest(updates=updates):
                completed, artifact = self.run_writer({}, [], updates=updates)
                self.assertNotEqual(completed.returncode, 0)
                self.assertIsNone(artifact)
                self.assertNotIn("secret-value", completed.stdout + completed.stderr)

    def test_missing_required_environment_fails_closed(self):
        keys = (
            "GITHUB_EVENT_PATH", "GITHUB_REPOSITORY", "GITHUB_RUN_ID",
            "GITHUB_RUN_ATTEMPT", "GITHUB_SHA", "CI_GATE_WORKFLOW",
            "CI_GATE_KIND", "CI_GATE_CHECKS_JSON",
        )
        for key in keys:
            with self.subTest(key=key):
                completed, artifact = self.run_writer({}, [], updates={key: None})
                self.assertNotEqual(completed.returncode, 0)
                self.assertIsNone(artifact)

    def test_malformed_event_is_not_disclosed(self):
        for event_text in ('{"token":"secret-value",', '{"x":1,"x":2}'):
            with self.subTest(event_text=event_text):
                completed, artifact = self.run_writer({}, [], event_text=event_text)
                self.assertNotEqual(completed.returncode, 0)
                self.assertIsNone(artifact)
                self.assertNotIn("secret-value", completed.stdout + completed.stderr)

    def test_failed_validation_does_not_overwrite_existing_output(self):
        old = {"old": True}
        completed, artifact = self.run_writer({}, {}, existing=old)
        self.assertNotEqual(completed.returncode, 0)
        self.assertEqual(artifact, old)

    def test_unselected_check_and_null_pr_are_valid(self):
        checks = [{"check_id": "unit", "selected": False, "reason": "unchanged"}]
        completed, artifact = self.run_writer({"pull_request": None}, checks)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(artifact["checks"], checks)
        self.assertIsNone(artifact["pr_number"])

    def test_invalid_pull_request_identity_fails_closed(self):
        cases = [
            [], {"pull_request": {}}, {"pull_request": []},
            {"pull_request": {"number": True, "head": {"sha": "x"}}},
            {"pull_request": {"number": 0, "head": {"sha": "x"}}},
            {"pull_request": {"number": 1, "head": {"sha": ""}}},
            {"pull_request": {"number": 1}},
        ]
        for event in cases:
            with self.subTest(event=event):
                completed, artifact = self.run_writer(event, [])
                self.assertNotEqual(completed.returncode, 0)
                self.assertIsNone(artifact)


if __name__ == "__main__":
    unittest.main()
