"""#9565: the first screen reads /health once, and every reader still gets the answer.

A production measurement showed four /health requests on every Chat load (about 180ms each
for the browser): the deployment state read of product-capabilities.js, the binary-document
check of locale.js, the voice transcription check of voice-stt-wiring.js, and the deployment
read again from the initial pageshow. They now share one read, PadiemHealthRead
(health-read.js), the same shape as the shared /api/auth/status read (#9565 PR1).

Two layers are pinned. The shared read itself runs in Node with a fake fetch and a fake clock
(overlap, reuse window, fresh read, failures). The real first screen runs in Chromium against a
local server that counts requests and answers /health with a payload every reader needs; the
readers' visible results prove each of them received the shared answer.

The browser tests end by themselves: page load has a 30s timeout and the observation window is a
fixed 2.5s.
"""
from __future__ import annotations

import json
import os
import subprocess
import threading
from http.server import SimpleHTTPRequestHandler

import pytest

from _support import boot_requests_9565_source as shipped

HEALTH = {
    "ok": True,
    "projects": True,
    "history": True,
    "binary_document_attachment_ready": True,
    "voice_stt_available": True,
}
GUEST = {
    "ok": True, "ready": True, "authenticated": False, "member_grade": "free",
    "history_ready": False, "project_files_ready": False, "shared_login_enabled": True,
    "shared_session_present": False, "session_state": "guest",
}
EMPTY_OK = {"ok": True, "list": [], "items": []}


def run_node(source: str, **environment: str) -> dict:
    result = subprocess.run(
        ["node", "-e", source], capture_output=True, text=True, encoding="utf-8",
        timeout=20, env={**os.environ, **environment},
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(result.stdout.strip().splitlines()[-1])


SHARED_READ = """
const assert = require('node:assert/strict');
let now = 1000;
Date.now = () => now;
const calls = [];
let reply = () => ({ ok: true, status: 200, json: async () => ({ ok: true, n: calls.length }) });
global.window = { fetch: async (url, init) => { calls.push({ url, cache: init && init.cache }); return reply(); } };
eval(require('node:fs').readFileSync(process.env.HEALTH_READ_MODULE, 'utf8'));
const { read: readHealth } = window.PadiemHealthRead;
"""


def shared_read(body: str) -> dict:
    return run_node(
        SHARED_READ + "(async () => {" + body + "})().catch((e) => { console.error(e); process.exitCode = 1; });",
        HEALTH_READ_MODULE=shipped.static_path("health-read.js"),
    )


def test_overlapping_reads_share_one_request() -> None:
    result = shared_read("""
const first = readHealth();
const second = readHealth();
const third = readHealth();
const answers = await Promise.all([first, second, third]);
assert.equal(calls.length, 1, 'three callers in the same moment make one request');
assert.equal(calls[0].url, '/health');
assert.equal(calls[0].cache, 'no-store', 'the read keeps asking the network, not the browser cache');
assert.ok(answers[0] === answers[1] && answers[1] === answers[2], 'they receive the same answer');
console.log(JSON.stringify({ requests: calls.length, ok: answers[0].ok, data: answers[0].data }));
""")
    assert result == {"requests": 1, "ok": True, "data": {"ok": True, "n": 1}}


def test_an_answered_read_is_reused_only_inside_the_window() -> None:
    result = shared_read("""
await readHealth();
now += 1500;
await readHealth();
const inside = calls.length;
now += 600; // 2100ms after the answer: the window is over
await readHealth();
console.log(JSON.stringify({ inside, afterWindow: calls.length }));
""")
    assert result == {"inside": 1, "afterWindow": 2}


def test_a_fresh_read_always_asks_and_refills_the_window() -> None:
    result = shared_read("""
await readHealth();
const fresh = await readHealth({ fresh: true });
const afterFresh = calls.length;
const reused = await readHealth();
console.log(JSON.stringify({ afterFresh, freshN: fresh.data.n, reusedN: reused.data.n, total: calls.length }));
""")
    assert result == {"afterFresh": 2, "freshN": 2, "reusedN": 2, "total": 2}


def test_a_failed_answer_is_not_reused() -> None:
    result = shared_read("""
reply = () => ({ ok: false, status: 503, json: async () => ({ ok: false }) });
const down = await readHealth();
reply = () => ({ ok: true, status: 200, json: async () => ({ ok: true, n: 'up' }) });
const up = await readHealth();
console.log(JSON.stringify({ downOk: down.ok, upOk: up.ok, upN: up.data.n, requests: calls.length }));
""")
    assert result == {"downOk": False, "upOk": True, "upN": "up", "requests": 2}


def test_a_rejected_read_reaches_the_caller_and_is_not_kept() -> None:
    result = shared_read("""
const original = window.fetch;
window.fetch = async () => { calls.push({ url: '/health' }); throw new Error('network down'); };
let message = '';
try { await readHealth(); } catch (error) { message = String(error.message); }
window.fetch = original;
const later = await readHealth();
console.log(JSON.stringify({ message, laterOk: later.ok, requests: calls.length }));
""")
    assert result == {"message": "network down", "laterOk": True, "requests": 2}


class _Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(shipped.static_dir()), **kwargs)

    def log_message(self, *args) -> None:
        pass

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path.startswith("/api/") or path == "/health":
            self.server.counts[path] = self.server.counts.get(path, 0) + 1
            body = {"/health": HEALTH, "/api/auth/status": GUEST}.get(path, EMPTY_OK)
            raw = json.dumps(body).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return
        super().do_GET()


