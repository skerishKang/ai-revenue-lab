"""#261202: a result that could not be read back is not reported as a denial.

The journal showed pc_files_denied for calls that were never refused: Chat answered 503 because the
stored original (or the output store) could not be read in time, and every Chat code outside the
reviewed table fell to the default stage. These codes now name the result lookup stage; an
unreviewed code still collapses to pc_files_denied and no downstream text is ever kept.
"""
import asyncio
import json
from types import SimpleNamespace

import pytest

from app.claw_pc_query_step_driver import _PC_RESULT_LOOKUP_STAGES, _pc_refusal_hint, _signed_files_call
from padiem_ai_core.tool_runtime import ToolHandlerError


def _call(upstream_code, status):
    class Response:
        def __init__(self):
            self.status = status

        async def text(self):
            return json.dumps({"ok": False, "error": {
                "code": upstream_code, "message": "PRIVATE_TEXT_MUST_NOT_LEAK"}})

    class Service:
        async def fetch(self, js_object):
            return Response()

    with pytest.raises(ToolHandlerError) as caught:
        asyncio.run(_signed_files_call(
            service=Service(),
            request_factory=lambda url, **kwargs: SimpleNamespace(js_object={"body": kwargs["body"]}),
            secret="s" * 32,
            owner=("sub_" + "a" * 32, "run_261202", "b54-padiem-claw", "office-pc"),
            mode="result",
            payload={"dispatch_id": "dispatch_261202"},
        ))
    return caught.value


@pytest.mark.parametrize("status,upstream_code", [
    (503, "oracle_mesh_original_unavailable"),
    (404, "oracle_mesh_original_unavailable"),
    (503, "pc_output_store_unavailable"),
    (404, "pc_output_unavailable"),
])
def test_a_result_that_could_not_be_read_back_names_the_lookup_stage_not_a_denial(status, upstream_code):
    error = _call(upstream_code, status)
    assert error.code == "pc_files_output_missing"
    assert error.code in _PC_RESULT_LOOKUP_STAGES
    assert "경로 문제가 아닙니다" in _pc_refusal_hint(error.code)
    assert "PRIVATE_TEXT" not in str(error)


def test_an_unreviewed_code_still_collapses_to_the_denied_stage():
    assert _call("PRIVATE_DOWNSTREAM_ERROR_FROM_UNTRUSTED_SOURCE", 503).code == "pc_files_denied"
    assert _call("oracle_mesh_something_new", 403).code == "pc_files_denied"
