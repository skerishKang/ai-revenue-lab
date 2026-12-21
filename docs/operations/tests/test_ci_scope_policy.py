from __future__ import annotations

from copy import deepcopy
import json
import subprocess
from fnmatch import fnmatchcase
from pathlib import Path

import pytest
import yaml


REPO = Path(__file__).resolve().parents[3]
WORKFLOWS = REPO / ".github" / "workflows"


def test_b62_browser_qa_does_not_fan_out_for_tests_or_worker_entrypoint_only() -> None:
    """Browser QA should follow browser/runtime surfaces, not every Chat file.

    The B62 browser workflows run the ASGI app via uvicorn, not the Cloudflare
    Worker entrypoint. Test-file-only changes also cannot affect the rendered
    product. If a browser workflow keeps the broad apps/padiem-chat/** trigger,
    it must explicitly exclude those two non-browser surfaces.
    """

    manifest_path = REPO / ".github" / "ci" / "b62_browser_qa_paths.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))["jobs"]
    assert len(manifest) == 17
    unified = (WORKFLOWS / "b62-browser-qa-unified.yml").read_text(encoding="utf-8")
    assert not list(WORKFLOWS.glob("b62-*-browser-qa.yml"))
    for job, paths in manifest.items():
        assert f"Record scenario: {job}" in unified, job
        assert isinstance(paths, list), job
        if "apps/padiem-chat/**" not in paths:
            continue
        assert "!apps/padiem-chat/tests/**" in paths, (
            f"{job} broadly watches apps/padiem-chat/** but does not "
            "exclude tests-only changes"
        )
        assert "!apps/padiem-chat/worker.py" in paths, (
            f"{job} broadly watches apps/padiem-chat/** but does not "
            "exclude the Cloudflare Worker entrypoint that this browser QA "
            "does not execute"
        )


def test_repository_wide_test_scope_policy_is_canonical() -> None:
    policy = REPO / "docs" / "operations" / "TEST_SCOPE_AND_DELIVERY_POLICY.md"
    text = policy.read_text(encoding="utf-8")
    assert "CANONICAL REPOSITORY-WIDE POLICY" in text
    assert "TEST_COUNT != CONFIDENCE" in text
    assert "OBSERVATIONAL_NONBLOCKING_CHECK" in text
    assert "AUTOMATIC_WHOLE_REPOSITORY_SUITE=NO" in text


