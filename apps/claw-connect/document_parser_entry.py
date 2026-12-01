"""#8953 3c: fixed console EXE supervisor for the PC document parser.

The caller streams a binary frame on stdin. Only this reviewed executable may
spawn its private worker. A Windows Job Object (POSIX process group in tests)
kills the worker AND descendants on timeout; no paths enter the parser wire.
The caller-side approved-root/ReparsePoint checks remain PR2's responsibility.
"""
from __future__ import annotations

import ctypes
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time

TIMEOUT_SECONDS = 120.0  # tier-limit-keep: 4 hard parser process-tree deadline
COPY_CHUNK_BYTES = 1024 * 1024


def _error(code: str) -> bytes:
    return json.dumps({"ok": False, "error": code}, separators=(",", ":")).encode("ascii") + b"\n"


class _ProcessTree:
    """Own a real Windows job, or a new POSIX process group for CI."""

    def __init__(self, process: subprocess.Popen):
        self.process = process
        self.handle = None
        self.kernel = None
        if os.name != "nt":
            return
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
        kernel.CreateJobObjectW.restype = ctypes.c_void_p
        kernel.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        kernel.AssignProcessToJobObject.restype = ctypes.c_int
        kernel.TerminateJobObject.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        kernel.TerminateJobObject.restype = ctypes.c_int
        kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel.CloseHandle.restype = ctypes.c_int
        handle = kernel.CreateJobObjectW(None, None)
        if not handle:
            raise OSError("job creation failed")
        self.handle, self.kernel = handle, kernel
        if not kernel.AssignProcessToJobObject(handle, int(process._handle)):
            kernel.CloseHandle(handle)
            self.handle = None
            raise OSError("worker job assignment failed")

    def terminate(self) -> None:
        if self.handle:
            self.kernel.TerminateJobObject(self.handle, 1)
        elif os.name != "nt":
            try:
                os.killpg(self.process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        try:
            self.process.kill()
        except OSError:
            pass

    def close(self) -> None:
        if self.handle:
            self.kernel.CloseHandle(self.handle)
            self.handle = None


def _worker_argv() -> list[str]:
    if getattr(sys, "frozen", False):
        return [sys.executable, "--worker"]
    return [sys.executable, "-P", str(Path(__file__).resolve()), "--worker"]


def supervise(stdin, *, worker_argv: list[str] | None = None,
              timeout_seconds: float = TIMEOUT_SECONDS) -> bytes:
    """Run a fixed worker with concurrent bounded binary I/O and a hard deadline.

    worker_argv and timeout_seconds are injection seams for isolated tests;
    the public main() passes neither and rejects all unexpected CLI arguments.
    """
    # Unknown CLI modes are refused by main() before importing the parser.
    from kagent.pc_document_binary_wire import MAX_SELECTION_REPORT_BYTES

    argv = _worker_argv() if worker_argv is None else worker_argv
    started = time.monotonic()
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    env = os.environ.copy()
    if getattr(sys, "frozen", False):
        env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    try:
        process = subprocess.Popen(
            argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, bufsize=0, shell=False,
            creationflags=creationflags, start_new_session=os.name != "nt", env=env,
        )
    except OSError:
        return _error("extractor_unavailable")

    try:
        tree = _ProcessTree(process)
    except OSError:
        process.kill()
        process.wait()
        return _error("extractor_unavailable")

    flags = {"write_failed": False}
    output = [b""]

    def feed() -> None:
        try:
            # The worker enforces V1's source ceiling and V2's declared byte
            # count. Stream V2 without a second 64 MiB supervisor cap so the
            # verified-admin parent can supply its complete source; the worker
            # already owns the temporary-file spool.
            while True:
                chunk = stdin.read(COPY_CHUNK_BYTES)
                if not chunk:
                    break
                process.stdin.write(chunk)
        except (OSError, ValueError, BrokenPipeError):
            flags["write_failed"] = True
        finally:
            try:
                process.stdin.close()
            except OSError:
                pass

    def collect() -> None:
        try:
            output[0] = process.stdout.read(MAX_SELECTION_REPORT_BYTES + 2)
            if len(output[0]) > MAX_SELECTION_REPORT_BYTES + 1:
                # Close the pipe at the bound. Otherwise an overproducing child
                # can block on its remaining output and disguise size as timeout.
                process.stdout.close()
        except (OSError, ValueError):
            output[0] = b""

    feeder = threading.Thread(target=feed, daemon=True)
    collector = threading.Thread(target=collect, daemon=True)
    feeder.start()
    collector.start()
    try:
        remaining = max(0.001, timeout_seconds - (time.monotonic() - started))
        process.wait(timeout=remaining)
        feeder.join(timeout=0.5)
        collector.join(timeout=0.5)
        raw = output[0]
        if len(raw.rstrip(b"\n")) > MAX_SELECTION_REPORT_BYTES:
            return _error("response_bytes_limit")
        if process.returncode != 0 or not raw.endswith(b"\n") or raw.count(b"\n") != 1:
            return _error("parse_failed")
        try:
            parsed = json.loads(raw)
        except (ValueError, UnicodeError):
            return _error("parse_failed")
        if not isinstance(parsed, dict) or type(parsed.get("ok")) is not bool:
            return _error("parse_failed")
        return raw
    except subprocess.TimeoutExpired:
        return _error("parser_timeout")
    finally:
        # Also reap descendants after normal completion: the worker may not
        # leave a grandchild running past its single-request lifetime.
        tree.terminate()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
        tree.close()


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args == ["--version"]:
        from claw_connect import CONNECT_VERSION
        sys.stdout.write(CONNECT_VERSION + "\n")
        return 0
    if args == ["--worker"]:
        from kagent.pc_document_binary_wire import worker_main
        return worker_main()
    if args:
        sys.stdout.buffer.write(_error("mode_invalid"))
        return 0
    sys.stdout.buffer.write(supervise(sys.stdin.buffer))
    sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
