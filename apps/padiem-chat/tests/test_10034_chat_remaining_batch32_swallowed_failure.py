"""#10034 chat batch 32: swallowed failures keep their answer and log kind/place."""
from __future__ import annotations
import asyncio
import hashlib
import inspect
import json
import logging
import subprocess
import sys
import textwrap
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
import pytest
from app import (
    canonical_connector_owner_recovery as ccor,
    claw_automation_due_workspace_discovery as cdwd,
    claw_p01_composition as cp01,
    connector_gateway_bootstrap_http as cgb,
)
from kagent.claw_automation import (
    ClawAutomationOutputType,
    ClawAutomationRule,
    ClawAutomationTarget,
    ClawScheduleExpression,
    ClawScheduleKind,
)
from _support.swallowed_failure_evidence import (
    BODY, USER, broken, broken_sync, only_entry, request_stub, returns,
    returns_value,
)
REPO_ROOT = Path(__file__).resolve().parents[3]


def _logger_name(module):
    for name in ("_LOG", "_LOGGER", "log", "logger"):
        value = getattr(module, name, None)
        if isinstance(value, logging.Logger):
            return value.name
    return module.__name__


async def _log_at(caplog, log, event, stage, call, *, exception="RuntimeError"):
    logger = logging.getLogger(log)
    attached = False
    with caplog.at_level(logging.WARNING, logger=log):
        if not logger.propagate:
            logger.addHandler(caplog.handler)
            attached = True
        try:
            result = call()
            if inspect.isawaitable(result):
                result = await result
        finally:
            if attached:
                logger.removeHandler(caplog.handler)
    only_entry(caplog, log, event=event, stage=stage, exception=exception)
    return result


async def _logged(caplog, module, stage, call, *, exception="RuntimeError"):
    event = module.__name__.rsplit(".", 1)[-1]
    return await _log_at(
        caplog, _logger_name(module), event, stage, call, exception=exception)


async def _logged_raise(caplog, module, stage, call, error, *, exception="RuntimeError"):
    """#10034 batch 33: the failure is logged AND handed on, not flattened to ()."""
    event = module.__name__.rsplit(".", 1)[-1]
    log = _logger_name(module)
    with pytest.raises(error):
        await _log_at(caplog, log, event, stage, call, exception=exception)
    only_entry(caplog, log, event=event, stage=stage, exception=exception)


# --- canonical_connector_owner_recovery -------------------------------------
CCOR_CHALLENGE = "pairing." + "a" * 32
CCOR_DEVICE = "device.1"
CCOR_SESSION = "session.test"
CCOR_CONSENT = {
    "device_id": CCOR_DEVICE, "consent_id": "consent.1",
    "owner_subject_id": "sub_" + "b" * 32,
    "account_ref": "account.1", "workspace_ref": "workspace.1",
    "withdrawn_at": None,
}
CCOR_REF = "pairing-binding." + hashlib.sha256(
    f"{CCOR_CHALLENGE}:{CCOR_DEVICE}".encode()).hexdigest()[:32]


def _ccor_original():
    return {
        "challenge_id": CCOR_CHALLENGE, "device_id": CCOR_DEVICE,
        "consent_ref": CCOR_CONSENT["consent_id"],
        "owner_ref": CCOR_CONSENT["owner_subject_id"],
        "account_ref": CCOR_CONSENT["account_ref"],
        "workspace_ref": CCOR_CONSENT["workspace_ref"],
    }


def _ccor_directory():
    return {"available": True, "devices": [{
        "canonical_state": "revoked",
        "binding": {
            "binding_ref": CCOR_REF, "device_id": CCOR_DEVICE,
            "account_ref": CCOR_CONSENT["account_ref"],
            "workspace_ref": CCOR_CONSENT["workspace_ref"],
            "credential_generation": 1,
            "issued_at": "2026-10-13T00:00:00Z",
            "credential_expires_at": "2026-10-14T00:00:00Z",
            "credential_digest_exposed": False,
            "raw_device_credential": False,
        },
        "session": None, "heartbeat_last_seen_at": None,
    }]}


def _ccor(monkeypatch, broker):
    monkeypatch.setattr(ccor, "mode_connector_read", returns(CCOR_CONSENT))
    identity = SimpleNamespace(
        resolve_connector_enrollment_consent_for_device=lambda **kw: None)
    return ccor.CanonicalConnectorOwnerRecovery(identity=identity, broker=broker)


