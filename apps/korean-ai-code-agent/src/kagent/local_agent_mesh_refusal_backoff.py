"""#9705 - how long the executor waits after a refused exchange, so a restart is not a storm.

Evidence (issue #9705, 64 chat restarts in a week): within sixty seconds after a restart
finished, the executor journal carried 3,442 of the week's 5,176 channel refusals. The
cause is the cadence, not the refusal: every refused round slept the same fixed
`ORACLE_MESH_POLL_SECONDS` (5 s) and up to sixteen workers keep that same rhythm, so a
server that needs twenty or thirty seconds to start was asked about seventy times.

The wait now doubles with each consecutive refusal, starting from the operator's own
interval, up to a ceiling, and starts over the moment a round gets an answer from the
lane. Two properties are deliberate:

* The first wait after a refusal is exactly what it always was (`base`). A single blip
  costs nothing it did not cost before.
* The ceiling never lowers the operator's interval: a deployment that already waits longer
  than the ceiling keeps its own number, and one that sets the ceiling at or below its
  interval gets the old constant cadence back (the rollback knob, see `ceiling_from_env`).

The class holds no clock and does not sleep: the loops decide how they wait (`time.sleep`
in the serial loop, `Event.wait` in a worker), which keeps the schedule testable against a
virtual clock.
"""
from __future__ import annotations

import os
from typing import Any, Mapping, Optional

#: The wait grows by this factor with each consecutive refusal.
REFUSAL_BACKOFF_FACTOR = 2  # tier-limit-keep: 3 받는 쪽 보호: 재시작 중인 서버에 재연결이 몰리지 않게 하는 증가 배수
#: Longest wait between two asks of a lane that keeps refusing. Fifteen seconds is the
#: figure the recovery after a restart is measured against (a lane that comes back is
#: asked again within this long), and it stays inside the 180 s the product calls a
#: presence beat fresh.
REFUSAL_BACKOFF_MAX_SECONDS = 15  # tier-limit-keep: 3 받는 쪽 보호: 거절 뒤 재연결 간격의 상한, 환경 변수로 바꾸거나 끈다
#: Operator override: seconds. At or below `ORACLE_MESH_POLL_SECONDS` it reproduces the
#: constant pre-#9705 cadence.
REFUSAL_BACKOFF_MAX_ENV = "ORACLE_MESH_REFUSAL_BACKOFF_MAX_SECONDS"
#: Same upper bound the interval itself is clamped to.
_ENV_CLAMP_SECONDS = 300  # tier-limit-keep: 1 보안: 운영자 입력값의 상한, ORACLE_MESH_POLL_SECONDS와 같은 값


def ceiling_from_env(environ: Optional[Mapping[str, Any]]) -> float:
    """The ceiling the operator named, or the default; a bad value is the default."""

    raw = (os.environ if environ is None else environ).get(REFUSAL_BACKOFF_MAX_ENV)
    if raw is None:
        return REFUSAL_BACKOFF_MAX_SECONDS
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        return REFUSAL_BACKOFF_MAX_SECONDS
    if value <= 0:
        return REFUSAL_BACKOFF_MAX_SECONDS
    return min(value, _ENV_CLAMP_SECONDS)


class RefusalBackoff:
    """Consecutive-refusal counter that turns into a growing, bounded wait."""

    def __init__(self, base: float, ceiling: float = REFUSAL_BACKOFF_MAX_SECONDS) -> None:
        self._base = base
        # The operator's own interval is never shortened by the ceiling.
        self._ceiling = max(ceiling, base)
        self._refusals = 0

    @property
    def refusals(self) -> int:
        """How many refusals in a row, as of the last `next_wait`/`reset`."""

        return self._refusals

    def next_wait(self) -> float:
        """Count one more refusal and say how long to wait before asking again."""

        wait = min(self._base * REFUSAL_BACKOFF_FACTOR ** self._refusals, self._ceiling)
        self._refusals += 1
        return wait

    def reset(self) -> None:
        """The lane answered: the next refusal starts from the base again."""

        self._refusals = 0


__all__ = [
    "REFUSAL_BACKOFF_FACTOR",
    "REFUSAL_BACKOFF_MAX_ENV",
    "REFUSAL_BACKOFF_MAX_SECONDS",
    "RefusalBackoff",
    "ceiling_from_env",
]
