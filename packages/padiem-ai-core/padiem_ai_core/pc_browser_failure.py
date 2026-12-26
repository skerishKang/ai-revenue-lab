"""Name where a PC browser step stopped and why, instead of one generic answer.

A browser step passes the server's own checks, the dispatch into the PC queue,
the PC console, the browser child on the PC and the stored result. When it does
not complete, the caller receives the place (``stage``) and the closed reason
(``code``), so "not installed on this PC" never reads like "no result yet".
"""
from __future__ import annotations

from collections.abc import Mapping
import json
import re

from .pc_browser_url import is_own_pc_url

#: The PC could not run the browser child. The console command that starts the
#: child names these itself when the child gives no answer of its own.
BROWSER_RUNTIME_CODES = frozenset({
    # The console could not join the Windows Job that contains the browser child.
    "browser_job_unavailable",
    # No Python for the account the PC console runs as.
    "browser_runtime_missing",
    # Python was found, but the browser child module cannot be imported.
    "browser_child_missing",
    # The child module imports, but the step ended without its JSON answer.
    "browser_child_no_answer",
    "browser_child_bundle_invalid",
    "browser_child_execution_failed",
    "browser_child_timeout",
})

#: The browser child's own closed refusal codes (kagent.pc_browser_tools).
BROWSER_CHILD_CODES = frozenset({
    "browser_unavailable", "browser_not_running", "browser_url_rejected",
    "browser_target_not_found", "browser_target_ambiguous",
    "browser_confirmation_required", "browser_action_unsupported",
    "browser_internal_error",
    # A page on this PC led to an address the PC browser does not open.
    "browser_landing_rejected",
})

#: The PC's connector predates own-PC addresses, so it refused one.
BROWSER_HELPER_OUTDATED = "browser_helper_update_required"
#: Refusals whose own sentence says more than "the result is unknown".
BROWSER_ADDRESS_CODES = frozenset({
    "browser_url_rejected", "browser_landing_rejected", BROWSER_HELPER_OUTDATED,
})

#: The browser handler's internal step names, as the caller should read them.
_STAGES = {
    "before_dispatch": "server",
    "dispatch": "dispatch",
    "command_status": "pc_command",
    "pc_result": "pc_browser",
    "result": "result",
    "receipt_parse": "result",
    "postcondition": "postcondition",
}

_CODE_ANSWERS = {
    "browser_job_unavailable": "PC에서 브라우저 작업을 안전하게 종료할 수 있는 실행 환경을 준비하지 못해 시작하지 않았습니다.",
    "browser_runtime_missing": "이 PC에는 브라우저 작업을 실행할 Python이 없어 브라우저 도구가 준비되지 않았습니다.",
    "browser_child_missing": "이 PC에는 브라우저 작업 구성요소가 설치되어 있지 않아 브라우저 도구가 준비되지 않았습니다.",
    "browser_child_no_answer": "PC의 브라우저 작업 구성요소가 답을 내지 못하고 끝났습니다.",
    "browser_child_bundle_invalid": "PC에 설치된 브라우저 작업 구성요소를 검증할 수 없습니다.",
    "browser_child_execution_failed": "PC에서 브라우저 작업 구성요소를 실행하거나 응답을 읽지 못했습니다.",
    "browser_child_timeout": "PC의 브라우저 작업 구성요소가 제한 시간 안에 응답하지 않았습니다.",
    "browser_unavailable": "PC에서 작업용 브라우저를 시작하지 못했습니다. Chrome 또는 Edge와 Node.js가 필요합니다.",
    "browser_not_running": "열려 있는 웹페이지가 없습니다. 먼저 페이지를 열어 주세요.",
    "browser_url_rejected": (
        "PC가 이 주소를 열지 않았습니다. 공개 웹페이지와 이 PC 안 주소(localhost, 127.0.0.1, ::1)만 열 수 있고, "
        "공개 웹페이지에서 PC 안 주소로 넘어가는 것은 막습니다. PC 안 주소를 직접 열었는데 이 글이 나오면 "
        "PC의 연결 프로그램을 업데이트해 주세요."),
    "browser_landing_rejected": (
        "PC 안 페이지가 열 수 없는 주소로 이어져 멈췄습니다. "
        "공개 웹페이지와 이 PC 안 주소(localhost, 127.0.0.1, ::1)만 열 수 있습니다."),
    BROWSER_HELPER_OUTDATED: (
        "이 PC의 연결 프로그램이 옛 버전이라 PC 안 주소(localhost, 127.0.0.1, ::1)를 열지 못합니다. "
        "PC의 연결 프로그램을 업데이트한 뒤 다시 시도해 주세요."),
    "browser_target_not_found": "페이지에서 지정한 항목을 찾지 못했습니다.",
    "browser_target_ambiguous": "페이지에서 지정한 항목이 여러 개라 하나를 고르지 못했습니다.",
    "browser_action_unsupported": "지원하지 않는 브라우저 동작입니다.",
    "browser_internal_error": "PC의 브라우저 작업이 내부 오류로 끝났습니다.",
    "browser_command_status_timeout": "PC의 작업 상태를 기다리는 시간이 지났습니다.",
    "pc_browser_unconfigured": "서버의 PC 브라우저 연결이 설정되어 있지 않습니다.",
    "pc_browser_scope_required": "이 요청에는 PC 브라우저 작업 권한이 없습니다.",
    "oracle_mesh_unconfigured": "서버의 PC 연결이 설정되어 있지 않습니다.",
    "oracle_mesh_command_unverified": "이 PC에 작업을 보낼 권한을 확인하지 못했습니다.",
    "pc_scope_denied": "이 PC 작업은 허용된 범위 밖입니다.",
}

