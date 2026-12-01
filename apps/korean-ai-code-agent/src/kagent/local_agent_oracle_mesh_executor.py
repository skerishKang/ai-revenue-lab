"""#4139 — Oracle-side executor for the server-server MeshCentral read.

Runs on the Oracle management host. One loop: claim the oldest dispatch from
the Chat server over the deployment channel secret, read the named file with
the OFFICIAL ``meshctrl.js`` client, and submit the outcome back. The
executor never mints approval or broker evidence, never invents a binding,
and never re-reads the PC file on a retry: a transient store failure is
answered by resending the bytes it already holds.
"""
from __future__ import annotations
from padiem_ai_core.powershell_literal import PS_SINGLE_QUOTES, ps_literal
from .local_agent_user_helper_guards import (
    USER_SESSION_UNAVAILABLE,
    USER_HELPER_PIPE_PREFIX,
    USER_HELPER_TASK_PATH,
    USER_HELPER_TASK_NAME,
    USER_HELPER_SECRET_FOLDER,
    USER_HELPER_PIPE_GUARD_PS,
    USER_HELPER_SECRET_PATH_GUARD_PS,
)
from .local_agent_gate_left import GateLeft
from .pc_correlation import run_hash as _pc_run_hash
from . import local_agent_mesh_command_phases as phases, local_agent_mesh_stall_watch as stall
from .pairing_tag_recarry import PAIRING_TAG_RECARRY_SECONDS, mark_carried, should_carry
from .presence_connected_carry import ConnectedCarry
from .local_agent_result_payload import result_payload

import base64
import hashlib
import hmac
import inspect
import json
import os
import re
import ssl
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import nullcontext
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import Any, Callable, Optional

from .contracts import ContractError
from .local_agent_meshcentral_private_reader import (
    MeshCentralDownloadFailed,
    MeshCentralReadRequestRefused,
    MeshCentralReadTooLarge,
    MeshCentralReadRefused,
    MeshCentralReadTimeout,
)
from .local_agent_pc_image_transport import image_for_transport, IMAGE_WIRE_PREVIEW_THRESHOLD
from .local_agent_pc_image_preview import preview_script, preview_bytes
from .local_agent_meshcentral_command_port import (
    _MAX_ARGV_ELEMENT_BYTES as _OS_ARGV_ELEMENT_BYTES,
)
from .local_agent_helper_attachment import pipe_client_template
from .local_agent_mesh_user_heartbeat import USER_HELPER_TRANSPORT_HEARTBEAT_PS
from .local_agent_mesh_console_minute import console_exchange
from .local_agent_oracle_background_shell import run_background_with_console, run_dispatch_command
from .local_agent_oracle_user_mode import (
    acknowledge_user_mode_result,
    end_user_mode_job as _end_user_mode_job_impl,
    parse_user_helper_receipt,
    run_user_mode_command,
)
from .reparse_guard import walk_hits_reparse_point
from .local_agent_user_helper_outcome import parse_user_helper_outcome, session_refused, parse_session_helper_outcome
from .local_agent_session_request import (
    SessionRequestRefused, prepare_session_command, session_material,
    background_session_error, session_enabled as session_enabled_from_env, valid_polled_session_input, session_transport_failure,
)

_DEVICE_ID_RAW = re.compile(r"^[A-Za-z0-9_.$:@+\-]{1,256}\Z")


def user_helper_pipe_suffix(device_id: str) -> str:
    if not isinstance(device_id, str) or _DEVICE_ID_RAW.fullmatch(device_id) is None:
        raise ValueError("device_id is not a device identifier")
    return "dev_" + hashlib.sha256(device_id.encode("utf-8")).hexdigest()[:32]


def user_helper_pipe_name(device_id: str) -> str:
    return USER_HELPER_PIPE_PREFIX + user_helper_pipe_suffix(device_id)

#: Same path the Chat worker mounts. Executor and server must agree exactly.
POLL_PATH = "/api/claw/connector/mesh-reads/poll"
RESULT_PATH = "/api/claw/connector/mesh-reads/result"
#: The owner's stop, read back while a command is already running. One dispatch id
#: in, one boolean out; nothing is claimed and nothing is written.
CANCEL_PATH = "/api/claw/connector/mesh-reads/cancel"
#: #5997: a live claim is renewed while the command still runs. The server's lease is
#: one minute, so a third of it keeps a healthy executor always ahead of expiry while a
#: dead one stops renewing and is re-delivered by the same lease as before. Nothing
#: here is a time ceiling: the command runs until the console answers.
LEASE_RENEW_PATH = "/api/claw/connector/mesh-reads/renew"
RENEW_INTERVAL_SECONDS = 20
#: #7562: one renewal may not outlive the lease it is renewing. With the ordinary
#: channel deadline (90 s, below) a single held-up renewal let the 60 s lease run
#: out while the command was still running, and the work was handed out again. A
#: renewal now gives up after this long and the next one follows after
#: RENEW_RETRY_SECONDS, so several attempts fit inside one lease:
#: 20 s wait + 10 s, then 5 s + 10 s, then 5 s + 10 s ends at 60 s.
RENEW_REQUEST_TIMEOUT_SECONDS = 10
RENEW_RETRY_SECONDS = 5
#: What the loop waits after a round that asked for work and got none. A poll already
#: holds five seconds on the live channel and the lane answers the moment a dispatch
#: exists, so an empty answer is a fact about the queue rather than a timeout, and the
#: next ask may come later.
#: The ceiling is a measurement, not a product rule: the beat that says "this executor
#: is alive and this PC was reachable" rides the poll body, and the product calls a
#: presence row stale at 180 seconds
#: (`apps/padiem-chat/app/claw_local_access_source.py:102`,
#: `MESH_PRESENCE_MAX_AGE_SECONDS`) while the connector watch alarms at 300
#: (`.github/scripts/connector_lane_watch.py:59`, `BEAT_STALL_SECONDS`). Sixty seconds
#: of gap plus the five the lane already holds leaves a beat at most 65 seconds old -
#: 2.8 times inside the freshness the product actually acts on. What it costs is one
#: longer wait before a dispatch that arrives into a quiet lane is claimed, measured in
#: `docs/architecture/PADIEM_CONNECTOR_IDLE_POLL_BACKOFF_4139_20261029.md` together with
#: the rounds per minute before and after.
IDLE_POLL_BASE_SECONDS = 1
IDLE_POLL_MAX_SECONDS = 60
COM2_IDLE_POLL_MAX_SECONDS = 10
#: An idle loop says so at most this often. The counter line is printed only on a
#: round that carried work, so without this a quiet lane looks like a lost counter.
IDLE_HEARTBEAT_SECONDS = 300
#: Only an empty answer from the lane earns a longer wait. A round this host skipped -
#: the failover gate closed, or a held result still waiting to be sent - proves nothing
#: about the queue, and backing off there would slow exactly the moment a handover needs
#: the new host to start claiming at once.
ROUND_IDLE = "idle"
ROUND_SKIPPED = "skipped"
ROUND_WORKED = "worked"
#: #6106 follow-up: before anything on a customer PC is ended, the executor asks the
#: server whether that PC has a live claim at all. The connector's own map covers the
#: host it runs on; this is the only view that also covers the failover partner
#: (#5462), which can hold a claim on the same PC during a handover. One node
#: reference and the asker's own dispatch id in, one boolean out — the same read-only
#: shape, the same channel proof and the same ownership boundary as poll.
BUSY_PATH = "/api/claw/connector/mesh-reads/busy"
#: #5881 follow-on: the result submission is the one leg the 컴2 queue does not serve.
#: Framing the answer and writing the conversation rows stay in the Chat Worker, which
#: asks the queue only for the atomic consume. So when the claim lane is answered on
#: this host, a submission still travels to the Worker - by path, not by a second
#: switch that could be set wrong.
CHAT_ONLY_PATHS = frozenset({RESULT_PATH})
#: A channel request may never own the loop indefinitely. One host met a half-dead
#: TCP path on a single poll and blocked for 5 h 36 m with no log line at all (last
#: send and last receive 20,125 s apart, 1,971 of 3,099 bytes retransmitted), so no
#: dispatch was claimable on any PC meanwhile. This is a transport deadline on the
#: socket only - a command still runs until the console answers, by owner decision.
CHANNEL_SOCKET_TIMEOUT_SECONDS = 90
#: How long without a completed channel round means the loop itself is stuck. Only
#: the loop is watched, because while a command runs the renewer answers every
#: RENEW_INTERVAL_SECONDS and the console is the thing with no ceiling by design.
CHANNEL_STALL_SECONDS = 300
CHANNEL_WATCHDOG_INTERVAL_SECONDS = 15
#: systemd Restart=always brings the process back in RestartSec=10; exiting is the
#: only reliable way to drop a socket this process cannot see inside of.
EXIT_STALLED_CHANNEL = 87
#: Header carrying the deployment channel secret on both legs.
CHANNEL_HEADER = "X-Oracle-Mesh-Secret"
#: #5881 follow-on: the 컴2 PC queue answers the claim lane on this host's loopback,
#: and the executor runs on that host. A literal loopback address cannot be routed to
#: and cannot be met on the way, so the queue leg may cross it without TLS. Every other
#: origin still has to be https - the Worker's origin included, because its traffic can
#: leave the machine. The header, its secret and the server's check of it are unchanged.
LOOPBACK_CHANNEL_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})
#: #261105: a result lane aimed at the Chat host's own loopback crosses
#: ``com2_edge_middleware``, which answers a request that does not carry the four
#: ``x-padiem-edge-*`` headers with a bare 403 — before the route ever sees the
#: channel secret. The Engine already signs that way for its own chat binding
#: (``local_runtime.LocalChatServiceBinding._edge_headers``), so the executor reuses
#: the same composition — the canonical string joins ``v1``, the method, the path,
#: the unix seconds, one fresh 32-byte-hex request id and the TLS label with
#: newlines, and the server's own ``EdgeProofVerifier`` is what decides. Over the
#: public https origin nothing is added — the edge already sits upstream there,
#: which is today's behaviour.
EDGE_SECRET_FILE_ENV = "ORACLE_MESH_EDGE_SECRET_FILE"
EDGE_AT_HEADER = "x-padiem-edge-at"
EDGE_ID_HEADER = "x-padiem-edge-id"
EDGE_TLS_HEADER = "x-padiem-edge-tls"
EDGE_PROOF_HEADER = "x-padiem-edge-proof"
EDGE_HEADERS = (EDGE_AT_HEADER, EDGE_ID_HEADER, EDGE_TLS_HEADER, EDGE_PROOF_HEADER)
#: Exactly the label the verifier accepts for a loopback hop that carries no TLS.
EDGE_TLS_VERSION = "TLSv1.3"
MIN_EDGE_SECRET_CHARS = 32


def _is_loopback_channel_origin(origin: Any) -> bool:
    if not isinstance(origin, str) or not origin.startswith("http://"):
        return False
    try:
        parsed = urllib.parse.urlsplit(origin)
        host = parsed.hostname
        # urlsplit.hostname alone accepts [::1].outside.example as ::1.
        # Validate the complete authority and the parsed port, not a prefix.
        parsed.port
    except ValueError:
        return False
    return bool(
        isinstance(host, str) and host.lower() in LOOPBACK_CHANNEL_HOSTS
        and re.fullmatch(r"(?:localhost|127\.0\.0\.1|\[::1\])(?::[0-9]+)?", parsed.netloc, re.I)
        and not parsed.path and not parsed.query and not parsed.fragment
    )


def edge_proof_headers(secret: str, *, method: str, path: str) -> dict[str, str]:
    """The four headers Chat's edge verifier accepts for one request on this host.

    Byte-compatible with the Engine's chat binding, and deliberately so: the verifier
    stores the request ids it has seen, so a reused id is a replay and a retry must
    sign a fresh one. The path is signed without a query string, which is what the
    verifier rebuilds from the ASGI scope.
    """

    at = str(int(time.time()))
    request_id = os.urandom(32).hex()
    signed = "\n".join(("v1", method.upper(), path, at, request_id, EDGE_TLS_VERSION)).encode(
        "utf-8"
    )
    proof = "v1=" + hmac.new(secret.encode("utf-8"), signed, hashlib.sha256).hexdigest()
    return {
        EDGE_AT_HEADER: at,
        EDGE_ID_HEADER: request_id,
        EDGE_TLS_HEADER: EDGE_TLS_VERSION,
        EDGE_PROOF_HEADER: proof,
    }


#: #5553: bound shared with the Chat poll route's presence envelope.
MAX_PRESENCE_ENTRIES = 8
#: #5573: the install tag an agent name may carry. The token rule is the same one
#: the server applies, so a lookalike inside a longer run is never a pairing.
_PAIRING_TAG_RE = re.compile(
    r"(?<![0-9A-Za-z])pd-[0-9a-f]{8}(?![0-9A-Za-z])", re.IGNORECASE,
)


def _pairing_tag_of(agent_name: Any) -> str | None:
    if not isinstance(agent_name, str):
        return None
    found = [match.group(0).lower() for match in _PAIRING_TAG_RE.finditer(agent_name)]
    return found[0] if len(found) == 1 else None
#: Cloudflare's Browser Integrity Check blocks the default Python-urllib
#: signature (error 1010) at the edge, before the channel secret is ever
#: evaluated. This executor is a first-party product client, so it identifies
#: itself with the same product token the kagent transport already sends.
PRODUCT_USER_AGENT = "PadiemClaw/1.0 (kagent; oracle-mesh-executor)"
#: Owner decision 2026-10-28: no PADIEM byte ceiling on command output or the
#: desktop wire. None means no product bound; the platforms that carry the
#: bytes keep their own limits. A server-authorized PC read still names its own
#: requested amount (the dispatch max_bytes, else the legacy default below).
MAX_COMMAND_BYTES: int | None = None
#: #6606 report follow-up: the read envelope joins the same decision. The
#: server computes each dispatch's read bound per row and pages a bigger file
#: through the #6541 first-range + read_file_chunk flow, so a large read
#: arrives as per-call bounded requests. This executor keeps only the shape
#: checks — a read bound is a positive integer, and an oversize result is
#: still refused whole, never truncated — and leaves the one-answer size to
#: the platform that carries the bytes.
MAX_READ_BYTES_ENVELOPE: int | None = None
#: The member download envelope, from the one connector-limit table. The
#: administrator lane has no number of ours at all: the poll names
#: ``read_unbounded`` and this default is not applied.
from padiem_ai_core.pc_tool_limits import MEMBER_LIMITS as _MEMBER_LIMITS

MAX_READ_BYTES = _MEMBER_LIMITS.download_max_bytes
#: Existing PC-file error markers the Engine already maps. A read failure is a
#: truthful body, not an empty success: the executor reports the marker so the
#: verified result lane can deliver the same outcome the model lane expects.
PC_FILE_ERROR_PREFIX = "PADIEM_PC_FILE_ERROR:"
PC_FILE_TOO_LARGE_MARKER = PC_FILE_ERROR_PREFIX + "too_large"
#: #5994 D3 후속 — a junction/symlink below the granted root refuses the
#: whole read before the download starts (the PC-side ReparsePoint walk).
PC_FILE_LINK_REFUSED_MARKER = PC_FILE_ERROR_PREFIX + "link_refused"
PC_FILE_READ_FAILED_MARKER = PC_FILE_ERROR_PREFIX + "read_failed"
PC_FILE_DOWNLOAD_FAILED_MARKER = PC_FILE_ERROR_PREFIX + "download_failed"
PC_FILE_DOWNLOAD_STALLED_MARKER = PC_FILE_ERROR_PREFIX + "download_stalled"
PC_FILE_NOT_FOUND_MARKER = PC_FILE_ERROR_PREFIX + "not_found"
#: #7447: a non-image binary refuses with its own reason instead of the
#: generic read failure, so the caller can name what happened.
PC_FILE_BINARY_NOT_SUPPORTED_MARKER = PC_FILE_ERROR_PREFIX + "binary_not_supported"
#: #7447: the ASCII envelope an image read travels in. The queue output is a
#: string, so raw image bytes are base64-framed here and the engine side owns
#: the downscale and the MCP image projection.
PC_IMAGE_ENVELOPE_PREFIX = "PADIEM_IMAGE_CONTENT:"
_IMAGE_MAGIC: tuple[tuple[bytes, str], ...] = (
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
)


_BOM_TEXT_ENCODINGS: tuple[tuple[bytes, str], ...] = (
    (b"\xef\xbb\xbf", "utf-8"),
    (b"\xff\xfe", "utf-16-le"),
    (b"\xfe\xff", "utf-16-be"),
)


def _bom_decoded_text(raw: bytes) -> tuple[bytes, str] | None:
    """#30: a BOM names the text encoding, so the answer is UTF-8 text.

    Windows PowerShell 5.1 writes ``>`` and ``Out-File`` output as UTF-16LE, so a
    log or build file is text that does not decode as UTF-8 and used to be
    refused as binary. A file that starts with any of the three text BOMs is
    decoded with that encoding's own codec and re-encoded as UTF-8 without the
    BOM; ``None`` means "no BOM, keep the existing judgement". A BOM that does
    not decode (an odd-length UTF-16 file) is not text either, and returns
    ``None`` so the existing refusal keeps its wording.
    """
    for bom, codec in _BOM_TEXT_ENCODINGS:
        if not raw.startswith(bom):
            continue
        try:
            text = raw[len(bom):].decode(codec)
        except UnicodeDecodeError:
            return None
        return text.encode("utf-8"), codec
    return None


def _sniff_image_mime(raw: bytes) -> str | None:
    """The image wire format these bytes declare, or ``None`` for anything else.

    Magic-byte sniffing only: a renamed text file is not an image and an image
    extension on other bytes does not make one. RIFF counts as WebP only when
    the container says WEBP at the fixed offset.
    """
    for magic, mime in _IMAGE_MAGIC:
        if raw.startswith(magic):
            return mime
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp"
    return None
#: A request this host refused before the client ran. Same read lane, but a
#: different event: the PC was never asked, so the wording that surfaces it
#: must not read as a missing file or a registered-root violation.
PC_FILE_READ_REFUSED_MARKER = PC_FILE_ERROR_PREFIX + "read_failed_refused_local"
#: How much of a refusal's own message reaches the trace. The reason is what a
#: silent read_failed cost on 2026-10-30; the bound keeps one line one line.
_ERROR_TEXT_CHARS = 160
#: The base deadline for one PC step when the deployment names none. This is the
#: value every executor had before 2026-10-17, and the read/desktop lanes still
#: multiply it by four, so no new ceiling is introduced by naming it.
DEFAULT_STEP_TIMEOUT_SECONDS = 30
#: 2026-11-05: one small pc_files read used to cost TWO MeshCentral logins - a
#: command-channel walk for the ReparsePoint guard, then a separate
#: ``meshctrl.js download``. This flag folds both into ONE ``runcommand`` reply:
#: the walk runs first, and only a clear walk reads the bytes, so the order the
#: guard established (guard before bytes) is unchanged. On by default; ``0``
#: keeps the previous two-step path only.
READ_SINGLE_ROUNDTRIP_ENV = "ORACLE_MESH_READ_SINGLE_ROUNDTRIP"
#: The largest file the single-roundtrip path may carry. The command lane has no
#: PADIEM output ceiling of its own (#5895 left ``MAX_TRANSCRIPT_BYTES`` None),
#: so the bound is read from the one reply bound that still exists:
#: ``HANDOFF_CAPTURE_LIMIT`` (262,144 bytes) in
#: ``local_agent_meshcentral_command_port``. The reply is base64 twice over -
#: once for the bytes on the PC's console (4/3) and once for the console text in
#: the transport envelope (4/3), 16/9 in all - so 262,144 * 9 / 16 = 147,456,
#: minus one header line and its wrapping: 131,072 (128 KiB). A larger file is
#: not refused; it falls back to the download path, which the server's own
#: ``max_bytes`` already bounds.
SINGLE_ROUNDTRIP_MAX_BYTES = 131_072
#: The one line the single-roundtrip script writes before its payload. The word
#: after it is either ``link_refused`` (the PC walk found a link, no bytes) or
#: ``<length>:<sha256>`` for the base64 lines that follow.
READ_META_PREFIX = "PADIEM_READ="
#: Verdicts the script writes INSTEAD of bytes. Only ``link_refused`` is a
#: decision; every other word is a mechanical miss and falls back to the two-step
#: path, which refuses exactly as it always has when its own guard cannot answer.
READ_VERDICT_LINK_REFUSED = "link_refused"
READ_VERDICT_TOO_LARGE = "too_large"
READ_VERDICT_GUARD_ERROR = "guard_error"
READ_VERDICT_READ_ERROR = "read_error"
_READ_META_RE = re.compile(r"(\d+):([0-9a-f]{64})")
#: A result the server refuses for a non-retryable reason is quarantined to
#: the pending dir instead of dropped: the bytes survive a restart, the cause
#: is recorded next to them, and the queue moves on. Retrying forever would
#: block the whole queue behind one dead result; dropping silently would lose
#: the only copy of an execution.
MAX_RESULT_REJECTIONS = 3
#: First resend wait and cap for transient failures. The wait grows per
#: consecutive transient refusal and resets on any decisive answer, so a
#: flapping channel is not hammered at the poll cadence.
_BACKOFF_FIRST_SECONDS = 5
_BACKOFF_MAX_SECONDS = 60
#: Pending-result files under the pending dir. The body travels as raw bytes
#: beside the JSON meta so no hex/base64 copy inflates a large output. A body
#: written by this revision is named after its own digest, so a new result
#: never truncates the body an existing manifest still points at.
_PENDING_META_NAME = "pending-result.json"
_PENDING_BODY_NAME = "pending-result.body"
_PENDING_BODY_PREFIX = "pending-result-"
_PENDING_BODY_SUFFIX = ".body"


