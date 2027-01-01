"""Result receipts keyed by the original Oracle Mesh claim."""
from __future__ import annotations

import hashlib
import inspect

from .history_errors import HistoryError, HistoryForbidden
from .history_rows import _tagged
from .history_text import _now_iso


_SCOPE = (
    "dispatch_id", "nonce_sha256", "user_id", "run_id", "command_id", "revision_ref",
    "account_ref", "workspace_ref", "device_id", "node_ref", "root_ref", "kind",
    "command_text", "tool_call_ref",
)
_SCOPE_COLUMNS = ", ".join(_SCOPE)
_ATTEMPT_COLUMNS = ", ".join(f"a.{column}" for column in _SCOPE)
_ACTIVE = """(
    (d.state IN ('pending', 'received', 'store_failed')
        AND (COALESCE(d.termination, '') != 'cancelled' OR ? = 'cancel_ack'))
    OR (d.state = 'failed' AND d.termination = 'no_reply' AND d.result_sha256 IS NULL)
)"""
_SAME_ATTEMPT = """d.dispatch_id=oracle_mesh_result_attempts.dispatch_id
    AND d.nonce_sha256=oracle_mesh_result_attempts.nonce_sha256
    AND d.user_id=oracle_mesh_result_attempts.user_id
    AND d.node_ref=oracle_mesh_result_attempts.node_ref
    AND d.device_id=oracle_mesh_result_attempts.device_id"""


async def dispatch_pin(store, user_id, dispatch_id, attempt_ref=None):
    """The owner-scoped pin: who dispatched it and what result was already accepted."""
    if not isinstance(user_id, str) or not user_id:
        return None
    if not isinstance(dispatch_id, str) or not dispatch_id:
        return None
    if attempt_ref is not None:
        row = await store._first(
            "SELECT user_id, result_sha256, result_bytes, kind, root_ref, original_message_id "
            "FROM oracle_mesh_result_attempts WHERE dispatch_id=? AND receipt_ref=? AND user_id=?",
            dispatch_id, attempt_ref, user_id,
        )
        return store._verified(row, user_id)
    row = await store._first(
        "SELECT user_id, result_sha256, result_bytes, kind, root_ref FROM oracle_mesh_dispatch "
        "WHERE dispatch_id=?",
        dispatch_id,
    )
    return store._verified(row, user_id)


async def inspect_attempt(store, dispatch_id, nonce_digest, node_ref):
    """Find the scope without consuming a result or changing the delivery state."""
    rows = await store._first(
        f"SELECT {_SCOPE_COLUMNS}, d.tool_request_ref, d.file_path FROM oracle_mesh_dispatch d "
        "WHERE dispatch_id=? AND nonce_sha256=? AND node_ref=? "
        "AND user_id NOT LIKE 'deleted:%' UNION ALL SELECT "
        f"{_ATTEMPT_COLUMNS}, d.tool_request_ref, d.file_path FROM oracle_mesh_result_attempts a JOIN oracle_mesh_dispatch d "
        "ON d.dispatch_id=a.dispatch_id AND d.user_id=a.user_id "
        "WHERE a.dispatch_id=? AND a.nonce_sha256=? AND a.node_ref=? LIMIT 1",
        dispatch_id, nonce_digest, node_ref,
        dispatch_id, nonce_digest, node_ref,
    )
    return _tagged({**rows, "claim": "preview"}) if rows else None


async def prepare_image_receipt(store, mode, result, inspect_result) -> bool:
    """Check the typed receipt contract and return whether this is only a probe."""
    if mode not in ("probe", "consume"):
        raise HistoryError("invalid image receipt mode")
    if mode == "consume" and (
        not isinstance(result, dict)
        or type(result.get("content_is_image")) is not bool
        or inspect_result
    ):
        raise HistoryError("content_is_image must be a boolean")
    # Check both schemas on the actual operation; the distinct queue RPC
    # prevents an old queue from accepting a write after a successful probe.
    await store._first("SELECT content_is_image FROM oracle_mesh_dispatch LIMIT 1")
    await store._first("SELECT content_is_image FROM oracle_mesh_result_attempts LIMIT 1")
    return mode == "probe"


async def legacy_pin_matches(store, dispatch_id, content_sha256, content_bytes) -> bool:
    """An untyped result can replay only an identical untyped pin."""
    pinned = await store._first(
        "SELECT result_sha256, result_bytes, content_is_image FROM oracle_mesh_dispatch "
        "WHERE dispatch_id=?",
        dispatch_id,
    )
    return (
        pinned is not None
        and pinned.get("result_sha256") == content_sha256
        and pinned.get("result_bytes") == content_bytes
        and pinned.get("content_is_image") is None
    )


