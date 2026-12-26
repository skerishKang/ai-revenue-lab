"""#261223: the voice modes read a finished answer aloud, once, and nothing else.

Every test drives the shipped page. The fake speech output records which text
was read, in which language and how many times.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import sync_playwright  # noqa: E402

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
from _support.voice_answer_page_261223 import serve, voice_page  # noqa: E402


@pytest.fixture(scope="module")
def site():
    with serve() as server:
        yield server


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as pw:
        instance = pw.chromium.launch(headless=True)
        try:
            yield instance
        finally:
            instance.close()


def test_a_streamed_answer_is_read_once_after_it_ends(browser, site):
    with voice_page(browser, site) as chat:
        chat.choose("tts")
        chat.open_mic()
        chat.hear("오늘 날씨 어때")
        chat.wait_turn(1)
        chat.frame("meta", {"stream": True})
        chat.stream("오늘은 맑고 ")
        chat.stream("조금 춥습니다.")
        chat.page.wait_for_timeout(200)
        assert chat.spoken() == [], "an unfinished answer or a progress line was read"
        chat.done()
        assert chat.spoken() == ["오늘은 맑고 조금 춥습니다."]
        chat.finish_speech()
        chat.page.wait_for_timeout(200)
        assert chat.spoken() == ["오늘은 맑고 조금 춥습니다."]


def test_the_same_words_in_two_answers_are_read_twice(browser, site):
    with voice_page(browser, site) as chat:
        chat.choose("tts")
        for number, question in enumerate(("첫 질문", "다른 질문"), start=1):
            chat.type_and_send(question)
            chat.wait_turn(number)
            chat.answer("네, 맞습니다.")
            assert chat.spoken() == ["네, 맞습니다."] * number
            chat.finish_speech()


def test_a_stopped_answer_and_a_failed_answer_stay_silent(browser, site):
    with voice_page(browser, site) as chat:
        chat.choose("tts")
        chat.type_and_send("멈출 질문")
        chat.wait_turn(1)
        chat.frame("meta", {"stream": True})
        chat.stream("도중까지 나온 답")
        chat.page.click("#cancelStreamButton")
        chat.settled()
        chat.type_and_send("실패할 질문")
        chat.wait_turn(2)
        chat.answer("답을 만들지 못했습니다.", turn_status="failed", error_code="model_stalled")
        assert chat.spoken() == []
        chat.type_and_send("다시 질문")
        chat.wait_turn(3)
        chat.answer("이번에는 답합니다.")
        assert chat.spoken() == ["이번에는 답합니다."]


def test_old_answers_are_not_read(browser, site):
    with voice_page(browser, site) as chat:
        chat.type_and_send("켜기 전 질문")
        chat.wait_turn(1)
        chat.frame("meta", {"stream": True})
        chat.stream("켜기 전에 시작한 답입니다.")
        chat.choose("tts")
        chat.done()
        assert chat.spoken() == []
        chat.type_and_send("켠 뒤 질문")
        chat.wait_turn(2)
        chat.answer("켠 뒤의 답입니다.")
        assert chat.spoken() == ["켠 뒤의 답입니다."]
        chat.finish_speech()
        chat.page.get_by_text("저장된 대화", exact=True).first.click()
        chat.page.wait_for_function(
            "() => document.getElementById('messageList').innerText.includes('저장된 답변')", timeout=8000)
        chat.page.wait_for_timeout(300)
        assert chat.spoken() == ["켠 뒤의 답입니다."]


def test_a_call_reads_both_answers_of_two_rounds(browser, site):
    with voice_page(browser, site) as chat:
        chat.choose("call")
        chat.open_mic()
        for number in (1, 2):
            assert chat.hear(f"{number}번째 말")
            chat.wait_turn(number)
            chat.answer(f"{number}번째 답입니다.")
            assert chat.spoken()[-1] == f"{number}번째 답입니다."
            assert chat.page.inner_text("#voiceCallState") == "답 읽는 중"
            chat.finish_speech()
            assert chat.page.inner_text("#voiceCallState") != "답 읽는 중"
        assert chat.spoken() == ["1번째 답입니다.", "2번째 답입니다."]
        assert chat.sent() == ["1번째 말", "2번째 말"]


def test_text_only_mode_never_reads(browser, site):
    with voice_page(browser, site) as chat:
        chat.choose("text")
        chat.type_and_send("질문")
        chat.wait_turn(1)
        chat.answer("글로만 답합니다.")
        assert chat.spoken() == []


STOPS = {
    "call-end": ("call", "() => document.getElementById('voiceCallEnd').click()"),
    "mute": ("call", "() => document.getElementById('voiceCallMute').click()"),
    "other-mode": ("tts", "() => document.getElementById('voiceModeMenuItem-text').click()"),
    "call-to-text-and-voice": ("call", "() => document.getElementById('voiceModeMenuItem-tts').click()"),
    "microphone-stop": ("tts", "() => document.getElementById('voiceMicButton').click()"),
    "sign-out": ("tts", "() => window.dispatchEvent(new CustomEvent('padiem:auth-state',"
                        " { detail: { authenticated: false } }))"),
}


@pytest.mark.parametrize("name", STOPS)
def test_stopping_silences_the_answer_at_once(browser, site, name):
    mode, action = STOPS[name]
    with voice_page(browser, site) as chat:
        chat.choose(mode)
        chat.open_mic()
        chat.hear("질문")
        chat.wait_turn(1)
        chat.answer("길게 이어지는 답입니다.")
        assert chat.playing() is True
        chat.page.evaluate(action)
        assert chat.playing() is False
        chat.page.wait_for_timeout(200)
        assert chat.spoken() == ["길게 이어지는 답입니다."]


@pytest.mark.parametrize("name", ["call-end", "mute", "other-mode", "sign-out"])
def test_an_answer_that_ends_after_the_stop_is_not_read_later(browser, site, name):
    mode, action = STOPS[name]
    with voice_page(browser, site) as chat:
        chat.choose(mode)
        chat.type_and_send("질문")
        chat.wait_turn(1)
        chat.frame("meta", {"stream": True})
        chat.stream("늦게 끝나는 답입니다.")
        chat.page.evaluate(action)
        if name == "mute":
            chat.page.evaluate(action)  # speaking again does not bring the old answer back
        chat.done()
        assert chat.spoken() == []


def test_the_microphone_does_not_hear_the_answer_being_read(browser, site):
    with voice_page(browser, site) as chat:
        chat.choose("tts")
        chat.open_mic()
        chat.hear("첫 질문")
        chat.wait_turn(1)
        chat.answer("소리로 나가는 답입니다.")
        assert chat.playing() is True
        assert chat.hear("소리로 나가는 답입니다.") is False
        chat.page.wait_for_timeout(200)
        assert chat.sent() == ["첫 질문"]
        chat.finish_speech()
        assert chat.hear("이어서 묻는 말") is True
        chat.wait_turn(2)
        assert chat.sent() == ["첫 질문", "이어서 묻는 말"]


def test_the_listen_button_is_not_heard_by_an_open_microphone(browser, site):
    with voice_page(browser, site) as chat:
        chat.choose("text")
        chat.open_mic()
        chat.hear("첫 질문")
        chat.wait_turn(1)
        chat.answer("단추로 듣는 답입니다.")
        chat.page.evaluate("() => document.querySelector('.answer-action.answer-listen').click()")
        assert chat.playing() is True
        chat.hear("단추로 듣는 답입니다.")
        chat.page.wait_for_timeout(200)
        assert chat.sent() == ["첫 질문"], "the answer's own sound was sent as a new question"
        chat.finish_speech()
        assert chat.hear("이어서 묻는 말") is True


MARKED = """## 정리

