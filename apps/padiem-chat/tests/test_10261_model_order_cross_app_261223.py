"""#10261 Cross-app: Chat's admin model-order routes against the real model server.

The admin screen's order read, save and revert reach the model server only
through Chat's admin relay. Earlier every fixture returned the order document
directly, so a wrong model-server path (and any mismatch between the relay's
answer check and the real server's document) passed the suite while production
answered 502.

These tests run the model server's own ASGI app on a temporary 127.0.0.1 port
(temporary synthetic registry, synthetic proof secret) and drive the real Chat
app's admin routes over the same signed caller proof. The flow covers read,
save, re-read, temporarily disabling a model, a two-window version conflict
(409), revert, and a recovery save over a corrupt order file. The answer path
Chat uses when replying (the compact effective-order read) must show the saved
order immediately. Every model, provider and identity here is synthetic.
"""
from __future__ import annotations

import asyncio

import httpx
import pytest

from _support.model_order_real_backend import (
    ALPHA,
    BETA,
    GAMMA,
    ChatAdminApp,
    PlatformServer,
    expect_status,
    proof_headers,
)

ORDER = "/api/admin/model-admin/model-order"
REVERT = ORDER + "/revert"
VIEW_KEYS = {"ok", "version", "updated_at", "status", "reason", "stored",
             "effective", "defaults", "history", "skipped"}


def _grade(order, disabled=(), image_order=()):
    return {"order": list(order), "disabled": list(disabled), "image_order": list(image_order)}


@pytest.fixture
def model_server(tmp_path):
    server = PlatformServer(tmp_path).start()
    try:
        yield server
    finally:
        server.stop()


