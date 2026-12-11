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


# --- #9770 step 1: the cancellation rule now covers every workflow file ---
#
# Rule (docs/CI-IMPROVEMENT-MEASUREMENT-DESIGN-9770-2026-12-11.md §4.5):
# - every workflow declares a top-level concurrency group;
# - a pull_request workflow either cancels superseded runs (per-PR group),
#   cancels only its pull_request runs (per-PR group + serial group for other
#   events), or is a classified serial gate in SERIAL_GATE_ALLOWLIST below;
# - a new workflow file that omits the rule fails here because it is in
#   neither allowlist. Existing serial gates stay serial: classifying a new
#   gate means adding its file name to the allowlist in a reviewed change.
WORKFLOWS_DIR = ROOT / ".github" / "workflows"

NO_CONCURRENCY_ALLOWLIST = frozenset({
    "audit-cloudflare-pages-credentials.yml",
    "b14-ledger-d1-provision-gate.yml",
    "b54-engine-d1-0009-0013-readonly.yml",
    "b54-engine-d1-provision-gate.yml",
    "b54-engine-deploy-gate-completed-diagnostics.yml",
    "b54-engine-drive-s4-readonly-gate.yml",
    "b54-engine-production-smoke-only-gate.yml",
    "b62-chat-staging-deploy.yml",
    "b62-mobile-touch-hosted-fallback.yml",
    "b64-d1-provision-gate.yml",
    "cloudflare-r2-readonly-auth-probe.yml",
    "padiem-live-scenario-simulation.yml",
    "validate-portfolio-console-pr-434.yml",
})

SERIAL_GATE_ALLOWLIST = frozenset({
    "b14-agnes-production-smoke.yml",
    "b14-candidate-live-smoke.yml",
    "b14-exlab-live-oneshot.yml",
    "b14-gemini-live-oneshot.yml",
    "b14-gemini-served-version-readonly.yml",
    "b14-model-evaluation-live.yml",
    "b54-calendar-authority-provision-gate.yml",
    "b54-calendar-grant-seed-gate.yml",
    "b54-calendar-production-readiness-preflight.yml",
    "b54-calendar-read-production-canary.yml",
    "b54-claw-502-retained-telemetry-readonly.yml",
    "b54-claw-history-014-015-apply-gate.yml",
    "b54-claw-history-014-015-readonly.yml",
    "b54-cloudflare-zone-route-readonly-probe.yml",
    "b54-control-plane-identity-production-redeploy.yml",
    "b54-drive-grant-d1-readonly-attestation.yml",
    "b54-drive-read-production-canary.yml",
    "b54-drive-runtime-retained-telemetry-readonly.yml",
    "b54-engine-a6-readonly-attestation.yml",
    "b54-engine-a7-admission-readonly.yml",
    "b54-engine-a7-authenticated-user-canary.yml",
    "b54-engine-a7-cp-admission-production-activation.yml",
    "b54-engine-caller-authority-readonly-gate.yml",
    "b54-engine-caller-credential-regeneration-gate.yml",
    "b54-engine-caller-registry-base-v1-b54-kagent-removal-gate.yml",
    "b54-engine-caller-registry-overlay-rotation-gate.yml",
    "b54-engine-caller-registry-v1-provision-gate.yml",
    "b54-engine-credential-equivalence-diagnostic-gate.yml",
    "b54-engine-e9-shared-runtime-readonly.yml",
    "b54-engine-google-oauth-binding-readonly.yml",
    "b54-engine-same-process-write-auth-diagnostic-gate.yml",
    "b54-gcp-seoul-n2-live-probe-gate.yml",
    "b54-gmail-grant-d1-readonly-preflight.yml",
    "b54-gmail-read-production-canary.yml",
    "b54-google-oauth-edge-origin-reconciliation.yml",
    "b54-google-oauth-edge-production-redeploy.yml",
    "b54-google-oauth-private-workers-production-activation.yml",
    "b54-google-oauth-production-gate.yml",
    "b54-google-oauth-readonly-main-audit.yml",
    "b54-google-oauth-state-production-redeploy.yml",
    "b54-local-agent-ingress-remediation-redeploy.yml",
    "b54-local-agent-public-ingress-activation.yml",
    "b54-local-agent-public-ingress-gate.yml",
    "b54-slack-grant-seed-gate.yml",
    "b54-slack-production-readiness-preflight.yml",
    "b54-slack-read-production-canary.yml",
    "b54-telegram-authority-provision-gate.yml",
    "b54-telegram-grant-seed-gate.yml",
    "b54-telegram-production-readiness-preflight.yml",
    "b54-telegram-read-production-canary.yml",
    "b54-vercel-parser-live-probe-gate.yml",
    "b60-production-deploy.yml",
    "b62-auth-d1-migration-012-gate.yml",
    "b62-b66-e2e-skill-provision-gate.yml",
    "b62-chat-quota-snapshot-readonly.yml",
    "b62-claw-d1-migration-008-gate.yml",
    "b62-claw-d1-migration-040-gate.yml",
    "b62-claw-d1-migration-054-gate.yml",
    "b62-claw-live-config-activation-gate.yml",
    "b62-claw-mesh-d1-migration-048-gate.yml",
    "b62-claw-mesh-d1-migration-049-gate.yml",
    "b62-claw-production-smoke-gate.yml",
    "b62-d1-migrate-gate.yml",
    "b62-d1-migration-062-gate.yml",
    "b62-d1-migration-081-gate.yml",
    "b62-google-auth-activation-gate.yml",
    "b62-google-auth-production-activation-gate.yml",
    "b62-identity-shadow-d1-readonly-diagnostic.yml",
    "b62-live-logout-reuse-check.yml",
    "b62-live-long-context-canary.yml",
    "b62-p01-sse-immutable-forensic.yml",
    "b62-password-auth-fast-production-activation.yml",
    "b62-password-identity-production-activation.yml",
    "b62-production-code-deploy-gate.yml",
    "b62-public-origin-migration-gate.yml",
    "b62-script-lineage-comparator.yml",
    "b62-worker-tail-readonly.yml",
    "b62-workspace-r2-binding-gate.yml",
    "b64-cloudflare-zone-route-readonly-probe.yml",
    "b66-3396-cgi-two-browser-readonly.yml",
    "b66-cgi-final-handoff-smoke.yml",
    "b66-cgi-partial-live-canary.yml",
    "b66-neutral-pages-beta.yml",
    "b66-pdf-renderer-production-gate.yml",
    "b67-drive-case-folder-d1-readonly-gate.yml",
    "chat-com2-cutover-gate.yml",
    "connector-lane-watch.yml",
    "hark-web-first-runtime-activation.yml",
    "ops-readonly-status.yml",
    "padiem-auth-deploy-gate.yml",
    "padiem-auth-domain-gate.yml",
    "padiem-auth-update-gate.yml",
    "padiem-voice-mode1-production-release.yml",
    "pc-connector-canary.yml",
})


