"""Offline regression tests for diagnostics INSIDE three protected Engine jobs."""
from __future__ import annotations

import re
from pathlib import Path
import shutil
import subprocess
import sys

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "b54-engine-production-deploy-gate.yml"
THREE_JOBS = {
    "deploy-production-engine": "deploy",
    "smoke-idempotency": "smoke",
    "rollback-production-engine": "rollback",
}
SHA = "d7aa573d6d79781a008813082baa40cc54f788d4"


def _gate():
    source = WORKFLOW.read_text(encoding="utf-8")
    parsed = yaml.safe_load(source)
    assert isinstance(parsed, dict)
    return parsed, source


def _steps(job: str):
    parsed, _ = _gate()
    return parsed["jobs"][job]["steps"]


def test_only_the_three_original_jobs_remain():
    parsed, text = _gate()
    assert set(parsed["jobs"]) == set(THREE_JOBS)
    assert "  diagnostic-dispatch:" not in text
    assert "  diagnostic-outcome:" not in text
    assert parsed["permissions"] == {"contents": "read"}
    assert parsed["concurrency"] == {
        "group": "b54-engine-production-deploy-gate",
        "cancel-in-progress": False,
        "queue": "max",
    }


def test_workflow_dispatch_inputs_keep_reviewed_contract():
    parsed, _ = _gate()
    events = parsed.get("on", parsed.get(True))
    assert set(events) == {"workflow_dispatch"}
    inputs = events["workflow_dispatch"]["inputs"]
    assert set(inputs) == {"target_sha", "confirmation", "rollback_version_id"}
    assert inputs["target_sha"]["required"] is True
    assert inputs["confirmation"]["required"] is True
    assert inputs["rollback_version_id"]["required"] is False

def test_first_deploy_step_reports_safe_target_before_checkout():
    steps = _steps("deploy-production-engine")
    assert steps[0]["name"] == "Record engine gate start before checkout"
    assert steps[1]["name"] == "Checkout exact target SHA"
    first = steps[0]["run"]
    assert first.startswith("set -euo pipefail\n")
    for key in ("B54_GATE_STARTED=YES", "B54_GATE_TARGET_SHA=", "B54_GATE_REQUEST_MODE=",
                "GITHUB_STEP_SUMMARY", "B54_GATE_PROTECTED_APPROVAL=UNCHANGED"):
        assert key in first
    assert "[0-9a-f]{40}" in first
    assert "secrets." not in first


@pytest.mark.parametrize("job,prefix", THREE_JOBS.items())
def test_last_step_is_always_diagnostic_with_no_privilege_changes(job, prefix):
    parsed, _ = _gate()
    steps = parsed["jobs"][job]["steps"]
    last = steps[-1]
    assert last["name"] == f"Summarize {prefix} gate outcome"
    assert last["if"] == "always()"
    assert "GITHUB_STEP_SUMMARY" in last["run"]
    assert "B54_GATE_FAILURE_STEP=" in last["run"]
    assert "B54_GATE_JOB_RESULT=" in last["run"]
    assert "B54_JOB_RESULT" in last["env"]
    assert "secrets." not in last["run"]
    assert "permissions" not in parsed["jobs"][job]
    assert parsed["jobs"][job]["environment"] == "production"


@pytest.mark.parametrize("job,prefix", THREE_JOBS.items())
def test_every_original_step_has_unique_recorded_outcome(job, prefix):
    steps = _steps(job)
    summary = steps[-1]["run"]
    recorded = steps[:-1]
    ids = [step.get("id") for step in recorded]
    assert all(isinstance(value, str) for value in ids)
    assert len(ids) == len(set(ids))
    assert all(value.startswith("b54_" + prefix + "_") for value in ids)
    for value in ids:
        assert "${{ steps." + value + ".outcome }}" in summary
    assert "outcome" in summary and 'if [ "${outcome}" = "failure" ]' in summary
    assert 'if [ "${B54_JOB_RESULT}" != "success" ]' in summary


def test_preserves_rollback_anchor_deploy_and_existing_safety_checks():
    parsed, _ = _gate()
    steps = _steps("deploy-production-engine")
    names = [step["name"] for step in steps]
    assert names.index("Pre-deploy canonical served-version rollback anchor") < names.index(
        "Publish the pre-mutation rollback anchor artifact (hard deploy precondition)"
    ) < names.index("Deploy engine to production")
    assert names.index("Post-deploy served-version secret guard") < names.index("Post-deploy smoke")
    assert names.index("Post-deploy smoke") < names.index(
        "Publish the bounded run-outcome evidence artifact")
    assert parsed["jobs"]["smoke-idempotency"]["needs"] == "deploy-production-engine"
    assert parsed["jobs"]["deploy-production-engine"]["if"] == (
        "github.event.inputs.confirmation == 'DEPLOY_B54_ENGINE_FROM_EXACT_MAIN'")
    assert parsed["jobs"]["rollback-production-engine"]["if"] == (
        "github.event.inputs.confirmation == 'ROLLBACK_B54_ENGINE_TO_PREVIOUS_VERSION'")
    original_deploy = next(s for s in steps if s["name"] == "Deploy engine to production")
    assert "uv run pywrangler deploy --keep-vars" in original_deploy["run"]


def test_secret_values_still_never_appear_in_summary():
    deploy_steps = _steps("deploy-production-engine")
    presence = next(s for s in deploy_steps
                    if s["name"] == "Record protected credential presence (no values)")
    run = presence["run"]
    assert "B54_CREDENTIAL_" in run
    assert "state=SET" in run and "state=EMPTY" in run
    assert "GITHUB_STEP_SUMMARY" in run
    assert not any(word in run for word in ("cat /", "printenv", "env |"))
    for job in THREE_JOBS:
        summary = _steps(job)[-1]
        assert "GH_TOKEN" not in str(summary)
        assert "gh api" not in summary["run"]


@pytest.mark.skipif(sys.platform == "win32" or not shutil.which("bash"),
                    reason="Bash runtime check runs in Linux CI")
@pytest.mark.parametrize("job,prefix,failed_stage", (
    ("deploy-production-engine", "deploy", "Deploy_engine_to_production"),
    ("smoke-idempotency", "smoke", "Run_A10_continuation_fail_closed_smoke"),
    ("rollback-production-engine", "rollback", "Rollback_engine_worker_to_previous_version"),
))
def test_summary_identifies_failed_step_without_job_api(tmp_path, job, prefix, failed_stage):
    steps = _steps(job)
    original = steps[-1]["run"]
    values = {step["id"]: ("failure" if step["name"].replace("-", "_").replace(" ", "_")
                          == failed_stage else "success") for step in steps[:-1]}
    def replace(match):
        return values[match.group(1)]
    shell = re.sub(r"\$\{\{ steps\.(b54_[a-z]+_\d+)\.outcome \}\}", replace, original)
    assert "${{" not in shell
    summary_file = tmp_path / "summary.txt"
    env = {
        "B54_JOB_RESULT": "failure",
        "B54_TARGET_SHA": SHA,
        "GITHUB_STEP_SUMMARY": str(summary_file),
        "PATH": __import__("os").environ.get("PATH", ""),
    }
    run = subprocess.run(["bash", "-c", shell], text=True, capture_output=True, env=env)
    assert run.returncode == 0, run.stderr
    summary = summary_file.read_text(encoding="utf-8")
    assert "B54_GATE_JOB=" + job in summary
    assert "B54_GATE_FAILURE_STEP=" + failed_stage in summary
    assert "B54_GATE_TARGET_SHA=" + SHA in summary
