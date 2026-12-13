"""#9124-14: a missing PC tool diagnosed from the command's own output.

When a system-session shell command names a program the PC does not have,
the shell prints a "not recognized / not found" message and exits nonzero.
Until now the conversation only received the exit code and that raw text,
so the user and the model had to guess that the tool itself was absent.

This module is the one place that knows the closed list of tools worth
naming and the exact not-found wordings of PowerShell and cmd (English and
Korean Windows) plus bash. `diagnose` returns the closed reason code and
the normalized tool name, or None for any other failure. The original
output is never rewritten here; callers add the diagnosis beside it.
"""
from __future__ import annotations

import re

TOOL_MISSING_CODE = "tool_missing"

# Closed list, in one place. A not-found message naming anything outside
# this list stays a plain error: only reviewed tools get the named verdict.
KNOWN_TOOLS = frozenset({
    "7z",
    "curl",
    "docker",
    "ffmpeg",
    "gh",
    "git",
    "java",
    "kubectl",
    "mvn",
    "node",
    "npm",
    "npx",
    "py",
    "python",
    "python3",
    "rg",
    "tar",
    "wget",
})

_NOT_FOUND_PATTERNS = (
    # PowerShell (English): The term 'rg' is not recognized as the name of a cmdlet...
    re.compile(r"The term '(?P<tool>[^'\s]+)' is not recognized as the name of a cmdlet"),
    # PowerShell (한국어 Windows): 용어 'rg'이(가) cmdlet, 함수, ...
    re.compile(r"용어\s+'(?P<tool>[^']+)'\s*(?:이\(가\)|은\(는\))\s*cmdlet"),
    # cmd (English): 'gh' is not recognized as an internal or external command,
    re.compile(r"'(?P<tool>[^'\s]+)' is not recognized as an internal or external command"),
    # cmd (한국어 Windows): 'rg'은(는) 내부 또는 외부 명령, ...
    re.compile(r"'(?P<tool>[^'\s]+)'\s*(?:은\(는\)|이\(가\))\s*내부 또는 외부 명령"),
    # bash/sh: bash: rg: command not found
    re.compile(r"(?:bash|sh|zsh):\s*(?:line \d+:\s*)?(?P<tool>[^\s:]+):\s*command not found"),
    # zsh: command not found: rg
    re.compile(r"command not found:\s*(?P<tool>[^\s]+)"),
)


def _normalize_tool(raw: str) -> str:
    name = raw.strip().strip("'\"").lower()
    # A full path or a .exe/.cmd/.bat suffix still names the same tool.
    name = name.replace("\\", "/").rsplit("/", 1)[-1]
    for suffix in (".exe", ".cmd", ".bat", ".ps1"):
        if name.endswith(suffix):
            name = name[: -len(suffix)]
            break
    return name


def diagnose(output: object) -> tuple[str, str] | None:
    """Return (TOOL_MISSING_CODE, tool) when the output proves a known tool
    is absent on the PC, else None. Other failures keep their plain shape."""
    if not isinstance(output, str) or not output:
        return None
    for pattern in _NOT_FOUND_PATTERNS:
        for match in pattern.finditer(output):
            tool = _normalize_tool(match.group("tool"))
            if tool in KNOWN_TOOLS:
                return TOOL_MISSING_CODE, tool
    return None


def guidance(tool: str) -> str:
    """One easy sentence for the screen and the model. No install is run."""
    return f"PC에 {tool}가 설치돼 있지 않아요. 설치하거나 다른 방법으로 찾을게요."
