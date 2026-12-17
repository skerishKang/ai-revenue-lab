"""Chat merge gate: the unrelated-PR scope of the B62 classifier.

Split from test_b62_ci_impact_scope_3989.py so that file stays under its
test file size cap (#9347).
"""
from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_b62_ci_impact_scope_3989 as base  # noqa: E402

module = base.module
file = base.file
fake_event = base.fake_event
b62_chat_pr_paths = base.b62_chat_pr_paths


class UnrelatedPullRequestScopeTests(unittest.TestCase):
    """Chat merge gate: the workflow runs on every PR; only a proven
    unrelated PR skips the Chat lanes, everything uncertain runs them."""

    def _main(self, files, event_name="pull_request", count=None):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "output.txt"
            event = fake_event()
            event["pull_request"]["changed_files"] = (
                count if count is not None else len(files) if files is not None else 1)
            with patch.dict(os.environ, {"GITHUB_OUTPUT": str(output)}, clear=False), \
                    patch.object(module, "_load_event_files",
                                 return_value=(event, event_name, files)):
                module.main()
            return dict(line.split("=", 1) for line in output.read_text().splitlines())

    def test_docs_only_pr_is_unrelated_and_selects_nothing(self):
        values = self._main([file("docs/operations/NOTE.md"), file("README.md")])
        self.assertEqual(values["scope"], "unrelated")
        self.assertEqual(values["chat_source_changed"], "false")
        for key in ("ui_contract", "ui_tests", "tests_only_tests", "source_read_tests",
                    "core_tests", "core_modules"):
            self.assertEqual(values[key], "", key)

    def test_any_chat_path_keeps_the_normal_lanes(self):
        for path in b62_chat_pr_paths.CHAT_PR_PATHS:
            concrete = path.replace("**", "x/y.py").replace("*", "z")
            with self.subTest(path=path):
                values = self._main([file("README.md"), file(concrete)])
                self.assertNotEqual(values["scope"], "unrelated", concrete)

    def test_renamed_from_a_chat_path_is_not_unrelated(self):
        row = {"filename": "docs/moved.py", "status": "renamed",
               "previous_filename": "apps/padiem-chat/app/main.py"}
        self.assertNotEqual(self._main([row])["scope"], "unrelated")

    def test_uncertain_lists_fail_closed(self):
        self.assertEqual(self._main(None)["scope"], "full")
        self.assertEqual(self._main([])["scope"], "full")
        self.assertEqual(self._main([file("README.md")], count=2)["scope"], "full")
        self.assertEqual(self._main([file("README.md")], count="1")["scope"], "full")
        self.assertEqual(self._main([{"status": "modified"}])["scope"], "full")

    def test_only_pull_requests_can_be_unrelated(self):
        for event_name in ("push", "merge_group", "schedule", "workflow_dispatch"):
            with self.subTest(event=event_name):
                self.assertEqual(self._main([file("tools/unrelated.py")], event_name)["scope"], "full")

    def test_chat_imported_source_outside_the_list_is_not_unrelated(self):
        # The Engine client is imported by Chat but was never in the trigger
        # list; the merge gate must not let it skip the Chat suite.
        path = "apps/padiem-ai-engine/clients/python/padiem_ai_engine_client/client.py"
        self.assertFalse(b62_chat_pr_paths.matches_chat_pr_path(path))
        values = self._main([file(path)])
        self.assertNotEqual(values["scope"], "unrelated")
        self.assertEqual(values["chat_source_changed"], "true")

    def test_verbatim_reader_of_a_changed_file_is_not_unrelated(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = "apps/korean-ai-code-agent/src/kagent/local_agent_oracle_mesh_executor.py"
            base.B62ScopeTests._tests_tree(tmp, {
                "test_5479_longpoll_bounded_wait.py": base.SourceReadScopeTests._reader("5479", target),
            })
            values = base.B62ScopeTests._run_main(self, [file(target)], tmp)
        self.assertNotEqual(values["scope"], "unrelated")
        self.assertEqual(values["source_read_tests"], "tests/test_5479_longpoll_bounded_wait.py")

    def test_incomplete_source_read_discovery_is_not_unrelated(self):
        with patch.object(module, "source_read_tests", return_value=None):
            values = self._main([file("README.md")])
        self.assertEqual(values["scope"], "full")
        self.assertEqual(values["chat_source_changed"], "true")

    def test_glob_follows_github_segments(self):
        match = b62_chat_pr_paths.matches_chat_pr_path
        self.assertTrue(match(".github/scripts/b62_cloudflare_parity.py"))
        self.assertFalse(match(".github/scripts/nested/b62_cloudflare_parity.py"))
        self.assertTrue(match("apps/padiem-chat/a/b/c.py"))
        self.assertFalse(match("apps/padiem-chat-extra/a.py"))

    def test_b14_pilot_policy_and_tests_select_focused_lane(self):
        # #10056: each B14 pilot fallback/retry/routing policy source and a
        # direct B14 test module select the focused B14 attempt-policy lane;
        # Chat-only and mixed changes keep their previous/fail-closed scope.
        policy = (
            "apps/korean-ai-platform/app/pilot/router_core.py",
            "apps/korean-ai-platform/app/pilot/gateway.py",
            "apps/korean-ai-platform/app/pilot/stream_gateway.py",
            "apps/korean-ai-platform/app/pilot/prestream_retry.py",
            "apps/korean-ai-platform/app/pilot/platform.py",
            "apps/korean-ai-platform/app/pilot/errors.py",
            "apps/korean-ai-platform/app/pilot/tier_fallback.py",
        )
        for path in policy:
            with self.subTest(path=path):
                self.assertEqual(module.impact_scope([file(path)]), module.B14_ATTEMPT_ONLY)
        self.assertEqual(
            module.impact_scope([
                file("apps/korean-ai-platform/tests/test_10054_insufficient_quota_fallback.py", "added"),
            ]),
            module.B14_ATTEMPT_ONLY,
        )
        self.assertEqual(
            module.impact_scope([file("apps/padiem-chat/app/chat_routes.py")]),
            module.CHAT_ONLY,
        )
        self.assertEqual(
            module.impact_scope([
                file("apps/korean-ai-platform/app/pilot/router_core.py"),
                file("apps/padiem-chat/app/chat_routes.py"),
            ]),
            module.FULL,
        )


if __name__ == "__main__":
    unittest.main()
