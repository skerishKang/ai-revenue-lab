"""#9925 후속: 실사용 점검의 실패 기록에 받은 HTTP 상태를 함께 남긴다.

판정 기준은 바꾸지 않는다. chat_turn 은 상태+정제된 오류 코드를, browser_chat 은
답 요청의 마지막 HTTP 상태 접미사를 실패 코드에 붙인다. 답 본문 전체나 값은
기록하지 않고, 통과 기록도 그대로 둔다.

실행:
    python -m pytest .github/tests/test_daily_usage_http_status_261214.py -q
"""
from __future__ import annotations

import importlib.util
import sys
from types import SimpleNamespace

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1] / "scripts"))
from b62_live_long_context_canary import error_code  # noqa: E402

HERE = __import__("pathlib").Path(__file__).resolve().parent


def _load_fresh_smoke():
    spec = importlib.util.spec_from_file_location(
        "post_deploy_real_chat_smoke",
        HERE.parent / "scripts" / "post_deploy_real_chat_smoke.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def _load_daily_module():
    sys.modules["post_deploy_real_chat_smoke"] = _load_fresh_smoke()
    spec = importlib.util.spec_from_file_location(
        "daily_real_usage_check", HERE.parent / "scripts" / "daily_real_usage_check.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def _load_browser_module():
    spec = importlib.util.spec_from_file_location(
        "daily_usage_browser_checks",
        HERE.parent / "scripts" / "daily_usage_browser_checks.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


# --- chat_turn (API 흐름) ----------------------------------------------------

def _stream_of(reply):
    """흐르는 답 하나. 글자는 조각으로만 건네고 기록에는 싣지 않는다(실제 읽는 쪽과 같다)."""
    status, body, _cookie = reply
    text = body.get("answer", "")

    def call(_opener, path, *, payload, timeout, cookie, on_delta):
        assert (path, cookie) == ("/api/chat/stream", "cookie")
        for piece in (text[:4], text[4:]):
            if piece:
                on_delta(piece)
        return {"status": status, "answer_chars": len(text), "done": bool(text),
                "conversation_id": None, "unfinished_code": None,
                "error_code": error_code(body) if "error" in body else None}

    return call


def _run_chat_turn(monkeypatch, reply):
    mod = _load_daily_module()
    monkeypatch.setattr(mod, "_login", lambda opener: "cookie")
    monkeypatch.setattr(mod, "bounded_stream_call", _stream_of(reply))
    flow = mod.Flow("chat_turn")
    mod.flow_chat_turn(flow, object())
    return flow


def test_chat_turn_failure_records_http_status_and_sanitized_code(monkeypatch):
    flow = _run_chat_turn(monkeypatch, (503, {"error": {"code": "Not A Code"}}, None))
    assert flow.verdict == "FAIL"
    assert flow.code == "http_503_no_safe_error_code"


def test_chat_turn_error_payload_on_200_records_status(monkeypatch):
    flow = _run_chat_turn(
        monkeypatch, (200, {"error": {"code": "upstream_error"}}, None))
    assert flow.verdict == "FAIL"
    assert flow.code == "http_200_upstream_error"


def test_chat_turn_pass_record_is_unchanged(monkeypatch):
    flow = _run_chat_turn(
        monkeypatch, (200, {"answer": "정상 작동 확인 답변입니다"}, None))
    assert flow.verdict == "PASS"
    assert flow.code == "none"
    assert flow.head == "정상 작동 확인 답"


# --- browser_chat (브라우저 흐름) ---------------------------------------------

def test_browser_response_capture_keeps_only_chat_request_statuses():
    mod = _load_browser_module()
    handlers = {}

    class FakePage:
        def on(self, event, handler):
            handlers[event] = handler

    sink: list[int] = []
    mod._response_events(FakePage(), sink)
    handler = handlers["response"]
    handler(SimpleNamespace(url="https://chat.padiem.net/api/orchestration", status=503))
    handler(SimpleNamespace(url="https://chat.padiem.net/static/app.js?v=1", status=404))
    handler(SimpleNamespace(url="https://chat.padiem.net/api/chat/stream", status=200))
    handler(SimpleNamespace(url=None, status=500))
    assert sink == [503, 200]


def test_browser_fail_record_gains_http_suffix_only_on_failure():
    mod = _load_browser_module()

    failed = mod.BrowserFlowResult("browser_chat")
    failed.fail("answer_is_error_text")
    mod.record_http_status(failed, [503])
    assert failed.verdict == "FAIL"
    assert failed.code == "answer_is_error_text_http_503"
    # 두 번 붙이지 않는다.
    mod.record_http_status(failed, [500])
    assert failed.code == "answer_is_error_text_http_503"

    passed = mod.BrowserFlowResult("browser_chat")
    passed.pass_("정상 답변의 앞부분입니다", "none")
    mod.record_http_status(passed, [503])
    assert passed.verdict == "PASS"
    assert passed.code == "none"

    no_status = mod.BrowserFlowResult("browser_chat")
    no_status.fail("answer_is_error_text")
    mod.record_http_status(no_status, [])
    assert no_status.code == "answer_is_error_text"
