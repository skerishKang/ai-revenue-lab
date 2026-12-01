"""Shared wire fields for admitting and observing a PC shell attempt.

The application's job ID is the original dispatch ID. The claim nonce belongs
to that dispatch's current attempt and stays on the authenticated executor
channel. Releasing the Mesh console and observing the child's exit are separate
events within the attempt.
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Literal


HelperCapability = Literal["legacy", "supported", "unverified"]
HELPER_PROTOCOL_VERSION = 1
HELPER_WORK_FEATURES = frozenset({"start", "status", "stop", "output_resume"})
_HELPER_MODES = frozenset({"system", "user"})
_GENERATION = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")


def classify_helper_capabilities(
    authenticated_reply: object, *, user_mode: bool,
) -> HelperCapability:
    """Classify a fresh, target-bound reply for one already authorized mode.

    The caller verifies the peer, target, and freshness before passing a reply.
    Pass None when there is no verified reply. An authenticated old reply omits
    helper_capabilities. A present but malformed field is unverified.
    """
    if not isinstance(authenticated_reply, Mapping):
        return "unverified"
    if "helper_capabilities" not in authenticated_reply:
        return "legacy"
    capabilities = authenticated_reply["helper_capabilities"]
    if not isinstance(capabilities, Mapping):
        return "unverified"
    protocol = capabilities.get("protocol_version")
    generation = capabilities.get("generation")
    modes = capabilities.get("modes")
    if (
        type(protocol) is not int or protocol != HELPER_PROTOCOL_VERSION
        or not isinstance(generation, str) or _GENERATION.fullmatch(generation) is None
        or not isinstance(modes, Mapping) or modes.keys() - _HELPER_MODES
    ):
        return "unverified"
    for features in modes.values():
        if not isinstance(features, list) or any(not isinstance(name, str) for name in features):
            return "unverified"
    requested_features = modes.get("user" if user_mode else "system", [])
    return "supported" if HELPER_WORK_FEATURES.issubset(requested_features) else "legacy"


def shell_retry_receipt_matches(
    dispatch: Mapping[str, object], *, request_fingerprint: str,
    account_ref: str, workspace_ref: str, device_id: str, user_mode: bool,
) -> bool:
    """Match the stored receipt before returning its dispatch ID on retry."""
    return (
        dispatch.get("request_fingerprint") == request_fingerprint
        and dispatch.get("account_ref") == account_ref
        and dispatch.get("workspace_ref") == workspace_ref
        and dispatch.get("device_id") == device_id
        # SQLite projects the persisted flag as 0 or 1.
        and dispatch.get("user_mode") == user_mode
    )


def shell_console_release_request(*, dispatch_id: str, nonce: str) -> dict[str, str | bool]:
    """Build #9138's renewal using the original claimed dispatch and nonce."""
    return {"dispatch_id": dispatch_id, "nonce": nonce, "console_released": True}


def shell_console_release_acknowledged(status_code: int, reply: object) -> bool:
    """Recognize a console release acknowledgment on the claim channel."""
    return (
        status_code == 200 and isinstance(reply, Mapping)
        and reply.get("console_released") is True
    )


def shell_process_exited(result: object) -> bool:
    """Recognize the executor's report of the actual child's exit."""
    return (
        isinstance(result, Mapping) and result.get("termination") == "exited"
        and type(result.get("exit_code")) is int and isinstance(result.get("body"), bytes)
    )
