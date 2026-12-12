"""#9124-10 raw result streams beside the command original.

Kept out of ``history_store_mesh.py`` by the history file-size guard: the
stream bytes are stored exactly as the PC captured them, with no decoding,
rendering or merging, under a key derived from the command original's
message id so the pair stays beside that original.
"""
from __future__ import annotations

import hashlib
import inspect

from .history_errors import HistoryError, HistoryForbidden
from .history_mesh_original import ORACLE_MESH_ORIGINAL_MAX_BYTES
from .history_store_core import _CANONICAL_RESULT_HEX_DIGITS, StoreCore


class MeshStreamStore(StoreCore):
    """One raw stdout/stderr stream per result message, stored unchanged."""

    @staticmethod
    def _stream_message_id(message_id: str, stream: str) -> str:
        digest = hashlib.sha256(
            f"{message_id}:{stream}".encode("utf-8")
        ).hexdigest()[:_CANONICAL_RESULT_HEX_DIGITS]
        return "msg_ltr_" + digest

    async def store_oracle_mesh_stream_bytes(
        self, *, user_id: str, dispatch_id: str, conversation_id: str,
        message_id: str, stream: str, raw: bytes,
        expected_sha256: str, expected_bytes: int,
    ) -> str:
        """Keep one raw PC stream beside the command original.

        Ownership is the dispatch pin row (the same owner check the original
        stores share); the stream's own digest and size are rechecked against
        the bytes before the put, because no dispatch column pins them.
        """
        if stream not in ("stdout", "stderr"):
            raise HistoryError("unsupported mesh result stream")
        if not isinstance(user_id, str) or not user_id:
            raise HistoryError("user_id is required")
        if not isinstance(raw, (bytes, bytearray)):
            raise HistoryError("stream bytes are required")
        if not isinstance(expected_sha256, str) or not expected_sha256:
            raise HistoryError("expected digest is required")
        if isinstance(expected_bytes, bool) or not isinstance(expected_bytes, int) or expected_bytes < 0:
            raise HistoryError("expected size is required")
        row = await self._dispatch(
            "get_oracle_mesh_dispatch_pin", user_id=user_id, dispatch_id=dispatch_id)
        if row is None:
            raise HistoryForbidden("mesh dispatch is not owned by current user")
        data = bytes(raw)
        if len(data) != expected_bytes or hashlib.sha256(data).hexdigest() != expected_sha256:
            raise HistoryError("mesh stream bytes do not match their digest")
        if len(data) > ORACLE_MESH_ORIGINAL_MAX_BYTES:
            raise HistoryError("mesh stream exceeds the bounded storage envelope")
        bucket = self.full_context_bucket
        if bucket is None or not callable(getattr(bucket, "put", None)):
            raise HistoryError("private full model-context storage is unavailable")
        key = self._context_key(conversation_id, self._stream_message_id(message_id, stream))
        result = bucket.put(key, data, httpMetadata={"contentType": "application/octet-stream"})
        if inspect.isawaitable(result):
            await result
        return key

    async def read_oracle_mesh_stream_bytes(
        self, *, user_id: str, dispatch_id: str, conversation_id: str,
        message_id: str, stream: str,
    ) -> bytes | None:
        """Read one stored raw stream for its owning account.

        An unknown stream name, id or foreign account returns None. A stream
        that was empty was never stored and also reads as None.
        """
        if stream not in ("stdout", "stderr"):
            return None
        if not isinstance(user_id, str) or not user_id:
            return None
        row = await self._dispatch(
            "get_oracle_mesh_dispatch_pin", user_id=user_id, dispatch_id=dispatch_id)
        if row is None:
            return None
        try:
            key = self._context_key(conversation_id, self._stream_message_id(message_id, stream))
        except HistoryError:
            return None
        bucket = self.full_context_bucket
        if bucket is None or not callable(getattr(bucket, "get", None)):
            raise HistoryError("private full model-context storage is unavailable")
        obj = bucket.get(key)
        if inspect.isawaitable(obj):
            obj = await obj
        if obj is None:
            return None
        from .workspace_storage import _read_r2_object_bytes
        return await _read_r2_object_bytes(obj)
