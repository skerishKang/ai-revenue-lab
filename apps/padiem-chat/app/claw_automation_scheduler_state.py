"""#10253 — one server answer to "예약 실행이 켜져 있는지".

The switch is the reviewed ``PADIEM_CHAT_AUTOMATION_SCHEDULER_ENABLED`` gate the
Worker ``scheduled()`` lane and the CPython ``local_cron`` entry already read.
That gate used to be parsed in two places (worker.py, local_cron.py) and the
HTTP surfaces never asked it at all: the rules list answered with rules only,
so a screen or a chat turn could not know that a saved rule would not run at
its own time.

This module owns the ONE answer:

* ``automation_scheduler_enabled`` reads the flag from an injected Worker env
  (``app.state.claw_automation_execution_target_authority``) when the process is
  the Worker, and from the process environment on the CPython host — the two
  hosts the runtime actually has, with no third source.
* ``scheduled_execution_state`` is the additive field the rules list carries so
  the browser never guesses.
* ``automation_schedule_note`` is the truth a Chat turn carries only when the
  user is asking for recurring/automatic work and the switch is off.

Nothing here starts, schedules or runs anything: it reports the existing gate.
"""

from __future__ import annotations

import os
import re
from typing import Any, Mapping

AUTOMATION_SCHEDULER_ENABLED_ENV = "PADIEM_CHAT_AUTOMATION_SCHEDULER_ENABLED"

#: The exact truth the browser shows when the switch is off (ko/en copy lives in
#: static/locale-claw.js under ``claw-automation-schedule-off``).
SCHEDULED_EXECUTION_OFF = "off"
SCHEDULED_EXECUTION_ON = "on"

_ON_VALUES = frozenset({"1", "true", "yes", "on"})

#: Server-authored answer for a Chat turn that asks for recurring work (#7165
#: shape: the model states the miss instead of inventing a capability).
AUTOMATION_SCHEDULE_OFF_NOTE = (
    "[예약 자동화] 지금 이 서버에서는 예약 실행이 아직 켜져 있지 않습니다. 규칙은 자동화 "
    "화면에서 저장할 수 있지만 정해진 시각에 자동으로 실행되지는 않습니다. 매일·정기 실행을 "
    "해 줄 수 있다고 답하지 말고, 예약 실행은 아직 준비 중이며 규칙만 저장된다는 사실을 "
    "분명히 말하세요."
)

#: A closed, testable trigger: a recurring SCHEDULE marker AND a request
#: marker. A bare "매일" in an unrelated sentence ("매일 쓰는 가방 추천해 줘")
#: never earns the note, so the schedule word must be followed by a time or a
#: weekday ("매일 아침", "매주 월요일", "매 30분마다").
_TIME_OR_DAY = (
    r"(?:새벽|아침|오전|점심|오후|저녁|밤"
    r"|월요일|화요일|수요일|목요일|금요일|토요일|일요일|\d{1,2}\s*시|\d{1,2}\s*분)"
)
_RECURRING_ASK = re.compile(
    r"(?:(?:매일|매주|매달|매시간)\s*" + _TIME_OR_DAY
    + r"|(?:매\s*\d+\s*(?:분|시간))\s*마다|(?:아침|점심|저녁)마다"
    r"|정기적으로|주기적으로"
    r"|every\s+(?:day|morning|week|hour|month)|daily|weekly|hourly)",
    re.IGNORECASE,
)
_REQUEST_ASK = re.compile(
    r"(해\s*줘|해\s*주세요|해줘|해주세요|알려\s*줘|알려\s*주세요|보내\s*줘|보내\s*주세요"
    r"|정리해|요약해|실행해|만들어\s*줘|등록해|켜\s*줘"
    r"|remind|send|summari[sz]e|run\s+it)",
    re.IGNORECASE,
)


def _flag_value(source: Any) -> Any:
    """The injected host env first, the process env second — never a third place.

    The Worker's ``self.env`` carries the wrangler vars, so a value there is the
    deployment's own answer. The CPython host has no such object (and an env
    object that does not name the flag is not an answer), so the process
    environment answers there.
    """

    if source is not None:
        if isinstance(source, Mapping):
            value = source.get(AUTOMATION_SCHEDULER_ENABLED_ENV)
        else:
            value = getattr(source, AUTOMATION_SCHEDULER_ENABLED_ENV, None)
        if value is not None:
            return value
    return os.environ.get(AUTOMATION_SCHEDULER_ENABLED_ENV)


def flag_enabled(value: Any) -> bool:
    """The one parser for the gate's value: on strings and on a real bool."""

    if isinstance(value, str):
        return value.strip().lower() in _ON_VALUES
    return value is True


def automation_scheduler_enabled(source: Any = None) -> bool:
    """True only when the reviewed switch is on. Off is the default."""

    return flag_enabled(_flag_value(source))


def scheduled_execution_state(source: Any = None) -> dict[str, Any]:
    """The additive field the rules list response carries (#10253)."""

    enabled = automation_scheduler_enabled(source)
    return {
        "enabled": enabled,
        "state": SCHEDULED_EXECUTION_ON if enabled else SCHEDULED_EXECUTION_OFF,
    }


def automation_schedule_ask(user_text: Any) -> bool:
    """Whether this chat turn is asking for recurring / automatic work."""

    if not isinstance(user_text, str) or not user_text.strip():
        return False
    return bool(
        _RECURRING_ASK.search(user_text) and _REQUEST_ASK.search(user_text)
    )


def automation_schedule_note(user_text: Any, *, source: Any = None) -> str:
    """The off-truth a scheduling chat turn carries; empty when on or unrelated."""

    if automation_scheduler_enabled(source):
        return ""
    if not automation_schedule_ask(user_text):
        return ""
    return AUTOMATION_SCHEDULE_OFF_NOTE


__all__ = [
    "AUTOMATION_SCHEDULER_ENABLED_ENV",
    "AUTOMATION_SCHEDULE_OFF_NOTE",
    "SCHEDULED_EXECUTION_OFF",
    "SCHEDULED_EXECUTION_ON",
    "automation_schedule_ask",
    "automation_schedule_note",
    "automation_scheduler_enabled",
    "flag_enabled",
    "scheduled_execution_state",
]
