"""Run the account skill trash UI contract through the real JavaScript module."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[3]
HARNESS = ROOT / "apps/padiem-chat/tests/skill_trash_runtime_9911.mjs"


def test_account_skill_trash_moves_restores_and_permanent_deletes():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is not installed in this local Python test environment")
    completed = subprocess.run(
        [node, str(HARNESS)], cwd=ROOT, text=True, capture_output=True,
        check=False, timeout=40,
    )
    assert completed.returncode == 0, completed.stderr or completed.stdout