# #3769 / #3753 / #3764: permanent guard under the existing #3527
# Operations Policy Guard's always-run "docs/operations/tests" collection.
# This intentionally DOES NOT edit the CI workflow or the shared guard YAML:
# PR #3682 owns the latter insertion point.
B62_CHAT_CI = WORKFLOWS / "b62-padiem-chat-ci.yml"
B62_CHAT_EXPECTED_PATHS = (
    "apps/padiem-chat/**",
    "apps/korean-ai-platform/**",
    "packages/padiem-ai-core/**",
    # #7346: tests in this lane read these sibling-bundle sources directly.
    "apps/claw-connect/claw_connect/menu_model.py",
    "apps/claw-connect/claw_connect/runtime.py",
    "apps/padiem-voice-stt/voice_stt_contract.py",
    "packages/padiem-auth-verify/verify.py",
    "packages/padiem-auth-verify/tests/vectors.json",
    "packages/padiem-control-plane/identity_authority_durable.py",
    # #7542: exact authority adapters used by the account-read relay tests.
    "packages/padiem-control-plane/identity_authority_worker.py",
    "packages/padiem-control-plane/canonical_connector_account_rpc.py",
    "packages/padiem-control-plane/com2_identity_rpc_ingress.py",
    "packages/padiem-control-plane/com2_identity_do_proxy.py",
    "packages/padiem-control-plane/internal_rpc_ingress.py",
    "packages/padiem-control-plane/google_oauth_durable_store.py",
    "packages/padiem-control-plane/google_oauth_ingress_runtime.py",
    "packages/padiem-conversation-ui/answer-copy.js",
    "packages/padiem-conversation-ui/scroll-follow.js",
    "packages/padiem-conversation-ui/composer-core.js",
    "packages/padiem-control-plane/padiem_control_plane/product_tier_routes.py",
    "tools/identity_rpc_journal_summary.py",
    "reference/business-62-padiem-chat-v1/**",
    ".github/scripts/b62_cloudflare_*.py",
    ".github/scripts/b14_model_registration_ci_plan.py",
    # #3989 scoped Chat CI source/guard changes always trigger FULL lane.
    ".github/scripts/b62_ci_impact_scope_3989.py",
    ".github/scripts/b62_chat_pr_paths.py",
    ".github/tests/test_b62_ci_impact_scope_3989.py",
    ".github/tests/test_b62_ci_unrelated_pr_scope.py",
    ".github/scripts/b62_run_tests_only_modules.py",
    ".github/tests/test_b62_run_tests_only_modules.py",
    # #5341 shared Core import-scope proof and its contract test.
    ".github/scripts/ci_core_import_scope.py",
    ".github/tests/test_5341_core_import_scope.py",
    ".github/scripts/b62_worker_probe_*.sh",
    ".github/scripts/b62_worker_probe_shared_assertions.py",
    ".github/tests/test_3989_b62_worker_probe_parallel.py",
    ".github/tests/test_3989_b62_worker_shared_runtime.py",
    ".github/tests/test_3989_b62_parallel_runtime_jobs.py",
    ".github/workflows/b62-padiem-chat-ci.yml",
    ".github/workflows/b62-cloudflare-worker-deploy.yml",
    # #6209 부수 피해: chat 테스트가 게이트 워크플로 본문을 직접 읽는다.
    # 이 세 게이트를 바꾼 PR에서 chat 스위트가 함께 돌지 않아 main이 빨개졌다.
    ".github/workflows/b62-claw-production-smoke-gate.yml",
    ".github/workflows/b62-production-code-deploy-gate.yml",
    ".github/workflows/b62-browser-qa-unified.yml",
)
B62_CHAT_EXPECTED_JOBS = {
    "registry-ci-plan",
    "b62-registry-contract",
    "b62-test",
    "chat-merge-gate",  # merge gate: fails if any Chat PR test job failed or was cancelled
    "b62-full-suite",
    "b62-worker-suite",
    "b62-static-ui",
    "b62-ui-contract-tests",  # #6783 all static-reading UI contracts on static changes
    "b62-ui-mixed-tests",  # #4459 exact changed-test runner; required b62-test fan-in
    "b62-tests-only-tests",  # #6810 exact changed-test runner for tests-only PRs
    "b62-source-read-tests",  # #8212 tests that read a changed source verbatim
    "b62-chat-pytest",  # #6801 app-source PRs run the full Chat pytest suite
    "b62-date-golden-contract",  # #7981 date-dependent goldens run on every PR
    "b62-core-parser-focused",  # #5341 opt-in isolated parser focused contract
    "b62-b14-attempt-focused",  # B14 outbound attempt-policy targeted regression
    "b14-multimodal-test",
    "engine-full-regression",  # #5678 Engine whole suite nightly/manual
    "b14-full-regression",  # #5678 B14 whole suite nightly/manual
    "grade-live-smoke",  # CTO 2026-11-02 one real call per declared tier, nightly
}


def _chat_pr_paths_module():
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "b62_chat_pr_paths", REPO / ".github" / "scripts" / "b62_chat_pr_paths.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _b62_chat_ci_document() -> dict:
    """Workflow YAML plus the classifier's Chat PR path list.

    Chat merge gate: the pull_request trigger carries no path filter, so the
    gate reports on every ready PR. The former filter lives in
    .github/scripts/b62_chat_pr_paths.py and decides the classifier's
    unrelated scope. It is attached here under ``chat_pr_paths`` so every
    path-scope assertion below keeps checking the exact same list.
    """
    document = yaml.safe_load(B62_CHAT_CI.read_text(encoding="utf-8"))
    assert isinstance(document, dict)
    review = _b62_chat_ci_events(document)["pull_request"]
    assert isinstance(review, dict) and "chat_pr_paths" not in review
    review["chat_pr_paths"] = list(_chat_pr_paths_module().CHAT_PR_PATHS)
    return document


def _b62_chat_ci_events(document: dict) -> dict:
    # PyYAML 1.1 treats the unquoted GitHub Actions key 'on' as boolean True.
    events = document.get("on", document.get(True))
    assert isinstance(events, dict), "B62 Chat CI must declare event triggers"
    return events


