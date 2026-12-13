"""Offline checks for common CI evidence selection."""
import importlib.util
import io
import json
import os
import tempfile
from contextlib import redirect_stdout
from pathlib import Path
import unittest
from unittest.mock import MagicMock, patch
import urllib.error
import zipfile

PATH = Path(__file__).resolve().parents[1] / "scripts" / "ci_gate_observation.py"
SPEC = importlib.util.spec_from_file_location("observation_reader", PATH)
if SPEC is None or SPEC.loader is None:
    raise RuntimeError("observation module not found")
module = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(module)

IDENTITY = {"repository": "owner/repo", "pr_number": 12, "head_sha": "a" * 40,
            "workflow": "example.yml", "run_id": 123, "run_attempt": 2}


def record(kind, checks, **overrides):
    return {"schema_version": 1, "kind": kind, **IDENTITY, "checks": checks, **overrides}


def browser_fixture(selected=True):
    import yaml
    workflow = "b62-browser-qa-unified.yml"
    jobs = yaml.safe_load((PATH.parents[1] / "workflows" / workflow).read_text(encoding="utf-8"))["jobs"]
    checks = [{"check_id": name, "selected": selected, "reason": "scope"} for name in jobs if name != "plan"]
    plan = record("plan", checks, workflow=workflow)
    documents = [plan]
    api_jobs = [{"name": jobs[name].get("name", name), "status": "completed",
                 "conclusion": "success" if name == "plan" or selected else "skipped"} for name in jobs]
    return workflow, documents, api_jobs


