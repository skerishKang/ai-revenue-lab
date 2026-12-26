"""How a PC command ended, in one place for whoever reads its result.

``exited`` carries the exit code the PC reported. ``no_exit_code`` is the ordinary ending of a command made
of PowerShell's own cmdlets: PowerShell reports a code for native programs only, so the whole output came back
and the code stays unseen. A PC helper ends a job that failed without a code with the same word. So an unseen
code says neither success nor failure: who needs success has to find it in the output itself.
"""
from __future__ import annotations

from typing import Any

#: Every ending a stored result can carry. A record may name these; anything else is not written out.
TERMINATIONS = frozenset({
    "exited", "no_exit_code", "output_too_large", "not_executed", "timed_out", "cancelled", "no_reply", "bad_reply",
})
#: The endings that bring output to read.
WITH_OUTPUT = ("exited", "no_exit_code", "output_too_large")


def brought_output(termination: Any, exit_code: Any) -> bool:
    """Whether there is a result to read at all, good or bad. Only a real exit has to name its code."""
    return (termination in WITH_OUTPUT
            and (type(exit_code) is int or exit_code is None and termination != "exited"))


def ended_cleanly(termination: Any, exit_code: Any) -> bool:
    """The PC reported success."""
    return termination == "exited" and type(exit_code) is int and exit_code == 0


def ended_unseen(termination: Any, exit_code: Any) -> bool:
    """The command came to its end and no code was reported."""
    return termination == "no_exit_code" and exit_code is None


__all__ = ["TERMINATIONS", "WITH_OUTPUT", "brought_output", "ended_cleanly", "ended_unseen"]