def _assert_b62_chat_ci_scope(document: dict) -> None:
    """#5678: main is unfiltered; retain the exact #3764 PR dependency scope.

    Neither reintroducing a main filter nor broadening/narrowing the PR paths
    may silently change the Owner-approved post-merge/review contract.
    """
    events = _b62_chat_ci_events(document)
    # CTO 2026-11-02: the complete Chat regression moved to one nightly main
    # run, so the schedule trigger is now part of the gate contract. The push
    # and pull_request scopes below are unchanged.
    assert set(events) == {"push", "pull_request", "merge_group", "schedule", "workflow_dispatch"}
    assert events["merge_group"] == {"types": ["checks_requested"]}
    assert events["workflow_dispatch"] is None
    assert events["schedule"] == [{"cron": "0 18 * * *"}]

    push, review = events["push"], events["pull_request"]
    assert isinstance(push, dict) and isinstance(review, dict)
    assert set(push) == {"branches"}, "main push must have no path/type filter"
    assert push["branches"] == ["main"], "only main may trigger push CI"
    # Chat merge gate: no YAML path filter (the gate must always report); the
    # exact list moved to the classifier and is attached as chat_pr_paths.
    assert set(review) == {"chat_pr_paths", "types"}, "preserve review trigger semantics"
    # CTO 2026-12-06: draft PRs skip the heavy lanes; ready_for_review starts
    # the first run for the same head commit, so the action list is pinned too.
    assert review["types"] == ["opened", "synchronize", "reopened", "ready_for_review"]
    for name, block in (("pull_request", review),):
        paths = block["chat_pr_paths"]
        assert isinstance(paths, list)
        assert len(paths) == len(B62_CHAT_EXPECTED_PATHS) == len(set(paths)), name
        assert tuple(paths) == B62_CHAT_EXPECTED_PATHS, (
            f"{name} changed #3764 dependency trigger paths"
        )
    assert set(document["jobs"]) == B62_CHAT_EXPECTED_JOBS, (
        "preserve the B62 job graph and required gate"
    )
    # #4459 new optional lane is not an unreviewed gate bypass: the existing
    # required b62-test must depend on the focused UI pytest job too.
    aggregate = document["jobs"]["b62-test"]
    assert "b62-ui-mixed-tests" in aggregate["needs"]
    assert "b62-core-parser-focused" in aggregate["needs"]
    assert "b62-b14-attempt-focused" in aggregate["needs"]
    assert "MIXED_RESULT" in aggregate["steps"][0]["env"]
    # CTO 2026-11-02: the full regression is nightly/manual only. A PR or a
    # main push must leave it skipped, and the aggregate must ask for success
    # exactly on those nightly events instead of always.
    full = document["jobs"]["b62-full-suite"]
    assert "github.event_name == 'schedule'" in full["if"]
    assert "github.event_name == 'workflow_dispatch'" in full["if"]
    assert "needs.registry-ci-plan.result == 'success'" in full["if"]
    assert "NIGHTLY" in aggregate["steps"][0]["env"]
    assert 'EXPECTED_FOCUSED_FULL=success' in aggregate["steps"][0]["run"]



# #3989: expensive B62 main regression should follow latest qualifying commit.
# The exact workflow expression is pinned below; the Python examples document
# its event-specific group semantics, not an alternate runtime implementation.
B62_EXPECTED_CONCURRENCY = (
    "b62-padiem-chat-ci-${{ "
    "github.event_name == 'pull_request' && format('pr-{0}', github.event.pull_request.number) "
    "|| github.event_name == 'push' && format('push-{0}', github.ref) "
    "|| format('manual-{0}', github.run_id) }}"
)


def test_b62_main_push_ci_coalescing_preserves_stable_required_gate() -> None:
    workflow = _b62_chat_ci_document()
    concurrency = workflow["concurrency"]
    assert set(concurrency) == {"group", "cancel-in-progress"}
    assert concurrency["group"] == B62_EXPECTED_CONCURRENCY
    assert concurrency["cancel-in-progress"] is True
    # Cancellation applies only to this CI workflow. The stable required
    # check must fan in full host/Worker for runtime changes and static UI
    # security/JS checks for proven static-only changes.
    aggregate = workflow["jobs"]["b62-test"]
    assert aggregate["name"] == "b62-test"
    # CTO 2026-12-06: always() stands, but a draft PR skips the aggregator so it
    # never reports a failed required status on empty plan outputs.
    assert aggregate["if"] == (
        "${{ always() && (github.event_name != 'pull_request' "
        "|| github.event.pull_request.draft == false) }}"
    )
    assert "b62-full-suite" in aggregate["needs"]
    assert "b62-worker-suite" in aggregate["needs"]
    assert "b62-static-ui" in aggregate["needs"]
    assert "b62-ui-contract-tests" in aggregate["needs"]
    assert "b62-tests-only-tests" in aggregate["needs"]
    assert "b62-chat-pytest" in aggregate["needs"]


def test_timing_sensitive_browser_qa_jobs_stay_hosted() -> None:
    """#8718: one heavy browser job per physical runner host.

    Glass timing samples, the 3s contract waits and first-screen contrast
    measurements are sensitive to a second browser process on the same host.
    They stay on GitHub runners; the other lanes keep the COM2/CGI label.
    """
    jobs = yaml.safe_load(
        (WORKFLOWS / "b62-browser-qa-unified.yml").read_text(encoding="utf-8")
    )["jobs"]
    for name in ("qa-shell-visual", "qa-a11y-contract"):
        assert jobs[name]["runs-on"] == "ubuntu-24.04", name


