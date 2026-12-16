"""#3989 B62 expensive-suite scope: fail closed on every uncertain change."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / ".github/scripts/b62_ci_impact_scope_3989.py"
SPEC = importlib.util.spec_from_file_location("b62_ci_impact_scope", SCRIPT)
module = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(module)
import b62_chat_pr_paths  # noqa: E402  (on sys.path via the classifier)

SHA_A = "a" * 40
SHA_B = "b" * 40
REPO = "skerishKang/ai-revenue-lab"


def file(path, status="modified"):
    return {"filename": path, "status": status}


def fake_event(event_type="pull_request"):
    event = {"repository": {"full_name": REPO}}
    if event_type == "pull_request":
        event["pull_request"] = {"base": {"sha": SHA_A}, "head": {"sha": SHA_B}}
    else:
        event.update(before=SHA_A, after=SHA_B)
    return event


class B62ScopeTests(unittest.TestCase):
    def test_tests_only_runner_requires_first_attempt_same_repo_and_proven_scope(self):
        event = fake_event()
        event["pull_request"]["head"]["repo"] = {"full_name": REPO}
        cases = [
            ("pull_request", module.TESTS_ONLY, False, "1", "self-hosted"),
            ("pull_request", module.TESTS_ONLY, False, "2", "hosted"),
            ("pull_request", module.TESTS_ONLY, True, "1", "hosted"),
            ("pull_request", module.FULL, False, "1", "hosted"),
            ("push", module.TESTS_ONLY, False, "1", "hosted"),
            ("schedule", module.TESTS_ONLY, False, "1", "hosted"),
            ("workflow_dispatch", module.TESTS_ONLY, False, "1", "hosted"),
        ]
        for kind, scope, source, attempt, expected in cases:
            with self.subTest(kind=kind, scope=scope, source=source, attempt=attempt):
                self.assertEqual(module.tests_only_runner(event, kind, REPO, scope, source, attempt), expected)
        event["pull_request"]["head"]["repo"]["full_name"] = "fork/repo"
        self.assertEqual(module.tests_only_runner(event, "pull_request", REPO, module.TESTS_ONLY, False, "1"), "hosted")
        self.assertEqual(module.tests_only_runner({}, "pull_request", REPO, module.TESTS_ONLY, False, "1"), "hosted")

    def test_b14_attempt_policy_uses_focused_lane(self):
        paths = [file("apps/padiem-chat/app/b14_client.py"), file("apps/padiem-chat/tests/test_owner_tier_fallback_dispatch_261015.py")]
        self.assertEqual(module.impact_scope(paths), module.B14_ATTEMPT_ONLY)
        self.assertEqual(module.impact_scope(paths + [file("apps/padiem-chat/app/chat_routes.py")]), module.CHAT_ONLY)

    def test_independent_core_sources_use_focused_ci(self):
        focused = [
            file("packages/padiem-ai-core/padiem_ai_core/pdf_authoring.py"),
            file("packages/padiem-ai-core/tests/test_pdf_authoring_2827.py"),
        ]
        self.assertEqual(module.impact_scope(focused), module.CORE_FOCUSED_ONLY)
        for risky in (
            "packages/padiem-ai-core/padiem_ai_core/b14_execution.py",
            "apps/padiem-chat/app/chat_routes.py",
            ".github/workflows/b62-padiem-chat-ci.yml",
        ):
            self.assertEqual(module.impact_scope(focused + [file(risky)]), module.FULL)
        # #5817: Chat composes the isolated parser authority, so the parser wire
        # is product code for B62 and keeps the complete regression path.
        parser = [
            file("packages/padiem-ai-core/padiem_ai_core/isolated_parser_client.py"),
            file("packages/padiem-ai-core/tests/test_isolated_parser_client.py"),
        ]
        self.assertEqual(module.impact_scope(parser), module.FULL)

    def test_core_module_inside_the_b62_runtime_closure_keeps_the_full_path(self):
        # #5341: a shared Core module that the B62 runtime imports is a product
        # change, so the full B62 regression stays the load-bearing check.
        for shared in (
            "packages/padiem-ai-core/padiem_ai_core/b14_execution.py",
            "packages/padiem-ai-core/padiem_ai_core/contracts.py",
            "packages/padiem-ai-core/padiem_ai_core/document_normalization.py",
            "packages/padiem-ai-core/padiem_ai_core/execution_runtime.py",
            "packages/padiem-ai-core/padiem_ai_core/isolated_parser_client.py",
        ):
            with self.subTest(shared=shared):
                self.assertEqual(module.impact_scope([file(shared)]), module.FULL)

    def test_core_module_outside_the_b62_runtime_closure_uses_the_focused_path(self):
        # #5341: an independent Core utility cannot change the B62 runtime.
        for independent in (
            "packages/padiem-ai-core/padiem_ai_core/pdf_authoring.py",
            "packages/padiem-ai-core/padiem_ai_core/workspace_storage.py",
        ):
            with self.subTest(independent=independent):
                self.assertEqual(
                    module.impact_scope([file(independent)]), module.CORE_FOCUSED_ONLY
                )

    def test_core_test_only_changes_use_the_focused_path(self):
        # A Core test change cannot change any product runtime byte.
        self.assertEqual(
            module.impact_scope(
                [file("packages/padiem-ai-core/tests/test_workspace_storage.py")]
            ),
            module.CORE_FOCUSED_ONLY,
        )

    def test_core_mixed_with_a_product_file_keeps_the_full_path(self):
        self.assertEqual(
            module.impact_scope([
                file("packages/padiem-ai-core/padiem_ai_core/workspace_storage.py"),
                file("apps/padiem-chat/app/chat_routes.py"),
            ]),
            module.FULL,
        )
        self.assertEqual(
            module.impact_scope([
                file("packages/padiem-ai-core/padiem_ai_core/workspace_storage.py"),
                file("packages/padiem-ai-core/padiem_ai_core/contracts.py"),
            ]),
            module.FULL,
        )

    def test_unknown_core_paths_never_reach_the_focused_path(self):
        for unknown in (
            "packages/padiem-ai-core/padiem_ai_core/__init__.py",
            "packages/padiem-ai-core/tests/conftest.py",
            "packages/padiem-ai-core/tests/nested/test_helper.py",
            "packages/padiem-ai-core/pyproject.toml",
            "packages/padiem-ai-core-extra/padiem_ai_core/a.py",
        ):
            with self.subTest(unknown=unknown):
                self.assertEqual(module.impact_scope([file(unknown)]), module.FULL)
        for invalid in (
            file("packages/padiem-ai-core/padiem_ai_core/workspace_storage.py", "removed"),
            file("packages/padiem-ai-core/padiem_ai_core/workspace_storage.py", "renamed"),
            file("packages/padiem-ai-core/padiem_ai_core/../padiem_ai_core/contracts.py"),
        ):
            with self.subTest(invalid=invalid):
                self.assertEqual(module.impact_scope([invalid]), module.FULL)


    def test_static_js_and_css_skip_core_and_worker_probes(self):
        self.assertEqual(module.impact_scope([
            file("apps/padiem-chat/static/app.js"),
            file("apps/padiem-chat/static/style.css", "added"),
        ]), module.STATIC_ONLY)

    def test_chat_python_worker_and_tests_do_not_rerun_unchanged_core(self):
        for path in (
            "apps/padiem-chat/worker.py",
            "apps/padiem-chat/app/web_tools.py",
            "apps/padiem-chat/app/b66_quote_routes.py",
        ):
            self.assertEqual(module.impact_scope([file(path)]), module.CHAT_ONLY)

    def test_strict_test_modules_only_have_no_live_worker_source_change(self):
        # #6810: every changed module runs in its own bounded lane, and the
        # Worker bundle/lock checks stay on the unchanged path.
        for path in (
            "apps/padiem-chat/tests/test_password_auth.py",
            "apps/padiem-chat/tests/test_worker_web_fetch_transport.py",
            "apps/padiem-chat/tests/test_b66_quote_pdf.py",
        ):
            self.assertEqual(module.impact_scope([file(path)]), module.TESTS_ONLY)
        self.assertEqual(module.impact_scope([
            file("apps/padiem-chat/tests/test_password_auth.py"),
            file("apps/padiem-chat/tests/test_b54_claw_run_history_ui.py", "added"),
        ]), module.TESTS_ONLY)

    def test_test_only_scope_fails_closed_for_any_unsupported_file(self):
        path = "apps/padiem-chat/tests/test_password_auth.py"
        dangerous = (
            "apps/padiem-chat/worker.py",
            "apps/padiem-chat/worker_runtime_timeout_probe.py",
            "apps/padiem-chat/app/auth_routes.py",
            "apps/padiem-chat/wrangler.toml",
            "apps/padiem-chat/pylock.toml",
            ".github/scripts/b62_worker_probe_timeout.sh",
            ".github/workflows/b62-padiem-chat-ci.yml",
            "packages/padiem-ai-core/padiem_ai_core/workflow.py",
            "apps/korean-ai-platform/app/pilot/b14_models.json",
            "apps/padiem-chat/tests/conftest.py",
            "apps/padiem-chat/tests/worker_runtime_probe_origin.py",
            "apps/padiem-chat/tests/test_nested/test_foo.py",
            "apps/padiem-chat/static/app.js",
        )
        for change in dangerous:
            with self.subTest(change=change):
                self.assertNotEqual(module.impact_scope([file(path), file(change)]),
                                    module.TESTS_ONLY)
        for invalid in (
            file(path, "removed"), file(path, "renamed"),
            file("apps/padiem-chat/tests/test_foo.js"),
            file("apps/padiem-chat/tests/test_../worker.py"),
        ):
            with self.subTest(invalid=invalid):
                self.assertNotEqual(module.impact_scope([invalid]), module.TESTS_ONLY)
        self.assertEqual(module.impact_scope(
            [file("apps/padiem-chat/tests/test_foo.py")] * 2
        ), module.FULL)
        self.assertEqual(module.impact_scope(
            [file(f"apps/padiem-chat/tests/test_case{i}.py") for i in range(101)]
        ), module.FULL)

    def test_api_exact_compare_proves_test_only_for_pr_and_push(self):
        for event_type in ("pull_request", "push"):
            event = fake_event(event_type)
            data = {"status": "ahead", "files": [
                file("apps/padiem-chat/tests/test_password_auth.py")
            ]}
            with patch.object(module.urllib.request, "urlopen",
                              return_value=io.BytesIO(json.dumps(data).encode())):
                self.assertEqual(module.impact_scope(
                    module.changed_files(event, event_type, REPO, "token")),
                    module.TESTS_ONLY)

    def test_tests_only_scope_emits_every_changed_module(self):
        files = [
            file("apps/padiem-chat/tests/test_password_auth.py"),
            file("apps/padiem-chat/tests/test_b54_claw_run_history_ui.py", "added"),
        ]
        self.assertEqual(module.tests_only_modules(files), (
            "tests/test_b54_claw_run_history_ui.py",
            "tests/test_password_auth.py",
        ))
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "output.txt"
            with patch.dict(os.environ, {"GITHUB_OUTPUT": str(output)}, clear=False), \
                    patch.object(module, "_load_event_files",
                                 return_value=(fake_event(), "pull_request", files)):
                module.main()
            values = dict(line.split("=", 1) for line in output.read_text().splitlines())
        self.assertEqual(values["scope"], "tests_only")
        self.assertEqual(values["ui_tests"], "")
        self.assertEqual(values["tests_only_tests"],
                         "tests/test_b54_claw_run_history_ui.py tests/test_password_auth.py")

    def test_static_change_covers_tests_reading_static_through_harness_helpers(self):
        # #7433: static/chat-transport.js·claw-device-manager.js changed, the
        # two harness tests read them through tests/ helpers (never naming
        # "static" themselves), and the classifier selected neither them nor
        # the full suite. A helper-mediated reader is a static reader.
        with tempfile.TemporaryDirectory() as tmp:
            tests_dir = Path(tmp) / "apps/padiem-chat/tests"
            tests_dir.mkdir(parents=True)
            (tests_dir / "device_harness.cjs").write_text(
                'const src = fs.readFileSync("static/claw-device-manager.js");\n',
                encoding="utf-8",
            )
            (tests_dir / "_source_reader.py").write_text(
                'STATIC = ROOT / "static" / "app.js"\n', encoding="utf-8"
            )
            (tests_dir / "test_direct.py").write_text(
                'ROOT = object()\nTEXT = (ROOT / "static" / "app.js")\n', encoding="utf-8"
            )
            (tests_dir / "test_indirect_harness.py").write_text(
                'HELPER = "device_harness.cjs"\n', encoding="utf-8"
            )
            (tests_dir / "test_indirect_reader.py").write_text(
                "from _source_reader import STATIC\n", encoding="utf-8"
            )
            (tests_dir / "test_unrelated.py").write_text(
                "VALUE = 1\n", encoding="utf-8"
            )
            discovered = module.ui_contract_tests(tmp)
        self.assertIn("tests/test_direct.py", discovered)
        self.assertIn("tests/test_indirect_harness.py", discovered)
        self.assertIn("tests/test_indirect_reader.py", discovered)
        self.assertNotIn("tests/test_unrelated.py", discovered)
        # The real repository keeps the harness-mediated readers selected.
        real = module.ui_contract_tests(ROOT)
        for name in (
            "tests/test_3580_web_xlsx_p01_browser_start.py",
            "tests/test_3933_web_quote_write_gate.py",
            "tests/test_r5_stage0_function_source_7216.py",
            "tests/test_b54_claw_execute_retry_ui.py",
        ):
            self.assertIn(name, real)

    def test_static_change_with_empty_discovery_fails_closed_to_the_full_suite(self):
        # An empty derivation (unreadable sources or over the module cap) is
        # not evidence that a static change is safe: the full Chat suite runs.
        files = [file("apps/padiem-chat/static/app.js")]
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "output.txt"
            with patch.dict(os.environ, {"GITHUB_OUTPUT": str(output)}, clear=False), \
                    patch.object(module, "_load_event_files",
                                 return_value=(fake_event(), "pull_request", files)), \
                    patch.object(module, "ui_contract_tests", return_value=()):
                module.main()
            values = dict(line.split("=", 1) for line in output.read_text().splitlines())
        self.assertEqual(values["ui_contract"], "")
        self.assertEqual(values["chat_source_changed"], "true")

    def test_tests_only_module_list_fails_closed_on_unsafe_rows(self):
        path = "apps/padiem-chat/tests/test_password_auth.py"
        for unsafe in (
            [],
            [file(path), file("apps/padiem-chat/tests/conftest.py")],
            [file(path), file("apps/padiem-chat/tests/test_nested/test_foo.py")],
            [file(path), file("apps/padiem-chat/static/app.js")],
            [file(path, "removed")],
            [file(path), file(path)],
            [file(path)] + [
                file(f"apps/padiem-chat/tests/test_case{i}.py") for i in range(100)
            ],
        ):
            with self.subTest(unsafe=unsafe):
                self.assertEqual(module.tests_only_modules(unsafe), ())

    def test_tests_only_scope_without_proven_modules_falls_back_to_full(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "output.txt"
            with patch.dict(os.environ, {"GITHUB_OUTPUT": str(output)}, clear=False), \
                    patch.object(module, "_load_event_files", return_value=(
                        fake_event(), "pull_request",
                        [file("apps/padiem-chat/tests/test_password_auth.py")])), \
                    patch.object(module, "tests_only_modules", return_value=()):
                module.main()
            values = dict(line.split("=", 1) for line in output.read_text().splitlines())
        self.assertEqual(values["scope"], "full")
        self.assertEqual(values["tests_only_tests"], "")
        # #7186: the full path alone runs no Chat pytest; the flag that selects
        # the full suite must be raised with it.
        self.assertEqual(values["chat_source_changed"], "true")

    def _run_main(self, files, root):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "output.txt"
            event = fake_event()
            event["pull_request"]["changed_files"] = len(files)
            with patch.dict(os.environ, {"GITHUB_OUTPUT": str(output)}, clear=False), \
                    patch.object(module, "_load_event_files", return_value=(event, "pull_request", files)), \
                    patch.object(module, "REPO_ROOT", Path(root)):
                module.main()
            return dict(line.split("=", 1) for line in output.read_text().splitlines())

    @staticmethod
    def _tests_tree(tmp, modules, docs=()):
        tests = Path(tmp) / "apps/padiem-chat/tests"
        tests.mkdir(parents=True)
        for name, source in modules.items():
            target = tests / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(source, encoding="utf-8")
        for name in docs:
            (tests / name).write_text("# note\n", encoding="utf-8")
        return tests

    def test_tests_tree_helper_change_runs_every_importing_test(self):
        # #7190: a tests/ helper is not a runnable module. The lane is the flat
        # test modules that import it, so an unchanged consumer still runs, and
        # a doc beside it neither adds nor removes a module.
        with tempfile.TemporaryDirectory() as tmp:
            self._tests_tree(tmp, {
                "css_rules_sample.py": "VALUE = 1\n",
                "test_from_import.py": "from css_rules_sample import VALUE\n",
                "test_plain_import.py": "import css_rules_sample\n",
                "test_dynamic_import.py": (
                    "import importlib\n"
                    "MODULE = importlib.import_module('css_rules_sample')\n"
                ),
                "test_unrelated.py": "OTHER = 2\n",
            }, docs=("README_테스트작성규칙.md",))
            files = [
                file("apps/padiem-chat/tests/css_rules_sample.py"),
                file("apps/padiem-chat/tests/README_테스트작성규칙.md", "added"),
            ]
            self.assertEqual(module.impact_scope(files, Path(tmp)), module.TESTS_ONLY)
            self.assertEqual(module.tests_only_modules(files, Path(tmp)), (
                "tests/test_dynamic_import.py",
                "tests/test_from_import.py",
                "tests/test_plain_import.py",
            ))
            values = self._run_main( files, tmp)
        self.assertEqual(values["scope"], "tests_only")
        self.assertEqual(values["chat_source_changed"], "false")
        self.assertEqual(values["tests_only_tests"],
                         "tests/test_dynamic_import.py tests/test_from_import.py "
                         "tests/test_plain_import.py")

    def test_support_change_selects_direct_and_transitive_consumers(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._tests_tree(tmp, {
                "_support/__init__.py": "",
                "_support/shared.py": "VALUE = 1\n",
                "_support/other.py": "OTHER = 2\n",
                "_support/bridge.py": "from .shared import VALUE\n",
                "test_direct.py": "from _support.shared import VALUE\n",
                "test_package.py": "from _support import shared as fixture\n",
                "test_dotted.py": "import tests._support.shared\n",
                "test_dynamic.py": "import importlib\nfixture = importlib.import_module('_support.shared')\n",
                "test_transitive.py": "from _support.bridge import VALUE\n",
                "test_test_consumer.py": "from test_transitive import VALUE\n",
                "test_unrelated.py": "from _support.other import OTHER\n",
            })
            files = [file("apps/padiem-chat/tests/_support/shared.py")]
            expected = (
                "tests/test_direct.py", "tests/test_dotted.py", "tests/test_dynamic.py",
                "tests/test_package.py", "tests/test_test_consumer.py", "tests/test_transitive.py",
            )
            self.assertEqual(module.tests_only_modules(files, Path(tmp)), expected)
            self.assertEqual(module.impact_scope(files, Path(tmp)), module.TESTS_ONLY)
            values = self._run_main( files, tmp)
        self.assertEqual(values["scope"], "tests_only")
        self.assertEqual(values["chat_source_changed"], "false")
        self.assertEqual(values["tests_only_tests"], " ".join(expected))

    def test_indirect_staging_e2e_consumers_are_deferred_but_direct_changes_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._tests_tree(tmp, {
                "_support/shared.py": "VALUE = 1\n",
                "test_local.py": "from _support.shared import VALUE\n",
                "test_routing_staging.py": "from _support.shared import VALUE\n",
                "test_e2e_routing.py": "from test_local import VALUE\n",
                "test_restaging.py": "from _support.shared import VALUE\n",
            })
            files = [file("apps/padiem-chat/tests/_support/shared.py")]
            expected = ("tests/test_local.py", "tests/test_restaging.py")
            self.assertEqual(module.tests_only_modules(files, Path(tmp)), expected)
            self.assertEqual(module.impact_scope(files, Path(tmp)), module.TESTS_ONLY)
            self.assertEqual(self._run_main(files, tmp)["tests_only_tests"], " ".join(expected))
            files += [file("apps/padiem-chat/tests/test_routing_staging.py"),
                      file("apps/padiem-chat/tests/test_e2e_routing.py")]
            self.assertEqual(module.tests_only_modules(files, Path(tmp)), (
                "tests/test_e2e_routing.py", "tests/test_local.py",
                "tests/test_restaging.py", "tests/test_routing_staging.py",
            ))
            self.assertEqual(module.tests_only_modules(files[1:], Path(tmp)), (
                "tests/test_e2e_routing.py", "tests/test_routing_staging.py",
            ))

    def test_proven_deferred_only_helper_keeps_manifest_guard_not_full_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._tests_tree(tmp, {
                "_support/shared.py": "VALUE = 1\n",
                "test_routing_e2e.py": "from _support.shared import VALUE\n",
            })
            files = [file("apps/padiem-chat/tests/_support/shared.py")]
            expected = ("tests/test_5002_model_path_classification.py",)
            self.assertEqual(module.tests_only_modules(files, Path(tmp)), expected)
            self.assertEqual(module.impact_scope(files, Path(tmp)), module.TESTS_ONLY)
            self.assertEqual(self._run_main(files, tmp)["tests_only_tests"], " ".join(expected))

    def test_unknown_support_change_fails_closed_to_full_suite(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._tests_tree(tmp, {
                "_support/orphan.py": "VALUE = 1\n",
                "_support/shared.py": "VALUE = 2\n",
                "test_consumer.py": "from _support.shared import VALUE\n",
            })
            for change in (
                file("apps/padiem-chat/tests/_support/orphan.py"),
                file("apps/padiem-chat/tests/_support/missing.py"),
                file("apps/padiem-chat/tests/_support/shared.py", "removed"),
                file("apps/padiem-chat/tests/_support/data.json"),
                file("apps/padiem-chat/tests/_support/conftest.py"),
            ):
                with self.subTest(change=change):
                    files = [change, file("apps/padiem-chat/tests/test_consumer.py")]
                    self.assertEqual(module.tests_only_modules(files, Path(tmp)), ())
                    self.assertEqual(module.impact_scope(files, Path(tmp)), module.FULL)
                    values = self._run_main( files, tmp)
                    self.assertEqual(values["scope"], "full")
                    self.assertEqual(values["chat_source_changed"], "true")
                    self.assertEqual(values["tests_only_tests"], "")

    def test_unparseable_consumer_invalidates_support_import_graph(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._tests_tree(tmp, {
                "_support/shared.py": "VALUE = 1\n",
                "test_consumer.py": "from _support.shared import VALUE\n",
                "test_invalid.py": "from _support.shared import (\n",
            })
            files = [file("apps/padiem-chat/tests/_support/shared.py")]
            values = self._run_main( files, tmp)
        self.assertEqual(values["scope"], "full")
        self.assertEqual(values["chat_source_changed"], "true")
        self.assertEqual(values["tests_only_tests"], "")

    def test_static_discovery_follows_support_imports_and_legacy_harness_pair(self):
        with tempfile.TemporaryDirectory() as tmp:
            tests = self._tests_tree(tmp, {
                "_support/static_source.py": 'APP = "static/app.js"\n',
                "_support/bridge.py": "from .static_source import APP\n",
                "_support/common.py": "VALUE = 1\n",
                "_support/other.py": "OTHER = 2\n",
                "test_static_consumer.py": "from _support.bridge import APP\n",
                "test_hub.py": "from _support.common import VALUE\n",
                "test_hub_consumer.py": "from _support.common import VALUE\n",
                "test_unrelated.py": "from _support.other import OTHER\n",
                "test_prose.py": 'NOTE = "test_hub"\n',
            })
            (tests / "test_hub.cjs").write_text(
                'const x = require("../static/app.js");', encoding="utf-8")
            self.assertEqual(module.ui_contract_tests(Path(tmp)), (
                "tests/test_hub.py", "tests/test_hub_consumer.py", "tests/test_static_consumer.py",
            ))

    def test_tests_tree_test_module_with_a_doc_still_runs_the_module(self):
        files = [
            file("apps/padiem-chat/tests/test_password_auth.py"),
            file("apps/padiem-chat/tests/README_테스트작성규칙.md", "added"),
        ]
        self.assertEqual(module.impact_scope(files), module.TESTS_ONLY)
        self.assertEqual(module.tests_only_modules(files),
                         ("tests/test_password_auth.py",))

    def test_tests_tree_helper_without_an_importer_runs_the_full_chat_suite(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._tests_tree(tmp, {"orphan_helper.py": "VALUE = 1\n"})
            files = [file("apps/padiem-chat/tests/orphan_helper.py")]
            self.assertEqual(module.impact_scope(files, Path(tmp)), module.FULL)
            self.assertEqual(module.tests_only_modules(files, Path(tmp)), ())
            values = self._run_main( files, tmp)
        self.assertEqual(values["scope"], "full")
        self.assertEqual(values["chat_source_changed"], "true")
        self.assertEqual(values["tests_only_tests"], "")

    def test_tests_tree_conftest_is_never_a_reduced_lane(self):
        files = [
            file("apps/padiem-chat/tests/test_password_auth.py"),
            file("apps/padiem-chat/tests/conftest.py"),
        ]
        self.assertEqual(module.impact_scope(files), module.FULL)
        self.assertEqual(module.tests_only_modules(files), ())
        values = self._run_main(files, ROOT)
        self.assertEqual(values["scope"], "full")
        self.assertEqual(values["chat_source_changed"], "true")

    def test_docs_only_change_keeps_the_full_path_and_runs_no_pytest_lane(self):
        # A doc alone carries no executable contract. It stays on the existing
        # full path; what must never happen is a doc mixed into a code change
        # deciding the lane.
        files = [file("apps/padiem-chat/tests/README_테스트작성규칙.md", "added")]
        self.assertEqual(module.impact_scope(files), module.FULL)
        self.assertEqual(module.tests_only_modules(files), ())
        values = self._run_main(files, ROOT)
        self.assertEqual(values["scope"], "full")
        self.assertEqual(values["chat_source_changed"], "false")

    def test_tests_tree_scope_rejects_static_nested_and_unsafe_rows(self):
        helper = "apps/padiem-chat/tests/style_contract.py"
        self.assertNotEqual(module.impact_scope(
            [file(helper), file("apps/padiem-chat/static/app.js")]), module.TESTS_ONLY)
        for unsafe in (
            [file("apps/padiem-chat/tests/nested/helper.py")],
            [file(helper, "removed")],
            [file(helper), file(helper)],
            [file(helper)] + [
                file(f"apps/padiem-chat/tests/test_case{i}.py") for i in range(100)
            ],
        ):
            with self.subTest(unsafe=unsafe):
                self.assertEqual(module.tests_only_modules(unsafe), ())
                self.assertNotEqual(module.impact_scope(unsafe), module.TESTS_ONLY)

    def test_repo_helper_change_selects_its_real_importers(self):
        # Production-shaped: the shipped helper and its real consumers.
        modules = module.tests_only_modules(
            [file("apps/padiem-chat/tests/style_contract.py")])
        self.assertIn("tests/test_attachments.py", modules)
        self.assertGreater(len(modules), 1)
        self.assertEqual(module.impact_scope(
            [file("apps/padiem-chat/tests/style_contract.py")]), module.TESTS_ONLY)
        self.assertEqual(module.impact_scope(
            [file("apps/padiem-chat/tests/conftest.py")]), module.FULL)
        self.assertEqual(module.impact_scope(
            [file("apps/padiem-chat/tests/worker_runtime_probe_origin.py")]), module.FULL)

    def test_workflow_runs_changed_tests_only_modules_and_requires_their_result(self):
        text = (ROOT / ".github/workflows/b62-padiem-chat-ci.yml").read_text(encoding="utf-8")
        self.assertIn("tests_only_tests: ${{ steps.classify-b62.outputs.tests_only_tests }}", text)
        self.assertIn("name: B62 tests-only changed pytest", text)
        self.assertIn("needs.registry-ci-plan.outputs.scope == 'tests_only'", text)
        self.assertIn("TESTS_ONLY_MODULES: ${{ needs.registry-ci-plan.outputs.tests_only_tests }}", text)
        self.assertIn('if [ -z "$TESTS_ONLY_MODULES" ]; then', text)
        self.assertIn('test "${#modules[@]}" -le 100', text)
        self.assertIn('python -u ../../.github/scripts/b62_run_tests_only_modules.py "${modules[@]}"', text)
        self.assertIn("test_b62_run_tests_only_modules.py", text)
        self.assertIn("needs.b62-tests-only-tests.result", text)
        self.assertIn('test "$TESTS_RESULT" = success', text)
        self.assertIn("B62_CI_MODE=TESTS_ONLY_TARGETED", text)

    def test_chat_source_change_is_detected_for_app_and_worker_python(self):
        for path in (
            "apps/padiem-chat/app/auth_routes.py",
            "apps/padiem-chat/app/nested/module.py",
            "apps/padiem-chat/worker.py",
            "packages/padiem-control-plane/identity_authority_worker.py",
        ):
            self.assertTrue(module.chat_source_changed([file(path)]), path)
        for path in (
            "apps/padiem-chat/static/app.js",
            "apps/padiem-chat/tests/test_password_auth.py",
            "apps/padiem-chat/pylock.toml",
            "apps/padiem-chat/app/notes.txt",
            ".github/workflows/b62-padiem-chat-ci.yml",
        ):
            self.assertFalse(module.chat_source_changed([file(path)]), path)
        self.assertFalse(module.chat_source_changed(None))

    def test_account_read_authority_dependencies_trigger_the_chat_consumers(self):
        for path in (
            "packages/padiem-control-plane/identity_authority_worker.py",
            "packages/padiem-control-plane/canonical_connector_account_rpc.py",
            "packages/padiem-control-plane/com2_identity_rpc_ingress.py",
            "packages/padiem-control-plane/com2_identity_do_proxy.py",
            "packages/padiem-control-plane/internal_rpc_ingress.py",
        ):
            with self.subTest(path=path):
                self.assertTrue(module.chat_source_changed([file(path)]))
                self.assertEqual(module.impact_scope([file(path)]), module.FULL)
                self.assertEqual(b62_chat_pr_paths.CHAT_PR_PATHS.count(path), 1)
        # Any other control-plane source is imported by Chat too; only its
        # tests and docs carry no Chat runtime surface.
        self.assertTrue(module.chat_source_changed([
            file("packages/padiem-control-plane/padiem_control_plane/contracts.py")]))
        self.assertFalse(module.chat_source_changed([
            file("packages/padiem-control-plane/tests/test_contracts.py")]))
        self.assertFalse(module.chat_source_changed([
            file("packages/padiem-control-plane/README.md")]))

    def test_chat_used_package_sources_trigger_the_chat_suite(self):
        # Paths apps/padiem-chat/pyproject.toml depends on by file path and
        # app code imports/loads: control-plane, auth-verify, the Engine
        # client and the kagent adapter. Packages Chat never imports
        # (conversation-ui, embedded-runtime) stay out.
        for path in (
            "packages/padiem-control-plane/padiem_control_plane/contracts.py",
            "packages/padiem-auth-verify/verify.py",
            "apps/padiem-ai-engine/clients/python/padiem_ai_engine_client/client.py",
            "apps/korean-ai-code-agent/src/kagent/claw_automation.py",
        ):
            with self.subTest(path=path):
                self.assertTrue(module.chat_source_changed([file(path)]), path)
        for path in (
            "packages/padiem-auth-verify/README.md",
            "packages/padiem-auth-verify/tests/test_verify.py",
            "packages/padiem-conversation-ui/composer-core.js",
            "packages/padiem-embedded-runtime/padiem_embedded_runtime/approval_presentation.py",
        ):
            with self.subTest(path=path):
                self.assertFalse(module.chat_source_changed([file(path)]), path)

    def _run_main_with_files(self, files):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "output.txt"
            event = fake_event()
            event["pull_request"]["changed_files"] = len(files)
            with patch.dict(os.environ, {"GITHUB_OUTPUT": str(output)}, clear=False), \
                    patch.object(module, "_load_event_files",
                                 return_value=(event, "pull_request", files)):
                module.main()
            return dict(line.split("=", 1) for line in output.read_text().splitlines())

    def test_used_core_module_change_selects_chat_full_and_focused_core(self):
        # #9741 shape: dispatch_preinstruction is inside the B62 closure, so
        # a one-file Core change is a Chat change (full suite) and still
        # selects the Core tests covering the affected modules.
        values = self._run_main_with_files([
            file("packages/padiem-ai-core/padiem_ai_core/dispatch_preinstruction.py")])
        self.assertEqual(values["scope"], "full")
        self.assertEqual(values["chat_source_changed"], "true")
        self.assertIn("dispatch_preinstruction", values["core_modules"].split())
        self.assertIn("test_dispatch_preinstruction_4465.py",
                      values["core_tests"].split())

    def test_used_core_module_mixed_with_chat_tests_selects_both(self):
        values = self._run_main_with_files([
            file("packages/padiem-ai-core/padiem_ai_core/dispatch_preinstruction.py"),
            file("packages/padiem-ai-core/padiem_ai_core/grounding_runtime.py"),
            file("apps/padiem-chat/tests/test_9672_answer_rules.py"),
        ])
        self.assertEqual(values["scope"], "full")
        self.assertEqual(values["chat_source_changed"], "true")
        self.assertIn("test_grounding_runtime.py", values["core_tests"].split())
        self.assertIn("test_dispatch_preinstruction_4465.py",
                      values["core_tests"].split())

    def test_independent_core_module_keeps_focused_path_without_chat_full(self):
        values = self._run_main_with_files([
            file("packages/padiem-ai-core/padiem_ai_core/pdf_authoring.py")])
        self.assertEqual(values["scope"], "core_focused_only")
        self.assertEqual(values["chat_source_changed"], "false")
        self.assertEqual(values["core_tests"], "test_pdf_authoring_2827.py")

    def test_core_docs_only_change_keeps_the_reduced_path(self):
        values = self._run_main_with_files([
            file("packages/padiem-ai-core/README.md")])
        self.assertEqual(values["chat_source_changed"], "false")
        self.assertEqual(values["core_tests"], "")

    def test_core_closure_helpers_classify_used_and_independent_modules(self):
        used = [file("packages/padiem-ai-core/padiem_ai_core/dispatch_preinstruction.py")]
        independent = [file("packages/padiem-ai-core/padiem_ai_core/pdf_authoring.py")]
        self.assertIs(
            module.core_change_touches_product(module.REPO_ROOT, used, "b62"), True)
        self.assertIs(
            module.core_change_touches_product(
                module.REPO_ROOT, independent, "b62"), False)
        self.assertIs(
            module.core_change_touches_product(module.REPO_ROOT, [
                file("packages/padiem-ai-core/tests/test_pdf_authoring_2827.py")],
                "b62"), False)

    def test_chat_source_scopes_emit_the_full_pytest_trigger(self):
        cases = (
            ([file("apps/padiem-chat/app/auth_routes.py")], "chat_only", "true"),
            ([file("apps/padiem-chat/worker.py")], "chat_only", "true"),
            ([file("packages/padiem-control-plane/identity_authority_worker.py")], "full", "true"),
            ([file("tools/identity_rpc_journal_summary.py")], "full", "true"),
            # Chat merge gate: a PR outside every Chat path is unrelated.
            ([file("tools/unrelated.py")], "unrelated", "false"),
            ([file("apps/padiem-chat/app/auth_routes.py"),
              file("apps/padiem-chat/static/app.js")], "chat_only", "true"),
            ([file("apps/padiem-chat/static/app.js")], "static_only", "false"),
            ([file("apps/padiem-chat/tests/test_password_auth.py")], "tests_only", "false"),
            ([file(".github/workflows/b62-padiem-chat-ci.yml")], "full", "false"),
        )
        for files, expected_scope, expected_chat in cases:
            with self.subTest(files=files), tempfile.TemporaryDirectory() as tmp:
                output = Path(tmp) / "output.txt"
                event = fake_event()
                event["pull_request"]["changed_files"] = len(files)
                with patch.dict(os.environ, {"GITHUB_OUTPUT": str(output)}, clear=False), \
                        patch.object(module, "_load_event_files",
                                     return_value=(event, "pull_request", files)):
                    module.main()
                values = dict(line.split("=", 1) for line in output.read_text().splitlines())
                self.assertEqual(values["scope"], expected_scope)
                self.assertEqual(values["chat_source_changed"], expected_chat)

    def test_unprovable_change_set_runs_the_chat_suite(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "output.txt"
            with patch.dict(os.environ, {"GITHUB_OUTPUT": str(output)}, clear=False), \
                    patch.object(module, "_load_event_files",
                                 return_value=(fake_event(), "pull_request", None)):
                module.main()
            values = dict(line.split("=", 1) for line in output.read_text().splitlines())
        self.assertEqual(values["scope"], "full")
        self.assertEqual(values["chat_source_changed"], "true")

    def test_workflow_runs_the_full_chat_suite_for_app_source_changes(self):
        text = (ROOT / ".github/workflows/b62-padiem-chat-ci.yml").read_text(encoding="utf-8")
        self.assertIn("chat_source_changed: ${{ steps.classify-b62.outputs.chat_source_changed }}", text)
        self.assertIn("name: B62 Chat full pytest (app change)", text)
        self.assertIn("needs.registry-ci-plan.outputs.chat_source_changed == 'true'", text)
        self.assertIn("Run the full B62 Chat pytest suite (fail closed)", text)
        self.assertIn("needs.b62-chat-pytest.result", text)
        self.assertIn('test "$CHAT_RESULT" = success', text)
        self.assertIn('test "$CHAT_RESULT" = skipped', text)

    def test_workflow_focused_core_job_also_runs_for_selected_core_tests(self):
        text = (ROOT / ".github/workflows/b62-padiem-chat-ci.yml").read_text(encoding="utf-8")
        self.assertIn(
            "needs.registry-ci-plan.outputs.scope == 'core_focused_only' || "
            "needs.registry-ci-plan.outputs.core_tests != ''", text)
        self.assertIn(
            "CORE_TESTS: ${{ needs.registry-ci-plan.outputs.core_tests }}", text)
        self.assertIn('test "$PARSER_RESULT" = success', text)

    def test_b14_isolated_pilot_app_and_test_modules_prove_worker_source_unchanged(self):
        # B62 Workerd probes import B62 sources/Core, not the independent B14
        # app. Keep B62 Chat integration and B14 suites, but skip 4 unchanged
        # Workerd process launches and unchanged Core pytest.
        samples = (
            "apps/korean-ai-platform/app/factory.py",
            "apps/korean-ai-platform/app/pilot/b14_execution.py",
            "apps/korean-ai-platform/app/pilot/b14_models.json",
            "apps/korean-ai-platform/app/pilot/nested/runner.py",
        )
        for path in samples:
            with self.subTest(path=path):
                self.assertEqual(module.impact_scope([file(path)]), module.B14_ONLY)
        self.assertEqual(module.impact_scope([
            file("apps/korean-ai-platform/app/pilot/runner.py"),
            file("apps/korean-ai-platform/tests/test_pilot.py"),
        ]), module.B14_ONLY)

    def test_b14_test_module_only_keeps_independent_b14_and_stable_b62_status(self):
        for path in (
            "apps/korean-ai-platform/tests/test_multimodal.py",
            "apps/korean-ai-platform/tests/test_pilot.py",
            "apps/korean-ai-platform/tests/test_b14_native_parameters.py",
        ):
            with self.subTest(path=path):
                self.assertEqual(module.impact_scope([file(path)]), module.B14_TESTS_ONLY)
        self.assertEqual(module.impact_scope([
            file("apps/korean-ai-platform/tests/test_multimodal.py"),
            file("apps/korean-ai-platform/tests/test_pilot.py", "added"),
        ]), module.B14_TESTS_ONLY)

        # Mixed B14 source+tests must run B62's existing integration and bundle.
        self.assertEqual(module.impact_scope([
            file("apps/korean-ai-platform/tests/test_pilot.py"),
            file("apps/korean-ai-platform/app/pilot/b14_execution.py"),
        ]), module.B14_ONLY)
        for unsafe in (
            "apps/korean-ai-platform/tests/conftest.py",
            "apps/korean-ai-platform/tests/test_nested/test_provider.py",
            "apps/korean-ai-platform/pyproject.toml",
            "apps/korean-ai-platform/uv.lock",
            "apps/padiem-chat/app/claw_general_routes.py",
            ".github/workflows/b62-padiem-chat-ci.yml",
        ):
            with self.subTest(unsafe=unsafe):
                self.assertEqual(module.impact_scope([
                    file("apps/korean-ai-platform/tests/test_multimodal.py"),
                    file(unsafe),
                ]), module.FULL)
        for bad in (
            [file("apps/korean-ai-platform/tests/test_pilot.py", "removed")],
            [file("apps/korean-ai-platform/tests/test_pilot.py", "renamed")],
            [file("apps/korean-ai-platform/tests/test_pilot.py")] * 2,
        ):
            self.assertEqual(module.impact_scope(bad), module.FULL)

    def test_b14_test_scope_uses_exact_pr_and_push_comparison(self):
        for event_type in ("pull_request", "push"):
            event = fake_event(event_type)
            data = {"status": "ahead", "files": [
                file("apps/korean-ai-platform/tests/test_pilot.py"),
            ]}
            with patch.object(module.urllib.request, "urlopen",
                              return_value=io.BytesIO(json.dumps(data).encode())):
                self.assertEqual(module.impact_scope(
                    module.changed_files(event, event_type, REPO, "token")
                ), module.B14_TESTS_ONLY)

    def test_b14_test_scope_maintains_required_status_and_independent_full_b14(self):
        workflow = (ROOT / ".github/workflows/b62-padiem-chat-ci.yml").read_text(encoding="utf-8")
        independent = (ROOT / ".github/workflows/validate-b14-alpha.yml").read_text(encoding="utf-8")
        self.assertIn("name: b62-test", workflow)
        self.assertIn('elif [ "$SCOPE" = b14_tests_only ]; then', workflow)
        self.assertIn('test "$MM_RESULT" = success', workflow)
        self.assertIn("B62_CI_MODE=B14_TESTS_ONLY", workflow)
        # CTO 2026-11-02: only the Worker lane still needs the scope exclusion;
        # the host suite now runs on the nightly/manual events instead, which a
        # b14_tests_only PR can never trigger.
        self.assertEqual(workflow.count("outputs.scope != 'b14_tests_only'"), 1)
        self.assertIn(
            "if: ${{ (github.event_name == 'schedule' || github.event_name == 'workflow_dispatch') "
            "&& needs.registry-ci-plan.result == 'success' }}",
            workflow,
        )
        self.assertIn("run: uv run pytest -q", independent)
        self.assertIn("apps/korean-ai-platform/**", independent)

    def test_b14_isolated_scope_fails_closed_for_mixed_deps_ci_and_unknown(self):
        b14 = file("apps/korean-ai-platform/app/pilot/b14_execution.py")
        hazards = (
            "apps/korean-ai-platform/pyproject.toml",
            "apps/korean-ai-platform/requirements.txt",
            "apps/korean-ai-platform/uv.lock",
            "apps/korean-ai-platform/app/middleware.js",
            "apps/korean-ai-platform/tests/conftest.py",
            "apps/korean-ai-platform/tests/test_nested/test_b14.py",
            "apps/padiem-chat/worker.py",
            "apps/padiem-chat/pylock.toml",
            "apps/padiem-chat/app/claw_routes.py",
            "apps/padiem-chat/tests/test_password_auth.py",
            "apps/padiem-chat/static/app.js",
            "packages/padiem-ai-core/padiem_ai_core/b14_transport.py",
            ".github/workflows/b62-padiem-chat-ci.yml",
            ".github/scripts/b62_ci_impact_scope_3989.py",
        )
        for path in hazards:
            with self.subTest(path=path):
                self.assertNotEqual(module.impact_scope([b14, file(path)]),
                                    module.B14_ONLY)
        for invalid in (
            [file(b14["filename"], "renamed")],
            [file(b14["filename"], "deleted")],
            [b14, b14],
            [file("apps/korean-ai-platform/app/pilot/../worker.py")],
            [file("apps/korean-ai-platform/app/pilot\\worker.py")],
        ):
            with self.subTest(paths=invalid):
                self.assertEqual(module.impact_scope(invalid), module.FULL)

    def test_exact_pr_and_push_compare_b14_only(self):
        for event_type in ("pull_request", "push"):
            event = fake_event(event_type)
            data = {"status": "ahead", "files": [
                file("apps/korean-ai-platform/app/pilot/b14_execution.py")
            ]}
            with patch.object(module.urllib.request, "urlopen",
                              return_value=io.BytesIO(json.dumps(data).encode())):
                self.assertEqual(module.impact_scope(
                    module.changed_files(event, event_type, REPO, "token")
                ), module.B14_ONLY)

    def test_mixed_product_or_ci_files_always_full(self):
        for outside in (
            "packages/padiem-ai-core/padiem_ai_core/web_runtime.py",
            "apps/korean-ai-platform/app/pilot/b14_models.json",
            "packages/padiem-control-plane/padiem_control_plane/product_tier_routes.py",
            "reference/business-66-padiem-quote-v1/index.html",
            "apps/padiem-chat/wrangler.toml",
            "apps/padiem-chat/uv.lock",
            "apps/padiem-chat/pyproject.toml",
            "apps/padiem-chat/pylock.toml",
            "apps/padiem-chat/app/model_registry.json",
            "apps/padiem-chat/scripts/vendor_helper.py",
            ".github/workflows/b62-padiem-chat-ci.yml",
            ".github/scripts/b62_ci_impact_scope_3989.py",
            "docs/operations/CI_3989_ENGINE_LL_ROUTING.md",
        ):
            self.assertEqual(module.impact_scope([
                file("apps/padiem-chat/static/app.js"), file(outside),
            ]), module.FULL)

    def test_mixed_static_and_python_retains_worker_probes(self):
        self.assertEqual(module.impact_scope([
            file("apps/padiem-chat/static/app.js"),
            file("apps/padiem-chat/worker.py"),
        ]), module.CHAT_ONLY)

    def test_malformed_file_lists_full(self):
        cases = [None, [], {}, "file", [{}], [file("app/foo", "removed")],
                 [file("apps/padiem-chat/static/a.js", "renamed")],
                 [file("apps/padiem-chat/static/a.js")] * 2,
                 [file("apps/padiem-chat/static/../worker.py")],
                 [file("apps/padiem-chat/static\\app.js")],
                 [file("apps/padiem-chat/static/a.js")] * 101]
        for case in cases:
            with self.subTest(case=str(case)[:60]):
                self.assertEqual(module.impact_scope(case), module.FULL)

    def test_exact_compare_pr_and_push(self):
        for event_type in ("pull_request", "push"):
            event = fake_event(event_type)
            data = {"status": "ahead", "files": [file("apps/padiem-chat/static/app.js")]}
            with patch.object(module.urllib.request, "urlopen", return_value=io.BytesIO(json.dumps(data).encode())) as call:
                self.assertEqual(module.impact_scope(
                    module.changed_files(event, event_type, REPO, "token")
                ), module.STATIC_ONLY)
                self.assertIn(f"/compare/{SHA_A}...{SHA_B}", call.call_args.args[0].full_url)

    def test_diverged_pr_with_exact_files_preserves_small_ui_scope(self):
        # Real #4533: main advanced independently; GitHub compare returned
        # diverged even though the PR changed exactly one Claw CSS stylesheet.
        cases = (
            ([file("apps/padiem-chat/static/claw-focus-layout.css")], module.STATIC_ONLY),
            ([file("apps/korean-ai-platform/tests/test_pilot.py")], module.B14_TESTS_ONLY),
            ([file("apps/padiem-chat/app/auth_routes.py")], module.CHAT_ONLY),
        )
        for files, scope in cases:
            with self.subTest(scope=scope):
                event = fake_event()
                event["pull_request"]["changed_files"] = len(files)
                reply = {"status": "diverged", "ahead_by": 1, "behind_by": 3,
                         "files": files}
                with patch.object(module.urllib.request, "urlopen",
                                  return_value=io.BytesIO(json.dumps(reply).encode())):
                    self.assertEqual(module.impact_scope(
                        module.changed_files(event, "pull_request", REPO, "token")
                    ), scope)

    def test_diverged_pr_requires_exact_untruncated_source_evidence(self):
        css = file("apps/padiem-chat/static/claw-focus-layout.css")
        exact = {"status": "diverged", "ahead_by": 1, "behind_by": 3,
                 "files": [css]}
        cases = (
            ({}, exact),  # missing PR changed-file count is not proof
            ({"changed_files": 2}, exact),  # truncated compare
            ({"changed_files": 0}, exact),
            ({"changed_files": True}, exact),
            ({"changed_files": 1}, dict(exact, ahead_by=0)),
            ({"changed_files": 1}, dict(exact, ahead_by="1")),
            ({"changed_files": 1}, dict(exact, status="behind")),
        )
        for attributes, reply in cases:
            with self.subTest(attributes=attributes, status=reply["status"]):
                event = fake_event()
                event["pull_request"].update(attributes)
                with patch.object(module.urllib.request, "urlopen",
                                  return_value=io.BytesIO(json.dumps(reply).encode())):
                    self.assertIsNone(module.changed_files(
                        event, "pull_request", REPO, "token"))
        with patch.object(module.urllib.request, "urlopen",
                          return_value=io.BytesIO(json.dumps(exact).encode())):
            self.assertIsNone(module.changed_files(
                fake_event("push"), "push", REPO, "token"))

    def test_fail_closed_on_event_and_api_ambiguity(self):
        for event_type in ("workflow_dispatch", "schedule", "delete"):
            self.assertIsNone(module.changed_files(fake_event(), event_type, REPO, "token"))
        for data in (
            {"status": "behind", "files": [file("apps/padiem-chat/static/app.js")]},
            {"status": "ahead", "files": [file("apps/padiem-chat/static/app.js")] * 101},
            {"status": "ahead", "files": None},
        ):
            with patch.object(module.urllib.request, "urlopen", return_value=io.BytesIO(json.dumps(data).encode())):
                self.assertIsNone(module.changed_files(fake_event(), "pull_request", REPO, "token"))
        event = fake_event()
        event["pull_request"]["head"]["sha"] = "broken"
        self.assertIsNone(module.changed_files(event, "pull_request", REPO, "token"))
        self.assertIsNone(module.changed_files(fake_event(), "pull_request", REPO, ""))
        self.assertIsNone(module.changed_files(fake_event(), "pull_request", "someone/else", "token"))

    def test_ui_contract_scanner_finds_modules_that_read_static(self):
        with tempfile.TemporaryDirectory() as tmp:
            tests = Path(tmp) / "apps/padiem-chat/tests"
            tests.mkdir(parents=True)
            (tests / "test_join_static.py").write_text(
                'from pathlib import Path\nROOT = Path(__file__).parents[1]\nAPP = ROOT / "static" / "app.js"\n',
                encoding="utf-8")
            (tests / "test_literal_static.py").write_text(
                'INDEX = "static/index.html"\n', encoding="utf-8")
            (tests / "test_path_static.py").write_text(
                'from pathlib import Path\nSTATIC = Path("static")\n', encoding="utf-8")
            (tests / "test_os_join.py").write_text(
                'import os\nSTYLES = os.path.join("root", "static", "styles.css")\n', encoding="utf-8")
            (tests / "test_prose_only.py").write_text(
                'NOTE = "the static assets are served elsewhere"\n', encoding="utf-8")
            (tests / "test_reads_css.py").write_text(
                'CSS = "apps/padiem-chat/static/styles.css"\n', encoding="utf-8")
            observed = module.ui_contract_tests(Path(tmp))
            self.assertEqual(observed, (
                "tests/test_join_static.py",
                "tests/test_literal_static.py",
                "tests/test_os_join.py",
                "tests/test_path_static.py",
                "tests/test_reads_css.py",
            ))

    def test_ui_contract_scanner_includes_deployed_parity_audit(self):
        # #7599: deployed parity audit is a load-bearing contract that must always run on static changes
        with tempfile.TemporaryDirectory() as tmp:
            tests = Path(tmp) / "apps/padiem-chat/tests"
            tests.mkdir(parents=True)
            (tests / "test_deployed_parity_audit.py").write_text(
                '# parity test without literal static path in ast\n', encoding="utf-8")
            observed = module.ui_contract_tests(Path(tmp))
            self.assertEqual(observed, ("tests/test_deployed_parity_audit.py",))

    def test_ui_mixed_scope_emits_full_chat_pytest_trigger(self):
        # #7599: static+tests changes must run full Chat pytest so other broken tests cannot merge green
        files = [
            file("apps/padiem-chat/static/app.js"),
            file("apps/padiem-chat/tests/test_password_auth.py"),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "output.txt"
            event = fake_event()
            event["pull_request"]["changed_files"] = len(files)
            with patch.dict(os.environ, {"GITHUB_OUTPUT": str(output)}, clear=False), \
                    patch.object(module, "_load_event_files",
                                 return_value=(event, "pull_request", files)):
                module.main()
            values = dict(line.split("=", 1) for line in output.read_text().splitlines())
        self.assertEqual(values["scope"], "ui_mixed")
        self.assertEqual(values["chat_source_changed"], "true")

    def test_static_change_emits_discovered_ui_contract_and_app_only_never_does(self):
        cases = (
            ([file("apps/padiem-chat/static/app.js")], "static_only", "true", "tests/test_ui.py"),
            ([file("apps/padiem-chat/app/chat_routes.py")], "chat_only", "false", ""),
        )
        for files, expected_scope, expected_static, expected_contract in cases:
            with self.subTest(files=files), tempfile.TemporaryDirectory() as tmp:
                output = Path(tmp) / "output.txt"
                env = {"GITHUB_OUTPUT": str(output)}
                with patch.dict(os.environ, env, clear=False), patch.object(
                        module, "_load_event_files", return_value=(fake_event(), "pull_request", files)), patch.object(
                        module, "ui_contract_tests", return_value=("tests/test_ui.py",)):
                    module.main()
                values = dict(line.split("=", 1) for line in output.read_text().splitlines())
                self.assertEqual(values["scope"], expected_scope)
                self.assertEqual(values["static_changed"], expected_static)
                self.assertEqual(values["ui_contract"], expected_contract)

    def test_static_change_with_no_discovered_contract_module_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "output.txt"
            with patch.dict(os.environ, {"GITHUB_OUTPUT": str(output)}, clear=False), patch.object(
                    module, "_load_event_files", return_value=(
                        fake_event(), "pull_request",
                        [file("apps/padiem-chat/static/app.js")])), patch.object(
                    module, "ui_contract_tests", return_value=()):
                module.main()
            values = dict(line.split("=", 1) for line in output.read_text().splitlines())
            self.assertEqual(values["static_changed"], "true")
            self.assertEqual(values["ui_contract"], "")
            self.assertEqual(values["scope"], "static_only")

    def test_print_ui_contract_flag_prints_only_the_discovered_modules(self):
        with patch.object(module, "ui_contract_tests",
                          return_value=("tests/a.py", "tests/b.py")), patch.object(
                sys, "argv", ["classifier", "--print-ui-contract"]), contextlib.redirect_stdout(io.StringIO()) as out:
            module.main()
        self.assertEqual(out.getvalue().strip(), "tests/a.py tests/b.py")

    def test_static_ui_contract_module_cap_matches_workflow(self):
        text = (ROOT / ".github/workflows/b62-padiem-chat-ci.yml").read_text(encoding="utf-8")
        contract = text.split("  b62-ui-contract-tests:\n", 1)[1].split(
            "  b62-ui-mixed-tests:\n", 1
        )[0]
        bounds = [line.strip() for line in contract.splitlines()
                  if line.strip().startswith('test "${#modules[@]}" -le ')]
        self.assertEqual(
            bounds, [f'test "${{#modules[@]}}" -le {module.UI_CONTRACT_MAX_MODULES}']
        )

    def test_ui_contract_module_count_has_headroom_before_the_cap(self):
        # Fail early while there is still time to raise the bound; an exact
        # match silently empties ui_contract_tests() and breaks the gate.
        count = len(module.ui_contract_tests(ROOT))
        limit = int(module.UI_CONTRACT_MAX_MODULES * 0.9)
        self.assertLessEqual(
            count, limit,
            f"UI contract modules={count} reached 90% of cap={module.UI_CONTRACT_MAX_MODULES}; raise the cap before it empties discovery",
        )

    def test_workflow_runs_all_static_contracts_and_requires_their_result(self):
        text = (ROOT / ".github/workflows/b62-padiem-chat-ci.yml").read_text(encoding="utf-8")
        self.assertIn("ui_contract: ${{ steps.classify-b62.outputs.ui_contract }}", text)
        self.assertIn("static_changed: ${{ steps.classify-b62.outputs.static_changed }}", text)
        self.assertIn("name: B62 static UI contract pytest", text)
        self.assertIn("needs.registry-ci-plan.outputs.ui_contract != ''", text)
        self.assertIn("UI_CONTRACT_MODULES: ${{ needs.registry-ci-plan.outputs.ui_contract }}", text)
        self.assertIn("needs.b62-ui-contract-tests.result", text)
        self.assertIn('if [ "$STATIC_CHANGED" = true ]; then', text)
        self.assertIn('test "$CONTRACT_RESULT" = success', text)
        self.assertIn('test "$CONTRACT_RESULT" = skipped', text)

    def test_workflow_maintains_full_chat_and_bundle_with_status(self):
        text = (ROOT / ".github/workflows/b62-padiem-chat-ci.yml").read_text(encoding="utf-8")
        self.assertIn("name: b62-test", text)
        self.assertIn("name: B62 full regression", text)
        runner = (ROOT / ".github/scripts/b62_host_pytest_overlap_4070.sh").read_text(encoding="utf-8")
        self.assertIn("run: bash ../../.github/scripts/b62_host_pytest_overlap_4070.sh", text)
        self.assertIn("uv run --locked python -m pytest -q", runner)
        self.assertIn("uv run --extra dev python -m pytest -q", runner)
        self.assertIn("B62_HOST_PYTEST_OVERLAP=FAIL", runner)
        self.assertIn("run: uv run --locked pywrangler deploy --dry-run", text)
        self.assertIn("name: Real Worker/Pyodide probes (four assertions, one Workerd, fail-closed)", text)
        self.assertIn("run: bash ../../.github/scripts/b62_worker_probe_parallel.sh", text)
        # Main owns pinned Wrangler prewarming within its parallel runner.
        runner = (ROOT / ".github/scripts/b62_worker_probe_parallel.sh").read_text(encoding="utf-8")
        self.assertIn("npx --yes wrangler@4.130.0 --version", runner)
        self.assertLess(runner.index("npx --yes wrangler@4.130.0 --version"),
                        runner.index("for index in 0 1 2 3; do"))
        self.assertIn("scope: ${{ steps.classify-b62.outputs.scope }}", text)
        self.assertIn("B62_CI_IMPACT_SCOPE=", SCRIPT.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()


class SourceReadScopeTests(unittest.TestCase):
    """#8212: tests that read a changed source as text must be selected even
    when they never import it. The import graph alone cannot see this edge."""

    @staticmethod
    def _reader(name, target):
        return (
            "from pathlib import Path\n"
            "ROOT = Path(__file__).resolve().parents[3]\n"
            f"CHANGED = ROOT / \"{target}\"\n"
            "source = CHANGED.read_text(encoding=\"utf-8\")\n"
            "def test_source():\n    assert source\n"
        )

    def test_executor_change_selects_its_verbatim_reader(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = "apps/korean-ai-code-agent/src/kagent/local_agent_oracle_mesh_executor.py"
            B62ScopeTests._tests_tree(tmp, {
                "test_5479_longpoll_bounded_wait.py": self._reader("5479", target),
                "test_unrelated.py": self._reader("unrelated", "apps/padiem-chat/app/other.py"),
            })
            files = [file(target)]
            selected = module.source_read_tests(files, Path(tmp))
            self.assertEqual(selected, ("tests/test_5479_longpoll_bounded_wait.py",))
            values = B62ScopeTests._run_main(self, files, tmp)
        self.assertEqual(values["scope"], "full")
        self.assertEqual(values["source_read_tests"], "tests/test_5479_longpoll_bounded_wait.py")

    def test_unrelated_change_selects_no_source_reader(self):
        with tempfile.TemporaryDirectory() as tmp:
            B62ScopeTests._tests_tree(tmp, {
                "test_5479_longpoll_bounded_wait.py": self._reader(
                    "5479", "apps/korean-ai-code-agent/src/kagent/local_agent_oracle_mesh_executor.py"),
            })
            selected = module.source_read_tests(
                [file("apps/padiem-chat/app/chat_routes.py")], Path(tmp))
            self.assertEqual(selected, ())

    def test_cap_overflow_fails_closed_to_full_suite(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = "apps/padiem-chat/app/chat_routes.py"
            modules = {
                f"test_reader_{i}.py": self._reader(str(i), target)
                for i in range(module.SOURCE_READ_MAX_MODULES + 1)
            }
            B62ScopeTests._tests_tree(tmp, modules)
            files = [file(target)]
            self.assertIsNone(module.source_read_tests(files, Path(tmp)))
            values = B62ScopeTests._run_main(self, files, tmp)
        self.assertEqual(values["scope"], "chat_only")
        self.assertEqual(values["chat_source_changed"], "true")
        self.assertEqual(values["source_read_tests"], "")

    def test_unparseable_reader_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            B62ScopeTests._tests_tree(tmp, {
                "test_broken.py": (
                    "CHANGED.read_text(encoding='utf-8')\n"
                    "def test(:  # apps/padiem-chat/app/chat_routes.py\n"
                ),
                "test_reader.py": self._reader(
                    "ok", "apps/padiem-chat/app/chat_routes.py"),
            })
            self.assertIsNone(
                module.source_read_tests([file("apps/padiem-chat/app/chat_routes.py")], Path(tmp)))

    @staticmethod
    def _css_token_files():
        return [
            file("apps/padiem-chat/static/padiem-tokens.css"),
            file("apps/padiem-chat/tests/test_261109_primary_tokens_7187.py"),
            file("padiem-reports/2026-11-24/7811-answer-actions-tokens/manifest.json", "added"),
        ]

    def test_css_token_evidence_scope_reduces_full_pytest_to_ui_modules(self):
        files = self._css_token_files()
        self.assertEqual(module.impact_scope(files), module.CSS_TOKEN_ONLY)
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "output.txt"
            event = fake_event()
            event["pull_request"]["changed_files"] = len(files)
            with patch.dict(os.environ, {"GITHUB_OUTPUT": str(output)}, clear=False), \
                    patch.object(module, "_load_event_files",
                                 return_value=(event, "pull_request", files)), \
                    patch.object(module, "REPO_ROOT", Path(tmp)), \
                    patch.object(module, "ui_contract_tests",
                                 return_value=("tests/test_ui.py",)):
                module.main()
            values = dict(line.split("=", 1) for line in output.read_text().splitlines())
        self.assertEqual(values["scope"], "css_token_only")
        self.assertEqual(values["chat_source_changed"], "false")
        self.assertEqual(values["static_changed"], "true")
        self.assertEqual(values["ui_contract"], "tests/test_ui.py")
        self.assertEqual(
            values["ui_tests"],
            "tests/test_261109_primary_tokens_7187.py tests/test_structure_ratchet.py",
        )
        self.assertEqual(values["source_read_tests"], "")

    def test_css_token_shape_with_mixed_or_uncertain_evidence_stays_full(self):
        base = self._css_token_files()
        renamed = [dict(base[2], status="renamed")] + base[:2]
        cases = (
            base + [file("apps/padiem-chat/static/app.js")],
            base + [file("apps/padiem-chat/app/chat_routes.py")],
            renamed,
            base + [file("padiem-reports/../secret.json")],
        )
        for files in cases:
            with self.subTest(files=files):
                self.assertEqual(module.impact_scope(files), module.FULL)
        # A count mismatch is never proof, even with the exact file list.
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "output.txt"
            event = fake_event()
            event["pull_request"]["changed_files"] = len(base) + 1
            with patch.dict(os.environ, {"GITHUB_OUTPUT": str(output)}, clear=False), \
                    patch.object(module, "_load_event_files",
                                 return_value=(event, "pull_request", base)), \
                    patch.object(module, "REPO_ROOT", Path(tmp)), \
                    patch.object(module, "ui_contract_tests",
                                 return_value=("tests/test_ui.py",)):
                module.main()
            values = dict(line.split("=", 1) for line in output.read_text().splitlines())
        self.assertEqual(values["scope"], "full")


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
            B62ScopeTests._tests_tree(tmp, {
                "test_5479_longpoll_bounded_wait.py": SourceReadScopeTests._reader("5479", target),
            })
            values = B62ScopeTests._run_main(self, [file(target)], tmp)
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
