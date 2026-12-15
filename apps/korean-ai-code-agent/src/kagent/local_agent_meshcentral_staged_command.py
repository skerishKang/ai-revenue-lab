"""A command too large for one console argument is delivered in pieces (#9395).

The wrapped command is one ``--run`` argument of the official client on the Oracle host, and a
Linux argument cannot exceed 131,072 bytes (``MAX_ARG_STRLEN``). That is a physical limit, so a
bigger command is not refused: its UTF-8 bytes go to the PC as Base64 pieces, one console round
trip each, are joined in a temporary file there, checked against their SHA-256, and run in the
caller's own scope. The product adds no size cap of its own.
"""
from __future__ import annotations

import base64
import hashlib
import re
import secrets
import sys
from typing import Any, Callable

from .local_agent_mesh_console_minute import console_exchange

#: Base64 characters per round trip. Far below the 131,072-byte argument ceiling, so the PC script
#: around a piece and the reply envelope always fit (measured: 120 KB of text reaches the console).
#: Measured with the real command wrapper (dispatch marker included): a piece of N characters makes an
#: argument of N + 3,262 bytes, so 120,000 leaves about 7.8 KB of room under the 131,072-byte OS argument.
STAGE_PIECE_CHARS = 120_000  # tier-limit-keep: 4 one piece plus its wrapper must fit one 131,072-byte OS argument
STAGE_OK = "PADIEM_STAGE_OK:"
STAGE_ERROR = "PADIEM_STAGE_ERROR:"
#: What the PC-side result says when nothing could be run; the executor puts it in the body.
NOT_EXECUTED_PREFIX = "PADIEM_COMMAND_NOT_EXECUTED="

_PATH = "[IO.Path]::Combine([IO.Path]::GetTempPath(),'padiem-stage-{token}.b64')"


