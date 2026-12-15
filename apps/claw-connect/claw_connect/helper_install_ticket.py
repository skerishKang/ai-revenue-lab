"""#9124: an opt-in, in-memory handoff to the console user's existing key claim.

Only Chat can supply the ticket and direct origin. The installer supplies
neither credentials for the claim nor the destination of any request.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Callable
from datetime import datetime

from . import WEB_URL
from .connection import BACKOFF_SECONDS
from .device_key_storage import DeviceKey, DeviceKeyRefused
from .enrollment_http import _validate_origin
from .helper_device_registration import CLAIM_PATH, ISSUED, PENDING, REFUSED, THROTTLED, claim_device_key
from .helper_door_client import CONNECTED, LONGEST_WAIT, DoorAnswer, HelperDoorClient, Post, _retry_after

# Match the issuer's exact wire format (pc_device_pairing_store). A tag is
# only a cross-installation mix-up check; the server decides who can claim.
_FIELDS = frozenset({"code", "install_token", "expires_at"})
_CODE = re.compile(r"[23456789ABCDEFGHJKLMNPQRSTUVWXYZ]{12}")
_TOKEN = re.compile(r"pt_[0-9a-f]{32}")
_STAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}Z")
PAIRING_TAG_CHARS = 8


def claim_install_ticket(ticket: object, *, device_id: str, now: datetime, post: Post,
                         store: Callable[..., None], enabled: bool = False) -> tuple[str, int | None]:
    """Validate one decoded ticket, then try once. Issued does not mean connected."""
    if enabled is not True:
        return "disabled", None
    if type(ticket) is not dict or ticket.keys() != _FIELDS:
        return REFUSED, None
    code, token, stamp = ticket["code"], ticket["install_token"], ticket["expires_at"]
    if (type(code) is not str or not _CODE.fullmatch(code)
            or type(token) is not str or not _TOKEN.fullmatch(token)
            or type(stamp) is not str or not _STAMP.fullmatch(stamp)):
        return REFUSED, None
    digest = hashlib.sha256(("padiem-pc-pair-tag|" + code).encode("ascii")).hexdigest()
    if device_id != "pd-" + digest[:PAIRING_TAG_CHARS]:
        return REFUSED, None
    if not isinstance(now, datetime) or now.utcoffset() is None:
        return REFUSED, None
    try:
        expiry = datetime.fromisoformat(stamp)
    except ValueError:
        return REFUSED, None
    if now >= expiry:
        return "expired", None
    return claim_device_key(code=code, install_token=token, post=post, store=store)


def _parse_activation(activation: str | bytes, device_id: str) -> tuple[str, str, datetime]:
    if isinstance(activation, bytes):
        activation = activation.decode("ascii")
    handle, _, stamp = activation.partition(".")
    if (not re.fullmatch(rf"pd-[0-9a-f]{{{PAIRING_TAG_CHARS}}}", device_id)
            or not re.fullmatch(r"[0-9a-f]{64}", handle) or not _STAMP.fullmatch(stamp)):
        raise ValueError("invalid_activation")
    return handle, stamp, datetime.fromisoformat(stamp)


def _post_handle(post: Post, request: dict) -> DoorAnswer:
    body = json.dumps(request, separators=(",", ":")).encode("ascii")
    return post(CLAIM_PATH, {"Content-Type": "application/json"}, body)


def _unique_fields(pairs: list[tuple[str, object]]) -> dict:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate_field")
    return fields


def _ticket_and_host(answer: DoorAnswer, stamp: str) -> tuple[dict, str]:
    data = json.loads(answer.body.decode("utf-8"), object_pairs_hook=_unique_fields)
    if (type(data) is not dict or set(data) != {"ok", "ticket", "door_origin"}
            or data["ok"] is not True or type(data["ticket"]) is not dict
            or data["ticket"].keys() != _FIELDS or data["ticket"]["expires_at"] != stamp):
        raise ValueError("invalid_exchange")
    origin = data["door_origin"]
    host, bare = _validate_origin(origin)
    # Reject an empty userinfo, query or fragment and whitespace stripped by URL parsing.
    if origin.lower() not in (bare, bare + "/", bare + ":443", bare + ":443/"):
        raise ValueError("invalid_origin")
    return data["ticket"], host


class _ObservationWindow:
    """One wait budget across exchange and claim, even if the wall clock stalls."""

    def __init__(self, expiry, now, wait):
        self.expiry = expiry
        self.now = now
        self.wait = wait
        self.budget = min(LONGEST_WAIT, (expiry - now()).total_seconds())
        self.deadline = time.monotonic() + self.budget
        self.attempt = 0

    def remaining(self) -> float:
        return min(self.budget, self.deadline - time.monotonic(), (self.expiry - self.now()).total_seconds())

    def pause(self, retry_after: int | None = None) -> bool:
        delay = max(BACKOFF_SECONDS[self.attempt], retry_after or 0)
        if delay >= self.remaining():
            return False
        self.attempt = min(self.attempt + 1, len(BACKOFF_SECONDS) - 1)  # tier-limit-keep: 6 reuse the last backoff step
        self.budget -= delay
        return not self.wait(delay) and self.remaining() > 0


def _exchange(post, request, stamp, window):
    while window.remaining() > 0:
        answer = _post_handle(post, request)
        if not isinstance(answer, DoorAnswer):
            break
        if answer.status == 200:
            return _ticket_and_host(answer, stamp)
        retry = _retry_after(answer.headers.get("retry-after")) if answer.status == 429 else None
        if answer.status != 409 and retry is None:
            break
        if not window.pause(retry):
            break
    return None


def _claim_and_connect(ticket, host, *, device_id, window, post, post_factory, store, load):
    issued = None

    def keep(path, *, node, seed):
        nonlocal issued
        if window.remaining() <= 0:
            raise DeviceKeyRefused("install_ticket_expired")
        store(path, node=node, seed=seed)
        issued = (node, DeviceKey(node=node, seed=seed).public_hex)

    while window.remaining() > 0:
        status, retry = claim_install_ticket(ticket, enabled=True, device_id=device_id,
                                             now=window.now(), post=post, store=keep)
        if status == ISSUED:
            break
        if status != PENDING and not (status == THROTTLED and retry):
            return status
        if not window.pause(retry):
            return status
    else:
        return "expired"
    key = load(None)
    if issued != (key.node, key.public_hex):
        return REFUSED
    if window.remaining() <= 0:
        return "expired"
    client = HelperDoorClient(key=key, post=post_factory(host), clock=lambda: window.now().timestamp())
    return client.knock().outcome


def activate_install(activation: str | bytes, *, device_id: str, now: Callable[[], datetime],
                     post_factory: Callable[[str], Post], store: Callable[..., None],
                     load: Callable[[None], DeviceKey], wait: Callable[[float], bool | None] = time.sleep) -> str:
    """Exchange the protected record, claim in this session and make one signed connect."""
    try:
        handle, stamp, expiry = _parse_activation(activation, device_id)
        window = _ObservationWindow(expiry, now, wait)
        if window.remaining() <= 0:
            return "expired"
        chat, _ = _validate_origin(WEB_URL)
        post = post_factory(chat)
        request = {"install_handle": handle, "install_tag": device_id}
        exchanged = _exchange(post, request, stamp, window)
        if exchanged is None:
            return REFUSED
        ticket, host = exchanged
    except Exception:
        return REFUSED
    try:
        outcome = _claim_and_connect(ticket, host, device_id=device_id, window=window,
                                     post=post, post_factory=post_factory, store=store, load=load)
    except Exception:
        # A storage or transport failure must neither expose a proof nor end the pipe.
        outcome = REFUSED
    if outcome != CONNECTED:
        try:
            _post_handle(post, {**request, "failed": True})
        except Exception:
            pass
    return outcome
