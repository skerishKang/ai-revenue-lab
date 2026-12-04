"""Run the immutable version history and restore review in the actual JS module."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[3]
HARNESS = ROOT / "apps/padiem-chat/tests/skill_versions_runtime_8981.mjs"


def test_version_list_and_reviewed_rollback_use_the_app_confirmation_dialog():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js unavailable in this local test environment")
    completed = subprocess.run(
        [node, str(HARNESS)], cwd=ROOT, text=True, capture_output=True,
        check=False, timeout=40,
    )
    assert completed.returncode == 0, completed.stderr or completed.stdout
