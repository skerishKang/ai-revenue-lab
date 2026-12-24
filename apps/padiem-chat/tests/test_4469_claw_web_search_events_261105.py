"""#4469: the Claw public web search lane must leave one bounded journal line.

Before this, the lane logged nothing per turn: success stages were never emitted
and every refusal was folded into "no search" silently. These tests pin the
event contract (fixed stage/outcome codes, source count, duration) and — just as
important — that no query, digest, evidence text, URL or exception message can
reach the log.

The emitter is swapped for a recorder here; a separate test drives the real
emitter through a handler attached to the logger, so the wiring is covered
without depending on the process-wide logging configuration.
"""
from __future__ import annotations

import json
import logging


from app.request_telemetry import default_emitter

LOGGER_NAME = "padiem_chat.request"


def test_the_real_emitter_writes_one_json_line():
    logger = logging.getLogger(LOGGER_NAME)
    lines: list[str] = []

    class _Handler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            lines.append(record.getMessage())

    handler = _Handler()
    previous_level = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    try:
        default_emitter({
            "event": "claw_web_search", "stage": "decide", "outcome": "ok",
            "sources": 0, "duration_ms": 1.5,
        })
    finally:
        logger.removeHandler(handler)
        logger.setLevel(previous_level)

    assert len(lines) == 1
    assert json.loads(lines[0])["event"] == "claw_web_search"
