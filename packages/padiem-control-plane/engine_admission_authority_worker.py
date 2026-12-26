"""Private Service Binding gateway for canonical Engine E7 admission authority."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

from internal_rpc_ingress import (
    SERVICE_ID_POLICY_ENV, handle_internal_rpc, resolve_ingress_secret,
    rpc_method_from_path, service_id_policy_from_env,
)
from service_id_replay import DurableObjectServiceIdReplayGuard, SqliteServiceIdReplayStore
from workers import DurableObject, Response, WorkerEntrypoint

from padiem_control_plane.contracts import ControlPlaneContractError
from padiem_control_plane.engine_admission_authority import (
    CloudflareEngineAdmissionAuthorityStore,
    canonical_subject_from_wire,
    reservation_scope_from_wire,
    snapshot_from_wire,
)
from padiem_control_plane.engine_entitlement_producer import (
    ensure_authenticated_user_engine_entitlement,
)
from padiem_control_plane.voice_stt_entitlement_policy import (
    VoiceSttAllPlansLiveTokenPolicy,
    VoiceSttAllPlansMode1Policy,
)

_AUTHORITY_REF = "control-plane.engine-admission.production.v1"
_ALLOWED_PRODUCTS: frozenset[str] = frozenset(
    {"b62", "b54-padiem-claw"}
)
_FETCH_KEYS = frozenset({"product_id", "subject"})
_RESERVE_KEYS = frozenset({"reservation"})
_RECORD_KEYS = frozenset({"usage_event"})
_INSTALL_KEYS = frozenset({"snapshot"})
# One round trip carrying the entitlement decision and the usage reservation
# behind it. The snapshot stage runs the same policy lookup as
# fetch_entitlement_snapshot; the reservation runs the same evaluation as the
# reserve RPC. A refusal from either stage never becomes an admitted
# reservation.
_ADMIT_KEYS = frozenset({"product_id", "subject", "reservation"})

# #5573 A2: default-off HTTPS ingress for the COM2 Engine host. Only the Engine
# calls are reachable, the proof is the same v1 contract and the same verifier
# the identity ingress uses (clock window and constant-time compare included),
# and nothing is registered at all without the secret binding.
# ``install_entitlement_snapshot`` is deliberately absent: installing
# entitlement is a CP-owned producer step the Engine gateway has never been
# able to call, and it stays binding-only.
ENGINE_ADMISSION_RPC_INGRESS_SECRET_BINDING = (
    "PADIEM_ENGINE_ADMISSION_RPC_INGRESS_SECRET"
)
ENGINE_ADMISSION_RPC_INGRESS_METHODS: frozenset[str] = frozenset(
    {
        "fetch_entitlement_snapshot",
        "reserve_usage",
        "record_usage",
        "admit_usage",
    }
)


def _closed(
    payload: Any,
    keys: frozenset[str],
    label: str,
) -> dict[str, Any]:
    if not isinstance(payload, dict) or frozenset(payload) != keys:
        raise ControlPlaneContractError(
            "invalid_engine_admission_authority_rpc",
            f"{label} must contain exactly the reviewed fields",
        )
    return dict(payload)


# #7286: padiem-ai-engine keepwarm pings this authority with a documented
# synthetic subject on a ~45s cadence; its design-expected entitlement denial
# is health telemetry, not a request failure. Keep it off the failure line.
_SYNTHETIC_KEEPWARM_SUBJECT_ID = "padiem-engine-keepwarm-synthetic"


def _is_synthetic_keepwarm_subject(subject: Any) -> bool:
    subject_id = getattr(subject, "subject_id", None)
    if subject_id is None and isinstance(subject, dict):
        try:
            subject_id = canonical_subject_from_wire(subject).subject_id
        except ControlPlaneContractError:
            return False
    return subject_id == _SYNTHETIC_KEEPWARM_SUBJECT_ID


def _safe_error(
    exc: ControlPlaneContractError,
    method: str | None = None,
    subject: Any = None,
) -> dict[str, Any]:
    # #6679: the ingress wraps this as a 200 ok:false body, so tail logs never
    # saw WHY a turn was refused. One closed line — method name and the
    # contract error code only; no message body, key or token ever lands here.
    # #7286: an expected keepwarm denial gets a separate info event instead.
    if _is_synthetic_keepwarm_subject(subject):
        print("keepwarm_probe", method or "unknown_method", exc.code)
    else:
        print("pc_admission_rpc_error", method or "unknown_method", exc.code)
    return {
        "ok": False,
        "error": {
            "code": exc.code,
            "message": "Control Plane Engine admission request was rejected",
        },
    }


class CanonicalEngineAdmissionDurableObject(DurableObject):
    """Canonical entitlement + usage authority. No public HTTP route exists."""

    def __init__(self, ctx, env):
        super().__init__(ctx, env)
        raw_products = getattr(
            env,
            "CONTROL_PLANE_ALLOWED_PRODUCTS",
            None,
        )
        parsed = frozenset(
            part.strip()
            for part in str(raw_products or "").split(",")
            if part.strip()
        )
        if parsed != _ALLOWED_PRODUCTS:
            raise RuntimeError(
                "Engine admission authority product boundary does not "
                "match the reviewed product set"
            )
        self._store = CloudflareEngineAdmissionAuthorityStore(
            ctx.storage,
            allowed_product_ids=_ALLOWED_PRODUCTS,
        )
        identity = getattr(
            env,
            "CONTROL_PLANE_IDENTITY",
            None,
        )
        if (
            identity is None
            or not callable(
                getattr(
                    identity,
                    "resolve_product_user_for_subject",
                    None,
                )
            )
            or not callable(
                getattr(
                    identity,
                    "resolve_current_auth_session",
                    None,
                )
            )
        ):
            raise RuntimeError(
                "required CONTROL_PLANE_IDENTITY private service "
                "binding is missing"
            )
        self._identity = identity
        self._service_ids = SqliteServiceIdReplayStore(ctx.storage)
        # Owner-approved Mode 1 is available to Free and all paid plans,
        # independently of usage count. Exact deployment flag is the rollback
        # switch; it does not authorize Mode 2 live tokens.
        #
        # Owner 2026-10-20 (#4643 / #4816): the real-time transcription of
        # Global Classroom is ported into Chat and Claw. That path needs the
        # live transcription token the private STT Worker mints, so the
        # runtime admits the already reviewed ``voice.stt.live_token``
        # capability for the same canonical Chat/Claw user sessions. It is a
        # separate flag and a separate policy, so the Mode 1 baseline and its
        # own reviewed contract stay exactly as they are.
        self._mode1_voice_policy = (
            VoiceSttAllPlansMode1Policy(
                revision="mode1-all-plans-20261015-v1",
                # Owner's 2026-10-15 decision is in Asia/Seoul.
                # UTC 2026-10-15 midnight would defer first activation
                # until 09:00 KST, so admit from the previous UTC date.
                effective_at=datetime(2026, 10, 14, tzinfo=UTC),
                expires_at=datetime(2099, 1, 1, tzinfo=UTC),
            )
            if getattr(env, "PADIEM_VOICE_MODE1_ALL_PLANS_ENABLED", None) == "true"
            else None
        )
        self._live_token_voice_policy = (
            VoiceSttAllPlansLiveTokenPolicy(
                revision="live-token-all-plans-20261020-v1",
                effective_at=datetime(2026, 10, 19, tzinfo=UTC),
                expires_at=datetime(2099, 1, 1, tzinfo=UTC),
            )
            if getattr(env, "PADIEM_VOICE_LIVE_TOKEN_ALL_PLANS_ENABLED", None) == "true"
            else None
        )
        # The live-token baseline is a superset of the Mode 1 baseline, so it
        # replaces it when it is installed. When it is not installed the Mode 1
        # baseline is used unchanged.
        self._voice_policy = self._live_token_voice_policy or self._mode1_voice_policy

    async def _ensure_current_entitlement(
        self,
        *,
        product_id: str,
        subject: Any,
        now: datetime,
    ):
        subject_ref = canonical_subject_from_wire(
            subject
        )
        return (
            await ensure_authenticated_user_engine_entitlement(
                self._store,
                self._identity,
                product_id=product_id,
                subject=subject_ref,
                now=now,
                voice_policy=self._voice_policy,
            )
        )

    async def fetch_entitlement_snapshot(
        self,
        payload: dict,
    ) -> dict:
        subject: Any = None
        try:
            wire = _closed(
                payload,
                _FETCH_KEYS,
                "entitlement fetch RPC",
            )
            subject = wire["subject"]
            now = datetime.now(UTC)
            snapshot = await self._ensure_current_entitlement(
                product_id=wire["product_id"],
                subject=wire["subject"],
                now=now,
            )
            return {
                "ok": True,
                "snapshot": snapshot.to_policy_dict(),
            }
        except ControlPlaneContractError as exc:
            return _safe_error(
                exc,
                method="fetch_entitlement_snapshot",
                subject=subject,
            )

    async def admit_usage(
        self,
        payload: dict,
    ) -> dict:
        # One round trip for a trusted admission: the entitlement policy first
        # (exactly the fetch RPC semantics), then the reservation (exactly the
        # reserve RPC semantics, including its own current-snapshot
        # revalidation and grant decision). Either stage refusing returns the
        # same error envelope the individual RPC would; a refusal never
        # produces an admitted reservation.
        subject: Any = None
        try:
            wire = _closed(
                payload,
                _ADMIT_KEYS,
                "usage admission RPC",
            )
            subject = wire["subject"]
            now = datetime.now(UTC)
            snapshot = await self._ensure_current_entitlement(
                product_id=wire["product_id"],
                subject=wire["subject"],
                now=now,
            )
            reservation = self._store.reserve_usage(
                wire["reservation"],
                now=now,
            )
            return {
                "ok": True,
                "snapshot": snapshot.to_policy_dict(),
                "reservation": reservation,
            }
        except ControlPlaneContractError as exc:
            return _safe_error(exc, method="admit_usage", subject=subject)

    async def reserve_usage(
        self,
        payload: dict,
    ) -> dict:
        subject: Any = None
        try:
            wire = _closed(
                payload,
                _RESERVE_KEYS,
                "usage reservation RPC",
            )
            now = datetime.now(UTC)
            product_id, subject = reservation_scope_from_wire(
                wire["reservation"]
            )
            await ensure_authenticated_user_engine_entitlement(
                self._store,
                self._identity,
                product_id=product_id,
                subject=subject,
                now=now,
                voice_policy=self._voice_policy,
            )
            reservation = self._store.reserve_usage(
                wire["reservation"],
                now=now,
            )
            return {
                "ok": True,
                "reservation": reservation,
            }
        except ControlPlaneContractError as exc:
            return _safe_error(exc, method="reserve_usage", subject=subject)

    async def record_usage(
        self,
        payload: dict,
    ) -> dict:
        try:
            wire = _closed(
                payload,
                _RECORD_KEYS,
                "usage record RPC",
            )
            receipt = self._store.record_usage(
                wire["usage_event"],
                now=datetime.now(UTC),
            )
            return {
                "ok": True,
                "receipt": receipt,
            }
        except ControlPlaneContractError as exc:
            return _safe_error(exc, method="record_usage")

    async def install_entitlement_snapshot(
        self,
        payload: dict,
    ) -> dict:
        """Internal CP producer seam; not forwarded by the Engine gateway."""

        try:
            wire = _closed(
                payload,
                _INSTALL_KEYS,
                "entitlement install RPC",
            )
            snapshot = snapshot_from_wire(
                wire["snapshot"]
            )
            stored = self._store.install_entitlement_snapshot(
                snapshot,
                now=datetime.now(UTC),
            )
            return {
                "ok": True,
                "snapshot": stored.to_policy_dict(),
            }
        except ControlPlaneContractError as exc:
            return _safe_error(exc, method="install_entitlement_snapshot")

    async def claim_service_id(self, payload: dict) -> dict:
        """Consume one signed request id; the ingress refuses a second use."""

        try:
            wire = _closed(payload, frozenset({"service_id", "expires_at"}), "service id claim")
            service_id = wire["service_id"]
            expires_at = wire["expires_at"]
            if not isinstance(service_id, str) or isinstance(expires_at, bool) or not isinstance(expires_at, int):
                raise ControlPlaneContractError(
                    "invalid_engine_admission_authority_rpc",
                    "service id claim must carry an id and an expiry",
                )
            claimed = await self._service_ids.claim(service_id, expires_at=expires_at)
            return {"ok": True, "claimed": claimed}
        except ControlPlaneContractError as exc:
            return _safe_error(exc, method="claim_service_id")

    async def claim_and_run(self, payload: dict) -> dict:
        """``claim_service_id``, then the very call that id signs, in one trip.

        The id is consumed first and by itself, exactly as before: a second use
        answers ``claimed: false`` and runs nothing. The call that follows is the
        same method the gateway would have sent next.
        """

        try:
            wire = _closed(
                payload,
                frozenset({"service_id", "expires_at", "method", "payload"}),
                "signed call",
            )
            if wire["method"] not in ENGINE_ADMISSION_RPC_INGRESS_METHODS:
                raise ControlPlaneContractError(
                    "invalid_engine_admission_authority_rpc",
                    "signed call names no Engine method",
                )
        except ControlPlaneContractError as exc:
            return _safe_error(exc, method="claim_and_run")
        claim = await self.claim_service_id(
            {"service_id": wire["service_id"], "expires_at": wire["expires_at"]}
        )
        if claim.get("claimed") is not True:
            return claim
        try:
            result = await getattr(self, wire["method"])(wire["payload"])
        except Exception as exc:  # the id is spent: the gateway answers rpc_failed
            print("pc_admission_rpc_error", wire["method"], type(exc).__name__)
            result = None
        return {"ok": True, "claimed": True, "result": result}

    async def fetch(self, request):
        del request
        return Response(
            "Not Found",
            status=404,
            headers={"cache-control": "no-store"},
        )


class _SignedCall:
    """One ingress request, its replay guard and its dispatcher in one object.

    The shared verifier asks the guard to consume the request id and then the
    dispatcher to run the method: two trips to the same Durable Object. Here the
    guard sends the method along with the id, and the dispatcher hands over what
    already came back. Every check, its order and its answer stay the verifier's.
    """

    def __init__(self, request: Any, gateway: "Default") -> None:
        self.url, self.method, self.headers = request.url, request.method, request.headers
        self._request, self._gateway = request, gateway
        self._body: Any = None
        self._answer: dict[str, Any] | None = None

    async def text(self) -> str:
        self._body = await self._request.text()
        return self._body

    def _call(self) -> dict[str, Any] | None:
        """The method and payload this request signs, or None: the verifier refuses it after the claim."""
        try:
            payload = json.loads(self._body)
        except (TypeError, ValueError):
            return None
        if not isinstance(payload, dict):
            return None
        return {"method": rpc_method_from_path(urlsplit(str(self.url)).path), "payload": payload}

    async def claim(self, service_id: str, *, expires_at: int) -> bool:
        stub = self._gateway._stub()
        call = self._call()
        if call is not None:
            try:
                answer = await stub.claim_and_run(
                    {"service_id": service_id, "expires_at": int(expires_at), **call}
                )
            except Exception as exc:
                # A Durable Object still on the code before this method, or one that
                # broke. Claiming the id on its own cannot run anything twice: if the
                # call above got that far, the id is spent and this is a replay.
                print("pc_admission_rpc_error claim_and_run", type(exc).__name__)
            else:
                if not isinstance(answer, dict):
                    convert = getattr(answer, "to_py", None)
                    answer = convert() if callable(convert) else {}
                if answer.get("ok") is not True or type(answer.get("claimed")) is not bool:
                    raise RuntimeError("replay guard failed")
                self._answer = answer
                return answer["claimed"]
        return await DurableObjectServiceIdReplayGuard(stub).claim(service_id, expires_at=expires_at)

    def __getattr__(self, name: str) -> Any:
        if name not in ENGINE_ADMISSION_RPC_INGRESS_METHODS:
            raise AttributeError(name)
        if self._answer is None:
            return getattr(self._gateway, name)

        async def answered(_payload: dict) -> Any:
            result = self._answer.get("result")
            if result is None:
                raise RuntimeError("the call did not complete")
            return result

        return answered


class Default(WorkerEntrypoint):
    """Engine-facing private gateway: read/reserve/record only."""

    def _stub(self):
        namespace = self.env.CONTROL_PLANE_ENGINE_ADMISSION
        object_id = namespace.idFromName(_AUTHORITY_REF)
        return namespace.get(object_id)

    async def fetch_entitlement_snapshot(
        self,
        payload: dict,
    ) -> dict:
        return await self._stub().fetch_entitlement_snapshot(
            payload
        )

    async def admit_usage(
        self,
        payload: dict,
    ) -> dict:
        return await self._stub().admit_usage(
            payload
        )

    async def reserve_usage(
        self,
        payload: dict,
    ) -> dict:
        return await self._stub().reserve_usage(
            payload
        )

    async def record_usage(
        self,
        payload: dict,
    ) -> dict:
        return await self._stub().record_usage(
            payload
        )

    async def fetch(self, request):
        secret = await resolve_ingress_secret(
            getattr(
                self.env,
                ENGINE_ADMISSION_RPC_INGRESS_SECRET_BINDING,
                None,
            )
        )
        if secret is not None:
            signed = _SignedCall(request, self)
            handled = await handle_internal_rpc(
                signed,
                secret=secret,
                allowed_methods=ENGINE_ADMISSION_RPC_INGRESS_METHODS,
                dispatcher=signed,
                service_id_policy=service_id_policy_from_env(
                    getattr(self.env, SERVICE_ID_POLICY_ENV, None)
                ),
                replay_guard=signed,
            )
            if handled is not None:
                status, payload, headers = handled
                return Response(
                    json.dumps(
                        payload,
                        separators=(",", ":"),
                        ensure_ascii=False,
                    ),
                    status=status,
                    headers=headers,
                )
        del request
        return Response(
            "Not Found",
            status=404,
            headers={"cache-control": "no-store"},
        )


CANONICAL_ENGINE_ADMISSION_AUTHORITY_WORKER_SOURCE = True
INTERNAL_RPC_HTTPS_INGRESS = True
INTERNAL_RPC_HTTPS_INGRESS_DEFAULT_OFF = True
INTERNAL_RPC_HTTPS_INGRESS_PROOF = "v1"
ENGINE_GATEWAY_CAN_INSTALL_ENTITLEMENTS_OVER_HTTPS = False
PRIVATE_SERVICE_BINDING_RPC = True
PUBLIC_ROUTE_CONFIGURED = False
ENGINE_GATEWAY_CAN_INSTALL_ENTITLEMENTS = False
CONTROL_PLANE_IDENTITY_REQUIRED_FOR_ENTITLEMENT = True
PRODUCT_BILLING_LEDGER = False
PROVIDER_AUTHORITY_CHANGED = False
