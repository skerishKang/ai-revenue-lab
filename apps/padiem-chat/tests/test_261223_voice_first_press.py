"""#261223: the first voice press on a fresh screen keeps the voice conversation.

The first screen no longer proves the voice identity, so the voice picker starts
with an empty account key and the key appears only after the first microphone
press. These browser tests load the real page against the local stub and prove
that the first proof keeps the chosen voice mode, while an account change or a
sign-out still ends it at once.
"""
from __future__ import annotations

import json
import re
import sys
import threading
from contextlib import contextmanager
from pathlib import Path

import pytest

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import sync_playwright  # noqa: E402

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
from _support import boot_request_stub_261223 as stub  # noqa: E402

LIVE_SESSION = {"ok": True, "session": {
    "vad_silence_ms": 1300, "rotate_after_ms": 560000,
    "response_modalities": ["TEXT"], "input_audio_transcription_mode": "VERBATIM"}}

FAKE_VOICE = """
(() => {
  const NativeSocket = window.WebSocket;
  window.__relay = [];
  class RelaySocket {
    constructor() {
      this.readyState = 0; this.sent = [];
      window.__relay.push(this);
      setTimeout(() => { this.readyState = 1; this.onopen?.(); }, 0);
    }
    send(data) { this.sent.push(data); }
    close() { this.readyState = 3; }
    say(text) {
      this.onmessage?.({ data: JSON.stringify({
        serverContent: { inputTranscription: { text, finished: true } } }) });
    }
  }
  window.WebSocket = function (url, protocols) {
    return String(url).includes("/api/voice/relay")
      ? new RelaySocket() : new NativeSocket(url, protocols);
  };
  const node = () => ({ connect() {}, disconnect() {} });
  window.AudioContext = class {
    constructor() { this.destination = {}; }
    async resume() {}
    async close() {}
    createMediaStreamSource() { return node(); }
    createScriptProcessor() { return node(); }
  };
  window.MediaRecorder = class { static isTypeSupported() { return true; } };
  Object.defineProperty(navigator, "mediaDevices", { configurable: true, value: {
    getUserMedia: async () => ({ getTracks: () => [{ stop() {} }] }) } });
})();
"""


def _sse(*events) -> str:
    return "".join(
        f"event: {name}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n" for name, data in events)


@pytest.fixture(scope="module")
def site():
    server = stub.StubServer()
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        thread.join(timeout=2)
        server.server_close()


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as pw:
        instance = pw.chromium.launch(headless=True)
        try:
            yield instance
        finally:
            instance.close()


@contextmanager
def _fresh_screen(browser, server, *, identity_delay=0.0):
    server.auth = "free"
    server.identity_delay = identity_delay
    server.memory_delay = 0
    server.reset()
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    context.add_init_script(FAKE_VOICE)
    context.route("https://**", lambda route: route.abort())
    page = context.new_page()
    sent: list[str] = []
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))

    def answer(route):
        body = route.request.post_data_json
        sent.append(body["messages"][-1]["content"] if "messages" in body else json.dumps(body))
        route.fulfill(status=200, content_type="text/event-stream", body=_sse(
            ("meta", {"stream": True}),
            ("delta", {"delta": f"{len(sent)}번째 답변입니다."}),
            ("done", {"done": True, "conversation_id": stub.CONVERSATION_ID})))

    page.route("**/api/chat/stream", answer)
    page.route(re.compile("/voice/live-token$"), lambda route: route.fulfill(
        status=200, content_type="application/json", body=json.dumps(LIVE_SESSION)))
    page.goto(server.origin + "/index.html", wait_until="load", timeout=45000)
    page.wait_for_function(
        "() => document.getElementById('voiceWaveformButton')?.dataset.voiceState === 'ready'",
        timeout=15000)
    assert server.count("/api/voice/identity") == 0
    try:
        yield page, sent
        assert not errors, errors
    finally:
        server.identity_delay = 0
        context.close()


def _choose(page, mode):
    page.locator("#voiceWaveformButton").click()
    page.locator(f"#voiceModeMenuItem-{mode}").click()


def _press_mic_until_open(page):
    # The call panel covers the composer, so the press goes to the button itself.
    page.evaluate("() => document.getElementById('voiceMicButton').click()")
    page.wait_for_function("() => window.__relay.some((s) => s.readyState === 1)", timeout=5000)


def _say(page, text):
    page.evaluate("(text) => window.__relay.filter((s) => s.readyState === 1).at(-1).say(text)", text)


def _wait_answer(page, number):
    page.wait_for_function(
        "(text) => document.getElementById('messageList').innerText.includes(text)"
        " && !document.getElementById('messageInput').disabled",
        arg=f"{number}번째 답변입니다.", timeout=8000)


