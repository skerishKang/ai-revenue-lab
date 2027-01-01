"""Verified attempt receipt and the acknowledgement boundary."""
from __future__ import annotations

import hashlib
import inspect
import json

from .history_errors import HistoryError
from .oracle_mesh_contract import _EXECUTOR
from .oracle_mesh_http import _error, _response


async def receive_result_attempt(history, wire, bundle):
    # Lane verification validates kind-specific data before the nonce is consumed.
    if bundle["summary"] == "untrusted-result":
        return _error(400, "oracle_mesh_result_untrusted"), None, b""
    raw = bundle.get("read_blob") if bundle.get("read_blob") is not None else bundle["desktop_blob"]
    if raw is None:
        try:
            raw = wire["content_utf8"].encode("utf-8")
        except (AttributeError, UnicodeEncodeError):
            return _error(400, "oracle_mesh_result_untrusted"), None, b""
    digest = hashlib.sha256(raw).hexdigest()
    if type(wire["content_bytes"]) is not int or wire["content_bytes"] != len(raw) or wire["content_sha256"] != digest:
        return _error(400, "oracle_mesh_result_untrusted"), None, b""
    fingerprint_fields = [digest, len(raw), wire["termination"], wire["exit_code"], bundle["desktop_note"]]
    if "content_is_image" in wire:
        fingerprint_fields.append(wire["content_is_image"])
    fingerprint = hashlib.sha256(json.dumps(
        fingerprint_fields,
        separators=(",", ":"),
    ).encode()).hexdigest()
    try:
        consume = history.consume_oracle_mesh_dispatch
        if "content_is_image" in wire:
            support = getattr(history, "supports_oracle_mesh_image_receipts", None)
            consume = getattr(history, "consume_oracle_mesh_image_receipt", None)
            if callable(support) and callable(consume):
                if await support() is not True:
                    return _error(503, "oracle_mesh_dispatch_unavailable"), None, b""
            else:
                # The direct D1 store keeps its pinned public surface. Only a
                # method explicitly declaring the new mode opts into this path;
                # a legacy **kwargs forwarder is not evidence of capability.
                direct_consume = history.consume_oracle_mesh_dispatch
                if "image_receipt_mode" not in inspect.signature(direct_consume).parameters:
                    return _error(503, "oracle_mesh_dispatch_unavailable"), None, b""
                if await direct_consume(dispatch_id="", nonce="", image_receipt_mode="probe") is not True:
                    return _error(503, "oracle_mesh_dispatch_unavailable"), None, b""
                async def consume_image(**arguments):
                    return await direct_consume(**arguments, image_receipt_mode="consume")
                consume = consume_image
        attempt = await consume(
            dispatch_id=wire["dispatch_id"], nonce=wire["nonce"], node_ref=wire["node_ref"],
            result_receipt={
                "content_sha256": digest, "content_bytes": len(raw), "fingerprint": fingerprint,
                "termination": wire["termination"], "exit_code": wire["exit_code"],
                **({"content_is_image": wire["content_is_image"]} if "content_is_image" in wire else {}),
            },
        )
    except Exception:
        return _error(503, "oracle_mesh_dispatch_unavailable"), None, b""
    if attempt is None:
        return _error(409, "oracle_mesh_dispatch_rejected"), None, b""
    if attempt.get("claim") == "conflict":
        return _error(409, "oracle_mesh_result_fingerprint_mismatch"), None, b""
    if "content_is_image" in wire:
        stored_image = attempt.get("content_is_image")
        if type(stored_image) is not int or stored_image != int(wire["content_is_image"]):
            return _error(503, "oracle_mesh_dispatch_unavailable"), None, b""
    return None, attempt, raw


async def park_result(history, dispatch_id):
    try:
        await history.mark_oracle_mesh_store_failed(dispatch_id=dispatch_id)
    except Exception:
        pass  # The same verified attempt can also resume directly from received.


async def pin_legacy_result(history, wire, digest, size):
    try:
        try:
            same = await history.record_oracle_mesh_first_result(
                dispatch_id=wire["dispatch_id"], content_sha256=digest, content_bytes=size,
                termination=wire["termination"], exit_code=wire["exit_code"],
            )
        except TypeError:
            same = await history.record_oracle_mesh_first_result(
                dispatch_id=wire["dispatch_id"], content_sha256=digest, content_bytes=size,
            )
    except Exception:
        await park_result(history, wire["dispatch_id"])
        return _error(503, "oracle_mesh_dispatch_unavailable")
    if same is not True:
        await park_result(history, wire["dispatch_id"])
        return _error(409, "oracle_mesh_result_fingerprint_mismatch")
    return None


async def store_result_attempt(history, dispatch, conversation_id, message_id, raw, media_type):
    key = await history.store_oracle_mesh_command_result(
        user_id=dispatch["user_id"], dispatch_id=dispatch["dispatch_id"],
        conversation_id=conversation_id, message_id=message_id, raw=raw,
        expected_sha256=dispatch["result_sha256"], expected_bytes=dispatch["result_bytes"],
        attempt_ref=dispatch["receipt_ref"], media_type=media_type,
    )
    if not isinstance(key, str) or not key:
        raise HistoryError("mesh attempt original was not stored")


def result_receipt(dispatch, *, status, appended, claim):
    fields = {
        "ok": True, "runId": dispatch["run_id"], "commandId": dispatch["command_id"],
        "appended": bool(appended), "status": status, "claim": claim, "executor": _EXECUTOR,
        "brokerAcknowledged": False,
    }
    if dispatch.get("receipt_ref"):
        fields["receiptId"] = dispatch["receipt_ref"]
        if dispatch["disposition"] == "history":
            fields["status"] = "historical"
    return _response(fields)