def test_css_token_only_scope_keeps_reduced_lanes_and_skips_full_pytest() -> None:
    """#8688 colour/token PRs must not pay for the four full pytest shards."""
    jobs = _b62_chat_ci_document()["jobs"]
    assert "css_token_only" in jobs["b62-static-ui"]["if"]
    assert "css_token_only" in jobs["b62-ui-mixed-tests"]["if"]
    for name in ("b62-chat-pytest", "b62-worker-suite", "b14-multimodal-test"):
        assert "needs.registry-ci-plan.outputs.scope != 'css_token_only'" in jobs[name]["if"], name
    aggregate = jobs["b62-test"]["steps"][0]["run"]
    assert 'elif [ "$SCOPE" = css_token_only ]; then' in aggregate
    assert "B62_CI_MODE=CSS_TOKEN_UI_ONLY" in aggregate
    assert 'test "$FULL_RESULT" = skipped' in aggregate
    assert 'test "$CHAT_RESULT" = skipped' in aggregate


def test_b62_main_push_group_is_distinct_from_pr_and_manual_groups() -> None:
    # The above pinned event expression must yield precisely these outcomes:
    # - two B62-relevant main pushes share one group (supersede stale work)
    # - other PRs never cancel each other, and force-pushes to one PR can
    #   supersede only that PR's previous test run
    # - manually dispatched diagnostics remain independent even on main
    def example_group(event: str, *, number: int = 0,
                      ref: str = "refs/heads/main", run_id: int = 0) -> str:
        if event == "pull_request":
            return f"b62-padiem-chat-ci-pr-{number}"
        if event == "push":
            return f"b62-padiem-chat-ci-push-{ref}"
        return f"b62-padiem-chat-ci-manual-{run_id}"

    assert example_group("push", run_id=38009178502) == example_group(
        "push", run_id=38009215242
    )
    assert example_group("pull_request", number=4083, run_id=1) == example_group(
        "pull_request", number=4083, run_id=2
    )
    assert example_group("pull_request", number=4083) != example_group(
        "pull_request", number=4084
    )
    assert example_group("push", ref="refs/heads/main") != example_group(
        "pull_request", number=4083
    )
    assert example_group("workflow_dispatch", run_id=9001) != example_group(
        "workflow_dispatch", run_id=9002
    )
    assert example_group("workflow_dispatch", run_id=9001) != example_group(
        "push", ref="refs/heads/main"
    )


def _b62_chat_segment_glob(pattern: str, path: str) -> bool:
    """GitHub path-filter glob subset needed for the current retained entries.

    Segment-wise fnmatch prevents a single '*' from crossing '/'.
    '**' matches zero or more complete path segments.
    """
    patterns, parts = pattern.split("/"), path.split("/")

    def walk(i: int, j: int) -> bool:
        if i == len(patterns):
            return j == len(parts)
        if patterns[i] == "**":
            return any(walk(i + 1, k) for k in range(j, len(parts) + 1))
        return (
            j < len(parts)
            and fnmatchcase(parts[j], patterns[i])
            and walk(i + 1, j + 1)
        )

    return walk(0, 0)


def _b62_chat_ci_path_triggers(path: str, event: str, branch: str = "main") -> bool:
    document = _b62_chat_ci_document()
    events = _b62_chat_ci_events(document)
    assert event in ("push", "pull_request")
    if event == "push":
        if branch not in events["push"]["branches"]:
            return False
        if "paths" not in events["push"]:
            return True
    if event == "pull_request":
        # The classifier's own matcher must agree with GitHub's glob rule.
        triggered = any(_b62_chat_segment_glob(p, path) for p in events[event]["chat_pr_paths"])
        assert _chat_pr_paths_module().matches_chat_pr_path(path) == triggered, path
        return triggered
    return any(_b62_chat_segment_glob(p, path) for p in events[event]["paths"])


def test_b62_chat_ci_main_is_unfiltered_and_pr_keeps_exact_dependency_paths() -> None:
    """Existing #3527 policy job runs this test on every PR."""
    _assert_b62_chat_ci_scope(_b62_chat_ci_document())


@pytest.mark.parametrize("event", ("pull_request",))
@pytest.mark.parametrize("index", range(len(B62_CHAT_EXPECTED_PATHS)))
def test_b62_chat_ci_deleted_dependency_path_is_rejected(event: str, index: int) -> None:
    document = deepcopy(_b62_chat_ci_document())
    del _b62_chat_ci_events(document)[event]["chat_pr_paths"][index]
    with pytest.raises(AssertionError):
        _assert_b62_chat_ci_scope(document)


