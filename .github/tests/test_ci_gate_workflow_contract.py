"""The observational plan mirrors each existing workflow job predicate."""
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[2]


def expression(text):
    value = text.strip()
    assert value.startswith("${{") and value.endswith("}}")
    return value[3:-2].strip()


def normalize(value):
    value = value.replace("steps.classify-b62.outputs['scope']", "steps.classify-b62.outputs.scope")
    return re.sub(r"\s+", "", value)


# SHA-256 of canonical JSON for each YAML job at base commit
# 1b55e866ea85036c0b872127c37cedbef6c86dcb. Embedded so shallow clones work.
# Refreshed for the seven b62-padiem-chat-ci jobs whose runs-on now uses the
# CI_RUNNER_LABELS repository variable (empty keeps the ubuntu-24.04 image).
# b62-chat-pytest refreshed when its shard step moved from round-robin to the
# measured-time split (b62_chat_pytest_shards.py); its `if` is unchanged.
# b62-ui-contract-tests refreshed for #10057: the app's phone device-list test
# raised the reviewed UI contract module bound in the workflow and script from
# 800 to 900; its `if` is unchanged.
# b62-full-suite refreshed for #10258: CTO approved raising only the
# nightly/manual full-regression cap from 16 to 40 minutes; its `if` is
# unchanged.
BASE_JOBS = {'b62-padiem-chat-ci.yml': {'registry-ci-plan': 'e089934552a340b6dc9f71a9223c7f6056126a5d9129c8ef0271360c7ba8fe75',
                            'b62-static-ui': '348283e56ef4405dab3081fbfcd201988f90558d171c00a220ad0bc3c625689d',
                            'b62-registry-contract': 'c3520a8e85229eda3a2139a752c722f2231aa5c2480328aeb25f79b61efe16ca',
                            'b62-ui-contract-tests': '94b58656bacafc457a30dd7b573259b6ef10c0e6131773f480a54a579c729910',
                            'b62-ui-mixed-tests': '9cf9e9b4b0366423bf63e851495d9523ceebf79065f89065b113b84b26735c1c',
                            'b62-tests-only-tests': 'c097056e60107210703e029f4d7a9b91228dc391709ee50566b08faf4f95d105',
                            'b62-source-read-tests': '658140345ea826eca9c7a9bdaf1789c65741035640edd1c0135899fc43b5d3cf',
                            'b62-chat-pytest': 'b0942d131fb0bb0a9ecff82f80d8ae7196d273d8ab914bf0ac77582ac237d023',
                            'b62-date-golden-contract': 'b194a77eb79dd8482b94159ba928f1fa1171b93c3b96a766e2a2f0667af84a15',
                            'b62-test': '727850b4ea8adfc3c3642b7f44dc193903be67fe039d0d2cedbf9a50fc726da3',
                            'chat-merge-gate': 'be495b13338ebd020fe964f0701c40d424e459f934ee446daf61e9f21e274fca',
                            'b62-core-parser-focused': '9f04297abfd8b8709f039b7720c3dee851df8b7dcadb5c176cae61f763e9d4e7',
                            'b62-b14-attempt-focused': 'f0742e3eccaaa7ebb18b7811b4ccbfb525c9dc1c2685fe7bd835438c21efb811',
                            'b62-full-suite': 'a7f2dee80f9e05cb3c0eaa8b72be3e8f3ca854473fad06e711c96722e51b1b6e',
                            'b62-worker-suite': '944c898b73ec9a3c55577f5684a323817760383161482332e127b4cfdfd7ef77',
                            'b14-multimodal-test': '82f8e609d4c2bfd860c311211c48b1c7fa796be92a781494f1f09a6273158bcc',
                            'engine-full-regression': 'a5658823e436947a6ef35924aee24492333e88c6f68e466498f6286a97db210a',
                            'b14-full-regression': 'd491d6ab37548c5f422c16f9f43193dcfffef4af39c30715f12c0f6ad5588cf2',
                            'grade-live-smoke': '21cbbc281db11b8bc0fdcb2a2a03a2556e9302206f43a04fb117ed451fbd4438'},
 'b62-browser-qa-unified.yml': {'plan': '66b3c7dc8aa92ae6f6720027d5a3674f67967a62954a55b889216e1f92c7f3a7',
                                'qa-shell-visual': '9c4f9d8800ce8fc54231aae82b9bf6176e2f0a2a0c9eb4dbd122322f43354990',
                                'qa-session-conversation': '39903d45c8d0f1d12793d0e07bb7b6e40e0491a6fd5eceb931230688b4f134f7',
                                'qa-project-workspace': '4c391371c30f1094527dff725ffb43ef5e4dc4c253739bfb674e33fc2abf2dec',
                                'qa-content-tools': 'f20cd5cf18a6686e52f3977ce9ad314369b49a2fc24559434933f31ac6d62797',
                                'qa-a11y-contract': '4a77d6a279f372d446c0d4b9a597ddc67b06f89a10dd653f54ef25074c75af01'}}


