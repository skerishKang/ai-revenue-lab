"""#3989 contract: B62 can install headless shell, never omit Linux deps.

Source tests run in existing plan job without a browser install or new lane.
Real Linux Chromium/visual verification remains mandatory on exact PR HEAD.
"""
from __future__ import annotations

import ast
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github/workflows/b62-browser-qa-unified.yml"
PLAN = ROOT / ".github/scripts/b62_browser_qa_path_plan.py"
VERSION = "1.55.0"
EXPECTED_JOBS = frozenset({
    "accessibility-browser-qa", "auth-history-browser-qa", "browser-qa",
    "browser-contract-qa",
    "conversation-delete-browser-qa", "conversation-export-browser-qa",
    "deep-research-browser-qa", "document-browser-qa",
    "error-retry-browser-qa", "image-browser-qa", "mobile-touch-target-qa",
    "project-delete-browser-qa", "project-files-browser-qa",
    "projects-browser-qa", "saved-outputs-browser-qa",
    "structured-answer-browser-qa", "web-search-browser-qa",
})


def jobs():
    source = WORKFLOW.read_text(encoding="utf-8").split("\n  plan:\n", 1)[1]
    chunks = re.split(r"(?=^  [a-z][a-z0-9-]*:\n)", source, flags=re.MULTILINE)
    found = {}
    for block in chunks:
        match = re.match(r"^  ([a-z][a-z0-9-]*):\n", block)
        if match:
            found[match.group(1)] = block
    return found


class B62HeadlessShellContract(unittest.TestCase):
    def test_five_group_jobs_install_pinned_headless_shell_with_os_deps(self):
        import json
        grouped=jobs()
        original=json.loads((ROOT/".github/ci/b62_browser_qa_paths.json").read_text(encoding="utf-8"))["jobs"]
        self.assertEqual(set(original),EXPECTED_JOBS)
        self.assertEqual(len(grouped),5)
        member_names=[]
        for name,source in grouped.items():
            with self.subTest(name=name):
                self.assertIn("runs-on: ubuntu-24.04",source)
                for marker in ("Install Chromium system libraries","Install Chromium browser","Cache pinned Playwright Chromium","Select Ubuntu archive for Playwright OS dependencies"):
                    self.assertEqual(source.count("name: "+marker),1)
                self.assertIn("uv run playwright install-deps chromium",source)
                self.assertIn("INFRA_DEP_INSTALL_100",source)
                self.assertIn("uv run playwright install --only-shell chromium",source)
                self.assertIn("actions/upload-artifact@v4",source)
                member_names.extend(re.findall(r"Record scenario: ([a-z-]+)",source))
        self.assertEqual(set(member_names),EXPECTED_JOBS)
        self.assertEqual(len(member_names),17)
        self.assertEqual(WORKFLOW.read_text(encoding="utf-8").count("uv run playwright install-deps chromium"),5)
        self.assertEqual(WORKFLOW.read_text(encoding="utf-8").count("uv run playwright install --only-shell chromium"),5)

    def test_all_chromium_call_sites_launch_only_default_headless_shell(self):
        inspected = []
        for source in sorted((ROOT / ".github/scripts").glob("b62*.py")):
            tree = ast.parse(source.read_text(encoding="utf-8"), filename=str(source))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                f = node.func
                if not isinstance(f, ast.Attribute) or f.attr != "launch":
                    continue
                browser = f.value
                if not isinstance(browser, ast.Attribute) or browser.attr != "chromium":
                    continue
                kw = {x.arg: x.value for x in node.keywords}
                self.assertFalse(node.args, f"positional browser launch {source.name}")
                self.assertNotIn("channel", kw, source.name)
                self.assertNotIn("executable_path", kw, source.name)
                if "headless" in kw:
                    self.assertIsInstance(kw["headless"], ast.Constant, source.name)
                    self.assertIs(kw["headless"].value, True, source.name)
                inspected.append(source.name)
        self.assertGreaterEqual(len(inspected), 25, inspected)

    def test_existing_daily_strict_certification_keeps_split_full_browser_install(self):
        scheduled = (ROOT / ".github/workflows/b62-glass-animation-timing-certification.yml")
        content = scheduled.read_text(encoding="utf-8")
        self.assertIn("B62_GLASS_SHELL_MODE: strict", content)
        self.assertIn("uv run playwright install-deps chromium", content)
        self.assertIn("uv run playwright install chromium", content)
        self.assertIn("steps.playwright-browser-cache.outputs.cache-hit != 'true'", content)
        self.assertIn("key: b62-playwright-1.55.0-", content)
        self.assertNotIn("install --with-deps chromium", content)
        self.assertIn("  schedule:", content)

    def test_pr_glass_gate_selects_archive_before_the_font_download(self):
        gate = (
            ROOT / ".github/workflows/validate-b01-v6-living-index.yml"
        ).read_text(encoding="utf-8")
        mirror = gate.index("b62_playwright_apt_mirror_3989.sh")
        self.assertLess(mirror, gate.index("fonts-noto-cjk"))
        self.assertLess(mirror, gate.index("apt-get update"))

    def test_plan_guard_pins_this_install_scope_contract(self):
        plan=PLAN.read_text(encoding="utf-8")
        workflow=WORKFLOW.read_text(encoding="utf-8")
        self.assertIn('".github/tests/test_3989_b62_headless_shell_install.py"',plan)
        self.assertIn("python -m unittest discover -s .github/tests -p test_3989_b62_headless_shell_install.py -v",workflow)
        for group in ("qa-shell-visual","qa-session-conversation","qa-project-workspace","qa-content-tools","qa-a11y-contract"):
            self.assertIn("  "+group+":",workflow)


if __name__ == "__main__":
    unittest.main()
