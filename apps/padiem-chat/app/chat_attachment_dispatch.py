"""Restore prior attachments only at the model dispatch that answers this turn."""
from __future__ import annotations

from copy import copy
from functools import partial

from .chat_attachment_followup import followup_context, stream_followup_context


async def stream_with_followup(request, uid, client, close_stream, messages, *, additional_system_context, **kwargs):
    # The response may sit unconsumed after preparation. Open the client only
    # on first iteration, including for continuation and connector rounds.
    context = await stream_followup_context(request, uid, messages, additional_system_context)
    stream = client.stream_text_auto(messages, additional_system_context=context, **kwargs)
    try:
        async for event in stream:
            if getattr(event, "done", False):
                break
            yield event
        else:
            return
    finally:
        await close_stream(stream)
    # The connector reader stops at done without asking for another item.
    yield event


class _SynthesisClient:
    def __init__(self, client, answer_messages, restore):
        self._client = client
        self._answer_messages = answer_messages
        self._restore = restore

    async def complete(self, messages, **kwargs):
        # Grounding passes the original list for synthesis and fallback only.
        # Even a planner prompt with identical text has a separate list.
        if messages is self._answer_messages:
            kwargs["additional_system_context"] = await self._restore(kwargs.get("additional_system_context"))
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
    restore = partial(followup_context, request, uid, cid, project_id, messages, attachments=attachments)
    local._b14_client = _SynthesisClient(client, messages, restore)
    return local
