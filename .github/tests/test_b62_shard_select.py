"""Contract: b62_shard_select collects only the files named in its shard list."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / ".github" / "scripts"


class ShardSelectPluginTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.tests = self.root / "tests"
        self.tests.mkdir()
        for name in ("test_a.py", "test_b.py", "test_c.py"):
            (self.tests / name).write_text(
                f"def test_{name[5:-3]}():\n    assert True\n", encoding="utf-8"
            )
        (self.tests / "helper.py").write_text("VALUE = 1\n", encoding="utf-8")
        (self.tests / "sub").mkdir()
        (self.tests / "sub" / "test_nested.py").write_text(
            "def test_nested():\n    assert True\n", encoding="utf-8"
        )
        self.list_file = self.root / "shard.txt"

    def _run(self, names: list[str] | None = None, *, set_env: bool = True,
             list_path: Path | None = None) -> subprocess.CompletedProcess:
        env = dict(os.environ)
        env["PYTHONNOUSERSITE"] = "1"
        env["PYTHONPATH"] = str(SCRIPTS)
        env.pop("B62_CHAT_SHARD_LIST", None)
        if set_env:
            if names is not None:
                self.list_file.write_text(
                    "".join(name + "\n" for name in names), encoding="utf-8"
                )
            env["B62_CHAT_SHARD_LIST"] = str(list_path or self.list_file)
        return subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "--collect-only",
             "-p", "b62_shard_select", "tests"],
            cwd=self.root, env=env, capture_output=True, text=True, timeout=60,
        )

    def test_collects_only_the_listed_test_files(self):
        result = self._run(["tests/test_a.py", "tests/sub/test_nested.py"])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("tests/test_a.py::test_a", result.stdout)
        self.assertIn("tests/sub/test_nested.py::test_nested", result.stdout)
        self.assertNotIn("tests/test_b.py", result.stdout)
        self.assertNotIn("tests/test_c.py", result.stdout)
        self.assertIn("2 tests collected", result.stdout)

    def test_missing_list_environment_fails(self):
        result = self._run(set_env=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("B62_CHAT_SHARD_LIST_MISSING", result.stderr)

    def test_missing_list_file_fails(self):
        result = self._run(list_path=self.root / "absent.txt")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("B62_CHAT_SHARD_LIST_MISSING", result.stderr)

    def test_empty_list_fails(self):
        result = self._run([])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("B62_CHAT_SHARD_LIST_EMPTY", result.stderr)
        self.assertEqual(result.stdout.strip(), "")

    def test_listed_file_that_is_never_collected_fails_with_its_name(self):
        result = self._run(["tests/test_a.py", "tests/test_missing.py"])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("B62_CHAT_SHARD_LIST_UNSEEN", result.stderr)
        self.assertIn("tests/test_missing.py", result.stderr)


if __name__ == "__main__":
    unittest.main()
