"""Contract tests for conservative impact observation and React clone path ownership."""
from __future__ import annotations

import importlib.util
from pathlib import Path
import re
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / ".github/scripts"))
from ci_impact_observation import classify


def rows(*paths):
    return [{"filename": p, "status": "modified"} for p in paths]


class ImpactObservationTests(unittest.TestCase):
    def test_css_only_is_static(self):
        result = classify(rows("apps/padiem-chat/static/sidebar-history-scroll.css"))
        self.assertEqual(result["kind"], "chat_static")
        self.assertEqual(result["b62_scope"], "static_only")
        self.assertLess(result["browser_selected"], result["browser_total"])

    def test_chat_python_keeps_chat_scope(self):
        result = classify(rows("apps/padiem-chat/app/mcp_gateway_transport.py"))
        self.assertEqual(result["kind"], "chat_python")
        self.assertTrue(result["chat_source"])

    def test_docs_only_keeps_policy_lane(self):
        self.assertEqual(classify(rows("docs/operations/README.md"))["kind"], "docs")

    def test_unexpected_path_runs_full(self):
        self.assertEqual(classify(rows("other/new_product.py"))["kind"], "full")
        self.assertEqual(classify(None)["kind"], "full")
        self.assertEqual(classify(rows("apps/padiem-chat/static/calendar.css",
                                       "other/new_product.py"))["kind"], "full")

    def test_invalid_rows_are_full(self):
        self.assertEqual(classify([{"filename": "../secret", "status": "modified"}])["kind"], "full")
        self.assertEqual(classify([{"filename": "docs/a.md", "status": "removed"}])["kind"], "full")
        self.assertEqual(classify(rows("docs/a.md", "docs/a.md"))["kind"], "full")

    def test_react_clone_only_direct_import_owners(self):
        workflow = (ROOT / ".github/workflows/b62-padiem-chat-react-ci.yml").read_text(encoding="utf-8")
        self.assertNotIn('apps/padiem-chat/static/**', workflow)
        # Check all sources actually imported by the clone in TS/TSX/CSS.
        expected = set()
        for source in (ROOT / "apps/padiem-chat-react/src").rglob("*"):
            if source.suffix not in (".css", ".ts", ".tsx", ".js"):
                continue
            text = source.read_text(encoding="utf-8")
            for imported in re.findall(
                r"(?:\.\./)+(?:apps/)?padiem-chat/static/([A-Za-z0-9_./-]+\.(?:css|js|html))",
                text,
            ):
                expected.add("apps/padiem-chat/static/" + imported)
        self.assertTrue(expected)
        for path in expected:
            self.assertIn('"' + path + '"', workflow)
        self.assertNotIn('"apps/padiem-chat/static/unused-not-imported.css"', workflow)


if __name__ == "__main__":
    unittest.main()
