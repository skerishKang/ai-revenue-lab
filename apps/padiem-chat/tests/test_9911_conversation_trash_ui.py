"""Run the conversation trash screen contract through the real JavaScript module."""
from __future__ import annotations

from pathlib import Path
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]
HARNESS = Path(__file__).resolve().parent / "conv_trash_runtime_9911.mjs"
STATIC = ROOT / "static"


def test_conversation_trash_ui_copy_and_controls_are_shipped():
    index = (STATIC / "index.html").read_text(encoding="utf-8")
    locale = (STATIC / "locale-chat.js").read_text(encoding="utf-8")
    module = (STATIC / "chat-history-module.js").read_text(encoding="utf-8")
    assert 'id="historyTrashToggleButton"' in index
    assert 'data-locale-key="conversation-trash-toggle"' in index
    assert "‘{title}’ 대화를 휴지통으로 옮겨요. 30일 뒤 완전히 지워져요." in locale
    assert "Move conversation ‘{title}’ to trash? It will be permanently deleted in 30 days." in locale
    assert 'conversation-trash-restore' in module
    assert 'conversation-trash-permanent' in module
    assert "/restore" in module and "/permanent" in module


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