def _voice(page):
    return page.evaluate("() => ({ ...window.PadiemVoiceMenu.getState(), "
                         "mic: window.PadiemVoiceComposer.getController().getStatus().active })")


def test_first_voice_conversation_continues_to_the_next_turn(browser, site):
    with _fresh_screen(browser, site) as (page, sent):
        _choose(page, "tts")
        _press_mic_until_open(page)
        state = _voice(page)
        assert state["live"] is True and state["ttsOn"] is True, state
        _say(page, "첫 번째 말")
        _wait_answer(page, 1)
        assert sent == ["첫 번째 말"]
        assert page.evaluate("() => document.querySelector('.app-shell').dataset.state") == "chat"
        state = _voice(page)
        assert state["live"] is True and state["mic"] is True, state
        _say(page, "두 번째 말")
        _wait_answer(page, 2)
        assert sent == ["첫 번째 말", "두 번째 말"]
        assert _voice(page)["live"] is True


@pytest.mark.parametrize("mode", ["text", "call"])
def test_first_identity_proof_keeps_the_other_voice_modes(browser, site, mode):
    with _fresh_screen(browser, site) as (page, sent):
        _choose(page, mode)
        _press_mic_until_open(page)
        state = _voice(page)
        assert state["live"] is True and state["callOn"] is (mode == "call"), state
        _say(page, "말한 내용")
        _wait_answer(page, 1)
        assert sent == ["말한 내용"]


@pytest.mark.parametrize("proved", [True, False])
def test_signing_out_ends_the_voice_mode(browser, site, proved):
    with _fresh_screen(browser, site) as (page, _sent):
        _choose(page, "tts")
        if proved:
            _press_mic_until_open(page)
            assert _voice(page)["live"] is True
        page.evaluate("() => window.dispatchEvent(new CustomEvent('padiem:auth-state',"
                      " { detail: { authenticated: false } }))")
        state = _voice(page)
        assert state["live"] is False and state["ttsOn"] is False and state["mic"] is False, state


def test_another_account_ends_the_voice_mode(browser, site):
    with _fresh_screen(browser, site) as (page, _sent):
        _choose(page, "tts")
        _press_mic_until_open(page)
        assert _voice(page)["live"] is True
        page.evaluate("() => window.dispatchEvent(new CustomEvent('padiem:voice-identity',"
                      " { detail: { identityKey: 'another-account' } }))")
        state = _voice(page)
        assert state["live"] is False and state["ttsOn"] is False and state["mic"] is False, state


def test_leaving_the_first_screen_without_sending_still_closes_the_microphone(browser, site):
    with _fresh_screen(browser, site) as (page, sent):
        _choose(page, "text")
        _press_mic_until_open(page)
        page.evaluate("() => { document.querySelector('.app-shell').dataset.state = 'chat'; }")
        page.wait_for_function(
            "() => !window.PadiemVoiceComposer.getController().getStatus().active", timeout=3000)
        assert sent == []


COLORS = """() => {
  const hint = document.getElementById("composerInlineHint");
  const probe = document.createElement("i");
  document.getElementById("composerForm").append(probe);
  const read = (name) => { probe.style.color = `var(${name})`; return getComputedStyle(probe).color; };
  const out = { hint: getComputedStyle(hint).color, normal: read("--text"),
                notice: read("--voice-inline-hint-text"), hidden: hint.hidden, text: hint.textContent };
  probe.remove();
  return out;
}"""


def test_progress_uses_normal_ink_and_stays_until_the_check_ends(browser, site):
    with _fresh_screen(browser, site, identity_delay=4.2) as (page, _sent):
        page.locator("#voiceMicButton").click()
        page.locator("#composerInlineHint").wait_for(state="visible", timeout=2000)
        page.wait_for_timeout(3400)
        seen = page.evaluate(COLORS)
        assert seen["hidden"] is False and seen["text"] == "음성 입력을 준비하고 있습니다.", seen
        assert seen["hint"] == seen["normal"] != seen["notice"], seen
        page.locator("#composerInlineHint").wait_for(state="hidden", timeout=4000)


def test_a_refused_microphone_still_explains_itself_in_red(browser, site):
    with _fresh_screen(browser, site) as (page, _sent):
        page.evaluate("() => { navigator.mediaDevices.getUserMedia = async () => {"
                      " throw new DOMException('no', 'NotAllowedError'); }; }")
        page.locator("#voiceMicButton").click()
        page.wait_for_function(
            "() => document.getElementById('composerInlineHint').dataset.tone === 'notice'", timeout=4000)
        seen = page.evaluate(COLORS)
        assert seen["hidden"] is False and "마이크" in seen["text"], seen
        assert seen["hint"] == seen["notice"], seen
