"""#3782 PC browser lane: one browser step as a single-line console command.

The Owner's decision on #3782 was a **dedicated lane**. The file lane keeps its
seven ops and its granted-root resolution; the browser never borrows either and
adds nothing to ``_PC_FILES_OPS``. A browser step is dispatched on its own signed
endpoint and carries exactly one of four ops:

    browser_open        open one public URL, or a page this PC serves, in the work profile
    browser_read        title / body text / links of the page
    browser_screenshot  exactly one capture, saved on the PC
    browser_act         one click or type by visible text or role+name

The command is ONE line, for the reason already measured on these machines and
written down in the file write step: the connected PC serves one console script
through stdin, and a script carrying a newline never completes there. The JSON
request is base64 so a page URL, a quote or a Korean title can never change what
the PC receives, and the PC's answer is the child's own single JSON document.

No cookie, password, ``localStorage`` value or script has a field here: the
request is a closed shape, and anything else is refused before a command exists.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
from typing import Any

from padiem_ai_core.pc_browser_dispatch import BROWSER_COMMAND_PREFIX
from padiem_ai_core.pc_browser_url import normalize_pc_browser_url
from padiem_ai_core.powershell_literal import ps_literal

from .claw_pc_browser_bundle_trust import browser_bundle_trust_ps
from .claw_pc_browser_helper import browser_helper_process_ps

#: The closed op set of this lane. These four words never appear in the file
#: lane's op set, so a claim that admits one lane cannot address the other.
PC_BROWSER_OPS = (
    "browser_open",
    "browser_read",
    "browser_screenshot",
    "browser_act",
)
PC_BROWSER_CLAIMED_OPS = frozenset(PC_BROWSER_OPS)
#: The caller's own reference of one browser step: ``pc_browser:<op>:<this>``.
BROWSER_CALL_REF = re.compile(r"^[A-Za-z0-9_.:-]{1,80}$")
PC_BROWSER_MAX_URL_CHARS = 2048
PC_BROWSER_MAX_ARGUMENT_CHARS = 4096
#: The fallback child is `kagent.pc_browser_child` (the same reviewed import
#: path the document parser child uses). The primary path is the verified
#: helper bundle's `--pc-browser-child` mode (#105); this module name is only
#: for PCs whose console account can import kagent ambiently.
PC_BROWSER_CHILD_MODULE = "kagent.pc_browser_child"

#: Which keys each op may carry. `browser_open` takes the URL; a read or a
#: capture takes nothing; `browser_act` takes the one action it may perform.
_OP_KEYS = {
    "browser_open": frozenset({"url"}),
    "browser_read": frozenset(),
    "browser_screenshot": frozenset(),
    "browser_act": frozenset({"action", "text", "role", "name", "value"}),
}


class PcBrowserCommandError(ValueError):
    """A refused browser step; the caller answers with a bounded code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _ps_literal(value: str) -> str:
    """One single-quoted PowerShell literal (#7559: all five quote characters)."""
    return ps_literal(value)


#: What a caller reads when the address itself is the problem.
BROWSER_ADDRESS_REFUSAL = (
    "열 수 없는 주소입니다. 공개 웹페이지와 이 PC 안 주소(localhost, 127.0.0.1, ::1)만 http·https로 열 수 있습니다. "
    "공유기나 다른 컴퓨터 주소, file:, javascript:, 아이디·비밀번호가 든 주소는 열지 않습니다."
)


def _page_url(value: Any) -> str:
    """The PC browser's own address rule decides; this lane never re-implements it.

    ``padiem_ai_core.pc_browser_url`` is the same authority the browser tools on
    the PC use, so the two can never disagree.
    """
    if not isinstance(value, str) or not value or len(value) > PC_BROWSER_MAX_URL_CHARS:
        raise PcBrowserCommandError("browser_url_invalid", BROWSER_ADDRESS_REFUSAL)
    try:
        return normalize_pc_browser_url(value)
    except ValueError as exc:
        raise PcBrowserCommandError("browser_url_invalid", BROWSER_ADDRESS_REFUSAL) from exc


def browser_address_refusal(tool_name: Any, arguments: Any) -> str | None:
    """The refusal text when an open call failed only because of its address."""
    if tool_name != "pc_browser_open" or not isinstance(arguments, dict):
        return None
    try:
        browser_arguments("browser_open", {key: value for key, value in arguments.items() if key != "device"})
    except PcBrowserCommandError as exc:
        return str(exc) if exc.code == "browser_url_invalid" else None
    return None


