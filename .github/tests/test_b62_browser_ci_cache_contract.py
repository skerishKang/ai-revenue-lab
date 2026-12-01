"""Guard 17 original QA scenarios grouped into five cached jobs."""
import json
import unittest
from pathlib import Path
import re

ROOT=Path(__file__).resolve().parents[2]
MASTER=ROOT/".github/workflows/b62-browser-qa-unified.yml"
MANIFEST=ROOT/".github/ci/b62_browser_qa_paths.json"
GROUPS={
    "qa-shell-visual":["browser-qa"],
    "qa-session-conversation":["auth-history-browser-qa","conversation-delete-browser-qa","conversation-export-browser-qa","saved-outputs-browser-qa","error-retry-browser-qa"],
    "qa-project-workspace":["projects-browser-qa","project-files-browser-qa","project-delete-browser-qa"],
    "qa-content-tools":["document-browser-qa","image-browser-qa","web-search-browser-qa","deep-research-browser-qa","structured-answer-browser-qa"],
    "qa-a11y-contract":["accessibility-browser-qa","mobile-touch-target-qa","browser-contract-qa"],
}

class B62BrowserCacheContractTests(unittest.TestCase):
    def test_all_unified_browser_qa_jobs_have_safe_reusable_caches(self):
        source=MASTER.read_text(encoding="utf-8")
        heads=list(re.finditer(r"(?m)^  ([a-z][a-z0-9-]+):$",source))
        jobs={m.group(1):source[m.end():heads[i+1].start() if i+1<len(heads) else len(source)] for i,m in enumerate(heads)}
        originals=json.loads(MANIFEST.read_text(encoding="utf-8"))["jobs"]
        self.assertEqual(len(originals),17)
        self.assertEqual(set(jobs),{"plan",*GROUPS})
        self.assertEqual(set(member for lanes in GROUPS.values() for member in lanes),set(originals))
        for name,lanes in GROUPS.items():
            with self.subTest(group=name):
                block=jobs[name]
                self.assertIn("runs-on: ubuntu-24.04",block)
                for stepname in ("Cache pinned Playwright Chromium","Install Chromium system libraries","Install Chromium browser","Install uv","Resolve B62","Fail closed on original QA member failures","Upload original scenario status evidence"):
                    self.assertEqual(block.count("name: "+stepname),1,stepname)
                self.assertIn("actions/cache@v4",block)
                self.assertIn("path: ~/.cache/ms-playwright",block)
                self.assertIn("key: b62-playwright-headless-shell-1.55.0-",block)
                self.assertIn("runner.os",block)
                self.assertIn("runner.arch",block)
                self.assertIn("INFRA_DEP_INSTALL_100",block)
                for lane in lanes:
                    self.assertEqual(block.count("Record scenario: "+lane),1)
                    self.assertIn("needs.plan.outputs."+lane.replace("-","_"),block)
        self.assertIn("  pull_request:",source)
        self.assertIn("  workflow_dispatch:",source)
        self.assertIn("cancel-in-progress: true",source)