def test_real_model_server_flow_through_chat_admin_routes(model_server):
    chat = ChatAdminApp(model_server.base)

    # 1) read: the Chat answer is the model server's document, field for field
    direct = httpx.get(model_server.base + "/api/pilot/v1/admin/model-order",
                       headers=proof_headers(b""), timeout=10)
    expect_status(direct, 200, model_server, what="model server GET /api/pilot/v1/admin/model-order")
    read = chat.call("GET", ORDER)
    expect_status(read, 200, model_server, what="Chat admin GET model-order")
    body = read.json()
    assert set(body) == VIEW_KEYS
    assert body == direct.json()
    assert body["ok"] is True and body["status"] == "registry" and body["version"] == 0
    assert body["stored"] == {} and body["history"] == [] and body["skipped"] == []
    assert body["effective"] == body["defaults"]
    assert set(body["defaults"]) == {"free", "plus", "pro", "max", "admin"}
    assert "image_order" in body["defaults"]["free"]

    # 2) save a reordered roster
    saved = chat.call("POST", ORDER, {
        "expected_version": 0,
        "grades": {"free": _grade([BETA, ALPHA], image_order=[GAMMA])},
    })
    expect_status(saved, 200, model_server, what="Chat admin POST model-order (save)")
    view = saved.json()
    assert view["version"] == 1 and view["status"] == "ok"
    assert view["stored"]["free"] == _grade([BETA, ALPHA], image_order=[GAMMA])
    assert view["effective"]["free"]["order"] == [BETA, ALPHA]
    assert model_server.order_file.exists()

    # 3) re-read after save
    again = chat.call("GET", ORDER)
    expect_status(again, 200, model_server, what="Chat admin GET model-order (re-read)")
    assert again.json()["version"] == 1
    assert again.json()["stored"]["free"]["order"] == [BETA, ALPHA]

    # 4) temporarily disable one model: it leaves the enabled roster, stays stored
    disabled = chat.call("POST", ORDER, {
        "expected_version": 1,
        "grades": {"free": _grade([BETA, ALPHA], [ALPHA], [GAMMA])},
    })
    expect_status(disabled, 200, model_server, what="Chat admin POST model-order (disable one)")
    assert disabled.json()["version"] == 2
    assert disabled.json()["effective"]["free"]["order"] == [BETA]
    assert disabled.json()["stored"]["free"]["disabled"] == [ALPHA]

    # 5) another window still holding version 1: the conflict comes back as 409
    conflict = chat.call("POST", ORDER, {
        "expected_version": 1,
        "grades": {"free": _grade([ALPHA, BETA])},
    })
    expect_status(conflict, 409, model_server, what="Chat admin POST model-order (stale version)")
    assert conflict.json() == {"ok": False, "error": {"code": "model_order_version_conflict"}}
    assert chat.call("GET", ORDER).json()["version"] == 2

    # bad body (unknown grade) and missing history keep their 400 / 404 codes
    bad = chat.call("POST", ORDER, {"expected_version": 2,
                                    "grades": {"unknown-grade": _grade([ALPHA])}})
    expect_status(bad, 400, model_server, what="Chat admin POST model-order (unknown grade)")
    assert bad.json()["error"]["code"] == "model_order_invalid_grade"
    missing = chat.call("POST", REVERT, {"expected_version": 2, "history_version": 99})
    expect_status(missing, 404, model_server, what="Chat admin POST model-order/revert (missing history)")
    assert missing.json()["error"]["code"] == "model_order_history_missing"

    # 6) revert to the version-1 snapshot saved in history
    reverted = chat.call("POST", REVERT, {"expected_version": 2, "history_version": 1})
    expect_status(reverted, 200, model_server, what="Chat admin POST model-order/revert")
    assert reverted.json()["version"] == 3
    assert reverted.json()["effective"]["free"]["order"] == [BETA, ALPHA]
    assert reverted.json()["stored"]["free"]["disabled"] == []
    assert [entry["version"] for entry in reverted.json()["history"]] == [1, 2]

    # 7) the answer path (the compact effective read) sees the saved order at once
    from app import tier_order_runtime

    tier_order_runtime.reset()
    try:
        orders = asyncio.run(tier_order_runtime.refresh_grade_orders(
            chat.app.state.b14_tier_order_source))
        assert orders is not None
        assert tier_order_runtime.cached_order("free") == (BETA, ALPHA)
        assert tier_order_runtime.cached_primary("free") == BETA
        assert tier_order_runtime.cached_primary("pro") == BETA
    finally:
        tier_order_runtime.reset()

    # 8) a corrupt order file: read reports it, and only a recovery save replaces it
    model_server.order_file.write_text("{not json", encoding="utf-8")
    broken = chat.call("GET", ORDER)
    expect_status(broken, 200, model_server, what="Chat admin GET model-order (corrupt file)")
    broken_view = broken.json()
    assert broken_view["status"] == "unreadable"
    assert broken_view["reason"] == "model_order_unreadable"
    assert broken_view["version"] == 0 and broken_view["stored"] == {}
    plain = chat.call("POST", ORDER, {"expected_version": 0, "grades": {"free": _grade([ALPHA, BETA])}})
    expect_status(plain, 503, model_server, what="Chat admin POST model-order (corrupt file, no recover)")
    assert plain.json()["error"]["code"] == "model_order_unreadable"
    recovered = chat.call("POST", ORDER, {
        "expected_version": 0, "recover": True,
        "grades": {"free": _grade([ALPHA, BETA], image_order=[GAMMA])},
    })
    expect_status(recovered, 200, model_server, what="Chat admin POST model-order (recover)")
    assert recovered.json()["status"] == "ok" and recovered.json()["version"] == 1
    assert recovered.json()["effective"]["free"]["order"] == [ALPHA, BETA]
    kept = list(model_server.work_dir.glob("b14_models.tier-order.json.corrupt-*"))
    assert kept, "the corrupt order file must be kept beside the new one"

    # 9) an oversized save is refused by the model server (413) and relayed as-is
    huge = chat.call("POST", ORDER, {
        "expected_version": 1,
        "grades": {"free": {"order": ["example-a/" + "x" * 9000] * 5, "disabled": [], "image_order": []}},
    })
    expect_status(huge, 413, model_server, what="Chat admin POST model-order (oversized)")
    assert huge.json()["error"]["code"] == "model_order_body_too_large"
    assert chat.call("GET", ORDER).json()["version"] == 1