def browser_arguments(op: Any, arguments: Any) -> dict[str, str]:
    """The closed argument shape of one op, or a refusal.

    ``None`` stands for "no arguments". Nothing else may reach the PC: an
    unknown key is refused rather than dropped, so a cookie or a script cannot
    be smuggled beside a real argument.
    """
    if not isinstance(op, str) or op not in _OP_KEYS:
        raise PcBrowserCommandError("browser_action_unsupported", "Unknown browser op")
    if arguments is None:
        data: dict[str, Any] = {}
    elif isinstance(arguments, dict):
        data = dict(arguments)
    else:
        raise PcBrowserCommandError("browser_action_unsupported", "Browser arguments are invalid")
    if set(data) != _OP_KEYS[op]:
        # `browser_act` names a subset: a click needs no value, a type does.
        if not (op == "browser_act" and set(data) <= _OP_KEYS[op]):
            raise PcBrowserCommandError("browser_action_unsupported", "Browser arguments are invalid")
    for key, value in list(data.items()):
        if value is None:
            data.pop(key)
            continue
        if not isinstance(value, str):
            raise PcBrowserCommandError("browser_action_unsupported", "Browser arguments are invalid")
        if key != "value" and not value:
            raise PcBrowserCommandError("browser_action_unsupported", "Browser arguments are invalid")
        if len(value) > PC_BROWSER_MAX_ARGUMENT_CHARS:
            raise PcBrowserCommandError("browser_action_unsupported", "Browser arguments are invalid")
    if op == "browser_open":
        data["url"] = _page_url(data.get("url"))
    if op == "browser_act":
        if data.get("action") not in {"click", "type"}:
            raise PcBrowserCommandError("browser_action_unsupported", "Only click and type are supported")
        if not (data.get("text") or data.get("name")):
            raise PcBrowserCommandError(
                "browser_action_unsupported", "A visible text or a role and name is required",
            )
        if data["action"] == "type" and not data.get("value"):
            raise PcBrowserCommandError("browser_action_unsupported", "Typing needs the text to enter")
    return {key: value for key, value in data.items() if isinstance(value, str)}


def browser_envelope(op: str, *, page_url: str | None, arguments: dict[str, str] | None = None,
                     confirmation: dict[str, str] | None = None) -> dict[str, Any]:
    """The one JSON document the PC child reads.

    ``page_url`` is server-derived, never model text: the Engine remembers the
    page its own ``browser_open`` returned, so a read, a capture or an act lands
    on that page even though every step is its own console process.
    """
    if not isinstance(op, str) or op not in PC_BROWSER_OPS:
        raise PcBrowserCommandError("browser_action_unsupported", "Unknown browser op")
    data = browser_arguments(op, arguments)
    envelope: dict[str, Any] = {"tool_id": "claw.pc." + op, "arguments": data}
    if op == "browser_open":
        # The open op carries its own address; no remembered page is involved.
        envelope.pop("url", None)
    else:
        if page_url is None:
            raise PcBrowserCommandError(
                "browser_not_running", "No page is open on this PC yet",
            )
        envelope["url"] = _page_url(page_url)
    if confirmation is not None:
        confirmation_keys = {"action", "target", "url"}
        if data.get("action") == "type":
            confirmation_keys.add("value")
        if (op != "browser_act" or not isinstance(confirmation, dict)
                or set(confirmation) != confirmation_keys
                or any(not isinstance(value, str) or not value or len(value) > PC_BROWSER_MAX_ARGUMENT_CHARS
                       for value in confirmation.values())
                or confirmation["action"] != data.get("action")
                or data.get("action") == "type" and confirmation["value"] != data.get("value")
                or _page_url(confirmation["url"]) != envelope["url"]):
            raise PcBrowserCommandError("browser_confirmation_invalid", "Browser confirmation is invalid")
        envelope["confirmation"] = dict(confirmation)
    return envelope


