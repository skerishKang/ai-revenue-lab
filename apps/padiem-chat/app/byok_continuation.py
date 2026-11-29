"""Read the rest of a provider response when the verified row allows it."""
from urllib.parse import urlencode


class ContinuationError(ValueError):
    """The receiver requested a continuation without advancing its cursor or text."""


async def answer_segments(send, messages, first, limits):
    if limits.custom_answer_chars is not None or not first.get("truncated"):
        return first
    parts = [first["answer"]]
    seen = set(parts)
    usage = dict(first.get("usage") or {})
    while True:
        followup = [
            *messages, {"role": "assistant", "content": "".join(parts)},
            {"role": "user", "content": "Continue from exactly where the answer stopped."},
        ]
        page = await send(followup)
        text = page["answer"]
        if not text.strip() or text in seen:
            raise ContinuationError("answer did not advance")
        parts.append(text)
        for key, value in (page.get("usage") or {}).items():
            usage[key] = usage.get(key, 0) + value
        if not page.get("truncated"):
            return {**first, "answer": "".join(parts), "truncated": False, "usage": usage or None}
        seen.add(text)


def next_list_page(payload, base_url, seen):
    token = payload.get("nextPageToken")
    if token:
        field = "pageToken"
    elif payload.get("has_more") is True:
        field, token = "after_id", payload.get("last_id")
    else:
        return None
    if not isinstance(token, str) or not token or token in seen:
        raise ContinuationError("model list cursor did not advance")
    seen.add(token)
    separator = "&" if "?" in base_url else "?"
    return base_url + separator + urlencode({field: token})
