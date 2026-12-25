"""A PC helper reports one job's own progress, output and end (#9124).

Until now every question about a running PC job went through the MeshCentral console:
start it, ask whether it ended, read its output, tell the helper the result was stored.
The console takes one exchange per PC at a time, so those questions queue behind each
other. This door lets the helper answer them before they are asked.

With device keys enabled, a helper signs each report with its registered Ed25519 key.
The queue verifies that proof and the active link for the job's owner and actual PC.

In the legacy mode, the claim hands the executor one key
per dispatch (`OracleMeshReturnSource.helper_report_key`), the executor passes it to the
PC with the start of that job, and the helper signs every report with it. The key is not
the channel secret, not a user token and not a device key: it names one job and can only
add reports to it. A request without a matching proof is answered with the same fixed
404 whether or not the job exists.

One report is one POST:

    X-Padiem-Report-Dispatch: dsp_<32 hex>
    X-Padiem-Report-Seq: 1, 2, 3 ... in order, one more each time
    X-Padiem-Report-Proof: HMAC-SHA256(key, "mesh-helper-report:v1\\n" + dispatch
                                             + "\\n" + seq + "\\n" + sha256(body))
    body: {"kind": "started"}
          {"kind": "running"}
          {"kind": "stdout" | "stderr", "data": "<base64 of one piece>"}
          {"kind": "final", "status": "ok" | "error" | "cancelled", "exit_code": ...,
           "stdout_bytes": n, "stdout_sha256": "...", "stderr_bytes": n, "stderr_sha256": "..."}

Several reports of one job in one request, for a helper that was told so with its job (one trip, #9124):

    X-Padiem-Report-Seq: the sequence of the first of them; the others follow without a gap
    body: {"kind": "bundle", "reports": ["<the body of one report, exactly as it would be sent alone>", ...]}

They are taken all together or not at all, by the rules of the single reports: each keeps its own sequence and
the digest of its own body, so any of them may be sent again alone. An end is the last of them. The answer
to a bundle that is not the end also says ``"cancelled": true | false`` when the queue is sure of it.

The proof covers the headers and the body's digest. The report is parsed and stored
after authentication. The answer names the next sequence the
inbox expects, which is where a helper that lost an answer resumes. Sending a sequence
again with the same body is how it asks "is the result stored?": the answer says
`released` once Chat has recorded the result, and only then may the helper drop its copy.

This module only verifies and forwards (``pc_helper_result_store`` may store what a final
completed). The inbox, the order and the bytes live in the PC queue (`accept_helper_report`), next to the dispatch rows they belong to.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
import time
from typing import Any
from urllib.parse import urlsplit

from starlette.requests import Request
from starlette.responses import JSONResponse

from .oracle_mesh_contract import ORACLE_MESH_HELPER_REPORT_PATH
from .oracle_mesh_http import _channel_source, _error, _response
from .pc_device_key_wire import (
    REPORT_NONCE_HEADER, REPORT_PUBLIC_HEADER, REPORT_TIME_HEADER, source_digest, valid_report_proof,
)
from .pc_helper_result_store import look_again, stored_answer

HELPER_REPORT_PATH = ORACLE_MESH_HELPER_REPORT_PATH
DISPATCH_HEADER = "X-Padiem-Report-Dispatch"
SEQ_HEADER = "X-Padiem-Report-Seq"
PROOF_HEADER = "X-Padiem-Report-Proof"
#: The executor names this on its poll once it can pass a report key on to the PC. An
#: executor that does not ask is never handed one, so nothing new reaches an older one.
POLL_OPT_IN_HEADER = "X-Oracle-Mesh-Helper-Report"
OUTPUT_KINDS = ("stdout", "stderr")
REPORT_KINDS = ("started", "running", *OUTPUT_KINDS, "final")
FINAL_STATUSES = ("ok", "error", "cancelled")
FINAL_KEYS = frozenset({
    "kind", "status", "exit_code",
    "stdout_bytes", "stdout_sha256", "stderr_bytes", "stderr_sha256",
})
PIECE_BYTES = 256 * 1024  # tier-limit-keep: 3 one output piece; a longer output is more pieces, never a cut
BODY_BYTES = 400_000  # tier-limit-keep: 6 read before any proof; one base64 piece and its envelope fit
_DISPATCH = re.compile(r"dsp_[0-9a-f]{32}")
_SEQ = re.compile(r"[1-9][0-9]{0,8}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_REFUSALS = {
    "out_of_order": (409, "helper_report_out_of_order"),
    "conflict": (409, "helper_report_conflict"),
    "closed": (409, "helper_report_closed"),
    "stale_attempt": (409, "helper_report_stale_attempt"),
    "output_mismatch": (409, "helper_report_output_mismatch"),
    "too_large": (413, "helper_report_job_too_large"),
}

__all__ = [
    "BODY_BYTES", "DISPATCH_HEADER", "FINAL_STATUSES", "HELPER_REPORT_PATH", "OUTPUT_KINDS",
    "PIECE_BYTES", "POLL_OPT_IN_HEADER", "PROOF_HEADER", "REPORT_KINDS", "SEQ_HEADER",
    "helper_report_fields", "oracle_mesh_helper_report", "public_report_url", "read_report", "read_reports",
]


def public_report_url(base: Any) -> str | None:
    """The door's address on a bare https origin, or None for anything else."""
    if not isinstance(base, str) or not base:
        return None
    url = base.rstrip("/") + HELPER_REPORT_PATH
    try:
        parsed = urlsplit(url)
    except ValueError:
        return None
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
            or parsed.query or parsed.fragment or parsed.path != HELPER_REPORT_PATH):
        return None
    return url