@pytest.mark.parametrize("event", ("pull_request",))
@pytest.mark.parametrize("index", range(len(B62_CHAT_EXPECTED_PATHS)))
def test_b62_chat_ci_modified_dependency_path_is_rejected(event: str, index: int) -> None:
    document = deepcopy(_b62_chat_ci_document())
    paths = _b62_chat_ci_events(document)[event]["chat_pr_paths"]
    paths[index] = paths[index] + ".drift"
    with pytest.raises(AssertionError):
        _assert_b62_chat_ci_scope(document)


@pytest.mark.parametrize("index", range(len(B62_CHAT_EXPECTED_PATHS)))
def test_b62_chat_ci_reintroduced_push_filter_with_matching_pr_drift_is_rejected(index: int) -> None:
    """Matching filters cannot restore the superseded main/PR parity rule."""
    document = deepcopy(_b62_chat_ci_document())
    events = _b62_chat_ci_events(document)
    events["push"]["paths"] = list(events["pull_request"]["chat_pr_paths"])
    events["push"]["paths"][index] = "docs/incorrect-ci-scope/**"
    events["pull_request"]["chat_pr_paths"][index] = "docs/incorrect-ci-scope/**"
    with pytest.raises(AssertionError):
        _assert_b62_chat_ci_scope(document)


@pytest.mark.parametrize("branches", ([], ["release"], ["main", "develop"], None))
def test_b62_chat_ci_main_only_branch_gate_cannot_drift(branches: object) -> None:
    document = deepcopy(_b62_chat_ci_document())
    _b62_chat_ci_events(document)["push"]["branches"] = branches
    with pytest.raises(AssertionError):
        _assert_b62_chat_ci_scope(document)


@pytest.mark.parametrize("event", ("push", "pull_request"))
def test_b62_chat_ci_main_runs_all_paths_while_pr_keeps_intended_scope(event: str) -> None:
    included = (
        "apps/padiem-chat/app/main.py",
        "apps/padiem-chat/static/app.js",
        "apps/korean-ai-platform/app/pilot/router_core.py",
        "packages/padiem-ai-core/padiem_ai_core/b14_execution.py",
        "packages/padiem-control-plane/padiem_control_plane/product_tier_routes.py",
        "reference/business-62-padiem-chat-v1/template.json",
        ".github/scripts/b62_cloudflare_deployed_parity.py",
        ".github/scripts/b14_model_registration_ci_plan.py",
        ".github/workflows/b62-padiem-chat-ci.yml",
        ".github/workflows/b62-cloudflare-worker-deploy.yml",
        ".github/workflows/b62-claw-production-smoke-gate.yml",
        ".github/workflows/b62-production-code-deploy-gate.yml",
        ".github/workflows/b62-browser-qa-unified.yml",
    )
    excluded = (
        "README.md",
        "docs/operations/TEST_SCOPE_AND_DELIVERY_POLICY.md",
        "apps/personal-video-archive/app.py",
        "tools/b66_generic/analyze.py",
        "apps/padiem-chat-extra/app/main.py",
        "packages/padiem-ai-core-extra/padiem_ai_core/a.py",
        "packages/padiem-control-plane/padiem_control_plane/product_tier_routes_v2.py",
        "reference/business-62-padiem-chat-v1-old/template.json",
        ".github/scripts/b62_preview_smoke.py",
        ".github/scripts/nested/b62_cloudflare_guard.py",
        ".github/workflows/b62-browser-persistence-audit.yml",
    )
    for path in included:
        assert _b62_chat_ci_path_triggers(path, event), path
    for path in excluded:
        assert _b62_chat_ci_path_triggers(path, event) == (event == "push"), path
    if event == "push":
        for path in (*included, *excluded):
            assert not _b62_chat_ci_path_triggers(path, event, "feature"), path


NIGHTLY_MAIN = WORKFLOWS / "nightly-main-full-suite.yml"
NIGHTLY_ISSUE = WORKFLOWS / "nightly-qa-failure-issue.yml"


