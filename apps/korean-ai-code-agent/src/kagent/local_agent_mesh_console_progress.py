"""#74 — a talking console command is visible on the console while it runs.

The system console lane captures a whole command with one ``Out-String`` and prints
one Base64 envelope at the end (``_wrap``). Between the pid handshake and that
envelope the console is byte-silent even when the command prints every second, so
the executor's 60 s silence bound ends it with ``pc_console_silent`` before its
buffered output can arrive (measured 2026-12-06: a 60 s command printing every 2 s
lost all output; the same command detached was fine).

The tap below keeps that capture exactly as it was and adds one short
``PADIEM_PROGRESS=<n>`` console line per output record, at most one a second. The
counter changes every line, so the agent's repeated-identical-line limit can never
fire. A command that prints nothing emits no line and is still a silent console,
which is what the silence bound is for. The line sits before the tagged envelope,
and the tagged transcript reader already ignores everything before its own frame.
"""
from __future__ import annotations


def console_progress_tap(enabled: bool) -> tuple[str, str]:
    """``(init, tap)`` for ``_wrap``'s capture pipeline; the plain capture otherwise."""
    if not enabled:
        return "", " | Out-String"
    init = " $__padiemProgress=0; $__padiemProgressAt=[Environment]::TickCount-1000;"
    tap = (
        " | ForEach-Object { $__pp=[Environment]::TickCount;"
        " if(($__pp-$__padiemProgressAt) -ge 1000){"
        " [Console]::WriteLine('PADIEM_PROGRESS='+[string]$__padiemProgress);"
        " [Console]::Out.Flush(); $__padiemProgress++; $__padiemProgressAt=$__pp }; $_ }"
        " | Out-String"
    )
    return init, tap


__all__ = ["console_progress_tap"]