async def test_canonical_owner_recovery_enrollment_binding_failure_logs(monkeypatch, caplog):
    broker = SimpleNamespace(
        get_enrollment_binding=broken,
        owner_device_directory=returns({}), recovery_verdict=returns({}))
    result = await _logged(
        caplog, ccor, "enrollment_binding_read",
        lambda: _ccor(monkeypatch, broker).check(
            canonical_session_id=CCOR_SESSION,
            challenge_id=CCOR_CHALLENGE, device_id=CCOR_DEVICE))
    assert result["disposition"] == "security_hold"


async def test_canonical_owner_recovery_directory_failure_logs(monkeypatch, caplog):
    broker = SimpleNamespace(
        get_enrollment_binding=returns(_ccor_original()),
        owner_device_directory=broken, recovery_verdict=returns({}))
    result = await _logged(
        caplog, ccor, "owner_device_directory_read",
        lambda: _ccor(monkeypatch, broker).check(
            canonical_session_id=CCOR_SESSION,
            challenge_id=CCOR_CHALLENGE, device_id=CCOR_DEVICE))
    assert result["disposition"] == "security_hold"


async def test_canonical_owner_recovery_verdict_failure_logs(monkeypatch, caplog):
    broker = SimpleNamespace(
        get_enrollment_binding=returns(_ccor_original()),
        owner_device_directory=returns(_ccor_directory()),
        recovery_verdict=broken)
    result = await _logged(
        caplog, ccor, "recovery_verdict_read",
        lambda: _ccor(monkeypatch, broker).check(
            canonical_session_id=CCOR_SESSION,
            challenge_id=CCOR_CHALLENGE, device_id=CCOR_DEVICE))
    assert result["disposition"] == "security_hold"


# --- claw_automation_due_workspace_discovery --------------------------------
DW_CANONICAL_WORKSPACE = "tenant_" + "a" * 32
DW_CANONICAL_SUBJECT = "sub_" + "b" * 32
DW_NOW = datetime(2026, 9, 24, 3, 0, tzinfo=timezone.utc)


async def test_due_workspace_rules_list_failure_logs(caplog):
    authority = cdwd.CanonicalAutomationMembershipAuthority(
        rule_store=SimpleNamespace(list_rules=broken),
        control_plane_identity_authority=object())
    await _logged_raise(
        caplog, cdwd, "workspace_rules_list",
        lambda: authority.resolve_workspace_memberships(
            workspace_id=DW_CANONICAL_WORKSPACE, now=DW_NOW),
        cdwd.DueWorkspaceMembershipLookupError)


async def test_due_workspace_membership_resolve_failure_logs(caplog):
    rule = ClawAutomationRule(
        rule_id="rule_1", workspace_id=DW_CANONICAL_WORKSPACE,
        name="rule", schedule=ClawScheduleExpression(
            kind=ClawScheduleKind.CRON, expression="* * * * *", timezone="UTC"),
        target_source=ClawAutomationTarget.INBOX,
        output_type=ClawAutomationOutputType.REPORT,
        enabled=True, owner_ref="own_tenant_1",
        canonical_subject_id=DW_CANONICAL_SUBJECT)
    authority = cdwd.CanonicalAutomationMembershipAuthority(
        rule_store=SimpleNamespace(list_rules=lambda workspace: [rule]),
        control_plane_identity_authority=SimpleNamespace(
            resolve_active_tenant_membership=broken))
    await _logged_raise(
        caplog, cdwd, "workspace_membership_resolve",
        lambda: authority.resolve_workspace_memberships(
            workspace_id=DW_CANONICAL_WORKSPACE, now=DW_NOW),
        cdwd.DueWorkspaceMembershipLookupError)


async def test_due_workspace_memberships_resolve_failure_logs(caplog):
    engine = SimpleNamespace(
        _membership_authority=SimpleNamespace(
            resolve_workspace_memberships=broken))
    await _logged_raise(
        caplog, cdwd, "workspace_memberships_resolve",
        lambda: cdwd.ClawAutomationDueWorkspaceDiscovery._resolve_memberships(
            engine, DW_CANONICAL_WORKSPACE, DW_NOW),
        cdwd.DueWorkspaceMembershipLookupError)


