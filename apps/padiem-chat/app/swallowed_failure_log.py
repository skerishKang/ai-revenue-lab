"""One log line for an exception a caller swallows on purpose (#10034).

A swallowing site keeps its answer: a refusal stays a refusal and a fallback stays a
fallback. What changes is that a failure the site did not expect leaves its kind and
its place, the same two facts #10032 records for the alias proof. A code fault (a call
whose arguments no longer match, a renamed method) or a store outage then stops looking
exactly like "nothing there". The message is never logged: it can carry an account, a
device, a key or a provider's own text.
"""
from __future__ import annotations

import json
import logging
import os.path


def failure_at(exc: BaseException) -> str:
    """Where an exception was raised: source file, line and function, never its text."""
    tb = exc.__traceback__
    if tb is None:
        return "unknown"
    while tb.tb_next is not None:
        tb = tb.tb_next
    code = tb.tb_frame.f_code
    return "%s:%s:%s" % (os.path.basename(code.co_filename), tb.tb_lineno, code.co_name)


def log_swallowed_failure_named(
    logger_name: str, *, event: str, stage: str, exc: BaseException,
    expected: tuple[type[BaseException], ...] = (),
) -> None:
    """Same one line for modules that resolve their logger by name."""
    log_swallowed_failure(
        logging.getLogger(logger_name), event=event, stage=stage, exc=exc, expected=expected)


def log_swallowed_failure(
    logger: logging.Logger, *, event: str, stage: str, exc: BaseException,
    expected: tuple[type[BaseException], ...] = (),
    count: int | None = None,
) -> None:
    """Log the kind and place of ``exc`` unless it is one of the ``expected`` kinds.

    ``expected`` names the failures that belong to the site's normal operation (a stored
    row of the wrong shape, a document that cannot be read). Those stay silent. A site
    with no such failure passes nothing, and every kind is logged.

    ``count`` is how many of the same thing this one line stands for, when a site
    deferred more than one (#10034, scheduled automation). It is added only when
    given: an identifier of the thing is never passed, and the record without a
    count keeps its exact four fields.
    """
    if isinstance(exc, expected):
        return
    entry = {
        "event": event, "stage": stage,
        "exception": type(exc).__name__, "at": failure_at(exc),
    }
    if isinstance(count, int) and not isinstance(count, bool):
        entry["count"] = count
    logger.warning(json.dumps(entry, separators=(",", ":")))
