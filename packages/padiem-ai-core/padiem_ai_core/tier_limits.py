"""Product limits shared by applications. Pass the server's verified grade decision."""
from __future__ import annotations

from dataclasses import dataclass

from . import pc_tool_limits

#: ERP item-master pilot (#9101). Each is a member row value kept as it was; the
#: administrator row has no bound of ours. A column, a row or a block that the
#: receiving ERP cannot take is reported by that ERP, not cut here.
ITEM_MASTER_TEXT_CHARS_MEMBER = 500
ITEM_MASTER_CODE_CHARS_MEMBER = 64
ITEM_MASTER_PRICE_CHARS_MEMBER = 40
ITEM_MASTER_SOURCE_ROWS_MEMBER = 50_000
ITEM_MASTER_SOURCE_COLUMNS_MEMBER = 64
ITEM_MASTER_HEADER_SEARCH_ROWS_MEMBER = 12
ITEM_MASTER_DUPLICATE_BLOCK_SIZE_MEMBER = 400

#: Designer preview app (#9101). Each is a member row value kept as it was; the
#: administrator row has no bound of ours. A model route or provider that cannot
#: take a request or an answer reports that itself; it is not cut here.
DESIGNER_MODEL_REQUEST_SECONDS_MEMBER = 120
DESIGNER_GENERATED_HTML_CHARS_MEMBER = 200_000
DESIGNER_GENERATED_CSS_CHARS_MEMBER = 120_000
DESIGNER_GENERATED_JS_CHARS_MEMBER = 120_000
DESIGNER_PROMPT_CHARS_MEMBER = 8_000
DESIGNER_STATE_VALUE_CHARS_MEMBER = 4_000
DESIGNER_STATE_VALUES_MEMBER = 200

#: #9098 judgment A. A member usage allowance; the administrator row has no
#: bound of ours. A receiving side that cannot take the work refuses it there,
#: never by a number invented here.
SCAN_DAILY_PAGES_MEMBER = 20
OFFICE_CHOOSER_FILE_BYTES_MEMBER = 10 * 1024 * 1024
CASE_FOLDER_REVIEW_PAGES_MEMBER = 80
#: #9097: the connector read's JSON as model context. The member row keeps the cut
#: that has always been there; the administrator row has no cut of ours, and an
#: over-long context is refused by the model, which reports it as its own error.
CONNECTOR_RESULT_CONTEXT_CHARS_MEMBER = 24_000
#: #9097: one pilot (BYOK gateway) request's text total across its parts. The pilot has
#: no administrator route, so the member value is the one every caller gets.
MULTIMODAL_TEXT_CHARS_MEMBER = 32_000


