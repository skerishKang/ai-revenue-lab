"""Real chat page with a scripted answer stream, microphone and speech output.

The page is the shipped index.html served by the local stub. The test decides
when each streamed frame arrives, what the microphone would hear and when one
spoken piece ends, so nothing here waits on a real device or provider.
"""
from __future__ import annotations

import json
import re
import threading
from contextlib import contextmanager

from _support import boot_request_stub_261223 as stub

LIVE_SESSION = {"ok": True, "session": {
    "vad_silence_ms": 1300, "rotate_after_ms": 560000,
    "response_modalities": ["TEXT"], "input_audio_transcription_mode": "VERBATIM"}}

PAGE_SCRIPT = """
(() => {
  const realFetch = window.fetch.bind(window);
  window.__turns = [];
  window.fetch = (input, init = {}) => {
    const url = String(input && input.url || input);
    if (!url.includes("/api/chat/stream")) return realFetch(input, init);
    const turn = { body: JSON.parse(init.body) };
    const encoder = new TextEncoder();
    const stream = new ReadableStream({ start(controller) {
      turn.frame = (name, data) => controller.enqueue(
        encoder.encode("event: " + name + "\\ndata: " + JSON.stringify(data) + "\\n\\n"));
      init.signal?.addEventListener("abort", () => {
        try { controller.error(new DOMException("aborted", "AbortError")); } catch (_) { /* closed */ }
      });
    } });
    window.__turns.push(turn);
    return Promise.resolve(new Response(stream, {
      status: 200, headers: { "Content-Type": "text/event-stream" } }));
  };

  const NativeSocket = window.WebSocket;
  window.__relay = [];
  class RelaySocket {
    constructor() {
      this.readyState = 0;
      window.__relay.push(this);
      setTimeout(() => { this.readyState = 1; this.onopen?.(); }, 0);
    }
    send() {}
    close() { this.readyState = 3; }
  }
  window.WebSocket = function (url, protocols) {
    return String(url).includes("/api/voice/relay")
      ? new RelaySocket() : new NativeSocket(url, protocols);
  };
  window.__tracks = [];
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
    getUserMedia: async () => {
      const track = { enabled: true, live: true, stop() { this.live = false; } };
      window.__tracks.push(track);
      return { getTracks: () => [track] };
    } } });
  // A sound in the room reaches the transcript only through an open track.
  window.__hear = (text) => {
    if (!window.__tracks.some((track) => track.live && track.enabled)) return false;
    window.__relay.filter((s) => s.readyState === 1).at(-1)?.onmessage?.({ data: JSON.stringify({
      serverContent: { inputTranscription: { text, finished: true } } }) });
    return true;
  };

  window.__voices = [{ name: "ko", lang: "ko-KR" }, { name: "en", lang: "en-US" }];
  window.__spoken = [];
  window.__blocked = false;
  let playing = [];
  Object.defineProperty(window, "speechSynthesis", { configurable: true, value: {
    getVoices: () => window.__voices,
    get speaking() { return playing.length > 0; },
    speak(item) {
      if (window.__blocked) { setTimeout(() => item.onerror?.({ error: "not-allowed" }), 0); return; }
      window.__spoken.push({ text: item.text, lang: item.lang });
      playing.push(item);
      item.onstart?.();
    },
    cancel() { playing = []; },
    addEventListener() {}, removeEventListener() {} } });
  window.SpeechSynthesisUtterance = function (text) { this.text = text; };
  window.__playing = () => playing.length > 0;
  window.__finishSpeech = () => {
    for (let guard = 0; playing.length && guard < 200; guard += 1) playing.shift().onend?.();
  };
})();
"""


class VoicePage:
    def __init__(self, page):
        self.page = page

    def choose(self, mode):
        self.page.evaluate("() => { const menu = document.getElementById('voiceModeMenu');"
                           " if (menu.hidden) document.getElementById('voiceWaveformButton').click(); }")
        self.page.evaluate(
            "(mode) => document.getElementById('voiceModeMenuItem-' + mode).click()", mode)

    def open_mic(self):
        self.page.evaluate("() => document.getElementById('voiceMicButton').click()")
        self.page.wait_for_function(
            "() => window.__relay.some((s) => s.readyState === 1)"
            " && window.__tracks.some((t) => t.live)", timeout=5000)

    def hear(self, text):
        return self.page.evaluate("(text) => window.__hear(text)", text)

    def type_and_send(self, text):
        self.page.fill("#messageInput", text)
        self.page.click("#sendButton")

    def wait_turn(self, number):
        self.page.wait_for_function("(n) => window.__turns.length === n", arg=number, timeout=5000)

    def frame(self, name, data):
        self.page.evaluate("([name, data]) => window.__turns.at(-1).frame(name, data)", [name, data])

    def stream(self, text):
        self.frame("delta", {"delta": text})
        self.page.wait_for_function(
            "() => (document.querySelector('#messageList .assistant-message:last-of-type"
            " .assistant-content')?.innerText || '').trim().length > 0", timeout=3000)

    def done(self, **extra):
        self.frame("done", {"done": True, "conversation_id": stub.CONVERSATION_ID, **extra})
        self.settled()

    def settled(self):
        self.page.wait_for_function(
            "() => !document.getElementById('messageInput').disabled", timeout=5000)
        self.page.wait_for_timeout(150)

    def answer(self, *pieces, **extra):
        self.frame("meta", {"stream": True})
        for piece in pieces:
            self.stream(piece)
        self.done(**extra)

    def spoken(self):
        return self.page.evaluate("() => window.__spoken.map((item) => item.text)")

    def playing(self):
        return self.page.evaluate("() => window.__playing()")

    def finish_speech(self):
        self.page.evaluate("() => window.__finishSpeech()")

    def sent(self):
        return self.page.evaluate("() => window.__turns.map((t) => t.body.messages.at(-1).content)")


@contextmanager
def serve():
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


@contextmanager
def voice_page(browser, server, *, width=1440, height=900):
    server.auth = "free"
    server.identity_delay = server.memory_delay = 0
    server.reset()
    context = browser.new_context(viewport={"width": width, "height": height})
    context.add_init_script(PAGE_SCRIPT)
    context.route("https://**", lambda route: route.abort())
    page = context.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.route(re.compile("/voice/live-token$"), lambda route: route.fulfill(
        status=200, content_type="application/json", body=json.dumps(LIVE_SESSION)))
    page.goto(server.origin + "/index.html", wait_until="load", timeout=45000)
    page.wait_for_function(
        "() => document.getElementById('voiceWaveformButton')?.dataset.voiceState === 'ready'",
        timeout=15000)
    page.wait_for_timeout(500)
    try:
        yield VoicePage(page)
        assert not errors, errors
    finally:
        context.close()
