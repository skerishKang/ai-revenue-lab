"""#9781: 부분 답 저장 대기에 상한을 둔다.

DB가 멈추면 TurnSaveGuard._save_shielded()가 취소를 삼키며 무한히 기다려
서비스 종료가 늦어졌다. 대기는 SAVE_WAIT_CAP_SECONDS에서 끝나고, 상한을
넘기면 저장 작업은 취소하지 않은 채 경고 한 줄만 남기고 돌아간다.
"""
from __future__ import annotations

import asyncio
import logging
import time

import pytest

from app import chat_failed_turn
from app.chat_failed_turn import TurnSaveGuard

PARTIAL = "상한 시험의 부분 답 원문"
USER_TEXT = "상한 시험 질문"


class _SlowStore:
    """append_exchange가 정해진 시간만큼 자는 저장소 대역."""

    def __init__(self, delay: float) -> None:
        self.delay = delay
        self.completed = False
        self.task: asyncio.Task | None = None
        self.saved_text: str | None = None

    async def append_exchange(self, uid, conversation_id, user_text, answer, **kwargs):
        self.task = asyncio.current_task()
        await asyncio.sleep(self.delay)
        self.completed = True
        self.saved_text = answer
        return "conv-saved"

    async def get_conversation(self, uid, conversation_id, **kwargs):
        return None


def _guard(store, partial: str = PARTIAL) -> TurnSaveGuard:
    guard = TurnSaveGuard(store, "user-1", None, USER_TEXT)
    guard._interrupted = True
    guard._partial = partial
    return guard


def test_normal_save_is_waited_to_completion():
    store = _SlowStore(0.05)
    guard = _guard(store)

    async def scenario():
        await guard.interrupt(asyncio.CancelledError(), partial=PARTIAL)

    asyncio.run(scenario())
    assert store.completed is True
    assert store.saved_text == PARTIAL


def test_repeated_cancel_still_completes_save():
    store = _SlowStore(0.3)
    guard = _guard(store)

    async def scenario():
        task = asyncio.ensure_future(guard.interrupt(asyncio.CancelledError(), partial=PARTIAL))
        for _ in range(3):
            await asyncio.sleep(0.05)
            task.cancel()
        await task

    asyncio.run(scenario())
    assert store.completed is True
    assert store.saved_text == PARTIAL


def test_save_wait_returns_at_cap_and_keeps_save_running(monkeypatch, caplog):
    monkeypatch.setattr(chat_failed_turn, "SAVE_WAIT_CAP_SECONDS", 0.2, raising=False)
    store = _SlowStore(5.0)
    guard = _guard(store)

    async def scenario():
        task = asyncio.ensure_future(guard.interrupt(asyncio.CancelledError(), partial=PARTIAL))
        await asyncio.sleep(0.05)
        task.cancel()
        started = time.monotonic()
        with caplog.at_level(logging.WARNING, logger="app.chat_failed_turn"):
            await task
        elapsed = time.monotonic() - started
        # 루프가 닫히면 남은 저장 작업이 취소되므로 상태는 여기서 본다.
        snapshot = (elapsed, store.completed, bool(store.task and store.task.done()))
        if store.task is not None and not store.task.done():
            store.task.cancel()
            try:
                await store.task
            except asyncio.CancelledError:
                pass
        return snapshot

    elapsed, completed, inner_done = asyncio.run(scenario())
    # 저장 자체(5초)를 기다리지 않고 상한 안에서 돌아온다.
    assert elapsed < 2.0, elapsed
    # 저장 작업은 취소되지 않고 아직 살아 있었다.
    assert completed is False
    assert inner_done is False
    warnings = [r for r in caplog.records if r.name == "app.chat_failed_turn"
                and r.levelno == logging.WARNING]
    assert len(warnings) == 1
    # 경고 줄에 사용자 값이나 본문 원문이 들어가지 않는다.
    assert PARTIAL not in warnings[0].getMessage()
    assert USER_TEXT not in warnings[0].getMessage()
