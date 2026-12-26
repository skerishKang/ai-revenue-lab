"""Long Claw history stays private in R2 and is restored only under D1 ownership."""
import asyncio
from types import SimpleNamespace

import pytest

from app.history import PRODUCT_SCOPE_CHAT, D1HistoryStore, HISTORY_PREVIEW_SUFFIX, HistoryError

CID = "chat_" + "a" * 32
OWNER = "usr_" + "b" * 32


class PrivateR2:
    def __init__(self):
        self.objects = {}
        self.reads = 0

    async def put(self, key, payload, **_kwargs):
        self.objects[key] = bytes(payload)

    async def get(self, key):
        self.reads += 1
        data = self.objects.get(key)
        return None if data is None else SimpleNamespace(
            size=len(data), arrayBuffer=lambda: data,
        )

    async def delete(self, key):
        self.objects.pop(key, None)


def fixture():
    bucket = PrivateR2()
    store = D1HistoryStore(object(), full_context_bucket=bucket)
    messages = []

    async def first(sql, *args):
        if "FROM conversations" in sql:
            # #4657: the read now binds (conversation_id, user_id, product_scope).
            # Accept either argument count so the fixture is order-agnostic, and
            # still require the owner to match.
            return ({"id": CID, "project_id": None, "title": "fixture", "created_at": "x", "updated_at": "x"}
                    if args[0] == CID and OWNER in args else None)
        raise AssertionError(sql)

    async def all_rows(sql, *args):
        assert "FROM messages" in sql and args == (CID,)
        return sorted([dict(row) for row in messages], key=lambda r: r["sequence_number"])

    async def run(sql, *args):
        if "INSERT INTO messages" in sql:
            # #5226: the exchange is one atomic statement, so the bound values
            # are the conversation id, then the user row (id, conversation,
            # content, created_at), then the assistant row in the same shape.
            # The store no longer supplies a sequence number: it is allocated
            # inside the statement, so the fake allocates it the same way.
            assert len(args) == 9, args
            assert args[0] == CID and args[2] == CID and args[6] == CID
            sequence = max((row["sequence_number"] for row in messages), default=-1) + 1
            for message_id, body, created_at, role in (
                (args[1], args[3], args[4], "user"),
                (args[5], args[7], args[8], "assistant"),
            ):
                messages.append({
                    "id": message_id, "role": role, "content": body,
                    "sequence_number": sequence, "created_at": created_at,
                })
                sequence += 1
        elif sql.startswith("DELETE FROM conversations"):
            messages.clear()
        elif sql.startswith("UPDATE "):
            pass
        else:
            raise AssertionError(sql)

    store._first, store._all, store._run = first, all_rows, run
    return store, bucket, messages


def test_missing_private_full_context_fails_closed():
    store, bucket, rows = fixture()
    asyncio.run(store.append_exchange(OWNER, CID, "x" * 18000, "answer", product_scope=PRODUCT_SCOPE_CHAT))
    bucket.objects.clear()
    with pytest.raises(HistoryError, match="unavailable"):
        asyncio.run(store.get_conversation_model_context(OWNER, CID, product_scope=PRODUCT_SCOPE_CHAT))


def test_no_r2_never_claims_long_text_is_persisted():
    store, bucket, rows = fixture()
    store.full_context_bucket = None
    with pytest.raises(HistoryError, match="unavailable"):
        asyncio.run(store.append_exchange(OWNER, CID, "x" * 17000, "answer", product_scope=PRODUCT_SCOPE_CHAT))
    assert rows == []


def test_old_legacy_preview_does_not_become_model_truth():
    store, bucket, rows = fixture()
    rows.append({"id": "msg_" + "a" * 32, "role": "user", "sequence_number": 0,
                 "content": "x" * (8000 - len(HISTORY_PREVIEW_SUFFIX)) + HISTORY_PREVIEW_SUFFIX,
                 "created_at": "x"})
    with pytest.raises(HistoryError, match="unavailable"):
        asyncio.run(store.get_conversation_model_context(OWNER, CID, product_scope=PRODUCT_SCOPE_CHAT))
