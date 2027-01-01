"""Say why a PC job did not run, when the reason is not a permission.

The Engine sends the closed reason code beside the outcome and Chat looks the
sentence up here, so a model's own wording is never shown as the reason.
"""
from __future__ import annotations

from .pc_action_verification import (
    PC_ACCESS_DENIED_ANSWER, PC_READ_CHANGED_ANSWER, PC_READ_DENIED_ANSWER, PC_RECYCLE_UNAVAILABLE_ANSWER,
)

PC_WORK_FAILURE_ANSWERS = {
    "path_not_found": "그 경로를 찾지 못했어요. 파일이나 폴더의 이름과 위치를 확인해 주세요.",
    "parent_missing": "저장할 폴더를 찾지 못했어요. 폴더 이름과 위치를 확인해 주세요.",
    "access_denied": PC_ACCESS_DENIED_ANSWER,
    "recycle_unavailable": PC_RECYCLE_UNAVAILABLE_ANSWER,
    "read_denied": PC_READ_DENIED_ANSWER,
    "read_changed": PC_READ_CHANGED_ANSWER,
    "arguments_invalid": "파일 이름이나 위치가 올바르지 않아 실행하지 못했어요. 파일 이름과 위치를 다시 알려 주세요.",
    "search_invalid": "찾을 말이 올바르지 않아 검색하지 못했어요. 찾을 이름이나 내용을 다시 알려 주세요.",
    "root_unavailable": "연결된 PC의 폴더 정보를 읽지 못했어요. PC 연결을 확인해 주세요.",
    "browser_unconfigured": "서버의 PC 브라우저 연결이 설정되어 있지 않아 실행하지 못했어요.",
    "browser_helper_outdated": (
        "이 PC의 연결 프로그램이 옛 버전이라 PC 안 주소를 열지 못했어요. "
        "PC의 연결 프로그램을 업데이트한 뒤 다시 시도해 주세요."),
    "change_incomplete": "PC 작업이 요청대로 끝나지 않았어요. 파일 상태를 확인해 주세요.",
    "result_unverified": "PC 작업의 결과를 확인하지 못했어요. 실제로 됐는지 파일을 확인해 주세요.",
    "step_invalid": "PC에서 할 작업을 정하지 못해 실행하지 못했어요. 원하는 작업을 다시 알려 주세요.",
    "format_unsupported": "PDF, 한글(.hwp, .hwpx), 파워포인트(.pptx) 파일은 만들 수 없어요. 워드 문서(.docx)로 저장해 주세요.",
    "xlsx_table_missing": "엑셀로 저장할 마크다운 표가 없어 저장하지 않았어요. 표를 |로 칸을 나눠 다시 적어 주세요.",
    "xlsx_table_invalid": "마크다운 표 모양이 올바르지 않아 저장하지 않았어요. 머리글과 구분선, 행마다 같은 칸 수로 다시 적어 주세요.",
    "xlsx_append_invalid": "엑셀(.xlsx) 파일은 덧붙이기로 저장할 수 없어요. 표 전체를 새로 저장해 주세요.",
    "docx_append_invalid": "워드(.docx) 파일은 덧붙이기로 저장할 수 없어요. 문서 전체를 새로 저장해 주세요.",
}

_STAGE_REASONS = {
    "pc_path_not_found": "path_not_found",
    "pc_file_not_found": "path_not_found",
    "pc_write_parent_missing": "parent_missing",
    "pc_write_access_denied": "access_denied",
    "pc_file_access_denied": "read_denied",
    "pc_file_changed_during_read": "read_changed",
    "pc_chunk_access_denied": "read_denied",
    "pc_chunk_source_changed": "read_changed",
    "pc_write_recycle_unavailable": "recycle_unavailable",
    "pc_file_arguments_invalid": "arguments_invalid",
    "pc_file_format_unsupported": "format_unsupported",
    "pc_xlsx_table_missing": "xlsx_table_missing",
    "pc_xlsx_table_invalid": "xlsx_table_invalid",
    "pc_xlsx_append_invalid": "xlsx_append_invalid",
    "pc_docx_append_invalid": "docx_append_invalid",
    "pc_chunk_arguments_invalid": "arguments_invalid",
    "pc_files_call_invalid": "arguments_invalid",
    "pc_files_search_invalid": "search_invalid",
    "pc_files_root_unavailable": "root_unavailable",
    "pc_browser_unconfigured": "browser_unconfigured",
    "browser_helper_update_required": "browser_helper_outdated",
}


def pc_work_failure_reason(*stages: object) -> str | None:
    """The first known reason among the closed stage codes, or None."""
    for stage in stages:
        reason = _STAGE_REASONS.get(stage) if isinstance(stage, str) else None
        if reason is not None:
            return reason
    return None


def pc_work_failure_answer(reason: object) -> str | None:
    return PC_WORK_FAILURE_ANSWERS.get(reason) if isinstance(reason, str) else None


__all__ = ["PC_WORK_FAILURE_ANSWERS", "pc_work_failure_answer", "pc_work_failure_reason"]
