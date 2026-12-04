"""Read-only completed-run diagnostics must not alter the protected B54 gate."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WATCHER = ROOT / ".github/workflows/b54-engine-deploy-gate-completed-diagnostics.yml"
PARSER = ROOT / ".github/scripts/b54_engine_gate_diagnostics.py"
GATE = ROOT / ".github/workflows/b54-engine-production-deploy-gate.yml"
SHA = "d7aa573d6d79781a008813082baa40cc54f788d4"
JOBS = ("deploy-production-engine", "smoke-idempotency", "rollback-production-engine")

spec = importlib.util.spec_from_file_location("b54_gate_diag", PARSER)
assert spec is not None and spec.loader is not None
diag = importlib.util.module_from_spec(spec)
spec.loader.exec_module(diag)


def watcher():
    return yaml.safe_load(WATCHER.read_text(encoding="utf-8"))


def report(payload, result="failure", attempt=1, sha=SHA):
    return diag.render(payload, run_id=47027603192, attempt=attempt,
                       run_conclusion=result, head_sha=sha)


def test_watcher_triggers_only_on_completed_engine_gate():
    source = watcher()
    event = source.get("on", source.get(True))
    assert event == {"workflow_run": {
        "workflows": ["B54 Engine Production Deploy Gate"],
        "types": ["completed"]}}
    assert source["permissions"] == {"actions": "read"}
    assert len(source["jobs"]) == 1


def test_watcher_cannot_deploy_or_approve():
    source = watcher()
    job = next(iter(source["jobs"].values()))
    assert job["runs-on"] == "ubuntu-latest"
    assert job["timeout-minutes"] <= 5
    assert "environment" not in job
    assert "permissions" not in job
    assert "needs" not in job
    raw = WATCHER.read_text(encoding="utf-8")
    for forbidden in ("secrets.", "actions/checkout", "workflow_dispatch:",
                      "pywrangler deploy", "wrangler rollback", "npx wrangler",
                      "gh workflow run", "git push", "curl -X POST", "curl -X PUT"):
        assert forbidden not in raw
    assert "GITHUB_STEP_SUMMARY" in raw


def test_exact_attempt_jobs_api_and_trusted_parser():
    steps = next(iter(watcher()["jobs"].values()))["steps"]
    assert [item["name"] for item in steps] == [
        "Record completed run and source revision",
        "Read jobs and steps for original run attempt",
        "Read trusted parser from current default-branch commit",
        "Summarize original jobs, steps, attempt and SHA",
    ]
    api = steps[1]["run"]
    assert "gh api --paginate --slurp" in api
    assert "/attempts/" + chr(36) + "{B54_SOURCE_ATTEMPT}/jobs?per_page=100" in api
    assert "JOBS_API_UNAVAILABLE" in api
    assert steps[1]["env"]["GH_TOKEN"] == chr(36) + "{{ github.token }}"
    retrieve = steps[2]["run"]
    assert "raw.githubusercontent.com/" + chr(36) + "{GITHUB_REPOSITORY}/" + chr(36) + "{GITHUB_SHA}" in retrieve
    assert "b54_engine_gate_diagnostics.py" in retrieve
    assert "TRUSTED_PARSER_UNAVAILABLE" in retrieve
    assert "python3" in steps[3]["run"]
    assert "--attempt" in steps[3]["run"]
    assert "--head-sha" in steps[3]["run"]


def test_original_gate_retains_three_jobs_protection_and_mutex():
    gate = yaml.safe_load(GATE.read_text(encoding="utf-8"))
    assert set(gate["jobs"]) == set(JOBS)
    assert gate["permissions"] == {"contents": "read"}
    assert gate["concurrency"] == {
        "group": "b54-engine-production-deploy-gate",
        "cancel-in-progress": False, "queue": "max"}
    for name in JOBS:
        assert gate["jobs"][name]["environment"] == "production"
    assert gate["jobs"]["smoke-idempotency"]["needs"] == "deploy-production-engine"


def test_fail_step_matches_december_run():
    data = {"total_count": 3, "jobs": [
        {"id": 1, "name": "deploy-production-engine", "conclusion": "failure",
         "started_at": "2026-12-03T03:26:06Z",
         "steps": [{"name": "Checkout exact target SHA", "conclusion": "success"},
                   {"name": "Deploy engine to production", "conclusion": "failure"}]},
        {"id": 2, "name": "smoke-idempotency", "conclusion": "skipped"},
        {"id": 3, "name": "rollback-production-engine", "conclusion": "skipped"}]}
    lines = report(data)
    assert "B54_GATE_RUN_ID=47027603192" in lines
    assert "B54_GATE_ATTEMPT=1" in lines
    assert "B54_GATE_TARGET_SHA=" + SHA in lines
    assert "B54_GATE_SHA_SOURCE=WORKFLOW_RUN_HEAD_SHA_NOT_VERIFIED_DISPATCH_INPUT" in lines
    assert "B54_GATE_JOB_DEPLOY_PRODUCTION_ENGINE=failure" in lines
    assert ("B54_GATE_FAILURE=job:deploy-production-engine "
            "step:Deploy_engine_to_production reason:STEP_FAILURE") in lines


def test_success_does_not_invent_a_failure():
    data = {"jobs": [
        {"name": "deploy-production-engine", "conclusion": "success"},
        {"name": "smoke-idempotency", "conclusion": "success"},
        {"name": "rollback-production-engine", "conclusion": "skipped"}]}
    lines = report(data, result="success", attempt=2)
    assert "B54_GATE_ATTEMPT=2" in lines
    assert "B54_GATE_FAILURE=NONE" in lines


def test_no_job_started_and_missing_api_results_are_explicit():
    assert "reason:RUN_WITHOUT_JOBS" in report({"total_count": 0, "jobs": []})[-1]
    assert "reason:JOBS_API_INCOMPLETE" in report({"total_count": 3, "jobs": []})[-1]
    for bad in (None, {}, [], [{"jobs": 1}], {"jobs": [None]}):
        lines = report(bad)
        assert "B54_GATE_JOBS=UNAVAILABLE" in lines
        assert "reason:JOBS_API_INVALID" in lines[-1]


@pytest.mark.parametrize("started,expected", [
    (None, "JOB_NOT_STARTED"),
    ("2026-12-03T00:00:00Z", "JOB_WITHOUT_FAILED_STEP")])
def test_failed_job_without_failed_step_reports_observed_state(started, expected):
    lines = report({"jobs": [
        {"name": "deploy-production-engine", "conclusion": "failure",
         "started_at": started, "steps": []}]})
    assert "reason:" + expected in "\n".join(lines)


def test_pagination_and_duplicate_job_ids():
    pages = [
        {"total_count": 3, "jobs": [
            {"id": 1, "name": "deploy-production-engine", "conclusion": "success"},
            {"id": 2, "name": "smoke-idempotency", "conclusion": "success"}]},
        {"total_count": 3, "jobs": [
            {"id": 2, "name": "smoke-idempotency", "conclusion": "success"},
            {"id": 3, "name": "rollback-production-engine", "conclusion": "failure",
             "started_at": "yes", "steps": [
                 {"name": "Rollback engine worker to previous version",
                  "conclusion": "failure"}]}]}]
    lines = report(pages)
    assert "B54_GATE_JOB_COUNT=3" in lines
    assert "step:Rollback_engine_worker_to_previous_version" in "\n".join(lines)


def test_untrusted_api_metadata_cannot_leak_values():
    secret_shaped = "DO_NOT_PUBLISH_VALUE"
    lines = report({"jobs": [
        {"name": "deploy-production-engine", "conclusion": "failure",
         "started_at": "yes", "private": secret_shaped,
         "steps": [{"name": "private=" + secret_shaped + chr(36),
                    "conclusion": "failure"}]}]}, sha="broken-" + secret_shaped)
    assert "B54_GATE_TARGET_SHA=INVALID" in lines
    assert "step:UNRECORDED reason:STEP_FAILURE" in "\n".join(lines)
    assert secret_shaped not in "\n".join(lines)


def test_render_writes_summary_without_mutation(tmp_path, monkeypatch):
    input_file = tmp_path / "jobs.json"
    input_file.write_text(json.dumps({"jobs": [
        {"name": "deploy-production-engine", "conclusion": "success"},
        {"name": "smoke-idempotency", "conclusion": "success"},
        {"name": "rollback-production-engine", "conclusion": "skipped"}]}),
        encoding="utf-8")
    summary = tmp_path / "summary.txt"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    assert diag.main([
        "--jobs", str(input_file), "--run-id", "47264676082",
        "--attempt", "1", "--conclusion", "success", "--head-sha", SHA]) == 0
    text = summary.read_text(encoding="utf-8")
    assert "B54_GATE_RUN_ID=47264676082" in text
    assert "B54_GATE_FAILURE=NONE" in text


def test_missing_job_api_file_fails_loudly(tmp_path, monkeypatch):
    summary = tmp_path / "summary.txt"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    assert diag.main([
        "--jobs", str(tmp_path / "absent.json"), "--run-id", "47027603192",
        "--attempt", "1", "--conclusion", "failure", "--head-sha", SHA]) == 1
    assert "B54_GATE_JOBS=UNAVAILABLE" in summary.read_text(encoding="utf-8")

@pytest.mark.parametrize("run_id,attempt", [(0, 1), (1, 0), (-1, 1)])
def test_rejects_invalid_run_identifiers(run_id, attempt):
    with pytest.raises(ValueError):
        diag.render({"jobs": []}, run_id=run_id, attempt=attempt,
                    run_conclusion="failure", head_sha=SHA)
