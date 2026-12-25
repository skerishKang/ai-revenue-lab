"""A Chat host that stops at one step of storing a helper's result, and starts again with the PC off (#9124)."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

from app import pc_helper_result_store as direct
from test_261224_chat_direct_result import STEPS, _inbox, _receipts, _switch

#: Every step after which a host can stop, from the queue's answer to the end of what follows a stored result.
CUTS = ["accept_helper_report", *STEPS, "helper_result_followed"]


def later(loop, seconds=61):
    # A report is stamped by the real clock, which may have run on since this one was set.
    loop.now = max(loop.now, datetime.now(timezone.utc)) + timedelta(seconds=seconds)


async def look(loop):
    return await direct._look_once(loop.chat, loop.chat.state.pc_helper_results)


async def cut_and_start_again(loop, dispatch_id, reported, step, *, queue_too, others=()):
    """``reported()`` sends the job's whole report; the host dies right after ``step``, and no report comes again.

    Then the host's own first looks are all there is, and no executor runs. True when the host did die there;
    ``others`` names more steps of the history store that a sort of result goes through.
    """
    cut, asked, finals = [], [], []
    loop.queue.state.pc_helper_report_store._now = lambda: loop.now      # one clock, however far a test has moved it

    def dying(real, name):
        async def call(*given, **named):
            result = await real(*given, **named)
            last = name != "accept_helper_report" or isinstance(result.get("result_of"), dict)
            if name == step and last and not cut:
                cut.append(name)
                raise asyncio.CancelledError
            return result
        return call

    remote, whole = loop.client.call, {}

    async def call(method, **arguments):
        asked.append(method)
        return await dying(lambda **named: remote(method, **named), method)(**arguments)

    loop.client.call = call
    for name in (*STEPS, *others):
        if name.startswith(("store_", "append_", "seal_")):
            whole[name] = getattr(loop.history, name)
            setattr(loop.history, name, dying(whole[name], name))
    try:
        finals = await reported()
    except (asyncio.CancelledError, RuntimeError):
        pass                                                    # the host died before it could answer
    if not cut:
        return False
    assert cut == [step] and not (finals and finals[-1].json().get("released"))
    _switch(loop, True)
    if queue_too:
        loop.commands._offered.clear(), loop.commands._host_read.clear(), loop.commands._handed.clear()
        loop.commands.jobs.screens._seen.clear()
    later(loop, 0)
    pause = await look(loop)
    if step != "helper_result_followed":
        assert 0 < pause <= 60 and _inbox(loop) == 1             # it is left alone for one lease first
        await loop.queue.state.pc_helper_report_store.prune(force=True)
        assert _inbox(loop) == 1
        later(loop)
        assert await look(loop) is None
    assert _receipts(loop, dispatch_id) == [(dispatch_id, "result", 1)]
    assert _inbox(loop) == 0 and not list(loop.queue.state.pc_helper_report_store.directory.iterdir())
    asked.clear()
    assert await look(loop) is None and asked == ["waiting_helper_results"]
    loop.client.call = remote                                   # for the next job of the same test
    for name, real in whole.items():
        setattr(loop.history, name, real)
    return True
