"""COM2 Uvicorn launcher; one worker unless the owner's escape hatch is on.

Uses Uvicorn's existing process supervisor and the existing SQLite stores.
No Redis, extra process registry or second background-job authority is created.

11-02: COM2 actually ran two Chat workers, and every serialization contract in
the app assumes one process — the edge-verification semaphore (#6563), the
per-upload tus locks (#6604) and the replay connection (#6610). Two workers
turned healthy requests into spurious 403s, so the launcher refuses any count
above one until those contracts are made cross-process (an owner decision),
and ``PADIEM_CHAT_ALLOW_MULTI_WORKERS=1`` is the only way past the refusal.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import socket
import sys

_LOCAL_FILESYSTEMS = frozenset({"ext2", "ext3", "ext4", "xfs", "btrfs", "f2fs",
                              "zfs", "tmpfs", "ramfs", "overlay"})

#: One line, operator-facing, no configuration values in it.
MULTI_WORKER_REASON = (
    "프로세스 1개 전제 잠금: edge·tus·replay — 교차 프로세스화 전에는 1만 허용"
)


def multi_workers_allowed(env=None) -> bool:
    """The owner's explicit escape hatch; off in every deployment today."""
    env = os.environ if env is None else env
    return str(env.get("PADIEM_CHAT_ALLOW_MULTI_WORKERS", "")).strip().lower() in {
        "1", "true", "yes", "on",
    }


def worker_count(env=None) -> int:
    env = os.environ if env is None else env
    raw = str(env.get("PADIEM_CHAT_WORKERS", "1")).strip()
    if not raw.isascii() or not raw.isdecimal() or int(raw) < 1:
        raise RuntimeError("invalid_chat_workers")
    return int(raw)


def _mount_path(value: str) -> Path:
    return Path(re.sub(r"\\([0-7]{3})", lambda match: chr(int(match[1], 8)), value))


def validate_multiworker_storage(data_dir: Path, workers: int, *,
                                 mountinfo_path=Path("/proc/self/mountinfo")) -> None:
    """WAL needs a local filesystem; refuse unknown, 9p and network mounts.

    Resolve symlinks and use the deepest covering mount, including file bind
    mounts. The single-worker deployment keeps its existing storage behavior.
    """
    if workers == 1:
        return
    if not sys.platform.startswith("linux"):
        raise RuntimeError("multiworker_local_filesystem_required")
    try:
        target = Path(data_dir).resolve()
        candidates = []
        for line in Path(mountinfo_path).read_text(encoding="utf-8").splitlines():
            before, after = line.split(" - ", 1)
            mount = _mount_path(before.split()[4])
            if target.is_relative_to(mount):
                candidates.append((len(mount.parts), after.split()[0]))
        filesystem = max(candidates, key=lambda item: item[0])[1]
    except (OSError, ValueError, IndexError, RuntimeError):
        raise RuntimeError("multiworker_local_filesystem_required") from None
    if filesystem not in _LOCAL_FILESYSTEMS:
        raise RuntimeError("multiworker_local_filesystem_required")


def validate_worker_configuration(env=None, *, mountinfo_path=Path("/proc/self/mountinfo")) -> int:
    env = os.environ if env is None else env
    workers = worker_count(env)
    if workers > 1 and not multi_workers_allowed(env):
        raise RuntimeError("multiworker_single_process_contract")
    if workers > 1:
        if len(str(env.get("PADIEM_CHAT_SESSION_SECRET", "")).strip()) < 32:
            raise RuntimeError("multiworker_shared_session_secret_required")
        configured = str(env.get("PADIEM_CHAT_LOCAL_DATA_DIR", "")).strip()
        if not configured:
            raise RuntimeError("multiworker_local_filesystem_required")
        validate_multiworker_storage(Path(configured) / "chat.sqlite3", workers,
                                     mountinfo_path=mountinfo_path)
        replay = str(env.get("PADIEM_COM2_EDGE_REPLAY_DB", "")).strip()
        if replay:
            validate_multiworker_storage(Path(replay), workers, mountinfo_path=mountinfo_path)
    return workers


#: The application every listener serves.
APP = "app.local_cpython:build_app"

#: How long a stop waits for requests that are still open before it cancels them (#9705).
#: Owner decision 12-10: a long answer stream is waited for up to this long, so it gets the
#: larger share of the stop. uvicorn runs this wait first and the app's shutdown hooks after
#: it, and the hooks may take up to SHUTDOWN_DRAIN_SECONDS (document conversions,
#: app/document_convert_routes.py), which is rare and gets the small share. The service
#: manager kills the whole unit at TimeoutStopSec (30 s, the unit file), so the three have to
#: fit: 0.1 s of uvicorn's own pause + this wait + the drain + a margin for the other hooks.
#: test_9705_stop_budget.py reads all three numbers and fails when they stop fitting.
#: Without a value the wait had no end, and 5 of 54 restarts in #261202's measurement ended
#: at the old 90 s kill.
GRACEFUL_SHUTDOWN_SECONDS = 20  # tier-limit-keep: 3 받는 쪽 한계: 서비스 관리자의 정지 제한(유닛 TimeoutStopSec 30초) 안에 문서 변환 종료 대기 7초와 함께 들어가야 하는 열린 요청(답변 스트림) 대기 시간, 대표 결정 12-11


