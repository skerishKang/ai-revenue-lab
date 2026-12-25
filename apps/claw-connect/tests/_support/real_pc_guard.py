"""Before a test does it: nothing that could change a real scheduled task, a real service or the real install folders.

real_pc_gate.py holds a test's PowerShell from the inside. This module looks at what a test is about to start, and
at what it is about to write, and stops it first:

* a PowerShell script, command text or lines for its standard input that change tasks or services and name a real
  one are refused. A script file that changes them has to carry the gate; a command text and lines for the standard
  input get it put in front. The scripts a script names, and the ones it is handed, count as part of it;
* the task and service tools, called directly, are held to a test's own names;
* the source of a program that knows a real task or service and the tools that change them is not built unless
  it went through the sandbox (install_sandbox.py);
* a program inside the real install folders is not started, and nothing of this Python writes into them.

``install`` is called once by the conftest of every folder of tests that starts programs.
"""
from __future__ import annotations

import base64
import contextlib
import os
import re
import subprocess
import sys
from pathlib import Path

from real_pc_gate import (GATE, MARK, REFUSED, SERVICE_COMMANDS, TASK_COMMANDS, TEST_NAME, RealPcChangeRefused, gate_for,
                          gate_line)

REAL_TASKS = ("PadiemUserSessionHelper", "PadiemUserHelperUpdater", "PadiemPcSelfHeal")
REAL_SERVICES = ("Mesh Agent",)
#: Where the helper and its updater are installed. A test may read there; it starts and writes nothing there.
REAL_PLACES = tuple(dict.fromkeys(
    Path(root, name)
    for root in (os.environ.get("ProgramData") or "C:\\ProgramData", os.environ.get("SystemDrive", "C:") + "\\ProgramData")
    for name in ("Padiem", "PadiemHelperUpdater")))

_CHANGES = re.compile(
    r"(?i)\b(?:" + "|".join(TASK_COMMANDS + SERVICE_COMMANDS) + r")\b|\bschtasks\b|Schedule\.Service"
    r"|\bsc\.exe\b|\bnet1?(?:\.exe)?\s+(?:stop|start|pause|continue)\b")
#: A part of every text _CHANGES can match, and how far before that part such a match may begin. A script can be
#: many megabytes of something else (a PC tool's command carries a whole file): the parts are found by plain
#: search, and the pattern reads only the places where one is.
_PARTS = (("scheduledtask", sorted({len(name) - len("ScheduledTask") for name in TASK_COMMANDS})),
          ("-service", sorted({len(name) - len("-Service") for name in SERVICE_COMMANDS})),
          ("schtasks", [0]), ("schedule.service", [0]), ("sc.exe", [0]), ("net", [0]))
_IN_A_NAME = frozenset("abcdefghijklmnopqrstuvwxyz0123456789_-")
_TOOLS = re.compile(r"(?i)\bschtasks\b|\bsc\.exe\b")
_SCRIPT_ENDING = re.compile(r"\.(?:ps1|psm1|cs)(?![\w.])", re.I)
_NAME_ENDS_AT = frozenset(" \t\r\n'\"|;&(){}=,")
_CHANGING_WORDS = ("start", "stop", "pause", "continue", "delete", "create", "config", "failure", "sdset", "control")
#: How PowerShell is handed its script (the shortest spelling it takes, the full one), and the options that take
#: a value, which is therefore not the script.
_SCRIPT_OPTIONS = (("e", "encodedcommand", "encoded"), ("c", "command", "command"), ("f", "file", "file"))
_VALUE_OPTIONS = (("v", "version"), ("o", "outputformat"), ("in", "inputformat"), ("ex", "executionpolicy"),
                  ("encodeda", "encodedarguments"), ("psc", "psconsolefile"), ("config", "configurationname"),
                  ("w", "windowstyle"), ("wo", "workingdirectory"), ("settings", "settingsfile"), ("cus", "custompipename"))
_VALUE_SHORT = ("of", "if", "ep", "ea", "wd")
_SHELLS = ("cmd", "bash", "sh", "wsl")


def stand_in_names(text: str) -> str:
    """The same text with every real task and service name made a stand-in name, which no PC has."""
    for name in REAL_TASKS + REAL_SERVICES:
        text = re.sub(r"(?<![A-Za-z0-9_-])" + re.escape(name) + r"(?![A-Za-z0-9_-])", name + "TestStandIn", text)
    return text


def changes(text: str) -> bool:
    """Whether a text holds a command that changes tasks or services."""
    lowered = text.lower()
    for part, before in _PARTS:
        at = lowered.find(part)
        while at >= 0:
            # Read in the lowered text: lowering can change the length of a text, and a place in one is not
            # the same place in the other.
            if any(_CHANGES.match(lowered, at - back) for back in before if back <= at):
                return True
            at = lowered.find(part, at + 1)
    return False


