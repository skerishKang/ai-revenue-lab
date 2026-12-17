"""#9770 step 3 contract: merge_group readiness without queue activation.

Pins four things:
- exactly the designed workflows carry a merge_group trigger;
- their pull_request trigger shapes are unchanged (PR behavior intact);
- merge-group runs do not select the self-hosted fleet (hosted first);
- the required-status sandbox posts to the merge-group head SHA through
  the same steps it uses for PR heads, and the classifiers read the
  merge-group change set through the compare API with fail-closed fallbacks.
"""
import importlib.util
import io
import json
import unittest
from pathlib import Path
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
SCRIPTS = ROOT / ".github" / "scripts"

EXPECTED_MERGE_GROUP_WORKFLOWS = {
    "b62-browser-qa-unified.yml",
    "b62-padiem-chat-ci.yml",
    "b62-static-audits.yml",
    "deploy-bundle-boot-test.yml",
    "operations-policy-guard.yml",
    "padiem-chat-contract-tests.yml",
    "tier-limit-guard.yml",
}

# b62-cloudflare-worker-deploy.yml is deliberately excluded: its preflight
# job reads the real account with secret credentials, so no merge-group
# run of this workflow may exist at all. The deploy job additionally stays
# manual-only (see TestCloudflareDeployWorkflowStaysOutOfMergeGroup).

# The value every merge_group trigger must carry.
MERGE_GROUP_TRIGGER = {"types": ["checks_requested"]}

# Jobs whose self-hosted selection is not event-guarded in runs-on; their
# job-level if already excludes merge_group (schedule/manual only).
SELF_HOSTED_IF_EXCLUDED = {("b62-padiem-chat-ci.yml", "grade-live-smoke")}


def _load_module(name, filename):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _document(filename):
    return yaml.safe_load((WORKFLOWS / filename).read_text(encoding="utf-8"))


def _triggers(document):
    events = document.get("on", document.get(True))
    if isinstance(events, str):
        return {events: {}}
    if isinstance(events, list):
        return {str(item): {} for item in events}
    return events or {}


def _workflow_files():
    return sorted(
        p for p in WORKFLOWS.iterdir() if p.suffix in (".yml", ".yaml")
    )


class _FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class TestMergeGroupTriggerSet(unittest.TestCase):
    def test_merge_group_trigger_set_matches_design(self):
        actual = set()
        for path in _workflow_files():
            if "merge_group" in _triggers(_document(path.name)):
                actual.add(path.name)
        self.assertEqual(actual, EXPECTED_MERGE_GROUP_WORKFLOWS)

    def test_merge_group_trigger_shape(self):
        for name in EXPECTED_MERGE_GROUP_WORKFLOWS:
            with self.subTest(workflow=name):
                self.assertEqual(
                    _triggers(_document(name))["merge_group"],
                    MERGE_GROUP_TRIGGER,
                )


class TestPullRequestShapesUnchanged(unittest.TestCase):
    def test_chat_ci_pull_request_shape(self):
        review = _triggers(_document("b62-padiem-chat-ci.yml"))["pull_request"]
        # Chat merge gate: no path filter, so the gate reports on every PR;
        # the classifier keeps the former list (b62_chat_pr_paths.py).
        self.assertEqual(set(review), {"types"})
        self.assertEqual(
            review["types"],
            ["opened", "synchronize", "reopened", "ready_for_review"],
        )

    def test_browser_qa_pull_request_shape(self):
        review = _triggers(_document("b62-browser-qa-unified.yml"))["pull_request"]
        self.assertEqual(set(review), {"paths-ignore", "types"})
        self.assertEqual(
            review["types"],
            ["opened", "reopened", "synchronize", "labeled", "unlabeled", "ready_for_review"],
        )
        self.assertEqual(review["paths-ignore"], ["apps/padiem-chat/tests/**"])

    def test_path_scoped_pull_request_shapes_keep_their_keys(self):
        expected_keys = {
            "tier-limit-guard.yml": {"paths"},
            "padiem-chat-contract-tests.yml": {"paths"},
            "b62-static-audits.yml": {"paths"},
            "deploy-bundle-boot-test.yml": {"paths"},
        }
        for name, keys in expected_keys.items():
            with self.subTest(workflow=name):
                review = _triggers(_document(name))["pull_request"]
                self.assertIsInstance(review, dict)
                self.assertEqual(set(review), keys)

    def test_policy_guard_pull_request_shape(self):
        self.assertIsNone(
            _triggers(_document("operations-policy-guard.yml"))["pull_request"]
        )

    def test_push_scopes_unchanged(self):
        chat = _triggers(_document("b62-padiem-chat-ci.yml"))
        self.assertEqual(chat["push"], {"branches": ["main"]})
        audits = _triggers(_document("b62-static-audits.yml"))
        self.assertEqual(audits["push"]["branches"], ["main"])