def _door_unavailable(code: str) -> None:
    """One line, then the caller starts the host the way it starts without a door."""
    print("CHAT_DIRECT_DOOR=UNAVAILABLE code=" + code, file=sys.stderr, flush=True)
    return None


def _listener(host: str, port: int) -> socket.socket:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    listener = socket.socket(family, socket.SOCK_STREAM)
    try:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind((host, port))
        listener.set_inheritable(True)
    except BaseException:
        listener.close()
        raise
    return listener


def door_listeners(host: str, main_port: int, env=None) -> list[socket.socket] | None:
    """#9124: both loopback listeners when this host is told to open the door.

    None means "no door": the setting is absent, or the door could not be opened -
    not a port number, the same port as the usual one, or a port that will not
    bind. None of those stops the host; each is said in one line and the caller
    starts the single listener every host has always run.

    On success the door's port is left in the environment for the worker processes
    (DOOR_LISTENING_ENV). That name is cleared first, so a value inherited from
    anywhere else can never make an app believe in a door this launcher did not open.
    """
    from .direct_door import DOOR_LISTENING_ENV, door_port

    env = os.environ if env is None else env
    env.pop(DOOR_LISTENING_ENV, None)
    try:
        door = door_port(env)
    except ValueError:
        return _door_unavailable("invalid_port")
    if door is None:
        return None
    if door == main_port:
        return _door_unavailable("same_port")
    listeners: list[socket.socket] = []
    try:
        for bound in (main_port, door):
            listeners.append(_listener(host, bound))
    except OSError:
        for listener in listeners:
            listener.close()
        return _door_unavailable("listen_failed")
    env[DOOR_LISTENING_ENV] = str(door)
    return listeners


def _supervisor(config, listeners):
    """uvicorn's process supervisor, except that it stops listening when it stops its workers.

    A listener stays open for as long as any process holds it. A worker that is told to stop
    closes its own copy and finishes the requests it already has, but the supervisor's copy kept
    the port open: a connection made during the stop was taken by the system and never answered.
    The Engine calls back into Chat while Chat waits for the Engine, so one such connection held
    a request open, and with it the whole stop, until the service manager killed the process
    (#261202). With the port closed that caller is refused at once and answers at once.
    """
    from uvicorn.supervisors import Multiprocess

    class Supervisor(Multiprocess):
        def terminate_all(self) -> None:
            if self.should_exit.is_set():
                for listener in self.sockets:
                    listener.close()
            super().terminate_all()

    return Supervisor(config, sockets=list(listeners))


def serve_listeners(listeners, host: str, port: int, workers: int, *, app=None,
                    factory: bool = True, log_config=None, on_server=None) -> int:
    """Serve one app on every given listener, with one worker process or several.

    This is what uvicorn.run does for its own single socket, with the door's
    socket beside it: several workers share both sockets through uvicorn's own
    process supervisor, and a single worker serves both from one loop. Each
    worker tells the listeners apart by the port a connection arrived on, which
    the server takes from the listening socket itself.
    """
    import uvicorn
    from .access_log import uvicorn_log_config

    if log_config is None:
        log_config = uvicorn_log_config(uvicorn.config.LOGGING_CONFIG)
    config = uvicorn.Config(APP if app is None else app, factory=factory, host=host, port=port,
                            workers=workers, server_header=False, log_config=log_config,
                            timeout_graceful_shutdown=GRACEFUL_SHUTDOWN_SECONDS)
    try:
        if workers > 1:
            _supervisor(config, listeners).run()
            return 0
        server = uvicorn.Server(config)
        if on_server is not None:
            on_server(server)
        server.run(sockets=list(listeners))
        return 0 if server.started else 3
    except KeyboardInterrupt:
        return 0
    finally:
        for listener in listeners:
            listener.close()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Run the COM2 Chat ASGI host")
    parser.add_argument("--host", choices=("127.0.0.1", "::1", "localhost"), default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8798)
    parser.add_argument("--no-server-header", action="store_true")
    args = parser.parse_args(argv)
    if not 1 <= args.port <= 65535:
        parser.error("invalid port")
    try:
        workers = validate_worker_configuration()
    except RuntimeError as exc:
        # All launch validation errors above are literal codes; no settings
        # values, secrets, credentials or exception tracebacks are printed.
        code = str(exc)
        if code == "multiworker_single_process_contract":
            print("CHAT_WORKERS=REFUSED code=" + code + " reason=" + MULTI_WORKER_REASON,
                  file=sys.stderr, flush=True)
            return 2
        if code not in {"invalid_chat_workers", "multiworker_local_filesystem_required",
                        "multiworker_shared_session_secret_required"}:
            code = "chat_worker_configuration_unavailable"
        print("CHAT_WORKERS=REFUSED code=" + code, file=sys.stderr, flush=True)
        return 2
    listeners = door_listeners(args.host, args.port)
    if listeners is not None:
        return serve_listeners(listeners, args.host, args.port, workers)
    import uvicorn
    from .access_log import uvicorn_log_config
    uvicorn.run(APP, factory=True, host=args.host,
                port=args.port, workers=workers, server_header=False,
                log_config=uvicorn_log_config(uvicorn.config.LOGGING_CONFIG),
                timeout_graceful_shutdown=GRACEFUL_SHUTDOWN_SECONDS)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
