"""문서 변환이 쓰는 스레드. 서버의 다른 일과 나눠 쓰지 않는다.

변환 하나는 스레드 하나를 몇 초에서 몇십 초까지 잡는다. 공용 스레드 묶음은 모든 회원의
DB 저장과 파일 저장도 함께 쓰므로, 한 회원이 파일 여러 개를 한꺼번에 변환하면 그 묶음이
다 차서 다른 회원의 저장까지 변환이 끝나기를 기다렸다. 변환은 이 묶음 안에서만 차례를
기다린다. 계산은 어차피 한 번에 하나씩 나아가므로 동시에 도는 수를 줄여도 전체 시간은
늘지 않는다.
"""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from functools import partial

#: 이 프로세스가 동시에 돌리는 변환 수. 나머지는 차례를 기다린다.
CONVERSION_THREADS = 2

_pool: ThreadPoolExecutor | None = None


async def run_conversion_step(function, /, *args, **kwargs):
    """``asyncio.to_thread`` 와 같은 방식으로, 변환 전용 스레드에서 돌리고 기다린다."""
    global _pool
    if _pool is None:
        _pool = ThreadPoolExecutor(CONVERSION_THREADS, thread_name_prefix="document-convert")
    call = partial(copy_context().run, partial(function, *args, **kwargs))
    return await asyncio.get_running_loop().run_in_executor(_pool, call)