class ArtifactReaderTest(unittest.TestCase):
    def setUp(self):
        label_lookup = patch.object(module, "pr_has_move_only_label", return_value=False)
        self.addCleanup(label_lookup.stop)
        self.label_lookup = label_lookup.start()

    def test_selected_plan_uses_api_results_without_result_artifacts(self):
        workflow = "b62-browser-qa-unified.yml"
        checks = [{"check_id": job, "selected": True, "reason": "scope"}
                  for job in module.EXPECTED_JOBS[workflow]]
        identity = {**IDENTITY, "workflow": workflow}
        run = {"id": 123, "run_attempt": 2, "head_sha": IDENTITY["head_sha"],
               "pull_requests": [{"number": 12}], "status": "completed", "conclusion": "success"}
        jobs = [{"name": names[0], "status": "completed", "conclusion": "success"}
                for names in module.JOB_NAMES[workflow].values()]
        with patch.object(module, "WORKFLOWS", (workflow,)), patch.object(
            module, "fetch_pages", side_effect=lambda path, key: [run] if key == "workflow_runs" else jobs
        ), patch.object(module, "artifact_documents", return_value=[record("plan", checks, workflow=workflow)]):
            rows = module.snapshot("owner/repo", IDENTITY["head_sha"], 12)
        self.assertEqual(module.verdict(rows), "success")
        self.assertEqual(module.evidence_status(rows), "complete")
        self.assertTrue(all(any(row.get("job") == check["check_id"] and row.get("conclusion") == "success"
                                for row in rows) for check in checks))

    def test_unexpanded_matrix_placeholder_is_only_allowed_for_proven_skip(self):
        workflow = "b62-padiem-chat-ci.yml"
        names = module.JOB_NAMES[workflow]
        checks = [{"check_id": job, "selected": False, "reason": "scope",
                   "expected_instances": [str(i) for i in range(len(expanded))]}
                  for job, expanded in names.items() if job != module.PLAN_JOBS[workflow]]
        identity = {**IDENTITY, "workflow": workflow}
        plan = record("plan", checks, workflow=workflow)
        jobs = [{"name": name, "status": "completed", "conclusion": "success" if job == module.PLAN_JOBS[workflow] else "skipped"}
                for job, expanded in names.items() for name in expanded]
        placeholders = {"b62-chat-pytest": "B62 Chat full pytest (app change) ${{ matrix.shard }}/4",
                        "grade-live-smoke": "Grade live smoke (${{ matrix.tier }})"}
        jobs = [job for job in jobs if all(job["name"] not in names[key] for key in placeholders)]
        jobs += [{"name": value, "status": "completed", "conclusion": "skipped"} for value in placeholders.values()]
        def rows():
            return module.reconcile_jobs(workflow, jobs, module.rows_from_artifacts([plan], identity))
        self.assertEqual(module.verdict(rows()), "skipped")
        expanded_job = {"name": names["grade-live-smoke"][0], "status": "completed", "conclusion": "skipped"}
        placeholder = jobs.pop()
        jobs.append(expanded_job)
        self.assertEqual(module.verdict(rows()), "incomplete")
        jobs.pop()
        jobs.append(placeholder)
        for check_id in placeholders:
            item = next(check for check in checks if check["check_id"] == check_id)
            item["selected"] = True
            self.assertEqual(module.verdict(rows()), "incomplete")
            item["selected"] = False
        jobs[-1]["status"] = "in_progress"
        self.assertEqual(module.verdict(rows()), "incomplete")
        jobs[-1]["status"] = "completed"
        jobs[-1]["conclusion"] = "success"
        self.assertEqual(module.verdict(rows()), "incomplete")
        jobs[-1]["conclusion"] = "skipped"
        jobs.append(dict(jobs[-1]))
        self.assertEqual(module.verdict(rows()), "incomplete")

    def test_job_name_mapping_matches_workflow_yaml(self):
        import yaml
        for workflow, mapping in module.JOB_NAMES.items():
            jobs = yaml.safe_load((PATH.parents[1] / "workflows" / workflow).read_text(encoding="utf-8"))["jobs"]
            self.assertEqual(set(mapping), set(jobs))
            self.assertEqual(module.EXPECTED_JOBS[workflow], set(jobs) - {module.PLAN_JOBS[workflow]})
            all_names = []
            for job_id, job in jobs.items():
                template = job.get("name", job_id)
                matrix = job.get("strategy", {}).get("matrix")
                if matrix:
                    self.assertEqual(len(matrix), 1)
                    axis, values = next(iter(matrix.items()))
                    names = tuple(template.replace("${{ matrix." + axis + " }}", str(value)) for value in values)
                else:
                    names = (template,)
                self.assertEqual(mapping[job_id], names, job_id)
                all_names.extend(names)
            self.assertEqual(len(all_names), len(set(all_names)))

    def test_matrix_plan_must_declare_all_indices(self):
        workflow = "b62-padiem-chat-ci.yml"
        checks = [{"check_id": job, "selected": False, "reason": "scope",
                   "expected_instances": [str(i) for i in range(len(names))]}
                  for job, names in module.JOB_NAMES[workflow].items() if job != "registry-ci-plan"]
        identity = {**IDENTITY, "workflow": workflow}
        self.assertEqual(module.verdict(module.rows_from_artifacts([record("plan", checks, workflow=workflow)], identity)), "skipped")
        next(item for item in checks if item["check_id"] == "b62-chat-pytest")["expected_instances"] = ["0"]
        self.assertEqual(module.verdict(module.rows_from_artifacts([record("plan", checks, workflow=workflow)], identity)), "incomplete")

    def test_matrix_api_names_map_to_correct_artifact_instances(self):
        import yaml
        workflow = "b62-padiem-chat-ci.yml"
        jobs = yaml.safe_load((PATH.parents[1] / "workflows" / workflow).read_text(encoding="utf-8"))["jobs"]
        names = module.JOB_NAMES[workflow]
        checks = [{"check_id": job_id, "selected": job_id == "b62-chat-pytest", "reason": "scope",
                   "expected_instances": [str(i) for i in range(len(names[job_id]))]}
                  for job_id in jobs if job_id != "registry-ci-plan"]
        docs = [record("plan", checks, workflow=workflow)]
        api_jobs = [{"name": name, "status": "completed", "conclusion": "success" if job_id in ("registry-ci-plan", "b62-chat-pytest") else "skipped"}
                    for job_id, expanded in names.items() for name in expanded]
        run = {"id": 123, "run_attempt": 2, "head_sha": IDENTITY["head_sha"], "pull_requests": [{"number": 12}], "status": "completed", "conclusion": "success"}
        def snapshot():
            with patch.object(module, "WORKFLOWS", (workflow,)), patch.object(module, "fetch_pages", side_effect=lambda path, key: [run] if key == "workflow_runs" else api_jobs), patch.object(module, "artifact_documents", return_value=docs):
                return module.snapshot("owner/repo", IDENTITY["head_sha"], 12)
        self.assertEqual(module.verdict(snapshot()), "success")
        self.label_lookup.assert_not_called()
        next(job for job in api_jobs if job["name"] == names["b62-chat-pytest"][2])["conclusion"] = "skipped"
        self.assertEqual(module.evidence_status(snapshot()), "incomplete")

    def test_api_job_evidence_must_agree_with_artifacts(self):
        workflow, documents, jobs = browser_fixture()
        run = {"id": 123, "run_attempt": 2, "head_sha": IDENTITY["head_sha"],
               "pull_requests": [{"number": 12}], "status": "completed", "conclusion": "success"}
        def snapshot(api_jobs, docs):
            def pages(path, key):
                return [run] if key == "workflow_runs" else api_jobs
            with patch.object(module, "WORKFLOWS", (workflow,)), patch.object(module, "fetch_pages", side_effect=pages), patch.object(module, "artifact_documents", return_value=docs):
                return module.snapshot("owner/repo", IDENTITY["head_sha"], 12)
        self.assertEqual(module.verdict(snapshot(jobs, documents)), "success")
        skipped = [dict(job) for job in jobs]
        skipped[1]["conclusion"] = "skipped"
        self.assertEqual(module.evidence_status(snapshot(skipped, documents)), "incomplete")
        _, unselected_docs, skipped_jobs = browser_fixture(False)
        skipped_jobs[1]["conclusion"] = "success"
        self.assertEqual(module.evidence_status(snapshot(skipped_jobs, unselected_docs)), "incomplete")
        self.assertEqual(module.evidence_status(snapshot(jobs + [{"name": "unknown", "status": "completed", "conclusion": "success"}], documents)), "incomplete")
        self.assertEqual(module.evidence_status(snapshot(jobs[1:], documents)), "incomplete")
        bad_plan = [dict(job) for job in jobs]
        bad_plan[0]["conclusion"] = "skipped"
        self.assertEqual(module.evidence_status(snapshot(bad_plan, documents)), "incomplete")
        self.assertEqual(module.evidence_status(snapshot(jobs + [dict(jobs[1])], documents)), "incomplete")
        pending = [dict(job) for job in jobs]
        pending[1].update(status="in_progress", conclusion=None)
        self.assertEqual(module.verdict(snapshot(pending, documents)), "incomplete")
        for conclusion in ("failure", "cancelled"):
            failed = [dict(job) for job in jobs]
            failed[1]["conclusion"] = conclusion
            rows = snapshot(failed, documents)
            self.assertEqual(module.verdict(rows), conclusion)
            self.assertEqual(module.evidence_status(rows), "complete")

    def test_selected_result_summary_includes_selection_reason(self):
        with tempfile.TemporaryDirectory() as directory:
            event, summary = Path(directory) / "event.json", Path(directory) / "summary.md"
            event.write_text(json.dumps({"pull_request": {"head": {"sha": "abc"}, "number": 12}}))
            env = {"GITHUB_EVENT_PATH": str(event), "GITHUB_STEP_SUMMARY": str(summary), "GITHUB_REPOSITORY": "owner/repo"}
            row = {"workflow": "ci.yml", "job": "test", "selected": True,
                   "status": "completed", "conclusion": "success", "selection_reason": "scope=<unsafe>"}
            with patch.dict(os.environ, env), patch.object(module, "snapshot", return_value=[row]), redirect_stdout(io.StringIO()):
                module.main()
            text = summary.read_text(encoding="utf-8")
            self.assertIn("success", text)
            self.assertIn("scope=&lt;unsafe&gt;", text)

    def test_summary_escapes_every_untrusted_table_field(self):
        with tempfile.TemporaryDirectory() as directory:
            event, summary = Path(directory) / "event.json", Path(directory) / "summary.md"
            event.write_text(json.dumps({"pull_request": {"head": {"sha": "abc"}, "number": 12}}))
            value = "<img>|\r\ninjected"
            env = {"GITHUB_EVENT_PATH": str(event), "GITHUB_STEP_SUMMARY": str(summary), "GITHUB_REPOSITORY": "owner/repo"}
            row = {"workflow": value, "job": value, "reason": value, "run_id": value, "attempt": value, "selected": False}
            with patch.dict(os.environ, env), patch.object(module, "snapshot", return_value=[row]), redirect_stdout(io.StringIO()):
                module.main()
            text = summary.read_text(encoding="utf-8")
            line = next(line for line in text.splitlines() if "&lt;img&gt;" in line)
            self.assertEqual(line.count("|"), 5)
            self.assertEqual(line.count("&lt;img&gt;"), 5)
            self.assertNotIn("&#124;", line)
            self.assertEqual(line.count("&lt;img&gt;   injected"), 5)
            self.assertNotIn("<img>", text)
            self.assertNotIn("\rinjected", text)

    def test_b62_plan_must_cover_every_workflow_job(self):
        import yaml
        root = PATH.parents[1] / "workflows"
        for workflow, plan_id in (("b62-padiem-chat-ci.yml", "registry-ci-plan"),
                                  ("b62-browser-qa-unified.yml", "plan")):
            jobs = yaml.safe_load((root / workflow).read_text(encoding="utf-8"))["jobs"]
            checks = [{"check_id": name, "selected": False, "reason": "scope",
                       "expected_instances": [str(i) for i in range(len(next(iter(job["strategy"]["matrix"].values()))))]
                       if "matrix" in job.get("strategy", {}) else ["0"]}
                      for name, job in jobs.items() if name != plan_id]
            identity = {**IDENTITY, "workflow": workflow}
            with self.subTest(workflow=workflow):
                self.assertEqual(module.verdict(module.rows_from_artifacts(
                    [record("plan", checks, workflow=workflow)], identity)), "skipped")
                self.assertEqual(module.verdict(module.rows_from_artifacts(
                    [record("plan", checks[:-1], workflow=workflow)], identity)), "incomplete")

    def test_malformed_artifact_fields_are_incomplete(self):
        good = {"check_id": "first", "selected": False, "reason": "scope"}
        self.assertEqual(module.verdict(module.rows_from_artifacts([record("plan", [good])], IDENTITY)), "skipped")
        for label, plan in (
            ("boolean schema", record("plan", [good], schema_version=True)),
            ("float schema", record("plan", [good], schema_version=1.0)),
            ("plan reason", record("plan", [{**good, "reason": "  "}])),
            ("plan extra", record("plan", [{**good, "extra": 1}])),
            ("document extra", record("plan", [good], extra=1)),
            ("instance whitespace", record("plan", [{**good, "expected_instances": [" "]}])),
            ("duplicate check", record("plan", [good, good])),
            ("wrong head", record("plan", [good], head_sha="b" * 40)),
            ("wrong attempt", record("plan", [good], run_attempt=1)),
            ("wrong repository", record("plan", [good], repository="other/repo")),
        ):
            with self.subTest(label=label):
                self.assertEqual(module.evidence_status(module.rows_from_artifacts([plan], IDENTITY)), "incomplete")

    def test_archive_redirect_never_forwards_authorization(self):
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as archive:
            archive.writestr("ci-gate-record.json", json.dumps({"ok": True}))
        redirect = urllib.error.HTTPError("https://api.github.com/", 302, "redirect",
                                         {"Location": "https://unit.blob.core.windows.net/file"}, None)
        opener = MagicMock()
        opener.open.side_effect = [redirect, io.BytesIO(data.getvalue())]
        with patch.dict(os.environ, {"GITHUB_TOKEN": "dummy"}), patch.object(
            module.urllib.request, "build_opener", return_value=opener
        ):
            self.assertEqual(module.download_artifact_json("owner/repo", 1), {"ok": True})
        first, second = (call.args[0] for call in opener.open.call_args_list)
        self.assertEqual(first.get_header("Authorization"), "Bearer dummy")
        self.assertIsNone(second.get_header("Authorization"))

    def test_archive_rejects_duplicate_keys_and_nonstandard_constants(self):
        for raw in ('{"x": 1, "x": 2}', '{"x": {"a": 1, "a": 2}}',
                    '{"x": NaN}', '{"x": Infinity}', '{"x": -Infinity}'):
            with self.subTest(raw=raw):
                data = io.BytesIO()
                with zipfile.ZipFile(data, "w") as archive:
                    archive.writestr("ci-gate-record.json", raw)
                opener = MagicMock()
                opener.open.return_value = io.BytesIO(data.getvalue())
                with patch.object(module.urllib.request, "build_opener", return_value=opener):
                    with self.assertRaises(ValueError):
                        module.download_artifact_json("owner/repo", 1)

    def test_archive_redirect_rejects_untrusted_host(self):
        redirect = urllib.error.HTTPError("https://api.github.com/", 302, "redirect",
                                         {"Location": "https://elsewhere.invalid/file"}, None)
        opener = MagicMock()
        opener.open.side_effect = redirect
        with patch.object(module.urllib.request, "build_opener", return_value=opener):
            with self.assertRaises(ValueError):
                module.download_artifact_json("owner/repo", 1)
        self.assertEqual(opener.open.call_count, 1)

    def test_plan_selection_is_joined_to_api_job_outcomes(self):
        workflow, docs, jobs = browser_fixture()
        docs[0]["checks"][1]["selected"] = False
        jobs[2]["conclusion"] = "skipped"
        identity = {**IDENTITY, "workflow": workflow}
        rows = module.reconcile_jobs(workflow, jobs, module.rows_from_artifacts(docs, identity))
        self.assertEqual(module.verdict(rows), "success")
        self.assertTrue(any(row.get("selected") is False for row in rows))
        self.assertTrue(any(row.get("selected") is True and row.get("conclusion") == "success" for row in rows))

    def test_missing_api_job_and_bad_identity_are_incomplete(self):
        workflow, docs, jobs = browser_fixture()
        identity = {**IDENTITY, "workflow": workflow}
        rows = module.reconcile_jobs(workflow, jobs[:-1], module.rows_from_artifacts(docs, identity))
        self.assertEqual(module.verdict(rows), "incomplete")
        docs[0]["head_sha"] = "b" * 40
        rows = module.reconcile_jobs(workflow, jobs, module.rows_from_artifacts(docs, identity))
        self.assertEqual(module.verdict(rows), "incomplete")

    def test_failed_matrix_instance_cannot_be_hidden(self):
        workflow = "b62-padiem-chat-ci.yml"
        names = module.JOB_NAMES[workflow]
        checks = [{"check_id": name, "selected": name == "b62-chat-pytest", "reason": "scope",
                   "expected_instances": [str(i) for i in range(len(expanded))]}
                  for name, expanded in names.items() if name != module.PLAN_JOBS[workflow]]
        identity = {**IDENTITY, "workflow": workflow}
        docs = [record("plan", checks, workflow=workflow)]
        jobs = [{"name": api, "status": "completed", "conclusion": "success" if name in ("registry-ci-plan", "b62-chat-pytest") else "skipped"}
                for name, expanded in names.items() for api in expanded]
        matrix = [job for job in jobs if job["name"] in names["b62-chat-pytest"]]
        matrix[1]["conclusion"] = "failure"
        rows = module.reconcile_jobs(workflow, jobs, module.rows_from_artifacts(docs, identity))
        self.assertEqual(module.verdict(rows), "failure")
        self.assertEqual(module.evidence_status(rows), "complete")
        jobs.remove(matrix[2])
        rows = module.reconcile_jobs(workflow, jobs, module.rows_from_artifacts(docs, identity))
        self.assertEqual(module.verdict(rows), "failure")
        self.assertEqual(module.evidence_status(rows), "incomplete")

    def test_result_artifacts_and_duplicate_plans_fail_closed(self):
        workflow, docs, jobs = browser_fixture(False)
        identity = {**IDENTITY, "workflow": workflow}
        result = record("result", [{"check_id": docs[0]["checks"][0]["check_id"], "result": "success", "instance": "0"}], workflow=workflow)
        for extra in (result, docs[0]):
            rows = module.reconcile_jobs(workflow, jobs, module.rows_from_artifacts(docs + [extra], identity))
            self.assertEqual(module.verdict(rows), "incomplete")

    def test_no_plan_fallback_preserves_original_job_rows(self):
        workflow = "b62-browser-qa-unified.yml"
        run = {"id": 123, "run_attempt": 2, "head_sha": IDENTITY["head_sha"],
               "pull_requests": [{"number": 12}], "status": "completed", "conclusion": "success"}
        jobs = [{"name": "one", "status": "completed", "conclusion": "success"},
                {"name": "two", "status": "completed", "conclusion": "skipped"}]
        def pages(path, key):
            return {"workflow_runs": [run], "jobs": jobs, "artifacts": []}[key]
        with patch.object(module, "WORKFLOWS", (workflow,)), patch.object(module, "fetch_pages", side_effect=pages):
            rows = module.snapshot("owner/repo", IDENTITY["head_sha"], 12)
        self.label_lookup.assert_not_called()
        self.assertEqual(rows, [
            {"workflow": workflow, "job": "workflow result", "selected": True, "status": "completed", "conclusion": "success", "run_id": 123, "attempt": 2},
            {"workflow": workflow, "job": "one", "selected": True, "status": "completed", "conclusion": "success", "reason": "", "run_id": 123, "attempt": 2},
            {"workflow": workflow, "job": "two", "selected": None, "status": "completed", "conclusion": "skipped", "reason": "skip reason not proven", "run_id": 123, "attempt": 2},
        ])
        self.assertEqual(module.verdict(rows), "incomplete")

    def test_timeouts_on_jobs_and_artifacts_fail_closed_without_leaks(self):
        workflow = "b62-browser-qa-unified.yml"
        run = {"id": 123, "run_attempt": 2, "head_sha": IDENTITY["head_sha"],
               "pull_requests": [{"number": 12}], "status": "completed", "conclusion": "success"}
        for endpoint in ("jobs", "artifacts"):
            def pages(path, key):
                if key == endpoint:
                    raise TimeoutError("secret timeout")
                return {"workflow_runs": [run], "jobs": [{"name": "failed", "status": "completed", "conclusion": "failure"}], "artifacts": []}[key]
            with self.subTest(endpoint=endpoint), patch.object(module, "WORKFLOWS", (workflow,)), patch.object(module, "fetch_pages", side_effect=pages):
                rows = module.snapshot("owner/repo", IDENTITY["head_sha"], 12)
                self.assertEqual(module.evidence_status(rows), "incomplete")
                self.assertNotIn("secret timeout", repr(rows))
                if endpoint == "artifacts":
                    self.assertEqual(module.verdict(rows), "failure")

    def test_artifact_list_absence_allows_job_fallback(self):
        with patch.object(module, "fetch_pages", return_value=[]):
            self.assertIsNone(module.artifact_documents("owner/repo", IDENTITY))

    def test_malformed_artifact_listing_is_not_proven_absence(self):
        for malformed in ({"id": 99}, {"name": None}, None):
            with self.subTest(entry=malformed), patch.object(module, "fetch_pages", return_value=[malformed]):
                with self.assertRaises(ValueError):
                    module.artifact_documents("owner/repo", IDENTITY)

    def test_incomplete_or_malformed_api_pages_are_rejected(self):
        for body in ({"total_count": 2, "jobs": [{"name": "one"}]},
                     {"total_count": True, "jobs": []}, {"jobs": []}):
            opener = MagicMock()
            opener.open.return_value = io.BytesIO(json.dumps(body).encode())
            with self.subTest(body=body), patch.object(module.urllib.request, "build_opener", return_value=opener):
                with self.assertRaises(ValueError):
                    module.fetch_pages("/example", "jobs")

    def test_available_artifacts_are_read_and_expired_evidence_is_incomplete(self):
        workflow, docs, jobs = browser_fixture()
        identity = {**IDENTITY, "workflow": workflow}
        listing = [{"name": "ci-gate-v1-plan-0-2", "id": 1, "expired": False}]
        with patch.object(module, "fetch_pages", return_value=listing), patch.object(
            module, "download_artifact_json", return_value=docs[0]
        ):
            read = module.artifact_documents("owner/repo", identity)
        self.assertEqual(module.verdict(module.reconcile_jobs(workflow, jobs, module.rows_from_artifacts(read, identity))), "success")
        listing[0]["expired"] = True
        with patch.object(module, "fetch_pages", return_value=listing), patch.object(
            module, "download_artifact_json", return_value=docs[0]
        ):
            read = module.artifact_documents("owner/repo", identity)
        self.assertEqual(module.verdict(module.reconcile_jobs(workflow, jobs, module.rows_from_artifacts(read, identity))), "incomplete")

    def test_old_attempt_artifacts_cannot_enable_successful_fallback(self):
        workflow = "b62-browser-qa-unified.yml"
        run = {"id": 123, "run_attempt": 2, "head_sha": IDENTITY["head_sha"],
               "pull_requests": [{"number": 12}], "status": "completed", "conclusion": "success"}
        def pages(path, key):
            if key == "workflow_runs":
                return [run]
            if key == "artifacts":
                return [{"name": "ci-gate-v1-plan-0-1", "id": 1, "expired": False}]
            return [{"name": "plan", "status": "completed", "conclusion": "success"}]
        with patch.object(module, "WORKFLOWS", (workflow,)), patch.object(module, "fetch_pages", side_effect=pages):
            rows = module.snapshot("owner/repo", IDENTITY["head_sha"], 12)
        self.assertEqual(module.verdict(rows), "incomplete")
        self.assertTrue(any(row.get("job") == "plan" for row in rows))

    def test_artifact_listing_error_preserves_failed_job(self):
        run = {"id": 123, "run_attempt": 1, "head_sha": IDENTITY["head_sha"],
               "pull_requests": [{"number": 12}], "status": "completed", "conclusion": "success"}
        def pages(path, key):
            if key == "workflow_runs":
                return [run]
            if key == "jobs":
                return [{"name": "failed job", "status": "completed", "conclusion": "failure"}]
            raise OSError("artifact listing failed")
        with patch.object(module, "WORKFLOWS", (module.WORKFLOWS[0],)), patch.object(module, "fetch_pages", side_effect=pages):
            rows = module.snapshot("owner/repo", IDENTITY["head_sha"], 12)
        self.assertEqual(module.verdict(rows), "failure")
        self.assertEqual(module.evidence_status(rows), "incomplete")
        self.assertTrue(any(row.get("job") == "failed job" for row in rows))

    def test_snapshot_prefers_artifacts(self):
        workflow, documents, jobs = browser_fixture(False)
        def pages(path, key):
            if key == "workflow_runs":
                return [{"id": 123, "run_attempt": 2, "head_sha": IDENTITY["head_sha"],
                         "pull_requests": [{"number": 12}], "status": "completed", "conclusion": "success"}]
            return jobs
        with patch.object(module, "WORKFLOWS", (workflow,)), patch.object(
            module, "fetch_pages", side_effect=pages
        ), patch.object(module, "artifact_documents", return_value=documents):
            rows = module.snapshot("owner/repo", IDENTITY["head_sha"], 12)
        self.assertEqual(module.verdict(rows), "success")
        self.assertTrue(any(row.get("selected") is False and row.get("reason") == "scope" for row in rows))

    def test_artifact_can_prove_pr_when_run_association_is_empty(self):
        workflow, documents, jobs = browser_fixture(False)
        run = {"id": 123, "run_attempt": 2, "head_sha": IDENTITY["head_sha"],
               "pull_requests": [], "status": "completed", "conclusion": "success"}
        def pages(path, key):
            return [run] if key == "workflow_runs" else jobs
        with patch.object(module, "WORKFLOWS", (workflow,)), patch.object(
            module, "fetch_pages", side_effect=pages
        ), patch.object(module, "artifact_documents", return_value=documents):
            rows = module.snapshot("owner/repo", IDENTITY["head_sha"], 12)
        self.assertEqual(module.verdict(rows), "success")

    def test_another_pr_cannot_be_proved_by_the_wrong_artifact(self):
        identity = {**IDENTITY, "workflow": module.WORKFLOWS[0], "pr_number": 99}
        plan = {"schema_version": 1, "kind": "plan", **identity,
                "checks": [{"check_id": "first", "selected": False, "reason": "scope"}]}
        run = {"id": 123, "run_attempt": 2, "head_sha": IDENTITY["head_sha"],
               "pull_requests": [], "status": "completed", "conclusion": "success"}
        with patch.object(module, "WORKFLOWS", (module.WORKFLOWS[0],)), patch.object(
            module, "fetch_pages", return_value=[run]
        ), patch.object(module, "artifact_documents", return_value=[plan]):
            rows = module.snapshot("owner/repo", IDENTITY["head_sha"], 12)
        self.assertEqual(module.verdict(rows), "incomplete")

    def test_malformed_other_pr_plan_cannot_hide_newer_run(self):
        workflow = "b62-browser-qa-unified.yml"
        older = {"id": 122, "run_attempt": 1, "head_sha": IDENTITY["head_sha"],
                 "pull_requests": [{"number": 12}], "status": "completed", "conclusion": "success"}
        newer = {"id": 123, "run_attempt": 2, "head_sha": IDENTITY["head_sha"],
                 "pull_requests": [], "status": "completed", "conclusion": "success"}
        malformed = record("plan", [], workflow=workflow, pr_number=99, extra="not allowed")
        with patch.object(module, "WORKFLOWS", (workflow,)), patch.object(
            module, "fetch_pages", side_effect=lambda path, key: [older, newer] if key == "workflow_runs" else []
        ), patch.object(module, "artifact_documents", return_value=[malformed]):
            rows = module.snapshot("owner/repo", IDENTITY["head_sha"], 12)
        self.assertEqual(module.verdict(rows), "incomplete")
        self.assertFalse(any(row.get("run_id") == 122 for row in rows))

    def test_newer_unassociated_run_cannot_be_hidden_by_older_success(self):
        older = {"id": 122, "run_attempt": 1, "head_sha": IDENTITY["head_sha"],
                 "pull_requests": [{"number": 12}], "status": "completed", "conclusion": "success"}
        newer = {"id": 123, "run_attempt": 1, "head_sha": IDENTITY["head_sha"],
                 "pull_requests": [], "status": "in_progress", "conclusion": None}
        def pages(path, key):
            return [older, newer] if key == "workflow_runs" else [
                {"name": "first", "status": "completed", "conclusion": "success"}]
        with patch.object(module, "WORKFLOWS", (module.WORKFLOWS[0],)), patch.object(
            module, "fetch_pages", side_effect=pages
        ), patch.object(module, "artifact_documents", return_value=None):
            rows = module.snapshot("owner/repo", IDENTITY["head_sha"], 12)
        self.assertEqual(module.verdict(rows), "incomplete")


