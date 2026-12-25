"""Why the helper ended, one line a time, in the signed-in user's own folder.

A helper that is not there any more cannot be asked. One line says when it ended, one fixed word for why, and
the exit code: never a command, an output, an account, a path or a secret. Only the newest lines are kept. A
helper that was killed, or whose PC was turned off, writes nothing.
"""
from __future__ import annotations

import os
import re
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

from .swallowed_failure_log import log_and_return

NOTE_NAME = "helper-exits.log"
_KEPT_LINES = 50
_WORD = re.compile(r"[a-z0-9_]+")


def keep_exit_note(reason: str, code: object, *, folder: Path | None = None) -> bool:
    """Add one line; a note that cannot be written never changes how the helper ends."""
    try:
        if folder is None:
            local = os.environ.get("LOCALAPPDATA", "")
            if not local:
                return False
            folder = Path(local) / "Padiem"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / NOTE_NAME
        lines: deque[str] = deque(maxlen=_KEPT_LINES)
        if path.exists():
            with path.open(encoding="ascii", errors="replace") as earlier:
                lines.extend(line.rstrip("\n") for line in earlier)
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        word = reason if _WORD.fullmatch(str(reason)) else "unknown"
        lines.append(f"{stamp} reason={word} code={code if type(code) is int else 'unknown'}")
        pending = path.with_name(NOTE_NAME + ".new")
        pending.write_text("\n".join(lines) + "\n", encoding="ascii", errors="replace")
        os.replace(pending, path)
        return True
    except OSError as exc:
        return log_and_return(exc, "helper_exit_note", "write", False)


__all__ = ["NOTE_NAME", "keep_exit_note"]
