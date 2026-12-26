import json

from _r2_chat_transport_harness import observe

# #8060: shipped sources are read through the _support accessor. The observed
# request surface, closed labels and user-facing redaction copy stay here.
from _support import orchestration_stream_browser_source as sheets


def test_browser_stream_requests_chat_stream_directly_without_work_lane_probe():
    """보내기는 작업 길 상태 조회·시도 없이 /api/chat/stream 한 번으로 나간다."""
    surface = observe()["request_surface"]
    by_key = {(request["method"], request["url"]): request for request in surface["requests"]}
    stream = by_key[("POST", "/api/chat/stream")]
    assert stream["accept"] == "text/event-stream"
    body = json.loads(stream["body"])
    assert body["messages"] == [{"role": "user", "content": "질문"}]
    assert body["tier"] == "plus"
    assert "stream" not in body
    # 보내기 한 번에 나간 첫 요청은 채팅 스트림 하나뿐이다.
    assert surface["startPaths"] == [["POST", "/api/chat/stream"]]
    # 닫힌 작업 길 상태 조회·시도는 나가지 않는다.
    all_paths = {(request["method"], request["url"]) for request in surface["requests"]}
    assert ("GET", "/api/orchestration/status") not in all_paths
    assert ("POST", "/api/orchestration") not in all_paths
    # 부재 계약: 브라우저는 스트림 여부를 본문 필드로 서버에 다시 묻지 않는다.
    # 본문 관찰이 payload 그대로임을 보장하지만, 토큰 자체가 다시 생기지 않도록
    # 소스 부재도 이유를 남기고 유지한다.
    transport = sheets.transport()
    assert "stream: 1" not in transport


def test_progress_projection_uses_closed_labels_and_never_renders_event_payloads():
    app = sheets.app()
    stream = sheets.stream()
    lifecycle = sheets.lifecycle()
    server = sheets.server_source()
    assert 'frame.event === "orchestration_event"' in stream
    assert 'frame.event === "progress"' in stream
    assert 'recordProgressFrame?.(article, value)' in stream
    # #stage-card (PR1, #7216 split): the closed progress projection and the
    # stage catalogs moved from message-lifecycle.js to stage-timeline.js.
    stage_timeline = sheets.stage_timeline()
    assert 'value.type !== "progress"' in stage_timeline
    assert 'type: "progress", kind: value.kind, sequence: value.sequence, label: value.label' in stage_timeline
    assert '"run_started"' in server
    assert '"pc_progress", "heartbeat"' in server
    assert 'const stage = stageForOrchestrationKind[kind];' in stream
    assert 'event.message' not in app
    assert 'event.message' not in stream
    assert 'question_checked: Object.freeze' in stage_timeline
    assert 'tool_started: Object.freeze' in stage_timeline
    assert 'pc_work: Object.freeze' in stage_timeline


def test_thought_summary_is_collapsible_and_sensitive_content_is_projected():
    stream = sheets.stream()
    panel = sheets.panel()
    css = sheets.capability_css()
    assert 'details.className = "orchestration-thought-summary"' in panel
    assert 'window.PadiemChatThoughtPanel?.renderSummary?.(article, summaryText' in stream
    assert r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}" in stream
    assert "A-Za-z]:[\\\\/]" in stream
    assert "replace(/(^|" in stream
    assert "[user prompt omitted]" in stream
    assert "token|password|secret" in stream
    assert "[secret redacted]" in stream
    assert "[internal ID redacted]" in stream
    assert "[file path redacted]" in stream
    assert ".orchestration-thought-summary > summary" in css


def test_answer_inherits_status_font_and_rich_code_keeps_monospace():
    styles = sheets.styles()
    code_styles = sheets.rich_response_css()
    assert ".assistant-content { color: var(--styles-assistant-content-text); font-family: inherit;" in styles
    # 한글은 본문 글꼴로 그린다. 한국어 Windows의 기본 고정폭 글꼴은 비트맵이라 쓰지 않는다.
    assert 'font: 0.88rem/1.62 ui-monospace, SFMono-Regular, Menlo, Consolas, "Liberation Mono", "Droid Sans Mono", var(--font-body);' in code_styles
