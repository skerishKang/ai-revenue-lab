#!/usr/bin/env python3
"""Chat PR path list for the B62 Chat CI classifier.

The B62 Chat workflow runs on every ready pull request so that its merge gate
always reports. These are the paths that used to sit in the workflow's
``pull_request.paths`` filter. A pull request that touches none of them is
"unrelated": the classifier gives it the ``unrelated`` scope and the Chat test
lanes stay skipped, exactly as they did when the filter skipped the workflow.

Matching follows GitHub's path filter: ``*`` does not cross ``/`` and ``**``
matches any number of path segments. Anything uncertain (a missing or
truncated file list, a renamed file whose old name matches, a malformed row)
is treated as related, so the Chat lanes run (fail closed).
"""
from __future__ import annotations

import re

CHAT_PR_PATHS = (
    "apps/padiem-chat/**",
    "apps/korean-ai-platform/**",
    "packages/padiem-ai-core/**",
    # #7346: Chat tests read these sibling-bundle sources directly, so a
    # change there must run the Chat suite even though no Chat file moves.
    "apps/claw-connect/claw_connect/menu_model.py",
    "apps/claw-connect/claw_connect/runtime.py",
    "apps/padiem-voice-stt/voice_stt_contract.py",
    "packages/padiem-auth-verify/verify.py",
    "packages/padiem-auth-verify/tests/vectors.json",
    "packages/padiem-control-plane/identity_authority_durable.py",
    # #7542: the account-read relay tests consume these authority adapters.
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
    # Chat resolves every Plus/Pro/Max request through the shared product-tier
    # declaration, so a declaration change has to run this suite even when no
    # Chat file moves.
    "packages/padiem-control-plane/padiem_control_plane/product_tier_routes.py",
    "tools/identity_rpc_journal_summary.py",
    "reference/business-62-padiem-chat-v1/**",
    ".github/scripts/b62_cloudflare_*.py",
    ".github/scripts/b14_model_registration_ci_plan.py",
    ".github/scripts/b62_ci_impact_scope_3989.py",
    # This list decides the unrelated scope, so a change to it runs the suite.
    ".github/scripts/b62_chat_pr_paths.py",
    ".github/tests/test_b62_ci_impact_scope_3989.py",
    ".github/tests/test_b62_ci_unrelated_pr_scope.py",
    ".github/scripts/b62_run_tests_only_modules.py",
    ".github/tests/test_b62_run_tests_only_modules.py",
    # #5341: the shared Core import-scope proof and its contract test
    # decide which Core changes need the complete B62 regression.
    ".github/scripts/ci_core_import_scope.py",
    ".github/tests/test_5341_core_import_scope.py",
    # CI implementation itself: probe runner/test changes require real B62 checks.
    ".github/scripts/b62_worker_probe_*.sh",
    ".github/scripts/b62_worker_probe_shared_assertions.py",
    ".github/tests/test_3989_b62_worker_probe_parallel.py",
    ".github/tests/test_3989_b62_worker_shared_runtime.py",
    ".github/tests/test_3989_b62_parallel_runtime_jobs.py",
    ".github/workflows/b62-padiem-chat-ci.yml",
    ".github/workflows/b62-cloudflare-worker-deploy.yml",
    # #6209 부수 피해: chat 테스트가 게이트 워크플로 본문을 직접 읽는다.
    # 게이트를 바꾼 PR에서 이 스위트가 돌지 않아 main이 빨개진 채 머지됐다.
    # chat 테스트가 실제로 읽는 워크플로만 정확히 넣는다(전체 glob 금지).
    ".github/workflows/b62-claw-production-smoke-gate.yml",
    ".github/workflows/b62-production-code-deploy-gate.yml",
    ".github/workflows/b62-browser-qa-unified.yml",
    # CTO 2026-11-02: the complete Chat/Core regression moved off every PR and
    # every main push. It runs once a night on main (03:00 KST = 18:00 UTC) and
    # on explicit dispatch; PRs keep only the classifier, the static/unit lanes
    # and the path-selected QA. The grade smoke rides the same nightly run.
)


def _pattern_regex(pattern: str) -> re.Pattern[str]:
    out = []
    i = 0
    while i < len(pattern):
        if pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("".join(out))


_PATTERNS = tuple(_pattern_regex(p) for p in CHAT_PR_PATHS)


def matches_chat_pr_path(path: str) -> bool:
    return any(p.fullmatch(path) for p in _PATTERNS)


def chat_pr_unrelated(files: object, expected_count: object) -> bool:
    """True only for a complete, well-formed list that touches no Chat path."""
    if not isinstance(files, list) or not files:
        return False
    if type(expected_count) is not int or expected_count != len(files):
        return False
    for row in files:
        if not isinstance(row, dict):
            return False
        name = row.get("filename")
        if not isinstance(name, str) or not name:
            return False
        names = [name]
        previous = row.get("previous_filename")
        if previous is not None:
            if not isinstance(previous, str) or not previous:
                return False
            names.append(previous)
        if any(matches_chat_pr_path(n) for n in names):
            return False
    return True