def test_every_relayed_model_ops_path_exists_on_the_real_model_server(model_server):
    """Every path Chat is allowed to call must be a route of the real app."""
    from app import b14_model_ops_source as ops

    methods = {
        ops.REGISTRY_PATH: "GET",
        ops.AUDIT_PATH: "GET",
        ops.MODEL_ORDER_PATH: "GET",
        ops.PROBE_PATH: "POST",
        ops.MODEL_APPLY_PATH: "POST",
        ops.MODEL_RETIRE_PATH: "POST",
        ops.PROVIDER_APPLY_PATH: "POST",
        ops.CREDENTIAL_WRITE_PATH: "POST",
        ops.PROVIDER_REGISTER_PATH: "POST",
        ops.MODEL_ORDER_REVERT_PATH: "POST",
    }
    assert set(methods) == set(ops.ALLOWED_PATHS)
    assert ops.MODEL_ORDER_PATH == "/api/pilot/v1/admin/model-order"
    assert ops.MODEL_ORDER_REVERT_PATH == "/api/pilot/v1/admin/model-order/revert"

    missing = []
    for path, method in sorted(methods.items()):
        raw = b"" if method == "GET" else b"{}"
        headers = {"Accept": "application/json", **proof_headers(raw)}
        if method == "GET":
            response = httpx.get(model_server.base + path, headers=headers, timeout=10)
        else:
            response = httpx.post(model_server.base + path, content=raw, timeout=10,
                                  headers={"Content-Type": "application/json", **headers})
        try:
            payload = response.json()
        except Exception:
            payload = None
        # Starlette's unknown-path answer is a plain 404 with no JSON error
        # code; a domain refusal (e.g. model_not_registered) is JSON and exists.
        unknown_route = response.status_code == 405 or (
            response.status_code == 404 and not (isinstance(payload, dict) and "error" in payload)
        )
        if unknown_route:
            missing.append((method, path, response.status_code))
    assert missing == [], f"Chat calls model-server paths the app does not serve: {missing}"


def test_model_server_registry_is_not_readable_by_other_accounts(model_server):
    """The private registry loader refuses a document others can read on POSIX.

    The temporary synthetic registry must therefore be owner-only (0600) on
    POSIX; a world-readable temp file made the real model server answer 503
    for the order read on Linux CI while the Windows run passed.
    """
    import os
    import stat

    mode = stat.S_IMODE(model_server.registry.stat().st_mode)
    assert os.name != "posix" or (mode & 0o007) == 0, oct(mode)


class _RecordingSource:
    def __init__(self, status=200, payload=None):
        self.status = status
        self.payload = payload if payload is not None else {
            "ok": True, "version": 4, "updated_at": None, "status": "ok", "reason": None,
            "stored": {}, "effective": {}, "defaults": {}, "history": [], "skipped": [],
        }
        self.calls: list[tuple[str, dict | None]] = []

    async def call(self, path, payload=None, *, before=None):
        self.calls.append((path, payload))
        return self.status, self.payload


def _recording_chat(source):
    chat = ChatAdminApp("http://127.0.0.1:9")
    chat.app.state.b14_model_ops_source = source
    return chat


def test_relay_forwards_actor_id_expected_version_and_recover():
    from app import b14_model_ops_source as ops

    source = _RecordingSource()
    chat = _recording_chat(source)
    grades = {"free": _grade([BETA, ALPHA], [ALPHA], [GAMMA])}
    assert chat.call("GET", ORDER).status_code == 200
    saved = chat.call("POST", ORDER, {"expected_version": 2, "grades": grades, "recover": True})
    assert saved.status_code == 200, saved.text
    assert saved.json()["version"] == 4
    reverted = chat.call("POST", REVERT, {"expected_version": 4, "history_version": 1})
    assert reverted.status_code == 200
    assert source.calls == [
        (ops.MODEL_ORDER_PATH, None),
        (ops.MODEL_ORDER_PATH, {"expected_version": 2, "grades": grades,
                                "recover": True, "actor_id": "usr_order_owner"}),
        (ops.MODEL_ORDER_REVERT_PATH, {"expected_version": 4, "history_version": 1,
                                       "actor_id": "usr_order_owner"}),
    ]


@pytest.mark.parametrize("status,code", [
    (400, "model_order_invalid_grade"),
    (404, "model_order_history_missing"),
    (409, "model_order_version_conflict"),
    (413, "model_order_body_too_large"),
    (503, "model_order_write_failed"),
    (503, "model_order_unreadable"),
])
def test_relay_passes_safe_statuses_and_codes_through_unchanged(status, code):
    source = _RecordingSource(status=status, payload={"ok": False, "error": {"code": code}})
    chat = _recording_chat(source)
    response = chat.call("POST", ORDER, {"expected_version": 0, "grades": {}})
    assert response.status_code == status
    assert response.json() == {"ok": False, "error": {"code": code}}


def test_relay_still_refuses_a_status_outside_the_safe_set():
    source = _RecordingSource(status=500, payload={"ok": False, "error": {"code": "model_order_write_failed"}})
    chat = _recording_chat(source)
    response = chat.call("POST", ORDER, {"expected_version": 0, "grades": {}})
    assert response.status_code == 502
    assert response.json()["error"]["code"] == "b14_model_ops_invalid_response"