class StagedDeliveryFailed(Exception):
    """A round trip did not confirm its piece; ``code`` names why, never any content."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def new_token() -> str:
    return secrets.token_hex(8)


def pieces(command: str) -> tuple[list[str], str]:
    raw = command.encode("utf-8")
    encoded = base64.b64encode(raw).decode("ascii")
    size = STAGE_PIECE_CHARS
    return [encoded[i:i + size] for i in range(0, len(encoded), size)], hashlib.sha256(raw).hexdigest()


def append_script(token: str, offset: int, piece: str) -> str:
    """One round: append a piece, only when the file already holds exactly ``offset`` characters."""
    return (
        "$ErrorActionPreference='Stop'; $p=" + _PATH.format(token=token) + "; $have=0; "
        "if(Test-Path -LiteralPath $p){$have=(Get-Item -LiteralPath $p).Length}; "
        "if($have -ne " + str(offset) + "){'" + STAGE_ERROR + "offset'} else { "
        "[IO.File]::AppendAllText($p,'" + piece + "',[Text.Encoding]::ASCII); "
        "'" + STAGE_OK + str(offset + len(piece)) + "' }"
    )


def loader_script(token: str, total_chars: int, sha256: str) -> str:
    """The command that is finally run: join, verify, remove the file, then run the text."""
    return (
        "$ErrorActionPreference='Stop'; $p=" + _PATH.format(token=token) + "; "
        "if(-not (Test-Path -LiteralPath $p) -or (Get-Item -LiteralPath $p).Length -ne "
        + str(total_chars) + "){'" + STAGE_ERROR + "incomplete'} else { "
        "$b=[Convert]::FromBase64String([IO.File]::ReadAllText($p,[Text.Encoding]::ASCII)); "
        "Remove-Item -LiteralPath $p -Force -ErrorAction SilentlyContinue; "
        "$h=([BitConverter]::ToString([Security.Cryptography.SHA256]::Create().ComputeHash($b))"
        ".Replace('-','')).ToLower(); "
        "if($h -ne '" + sha256 + "'){'" + STAGE_ERROR + "digest'} else { "
        ". ([scriptblock]::Create([Text.Encoding]::UTF8.GetString($b))) } }"
    )


def remove_script(token: str) -> str:
    return ("Remove-Item -LiteralPath (" + _PATH.format(token=token)
            + ") -Force -ErrorAction SilentlyContinue; '" + STAGE_OK + "removed'")


def stage_command(run_round: Callable[[str], Any], command: str, *,
                  cancelled: Callable[[], bool] | None = None) -> tuple[str, str]:
    """Send every piece with ``run_round(script) -> outcome``; return the loader and its token.

    A round counts only when the PC printed the matching ``PADIEM_STAGE_OK`` line. Any other answer
    removes what was staged (best effort) and raises ``StagedDeliveryFailed`` with a closed code.
    """
    token = new_token()
    parts, digest = pieces(command)
    offset = 0
    try:
        for part in parts:
            if cancelled is not None and cancelled():
                raise StagedDeliveryFailed("cancelled")
            outcome = run_round(append_script(token, offset, part))
            offset += len(part)
            output = getattr(outcome, "output", b"")
            if getattr(outcome, "termination", None) not in ("exited", "no_exit_code") or \
                    (STAGE_OK + str(offset)).encode("ascii") not in bytes(output or b""):
                raise StagedDeliveryFailed("piece_unconfirmed")
    except StagedDeliveryFailed:
        _quiet(run_round, remove_script(token))
        raise
    except Exception:
        _quiet(run_round, remove_script(token))
        raise StagedDeliveryFailed("round_failed") from None
    return loader_script(token, offset, digest), token


def _quiet(run_round: Callable[[str], Any], script: str) -> None:
    try:
        run_round(script)
    except Exception:
        pass


def refusal_body(exc: BaseException) -> bytes:
    """The body of a ``not_executed`` outcome: the cause when it is one of ours, else empty."""
    code = getattr(exc, "stage_code", None)
    if isinstance(code, str) and code.isascii() and code.replace("_", "").isalnum():
        return (NOT_EXECUTED_PREFIX + code + "\n").encode("ascii")
    return b""


_COMMON = ("node_ref", "timeout_seconds", "cancel_probe", "keep_dispatch_ids", "line_guard")
_REST = ("phase_observer", "dispatch_id", "session_lane", "line_probe", "deliver_as_file",
         "console_chunk_chars", "dispatch_expires_at", "silent_cap_seconds", "reap_idle_on_timeout")


STAGE_JOURNAL_MARKER = "oracle-mesh-stage"
_DISPATCH = re.compile(r"dsp_[0-9a-f]{32}")


def _journal_stage(args, body: str, count: int) -> None:
    """One line before the pieces go out: how many, how big the command is, which dispatch.
    Never the command text, the path or the content (#9400)."""
    try:
        dispatch = args.get("dispatch_id")
        shown = dispatch if isinstance(dispatch, str) and _DISPATCH.fullmatch(dispatch) else "-"
        print(f"{STAGE_JOURNAL_MARKER} pieces={count} command_bytes={len(body.encode('utf-8'))}"
              f" dispatch_id={shown}", file=sys.stderr, flush=True)
    except Exception:
        pass


def run_staged(port, body, args):
    """Deliver an oversize command in pieces, then run it as the caller's own command (#9395).

    ``args`` is the caller's run_command arguments as the port received them. Every piece and the
    loader is a console exchange of its own, wrapped in console_exchange so the minute line counts it.
    """
    from .local_agent_meshcentral_command_port import MeshCentralCommandRefused

    common = {name: args[name] for name in _COMMON}
    _journal_stage(args, body, len(pieces(body)[0]))

    def one_round(script: str):
        with console_exchange("start", common["node_ref"]):
            return port.run_command(**common, command=script, stage_oversize=False)

    try:
        loader, token = stage_command(one_round, body, cancelled=common["cancel_probe"])
    except StagedDeliveryFailed as exc:
        refused = MeshCentralCommandRefused("the command could not be delivered in pieces")
        refused.stage_code = "stage_" + exc.code
        raise refused from None
    browser_job_required = args.get("browser_job_required") is True
    loader_kwargs = {name: args[name] for name in _REST}
    if browser_job_required:
        loader_kwargs["browser_job_required"] = browser_job_required
    with console_exchange("start", common["node_ref"]):
        outcome = port.run_command(**common, command=loader, stage_oversize=False,
                                   **loader_kwargs)
    # The exact browser_job_gate_ps refusal means the loader never removed its upload.
    if (browser_job_required and outcome.termination == "exited" and outcome.exit_code == 1
            and outcome.output == b'{"ok":false,"code":"browser_job_unavailable"}'):
        _quiet(one_round, remove_script(token))
    return outcome
