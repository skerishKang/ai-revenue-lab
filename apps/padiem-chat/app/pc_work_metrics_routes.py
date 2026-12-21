"""Signed Engine events and a separate authenticated Chat admin projection."""
from __future__ import annotations

import logging

import hashlib
import hmac
import json
import re
import time

from starlette.responses import JSONResponse
from starlette.routing import Route

from .b14_service_proof import MIN_PROOF_SECRET_LENGTH, PROOF_HEADER, PROOF_TIME_HEADER
from .bounded_request_body import RequestBodyTooLarge, read_bounded_request_body
from .central_model_control_routes import _central_admin
from .oracle_mesh_contract import _MAX_DESKTOP_ENGINE_BODY_BYTES
from .pc_work_metrics_store import (
    PROOF_SKEW_SECONDS, parse_query, recent_turns, record_turn, summarize_pc_work_metrics,
)
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)


def _reply(payload, status=200):
    return JSONResponse(payload, status_code=status, headers={"Cache-Control": "no-store"})


def _error(code, status):
    return _reply({"error": {"code": code}}, status)


def _verified(headers, raw, secret):
    if not isinstance(secret, str) or len(secret) < MIN_PROOF_SECRET_LENGTH:
        return False
    if len(headers.getlist(PROOF_TIME_HEADER)) != 1 or len(headers.getlist(PROOF_HEADER)) != 1:
        return False
    timestamp = headers[PROOF_TIME_HEADER]
    proof = headers[PROOF_HEADER]
    if not re.fullmatch(r"[0-9]{1,20}", timestamp) or not re.fullmatch(r"[a-f0-9]{64}", proof):
        return False
    if abs(int(time.time()) - int(timestamp)) > PROOF_SKEW_SECONDS:
        return False
    signed = timestamp.encode("ascii") + b"." + raw
    expected = hmac.new(secret.encode("utf-8"), signed, hashlib.sha256).hexdigest()
    return hmac.compare_digest(proof, expected)


async def _report(request, secret):
    try:
        raw = await read_bounded_request_body(request, max_bytes=_MAX_DESKTOP_ENGINE_BODY_BYTES)
    except RequestBodyTooLarge:
        return _error("invalid_pc_work_metrics", 413)
    if not _verified(request.headers, raw, secret):
        return _error("invalid_service_proof", 401)
    if request.headers.get("content-type", "").split(";", 1)[0].strip() != "application/json":
        return _error("invalid_pc_work_metrics", 422)
    db = getattr(request.app.state, "account_data_db", None)
    if db is None:
        return _error("pc_work_metrics_unavailable", 503)
    try:
        result = await record_turn(
            db, json.loads(raw), signed_at=int(request.headers[PROOF_TIME_HEADER])
        )
    except (ValueError, TypeError, OverflowError, RecursionError):
        return _error("invalid_pc_work_metrics", 422)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="pc_work_metrics_routes", stage="report_metrics", exc=exc)
        return _error("pc_work_metrics_unavailable", 502)
    if result["status"] in {"ledger_pending", "metrics_conflict"}:
        return _error(result["status"], 409)
    return _reply({"ok": True, **result})


async def recent_pc_work_turns(request):
    denied = await _central_admin(request)
    if denied is not None:
        return denied
    if request.scope.get("admin_view_only"):
        return _error("pc_work_metrics_forbidden", 403)
    db = getattr(request.app.state, "account_data_db", None)
    if db is None:
        return _error("pc_work_metrics_unavailable", 503)
    try:
        filters, limit = parse_query(request.query_params)
    except (ValueError, OverflowError):
        return _error("invalid_query", 422)
    try:
        turns = await recent_turns(db, filters, limit)
        summary = summarize_pc_work_metrics(turns)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="pc_work_metrics_routes", stage="recent_turns", exc=exc)
        return _error("pc_work_metrics_unavailable", 502)
    return _reply({"turns": turns, "summary": summary, "limit": limit,
                   "unit": "pc_turn", "storage_state": "bound"})


def install_pc_work_metrics(app, secret):
    """Mount the signed intake and admin projection before the static catch-all."""

    async def report_pc_work_metrics(request):
        return await _report(request, secret)

    app.router.routes[:0] = [  # tier-limit-keep: 1 인증 경로를 정적 파일 처리 앞에 삽입하는 위치
        Route("/internal/chat/pc-turn-metrics", report_pc_work_metrics, methods=["POST"]),
        Route("/api/admin/pc-work-turns", recent_pc_work_turns, methods=["GET"]),
    ]
