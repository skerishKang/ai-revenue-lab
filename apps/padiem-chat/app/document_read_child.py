"""문서만 읽는 자식 프로세스. ``app.document_read_process``가 띄운다.

``python -P -m app.document_read_child``. 표준 입력으로 읽을 일을 하나씩 받아 답을 표준 출력에
쓴다. 네트워크도 DB도 열지 않고 다른 프로세스를 띄우지 않으며, 파일 이름은 명령줄이 아니라
표준 입력으로만 받는다. 서버가 사라지면 표준 입력이 닫히고, 읽던 중이어도 곧바로 끝난다.
"""
from __future__ import annotations

import importlib
import logging
import os
import pickle
import queue
import shutil
import signal
import sys
import tempfile
import threading
from typing import Any, BinaryIO

# 첫 문서가 기다리지 않도록 읽는 코드를 미리 부른다.
from padiem_ai_core.document_semantics import DocumentNormalizationError
import padiem_ai_core.document_parser_boundary  # noqa: F401

from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger("padiem.document_read_child")


class _Request(pickle.Unpickler):
    """서버가 보낸 일 하나. 파일은 메모리에 올리지 않고 임시 파일로 받는다."""

    def __init__(self, stream: BinaryIO) -> None:
        super().__init__(stream)
        self._stream = stream
        self._files: list[tuple[BinaryIO, int]] = []

    def persistent_load(self, size: int) -> BinaryIO:
        file = tempfile.TemporaryFile()
        self._files.append((file, size))
        return file

    def receive(self) -> tuple[str, str, tuple, dict[str, Any]]:
        request = self.load()
        for file, size in self._files:
            while size:
                block = self._stream.read(min(size, shutil.COPY_BUFSIZE))
                if not block:
                    raise EOFError
                file.write(block)
                size -= len(block)
            file.seek(0)
        return request


def _receive(stream: BinaryIO, requests: queue.SimpleQueue) -> None:
    try:
        while True:
            requests.put(_Request(stream).receive())
    except EOFError:
        os._exit(0)  # 서버가 끝났다: 읽던 문서의 답을 받을 곳이 없다
    except BaseException:
        os._exit(1)  # 임시 파일을 쓸 곳이 없는 때 등. 서버는 이 문서만 실패로 답한다


class _Records(logging.Handler):
    """읽는 동안 남긴 기록. 서버가 자기 기록에 이어 적는다."""

    def __init__(self) -> None:
        super().__init__()
        self.kept: list[tuple[str, int, str]] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.kept.append((record.name, record.levelno, record.getMessage()))


def _out_of_memory(exc: BaseException | None) -> bool:
    """메모리가 모자라 생긴 실패인가. 읽는 코드가 파일을 닫다가 다른 예외로 덮기도 한다."""
    while exc is not None and not isinstance(exc, MemoryError):
        exc = exc.__cause__ or exc.__context__
    return exc is not None


def _read(module: str, name: str, args: tuple, kwargs: dict[str, Any]) -> tuple[str, Any]:
    try:
        return "value", getattr(importlib.import_module(module), name)(*args, **kwargs)
    except Exception as exc:
        if _out_of_memory(exc):
            raise MemoryError from exc
        if isinstance(exc, DocumentNormalizationError):
            return "refused", (exc.code, exc.safe_message)
        # 어디서 났는지는 여기서만 알 수 있다. 예외는 서버에서 다시 난다.
        log_swallowed_failure(_LOG, event="document_read_child", stage="read", exc=exc)
        return "failed", exc.with_traceback(None)


def _die_first() -> None:
    """메모리가 모자라면 서버보다 이 프로세스가 먼저 끝나게 한다(Linux)."""
    try:
        with open("/proc/self/oom_score_adj", "w", encoding="ascii") as score:
            score.write("1000")
    except OSError:
        return  # 그런 설정이 없는 운영체제


def main() -> None:
    try:
        _serve()
    except MemoryError:
        os._exit(1)  # 남은 메모리로 답을 만들려 하지 않는다. 다음 문서는 새 자식이 읽는다


def _serve() -> None:
    answers = sys.stdout.buffer
    sys.stdout = sys.stderr  # 읽는 코드가 무엇을 찍어도 답과 섞이지 않는다
    # 서비스를 멈추는 신호는 자식에게도 온다. 서버가 열린 요청을 마치는 동안 함께 읽고, 서버가
    # 끝나면 표준 입력이 닫혀 끝난다.
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    _die_first()
    records = _Records()
    logging.getLogger().addHandler(records)
    requests: queue.SimpleQueue = queue.SimpleQueue()
    threading.Thread(target=_receive, args=(sys.stdin.buffer, requests), daemon=True).start()
    while True:
        kind, answer = _read(*requests.get())
        if kind == "failed":
            try:
                answer = pickle.dumps(answer)
            except Exception:
                answer = pickle.dumps(RuntimeError(type(answer).__name__))
        pickle.dump((kind, answer, records.kept), answers, pickle.HIGHEST_PROTOCOL)
        answers.flush()
        del answer
        records.kept = []


if __name__ == "__main__":
    main()
