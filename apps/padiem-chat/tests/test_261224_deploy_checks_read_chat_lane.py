"""배포 점검 도구가 실제 채팅 길의 신호를 읽고 같은 판정을 내린다."""
from __future__ import annotations

import asyncio
import importlib
import sys
from pathlib import Path

import pytest

from _support.pc_tool_lanes import HANG, PAUSE, PcLanes, RUN
from _support.turn_save import OWNER, body, post

SCRIPTS = Path(__file__).resolve().parents[3] / ".github" / "scripts"


@pytest.fixture
def scripts(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    before = set(sys.modules)
    yield importlib.import_module
    for name in set(sys.modules) - before:
        if str(SCRIPTS) in str(getattr(sys.modules[name], "__file__", "")):
            del sys.modules[name]


class Opener:
    """점검 도구의 요청을 실제 앱에 넣고, 받은 줄을 그대로 돌려준다."""

    def __init__(self, lanes):
        self.lanes = lanes
        self.paths: list[str] = []

    def open(self, request, timeout=None):
        import json

        self.paths.append(request.selector)
        self.status, self.text = asyncio.run(
            post(self.lanes.chat_state(), request.selector, json.loads(request.data)))
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def __iter__(self):
        return iter(line.encode() + b"\n" for line in self.text.split("\n"))


def test_the_chat_smoke_passes_on_a_real_answer(monkeypatch, scripts):
    smoke = scripts("post_deploy_real_chat_smoke")
    lanes = PcLanes(monkeypatch)
    lanes.online = False
    opener = Opener(lanes)
    status, payload = smoke.streamed_turn(
        smoke.bounded_stream_call(opener, smoke.STREAM, payload=smoke.turn_payload()))
    assert smoke.decide(status, payload) == ("PASS", "none")
    assert opener.paths == ["/api/chat/stream"]
    known = lanes.db.execute("SELECT id FROM conversations").fetchone()["id"]
    assert smoke.conversation_id(payload) == known


@pytest.mark.parametrize(("script", "expected"), [
    ({}, {"done": True, "pc_pending": False, "error_code": "none", "tool_frames": 2}),
    ({"script": HANG, "wait": 0.02}, {"done": True, "pc_pending": True, "error_code": "none", "tool_frames": 1}),
    ({"arrives": False}, {"done": True, "pc_pending": True, "error_code": "none", "tool_frames": 1}),
    ({"script": (None, PAUSE)}, {"done": False, "error_code": "orchestration_pause", "tool_frames": 1}),
], ids=["done", "waiting", "command-open", "paused"])
def test_the_pc_canary_reads_the_real_chat_lane(monkeypatch, scripts, script, expected):
    canary = scripts("pc_connector_canary")
    lanes = PcLanes(monkeypatch, **script)
    payload = canary.turn_payload(RUN, prompt=body()["messages"][0]["content"])
    outcome = canary.read_pc_turn_stream(Opener(lanes), payload, route=canary.STREAM)
    assert {key: outcome[key] for key in expected} == expected
    assert outcome["conversation_id"]
    # 판정은 신호가 아니라 저장된 결과로 한다.
    result = asyncio.run(lanes.look_up())
    verdict = canary.pending_result_verdict({"result": result})[0]
    assert verdict == ("PASS" if script == {} else "WAIT")
    assert OWNER not in str(outcome)
