"""#7108 PR-1 — PyInstaller entry point for the Pythonless user helper.

The helper implementation lives in :mod:`claw_connect.user_helper_service` and
is shared with the source-installed Connector. This file only adapts packaging:
it keeps the helper's standard streams usable in a windowed EXE and hides the
console of the child shells the helper starts.

A windowed parent does not hide a console child. ``powershell.exe`` and
``cmd.exe`` are console applications, so Windows would give each one its own
console window in the user's session. ``CREATE_NO_WINDOW`` is applied to every
child the helper starts through this seam, without changing the helper source
or its pipe/frame/nonce contract.
"""
from __future__ import annotations

import json
import locale
import os
import subprocess
import sys
import uuid

_CREATE_NO_WINDOW = 0x08000000


class _WindowlessPopen(subprocess.Popen):
    """Keep Popen subclassable, including by asyncio's Windows implementation."""

    def __init__(self, *args, **kwargs):
        if os.name == "nt":
            flags = int(kwargs.get("creationflags", 0) or 0)
            kwargs["creationflags"] = flags | getattr(
                subprocess, "CREATE_NO_WINDOW", _CREATE_NO_WINDOW
            )
        super().__init__(*args, **kwargs)


def _install_child_console_guard() -> None:
    """Route every child started by the helper through the windowless seam."""
    if os.name == "nt":
        subprocess.Popen = _WindowlessPopen


def _ensure_standard_streams() -> None:
    """Make the helper's own stdout/stderr writes safe in a windowed EXE.

    PyInstaller windowed builds may leave ``sys.stdout``/``sys.stderr`` as
    ``None`` when there is no console. The helper's ``main`` prints one final
    counter line and a refusal reason, so those writes must not turn a served
    request into a crash.
    """
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")


#: Same stdin bound the browser child itself reads (#105).
_BROWSER_REQUEST_MAX_CHARS = 1_000_000  # tier-limit-keep: 3 receiver stdin bound, mirrors kagent.pc_browser_child.main


def _write_browser_answer(answer: dict) -> None:
    payload = (json.dumps(answer, ensure_ascii=True) + "\n").encode("ascii")
    view = memoryview(payload)
    while view:
        written = os.write(1, view)
        view = view[written:]


def _browser_request_text() -> str:
    """The one request document, read the way the child reads stdin (#105).

    The frozen helper is windowed, so ``sys.stdout`` may be replaced by the
    devnull guard, but descriptor 0 still carries the caller's pipe. Bytes
    are decoded with the locale encoding a text-mode stdin would use, which
    is how the server's console script reaches a native child today.
    """
    stream = getattr(sys.stdin, "buffer", None)
    if stream is not None:
        raw = stream.read(_BROWSER_REQUEST_MAX_CHARS)
        encoding = locale.getpreferredencoding(False) or "utf-8"
        return raw.decode(encoding, "replace")
    chunks = []
    remaining = _BROWSER_REQUEST_MAX_CHARS
    while remaining > 0:
        chunk = os.read(0, remaining)
        if not chunk:
            break
        chunks.append(chunk)
        remaining -= len(chunk)
    encoding = locale.getpreferredencoding(False) or "utf-8"
    return b"".join(chunks).decode(encoding, "replace")


def _browser_child_main() -> int:
    """One browser step in this process; the pipe service never starts (#105).

    The paired helper bundle is the component install/update already
    delivers to every paired PC. Carrying the browser child here means a
    step runs from the verified bundle instead of depending on an ambient
    ``kagent`` import in the console account's Python.
    """
    request_id = uuid.uuid4().hex
    try:
        from kagent.pc_browser_child import run
    except Exception as exc:
        _write_browser_answer({
            "ok": "false", "code": "browser_child_missing", "request_id": request_id,
            "exception_type": type(exc).__name__,
        })
        return 1
    try:
        text = _browser_request_text()
        request = json.loads(text) if text.strip() else {}
    except ValueError:
        request = None
    try:
        answer = run(request)
    except Exception:
        answer = {"ok": "false", "code": "browser_internal_error"}
    answer["request_id"] = request_id
    _write_browser_answer(answer)
    return 0 if answer.get("ok") == "true" else 1


def main() -> int:
    _install_child_console_guard()
    if sys.argv[1:] == ["--pc-browser-child"]:
        return _browser_child_main()
    _ensure_standard_streams()
    from claw_connect.helper_exit_note import keep_exit_note
    from claw_connect.user_helper_service import main as helper_main

    return helper_main(note=keep_exit_note)


if __name__ == "__main__":
    raise SystemExit(main())
