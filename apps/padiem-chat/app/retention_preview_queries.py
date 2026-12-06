"""Aggregate retention candidates from two offline SQLite snapshots."""
from __future__ import annotations

import hashlib
from typing import NamedTuple

from .expired_purge import PURGE_TARGETS
from .history_constants import CONNECTOR_REQUEST_PREFIX, CONNECTOR_RUN_TITLE_PREFIX
from .history_conversation_page import TOOL_CONVERSATION_PREFIXES


class Total(NamedTuple):
    count: int
    approximate_bytes: int
    oldest_date: str | None


def utc_stamp(column: str) -> str:
    # SQLite also interprets bare numbers as Julian days. The stores use ISO dates.
    return f"CASE WHEN {column} GLOB '[0-9][0-9][0-9][0-9]-??-??*' THEN julianday({column}) END"


def _quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def total(db, table, stamp, where, values=(), *, schema="main", cte="", join="", size=None):
    if size is None:
        columns = db.execute("SELECT name FROM pragma_table_info(?, ?)", (table, schema))
        size = " + ".join(f"COALESCE(length(CAST(p.{_quoted(name)} AS BLOB)), 0)" for name, in columns)
        if not size:
            raise ValueError("missing table")
    row = db.execute(
        f"{cte} SELECT COUNT(*), COALESCE(SUM({size}), 0), date(MIN({stamp})) "
        f"FROM {schema}.{table} AS p {join} WHERE {where}", values,
    ).fetchone()
    return Total(*row)


# Keep a run if either snapshot still has a dispatch in a non-terminal state.
_OPEN_DISPATCHES = """
WITH open_dispatches AS (
    SELECT user_id, run_id, dispatch_id FROM main.oracle_mesh_dispatch
    WHERE state NOT IN ('done','failed')
    UNION
    SELECT user_id, run_id, dispatch_id FROM queue_db.oracle_mesh_dispatch
    WHERE state NOT IN ('done','failed')
)
"""


def connector_scope() -> tuple[str, tuple[str, ...]]:
    """Connector provenance plus the latest conversation, message and run activity."""
    titles = " OR ".join(f"substr(c.title,1,{len(prefix)})=?" for prefix in TOOL_CONVERSATION_PREFIXES)
    conversation_time = utc_stamp("c.updated_at")
    run_time = utc_stamp("r.updated_at")
    message_time = utc_stamp("m.created_at")
    return (
        _OPEN_DISPATCHES + f""",
        candidates AS (
            SELECT c.id, c.user_id, max(
                {conversation_time},
                COALESCE((SELECT MAX({message_time}) FROM messages m WHERE m.conversation_id=c.id),
                         {conversation_time}),
                COALESCE((SELECT MAX({run_time}) FROM claw_run_history r
                          WHERE r.conversation_id=c.id AND r.user_id=c.user_id), {conversation_time})
            ) AS activity
            FROM conversations c
            WHERE c.deleted_at IS NULL AND c.pinned=0 AND c.project_id IS NULL
                AND ({titles})
                AND EXISTS (SELECT 1 FROM claw_run_history r WHERE r.conversation_id=c.id AND r.user_id=c.user_id)
                AND NOT EXISTS (
                    SELECT 1 FROM claw_run_history r WHERE r.conversation_id=c.id AND r.user_id=c.user_id
                    AND (COALESCE(substr(r.title,1,{len(CONNECTOR_RUN_TITLE_PREFIX)}),'')<>?
                        OR r.status IN ('pending','running') OR ({run_time}) IS NULL
                        OR EXISTS (SELECT 1 FROM open_dispatches d WHERE d.user_id=r.user_id AND d.run_id=r.run_id))
                )
                AND NOT EXISTS (
                    SELECT 1 FROM messages m WHERE m.conversation_id=c.id
                    AND (({message_time}) IS NULL OR (m.role='user'
                        AND COALESCE(substr(m.content,1,{len(CONNECTOR_REQUEST_PREFIX)}),'')<>?))
                )
        )""",
        (*TOOL_CONVERSATION_PREFIXES, CONNECTOR_RUN_TITLE_PREFIX, CONNECTOR_REQUEST_PREFIX),
    )


def conversation_totals(db, cutoffs):
    cutoff = cutoffs["deleted_conversations"]
    deleted = utc_stamp("p.deleted_at")
    cte, prefix_values = connector_scope()
    connector = (cte, (*prefix_values, cutoffs["connector_conversations"]))
    return {
        "deleted_conversations": total(
            db, "conversations", deleted, f"p.deleted_at IS NOT NULL AND ({deleted}) < julianday(?)", (cutoff,),
        ),
        "deleted_messages": total(
            db, "messages", utc_stamp("c.deleted_at"),
            f"c.deleted_at IS NOT NULL AND ({utc_stamp('c.deleted_at')}) < julianday(?)",
            (cutoff,), join="JOIN conversations c ON c.id=p.conversation_id",
        ),
        "connector_conversations": total(
            db, "conversations", "c.activity", "c.activity < julianday(?)", connector[1],
            cte=connector[0], join="JOIN candidates c ON c.id=p.id",
        ),
        "connector_messages": total(
            db, "messages", "c.activity", "c.activity < julianday(?)", connector[1],
            cte=connector[0], join="JOIN candidates c ON c.id=p.conversation_id",
        ),
        "connector_runs": total(
            db, "claw_run_history", "c.activity", "c.activity < julianday(?)", connector[1],
            cte=connector[0], join="JOIN candidates c ON c.id=p.conversation_id AND c.user_id=p.user_id",
        ),
    }