**중요한** 내용입니다[1].

```python
print("secret code")
```

| 이름 | 값 |
|---|---|
| 표안의값 | 3 |

- 첫째 항목
- 둘째 항목

자세한 곳은 https://example.com/a?b=1 입니다."""


def test_code_tables_addresses_and_marks_are_not_read_out(browser, site):
    with voice_page(browser, site) as chat:
        chat.choose("tts")
        chat.type_and_send("정리해 줘")
        chat.wait_turn(1)
        chat.answer(MARKED, sources=[{
            "title": "출처제목", "url": "https://example.com/source", "retrieved_at": "2026-12-23T00:00:00Z"}])
        chat.finish_speech()
        read = " ".join(chat.spoken())
        for kept in ("정리", "중요한 내용입니다", "첫째 항목", "둘째 항목", "자세한 곳은"):
            assert kept in read, read
        for left_out in ("secret", "표안의값", "http", "example", "출처", "[1]", "**", "#", "|", "`"):
            assert left_out not in read, read
        assert "코드는 화면에서" in read and "표는 화면에서" in read, read
        chat.type_and_send("in English")
        chat.wait_turn(2)
        chat.answer("Here is the code.\n\n```js\nlet a = 1;\n```")
        assert chat.spoken()[-1] == "Here is the code. Please see the code on the screen."