async def receive_attempt(store, dispatch_id, nonce_digest, node_ref, result):
    """Bind one immutable observation; only the current claim can change the job."""
    digest = result["content_sha256"]
    size = result["content_bytes"]
    termination = result["termination"]
    exit_code = result["exit_code"]
    fingerprint = result["fingerprint"]
    image = result.get("content_is_image")
    if "content_is_image" in result and type(image) is not bool:
        raise HistoryError("content_is_image must be a boolean")
    if image is not None:
        image = int(image)
    receipt_kind = "cancel_ack" if termination == "cancelled" else "result"
    receipt = "mpr_" + hashlib.sha256(f"{dispatch_id}:{nonce_digest}:{receipt_kind}".encode()).hexdigest()
    await store._batch_run([
        (
            f"INSERT OR IGNORE INTO oracle_mesh_result_attempts ({_SCOPE_COLUMNS}, receipt_kind) "
            f"SELECT {_SCOPE_COLUMNS}, ? FROM oracle_mesh_dispatch "
            "WHERE dispatch_id=? AND nonce_sha256=? AND node_ref=? "
            "AND user_id NOT LIKE 'deleted:%' UNION ALL "
            f"SELECT {_ATTEMPT_COLUMNS}, ? FROM oracle_mesh_result_attempts a "
            "JOIN oracle_mesh_dispatch d ON d.dispatch_id=a.dispatch_id AND d.user_id=a.user_id "
            "WHERE a.dispatch_id=? AND a.nonce_sha256=? AND a.node_ref=?",
            (receipt_kind, dispatch_id, nonce_digest, node_ref,
             receipt_kind, dispatch_id, nonce_digest, node_ref),
        ),
        (
            "UPDATE oracle_mesh_result_attempts SET fingerprint=?, receipt_ref=?, "
            "result_sha256=?, result_bytes=?, termination=?, exit_code=?, content_is_image=?, "
            "disposition=CASE WHEN EXISTS (SELECT 1 FROM oracle_mesh_dispatch d "
            f"WHERE {_SAME_ATTEMPT} AND {_ACTIVE}) THEN 'current' ELSE 'history' END "
            "WHERE dispatch_id=? AND nonce_sha256=? AND receipt_kind=? AND node_ref=? "
            "AND fingerprint IS NULL AND (? IS NULL OR kind='read') AND EXISTS (SELECT 1 FROM oracle_mesh_dispatch d "
            "WHERE d.dispatch_id=oracle_mesh_result_attempts.dispatch_id "
            "AND d.user_id=oracle_mesh_result_attempts.user_id) "
            "AND NOT EXISTS (SELECT 1 FROM oracle_mesh_dispatch d "
            f"WHERE {_SAME_ATTEMPT} AND d.result_sha256 IS NOT NULL "
            "AND NOT (?='result' AND d.termination='cancelled' AND d.result_bytes=0) "
            "AND (d.result_sha256<>? OR d.result_bytes IS NOT ? OR d.content_is_image IS NOT ? OR "
            "(d.termination IS NOT NULL AND "
            "(d.termination<>? OR d.exit_code IS NOT ?))))",
            (fingerprint, receipt, digest, size, termination, exit_code, image, receipt_kind,
             dispatch_id, nonce_digest, receipt_kind, node_ref, image, receipt_kind,
             digest, size, image, termination, exit_code),
        ),
        (
            "UPDATE oracle_mesh_dispatch SET state='received', result_sha256=?, result_bytes=?, "
            "termination=?, exit_code=?, content_is_image=? WHERE dispatch_id=? AND nonce_sha256=? "
            "AND EXISTS (SELECT 1 FROM oracle_mesh_result_attempts a "
            "WHERE a.dispatch_id=oracle_mesh_dispatch.dispatch_id "
            "AND a.nonce_sha256=oracle_mesh_dispatch.nonce_sha256 AND a.user_id=oracle_mesh_dispatch.user_id "
            "AND a.fingerprint=? AND a.disposition='current' AND a.finished_at IS NULL)",
            (digest, size, termination, exit_code, image, dispatch_id, nonce_digest, fingerprint),
        ),
    ])
    row = await store._first(
        "SELECT a.* FROM oracle_mesh_result_attempts a JOIN oracle_mesh_dispatch d "
        "ON d.dispatch_id=a.dispatch_id AND d.user_id=a.user_id "
        "WHERE a.dispatch_id=? AND a.nonce_sha256=? AND a.receipt_kind=? AND a.node_ref=?",
        dispatch_id, nonce_digest, receipt_kind, node_ref,
    )
    if row is None:
        return None
    if row["fingerprint"] != fingerprint:
        return {"claim": "conflict"}
    return _tagged({**row, "claim": "retry" if row["finished_at"] else "first"})


