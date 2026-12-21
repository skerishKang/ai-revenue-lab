"""The PC sentence a Chat turn carries (#7165).

The sentence follows the server's verified state instead of a fixed
assumption, because there are three states and they read differently:

* the turn carries PC tools -> describe the connected PC as usable;
* the account's PC is verified connected but this turn carries no tool ->
  say so, and never claim the PC is not connected;
* no verified PC is reachable -> guide the connection.

Before this table a connected-PC turn whose lane carried no tool received the
"PC is not connected, guide the connection" sentence, and the model answered
"PADIEM is a remote AI and cannot reach your computer" while the owner's PC
was connected (#7165, partial attempt #7181).
"""
from __future__ import annotations

import re
from typing import Any

PC_TOOLS_PRESENT_NOTE = (
    "[PC 연결] 이번 턴에는 연결된 PC 도구가 함께 제공됩니다. 사용자가 PC·컴퓨터 "
    "작업을 요청하면 연결된 PC에서 드라이브·파일·브라우저 작업을 수행할 수 있습니다. "
    "이 대화에 없는 셸 명령 실행은 약속하지 말고 Claw의 PC 명령 실행으로 안내하세요. "
    "'원격 AI라 컴퓨터에 접속할 수 없다'고 답하지 마세요. 실제 결과는 도구 실행 "
    "결과로만 답하세요."
)
PC_TOOLS_CONNECTED_NOTE = (
    "[PC 연결] 이번 턴에는 PC 실행 도구가 붙지 않았지만, 이 계정의 PC는 서버에서 "
    "연결 상태가 확인되었습니다. '원격 AI라 컴퓨터에 접속할 수 없다'고 답하지 마세요. "
    "연결 문제가 아니라 이 대화의 실행 범위 때문에 도구가 붙지 않은 것이므로, 그 "
    "차이를 설명하고 셸 명령 실행은 Claw의 PC 명령 실행으로 안내하세요."
)
PC_TOOLS_ABSENT_NOTE = (
    "[PC 연결] 이번 턴에는 PC 도구가 제공되지 않았고, 서버에서 확인된 PC 연결도 "
    "없습니다. '원격 AI라 컴퓨터에 접속할 수 없다'고 단정하지 말고, 사용자가 PC "
    "작업을 요청하면 내 컴퓨터(Claw)에서 PC를 연결하는 방법을 안내하세요."
)
#: Server-authored immediate answer when this account has no connected PC.
#: Same sentence every time, Korean or English from Accept-Language.
PC_NO_CONNECTION_TEXTS = {
    "ko": "이 계정에 연결된 PC가 없어요. 내 컴퓨터에서 PC를 연결하면 할 수 있어요.",
    "en": (
        "No PC is connected to this account. Connect a PC from My Computer "
        "to do this."
    ),
}


def pc_no_connection_text(request: Any = None, *, language: str | None = None) -> str:
    """The fixed no-PC sentence for the request's Chat locale."""

    if language not in ("ko", "en"):
        from .pc_dispatch_wait_window import request_language

        language = request_language(request)
    return PC_NO_CONNECTION_TEXTS.get(language, PC_NO_CONNECTION_TEXTS["ko"])


PC_TOOL_OMISSION_MESSAGES = {
    "project_turn": (
        "이 프로젝트 대화에서는 PC 실행 도구를 제공하지 않습니다. "
        "PC 작업은 일반 대화에서 요청해 주세요."
    ),
    "model_without_tools": (
        "이번 답변에 선택된 모델 경로에는 PC 도구 호출 기능이 없습니다. "
        "PC 도구를 지원하는 모델로 전환해 요청해 주세요."
    ),
    "model_excluded": (
        "이번 답변의 모델은 PC 도구 제공 대상에서 제외되어 있습니다. "
        "다른 PC 도구 지원 모델을 선택해 주세요."
    ),
    "selected_device_unconfirmed": (
        "선택된 PC가 이번 요청의 실행 대상으로 확인되지 않았습니다. "
        "연결된 PC 목록에서 본인 PC를 다시 선택해 주세요."
    ),
    "pc_not_verified": (
        "이 계정의 PC 실행 연결을 서버에서 확인하지 못했습니다. "
        "내 컴퓨터(Claw)의 연결 상태를 확인하고 필요하면 다시 로그인해 주세요."
    ),
}


def orchestration_pc_omission_reason(closed_code: Any) -> str | None:
    """Translate the existing server PC-lane closure into a user-safe cause."""
    if closed_code in ("selection_unconfirmed", "requested_device_mismatch"):
        return "selected_device_unconfirmed"
    if (
        isinstance(closed_code, str)
        and (
            closed_code in (
                "session_unresolved", "selection_unreadable",
                "device_identity_invalid", "mesh_grant_unavailable",
                "authority_unreadable",
            )
            or closed_code.startswith("tool_unavailable_")
        )
    ):
        return "pc_not_verified"
    return None


def pc_turn_note(
    pc_tools: Any, *, pc_connected: bool = False,
    omitted_reason: str | None = None,
) -> str:
    """Present the actual exclusion reason, not a generic connection guess."""

    if pc_tools:
        return PC_TOOLS_PRESENT_NOTE
    base_note = PC_TOOLS_CONNECTED_NOTE if pc_connected else PC_TOOLS_ABSENT_NOTE
    message = PC_TOOL_OMISSION_MESSAGES.get(omitted_reason)
    if message:
        # Keep #7165's verified connection truth even when the route cannot
        # offer tools. The omission reason is additive, not a replacement for
        # the independent PC connection verdict.
        return f"{base_note}\n[PC 도구 미제공: {omitted_reason}] {message}"
    return base_note


