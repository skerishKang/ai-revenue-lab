"""Front Worker -> Chat: what the front door forwards is what Chat admits and reads.

2026-12-17: a Chat turn and a B14 turn each passed their own tests while the
request one side really sent was refused by the other. The front door and Chat
have the same shape of risk: the front signs and annotates every request
(``apps/padiem-chat-front/worker.mjs`` + ``edge-proof.mjs``), and Chat refuses
or misreads anything it does not recognise. The front's own test pins one
hard-coded proof vector; nothing ran a forwarded request into Chat.

Here the real ``createFront`` (with its real ``signedRequestHeaders``) runs in
Node and only ``fetchImpl`` is replaced, so the exact forwarded requests are
captured. Each one is then sent into Chat's real ingress stack:
``RequestTelemetryMiddleware`` outermost, ``EdgeProofMiddleware`` with the
production ``EdgeProofVerifier(all_requests=True)`` inside it, and an endpoint
that reads the answer budget through ``_answer_budget_seconds``. Nothing on the
wire is hand-written.

What it holds:

* every forwarded request passes the edge proof, including a read whose query
  string the proof leaves out, and a replayed or re-targeted copy is refused;
* the answer budget the front grants (``ORCHESTRATION_TIMEOUT_MS``) is the one
  Chat spends; a write that is not an answer carries no budget;
* the request id the front forwards is the one Chat logs and echoes, whether it
  came from the browser or was generated at the front.

Network-free: Node runs the front locally, the secret is a test-only value.
"""
from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
from pathlib import Path

import httpx
import pytest
from com2_edge_proof import EdgeProofVerifier
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from app.com2_edge_middleware import EdgeProofMiddleware
from app.orchestration_routes import ANSWER_BUDGET_MARGIN_MS, _answer_budget_seconds
from app.request_telemetry import RequestTelemetryMiddleware

REPO = Path(__file__).resolve().parents[3]
FRONT = REPO / "apps" / "padiem-chat-front"
SECRET = "front-chat-contract-secret-not-deployed-0001"
BROWSER_REQUEST_ID = "browser.req-2026-12-17"
GRANTED_ANSWER_MS = 45_000

# The browser requests the front receives. Everything after this is produced by
# the front's own code.
FRONT_SCRIPT = r"""
const { createFront } = await import('./worker.mjs');
const input = JSON.parse(process.argv[1]);
const captured = [];
const handle = createFront({ fetchImpl: async (request) => {
  const body = request.method === 'GET' || request.method === 'HEAD' ? null : await request.text();
  captured.push({ method: request.method, url: request.url,
                  headers: Array.from(request.headers.entries()), body });
  return new Response('{"ok":true}', { status: 200, headers: { 'content-type': 'application/json' } });
} });
const results = [];
for (const item of input.cases) {
  const request = new Request(item.url, { method: item.method, headers: item.headers,
                                          body: item.body ?? undefined });
  Object.defineProperty(request, 'cf', { value: { tlsVersion: 'TLSv1.3' } });
  const before = captured.length;
  const response = await handle(request, { ...input.env, ...(item.env || {}) });
  results.push({ name: item.name, status: response.status,
                 forwarded: captured.length === before + 1 ? captured[captured.length - 1] : null });
}
console.log(JSON.stringify(results));
"""

BROWSER_CASES = [
    {
        "name": "answer_turn_with_browser_request_id",
        "method": "POST",
        "url": "https://chat.padiem.net/api/orchestration",
        "headers": {"content-type": "application/json", "x-request-id": BROWSER_REQUEST_ID,
                    "cf-connecting-ip": "203.0.113.7"},
        "body": '{"messages":[{"role":"user","content":"안녕"}]}',
        "env": {"ORCHESTRATION_TIMEOUT_MS": str(GRANTED_ANSWER_MS)},
    },
    {
        "name": "stream_answer_with_default_budget",
        "method": "POST",
        "url": "https://chat.padiem.net/api/chat/stream",
        "headers": {"content-type": "application/json", "x-request-id": "not a safe id!"},
        "body": '{"messages":[]}',
    },
    {
        "name": "ordinary_write",
        "method": "POST",
        "url": "https://chat.padiem.net/api/settings",
        "headers": {"content-type": "application/json"},
        "body": "{}",
    },
    {
        "name": "read_with_query",
        "method": "GET",
        "url": "https://chat.padiem.net/api/conversations?limit=5&cursor=abc",
        "headers": {},
    },
]
FRONT_ENV = {
    "FRONT_ORIGIN": "https://chat-com2.padiem.net",
    "PADIEM_COM2_EDGE_SECRET": SECRET,
    "FALLBACK_MODE": "static",
    "COM2_CANONICAL": "off",
    "HEALTH_TTL_MS": "10000",
}