class TestChatCiMergeGroupConditions(unittest.TestCase):
    def test_push_excluded_jobs_are_the_pinned_eight(self):
        document = _document("b62-padiem-chat-ci.yml")
        excluded = {
            job_id
            for job_id, job in (document.get("jobs") or {}).items()
            if isinstance(job, dict)
            and "github.event_name != 'push'" in str(job.get("if") or "")
        }
        self.assertEqual(
            excluded,
            {
                "b62-ui-contract-tests",
                "b62-ui-mixed-tests",
                "b62-tests-only-tests",
                "b62-source-read-tests",
                "b62-core-parser-focused",
                "b62-b14-attempt-focused",
                "b62-worker-suite",
                "b14-multimodal-test",
            },
        )

    def test_chat_pytest_condition_only_adds_merge_group(self):
        job = _document("b62-padiem-chat-ci.yml")["jobs"]["b62-chat-pytest"]
        condition = str(job["if"])
        self.assertIn(
            "(github.event_name == 'pull_request' || github.event_name == 'merge_group')",
            condition,
        )
        self.assertIn("github.event_name == 'schedule'", condition)
        self.assertIn("github.event_name == 'workflow_dispatch'", condition)
        self.assertIn("chat_source_changed == 'true'", condition)


class TestSelfHostedSelection(unittest.TestCase):
    def test_merge_group_runs_do_not_select_self_hosted(self):
        checked = EXPECTED_MERGE_GROUP_WORKFLOWS | {"com2-pr-auto-sandbox.yml"}
        for name in sorted(checked):
            for job_id, job in (_document(name).get("jobs") or {}).items():
                if not isinstance(job, dict):
                    continue
                runs_on = str(job.get("runs-on") or "")
                if "self-hosted" not in runs_on:
                    continue
                with self.subTest(workflow=name, job=job_id):
                    if (name, job_id) in SELF_HOSTED_IF_EXCLUDED:
                        condition = str(job.get("if") or "")
                        self.assertIn("schedule", condition)
                        self.assertNotIn("merge_group", condition)
                    else:
                        self.assertTrue(
                            "github.event_name == 'pull_request'" in runs_on
                            or "github.event_name == 'workflow_dispatch'" in runs_on,
                            f"{name}:{job_id} self-hosted selection is not event-guarded",
                        )


class TestRequiredStatusSandbox(unittest.TestCase):
    def setUp(self):
        self.document = _document("com2-pr-auto-sandbox.yml")
        self.job = self.document["jobs"]["verify"]
        self.text = (WORKFLOWS / "com2-pr-auto-sandbox.yml").read_text(encoding="utf-8")

    def test_trigger_stays_workflow_run_after_policy_guard(self):
        triggers = _triggers(self.document)
        self.assertEqual(set(triggers), {"workflow_run"})
        self.assertEqual(
            triggers["workflow_run"]["workflows"], ["Operations Policy Guard"]
        )
        self.assertNotIn("merge_group", triggers)

    def test_job_condition_keeps_pr_branch_and_adds_merge_group(self):
        condition = str(self.job["if"])
        self.assertIn("github.event.workflow_run.event == 'pull_request'", condition)
        self.assertIn(
            "github.event.workflow_run.pull_requests[0].number != null", condition
        )
        self.assertIn("github.event.workflow_run.event == 'merge_group'", condition)
        self.assertIn("github.event.workflow_run.head_sha != ''", condition)
        self.assertIn("github.event.workflow_run.conclusion == 'success'", condition)
        self.assertIn(
            "github.event.workflow_run.head_repository.full_name == github.repository",
            condition,
        )

    def test_pr_resolution_lines_survive_and_merge_group_short_circuits_first(self):
        steps = {step.get("id") or step.get("name"): step for step in self.job["steps"]}
        target = steps["target"]
        run = str(target["run"])
        self.assertIn('[[ "$data" == "$EXPECTED open $GITHUB_REPOSITORY" ]]', run)
        self.assertIn(
            "${{ github.event.workflow_run.event }}",
            str(target["env"]["SOURCE_EVENT"]),
        )
        merge_guard = run.index('"$SOURCE_EVENT" == "merge_group"')
        pr_verify = run.index('[[ "$PR" =~')
        self.assertLess(merge_guard, pr_verify)

    def test_status_posts_still_target_resolved_sha(self):
        for step in self.job["steps"]:
            env = step.get("env") or {}
            if "SHA" in env and "statuses/" in str(step.get("run") or ""):
                self.assertEqual(env["SHA"], "${{ steps.target.outputs.sha }}")
        self.assertIn("statuses/${SHA}", self.text)


