"""One persistent Windows PowerShell console shared by console tests.

Starting a fresh powershell.exe for every wrapper round made the Windows KAgent
leg dominate its budget.  This helper keeps a small pool of live consoles and
runs each script in its own child scope, resetting TEMP/TMP and LASTEXITCODE.
"""
from __future__ import annotations

import atexit
import base64
import os
import shutil
import subprocess
import tempfile
import threading
import time
from types import SimpleNamespace
from uuid import uuid4

#: One script round may take this long, as before.
_ROUND_SECONDS = 30
#: A new console gets its own, longer start before the first real round (#10025). On a
#: hosted Windows runner the first powershell.exe of a session took longer than one
#: round, so the first test that used the console failed on start-up time alone.
_START_SECONDS = 180

_CONSOLE_SERVER = r"""
$ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
while ($true) {
    $line = [Console]::In.ReadLine()
    if ($null -eq $line) { break }
    if ($line -eq '__STOP__') { break }
    $parts = $line.Split(' ')
    $nonce = $parts[0]
    $env:TEMP = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($parts[1]))
    $env:TMP = $env:TEMP
    $encoded = ''
    for ($i = 0; $i -lt [int]$parts[2]; $i++) {
        $encoded += [Console]::In.ReadLine()
    }
    $code = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($encoded))
    $global:LASTEXITCODE = $null
    try {
        & ([scriptblock]::Create($code))
    } catch {
        [Console]::Error.WriteLine($_.Exception.Message)
    }
    [Console]::Out.WriteLine('__PADIEM_CONSOLE_DONE__' + $nonce)
    [Console]::Out.Flush()
    [Console]::Error.WriteLine('__PADIEM_STDERR_DONE__' + $nonce)
    [Console]::Error.Flush()
}
"""


class _ConsoleWorker:
    """One persistent Windows PowerShell console; each round runs in its own scope."""

    def __init__(self, executable):
        encoded = base64.b64encode(_CONSOLE_SERVER.encode("utf-16le")).decode("ascii")
        self._proc = subprocess.Popen(
            [executable, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-EncodedCommand", encoded],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        self._cond = threading.Condition()
        self._out = bytearray()
        self._err = bytearray()
        self._closed = False
        threading.Thread(target=self._pump, args=(self._proc.stdout, self._out), daemon=True).start()
        threading.Thread(target=self._pump, args=(self._proc.stderr, self._err), daemon=True).start()
        # An empty round proves the console reads and answers before any real script
        # is timed against the round deadline.
        self._round("", tempfile.gettempdir(), _START_SECONDS)

    def _pump(self, stream, buffer):
        fd = stream.fileno()
        while True:
            try:
                chunk = os.read(fd, 4096)
            except OSError:
                chunk = b""
            if not chunk:
                break
            with self._cond:
                buffer.extend(chunk)
                self._cond.notify_all()
        with self._cond:
            self._closed = True
            self._cond.notify_all()

    def alive(self):
        return self._proc.poll() is None and not self._closed

    def run(self, script, temp):
        return self._round(script, temp, _ROUND_SECONDS)

    def _round(self, script, temp, seconds):
        nonce = uuid4().hex
        out_marker = ("__PADIEM_CONSOLE_DONE__" + nonce + "\r\n").encode("ascii")
        err_marker = ("__PADIEM_STDERR_DONE__" + nonce + "\r\n").encode("ascii")
        with self._cond:
            self._out.clear()
            self._err.clear()
        encoded = base64.b64encode(script.encode("utf-8")).decode("ascii")
        chunks = [encoded[i:i + 3000] for i in range(0, len(encoded), 3000)] or [""]
        lines = [
            nonce + " "
            + base64.b64encode(str(temp).encode("utf-8")).decode("ascii") + " "
            + str(len(chunks)),
            *chunks,
        ]
        self._proc.stdin.write(("\r\n".join(lines) + "\r\n").encode("ascii"))
        self._proc.stdin.flush()
        deadline = time.monotonic() + seconds
        with self._cond:
            while True:
                oi = self._out.find(out_marker)
                ei = self._err.find(err_marker)
                if oi >= 0 and ei >= 0:
                    stdout = bytes(self._out[:oi])
                    stderr = bytes(self._err[:ei])
                    del self._out[:oi + len(out_marker)]
                    del self._err[:ei + len(err_marker)]
                    break
                remaining = deadline - time.monotonic()
                if self._closed or remaining <= 0:
                    # #10025: a script that outlived its round still answers later. Reusing
                    # this console would hand that late answer to the next caller's round,
                    # so it is never pooled again.
                    self._closed = True
                    try:
                        self._proc.kill()
                    except OSError:
                        pass
                    raise subprocess.TimeoutExpired(
                        "fixture console", seconds, output=bytes(self._out), stderr=bytes(self._err))
                self._cond.wait(min(remaining, 0.5))
        assert not stderr, stderr.decode("utf-8", errors="replace")
        return SimpleNamespace(returncode=0, stdout=stdout, stderr=b"")


_CONSOLE_WORKERS = []
_CONSOLE_WORKERS_LOCK = threading.Lock()


def acquire_console_worker(executable):
    with _CONSOLE_WORKERS_LOCK:
        if _CONSOLE_WORKERS:
            return _CONSOLE_WORKERS.pop()
    return _ConsoleWorker(executable)


def release_console_worker(worker):
    if not worker.alive():
        return
    with _CONSOLE_WORKERS_LOCK:
        _CONSOLE_WORKERS.append(worker)


def stop_console_workers():
    with _CONSOLE_WORKERS_LOCK:
        workers = list(_CONSOLE_WORKERS)
        _CONSOLE_WORKERS.clear()
    for worker in workers:
        try:
            worker._proc.stdin.write(b"__STOP__\r\n")
            worker._proc.stdin.flush()
            worker._proc.wait(timeout=2)
        except Exception:
            worker._proc.kill()


atexit.register(stop_console_workers)




def run_console(script: str, temp) -> SimpleNamespace:
    """Run one script in the shared live console, starting it on first use."""
    executable = shutil.which("powershell.exe")
    assert executable, "Windows PowerShell is required on the Windows test leg"
    worker = acquire_console_worker(executable)
    try:
        return worker.run(script, temp)
    finally:
        release_console_worker(worker)
