"""Own-PC pages through the Engine, and a connector too old to open them."""
import json

import pytest

from app.claw_pc_query_step_driver import ActionGuardedPCQueryStepDriver
from app.pc_browser_execution import browser_pending_question, browser_step_question
from tests.test_pc_browser_execution_3782 import BrowserPC, URL, make, scope, user  # noqa: F401
from tests.test_pc_browser_failed_step_261202 import FailedStepPC, gateway_answer, refusal

OWN = "http://127.0.0.1:9082/docs"


@pytest.mark.asyncio
async def test_own_pc_page_opens_and_is_the_next_page(scope):
    pc = BrowserPC(mutate=lambda result: result.update(url=OWN))
    result = await make(pc, "browser_open")({"url": OWN})
    assert result["execution_confirmed"] is True and scope["browser_url"] == OWN
    assert gateway_answer(result)["browser_context"] == {"url": OWN}
    await make(pc, "browser_read")({})
    assert [p["page_url"] for p in pc.calls if p["mode"] == "dispatch"] == [None, OWN]


@pytest.mark.asyncio
async def test_public_start_never_continues_inside_this_pc(scope):
    result = await make(BrowserPC(mutate=lambda r: r.update(url=OWN)), "browser_open")({"url": URL})
    assert result["execution_confirmed"] is False and "browser_url" not in scope


@pytest.mark.asyncio
async def test_old_connector_is_named_and_updating_it_is_asked_for(scope):
    pc = FailedStepPC(refusal("browser_url_rejected"))
    result = await make(pc, "browser_open")({"url": OWN})
    answer = gateway_answer(result)
    assert answer["status"] == "unavailable" and answer["code"] == "browser_helper_update_required"
    assert "연결 프로그램을 업데이트" in answer["answer"]
    assert [p["mode"] for p in pc.calls].count("dispatch") == 1
    driver = object.__new__(ActionGuardedPCQueryStepDriver)
    seen = {}
    driver._finish = lambda text, outcome, reason=None: seen.update(text=text, outcome=outcome, reason=reason)
    driver._completed_browser_answer("열었습니다.", [{"tool_id": "claw.pc.browser_open", "output": result}])
    assert seen["outcome"] == "failed" and seen["reason"] == "browser_helper_outdated"
    assert "연결 프로그램을 업데이트" in seen["text"]


@pytest.mark.asyncio
@pytest.mark.parametrize("code,url", [
    ("browser_url_rejected", URL), ("browser_unavailable", OWN), ("browser_landing_rejected", OWN),
])
async def test_other_refusals_keep_their_own_reason(scope, code, url):
    result = await make(FailedStepPC(refusal(code)), "browser_open")({"url": url})
    assert gateway_answer(result)["code"] == code


def test_refused_link_says_why_instead_of_asking_to_check_again():
    row = {"tool_id": "claw.pc.browser_act", "output": {"action_verification": {
        "status": "unavailable", "reason": "browser_url_rejected"}}}
    assert "PC 안 주소로 넘어가는 것은 막습니다" in browser_pending_question([row])
    row["output"]["action_verification"]["reason"] = "browser_internal_error"
    assert "다시 확인할까요?" in browser_pending_question([row])


def test_chat_opens_an_own_pc_page_only_when_the_member_names_it(scope):
    ask = lambda speech, url=OWN: browser_step_question(  # noqa: E731
        "claw.pc.browser_open", {"url": url}, records=[user(speech)], state=scope)
    assert ask("http://127.0.0.1:9082/docs 열어 줘") is None
    assert ask("이 자료를 요약해 줘")
    assert ask("http://127.0.0.1:9082/docs 열어 줘", "http://127.0.0.1:9083/")
    assert "공개 주소나 이 PC 안 주소" in ask("공유기 열어 줘", "http://192.168.0.1/")
    assert json.dumps(ask("열어 줘"), ensure_ascii=False)
