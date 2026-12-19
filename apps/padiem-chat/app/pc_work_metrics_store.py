"""One immutable start and at most one final snapshot for each PC work turn."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import re
import secrets
import sys
import time
from typing import Any

from padiem_ai_core.pc_work_metrics import (
    PC_METRIC_COMPACTION_TOKEN_KEYS, PC_METRIC_COUNTERS, PC_METRIC_LIFECYCLE_COUNTERS,
    validate_pc_work_metrics,
)

from .auth_validation_cache import account_deletion_allowed_sql
from .d1_rows import rows_from_result


PROOF_SKEW_SECONDS = 60  # tier-limit-keep: 1 B14 서버 간 서명 유효 시간과 동일
_PC_PROOF_TAG = "deny:pc-turn"
_TOOL_COUNTERS = PC_METRIC_COUNTERS
_COUNTERS = (
    *PC_METRIC_COUNTERS, "truncated_bytes", "model_calls", "model_input_tokens",
    "model_input_tokens_observed", "model_input_tokens_missing_calls",
    "model_input_tokens_estimated", "tool_result_tokens_estimated", "tool_result_input_ratio",
    *PC_METRIC_LIFECYCLE_COUNTERS, *PC_METRIC_COMPACTION_TOKEN_KEYS,
)
_SCOPE = "product = ? AND subject_ref = ? AND session_ref = ?"


def _identity(body):
    product, subject, session = body["product"], body["subject_ref"], body["session_ref"]
    if product not in ("chat", "claw"):
        raise ValueError
    if not isinstance(subject, str) or not re.fullmatch(r"(?:sub|usr)_[A-Za-z0-9_-]{1,128}", subject):
        raise ValueError
    if not isinstance(session, str) or not re.fullmatch(r"pcturn_[a-f0-9]{64}", session):
        raise ValueError
    return product, subject, session


def revoke_turn_proofs(db, user_id, subjects):
    """Fence known subjects and prior owners before the same batch deletes turns."""
    # The shared login can survive a Chat-only withdrawal. Only fence PC reports,
    # not the shared login. Even a never-delivered proof can be dated one
    # full skew ahead at withdrawal, then verify for another skew after that.
    # The timestamp is integral and the allowed skew inclusive, so retain the
    # digest through the *end* of the last second a previous proof can verify.
    def marker(source, *values):
        return db.prepare(
            "INSERT INTO auth_validation_cache "
            "(kind, owner_id, session_hash, product_user_id, valid_until) "
            "SELECT 'shared', ?, digest, '__revoked__', MAX(unixepoch('now') + ?, latest) + ? "
            f"FROM ({source}) WHERE digest IS NOT NULL "
            "ON CONFLICT(kind,owner_id,session_hash) DO UPDATE SET "
            "valid_until=MAX(auth_validation_cache.valid_until, excluded.valid_until)"
        ).bind(_PC_PROOF_TAG, PROOF_SKEW_SECONDS, PROOF_SKEW_SECONDS + 1, *values)

    statements = [marker(
        "SELECT ? AS digest, COALESCE(MAX(last_proof_at), 0) AS latest "
        "FROM chat_pc_work_turns WHERE subject_ref=?",
        hashlib.sha256(subject.encode()).hexdigest(), subject,
    ) for subject in subjects]
    if user_id is not None:
        # A transient link can vanish before withdrawal. Use only PC ownership,
        # never these historical mappings to delete another service's records.
        statements.append(marker(
            "SELECT subject_hash AS digest, MAX(last_proof_at) AS latest "
            "FROM chat_pc_work_turns WHERE product_user_id=? GROUP BY subject_hash", user_id,
        ))
    return statements


def _turn_owner(subject, signed_at):
    if subject.startswith("usr_"):
        return "SELECT ? AS product_user_id", (subject,)
    # Resolve all candidates before checking age: a newer conflicting owner
    # still counts. If the sole link vanished before the first turn, only the
    # new profile's creation time fences a proof from the previous generation.
    return (
        "SELECT id AS product_user_id FROM users WHERE id=(SELECT "
        # COUNT/MIN make one aggregate row without GROUP BY, so every SQLite accepts it.
        "CASE WHEN COUNT(*)=1 THEN MIN(id) END FROM ("
        "SELECT id FROM users WHERE provider_subject=? "
        "UNION SELECT u.id FROM control_plane_identity_shadow s JOIN users u "
        "ON u.id=s.product_user_id WHERE s.canonical_subject_id=? "
        "UNION SELECT u.id FROM auth_account_link_cache l JOIN users u "
        "ON u.id=l.product_user_id WHERE l.owner_id=? AND l.valid_until>unixepoch('now')"
        ")) "
        "AND date(substr(created_at,1,10),'+0 days')=substr(created_at,1,10) "
        "AND ? > CAST(strftime('%s',created_at) AS INTEGER) + ?",
        ("shared:" + subject, subject, subject, signed_at, PROOF_SKEW_SECONDS),
    )


def _proof_allowed(subject, signed_at):
    # The deletion audit hashes the local ID, never the canonical subject.
    if subject.startswith("usr_"):
        # A deterministic ID can be reissued. A proof dated one skew ahead
        # at withdrawal remains valid for another skew beyond that timestamp.
        cutoff = int(time.time()) - 2 * PROOF_SKEW_SECONDS
        return (
            "NOT EXISTS (SELECT 1 FROM account_deletion_audit WHERE user_id_hash=? "
            "AND (unixepoch(deleted_at)>=? OR NOT EXISTS (SELECT 1 FROM users "
            "WHERE id=? AND julianday(created_at)>julianday(deleted_at))))",
            (hashlib.sha256(subject.encode("utf-8")).hexdigest(), cutoff, subject),
        )
    # Full withdrawal also sets the existing shared-account revocation fence.
    allowed, values = account_deletion_allowed_sql(subject)
    return (
        allowed + " AND NOT EXISTS (SELECT 1 FROM auth_validation_cache "
        "WHERE kind='shared' AND owner_id=? AND session_hash=? AND valid_until>?) "
        "AND unixepoch('now')<=?",
        (*values, _PC_PROOF_TAG, hashlib.sha256(subject.encode()).hexdigest(),
         signed_at + PROOF_SKEW_SECONDS, signed_at + PROOF_SKEW_SECONDS),
    )


async def record_turn(db, body, *, signed_at: int):
    fields = {"event", "product", "subject_ref", "session_ref"}
    if not isinstance(body, dict):
        raise ValueError
    now = datetime.now(timezone.utc).isoformat(timespec="microseconds")
    if body.get("event") == "start" and set(body) == fields:
        identity = _identity(body)
        allowed, values = _proof_allowed(identity[1], signed_at)
        owner, owner_values = _turn_owner(identity[1], signed_at)
        digest = hashlib.sha256(identity[1].encode()).hexdigest() if identity[1].startswith("sub_") else None
        # Recheck the verified timestamp at the write, not in a separate read.
        # Duplicate starts can only advance the proof watermark, never the turn.
        result = await db.prepare(
            "INSERT INTO chat_pc_work_turns "
            "(product,subject_ref,session_ref,log_id,started_at,last_proof_at,subject_hash,product_user_id) "
            f"SELECT ?,?,?,?,?,?,?,product_user_id FROM ({owner}) WHERE {allowed} "
            "ON CONFLICT(product,subject_ref,session_ref) DO UPDATE SET "
            "last_proof_at=MAX(last_proof_at,excluded.last_proof_at) "
            "WHERE chat_pc_work_turns.product_user_id=excluded.product_user_id RETURNING log_id"
        ).bind(*identity, "pct_" + secrets.token_hex(16), now, signed_at, digest, *owner_values, *values).run()
        if not rows_from_result(result):
            return {"status": "ledger_pending"}
        return {"status": "started"}
    if body.get("event") != "complete" or set(body) != fields | {"metrics"}:
        raise ValueError
    identity = _identity(body)
    metrics = validate_pc_work_metrics(body["metrics"])
    if (metrics["turn_id"] != identity[2] or not metrics["model_calls"]
            or metrics["outcome"] == "running" or metrics["outcome_reason"] == "in_progress"):
        raise ValueError
    encoded = json.dumps(metrics, sort_keys=True, separators=(",", ":"), allow_nan=False)
    # The NULL predicate, not the following read, decides the race. Neither
    # a late start nor a second final can change the winning snapshot or time.
    allowed, values = _proof_allowed(identity[1], signed_at)
    owner, owner_values = _turn_owner(identity[1], signed_at)
    allowed += f" AND product_user_id=({owner})"
    values = (*values, *owner_values)
    await db.prepare(
        "UPDATE chat_pc_work_turns SET pc_work_metrics_json=?,pc_work_metrics_recorded_at=?,"
        "last_proof_at=MAX(last_proof_at,?) WHERE " + _SCOPE +
        " AND pc_work_metrics_json IS NULL AND " + allowed
    ).bind(encoded, now, signed_at, *identity, *values).run()
    row = await db.prepare(
        "SELECT log_id,pc_work_metrics_json FROM chat_pc_work_turns WHERE " + _SCOPE +
        " AND " + allowed
    ).bind(*identity, *values).first()
    if not row or row["pc_work_metrics_json"] is None:
        return {"status": "ledger_pending"}
    if row["pc_work_metrics_json"] != encoded:
        return {"status": "metrics_conflict"}
    return {"status": "recorded", "log_id": row["log_id"]}


_FILTERS = {
    "product": "product = ?", "subject_ref": "subject_ref = ?", "session_ref": "session_ref = ?",
    "since": "started_at >= ?", "until": "started_at <= ?",
}


def parse_query(params):
    from padiem_ai_core.tier_limits import limits_for_admin

    if set(params) - (_FILTERS.keys() | {"limit"}) or len(params.multi_items()) != len(params):
        raise ValueError
    # B14 uses the ordinary page size as the default, not an administrator ceiling.
    limit = int(params["limit"]) if "limit" in params else limits_for_admin(False).ledger_default_page_rows
    maximum = limits_for_admin(True).ledger_page_rows
    if limit < 1 or limit > sys.maxsize or (maximum is not None and limit > maximum):
        raise ValueError
    filters = {}
    for name in _FILTERS:
        value = params.get(name, "").strip()
        if not value:
            continue
        if name in {"since", "until"}:
            stamp = datetime.fromisoformat(value)
            if stamp.tzinfo is None:
                raise ValueError
            value = stamp.astimezone(timezone.utc).isoformat(timespec="microseconds")
        filters[name] = value
    return filters, limit


async def recent_turns(db, filters, limit):
    where = " WHERE " + " AND ".join(_FILTERS[key] for key in filters) if filters else ""
    result = await db.prepare(
        "SELECT log_id,product,subject_ref,session_ref,NULL AS origin_request_id,started_at,"
        "pc_work_metrics_json,pc_work_metrics_recorded_at FROM chat_pc_work_turns" + where +
        " ORDER BY COALESCE(pc_work_metrics_recorded_at,started_at) DESC,log_id DESC LIMIT ?"
    ).bind(*filters.values(), limit).run()
    turns = []
    for item in rows_from_result(result):
        row = dict(item)
        raw = row.pop("pc_work_metrics_json")
        row["metrics"] = validate_pc_work_metrics(json.loads(raw)) if raw is not None else None
        row["metrics_status"] = "finalized" if raw is not None else "not_finalized"
        turns.append(row)
    return turns


# Match the existing recent-turn projection, including unknown counters and ties.
def summarize_pc_work_metrics(turns: list[dict[str, Any]]) -> dict[str, Any]:
    """Summarise the actual recent rows, retaining missing and estimated values."""
    metrics = [row["metrics"] for row in turns if row["metrics"] is not None]
    unfinished = len(turns) - len(metrics)
    counters = {}
    for key in _COUNTERS:
        values = [row[key] for row in metrics if row.get(key) is not None]
        counters[key] = {
            "average": sum(values) / len(values) if values else None,
            "max": max(values) if values else None,
            "observed_turns": len(values), "missing_turns": len(turns) - len(values),
        }
    outcomes: dict[str, int] = {}
    reasons: dict[str, int] = {}
    if unfinished:
        outcomes["not_finalized"] = unfinished
        reasons["not_finalized"] = unfinished
    tools: dict[str, dict[str, Any]] = {}
    for row in metrics:
        outcomes[row["outcome"]] = outcomes.get(row["outcome"], 0) + 1
        reasons[row["outcome_reason"]] = reasons.get(row["outcome_reason"], 0) + 1
        for tool_id, counts in row["tool_calls"].items():
            target = tools.setdefault(tool_id, {"tool_id": tool_id,
                                              **{key: 0 for key in _TOOL_COUNTERS}})
            for key in _TOOL_COUNTERS:
                target[key] += counts[key]
    return {
        "turn_count": len(turns), "measured_turn_count": len(metrics),
        "outcomes": outcomes, "outcome_reasons": reasons,
        "counters": counters,
        "tools": sorted(tools.values(), key=lambda tool: (-tool["pc_round_trips"],
                                                         -tool["calls"], tool["tool_id"])),
        "truncation_ranking": sorted(tools.values(), key=lambda tool: (
            -tool["truncation_count"], tool["tool_id"])),
        "timeout_ranking": sorted(tools.values(), key=lambda tool: (
            -tool["timeout_count"], tool["tool_id"])),
        "token_ratio_basis": "utf8_bytes_div4_estimate",
        "metrics_source": "engine_reported",
    }