@pytest.fixture()
def first_screen():
    """The real first screen on a counting local server, observed for 2.5s after load."""
    # Only the browser jobs have Playwright; every other job skips these.
    playwright = pytest.importorskip("playwright.sync_api")
    httpd = shipped.bind_local_server(_Handler)
    httpd.counts = {}
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    with playwright.sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.route("https://fonts.googleapis.com/**", lambda route: route.fulfill(
            status=200, content_type="text/css", body=""))
        page.route("https://cdn.jsdelivr.net/**", lambda route: route.abort())
        page.goto(f"http://127.0.0.1:{httpd.server_address[1]}/index.html",
                  wait_until="load", timeout=30000)
        page.wait_for_timeout(2500)
        try:
            yield page, httpd.counts
        finally:
            browser.close()
            httpd.shutdown()


def test_first_screen_reads_health_once(first_screen) -> None:
    _page, counts = first_screen
    assert counts.get("/health", 0) == 1, f"/health reads: {counts}"


def test_every_reader_received_the_shared_answer(first_screen) -> None:
    page, _counts = first_screen
    seen = page.evaluate("""() => ({
      // locale.js: binary documents are offered only after /health said they are ready
      accept: document.getElementById('attachmentFileInput').accept,
      // voice-stt-wiring.js: a recognizer is registered only after /health said transcription is on
      recognizer: !!(window.PadiemVoiceComposer && window.PadiemVoiceComposer.getRecognizerFactory
        && window.PadiemVoiceComposer.getRecognizerFactory()),
      // product-capabilities.js: the deployment projection comes from the same payload
      deployment: window.PadiemProductCapabilities.get().deployment || null,
    })""")
    assert ".pdf" in seen["accept"]
    assert seen["recognizer"] is True
    assert seen["deployment"], f"deployment state missing: {seen}"


def test_returning_from_the_back_forward_cache_reads_again(first_screen) -> None:
    page, counts = first_screen
    page.evaluate("() => window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true }))")
    page.wait_for_timeout(800)
    assert counts.get("/health", 0) == 2, f"/health reads: {counts}"


def test_an_explicit_refresh_reads_again(first_screen) -> None:
    page, counts = first_screen
    page.evaluate("() => window.PadiemProductCapabilities.refresh()")
    assert counts.get("/health", 0) == 2, f"/health reads: {counts}"