_STAGE_ANSWERS = {
    "server": "서버에서 브라우저 작업을 시작하지 못했습니다.",
    "dispatch": "PC 작업을 만들지 못했습니다.",
    "pc_command": "PC에서 작업이 끝까지 실행되지 않았거나 그 상태를 확인하지 못했습니다.",
    "pc_browser": "PC의 브라우저 작업이 실패했습니다.",
    "result": "PC 작업 결과를 읽지 못했습니다.",
}


def browser_failure_stage(step, code=None) -> str:
    """The place a browser step stopped, from the handler step and the code."""
    if code in BROWSER_RUNTIME_CODES:
        return "pc_runtime"
    return _STAGES.get(step, "server") if isinstance(step, str) else "server"


def browser_failure_answer(code=None, stage=None) -> str | None:
    """A plain answer for the caller, or None to keep the generic one."""
    if isinstance(code, str) and code in _CODE_ANSWERS:
        return _CODE_ANSWERS[code]
    return _STAGE_ANSWERS.get(stage) if isinstance(stage, str) else None


def refused_step_code(code, start_url):
    """Name an outdated connector instead of blaming the address it refused.

    A current connector opens every own-PC address the server lets through, so
    ``browser_url_rejected`` for a step that started on one comes only from a
    connector that does not know own-PC addresses yet.
    """
    return BROWSER_HELPER_OUTDATED if code == "browser_url_rejected" and is_own_pc_url(start_url) else code


_TERMINATION = re.compile(r"[a-z][a-z0-9_]{1,40}\Z")


def failed_command_code(termination) -> str:
    """A failed step the PC console did not finish names how it ended."""
    if isinstance(termination, str) and termination != "exited" and _TERMINATION.fullmatch(termination):
        return "pc_command_" + termination
    return "browser_result_unavailable"


def failed_browser_step_code(final, *, dispatch_id, run_id, text) -> str:
    """The reason a browser step that ended with a non-zero exit gave.

    The child answers a refusal with exit code 1, so the queue records the step
    as failed. Its JSON answer is still the PC's own reason. A success answer
    beside a failed exit is never read as a success.
    """
    if (not isinstance(final, Mapping) or final.get("dispatch_id") != dispatch_id
            or final.get("run_id") != run_id or final.get("kind") != "command"
            or final.get("termination") != "exited"
            or type(final.get("exit_code")) is not int or final["exit_code"] == 0):
        return "browser_result_unavailable"
    try:
        receipt = json.loads(text) if isinstance(text, str) else None
    except ValueError:
        receipt = None
    if not isinstance(receipt, Mapping):
        return "browser_child_no_answer"
    if receipt.get("ok") is True or receipt.get("ok") == "true":
        return "browser_result_unavailable"
    code = receipt.get("code")
    if code in BROWSER_RUNTIME_CODES or code in BROWSER_CHILD_CODES:
        return code
    # Same reading as an immediate refusal with an unknown code.
    return "browser_unavailable"


__all__ = [
    "BROWSER_ADDRESS_CODES",
    "BROWSER_CHILD_CODES",
    "BROWSER_HELPER_OUTDATED",
    "BROWSER_RUNTIME_CODES",
    "browser_failure_answer",
    "browser_failure_stage",
    "failed_browser_step_code",
    "failed_command_code",
    "refused_step_code",
]