@dataclass(frozen=True)
class TierLimits:
    custom_answer_chars: int | None
    custom_model_count: int | None
    custom_request_seconds: float | None
    item_master_text_chars: int | None
    item_master_code_chars: int | None
    item_master_price_chars: int | None
    item_master_source_rows: int | None
    item_master_source_columns: int | None
    item_master_header_search_rows: int | None
    item_master_duplicate_block_size: int | None
    designer_model_request_seconds: int | None
    designer_generated_html_chars: int | None
    designer_generated_css_chars: int | None
    designer_generated_js_chars: int | None
    designer_prompt_chars: int | None
    designer_state_value_chars: int | None
    designer_state_values: int | None
    chat_recent_conversations: int | None
    web_search_results: int | None
    grounded_sources: int | None
    research_queries: int | None
    research_planner_tokens: int | None
    research_sources: int | None
    research_page_fetches: int | None
    evidence_snippet_chars: int | None

    chat_search_query_chars: int | None
    chat_search_query_prescreen_chars: int | None
    chat_search_snippet_chars: int | None
    chat_search_results: int | None
    chat_search_scan_rows: int | None
    chat_recent_runs: int | None
    claw_handoff_trusted_request_chars: int | None
    document_jobs_page: int | None
    excel_review_sheets: int | None
    excel_goal_chars: int | None
    saved_output_list: int | None

    provider_first_byte_seconds: float | None = None
    provider_attempt_seconds: float | None = None
    provider_stream_first_token_seconds: float | None = None
    provider_idle_seconds: float | None = None
    provider_chain_seconds: float | None = None
    provider_write_seconds: float | None = None
    provider_pool_seconds: float | None = None
    scan_read_seconds: float | None = None
    scan_first_byte_seconds: float | None = None
    model_audit_page_rows: int | None = None
    ledger_page_rows: int | None = None
    ledger_default_page_rows: int | None = None
    custom_model_chars: int | None = None
    custom_endpoint_chars: int | None = None
    attachment_count: int | None = None
    attachment_count_ceiling: int | None = None
    image_name_chars: int | None = None
    model_ops_seconds: float | None = None
    slot_status_seconds: float | None = None
    catalog_models: int | None = None
    preview_targets: int | None = None
    util_quote_sender_chars: int | None = None
    meeting_drive_audio_bytes: int | None = None
    meeting_drive_text_bytes: int | None = None
    ui_automation_name_chars: int | None = None
    ui_automation_expression_chars: int | None = None
    ui_calendar_memo_chars: int | None = None
    ui_sidebar_search_chars: int | None = None
    ui_chat_message_chars: int | None = None
    local_task_result_chars: int | None = None
    scan_daily_pages: int | None = None
    office_chooser_file_bytes: int | None = None
    case_folder_review_pages: int | None = None
    connector_result_context_chars: int | None = None
    multimodal_text_chars: int | None = None