def test_chat_regression_is_not_duplicated_in_the_0430_nightly() -> None:
    """CTO 2026-11-02: the 03:00 B62 run owns apps/padiem-chat.

    Removing the duplicate must not remove any other app suite, and the
    failure-issue gate must stop waiting on the removed job.
    """
    text = NIGHTLY_MAIN.read_text(encoding="utf-8")
    jobs = yaml.safe_load(text)["jobs"]
    assert "app-padiem-chat" not in jobs
    assert "app-padiem-chat" not in jobs["nightly-failure-issue"]["needs"]
    assert "working-directory: apps/padiem-chat\n" not in text
    for job in ("app-b64-ai-reward-router", "app-padiem-chat-react",
                "app-padiem-desktop-shell", "app-claw-connect",
                "app-padiem-ai-engine", "app-korean-ai-platform",
                "app-padiem-ai-core", "app-padiem-control-plane",
                "app-korean-ai-code-agent", "app-living-fiction"):
        assert job in jobs, job


def test_claw_connect_contract_runs_share_the_document_dependencies() -> None:
    shared_install = "./.github/actions/shared-python-install"
    action_path = REPO / ".github/actions/shared-python-install/action.yml"
    action = yaml.safe_load(action_path.read_text(encoding="utf-8"))
    option = "claw_connect_documents"
    assert action["inputs"][option]["default"] == "false"
    document_step = next(
        step for step in action["runs"]["steps"] if "[documents]" in step.get("run", "")
    )
    assert "inputs.lane == 'claw-connect'" in document_step["if"]
    assert f"inputs.{option} == 'true'" in document_step["if"]
    assert document_step["working-directory"] == "apps/claw-connect"
    assert "openpyxl==3.1.5" in document_step["run"]

    nightly = yaml.safe_load(NIGHTLY_MAIN.read_text(encoding="utf-8"))["jobs"]
    pr = yaml.safe_load(
        (WORKFLOWS / "claw-connect-contract-tests.yml").read_text(encoding="utf-8")
    )
    for job in (nightly["app-claw-connect"], pr["jobs"]["python-contract-tests"]):
        install = next(step for step in job["steps"] if step.get("uses") == shared_install)
        assert install["with"] == {"lane": "claw-connect", option: "true"}

    helper_steps = pr["jobs"]["user-helper-single-file"]["steps"]
    helper_install = next(step for step in helper_steps if step.get("uses") == shared_install)
    assert option not in helper_install["with"]
    events = pr.get("on", pr.get(True))
    assert action_path.relative_to(REPO).as_posix() in events["pull_request"]["paths"]


def test_nightly_failure_issue_names_the_per_tier_smoke_results() -> None:
    text = NIGHTLY_ISSUE.read_text(encoding="utf-8")
    assert "RUN_ID: ${{ github.event.workflow_run.id }}" in text
    assert "filter=all" in text
    assert "GRADE_SMOKE tier=" in text
    assert "error_code=" in text
    # #9357: a manual dispatch never files the nightly issue. The scheduled
    # run still does, and its red result is tracked as before.
    assert "github.event.workflow_run.event == 'schedule'" in text
    assert "github.event.workflow_run.event == 'workflow_dispatch'" not in text


CI_CONTRACT_TESTS = WORKFLOWS / "ci-contract-tests.yml"


def test_workflow_and_script_changes_run_the_ci_contract_tests() -> None:
    """CTO 2026-11-02: a .github/ change can rewrite CI while moving no app path.

    The Chat tests-only scope contract and this repository CI scope policy must
    therefore be triggered by that surface explicitly.
    """
    document = yaml.safe_load(CI_CONTRACT_TESTS.read_text(encoding="utf-8"))
    events = document.get("on", document.get(True))
    assert set(events) == {"pull_request", "workflow_dispatch"}
    assert events["pull_request"]["paths"] == [
        ".github/workflows/**",
        ".github/scripts/**",
    ]
    steps = document["jobs"]["ci-contract-tests"]["steps"]
    runs = "\n".join(str(step.get("run", "")) for step in steps)
    assert "apps/padiem-chat/tests/test_*ci*contract*.py" in runs
    assert "docs/operations/tests/test_ci_scope_policy.py" in runs


