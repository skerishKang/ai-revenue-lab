"""#9124 A2: the two command texts the queue sends to a PC for a direct handoff.

Kept apart from the rest of the handoff on purpose: this file imports nothing from the Chat app,
so the helper's own tests can run the exact production text against the real windowless EXE.

The helper EXE has no window, so it never answers on a console. Each command starts it, waits for
it to end, hands the result file it wrote (named after the dispatch) to the console, deletes the
file and reports the helper's exit code as $LASTEXITCODE, which the executor reads after the command.
"""

from __future__ import annotations

import re

#: The helper's own folder; the result file lives next to the key file.
HELPER_DIR = r"C:\ProgramData\Padiem"
RESULT_NAME_PREFIX = "helper-direct-result-"
#: What the command prints when the helper left no result file (it crashed, or could not write one):
#: an empty output would make the executor's own wrapper drop the whole answer, leaving only an exit code.
NO_RESULT_LINE = "PADIEM-DIRECT-REFUSED=no_result"
_DISPATCH_ID = re.compile(r"dsp_[0-9a-f]{32}")
_ENVELOPE = re.compile(r"[A-Za-z0-9+/=]+")


def result_name(dispatch_id: str) -> str:
    """The result file of one round, named after the queue dispatch that carries the round."""
    if not isinstance(dispatch_id, str) or _DISPATCH_ID.fullmatch(dispatch_id) is None:
        raise ValueError("a handoff command is named after a queue dispatch id")
    return RESULT_NAME_PREFIX + dispatch_id[4:] + ".txt"


def command_head(dispatch_id: str) -> str:
    """The first words of every handoff command; the Chat result door recognises it by them."""
    return f"$d='{HELPER_DIR}';$n='{result_name(dispatch_id)}';"


def _command(dispatch_id: str, helper_arguments: str) -> str:
    """Start the windowless helper, wait for it, hand its result file to the console, delete it.

    One line, no call operator and no "exit": an exit would end the console session before the
    executor could read the exit code. A missing result file is answered with a refusal line.
    """
    return (command_head(dispatch_id) + "$r=Join-Path $d $n;"
            "$p=Start-Process -FilePath (Join-Path $d 'padiem-user-helper.exe') "
            f"-ArgumentList {helper_arguments},'--result-name',$n -Wait -PassThru -WindowStyle Hidden;"
            "if(Test-Path -LiteralPath $r){Get-Content -LiteralPath $r;Remove-Item -LiteralPath $r -Force}"
            f"else{{'{NO_RESULT_LINE}'}};"
            "$global:LASTEXITCODE=$p.ExitCode")


def step_one_command(dispatch_id: str, ttl_seconds: int) -> str:
    """Round one: the PC makes its own one-use pair; no secret travels to it."""
    if type(ttl_seconds) is not int or not 0 < ttl_seconds <= 86400:  # tier-limit-keep: 1 보안(열쇠 수명 상한)
        raise ValueError("the key lifetime is a positive number of seconds")
    return _command(dispatch_id, f"'--direct-handoff-key','--ttl','{ttl_seconds}'")


def step_two_command(envelope: str, dispatch_id: str) -> str:
    """Round two: only the sealed envelope travels, never the ticket."""
    if not isinstance(envelope, str) or _ENVELOPE.fullmatch(envelope) is None:
        raise ValueError("the sealed envelope is base64 text")
    return _command(dispatch_id, f"'--direct-handoff-apply','{envelope}'")
