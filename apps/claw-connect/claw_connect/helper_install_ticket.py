"""#9124: an opt-in, in-memory handoff to the console user's existing key claim.

Not wired to startup. Only the caller supplies the clock, task identity, pinned
transport and key store. The ticket cannot select an origin, account or path.
"""
from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from datetime import datetime

from .helper_device_registration import REFUSED, claim_device_key
from .helper_door_client import Post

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
