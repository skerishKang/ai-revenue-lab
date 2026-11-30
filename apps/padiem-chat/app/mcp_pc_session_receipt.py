"""An owner-scoped receipt for one interactive input."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from dataclasses import dataclass

_RUN_PREFIX = "chat_pcq_"
_RETRY_KEY = re.compile(r"[A-Za-z0-9._:-]{1,128}")


def valid_input_retry_key(value) -> bool:
    return isinstance(value, str) and _RETRY_KEY.fullmatch(value) is not None


def has_session_input(arguments) -> bool:
    return "text" in arguments or arguments.get("key") is not None


def _bytes(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


@dataclass(frozen=True)
class SessionInputReceipt:
    suffix: str
    fingerprint: str | None

    @property
    def run_id(self) -> str:
        return _RUN_PREFIX + self.suffix

    @property
    def command_id(self) -> str:
        return "oracle_mesh_cmd_" + self.suffix


def session_input_receipt(*, identity, workspace_id, conversation_id, arguments, settings):
    scope = [
        "pc-session-input-v1", identity["user_id"], identity.get("token_id"),
        workspace_id, conversation_id, identity["device_id"], arguments["job_id"],
        arguments["retry_key"],
    ]
    suffix = hashlib.sha256(_bytes(scope)).hexdigest()[:32]  # tier-limit-keep: 2 one retry key, one 32-hex command id
    fingerprint = None
    if has_session_input(arguments):
        secret = arguments.get("secret", False)
        # The request's observation window is independent of its input.
        material = _bytes([scope, arguments.get("text"), arguments.get("key"),
                           arguments.get("enter", True), secret])
        if secret:
            signing_key = getattr(settings, "session_secret", None)
            if not isinstance(signing_key, str) or not signing_key:
                raise ValueError("Missing session signing key")
            fingerprint = hmac.new(signing_key.encode("utf-8"), material, "sha256").hexdigest()
        else:
            fingerprint = hashlib.sha256(material).hexdigest()
    return SessionInputReceipt(suffix, fingerprint)