def helper_report_fields(request: Request, mesh_source: Any, dispatch: dict[str, Any],
                         user_mode: bool) -> dict[str, str]:
    """What a claim adds so the PC can report this one job itself; usually nothing.

    Three things must all hold: the job runs through the user helper, the executor
    asked for the key on this poll, and this deployment switched the report lane on by
    naming the address the door is public at. Any of them missing leaves the claim
    exactly as it was.
    """
    if user_mode is not True or (dispatch.get("kind") or "read") != "command":
        return {}
    if request.headers.get(POLL_OPT_IN_HEADER, "") != "1":
        return {}
    settings = getattr(request.app.state, "settings", None)
    url = public_report_url(getattr(settings, "helper_report_base_url", None))
    if url is None:
        return {}
    if getattr(settings, "pc_device_keys_enabled", False) is True:
        # Direct helpers authenticate with the key from registration. The claim
        # no longer carries a second credential for the same report lane.
        return {"helper_report_url": url}
    return {
        "helper_report_url": url,
        "helper_report_key": mesh_source.helper_report_key(dispatch["dispatch_id"]),
    }


def _whole(value: Any) -> bool:
    return type(value) is int and value >= 0


def read_report(raw: bytes) -> dict[str, Any] | None:
    """One report body as the inbox takes it, or None when it is not one.

    #9124-11: a body may name its helper attempt (``attempt``, optional for
    older helpers). The inbox compares it with the jobs table's current attempt,
    so late reports from a replaced attempt cannot erase the current output.
    """
    try:
        body = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if type(body) is not dict:
        return None
    attempt = body.get("attempt")
    if attempt is not None and (type(attempt) is not int or attempt < 1):
        return None
    named = {"attempt": attempt} if attempt is not None else {}
    kind = body.get("kind")
    if kind in ("started", "running"):
        return {"kind": kind, **named} if set(body) <= {"kind", "attempt"} else None
    if kind in OUTPUT_KINDS:
        data = body.get("data")
        if set(body) - {"kind", "data", "attempt"} or not isinstance(data, str):
            return None
        try:
            piece = base64.b64decode(data, validate=True)
        except (binascii.Error, ValueError):
            return None
        if not piece or len(piece) > PIECE_BYTES:
            return None
        return {"kind": kind, "data": data, **named}
    if kind != "final" or not FINAL_KEYS <= set(body) or set(body) - FINAL_KEYS - {"attempt"}:
        return None
    status, exit_code = body["status"], body["exit_code"]
    if status not in FINAL_STATUSES or (exit_code is not None and type(exit_code) is not int):
        return None
    if status == "ok" and exit_code is None:
        return None
    for stream in OUTPUT_KINDS:
        digest = body[stream + "_sha256"]
        if not _whole(body[stream + "_bytes"]) or not isinstance(digest, str) \
                or not _DIGEST.fullmatch(digest):
            return None
    return {"kind": "final",
            "final": {key: body[key] for key in sorted(FINAL_KEYS - {"kind"})}, **named}


def read_reports(raw: bytes) -> list[tuple[str, dict[str, Any]]] | None:
    """The reports of one bundle in order, each with the digest of its own body; None when it is not one."""
    try:
        body = json.loads(raw.decode("utf-8"))
        texts = body["reports"] if type(body) is dict and set(body) == {"kind", "reports"} else None
        if body["kind"] != "bundle" or type(texts) is not list or not texts:
            return None
        singles = [text.encode("utf-8") for text in texts]
    except (AttributeError, KeyError, TypeError, ValueError):
        return None
    reports = [read_report(single) for single in singles]
    if (any(report is None for report in reports)
            or any(report["kind"] == "final" for report in reports[:-1])  # tier-limit-keep: 1 security: refuse a bundle whose end is not its last report
            or len({report.get("attempt") for report in reports}) != 1):
        return None
    return [(hashlib.sha256(single).hexdigest(), report) for single, report in zip(singles, reports)]


