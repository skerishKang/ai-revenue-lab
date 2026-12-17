"""Run the conversation trash screen contract through the real JavaScript module.

The harness also checks the shipped toggle button, locale copy and the
restore/permanent calls, so this file reads no static text itself.
"""
from __future__ import annotations

from pathlib import Path
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]
HARNESS = Path(__file__).resolve().parent / "conv_trash_runtime_9911.mjs"


def test_conversation_trash_moves_restores_and_permanent_deletes():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is not installed in this local Python test environment")
    completed = subprocess.run(
        [node, str(HARNESS)], cwd=ROOT, text=True, capture_output=True,
        check=False, timeout=40,
    )
    assert completed.returncode == 0, completed.stderr or completed.stdout
    assert "CONVERSATION_TRASH_RUNTIME_CONTRACT=PASS" in completed.stdout