# --- claw_p01_composition ---------------------------------------------------
def test_claw_p01_engine_config_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(cp01, "p01_engine_config_from_worker_bindings", broken_sync)
    result = asyncio.run(_logged(
        caplog, cp01, "engine_config",
        lambda: cp01._claw_engine_client(
            {}, request_factory=lambda *a, **k: None)))
    assert result == (None, cp01.P01_DIAG_COMPOSITION_UNAVAILABLE)


def test_claw_p01_engine_client_build_failure_logs(monkeypatch, caplog):
    config = SimpleNamespace(
        service_binding=object(), caller_id="caller", credential="credential")
    monkeypatch.setattr(
        cp01, "p01_engine_config_from_worker_bindings", returns_value(config))
    monkeypatch.setattr(cp01, "CloudflareEngineServiceTransport", broken_sync)
    result = asyncio.run(_logged(
        caplog, cp01, "engine_client_build",
        lambda: cp01._claw_engine_client(
            {}, request_factory=lambda *a, **k: None)))
    assert result == (None, cp01.P01_DIAG_COMPOSITION_UNAVAILABLE)


def test_claw_p01_lanes_compose_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(
        cp01, "_claw_engine_client",
        lambda env, request_factory: (object(), None))
    monkeypatch.setattr(cp01, "binding_value", lambda env, name: None)
    monkeypatch.setattr(cp01, "compose_p01_lanes", broken_sync)
    result = asyncio.run(_logged(
        caplog, cp01, "p01_lanes_compose",
        lambda: cp01.build_claw_p01_lanes_with_diagnostic(
            {}, request_factory=lambda *a, **k: None)))
    assert result == (None, None, cp01.P01_DIAG_COMPOSITION_UNAVAILABLE)


# --- connector_gateway_bootstrap_http ---------------------------------------
CG_PAYLOAD = {
    "challenge_id": "pairing." + "a" * 32,
    "device_id": "device.office.1",
    "proof_ref": "pairing-proof:" + "b" * 64,
}


def _cg_request(monkeypatch, *, gate, broker, body=None):
    request = request_stub(
        method="POST", headers={"content-type": "application/json"},
        state=SimpleNamespace(
            connector_gateway_bootstrap_enabled=True,
            connector_gateway_trusted_tls=gate,
            connector_gateway_broker_private_rpc=broker,
        ),
        body=json.dumps(CG_PAYLOAD).encode() if body is None else body,
    )
    request.url = SimpleNamespace(scheme="https")
    return request


async def test_connector_gateway_tls_verify_failure_logs(caplog):
    request = _cg_request(
        None, gate=SimpleNamespace(verify=broken),
        broker=SimpleNamespace(gateway_bootstrap_rpc=returns({})))
    response = await _logged(
        caplog, cgb, "trusted_tls_verify",
        lambda: cgb._entry(request, begin=True))
    assert response.status_code == 503


async def test_connector_gateway_body_read_failure_logs(caplog):
    request = _cg_request(
        None, gate=SimpleNamespace(verify=returns(True)),
        broker=SimpleNamespace(gateway_bootstrap_rpc=returns({})))

    async def body_fails():
        raise RuntimeError(BODY)

    request.body = body_fails
    response = await _logged(
        caplog, cgb, "request_body_read",
        lambda: cgb._entry(request, begin=True))
    assert response.status_code == 400


async def test_connector_gateway_broker_rpc_failure_logs(caplog):
    request = _cg_request(
        None, gate=SimpleNamespace(verify=returns(True)),
        broker=SimpleNamespace(gateway_bootstrap_rpc=broken))
    response = await _logged(
        caplog, cgb, "gateway_bootstrap_rpc",
        lambda: cgb._entry(request, begin=True))
    assert response.status_code == 503


# --- engine app modules (tested in an engine-package subprocess) -------------
PRELUDE = """
import asyncio, json, logging, sys
from pathlib import Path
from types import SimpleNamespace
root = Path(r"__ROOT__")
for path in ("packages/padiem-ai-core", "packages/padiem-control-plane",
             "apps/korean-ai-code-agent/src", "apps/padiem-ai-engine/clients/python"):
    sys.path.insert(0, str(root / path))
sys.path.insert(0, str(root / "apps" / "padiem-ai-engine"))
BODY = "synthetic-private-failure-marker"
records = []
class Capture(logging.Handler):
    def emit(self, record):
        records.append(record.getMessage())
def trap(name):
    log = logging.getLogger(name)
    log.setLevel(logging.WARNING)
    log.addHandler(Capture())
def check():
    assert len(records) == 1, records
    entry = json.loads(records[0])
    assert set(entry) == {"event", "stage", "exception", "at"}
    assert (entry["event"], entry["stage"], entry["exception"]) == (
        "__EVENT__", "__STAGE__", "RuntimeError"), entry
    assert BODY not in records[0]
"""


