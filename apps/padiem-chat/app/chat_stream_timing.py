"""Chat 스트리밍 한 요청의 첫 바이트 구간 시간(#4379 후속 TTFB).

로그에는 단계 이름과 밀리초만 남긴다. 요청 본문·사용자 식별자·대화 내용은
넣지 않는다(orchestration_timing과 같은 규칙). 한 요청은 한 줄만 남기고,
응답이 끝나기 전에 이미 한 줄을 남겼으면 다시 남기지 않는다.
"""
from __future__ import annotations

import logging
from time import perf_counter
from typing import Any

from .identity_call_map import selecting_tools
from .journal_host import ensure_journal_visible

LOG = logging.getLogger("padiem_chat.chat_stream_timing")
LOG.setLevel(logging.INFO)


def ensure_host_visible() -> None:
    """Make the stage line reach the journal on a host that configured no logging.

    Uvicorn configures only its own loggers, so on the COM2 host the root logger
    has no handler and the fallback handler drops INFO records. The fix is the
    shared ``journal_host`` one, so every stage logger binds identically.
    """
    ensure_journal_visible(LOG)


# (필드 이름, 시작 표식, 끝 표식). 표식 사이의 실제 시간만 구간 값이 된다.
STAGES = (
    ("validate", "entry", "validated"),
    ("history", "validated", "history"),
    ("project", "history", "project"),
    ("preflight", "project", "preflight"),
    ("usage", "preflight", "usage"),
    ("calendar", "usage", "calendar"),
    ("grounding", "calendar", "grounding"),
    ("lane", "grounding", "lane"),
    ("dispatch", "lane", "dispatch"),
)


#: 오류로 끝난 갈래마다 하나씩. 기록에는 이 말만 남고, 질문과 답, 도구에 넘긴 값, 이름, 경로는 남지 않는다.
ENDINGS = frozenset({
    # 첫 글이 오기 전
    "model_refused", "model_call_broke", "empty_answer",
    # 글이 오는 동안
    "no_end_mark", "model_stopped", "unexpected",
    # 답이 온 뒤
    "conversation_gone",
    # 도구
    "tool_not_offered", "pc_work_failed", "pc_answer_cut",
    "connector_not_allowed", "calendar_not_allowed", "connector_off", "connector_refused", "connector_broke",
    "connector_pause_failed", "connector_answer_refused", "connector_answer_broke", "connector_answer_empty",
    "connector_answer_no_end_mark",
})


def ended_in_error(timing: Any, ending: str) -> None:
    """이 차례가 오류로 끝났다고 적고, 어느 갈래였는지 함께 남긴다."""
    timing.set_outcome("error")
    if callable(note := getattr(timing, "note_ending", None)):
        note(ending)


class ChatStreamTiming:
    """요청 하나의 첫 바이트 구간 시계. 남길 수 있는 것은 시간과 정해진 말뿐이다."""

    __slots__ = ("_marks", "_started", "_emitted", "_outcome", "_endings")

    def __init__(self) -> None:
        self._started = perf_counter()
        self._marks: dict[str, float] = {"entry": self._started}
        self._emitted = False
        self._outcome = "completed"
        self._endings: dict[str, str] = {}

    def mark(self, name: str) -> None:
        self._marks[name] = perf_counter()
        if name == "usage":
            selecting_tools()

    def set_outcome(self, value: str) -> None:
        """Closed server-owned label: how the first byte came out."""
        if value in {"completed", "error", "tool_lane", "cancelled"}:
            self._outcome = value

    def note_ending(self, ending: str, *, field: str = "ended_by") -> None:
        """``ended_by``는 오류로 끝난 갈래, ``extra_round``는 답을 다 준 뒤 덧붙이려다 멈춘 갈래다."""
        if ending in ENDINGS and field in ("ended_by", "extra_round"):
            self._endings[field] = ending

    def endings(self) -> dict[str, str]:
        """기록에 실을 것. 오류로 끝나지 않은 차례에는 ``ended_by``가 없다."""
        return {name: value for name, value in self._endings.items()
                if name != "ended_by" or self._outcome == "error"}

    def elapsed_ms(self) -> float:
        """이 요청에 지금까지 쓴 시간. PC 결과를 기다릴 남은 시간을 잰다."""
        return max(0.0, (perf_counter() - self._started) * 1000.0)

    def ended_code(self) -> str | None:
        """턴 요약에 적을 끝난 모양. 답을 다 보냈으면 None이다."""
        return {"error": "stream_error", "cancelled": "stream_cancelled"}.get(self._outcome)

    def line(self) -> str:
        fields = []
        for stage, begin, end in STAGES:
            first, second = self._marks.get(begin), self._marks.get(end)
            value = -1.0 if first is None or second is None else max(0.0, (second - first) * 1000.0)
            fields.append(f"{stage}_ms={value:.1f}")
        # 모델 첫 토큰까지(dispatch 시작 → 첫 delta). 스트림이 없으면 -1.
        begin, first = self._marks.get("dispatch"), self._marks.get("first_token")
        first_ms = -1.0 if begin is None or first is None else max(0.0, (first - begin) * 1000.0)
        fields.append(f"first_token_ms={first_ms:.1f}")
        # 헤더+첫 프레임이 나간 시점(dispatch 시작 기준). -1이면 아직 못 나간 것이다.
        flush_ms = -1.0 if begin is None else max(0.0, (self._marks.get("flushed", begin) - begin) * 1000.0)
        fields.append(f"first_frame_flush_ms={flush_ms:.1f}")
        total = max(0.0, (perf_counter() - self._started) * 1000.0)
        return (
            "chat_stream_ttfb "
            + " ".join(fields)
            + f" total_ms={total:.1f} outcome={self._outcome}"
            + "".join(f" {name}={value}" for name, value in self.endings().items())
        )

    def emit(self) -> None:
        if self._emitted:
            return
        self._emitted = True
        LOG.info(self.line())
