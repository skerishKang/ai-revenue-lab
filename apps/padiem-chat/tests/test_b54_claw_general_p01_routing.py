"""The web Chat composer keeps its own path: work lane first, then /api/chat/stream."""
from __future__ import annotations

from _support.claw_routing_sources import app_js_source, streaming_module_source, transport_source

APP_JS_SOURCE = app_js_source()
TRANSPORT_SOURCE = transport_source()


def _js_function(source: str, name: str) -> str:
    marker = f"function {name}("
    start = source.index(marker)
    rest = source[start + len(marker):]
    candidates = [
        i
        for i in (
            rest.find("\n  async function "),
            rest.find("\n  function "),
            rest.find("\n  window.PadiemChatTransport"),
            rest.find("\n})();"),
        )
        if i != -1
    ]
    end = start + len(marker) + (min(candidates) if candidates else len(rest))
    return source[start:end]


def test_b62_chat_general_path_unchanged() -> None:
    # Standalone Padiem Chat keeps the direct B62 stream.
    streaming_fn = _js_function(TRANSPORT_SOURCE, "requestStreaming")
    assert '"/api/chat/stream"' in streaming_fn
    assert '"/api/orchestration"' not in streaming_fn
    stream_source = streaming_module_source()
    # The Claw decision is state-scoped in app.js and only annotates the route.
    assert "clawGeneralRequest" in APP_JS_SOURCE
    assert "clawGeneral: true" in stream_source
    # The flag is derived from product state: the Claw shell with the explicit
    # manual form hidden (i.e. the generic composer).
    assert 'shell.dataset.state === "claw"' in APP_JS_SOURCE
    # The standalone transport call stays byte-for-byte (also pinned by
    # tests/test_browser_streaming_contract.py).
    assert "deps.chatTransport.requestStreaming(payload, signal)" in stream_source
    assert "deps.chatTransport.requestCompleted(payload, signal)" in stream_source
