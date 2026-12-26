"""Restore prior attachments only at the model dispatch that answers this turn."""
from __future__ import annotations

from copy import copy
from functools import partial

from .b14_client import ChatRuntimeError
from .chat_attachment_followup import followup_context, stream_followup_context


def _can_retry(prepared, error):
    return bool(prepared.retry_ids) and (error.request_rejected or error.code == "input_too_long")


async def complete_with_followup(request, uid, cid, project_id, current, client, messages, *,
                                 additional_system_context=None, **kwargs):
    restore = partial(followup_context, request, uid, cid, project_id, messages, additional_system_context, current)
    prepared = await restore()
    try:
        return await client.complete(messages, additional_system_context=prepared.context, **kwargs)
    except ChatRuntimeError as error:
        if not _can_retry(prepared, error):
            raise
    # Leave the exception scope before the second call. Recheck the links,
    # not the route, quota gate, retrieval, or the current turn's uploads.
    notice = await restore(names_for=prepared.retry_ids)
    return await client.complete(messages, additional_system_context=notice.context, **kwargs)


async def stream_with_followup(request, uid, client, close_stream, messages, *, additional_system_context, **kwargs):
    # Wait for consumption. Later continuation and tool rounds must not start
    # another attempt once an event has already left this answer stream.
    state = getattr(request, "state", None)
    restore = partial(stream_followup_context, request, uid, messages, additional_system_context)
    prepared = await restore()
    while True:
        stream = client.stream_text_auto(messages, additional_system_context=prepared.context, **kwargs)
        try:
            async for event in stream:
                if state is not None:
                    state.attachment_answer_started = True
                if getattr(event, "done", False):
                    break
                yield event
            else:
                return
        except ChatRuntimeError as error:
            if getattr(state, "attachment_answer_started", False) or not _can_retry(prepared, error):
                raise
        else:
            break
        finally:
            await close_stream(stream)
        # A names-only result has no retry_ids. Never replay a third time.
        prepared = await restore(names_for=prepared.retry_ids)
    # The connector reader stops at done without asking for another item.
    yield event


class _SynthesisClient:
    def __init__(self, client, answer_messages, answer):
        self._client = client
        self._answer_messages = answer_messages
        self._answer = answer

    async def complete(self, messages, **kwargs):
        # Even a planner prompt with identical text has a separate list.
        if messages is self._answer_messages:
            return await self._answer(messages, **kwargs)
        return await self._client.complete(messages, **kwargs)


def grounded_for_followup(request, uid, cid, project_id, messages, attachments):
    service = request.app.state.grounded_chat
    client = getattr(service, "_b14_client", None)
    if not uid or not cid or client is None:
        return service
    # Keep the provider, runtime and usage accounting; never install request
    # data on the shared service or its client, even during an awaited call.
    local = copy(service)
    if local is service:
        return service
    answer = partial(complete_with_followup, request, uid, cid, project_id, attachments, client)
    local._b14_client = _SynthesisClient(client, messages, answer)
    return local