def pc_browser_command(op: str, *, page_url: str | None = None,
                       arguments: dict[str, str] | None = None,
                       confirmation: dict[str, str] | None = None) -> str:
    """Build the one-line browser step for the paired PC.

    The shape mirrors the review-parser step already proven on these machines:
    find the interpreter, feed it one JSON document on stdin, keep the child's
    own answer. The request rides as base64 so no quoting rule can alter it.
    """
    envelope = browser_envelope(op, page_url=page_url, arguments=arguments, confirmation=confirmation)
    encoded = base64.b64encode(
        # PowerShell 5 can pipe stdin as ASCII. JSON escapes keep Korean targets
        # exact even on those hosts; the child restores Unicode when decoding.
        json.dumps(envelope, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8"),
    ).decode("ascii")
    # When the child gives no answer of its own, the step still answers with a
    # closed reason: no Python for this console account, a child that cannot
    # be imported, or a child that ended without its JSON document.
    no_python = json.dumps({"ok": "false", "code": "browser_runtime_missing"})
    missing = json.dumps({"ok": "false", "code": "browser_child_missing"})
    no_answer = json.dumps({"ok": "false", "code": "browser_child_no_answer"})
    invalid = json.dumps({"ok": "false", "code": "browser_child_bundle_invalid"})
    # Only a missing helper can use ambient Python. Keep any verified helper
    # pinned through the entire launcher/capture, including its cleanup.
    return (
        BROWSER_COMMAND_PREFIX + _ps_literal(encoded) + "));"
        "$bundleOk=$true;$helperMissing=$false;$helperPin=$null;"
        "try{try{" + browser_bundle_trust_ps() + "}catch{$bundleOk=$false;$helperMissing=$false}"
        "if($bundleOk){" + browser_helper_process_ps() + "}"
        "elseif(-not $helperMissing){$global:LASTEXITCODE=1;" + _ps_literal(invalid) + "}"
        "else{"
        "$py=Get-Command python -ErrorAction SilentlyContinue | Select-Object -First 1;"
        "if($py -eq $null){$global:LASTEXITCODE=1;" + _ps_literal(no_python) + "}"
        "else{"
        "$out=@($req | & $py.Source -P -m " + PC_BROWSER_CHILD_MODULE + " 2>$null);"
        "if($out.Count -gt 0){($out -join '')}"
        "else{& $py.Source -P -c " + _ps_literal("import " + PC_BROWSER_CHILD_MODULE) + " 2>$null | Out-Null;"
        "$importFailed=$LASTEXITCODE -ne 0;$global:LASTEXITCODE=1;"
        "if($importFailed){" + _ps_literal(missing) + "}else{" + _ps_literal(no_answer) + "}}"
        "}"
        "}}finally{if($null -ne $helperPin){$helperPin.Dispose()}}"
    )


def browser_step_op(tool_request_ref: Any, command_text: Any) -> str | None:
    """The op of a staged command that is exactly one step ``pc_browser_command`` built, else None.

    The inverse of the builder, for a queue that hands a step to another runner (#105 on the
    direct path of #9124): the request rides base64 inside the command, so the step is built
    again from it and must match byte for byte. The verified-bundle preamble (#9907), the
    pinned helper hash (#9994) and the broker's own Job therefore travel unchanged, or the
    command is not a browser step. A command that only starts like one, or names another op
    than its reference, is not one either.
    """
    if not isinstance(tool_request_ref, str) or not isinstance(command_text, str):
        return None
    op, separator, reference = tool_request_ref.removeprefix("pc_browser:").partition(":")
    if (not tool_request_ref.startswith("pc_browser:") or not separator
            or op not in PC_BROWSER_CLAIMED_OPS or BROWSER_CALL_REF.fullmatch(reference) is None):
        return None
    head = BROWSER_COMMAND_PREFIX + "'"
    literal, quote, _ = command_text[len(head):].partition("'")
    if not command_text.startswith(head) or not quote:
        return None
    try:
        envelope = json.loads(base64.b64decode(literal, validate=True).decode("utf-8"))
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return None
    if not isinstance(envelope, dict) or envelope.get("tool_id") != "claw.pc." + op:
        return None
    try:
        rebuilt = pc_browser_command(op, page_url=envelope.get("url"), arguments=envelope.get("arguments"),
                                     confirmation=envelope.get("confirmation"))
    except PcBrowserCommandError:
        return None
    return op if rebuilt == command_text else None


def browser_scope_claim(claim: Any) -> bool:
    """Whether a signed claim admits the browser lane and nothing else.

    The lane is its own ceiling: the admitted scope must be ``browser`` and every
    named op must be one of the four browser ops. A files claim can never reach
    this lane, and a browser claim can never reach a file.
    """
    if not isinstance(claim, dict):
        return False
    if set(claim) != {"version", "requested", "admitted", "source", "ops"}:
        return False
    if type(claim["version"]) is not int or claim["version"] != 1:
        return False
    if claim["requested"] != "browser" or claim["admitted"] != "browser":
        return False
    if claim["source"] not in ("declared", "decision"):
        return False
    ops = claim["ops"]
    if (not isinstance(ops, list) or not ops or not all(isinstance(op, str) for op in ops)
            or len(set(ops)) != len(ops)):
        return False
    return all(isinstance(op, str) and op in PC_BROWSER_CLAIMED_OPS for op in ops)


__all__ = [
    "BROWSER_CALL_REF",
    "PC_BROWSER_CLAIMED_OPS",
    "PC_BROWSER_OPS",
    "PcBrowserCommandError",
    "browser_address_refusal",
    "browser_arguments",
    "browser_envelope",
    "browser_scope_claim",
    "browser_step_op",
    "pc_browser_command",
]
