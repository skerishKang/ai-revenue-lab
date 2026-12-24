"""PC command intent rules of the Chat direct lane (chat_pc_command).

They were written for the Claw general composer (#4139); that route is gone and
these are the rules Chat still uses.
"""

from __future__ import annotations

import re


_COMMAND_PC_MARKERS = (
    "내pc", "내컴퓨터", "로컬pc", "로컬컴퓨터", "com1", "mypc", "mycomputer",
)
#: Imperative forms only: a description of a command must not execute it.
_COMMAND_VERBS = ("실행해", "실행하", "run ", "execute ")
#: #4139: a command is ordinary text — Korean, quotes, tabs and several lines
#: are allowed, and there is no product length rule. The former 512-character
#: and then 8,192-character caps were trial limits that rejected normal work, so
#: the size of a command is bounded by the transport it arrives on
#: (MAX_CLAW_GENERAL_BODY_BYTES) and by the row it is stored in, both checked at
#: their own boundary. Here only the characters that break the lane are refused:
#: NUL and CR (neither survives the exec/transcript path) and the other C0
#: controls and DEL.
_COMMAND_BODY = re.compile(r"[^\x00-\x08\x0b-\x1f\x7f]+")


def _requested_local_command(user_text: str) -> tuple[bool, str | None]:
    """Explicit, delimited terminal command for the verified owner PC.

    #4139 terminal lane. The command must be BOTH named as a PC action and
    written in exactly one backtick span, so ordinary prose ("내 PC에서 실행
    계획을 알려줘") never becomes a remote execution. Anything ambiguous is not
    this lane and falls through to the model.
    """
    if not isinstance(user_text, str) or not user_text:
        return False, None
    lowered = user_text.lower()
    compact = "".join(lowered.split())
    if not any(marker in compact for marker in _COMMAND_PC_MARKERS):
        return False, None
    if not any(verb in lowered for verb in _COMMAND_VERBS):
        return False, None
    # A delimited command may span several lines; only a backtick, NUL or CR
    # ends the span, so a multi-line script is ordinary input. The span itself
    # carries no length rule — the request envelope bounds it.
    matches = re.findall(r"`([^`\x00\r]*)`", user_text)
    if len(matches) != 1:
        return False, None
    command = matches[0].strip()
    if _COMMAND_BODY.fullmatch(command) is None:
        return False, None
    return True, command


#: #4139: a natural-language PC query needs no backtick. The user asks about
#: their verified PC in prose ("내 PC에 데이터베이스가 있나?") and Claw runs a
#: bounded inventory command on that PC instead of answering from model memory.
#: Conservative: only clear PC-state questions with a recognizable subject map
#: to a command; everything else falls through to the model.
_NATURAL_PC_QUERY_MARKERS = (
    "내pc", "내컴퓨터", "로컬pc", "로컬컴퓨터", "com1", "mypc", "mycomputer",
)
_NATURAL_PC_QUERY_NOUNS = (
    "데이터베이스", "db", "파일", "폴더", "디렉터리", "프로그램", "서비스",
    "프로세스", "호스트", "hostname", "정보", "상태", "인벤토리",
    "드라이브", "디스크", "drive", "disk",
)
_NATURAL_PC_QUERY_VERBS = (
    "있", "뭐", "무엇", "확인", "조회", "목록", "리스트", "검색", "찾",
    "보여", "알려", "인벤토리", "어떻",
)


# Cmdlet-only: no native exit is observed, so the lane records the honest
# no_exit_code termination. The drive list itself is carried as JSON in the transcript.
_DRIVE_LIST_QUERY = (
    "Get-PSDrive -PSProvider FileSystem | "
    "Select-Object Name,Root,Used,Free | ConvertTo-Json"
)
_HOSTNAME_QUERY = "hostname.exe"
#: #52: the natural queries that only read and answer at once. A dispatch whose text is
#: exactly one of these carries the server's read_only mark. The database search also
#: only reads but walks a whole drive, so it stays off the short read-only lane.
_SHORT_READ_ONLY_QUERIES = frozenset({_DRIVE_LIST_QUERY, _HOSTNAME_QUERY})


def natural_pc_query_is_read_only(command: object) -> bool:
    """True only for the exact text of a fixed short read-only natural query."""
    return isinstance(command, str) and command in _SHORT_READ_ONLY_QUERIES


#: The fixed queries that answer the same whoever asks. The PC's name belongs to the PC. The drive
#: list does not: a network drive exists only for the person who mapped it, so SYSTEM never sees it.
#: The database search does not either: it walks folders a signed-in person may not open.
_SAME_FOR_EVERY_ACCOUNT_QUERIES = frozenset({_HOSTNAME_QUERY})


def natural_pc_query_same_for_every_account(command: object) -> bool:
    """True only for the exact text of a fixed query that needs no SYSTEM right to answer the same."""
    return isinstance(command, str) and command in _SAME_FOR_EVERY_ACCOUNT_QUERIES


def _natural_pc_query_command(user_text: str) -> str | None:
    lowered = user_text.lower()
    compact = "".join(lowered.split())
    if any(marker in compact for marker in ("데이터베이스", "db")):
        return (
            "Get-ChildItem -Path C:\\ -Recurse -Include *.db,*.sqlite,*.sqlite3,"
            "*.mdf,*.ldb -ErrorAction SilentlyContinue | Select-Object -First 50 "
            "| ForEach-Object { $_.FullName }"
        )
    if any(marker in compact for marker in ("드라이브", "디스크", "drive", "disk")):
        return _DRIVE_LIST_QUERY
    if "hostname" in lowered or "호스트" in lowered:
        return _HOSTNAME_QUERY
    return None


def _requested_natural_pc_query(user_text: str) -> tuple[bool, str | None]:
    """Natural-language PC state query for the verified owner PC.

    #4139. No backtick is required: a clear question about the verified PC's
    state ("내 PC에 데이터베이스가 있나?") becomes one bounded command on that
    PC. Ambiguous prose falls through to the model, so ordinary chat never
    becomes remote execution.
    """
    if not isinstance(user_text, str) or not user_text:
        return False, None
    lowered = user_text.lower()
    compact = "".join(lowered.split())
    if not any(marker in compact for marker in _NATURAL_PC_QUERY_MARKERS):
        return False, None
    if not any(noun in lowered for noun in _NATURAL_PC_QUERY_NOUNS):
        return False, None
    if not any(verb in lowered for verb in _NATURAL_PC_QUERY_VERBS):
        return False, None
    # A backtick command is the explicit lane; do not double-handle it.
    if "`" in user_text:
        return False, None
    command = _natural_pc_query_command(user_text)
    if command is None:
        return False, None
    return True, command