def digest_job(job):
    canonical = json.dumps(job, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class WorkflowEvidenceTest(unittest.TestCase):
    def test_execution_jobs_equal_base_yaml(self):
        for filename, plan_id in (
            ("b62-padiem-chat-ci.yml", "registry-ci-plan"),
            ("b62-browser-qa-unified.yml", "plan"),
        ):
            with self.subTest(workflow=filename):
                jobs = yaml.safe_load((ROOT / ".github/workflows" / filename).read_text(encoding="utf-8"))["jobs"]
                self.assertEqual(set(jobs), set(BASE_JOBS[filename]))
                for job_id, job in jobs.items():
                    if job_id != plan_id:
                        with self.subTest(job=job_id):
                            self.assertEqual(digest_job(job), BASE_JOBS[filename][job_id])

    def test_plan_selection_matches_each_job_condition(self):
        cases = [
            ("b62-padiem-chat-ci.yml", "registry-ci-plan", "Record CI gate plan"),
            ("b62-browser-qa-unified.yml", "plan", "Record common gate plan"),
        ]
        for filename, plan_id, step_name in cases:
            with self.subTest(workflow=filename):
                workflow = yaml.safe_load((ROOT / ".github/workflows" / filename).read_text(encoding="utf-8"))
                jobs = workflow["jobs"]
                step = next(s for s in jobs[plan_id]["steps"] if s.get("name") == step_name)
                text = step["env"]["CI_GATE_CHECKS_JSON"]
                self.assertNotIn("github.event.pull_request.labels", text)
                self.assertNotRegex(text, r"(?i)move[-_]only")
                records = re.findall(r'"check_id"\s*:\s*"([^"]+)"\s*,\s*"selected"\s*:\s*\$\{\{(.*?)\}\}', text)
                self.assertEqual({name for name, _ in records}, set(jobs) - {plan_id})
                self.assertEqual(len(records), len(jobs) - 1)
                for job_id, actual in records:
                    expected = expression(jobs[job_id]["if"])
                    if plan_id == "registry-ci-plan":
                        expected = expected.replace("needs.registry-ci-plan.outputs.lane", "steps.classify.outputs.lane")
                        expected = expected.replace("needs.registry-ci-plan.outputs.", "steps.classify-b62.outputs.")
                        expected = expected.replace("needs.registry-ci-plan.result == 'success'", "(steps.classify.outcome == 'success' && steps.classify-b62.outcome == 'success')")
                        if job_id in ("b62-test", "chat-merge-gate"):
                            self.assertTrue(expected.startswith("always() && (") and expected.endswith(")"))
                            expected = expected[len("always() && ("):-1]
                        actual = actual.strip()
                        self.assertTrue(actual.startswith("toJSON(") and actual.endswith(")"), job_id)
                        actual = actual[7:-1]
                    else:
                        label_guard = ("(github.event_name != 'pull_request' || "
                                       "!contains(github.event.pull_request.labels.*.name, 'move-only')) && ")
                        self.assertTrue(expected.startswith(label_guard), job_id)
                        expected = expected[len(label_guard):].replace("needs.plan.outputs.", "steps.classify.outputs.")
                    self.assertEqual(normalize(actual), normalize(expected), job_id)

    def test_plan_steps_are_only_additions_and_nonblocking(self):
        cases = (
            ("b62-padiem-chat-ci.yml", "registry-ci-plan", "Record CI gate plan", "Upload CI gate plan",
             "${{ always() && steps.classify.outcome == 'success' && steps.classify-b62.outcome == 'success' }}",
             "${{ always() && steps.classify.outcome == 'success' && steps.classify-b62.outcome == 'success' && steps.ci-gate-plan.outcome == 'success' }}"),
            ("b62-browser-qa-unified.yml", "plan", "Record common gate plan", "Upload common gate plan",
             "${{ always() && steps.classify.outcome == 'success' }}",
             "${{ always() && steps.classify.outcome == 'success' && steps.ci_gate_plan_record.outcome == 'success' }}"),
        )
        for filename, plan_id, record_name, upload_name, record_if, upload_if in cases:
            with self.subTest(workflow=filename):
                jobs = yaml.safe_load((ROOT / ".github/workflows" / filename).read_text(encoding="utf-8"))["jobs"]
                plan = jobs[plan_id]
                steps = plan["steps"]
                records = [s for s in steps if s.get("name") == record_name]
                uploads = [s for s in steps if s.get("name") == upload_name]
                self.assertEqual(len(records), 1)
                self.assertEqual(len(uploads), 1)
                record, upload = records[0], uploads[0]
                self.assertEqual(steps.index(upload), steps.index(record) + 1)
                self.assertEqual(record["if"], record_if)
                self.assertEqual(upload["if"], upload_if)
                for step in (record, upload):
                    self.assertIs(step.get("continue-on-error"), True)
                self.assertEqual(record["env"]["CI_GATE_WORKFLOW"], filename)
                self.assertEqual(record["env"]["CI_GATE_KIND"], "plan")
                self.assertIn("ci_gate_artifact.py", record["run"])
                self.assertEqual(upload["uses"], "actions/upload-artifact@v4")
                self.assertTrue(upload["with"]["name"].startswith("ci-gate-v1-"))
                self.assertEqual(upload["with"]["path"], "${{ runner.temp }}/ci-gate-record.json")
                self.assertEqual(upload["with"]["if-no-files-found"], "error")
                restored = dict(plan, steps=[s for s in steps if s is not record and s is not upload])
                self.assertEqual(digest_job(restored), BASE_JOBS[filename][plan_id])

    def test_plan_writer_offline_with_workflow_payloads(self):
        # Expressions are substituted with synthetic values; predicate parity is
        # checked separately against the execution job conditions above.
        cases = (
            ("b62-padiem-chat-ci.yml", "registry-ci-plan", "Record CI gate plan"),
            ("b62-browser-qa-unified.yml", "plan", "Record common gate plan"),
        )
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            event_path = temp / "event.json"
            output = temp / "ci-gate-record.json"
            for filename, plan_id, step_name in cases:
                with self.subTest(workflow=filename):
                    jobs = yaml.safe_load((ROOT / ".github/workflows" / filename).read_text(encoding="utf-8"))["jobs"]
                    record = next(s for s in jobs[plan_id]["steps"] if s.get("name") == step_name)
                    text = record["env"]["CI_GATE_CHECKS_JSON"]
                    for selected in ("true", "false"):
                        checks_json = re.sub(
                            r"\$\{\{(.*?)\}\}",
                            lambda m: json.dumps("synthetic reason") if m.group(1).strip().startswith("toJSON(format(") else selected,
                            text,
                        )
                        checks = json.loads(checks_json)
                        self.assertEqual({c["check_id"] for c in checks}, set(jobs) - {plan_id})
                        self.assertEqual(len(checks), len(jobs) - 1)
                        self.assertTrue(all(c["selected"] is (selected == "true") for c in checks))
                        matrices = {c["check_id"]: c["expected_instances"] for c in checks if "expected_instances" in c}
                        self.assertEqual(matrices, {"b62-chat-pytest": ["0", "1", "2", "3"], "grade-live-smoke": ["0", "1", "2", "3"]} if plan_id == "registry-ci-plan" else {})
                        for event, number, sha in (({}, None, "fallback-sha"), ({"pull_request": {"number": 42, "head": {"sha": "pr-head"}}}, 42, "pr-head")):
                            event_path.write_text(json.dumps(event), encoding="utf-8")
                            env = dict(os.environ, GITHUB_EVENT_PATH=str(event_path), GITHUB_REPOSITORY="owner/repository",
                                       GITHUB_SHA="fallback-sha", GITHUB_RUN_ID="123", GITHUB_RUN_ATTEMPT="2",
                                       CI_GATE_WORKFLOW=filename, CI_GATE_KIND="plan", CI_GATE_CHECKS_JSON=checks_json)
                            result = subprocess.run([sys.executable, str(ROOT / ".github/scripts/ci_gate_artifact.py"), str(output)],
                                                    cwd=temp, env=env, capture_output=True, text=True, timeout=10)
                            self.assertEqual(result.returncode, 0, result.stderr)
                            self.assertEqual(json.loads(output.read_text(encoding="utf-8")), {
                                "schema_version": 1, "kind": "plan", "repository": "owner/repository",
                                "pr_number": number, "head_sha": sha, "workflow": filename,
                                "run_id": 123, "run_attempt": 2, "checks": checks,
                            })
                        for invalid_event, invalid_checks in (
                            ('{"pull_request": {"number": 0, "head": {"sha": "x"}}}', checks_json),
                            ('{"x": 1, "x": 2}', checks_json),
                            ('{}', re.sub(r'("selected"\s*:\s*)' + selected, r'\g<1>null', checks_json, count=1)),
                        ):
                            event_path.write_text(invalid_event, encoding="utf-8")
                            env["CI_GATE_CHECKS_JSON"] = invalid_checks
                            output.unlink(missing_ok=True)
                            result = subprocess.run([sys.executable, str(ROOT / ".github/scripts/ci_gate_artifact.py"), str(output)],
                                                    cwd=temp, env=env, capture_output=True, text=True, timeout=10)
                            self.assertNotEqual(result.returncode, 0)
                            self.assertFalse(output.exists())


if __name__ == "__main__":
    unittest.main()