class BrowserPlanLabelsTest(unittest.TestCase):
    def observe(self, label_names=(), *, conclusion="success", api_error=None, pr_overrides=None):
        workflow, documents, jobs = browser_fixture()
        for job in jobs:
            if job["name"] != "plan":
                job["conclusion"] = conclusion
        run = {"id": 123, "run_attempt": 2, "head_sha": IDENTITY["head_sha"],
               "pull_requests": [{"number": 12}], "status": "completed", "conclusion": "success"}
        pr_data = {"number": 12, "head": {"sha": IDENTITY["head_sha"]},
                   "labels": [{"name": name} for name in label_names], **(pr_overrides or {})}
        opener = MagicMock()

        def get_pr(request, *, timeout):
            self.assertEqual(request.full_url, "https://api.github.com/repos/owner/repo/pulls/12")
            self.assertEqual(request.get_header("Authorization"), "Bearer dummy-credential")
            if api_error is not None:
                raise api_error
            return io.BytesIO(json.dumps(pr_data).encode())

        opener.open.side_effect = get_pr
        with patch.object(module, "WORKFLOWS", (workflow,)), patch.object(
            module, "fetch_pages", side_effect=lambda path, key: [run] if key == "workflow_runs" else jobs
        ), patch.object(module, "artifact_documents", return_value=documents), patch.dict(
            os.environ, {"GITHUB_TOKEN": "dummy-credential"}
        ), patch.object(module.urllib.request, "build_opener", return_value=opener):
            rows = module.snapshot("owner/repo", IDENTITY["head_sha"], 12)
        return rows, opener.open

    def test_move_only_label_proves_browser_groups_unselected(self):
        for label in ("move-only", "MOVE-ONLY"):
            with self.subTest(label=label):
                rows, lookup = self.observe(("other", label), conclusion="skipped")
                groups = [row for row in rows if row.get("job") in module.EXPECTED_JOBS["b62-browser-qa-unified.yml"]]
                self.assertEqual(len(groups), 5)
                self.assertTrue(all(row["selected"] is False and "move-only" in row["reason"] for row in groups))
                self.assertEqual(module.evidence_status(rows), "complete")
                lookup.assert_called_once()

    def test_no_move_only_label_keeps_path_selection(self):
        for labels in ((), ("other", "not-move-only")):
            with self.subTest(labels=labels):
                rows, lookup = self.observe(labels)
                self.assertEqual(module.verdict(rows), "success")
                self.assertEqual(sum(row.get("selection_reason") == "scope" for row in rows), 5)
                lookup.assert_called_once()

    def test_label_api_failure_is_incomplete_without_disclosing_error(self):
        rows, lookup = self.observe(api_error=OSError("dummy-credential"))
        self.assertEqual(module.verdict(rows), "incomplete")
        self.assertNotIn("dummy-credential", repr(rows))
        self.assertTrue(any(row.get("reason") == "PR label evidence unavailable" for row in rows))
        lookup.assert_called_once()

    def test_invalid_pr_label_evidence_is_incomplete(self):
        for payload in ({"labels": None}, {"labels": [{}]}, {"number": 99}, {"head": {"sha": "wrong"}}):
            with self.subTest(payload=payload):
                rows, lookup = self.observe(pr_overrides=payload)
                self.assertEqual(module.verdict(rows), "incomplete")
                lookup.assert_called_once()

    def test_move_only_label_does_not_hide_conflicting_api_results(self):
        rows, _ = self.observe(("move-only",))
        self.assertEqual(module.verdict(rows), "incomplete")
        rows, _ = self.observe(("move-only",), conclusion="failure")
        self.assertEqual(module.verdict(rows), "failure")
        self.assertEqual(module.evidence_status(rows), "incomplete")


if __name__ == "__main__":
    unittest.main()