async def finish_attempt(store, dispatch_id, receipt, outcome, original_message_id):
    """Record delivery only after the original and any current projection landed."""
    await store._batch_run([
        (
            "UPDATE oracle_mesh_dispatch SET state=? WHERE dispatch_id=? "
            "AND state IN ('received', 'store_failed') AND EXISTS (SELECT 1 "
            "FROM oracle_mesh_result_attempts a WHERE a.dispatch_id=oracle_mesh_dispatch.dispatch_id "
            "AND a.nonce_sha256=oracle_mesh_dispatch.nonce_sha256 AND a.user_id=oracle_mesh_dispatch.user_id "
            "AND a.receipt_ref=? AND a.disposition='current' AND a.finished_at IS NULL)",
            (outcome, dispatch_id, receipt),
        ),
        (
            "UPDATE oracle_mesh_dispatch SET state='failed' WHERE dispatch_id=? "
            "AND state='pending' AND termination='cancelled' AND EXISTS (SELECT 1 "
            "FROM oracle_mesh_result_attempts a WHERE a.dispatch_id=oracle_mesh_dispatch.dispatch_id "
            "AND a.nonce_sha256=oracle_mesh_dispatch.nonce_sha256 AND a.user_id=oracle_mesh_dispatch.user_id "
            "AND a.receipt_ref=? AND a.disposition='history' AND a.finished_at IS NULL)",
            (dispatch_id, receipt),
        ),
        (
            "UPDATE oracle_mesh_result_attempts SET finished_at=?, original_message_id=? "
            "WHERE dispatch_id=? AND receipt_ref=? AND finished_at IS NULL "
            "AND (disposition='history' OR EXISTS (SELECT 1 FROM oracle_mesh_dispatch d "
            f"WHERE {_SAME_ATTEMPT} AND d.state=?))",
            (_now_iso(), original_message_id, dispatch_id, receipt, outcome),
        ),
    ])
    written = await store._first(
        "SELECT original_message_id FROM oracle_mesh_result_attempts "
        "WHERE dispatch_id=? AND receipt_ref=? AND finished_at IS NOT NULL",
        dispatch_id, receipt,
    )
    return written is not None and written["original_message_id"] == original_message_id


async def store_attempt_original(store, *, user_id, dispatch_id, conversation_id, message_id,
                                 raw, expected_sha256, expected_bytes, attempt_ref, media_type):
    """The attempt pin, not the newest job pin, owns these bytes."""
    row = await store._dispatch(
        "get_oracle_mesh_dispatch_pin", user_id=user_id, dispatch_id=dispatch_id, attempt_ref=attempt_ref,
    )
    if row is None:
        raise HistoryForbidden("mesh attempt is not owned by current user")
    if (
        not isinstance(raw, bytes) or len(raw) != expected_bytes
        or hashlib.sha256(raw).hexdigest() != expected_sha256
        or row["result_sha256"] != expected_sha256 or row["result_bytes"] != expected_bytes
    ):
        raise HistoryError("mesh original bytes do not match the pinned attempt")
    limit = await store._command_original_max_bytes(user_id, row)
    if media_type == "image/jpeg":
        if not raw.startswith(bytes.fromhex("ffd8ff")):
            raise HistoryError("mesh original is not a JPEG screenshot")
    elif media_type not in ("text/plain; charset=utf-8", "application/octet-stream"):
        raise HistoryError("unsupported mesh original media type")
    if limit is not None and len(raw) > limit:
        raise HistoryError("mesh original exceeds the bounded storage envelope")
    bucket = store.full_context_bucket
    if bucket is None or not callable(getattr(bucket, "put", None)):
        raise HistoryError("private full model-context storage is unavailable")
    key = store._context_key(conversation_id, message_id)
    result = bucket.put(key, raw, httpMetadata={"contentType": media_type})
    if inspect.isawaitable(result):
        result = await result
    if result is False:
        raise HistoryError("mesh original was not stored")
    return key
