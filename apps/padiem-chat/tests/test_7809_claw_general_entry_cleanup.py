"""#7809 13/13: the Chat command lane really reads the narrow PC intent functions."""
from __future__ import annotations

import importlib


def test_patch_bound_reaches_real_chat_command_caller(monkeypatch):
    lane = importlib.import_module("app.chat_pc_command")
    fake = lambda _text: (True, "sentinel-explicit-command")
    monkeypatch.setattr(lane, "_requested_local_command", fake)
    assert lane.chat_pc_command_for_turn("내 PC에서 `whoami` 실행해") == "sentinel-explicit-command"
    assert lane._match_command("내 PC에서 `whoami` 실행해") == (True, "sentinel-explicit-command")


def test_patch_bound_reaches_real_chat_natural_command_caller(monkeypatch):
    lane = importlib.import_module("app.chat_pc_command")
    fake = lambda _text: (True, "sentinel-natural-command")
    monkeypatch.setattr(lane, "_requested_natural_pc_query", fake)
    assert lane.chat_pc_command_for_turn("내 컴퓨터의 프로세스는?") == "sentinel-natural-command"
    # A file question retains the existing refusal even when the natural
    # matcher recognizes a PC query.
    assert lane.chat_pc_command_for_turn("내 컴퓨터 파일 보여줘") is None
