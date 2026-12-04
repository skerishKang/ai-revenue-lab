"""Run the account skill UI contract through its real JavaScript module.

Behavior tests intentionally do not assert raw static source text: the existing
repository structure ratchet forbids adding another source-literal test.
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[3]
HARNESS = ROOT / "apps/padiem-chat/tests/skill_offer_runtime_8981.mjs"


def test_verified_skill_offer_review_and_owner_safe_library():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is not installed in this local Python test environment")
    completed = subprocess.run(
        [node, str(HARNESS)],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
        timeout=40,
    )
    assert completed.returncode == 0, completed.stderr or completed.stdout
