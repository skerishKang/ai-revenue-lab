"""#9124: a linked PC moves onto the direct path without reinstalling.

The updater (SYSTEM) writes a one-use ticket next to ``helper.secret`` for this PC only. The
helper reads it only when the direct-path settings file is there as well, opens it once with
its own device id, keeps the link's key and then starts the usual direct loop.

* Nothing here logs the ticket, the handle or the key. An outcome word is all a caller gets.
* Every refusal (malformed, expired, refused, throttled, unreachable) returns an outcome and
  starts nothing: the helper stays on exactly the path it had.
"""
from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from . import WEB_URL
from .enrollment_http import _validate_origin
from .helper_device_registration import (
    ISSUED, REFUSED, claim_migrated_device_key,
)
from .helper_install_ticket import _parse_activation


def activate_direct_migration(activation: bytes | str, *, device_id: str,
                               now: datetime | Callable[[], datetime],
                               post_factory: Callable[[str], object], store: Callable[..., None]) -> str:
    """Open the ticket once with this PC's device id; return an outcome word, never a value."""
    try:
        handle, _stamp, expiry = _parse_activation(activation, device_id)
        moment = now() if callable(now) else now
        if not isinstance(moment, datetime) or moment.utcoffset() is None or moment >= expiry:
            return "expired"
        chat, _ = _validate_origin(WEB_URL)
        status, _retry = claim_migrated_device_key(
            handle=handle, install_tag=device_id, post=post_factory(chat), store=store)
    except Exception:
        return REFUSED
    return ISSUED if status == ISSUED else status
