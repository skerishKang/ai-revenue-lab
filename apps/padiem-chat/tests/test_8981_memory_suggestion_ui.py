"""Run the approval-only memory suggestion UI as executable JavaScript."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[3]
HARNESS = ROOT / "apps/padiem-chat/tests/memory_suggestion_runtime_8981.mjs"


def test_memory_suggestion_review_consent_and_account_opt_out():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js unavailable in this test environment")
    completed = subprocess.run(
        [node, str(HARNESS)], cwd=ROOT, capture_output=True, text=True,
        timeout=40, check=False,
    )
    assert completed.returncode == 0, completed.stderr or completed.stdout