def named_real(text: str) -> list[str]:
    """The real tasks and services a text names in full."""
    lowered = text.lower()
    named = []
    for name in REAL_TASKS + REAL_SERVICES:
        at = lowered.find(name.lower())
        while at >= 0:
            end = at + len(name)
            if lowered[max(at - 1, 0):at] not in _IN_A_NAME or not at:
                if lowered[end:end + 1] not in _IN_A_NAME or end == len(lowered):
                    named.append(name)
                    break
            at = lowered.find(name.lower(), at + 1)
    return named


def check_text(text: str, *, gated: bool = True) -> bool:
    """Refuse a PowerShell text that changes tasks or services and names a real one, or lacks the gate.

    True for a text that changes them and was not refused, False for one that changes nothing.
    """
    if not changes(text):
        return False
    named = named_real(text)
    if named:
        raise RealPcChangeRefused(REFUSED + ": the script changes tasks or services and names " + ", ".join(named))
    if gated and MARK not in text:
        raise RealPcChangeRefused(REFUSED + ": the script changes tasks or services without the test gate")
    return True


def check_program(text: str) -> None:
    """Refuse the source of a program that knows a real task or service and the tools that change them."""
    if _TOOLS.search(text) and named_real(text) and MARK not in text:
        raise RealPcChangeRefused(REFUSED + ": a program that can change a real task or service, built without the sandbox")


def _spelled(path) -> str:
    return os.path.normcase(os.path.abspath(os.fsdecode(path)))


def in_real_place(path) -> bool:
    """Whether a path is one of the real install folders or lies inside one (and the folder is not lent)."""
    if not isinstance(path, (str, bytes, os.PathLike)):
        return False
    full = _spelled(path)
    for place in REAL_PLACES:
        real = _spelled(place)
        if (full == real or full.startswith(real + os.sep)) and real not in _lent:
            return True
    return False


#: The real install folders lent to a test for now, and what an installed helper or updater keeps in them.
_lent: list[str] = []
_INSTALLED = ("helper-status.json", "padiem-user-helper.exe", "update.ps1")


@contextlib.contextmanager
def throwaway_runner():
    """Lend the real install folders to a test, on a CI runner that is thrown away after its job, and only there.

    A few tests need the helper's own folder, because the program under test accepts no other. They are run where
    nothing is installed: on a runner of the CI service whose install folders hold no helper and no updater.
    Anywhere else, and always on a PC that has a helper installed, this lends nothing and the folders stay closed.
    """
    lend = []
    on_a_runner = os.environ.get("GITHUB_ACTIONS", "").lower() == "true"
    if on_a_runner and not any(Path(place, name).exists() for place in REAL_PLACES for name in _INSTALLED):
        lend = [_spelled(place) for place in REAL_PLACES]
    _lent.extend(lend)
    try:
        yield bool(lend)
    finally:
        for place in lend:
            _lent.remove(place)


def _own(name: str | None) -> bool:
    return isinstance(name, str) and TEST_NAME.fullmatch(name.replace("/", "\\").split("\\")[-1].strip('"')) is not None


def _after(words: list[str], flag: str) -> str | None:
    lowered = [word.lower() for word in words]
    return words[lowered.index(flag) + 1] if flag in lowered and lowered.index(flag) + 1 < len(words) else None


def _read(path: Path) -> str:
    data = path.read_bytes()
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16", "replace")
    return data.decode("utf-8-sig", "replace")


def _names_of_files(text: str) -> list[str]:
    """Every word of a script that ends like a script or a program source: between quotes, or up to a space.

    Found from the ending backwards, one step for each letter of the name: a script may hold megabytes that
    are no names at all, and those are passed over at once.
    """
    names = []
    for ending in _SCRIPT_ENDING.finditer(text):
        end = ending.end()
        quote = text[end:end + 1]
        first = text.rfind("\n", 0, end) + 1
        start = text.rfind(quote, first, ending.start()) + 1 if quote in ("'", '"') else 0
        if not start:
            start = ending.start()
            while start > first and text[start - 1] not in _NAME_ENDS_AT:
                start -= 1
        names.append(text[start:end])
    return names


def _named_files(text: str, folders: list[Path]) -> tuple[str, str]:
    """The scripts and program sources a script names and that are there: (script text, program text)."""
    scripts, programs, seen = [], [], set()
    for found in _names_of_files(text):
        name = found.replace("$PSScriptRoot", str(folders[0]))
        for folder in folders:
            path = Path(folder, name)
            if path not in seen and os.path.isfile(path):
                seen.add(path)
                (programs if path.suffix.lower() == ".cs" else scripts).append(_read(path))
                break
    return "\n".join(scripts), "\n".join(programs)