def _dispatch_hash(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def connector_call_total(db, cutoff):
    db.create_function("dispatch_hash", 1, _dispatch_hash, deterministic=True)
    stamp = utc_stamp("p.created_at")
    return total(
        db, "padiem_mcp_audit", stamp,
        f"({stamp}) < julianday(?) AND (p.job_receipt_sha256 IS NULL OR NOT EXISTS ("
        "SELECT 1 FROM open_receipts r WHERE r.user_id=p.user_id AND r.sha=p.job_receipt_sha256))",
        (cutoff,), cte=_OPEN_DISPATCHES + ", open_receipts AS MATERIALIZED ("
        "SELECT user_id, dispatch_hash(dispatch_id) AS sha FROM open_dispatches)",
    )


def dated_total(db, table, column, cutoff, *, where="1", schema="main", join="", size=None):
    stamp = utc_stamp(column)
    return total(db, table, stamp, f"({stamp}) < julianday(?) AND ({where})", (cutoff,),
                 schema=schema, join=join, size=size)


def expiry_totals(db, cutoff):
    result = {}
    for target in PURGE_TARGETS:
        column = f"p.{target.column}"
        stamp = f"julianday({column},'unixepoch')" if target.column_kind == "epoch_seconds" else utc_stamp(column)
        guards = "".join(
            f" AND NOT EXISTS (SELECT 1 FROM {child} AS c WHERE c.{key}=p.{target.key_column})"
            for child, key in target.referenced_by
        )
        result[f"expired_{target.table}"] = total(
            db, target.table, stamp, f"({stamp}) < julianday(?){guards}", (cutoff,),
        )
    result["queue_expired_pc_pairing_codes"] = dated_total(
        db, "pc_pairing_codes", "p.expires_at", cutoff, schema="queue_db",
        where="NOT EXISTS (SELECT 1 FROM queue_db.pc_device_links l WHERE l.pairing_code_id=p.code_id)",
    )
    return result


_AUDIT_TABLES = {
    "ops_audit_log": "created_at",
    "password_reset_audit": "occurred_at",
    "b66_membership_audit": "changed_at",
    "b66_model_policy_audit": "changed_at",
    "central_model_policy_audit": "changed_at",
    "central_model_route_audit": "changed_at",
    "platform_admin_role_audit": "changed_at",
}


def other_totals(db, cutoffs, now):
    result = {table: dated_total(db, table, f"p.{column}", cutoffs["audit"])
              for table, column in _AUDIT_TABLES.items()}
    result.update({
        "account_deletion_audit": dated_total(db, "account_deletion_audit", "p.deleted_at", cutoffs["deletion_audit"]),
        "byok_call_usage": dated_total(db, "byok_call_usage", "p.created_at", cutoffs["byok_usage"]),
        "dismissed_claw_alerts": dated_total(
            db, "claw_task_alert", "p.updated_at", cutoffs["closed_alerts"],
            where="p.kind='alert' AND p.status='dismissed'",
        ),
        "expired_claw_document_metadata": dated_total(db, "claw_document_metadata", "p.expires_at", now),
        "expired_claw_document_originals_estimate": dated_total(
            db, "claw_document_metadata", "p.expires_at", now, where="p.deleted_at IS NULL", size="p.byte_length",
        ),
    })
    for schema, label in (("main", "chat_page_results"), ("queue_db", "queue_page_results")):
        result[label] = dated_total(
            db, "oracle_mesh_page_result", "p.stored_at", cutoffs["queue_page_results"], schema=schema,
            join=f"JOIN {schema}.oracle_mesh_dispatch d ON d.dispatch_id=p.dispatch_id",
            where="d.state IN ('done','failed')",
        )
    return result


def delivery_totals(db, cutoff):
    result = {"lovetree_ops_outbox": dated_total(db, "lovetree_ops_outbox", "p.sent_at", cutoff)}
    for outbox, delivery, key in (
        ("ops_alert_outbox", "ops_alert_delivery", "alert_id"),
        ("b66_signup_alert_outbox", "b66_signup_alert_delivery", "user_id"),
        ("b66_member_inquiries", "b66_inquiry_alert_delivery", "inquiry_id"),
    ):
        if outbox != "b66_member_inquiries":
            result[outbox] = dated_total(db, outbox, "p.delivered_at", cutoff)
        result[delivery] = dated_total(
            db, delivery, "o.delivered_at", cutoff, join=f"JOIN {outbox} o ON o.{key}=p.{key}",
        )
    return result