# PR runner choice: one repository variable, empty at present, selects the
# runner for the light PR jobs that 12-17 moved off the self-hosted fleet.
# With the variable unset the expression falls back to the same ubuntu-24.04
# image as before. policy-consistency keeps ubuntu-latest: it runs only for
# fork PRs and manual recovery, so untrusted fork code must stay hosted.
RUNNER_VARIABLE_EXPRESSION = "${{ fromJSON(vars.CI_RUNNER_LABELS || '[\"ubuntu-24.04\"]') }}"
@pytest.mark.parametrize(
    "workflow,job_id,expected_runs_on",
    [
        ("b62-padiem-chat-ci.yml", "registry-ci-plan", RUNNER_VARIABLE_EXPRESSION),
        ("b62-padiem-chat-ci.yml", "b62-static-ui", RUNNER_VARIABLE_EXPRESSION),
        ("b62-padiem-chat-ci.yml", "b62-registry-contract", RUNNER_VARIABLE_EXPRESSION),
        ("b62-padiem-chat-ci.yml", "b62-ui-contract-tests", RUNNER_VARIABLE_EXPRESSION),
        ("b62-padiem-chat-ci.yml", "b62-tests-only-tests", RUNNER_VARIABLE_EXPRESSION),
        ("b62-padiem-chat-ci.yml", "b62-test", RUNNER_VARIABLE_EXPRESSION),
        ("b62-padiem-chat-ci.yml", "grade-live-smoke", RUNNER_VARIABLE_EXPRESSION),
        ("validate-b14-alpha.yml", "registry-ci-plan", RUNNER_VARIABLE_EXPRESSION),
        ("validate-b14-alpha.yml", "alpha-model-registry-contract", RUNNER_VARIABLE_EXPRESSION),
        ("validate-b14-alpha.yml", "alpha", RUNNER_VARIABLE_EXPRESSION),
        ("b62-static-audits.yml", "static-origin-audit", RUNNER_VARIABLE_EXPRESSION),
        ("b62-static-audits.yml", "browser-persistence-audit", RUNNER_VARIABLE_EXPRESSION),
        ("b62-static-audits.yml", "dom-sink-audit", RUNNER_VARIABLE_EXPRESSION),
        ("padiem-chat-contract-tests.yml", "chat-contract-tests", RUNNER_VARIABLE_EXPRESSION),
        ("operations-policy-guard.yml", "pr-contract", RUNNER_VARIABLE_EXPRESSION),
        ("operations-policy-guard.yml", "policy-consistency", "ubuntu-latest"),
        ("ci-contract-tests.yml", "ci-contract-tests", RUNNER_VARIABLE_EXPRESSION),
    ],
)
def test_light_pr_jobs_use_repository_runner_variable(
    workflow: str, job_id: str, expected_runs_on: str,
) -> None:
    document = yaml.safe_load((WORKFLOWS / workflow).read_text(encoding="utf-8"))
    job = document["jobs"][job_id]
    assert job["runs-on"] == expected_runs_on, (workflow, job_id)


@pytest.mark.parametrize("workflow,job_id,image", [
    ("b62-padiem-chat-ci.yml", "b62-date-golden-contract", "ubuntu-latest"),
    ("b62-padiem-chat-react-ci.yml", "react-clone", "ubuntu-24.04"),
    ("b62-cloudflare-worker-deploy.yml", "preflight", "ubuntu-24.04"),
    ("b62-cloudflare-worker-deploy.yml", "deploy-mock", "ubuntu-24.04"),
    # deploy-bundle-boot-test는 실행기 이전 대상에서 제외한다. 세 잡 모두 sudo/env로
    # 권한을 올려 비특권 사용자를 기동하고, 스크립트에 고정 포트(8790/8798/8811)와
    # /opt/padiem/{chat-com2,p01}/data 경로가 박혀 있다. COM2 실행기의 sudo는
    # root 소유 padiem-ci-b62-*-check 명령으로만 허용되므로 배포 권한이 필요한
    # 이 잡을 우리 실행기로 옮기면 프로덕션 경로에 접근하게 된다. 호스티드 유지.
    ("deploy-bundle-boot-test.yml", "b14-bundle-boot", "ubuntu-latest"),
    ("deploy-bundle-boot-test.yml", "chat-bundle-boot", "ubuntu-latest"),
    ("deploy-bundle-boot-test.yml", "p01-bundle-boot", "ubuntu-latest"),
    ("b62-padiem-chat-ci.yml", "b62-full-suite", "ubuntu-latest"),
    ("b62-padiem-chat-ci.yml", "engine-full-regression", "ubuntu-latest"),
    ("b62-padiem-chat-ci.yml", "b14-full-regression", "ubuntu-latest"),
    # 실행기 분리: 브라우저 QA는 pytest·감사와 달리 GitHub 기본 실행기에서만 돌고,
    # self-hosted 전용 준비 단계는 runner.environment 조건으로 건너뛴다.
    ("b62-browser-qa-unified.yml", "plan", "ubuntu-24.04"),
    ("b62-browser-qa-unified.yml", "qa-shell-visual", "ubuntu-24.04"),
    ("b62-browser-qa-unified.yml", "qa-session-conversation", "ubuntu-24.04"),
    ("b62-browser-qa-unified.yml", "qa-project-workspace", "ubuntu-24.04"),
    ("b62-browser-qa-unified.yml", "qa-content-tools", "ubuntu-24.04"),
    ("b62-browser-qa-unified.yml", "qa-a11y-contract", "ubuntu-24.04"),

















])
def test_hosted_only_jobs_keep_existing_runner(workflow, job_id, image):
    jobs = yaml.safe_load((WORKFLOWS / workflow).read_text(encoding="utf-8"))["jobs"]
    assert jobs[job_id]["runs-on"] == image