def _whole(text: str, folders: list[Path]) -> tuple[str, str]:
    scripts, programs = _named_files(text, folders)
    return (text + "\n" + scripts if scripts else text), programs


def handed(words: list[str], shell: str = "powershell") -> tuple[str, int]:
    """How a PowerShell command line hands over its script: ("file", "command", "encoded" or "stdin", where)."""
    marks = "-/" if os.name == "nt" else "-"
    at = 1
    while at < len(words):
        word = words[at]
        if word == "-":
            return "stdin", at
        if word[:1] not in marks:
            return ("command" if shell == "powershell" else "file"), at
        name = word[1:].lower().rstrip(":")
        if name == "ec":
            return "encoded", at + 1
        for least, whole, kind in _SCRIPT_OPTIONS:
            if name.startswith(least) and whole.startswith(name):
                return ("stdin" if kind == "command" and words[at + 1:at + 2] == ["-"] else kind), at + 1
        takes_value = name in _VALUE_SHORT or any(name.startswith(least) and whole.startswith(name) for least, whole in _VALUE_OPTIONS)
        at += 2 if takes_value else 1
    return "stdin", at


def _powershell(words: list[str], shell: str, cwd: str | None) -> list[str]:
    """The same words, with the gate put before a command text that needs it; a refusal for anything worse."""
    kind, at = handed(words, shell)
    base = Path(cwd or ".")
    if kind == "stdin" or at >= len(words):
        return words
    if kind == "file":
        script = base / words[at]
        if in_real_place(script):
            raise RealPcChangeRefused(REFUSED + ": a script of the installed helper")
        own = _read(script) if os.path.isfile(script) else ""
        texts, programs = [own], []
        for given in words[at + 1:]:
            path = base / given
            if path.suffix.lower() in (".ps1", ".psm1") and os.path.isfile(path):
                texts.append(_read(path))
            if path.suffix.lower() == ".cs" and os.path.isfile(path):
                programs.append(_read(path))
        named_scripts, named_programs = _named_files(own, [script.parent, base])
        check_text("\n".join(texts) + "\n" + named_scripts)
        check_program("\n".join(programs) + "\n" + named_programs)
        return words
    if kind == "command":
        text = " ".join(words[at:])
    else:
        text = base64.b64decode(words[at]).decode("utf-16-le", "replace")
    whole, programs = _whole(text, [base])
    changing = check_text(whole, gated=False)
    check_program(programs)
    if not changing or MARK in text:
        return words
    if kind == "command":
        return words[:at] + [gate_line() + text]
    return words[:at] + [base64.b64encode((gate_line() + text).encode("utf-16-le")).decode("ascii")] + words[at + 1:]


def checked(args, cwd=None):
    """What a test may start in place of ``args``: the same, or the same behind the gate. Raises for the rest."""
    if isinstance(args, (str, bytes, os.PathLike)):
        text = os.fsdecode(args)
        first = text[1:].split('"')[0] if text.startswith('"') else text.split(" ")[0]
        if in_real_place(first) and Path(first).parent != Path():
            raise RealPcChangeRefused(REFUSED + ": a program of the installed helper")
        if changes(text) and (named_real(text) or not TEST_NAME.search(text)):
            raise RealPcChangeRefused(REFUSED + ": a command line that changes tasks or services")
        return args
    words = [os.fsdecode(word) for word in args]
    if not words:
        return args
    where = os.fsdecode(cwd) if cwd else None
    if in_real_place(Path(where or ".", words[0])) and Path(words[0]).parent != Path():
        raise RealPcChangeRefused(REFUSED + ": a program of the installed helper")
    program = Path(words[0]).name.lower().removesuffix(".exe")
    if program == "schtasks":
        if {"/create", "/delete", "/run", "/end", "/change"} & {word.lower() for word in words[1:]} and not _own(_after(words, "/tn")):
            raise RealPcChangeRefused(REFUSED + ": schtasks for a task that is not a test's own")
        return args
    if program in ("sc", "net", "net1"):
        asked = [word for word in words[1:] if not word.startswith("\\\\")]
        if asked and asked[0].lower() in _CHANGING_WORDS and not _own(asked[1] if len(asked) > 1 else None):
            raise RealPcChangeRefused(REFUSED + ": " + program + " for a service that is not a test's own")
        return args
    if program in ("powershell", "pwsh"):
        changed = _powershell(words, program, where)
        return args if changed == words else changed
    if program == "csc":
        sources = [Path(where or ".", word) for word in words[1:] if word.lower().endswith(".cs")]
        check_program("\n".join(_read(path) for path in sources if os.path.isfile(path)))
        return args
    joined = " ".join(words)
    if changes(joined) and (named_real(joined) or (program in _SHELLS and not TEST_NAME.search(joined))):
        raise RealPcChangeRefused(REFUSED + ": a command line that changes tasks or services")
    return args