async def _bounded_body(request: Request) -> bytes | None:
    declared = request.headers.get("content-length")
    if declared is not None and (not declared.isdecimal() or int(declared) > BODY_BYTES):
        return None
    pieces, size = [], 0
    async for piece in request.stream():
        size += len(piece)
        if size > BODY_BYTES:
            return None
        pieces.append(piece)
    return b"".join(pieces)


def _answer(outcome: Any) -> JSONResponse:
    if not isinstance(outcome, dict):
        return _error(503, "helper_report_unavailable")
    word = outcome.get("outcome")
    if word == "invalid":
        return _error(400, "helper_report_invalid")
    if word == "throttled":
        response = _error(429, "helper_report_throttled")
        response.headers["Retry-After"] = str(outcome["retry_after"])
        return response
    if word == "released":
        return _response({"ok": True, "released": True})
    next_seq = outcome.get("next_seq")
    if not _whole(next_seq):
        # The inbox does not know this job, or the report lane is switched off there.
        return _error(404, "not_found")
    if word in ("accepted", "duplicate"):
        stopped = outcome.get("cancelled")
        return _response({"ok": True, "received": word, "next_seq": next_seq, "released": False,
                          **({"cancelled": stopped} if type(stopped) is bool else {})})
    status, code = _REFUSALS.get(word, (503, "helper_report_unavailable"))
    return _response({"ok": False, "error": {"code": code}, "next_seq": next_seq}, status)


def _device_proof(request: Request) -> dict[str, str] | None:
    names = (REPORT_PUBLIC_HEADER, REPORT_TIME_HEADER, REPORT_NONCE_HEADER, PROOF_HEADER)
    if any(len(request.headers.getlist(name)) != 1 for name in (
        DISPATCH_HEADER, SEQ_HEADER, *names,
    )):
        return None
    public, sent_at, nonce, signature = (request.headers[name] for name in names)
    if not valid_report_proof(public, sent_at, nonce, signature):
        return None
    return {"public": public, "sent_at": sent_at, "nonce": nonce, "signature": signature,
            "source_sha256": source_digest(request)}


async def oracle_mesh_helper_report(request: Request) -> JSONResponse:
    """Verify one signed report and hand it to the inbox; see the module text."""
    started = time.monotonic()
    device_keys_on = getattr(request.app.state, "pc_device_keys_enabled", False) is True
    mesh_source = None if device_keys_on else _channel_source(request)
    call = getattr(getattr(request.app.state, "queue_client", None), "call", None)
    if not callable(call) or (not device_keys_on and mesh_source is None):
        return _error(404, "not_found")
    dispatch_id = request.headers.get(DISPATCH_HEADER, "")
    seq = request.headers.get(SEQ_HEADER, "")
    if not (_DISPATCH.fullmatch(dispatch_id) and _SEQ.fullmatch(seq)):
        return _error(404, "not_found")
    proof = request.headers.get(PROOF_HEADER, "")
    device_proof = None
    if device_keys_on:
        device_proof = _device_proof(request)
        if device_proof is None:
            return _error(404, "not_found")
    elif not _DIGEST.fullmatch(proof):
        return _error(404, "not_found")
    try:
        raw = await _bounded_body(request)
    except Exception:
        return _error(400, "helper_report_invalid")
    if raw is None:
        return _error(413, "helper_report_too_large")
    if device_proof is not None:
        try:
            outcome = await call("accept_helper_report", dispatch_id=dispatch_id, seq=int(seq),
                                 encoded_body=base64.b64encode(raw).decode("ascii"),
                                 device_proof=device_proof)
        except Exception:
            look_again(request.app)      # the queue may have taken a final whose answer was lost
            return _error(503, "helper_report_unavailable")
        # With its switch on, this host stores a finished result itself before it answers.
        return _answer(await stored_answer(request.app, dispatch_id, outcome, started))
    body_sha256 = hashlib.sha256(raw).hexdigest()
    if not mesh_source.helper_report_proof_matches(dispatch_id, seq, body_sha256, proof):
        return _error(404, "not_found")
    report = read_report(raw)
    if report is None:
        return _error(400, "helper_report_invalid")
    try:
        outcome = await call("accept_helper_report", dispatch_id=dispatch_id, seq=int(seq),
                             body_sha256=body_sha256, **report)
    except Exception:
        # Nothing was acknowledged, so the helper sends the same sequence again.
        return _error(503, "helper_report_unavailable")
    return _answer(outcome)