@pytest.mark.parametrize("workflow,job_id", [
    ("b62-padiem-chat-ci.yml", "registry-ci-plan"),
    ("b62-padiem-chat-ci.yml", "b62-static-ui"),
    ("b62-padiem-chat-ci.yml", "b62-registry-contract"),
    ("b62-padiem-chat-ci.yml", "b62-tests-only-tests"),
    ("b62-padiem-chat-ci.yml", "grade-live-smoke"),
    ("b62-static-audits.yml", "static-origin-audit"),
    ("b62-static-audits.yml", "browser-persistence-audit"),
    ("b62-static-audits.yml", "dom-sink-audit"),
    ("padiem-chat-contract-tests.yml", "chat-contract-tests"),
    ("validate-b14-alpha.yml", "registry-ci-plan"),
    ("validate-b14-alpha.yml", "alpha-model-registry-contract"),
    ("ci-contract-tests.yml", "ci-contract-tests"),
    ("b62-browser-qa-unified.yml", "plan"),
    ("b62-browser-qa-unified.yml", "qa-shell-visual"),
    ("b62-browser-qa-unified.yml", "qa-session-conversation"),
    ("b62-browser-qa-unified.yml", "qa-project-workspace"),
    ("b62-browser-qa-unified.yml", "qa-content-tools"),
    ("b62-browser-qa-unified.yml", "qa-a11y-contract"),














])
def test_migrated_full_checkout_is_materialized_on_persistent_runners(workflow, job_id):
    steps = yaml.safe_load((WORKFLOWS / workflow).read_text(encoding="utf-8"))["jobs"][job_id]["steps"]
    step = next(step for step in steps if step.get("name") == "Materialize complete self-hosted checkout")
    assert step["if"] == "runner.environment == 'self-hosted'"
    assert step["working-directory"] == "${{ github.workspace }}"
    checkout = next(i for i, candidate in enumerate(steps) if candidate.get("uses") == "actions/checkout@v4")
    assert steps[checkout + 1] == step
    assert "git restore --source=HEAD --staged --worktree --ignore-skip-worktree-bits -- ." in step["run"]
    assert "git ls-files --deleted" in step["run"]


def test_b62_full_checkout_repairs_legacy_sparse_state_across_jobs(tmp_path):
    steps = yaml.safe_load(B62_CHAT_CI.read_text(encoding="utf-8"))["jobs"]["grade-live-smoke"]["steps"]
    repair = next(step for step in steps if step.get("name") == "Materialize complete self-hosted checkout")

    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    git("init", "-q")
    guard = ".github/scripts/pr_contract_guard.py"
    smoke = ".github/scripts/b14_real_model_call_smoke.py"
    app = "apps/padiem-chat/fixture.txt"
    for name in (guard, smoke, app):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(name, encoding="utf-8")
    git("add", ".")
    git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
        "-c", "commit.gpgSign=false", "commit", "-qm", "fixture")

    # actions/checkout v4's one-file, non-cone mode stores this setting in .git/config.
    git("config", "--local", "core.sparseCheckout", "true")
    (tmp_path / ".git/info/sparse-checkout").write_text(guard + "\n", encoding="utf-8")
    git("checkout", "--force", "HEAD")
    assert (tmp_path / guard).is_file()
    assert not (tmp_path / smoke).exists()
    assert not (tmp_path / app).parent.exists()

    subprocess.run(["bash", "-c", repair["run"]], cwd=tmp_path, check=True)
    for name in (smoke, app):
        assert (tmp_path / name).read_text(encoding="utf-8") == name
    git("checkout", "--force", "HEAD")
    for name in (smoke, app):
        assert (tmp_path / name).read_text(encoding="utf-8") == name


def test_sparse_pr_report_checkout_does_not_replace_the_full_runner_worktree():
    steps = yaml.safe_load((WORKFLOWS / "operations-policy-guard.yml").read_text(encoding="utf-8"))["jobs"]["pr-contract"]["steps"]
    checkout = next(step for step in steps if step.get("uses") == "actions/checkout@v4")
    report = next(step for step in steps if step.get("name") == "Report pull request contract fields")
    expected = "${{ runner.environment == 'self-hosted' && 'ci-pr-contract-checkout' || '.' }}"
    assert checkout["with"]["path"] == expected
    assert report["working-directory"] == expected