MEMBER_LIMITS = TierLimits(
    custom_answer_chars=200_000,
    custom_model_count=500,
    custom_request_seconds=120.0,
    item_master_text_chars=ITEM_MASTER_TEXT_CHARS_MEMBER,
    item_master_code_chars=ITEM_MASTER_CODE_CHARS_MEMBER,
    item_master_price_chars=ITEM_MASTER_PRICE_CHARS_MEMBER,
    item_master_source_rows=ITEM_MASTER_SOURCE_ROWS_MEMBER,
    item_master_source_columns=ITEM_MASTER_SOURCE_COLUMNS_MEMBER,
    item_master_header_search_rows=ITEM_MASTER_HEADER_SEARCH_ROWS_MEMBER,
    item_master_duplicate_block_size=ITEM_MASTER_DUPLICATE_BLOCK_SIZE_MEMBER,
    designer_model_request_seconds=DESIGNER_MODEL_REQUEST_SECONDS_MEMBER,
    designer_generated_html_chars=DESIGNER_GENERATED_HTML_CHARS_MEMBER,
    designer_generated_css_chars=DESIGNER_GENERATED_CSS_CHARS_MEMBER,
    designer_generated_js_chars=DESIGNER_GENERATED_JS_CHARS_MEMBER,
    designer_prompt_chars=DESIGNER_PROMPT_CHARS_MEMBER,
    designer_state_value_chars=DESIGNER_STATE_VALUE_CHARS_MEMBER,
    designer_state_values=DESIGNER_STATE_VALUES_MEMBER,
    chat_recent_conversations=30,
    web_search_results=5,
    grounded_sources=5,
    research_queries=3,
    research_planner_tokens=300,
    research_sources=10,
    research_page_fetches=3,
    evidence_snippet_chars=2_000,

    chat_search_query_chars=80,
    chat_search_query_prescreen_chars=320,
    chat_search_snippet_chars=120,
    chat_search_results=20,
    chat_search_scan_rows=2000,
    chat_recent_runs=30,
    claw_handoff_trusted_request_chars=32_000,
    document_jobs_page=50,
    excel_review_sheets=12,
    excel_goal_chars=500,
    saved_output_list=100,

    provider_first_byte_seconds=15.0, provider_attempt_seconds=40.0,
    provider_stream_first_token_seconds=120.0,  # tier-limit-keep: 3 받는 쪽 한계 — 관측 최대 50.2초의 약 2.4배
    provider_idle_seconds=30.0, provider_chain_seconds=55.0,
    provider_write_seconds=120.0, provider_pool_seconds=60.0,
    scan_read_seconds=120.0, scan_first_byte_seconds=60.0,
    ledger_page_rows=200, ledger_default_page_rows=50, model_audit_page_rows=50,
    custom_model_chars=200,
    custom_endpoint_chars=2048,
    attachment_count=5,
    attachment_count_ceiling=10,
    image_name_chars=120,
    catalog_models=256,
    preview_targets=20,
    util_quote_sender_chars=120,
    model_ops_seconds=20.0,
    slot_status_seconds=10.0,
    meeting_drive_audio_bytes=180 * 1024 * 1024,
    meeting_drive_text_bytes=10 * 1024 * 1024,
    ui_automation_name_chars=120,  # tier-limit-keep: 5 회원 자동화 제목
    ui_automation_expression_chars=120,  # tier-limit-keep: 5 회원 실행 조건
    ui_calendar_memo_chars=2000,  # tier-limit-keep: 5 회원 일정 메모
    ui_sidebar_search_chars=80,  # tier-limit-keep: 5 회원 검색어
    ui_chat_message_chars=8000,  # tier-limit-keep: 5 회원 대화 입력·저장 메시지(#9099, 관리자 행은 None)
    local_task_result_chars=1_000,  # tier-limit-keep: 5 회원 로컬 러너 결과 투영 메시지(#9098, 관리자 행은 None)
    scan_daily_pages=SCAN_DAILY_PAGES_MEMBER,
    office_chooser_file_bytes=OFFICE_CHOOSER_FILE_BYTES_MEMBER,
    case_folder_review_pages=CASE_FOLDER_REVIEW_PAGES_MEMBER,
    connector_result_context_chars=CONNECTOR_RESULT_CONTEXT_CHARS_MEMBER,
    multimodal_text_chars=MULTIMODAL_TEXT_CHARS_MEMBER,

)
ADMIN_LIMITS = TierLimits(
    custom_answer_chars=None,
    custom_model_count=None,
    custom_request_seconds=None,
    item_master_text_chars=None,
    item_master_code_chars=None,
    item_master_price_chars=None,
    item_master_source_rows=None,
    item_master_source_columns=None,
    item_master_header_search_rows=None,
    item_master_duplicate_block_size=None,
    designer_model_request_seconds=None,
    designer_generated_html_chars=None,
    designer_generated_css_chars=None,
    designer_generated_js_chars=None,
    designer_prompt_chars=None,
    designer_state_value_chars=None,
    designer_state_values=None,
    chat_recent_conversations=None,
    web_search_results=None,
    grounded_sources=None,
    research_queries=None,
    research_planner_tokens=None,
    research_sources=None,
    research_page_fetches=None,
    evidence_snippet_chars=None,
    chat_search_query_chars=None,
    chat_search_query_prescreen_chars=None,
    chat_search_snippet_chars=None,
    chat_search_results=None,
    chat_search_scan_rows=None,
    chat_recent_runs=None,
    claw_handoff_trusted_request_chars=None,
    document_jobs_page=None,
    excel_review_sheets=None,
    excel_goal_chars=None,
    saved_output_list=None,
    meeting_drive_audio_bytes=None,
    meeting_drive_text_bytes=None,
    local_task_result_chars=None,
    scan_daily_pages=None,
    office_chooser_file_bytes=None,
    case_folder_review_pages=None,
    connector_result_context_chars=None,
    multimodal_text_chars=None,
)


def for_pc_limits(verified: pc_tool_limits.PcToolLimits) -> TierLimits:
    """Project the existing verified row. An unknown row keeps member limits."""
    return ADMIN_LIMITS if verified is pc_tool_limits.ADMIN_LIMITS else MEMBER_LIMITS


def limits_for_admin(is_admin: bool) -> TierLimits:
    return for_pc_limits(pc_tool_limits.limits_for_admin(is_admin))
