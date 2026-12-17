"""#9758 phone (Android) connector enrollment server completion.

Why the phone redeems over HTTP while the PC keeps its WSS gateway
------------------------------------------------------------------
The PC enrollment socket in this repository
(``connector_gateway_websocket_session.run_device_initiated_enrollment``) is
one PC socket that also carries the Windows protected-store installation ACK
(``install_ack`` over a Broker-signed lease/counter transcript). In the
deployed product the WSS path ``/api/claw/connector/gateway/session`` bridges
into the canonical Broker DO's PC-offer socket
(``connector_gateway_broker_do_upgrade.dispatch_product_native_pc_wss`` ->
``broker_pending_pc_wss``), which authenticates the PC by its existing device
key offer. The phone has neither channel: no PC-offer socket, no Windows DPAPI
transcript, and the Android app already speaks the canonical enrollment API on
the Chat HTTPS origin — ``POST /api/claw/connector/enrollments/redeem`` with
the one-time possession proof and no session.

So the phone redeems over the SAME canonical enrollment host over HTTP:

* Every PC enroll check is enforced by the SAME
  ``CanonicalConnectorEnrollmentAsyncHost.redeem``: the one-time Broker
  challenge (single use, 300 s expiry, same owner/account/workspace/device),
  the canonical Identity consent and original-session re-checks before, right
  after and after the Broker mutation, and the compensating Broker revoke on
  any failure.
* The one difference is the protected handoff channel. The phone IS the device
  that presents the possession proof, so the credential is delivered once on
  the TLS response of that same request. The request-scoped
  ``PhoneResponseCredentialHandoff`` stages the credential only until the
  route writes it into its single ``no-store`` response; it is never logged,
  cached, persisted or copied into the secret-free receipt.

Disconnect uses the app's own signed owner session (the same canonical
Identity+Broker ports): it revokes the Broker binding (the device credential)
and withdraws the enrollment consent, so the device cannot open a work session
and can be enrolled again with a fresh consent and challenge.

Default OFF behind ``PADIEM_CONNECTOR_PHONE_ENROLLMENT_ENABLED`` (composed in
``connector_owner_runtime_mount.compose_owner_enrollment_from_worker``).
"""
from __future__ import annotations

import asyncio
from typing import Any

from padiem_control_plane.padiem_connector_enrollment import (
    CONNECTOR_ENROLLMENT_ANDROID_UI_CONSENT_VERSION,
)

from .canonical_connector_enrollment_async_host import (
    CROSS_DO_RPC_TIMEOUT_SECONDS,
    CanonicalConnectorEnrollmentAsyncHost,
)
from .canonical_connector_credential_handoff import (
    INSTALL_ACK_TRANSCRIPT_VERSION,
    DeviceCredentialInstallAck,
    installation_proof,
)
from .connector_account_shadow import mode_connector_read, mode_revoke_consent
from .control_plane_identity import IdentityBridgeError

PHONE_ENROLLMENT_HTTP_REDEEM_PRODUCTION_MOUNTED = False
_HANDOFF_REFUSED = "Protected device credential delivery is unavailable for this redeem."
_CONSENT_REFUSED = "Current enrollment consent for this device is required."
# The owner-scoped Broker directory refusal means this owner has no usable
# binding for the device: nothing to revoke before withdrawing consent.
_NO_USABLE_BINDING_CODES = frozenset({"txt_device_unbound", "txt_device_not_usable"})


