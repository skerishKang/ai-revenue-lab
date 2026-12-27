"""#3989: prove B62 Python/Worker parallelism preserves fail-closed required checks."""

from pathlib import Path
import os
import re
import subprocess
import tempfile
import textwrap
import unittest

WORKFLOW = Path(__file__).resolve().parents[1] / "workflows" / "b62-padiem-chat-ci.yml"


def job(name: str, source: str) -> str:
    start = re.search(rf"^  {re.escape(name)}:\n", source, re.M)
    if not start:
        raise AssertionError(f"missing job: {name}")
    end = re.search(r"^  [a-z][\w-]*:\n", source[start.end():], re.M)
    return source[start.start() : start.end() + end.start() if end else len(source)]


def _trigger_block(source: str, key: str) -> str | None:
    """One `on:` trigger entry, up to the next trigger or a top-level key."""
    start = re.search(rf"^  {re.escape(key)}:\s*$", source, re.M)
    if not start:
        return None
    rest = source[start.end():]
    end = re.search(r"^  [a-z][\w-]*:|^[a-zA-Z]", rest, re.M)
    return rest[:end.start()] if end else rest


class ParallelB62JobsContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = WORKFLOW.read_text(encoding="utf-8")
        cls.plan = job("registry-ci-plan", cls.source)
        cls.ui = job("b62-static-ui", cls.source)
        cls.host = job("b62-full-suite", cls.source)
        cls.worker = job("b62-worker-suite", cls.source)
        cls.aggregate = job("b62-test", cls.source)
        cls.registry = job("b62-registry-contract", cls.source)

    def test_stable_required_status_aggregates_both_independent_jobs(self):
        self.assertIn("name: b62-test", self.aggregate)
        # CTO 2026-12-06: a draft PR skips the heavy lanes, so the aggregator
        # skips with them instead of failing on the empty plan outputs.
        self.assertIn(
            "if: ${{ always() && (github.event_name != 'pull_request' || github.event.pull_request.draft == false) }}",
            self.aggregate,
        )
        self.assertIn(
            "needs: [registry-ci-plan, b62-static-ui, b62-ui-contract-tests, b62-ui-mixed-tests, b62-tests-only-tests, b62-source-read-tests, b62-chat-pytest, b62-core-parser-focused, b62-b14-attempt-focused, b62-full-suite, b62-worker-suite, b14-multimodal-test, b62-registry-contract, b62-date-golden-contract]",
            self.aggregate,
        )
        self.assertIn("DATE_GOLDEN_RESULT: ${{ needs.b62-date-golden-contract.result }}", self.aggregate)
        self.assertIn('test "$DATE_GOLDEN_RESULT" = success', self.aggregate)
        self.assertIn("WORKER_RESULT: ${{ needs.b62-worker-suite.result }}", self.aggregate)
        self.assertIn('test "$WORKER_RESULT" = success', self.aggregate)
        self.assertIn('test "$WORKER_RESULT" = skipped', self.aggregate)
        self.assertIn('test "$PLAN_RESULT" = success', self.aggregate)

    def test_parallel_jobs_preserve_pr_plan_with_nightly_host_override(self):
        condition = "if: ${{ (github.event_name != 'pull_request' || github.event.pull_request.draft == false) && github.event_name != 'push' && needs.registry-ci-plan.outputs.lane != 'model_registration_only' && needs.registry-ci-plan.outputs.scope != 'static_only' && needs.registry-ci-plan.outputs.scope != 'b14_tests_only' && needs.registry-ci-plan.outputs.scope != 'ui_mixed' && needs.registry-ci-plan.outputs.scope != 'core_focused_only' && needs.registry-ci-plan.outputs.scope != 'b14_attempt_only' && needs.registry-ci-plan.outputs.scope != 'css_token_only' && needs.registry-ci-plan.outputs.scope != 'unrelated' }}"
        for block in [self.host, self.worker]:
            self.assertIn("needs: registry-ci-plan", block)
            self.assertIn("runs-on: ubuntu-latest", block)
        # CTO 2026-12-22 approved raising only this nightly/manual host cap:
        # the 2026-12-13 full Chat pytest took 863.46s (job 15m03s) and the
        # 2026-12-14..22 nightlies were still running when the old 16-minute
        # cap cancelled them. The concurrent Worker lane stays at 12 minutes.
        self.assertIn("timeout-minutes: 40", self.host)
        self.assertIn("timeout-minutes: 12", self.worker)
        self.assertIn(condition, self.worker)
        # CTO 2026-11-02: the full regression is the nightly/manual run only;
        # neither a PR nor a main push may pay its cost.
        self.assertIn(
            "if: ${{ (github.event_name == 'schedule' || github.event_name == 'workflow_dispatch') "
            "&& needs.registry-ci-plan.result == 'success' }}",
            self.host,
        )
        self.assertNotIn("needs: b62-full-suite", self.worker)
        self.assertNotIn("needs: b62-worker-suite", self.host)

    def test_b14_unit_tests_only_skip_unchanged_b62_jobs_but_keep_required_status(self):
        # Source/lock changes cannot enter b14_tests_only; only exact B14 unit
        # test modules. B14 pilot still runs and the independent B14 workflow
        # covers all tests, while required b62-test reports success/failure.
        # The full suite is nightly-only, so a b14_tests_only PR can never
        # reach it; the Worker lane keeps its explicit exclusion.
        self.assertIn("github.event_name == 'schedule'", self.host)
        self.assertIn("scope != 'b14_tests_only'", self.worker)
        pilot = job("b14-multimodal-test", self.source)
        self.assertNotIn("b14_tests_only", pilot)
        self.assertIn('elif [ "$SCOPE" = b14_tests_only ]; then', self.aggregate)
        self.assertIn("B62_CI_MODE=B14_TESTS_ONLY", self.aggregate)
        self.assertIn('test "$MM_RESULT" = success', self.aggregate)
        for name in ("UI_RESULT", "MIXED_RESULT", "FULL_RESULT", "WORKER_RESULT", "QUICK_RESULT"):
            expected = '"$EXPECTED_FOCUSED_FULL"' if name == "FULL_RESULT" else "skipped"
            self.assertIn('test "$' + name + '" = ' + expected, self.aggregate)

    def test_host_keeps_full_python_tests_and_core_safety(self):
        runner = (WORKFLOW.parents[1] / "scripts" / "b62_host_pytest_overlap_4070.sh").read_text(encoding="utf-8")
        self.assertIn("run: bash ../../.github/scripts/b62_host_pytest_overlap_4070.sh", self.host)
        self.assertIn("B62_CI_IMPACT_SCOPE: ${{ needs.registry-ci-plan.outputs.scope }}", self.host)
        self.assertIn("uv run --locked python -m pytest -q", runner)
        self.assertIn("uv run --extra dev python -m pytest -q", runner)
        self.assertIn('chat_only|static_only|tests_only|b14_only) run_core=0', runner)
        self.assertIn('*) echo "B62_HOST_PYTEST_SCOPE_UNCERTAIN=', runner)
        self.assertIn("B62_HOST_PYTEST_OVERLAP=FAIL", runner)
        self.assertIn("B62_HOST_PYTEST_OVERLAP=PASS", runner)
        self.assertIn("Verify locked host dependency versions", self.host)
        self.assertIn("JavaScript syntax", self.host)
        self.assertNotIn("Real Worker/Pyodide probes", self.host)
        self.assertNotIn("pywrangler sync", self.host)

    def test_worker_recreates_dependency_environment_not_host_artifacts(self):
        for marker in (
            "uses: actions/checkout@v4",
            "uses: actions/setup-python@v5",
            "uses: actions/setup-node@v4",
            "version: \"0.13.5\"",
            "uv lock --check",
            "uv sync --locked --extra dev",
            "Verify locked host dependency versions",
            "run: bash ../../.github/scripts/b62_worker_prewarm_overlap.sh",
            "Verify vendored Worker dependency versions",
            "git diff --exit-code -- uv.lock pylock.toml",
            "Verify Worker probe concurrency and failure propagation contract",
            "Real Worker/Pyodide probes (four assertions, one Workerd, fail-closed)",
            "Prove Core vendored for Python Worker",
            "uv run --locked pywrangler deploy --dry-run",
        ):
            with self.subTest(marker=marker):
                self.assertIn(marker, self.worker)
        helper = WORKFLOW.parent.parent / "scripts" / "b62_worker_prewarm_overlap.sh"
        source = helper.read_text(encoding="utf-8")
        # It is still the original locked vendor sync, executed via the
        # fail-closed overlap helper. The original tests must not accidentally
        # accept removing or weakening the dependency lock at a call-site.
        self.assertIn("uv run --locked pywrangler sync --force", source)
        self.assertIn("npx --yes wrangler@4.130.0 --version", source)
        self.assertIn("B62_WORKER_OVERLAP=FAIL", source)
        self.assertIn("B62_WORKER_OVERLAP=PASS", source)
        self.assertLess(
            self.worker.index("b62_worker_prewarm_overlap.sh"),
            self.worker.index("Verify vendored Worker dependency versions"),
        )

    def test_only_proven_static_and_test_module_scopes_skip_live_worker_boots(self):
        self.assertEqual(self.worker.count("scope != 'static_only'"), 2)
        self.assertEqual(self.worker.count("scope != 'tests_only'"), 1)
        self.assertEqual(self.worker.count("scope != 'b14_only'"), 1)
        self.assertIn(
            "if: ${{ needs.registry-ci-plan.outputs.scope != 'static_only' "
            "&& needs.registry-ci-plan.outputs.scope != 'tests_only' "
            "&& needs.registry-ci-plan.outputs.scope != 'b14_only' }}",
            self.worker,
        )
        self.assertIn("name: Real Worker/Pyodide probes (four assertions, one Workerd, fail-closed)",
                      self.worker)
        # Every Worker dependency version, pylock, vendor build and bundle
        # contract STILL runs on test-only edits. Only live 4x boot is omitted.
        for marker in (
            "b62_worker_prewarm_overlap.sh",
            "Verify vendored Worker dependency versions",
            "Prove sync did not mutate committed locks",
            "Verify Worker probe concurrency and failure propagation contract",
            "Prove Core vendored for Python Worker",
            "pywrangler deploy --dry-run",
        ):
            self.assertIn(marker, self.worker)
        # Required aggregator waits for this worker job even on tests_only.
        self.assertIn('test "$WORKER_RESULT" = success', self.aggregate)
        self.assertIn('test "$FULL_RESULT" = "$EXPECTED_FOCUSED_FULL"', self.aggregate)
        # B14 pilot source contracts remain selected; only static-only skips.
        self.assertNotIn("scope != 'tests_only'", job("b14-multimodal-test", self.source))

    def test_proven_static_ui_lane_skips_python_vendor_and_worker_jobs(self):
        self.assertIn("needs: registry-ci-plan", self.ui)
        self.assertIn("scope == 'static_only'", self.ui)
        self.assertIn("lane != 'model_registration_only'", self.ui)
        self.assertIn("Parse every shipped UI JavaScript file", self.ui)
        self.assertIn("node --check", self.ui)
        self.assertIn("b62_dom_sink_audit.py", self.ui)
        self.assertIn("b62_static_origin_audit.py", self.ui)
        self.assertIn("b62_browser_persistence_audit.py", self.ui)
        self.assertNotIn("uv sync", self.ui)
        self.assertNotIn("pywrangler", self.ui)
        self.assertNotIn("secrets.", self.ui)
        # The host suite is nightly-only now, so only the Worker lane still
        # needs the static-only exclusion; the host cannot run on a PR at all.
        self.assertIn("scope != 'static_only'", self.worker)
        self.assertIn("github.event_name == 'schedule'", self.host)
        self.assertIn("UI_RESULT:",self.aggregate)
        self.assertIn('elif [ "$SCOPE" = static_only ]; then',self.aggregate)
        self.assertIn('test "$UI_RESULT" = success',self.aggregate)
        self.assertIn("B62_CI_MODE=STATIC_UI_ONLY",self.aggregate)
        for x in ("FULL_RESULT","WORKER_RESULT","MM_RESULT","QUICK_RESULT"):
            expected = '"$EXPECTED_FOCUSED_FULL"' if x == "FULL_RESULT" else "skipped"
            self.assertIn('test "$'+x+'" = '+expected,self.aggregate)

    def test_static_change_runs_every_discovered_ui_contract_module(self):
        # #6783: static-only PRs used to run no pytest module that reads static.
        contract = job("b62-ui-contract-tests", self.source)
        self.assertIn("name: B62 static UI contract pytest", contract)
        self.assertIn("needs: registry-ci-plan", contract)
        self.assertIn("needs.registry-ci-plan.outputs.ui_contract != ''", contract)
        self.assertIn("UI_CONTRACT_MODULES: ${{ needs.registry-ci-plan.outputs.ui_contract }}", contract)
        self.assertIn("uv run --locked python -m pytest -q", contract)
        self.assertIn("needs.b62-ui-contract-tests.result", self.aggregate)
        self.assertIn('test "$CONTRACT_RESULT" = success', self.aggregate)
        self.assertIn('test "$CONTRACT_RESULT" = skipped', self.aggregate)
        self.assertIn('if [ "$STATIC_CHANGED" = true ]; then', self.aggregate)

    def test_tests_only_runner_gate_and_cross_workflow_paths(self):
        # The job uses the shared repository variable; an empty variable keeps
        # the previous hosted image, and the old event/attempt self-hosted
        # branch stays gone.
        focused = job("b62-tests-only-tests", self.source)
        self.assertIn(
            "runs-on: ${{ fromJSON(vars.CI_RUNNER_LABELS || '[\"ubuntu-24.04\"]') }}",
            focused,
        )
        for retired in ("padiem-com2-ci", "run_attempt", "tests_only_runner"):
            self.assertNotIn(retired, focused)
        for marker in ("actions/setup-python", "actions/setup-node", "setup-uv",
                       "playwright install --only-shell chromium", "actions/cache/restore",
                       "actions/cache/save", "if: always()", "persist-credentials: false"):
            self.assertIn(marker, focused)
        workflows = WORKFLOW.parent
        engine = (workflows / "padiem-ai-engine-ci.yml").read_text(encoding="utf-8")
        browser = (workflows / "b62-browser-qa-unified.yml").read_text(encoding="utf-8")
        boot = (workflows / "deploy-bundle-boot-test.yml").read_text(encoding="utf-8")
        self.assertNotIn("'apps/padiem-chat/tests/**'", engine)
        self.assertIn('paths-ignore:\n      - "apps/padiem-chat/tests/**"', browser)
        self.assertIn("      - 'apps/padiem-chat/**'\n      - '!apps/padiem-chat/tests/**'", boot)

    def test_chat_tests_only_path_filters_do_not_skip_mixed_changes(self):
        from fnmatch import fnmatchcase

        def triggered(workflow, changed):
            block = _trigger_block((WORKFLOW.parent / workflow).read_text(encoding="utf-8"), "pull_request")
            ignored = "paths-ignore:" in block
            mode = "paths-ignore:" if ignored else "paths:"
            rules = re.findall(r"""^\s*-\s+['"]([^'"]+)['"]\s*$""", block.split(mode, 1)[1], re.M)
            self.assertTrue(rules, workflow)
            def selected(path):
                match = False
                for rule in rules:
                    if fnmatchcase(path, rule.lstrip("!")):
                        match = not rule.startswith("!")
                return not match if ignored else match
            return any(selected(path) for path in changed)

        tests = ["apps/padiem-chat/tests/test_example.py", "apps/padiem-chat/tests/_support/example.py"]
        cases = (
            ("padiem-ai-engine-ci.yml", "apps/padiem-chat/app/worker_config.py"),
            ("b62-browser-qa-unified.yml", "apps/padiem-chat/static/app.js"),
            ("deploy-bundle-boot-test.yml", "apps/padiem-chat/app/factory.py"),
        )
        for workflow, source in cases:
            with self.subTest(workflow=workflow):
                self.assertFalse(triggered(workflow, tests))
                self.assertTrue(triggered(workflow, [source]))
                self.assertTrue(triggered(workflow, [*tests, source]))

    def test_preflight_workflows_cancel_only_older_runs_of_same_pr(self):
        for name in """b66-public-standard-template-contract b66-quote-model-benchmark connector-resident-merge-safety oracle-com2-monitor-contract-tests padiem-voice-stt-ci tutorial-generation-contract validate-boot-recovery validate-chat-com2-packaging validate-chat-front validate-chat-pages validate-file-lane-com2-packaging validate-offsite-backup validate-padiem-broker validate-restart-policy b62-b66-production-browser-canary-contract nightly-main-full-suite b62-automation-canary-gate b62-automation-scheduler-config-gate b62-current-main-production-deploy-trigger""".split():
            wf = (WORKFLOW.parent / (name + ".yml")).read_text(encoding="utf-8")
            self.assertIn("github.event.pull_request.number", wf)
            self.assertIn("cancel-in-progress: ${{ github.event_name == 'pull_request' }}", wf)

    def test_heavy_schedules_stay_in_kst_night_window(self):
        for name in ("b62-chat-pixel-nightly.yml", "future-date-rehearsal-8059.yml"):
            text = (WORKFLOW.parent / name).read_text(encoding="utf-8")
            self.assertNotIn("  push:\n", text)
            self.assertNotIn("  pull_request:\n", text)
            self.assertIn("  workflow_dispatch:", text)
            schedules = re.findall(r'cron: "(\d+) (\d+) \* \* \*"', text)
            self.assertTrue(schedules)
            for minute, hour in schedules:
                clock = ((int(hour) + 9) % 24) * 60 + int(minute)
                self.assertTrue(120 <= clock < 300)

    @unittest.skipUnless(os.name == "posix", "POSIX aggregate shell")
    def test_main_light_aggregate_rejects_unexpected_heavy_or_failed_light_job(self):
        script = textwrap.dedent(self.aggregate.split("        run: |\n", 1)[1].split("\n      - name:", 1)[0])
        keys = ("CONTRACT_RESULT", "MIXED_RESULT", "TESTS_RESULT", "SOURCE_READ_RESULT",
                "CHAT_RESULT", "PARSER_RESULT", "ATTEMPT_RESULT", "FULL_RESULT",
                "WORKER_RESULT", "MM_RESULT", "UI_RESULT", "QUICK_RESULT")
        # #9991: the date-dependent golden lane runs on every non-draft event,
        # main push included, so the light aggregate must see it succeed.
        env = dict(os.environ, MAIN_PUSH="true", PLAN_RESULT="success", LANE="full",
                   SCOPE="full", DATE_GOLDEN_RESULT="success",
                   **dict.fromkeys(keys, "skipped"))
        def run(**changes):
            return subprocess.run(["bash", "-c", script], env=dict(env, **changes),
                                  capture_output=True, text=True, timeout=10).returncode
        self.assertEqual(run(), 0)
        self.assertEqual(run(SCOPE="static_only", UI_RESULT="success"), 0)
        self.assertEqual(run(LANE="model_registration_only", QUICK_RESULT="success"), 0)
        self.assertNotEqual(run(PLAN_RESULT="failure"), 0)
        self.assertNotEqual(run(DATE_GOLDEN_RESULT="failure"), 0)
        self.assertNotEqual(run(DATE_GOLDEN_RESULT="skipped"), 0)
        self.assertNotEqual(run(CHAT_RESULT="success"), 0)
        self.assertNotEqual(run(SCOPE="static_only", UI_RESULT="failure"), 0)

    def test_main_push_is_light_and_nightly_keeps_heavy_jobs(self):
        for name in ("b62-ui-contract-tests", "b62-ui-mixed-tests", "b62-tests-only-tests",
                     "b62-source-read-tests", "b62-core-parser-focused",
                     "b62-b14-attempt-focused", "b62-worker-suite", "b14-multimodal-test"):
            self.assertIn("github.event_name != 'push'", job(name, self.source))
        for name in ("b62-chat-pytest", "engine-full-regression", "b14-full-regression",
                     "b62-full-suite"):
            block = job(name, self.source)
            condition = next(line for line in block.splitlines() if line.strip().startswith("if:"))
            self.assertIn("github.event_name == 'schedule'", condition)
            self.assertIn("github.event_name == 'workflow_dispatch'", condition)
            self.assertNotIn("github.event_name == 'push'", condition)
        self.assertIn("B62_CI_MODE=MAIN_LIGHT", self.aggregate)

    def test_tests_only_change_runs_each_changed_module(self):
        # #6810: a tests-only PR used to run no pytest module at all.
        focused = job("b62-tests-only-tests", self.source)
        self.assertIn("name: B62 tests-only changed pytest", focused)
        self.assertIn("needs: registry-ci-plan", focused)
        self.assertIn("scope == 'tests_only'", focused)
        self.assertIn(
            "TESTS_ONLY_MODULES: ${{ needs.registry-ci-plan.outputs.tests_only_tests }}",
            focused,
        )
        # An unexpected empty list, count, path or module result fails closed.
        self.assertIn('if [ -z "$TESTS_ONLY_MODULES" ]; then', focused)
        self.assertIn("B62_TESTS_ONLY=EMPTY", focused)
        self.assertIn('test "${#modules[@]}" -ge 1', focused)
        self.assertIn('test "${#modules[@]}" -le 100', focused)
        self.assertIn('uv run --locked --no-sync python -u ../../.github/scripts/b62_run_tests_only_modules.py "${modules[@]}"', focused)
        self.assertIn("tests_only_tests: ${{ steps.classify-b62.outputs.tests_only_tests }}", self.plan)
        self.assertIn("needs.b62-tests-only-tests.result", self.aggregate)
        self.assertIn('elif [ "$SCOPE" = tests_only ]; then', self.aggregate)
        self.assertIn('test "$TESTS_RESULT" = success', self.aggregate)
        self.assertIn("B62_CI_MODE=TESTS_ONLY_TARGETED", self.aggregate)
        # The Worker lane still runs for test-only edits; its source is unchanged.
        self.assertIn('test "$WORKER_RESULT" = success', self.aggregate)

    def test_chat_source_change_runs_the_full_chat_suite(self):
        # #6801: chat_only PRs used to run no Chat pytest module at all.
        chat_job = job("b62-chat-pytest", self.source)
        self.assertIn("name: B62 Chat full pytest (app change)", chat_job)
        self.assertIn("needs: registry-ci-plan", chat_job)
        self.assertIn("needs.registry-ci-plan.outputs.chat_source_changed == 'true'", chat_job)
        self.assertIn("Run the full B62 Chat pytest suite (fail closed)", chat_job)
        self.assertIn("uv run --locked python -m pytest -q", chat_job)
        # The full suite runs in four fixed shards at once; a failed shard
        # never cancels the others and the aggregate reads the whole matrix.
        self.assertIn("shard: [1, 2, 3, 4]", chat_job)
        self.assertIn("fail-fast: false", chat_job)
        self.assertIn("SHARDS: 4", chat_job)
        # The split is by measured time; the script fails closed unless every
        # file lands in exactly one shard (test_b62_chat_pytest_shards.py).
        self.assertIn('b62_chat_pytest_shards.py --shards "$SHARDS" --shard "$SHARD"', chat_job)
        self.assertIn('test "${#mine[@]}" -gt 0', chat_job)
        self.assertIn('B62_CHAT_SHARD_LIST="$RUNNER_TEMP/b62-chat-shard-files.txt"', chat_job)
        self.assertIn("-p b62_shard_select tests", chat_job)
        self.assertIn("chat_source_changed: ${{ steps.classify-b62.outputs.chat_source_changed }}", self.plan)
        self.assertIn("needs.b62-chat-pytest.result", self.aggregate)
        self.assertIn('test "$CHAT_RESULT" = success', self.aggregate)
        self.assertIn('test "$CHAT_RESULT" = skipped', self.aggregate)

    def test_b14_only_keeps_full_b62_chat_b14_and_worker_bundle_gates(self):
        # The b14_only shortcut is allowed only at the live Workerd step.
        # All other gates and the registry-only branch are unchanged.
        # CTO 2026-11-02: the host suite itself is the nightly/manual run, so
        # its lane exclusion became an event gate instead.
        self.assertIn(
            "if: ${{ (github.event_name == 'schedule' || github.event_name == 'workflow_dispatch') "
            "&& needs.registry-ci-plan.result == 'success' }}",
            self.host,
        )
        self.assertIn("needs.registry-ci-plan.outputs.lane != 'model_registration_only'",
                      self.worker)
        self.assertIn("B62 Chat and eligible Core tests", self.host)
        self.assertIn("b62_worker_prewarm_overlap.sh", self.worker)
        self.assertIn("Verify vendored Worker dependency versions", self.worker)
        self.assertIn("pywrangler deploy --dry-run", self.worker)
        self.assertNotIn("b14_only", job("b14-multimodal-test", self.source))
        self.assertIn('test "$FULL_RESULT" = "$EXPECTED_FOCUSED_FULL"', self.aggregate)
        self.assertIn('test "$WORKER_RESULT" = success', self.aggregate)
        # B14 test/source scopes keep the B14 contract gate; B14 source-only
        # changes stay fail-closed.
        self.assertEqual(self.aggregate.count('test "$MM_RESULT" = success'), 2)
        self.assertIn('if [ "$SCOPE" = b14_only ]; then', self.aggregate)
        self.assertIn('case "$MM_RESULT" in', self.aggregate)
        self.assertIn('success|failure)', self.aggregate)

    def test_registry_quick_path_still_has_aggregator_and_is_not_blocked(self):
        self.assertIn("if: ${{ needs.registry-ci-plan.outputs.lane == 'model_registration_only' }}", self.registry)
        self.assertIn('test "$QUICK_RESULT" = success', self.aggregate)
        self.assertIn('test "$FULL_RESULT" = "$EXPECTED_FOCUSED_FULL"', self.aggregate)
        self.assertIn('test "$WORKER_RESULT" = skipped', self.aggregate)
        self.assertIn('test "$MM_RESULT" = skipped', self.aggregate)

    def test_b14_multimodal_runner_preserves_pilot_tests_with_pinned_uv(self):
        pilot = job("b14-multimodal-test", self.source)
        self.assertIn('python-version: "3.12"', pilot)
        self.assertIn("astral-sh/setup-uv@c771a70e6277c0a99b617c7a806ffedaca235ff9", pilot)
        self.assertIn('version: "0.13.5"', pilot)
        self.assertIn("uv pip install --system -e . 'pytest>=8.3,<9' 'pytest-asyncio>=0.24,<1'", pilot)
        self.assertIn("python -m compileall -q app/pilot app/factory.py", pilot)
        self.assertIn("python -m pytest -q tests/test_multimodal.py tests/test_pilot.py", pilot)
        self.assertNotIn("python -m pip install", pilot)

    def test_b14_multimodal_runner_only_skips_proven_static_and_ui_mixed(self):
        pilot = job("b14-multimodal-test", self.source)
        # Registration-only already uses its own quick contract; no broad skip
        # is allowed for chat_only, mixed/Core, B14, unknown or manual cases.
        self.assertIn("needs: registry-ci-plan", pilot)
        self.assertIn(
            "needs.registry-ci-plan.outputs.lane != 'model_registration_only' "
            "&& needs.registry-ci-plan.outputs.scope != 'static_only' "
            "&& needs.registry-ci-plan.outputs.scope != 'ui_mixed'",
            pilot,
        )
        self.assertIn('SCOPE: ${{ needs.registry-ci-plan.outputs.scope }}', self.aggregate)
        self.assertIn('elif [ "$SCOPE" = static_only ]; then', self.aggregate)
        self.assertIn('test "$MM_RESULT" = skipped', self.aggregate)
        self.assertIn('test "$MM_RESULT" = success', self.aggregate)
        self.assertIn('test "$FULL_RESULT" = "$EXPECTED_FOCUSED_FULL"', self.aggregate)
        self.assertIn('test "$WORKER_RESULT" = success', self.aggregate)
        self.assertIn('test "$QUICK_RESULT" = skipped', self.aggregate)

    def test_product_lane_keeps_b14_contract_independent_from_product_e2e(self):
        # #5002: a B14 outage must not chain-fail the product regression lane.
        # The B14 job remains in `needs` so a missing/skipped run still fails
        # closed, while its own failure is reported separately and owned by
        # #4318 instead of being repeated per product.
        self.assertIn(
            "needs: [registry-ci-plan, b62-static-ui, b62-ui-contract-tests, b62-ui-mixed-tests, b62-tests-only-tests, b62-source-read-tests, b62-chat-pytest, b62-core-parser-focused, b62-b14-attempt-focused, b62-full-suite, "
            "b62-worker-suite, b14-multimodal-test, b62-registry-contract, b62-date-golden-contract]",
            self.aggregate,
        )
        self.assertIn('case "$MM_RESULT" in', self.aggregate)
        self.assertIn('success|failure)', self.aggregate)
        self.assertIn('B14 contract lane did not execute', self.aggregate)
        self.assertIn('B14_CONTRACT_RESULT=$MM_RESULT', self.aggregate)
        self.assertIn('Record independent result boundaries (#5002)', self.aggregate)
        self.assertIn('if [ "$FULL_RESULT" = success ]; then', self.aggregate)
        self.assertIn('PRODUCT_E2E_BYOK=INTEGRATION_MOCK', self.aggregate)
        self.assertIn('PRODUCT_E2E_BYOK=NOT_RUN (product regression did not pass', self.aggregate)
        self.assertIn('PRODUCT_E2E_BYOK_LIVE=NOT_RUN', self.aggregate)
        self.assertIn('B14_E2E=NOT_RUN', self.aggregate)
        self.assertIn('FIRST_B14_FAILURE_EVIDENCE=record the first failure once in #4318',
                      self.aggregate)
        # A B14 source change remains gated by its own contract; product
        # scopes accept an executed-but-failed B14 lane, while skipped or
        # cancelled execution is a fan-in configuration error.
        full_branch = self.aggregate.split(
            'echo \'B62_CI_MODE=UI_MIXED_TARGETED\'')[1]
        full_branch = full_branch.split('echo \'B62_CI_MODE=FULL\'')[0]
        self.assertIn('if [ "$SCOPE" = b14_only ]; then', full_branch)
        self.assertIn('test "$MM_RESULT" = success', full_branch)
        self.assertIn('case "$MM_RESULT" in', full_branch)
        self.assertIn('success|failure)', full_branch)
        b14_tests_only_branch = self.aggregate.split(
            'elif [ "$SCOPE" = b14_tests_only ]')[1]
        b14_tests_only_branch = b14_tests_only_branch.split(
            'elif [ "$SCOPE" = static_only ]')[0]
        self.assertIn('test "$MM_RESULT" = success', b14_tests_only_branch)

    def test_classifier_tests_and_pr_paths_retained_with_unfiltered_main(self):
        # Chat merge gate: the PR path list moved from the trigger into the
        # classifier, so the workflow runs on every PR and the gate reports.
        paths = (WORKFLOW.parents[1] / "scripts" / "b62_chat_pr_paths.py").read_text(encoding="utf-8")
        self.assertIn("test_3989_b62_parallel_runtime_jobs.py -q", self.plan)
        self.assertEqual(paths.count('    ".github/tests/test_3989_b62_parallel_runtime_jobs.py",'), 1)
        self.assertIn("b62_ci_impact_scope_3989.py", self.plan)
        self.assertEqual(paths.count('    ".github/workflows/b62-padiem-chat-ci.yml",'), 1)
        self.assertNotIn("    paths:", _trigger_block(self.source, "pull_request"))

    def test_unrelated_pr_requires_every_chat_lane_skipped(self):
        # A PR the classifier proved unrelated passes the aggregate only when
        # the plan and the date goldens succeeded and every other lane skipped.
        self.assertIn('if [ "$SCOPE" = unrelated ]; then', self.aggregate)
        branch = self.aggregate.split('if [ "$SCOPE" = unrelated ]; then')[1].split("          fi\n")[0]
        self.assertLess(self.aggregate.index('test "$DATE_GOLDEN_RESULT" = success'),
                        self.aggregate.index('if [ "$SCOPE" = unrelated ]; then'))
        for name in ("CONTRACT", "MIXED", "TESTS", "SOURCE_READ", "CHAT", "PARSER", "ATTEMPT",
                     "FULL", "WORKER", "MM", "UI", "QUICK"):
            self.assertIn(f'"${name}_RESULT"', branch)
        self.assertIn('test "$result" = skipped', branch)
        self.assertIn("echo 'B62_CI_MODE=UNRELATED'", branch)
        for name in ("b62-worker-suite", "b14-multimodal-test"):
            self.assertIn("needs.registry-ci-plan.outputs.scope != 'unrelated'", job(name, self.source))



    def test_full_regression_runs_only_on_the_nightly_or_manual_events(self):
        # CTO 2026-11-02: the 03:00 KST main run (and an explicit dispatch) is
        # the only place the complete Chat regression executes. Every PR and
        # every main push must leave it for the night.
        expression = re.search(r"^    if: \$\{\{ (.+) \}\}$", self.host, re.M).group(1)
        for event in ("push", "pull_request", "schedule", "workflow_dispatch"):
            for ref in ("refs/heads/main", "refs/heads/feature", "refs/pull/1/merge"):
                for result in ("success", "failure", "skipped"):
                    with self.subTest(event=event, ref=ref, result=result):
                        replacements = {
                            "github.event_name": repr(event),
                            "github.ref": repr(ref),
                            "needs.registry-ci-plan.result": repr(result),
                        }
                        evaluated = expression
                        for key, value in replacements.items():
                            evaluated = evaluated.replace(key, value)
                        evaluated = evaluated.replace("&&", "and").replace("||", "or")
                        expected = result == "success" and event in (
                            "schedule", "workflow_dispatch")
                        self.assertEqual(eval(evaluated, {"__builtins__": {}}), expected)

    # CTO 2026-11-02: e2e 3098 was a nightly/manual check only.
    # CTO 2026-11-17 (#7902, shipped by #7912): it also runs on PRs that change
    # apps/padiem-chat/static/*.js, and never on a main push.
    def test_main_push_has_no_path_filter_and_e2e_runs_nightly_and_only_on_static_js_prs(self):
        push = self.source.split("  push:\n", 1)[1].split("  pull_request:", 1)[0]
        self.assertEqual(push.strip(), "branches: [main]")
        e2e = (WORKFLOW.parent / "web-desktop-nonmodel-e2e.yml").read_text(encoding="utf-8")
        self.assertNotIn("  push:\n", e2e)
        self.assertIn('  schedule:\n    - cron: "0 18 * * *"\n', e2e)
        self.assertIn("  workflow_dispatch:\n", e2e)
        pr = _trigger_block(e2e, "pull_request")
        self.assertIsNotNone(pr, "e2e must keep a pull_request trigger")
        self.assertIn("paths:", pr, "a pull_request trigger without paths is not allowed")
        paths = re.findall(r'^\s*-\s+"([^"]+)"\s*$', pr, re.M)
        self.assertTrue(paths, "pull_request.paths must be a non-empty list")
        for path in paths:
            self.assertTrue(
                path.startswith("apps/padiem-chat/static/*.js"),
                f"unexpected pull_request path: {path}",
            )
        block = job("e2e", e2e)
        self.assertIsNone(re.search(r"^    if:", block, re.M))
        self.assertIn("os: [ubuntu-latest, windows-latest]", block)
        self.assertIn("uv run --locked python -m pytest ../../tests/e2e -q", block)

    @unittest.skipUnless(os.name == "posix", "the probe runner contracts exercise POSIX process groups (setsid)")
    def test_nightly_aggregate_requires_full_success_without_changing_pr_lane_results(self):
        script = self.aggregate.split("        run: |\n", 1)[1].split("\n      - name:", 1)[0]
        script = textwrap.dedent(script)
        self.assertIn("NIGHTLY: ${{ github.event_name == 'schedule' || github.event_name == 'workflow_dispatch' }}",
                      self.aggregate)
        cases = (
            ("model_registration_only", "full", ("QUICK_RESULT",)),
            ("full", "b14_tests_only", ("MM_RESULT",)),
            ("full", "b14_attempt_only", ("ATTEMPT_RESULT",)),
            ("full", "core_focused_only", ("PARSER_RESULT",)),
            ("full", "static_only", ("UI_RESULT",)),
            ("full", "ui_mixed", ("UI_RESULT", "MIXED_RESULT")),
            ("full", "full", ("WORKER_RESULT", "MM_RESULT")),
            ("full", "b14_only", ("WORKER_RESULT", "MM_RESULT")),
        )
        result_keys = ("UI_RESULT", "MIXED_RESULT", "PARSER_RESULT", "ATTEMPT_RESULT",
                       "WORKER_RESULT", "MM_RESULT", "QUICK_RESULT")
        for nightly in (False, True):
            for lane, scope, selected in cases:
                env = dict(os.environ, LANE=lane, SCOPE=scope, PLAN_RESULT="success",
                           DATE_GOLDEN_RESULT="success",
                           NIGHTLY=str(nightly).lower(),
                           STATIC_CHANGED="false", CONTRACT_RESULT="skipped",
                           CHAT_SOURCE_CHANGED="false", CHAT_RESULT="skipped",
                           **{key: "success" if key in selected else "skipped" for key in result_keys})
                # Only the nightly/manual run executes the full suite; every PR
                # and main push must prove it was skipped.
                expected_full = "success" if nightly else "skipped"
                for result in ("success", "failure", "skipped", "cancelled"):
                    with self.subTest(nightly=nightly, lane=lane, scope=scope, result=result):
                        proc = subprocess.run(["bash", "-c", script], env=dict(env, FULL_RESULT=result),
                                              capture_output=True, text=True, encoding="utf-8", timeout=10)
                        self.assertEqual(proc.returncode == 0, result == expected_full, proc.stderr)
                # The nightly exception cannot waive an unrelated required lane failure.
                required_results = ("PLAN_RESULT", "DATE_GOLDEN_RESULT", *selected)
                if scope == "full" and lane == "full":
                    # #5002: the independent B14 failure is not a product gate.
                    required_results = tuple(key for key in required_results if key != "MM_RESULT")
                for required in required_results:
                    proc = subprocess.run(
                        ["bash", "-c", script],
                        env=dict(env, FULL_RESULT=expected_full, **{required: "failure"}),
                        capture_output=True, text=True, encoding="utf-8", timeout=10,
                    )
                    self.assertNotEqual(proc.returncode, 0, required)

        # #6783: a static change must prove the discovered contract suite ran.
        base_static = dict(
            os.environ, LANE="full", SCOPE="static_only", PLAN_RESULT="success",
            DATE_GOLDEN_RESULT="success",
            NIGHTLY="false", FULL_RESULT="skipped", UI_RESULT="success",
            MIXED_RESULT="skipped", PARSER_RESULT="skipped", ATTEMPT_RESULT="skipped",
            WORKER_RESULT="skipped", MM_RESULT="skipped", QUICK_RESULT="skipped",
            STATIC_CHANGED="true", UI_CONTRACT="tests/test_ui.py", CONTRACT_RESULT="success",
            CHAT_SOURCE_CHANGED="false", CHAT_RESULT="skipped",
        )
        proc = subprocess.run(["bash", "-c", script], env=base_static,
                              capture_output=True, text=True, encoding="utf-8", timeout=10)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        for contract in ("failure", "skipped", "cancelled"):
            proc = subprocess.run(["bash", "-c", script],
                                  env=dict(base_static, CONTRACT_RESULT=contract),
                                  capture_output=True, text=True, encoding="utf-8", timeout=10)
            self.assertNotEqual(proc.returncode, 0, contract)
        proc = subprocess.run(["bash", "-c", script], env=dict(base_static, UI_CONTRACT=""),
                              capture_output=True, text=True, encoding="utf-8", timeout=10)
        self.assertNotEqual(proc.returncode, 0, "empty discovery must fail closed")

        # #6801: an app/worker source change must prove the full Chat pytest ran;
        # any other change set must prove the lane did not run.
        base_chat = dict(
            os.environ, LANE="full", SCOPE="chat_only", PLAN_RESULT="success",
            DATE_GOLDEN_RESULT="success",
            NIGHTLY="false", FULL_RESULT="skipped", UI_RESULT="skipped",
            MIXED_RESULT="skipped", PARSER_RESULT="skipped", ATTEMPT_RESULT="skipped",
            WORKER_RESULT="success", MM_RESULT="success", QUICK_RESULT="skipped",
            STATIC_CHANGED="false", CONTRACT_RESULT="skipped", TESTS_RESULT="skipped",
            CHAT_SOURCE_CHANGED="true", CHAT_RESULT="success",
        )
        proc = subprocess.run(["bash", "-c", script], env=base_chat,
                              capture_output=True, text=True, encoding="utf-8", timeout=10)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        for chat in ("failure", "skipped", "cancelled"):
            proc = subprocess.run(["bash", "-c", script],
                                  env=dict(base_chat, CHAT_RESULT=chat),
                                  capture_output=True, text=True, encoding="utf-8", timeout=10)
            self.assertNotEqual(proc.returncode, 0, chat)
        proc = subprocess.run(
            ["bash", "-c", script],
            env=dict(base_chat, CHAT_SOURCE_CHANGED="false", CHAT_RESULT="skipped"),
            capture_output=True, text=True, encoding="utf-8", timeout=10,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        proc = subprocess.run(
            ["bash", "-c", script],
            env=dict(base_chat, CHAT_SOURCE_CHANGED="false", CHAT_RESULT="success"),
            capture_output=True, text=True, encoding="utf-8", timeout=10,
        )
        self.assertNotEqual(proc.returncode, 0, "an unexpected chat lane run must fail closed")

    def _exercise_host_overlap(self, scope="full", fail_target=""):
        script = WORKFLOW.parents[1] / "scripts" / "b62_host_pytest_overlap_4070.sh"
        with tempfile.TemporaryDirectory(prefix="b62-host-overlap-contract-") as dirname:
            tmp = Path(dirname)
            marker = tmp / "calls.log"
            fake_uv = tmp / "uv"
            fake_uv.write_text(
                "#!/usr/bin/env bash\n"
                'printf "start:%s:%s\\n" "$PWD" "$*" >> "$B62_TEST_MARKER"\n'
                'sleep 0.20\n'
                'printf "finish:%s:%s\\n" "$PWD" "$*" >> "$B62_TEST_MARKER"\n'
                'case "$PWD" in\n'
                '  */packages/padiem-ai-core) test "$B62_FAIL_TARGET" != core || exit 17 ;;\n'
                '  */apps/padiem-chat) test "$B62_FAIL_TARGET" != chat || exit 18 ;;\n'
                '  *) exit 41 ;;\n'
                'esac\n'
                'echo "FAKE_PYTEST_PASS:$PWD"\n',
                encoding="utf-8",
            )
            fake_uv.chmod(0o755)
            env = os.environ.copy()
            env["B62_TEST_MARKER"] = str(marker)
            env["B62_CI_IMPACT_SCOPE"] = scope
            env["B62_FAIL_TARGET"] = fail_target
            env["TMPDIR"] = str(tmp)
            env["FAKE_UV_DIR"] = str(tmp)
            # The bash one-liner invokes the script through $OVERLAP_SCRIPT;
            # without this the job ran `bash ""` and no call was ever recorded
            # (the Windows runner never saw it — the contract is POSIX-scoped).
            env["OVERLAP_SCRIPT"] = str(script)
            # The fake uv must win command lookup inside MSYS bash: resolve the
            # dir natively in bash, grant the exec bit with bash's own chmod,
            # then prepend it to PATH. A Python chmod and a drive-letter PATH
            # entry do neither on Windows.
            result = subprocess.run(
                ["bash", "-c",
                 'FAKE_BIN="$(cd "$FAKE_UV_DIR" && pwd)" || exit 9\n'
                 'chmod +x "$FAKE_BIN/uv" 2>/dev/null || true\n'
                 'export PATH="$FAKE_BIN:$PATH"\n'
                 'bash "$OVERLAP_SCRIPT"'],
                capture_output=True, text=True, encoding="utf-8",
                env=env, timeout=15, check=False,
            )
            return result, marker.read_text(encoding="utf-8").splitlines()

    @unittest.skipUnless(os.name == "posix", "the probe runner contracts exercise POSIX process groups (setsid)")
    def test_chat_and_core_full_scope_overlap_without_extra_runner(self):
        proc, lines = self._exercise_host_overlap("full")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(len(lines), 4)
        self.assertTrue(lines[0].startswith("start:"))
        self.assertTrue(lines[1].startswith("start:"))
        self.assertTrue(all(line.startswith("finish:") for line in lines[2:]))
        self.assertTrue(any("/packages/padiem-ai-core" in l for l in lines))
        self.assertTrue(any("/apps/padiem-chat" in l for l in lines))
        self.assertIn("B62_CHAT_PYTEST=PASS", proc.stdout)
        self.assertIn("B62_CORE_PYTEST=PASS", proc.stdout)
        self.assertIn("B62_HOST_PYTEST_OVERLAP=PASS", proc.stdout)

    @unittest.skipUnless(os.name == "posix", "the probe runner contracts exercise POSIX process groups (setsid)")
    def test_scope_preserves_original_core_skip_without_skipping_chat(self):
        for scope in ("chat_only", "static_only", "tests_only", "b14_only"):
            with self.subTest(scope=scope):
                proc, lines = self._exercise_host_overlap(scope)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(len(lines), 2)
                self.assertTrue(all("/apps/padiem-chat" in line for line in lines))
                self.assertIn("B62_CHAT_PYTEST=PASS", proc.stdout)
                self.assertIn("B62_CORE_PYTEST=SKIPPED_PROVEN_UNCHANGED", proc.stdout)

    @unittest.skipUnless(os.name == "posix", "the probe runner contracts exercise POSIX process groups (setsid)")
    def test_unknown_scope_fails_closed_to_both_suites(self):
        proc, lines = self._exercise_host_overlap("unknown")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(len(lines), 4)
        self.assertIn("B62_HOST_PYTEST_SCOPE_UNCERTAIN=", proc.stderr)
        self.assertIn("B62_CORE_PYTEST=PASS", proc.stdout)

    @unittest.skipUnless(os.name == "posix", "the probe runner contracts exercise POSIX process groups (setsid)")
    def test_either_suite_failure_propagates_after_other_finishes(self):
        for target in ("chat", "core"):
            with self.subTest(target=target):
                proc, lines = self._exercise_host_overlap("full", target)
                self.assertNotEqual(proc.returncode, 0)
                self.assertEqual(len(lines), 4)
                self.assertIn("B62_HOST_PYTEST_OVERLAP=FAIL", proc.stderr)
                self.assertIn(f"B62_{target.upper()}_PYTEST=FAIL", proc.stderr)
                opposite = "CORE" if target == "chat" else "CHAT"
                self.assertIn(f"B62_{opposite}_PYTEST=PASS", proc.stderr)


if __name__ == "__main__":
    unittest.main()