# #261201: one summary line per this many seconds of presence beats.
PRESENCE_BEAT_SUMMARY_SECONDS = 600.0  # tier-limit-keep: 3 journal summary cadence only; it never gates a beat


class OracleMeshChannelRefused(RuntimeError):
    """Bounded refusal of one executor/server exchange. Never carries content.

    `leg` says which server was asked - `chat` or `queue` - and it is an attribute, not
    part of the message: the message text is what the operator and the monitor already
    read, and #5881's cutover proved that one text for two servers makes an edge block
    indistinguishable from a Worker failure. Nothing here carries a URL or a secret.
    """

    def __init__(self, message: str, *, leg: str | None = None) -> None:
        super().__init__(message)
        self.leg = leg


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuses 30x instead of following it.

    ``urllib.request.urlopen`` builds a default opener that *follows* redirects.
    An executor channel carrying the deployment secret must never be replayed to
    another origin, so the redirect is surfaced as an ordinary refusal.
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D102
        del req, fp, code, msg, headers, newurl
        return None


@dataclass(frozen=True, slots=True)
class OracleMeshDispatch:
    """One claimed dispatch: exactly what the server authorized, nothing more."""

    dispatch_id: str
    nonce: str
    node_ref: str
    file_path: str
    command_id: str
    run_id: str
    #: #5015: server correlation id from the dispatch, when an older server
    #: supplies it. Used only for bounded phase logs, never for execution.
    request_id: str | None = None
    #: #4139: "read" (the 047 file lane) or "command" (the 048 terminal lane).
    kind: str = "read"
    #: The exact single-line command for kind="command"; never used for a read.
    command_text: str | None = None
    #: #5015: server-computed read bound. Only the poll response may set it;
    #: a missing value keeps the shared 6 MB read envelope for older servers.
    max_bytes: int | None = None
    #: 2026-11-29: the server's administrator lane asks for the whole file and
    #: names no product bound. Only the poll response may set it, and never
    #: beside ``max_bytes``: an older server keeps the historical envelope.
    read_unbounded: bool = False
    #: The queue may mark list/search as non-mutating even when kind=command.
    read_only: bool = False
    #: #6460 step 2: the typed value, delivered once by the poll that
    #: claimed this dispatch. Kept off every persisted record here.
    desktop_text: str | None = None
    #: #7065: a one-shot input value, never part of a journal or recovery record.
    session_input_text: str | None = field(default=None, repr=False)
    #: #5994 D3 후속: the granted root the poll response names for this read,
    #: used only by the pre-download reparse walk. A missing value keeps the
    #: read exactly as before — the guard runs only when the server named it.
    granted_root: str | None = None
    # Only the authenticated queue projection may set these fields.
    background: bool = False
    shell_detached: bool | None = None
    owner_ref: str | None = None
    # #7076c: route command through the PC logged-in user helper (pipe).
    user_mode: bool = False
    device_id: str | None = None
    # #7215: the user-mode stop channel the PC client polls — a public URL and a
    # per-dispatch token, both set by the poll response or both absent (older server
    # or no public base). Absent means the client never self-cancels and the overall
    # backstop alone bounds the wait; it never carries a long-lived secret.
    cancel_poll_url: str | None = None
    cancel_token: str | None = None
    #: #7841: the dispatch's own deadline as the poll response named it. Used
    #: only to cap the silent wait; absent keeps the configured bound.
    expires_at: str | None = None
    #: #8037: server-declared share addresses (poll only); absent = no bound.
    share_roots: tuple[str, ...] | None = None


@dataclass(frozen=True, slots=True)
class OracleMeshExecutionOutcome:
    """What one real execution produced, already size-bounded and hashed.

    ``exit_code`` is ``None`` only when the PC never reported one (a console
    that never answered, or a run that hit the time limit). It is never
    defaulted to 0: an unobserved exit code is not a successful one.
    """

    termination: str
    exit_code: int | None
    body: bytes = b""
    #: Human-readable observation for lanes whose evidence is not the body
    #: itself (desktop notes and screenshot descriptions). Always text-safe.
    note: str = ""
    helper_receipt: tuple[str, str] | None = field(default=None, repr=False)


