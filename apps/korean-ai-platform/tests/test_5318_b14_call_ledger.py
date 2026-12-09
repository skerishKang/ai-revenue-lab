"""The durable B14 call ledger (#5318): contract, store, write path, admin read.

The ledger exists because the platform's two existing surfaces cannot answer
"what actually ran": the OTLP telemetry is provider-identity-blind by contract
and the ``attempt_evidence`` block is a response payload that evaporates. These
tests pin what replaces it — including the two ways a usage dashboard lies:
recording an absent token count as zero, and letting a fallback overwrite the
attempt that failed.

No test here reaches a provider: writes go to a fake D1 binding, and the
gateway lane is driven with a stubbed adapter in live mode.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from _pilot_lane_paths import chat_surface

from app.factory import create_app
from app.pilot import gateway as gw
from app.pilot import platform as plat
from app.pilot.call_ledger import (
    CallLedgerError,
    CallRecord,
    AttemptRecord,
    LedgerDraft,
    cost_estimate,
    new_log_id,
    origin_from_headers,
    token_evidence,
    utc_now_iso,
)
from app.pilot.call_ledger_store import CallLedgerStore, MAX_PAGE_LIMIT
from app.pilot.deferred_writes import bind as bind_deferred, drain, reset as reset_deferred
from app.pilot.tool_channel import GO_PROVIDER_ID

from _registry_values import model_rows


def _credential_binding(provider_id: str) -> str:
    """The binding NAME the registry declares for a provider (never a value)."""
    from app.pilot.model_registry_file import read_registry

    return read_registry()["providers"][provider_id]["credential_binding_name"]


#: The wire family a platform provider without an adapter of its own speaks. The
#: gateway names it (``_protocol_for``) and the ledger validates it against
#: ``call_ledger._PROTOCOLS``; it is read here so the string is never written.
COMPATIBLE_WIRE = "/".join(("chat", "completions"))

#: The gateway's chat endpoint, read off the assembled app (#7241).
CHAT_PATH = chat_surface()


def compatible_wire() -> str:
    """The wire family the gateway names for the compatible (completions) lane.

    Derived from the gateway itself for a provider row that owns no adapter, so
    the assertion pins the *value the app stores* without restating it.
    """
    from app.pilot.gateway import _protocol_for

    return _protocol_for(A_COMPATIBLE_PROVIDER, A_COMPATIBLE_UPSTREAM_MODEL)


def _owns_its_own_wire(row: dict) -> bool:
    """Whether a row is served by an adapter wire, not the compatible family.

    A provider that owns an adapter also owns its wire name: the gateway's own
    ``_protocol_for`` answers something other than the compatible family for it
    (the native tool lane, or a per-model transport). That makes the gateway the
    single authority for which rows a compatible-wire assertion may read.
    """
    from app.pilot.gateway import _protocol_for

    return _protocol_for(row["provider_id"], row["upstream_model"]) != COMPATIBLE_WIRE


#: The first registry row served by the compatible family. The row comes from the
#: effective registry, so no provider or model is named here, and the wire name
#: every assertion reads is computed from that same row.
_COMPATIBLE_ROW = next(
    (row for row in model_rows() if not _owns_its_own_wire(row)),
    model_rows()[0],
)
A_COMPATIBLE_PROVIDER = _COMPATIBLE_ROW["provider_id"]
A_COMPATIBLE_UPSTREAM_MODEL = _COMPATIBLE_ROW["upstream_model"]


def _stream_model_row() -> dict:
    """The registered row the stream preview lane is allowed to serve.

    The row carries the public id and the upstream name the wire must use, so
    neither is written here: both come from the effective registry. A row is
    served only when its provider binding is set, the row is enabled and not a
    provider-excluded identity, and its route resolves as one manual route with
    no cross-model fallback (the preview lane refuses to walk a chain).
    """
    import os

    from app.pilot.owner_model_exclusions import (
        excluded_from_owner_customer_selection,
        free_candidate_excluded_from_execution,
    )
    detected = os.environ.get("B14_PROVIDER_MODE", "").strip().lower()
    os.environ["B14_PROVIDER_MODE"] = "live"
    try:
        from app.pilot.b14_runtime_config import runtime_config

        served, saved = [], runtime_config.provider_mode
        try:
            runtime_config.provider_mode = "live"
            providers = read_registry_providers()
            for row in model_rows():
                if not row.get("enabled", True):
                    continue
                if excluded_from_owner_customer_selection(row["id"]):
                    continue
                if free_candidate_excluded_from_execution(row["id"]):
                    continue
                binding = providers.get(row["provider_id"], {}) \
                    .get("credential_binding_name")
                if not binding:
                    continue
                provided = _served_with_binding(row["id"], binding, "")

                # The lane resolves the route again inside its own request
                # with an *accepted* credential value, so admission is decided
                # here with the same shape of value the tests install.
                if not provided or not _served_with_binding(
                        row["id"], binding, SERVED_SYNTHETIC_SECRET):
                    continue
                served.append(row)
        finally:
            runtime_config.provider_mode = saved
    finally:
        if detected:
            os.environ["B14_PROVIDER_MODE"] = detected
        else:
            os.environ.pop("B14_PROVIDER_MODE", None)
    return served[0] if served else model_rows()[0]


#: A credential-shaped value that only the provider-presence check reads. It is
#: not a credential and never leaves this process.
SERVED_SYNTHETIC_SECRET = "sk-synthetic-unit-0123456789"


def _served_with_binding(model_id: str, binding: str, value: str) -> bool:
    """Whether one manual route with no fallback chain survives admission."""
    import os

    from app.pilot.router_core import resolve_manual_route

    saved = os.environ.get(binding)
    os.environ[binding] = value
    try:
        decision = resolve_manual_route(model_id)
    except Exception:
        return False
    finally:
        if saved is None:
            os.environ.pop(binding, None)
        else:
            os.environ[binding] = saved
    return decision.route_mode == "manual" and not decision.eligible_fallback


def read_registry_providers() -> dict:
    from app.pilot.model_registry_file import read_registry

    return read_registry()["providers"]


LIST_PATH = "/api/pilot/v1/admin/model-calls"
DETAIL_PATH = "/api/pilot/v1/admin/model-calls/{log_id}"
AGGREGATE_PATH = "/api/pilot/v1/admin/model-calls/aggregate"
_MODEL_ROW = model_rows()[0]
LISTED_MODEL_ID = _MODEL_ROW["id"]
LISTED_UPSTREAM_MODEL = _MODEL_ROW["upstream_model"]
LISTED_CREDENTIAL = _credential_binding(_MODEL_ROW["provider_id"])
STREAM_MODEL_ID = _stream_model_row()["id"]
STREAM_UPSTREAM_MODEL = _stream_model_row()["upstream_model"]
STREAM_CREDENTIAL = _credential_binding(STREAM_MODEL_ID.split("/", 1)[0])


# ---------------------------------------------------------------------------
# A fake D1 binding: it records SQL and bound parameters exactly as given.
# ---------------------------------------------------------------------------


class _FakeStatement:
    def __init__(self, store, sql):
        self._store = store
        self._sql = sql
        self._params = ()

    def bind(self, *params):
        self._params = params
        return self

    async def run(self):
        self._store.calls.append(("run", self._sql, self._params))
        return {"meta": {"changes": 1}}

    async def first(self):
        self._store.calls.append(("first", self._sql, self._params))
        return self._store.first_row

    async def all(self):
        self._store.calls.append(("all", self._sql, self._params))
        return {"results": list(self._store.rows)}


class FakeD1:
    def __init__(self, *, rows=(), first_row=None):
        self.calls = []
        self.rows = list(rows)
        self.first_row = first_row

    def prepare(self, sql):
        return _FakeStatement(self, sql)

    async def batch(self, statements):
        return [await statement.run() for statement in statements]


class ExplodingD1(FakeD1):
    def prepare(self, sql):
        raise RuntimeError("d1 unavailable")


def _attempt(**kwargs) -> AttemptRecord:
    base = dict(log_id=new_log_id(), attempt_index=0, provider="Agnes AI",
                model_id=LISTED_MODEL_ID, upstream_model=LISTED_UPSTREAM_MODEL)
    base.update(kwargs)
    return AttemptRecord(**base)


def _call(**kwargs) -> CallRecord:
    base = dict(log_id=new_log_id(), request_id="b14req_fixture01",
                endpoint=CHAT_PATH, started_at=utc_now_iso())
    base.update(kwargs)
    return CallRecord(**base)


# ---------------------------------------------------------------------------
# The contract refuses the two ways a dashboard can lie
# ---------------------------------------------------------------------------


def test_missing_usage_is_stored_as_missing_not_as_zero() -> None:
    prompt, completion, total, reasoning, source = token_evidence(None)

    assert (prompt, completion, total, reasoning) == (None, None, None, None)
    assert source == "missing"
    row = _call().to_row()
    # A stored zero would later be summed as "this call cost nothing".
    assert row["prompt_tokens"] is None and row["total_tokens"] is None
    assert row["token_source"] == "missing"


def test_a_reported_token_cannot_be_relabeled_missing_and_vice_versa() -> None:
    with pytest.raises(CallLedgerError):
        _attempt(prompt_tokens=0, completion_tokens=0, total_tokens=0,
                 token_source="missing")
    with pytest.raises(CallLedgerError):
        _attempt(prompt_tokens=5, token_source="missing")
    with pytest.raises(CallLedgerError):
        _attempt(token_source="measured")


def test_an_unmeasured_latency_cannot_store_a_duration() -> None:
    with pytest.raises(CallLedgerError):
        _attempt(elapsed_ms=120, latency_source="unknown")


def test_a_skipped_candidate_is_visible_but_is_not_a_provider_call() -> None:
    skipped = _attempt(outcome="error", error_code="tools_not_supported",
                       dispatched=False)
    assert skipped.to_row()["dispatched"] == 0
    with pytest.raises(CallLedgerError):
        _attempt(dispatched=False, elapsed_ms=10)
    with pytest.raises(CallLedgerError):
        _attempt(dispatched=False, outcome="success")


def test_cost_stays_an_estimate_and_names_its_basis() -> None:
    # The catalog price snapshot, not an invoice: the basis is stored so a
    # reader can tell a configured price from a real bill.
    from app.pilot.catalog import get_catalog_by_id

    priced = next(
        row["id"] for row in model_rows()
        if get_catalog_by_id(row["id"]) is not None
        and get_catalog_by_id(row["id"]).price_is_known
        and get_catalog_by_id(row["id"]).estimate_cost_usd(1, 1)
    )
    unpriced = next(
        row["upstream_model"] for row in model_rows()
        if get_catalog_by_id(row["upstream_model"]) is None
    )
    usd, krw, basis = cost_estimate(priced, 1_000_000, 1_000_000)
    assert basis == "configured_snapshot" and usd and usd > 0 and krw > usd
    assert cost_estimate(unpriced, 10, 10) == (None, None, "unknown")
    assert cost_estimate(priced, None, 10) == (None, None, "unknown")


def test_identity_columns_refuse_an_email_and_accept_an_opaque_ref() -> None:
    with pytest.raises(CallLedgerError):
        _call(subject_ref="member@customer.example")
    assert _call(subject_ref="usr_9f2c1a0b").subject_ref == "usr_9f2c1a0b"


def test_a_product_named_by_a_caller_stays_a_declaration() -> None:
    # B14 observed the dispatch, not who the caller says they are.
    declared = _call(product="chat")
    assert declared.origin_source == "caller_declared"
    assert _call().origin_source == "unknown"
    assert origin_from_headers(None)["product"] == "unknown"


def test_the_parent_attempt_count_cannot_disagree_with_the_child_rows() -> None:
    first = _attempt(attempt_index=0, outcome="error", error_code="upstream_timeout",
                     elapsed_ms=30, latency_source="measured")
    second = _attempt(attempt_index=1, outcome="success", elapsed_ms=80,
                      latency_source="measured")
    with pytest.raises(CallLedgerError):
        _call(attempts=(first, second), attempt_count=1)


# ---------------------------------------------------------------------------
# Store: idempotent append, bound parameters, and aggregates that do not double
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_one_record_writes_one_parent_and_every_attempt() -> None:
    binding = FakeD1()
    store = CallLedgerStore(binding)
    draft = LedgerDraft(log_id=new_log_id(), request_id="b14req_x",
                        endpoint=CHAT_PATH,
                        protocol=compatible_wire(), streaming=False,
                        requested_model_id=LISTED_MODEL_ID, started_at=utc_now_iso())
    draft.record_attempt(provider="Agnes AI", model_id=LISTED_MODEL_ID, outcome="error",
                         http_status=422, error_code="upstream_client_error",
                         timeout_reason="first_byte",
                         elapsed_ms=12)
    draft.record_attempt(provider="Agnes AI", model_id=LISTED_MODEL_ID, outcome="success",
                         elapsed_ms=40, usage={"prompt_tokens": 5,
                         "completion_tokens": 7, "total_tokens": 12},
                         finish_reason="stop")
    record = draft.finish(outcome="success", http_status=200, elapsed_ms=60,
                          usage={"prompt_tokens": 5, "completion_tokens": 7,
                                 "total_tokens": 12},
                          selected_model_id=LISTED_MODEL_ID, selected_provider="Agnes AI",
                          fallback_used=False)

    assert await store.record(record) == "written"
    parent = binding.calls[0]
    assert parent[0] == "run" and "INSERT OR IGNORE INTO b14_model_call " in parent[1]
    assert "success" in parent[2]
    # Each attempt is its own row, so the timeout that preceded the answer is
    # still readable after the fallback succeeded.
    attempts = [call for call in binding.calls if "b14_model_call_attempt" in call[1]]
    assert len(attempts) == 2
    assert "error" in attempts[0][2] and "success" in attempts[1][2]
    assert "timeout_reason" in attempts[0][1] and "first_byte" in attempts[0][2]
    assert "http_status" in attempts[0][1] and 422 in attempts[0][2]


@pytest.mark.asyncio
async def test_a_retried_write_does_not_create_a_second_record() -> None:
    binding = FakeD1()
    store = CallLedgerStore(binding)
    record = _call(attempt_count=0)

    assert await store.record(record) == "written"
    assert await store.record(record) == "written"
    parents = [sql for _kind, sql, _p in binding.calls if "b14_model_call_attempt" not in sql]
    assert parents and all("INSERT OR IGNORE" in sql for sql in parents)


@pytest.mark.asyncio
async def test_filter_values_are_bound_never_interpolated() -> None:
    binding = FakeD1()
    store = CallLedgerStore(binding)
    injection = "x' OR 1=1; DROP TABLE b14_model_call;--"

    await store.list_calls(filters={"request_id": injection}, limit=5)

    sql = binding.calls[0][1]
    params = binding.calls[0][2]
    assert injection not in sql
    assert injection in params
    assert "DROP TABLE" not in sql


@pytest.mark.asyncio
async def test_an_unknown_filter_or_dimension_is_refused() -> None:
    store = CallLedgerStore(FakeD1())
    with pytest.raises(ValueError):
        await store.list_calls(filters={"prompt_tokens": 5})
    with pytest.raises(ValueError):
        await store.aggregate("subject_ref")


@pytest.mark.asyncio
async def test_aggregates_group_the_logical_request_not_its_attempts() -> None:
    binding = FakeD1()
    store = CallLedgerStore(binding)

    await store.aggregate("selected_model_id", limit=1000)

    sql = binding.calls[0][1]
    assert "FROM b14_model_call " in sql and "b14_model_call_attempt" not in sql
    assert "GROUP BY selected_model_id" in sql
    # The bound limit is capped, so a request cannot ask for an unbounded scan.
    assert binding.calls[0][2][-1] <= 200


@pytest.mark.asyncio
async def test_a_storage_fault_never_reaches_the_model_call() -> None:
    store = CallLedgerStore(ExplodingD1())

    assert await store.record(_call()) == "storage_unavailable"


@pytest.mark.asyncio
async def test_an_unbound_deployment_reports_unconfigured_instead_of_empty() -> None:
    from app.pilot.call_ledger_store import record_call, storage_state

    assert storage_state(SimpleNamespace()) == "not_configured"
    assert await record_call(_call(), env=SimpleNamespace()) == "not_configured"


# ---------------------------------------------------------------------------
# The gateway writes what actually happened
# ---------------------------------------------------------------------------


@pytest.fixture()
def live_lane(monkeypatch):
    # runtime_config is a singleton read at import, so a test that only sets
    # the environment would still be judged as mock mode by the gateway.
    from app.pilot.b14_runtime_config import runtime_config

    monkeypatch.setenv(LISTED_CREDENTIAL, "sk-fixture-unit-0123456789")
    monkeypatch.setenv("B14_PROVIDER_MODE", "live")
    monkeypatch.setattr(runtime_config, "provider_mode", "live")


def _ok(upstream_model=None, tokens=(5, 7, 12)):
    upstream_model = upstream_model or LISTED_UPSTREAM_MODEL
    return {
        "id": "cmpl_fixture", "object": "chat.completion", "model": upstream_model,
        "choices": [{"index": 0, "message": {"role": "assistant", "content": "OK"},
                     "finish_reason": "stop"}],
        "usage": {"prompt_tokens": tokens[0], "completion_tokens": tokens[1],
                  "total_tokens": tokens[2]},
        "_live": True, "_requested_upstream_model": upstream_model,
        "_actual_response_model": upstream_model,
    }


@pytest.mark.asyncio
async def test_a_real_call_appends_one_parent_with_the_answered_model(live_lane, monkeypatch):
    written = []

    async def capture(record):
        written.append(record)
        return "written"

    monkeypatch.setattr(gw, "record_call", capture)
    async def answered(**_kwargs):
        return _ok()

    monkeypatch.setattr(plat, "call_platform_chat_completions", answered)

    response = await gw._handle_alpha_chat(
        "b14req_ledger01",
        {"model": LISTED_MODEL_ID, "messages": [{"role": "user", "content": "ok"}]},
        origin_headers={"x-padiem-product": "engine", "x-request-id": "corr-12345678"},
    )
    await drain()

    assert response.status_code == 200
    assert len(written) == 1
    record = written[0]
    assert record.outcome == "success" and record.http_status == 200
    assert record.selected_model_id == LISTED_MODEL_ID
    assert record.actual_response_model == LISTED_UPSTREAM_MODEL
    assert (record.prompt_tokens, record.total_tokens) == (5, 12)
    assert record.token_source == "measured"
    # The physical attempt is a row of its own even when nothing fell back.
    assert record.attempt_count == 1 == len(record.attempts)
    assert record.attempts[0].elapsed_ms is not None
    assert record.attempts[0].latency_source == "measured"
    assert record.product == "engine" and record.origin_source == "caller_declared"
    assert record.origin_request_id == "corr-12345678"


def test_the_declared_tier_only_accepts_the_grade_vocabulary() -> None:
    from app.pilot.call_ledger import declared_membership_tier

    assert declared_membership_tier({}, {"product_tier": "pro"}) == "pro"
    # A malformed claim never enters a column the tier aggregates group by.
    assert declared_membership_tier({}, {"product_tier": "gold"}) is None
    assert declared_membership_tier({"membership_tier": "gold"}, None) is None
    # The x-padiem-tier header stays a real fallback when it carries a grade.
    assert declared_membership_tier({"membership_tier": "max"}, {}) == "max"
    # The validated body value wins over the header when both declare one.
    assert (
        declared_membership_tier({"membership_tier": "max"}, {"product_tier": "plus"})
        == "plus"
    )


@pytest.mark.asyncio
async def test_the_platform_lane_records_the_grade_it_routed_with(
    live_lane, monkeypatch
):
    written = []

    async def capture(record):
        written.append(record)
        return "written"

    async def answered(**_kwargs):
        return _ok()

    monkeypatch.setattr(gw, "record_call", capture)
    monkeypatch.setattr(plat, "call_platform_chat_completions", answered)

    # The declared grade rides the validated body, and that is the value the
    # ledger records: record and routing must not disagree.
    response = await gw._handle_alpha_chat(
        "b14req_ledger31",
        {"model": LISTED_MODEL_ID, "messages": [{"role": "user", "content": "ok"}],
         "business14": {"product_tier": "pro"}},
        origin_headers={"x-padiem-product": "chat"},
    )
    await drain()
    assert response.status_code == 200
    assert written[-1].membership_tier == "pro"

    # An undeclared grade means the routing default: the Free roster is what
    # ensure_route_secrets and resolve_route applied.
    response = await gw._handle_alpha_chat(
        "b14req_ledger32",
        {"model": LISTED_MODEL_ID, "messages": [{"role": "user", "content": "ok"}]},
        origin_headers={"x-padiem-product": "chat"},
    )
    await drain()
    assert response.status_code == 200
    assert written[-1].membership_tier == "free"

    # A header value outside the grade vocabulary is not recorded: the row
    # keeps the grade the routing actually applied, which is Free.
    response = await gw._handle_alpha_chat(
        "b14req_ledger33",
        {"model": LISTED_MODEL_ID, "messages": [{"role": "user", "content": "ok"}]},
        origin_headers={"x-padiem-product": "chat", "x-padiem-tier": "gold"},
    )
    await drain()
    assert response.status_code == 200
    assert written[-1].membership_tier == "free"

    # The header fallback survives for a header-only sender carrying a grade.
    response = await gw._handle_alpha_chat(
        "b14req_ledger34",
        {"model": LISTED_MODEL_ID, "messages": [{"role": "user", "content": "ok"}]},
        origin_headers={"x-padiem-product": "chat", "x-padiem-tier": "max"},
    )
    await drain()
    assert response.status_code == 200
    assert written[-1].membership_tier == "max"


@pytest.mark.asyncio
async def test_a_byok_call_records_the_declared_tier_or_nothing(
    live_lane, monkeypatch
):
    from types import SimpleNamespace

    from app.pilot.user_credential import UserCredential

    written = []

    async def capture(record):
        written.append(record)
        return "written"

    async def answered(**_kwargs):
        return _ok()

    monkeypatch.setattr(gw, "record_call", capture)
    monkeypatch.setattr(plat, "call_user_credential_chat_completions", answered)

    credential = UserCredential(
        provider_id="openai", upstream_model="gpt-fixture",
        origin="https://api.openai.example/v1",
        allowed_hosts=("api.openai.example",), wire=COMPATIBLE_WIRE,
        key="sk-fixture-not-a-secret",
    )
    request = SimpleNamespace(
        url=SimpleNamespace(path=CHAT_PATH),
        app=SimpleNamespace(state=SimpleNamespace(stream_transport=None)),
    )

    # This lane applies no grade of its own: no declared tier, no recorded one.
    body = {"model": LISTED_MODEL_ID, "messages": [{"role": "user", "content": "ok"}],
            "business14": {}, "user_credential": credential}
    response = await gw._handle_user_credential_chat(
        request, "b14req_ledger41", dict(body), origin_headers={},
    )
    await drain()
    assert response.status_code == 200
    assert written[-1].membership_tier is None

    # A declared tier from the validated body is recorded as delivered.
    body["business14"] = {"product_tier": "plus"}
    response = await gw._handle_user_credential_chat(
        request, "b14req_ledger42", dict(body), origin_headers={},
    )
    await drain()
    assert response.status_code == 200
    assert written[-1].membership_tier == "plus"


@pytest.mark.asyncio
async def test_a_retry_keeps_the_failed_attempt_visible(live_lane, monkeypatch):
    from app.pilot.errors import UpstreamServerError

    written = []
    behaviours = [UpstreamServerError(), _ok()]

    async def fake_call(**_kwargs):
        behaviour = behaviours.pop(0)
        if isinstance(behaviour, Exception):
            raise behaviour
        return behaviour

    async def capture(record):
        written.append(record)
        return "written"

    monkeypatch.setattr(gw, "record_call", capture)
    monkeypatch.setattr(plat, "call_platform_chat_completions", fake_call)

    response = await gw._handle_alpha_chat(
        "b14req_ledger02",
        {"model": LISTED_MODEL_ID, "messages": [{"role": "user", "content": "ok"}],
         "business14": {"max_retries": 1}},
    )
    await drain()

    assert response.status_code == 200
    record = written[0]
    outcomes = [attempt.outcome for attempt in record.attempts]
    # The answer alone would report a clean single call; the ledger has to keep
    # the failed provider attempt in the same record.
    assert outcomes == ["error", "success"]
    assert record.attempts[0].error_code == "upstream_server_error"
    assert record.attempt_count == 2
    assert (record.prompt_tokens, record.completion_tokens) == (5, 7)


@pytest.mark.asyncio
async def test_a_failed_call_still_leaves_a_record_with_its_error(live_lane, monkeypatch):
    from app.pilot.errors import UpstreamAuthFailed

    written = []

    async def deny(**_kwargs):
        raise UpstreamAuthFailed()

    async def capture(record):
        written.append(record)
        return "written"

    monkeypatch.setattr(gw, "record_call", capture)
    monkeypatch.setattr(plat, "call_platform_chat_completions", deny)

    response = await gw._handle_alpha_chat(
        "b14req_ledger03",
        {"model": LISTED_MODEL_ID, "messages": [{"role": "user", "content": "ok"}]},
    )
    await drain()

    assert response.status_code in (401, 502)
    record = written[0]
    assert record.outcome == "error" and record.error_code == "upstream_auth_failed"
    assert record.attempts[0].outcome == "error"
    assert record.token_source == "missing" and record.prompt_tokens is None


@pytest.mark.asyncio
async def test_a_mock_answer_writes_no_execution_record(live_lane, monkeypatch):
    written = []

    async def capture(record):
        written.append(record)
        return "written"

    from app.pilot.b14_runtime_config import runtime_config

    # A coherent mock state: both the singleton and the effective platform mode
    # say mock, so the only reason this call writes no row is that no provider
    # call happened.
    monkeypatch.setattr(gw, "record_call", capture)
    monkeypatch.setattr(runtime_config, "provider_mode", "mock")
    monkeypatch.setenv("B14_PROVIDER_MODE", "mock")

    response = await gw._handle_alpha_chat(
        "b14req_ledger04",
        {"model": LISTED_MODEL_ID, "messages": [{"role": "user", "content": "ok"}]},
    )
    await drain()

    assert response.status_code == 200
    # A simulated answer is not consumption; recording it would teach the
    # dashboard to count calls that never reached a provider.
    assert written == []


# ---------------------------------------------------------------------------
# The admin read surface
# ---------------------------------------------------------------------------


@pytest.fixture()
def store_client():
    binding = FakeD1(rows=[{
        "log_id": "b14call_fixture0000000001", "request_id": "b14req_1",
        "product": "chat", "outcome": "success", "selected_model_id": LISTED_MODEL_ID,
        "prompt_tokens": 5, "completion_tokens": 7, "total_tokens": 12,
        "token_source": "measured", "cost_basis": "unknown",
    }])
    app = create_app()
    app.state.call_ledger_store = CallLedgerStore(binding)
    with TestClient(app) as client:
        yield client, binding


@pytest.mark.no_b14_service_proof
def test_an_unproven_caller_cannot_read_the_ledger_even_in_mock_mode(
    store_client, monkeypatch
):
    from app.pilot.b14_runtime_config import runtime_config

    client, _binding = store_client
    # The completion lanes skip the proof when no provider credential is spent.
    # A ledger read has no such exemption: mock mode must not leak real rows.
    monkeypatch.setattr(runtime_config, "provider_mode", "mock")

    response = client.get(LIST_PATH)

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "b14_service_proof_required"


def test_list_returns_the_stored_rows_and_names_its_gaps(store_client):
    client, _binding = store_client

    response = client.get(LIST_PATH)

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["storage_state"] == "bound"
    assert payload["calls"][0]["log_id"] == "b14call_fixture0000000001"
    assert "estimated_usd" in payload["evidence_note"]


def test_list_applies_filters_as_bound_parameters(store_client):
    client, binding = store_client

    response = client.get(
        f"{LIST_PATH}?product=chat&since=2026-10-01T00:00:00Z&limit=7"
    )

    assert response.status_code == 200
    select = binding.calls[0]
    assert "product = ?" in select[1] and "started_at >= ?" in select[1]
    assert "chat" in select[2] and "2026-10-01T00:00:00Z" in select[2]
    assert select[2][-1] == 7


def test_an_unknown_query_parameter_is_refused_before_any_scan(store_client):
    client, _binding = store_client

    response = client.get(f"{LIST_PATH}?prompt_tokens=5")

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_query"


def test_an_unbound_deployment_says_so_instead_of_showing_an_empty_dashboard():
    app = create_app()
    with TestClient(app) as client:
        response = client.get(LIST_PATH)

    assert response.status_code == 503
    assert response.json()["storage_state"] == "not_configured"


def test_detail_returns_the_attempts_of_one_call_in_order(store_client):
    client, binding = store_client
    binding.first_row = {
        "log_id": "b14call_fixture0000000001", "request_id": "b14req_1",
        "outcome": "success", "token_source": "missing", "prompt_tokens": None,
    }

    response = client.get(DETAIL_PATH.format(log_id="b14call_fixture0000000001"))

    assert response.status_code == 200
    body = response.json()
    assert body["call"]["token_source"] == "missing"
    assert "attempts" in body["call"]


def test_detail_refuses_a_malformed_id_and_reports_unknown_404(store_client):
    client, _binding = store_client

    assert client.get(DETAIL_PATH.format(log_id="b14req_not_a_log_id")).status_code == 422
    missing = client.get(DETAIL_PATH.format(log_id="b14call_absent000000000001"))
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "call_not_found"


def test_aggregate_reports_its_unit_so_a_fallback_is_counted_once(store_client):
    client, binding = store_client
    limit = MAX_PAGE_LIMIT + 1

    response = client.get(f"{AGGREGATE_PATH}?group_by=selected_provider&limit={limit}")

    assert response.status_code == 200
    payload = response.json()
    assert payload["unit"] == "logical_request"
    assert payload["group_by"] == "selected_provider"
    assert "GROUP BY selected_provider" in binding.calls[0][1]
    assert binding.calls[0][2][-1] == limit


def test_aggregate_refuses_an_unknown_dimension(store_client):
    client, _binding = store_client

    response = client.get(f"{AGGREGATE_PATH}?group_by=subject_ref")

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_group_by"


@pytest.mark.asyncio
async def test_a_simulated_answer_writes_no_row_even_if_the_config_says_live(
    live_lane, monkeypatch
):
    written = []

    async def capture(record):
        written.append(record)
        return "written"

    async def answered(**_kwargs):
        return _ok()

    # The platform adapter resolves an explicit B14_PROVIDER_MODE ahead of the
    # config singleton, so this is the state where the two disagree. The answer
    # came from the mock envelope, and only that fact decides the write.
    monkeypatch.setenv("B14_PROVIDER_MODE", "mock")
    monkeypatch.setattr(gw, "record_call", capture)
    monkeypatch.setattr(plat, "call_platform_chat_completions", answered)

    response = await gw._handle_alpha_chat(
        "b14req_ledger05",
        {"model": LISTED_MODEL_ID, "messages": [{"role": "user", "content": "ok"}]},
    )
    await drain()

    assert response.status_code == 200
    assert written == []


@pytest.mark.asyncio
async def test_a_real_call_writes_a_row_even_if_the_config_still_says_mock(
    live_lane, monkeypatch
):
    written = []

    async def capture(record):
        written.append(record)
        return "written"

    async def answered(**_kwargs):
        return _ok()

    from app.pilot.b14_runtime_config import runtime_config

    monkeypatch.setattr(runtime_config, "provider_mode", "mock")
    monkeypatch.setattr(gw, "record_call", capture)
    monkeypatch.setattr(plat, "call_platform_chat_completions", answered)

    response = await gw._handle_alpha_chat(
        "b14req_ledger06",
        {"model": LISTED_MODEL_ID, "messages": [{"role": "user", "content": "ok"}]},
    )
    await drain()

    assert response.status_code == 200
    # The adapter dispatched for real (its own env said live), so dropping this
    # record would understate consumption.
    assert len(written) == 1 and written[0].outcome == "success"


@pytest.mark.asyncio
async def test_the_stream_lane_records_ttft_and_the_usage_the_provider_reported(
    monkeypatch,
):
    import httpx

    from app.pilot import stream_gateway as sg
    from app.pilot.b14_runtime_config import runtime_config

    written = []

    async def capture(record):
        written.append(record)
        return "written"

    monkeypatch.setenv(STREAM_CREDENTIAL, "unit-stream-key-not-a-secret")
    monkeypatch.delenv("B14_PROVIDER_MODE", raising=False)
    monkeypatch.setattr(runtime_config, "provider_mode", "live")
    monkeypatch.setattr(sg, "record_call", capture)

    def frame(payload):
        return f"data: {json.dumps(payload)}\n\n".encode()

    sse = [
        frame({"id": "up_1", "model": STREAM_UPSTREAM_MODEL, "choices": [
            {"index": 0, "delta": {"content": "답"}, "finish_reason": None}]}),
        frame({"id": "up_1", "model": STREAM_UPSTREAM_MODEL, "choices": [
            {"index": 0, "delta": {}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 4, "completion_tokens": 6, "total_tokens": 10}}),
        b"data: [DONE]\n\n",
    ]
    app = create_app()
    app.state.stream_transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200, content=b"".join(sse), headers={"Content-Type": "text/event-stream"}
        )
    )
    from starlette.testclient import TestClient

    with TestClient(app) as client:
        response = client.post(
            CHAT_PATH + "/stream-preview",
            json={"model": STREAM_MODEL_ID, "stream": True,
                  "messages": [{"role": "user", "content": "한 마디만"}]},
        )
        assert response.status_code == 200, response.text
        body = response.text

    await drain()
    assert "답" in body
    assert len(written) == 1
    record = written[0]
    assert record.streaming is True
    assert record.outcome == "success"
    assert record.attempt_count == 1 and record.attempts[0].dispatched is True
    assert record.attempts[0].http_status is None
    # TTFT is measured, not assumed: it exists only because a visible token did.
    assert record.ttft_ms is not None and record.ttft_ms >= 0
    assert (record.prompt_tokens, record.total_tokens) == (4, 10)
    assert record.token_source == "measured"
    assert record.actual_response_model == STREAM_UPSTREAM_MODEL
    assert record.selected_model_id == STREAM_MODEL_ID


@pytest.mark.asyncio
async def test_streaming_4xx_body_is_read_once_and_recorded_on_the_attempt(
    monkeypatch, caplog,
):
    import httpx

    from app.pilot import reasoning_policy
    from app.pilot.stream_usage_option import STREAM_USAGE_OPT_OUT_ENV

    written = _capture_stream_lane(monkeypatch)
    sent_bodies = []
    monkeypatch.delenv(STREAM_USAGE_OPT_OUT_ENV, raising=False)
    monkeypatch.setattr(
        reasoning_policy, "reasoning_effort_for_model", lambda *_: "medium"
    )
    monkeypatch.setattr(
        reasoning_policy, "thought_summary_enabled_for_model", lambda *_: False
    )

    response_body = (
        b'{"error":{"message":"invalid api_key=fixture-value"}}'
    )
    reads = 0

    class OneShotBody(httpx.AsyncByteStream):
        async def __aiter__(self):
            nonlocal reads
            reads += 1
            if reads > 1:
                raise AssertionError("provider response body was consumed more than once")
            yield response_body

        async def aclose(self):
            return None

    def reject(_request):
        sent_bodies.append(json.loads(_request.content))
        return httpx.Response(
            422,
            stream=OneShotBody(),
            headers={"Content-Type": "application/json"},
        )

    app = create_app()
    app.state.stream_transport = httpx.MockTransport(reject)
    with TestClient(app) as client:
        response = client.post(
            _STREAM_PREVIEW,
            json={
                "model": _GOOGLE_TOOL_MODEL,
                "stream": True,
                "messages": [{"role": "user", "content": "ping"}],
            },
        )
    await drain()

    assert response.status_code == 502
    assert response.json()["error"]["code"] == "upstream_client_error"
    assert "StreamConsumed" not in response.text
    assert "StreamConsumed" not in caplog.text
    assert reads == 1
    assert len(sent_bodies) == 1
    assert sent_bodies[0].get("stream_options") == {"include_usage": True}
    assert reasoning_policy.REASONING_FIELD in sent_bodies[0]
    assert len(written) == 1
    record = written[0]
    assert record.outcome == "error"
    assert len(record.attempts) == 1
    attempt = record.attempts[0]
    assert attempt.outcome == "error"
    assert attempt.http_status == 422
    assert attempt.error_code == "upstream_client_error"
    error_logs = [record.getMessage() for record in caplog.records
                  if "upstream_http_error" in record.getMessage()]
    assert len(error_logs) == 1
    assert "fixture-value" not in error_logs[0]
    summary = error_logs[0].split("body_summary=", 1)[1]
    assert len(summary) <= 200
    assert "[REDACTED]" in summary


# ---------------------------------------------------------------------------
# The attempt row sits on the request's timeline. The 2026-11-03 host check
# found every attempt row with a NULL started_at while its parent call carried
# one: the draft recorded attempts with started_at=None. A measured attempt
# recovers its start from the elapsed the lane reported; an unmeasured one
# (refused before dispatch) stays honestly null.
# ---------------------------------------------------------------------------


def _assert_attempt_timeline(record) -> None:
    assert record.started_at is not None
    assert record.attempts, "the executed call must carry its attempt rows"
    for attempt in record.attempts:
        if attempt.elapsed_ms is None:
            assert attempt.started_at is None
            continue
        assert attempt.started_at is not None, "a measured attempt must not be NULL"
        assert attempt.started_at >= record.started_at
        assert attempt.started_at <= attempt.finished_at


@pytest.mark.asyncio
async def test_a_platform_attempt_carries_a_start_time_on_the_request_timeline(
    live_lane, monkeypatch,
):
    written = []

    async def capture(record):
        written.append(record)
        return "written"

    monkeypatch.setattr(gw, "record_call", capture)

    async def answered(**_kwargs):
        return _ok()

    monkeypatch.setattr(plat, "call_platform_chat_completions", answered)

    response = await gw._handle_alpha_chat(
        "b14req_ledgerst1",
        {"model": LISTED_MODEL_ID, "messages": [{"role": "user", "content": "ok"}]},
        origin_headers={"x-padiem-product": "engine", "x-request-id": "corr-2a111111"},
    )
    await drain()

    assert response.status_code == 200
    assert len(written) == 1
    record = written[0]
    assert record.attempt_count == 1
    assert record.attempts[0].elapsed_ms is not None
    _assert_attempt_timeline(record)


@pytest.mark.asyncio
async def test_a_user_credential_attempt_carries_a_start_time_on_the_timeline(
    live_lane, monkeypatch,
):
    import httpx

    written = []

    async def capture(record):
        written.append(record)
        return "written"

    monkeypatch.setattr(gw, "record_call", capture)

    def responder(_request):
        return httpx.Response(
            200, headers={"content-type": "application/json"},
            content=json.dumps({
                "id": "chatcmpl-synthetic", "object": "chat.completion",
                "model": "gpt-4.1-mini",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "답"},
                             "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 3, "completion_tokens": 4, "total_tokens": 7},
            }),
        )

    app = create_app()
    app.state.stream_transport = httpx.MockTransport(responder)
    credential = {"provider": "openai", "endpoint": "https://api.openai.com/v1",
                  "model": "gpt-4.1-mini", "key": "sk-b14-synthetic-0123456789abcdef"}
    with TestClient(app) as client:
        response = client.post(
            CHAT_PATH,
            json={"model": "openai/gpt-4.1-mini",
                  "messages": [{"role": "user", "content": "한 마디만"}],
                  "user_credential_ref": json.dumps(
                      credential, ensure_ascii=False, separators=(",", ":"))},
        )
    await drain()

    assert response.status_code == 200, response.text
    assert len(written) == 1
    record = written[0]
    assert record.credential_source == "user"
    assert record.attempts[0].elapsed_ms is not None
    _assert_attempt_timeline(record)


@pytest.mark.asyncio
async def test_a_stream_attempt_carries_a_start_time_on_the_request_timeline(
    monkeypatch,
):
    import httpx

    from app.pilot import stream_gateway as sg
    from app.pilot.b14_runtime_config import runtime_config

    written = []

    async def capture(record):
        written.append(record)
        return "written"

    monkeypatch.setenv(STREAM_CREDENTIAL, "unit-stream-key-not-a-secret")
    monkeypatch.delenv("B14_PROVIDER_MODE", raising=False)
    monkeypatch.setattr(runtime_config, "provider_mode", "live")
    monkeypatch.setattr(sg, "record_call", capture)

    def frame(payload):
        return f"data: {json.dumps(payload)}\n\n".encode()

    sse = [
        frame({"id": "up_1", "model": STREAM_UPSTREAM_MODEL, "choices": [
            {"index": 0, "delta": {"content": "답"}, "finish_reason": None}]}),
        frame({"id": "up_1", "model": STREAM_UPSTREAM_MODEL, "choices": [
            {"index": 0, "delta": {}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 4, "completion_tokens": 6, "total_tokens": 10}}),
        b"data: [DONE]\n\n",
    ]
    app = create_app()
    app.state.stream_transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200, content=b"".join(sse), headers={"Content-Type": "text/event-stream"}
        )
    )

    with TestClient(app) as client:
        response = client.post(
            CHAT_PATH + "/stream-preview",
            json={"model": STREAM_MODEL_ID, "stream": True,
                  "messages": [{"role": "user", "content": "한 마디만"}]},
        )
    await drain()

    assert response.status_code == 200, response.text
    assert len(written) == 1
    record = written[0]
    assert record.streaming is True
    assert record.attempts[0].dispatched is True
    _assert_attempt_timeline(record)


@pytest.mark.asyncio
async def test_the_stream_lane_records_the_grade_it_routed_with(monkeypatch):
    import httpx

    from app.pilot import stream_gateway as sg
    from app.pilot.b14_runtime_config import runtime_config

    written = []

    async def capture(record):
        written.append(record)
        return "written"

    monkeypatch.setenv(STREAM_CREDENTIAL, "unit-stream-key-not-a-secret")
    monkeypatch.delenv("B14_PROVIDER_MODE", raising=False)
    monkeypatch.setattr(runtime_config, "provider_mode", "live")
    monkeypatch.setattr(sg, "record_call", capture)

    def frame(payload):
        return f"data: {json.dumps(payload)}\n\n".encode()

    sse = [
        frame({"id": "up_1", "model": STREAM_UPSTREAM_MODEL, "choices": [
            {"index": 0, "delta": {"content": "답"}, "finish_reason": None}]}),
        frame({"id": "up_1", "model": STREAM_UPSTREAM_MODEL, "choices": [
            {"index": 0, "delta": {}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 4, "completion_tokens": 6, "total_tokens": 10}}),
        b"data: [DONE]\n\n",
    ]
    app = create_app()
    app.state.stream_transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200, content=b"".join(sse), headers={"Content-Type": "text/event-stream"}
        )
    )
    from starlette.testclient import TestClient

    with TestClient(app) as client:
        response = client.post(
            CHAT_PATH + "/stream-preview",
            json={"model": STREAM_MODEL_ID, "stream": True,
                  "business14": {"product_tier": "pro"},
                  "messages": [{"role": "user", "content": "한 마디만"}]},
        )
        assert response.status_code == 200, response.text

    await drain()
    assert len(written) == 1
    assert written[0].membership_tier == "pro"


@pytest.mark.asyncio
async def test_an_aborted_stream_still_leaves_its_record(monkeypatch):
    import httpx

    from app.pilot import stream_gateway as sg
    from app.pilot.b14_runtime_config import runtime_config
    from app.pilot.errors import UpstreamServerError

    written = []

    async def capture(record):
        written.append(record)
        return "written"

    monkeypatch.setenv(STREAM_CREDENTIAL, "unit-stream-key-not-a-secret")
    monkeypatch.delenv("B14_PROVIDER_MODE", raising=False)
    monkeypatch.setattr(runtime_config, "provider_mode", "live")
    monkeypatch.setattr(sg, "record_call", capture)

    first = {
        "id": "up_1", "model": STREAM_UPSTREAM_MODEL,
        "choices": [{"index": 0, "delta": {"content": "답"}, "finish_reason": None}],
    }

    def chunks():
        yield f"data: {json.dumps(first)}\n\n".encode()
        raise UpstreamServerError()

    class _Stream(httpx.AsyncByteStream):
        async def __aiter__(self):
            for chunk in chunks():
                yield chunk

        async def aclose(self):
            return None

    app = create_app()
    app.state.stream_transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200, stream=_Stream(), headers={"Content-Type": "text/event-stream"}
        )
    )
    from starlette.testclient import TestClient

    with TestClient(app) as client:
        body = client.post(
            CHAT_PATH + "/stream-preview",
            json={"model": STREAM_MODEL_ID, "stream": True,
                  "messages": [{"role": "user", "content": "한 마디만"}]},
        ).text

    await drain()
    assert "event: error" in body
    assert len(written) == 1
    record = written[0]
    # A stream that produced output and then died still consumed the call. The
    # record has to say so instead of disappearing with the connection.
    assert record.outcome == "error"
    assert record.attempts[0].outcome == "error"
    assert record.attempts[0].error_code == "upstream_server_error"
    assert record.ttft_ms is not None

# #5318: bind one queue per test, matching the Worker request lifecycle.
@pytest.fixture(autouse=True)
def deferred_write_scope():
    token = bind_deferred()
    try:
        yield
    finally:
        reset_deferred(token)


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["draft", "attempt", "finish"])
@pytest.mark.parametrize("outcome", ["success", "error"])
async def test_ledger_construction_fault_preserves_status_and_exact_body(
    live_lane, monkeypatch, caplog, stage, outcome,
):
    from app.pilot.errors import UpstreamAuthFailed

    written = []

    async def answer(**kwargs):
        if outcome == "error":
            raise UpstreamAuthFailed()
        return _ok()

    async def capture(record):
        written.append(record)
        return "written"

    monkeypatch.setattr(plat, "call_platform_chat_completions", answer)
    monkeypatch.setattr(gw, "record_call", capture)
    monkeypatch.setattr(gw.time, "perf_counter", lambda: 100.0)
    # The alpha lane measures wall time with ``time.monotonic`` as well, and the
    # answer body carries that number. Both clocks are frozen here so the two
    # answers are compared on everything except a live clock reading.
    monkeypatch.setattr(gw.time, "monotonic", lambda: 100.0)
    body = {"model": LISTED_MODEL_ID, "messages": [{"role": "user", "content": "ok"}]}
    baseline = await gw._handle_alpha_chat("b14req_failopen", body)
    await drain()
    written.clear()

    def broken(*args, **kwargs):
        raise ValueError("PRIVATE_LEDGER_PAYLOAD")

    if stage == "draft":
        monkeypatch.setattr(gw, "LedgerDraft", broken)
    else:
        monkeypatch.setattr(LedgerDraft, "record_attempt" if stage == "attempt" else "finish", broken)
    response = await gw._handle_alpha_chat("b14req_failopen", body)
    assert response.status_code == baseline.status_code
    assert response.body == baseline.body
    if outcome == "success":
        assert response.status_code == 200
    await drain()
    assert written == []
    assert "b14_ledger_skipped request_id=b14req_failopen reason=ValueError" in caplog.text
    assert "PRIVATE_LEDGER_PAYLOAD" not in caplog.text


@pytest.mark.asyncio
async def test_slow_record_call_starts_only_after_answer_and_explicit_drain(
    live_lane, monkeypatch,
):
    import asyncio

    started, finished = asyncio.Event(), asyncio.Event()

    async def answer(**kwargs):
        return _ok()

    async def slow(record):
        started.set()
        await asyncio.sleep(0.05)
        finished.set()
        return "written"

    monkeypatch.setattr(plat, "call_platform_chat_completions", answer)
    monkeypatch.setattr(gw, "record_call", slow)
    response = await gw._handle_alpha_chat(
        "b14req_deferred", {"model": LISTED_MODEL_ID, "messages": [{"role": "user", "content": "ok"}]},
    )
    assert response.status_code == 200
    assert not started.is_set()
    pending = asyncio.create_task(drain())
    await started.wait()
    assert not finished.is_set()
    assert not pending.done()
    await pending
    assert finished.is_set()
    await drain()  # A second drain never writes the same record twice.


@pytest.mark.asyncio
async def test_background_timeout_cancels_write_without_exposing_payload(monkeypatch, caplog):
    import asyncio
    from app.pilot import deferred_writes as deferred

    cancelled = asyncio.Event()

    async def slow():
        try:
            await asyncio.sleep(60)
        finally:
            cancelled.set()

    monkeypatch.setattr(deferred, "WRITE_TIMEOUT_SECONDS", 0.01)
    deferred.enqueue(slow, request_id="b14req_timeout")
    await drain()
    assert cancelled.is_set()
    assert "b14_ledger_skipped request_id=b14req_timeout reason=TimeoutError" in caplog.text


@pytest.mark.asyncio
async def test_waituntil_keeps_request_d1_context_after_worker_resets_it(monkeypatch):
    import sys
    from types import ModuleType
    from app.pilot import deferred_writes as deferred
    from app.pilot.call_ledger_store import bind_ledger_env, record_call, reset_ledger_env

    ffi = ModuleType("pyodide.ffi")
    ffi.create_proxy = lambda value: value
    monkeypatch.setitem(sys.modules, "pyodide.ffi", ffi)
    pending = []
    binding = FakeD1()
    token = bind_ledger_env(SimpleNamespace(B14_CALL_LEDGER_D1=binding))
    try:
        deferred.enqueue(lambda: record_call(_call()), request_id="b14req_env")
        await drain(SimpleNamespace(waitUntil=pending.append))
    finally:
        reset_ledger_env(token)
    assert binding.calls == []
    assert len(pending) == 1
    await pending.pop()
    assert "b14_model_call " in binding.calls[0][1]
    # A streaming task may enqueue after the Worker's initial drain.
    deferred.enqueue(lambda: record_call(_call(), env=SimpleNamespace(B14_CALL_LEDGER_D1=binding)),
                     request_id="b14req_late")
    assert len(pending) == 1
    await pending.pop()


@pytest.mark.asyncio
async def test_local_asgi_drains_only_after_final_response_body():
    from app.pilot import deferred_writes as deferred

    order = []
    async def write():
        order.append("write")
    async def local_app(scope, receive, send):
        deferred.enqueue(write, request_id="b14req_local")
        await send({"type": "http.response.start", "status": 200})
        await send({"type": "http.response.body", "body": b"answer", "more_body": False})
    async def send(message):
        order.append(message["type"])
    # Simulate a local ASGI request without the Worker's enclosing queue.
    token = deferred._CURRENT.set(None)
    try:
        await deferred.DeferredWritesMiddleware(local_app)({"type": "http"}, None, send)
        assert deferred._CURRENT.get() is None
    finally:
        deferred._CURRENT.reset(token)
    assert order == ["http.response.start", "http.response.body", "write"]

@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["draft", "attempt", "finish"])
@pytest.mark.parametrize("outcome", ["success", "error"])
async def test_stream_ledger_fault_preserves_exact_response(monkeypatch, caplog, stage, outcome):
    import httpx
    from app.pilot import stream_gateway as sg
    from app.pilot.b14_runtime_config import runtime_config

    monkeypatch.setenv(STREAM_CREDENTIAL, "unit-stream-key-not-a-secret")
    monkeypatch.delenv("B14_PROVIDER_MODE", raising=False)
    monkeypatch.setattr(runtime_config, "provider_mode", "live")
    monkeypatch.setattr(sg, "_request_id", lambda: "b14req_streamguard")
    frames = [
        {"id": "up_1", "model": STREAM_UPSTREAM_MODEL,
         "choices": [{"index": 0, "delta": {"content": "answer"}, "finish_reason": None}]},
        {"id": "up_1", "model": STREAM_UPSTREAM_MODEL,
         "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
    ]
    data = b"".join(("data: " + json.dumps(frame) + "\n\n").encode() for frame in frames)
    app = create_app()
    app.state.stream_transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200 if outcome == "success" else 401,
            content=data + b"data: [DONE]\n\n" if outcome == "success" else b'{"error":"denied"}',
            headers={"Content-Type": "text/event-stream" if outcome == "success" else "application/json"},
        )
    )
    body = {"model": STREAM_MODEL_ID, "stream": True,
            "messages": [{"role": "user", "content": "ok"}]}
    with TestClient(app) as client:
        baseline = client.post(CHAT_PATH + "/stream-preview", json=body)
        await drain()
        def broken(*args, **kwargs):
            raise ValueError("PRIVATE_LEDGER_PAYLOAD")
        if stage == "draft":
            monkeypatch.setattr(sg, "LedgerDraft", broken)
        else:
            monkeypatch.setattr(LedgerDraft, "record_attempt" if stage == "attempt" else "finish", broken)
        response = client.post(CHAT_PATH + "/stream-preview", json=body)
        await drain()
    assert response.status_code == baseline.status_code
    assert response.content == baseline.content
    assert "PRIVATE_LEDGER_PAYLOAD" not in caplog.text
    assert "b14_ledger_skipped" in caplog.text

@pytest.mark.asyncio
async def test_deferred_queues_are_isolated_between_concurrent_requests():
    import asyncio
    from app.pilot import deferred_writes as deferred

    written = []
    ready = [asyncio.Event(), asyncio.Event()]

    async def request(index):
        token = deferred.bind()
        try:
            async def write():
                written.append(index)
            deferred.enqueue(write, request_id=f"b14req_concurrent_{index}")
            ready[index].set()
            await ready[1 - index].wait()
            await drain()
            await drain()
        finally:
            deferred.reset(token)
    await asyncio.gather(request(0), request(1))
    assert sorted(written) == [0, 1]


@pytest.mark.asyncio
async def test_deferred_write_failure_is_logged_without_exception_text(caplog):
    from app.pilot import deferred_writes as deferred

    async def broken():
        raise RuntimeError("PRIVATE_LEDGER_PAYLOAD")
    deferred.enqueue(broken, request_id="b14req_writefault")
    await drain()
    assert "b14_ledger_skipped request_id=b14req_writefault reason=RuntimeError" in caplog.text
    assert "PRIVATE_LEDGER_PAYLOAD" not in caplog.text

@pytest.mark.asyncio
async def test_stream_enqueue_after_worker_reset_is_scheduled_on_ctx(monkeypatch):
    """Mirror SDK asgi.py:274-282: app task inherits context before fetch returns."""
    import ast
    import asyncio
    import sys
    from pathlib import Path
    from types import ModuleType
    from urllib.parse import urlparse

    from starlette.responses import StreamingResponse
    from app import stack_telemetry
    from app.pilot import deferred_writes as deferred
    from app.pilot import private_runtime_registry
    from app.pilot import stream_gateway as sg
    from app.pilot.call_ledger_store import _CALL_COLUMNS

    # This test owns its Worker lifecycle, outside the file's direct-call queue.
    outer_token = deferred._CURRENT.set(None)
    pending, body_tasks, queues, body_contexts = [], [], [], []
    release_body = asyncio.Event()
    binding = FakeD1()
    record = _call(streaming=True)
    real_queue = deferred._Queue

    def track_queue(*args, **kwargs):
        queue = real_queue(*args, **kwargs)
        queues.append(queue)
        return queue

    monkeypatch.setattr(deferred, "_Queue", track_queue)

    async def body():
        yield b"first"
        await release_body.wait()
        # Parent fetch has drained and reset by the time this body resumes.
        body_contexts.append(deferred._CURRENT.get())
        sg._enqueue_ledger(record)
        yield b"last"

    native_response = SimpleNamespace(headers={})

    async def asgi_fetch(app, request, env):
        response = StreamingResponse(body())
        first_chunk = asyncio.get_running_loop().create_future()

        async def run_app():
            async for chunk in response.body_iterator:
                if not first_chunk.done():
                    first_chunk.set_result(native_response)

        # workers-runtime-sdk 1.6.3 asgi.process_request runs run_app in a
        # create_task before awaiting its response Future; do the same here.
        body_tasks.append(asyncio.create_task(run_app()))
        return await first_chunk

    async def registry(env):
        return None

    asgi = ModuleType("asgi")
    asgi.fetch = asgi_fetch
    ffi = ModuleType("pyodide.ffi")
    ffi.create_proxy = lambda value: value
    monkeypatch.setitem(sys.modules, "asgi", asgi)
    monkeypatch.setitem(sys.modules, "pyodide.ffi", ffi)
    monkeypatch.setattr(private_runtime_registry, "ensure_private_registry", registry)
    # Only ledger waitUntil calls count toward (a); telemetry is unrelated I/O.
    monkeypatch.setattr(stack_telemetry, "finish_trace", lambda *args: stack_telemetry.reset_trace(args[1]))
    worker_src = Path(__file__).resolve().parents[1] / "worker.py"
    tree = ast.parse(worker_src.read_text(encoding="utf-8"))
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "Default")
    namespace = {
        "WorkerEntrypoint": object, "Any": object, "urlparse": urlparse,
        "_ENV_KEYS": (), "_apply_env_once": lambda env: None,
        "_apply_security_headers": lambda response: response, "app": object(),
    }
    exec(compile(ast.Module(body=[cls], type_ignores=[]), str(worker_src), "exec"), namespace)
    ctx = SimpleNamespace(waitUntil=pending.append)
    worker = namespace["Default"]()
    worker.env = SimpleNamespace(B14_CALL_LEDGER_D1=binding)
    worker.ctx = ctx
    try:
        response = await worker.fetch(SimpleNamespace(
            url="https://unit.invalid" + CHAT_PATH + "/stream-preview",
            method="POST", headers={}, js_object=object(),
        ))
        assert response is native_response
        assert deferred._CURRENT.get() is None  # fetch finally/reset completed
        assert len(queues) == 1 and queues[0].drained and queues[0].ctx is ctx
        assert pending == [] and binding.calls == []
        assert not body_tasks[0].done()

        release_body.set()
        await body_tasks[0]
        assert body_contexts == [queues[0]]  # inherited queue, never an orphan
        assert len(queues) == 1             # no new _Queue after parent reset
        assert deferred._CURRENT.get() is None
        assert len(pending) == 1            # precisely this late write
        assert binding.calls == []         # still no inline D1 write
        await pending.pop()                # real sg.record_call -> real D1 store
        parent = next(call for call in binding.calls if "INSERT OR IGNORE INTO b14_model_call " in call[1])
        saved = dict(zip(_CALL_COLUMNS, parent[2]))
        assert saved["log_id"] == record.log_id
        assert saved["streaming"] == 1
    finally:
        release_body.set()
        for task in body_tasks:
            await task
        while pending:
            await pending.pop()
        deferred._CURRENT.reset(outer_token)


# ---------------------------------------------------------------------------
# #5818 x #5806: the Google native tool wire and the ledger agree on what ran
# ---------------------------------------------------------------------------

_STREAM_PREVIEW = CHAT_PATH + "/stream-preview"
def _tool_wire_model_id() -> str:
    """A served stream row that also carries the native tool wire."""
    # #9656: require_stream_tool_wire now also passes compatible-wire rows,
    # so selecting a native-wire row must key on the Google platform itself.
    from app.pilot.catalog import get_catalog_by_id

    for row in model_rows():
        if not row.get("enabled", True) or "tools" not in row.get("capabilities", []):
            continue
        model = get_catalog_by_id(row["id"])
        if model is None or model.platform_provider_id != "google":
            continue
        return row["id"]
    return STREAM_MODEL_ID


_GOOGLE_TOOL_MODEL = _tool_wire_model_id()
#: Whether the effective document registers a row the native tool wire serves.
#: The placeholder fixture declares no ``tools`` capability on any row, so the
#: native tool-lane pins below skip there instead of driving the generic lane
#: under a name that promises the native one (#7241 3단계).
def _native_tool_wire_present() -> bool:
    """Whether any registered row is served by the native tool wire.

    Read from the app's own gate: a row the stream tool channel refuses has no
    native tool wire behind it. The placeholder fixture refuses every row.
    """
    from app.pilot.catalog import get_catalog_by_id

    for row in model_rows():
        if not row.get("enabled", True) or "tools" not in row.get("capabilities", []):
            continue
        model = get_catalog_by_id(row["id"])
        if model is not None and model.platform_provider_id == "google":
            return True
    return False


_TOOL_WIRE_PRESENT = _native_tool_wire_present()
_GOOGLE_UPSTREAM_MODEL = next(
    row["upstream_model"] for row in model_rows() if row["id"] == _GOOGLE_TOOL_MODEL
)
_TOOL_CREDENTIAL = _credential_binding(_GOOGLE_TOOL_MODEL.split("/", 1)[0])
_PC_TOOL = {"type": "function", "function": {
    "name": "pc_files",
    "parameters": {"type": "object", "properties": {"path": {"type": "string"}}},
}}


def _capture_stream_lane(monkeypatch):
    from app.pilot import stream_gateway as sg
    from app.pilot.b14_runtime_config import runtime_config

    written: list = []

    async def capture(record):
        written.append(record)
        return "written"

    monkeypatch.setenv(_TOOL_CREDENTIAL, "unit-stream-key-not-a-secret")
    monkeypatch.delenv("B14_PROVIDER_MODE", raising=False)
    monkeypatch.setattr(runtime_config, "provider_mode", "live")
    monkeypatch.setattr(sg, "record_call", capture)
    return written


def _native_frame(parts, *, finish=None, usage=None) -> bytes:
    candidate = {"index": 0, "content": {"role": "model", "parts": parts}}
    if finish is not None:
        candidate["finishReason"] = finish
    payload = {
        "responseId": "up_native", "modelVersion": STREAM_UPSTREAM_MODEL,
        "candidates": [candidate],
    }
    if usage is not None:
        payload["usageMetadata"] = usage
    return ("data: " + json.dumps(payload, ensure_ascii=False) + "\n\n").encode()


def _stream_record(sse: bytes, payload: dict):
    import httpx

    app = create_app()
    app.state.stream_transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200, content=sse, headers={"Content-Type": "text/event-stream"}
        )
    )
    with TestClient(app) as client:
        response = client.post(_STREAM_PREVIEW, json=payload)
    return response


@pytest.mark.asyncio
@pytest.mark.skipif(
    not _TOOL_WIRE_PRESENT,
    reason="#7241: the effective registry registers no row on the native tool wire",
)
async def test_a_tool_stream_records_the_native_wire_and_its_thinking_tokens(
    monkeypatch,
):
    """The tool lane answers on a different endpoint and bills a third count.

    A row that named the generic wire here would claim a wire the request
    never used, and a total that exceeds its stored parts would look like an
    arithmetic fault rather than a thinking model reporting its reasoning.
    """
    written = _capture_stream_lane(monkeypatch)
    sse = b"".join([
        _native_frame([{
            "functionCall": {"id": "call_1", "name": "pc_files",
                             "args": {"path": "a.txt"}},
            "thoughtSignature": "sig_native",
        }]),
        _native_frame([], finish="STOP", usage={
            "promptTokenCount": 120, "candidatesTokenCount": 9,
            "totalTokenCount": 169, "thoughtsTokenCount": 40,
        }),
    ])

    response = _stream_record(sse, {
        "model": _GOOGLE_TOOL_MODEL, "stream": True,
        "messages": [{"role": "user", "content": "파일 내용을 알려줘"}],
        "tools": [_PC_TOOL],
    })
    assert response.status_code == 200, response.text
    assert "event: tool_call" in response.text

    await drain()
    assert len(written) == 1
    record = written[0]
    assert record.protocol == "native"
    assert record.attempts[0].protocol == "native"
    assert record.outcome == "success"
    assert record.finish_reason == "tool_calls"
    assert record.token_source == "measured"
    assert (record.prompt_tokens, record.completion_tokens, record.total_tokens) == (
        120, 9, 169,
    )
    # The thinking count is stored as the provider reported it, never folded
    # into the answer count by arithmetic.
    assert record.reasoning_tokens == 40
    assert record.attempts[0].reasoning_tokens == 40
    # A completed tool call is visible output, so TTFT is measurable on this lane.
    assert record.ttft_ms is not None and record.ttft_ms >= 0


@pytest.mark.asyncio
async def test_a_text_stream_keeps_the_compatible_wire_it_used(monkeypatch):
    written = _capture_stream_lane(monkeypatch)

    def frame(payload):
        return ("data: " + json.dumps(payload) + "\n\n").encode()

    sse = b"".join([
        frame({"id": "up_1", "model": _GOOGLE_UPSTREAM_MODEL, "choices": [
            {"index": 0, "delta": {"content": "답"}, "finish_reason": None}]}),
        frame({"id": "up_1", "model": _GOOGLE_UPSTREAM_MODEL, "choices": [
            {"index": 0, "delta": {}, "finish_reason": "stop"}]}),
        b"data: [DONE]\n\n",
    ])

    response = _stream_record(sse, {
        "model": _GOOGLE_TOOL_MODEL, "stream": True,
        "messages": [{"role": "user", "content": "한 마디만"}],
    })
    assert response.status_code == 200, response.text

    await drain()
    assert len(written) == 1
    record = written[0]
    assert record.protocol == compatible_wire()
    assert record.reasoning_tokens is None