class _NoElapsed:
    """The turn's own clock, stopped, so the budget arithmetic is exact."""

    def elapsed_ms(self) -> float:
        return 0.0


async def _echo(request: Request) -> JSONResponse:
    return JSONResponse({
        "path": request.url.path,
        "query": request.url.query,
        "method": request.method,
        "request_id": request.scope.get("request_id"),
        "budget_header": request.headers.get("x-padiem-answer-budget-ms"),
        "budget_seconds": _answer_budget_seconds(request, _NoElapsed()),
        "body": (await request.body()).decode("utf-8"),
    })


def _chat_ingress(tmp_path: Path) -> Starlette:
    app = Starlette(routes=[Route("/{path:path}", _echo, methods=["GET", "POST"])])
    verifier = EdgeProofVerifier(SECRET, str(tmp_path / "edge-replay.sqlite3"), all_requests=True)
    app.add_middleware(EdgeProofMiddleware, verifier=verifier)
    app.add_middleware(RequestTelemetryMiddleware, emitter=lambda *_args, **_kw: None)
    return app


@pytest.fixture(scope="module")
def forwarded() -> dict:
    node = shutil.which("node")
    assert node, "Node is required: the front is JavaScript and must run for real"
    result = subprocess.run(
        [node, "--input-type=module", "-e", FRONT_SCRIPT,
         json.dumps({"cases": BROWSER_CASES, "env": FRONT_ENV})],
        cwd=FRONT, capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 0, result.stderr[-1500:]
    rows = json.loads(result.stdout.strip().splitlines()[-1])
    out = {}
    for row in rows:
        assert row["status"] == 200, row
        assert row["forwarded"] is not None, row
        out[row["name"]] = row["forwarded"]
    return out


def _send(app: Starlette, captured: dict, *, path: str | None = None) -> httpx.Response:
    async def go() -> httpx.Response:
        url = httpx.URL(captured["url"])
        if path is not None:
            url = url.copy_with(path=path)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://chat-com2.padiem.net",
        ) as client:
            return await client.request(
                captured["method"], url,
                headers=[(k, v) for k, v in captured["headers"] if k.lower() != "host"],
                content=(captured["body"] or "").encode("utf-8") or None,
            )
    return asyncio.run(go())


@pytest.mark.parametrize("name", [case["name"] for case in BROWSER_CASES])
def test_every_forwarded_request_passes_chat_edge_proof_once(name, forwarded, tmp_path):
    app = _chat_ingress(tmp_path)
    captured = forwarded[name]
    first = _send(app, captured)
    assert first.status_code == 200, first.text
    seen = first.json()
    browser = next(case for case in BROWSER_CASES if case["name"] == name)
    browser_url = httpx.URL(browser["url"])
    assert seen["path"] == browser_url.path
    assert seen["query"] == browser_url.query.decode("ascii")
    assert seen["method"] == browser["method"]
    assert seen["body"] == (browser.get("body") or "")
    # The same signed request again is a replay; the proof is single-use.
    assert _send(app, captured).status_code == 403


def test_a_signed_request_cannot_be_moved_to_another_path(forwarded, tmp_path):
    app = _chat_ingress(tmp_path)
    moved = _send(app, forwarded["ordinary_write"], path="/api/account/delete")
    assert moved.status_code == 403


def test_the_front_answer_budget_is_the_budget_chat_spends(forwarded, tmp_path):
    app = _chat_ingress(tmp_path)
    seen = _send(app, forwarded["answer_turn_with_browser_request_id"]).json()
    assert seen["budget_header"] == str(GRANTED_ANSWER_MS)
    assert seen["budget_seconds"] == (GRANTED_ANSWER_MS - ANSWER_BUDGET_MARGIN_MS) / 1000.0

    streamed = _send(app, forwarded["stream_answer_with_default_budget"]).json()
    assert streamed["budget_header"] is not None
    assert streamed["budget_seconds"] == (float(streamed["budget_header"]) - ANSWER_BUDGET_MARGIN_MS) / 1000.0


def test_an_ordinary_write_and_a_read_carry_no_answer_budget(forwarded, tmp_path):
    app = _chat_ingress(tmp_path)
    for name in ("ordinary_write", "read_with_query"):
        assert _send(app, forwarded[name]).json()["budget_header"] is None


def test_the_forwarded_request_id_is_the_one_chat_logs_and_echoes(forwarded, tmp_path):
    app = _chat_ingress(tmp_path)
    for name, captured in forwarded.items():
        sent_id = dict(captured["headers"]).get("x-request-id")
        assert sent_id, name
        response = _send(app, captured)
        assert response.json()["request_id"] == sent_id, name
        assert response.headers["x-request-id"] == sent_id, name
    # A browser id the front accepts is kept end to end.
    assert dict(forwarded["answer_turn_with_browser_request_id"]["headers"])["x-request-id"] == BROWSER_REQUEST_ID