class TestImpactClassifierMergeGroup(unittest.TestCase):
    def test_merge_group_compare_listing_is_used(self):
        module = _load_module("ci9770_impact", "b62_ci_impact_scope_3989.py")
        base = "a" * 40
        head = "b" * 40
        payload = {
            "status": "ahead",
            "files": [{"filename": "apps/padiem-chat/app/main.py", "status": "modified"}],
        }
        seen = {}

        def fake_urlopen(request, timeout=None):
            seen["url"] = request.full_url
            return _FakeResponse(json.dumps(payload).encode())

        event = {
            "repository": {"full_name": "owner/repo"},
            "merge_group": {"base_sha": base, "head_sha": head},
        }
        with mock.patch.object(module.urllib.request, "urlopen", fake_urlopen):
            files = module.changed_files(event, "merge_group", "owner/repo", "token")
        self.assertEqual(files, payload["files"])
        self.assertEqual(
            seen["url"],
            f"https://api.github.com/repos/owner/repo/compare/{base}...{head}",
        )

    def test_merge_group_bad_sha_returns_none_without_calling_api(self):
        module = _load_module("ci9770_impact_bad", "b62_ci_impact_scope_3989.py")
        event = {
            "repository": {"full_name": "owner/repo"},
            "merge_group": {"base_sha": "short", "head_sha": "b" * 40},
        }
        with mock.patch.object(
            module.urllib.request, "urlopen", side_effect=AssertionError("called")
        ):
            self.assertIsNone(
                module.changed_files(event, "merge_group", "owner/repo", "token")
            )


class TestB14ClassifierMergeGroup(unittest.TestCase):
    def test_merge_group_uses_compare_listing(self):
        module = _load_module("ci9770_b14plan", "b14_model_registration_ci_plan.py")
        base = "c" * 40
        head = "d" * 40
        calls = []

        def fake_api_json(url, token):
            calls.append(url)
            return {
                "status": "ahead",
                "files": [{"filename": "apps/padiem-chat/app/main.py", "status": "modified"}],
            }

        event = {"merge_group": {"base_sha": base, "head_sha": head}}
        with mock.patch.object(module, "api_json", fake_api_json):
            mode = module.classify_github(event, "merge_group", "owner/repo", "token", ROOT)
        self.assertEqual(mode, "full")
        self.assertEqual(
            calls,
            [f"https://api.github.com/repos/owner/repo/compare/{base}...{head}"],
        )


class TestBrowserPlanMergeGroup(unittest.TestCase):
    def _environ(self):
        return {
            "GITHUB_API_URL": "https://api.github.com",
            "GITHUB_REPOSITORY": "owner/repo",
            "GITHUB_TOKEN": "token",
        }

    def test_merge_group_compare_listing_supplies_paths(self):
        module = _load_module("ci9770_browserplan", "b62_browser_qa_path_plan.py")
        payload = {
            "status": "ahead",
            "files": [
                {"filename": "apps/padiem-chat/static/new.css", "status": "renamed", "previous_filename": "apps/padiem-chat/static/old.css"},
                {"filename": "apps/padiem-chat/app/main.py", "status": "modified"},
            ],
        }
        seen = {}

        def fake_urlopen(request, timeout=None):
            seen["url"] = request.full_url
            return _FakeResponse(json.dumps(payload).encode())

        event = {"merge_group": {"base_sha": "e" * 40, "head_sha": "f" * 40}}
        statuses = {}
        with mock.patch.object(module, "urlopen", fake_urlopen):
            names = module.fetch_changed_paths(event, self._environ(), statuses)
        self.assertEqual(
            names,
            {
                "apps/padiem-chat/static/new.css",
                "apps/padiem-chat/static/old.css",
                "apps/padiem-chat/app/main.py",
            },
        )
        self.assertEqual(statuses["apps/padiem-chat/static/old.css"], "renamed")
        self.assertIn("/compare/" + "e" * 40 + "..." + "f" * 40, seen["url"])

    def test_merge_group_bad_sha_returns_none(self):
        module = _load_module("ci9770_browserplan_bad", "b62_browser_qa_path_plan.py")
        event = {"merge_group": {"base_sha": "nope", "head_sha": "f" * 40}}
        with mock.patch.object(
            module, "urlopen", side_effect=AssertionError("called")
        ):
            self.assertIsNone(module.fetch_changed_paths(event, self._environ(), {}))


class TestCloudflareDeployWorkflowStaysOutOfMergeGroup(unittest.TestCase):
    def setUp(self):
        self.document = _document("b62-cloudflare-worker-deploy.yml")

    def test_no_merge_group_trigger(self):
        self.assertNotIn("merge_group", _triggers(self.document))

    def test_deploy_job_is_manual_main_only(self):
        condition = str(self.document["jobs"]["deploy-mock"].get("if") or "")
        self.assertIn("github.event_name == 'workflow_dispatch'", condition)
        self.assertIn("github.ref == 'refs/heads/main'", condition)
        self.assertIn("inputs.allow_initial_mock_deploy == true", condition)

    def test_deploy_command_lives_only_in_deploy_job(self):
        for job_id, job in (self.document.get("jobs") or {}).items():
            text = str(job)
            if job_id == "deploy-mock":
                self.assertIn("pywrangler deploy", text)
            else:
                self.assertNotIn("pywrangler deploy", text)


if __name__ == "__main__":
    unittest.main()
