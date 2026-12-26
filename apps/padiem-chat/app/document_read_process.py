"""문서를 서버 밖의 자식 프로세스에서 읽는다.

파이썬 스레드는 계산하는 동안 서로를 막는다. 큰 엑셀을 스레드에서 읽으면 서버의 다른 요청이
1초 가까이 밀린다. 그래서 읽는 일은 자식 프로세스(``app.document_read_child``)가 하고, 문서
스레드는 그 답을 기다리기만 한다.

자식은 처음 필요할 때 띄워 다음 문서에도 쓴다. 파이썬을 새로 실행하는 방식이라 서버의 스레드나
잠금을 물려받지 않고, 소켓과 DB 연결은 닫힌 채로 시작하며, 환경값은 아래 이름만 받는다. 자식이
죽으면 그때 읽던 문서만 실패하고 다음 문서는 새 자식이 읽는다. 띄우는 방식과 넘기는 환경값은
``kagent.document_parser_isolation``과 같다.
"""
from __future__ import annotations

import io
import logging
import os
import pickle
import shutil
import subprocess
import sys
import threading
from typing import Any, BinaryIO, Callable

from padiem_ai_core.document_normalization import DocumentNormalizationError

from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger("padiem.document_read_process")

#: 자식에게 넘기는 환경값. 파이썬이 뜨고 임시 파일을 만드는 데 필요한 것뿐이다.
_CHILD_ENV_NAMES = (
    "SystemRoot", "WINDIR", "SystemDrive", "APPDATA", "USERPROFILE", "HOME",
    "TMPDIR", "TEMP", "TMP",
)

#: 답에 들어올 수 있는 값의 종류를 정하는 모듈. 이 밖에는 예외 종류만 받는다.
_ANSWER_MODULES = frozenset({
    "padiem_ai_core.document_normalization", "padiem_ai_core.document_semantics",
})

_idle: list[subprocess.Popen] = []


class DocumentReadLost(Exception):
    """자식이 답하지 못하고 끝났다: 죽었거나, 메모리가 모자랐거나, 뜨지 못했다."""


def readable_by_name(function: Callable[..., Any]) -> bool:
    """자식이 이름으로 똑같은 함수를 찾을 수 있는가. 아니면 전처럼 스레드에서 읽는다."""
    module = getattr(function, "__module__", None) or ""
    name = getattr(function, "__qualname__", "")
    return (module.partition(".")[0] in ("app", "padiem_ai_core")
            and getattr(sys.modules.get(module), name, None) is function)


def _start_child() -> subprocess.Popen:
    environment = {name: os.environ[name] for name in _CHILD_ENV_NAMES if os.environ.get(name)}
    environment["PYTHONUTF8"] = "1"
    environment["PYTHONPATH"] = os.pathsep.join(os.path.abspath(entry) for entry in sys.path)
    return subprocess.Popen(
        [sys.executable, "-P", "-m", "app.document_read_child"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        env=environment, close_fds=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def _end(child: subprocess.Popen) -> None:
    child.kill()
    child.wait()
    child.stdout.close()
    try:
        child.stdin.close()
    except OSError:
        return  # 보내다 만 것이 남아 있었다. 받을 자식은 이미 없다


class _Send(pickle.Pickler):
    """파일은 통째로 올리지 않고 크기만 적은 뒤 뒤이어 조금씩 보낸다."""

    def __init__(self, stream: BinaryIO) -> None:
        super().__init__(stream, pickle.HIGHEST_PROTOCOL)
        self.files: list[BinaryIO] = []

    def persistent_id(self, value: Any) -> int | None:
        if not callable(getattr(value, "read", None)) or not callable(getattr(value, "seek", None)):
            return None
        self.files.append(value)
        value.seek(0, os.SEEK_END)
        size = value.tell()
        value.seek(0)
        return size


class _Answer(pickle.Unpickler):
    """자식의 답. 문서 결과와 예외 말고는 어떤 것도 만들지 않는다."""

    def find_class(self, module: str, name: str) -> Any:
        found = getattr(sys.modules.get(module), name, None)
        if isinstance(found, type) and (
                module in _ANSWER_MODULES or issubclass(found, BaseException)):
            return found
        raise pickle.UnpicklingError("unexpected answer")


class DocumentRead:
    """문서 하나를 읽는 일. 취소하면 이 문서를 읽던 자식만 끝난다."""

    def __init__(self, function: Callable[..., Any], args: tuple, kwargs: dict[str, Any]) -> None:
        self._request = (function.__module__, function.__qualname__, args, kwargs)
        self._lock = threading.Lock()
        self._child: subprocess.Popen | None = None
        self._cancelled = False

    def cancel(self) -> None:
        with self._lock:
            self._cancelled = True
            if self._child is not None:
                self._child.kill()

    def run(self) -> Any:
        try:
            kind, answer, records = self._ask()
        except (OSError, EOFError, pickle.UnpicklingError) as exc:
            if not self._cancelled:
                log_swallowed_failure(_LOG, event="document_read_process", stage="child_lost", exc=exc)
            raise self._lost() from exc
        for logger, level, message in records:
            logging.getLogger(logger).log(level, "%s", message)
        if kind == "refused":
            raise DocumentNormalizationError(*answer)
        if kind == "failed":
            raise _Answer(io.BytesIO(answer)).load()
        return answer

    def _ask(self) -> tuple[str, Any, list[tuple[str, int, str]]]:
        child = self._take()
        answered = False
        try:
            send = _Send(child.stdin)
            send.dump(self._request)
            for file in send.files:
                shutil.copyfileobj(file, child.stdin)
            child.stdin.flush()
            answer = _Answer(child.stdout).load()
            answered = True
            return answer
        finally:
            with self._lock:
                self._child = None
                answered = answered and not self._cancelled
            if answered:
                _idle.append(child)
            else:
                _end(child)

    def _take(self) -> subprocess.Popen:
        with self._lock:
            if self._cancelled:
                raise EOFError
            while _idle:
                self._child = _idle.pop()
                if self._child.poll() is None:
                    return self._child
                _end(self._child)  # 쉬는 동안 끝난 자식이다. 이 문서의 잘못이 아니다
            self._child = _start_child()
            return self._child

    def _lost(self) -> Exception:
        """부르는 곳마다 이미 가진 "읽지 못했다" 답으로 이어지는 실패."""
        module, name = self._request[:2]  # tier-limit-keep: 6 함수의 모듈과 이름을 꺼내는 자리, 사용량 상한 아님
        if name == "parse_binary_document_via_authority":
            return DocumentNormalizationError(
                "isolated_parser_internal_error", "Document could not be parsed.")
        if name == "_reference_text":
            return sys.modules[module]._ReferenceExtractionUnavailable()
        return DocumentReadLost()
