"""Contract: the B62 Chat full pytest shards are split by measured time and
every test file runs in exactly one shard.

The job used to deal the sorted files round-robin. Equal file counts left one
shard minutes behind (the slow tests sit in a few files), so the split now
weighs files with measured seconds. The exactly-once property is the
load-bearing part: it is checked here against the real file list and by the
script itself before it prints a shard.
"""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / ".github" / "scripts" / "b62_chat_pytest_shards.py"
WEIGHTS = ROOT / ".github" / "scripts" / "b62_chat_pytest_shard_weights.json"
CHAT = ROOT / "apps" / "padiem-chat"
WORKFLOW = ROOT / ".github" / "workflows" / "b62-padiem-chat-ci.yml"
SHARDS = 4

SPEC = importlib.util.spec_from_file_location("b62_chat_pytest_shards", SCRIPT)
shards = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(shards)


def chat_test_files() -> list[str]:
    """The same list as `find tests -name 'test_*.py' -type f | LC_ALL=C sort`."""

    found = [path.relative_to(CHAT).as_posix()
             for path in (CHAT / "tests").rglob("test_*.py")
             if path.is_file() and not path.is_symlink()]
    return sorted(found, key=lambda name: name.encode("utf-8"))


def run_script(files: list[str], shard: int, weights: Path = WEIGHTS) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--shards", str(SHARDS), "--shard", str(shard), "--weights", str(weights)],
        input="".join(name + "\n" for name in files), capture_output=True, text=True, timeout=60,
    )


class RealFileListTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.files = chat_test_files()
        cls.outputs = [run_script(cls.files, shard) for shard in range(1, SHARDS + 1)]

    def test_each_shard_command_succeeds_and_reports_the_check(self):
        self.assertGreater(len(self.files), SHARDS)
        for shard, result in enumerate(self.outputs, start=1):
            with self.subTest(shard=shard):
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("B62_CHAT_SHARD_EXACTLY_ONCE=PASS", result.stderr)

    def test_every_file_runs_in_exactly_one_shard(self):
        dealt = [line for result in self.outputs for line in result.stdout.splitlines()]
        self.assertEqual(len(dealt), len(self.files))
        self.assertEqual(sorted(dealt), sorted(self.files))
        for result in self.outputs:
            self.assertTrue(result.stdout.splitlines())

    def test_each_shard_keeps_the_sorted_order(self):
        position = {name: index for index, name in enumerate(self.files)}
        for result in self.outputs:
            mine = result.stdout.splitlines()
            self.assertEqual(mine, sorted(mine, key=position.__getitem__))

    def test_the_split_is_deterministic(self):
        again = run_script(self.files, 1)
        self.assertEqual(again.stdout, self.outputs[0].stdout)

    def test_estimated_shards_are_balanced_by_time(self):
        default, extra = shards.load_weights(WEIGHTS)
        _, loads = shards.plan(self.files, SHARDS, default, extra)
        # Longest-first onto the lightest shard: on the measured weights the
        # four estimated shard times sit within 5 % of each other.
        self.assertLessEqual(max(loads) - min(loads), 0.05 * max(loads))


class PlanRulesTest(unittest.TestCase):
    def test_heavy_files_spread_and_unmeasured_files_get_the_default(self):
        files = [f"tests/test_{index:03d}.py" for index in range(12)]
        extra = {"tests/test_000.py": 100_000, "tests/test_001.py": 90_000}
        buckets, loads = shards.plan(files, SHARDS, 1_000, extra)
        owner = {name: index for index, bucket in enumerate(buckets) for name in bucket}
        self.assertNotEqual(owner["tests/test_000.py"], owner["tests/test_001.py"])
        self.assertEqual(sum(loads), 12 * 1_000 + 190_000)
        self.assertEqual(sorted(name for bucket in buckets for name in bucket), files)

    def test_weights_for_files_that_no_longer_exist_are_ignored(self):
        files = ["tests/test_a.py", "tests/test_b.py", "tests/test_c.py", "tests/test_d.py"]
        buckets, _ = shards.plan(files, SHARDS, 1_000, {"tests/test_gone.py": 500_000})
        self.assertEqual(sorted(name for bucket in buckets for name in bucket), files)

    def test_bad_input_fails_closed(self):
        with self.assertRaisesRegex(shards.ShardError, "DUPLICATE"):
            shards.plan(["tests/test_a.py", "tests/test_a.py"] + [f"tests/test_{i}.py" for i in range(4)], SHARDS, 1_000, {})
        with self.assertRaisesRegex(shards.ShardError, "INPUT_EMPTY"):
            shards.plan([], SHARDS, 1_000, {})
        with self.assertRaisesRegex(shards.ShardError, "SHARD_EMPTY"):
            shards.plan(["tests/test_a.py", "tests/test_b.py"], SHARDS, 1_000, {})

    def test_cli_rejects_a_duplicate_list_and_an_out_of_range_shard(self):
        duplicate = run_script(["tests/test_a.py"] * 2 + [f"tests/test_{i}.py" for i in range(4)], 1)
        self.assertNotEqual(duplicate.returncode, 0)
        self.assertEqual(duplicate.stdout, "")
        self.assertIn("B62_CHAT_SHARD_INPUT_DUPLICATE", duplicate.stderr)
        outside = run_script([f"tests/test_{i}.py" for i in range(8)], SHARDS + 1)
        self.assertNotEqual(outside.returncode, 0)
        self.assertEqual(outside.stdout, "")

    def test_invalid_weights_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "weights.json"
            bad.write_text(json.dumps({"default_seconds": 0, "measured_extra_seconds": {}}), encoding="utf-8")
            result = run_script([f"tests/test_{i}.py" for i in range(8)], 1, bad)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("B62_CHAT_SHARD_WEIGHTS_INVALID", result.stderr)


class WeightsFileTest(unittest.TestCase):
    def test_weights_are_positive_and_name_chat_test_files(self):
        data = json.loads(WEIGHTS.read_text(encoding="utf-8"))
        self.assertGreater(data["default_seconds"], 0)
        self.assertTrue(data["measured_extra_seconds"])
        for name, seconds in data["measured_extra_seconds"].items():
            self.assertRegex(name, r"^tests/(?:.+/)?test_[^/]+\.py$")
            self.assertGreater(seconds, 0)


class WorkflowWiringTest(unittest.TestCase):
    def test_the_full_pytest_step_uses_the_split_and_fails_closed(self):
        text = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("mapfile -t all < <(find tests -name 'test_*.py' -type f | LC_ALL=C sort)", text)
        self.assertIn('test "${#all[@]}" -gt 0', text)
        self.assertIn(
            'printf \'%s\\n\' "${all[@]}" | python3 ../../.github/scripts/b62_chat_pytest_shards.py '
            '--shards "$SHARDS" --shard "$SHARD" > "$RUNNER_TEMP/b62-chat-shard-files.txt"',
            text,
        )
        self.assertIn('test "${#mine[@]}" -gt 0', text)
        self.assertIn(
            'B62_CHAT_SHARD_LIST="$RUNNER_TEMP/b62-chat-shard-files.txt" '
            'PYTHONPATH=../../.github/scripts uv run --locked python -m pytest -q '
            '-p b62_shard_select tests',
            text,
        )
        self.assertNotIn("|| true", text.split("Run the full B62 Chat pytest suite (fail closed)")[1].split("\n\n")[0])


if __name__ == "__main__":
    unittest.main()