def _require_text(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 1024:
        raise OracleMeshChannelRefused(f"{name} is not a bounded reference")
    return value


def _dispatch_deadline_kwargs(port: Any, dispatch: OracleMeshDispatch) -> dict[str, Any]:
    """Pass the dispatch deadline only to a command port that can receive it.

    Older ports and the contract tests' doubles keep their exact signature;
    handing them an unknown keyword would turn a TypeError into a false
    ``no_reply`` for a command that never ran.
    """

    try:
        parameters = inspect.signature(port.run_command).parameters
    except (TypeError, ValueError):
        return {}
    accepts = "dispatch_expires_at" in parameters or any(
        item.kind is inspect.Parameter.VAR_KEYWORD for item in parameters.values()
    )
    if not accepts:
        return {}
    return {"dispatch_expires_at": getattr(dispatch, "expires_at", None)}


def _safe_error_text(exc: BaseException) -> str:
    """One bounded line naming a failure, never the bytes it was about.

    A decode error's message quotes the offending bytes, which is file content,
    so only the class travels for it. Every other reason is collapsed to a
    single line and cut at ``_ERROR_TEXT_CHARS``.
    """
    name = exc.__class__.__name__
    if isinstance(exc, UnicodeDecodeError):
        return name
    text = " ".join(str(exc).split())[:_ERROR_TEXT_CHARS]
    return f"{name}:{text}" if text else name


def _ps_literal_for_root(value: str) -> str:
    """One single-quoted PowerShell literal for a path (#7559).

    PowerShell closes a single-quoted string on five quote characters, not only
    ``'``; the shared literal doubles all five.
    """
    return ps_literal(value)


def _pc_guard_root(value: str) -> str:
    """The granted root as the PC walk needs it: one trailing separator.

    ``"C:"`` is not the C: drive root on Windows - it is that drive's current
    folder (SYSTEM's is usually ``C:\\Windows\\System32``), so a drive-only root is
    completed to ``"C:\\"`` before one segment is joined. Every other root keeps
    its own text and gains the single separator the join needs.
    """
    text = value.strip().replace("/", "\\")
    if len(text) == 2 and text[1] == ":" and text[0].isalpha():
        return text + "\\"
    return text if text.endswith("\\") else text + "\\"


def _step_timeout_seconds(env: dict[str, str]) -> int:
    """The deployment's own PC-step deadline, in seconds.

    Absent, this is the value every executor had before 2026-10-17. The read and
    desktop lanes multiply it by four themselves, so the variable is the base
    deadline, not the wire deadline. No second ceiling is invented here.
    """
    raw = env.get("ORACLE_MESH_READ_TIMEOUT_SECONDS", "").strip()
    if not raw:
        return DEFAULT_STEP_TIMEOUT_SECONDS
    try:
        value = int(raw)
    except ValueError:
        raise ContractError(
            "ORACLE_MESH_READ_TIMEOUT_SECONDS must be a positive integer"
        ) from None
    if isinstance(value, bool) or value < 1:
        raise ContractError(
            "ORACLE_MESH_READ_TIMEOUT_SECONDS must be a positive integer"
        )
    return value


def _single_roundtrip_enabled(env: dict[str, str]) -> bool:
    """The deployment's switch for the one-reply read; absent means on."""
    raw = env.get(READ_SINGLE_ROUNDTRIP_ENV, "").strip().lower()
    if not raw:
        return True
    return raw not in ("0", "false", "off", "no")


def _single_roundtrip_script(
    *, granted_root: str, file_path: str, max_bytes: int,
) -> str:
    """One PowerShell run: the SAME walk first, then the bytes.

    The walk is byte-for-byte the one ``_pc_reparse_check`` sends, and it runs
    before a single byte is read: a hit writes the verdict and nothing else, so
    the order the #5994 guard established is preserved. The size is measured
    before ``ReadAllBytes`` so a file past this lane's bound never becomes an
    in-memory read on the customer PC. Any mechanical failure writes a word the
    executor treats as "use the two-step path", never as content.
    """
    root = _pc_guard_root(granted_root)
    target = file_path.strip().replace("/", "\\")
    return (
        "$ErrorActionPreference='Stop';"
        "$root = " + _ps_literal_for_root(root) + ";"
        "$target = " + _ps_literal_for_root(target) + ";"
        "$hit = $false; $failed = $false;"
        "try {"
        " if (-not $target.StartsWith($root, [StringComparison]::OrdinalIgnoreCase)) { $hit = $true };"
        " if (-not $hit) {"
        "  $rest = $target.Substring($root.Length); $walk = $root;"
        "  foreach ($seg in $rest.Split([char]'\\')) {"
        "   if (-not $seg) { continue };"
        "   $walk = Join-Path $walk $seg;"
        "   if (-not (Test-Path -LiteralPath $walk)) { break };"
        "   $item = Get-Item -LiteralPath $walk -Force -ErrorAction SilentlyContinue;"
        "   if ($item -and (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0))"
        "   { $hit = $true; break }"
        "  }"
        " }"
        "} catch { $failed = $true };"
        "if ($hit) { Write-Output 'PADIEM_READ=" + READ_VERDICT_LINK_REFUSED + "' }"
        " elseif ($failed) { Write-Output 'PADIEM_READ=" + READ_VERDICT_GUARD_ERROR + "' }"
        " else {"
        "  $info = Get-Item -LiteralPath $target -Force;"
        "  if ($info.Length -gt " + str(int(max_bytes)) + ") {"
        "   Write-Output 'PADIEM_READ=" + READ_VERDICT_TOO_LARGE + "'"
        "  } else {"
        "   try {"
        "    $bytes = [IO.File]::ReadAllBytes($target);"
        "    $sha = [Security.Cryptography.SHA256]::Create();"
        "    $hash = ([BitConverter]::ToString($sha.ComputeHash($bytes))).Replace('-','').ToLowerInvariant();"
        "    Write-Output ('PADIEM_READ=' + $bytes.Length + ':' + $hash);"
        "    Write-Output ([Convert]::ToBase64String($bytes));"
        "   } catch { Write-Output 'PADIEM_READ=" + READ_VERDICT_READ_ERROR + "' }"
        "  }"
        " }"
    )


def _parse_single_roundtrip(raw: bytes) -> tuple[str, bytes | None]:
    """Read one reply as ``(verdict, bytes)``; unknown shapes are a fallback.

    The console wraps a long line and the transport strips nothing, so the reply
    is read with its whitespace removed: the header keeps its exact spelling and
    the base64 run follows it. A length or digest that does not match the bytes
    it carries is a fallback, never a shorter body reported as the file.
    """
    text = raw.decode("utf-8", errors="replace")
    flat = "".join(text.split())
    start = flat.find(READ_META_PREFIX)
    if start < 0:
        return "fallback", None
    rest = flat[start + len(READ_META_PREFIX):]
    if rest.startswith(READ_VERDICT_LINK_REFUSED):
        return READ_VERDICT_LINK_REFUSED, None
    match = _READ_META_RE.match(rest)
    if match is None:
        return "fallback", None
    declared = int(match.group(1))
    digest = match.group(2)
    payload_text = rest[match.end():]
    if not payload_text:
        return "fallback", None
    try:
        payload = base64.b64decode(payload_text, validate=True)
    except Exception:
        return "fallback", None
    if len(payload) != declared or hashlib.sha256(payload).hexdigest() != digest:
        return "fallback", None
    return "bytes", payload


def _effective_read_bound(dispatch: "OracleMeshDispatch") -> int | None:
    """The bound one claimed dispatch asks the transport for.

    The server's per-row number wins. A row with neither number keeps the
    member download envelope; only the administrator lane's explicit
    ``read_unbounded`` asks for no bound at all (``None``), leaving whatever
    the transfer and the receiving side do as the only limits.
    """
    if isinstance(dispatch.max_bytes, int):
        return dispatch.max_bytes
    if dispatch.read_unbounded:
        return None
    return MAX_READ_BYTES


def _desktop_dispatch_text(dispatch: "OracleMeshDispatch") -> str | None:
    """The typed value for a type op, and only from the claim that carried it.

    A missing value is None: the caller refuses the op rather than typing the
    marker or a value remembered from an earlier dispatch.
    """
    try:
        from .local_agent_meshcentral_desktop_port import parse_desktop_op

        op, _arg = parse_desktop_op(dispatch.command_text or "")
    except Exception:
        return None
    if op != "type":
        return None
    text = dispatch.desktop_text
    return text if isinstance(text, str) and text else None


def _ps_quote_hint(command: Any, outcome: "OracleMeshExecutionOutcome") -> "OracleMeshExecutionOutcome":
    """Add one hint line when a PS 5.1 command failed with a bash-style backslash-quote.

    #16: Windows PowerShell 5.1 drops the inner quotes of a bash-style escape
    when it hands arguments to a native program, so a jq filter with one arrives
    split. Rewriting the command across quoting rules risks changing what the
    user asked to run, so a failing command gets the correct spelling instead:
    a backtick-quote or single quotes. Success and unrelated failures are untouched.
    """
    if not isinstance(command, str) or '\\"' not in command:
        return outcome
    if getattr(outcome, "termination", None) != "exited":
        return outcome
    code = getattr(outcome, "exit_code", None)
    if not isinstance(code, int) or isinstance(code, bool) or code == 0:
        return outcome
    body = getattr(outcome, "body", b"") or b""
    hint = ('\n[힌트] PowerShell 5.1에서는 인자 안의 \\" 대신 `\\" 또는 작은따옴표를 쓰세요.').encode("utf-8")
    if body.endswith(hint):
        return outcome
    return replace(outcome, body=body + hint)


class OracleMeshExecutor:
    """Single-thread executor over one authenticated Chat channel.

    ``read_port`` is the merged private MeshCentral port: it owns the operator
    credential (call-time provider, stdin only, marker on argv) and runs the
    official client. ``transport`` is injected so the network boundary is
    explicit and testable; the default performs a verified HTTPS request with
    redirects explicitly refused.
    """

    #: The one-reply read, on by default. Kept as a class attribute as well so an
    #: executor built without ``__init__`` to exercise a single method still has
    #: the switch the live composition would have set.
    _read_single_roundtrip = True

    def __init__(
        self,
        *,
        chat_origin: str,
        channel_secret: str,
        queue_origin: Optional[str] = None,
        edge_secret: Optional[str] = None,
        read_port: Any,
        command_port: Any = None,
        desktop_port: Any = None,
        timeout_seconds: int | None = None,
        channel_timeout_seconds: int = CHANNEL_SOCKET_TIMEOUT_SECONDS,
        idle_poll_max_seconds: int = IDLE_POLL_MAX_SECONDS,
        transport: Optional[Callable[..., tuple[int, dict[str, Any]]]] = None,
        pending_dir: Optional[str] = None,
        claim_gate: Optional[Callable[[], bool]] = None,
        presence_provider: Optional[Callable[[], Any]] = None,
        pairing_provider: Optional[Callable[[], Any]] = None,
        connected_provider: Optional[Callable[[], Any]] = None,
        presence_round_begin: Optional[Callable[[], None]] = None,
        read_single_roundtrip: bool = True,
        session_enabled: bool | None = None,
        share_clock: Callable[[], float] | None = None,
        presence_beat_log: str | None = None,
    ) -> None:
        # The result lane may be aimed at the Chat host on this machine — the one
        # origin shape the edge middleware guards, rather than the public Worker. The
        # rule is the queue's and nothing wider: loopback http only, any other http is
        # refused exactly as before, because the channel secret crosses the wire.
        if not isinstance(chat_origin, str) or not (
            chat_origin.startswith("https://") or _is_loopback_channel_origin(chat_origin)
        ):
            raise ContractError("the chat channel must be an https or loopback origin")
        if len(chat_origin) > 300 or chat_origin.rstrip("/") != chat_origin:
            raise ContractError("the chat origin must be a bare origin")
        # An empty or absent queue origin is today's behaviour: every leg, including
        # the claim, travels to the Worker. That is also the rollback, which is why it
        # is the state the field falls back to rather than a mode to configure.
        if queue_origin and (
            not isinstance(queue_origin, str)
            or len(queue_origin) > 300
            or queue_origin.rstrip("/") != queue_origin
            or not (queue_origin.startswith("https://")
                    or _is_loopback_channel_origin(queue_origin))
        ):
            raise ContractError("the queue channel must be an https or loopback origin")
        if (
            not isinstance(channel_secret, str)
            or not 16 <= len(channel_secret) <= 256
            or any(ord(ch) < 33 or ord(ch) > 126 for ch in channel_secret)
        ):
            raise ContractError("the deployment channel secret is required")
        if not callable(getattr(read_port, "read_bytes", None)):
            raise ContractError("a private MeshCentral file read port is required")
        if command_port is not None and not callable(
            getattr(command_port, "run_command", None)
        ):
            raise ContractError("a MeshCentral command port must expose run_command")
        if desktop_port is not None and not callable(
            getattr(desktop_port, "run_desktop_op", None)
        ):
            raise ContractError("a MeshCentral desktop port must expose run_desktop_op")
        if (
            not isinstance(channel_timeout_seconds, int)
            or isinstance(channel_timeout_seconds, bool)
            or not 1 <= channel_timeout_seconds <= 900
        ):
            raise ContractError("the channel socket deadline must be 1..900 seconds")
        self._origin = chat_origin
        self._queue_origin = queue_origin or None
        self._secret = channel_secret
        # Only the Chat host sits behind the edge middleware, so only a chat leg aimed
        # at it loopback needs the four proof headers. The queue leg on this host never
        # carried them and still does not.
        self._chat_reaches_edge = _is_loopback_channel_origin(chat_origin)
        if self._chat_reaches_edge and not (
            isinstance(edge_secret, str) and len(edge_secret) >= MIN_EDGE_SECRET_CHARS
        ):
            raise ContractError("a loopback chat channel needs the edge proof secret")
        self._edge_secret = edge_secret if self._chat_reaches_edge else None
        # One TLS context and one opener for the life of the executor instead of one
        # per request. They are made on first use, not in here: a deployment that
        # injects its own transport never touches them, and the tests that watch the
        # socket deadline patch the builder around the call they care about.
        self._ssl_context: Optional[ssl.SSLContext] = None
        self._opener: Any = None
        if type(read_single_roundtrip) is not bool:
            raise ContractError("the single-roundtrip read switch must be a boolean")
        self._read_port = read_port
        self._read_single_roundtrip = read_single_roundtrip
        self._command_port = command_port
        self._session_enabled = (session_enabled_from_env() if session_enabled is None else session_enabled is True)
        self._desktop_port = desktop_port
        self._timeout = timeout_seconds
        self._channel_timeout = channel_timeout_seconds
        self.idle_poll_max_seconds = idle_poll_max_seconds
        #: When the last channel round reached an answer or a classified failure.
        #: Only the watchdog reads it, and a round that fails counts: the stall this
        #: guards is a loop that stopped asking at all, not a channel that answers
        #: badly.
        self._last_round_at = time.monotonic()
        #: Which of the three shapes the last round had, read by the service loop to
        #: decide whether the queue really is empty. Starts as a skip: no lane has
        #: answered for this process yet, so nothing has been earned.
        self.last_round = ROUND_SKIPPED
        self._transport = transport or self._https_post
        self._pending: Optional[tuple[OracleMeshDispatch, OracleMeshExecutionOutcome]] = None
        #: The connector's own answer to "is a dispatch running on this PC right now".
        #: One entry per PC, written when a claim starts and removed when the console
        #: has answered, so the line sweep can be told "busy" from "abandoned" from a
        #: real field instead of a text match. A held result is NOT in here: the work
        #: on the PC already finished, so that PC's console is free.
        self._active_by_node: dict[str, str] = {}
        self._active_background: dict[str, str] = {}
        self._active_helper_carriers: set[str] = set()
        self._node_execution_locks: dict[str, threading.Lock] = {}
        self._background_jobs = None
        self._active_lock = threading.Lock()
        #: Line-blockage observations, counted here so the journal and the report can
        #: say how often a PC needed clearing without anyone being asked.
        self._line_blocked = 0
        self._line_cleared = 0
        self._rejections = 0
        self._transients = 0
        self._pending_dir = pending_dir
        #: The body file the current manifest points at, once durable.
        self._pending_body: Optional[str] = None
        # #5462: an optional claim gate. When the failover controller has
        # moved the claim to the other host, the gate refuses the poll on
        # this host, so the two executors never claim the same dispatch.
        # A host with no gate keeps the historical behaviour.
        if claim_gate is not None and not callable(claim_gate):
            raise ContractError("the claim gate must be callable")
        self._claim_gate = claim_gate
        # #5553: an optional presence observation that rides on the ONE
        # authenticated poll. It is derived from the local MeshCentral probe,
        # never from caller input, and a probe failure removes the field
        # instead of blocking the poll.
        if presence_provider is not None and not callable(presence_provider):
            raise ContractError("the presence provider must be callable")
        self._presence_provider = presence_provider
        # #5573: the pairing observation is a second, separate source of the SAME
        # authenticated beat. Tags are remembered only in this process: a claim
        # already completed must not be re-offered on every poll, and a restart
        # costs nothing because the server refuses a used tag on its own.
        if pairing_provider is not None and not callable(pairing_provider):
            raise ContractError("the pairing provider must be callable")
        self._pairing_provider = pairing_provider
        # #261202: the connected nodes the deployment does not list are named by a third,
        # optional source of the same beat (device id and connection only, never a name).
        if connected_provider is not None and not callable(connected_provider):
            raise ContractError("the connected provider must be callable")
        self._connected_provider = connected_provider
        # The round boundary of a shared device table, if the deployment hands one
        # over. It is called before either provider is read, never after.
        if presence_round_begin is not None and not callable(presence_round_begin):
            raise ContractError("the presence round boundary must be callable")
        self._presence_round_begin = presence_round_begin
        self._reported_pairing_tags: dict[str, float] = {}
        self._carried_pairing_tags: list[str] = []
        #: #8037: share-deadline clock (tests inject; production: monotonic).
        if share_clock is not None and not callable(share_clock):
            raise ContractError("the share clock must be callable")
        self._share_clock = share_clock if callable(share_clock) else time.monotonic
        # #261201: the beat line is written on a change of the carried state, with one
        # summary per window. KAGENT_PRESENCE_BEAT_LOG=poll restores one line per beat.
        mode = presence_beat_log if presence_beat_log is not None else os.environ.get(
            "KAGENT_PRESENCE_BEAT_LOG", "changes")
        self._beat_log_mode = "poll" if str(mode).strip().lower() == "poll" else "changes"
        self._beat_clock = time.monotonic
        self._beat_key = None
        self._beat_polls = 0
        self._beat_changes = 0
        self._beat_window_at = self._beat_clock()

    # ---- channel -------------------------------------------------------
    def _origin_for(self, path: str) -> str:
        """Which server this leg asks.

        The claim lane is answered by the queue on this host when one is configured;
        the result submission is not served there and always travels to the Worker.
        With no queue configured every leg asks the Worker, which is the state the
        lane has run in and the state it rolls back to.
        """

        if self._queue_origin is not None and path not in CHAT_ONLY_PATHS:
            return self._queue_origin
        return self._origin

    def _leg_for(self, path: str) -> str:
        """One word for which server `_origin_for` would ask: `chat` or `queue`.

        Derived from the routing rule itself rather than repeated here, so the two can
        never disagree about where a request was going.
        """

        return "chat" if self._origin_for(path) == self._origin else "queue"

    def _https_post(
        self, path: str, payload: Optional[dict[str, Any]] | bytes,
    ) -> tuple[int, dict[str, Any]]:
        """One verified HTTPS POST. Redirects are refused, not followed."""
        url = f"{self._origin_for(path)}{path}"
        if isinstance(payload, (bytes, bytearray)):
            # #4379: an already framed body (desktop screenshot) travels as
            # octet-stream; its JPEG bytes are never re-encoded as base64.
            data = bytes(payload)
            content_type = "application/octet-stream"
        else:
            # UTF-8 as JSON permits: escaping every non-ASCII byte would inflate
            # a Korean command output about six times, so a body far below the
            # wire envelope would still be refused as too large and quarantined.
            data = json.dumps(payload or {}, ensure_ascii=False).encode("utf-8")
            content_type = "application/json"
        headers = {
            "Content-Type": content_type,
            CHANNEL_HEADER: self._secret,
            "Accept": "application/json",
            "User-Agent": PRODUCT_USER_AGENT,
            # Retain the authenticated HTTPS request until a queued
            # dispatch is available. Old consumers still get immediate poll.
            **({"X-Oracle-Mesh-Wait": "5"} if path == POLL_PATH else {}),
            **({"X-Oracle-Mesh-Short-Only": "1"}
               if path == POLL_PATH and getattr(self, "_short_only", False) else {}),
        }
        if self._chat_reaches_edge and self._leg_for(path) == "chat":
            # The Chat host's edge middleware answers an unsigned loopback request with
            # a bare 403 before the channel secret is ever read, so the leg signs itself
            # the way the Engine's chat binding does — a fresh request id per call,
            # because the server stores the ids it has already seen.
            headers.update(edge_proof_headers(
                str(self._edge_secret), method="POST", path=path,
            ))
        request = urllib.request.Request(url, data=data, method="POST", headers=headers)
        # urllib follows 30x by default; an executor channel must never be
        # silently moved to another origin, so redirects are refused outright.
        # The opener and its TLS context are made once per executor, not per
        # request: the loop posts every poll, renew, busy beat and submit through
        # them, and rebuilding a certificate store each time bought nothing.
        if self._opener is None:
            self._ssl_context = ssl.create_default_context()
            self._opener = urllib.request.build_opener(
                _NoRedirect(), urllib.request.HTTPSHandler(context=self._ssl_context)
            )
        timeout = self._channel_timeout
        if path == LEASE_RENEW_PATH:
            timeout = min(timeout, RENEW_REQUEST_TIMEOUT_SECONDS)
        try:
            with self._opener.open(request, timeout=timeout) as response:
                # One extra byte is the overflow detector, never content: a
                # poll response carries the command it wants run, so reading a
                # fixed 64 KiB used to truncate a long command's JSON and make
                # the dispatch look absent. The bound is the same wire envelope
                # the submit leg is held to.
                raw = response.read()
                status = int(getattr(response, "status", 0) or 0)
        except urllib.error.HTTPError as exc:
            raw = exc.read(4096)
            status = int(exc.code)
        except OracleMeshChannelRefused:
            raise
        except Exception as exc:  # transport refused/unreachable
            raise OracleMeshChannelRefused("chat channel transport refused",
                                           leg=self._leg_for(path)) from exc
        finally:
            # Inventory is independent of command progress. Its background
            # traffic must not conceal a stalled dispatch loop from the watchdog.
            from .local_agent_mesh_drive_reporter import DRIVES_PATH, DRIVE_TARGETS_PATH
            from .local_agent_mesh_helper_ready import HELPER_READY_PATH
            if path not in {DRIVES_PATH, DRIVE_TARGETS_PATH, HELPER_READY_PATH}:
                self._last_round_at = time.monotonic()
        try:
            decoded = json.loads(raw.decode("utf-8")) if raw else {}
        except (UnicodeDecodeError, json.JSONDecodeError):
            decoded = {}
        if not isinstance(decoded, dict):
            decoded = {}
        return status, decoded

    def _post(self, path: str, payload: Optional[dict[str, Any]] | bytes) -> tuple[int, dict[str, Any]]:
        try:
            return self._transport(path, payload)
        except OracleMeshChannelRefused:
            raise
        except Exception as exc:
            raise OracleMeshChannelRefused("chat channel transport refused",
                                           leg=self._leg_for(path)) from exc

    # ---- legs ----------------------------------------------------------
    def _poll_payload(self) -> Optional[dict[str, Any]]:
        """The optional presence beat for this poll, or None when absent.

        The executor observes; it never claims ONLINE. The server re-derives
        the canonical device/account from the deployment map and stamps the
        receipt itself. Any probe failure, malformed value or empty result
        omits the field entirely so the poll proceeds exactly as before.
        """
        provider = self._presence_provider
        pairing_provider = self._pairing_provider
        connected_provider = getattr(self, "_connected_provider", None)
        if provider is None and pairing_provider is None and connected_provider is None:
            return None
        if self._presence_round_begin is not None:
            # A new poll asks the local server anew. Without this boundary a second
            # round behind a fast first one could report the previous round's table.
            self._presence_round_begin()
        try:
            carried: list[str] = []
            tagged: list[dict[str, Any]] = []
            if pairing_provider is not None:
                pairing_rows = pairing_provider()
                if pairing_rows is None:
                    pairing_rows = ()
                elif not isinstance(pairing_rows, (list, tuple)):
                    return None
                for row in pairing_rows:
                    entry = self._presence_entry(row)
                    if entry is None:
                        continue
                    tag = _pairing_tag_of(entry.get("agent_name"))
                    # Only a name carrying exactly one tag is a pairing candidate,
                    # and an untagged name is never sent: it is private text about
                    # somebody's machine, not evidence this server can use.
                    if tag is None or not should_carry(self._reported_pairing_tags, tag, self._share_clock()):
                        continue
                    entry["pairing_tag"] = tag
                    tagged.append(entry)
            rows = () if provider is None else provider()
            if not isinstance(rows, (list, tuple)):
                return None
            configured: list[dict[str, Any]] = []
            for row in rows:
                entry = self._presence_entry(row)
                if entry is None:
                    continue
                # A name travels only when it carries a pairing tag. Otherwise it
                # is private text about somebody's machine that the server has no
                # use for, and the same node is already reported by id.
                if "agent_name" in entry and _pairing_tag_of(entry["agent_name"]) is None:
                    entry.pop("agent_name")
                configured.append(entry)
            # Tags are the point of this beat, so they take the budget first and
            # ordinary presence fills what is left. Anything that does not fit is
            # simply not carried, and its tag stays unreported until a later poll.
            carried_ids = {entry["device_id"] for entry in tagged}
            stable = (tagged + [
                entry for entry in configured if entry["device_id"] not in carried_ids
            ])
            # #261202: a connected node the deployment does not list is named here, after the
            # entries above. A failure of this source costs only its own entries.
            named = {entry["device_id"] for entry in stable}
            stable = stable[:MAX_PRESENCE_ENTRIES]
            entries = list(stable)
            entries += self._connected_entries(
                connected_provider, named, MAX_PRESENCE_ENTRIES - len(entries))
            self._carried_pairing_tags = [
                entry.pop("pairing_tag") for entry in entries if "pairing_tag" in entry
            ]
            if not entries:
                return None
        except Exception:
            # The beat is evidence, not work: a failed probe must never turn
            # into a channel refusal that stalls the queue.
            return None
        # #8043: a measurement line for the beat cadence, so an operator can
        # tell a slow beat from a slow refusal window in the journal. The values
        # the beat carries are never printed - only when it arrived and how many
        # nodes it named. #261201: the line is written when the carried state
        # changes, and once per summary window otherwise (see _presence_beat_log).
        self._presence_beat_log(entries, stable=stable)
        return {"presence": entries}

    def _connected_entries(
        self, provider: Optional[Callable[[int], Any]], named: set[str], room: int,
    ) -> list[dict[str, Any]]:
        """Entries of the connected-nodes source that the beat does not already carry.

        The source is asked for at most room entries and marks only what it returns as named, so
        nothing it hands over is cut off here.
        """
        if provider is None or room <= 0:
            return []
        try:
            rows = provider(room)
            if not isinstance(rows, (list, tuple)):
                return []
            extra: list[dict[str, Any]] = []
            for row in rows:
                entry = self._presence_entry(row)
                if entry is None or entry["device_id"] in named:
                    continue
                entry.pop("agent_name", None)
                named.add(entry["device_id"])
                extra.append(entry)
            return extra
        except Exception:
            return []

    def _presence_beat_log(
        self, entries: list[dict[str, Any]], stable: list[dict[str, Any]] | None = None,
    ) -> None:
        """One journal line per change of the carried state, and one summary per window.

        #261201: a quiet beat used to write a journal line on every poll. The beat
        itself is sent exactly as before; only the line is quieter. The key is what
        the server receives (device, connection, name), never the values printed.
        KAGENT_PRESENCE_BEAT_LOG=poll restores one line per beat.
        """
        stamp = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        if self._beat_log_mode == "poll":
            print("oracle-mesh-executor presence_beat at=%s nodes=%d" % (stamp, len(entries)), flush=True)
            return
        # #261202: the connected nodes named again every interval are not a change of state,
        # so the line follows the listed and tagged entries only.
        key = tuple(sorted(
            (entry["device_id"], entry["connected"], entry.get("agent_name", ""))
            for entry in (entries if stable is None else stable)
        ))
        self._beat_polls += 1
        if key != self._beat_key:
            self._beat_key = key
            self._beat_changes += 1
            print("oracle-mesh-executor presence_beat at=%s nodes=%d" % (stamp, len(entries)), flush=True)
        now = self._beat_clock()
        if now - self._beat_window_at >= PRESENCE_BEAT_SUMMARY_SECONDS:
            print(
                "oracle-mesh-executor presence_beat summary at=%s polls=%d changes=%d nodes=%d window_seconds=%d" % (
                    stamp, self._beat_polls, self._beat_changes, len(entries),
                    int(now - self._beat_window_at)),
                flush=True,
            )
            self._beat_window_at = now
            self._beat_polls = 0
            self._beat_changes = 0

    def _presence_entry(self, row: Any) -> Optional[dict[str, Any]]:
        """One beat entry, or ``None`` when the row is not a well-formed beat.

        The shape is closed and the values are bounded, so neither source - the
        ordinary probe nor the pairing enumeration - can widen what travels.
        """
        if type(row) is not dict or not {"device_id", "connected"} <= set(row) or (
            set(row) - {"device_id", "connected", "agent_name"}
        ):
            return None
        device_id = row["device_id"]
        if (
            not isinstance(device_id, str)
            or not device_id
            or len(device_id) > 256
            or any(ord(ch) < 33 or ord(ch) > 126 for ch in device_id)
        ):
            return None
        connected = row["connected"]
        if type(connected) is not bool:
            return None
        entry: dict[str, Any] = {"device_id": device_id, "connected": connected}
        agent_name = row.get("agent_name")
        if agent_name is not None:
            if (
                not isinstance(agent_name, str)
                or not 1 <= len(agent_name) <= 256
                # Names are prose: a space or non-ASCII text is allowed, only a
                # control character is not (the same rule the server applies).
                or any(ord(ch) < 32 or ord(ch) == 127 for ch in agent_name)
            ):
                return None
            entry["agent_name"] = agent_name
        return entry

    def poll_once(self) -> Optional[OracleMeshDispatch]:
        """Claim the oldest dispatch, or None when the queue is empty."""
        payload = self._poll_payload()
        leg = self._leg_for(POLL_PATH)
        status, data = self._post(POLL_PATH, payload)
        if status != 200 or data.get("ok") is not True:
            raise OracleMeshChannelRefused("chat channel refused the poll", leg=leg)
        if self._carried_pairing_tags and isinstance(payload, dict) and payload.get("presence"):
            # Reported only once the server took the beat: a refused poll leaves
            # the tag free for a later beat instead of losing the pairing.
            mark_carried(self._reported_pairing_tags, self._carried_pairing_tags, self._share_clock())
        self._carried_pairing_tags = []
        dispatch = data.get("dispatch")
        if dispatch is None:
            return None
        if not isinstance(dispatch, dict):
            raise OracleMeshChannelRefused("chat channel returned a malformed dispatch", leg=leg)
        kind = dispatch.get("kind") or "read"
        if kind not in ("read", "command", "desktop"):
            raise OracleMeshChannelRefused("chat channel returned an unknown dispatch kind", leg=leg)
        command_text = dispatch.get("command_text")
        if kind in ("command", "desktop"):
            # The server owns the command; the executor never invents one and
            # never falls back to the file lane when it is missing.
            if not isinstance(command_text, str) or not command_text.strip():
                raise OracleMeshChannelRefused(
                    "chat channel returned a command dispatch without a command", leg=leg,
                )
        else:
            command_text = None
        max_bytes = None
        if kind == "read":
            supplied = dispatch.get("max_bytes")
            if supplied is not None:
                # The server decides the bound; the executor checks the shape
                # only. A read bound is a positive integer — no bool, no zero,
                # no negative — and the executor never invents one of its own.
                if (
                    isinstance(supplied, bool)
                    or not isinstance(supplied, int)
                    or supplied < 1
                ):
                    raise OracleMeshChannelRefused(
                        "chat channel returned an unbounded read limit", leg=leg,
                    )
                max_bytes = supplied
        read_only = dispatch.get("read_only", False)
        if type(read_only) is not bool or (read_only and kind != "command"):
            raise OracleMeshChannelRefused("invalid read-only dispatch", leg=leg)
        unbounded = dispatch.get("read_unbounded", False)
        if (type(unbounded) is not bool or (unbounded and kind != "read")
                or (unbounded and max_bytes is not None)):
            raise OracleMeshChannelRefused("invalid read bound dispatch", leg=leg)
        desktop_text = None
        if kind == "desktop":
            supplied_text = dispatch.get("desktop_text")
            if supplied_text is not None:
                if (not isinstance(supplied_text, str) or not supplied_text
                        or len(supplied_text) > 20000
                        or "\x00" in supplied_text or "\r" in supplied_text):
                    raise OracleMeshChannelRefused(
                        "chat channel returned an unusable typed value", leg=leg,
                    )
                desktop_text = supplied_text
        background = dispatch.get("background", False)
        if type(background) is not bool or (background and kind not in ("read", "command")):
            raise OracleMeshChannelRefused("invalid background dispatch", leg=leg)
        shell_detached = dispatch.get("shell_detached")
        if shell_detached is not None and (type(shell_detached) is not bool
                                           or not background or kind != "command"):
            raise OracleMeshChannelRefused("invalid shell execution mode", leg=leg)
        owner_ref = dispatch.get("owner_ref")
        if background:
            owner_ref = _require_text(owner_ref, "owner_ref")
        else:
            owner_ref = None
        request_id = dispatch.get("request_id")
        if request_id is not None:
            request_id = _require_text(request_id, "request_id")
        granted_root = dispatch.get("granted_root")
        if granted_root is not None:
            granted_root = _require_text(granted_root, "granted_root")
        user_mode = dispatch.get("user_mode", False)
        if type(user_mode) is not bool or (user_mode and kind != "command"):
            raise OracleMeshChannelRefused("invalid user_mode dispatch", leg=leg)
        session_input_text = dispatch.get("session_input_text")
        if session_input_text is not None:
            if (not user_mode or background
                    or not valid_polled_session_input(command_text, session_input_text)):
                raise OracleMeshChannelRefused("invalid session input projection", leg=leg)
        # #7215: the user-mode stop channel, both fields together or not at all.
        cancel_poll_url = dispatch.get("cancel_poll_url")
        if cancel_poll_url is not None:
            cancel_poll_url = _require_text(cancel_poll_url, "cancel_poll_url")
        cancel_token = dispatch.get("cancel_token")
        if cancel_token is not None:
            cancel_token = _require_text(cancel_token, "cancel_token")
        expires_at = dispatch.get("expires_at")
        if expires_at is not None:
            expires_at = _require_text(expires_at, "expires_at")
        from .pc_share_deadline import poll_share_roots  # #8037
        share_roots = poll_share_roots(dispatch, kind)
        return OracleMeshDispatch(
            dispatch_id=_require_text(dispatch.get("dispatch_id"), "dispatch_id"),
            nonce=_require_text(dispatch.get("nonce"), "nonce"),
            node_ref=_require_text(dispatch.get("node_ref"), "node_ref"),
            file_path=_require_text(dispatch.get("file_path"), "file_path"),
            command_id=_require_text(dispatch.get("command_id"), "command_id"),
            run_id=_require_text(dispatch.get("run_id"), "run_id"),
            request_id=request_id,
            kind=kind,
            command_text=command_text,
            desktop_text=desktop_text,
            session_input_text=session_input_text,
            max_bytes=max_bytes,
            read_unbounded=unbounded,
            read_only=read_only,
            granted_root=granted_root,
            background=background,
            shell_detached=shell_detached,
            owner_ref=owner_ref,
            user_mode=user_mode,
            device_id=_require_text(dispatch.get("device_id"), "device_id") if dispatch.get("device_id") is not None else None,
            cancel_poll_url=cancel_poll_url,
            cancel_token=cancel_token,
            expires_at=expires_at,
            share_roots=share_roots,
        )

    def execute(self, dispatch: OracleMeshDispatch) -> OracleMeshExecutionOutcome:
        """One real official-client execution. Failures are outcomes, not exceptions."""
        if dispatch.kind == "command":
            return self._execute_command(dispatch)
        if dispatch.kind == "desktop":
            return self._execute_desktop(dispatch)
        return self._execute_read(dispatch)

    def _read_image_preview_fallback(
        self, dispatch: OracleMeshDispatch,
    ) -> bytes | None:
        """Recover a preview only after the path has passed its PC reparse walk.

        This method does not retry the failed file download. It reads only an
        in-memory JPEG preview through the existing authorized command port.
        """
        if (not dispatch.granted_root or self._command_port is None
                or not str(dispatch.file_path).lower().endswith((".png", ".jpg", ".jpeg", ".webp", ".gif"))):
            return None
        try:
            with self._console_lock(dispatch.node_ref), console_exchange("read", dispatch.node_ref):
                result = self._command_port.run_command(
                    node_ref=dispatch.node_ref,
                    command=preview_script(dispatch.file_path),
                    timeout_seconds=CHANNEL_SOCKET_TIMEOUT_SECONDS,
                )
            if getattr(result, "termination", None) not in ("exited", "no_exit_code"):
                return None
            encoded = preview_bytes(getattr(result, "output", b""))
            if encoded is not None:
                self._trace_read(dispatch, "image_preview_fallback",
                                 time.monotonic(), bytes=len(encoded))
            return encoded
        except Exception:
            return None

    def _execute_read(
        self, dispatch: OracleMeshDispatch
    ) -> OracleMeshExecutionOutcome:
        """#5015: one private read whose failures keep an identifiable body.

        The read port is bounded by the server-computed dispatch value (the
        shared 6 MB envelope when an older server omits it). Oversize is
        reported as the existing ``too_large`` marker, every other read or
        download failure as ``read_failed``, and invalid UTF-8 as
        ``read_failed`` too for anything that is not an image. #7447: image
        bytes (png/jpeg/gif/webp) ride the ASCII image envelope so the engine
        can shape one MCP image block, and any other binary refuses as
        ``binary_not_supported``. A failed read is never collapsed into an
        empty success.
        """
        # #5994 D3 후속: before the download, every folder from the granted
        # root down to the file — and the file itself — is checked for a
        # ReparsePoint crossing. The executor's own filesystem answers first
        # (the connector executor runs on the user's PC); where that cannot
        # see — the COM2 relay executor — the same walk runs ON THE PC through
        # the MeshCentral command channel. A hit (or a PC check that cannot
        # complete) refuses the read with the ``link_refused`` marker so not
        # one byte of an outside file crosses the relay. A server that names
        # no root keeps the read exactly as it was before this guard.
        read_bound = _effective_read_bound(dispatch)
        if read_bound is not None and MAX_READ_BYTES_ENVELOPE is not None:
            read_bound = max(1, min(read_bound, MAX_READ_BYTES_ENVELOPE))
        guard_started = time.monotonic()
        raw: bytes | None = None
        if dispatch.granted_root:
            if walk_hits_reparse_point(dispatch.granted_root, dispatch.file_path):
                self._trace_read(dispatch, "link_refused", guard_started,
                                 reason="local_hit")
                return OracleMeshExecutionOutcome(
                    termination="exited", exit_code=1,
                    body=PC_FILE_LINK_REFUSED_MARKER.encode("utf-8"),
                )
            if self._command_port is not None:
                refused = False
                if self._read_single_roundtrip and read_bound is not None:
                    raw, refused = self._read_in_one_roundtrip(
                        dispatch, read_bound, guard_started,
                    )
                if refused:
                    return OracleMeshExecutionOutcome(
                        termination="exited", exit_code=1,
                        body=PC_FILE_LINK_REFUSED_MARKER.encode("utf-8"),
                    )
                # No bytes from the one-reply path means it fell back (a shape it
                # could not verify, a file past its bound, or no command port);
                # the PC walk below then runs exactly as it did before.
                if raw is None:
                    hit, reason, detail = self._pc_reparse_check(
                        granted_root=dispatch.granted_root,
                        file_path=dispatch.file_path,
                        node_ref=dispatch.node_ref,
                    )
                    if hit:
                        self._trace_read(dispatch, "link_refused", guard_started,
                                         reason=reason, detail=detail)
                        return OracleMeshExecutionOutcome(
                            termination="exited", exit_code=1,
                            body=PC_FILE_LINK_REFUSED_MARKER.encode("utf-8"),
                        )
        started = time.monotonic()
        if raw is None:
            # The guard asked the PC and answered, and the bytes are the next round
            # trip. When the one-reply path already produced the payload there is
            # nothing to separate, and no second line is written for it.
            self._trace_read(dispatch, "guard_done", guard_started,
                             path="two_step")
            call: dict[str, Any] = {
                "node_ref": dispatch.node_ref,
                "file_path": dispatch.file_path,
            }
            # The port validates this deadline outright and refuses before the
            # official client runs. An executor with no deadline of its own must
            # therefore leave the argument out so the port's default applies; the
            # None that used to travel here refused every read from 2026-10-29 on.
            if self._timeout is not None:
                call["timeout_seconds"] = self._timeout * 4
            if dispatch.max_bytes is not None or dispatch.read_unbounded:
                # Pass the computed bound only when the poll supplied one (or
                # named the administrator lane); older servers keep the port's
                # historical default.
                call["max_bytes"] = read_bound
            try:
                body = self._read_port.read_bytes(**call)
            except MeshCentralReadTooLarge as exc:
                self._trace_read(dispatch, "read_too_large", started,
                                 error=_safe_error_text(exc))
                return OracleMeshExecutionOutcome(
                    termination="exited", exit_code=1,
                    body=PC_FILE_TOO_LARGE_MARKER.encode("utf-8"),
                )
            except MeshCentralReadRequestRefused as exc:
                # Validation refused the request here: no client ran, no PC was
                # contacted. Reporting this as read_failed hid that distinction.
                self._trace_read(dispatch, "read_refused", started,
                                 error=_safe_error_text(exc))
                return OracleMeshExecutionOutcome(
                    termination="exited", exit_code=1,
                    body=PC_FILE_READ_REFUSED_MARKER.encode("utf-8"),
                )
            except FileNotFoundError:
                self._trace_read(dispatch, "read_missing", started,
                                 error="FileNotFoundError")
                return OracleMeshExecutionOutcome(
                    termination="exited", exit_code=1,
                    body=PC_FILE_NOT_FOUND_MARKER.encode("utf-8"),
                )
            except MeshCentralReadTimeout:
                body = self._read_image_preview_fallback(dispatch)
                if body is None:
                    self._trace_read(dispatch, "read_stalled", started,
                                     error="MeshCentralReadTimeout")
                    return OracleMeshExecutionOutcome(
                        termination="exited", exit_code=1,
                        body=PC_FILE_DOWNLOAD_STALLED_MARKER.encode("utf-8"),
                    )
            except MeshCentralReadRefused as exc:
                body = self._read_image_preview_fallback(dispatch)
                if body is None:
                    transfer_failed = isinstance(exc, MeshCentralDownloadFailed)
                    self._trace_read(
                        dispatch, "download_failed" if transfer_failed else "read_failed",
                        started, error=_safe_error_text(exc),
                    )
                    marker = (
                        PC_FILE_DOWNLOAD_FAILED_MARKER if transfer_failed
                        else PC_FILE_READ_FAILED_MARKER
                    )
                    return OracleMeshExecutionOutcome(
                        termination="exited", exit_code=1,
                        body=marker.encode("utf-8"),
                    )
            except Exception as exc:
                # Unknown transport exceptions keep their own closed failure.
                self._trace_read(dispatch, "read_failed", started,
                                 error=exc.__class__.__name__)
                return OracleMeshExecutionOutcome(
                    termination="exited", exit_code=1,
                    body=PC_FILE_READ_FAILED_MARKER.encode("utf-8"),
                )
            if not isinstance(body, (bytes, bytearray)):
                self._trace_read(dispatch, "read_failed", started,
                                 error="body_not_bytes")
                return OracleMeshExecutionOutcome(
                    termination="exited", exit_code=1,
                    body=PC_FILE_READ_FAILED_MARKER.encode("utf-8"),
                )
            raw = bytes(body)
            self._trace_read(dispatch, "read_ok", started,
                             path="download", bytes=len(raw))
        if read_bound is not None and len(raw) > read_bound:
            # Oversize is refused, never truncated.
            self._trace_read(dispatch, "read_too_large", started,
                             error="staged_oversize")
            return OracleMeshExecutionOutcome(
                termination="exited", exit_code=1,
                body=PC_FILE_TOO_LARGE_MARKER.encode("utf-8"),
            )
        bom_text = _bom_decoded_text(raw)
        if bom_text is not None:
            body, encoding = bom_text
            self._trace_read(dispatch, "read_ok_text", started,
                             encoding=encoding, bytes=len(body))
            return OracleMeshExecutionOutcome(
                termination="exited", exit_code=0, body=body,
            )
        try:
            raw.decode("utf-8")
        except UnicodeDecodeError:
            # #7447: image bytes ride the text channel as one bounded ASCII
            # envelope; the engine parses it, downscales and shapes the MCP
            # image content. Any other binary refuses with its own reason so a
            # quiet decode never pretends a read succeeded.
            mime = _sniff_image_mime(raw)
            if mime is None:
                self._trace_read(dispatch, "read_failed", started, error="binary_not_supported")
                return OracleMeshExecutionOutcome(
                    termination="exited", exit_code=1,
                    body=PC_FILE_BINARY_NOT_SUPPORTED_MARKER.encode("utf-8"),
                )
            wire_bytes, wire_mime = image_for_transport(raw, mime)
            if len(raw) > IMAGE_WIRE_PREVIEW_THRESHOLD and wire_bytes is raw:
                # The optional in-process codec is absent: use the already
                # authorized PC preview path, never send an oversized original
                # merely because Pillow is not installed in the agent.
                preview = self._read_image_preview_fallback(dispatch)
                if preview is not None:
                    wire_bytes, wire_mime = preview, "image/jpeg"
            encoded = base64.b64encode(wire_bytes).decode("ascii")
            envelope = (PC_IMAGE_ENVELOPE_PREFIX + wire_mime + ":" + encoded).encode("utf-8")
            self._trace_read(dispatch, "read_ok_image", started, mime=wire_mime,
                             bytes=len(raw), wire_bytes=len(wire_bytes))
            return OracleMeshExecutionOutcome(
                termination="exited", exit_code=0, body=envelope,
            )
        return OracleMeshExecutionOutcome(termination="exited", exit_code=0, body=raw)

    def _read_in_one_roundtrip(
        self,
        dispatch: OracleMeshDispatch,
        read_bound: int,
        started: float,
    ) -> tuple[bytes | None, bool]:
        """Guard-then-read in ONE command reply; ``(bytes, refused)``.

        ``(None, False)`` means "use the two-step path": the reply could not be
        verified, the file is past this lane's bound, or no command port exists.
        ``(None, True)`` is the guard's own verdict, and it is returned without a
        single byte, exactly as the separate walk refused before.
        """
        max_bytes = min(int(read_bound), SINGLE_ROUNDTRIP_MAX_BYTES)
        script = _single_roundtrip_script(
            granted_root=dispatch.granted_root or "",
            file_path=dispatch.file_path,
            max_bytes=max_bytes,
        )
        call_started = time.monotonic()
        try:
            with self._console_lock(dispatch.node_ref), console_exchange("read", dispatch.node_ref):
                outcome = self._command_port.run_command(
                    node_ref=dispatch.node_ref,
                    command=script,
                    # The same deadline shape the read lane uses: a deployment that
                    # names a base step gets four of them, and one that names none
                    # keeps the platform's own bound.
                    timeout_seconds=(self._timeout * 4 if self._timeout is not None else None),
                )
        except Exception as exc:
            self._trace_read(dispatch, "single_roundtrip_fallback", call_started,
                             error=_safe_error_text(exc))
            return None, False
        termination = getattr(outcome, "termination", None)
        if termination not in ("exited", "no_exit_code"):
            self._trace_read(dispatch, "single_roundtrip_fallback", call_started,
                             termination=str(termination))
            return None, False
        raw = getattr(outcome, "output", b"")
        if not isinstance(raw, (bytes, bytearray)):
            self._trace_read(dispatch, "single_roundtrip_fallback", call_started,
                             error="output_not_bytes")
            return None, False
        verdict, payload = _parse_single_roundtrip(bytes(raw))
        if verdict == READ_VERDICT_LINK_REFUSED:
            self._trace_read(dispatch, "link_refused", started, reason="pc_hit")
            return None, True
        if verdict != "bytes" or payload is None:
            self._trace_read(dispatch, "single_roundtrip_fallback", call_started,
                             error="unverified_reply")
            return None, False
        self._trace_read(dispatch, "read_ok", call_started,
                         path="single_roundtrip", bytes=len(payload))
        return payload, False

    def _trace_command(
        self,
        dispatch: OracleMeshDispatch,
        phase: str,
        started: float,
        **fields: Any,
    ) -> None:
        """Bounded phase correlation only: never command or output content.

        Logging is strictly observational. A closed/broken stderr, a formatter
        error, or a failing test double must never change the execution result.
        """
        try:
            elapsed_ms = max(0, int((time.monotonic() - started) * 1000))
            safe = " ".join(
                f"{key}={value}"
                for key, value in fields.items()
                if value is not None and isinstance(value, (str, int, bool))
            )
            print(
                f"{phases.COMMAND_JOURNAL_MARKER} phase={phase}"
                f" ts={datetime.now(timezone.utc).isoformat()}"
                f" elapsed_ms={elapsed_ms}"
                f" dispatch_id={dispatch.dispatch_id}"
                f" request_id={dispatch.request_id or '-'}"
                f" command_id={dispatch.command_id}"
                f" run_hash={_pc_run_hash(dispatch.run_id) or 'none'}"
                + (f" {safe}" if safe else ""),
                file=sys.stderr,
                flush=True,
            )
            stall.bridge_observe(dispatch.node_ref, phase)
        except Exception:
            pass

    def _trace_persist(
        self, dispatch: OracleMeshDispatch, started: float,
        persist_error: Optional[str],
    ) -> None:
        """#39: the persist leg's own line, with its closed failure name.

        The result bytes must be durable before the post. When they are not, the
        operator has to see which OSError it was — the issue asks for the closed
        reason, never a path or any content. ``persisted`` stays the same phase
        name the journal already carries; the reason field is added only there.
        """
        self._trace_command(
            dispatch, phases.PERSISTED, started,
            reason=persist_error if persist_error is not None else None,
        )

    def _pc_reparse_check(
        self, *, granted_root: str, file_path: str, node_ref: str,
    ) -> tuple[bool, str | None, str | None]:
        """Run a ReparsePoint walk ON THE PC through the MeshCentral command channel.

        The walk checks every folder from the granted root down to the file -
        and the file itself - for the ReparsePoint attribute. A hit (or a check
        that cannot be completed) means the read is refused before the download
        starts, so not one byte of an outside file crosses the relay.

        Returns ``(hit, reason, detail)``. Every refusal used to share one fixed
        trace string, so a real link hit could not be told from a check that
        never ran — the 11-05 outage was the second kind. ``reason`` is
        ``pc_hit``, ``pc_no_marker`` or ``pc_check_error``; ``detail`` names the
        exception class or the termination that failed the check closed, and
        never carries command output.
        """
        if self._command_port is None:
            # 명령 채널이 없으면 검사 자체가 불가능 — fail closed
            return True, "pc_check_error", "no_command_port"
        guard_root = _pc_guard_root(granted_root)
        guard_target = file_path.strip().replace("/", "\\")
        script = (
            "$ErrorActionPreference = 'Stop';"
            "$root = " + _ps_literal_for_root(guard_root) + ";"
            "$target = " + _ps_literal_for_root(guard_target) + ";"
            "$walk = $root;"
            "$hit = $false;"
            "try {"
            " if (-not $target.StartsWith($root, [StringComparison]::OrdinalIgnoreCase)) { $hit = $true };"
            " if (-not $hit) {"
            "  $rest = $target.Substring($root.Length);"
            "  foreach ($seg in $rest.Split([char]'\\')) {"
            "   if (-not $seg) { continue };"
            "   $walk = Join-Path $walk $seg;"
            "   if (-not (Test-Path -LiteralPath $walk)) { break };"
            "   $item = Get-Item -LiteralPath $walk -Force -ErrorAction SilentlyContinue;"
            "   if ($item -and (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0))"
            "   { $hit = $true; break }"
            "  }"
            " }"
            "} catch { $hit = $true };"
            "$account = [ordered]@{hit=[bool]$hit};"
            "$json = ConvertTo-Json -InputObject $account -Compress;"
            "$encoded = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($json));"
            "Write-Output ('PADIEM_PC_REPARSE=' + $encoded);"
        )
        try:
            with self._console_lock(node_ref), console_exchange("read", node_ref):
                outcome = self._command_port.run_command(
                    node_ref=node_ref, command=script, timeout_seconds=30,
                )
            # 11-05: the command port's outcome carries ``output`` — the same
            # field the command lane reads. ``outcome.body`` never existed on
            # MeshCentralCommandOutcome (a frozen slots dataclass), so this
            # line raised AttributeError, fell into the except below, and the
            # guard failed closed for every read on every PC even when the PC
            # answered hit=false. Only a run the PC actually finished can
            # carry a verdict.
            # The guard is cmdlets and .NET calls only, so PowerShell leaves
            # ``$LASTEXITCODE`` empty and the port reports ``no_exit_code``:
            # the console answered completely, the code is simply unobserved
            # (measured on the real PC, 11-05 16:20). Both shapes carry the
            # whole transcript; anything else did not finish on the PC.
            termination = getattr(outcome, "termination", None)
            if termination not in ("exited", "no_exit_code"):
                # 검사 명령이 끝까지 돌지 못함 → fail closed
                return True, "pc_check_error", f"termination={termination}"
            raw = getattr(outcome, "output", b"")
            if not isinstance(raw, (bytes, bytearray)):
                return True, "pc_check_error", "output_not_bytes"
            text = bytes(raw).decode("utf-8", errors="replace")
            for line in text.splitlines():
                if not line.startswith("PADIEM_PC_REPARSE="):
                    continue
                try:
                    parsed = json.loads(
                        base64.b64decode(line[len("PADIEM_PC_REPARSE="):]))
                except Exception as exc:
                    return True, "pc_check_error", exc.__class__.__name__
                hit = parsed.get("hit") if isinstance(parsed, dict) else None
                # A marker that does not carry an explicit boolean verdict is a
                # check that cannot report — refuse closed, and say so.
                if type(hit) is not bool:
                    return True, "pc_check_error", "hit_not_bool"
                if hit:
                    return True, "pc_hit", None
                return False, None, None
            return True, "pc_no_marker", None  # account line 없음 — 검사 실패
        except Exception as exc:
            # A channel that refuses or breaks cannot answer the walk, so the
            # read stays refused — and the trace now says which failure it was.
            return True, "pc_check_error", exc.__class__.__name__

    def _trace_read(
        self, dispatch: OracleMeshDispatch, phase: str, started: float,
        **fields: Any,
    ) -> None:
        """Bounded read-lane correlation: a class and a reason, never content.

        Every read failure used to leave the process as one fixed marker, so a
        refused read could not be told apart from a missing file or a dead
        channel. This line is the observable that answers "why" without ever
        carrying bytes the PC was asked to hand over.
        """
        try:
            elapsed_ms = max(0, int((time.monotonic() - started) * 1000))
            safe = " ".join(
                f"{key}={value}"
                for key, value in fields.items()
                if value is not None and isinstance(value, (str, int, bool))
            )
            print(
                "oracle-mesh-read"
                f" phase={phase}"
                f" ts={datetime.now(timezone.utc).isoformat()}"
                f" elapsed_ms={elapsed_ms}"
                f" dispatch_id={dispatch.dispatch_id}"
                f" run_hash={_pc_run_hash(dispatch.run_id) or 'none'}"
                + (f" {safe}" if safe else ""),
                file=sys.stderr,
                flush=True,
            )
        except Exception:
            pass

    def _cancel_probe(self, dispatch: OracleMeshDispatch) -> Callable[[], bool]:
        """Ask the server, once per idle read slice, whether the owner stopped this.

        The answer that ends a real command must come from the server's own record
        of the owner's press, so every other case - no dispatch id, a refused
        channel, a non-200, a body that is not that shape - is "no". Choosing "no"
        on a transport problem is deliberate: an unreadable answer is not an owner's
        stop, and the cost of the other reading is a PC operation that was never
        asked to end.
        """
        dispatch_id = str(getattr(dispatch, "dispatch_id", "") or "")
        if not dispatch_id:
            return lambda: False

        def probe() -> bool:
            try:
                status, body = self._post(CANCEL_PATH, {"dispatch_id": dispatch_id})
            except Exception:
                return False
            if status != 200 or not isinstance(body, dict):
                return False
            return body.get("cancelled") is True

        return probe

    def _line_guard(self, dispatch: OracleMeshDispatch) -> Callable[[], bool]:
        """Ask the server whether this PC's console may be cleared at all.

        True means "nothing on this PC is claimed, clear it". Every other answer -
        a live claim under any executor host, a refused channel, a non-200, a body
        that is not that shape - is False. The reading is deliberate and is the
        opposite of the cancel probe's: the action this answer unlocks ends a process
        on a customer machine, so an unreadable answer must never be the one that
        authorises it. A PC that stays wedged for one more minute is recoverable; a
        real command cut short is not, and standard rule 1 forbids it.
        """
        node_ref = str(getattr(dispatch, "node_ref", "") or "")
        dispatch_id = str(getattr(dispatch, "dispatch_id", "") or "")
        if not node_ref:
            return lambda: False

        def probe() -> bool:
            try:
                status, body = self._post(
                    BUSY_PATH,
                    {"node_ref": node_ref, "dispatch_id": dispatch_id},
                )
            except Exception:
                return False
            if status != 200 or not isinstance(body, dict):
                return False
            if body.get("ok") is not True:
                return False
            return body.get("working") is False

        return probe

    @staticmethod
    def build_user_helper_pipe_client_ps(*, request_id: str, shell: str,
                                         command: str, cwd: str | None,
                                         timeout_seconds: int,
                                         distro: str | None,
                                         task_arguments: str | None = None,
                                         task_path: str = USER_HELPER_TASK_PATH,
                                         task_name: str = USER_HELPER_TASK_NAME,
                                         cancel_poll_url: str | None = None,
                                         cancel_token: str | None = None,
                                         dispatch_id: str | None = None,
                                         emit_transport_heartbeat: bool = False,
                                         job_action: str | None = None, job_scope: str | None = None,
                                         job_receipt: str = "") -> str:
        """#7076c/#7105: PS pipe client sent via runcommand (SYSTEM) to the PC.

        The script runs on the target PC as SYSTEM. It reads the registered
        Padiem task's own arguments, takes ``--device-id`` from that string, and
        computes the pipe name locally with UTF-8 SHA-256. The dispatch's
        ``device_id`` is never used: both installation lanes (one-click pairing
        tag and connector ``mesh_node_id``) are already represented by the value
        the installer wrote into the task.

        ``task_arguments`` is a test seam. A CI runner has no registered Padiem
        task, so a test can supply the exact argument string the installer
        writes. No production caller passes it, and the parsing, hashing, frame
        bytes and nonce are the same either way.

        Secret value is never printed. A missing task, a missing ``--device-id``,
        or a missing secret file is reported as user_session_unavailable before
        any pipe connect - no SYSTEM fallback.
        """
        import base64 as _b64
        import json as _json
        mat = "\n".join([request_id, shell, cwd or "", command, str(int(timeout_seconds)), distro or ""]).encode("utf-8")
        # material is not secret; embed as base64 data for exact byte fidelity.
        mat_b64 = _b64.b64encode(mat).decode("ascii")
        payload = {
            "request_id": request_id, "shell": shell, "cwd": cwd,
            "command": command, "timeout_seconds": int(timeout_seconds), "distro": distro,
        }
        req_b64 = _b64.b64encode(_json.dumps(payload, ensure_ascii=True, separators=(",", ":")).encode("utf-8")).decode("ascii")
        if task_arguments is None:
            # #7196: Get-ScheduledTask reaches the task through the Task Scheduler COM
            # service, which carries no timeout of its own and was a second way for
            # this client to wait with no bound. The task's definition is also a file
            # the installer writes under %SystemRoot%\System32\Tasks, and SYSTEM (this
            # client's account) reads it directly, so ``--device-id`` and
            # ``--secret-file`` come from that file's <Arguments> with no service call.
            # The relative path is the registered task folder plus its name.
            _rel_parts = [p for p in str(task_path).split("\\") if p]
            _task_rel = ps_literal("\\".join(_rel_parts + [str(task_name)]))[1:-1]
            arguments_source = (
                "\n  $txp=[IO.Path]::Combine($env:SystemRoot,'System32\\Tasks\\@@TASK_REL@@')"
                "\n  if(-not [IO.File]::Exists($txp)){ Fail 'user_session_unavailable' 'helper task file is not present' }"
                "\n  $arg=''"
                "\n  try { $__tx=New-Object System.Xml.XmlDocument; $__tx.Load($txp); $__ex=@($__tx.Task.Actions.Exec); if($__ex.Count -ge 1){ $arg=[string]$__ex[0].Arguments } } catch { $arg='' }"
                "\n  if(-not $arg){ Fail 'user_session_unavailable' 'helper task arguments are unavailable' }"
            ).replace("@@TASK_REL@@", _task_rel)
        else:
            arguments_source = (
                "\n  $arg=[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('"
                + _b64.b64encode(str(task_arguments).encode("utf-8")).decode("ascii")
                + "'))"
            )
        # #7196: an overall backstop so a helper that accepts and then neither
        # finishes nor drops cannot hold forever. The floor is 180s and the request
        # timeout gets +120s of slack, so a command that finishes within its own
        # timeout is never cut - this is why the request timeout is NOT used as the
        # deadline directly (that cut a healthy 32s command, #7107). The operator can
        # raise it (PADIEM_MESH_USER_HELPER_REPLY_SECONDS > 0) or disable it (< 0).
        overall_backstop = max(180, int(timeout_seconds) + 120)
        # #7215: the user-mode stop channel. All three present enables the client's
        # cancel poll; any absent (older server / no public base) embeds empty and the
        # client never self-cancels (the backstop alone bounds it). These are
        # per-dispatch capabilities, not long-lived secrets. A value carrying a quote
        # or control char is dropped rather than escaped into a PS literal on a PC.
        def _ps_literal_safe(value: str | None) -> str:
            text = str(value or "")
            if any(ch in PS_SINGLE_QUOTES for ch in text) or any(ord(ch) < 32 for ch in text):
                return ""
            return text
        cancel_url_lit = _ps_literal_safe(cancel_poll_url)
        cancel_token_lit = _ps_literal_safe(cancel_token)
        cancel_dispatch_lit = _ps_literal_safe(dispatch_id)
        if not (cancel_url_lit and cancel_token_lit and cancel_dispatch_lit):
            cancel_url_lit = cancel_token_lit = cancel_dispatch_lit = ""
        secret_guard = (
            USER_HELPER_SECRET_PATH_GUARD_PS
            + "\n  if(-not (__PadiemSecretPathOk $secretFile ($env:ProgramData+'\\"
            + USER_HELPER_SECRET_FOLDER + "'))){"
            " Fail 'helper_secret_path_refused'"
            " 'helper secret file is outside the Padiem folder' }"
        )
        # #7564: between Connect and the first byte, the OS names the process that
        # owns the server side of this very connection. The command leaves only
        # when that process's session and user are the console session's own.
        pipe_server_check = (
            "\n  $__padiemCi=__PadiemConsoleIdentity"
            "\n  if(-not $__padiemCi[1]){"
            " Fail 'helper_pipe_server_mismatch' 'console session user could not be determined' }"
            "\n  if(-not (__PadiemPipeServerOk $client $__padiemCi[0] $__padiemCi[1])){"
            " Fail 'helper_pipe_server_mismatch'"
            " 'pipe server did not verify as the console session user' }\n"
        )
        script = pipe_client_template(job_action, job_scope, job_receipt)
        final = (
            script.replace("@@MAT_B64@@", mat_b64)
            .replace("@@REQ_B64@@", req_b64)
            .replace("@@ARGUMENTS_SOURCE@@", arguments_source)
            .replace("@@OVERALL_SECONDS@@", str(overall_backstop))
            .replace("@@CANCEL_URL@@", cancel_url_lit)
            .replace("@@DISPATCH_ID@@", cancel_dispatch_lit)
            .replace("@@CANCEL_TOKEN@@", cancel_token_lit)
            .replace("@@PIPE_GUARD@@", USER_HELPER_PIPE_GUARD_PS)
            .replace("@@SECRET_GUARD@@", secret_guard)
            .replace("@@PIPE_SERVER_CHECK@@", pipe_server_check)
            .replace("@@TRANSPORT_HEARTBEAT@@", USER_HELPER_TRANSPORT_HEARTBEAT_PS if emit_transport_heartbeat else "")
        )
        # The staged console delivery carries this body as base64 chunk lines
        # inside the OS single-argument ceiling ``run_command`` enforces; refuse
        # here, at the builder, if the body could not fit even before that check.
        if len(final.encode("utf-8")) * 4 // 3 + 8192 > _OS_ARGV_ELEMENT_BYTES:
            raise ContractError(
                "the user-mode pipe client script exceeds the delivery bound"
            )
        return final

    _parse_user_helper_outcome = staticmethod(parse_user_helper_outcome)
    _session_refused = staticmethod(session_refused)

    def _execute_user_mode_command(self, dispatch: OracleMeshDispatch, *, additional_cancel_probe=None) -> OracleMeshExecutionOutcome:
        run = run_user_mode_command(
            self, dispatch, additional_cancel_probe=additional_cancel_probe,
            outcome_type=OracleMeshExecutionOutcome, channel_refused=OracleMeshChannelRefused,
        )
        if isinstance(run, OracleMeshExecutionOutcome):
            return run
        term, out = run.termination, run.output
        mat, shell_name = run.material, run.shell_name
        status_scope, req_id = run.status_scope, run.request_id
        phase = run.phase
        if term == "cancelled":
            # The user helper ended the child when this dispatch was stopped.
            # #7646: the helper ends the child it started, but the console wrapper that
            # carried the client is a different process, and anything the command body
            # started under it is a member of this dispatch's job. Ending the job by the
            # dispatch's own name is what reaches those, and it is the only step that
            # does - a user-mode stop never asked the executor for a tree end before.
            # A dispatch from before this change has no job and this changes nothing.
            self._end_user_mode_job(dispatch, phase)
            return OracleMeshExecutionOutcome(termination="cancelled", exit_code=None, body=b"",
                                              helper_receipt=run.helper_receipt)
        # #7182b: the wrapped client ends with cmdlet-only work, so PowerShell
        # records no $LASTEXITCODE and the sentinel prints an empty value
        # (``no_exit_code``). That is a completed answer, not a silent console:
        # the reply frame carries the command's own exit code. Requiring the
        # literal string "exited" here turned the fix for the missing sentinel
        # into the same "helper pipe is not available" reply.
        if term not in ("exited", "no_exit_code"):
            # #28: the request was handed over, so the command may have run even
            # though this reply is not a completed frame. Say so, and never let
            # a caller read this as "nothing happened".
            return OracleMeshExecutionOutcome(termination="exited", exit_code=1,
                body=json.dumps({"ok": False,
                    "error_code": session_transport_failure(mat, handed_over=True),
                    "detail": "요청이 PC에 전달된 뒤 응답을 잃었습니다.",
                    "execution": "unknown", "retry_safe": False},
                    ensure_ascii=True).encode("utf-8"))
        if shell_name == "session":
            return parse_session_helper_outcome(bytes(out), mat, status_scope, req_id)
        return _ps_quote_hint(
            getattr(dispatch, "command_text", None),
            replace(self._parse_user_helper_outcome(bytes(out)), helper_receipt=run.helper_receipt),
        )

    def _end_user_mode_job(self, dispatch: OracleMeshDispatch,
                           phase: Callable[[str], None]) -> bool:
        return _end_user_mode_job_impl(self, dispatch, phase)

    def _execute_command(
        self, dispatch: OracleMeshDispatch, *, additional_cancel_probe=None
    ) -> OracleMeshExecutionOutcome:
        if getattr(dispatch, "user_mode", False):
            return self._execute_user_mode_command(dispatch, additional_cancel_probe=additional_cancel_probe)
        if session_material(dispatch.command_text) is not None:
            return self._session_refused("pc_session_user_mode_only")
        """#4139 terminal lane: run the command the server put in the dispatch.

        The exit code is whatever the PC reported through the sentinel. When no
        code was observed the outcome says so (``no_reply`` for no console
        answer, ``timed_out`` for a wait that expired, ``no_exit_code`` for a
        complete console answer whose ``$LASTEXITCODE`` was empty) instead of
        borrowing the shell's own success.
        """
        if self._command_port is None:
            # A command dispatch on an executor that was not composed with a
            # command port is a misconfiguration, not a silent no-op.
            raise OracleMeshChannelRefused("command execution is not configured")
        started = time.monotonic()
        self._trace_command(dispatch, phases.START, started)

        def phase(phase_name: str) -> None:
            self._trace_command(dispatch, phase_name, started)

        owner_cancel = self._cancel_probe(dispatch)
        def cancelled():
            return (callable(additional_cancel_probe) and additional_cancel_probe()) or owner_cancel()

        # #8037: declared share commands gain the 20 s bound; local: no bound.
        from .pc_share_deadline import (
            command_run_kwargs, run_share_bounded_command,
            share_bound_seconds, share_unavailable_body, stop_share_command)
        try:
            observed, share_deadline = run_share_bounded_command(
                port=self._command_port, dispatch=dispatch,
                run_command=lambda **options: self._run_command_port(dispatch, **options),
                share_seconds=share_bound_seconds(dispatch),
                clock=getattr(self, "_share_clock", None),
                stop_on_pc=stop_share_command, phase=phase, cancel_probe=cancelled,
                run_kwargs=command_run_kwargs(
                    executor=self, dispatch=dispatch, phase=phase,
                    deadline_kwargs=_dispatch_deadline_kwargs(self._command_port, dispatch)),
            )
        except Exception as exc:
            if type(exc).__name__ == "MeshCentralCommandRefused":
                # The port refused before the PC was asked. Collapsing that into
                # ``no_reply`` would report a silent console for a command that
                # never ran, so the two observations stay separate.
                self._trace_command(dispatch, phases.REFUSED, started, reason="port")
                return OracleMeshExecutionOutcome(
                    termination="not_executed", exit_code=None, body=b"",
                )
            self._trace_command(
                dispatch, phases.ERROR, started, error_type=type(exc).__name__,
            )
            return OracleMeshExecutionOutcome(termination="no_reply", exit_code=None, body=b"")
        termination = getattr(observed, "termination", "no_reply")
        if termination not in (
            "exited", "timed_out", "no_reply", "no_exit_code", "not_executed",
            "output_too_large", "bad_reply", "cancelled",
        ):
            termination = "no_reply"
        exit_code = getattr(observed, "exit_code", None)
        if isinstance(exit_code, bool) or not isinstance(exit_code, int):
            exit_code = None
        if termination in ("exited", "output_too_large") and exit_code is None:
            # The sentinel line arrived without a number: the exit code is not
            # observed, so the run cannot claim a clean exit.
            termination = "no_reply"
        body = getattr(observed, "output", b"")
        if not isinstance(body, (bytes, bytearray)):
            body = b""
        raw = bytes(body)
        if share_deadline is not None and share_deadline.expired:
            self._trace_command(dispatch, phases.RESULT, started, reason="share_unavailable")
            return OracleMeshExecutionOutcome(termination="no_exit_code",
                                              exit_code=None, body=share_unavailable_body())
        blocked = getattr(observed, "line_blocked", 0)
        cleared = getattr(observed, "line_cleared", 0)
        blocked = blocked if isinstance(blocked, int) and not isinstance(blocked, bool) else 0
        cleared = cleared if isinstance(cleared, int) and not isinstance(cleared, bool) else 0
        self._line_blocked += max(0, blocked)
        self._line_cleared += max(0, cleared)
        self._trace_command(
            dispatch, phases.RESULT, started, termination=termination,
            output_bytes=len(raw),
            line_blocked=blocked or None,
            line_cleared=cleared or None,
        )
        return OracleMeshExecutionOutcome(
            termination=termination, exit_code=exit_code, body=raw,
        )

    def _execute_desktop(
        self, dispatch: OracleMeshDispatch
    ) -> OracleMeshExecutionOutcome:
        """#4139 desktop lane: one relay observation or input on the PC.

        The op grammar is parsed before the PC is asked: an unknown op is
        ``not_executed``, never a guessed click. A capture returns the JPEG
        bytes as the body with the observation as the note; an input op
        returns an empty body with its note. Oversize bodies are withheld,
        never truncated.
        """
        from .local_agent_meshcentral_desktop_port import parse_desktop_op

        if self._desktop_port is None:
            raise OracleMeshChannelRefused("desktop execution is not configured")
        try:
            op, arg = parse_desktop_op(dispatch.command_text or "")
        except Exception:
            return OracleMeshExecutionOutcome(
                termination="not_executed", exit_code=None, body=b"",
                note="the desktop op was refused before the PC was asked",
            )
        if op == "type":
            # The row names the value, never carries it. A claim without the
            # one-shot delivery is refused: typing a marker or a stale string
            # would be worse than not acting.
            text = _desktop_dispatch_text(dispatch)
            if text is None:
                return OracleMeshExecutionOutcome(
                    termination="not_executed", exit_code=None, body=b"",
                    note="the typed text was not delivered",
                )
            arg = text
        try:
            desktop_timeout: dict[str, Any] = {}
            if self._timeout is not None:
                # A full multi-monitor redraw moves megabytes of tiles; the
                # read lane already waits timeout*4 for the same reason.
                desktop_timeout["timeout_seconds"] = max(1, self._timeout * 4)
            observed = self._desktop_port.run_desktop_op(
                node_ref=dispatch.node_ref,
                op=op,
                arg=arg,
                **desktop_timeout,
            )
        except Exception as exc:
            if type(exc).__name__ == "MeshCentralDesktopRefused":
                return OracleMeshExecutionOutcome(
                    termination="not_executed", exit_code=None, body=b"",
                    note="the desktop relay was refused before the PC was asked",
                )
            return OracleMeshExecutionOutcome(
                termination="desktop_unavailable", exit_code=None, body=b"",
                note="the desktop session did not answer",
            )
        termination = getattr(observed, "termination", "desktop_unavailable")
        if termination not in (
            "captured", "acted", "desktop_unavailable", "timed_out",
            "not_executed", "output_too_large",
        ):
            termination = "desktop_unavailable"
        note = getattr(observed, "note", "")
        if not isinstance(note, str):
            note = ""
        body = getattr(observed, "image", b"")
        if not isinstance(body, (bytes, bytearray)):
            body = b""
        raw = bytes(body)
        if termination == "captured" and not raw:
            termination = "desktop_unavailable"
            note = (note + "; no image bytes" if note else "no image bytes")

        return OracleMeshExecutionOutcome(
            termination=termination, exit_code=None, body=raw, note=note,
        )

    # ---- held-result persistence -------------------------------------
    def _pending_dir_path(self) -> Optional[str]:
        import os

        if not isinstance(self._pending_dir, str) or not self._pending_dir:
            return None
        return self._pending_dir

    def _pending_meta_path(self) -> Optional[str]:
        import os

        directory = self._pending_dir_path()
        if directory is None:
            return None
        return os.path.join(directory, _PENDING_META_NAME)

    @staticmethod
    def _pending_body_name(digest: str) -> str:
        """The body file is named after its own digest.

        A new held result therefore lands in a new file instead of truncating
        the body an existing manifest still points at, which is what makes the
        two-step commit below safe.
        """
        return _PENDING_BODY_PREFIX + digest[:32] + _PENDING_BODY_SUFFIX

    @staticmethod
    def _atomic_write(directory: str, name: str, payload: bytes) -> None:
        """Create-or-replace one file, fully written, or leave the old one alone.

        Node/POSIX guarantee ``os.replace`` is atomic within a directory, and
        the fsyncs put both the bytes and the rename on disk before the executor
        posts. The previous code opened the live file with ``O_TRUNC`` and
        ignored the error, so a full disk or a crash mid-write destroyed the
        only copy of an execution the PC had already performed.
        """
        import os
        import tempfile

        fd, temp = tempfile.mkstemp(dir=directory, prefix=".tmp-", suffix=".part")
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp, os.path.join(directory, name))
        except BaseException:
            try:
                os.unlink(temp)
            except OSError:
                pass
            raise
        try:
            dir_fd = os.open(directory, os.O_RDONLY)
        except OSError:
            return  # not every platform lets a directory be fsynced
        try:
            os.fsync(dir_fd)
        except OSError:
            pass
        finally:
            os.close(dir_fd)

    def _persist_pending(self) -> Optional[str]:
        """Make the held result durable before submitting it.

        Returns ``None`` when the result is durable (or already was), and the
        OSError name when it is not — the caller reports that instead of
        pretending a write that failed happened. A crash between a real
        execution and the server's acceptance must never re-execute the PC
        command on restart, so recovery only resends these exact bytes.

        Commit order: the content-addressed body first, then the manifest that
        names it. A crash between the two leaves the previous complete pair
        readable and the new body unreferenced, never a manifest whose bytes
        are gone.
        """
        import os

        directory = self._pending_dir_path()
        if directory is None or self._pending is None:
            return None
        dispatch, outcome = self._pending
        digest = hashlib.sha256(outcome.body).hexdigest()
        body_name = self._pending_body_name(digest)
        meta = {
            "dispatch_id": dispatch.dispatch_id,
            "nonce": dispatch.nonce,
            "node_ref": dispatch.node_ref,
            "file_path": dispatch.file_path,
            "command_id": dispatch.command_id,
            "run_id": dispatch.run_id,
            "kind": dispatch.kind,
            "command_text": dispatch.command_text,
            "max_bytes": dispatch.max_bytes,
            "background": dispatch.background,
            "shell_detached": dispatch.shell_detached,
            "owner_ref": dispatch.owner_ref,
            "termination": outcome.termination,
            "exit_code": outcome.exit_code,
            "note": outcome.note if isinstance(outcome.note, str) else "",
            "content_sha256": digest,
            "content_bytes": len(outcome.body),
            "body_name": body_name,
        }
        if outcome.helper_receipt is not None:
            meta["helper_receipt"] = outcome.helper_receipt
        encoded = json.dumps(meta).encode("utf-8")
        meta_path = os.path.join(directory, _PENDING_META_NAME)
        if self._pending_body_name_matches(meta_path, encoded):
            # The exact same held result is already durable. A plain resend
            # rewrites nothing, so the good copy is never exposed to a write
            # that cannot change it.
            self._pending_body = body_name
            return None
        try:
            if not os.path.exists(os.path.join(directory, body_name)):
                self._atomic_write(directory, body_name, outcome.body)
            self._atomic_write(directory, _PENDING_META_NAME, encoded)
        except OSError as exc:
            return type(exc).__name__
        previous = self._pending_body
        if previous is not None and previous != body_name:
            try:
                os.remove(os.path.join(directory, previous))
            except OSError:
                pass  # an unreferenced body is harmless; the manifest is current
        self._pending_body = body_name
        return None

    def _pending_body_name_matches(self, meta_path: str, encoded: bytes) -> bool:
        import os

        try:
            with open(meta_path, "rb") as handle:
                current = handle.read()
        except OSError:
            return False
        if current != encoded:
            return False
        try:
            manifest = json.loads(current.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return False
        name = manifest.get("body_name") if isinstance(manifest, dict) else None
        if not isinstance(name, str) or not name:
            return False
        return os.path.exists(os.path.join(os.path.dirname(meta_path), name))

    @staticmethod
    def _safe_quarantine_stem(dispatch_id: str) -> str:
        import hashlib as _hashlib

        if (
            isinstance(dispatch_id, str)
            and dispatch_id
            and len(dispatch_id) <= 128
            and all(ch.isalnum() or ch in "-_." for ch in dispatch_id)
        ):
            return dispatch_id
        return "id-" + _hashlib.sha256(str(dispatch_id).encode("utf-8")).hexdigest()[:16]

    def _clear_persisted_pending(self) -> None:
        """Drop the accepted manifest and the body it names, nothing newer.

        Bodies are removed through the manifest that references them, so an
        accepted result cannot delete a body another result still points at.
        """
        import os

        directory = self._pending_dir_path()
        if directory is None:
            return
        meta_path = os.path.join(directory, _PENDING_META_NAME)
        names = [_PENDING_META_NAME]
        try:
            with open(meta_path, "rb") as handle:
                manifest = json.loads(handle.read().decode("utf-8"))
            if isinstance(manifest, dict) and isinstance(manifest.get("body_name"), str):
                names.append(manifest["body_name"])
        except (OSError, ValueError, UnicodeDecodeError):
            pass
        if self._pending_body:
            names.append(self._pending_body)
        names.append(_PENDING_BODY_NAME)  # pre-content-addressed layout
        for name in dict.fromkeys(names):
            try:
                os.remove(os.path.join(directory, name))
            except OSError:
                pass
        self._pending_body = None

    def _quarantine_pending(self, *, reason: str, status: Any = None, code: Any = None) -> dict[str, Any]:
        """Preserve a permanently refused result and release the queue.

        The bytes, the dispatch identity and the refusal cause stay on disk
        under a dispatch-derived name; nothing is re-executed and nothing is
        silently discarded.
        """
        import os
        import time

        dispatch, outcome = self._pending if self._pending is not None else (None, None)
        stem = self._safe_quarantine_stem(
            dispatch.dispatch_id if dispatch is not None else "unknown"
        )
        record: dict[str, Any] = {
            "reason": reason,
            "status": status,
            "code": code,
            "quarantined_at": int(time.time()),
        }
        quarantine_path: Any = None
        persist_error: Any = None
        if self._pending is not None and self._pending_dir:
            body = outcome.body if outcome is not None else b""
            record.update({
                "dispatch_id": dispatch.dispatch_id,
                "nonce_sha256": hashlib.sha256(dispatch.nonce.encode("utf-8")).hexdigest(),
                "node_ref": dispatch.node_ref,
                "run_id": dispatch.run_id,
                "kind": dispatch.kind,
                "max_bytes": dispatch.max_bytes,
                "termination": outcome.termination,
                "exit_code": outcome.exit_code,
                "note": outcome.note if isinstance(outcome.note, str) else "",
                "content_sha256": hashlib.sha256(body).hexdigest(),
                "content_bytes": len(body),
            })
            base = os.path.join(self._pending_dir, "quarantine-" + stem)
            quarantine_path = base + ".json"
            body_name = os.path.basename(base) + ".body"
            record["body_name"] = body_name
            persist_error: Any = None
            try:
                if not os.path.exists(base + ".body"):
                    self._atomic_write(self._pending_dir, body_name, body)
                if not os.path.exists(quarantine_path):
                    self._atomic_write(
                        self._pending_dir, os.path.basename(quarantine_path),
                        json.dumps(record).encode("utf-8"),
                    )
            except OSError as exc:
                # The cause is reported instead of swallowed: a quarantine that
                # could not be written must not look like preserved evidence.
                persist_error = type(exc).__name__
                record["persist_error"] = persist_error
                try:
                    self._atomic_write(
                        self._pending_dir, os.path.basename(quarantine_path),
                        json.dumps(record).encode("utf-8"),
                    )
                except OSError:
                    quarantine_path = None
        self._pending = None
        self._rejections = 0
        self._transients = 0
        self._clear_persisted_pending()
        report: dict[str, Any] = {
            "ok": False, "dropped": True, "quarantined": True,
            "quarantine_path": quarantine_path, "status": status, "code": code,
            "reason": reason,
        }
        if persist_error is not None:
            report["persist_error"] = persist_error
        return report

    def load_pending(self) -> bool:
        """Recover a result held across a restart: resend-only, never re-run.

        Returns True when a held result was restored. A corrupt or foreign
        file is quarantined aside, never executed: recovery resends bytes the
        PC really produced, nothing else.
        """
        import os

        directory = self._pending_dir_path()
        if directory is None:
            return False
        meta_path = os.path.join(directory, _PENDING_META_NAME)
        if not os.path.exists(meta_path):
            return False
        try:
            with open(meta_path, "r", encoding="utf-8") as handle:
                meta = json.load(handle)
        except OSError:
            return False
        except (ValueError, UnicodeDecodeError):
            stem = "corrupt-" + str(os.getpid())
            try:
                os.replace(meta_path, os.path.join(directory, "quarantine-" + stem + ".json"))
            except OSError:
                pass
            return False
        # The manifest names its own body, so a body is only ever read through
        # the manifest that describes it. The fixed legacy name is still
        # accepted: a result held by the previous executor revision must not be
        # lost across this upgrade.
        name = meta.get("body_name") if isinstance(meta, dict) else None
        if not isinstance(name, str) or not name or os.path.dirname(name):
            name = _PENDING_BODY_NAME
        body_path = os.path.join(directory, name)
        try:
            with open(body_path, "rb") as handle:
                body = handle.read()
        except OSError:
            return False
        self._pending_body = name
        try:
            if not isinstance(meta, dict):
                raise ValueError("pending meta is not an object")
            body_hash = hashlib.sha256(body).hexdigest()
            if meta.get("content_sha256") != body_hash or meta.get("content_bytes") != len(body):
                raise ValueError("pending body does not match its manifest")
            dispatch = OracleMeshDispatch(
                dispatch_id=_require_text(meta.get("dispatch_id"), "dispatch_id"),
                nonce=_require_text(meta.get("nonce"), "nonce"),
                node_ref=_require_text(meta.get("node_ref"), "node_ref"),
                file_path=_require_text(meta.get("file_path"), "file_path"),
                command_id=_require_text(meta.get("command_id"), "command_id"),
                run_id=_require_text(meta.get("run_id"), "run_id"),
                kind=meta.get("kind") or "read",
                command_text=meta.get("command_text"),
                max_bytes=meta.get("max_bytes"),
                background=meta.get("background", False),
                shell_detached=meta.get("shell_detached"),
                owner_ref=meta.get("owner_ref"),
            )
            if dispatch.kind not in ("read", "command", "desktop"):
                raise ValueError("pending kind is unknown")
            if dispatch.max_bytes is not None and (
                dispatch.kind != "read"
                or isinstance(dispatch.max_bytes, bool)
                or not isinstance(dispatch.max_bytes, int)
                or dispatch.max_bytes < 1
            ):
                raise ValueError("pending read limit is unbounded")
            if dispatch.kind in ("command", "desktop") and (
                not isinstance(dispatch.command_text, str) or not dispatch.command_text.strip()
            ):
                raise ValueError("pending command has no command")
            termination = meta.get("termination")
            if termination not in (
                "exited", "cancelled", "timed_out", "no_reply", "no_exit_code",
                "not_executed", "output_too_large", "bad_reply",
                "captured", "acted", "desktop_unavailable",
            ):
                raise ValueError("pending termination is unknown")
            exit_code = meta.get("exit_code")
            if exit_code is not None and (
                isinstance(exit_code, bool) or not isinstance(exit_code, int)
            ):
                raise ValueError("pending exit code is not an integer")
            read_bound = _effective_read_bound(dispatch)
            if (dispatch.kind == "read" and read_bound is not None
                    and len(body) > read_bound):
                raise ValueError("pending read body exceeds the requested amount")
            note = meta.get("note", "")
            if not isinstance(note, str):
                raise ValueError("pending note is not text")
            outcome = OracleMeshExecutionOutcome(
                termination=termination, exit_code=exit_code, body=body,
                note=note, helper_receipt=parse_user_helper_receipt(meta.get("helper_receipt")),
            )
        except (ValueError, OracleMeshChannelRefused, ContractError):
            stem = "corrupt-" + str(os.getpid())
            # Both halves move together, so a restart cannot re-quarantine the
            # same unreadable pair over and over. A missing half is not an
            # error: only the manifest is a commit marker.
            for source, suffix in ((meta_path, ".json"), (body_path, ".body")):
                try:
                    os.replace(source, os.path.join(directory, "quarantine-" + stem + suffix))
                except OSError:
                    pass
            self._pending = None
            self._pending_body = None
            return False
        self._pending = (dispatch, outcome)
        self._rejections = 0
        self._transients = 0
        return True

    def _transient_wait_seconds(self) -> int:
        wait = _BACKOFF_FIRST_SECONDS * (2 ** min(self._transients, 4))
        return max(1, min(_BACKOFF_MAX_SECONDS, wait))

    def _submit_desktop(
        self, dispatch: OracleMeshDispatch, outcome: OracleMeshExecutionOutcome
    ) -> dict[str, Any]:
        """Submit one desktop observation or input.

        The note travels as the UTF-8 text; a screenshot travels beside it as
        the raw JPEG in one binary frame (4-byte big-endian header length +
        UTF-8 JSON header + bytes) with its own digest. The dispatch pin covers
        the JPEG when one is present, else the note — so a resend is compared
        against the same bytes the server pinned first.
        """
        note = outcome.note if isinstance(outcome.note, str) else ""
        try:
            note_raw = note.encode("utf-8")
        except (UnicodeEncodeError, ValueError):
            note_raw = b""
        if (
            any(ord(ch) < 32 and ch not in "\n\r\t" for ch in note)
            or "\x7f" in note
        ):
            self._pending = (dispatch, outcome)
            self._persist_pending()
            return self._quarantine_pending(reason="desktop_note_invalid")
        body = bytes(outcome.body) if isinstance(outcome.body, (bytes, bytearray)) else b""
        payload = {
            "dispatch_id": dispatch.dispatch_id,
            "nonce": dispatch.nonce,
            "node_ref": dispatch.node_ref,
            "termination": outcome.termination,
            "exit_code": outcome.exit_code,
            "content_utf8": note,
            "content_sha256": hashlib.sha256(body).hexdigest() if body else hashlib.sha256(note_raw).hexdigest(),
            "content_bytes": len(body) if body else len(note_raw),
        }
        if body:
            payload["content_blob_sha256"] = hashlib.sha256(body).hexdigest()
            payload["content_blob_bytes"] = len(body)
            payload["content_blob_media_type"] = "image/jpeg"
            # #4379: the screenshot is the body, not a base64 field. Removing
            # the 4/3 inflation also removes the metadata-only envelope refusal
            # for a JPEG that fits the same byte budget.
            header = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            framed: Optional[dict[str, Any]] | bytes = (
                len(header).to_bytes(4, "big") + header + body
            )
            wire_bytes = len(framed)
        else:
            framed = payload
            wire_bytes = len(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
        # The channel envelope limits the whole frame (header + bytes), never a
        # base64 expansion of it. Persist the image before any refusal.

        self._pending = (dispatch, outcome)
        persist_started = time.monotonic()
        persist_error = self._persist_pending()
        # #39: the desktop leg is the same persist-then-post shape as the text
        # leg, so it carries the same phase names. Without them the journal of a
        # slow screenshot submit stopped at ``result`` and named no product.
        self._trace_persist(dispatch, persist_started, persist_error)
        submit_started = time.monotonic()
        self._trace_command(dispatch, phases.SUBMIT, submit_started)
        try:
            status, data = self._post(RESULT_PATH, framed)
        except OracleMeshChannelRefused:
            self._trace_command(
                dispatch, "submit_retry", submit_started, reason="transport",
            )
            wait = self._transient_wait_seconds()
            self._transients += 1
            return self._with_persist_warning(
                {"ok": False, "retryable": True, "resend_pending": True,
                 "wait_seconds": wait}, persist_error)
        if status == 200 and data.get("ok") is True:
            self._trace_command(dispatch, phases.SUBMIT_OK, submit_started, status=status)
            self._pending = None
            self._rejections = 0
            self._transients = 0
            self._clear_persisted_pending()
            return data
        self._trace_command(dispatch, phases.SUBMIT_REFUSED, submit_started, status=status)
        return self._submit_refused(status, data, persist_error)

    def _submit_refused(
        self, status: Any, data: dict[str, Any], persist_error: Optional[str]
    ) -> dict[str, Any]:
        """Share one refusal policy between the text and desktop submit legs.

        A transient store/channel failure keeps the exact bytes for a resend;
        an ambiguous 409 is retried boundedly, then quarantined; ownership and
        malformed-body refusals quarantine at once. Nothing is re-executed and
        nothing is dropped silently on any leg.
        """
        error = data.get("error")
        code = error.get("code") if isinstance(error, dict) else None
        if status == 413:
            # The platform's own request-body limit: this path cannot carry the
            # result, so the caller shows exactly that reason. The bytes stay in
            # the pending file for the operator; nothing is resent.
            return self._with_persist_warning(
                {"ok": False, "retryable": False, "resend_pending": False,
                 "reason": "result_too_large_for_this_path",
                 "status": status, "code": code}, persist_error)
        if status == 503 or status == 429 or status >= 500:
            self._rejections = 0
            wait = self._transient_wait_seconds()
            self._transients += 1
            return self._with_persist_warning(
                {"ok": False, "retryable": True, "resend_pending": True,
                 "status": status, "code": code, "wait_seconds": wait}, persist_error)
        if status == 409 and code == "oracle_mesh_result_fingerprint_mismatch":
            return self._quarantine_pending(
                reason="result_fingerprint_mismatch", status=status, code=code)
        if status in (400, 403):
            return self._quarantine_pending(
                reason="result_refused", status=status, code=code)
        self._rejections += 1
        if self._rejections < MAX_RESULT_REJECTIONS:
            wait = self._transient_wait_seconds()
            self._transients += 1
            return self._with_persist_warning(
                {"ok": False, "retryable": True, "resend_pending": True,
                 "status": status, "code": code, "wait_seconds": wait}, persist_error)
        return self._quarantine_pending(
            reason="dispatch_rejected", status=status, code=code)

    def submit(
        self, dispatch: OracleMeshDispatch, outcome: OracleMeshExecutionOutcome
    ) -> dict[str, Any]:
        """Submit one outcome, and keep it until the server decides it.

        The bytes are persisted before the post and resent unchanged on a
        transient refusal — the PC file is never read a second time and a
        held command is never re-executed. ``resend_pending`` reports that
        held outcome so the caller can drive the retry without touching
        either port.
        """
        if dispatch.kind == "desktop":
            return self._submit_desktop(dispatch, outcome)
        payload = result_payload(dispatch, outcome)
        if payload is None:
            # A read's bytes are never altered: keep them, quarantined as before.
            self._pending = (dispatch, outcome)
            self._persist_pending()
            return self._quarantine_pending(reason="result_not_utf8")
        self._pending = (dispatch, outcome)
        # A persistence failure is reported, never hidden: the bytes stay in
        # memory and are still submitted, but the operator must be able to see
        # that this result is not durable across a restart.
        persist_started = time.monotonic()
        persist_error = self._persist_pending()
        # The read_ok→submit gap suspects the persist (it owns the fsyncs): one
        # phase line in the existing format names how long it took. It carries
        # no values and no paths — instrumentation only, never a behaviour.
        self._trace_persist(dispatch, persist_started, persist_error)
        submit_started = time.monotonic()
        self._trace_command(dispatch, phases.SUBMIT, submit_started)
        try:
            status, data = self._post(RESULT_PATH, payload)
        except OracleMeshChannelRefused:
            # Transport down: same bytes, backed off, never re-executed.
            self._trace_command(
                dispatch, "submit_retry", submit_started, reason="transport",
            )
            wait = self._transient_wait_seconds()
            self._transients += 1
            return self._with_persist_warning(
                {"ok": False, "retryable": True, "resend_pending": True,
                 "wait_seconds": wait}, persist_error)
        if status == 200 and data.get("ok") is True:
            self._trace_command(
                dispatch, phases.SUBMIT_OK, submit_started, status=status,
            )
            if outcome.helper_receipt is not None and outcome.termination in ("exited", "cancelled"):
                acknowledge_user_mode_result(self, dispatch, outcome.helper_receipt)
            self._pending = None
            self._rejections = 0
            self._transients = 0
            self._clear_persisted_pending()
            return data
        self._trace_command(
            dispatch, phases.SUBMIT_REFUSED, submit_started, status=status,
        )
        return self._submit_refused(status, data, persist_error)

    @staticmethod
    def _with_persist_warning(report: dict[str, Any], persist_error: Optional[str]):
        if persist_error is not None:
            report["persist_error"] = persist_error
        return report

    @property
    def resend_pending(self) -> bool:
        """True while an accepted-by-execution result still awaits delivery."""
        return self._pending is not None

    def resend_pending_result(self) -> Optional[dict[str, Any]]:
        """Deliver the already-executed result again, without re-reading."""
        if self._pending is None:
            return None
        dispatch, outcome = self._pending
        return self.submit(dispatch, outcome)

    # ---- which PC is busy, in the connector's own words -----------------
    def active_dispatch_id(self, node_ref: str) -> Optional[str]:
        """The dispatch this connector is running on that PC right now, or None."""
        with self._active_lock:
            return self._active_by_node.get(node_ref) or next(
                (job for job, node in self._active_background.items() if node == node_ref), None
            )

    def active_dispatch_ids(self) -> tuple[str, ...]:
        """Every dispatch this connector is running, on any PC.

        The line sweep protects exactly these. Nothing here is inferred from a
        transcript or a log line, so a PC cannot talk its way out of being skipped.
        """
        with self._active_lock:
            return (*self._active_by_node.values(), *self._active_background, *self._active_helper_carriers)

    def line_observations(self) -> dict[str, int]:
        """How often a held console line was found, and how often it was freed.

        Totals for this process, not for one round: a monitor watching for a PC that
        needs clearing more than once an hour reads a counter, and a counter has to
        say so in its own name.
        """
        return {
            "line_blocked_total": self._line_blocked,
            "line_cleared_total": self._line_cleared,
        }

    def _mark_active(self, dispatch: OracleMeshDispatch) -> None:
        node_ref = str(getattr(dispatch, "node_ref", "") or "")
        dispatch_id = str(getattr(dispatch, "dispatch_id", "") or "")
        if not node_ref or not dispatch_id:
            return
        with self._active_lock:
            if dispatch.background:
                self._active_background[dispatch_id] = node_ref
            else:
                self._active_by_node[node_ref] = dispatch_id

    def _clear_active(self, dispatch: OracleMeshDispatch) -> None:
        node_ref = str(getattr(dispatch, "node_ref", "") or "")
        with self._active_lock:
            self._active_background.pop(dispatch.dispatch_id, None)
            if self._active_by_node.get(node_ref) == str(
                getattr(dispatch, "dispatch_id", "") or ""
            ):
                self._active_by_node.pop(node_ref, None)

    @staticmethod
    def _background_owner(dispatch):
        if not dispatch.background or not dispatch.owner_ref:
            raise OracleMeshChannelRefused("background owner is required")
        return json.dumps([dispatch.owner_ref, dispatch.node_ref, dispatch.run_id], separators=(",", ":"))

    def _background_manager(self):
        if self._background_jobs is None:
            import os
            from padiem_ai_core.pc_background import RemoteBackgroundJobs
            directory = self._pending_dir_path()
            if directory is None:
                raise OracleMeshChannelRefused("background receipt directory is not configured")
            self._background_jobs = RemoteBackgroundJobs(
                os.path.join(directory, "background-jobs"), runner=self._run_background_dispatch
            )
        return self._background_jobs

    def _node_execution_lock(self, dispatch):
        with self._active_lock:
            return self._node_execution_locks.setdefault(dispatch.node_ref, threading.Lock())

    def _console_lock(self, node_ref):
        """The PC's console line (#9124 item 4); the serial loop has one worker and needs none."""
        return nullcontext()

    def _run_command_port(self, dispatch, **options):
        return run_dispatch_command(self, dispatch, renew_path=LEASE_RENEW_PATH, **options)

    def _run_background_dispatch(self, payload, *, cancel_probe):
        return run_background_with_console(self, OracleMeshDispatch(**payload), cancel_probe=cancel_probe)

    def _ack_background_delivery(self, dispatch, report):
        if dispatch.background and self._pending is None:
            self._background_manager().acknowledge(
                dispatch.dispatch_id, owner=self._background_owner(dispatch), delivered=report.get("ok") is True,
            )

    def _completed_background(self):
        import os
        directory = self._pending_dir_path()
        if self._background_jobs is None and not (
            directory and os.path.isdir(os.path.join(directory, "background-jobs"))
        ):
            return None
        for record, body in self._background_manager().pending_results():
            dispatch = OracleMeshDispatch(**record["dispatch"])
            outcome = OracleMeshExecutionOutcome(
                termination=record["termination"], exit_code=record["exit_code"], body=body,
                helper_receipt=parse_user_helper_receipt(record.get("helper_receipt")),
            )
            return dispatch, outcome
        return None

    def run_once(self) -> Optional[dict[str, Any]]:
        """Retry a held result if any; otherwise poll, execute and submit."""
        if self._pending is not None:
            self.last_round = ROUND_SKIPPED
            dispatch = self._pending[0]
            report = self.resend_pending_result()
            self._ack_background_delivery(dispatch, report)
            return report
        completed = self._completed_background()
        if completed is not None:
            self.last_round = ROUND_WORKED
            dispatch, outcome = completed
            report = self._with_line_observations(self.submit(dispatch, outcome))
            self._ack_background_delivery(dispatch, report)
            return report
        # #5462: a held result is still resent while this host is not the
        # active one — the bytes the PC really produced must reach the
        # server exactly once. Only a NEW claim is gated, because claiming
        # is what could execute the same work twice.
        if self._claim_gate is not None and not self._claim_gate():
            self.last_round = ROUND_SKIPPED
            return None
        dispatch = self.poll_once()
        if dispatch is None:
            self.last_round = ROUND_IDLE
            return None
        try:
            return self._run_claimed(dispatch)
        finally:
            # A claim that ended before the PC's gate took its turn gives the turn back,
            # so nothing waits behind a job that will never run (the gate has no timeout).
            unused = getattr(self, "_concurrency_unused", None)
            if unused is not None:
                unused(dispatch)

    def _run_claimed(self, dispatch: OracleMeshDispatch) -> Optional[dict[str, Any]]:
        """Everything after a claim: hand a background job over, or run it in its PC's turn."""
        # Claimed: the lane had something for this host, which is the one answer that
        # ends an idle stretch. Set before the work, not after the submission, so a
        # round that dies mid-command still says the queue was not empty.
        self.last_round = ROUND_WORKED
        # The claim is its own instant. A round used to be observable only at its ends,
        # so "the queue was slow to hand this over" and "this PC took that long to
        # answer" printed as one number and the journal could not tell them apart.
        self._trace_command(dispatch, phases.CLAIMED, time.monotonic())
        if dispatch.background:
            error = background_session_error(dispatch)
            if error:
                return self._with_line_observations(self.submit(dispatch, self._session_refused(error)))
            from dataclasses import asdict
            payload = asdict(dispatch)
            payload.pop("session_input_text", None)
            if dispatch.shell_detached is None:
                payload.pop("shell_detached", None)
            started = self._background_manager().start(
                payload, owner=self._background_owner(dispatch)
            )
            return {"ok": True, "background": True, **started}
        renewer = self.start_lease_renewal(dispatch)
        self._mark_active(dispatch)
        try:
            gate = getattr(self, "_concurrency_gate", None)
            try:
                with (gate(dispatch) if gate is not None else self._node_execution_lock(dispatch)):
                    started = time.monotonic()
                    try:
                        outcome = self.execute(dispatch)
                    except Exception as exc:
                        outcome = self._fail_this_dispatch_only(dispatch, exc, started)
            except GateLeft:
                # The owner stopped this job while it waited for its PC's turn: it never ran,
                # and the answer is the owner's own stop.
                outcome = OracleMeshExecutionOutcome(termination="cancelled", exit_code=None, body=b"")
        finally:
            # The PC owns its console again the moment the console has answered,
            # not when the result is finally accepted: a held result is bytes this
            # host already has, and the line sweep must not be told a finished PC
            # is busy.
            self._clear_active(dispatch)
        # #39: the claim stays renewed until the server has the result. Persisting
        # the bytes (fsyncs) and posting them happen after the console answer, and
        # a lease that lapsed in that gap settled the row as failed/no_reply for a
        # PC that had already replied — the PC's answer stayed only in this file.
        try:
            return self._with_line_observations(self.submit(dispatch, outcome))
        finally:
            if renewer is not None:
                renewer.set()

    def _fail_this_dispatch_only(
        self, dispatch: OracleMeshDispatch, exc: Exception, started: float,
    ) -> OracleMeshExecutionOutcome:
        """#8727: an exception out of ``execute`` ends this dispatch, not the worker.

        The lane's own failure shape is submitted, so the server settles the
        dispatch now instead of waiting out a lease. Only the class name is traced.
        """
        self._trace_command(dispatch, phases.ERROR, started, error_type=type(exc).__name__)
        from .local_agent_mesh_unexpected_failure import unexpected_failure_outcome
        return unexpected_failure_outcome(
            dispatch.kind, exc, outcome_type=OracleMeshExecutionOutcome,
            read_failed_body=PC_FILE_READ_FAILED_MARKER.encode("utf-8"))

    def _with_line_observations(self, report: Any) -> Any:
        """Put the line-blockage counts on the round's own report.

        Only when there is something to say: an idle queue and a healthy PC keep the
        report exactly as it was, so a monitor reads a number as an event and not as
        noise on every line.
        """
        if not isinstance(report, dict):
            return report
        observations = self.line_observations()
        if (observations["line_blocked_total"]
                or observations["line_cleared_total"]):
            report.update(observations)
        return report

    def start_lease_renewal(self, dispatch: OracleMeshDispatch) -> Optional[threading.Event]:
        """#5997 — hold this claim for as long as the command actually runs.

        A separate thread posts the same dispatch id and the same nonce every
        ``RENEW_INTERVAL_SECONDS``, and the server pushes ``claimed_until`` forward
        under that nonce — the very nonce the later submission carries, so the claim
        and the result can never drift apart. A renewal the server refuses means the
        claim is already gone (the lane re-delivered the work); the loop stops rather
        than reviving it. If this process dies the thread dies with it and the lease
        runs out: a read is handed out again, anything that changes the PC is settled
        as uncertain (#7562).

        #7562: each renewal is bounded by RENEW_REQUEST_TIMEOUT_SECONDS, and one that
        did not get through is retried after RENEW_RETRY_SECONDS rather than a whole
        interval later, so a slow channel cannot let a live claim lapse.
        """

        stop = threading.Event()

        def loop() -> None:
            wait = RENEW_INTERVAL_SECONDS
            while not stop.wait(wait):
                try:
                    status, _data = self._post(
                        LEASE_RENEW_PATH,
                        {"dispatch_id": dispatch.dispatch_id, "nonce": dispatch.nonce},
                    )
                except Exception:
                    wait = RENEW_RETRY_SECONDS
                    continue
                if status == 409:
                    return
                wait = RENEW_INTERVAL_SECONDS if status == 200 else RENEW_RETRY_SECONDS

        thread = threading.Thread(
            target=loop, name="oracle-mesh-lease-renew", daemon=True,
        )
        thread.start()
        return stop

    def start_drive_reporting(self, source, *, on_demand=False):
        """Use the production queue channel; no Broker or PC grant is involved.

        ``on_demand`` asks a PC for its drives only when the queue lists it as requested.
        """
        from .local_agent_mesh_drive_reporter import MeshDriveReporter

        if self._queue_origin is None:
            return None
        reporter = getattr(self, "_drive_reporter", None)
        if reporter is None:
            reporter = MeshDriveReporter(post=self._post, source=source,
                                         may_report=self._claim_gate, on_demand=on_demand)
            self._drive_reporter = reporter
        reporter.start()
        return reporter

    def drive_command_source(self):
        """A drive list read with one ordinary remote command per asked-for PC."""
        from .local_agent_mesh_concurrency import console_line_busy
        from .local_agent_mesh_drive_command import MeshDriveCommandSource, run_drive_command

        return MeshDriveCommandSource(
            run=lambda node_ref: run_drive_command(self, node_ref), busy=console_line_busy)

    def start_helper_ready_reporting(self, source, env):
        """#7987: helper readiness rides the drive round; off unless the switch is set."""
        from .local_agent_mesh_helper_ready import attach_helper_ready

        if self._queue_origin is None:
            return None
        return attach_helper_ready(source, env, post=self._post,
                                   read_port=self._read_port,
                                   sysinfo_port=getattr(self._command_port, "_sysinfo_port", None))

    # ---- watchdog ------------------------------------------------------
    def channel_stalled(self, now: float | None = None) -> bool:
        """True when no channel round has finished for CHANNEL_STALL_SECONDS."""

        moment = time.monotonic() if now is None else now
        return (moment - self._last_round_at) > CHANNEL_STALL_SECONDS

    def watchdog_tick(self) -> bool:
        """One watchdog decision. True means this process must stop and restart.

        The socket deadline bounds a single request; this bounds the loop. A round
        that answers badly already logs a refusal, so the only thing left to catch is
        a loop that stopped asking at all - and the one thing that fixes a socket this
        process cannot see inside of is a new process.
        """

        if not self.channel_stalled():
            return False
        print(
            "oracle-mesh-executor watchdog: no channel round for %s s; "
            "exiting for a supervised restart" % CHANNEL_STALL_SECONDS,
            file=sys.stderr, flush=True,
        )
        return True

    def start_channel_watchdog(self) -> threading.Thread:
        """Watch the loop, not the command: a running command has no ceiling by design."""

        def loop() -> None:
            import os

            while not self.watchdog_tick():
                time.sleep(CHANNEL_WATCHDOG_INTERVAL_SECONDS)
            os._exit(EXIT_STALLED_CHANNEL)

        thread = threading.Thread(
            target=loop, name="oracle-mesh-channel-watchdog", daemon=True,
        )
        thread.start()
        return thread


__all__ = [
    "CHANNEL_HEADER",
    "CHANNEL_SOCKET_TIMEOUT_SECONDS",
    "CHANNEL_STALL_SECONDS",
    "IDLE_POLL_BASE_SECONDS",
    "IDLE_POLL_MAX_SECONDS",
    "IDLE_HEARTBEAT_SECONDS",
    "MAX_COMMAND_BYTES",
    "MAX_READ_BYTES",
    "PC_FILE_ERROR_PREFIX",
    "PC_FILE_READ_FAILED_MARKER",
    "PC_FILE_READ_REFUSED_MARKER",
    "PC_FILE_TOO_LARGE_MARKER",
    "POLL_PATH",
    "PRODUCT_USER_AGENT",
    "RESULT_PATH",
    "OracleMeshChannelRefused",
    "OracleMeshDispatch",
    "OracleMeshExecutionOutcome",
    "OracleMeshExecutor",
    "ROUND_IDLE",
    "ROUND_SKIPPED",
    "ROUND_WORKED",
    "deployment_secret_password_provider",
    "make_oracle_mesh_executor",
]

def make_oracle_mesh_executor(
    *,
    chat_origin: str,
    channel_secret: str,
    queue_origin: Optional[str] = None,
    edge_secret: Optional[str] = None,
    meshctrl_js: str,
    login_user: str,
    password_provider: Callable[[], str],
    mesh_url: str = "wss://127.0.0.1:4443",
    work_dir: str | None = None,
    timeout_seconds: int | None = None,
    channel_timeout_seconds: int = CHANNEL_SOCKET_TIMEOUT_SECONDS,
    idle_poll_max_seconds: int = IDLE_POLL_MAX_SECONDS,
    claim_gate: Optional[Callable[[], bool]] = None,
    presence_provider: Optional[Callable[[], Any]] = None,
    pairing_provider: Optional[Callable[[], Any]] = None,
    presence_round_begin: Optional[Callable[[], None]] = None,
    read_single_roundtrip: bool = True,
    session_enabled: bool | None = None,
    connected_provider: Optional[Callable[[], Any]] = None,
    # #7065: opt-in run-as-user. False keeps the argv an existing host already sends.
    run_as_user: bool = False,
    run_as_user_only: bool = False,
    login_key_file: str | None = None,
) -> OracleMeshExecutor:
    """Build the executor with the REAL official meshctrl read port.

    This is the operational composition: ``meshctrl_js`` is the official
    ``meshctrl.js`` shipped with the MeshCentral server, ``password_provider``
    yields the operator credential at call time (on this host it is the
    mode-0600 deployment secret file), and every read runs that client. No
    stand-in port is constructible from here.
    """
    from .local_agent_mesh_process_wiring import MeshCentralProcessCommandPort
    from .local_agent_meshcentral_desktop_port import MeshCentralDesktopPort
    from .local_agent_meshcentral_private_reader import MeshCentralCliFileReadPort

    def _popen(argv, **kwargs):
        import subprocess

        return subprocess.Popen(argv, **kwargs)

    def _run(argv, **kwargs):
        # The merged private read port hands the operator credential to the
        # child on STDIN ("<password>\n"); the OS argv carries only the public
        # marker. Dropping that input here would leave the official client
        # waiting on a prompt it can never answer, so it is passed through
        # verbatim as UTF-8 text.
        import subprocess

        supplied = kwargs.get("input")
        call: dict = {
            "capture_output": True,
            "text": True,
            "encoding": "utf-8",
            "timeout": kwargs.get("timeout", 120),
        }
        if supplied is not None:
            call["input"] = supplied
        return subprocess.run(argv, **call)

    read_port = MeshCentralCliFileReadPort(
        command_runner=_run,
        meshctrl_js=meshctrl_js,
        login_user=login_user,
        password_provider=password_provider,
        url=mesh_url,
        work_dir=work_dir,
        # #5015: observe the staged download while the official client runs.
        # This is detection-then-abort, not a transport cap; the read still
        # refuses an oversize file whole.
        popen_factory=_popen,
        login_key_file=login_key_file,
    )
    # The terminal lane reuses the SAME official client, operator credential and
    # private tunnel; nothing new is opened for commands.
    command_port = MeshCentralProcessCommandPort(
        command_runner=_run,
        meshctrl_js=meshctrl_js,
        login_user=login_user,
        password_provider=password_provider,
        url=mesh_url,
        work_dir=work_dir,
        # #4139: the command lane reads the child incrementally so a runaway
        # command can never be buffered whole before it is size-checked.
        popen_factory=_popen,
        # #7065: off unless the deployment asks for it, so the argv an existing
        # host sends is unchanged.
        run_as_user=run_as_user,
        run_as_user_only=run_as_user_only,
        login_key_file=login_key_file,
    )
    # The desktop lane reuses the SAME operator credential and private tunnel
    # over the official relay protocol; only the wire changes (MSC frames),
    # never the trust basis.
    desktop_port = MeshCentralDesktopPort(
        login_user=login_user,
        password_provider=password_provider,
        url=mesh_url,
    )
    return OracleMeshExecutor(
        session_enabled=session_enabled,
        chat_origin=chat_origin,
        channel_secret=channel_secret,
        queue_origin=queue_origin,
        edge_secret=edge_secret,
        read_port=read_port,
        command_port=command_port,
        desktop_port=desktop_port,
        timeout_seconds=timeout_seconds,
        channel_timeout_seconds=channel_timeout_seconds,
        idle_poll_max_seconds=idle_poll_max_seconds,
        pending_dir=work_dir,
        claim_gate=claim_gate,
        presence_provider=presence_provider,
        pairing_provider=pairing_provider,
        connected_provider=connected_provider,
        presence_round_begin=presence_round_begin,
    )


def deployment_secret_password_provider(path: str) -> Callable[[], str]:
    """Read the mode-restricted deployment secret file at call time only."""
    import os

    if not isinstance(path, str) or not path.strip():
        raise ContractError("the deployment secret path is required")
    if not os.path.isfile(path):
        raise ContractError("the deployment secret file is missing")

    def provider() -> str:
        with open(path, "r", encoding="utf-8") as handle:
            secret = handle.read().strip()
        if not secret:
            raise OracleMeshChannelRefused("the deployment secret file is empty")
        return secret

    return provider


def _read_secret_file(path: str, name: str) -> str:
    import os

    if not isinstance(path, str) or not path.strip() or not os.path.isfile(path):
        raise ContractError(f"the {name} file is missing")
    with open(path, "r", encoding="utf-8") as handle:
        value = handle.read().strip()
    if not value:
        raise ContractError(f"the {name} file is empty")
    return value


class _PresenceBeat:
    """One device table per poll round, read by both halves of the beat.

    A quiet round used to enumerate the local server five times for two named devices:
    `is_connected` and `name_of` per device, and `pairing_candidates` once on top, each
    of which starts its own ``meshctrl.js listdevices`` on this host. One round now
    reads one table and answers both questions from it.

    The share lasts no longer than the service loop's own shortest gap, and the round
    boundary is stated out loud as well (`begin_round`): a poll that runs with no gap
    at all - a busy lane, where the loop does not sleep between rounds - must still not
    carry last round's answer about somebody's PC into this one.

    A presence object that cannot hand over one table is answered ``None``, and the
    caller falls back to the per-device questions it always had. The beat is evidence;
    a narrower probe is not worth a wrong statement about a PC.
    """

    def __init__(self, presence: Any, fresh_for_seconds: float) -> None:
        self._presence = presence
        self._fresh_for = float(fresh_for_seconds)
        self._rows: Optional[list[dict[str, Any]]] = None
        self._taken_at = 0.0

    def begin_round(self) -> None:
        self._rows = None

    def rows(self) -> Optional[list[dict[str, Any]]]:
        listing = getattr(self._presence, "listing", None)
        if not callable(listing):
            return None
        now = time.monotonic()
        if self._rows is None or now - self._taken_at >= self._fresh_for:
            self._rows = [_beat_row(row) for row in listing() or ()]
            self._taken_at = now
        return self._rows


def _beat_row(row: Any) -> dict[str, Any]:
    """One server row in the shape both halves of the beat read.

    `conn` is the field the official client prints for reachability, and the pairing
    tag is recognised here once rather than in every caller, so a name that carries no
    tag is never treated as pairing evidence twice over.
    """
    if type(row) is not dict:
        return {"device_id": "", "connected": False, "agent_name": "", "tagged": False}
    device_id = row.get("id")
    name = row.get("name")
    name = name.strip()[:256] if isinstance(name, str) else ""
    try:
        connected = int(row.get("conn", 0) or 0) == 1
    except (TypeError, ValueError):
        connected = False
    return {
        "device_id": device_id if isinstance(device_id, str) else "",
        "connected": connected,
        "agent_name": name,
        "tagged": bool(name) and _pairing_tag_of(name) is not None,
    }


def channel_refusal_line(exc: BaseException) -> str:
    """One journal line for a refused exchange: the message as it always was, plus the leg.

    #5881's cutover is why the leg is on this line at all. While the queue and the Worker
    printed the same words, an edge bot block was indistinguishable from a Worker failure,
    and the lane had to be diagnosed by comparing two databases. The message text itself is
    unchanged - operators and monitors already read it - and neither an origin nor any
    credential belongs on this line.
    """
    leg = getattr(exc, "leg", None)
    return "oracle-mesh-executor channel refusal: %s%s" % (
        exc, " leg=" + leg if leg in ("chat", "queue") else "")


def main(environ: Optional[dict[str, str]] = None) -> int:
    """Startup entrypoint: one poll/execute/submit loop on the Oracle host.

    Configuration is environment-only and bounded:
      ORACLE_MESH_CHAT_ORIGIN       https origin of the Chat worker (bare), or
                                    this host's loopback Chat origin
                                    (http://127.0.0.1:8798). Any other http origin
                                    is still refused: only a literal loopback
                                    address can be reached without TLS.
      ORACLE_MESH_QUEUE_ORIGIN      optional; the origin of the 컴2 PC queue that
                                    answers the claim lane on this host
                                    (http://127.0.0.1:8797). Unset, every leg —
                                    including the claim — goes to the Worker, which
                                    is the state before the queue and the rollback.
                                    The result submission always goes to the Worker.
      ORACLE_MESH_CHANNEL_SECRET_FILE  mode-0600 file holding the channel secret
      ORACLE_MESH_EDGE_SECRET_FILE  required only when the Chat origin is this
                                    host's loopback: the mode-0600 file holding the
                                    COM2 edge proof secret, read once at start and
                                    never printed. It signs the four
                                    x-padiem-edge-* headers the Chat host's edge
                                    middleware demands before any route runs.
      ORACLE_MESH_MESHCTRL_JS       path to the official meshctrl.js
      ORACLE_MESH_LOGIN_USER        MeshCentral operator account
      ORACLE_MESH_PASSWORD_FILE     mode-0600 file holding the operator password
      ORACLE_MESH_LOGIN_KEY_FILE    optional mode-0600 file holding the MeshCentral
                                    server login key; when set, presence signs in with
                                    it instead of the password (2FA stays on)
      ORACLE_MESH_URL               optional, default wss://127.0.0.1:4443
      ORACLE_MESH_WORK_DIR          optional scratch directory
      ORACLE_MESH_POLL_SECONDS      optional interval after a refused channel, default 5
      ORACLE_MESH_IDLE_POLL_MAX_SECONDS
                                    optional ceiling on the idle wait, default 10 with a queue origin,
                                    otherwise 60;
                                    one reproduces the pre-backoff cadence verbatim
      ORACLE_MESH_READ_TIMEOUT_SECONDS
                                    optional PC-step deadline in seconds, default
                                    30; the read and desktop lanes wait four times
                                    this, exactly as they did before 2026-10-17
      MESH_FAILOVER_DEVICE_ID       optional comma-separated devices (max 8);
                                    poll carries one beat per device
      ORACLE_MESH_HELPER_READY_REPORT
                                    optional; 1 adds the user-session helper
                                    readiness read to the drive round (#7987),
                                    and only while MESH_QUEUE_PC_PROBE is on
      MESH_QUEUE_PC_PROBE           optional; on brings back the old rounds in
                                    which this executor asks every paired PC
                                    about its helper and drives. Unset, it asks
                                    nothing on its own and fetches a drive list
                                    only for a PC the queue lists as requested
    Secrets are read from files at call time; they never appear on argv.
    """
    import os
    import sys
    import time

    env = dict(os.environ if environ is None else environ)

    def need(key: str) -> str:
        value = env.get(key, "").strip()
        if not value:
            raise ContractError(f"{key} is required")
        return value

    try:
        mesh_url = env.get("ORACLE_MESH_URL", "").strip() or "wss://127.0.0.1:4443"
        password_provider = deployment_secret_password_provider(
            need("ORACLE_MESH_PASSWORD_FILE")
        )
        # #5553: observe presence only for the device this deployment names.
        # An unnamed target omits the field instead of guessing a device.
        presence_provider = None
        pairing_provider = None
        connected_provider = None
        beat = None
        raw_devices = env.get("MESH_FAILOVER_DEVICE_ID", "").strip()
        presence_device_ids = list(dict.fromkeys(part.strip() for part in raw_devices.split(","))) if raw_devices else []
        if (len(presence_device_ids) > MAX_PRESENCE_ENTRIES
                or any(not device for device in presence_device_ids)):
            raise ContractError("MESH_FAILOVER_DEVICE_ID requires 1 to 8 non-empty device ids")
        if presence_device_ids:
            from .local_agent_mesh_failover import MeshCentralDevicePresence

            presence = MeshCentralDevicePresence(
                meshctrl_js=need("ORACLE_MESH_MESHCTRL_JS"),
                mesh_url=mesh_url,
                login_user=need("ORACLE_MESH_LOGIN_USER"),
                password_provider=password_provider,
                # 2FA stays on the operator account: when the deployment names a
                # login-key file, presence signs in with it instead of a password.
                login_key_file=(
                    env.get("ORACLE_MESH_LOGIN_KEY_FILE", "").strip() or None
                ),
            )
            beat = _PresenceBeat(presence, IDLE_POLL_BASE_SECONDS)

            def pairing_provider():
                # #5573: one enumeration, tag-carrying nodes only. An untagged
                # name is never sent, and no bound is applied to the candidates -
                # the beat budget that limits what travels, decided below.
                # #8043: `connected` is deliberately NOT a filter here. A
                # reinstalled agent has already stamped its new tag into the name
                # MeshCentral will show, but that node can still read conn=0 at
                # the first beat after its restart. Holding the tag until conn
                # flips is the "name update delay": the next beat can be an hour
                # away, far past the code's ten-minute TTL, so the claim only
                # ever arrives after expiry. Liveness is re-derived by the server
                # from its own receipt, so the tag must ride now with the truthful
                # connected value; the server decides what to do with it.
                shared = beat.rows()
                if shared is not None:
                    return [
                        {"device_id": row["device_id"],
                         "connected": bool(row.get("connected")),
                         "agent_name": row["agent_name"]}
                        for row in shared
                        if row.get("tagged")
                    ]
                listing = getattr(presence, "pairing_candidates", None)
                return listing() if callable(listing) else []

            def presence_provider():
                shared = beat.rows()
                if shared is not None:
                    # The one table answers every named device: whether it is
                    # connected and what it is called. This is the shape that used to
                    # cost two enumerations per device.
                    by_id = {row["device_id"]: row for row in shared}
                    entries = []
                    for presence_device_id in presence_device_ids:
                        row = by_id.get(presence_device_id)
                        entry = {
                            "device_id": presence_device_id,
                            "connected": bool(row and row.get("connected")),
                        }
                        if row and isinstance(row.get("agent_name"), str) and row["agent_name"]:
                            entry["agent_name"] = row["agent_name"]
                        entries.append(entry)
                    return entries
                entries = []
                for presence_device_id in presence_device_ids:
                    entry = {
                        "device_id": presence_device_id,
                        "connected": presence.is_connected(presence_device_id),
                    }
                    # #5573: the agent name rides along so the server can finish
                    # a pairing claim from the tag it stamped. Nothing is kept
                    # here, and a name this deployment cannot read changes
                    # nothing about the presence beat itself.
                    lookup = getattr(presence, "name_of", None)
                    if callable(lookup):
                        try:
                            observed_name = lookup(presence_device_id)
                        except Exception:
                            observed_name = None
                        if isinstance(observed_name, str) and observed_name.strip():
                            entry["agent_name"] = observed_name.strip()[:256]
                    entries.append(entry)
                return entries

            connected_carry = ConnectedCarry()

            def connected_provider(room):
                # #261202: every connected node of the table the round already read, named
                # at most once per interval across all workers. It asks no PC: the table is
                # the local MeshCentral server's own record of who is connected. A presence
                # that cannot hand over one table adds nothing, as before.
                shared = beat.rows()
                if shared is None:
                    return []
                return connected_carry.due(shared, skip=presence_device_ids, limit=room)

        queue_origin = env.get("ORACLE_MESH_QUEUE_ORIGIN", "").strip() or None
        default_idle_max = COM2_IDLE_POLL_MAX_SECONDS if queue_origin else IDLE_POLL_MAX_SECONDS
        raw_idle_max = env.get("ORACLE_MESH_IDLE_POLL_MAX_SECONDS")
        if raw_idle_max is None:
            idle_max = default_idle_max
        else:
            try:
                idle_max = int(raw_idle_max)
                if idle_max <= 0:
                    raise ValueError
                idle_max = min(idle_max, 300)
            except (ValueError, TypeError):
                idle_max = default_idle_max
                print(f"oracle-mesh-executor: invalid ORACLE_MESH_IDLE_POLL_MAX_SECONDS; using default {default_idle_max}",
                      file=sys.stderr)

        chat_origin = need("ORACLE_MESH_CHAT_ORIGIN")
        # Read once, at start: the edge secret is deployment material, and a
        # rotation is a supervised restart like every other file on this list.
        # Nothing about it is ever printed — the only signal is the refusal below.
        edge_file = env.get(EDGE_SECRET_FILE_ENV, "").strip()
        edge_secret = (
            _read_secret_file(edge_file, "edge proof secret")
            if _is_loopback_channel_origin(chat_origin) else None
        )

        executor_kwargs = dict(
            session_enabled=session_enabled_from_env(env),
            chat_origin=chat_origin,
            channel_secret=_read_secret_file(
                need("ORACLE_MESH_CHANNEL_SECRET_FILE"), "channel secret"
            ),
            queue_origin=queue_origin,
            edge_secret=edge_secret,
            idle_poll_max_seconds=idle_max,
            meshctrl_js=need("ORACLE_MESH_MESHCTRL_JS"),
            login_user=need("ORACLE_MESH_LOGIN_USER"),
            password_provider=password_provider,
            mesh_url=mesh_url,
            work_dir=env.get("ORACLE_MESH_WORK_DIR", "").strip() or None,
            # A deployment that names no deadline gets the pre-2026-10-17 one.
            # Sending None instead refused every PC read inside the port before
            # the official client was ever started.
            timeout_seconds=_step_timeout_seconds(env),
            presence_provider=presence_provider,
            pairing_provider=pairing_provider,
            connected_provider=connected_provider,
            presence_round_begin=beat.begin_round if beat is not None else None,
            read_single_roundtrip=_single_roundtrip_enabled(env),
            # #7065: opt-in only. The connector keeps running its commands as the
            # agent account (LocalSystem on Windows) unless the deployment says
            # otherwise, and an enabled flag is a request the PC may still ignore
            # on Windows (see the port's note).
            run_as_user=str(env.get("PADIEM_MESH_RUN_AS_USER", "")).strip().lower()
            in {"1", "true"},
            run_as_user_only=str(env.get("PADIEM_MESH_RUN_AS_USER_ONLY", "")).strip().lower()
            in {"1", "true"},
        )
        executor = make_oracle_mesh_executor(**executor_kwargs)
        idle = max(1, min(int(env.get("ORACLE_MESH_POLL_SECONDS", "5") or 5), 300))
        # The idle ceiling is readable for the operator who wants to weigh the old
        # cadence against the new one on a live host: one is exactly the behaviour every
        # executor had before this schedule existed.
    except (ContractError, ValueError) as exc:
        print(f"oracle-mesh-executor refused to start: {exc}", file=sys.stderr)
        return 2

    # A restart never re-executes: a persisted held result is resent as-is.
    try:
        if executor.load_pending():
            print("oracle-mesh-executor restored a held result; resending only",
                  file=sys.stderr)
    except OSError as exc:
        print(f"oracle-mesh-executor pending restore refused: {exc}", file=sys.stderr)

    # The loop, never the command: a channel that stopped completing rounds cannot be
    # revived from inside the round that is stuck.
    executor.start_channel_watchdog()

    if queue_origin:
        from .local_agent_mesh_helper_ready import helper_ready_enabled
        from .local_agent_pc_probe import STATS, pc_probe_enabled, start_line_reporting
        # The server asks a PC nothing on its own unless MESH_QUEUE_PC_PROBE is on:
        # no readiness round, no status file download, and a drive list only for a
        # PC somebody asked about, read with one ordinary remote command. A probe-era
        # switch left on in the environment (ORACLE_MESH_HELPER_READY_REPORT) does not
        # bring the round back by itself.
        probing = pc_probe_enabled(env)
        STATS.configure(probing)
        if probing:
            # The old rounds ride the agent console: the bridge sends one expression per
            # PC and needs the operator account's agent console right.
            from .local_agent_mesh_drive_inventory import MeshDriveInventorySource

            drive_source = MeshDriveInventorySource(
                meshctrl_js=need("ORACLE_MESH_MESHCTRL_JS"), mesh_url=mesh_url,
                login_user=need("ORACLE_MESH_LOGIN_USER"),
                password_provider=password_provider,
                login_key_file=env.get("ORACLE_MESH_LOGIN_KEY_FILE", "").strip() or None,
            )
            if helper_ready_enabled(env):
                executor.start_helper_ready_reporting(drive_source, env)
            executor.start_drive_reporting(drive_source)
        else:
            executor.start_drive_reporting(executor.drive_command_source(), on_demand=True)
        start_line_reporting()

    # #7994: the opt-in flag selects the worker pool; 0 keeps the serial loop.
    from .local_agent_mesh_concurrency import run_service_loop
    run_service_loop(executor, executor_kwargs, idle=idle, environ=env)


if __name__ == "__main__":
    raise SystemExit(main())
