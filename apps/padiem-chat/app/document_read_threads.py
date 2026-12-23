"""문서 읽기를 이벤트 루프 밖에서 돌린다.

큰 엑셀이나 PDF에서 글을 뽑는 일은 몇 초짜리 CPU 계산이다. 요청 안에서 그대로 부르면
그동안 서버 전체가 멈춰 다른 회원의 답변·로그인·상태 확인까지 기다린다. 그래서 자식
프로세스가 읽고(``app.document_read_process``), 여기 스레드는 그 답을 기다린다. 공용 스레드
묶음은 DB 저장도 함께 쓰므로 문서 읽기는 따로 둔 스레드에서만 차례를 기다린다. 시간 제한은
없다. 요청이 취소되면 그 문서를 읽던 자식만 끝난다.
"""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from functools import partial
from typing import Any

from padiem_ai_core.document_parser_boundary import (
    parse_binary_document_via_authority,
    parse_binary_document_via_authority_async,
    production_worker_runtime,
)

#: 동시에 읽는 문서 수이자 자식 프로세스 수. 나머지는 차례를 기다린다.
DOCUMENT_READ_THREADS = 2

_pool: ThreadPoolExecutor | None = None


async def read_document_off_loop(function, /, *args: Any, **kwargs: Any) -> Any:
    """동기 문서 읽기 하나를 자식 프로세스에 맡기고 문서 스레드에서 기다린다."""
    if production_worker_runtime():  # 그 실행 환경에는 스레드가 없다
        return function(*args, **kwargs)
    global _pool
    if _pool is None:
        _pool = ThreadPoolExecutor(DOCUMENT_READ_THREADS, thread_name_prefix="document-read")
    from .document_read_process import DocumentRead, readable_by_name

    if not readable_by_name(function):  # 시험이 바꿔 끼운 함수처럼 자식이 찾을 수 없는 것
        call = partial(copy_context().run, partial(function, *args, **kwargs))
        return await asyncio.get_running_loop().run_in_executor(_pool, call)
    read = DocumentRead(function, args, kwargs)
    try:
        return await asyncio.get_running_loop().run_in_executor(
            _pool, partial(copy_context().run, read.run))
    except asyncio.CancelledError:
        read.cancel()
        raise


async def parse_document_off_loop(*, name: Any, media_type: Any, payload: Any) -> Any:
    """검토된 문서 읽기 권한 하나를 그대로 쓰되, 서버를 멈추지 않는다."""
    if production_worker_runtime():
        return await parse_binary_document_via_authority_async(
            name=name, media_type=media_type, payload=payload)
    return await read_document_off_loop(
        parse_binary_document_via_authority, name=name, media_type=media_type, payload=payload)