def _run_engine(logger_name, event, stage, body):
    prelude = (PRELUDE.replace("__ROOT__", str(REPO_ROOT))
               .replace("__EVENT__", event)
               .replace("__STAGE__", stage))
    script = prelude + ("\ntrap(%r)\nasync def main():\n" % logger_name
                        + textwrap.indent(textwrap.dedent(body).strip(), "    ")
                        + "\n    check()\nasyncio.run(main())\n")
    done = subprocess.run([sys.executable, "-c", script], cwd=REPO_ROOT,
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stdout + done.stderr


def test_cloudflare_request_body_cancel_failure_logs():
    _run_engine("app.cloudflare_request_body", "cloudflare_request_body",
                "reader_cancel", """
import app.cloudflare_request_body as mod
class Reader:
    async def cancel(self):
        raise RuntimeError(BODY)
await mod._cancel_reader(Reader())
""")


def test_cloudflare_request_body_release_failure_logs():
    _run_engine("app.cloudflare_request_body", "cloudflare_request_body",
                "reader_release", """
import app.cloudflare_request_body as mod
class Reader:
    def releaseLock(self):
        raise RuntimeError(BODY)
mod._release_reader(Reader())
""")


def test_cloudflare_request_body_declared_length_failure_logs():
    _run_engine("app.cloudflare_request_body", "cloudflare_request_body",
                "declared_length_read", """
import app.cloudflare_request_body as mod
class Headers:
    def get(self, key):
        raise RuntimeError(BODY)
assert mod._declared_length(SimpleNamespace(headers=Headers())) is None
""")


def test_cloudflare_transport_to_py_bytes_failure_logs():
    _run_engine("app.cloudflare_transport", "cloudflare_transport",
                "to_py_bytes_convert", """
import app.cloudflare_transport as mod
class BadBytes:
    def __bytes__(self):
        raise RuntimeError(BODY)
class Value:
    def to_py(self):
        return BadBytes()
    def to_bytes(self):
        return b"fallback"
assert mod.CloudflareReadableByteStream._to_bytes(Value()) == b"fallback"
""")


def test_cloudflare_transport_stream_cancel_failure_logs():
    _run_engine("app.cloudflare_transport", "cloudflare_transport",
                "stream_cancel", """
import app.cloudflare_transport as mod
class Reader:
    async def cancel(self):
        raise RuntimeError(BODY)
stream = mod.CloudflareReadableByteStream(SimpleNamespace())
stream._reader = Reader()
await stream.aclose()
""")


def test_cloudflare_transport_stream_release_failure_logs():
    _run_engine("app.cloudflare_transport", "cloudflare_transport",
                "stream_release_lock", """
import app.cloudflare_transport as mod
class Reader:
    def releaseLock(self):
        raise RuntimeError(BODY)
stream = mod.CloudflareReadableByteStream(SimpleNamespace())
stream._finished = True
stream._reader = Reader()
await stream.aclose()
""")


def test_stack_telemetry_request_id_header_failure_logs():
    _run_engine("app.stack_telemetry", "stack_telemetry",
                "request_id_header_read", """
import app.stack_telemetry as mod
class Headers:
    def get(self, key):
        raise RuntimeError(BODY)
request = SimpleNamespace(headers=Headers(), method="POST")
state, token = mod.start_trace(request, "svc", "/internal/x")
mod.reset_trace(token)
assert state["request_id"].startswith("req_")
""")


def test_stack_telemetry_otlp_send_failure_logs():
    _run_engine("app.stack_telemetry", "stack_telemetry",
                "otlp_send", """
import sys, types
import app.stack_telemetry as mod
async def fetch(url, init):
    raise RuntimeError(BODY)
mod_js = types.ModuleType("js")
mod_js.Object = SimpleNamespace(fromEntries=lambda value: value)
mod_js.fetch = fetch
mod_ffi = types.ModuleType("pyodide.ffi")
mod_ffi.to_js = lambda value, **kwargs: value
mod_pyodide = types.ModuleType("pyodide")
mod_pyodide.ffi = mod_ffi
sys.modules["js"] = mod_js
sys.modules["pyodide"] = mod_pyodide
sys.modules["pyodide.ffi"] = mod_ffi
env = SimpleNamespace(PADIEM_GRAFANA_OTLP_TOKEN="s" * 40)
await mod._send([{"service": "svc", "outcome": "ok"}], env)
""")


def test_stack_telemetry_finish_trace_failure_logs():
    _run_engine("app.stack_telemetry", "stack_telemetry",
                "trace_finish", """
import app.stack_telemetry as mod
state, token = mod.start_trace(
    SimpleNamespace(headers={}, method="POST"), "svc", "/internal/x")
class BadStatus:
    def __int__(self):
        raise RuntimeError(BODY)
mod.finish_trace(state, token, SimpleNamespace(status=BadStatus()), None,
                 SimpleNamespace())
""")


def test_agent_skill_continuation_idempotency_abort_failure_logs():
    _run_engine(
        "app.agent_skill_continuation_service", "agent_skill_continuation_service",
        "idempotency_abort", """
import app.agent_skill_continuation_service as mod
class Adapter:
    def abort(self, **kwargs):
        raise RuntimeError(BODY)
fake = SimpleNamespace(_idempotency=Adapter())
await mod.AgentSkillContinuationCoordinator._abort_idempotency(
    fake, app_id="a", context=SimpleNamespace(idempotency_key="k"), reason="r")
""")


def test_agent_skill_continuation_failed_lease_finish_logs():
    _run_engine(
        "app.agent_skill_continuation_service", "agent_skill_continuation_service",
        "failed_lease_finish", """
import app.agent_skill_continuation_service as mod
class Runner:
    def __init__(self, *args, **kwargs):
        pass
    async def resume(self, request):
        raise RuntimeError(BODY)
class Ledger:
    def execution_guard(self, lease):
        return object()
    def checkpoint(self, **kwargs):
        return None
    async def heartbeat(self, lease, **kwargs):
        return True
    async def finish(self, lease, **kwargs):
        raise RuntimeError(BODY)
mod.OrchestrationRunner = Runner
fake = SimpleNamespace(
    _agent_run_ledger=Ledger(),
    _runtime_factory=lambda app_id: object(),
    _idempotency=None)
try:
    await mod.AgentSkillContinuationCoordinator._resume_with_ledger(
        fake, SimpleNamespace(app_id="a"), object())
except RuntimeError:
    pass
else:
    raise AssertionError("resume failure must propagate")
""")


def test_agent_skill_continuation_cancel_payload_failure_logs():
    _run_engine(
        "app.agent_skill_continuation_service", "agent_skill_continuation_service",
        "cancel_payload", """
import app.agent_skill_continuation_service as mod
class FakeRecord:
    def __init__(self, claim_token=None):
        self.pause = SimpleNamespace(trace_id="tr_1", run_id="run_1", step_index=1)
        self.claim_token = claim_token
record = FakeRecord()
claimed = FakeRecord("claim_1")
class Store:
    def __init__(self):
        self.released = []
    async def resolve(self, **kwargs):
        return record
    async def claim_cancel(self, **kwargs):
        return claimed
    async def release_cancel(self, **kwargs):
        self.released.append(kwargs.get("claim_token"))
        return record
class Coordinator:
    _atomic_cancel = True
    _agent_run_ledger = None
    def __init__(self, store, runtime_factory):
        self._store = store
        self._runtime_factory = runtime_factory
    async def _store_call(self, method, **kwargs):
        return await getattr(self._store, method)(**kwargs)
mod.ContinuationRecord = FakeRecord
mod._parse_continuation_ref = lambda value: "cont_ref_1"
mod._parse_cancel_reason = lambda value: "user_cancelled"
def fail_runtime(app_id):
    raise RuntimeError(BODY)
store = Store()
fake = Coordinator(store, fail_runtime)
response = await mod.AgentSkillContinuationCoordinator.cancel_payload(
    fake, {"app_id": "app", "continuation_ref": "cont_ref_1"})
assert response.status_code == 500
# #10034 batch 33: the cancel claim taken before the failure is given back.
assert store.released == ["claim_1"]
""")
