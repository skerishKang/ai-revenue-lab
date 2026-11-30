import sys
import unittest
from tempfile import TemporaryDirectory
from unittest.mock import patch
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import tier_limit_guard as guard
from tier_limit_scan import python_findings, text_findings


class TierLimitGuardTests(unittest.TestCase):
    def test_python_sites(self):
        cases = (
            "MAX_ITEMS = 10 * 2", "def f(timeout: float = 20): pass",
            'schema = {"maxItems": 2}', "x = rows[1:100]",
            "if len(values) > 4: pass", "call(\n timeout=25)",
            "await asyncio.wait_for(task, 15)",
        )
        for source in cases:
            with self.subTest(source=source):
                self.assertTrue(list(python_findings(source)))

    def test_other_product_sources(self):
        for source in ('const maxItems: number = 2', '{"maximum": 10}',
                       'items.slice(0,\n 5)', 'AbortSignal.timeout(1000)'):
            self.assertTrue(list(text_findings(source)), source)

    def test_only_a_reasoned_comment_can_exempt_a_bound(self):
        for number in range(1, 7):
            self.assertFalse(list(python_findings(f"MAX_X = 4 # tier-limit-keep: {number} reason")))
            self.assertFalse(list(text_findings(f"const MAX_X = 4 // tier-limit-keep: {number} reason")))
        for suffix in ("7 invalid", "3", ""):
            self.assertTrue(list(python_findings("MAX_X = 4 # tier-limit-keep: " + suffix)))
        self.assertTrue(list(python_findings('MAX_X = 4; s = "# tier-limit-keep: 2 reason"')))
        self.assertFalse(list(python_findings("MAX_X = limits.max_items")))
        self.assertFalse(list(text_findings('const note = "MAX_X = 4"; // MAX_X = 5')))


    def test_new_duplicate_fails_and_migrated_allowance_must_be_removed(self):
        key = ("path", "slice", "expr")
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = root / "limits.tsv"
            manifest.write_text(guard.render({key: [10]}), encoding="ascii")
            with (patch.object(guard, "ROOT", root), patch.object(guard, "MANIFEST", manifest.name),
                  patch.object(sys, "argv", ["guard"]), patch.object(guard, "inventory") as inventory):
                inventory.return_value = {key: [("app.py", 30)]}
                guard.main()
                inventory.return_value[key].append(("app.py", 32))
                with self.assertRaisesRegex(SystemExit, r"app.py:32"):
                    guard.main()
                inventory.return_value = {}
                with self.assertRaisesRegex(SystemExit, "stale"):
                    guard.main()
                with patch.object(sys, "argv", ["guard", "--prune"]):
                    guard.main()
                self.assertEqual(manifest.read_bytes(), b"")