class PhoneResponseCredentialHandoff:
    """Request-scoped protected handoff for the phone's own redeem response.

    Bound to the exact challenge/device of ONE redeem request. ``ready`` opens
    only for that pair; ``deliver_once`` stages the one-time Broker credential
    and the transcript ACK of this single delivery; ``verify_authenticated_ack``
    accepts only that staged ACK for that same pair. The authenticated channel
    is the HTTPS response of this request (the client proved possession of the
    one-time pairing code on it), so there is no second sender to verify and
    no second delivery attempt. ``take_credential_once`` hands the credential
    to the route and drops it from this object.
    """

    def __init__(self, *, challenge_id: str, device_id: str) -> None:
        self._challenge_id = challenge_id
        self._device_id = device_id
        self._credential: bytes | None = None
        self._ack: DeviceCredentialInstallAck | None = None

    def _open(self, challenge_id: Any, device_id: Any) -> bool:
        return (
            challenge_id == self._challenge_id
            and device_id == self._device_id
            and self._credential is None
            and self._ack is None
        )

    async def ready(self, *, challenge_id: str, device_id: str) -> bool:
        return self._open(challenge_id, device_id)

    async def deliver_once(
        self, *, challenge_id: str, device_id: str, credential: bytes,
        enrollment: dict[str, Any], now: Any,
    ) -> DeviceCredentialInstallAck:
        del now
        if not self._open(challenge_id, device_id) or type(enrollment) is not dict:
            raise IdentityBridgeError(503, "credential_handoff_unavailable", _HANDOFF_REFUSED)
        try:
            proof_hex = installation_proof(
                credential=credential, challenge_id=challenge_id, device_id=device_id,
                binding_ref=enrollment["binding_ref"],
                credential_generation=enrollment["credential_generation"],
            )
            ack = DeviceCredentialInstallAck(
                challenge_id=challenge_id, device_id=device_id,
                binding_ref=enrollment["binding_ref"],
                credential_generation=enrollment["credential_generation"],
                proof_kind="protected_store_save_readback",
                transcript_version=INSTALL_ACK_TRANSCRIPT_VERSION,
                local_store_confirmed=True,
                proof_hex=proof_hex,
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise IdentityBridgeError(
                503, "credential_handoff_unavailable", _HANDOFF_REFUSED,
            ) from exc
        self._credential = credential
        self._ack = ack
        return ack

    async def verify_authenticated_ack(
        self, *, challenge_id: str, device_id: str,
        ack: DeviceCredentialInstallAck,
    ) -> bool:
        return (
            self._ack is not None
            and self._credential is not None
            and ack is self._ack
            and challenge_id == self._challenge_id
            and device_id == self._device_id
        )

    def take_credential_once(self) -> bytes | None:
        credential, self._credential = self._credential, None
        return credential


class CanonicalPhoneEnrollmentCompletion:
    """Phone redeem and app-session disconnect over the canonical ports.

    Holds only the existing canonical Identity + Broker service-binding clients;
    it creates no second enrollment, consent or credential authority.
    """

    def __init__(self, *, identity: Any, broker: Any) -> None:
        # Same canonical host validation every enrollment entry point runs.
        CanonicalConnectorEnrollmentAsyncHost(
            identity=identity, broker=broker, credential_handoff=None,
        )
        if not callable(getattr(broker, "owner_device_binding", None)):
            raise ValueError("canonical Broker owner device binding read is required")
        self._identity = identity
        self._broker = broker

    async def redeem(
        self, *, challenge_id: str, device_id: str, proof_ref: str,
    ) -> tuple[dict[str, Any], bytes]:
        """Redeem the phone's one-time challenge; return (receipt, credential)."""
        handoff = PhoneResponseCredentialHandoff(
            challenge_id=challenge_id, device_id=device_id,
        )
        host = CanonicalConnectorEnrollmentAsyncHost(
            identity=self._identity, broker=self._broker, credential_handoff=handoff,
        )
        result = await host.redeem(
            challenge_id=challenge_id, device_id=device_id, proof_ref=proof_ref,
        )
        if (
            type(result) is not dict
            or result.get("device_id") != device_id
            or result.get("credential_installed_by_canonical_handoff") is not True
            or result.get("lifecycle") != "paired_offline"
            or result.get("raw_device_credential") is not False
            or result.get("dispatch_authorized") is not False
            or result.get("grants_read") is not False
            or result.get("grants_write") is not False
        ):
            raise IdentityBridgeError(
                503, "phone_enrollment_result_invalid",
                "Canonical phone enrollment result was not confirmed.",
            )
        credential = handoff.take_credential_once()
        if type(credential) is not bytes or not credential:
            raise IdentityBridgeError(
                503, "enrollment_credential_handoff_failed",
                "Device credential delivery failed.",
            )
        return result, credential

    async def disconnect(self, *, session_id: str, device_id: str) -> dict[str, Any]:
        """Disconnect THIS owner's device: revoke binding/credential + consent.

        Owner, account and workspace come only from the current canonical
        session through the Identity DO consent read. A device without an
        active consent under this session is refused before any Broker call,
        so another owner's device or another account's binding is unreachable.
        """
        consent = await asyncio.wait_for(
            mode_connector_read(
                self._identity, "consent", session_id=session_id, device_id=device_id,
            ),
            timeout=CROSS_DO_RPC_TIMEOUT_SECONDS,
        )
        if (
            type(consent) is not dict
            or consent.get("device_id") != device_id
            or consent.get("withdrawn_at") is not None
            or not all(
                isinstance(consent.get(key), str) and consent[key]
                for key in ("consent_id", "owner_subject_id", "account_ref", "workspace_ref")
            )
        ):
            raise IdentityBridgeError(403, "enrollment_consent_required", _CONSENT_REFUSED)
        binding_ref: str | None = None
        try:
            binding = await asyncio.wait_for(
                self._broker.owner_device_binding(
                    account_ref=consent["account_ref"],
                    workspace_ref=consent["workspace_ref"],
                    device_id=device_id,
                ),
                timeout=CROSS_DO_RPC_TIMEOUT_SECONDS,
            )
        except IdentityBridgeError as exc:
            if exc.code not in _NO_USABLE_BINDING_CODES:
                raise
        else:
            candidate = binding.get("binding_ref") if type(binding) is dict else None
            if isinstance(candidate, str) and candidate:
                binding_ref = candidate
        binding_revoked = False
        if binding_ref is not None:
            revoked = await asyncio.wait_for(
                self._broker.revoke_binding(binding_ref=binding_ref),
                timeout=CROSS_DO_RPC_TIMEOUT_SECONDS,
            )
            if (
                type(revoked) is not dict
                or revoked.get("binding_ref") != binding_ref
                or revoked.get("state") != "revoked"
            ):
                raise IdentityBridgeError(
                    503, "broker_revoke_unconfirmed",
                    "Canonical Broker revocation was not confirmed.",
                )
            binding_revoked = True
        withdrawn = await asyncio.wait_for(
            mode_revoke_consent(
                self._identity, session_id=session_id,
                consent_id=consent["consent_id"], confirmed=True,
                confirmation_version=CONNECTOR_ENROLLMENT_ANDROID_UI_CONSENT_VERSION,
            ),
            timeout=CROSS_DO_RPC_TIMEOUT_SECONDS,
        )
        if (
            type(withdrawn) is not dict
            or withdrawn.get("consent_id") != consent["consent_id"]
            or withdrawn.get("device_id") != device_id
            or not isinstance(withdrawn.get("withdrawn_at"), str)
        ):
            raise IdentityBridgeError(
                503, "consent_revoke_unconfirmed",
                "Canonical consent withdrawal was not confirmed.",
            )
        return {
            "device_id": device_id,
            "binding_revoked": binding_revoked,
            "consent_withdrawn": True,
        }
