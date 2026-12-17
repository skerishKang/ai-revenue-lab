"""#9911 settings trash view: run the contract through the real static module."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
HARNESS = Path(__file__).resolve().parent / "trash_settings_runtime_9911.mjs"


def test_settings_trash_view_contract():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is not installed in this local Python test environment")
    completed = subprocess.run(
        [node, str(HARNESS)], cwd=ROOT, text=True, capture_output=True,
        check=False, timeout=60,
    )
    assert completed.returncode == 0, completed.stderr or completed.stdout
    assert "TRASH_SETTINGS_RUNTIME_CONTRACT=PASS" in completed.stdout