#: Presentation-only trigger for the PC sentence. It never opens the PC lane or
#: a tool: it only decides whether a turn that talks about the computer should
#: receive the PC sentence (#7165). The wording itself is chosen by the offered
#: tools and the verified connection, never by this pattern.
_PC_MENTION = re.compile(
    r"(컴퓨터|내\s*PC|로컬\s*PC|\bpc\b|whoami|명령|실행해|드라이브|파일|폴더"
    r"|바탕화면|다운로드)",
    re.IGNORECASE,
)


#: Shell execution asks that need a PC even without an explicit "PC" word.
#: "Get-Date 실행해 줘" is the report's example.
_SHELL_EXEC_VERB = re.compile(r"(실행|돌려|구동|\brun\b|\bexecute\b)", re.IGNORECASE)
_SHELL_EXECUTABLE = re.compile(
    r"\b(?:whoami|hostname|ipconfig|ifconfig|powershell|pwsh|cmd(?:\.exe)?"
    r"|bash|Get-[A-Za-z]+|Set-[A-Za-z]+|New-[A-Za-z]+|Remove-[A-Za-z]+"
    r"|Start-[A-Za-z]+|Stop-[A-Za-z]+|Test-[A-Za-z]+|Invoke-[A-Za-z]+)\b",
    re.IGNORECASE,
)
_COMMAND_WORD = re.compile(
    r"(명령어?|셸|\bshell\b|스크립트|\bscript\b|파워셸|\bterminal\b|터미널)", re.IGNORECASE,
)
_BACKTICK_SPAN = re.compile(r"`([^`\n]+)`")
_BACKTICK_SHELL_HINT = re.compile(
    r"(?:\b(?:whoami|hostname|ipconfig|ifconfig|powershell|pwsh|cmd|bash"
    r"|dir|ls|cd|pwd|cat|echo|mkdir|rm|cp|mv|git|python|node|npm"
    r"|Get-[A-Za-z]+|Set-[A-Za-z]+|New-[A-Za-z]+|Remove-[A-Za-z]+"
    r"|Start-[A-Za-z]+|Stop-[A-Za-z]+|Test-[A-Za-z]+|Invoke-[A-Za-z]+)\b"
    r"|[\w.-]+\.(?:ps1|bat|cmd|sh|exe))",
    re.IGNORECASE,
)
#: A request clearly points at the owner's PC only with a local/possessive
#: marker or a locative particle ("내 PC", "내 컴퓨터", "PC에서", "PC에").
#: Bare file/drive words ("파일 목록", "드라이브에서 찾아줘") are not enough.
_PC_TARGET = re.compile(
    r"(내\s*PC|내PC|내\s*컴퓨터|로컬\s*PC|로컬\s*컴퓨터"
    r"|\bmy\s+(?:pc|computer)\b|\bthis\s+(?:pc|computer)\b|\blocal\s+(?:pc|computer)\b"
    r"|(?<![A-Za-z])PC\s*(?:에서|에|로|의|가|를|는)"
    r"|컴퓨터\s*(?:에서|에|로|의|가|를|는)"
    r"|바탕화면|\bdesktop\b|[A-Za-z]:\\)",
    re.IGNORECASE,
)
_PC_REQUEST_VERB = re.compile(
    r"(목록|나열|리스트|보여|찾아|검색|열어|열람|확인|읽어|조회|실행|돌려|구동"
    r"|저장|써\s*줘|작성|고쳐|수정|바꿔|삭제|지워|이동|옮겨|설치|상태|알려|다운로드|업로드"
    r"|\b(?:list|show|open|find|search|read|display|browse|run|execute|save"
    r"|write|edit|delete|remove|status|check|install|download|upload)\b)",
    re.IGNORECASE,
)


def pc_request_requires_pc(
    user_text: Any, *, named_device: bool = False, requested_device: bool = False,
) -> bool:
    """Whether this turn clearly asks for work on the owner's PC.

    Only a clear PC target (``내 PC``/``내 컴퓨터``/``PC에서`` etc. plus a
    request verb), a known shell executable with an execution verb, or a
    backtick shell command qualifies. A browser device hint or a bare file/
    drive word never qualifies on its own.
    """

    del named_device, requested_device
    if not isinstance(user_text, str) or not user_text.strip():
        return False
    from .chat_connector_tools import google_connector_intent

    if google_connector_intent(user_text):
        return False
    has_pc_target = bool(_PC_TARGET.search(user_text))
    has_exec_verb = bool(_SHELL_EXEC_VERB.search(user_text))
    for span in _BACKTICK_SPAN.findall(user_text):
        if _BACKTICK_SHELL_HINT.search(span):
            return True
    if _BACKTICK_SPAN.search(user_text) and (has_pc_target or has_exec_verb):
        return True
    if _SHELL_EXECUTABLE.search(user_text) and has_exec_verb:
        return True
    if _COMMAND_WORD.search(user_text) and has_exec_verb:
        return True
    if has_pc_target and _PC_REQUEST_VERB.search(user_text):
        return True
    from .chat_pc_command import chat_pc_command_for_turn

    return chat_pc_command_for_turn(user_text) is not None


def pc_note_applies(user_text: Any, pc_tools: Any) -> bool:
    """Whether this turn should carry the PC sentence at all."""

    if pc_tools:
        return True
    if isinstance(user_text, str) and user_text:
        from .chat_connector_tools import google_connector_intent

        if google_connector_intent(user_text):
            return False
    return isinstance(user_text, str) and bool(_PC_MENTION.search(user_text))