def _workflow_files():
    return sorted(
        p for p in WORKFLOWS_DIR.iterdir() if p.suffix in (".yml", ".yaml")
    )


def _cancel_kind(value):
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, str) and "github.event_name == 'pull_request'" in value:
        return "pr-expression"
    return "other"


def _group_is_pr_scoped(group: str) -> bool:
    return (
        "pull_request.number" in group
        or "format('pr-" in group
        or 'format("pr-' in group
        or "github.ref" in group
    )


def test_all_workflows_declare_concurrency() -> None:
    offenders = []
    for path in _workflow_files():
        if path.name in NO_CONCURRENCY_ALLOWLIST:
            continue
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        concurrency = data.get("concurrency")
        if not isinstance(concurrency, dict) or not str(
            concurrency.get("group") or ""
        ):
            offenders.append(path.name)
    assert not offenders, offenders


def test_concurrency_allowlists_still_match_files() -> None:
    present = {p.name for p in _workflow_files()}
    assert NO_CONCURRENCY_ALLOWLIST <= present
    assert SERIAL_GATE_ALLOWLIST <= present


def test_pull_request_workflows_declare_a_cancellation_choice() -> None:
    offenders = []
    for path in _workflow_files():
        if path.name in NO_CONCURRENCY_ALLOWLIST:
            continue
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if "pull_request" not in _triggers(data):
            continue
        concurrency = data.get("concurrency") or {}
        group = str(concurrency.get("group") or "")
        kind = _cancel_kind(concurrency.get("cancel-in-progress"))
        if kind == "false" and path.name not in SERIAL_GATE_ALLOWLIST:
            offenders.append(f"{path.name}: serial gate not classified")
        elif kind == "other":
            offenders.append(f"{path.name}: cancel-in-progress not declared")
        elif kind in ("true", "pr-expression") and not _group_is_pr_scoped(group):
            offenders.append(f"{path.name}: group is not PR-scoped")
    assert not offenders, offenders
