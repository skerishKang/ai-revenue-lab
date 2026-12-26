"""B62 browser native model intake, distinct from bounded saved previews (#4379)."""
from __future__ import annotations

# #8060: shipped reads live in _support; assertions stay here.
from _support.final_share_source import locale_source, read

from pathlib import Path

import pytest

from app.history import MAX_HISTORY_MESSAGE_CHARS, _bounded_text
from app.request_contract import BrowserRequestError, MAX_BROWSER_BODY_BYTES
from _support.read_input import validate_payload


ROOT = Path(__file__).resolve().parents[1]


def test_browser_contract_forwards_messages_past_old_count_and_character_caps():
    long_text = "긴 입력 " * 10_000 + "끝"
    messages = [{"role": "user" if i % 2 == 0 else "assistant", "content": f"turn-{i}"} for i in range(40)]
    messages.append({"role": "user", "content": long_text})
    validated, *_ = validate_payload({"messages": messages})
    assert validated == messages
    assert len(validated) == 41
    assert validated[-1]["content"] == long_text
    # #4379: the browser request carries no PADIEM byte total.
    assert MAX_BROWSER_BODY_BYTES is None


def test_browser_contract_retains_role_field_and_empty_message_guards():
    for messages in ([], [{"role": "tool", "content": "unsafe"}], [{"role": "user", "content": ""}], [{"role": "user", "content": "x", "extra": "unsafe"}]):
        with pytest.raises(BrowserRequestError):
            validate_payload({"messages": messages})


def test_persisted_history_is_transparently_marked_as_preview():
    original = "전사 " * 10_000 + "끝"
    preview = _bounded_text(original, "user_text")
    assert len(preview) <= MAX_HISTORY_MESSAGE_CHARS
    assert preview.startswith(original[:100])
    assert "\n[저장 미리보기:" in preview
    assert _bounded_text("short", "user_text") == "short"


def test_chat_and_manual_claw_ui_have_no_independent_pilot_textarea_cap():
    html = read(ROOT / "static" / "index.html")
    app_js = read(ROOT / "static" / "app.js")
    claw_status_js = read(ROOT / "static" / "chat-claw-status-module.js")
    ui_js = app_js + claw_status_js
    composer = html.split('id="messageInput"', 1)[1].split("</textarea>", 1)[0]
    assert "maxlength=" not in composer
    assert 'input.removeAttribute("maxlength");' in ui_js
    assert 'input.setAttribute("maxlength", "8000");' not in ui_js
    # Manual Claw tool requests are validated by the server-side executable
    # P01 task contract, never by an outdated 4k browser cap.
    assert 'input.setAttribute("maxlength", "4000");' not in ui_js
    assert "body.length > 4000" not in ui_js
