"""Regression tests for B62 PR path routing and fail-open behavior."""
import importlib.util
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import URLError

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / ".github" / "scripts" / "b62_browser_qa_path_plan.py"
spec = importlib.util.spec_from_file_location("b62_qa_plan", SCRIPT)
planner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(planner)
FOLDER = ROOT / ".github" / "workflows"
MASTER = FOLDER / "b62-browser-qa-unified.yml"


class B62UnifiedBrowserQAContract(unittest.TestCase):
    def setUp(self):
        self.paths = planner.load_paths()

    def test_b14_attempt_policy_only_skips_browser_journeys(self):
        paths = {
            "apps/padiem-chat/app/b14_client.py",
            "apps/padiem-chat/tests/test_owner_tier_fallback_dispatch_261015.py",
        }
        statuses = {path: "modified" for path in paths}
        selected = planner.choose_lanes(paths, self.paths, statuses=statuses, expected_files=len(paths))
        self.assertTrue(selected)
        self.assertFalse(any(selected.values()))
        mixed = paths | {"apps/padiem-chat/static/app.js"}
        actual = planner.choose_lanes(mixed, self.paths, statuses={path: "modified" for path in mixed}, expected_files=len(mixed))
        self.assertTrue(any(actual.values()))

    def test_one_workflow_owns_all_seventeen_original_scenarios_in_five_groups(self):
        import re
        master=MASTER.read_text(encoding="utf-8")
        heads=list(re.finditer(r"(?m)^  ([a-z][a-z0-9-]+):$",master))
        jobs={m.group(1):master[m.end():heads[i+1].start() if i+1<len(heads) else len(master)] for i,m in enumerate(heads)}
        self.assertEqual(len(self.paths),17)
        self.assertEqual(len(jobs),6)
        self.assertIn("plan",jobs)
        for mark in ("  pull_request:","  workflow_dispatch:","pull-requests: read","cancel-in-progress: true","python .github/scripts/b62_browser_qa_path_plan.py","B62_MANUAL_LANE:"):
            self.assertIn(mark,master)
        self.assertEqual(master.count("Cache pinned Playwright Chromium"),5)
        records=re.findall(r"Record scenario: ([a-z-]+)",master)
        self.assertEqual(len(records),17)
        self.assertEqual(set(records),set(self.paths))
        for lane in self.paths:
            with self.subTest(lane=lane):
                self.assertIn("          - "+lane+"\n",master)
                self.assertIn("needs.plan.outputs."+lane.replace("-","_"),master)
        self.assertEqual([f.name for f in FOLDER.glob("b62-*-browser-qa.yml")],[])

    def test_official_ubuntu_mirror_covers_all_groups_and_preserves_full_browser_dependency_contract(self):
        import re
        master=MASTER.read_text(encoding="utf-8")
        heads=list(re.finditer(r"(?m)^  ([a-z][a-z0-9-]+):$",master))
        jobs={m.group(1):master[m.end():heads[i+1].start() if i+1<len(heads) else len(master)] for i,m in enumerate(heads)}
        self.assertEqual(master.count("uv run playwright install-deps chromium"),5)
        self.assertEqual(master.count("uv run playwright install --only-shell chromium"),5)
        for name,source in jobs.items():
            if name=="plan":continue
            with self.subTest(group=name):
                for marker in ("Select Ubuntu archive for Playwright OS dependencies","Install Chromium system libraries","Install Chromium browser"):
                    self.assertEqual(source.count("name: "+marker),1)
        script=(ROOT/".github/scripts/b62_playwright_apt_mirror_3989.sh").read_text(encoding="utf-8")
        for required in ("ubuntu-24.04","azure.archive.ubuntu.com/ubuntu/","archive.ubuntu.com/ubuntu/","set -euo pipefail","B62_APT_INSTALL_CONTRACT=PLAYWRIGHT_WITH_DEPS_UNCHANGED"):
            self.assertIn(required,script)
        self.assertNotIn("apt-get install",script)
        self.assertNotIn("apt-get update",script)

    def test_targeted_manual_dispatch_matches_original_one_job_behavior(self):
        for lane in self.paths:
            with self.subTest(lane=lane):
                actual = planner.choose_manual_lanes(lane, self.paths)
                self.assertEqual([job for job, enabled in actual.items() if enabled], [lane])
        self.assertTrue(all(planner.choose_manual_lanes("all", self.paths).values()))
        for invalid in ("", "ALL", "unknown-job", " b62 ", "production-deploy"):
            with self.subTest(invalid=invalid):
                with self.assertRaises(ValueError):
                    planner.choose_manual_lanes(invalid, self.paths)

    def test_runtime_changes_select_affected_lanes(self):
        chosen = planner.choose_lanes({"apps/padiem-chat/static/app.js"}, self.paths)
        self.assertEqual(sum(chosen.values()), 16)
        self.assertFalse(chosen["mobile-touch-target-qa"])
        self.assertTrue(chosen["browser-qa"])
        self.assertTrue(chosen["accessibility-browser-qa"])

    def test_css_touch_target_selects_all_seventeen(self):
        chosen = planner.choose_lanes({"apps/padiem-chat/static/padiem-first-use.css"}, self.paths)
        self.assertEqual(sum(chosen.values()), 17)

    def test_leaf_owned_ui_modules_select_only_related_browser_journeys(self):
        # Explicit exact leaf paths; shared app, auth, CSS, and unknown scope stay broad.
        cases = {
            "apps/padiem-chat/static/claw-web-xlsx-sources.js": {
                "accessibility-browser-qa", "auth-history-browser-qa",
                "browser-qa", "document-browser-qa", "project-files-browser-qa",
            },
            "apps/padiem-chat/static/conversation-export.js": {
                "accessibility-browser-qa", "auth-history-browser-qa",
                "browser-qa", "conversation-export-browser-qa",
                "error-retry-browser-qa", "saved-outputs-browser-qa",
            },
        }
        for path, expected in cases.items():
            with self.subTest(path=path):
                self.assertEqual({j for j, enabled in planner.choose_lanes({path}, self.paths).items()
                                  if enabled}, expected)
                for shared in ("apps/padiem-chat/static/app.js",
                               "apps/padiem-chat/app/app_factory.py"):
                    self.assertEqual(planner.choose_lanes({path, shared}, self.paths),
                                     planner.choose_lanes({shared}, self.paths))
                self.assertTrue(all(planner.choose_lanes(
                    {path, ".github/ci/b62_browser_qa_paths.json"}, self.paths).values()))
                for job, patterns in self.paths.items():
                    if job == "mobile-touch-target-qa":
                        continue
                    excl = "!" + path
                    if job in expected:
                        self.assertNotIn(excl, patterns)
                    else:
                        self.assertIn(excl, patterns)
                        self.assertGreater(patterns.index(excl),
                                           patterns.index("!apps/padiem-chat/static/b66-quote-runtime.js"))
        self.assertEqual(sum(planner.choose_lanes(
            {"apps/padiem-chat/static/claw-local-handoff.js"}, self.paths).values()), 16)
        self.assertEqual(sum(planner.choose_lanes(
            {"apps/padiem-chat/static/padiem-first-use.css"}, self.paths).values()), 17)

    def test_only_exact_modified_leaf_can_skip_glass_tail(self):
        leafs = planner.GLASS_TAIL_UNCHANGED_LEAVES
        self.assertEqual(leafs, frozenset({
            "apps/padiem-chat/static/claw-web-xlsx-sources.js",
            "apps/padiem-chat/static/conversation-export.js",
        }))
        for leaf in leafs:
            self.assertFalse(planner.require_glass_visual_tail(
                {leaf}, {leaf: "modified"}, expected_files=1))
            self.assertTrue(planner.choose_lanes({leaf}, self.paths)["browser-qa"])
            for status in ("added", "removed", "renamed", "", "copied"):
                self.assertTrue(planner.require_glass_visual_tail(
                    {leaf}, {leaf: status}, expected_files=1))
            # Count mismatch or absent changed_files fails closed.
            for count in (None, 0, 2, True, "1"):
                self.assertTrue(planner.require_glass_visual_tail(
                    {leaf}, {leaf: "modified"}, expected_files=count))
        self.assertFalse(planner.require_glass_visual_tail(
            set(leafs), {p: "modified" for p in leafs},
            expected_files=2))

    def test_glass_tail_fail_closed_for_shared_mixed_unknown_and_manual(self):
        leaf = "apps/padiem-chat/static/conversation-export.js"
        for other in (
            "apps/padiem-chat/static/app.js",
            "apps/padiem-chat/static/index.html",
            "apps/padiem-chat/static/padiem-glass.css",
            "apps/padiem-chat/static/padiem-glass-shell.js",
            "apps/padiem-chat/app/app_factory.py",
            ".github/ci/b62_browser_qa_paths.json",
            ".github/workflows/b62-browser-qa-unified.yml",
        ):
            pair = {leaf, other}
            self.assertTrue(planner.require_glass_visual_tail(
                pair, {p: "modified" for p in pair}, expected_files=2))
        for paths, statuses in (
            (None, None), (set(), {}), ({leaf}, None), ({leaf}, {}),
            ({leaf}, {"other.js": "modified"}),
            ({leaf}, {leaf: "modified", "other.js": "modified"}),
        ):
            self.assertTrue(planner.require_glass_visual_tail(paths, statuses, expected_files=1))
        self.assertTrue(planner.require_glass_visual_tail(
            {leaf}, {leaf: "modified"}, manual=True, expected_files=1))

    def test_glass_tail_workflow_keeps_base_visual_and_evidence_steps(self):
        flow=MASTER.read_text(encoding="utf-8")
        browser=flow.split("\n  qa-shell-visual:\n",1)[1].split("\n  qa-session-conversation:\n",1)[0]
        for marker in ("name: Desktop and mobile browser QA","name: Product surface v2 certification browser QA","name: Upload browser evidence"):
            self.assertIn(marker,browser)
        self.assertEqual(browser.count("b62_browser_qa_tail_parallel.py"),1)
        self.assertIn("glass_visual_tail_required",browser)
        self.assertIn("glass_visual_tail_required=",SCRIPT.read_text(encoding="utf-8"))

    def test_live_dispatcher_output_proves_exact_file_status_and_count(self):
        leaf = "apps/padiem-chat/static/conversation-export.js"
        for status, count, expected in (
            ("modified", 1, "false"),
            ("added", 1, "true"),
            ("renamed", 1, "true"),
            ("modified", 2, "true"),
        ):
            with self.subTest(status=status, count=count):
                with tempfile.TemporaryDirectory() as directory:
                    folder = Path(directory)
                    event_file = folder / "event.json"
                    output_file = folder / "output.txt"
                    event_file.write_text(json.dumps({
                        "pull_request": {"number": 123, "changed_files": count}
                    }), encoding="utf-8")
                    output_file.write_text("", encoding="utf-8")
                    api_rows = [{"filename": leaf, "status": status}]
                    env = {
                        "GITHUB_EVENT_NAME": "pull_request",
                        "GITHUB_EVENT_PATH": str(event_file),
                        "GITHUB_OUTPUT": str(output_file),
                        "GITHUB_API_URL": "https://api.github.com",
                        "GITHUB_REPOSITORY": "skerishKang/ai-revenue-lab",
                        "GITHUB_TOKEN": "fake-test-token",
                    }
                    with patch.dict(os.environ, env):
                        with patch.object(planner, "urlopen", return_value=io.BytesIO(
                            json.dumps(api_rows).encode("utf-8")
                        )):
                            self.assertEqual(planner.main(), 0)
                    results = dict(line.split("=", 1) for line in
                                   output_file.read_text(encoding="utf-8").splitlines())
                    self.assertEqual(results["glass_visual_tail_required"], expected)
                    self.assertEqual(results["browser_qa"], "true")

    def test_test_only_and_worker_only_changes_do_not_run_browser_qa(self):
        for filename in (
            "apps/padiem-chat/tests/test_projects.py",
            "apps/padiem-chat/worker.py",
            "docs/operations/changelog.md",
            "packages/padiem-control-plane/other.py",
        ):
            with self.subTest(filename=filename):
                self.assertFalse(any(planner.choose_lanes({filename}, self.paths).values()))

    def test_core_change_selects_only_deep_research_and_web_search(self):
        chosen = planner.choose_lanes({"packages/padiem-ai-core/padiem_ai_core/router.py"}, self.paths)
        self.assertEqual({job for job, val in chosen.items() if val},
                         {"deep-research-browser-qa", "web-search-browser-qa"})

    def test_one_script_change_selects_only_its_qa(self):
        selected = planner.choose_lanes({".github/scripts/b62_projects_browser_qa.py"}, self.paths)
        self.assertEqual({job for job, val in selected.items() if val}, {"projects-browser-qa"})

    def test_planner_and_manifest_changes_fail_open_to_all(self):
        for filename in planner.PLAN_FILES:
            chosen = planner.choose_lanes({filename}, self.paths)
            self.assertTrue(all(chosen.values()))

    def test_api_or_unknown_state_fails_open_to_all(self):
        self.assertTrue(all(planner.choose_lanes(None, self.paths).values()))
        self.assertIsNone(planner.fetch_changed_paths({}, {}))
        event = {"pull_request": {"number": 123, "changed_files": 3000}}
        env = {"GITHUB_API_URL": "https://api.github.com",
               "GITHUB_REPOSITORY": "skerishKang/ai-revenue-lab", "GITHUB_TOKEN": "dummy"}
        self.assertIsNone(planner.fetch_changed_paths(event, env))
        with patch.object(planner, "urlopen", side_effect=URLError("offline")):
            self.assertIsNone(planner.fetch_changed_paths(
                {"pull_request": {"number": 123, "changed_files": 20}}, env
            ))

    def test_own_dispatcher_changes_trigger_all_lane_checks(self):
        for path in planner.PLAN_FILES:
            self.assertTrue(all(planner.choose_lanes({path}, self.paths).values()))



if __name__ == "__main__":
    unittest.main()