def checked_input(given, cwd=None):
    """The lines a test writes to a PowerShell that reads its script from its standard input: the same, or behind the gate."""
    text = bytes(given).decode("utf-8", "replace") if isinstance(given, (bytes, bytearray, memoryview)) else str(given)
    whole, programs = _whole(text, [Path(os.fsdecode(cwd) if cwd else ".")])
    changing = check_text(whole, gated=False)
    check_program(programs)
    if not changing or MARK in text:
        return given
    line = gate_line() + "\n"
    return line.encode("utf-8") + bytes(given) if isinstance(given, (bytes, bytearray, memoryview)) else line + given


def _writes(mode, flags) -> bool:
    if isinstance(mode, str):
        return any(letter in mode for letter in "wax+")
    return isinstance(flags, int) and bool(flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND))


_CHANGES_A_PATH = frozenset(("os.remove", "os.rename", "os.rmdir", "os.mkdir", "os.truncate", "os.chmod", "os.utime",
                             "shutil.rmtree", "shutil.move"))
_CHANGES_ITS_TARGET = frozenset(("os.link", "os.symlink", "shutil.copyfile", "shutil.copytree", "shutil.copymode",
                                 "shutil.copystat"))
_STARTS = frozenset(("os.system", "os.startfile", "os.exec", "os.spawn"))
_WATCHED = _CHANGES_A_PATH | _CHANGES_ITS_TARGET | _STARTS | {"open"}


def _watch(event: str, args: tuple) -> None:
    """Python tells this function before it opens, changes or starts something (sys.addaudithook)."""
    if event not in _WATCHED:
        return
    if event == "open":
        touched = args[:1] if _writes(*(tuple(args[1:3]) + (None, None))[:2]) else ()
    elif event in _CHANGES_A_PATH:
        touched = args
    elif event in _CHANGES_ITS_TARGET:
        touched = args[1:]
    else:
        touched = ()
        if event == "os.system":
            checked(args[0])
        else:
            # os.startfile(path, ...), os.exec(path, args, env), os.spawn(mode, path, args, env)
            given = args if event != "os.spawn" else args[1:]
            program, rest = given[0], ([] if event == "os.startfile" else list(given[1] or [])[1:])
            words = [os.fsdecode(program)] + [os.fsdecode(word) for word in rest]
            if in_real_place(program) or checked(words) is not words:
                raise RealPcChangeRefused(REFUSED + ": a program a test may not start this way")
    for path in touched:
        if in_real_place(path):
            raise RealPcChangeRefused(REFUSED + ": a test may not change the real install folder")


def _script_on_stdin(args) -> bool:
    if isinstance(args, (str, bytes, os.PathLike)) or not args:
        return False
    words = [os.fsdecode(word) for word in args]
    program = Path(words[0]).name.lower().removesuffix(".exe")
    return program in ("powershell", "pwsh") and handed(words, program)[0] == "stdin"


def install() -> None:
    """From now on every process this Python starts, and every file it changes, is looked at first."""
    if getattr(subprocess.Popen, "padiem_looked_at_first", False):
        return
    start, tell = subprocess.Popen.__init__, subprocess.Popen.communicate

    def looked_at_first(self, args, *more, **named):
        if not isinstance(args, (str, bytes, os.PathLike, list, tuple)):
            args = list(args)
        program = named.get("executable")
        if program and not isinstance(args, (str, bytes, os.PathLike)) and args:
            # The program that really starts is the one named apart, whatever the first word says.
            checked([program, *list(args)[1:]], named.get("cwd"))
        allowed = checked(args, named.get("cwd"))
        self.padiem_script_on_stdin = _script_on_stdin(args)
        self.padiem_cwd = named.get("cwd")
        start(self, allowed, *more, **named)

    def told_after_a_look(self, input=None, *more, **named):
        if input is not None and getattr(self, "padiem_script_on_stdin", False):
            try:
                input = checked_input(input, getattr(self, "padiem_cwd", None))
            except RealPcChangeRefused:
                self.kill()        # it has read nothing yet, and now never will
                raise
        return tell(self, input, *more, **named)

    subprocess.Popen.__init__ = looked_at_first
    subprocess.Popen.communicate = told_after_a_look
    subprocess.Popen.padiem_looked_at_first = True
    sys.addaudithook(_watch)


__all__ = ["GATE", "MARK", "REAL_PLACES", "REAL_SERVICES", "REAL_TASKS", "REFUSED", "RealPcChangeRefused", "TEST_NAME",
           "changes", "check_program", "check_text", "checked", "checked_input", "gate_for", "gate_line", "handed", "in_real_place",
           "install", "named_real", "stand_in_names", "throwaway_runner"]
