"""CI queue incident 2026-11-12 — PR checks keep their own concurrency group.

A single fixed concurrency group on the B62 Cloudflare mock deploy workflow let
one queued main-push run (43094998096, pending since 20:16 UTC) hold every PR's
mock deploy check: PR #7514's run 43095603147 waited behind it. Three other
PR-triggered read-only checks carried the same fixed-group shape (quote URL
activation preflight, live content marker probe, Gmail post-seed attestation).

The rule pinned for the corrected workflows:
- pull_request runs use a per-PR group (the PR number is in the group),
- a superseded PR run is cancelled (cancel-in-progress is on for PR runs),
- push/dispatch runs keep the one shared serial group, so the deploy/ops
  protection window those workflows exist for is unchanged.
"""
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]

#: workflow file -> the shared serial group kept for push/dispatch runs
CASES = {
    "b62-cloudflare-worker-deploy.yml": "b62-cloudflare-mock-deploy",
    "b62-b66-quote-url-activation-gate.yml": "b62-b66-quote-url-activation-gate",
    "b62-live-content-marker-gate.yml": "b62-live-content-marker-gate",
    "b54-gmail-postseed-readonly-attestation.yml": "b54-gmail-postseed-readonly-attestation",
}


def _load(name: str) -> dict:
    text = (ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8")
    return yaml.safe_load(text)


def _triggers(workflow: dict) -> dict:
    # PyYAML reads the bare `on:` key as boolean True (YAML 1.1).
    return workflow.get("on", workflow.get(True))


def test_pr_checks_use_a_per_pr_group_and_cancel_superseded_runs() -> None:
    for name, serial_group in CASES.items():
        concurrency = _load(name)["concurrency"]
        group = concurrency["group"]
        assert "github.event_name == 'pull_request'" in group, name
        assert "github.event.pull_request.number" in group, name
        assert group.endswith("'" + serial_group + "' }}"), name
        assert concurrency["cancel-in-progress"] == "${{ github.event_name == 'pull_request' }}", name


def test_the_corrected_workflows_still_trigger_on_pull_request() -> None:
    for name in CASES:
        assert "pull_request" in _triggers(_load(name)), name


#: PR-only checks: one run per head commit, superseded PR runs cancelled.
PR_ONLY_CASES = {
    "ci-impact-observation.yml": "ci-impact-observation",
    "tier-limit-guard.yml": "tier-limit-guard",
}


def test_pr_only_checks_cancel_superseded_runs() -> None:
    for name, prefix in PR_ONLY_CASES.items():
        concurrency = _load(name)["concurrency"]
        group = concurrency["group"]
        assert group.startswith(prefix + "-"), name
        assert "github.event.pull_request.number" in group, name
        assert concurrency["cancel-in-progress"] is True, name


#: Heavy PR workflows: drafts skip them, ready_for_review starts them.
DRAFT_GUARD = "github.event_name != 'pull_request' || github.event.pull_request.draft == false"
READY_ONLY_CASES = {
    "b62-padiem-chat-ci.yml": [
        "registry-ci-plan",
        "b62-worker-suite",
        "b14-multimodal-test",
        "b62-date-golden-contract",
        "b62-test",
    ],
    "b62-browser-qa-unified.yml": ["plan"],
}


def _job_block(source: str, name: str) -> str:
    start = re.search(r"^  " + re.escape(name) + r":\n", source, re.M)
    assert start, name
    rest = source[start.end():]
    end = re.search(r"^  [a-z][\w-]*:|^[a-zA-Z]", rest, re.M)
    return rest[: end.start()] if end else rest


def test_heavy_pr_workflows_run_only_for_ready_prs() -> None:
    for name, gated_jobs in READY_ONLY_CASES.items():
        data = _load(name)
        triggers = _triggers(data)
        types = triggers["pull_request"]["types"]
        assert "ready_for_review" in types, name
        source = (ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8")
        for job_name in gated_jobs:
            block = _job_block(source, job_name)
            job_if = re.search(r"^    if: (.*)$", block, re.M)
            assert job_if, f"{name}:{job_name} has no job-level if"
            assert DRAFT_GUARD in job_if.group(1), f"{name}:{job_name}"


def test_heavy_pr_workflows_keep_their_non_pr_triggers() -> None:
    chat = _triggers(_load("b62-padiem-chat-ci.yml"))
    assert chat["push"]["branches"] == ["main"]
    assert "schedule" in chat
    assert "workflow_dispatch" in chat
    browser = _triggers(_load("b62-browser-qa-unified.yml"))
    assert "push" not in browser
    assert "schedule" not in browser
    assert "workflow_dispatch" in browser


def test_pr_only_checks_do_not_rerun_the_same_commit_on_ready_for_review() -> None:
    # A draft -> ready conversion keeps the head commit, so a ready_for_review
    # trigger repeats work already done for that commit at opened/synchronize.
    for name in PR_ONLY_CASES:
        triggers = _triggers(_load(name))
        assert "pull_request" in triggers, name
        types = (triggers["pull_request"] or {}).get("types") or []
        assert "ready_for_review" not in types, name