def test_the_voice_follows_the_language_of_the_answer(browser, site):
    with voice_page(browser, site) as chat:
        chat.choose("tts")
        chat.type_and_send("hello")
        chat.wait_turn(1)
        chat.answer("It is sunny today.")
        chat.finish_speech()
        chat.type_and_send("한국어로")
        chat.wait_turn(2)
        chat.answer("오늘은 Seoul 날씨가 맑습니다.")
        langs = chat.page.evaluate("() => window.__spoken.map((item) => item.lang)")
        assert langs == ["en-US", "ko-KR"]


def test_a_long_answer_is_read_to_the_end_in_pieces(browser, site):
    text = " ".join(f"{n}번째 문장입니다." for n in range(1, 261))
    with voice_page(browser, site) as chat:
        chat.choose("tts")
        chat.type_and_send("길게")
        chat.wait_turn(1)
        chat.answer(text)
        chat.finish_speech()
        assert len(chat.spoken()) > 8
        assert " ".join(chat.spoken()) == text


@pytest.mark.parametrize("reason", ["blocked", "no-voice"])
def test_a_browser_that_cannot_speak_says_so_and_keeps_the_text(browser, site, reason):
    with voice_page(browser, site) as chat:
        chat.page.evaluate("(reason) => { if (reason === 'blocked') window.__blocked = true;"
                           " else window.__voices = []; }", reason)
        chat.choose("tts")
        chat.open_mic()
        chat.hear("질문")
        chat.wait_turn(1)
        chat.answer("글로 남는 답입니다.")
        hint = chat.page.locator("#composerInlineHint")
        assert hint.is_visible() and "소리로 읽지 못했습니다" in hint.inner_text()
        assert "글로 남는 답입니다." in chat.page.inner_text("#messageList")
        assert chat.hear("다음 말") is True
        chat.wait_turn(2)


GEOMETRY = """() => {
  const box = (el) => { const r = el.getBoundingClientRect();
    return { left: r.left, right: r.right, top: r.top, bottom: r.bottom }; };
  const chip = document.querySelector("#composerForm .composer-tier-trigger");
  const range = document.createRange();
  const words = [...chip.children].slice(0, 2).map((el) => {
    range.selectNodeContents(el);
    const word = box(range);
    const own = box(el);
    if (getComputedStyle(el).overflowX === "visible") return word;
    return { ...word, left: Math.max(word.left, own.left), right: Math.min(word.right, own.right) };
  });
  return { menu: box(document.getElementById("voiceModeMenu")), form: box(document.getElementById("composerForm")),
           pc: box(document.getElementById("composerPcStatus")), chip: box(chip),
           mic: box(document.getElementById("voiceMicButton")), words };
}"""


@pytest.mark.parametrize("width,height", [(1440, 900), (390, 844)])
def test_the_voice_menu_stays_in_the_card_and_the_chip_words_stay_apart(browser, site, width, height):
    with voice_page(browser, site, width=width, height=height) as chat:
        chat.page.click("#voiceWaveformButton")
        chat.page.wait_for_function(
            "() => document.getElementById('voiceModeMenu')?.hidden === false"
            " && document.getElementById('voiceWaveformButton')?.getAttribute('aria-expanded') === 'true'",
            timeout=5000)
        seen = chat.page.evaluate(GEOMETRY)
        menu, form = seen["menu"], seen["form"]
        assert menu["left"] >= form["left"] and menu["right"] <= form["right"] + 0.5, seen
        assert menu["bottom"] <= seen["pc"]["top"] or menu["top"] >= seen["pc"]["bottom"], seen
        name, depth = seen["words"]
        assert depth["left"] - name["right"] >= 5, seen
        assert depth["right"] <= seen["chip"]["right"] - 8 and seen["chip"]["right"] <= seen["mic"]["left"], seen
