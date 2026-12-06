"""#7978 — keep this user's share candidates fresh for the existing helper report.

The user-session helper already wakes every 30 seconds to check whether an
update notice is due (:mod:`claw_connect.user_helper_update_notice`). This
module rides that same tick: it reads this session's mapped shares with the
existing read-only collector (:func:`claw_connect.user_helper_provisioning.collect_share_candidates`)
and writes the reduced share units to ``%LOCALAPPDATA%\\Padiem\\share-candidates.json``
only when the list changed.

Why not ``helper-status.json``? The installer's ``%ProgramData%\\Padiem`` folder
is deliberately read-only for the signed-in user (the status file grants read
only), so the helper cannot rewrite the reported status record. The PC agent's
existing helper-report command reads this small user-owned file instead and
carries only its ``share_candidates`` field. Nothing here grants a share.

The file has the same closed shape the wire already validates: one share unit per
entry (``Z:=\\\\server\\share``), never a credential, a folder listing, a local path
or a user name. A session with nothing mapped writes an empty list, which is what
a signed-out session looks like; the server never deletes an approved share from
an absent or shorter report.
"""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Callable, Sequence

from .user_helper_provisioning import collect_share_candidates

SHARE_FILE_NAME = "share-candidates.json"


def share_candidates_path() -> Path:
    """The user-owned file the helper report command reads, never a system path."""
    local = os.environ.get("LOCALAPPDATA")
    root = Path(local) if local else Path.home() / "AppData" / "Local"
    return root / "Padiem" / SHARE_FILE_NAME


def _canonical(values: Sequence[str]) -> list[str]:
    """The list in one stable spelling: string entries, deduplicated, sorted.

    Reading the same mappings twice must compare equal; ``Get-PSDrive`` does not
    promise an order. The share unit itself is never rewritten here - the wire
    validator owns that shape.
    """
    seen: set[str] = set()
    kept: list[str] = []
    for value in values:
        if not isinstance(value, str):
            continue
        key = value.casefold()
        if key in seen:
            continue
        seen.add(key)
        kept.append(value)
    return sorted(kept, key=str.casefold)


def write_share_candidates(path: Path, values: Sequence[str]) -> bool:
    """Write the list only when it changed; True when the file was replaced.

    The file is UTF-8 without a byte order mark and is replaced atomically in the
    same folder, so the report command sees either the old list or the new one.
    An unreadable or malformed existing file is simply replaced.
    """
    desired = _canonical(values)
    try:
        existing = json.loads(path.read_text(encoding="utf-8-sig"))
        previous = existing.get("share_candidates") if isinstance(existing, dict) else None
        if isinstance(previous, list) and _canonical(previous) == desired:
            return False
    except (OSError, ValueError, TypeError):
        pass
    payload = json.dumps(
        {"share_candidates": desired}, ensure_ascii=False, separators=(",", ":"),
    ) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = path.with_name(path.name + ".new")
    with open(pending, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(payload)
    os.replace(pending, path)
    return True


def share_candidate_refresh(
    *,
    read: Callable[[], Sequence[str]] | None = None,
    path: Path | None = None,
    background: bool = False,
) -> Callable[[], bool]:
    """A callable for the update notice's existing 30-second tick.

    ``background`` starts the read on a daemon thread, so a slow or hung
    PowerShell read never blocks the helper's pipe. Only one read runs at a
    time; the next tick after it finishes starts another. Every failure is the
    same answer: no new candidate this time, and the helper keeps serving.
    """
    running = threading.Lock()
    busy = [False]

    def once() -> bool:
        try:
            values = (read or collect_share_candidates)()
            target = path if path is not None else share_candidates_path()
            return write_share_candidates(target, values)
        except Exception:
            return False

    def refresh() -> bool:
        if not background:
            return once()
        with running:
            if busy[0]:
                return False
            busy[0] = True

        def worker() -> None:
            try:
                once()
            finally:
                with running:
                    busy[0] = False

        threading.Thread(
            target=worker, daemon=True, name="padiem-share-candidates",
        ).start()
        return True

    return refresh


__all__ = [
    "SHARE_FILE_NAME", "share_candidate_refresh", "share_candidates_path",
    "write_share_candidates",
]
