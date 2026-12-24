"""Real Chromium mask checks in a fresh, signed-out local profile."""
import ctypes
import html
import json
import os
import re
import shutil
import signal
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from _support import session_login_source as sheets

STATIC = sheets.static_root()

# The loopback harness rewrites this placeholder to the serving origin, so the
# fixture can reference its CSS and modules without file:// (a page served
# over http:// cannot load file:// subresources).
FIXTURE_BASE_PLACEHOLDER = "__FIXTURE_BASE__"


# Windows job objects are the unit of browser closing: one job per launch,
# and closing the job ends every process inside it — the launcher, its
# renderers, and any child a launcher spawned after the launcher itself was
# already gone. The handle lives in the pytest process, so even a hard-killed
# pytest takes the whole tree down with it. ctypes only: no new package.

_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS = 9


class _IoCounters(ctypes.Structure):
    _fields_ = [(name, ctypes.c_uint64) for name in (
        "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
        "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]


class _JobBasicLimit(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", ctypes.c_uint32),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", ctypes.c_uint32),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", ctypes.c_uint32),
        ("SchedulingClass", ctypes.c_uint32),
    ]


class _JobExtendedLimit(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _JobBasicLimit),
        ("IoInfo", _IoCounters),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


class _BrowserJob:
    """One job around one browser launch; closing it ends the whole tree."""

    def __init__(self) -> None:
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateJobObjectW.restype = ctypes.c_void_p
        kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
        kernel.SetInformationJobObject.restype = ctypes.c_int
        kernel.SetInformationJobObject.argtypes = [
            ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
        kernel.AssignProcessToJobObject.restype = ctypes.c_int
        kernel.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        kernel.CloseHandle.restype = ctypes.c_int
        kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        self._kernel = kernel
        handle = kernel.CreateJobObjectW(None, None)
        if not handle:
            raise OSError(ctypes.get_last_error(), "the job object could not be created")
        self._handle = handle
        limits = _JobExtendedLimit()
        limits.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not kernel.SetInformationJobObject(
                handle, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS,
                ctypes.byref(limits), ctypes.sizeof(limits)):
            error = ctypes.get_last_error()
            kernel.CloseHandle(handle)
            raise OSError(error, "the job limit could not be set")

    def assign(self, process: subprocess.Popen) -> bool:
        """Put the just-started browser in the job before it spawns anything."""
        handle = getattr(process, "_handle", None)
        if self._handle is None or handle is None:
            return False
        return bool(self._kernel.AssignProcessToJobObject(self._handle, int(handle)))

    def close(self) -> None:
        """End every process inside the job. This is the browser's close."""
        if self._handle is not None:
            handle, self._handle = self._handle, None
            self._kernel.CloseHandle(handle)


def _spawn_browser(argv, stdout):
    """Start one browser launch bound to its own kill-on-close job.

    The job is created before the process so a failed launch cannot leave an
    unbound browser behind, and the binding happens before the browser can
    spawn anything: every process it ever creates ends up inside the job,
    which is what _terminate closes to end the whole tree. Linux keeps its
    own process-group story and gets no job.
    """
    job = None
    if os.name == "nt":
        job = _BrowserJob()
    process = subprocess.Popen(argv, stdout=stdout, stderr=subprocess.DEVNULL,
                               start_new_session=os.name != "nt")
    if job is not None and not job.assign(process):
        job.close()
        process.kill()
        process.wait(timeout=10)
        raise OSError("the browser could not be assigned to its job")
    return process, job


def _terminate(process, job=None):
    """End one browser launch: its job first, then the process itself.

    Closing the job ends every process inside it — renderers, crashpad, and
    children a launcher spawned after the launcher itself was already gone.
    That is the case taskkill-by-PID used to miss: it was skipped exactly
    when the launcher was gone, and a taskkill that ran past its own timeout
    raised before the rest could close. Linux keeps killing the group.
    """
    if os.name == "nt":
        if job is not None:
            job.close()
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    if process.poll() is None:
        process.kill()
    process.wait(timeout=10)


def capture_fixture(command, tmp_path, *, timeout=40, fixture_file=None, static_root=None):
    """Wait for the fixture report, then close only this test's process tree.

    Chromium can dump the completed DOM and leave its process/pipes open on
    CI. Its shutdown is not the browser assertion: the explicit report is.
    File streams also keep inherited pipe handles from blocking collection.

    With `fixture_file` the page is served from a loopback HTTP server and the
    page itself posts the finished report to the same server, so completion is
    a real readiness signal that arrives while the browser is still running.
    The fixed deadline then only guards a hung browser, never a slow one, and
    the report no longer depends on --dump-dom flushing or process exit.

    Without `fixture_file` the raw `--dump-dom` stdout protocol is kept, and
    where the Playwright Python package is present the report is awaited
    through a live DOM condition instead of the fixed wall-clock deadline.
    """
    if fixture_file is not None:
        return _capture_over_loopback(command, tmp_path, timeout=timeout,
                                      fixture_file=fixture_file, static_root=static_root)
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return _capture_with_subprocess(command, tmp_path, timeout=timeout,
                                        output=tmp_path / "browser-output.txt")
    fixture_url = command[-1]
    executable = command[0]
    args = [arg for arg in command[1:-1]
            if arg != "--dump-dom"
            and not arg.startswith("--virtual-time-budget")
            and not arg.startswith("--user-data-dir")]
    with sync_playwright() as runtime:
        browser = runtime.chromium.launch(headless=True, executable_path=executable, args=args)
        try:
            page = browser.new_page()
            page.goto(fixture_url, wait_until="domcontentloaded", timeout=timeout * 1000)
            page.wait_for_function(
                "() => { const el = document.getElementById('report');"
                " return Boolean(el && el.textContent.trim()); }",
                timeout=timeout * 1000,
            )
            raw = page.evaluate("() => document.getElementById('report').textContent")
        finally:
            browser.close()
    try:
        report = json.loads(html.unescape(raw))
    except (ValueError, TypeError):
        report = None
    if not (isinstance(report, dict) and type(report.get("ok")) is bool):
        raise AssertionError("The isolated fixture exited without a completed report")
    return report


class _LoopbackReportServer(ThreadingHTTPServer):
    daemon_threads = True


def _capture_over_loopback(command, tmp_path, *, timeout, fixture_file, static_root):
    """Serve the fixture over loopback and wait for the page's own report.

    The page posts its finished report to the same origin (navigator
    sendBeacon), so the harness learns the outcome while Chromium is still
    running and then closes only this test's process tree. A process that dies
    without reporting fails fast; a hung process hits the fixed deadline,
    which is a hang guard, not the completion mechanism.
    """
    captured = {}
    completed = threading.Event()
    page_seen = threading.Event()
    serving = {"base": ""}

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):  # keep the test's own stdout clean
            pass

        def _reply(self, code, body, ctype):
            self.send_response(code)
            if ctype:
                self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if body:
                self.wfile.write(body)

        def do_GET(self):
            path = self.path.split("?", 1)[0]
            if path == "/session.html":
                page_seen.set()
                body = fixture_file.read_bytes().replace(
                    FIXTURE_BASE_PLACEHOLDER.encode("ascii"), serving["base"].encode("ascii"))
                self._reply(200, body, "text/html")
                return
            name = path.strip("/")
            if static_root is not None and name and "/" not in name and ".." not in name:
                candidate = static_root / name
                if candidate.is_file():
                    ctype = "text/css" if name.endswith(".css") else "application/javascript"
                    self._reply(200, candidate.read_bytes(), ctype)
                    return
            self._reply(404, b"missing", "text/plain")

        def do_POST(self):
            if self.path.split("?", 1)[0] != "/report":
                self._reply(404, b"missing", "text/plain")
                return
            length = int(self.headers.get("Content-Length") or 0)
            raw = sheets.read_request(self.rfile, length)
            try:
                report = json.loads(raw.decode("utf-8", "replace"))
            except (ValueError, TypeError):
                report = None
            if isinstance(report, dict) and type(report.get("ok")) is bool:
                captured["report"] = report
                completed.set()
            self._reply(204, b"", None)

    server = _LoopbackReportServer(("127.0.0.1", 0), _Handler)
    serving["base"] = f"http://127.0.0.1:{server.server_address[1]}"
    rewritten = list(command)
    rewritten[-1] = serving["base"] + "/session.html"
    rewritten = [arg for arg in rewritten
                 if arg != "--dump-dom" and not arg.startswith("--virtual-time-budget")]
    output = tmp_path / "browser-output.txt"
    # Start serving before the browser exists: the report endpoint must be
    # listening when the page loads. Spawning Chromium first left a window
    # where an early page request raced the server thread start and the beacon
    # was lost, turning a correct page into a deadline failure under load.
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    reported = False
    exited = False
    try:
        # A browser can start but never fetch the page under runner load. That
        # is a startup stall, not a slow page: wait for the page's own request
        # as the readiness signal, and give a fresh browser one more chance.
        # The report deadline starts only once the page has actually loaded.
        for attempt in range(2):
            profile = str(tmp_path / ("fresh-profile" if attempt == 0
                                      else "fresh-profile-retry"))
            argv = [("--user-data-dir=" + profile) if arg.startswith("--user-data-dir=")
                    else arg for arg in rewritten]
            with output.open("w", encoding="utf-8") as stdout:
                process, job = _spawn_browser(argv, stdout)
                try:
                    started = time.monotonic()
                    while not page_seen.wait(timeout=0.05):
                        if process.poll() is not None:
                            exited = True
                            break
                        # Guard against a browser that never asks for the page.
                        if time.monotonic() - started >= timeout / 2:
                            break
                    if exited:
                        break
                    if not page_seen.is_set():
                        continue
                    deadline = time.monotonic() + timeout
                    while True:
                        if completed.wait(timeout=0.05):
                            reported = True
                            break
                        if process.poll() is not None:
                            exited = True
                            break
                        if time.monotonic() >= deadline:
                            break
                    # The page did load: a missing report is a page result, not
                    # a browser startup stall, so do not respawn it.
                    break
                finally:
                    _terminate(process, job)
            if reported or exited:
                break
    finally:
        server.shutdown()
        server.server_close()
    if reported:
        return captured["report"]
    if exited:
        raise AssertionError("The isolated fixture exited without a completed report")
    raise AssertionError("The isolated fixture did not complete before its deadline")


def _capture_with_subprocess(command, tmp_path, *, timeout, output):
    with output.open("w", encoding="utf-8") as stdout:
        process, job = _spawn_browser(command, stdout)
        try:
            deadline = time.monotonic() + timeout
            while True:
                exit_code = process.poll()
                rendered = sheets.source(output)
                if exit_code not in (None, 0):
                    raise AssertionError("The isolated fixture process failed")
                match = re.search(r'<pre id="report">(.*?)</pre>', rendered, re.S)
                if match:
                    try:
                        report = json.loads(html.unescape(match[1]))
                    except (ValueError, TypeError):
                        report = None
                    if isinstance(report, dict) and type(report.get("ok")) is bool:
                        return report
                if exit_code is not None:
                    raise AssertionError("The isolated fixture exited without a completed report")
                if time.monotonic() >= deadline:
                    raise AssertionError("The isolated fixture did not complete before its deadline")
                time.sleep(.02)
        finally:
            _terminate(process, job)


def chromium():
    configured = os.environ.get("PADIEM_TEST_CHROMIUM")
    if configured and Path(configured).is_file():
        return configured
    for name in ("chromium", "chromium-browser", "google-chrome"):
        if found := shutil.which(name):
            return found
    cache = Path(os.environ.get("LOCALAPPDATA", "")) / "ms-playwright"
    candidates = sorted(cache.glob("chromium-*/chrome-win*/chrome.exe"), reverse=True)
    if candidates:
        return str(candidates[0])
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as runtime:
            path = runtime.chromium.executable_path
            if Path(path).is_file():
                return path
    except ImportError:
        pass
    pytest.skip("A local Chromium binary is required for the mask integration test")


@pytest.mark.parametrize(("supported", "lose_response"), [(True, False), (False, False), (True, True)])
def test_actual_mask_and_no_multiline_fallback_transformation(tmp_path, supported, lose_response):
    setup = """
window.PadiemAuthSession = {get: () => ({authenticated: true, ownerKey: 'fixture'})};
window.PadiemChatConversationState = {getConversationId: () => 'fixture-conversation'};
window.__padiemLocale = {text: (key) => key};
let calls = [], resolveRequest, rejectRequest;
window.fetch = (url, options) => {
  calls.push({url, options});
  return new Promise((resolve, reject) => {resolveRequest = resolve; rejectRequest = reject;});
};
"""
    if not supported:
        setup += "Object.defineProperty(CSS, 'supports', {value: () => false});\n"
    scripts = "".join(
        '<script src="' + FIXTURE_BASE_PLACEHOLDER + '/' + name + '"></script>'
        for name in ("chat-transport.js", "chat-pc-session-module.js")
    )
    exercise = r"""
document.addEventListener('DOMContentLoaded', async () => {
  const check = (condition) => { if (!condition) throw new Error('browser contract failed'); };
  const report = (payload) => {
    const el = document.getElementById('report');
    el.textContent = JSON.stringify(payload);
    // Loopback harness channel: same-origin beacon, untouched by the fetch
    // stub above, so the harness learns the outcome while we are still alive.
    if (navigator.sendBeacon) {
      navigator.sendBeacon('/report', new Blob([el.textContent], {type: 'text/plain'}));
    }
  };
  try {
    const api = window.PadiemChatPcSessionModule;
    const root = document.getElementById('chatPcSessionPanel');
    const job = 'dsp_' + 'a'.repeat(32);
    api.render({decision_status:'pc_session', conversation_id:'fixture-conversation',
      pc_session:{job_id:job, session:job.slice(4), alive:true, status:'completed'}}, api.captureScope());
    const field = root.querySelector('.pc-session-secret');
    for (const node of root.querySelectorAll('code, p, pre, label, button')) {
      check(parseFloat(getComputedStyle(node).fontSize) >= 14);
    }
    for (const node of root.querySelectorAll('button')) {
      const box = node.getBoundingClientRect();
      check(box.width >= 44 && box.height >= 44);
    }
    const supported = __SUPPORTED__;
    check(field.value === '');
    if (supported) {
      check(field.tagName === 'TEXTAREA');
      check(getComputedStyle(field).getPropertyValue('-webkit-text-security') === 'disc');
      // Use an actual line feed, as a pasted multiline value would contain.
      field.value = 'fixture-one' + String.fromCharCode(10) + 'fixture-two';
      const raw = field.value;
      check(raw.includes(String.fromCharCode(10)));
      check(!root.outerHTML.includes(raw) && !root.textContent.includes(raw));
      root.querySelector('[data-session-label="send-secret"]').click();
      check(field.value === ''); check(calls.length === 1);
      const input = JSON.parse(calls[0].options.body);
      check(input.text === raw && input.secret === true);
      check(typeof input.retry_key === 'string' && input.retry_key.length > 0);
      if (__LOSE_RESPONSE__) {
        rejectRequest(new TypeError('simulated lost response'));
        await new Promise(resolve => setTimeout(resolve, 0));
        check(calls.length === 2);
        const lookup = JSON.parse(calls[1].options.body);
        check(lookup.retry_key === input.retry_key && lookup.job_id === job);
        check(lookup.op === 'input' && !('text' in lookup) && !('secret' in lookup));
      }
      resolveRequest({ok:true,status:200,json:async()=>({conversation_id:'fixture-conversation',
        decision_status:'pc_session_confirm',pc_session:{job_id:job,status:'waiting_approval',confirmation_required:true}})});
      await Promise.resolve(); await Promise.resolve(); await Promise.resolve();
      check(field.value === '' && !root.outerHTML.includes(raw));
    } else {
      check(field.tagName === 'INPUT' && field.type === 'password');
      field.value = 'old';
      const data = new DataTransfer(); data.setData('text/plain', 'first' + String.fromCharCode(10) + 'second');
      const event = new ClipboardEvent('paste', {clipboardData:data, bubbles:true, cancelable:true});
      field.dispatchEvent(event);
      check(event.defaultPrevented && field.value === '' && calls.length === 0);
      check(root.textContent.includes('pc-session-multiline-unavailable'));
    }
    report({ok:true,supported});
  } catch (_) { report({ok:false}); }
});
""".replace("__SUPPORTED__", json.dumps(supported)).replace("__LOSE_RESPONSE__", json.dumps(lose_response))
    fixture = tmp_path / "session.html"
    fixture.write_text('<!doctype html><meta charset="utf-8"><link rel="stylesheet" href="'
                       + FIXTURE_BASE_PLACEHOLDER + '/chat-pc-session.css">'
                       '<section id="chatPcSessionPanel" hidden></section>'
                       '<pre id="report"></pre><script>' + setup + '</script>' + scripts
                       + '<script>' + exercise + '</script>', encoding="utf-8")
    report = capture_fixture([
        chromium(), "--headless", "--disable-gpu", "--disable-background-networking",
        # Match Playwright's isolated test launch on CI hosts without user
        # namespaces or a large /dev/shm. This profile contains only fixtures.
        "--no-sandbox", "--disable-dev-shm-usage",
        "--disable-component-update", "--disable-sync", "--no-first-run", "--no-default-browser-check",
        "--user-data-dir=" + str(tmp_path / "fresh-profile"), fixture.as_uri(),
        # Completion is the beacon signal, which lands in 1-25s normally; the
        # deadline is only the hung-browser guard, so it is sized above the
        # slowest legitimate cold start measured on CI (38.4s under load).
    ], tmp_path, timeout=120, fixture_file=fixture, static_root=STATIC)
    assert report == {"ok": True, "supported": supported}
