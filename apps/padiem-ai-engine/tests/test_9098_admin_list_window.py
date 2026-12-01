"""#9098 PR 2: the list page's reply window follows the caller's grade.

A verified administrator has no reply window on a PC list page; a member keeps
the first-answer window, and the receipt of a page continues by its job id.
"""
from app import claw_pc_query_step_driver as driver
from kagent.pc_query_adapter import PC_QUERY_RUN_SCOPE


def test_admin_list_page_waits_without_a_reply_window():
    scope = PC_QUERY_RUN_SCOPE.set({"unbounded_wait": True})
    try:
        assert driver._pc_page_response_wait_seconds() is None
    finally:
        PC_QUERY_RUN_SCOPE.reset(scope)


def test_member_list_page_keeps_the_first_answer_window():
    scope = PC_QUERY_RUN_SCOPE.set({"unbounded_wait": False})
    try:
        assert driver._pc_page_response_wait_seconds() == 21.0
    finally:
        PC_QUERY_RUN_SCOPE.reset(scope)
