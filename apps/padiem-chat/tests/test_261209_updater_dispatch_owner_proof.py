"""#9531/#9496: 업데이터 갱신 대상 확인이 소유자 결속 링크만으로 통과한다.

`_check_mesh_grant` 는 "이 PC에 대한 소유자 결속 활성 링크" 하나로 충분하다고
문서에 적혀 있지만, 그 분기는 `owner_ref` 가 있을 때만 열린다. `_dispatch_target`
은 이 값을 넘기지 않아, 배포 소유권 맵에 행이 없는(링크로만 등록된) 관리 PC는
모든 파일·갱신 명령에서 `oracle_mesh_device_unverified`(403)로 거절됐다.

이 시험은 실제 `_check_mesh_grant` 로

* 소유자 결속 링크만 있는 PC가 `owner_ref` 로는 통과하고, 없이는 거절되는 것,
* `_dispatch_target` 이 `owner_ref` 를 줄 때만 그 증거를 넘기는 것(기존 호출은 그대로),
* 갱신 실행이 그 증거를 넘겨 `queued` 가 되는 것,
* 소유자 링크가 아닌 PC는 여전히 `failed / dispatch_denied` 로 거절되는 것,
* 증거를 넘기지 않게 되돌린 변형을 잡는 것

을 고정한다.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from starlette.responses import JSONResponse

from app import pc_helper_registration_routes as routes
from app import pc_file_exchange_routes as files
from app.chat_pc_drive import _check_mesh_grant
from app.oracle_mesh_read_return_routes import EXECUTION_MODE_MESH

PC = "node/example/one-managed-pc"
OTHER_PC = "node/example/another-pc"
LINK = "link-one-managed-pc"
UID = "owner-fixture"
WORKSPACE = "workspace-fixture"


class _Source:
    """The deployment's Mesh source: configured, with no ownership-map row for this PC."""

    configured = True
    execution_mode = EXECUTION_MODE_MESH

    def command_target(self, *, account_ref, device_id=None):
        return None

    def command_target_matches(self, *, account_ref, device_id=None):
        return []


class _Pairing:
    def __init__(self, links):
        self.links = links

    async def links_for_owner(self, *, user_id):
        return [row for row in self.links if row.get("user_id") == user_id]


class _Identity:
    async def resolve_connector_owner_scope(self, *, session_id):
        return {"account_ref": "account-fixture", "workspace_ref": WORKSPACE}


def _request(*, links=None, identity=None):
    state = SimpleNamespace(
        oracle_mesh_return_source=_Source(),
        pc_device_pairing_store=_Pairing(links if links is not None else [
            {"mesh_node_id": PC, "link_id": LINK, "state": "active", "user_id": UID,
             "roots": ["C:/fixture/folder"]},
        ]),
        control_plane_identity_authority=_Identity() if identity is None else identity,
    )
    return SimpleNamespace(app=SimpleNamespace(state=state))


def _session():
    return SimpleNamespace(session_id="session-fixture", tenant_id=WORKSPACE)


def test_the_owner_link_alone_proves_the_grant_only_when_it_is_handed_on():
    session = _session()
    assert asyncio.run(_check_mesh_grant(_request(), session, device_id=PC)) is False
    assert asyncio.run(_check_mesh_grant(_request(), session, device_id=PC, owner_ref=UID)) is True
    # A link that is not this owner's stays refused, with or without the proof.
    other = _request(links=[{"mesh_node_id": PC, "link_id": LINK, "state": "active", "user_id": "else"}])
    assert asyncio.run(_check_mesh_grant(other, session, device_id=PC, owner_ref=UID)) is False
    # And a device this owner never linked is refused too.
    assert asyncio.run(_check_mesh_grant(_request(), session, device_id=OTHER_PC, owner_ref=UID)) is False


def test_dispatch_target_hands_the_proof_on_only_when_given(monkeypatch):
    seen = []

    async def check(request, session, *, device_id=None, owner_ref=None):
        seen.append({"device_id": device_id, "owner_ref": owner_ref})
        return True

    async def target(request, *, session, selected_device_id, user_id):
        return {"authorized": True, "target": {"node_ref": PC, "device_id": PC, "link_id": LINK}}, None

    monkeypatch.setattr(files, "_check_mesh_grant", check)
    monkeypatch.setattr(files, "_engine_pc_files_target", target)
    request, link = _request(), {"mesh_node_id": PC, "link_id": LINK}
    got, denial = asyncio.run(files._dispatch_target(request, session=_session(), uid=UID, link=link))
    assert denial is None and got["node_ref"] == PC
    assert seen == [{"device_id": PC, "owner_ref": None}]
    got, denial = asyncio.run(files._dispatch_target(
        request, session=_session(), uid=UID, link=link, owner_ref=UID))
    assert denial is None and got["node_ref"] == PC
    assert seen[-1] == {"device_id": PC, "owner_ref": UID}


class _Store:
    def __init__(self):
        self.reserved = []
        self.recorded = []

    async def reserve_updater_registration(self, **kwargs):
        self.reserved.append(kwargs)
        return True

    async def record_updater_registration(self, **kwargs):
        self.recorded.append(kwargs)
        return True


def _execute(monkeypatch, *, store, request=None):
    """Run the real `_execute` and return its verdict (plus the dispatch calls)."""
    sent = []

    async def allowed(request, *, uid, device_id):
        return True

    async def stage(request, *, uid, workspace_id, note):
        return ("run-fixture", "conversation-fixture")

    async def dispatch(request, **kwargs):
        sent.append(kwargs)
        return JSONResponse({"dispatch": {"dispatch_id": "dsp_fixture",
                                          "device_id": kwargs["wire"]["device_id"],
                                          "user_mode": False}})

    monkeypatch.setattr(routes, "_pc_system_mode_allowed", allowed)
    monkeypatch.setattr(routes, "_stage_run", stage)
    monkeypatch.setattr(routes, "dispatch_oracle_mesh_command_intent", dispatch)
    request = request if request is not None else _request()
    request.app.state.mesh_device_drive_store = store
    verdict = asyncio.run(routes._execute(
        request, owner=(_session(), UID, WORKSPACE), device=PC,
        link={"mesh_node_id": PC, "link_id": LINK},
        plan={"action": "refresh", "reason": "source_changed"}, now=None))
    return verdict, sent


def test_execution_queues_a_link_only_managed_pc(monkeypatch):
    store = _Store()
    verdict, sent = _execute(monkeypatch, store=store)
    assert verdict == {"action": "queued", "reason": "awaiting_receipt"}
    assert len(sent) == 1 and store.reserved and store.reserved[0]["device_id"] == PC


def test_execution_still_refuses_a_pc_this_owner_did_not_link(monkeypatch):
    store = _Store()
    request = _request(links=[{"mesh_node_id": PC, "link_id": LINK, "state": "active", "user_id": "else"}])
    verdict, sent = _execute(monkeypatch, store=store, request=request)
    assert verdict == {"action": "failed", "reason": "dispatch_denied"}
    assert store.reserved == [] and sent == []


def test_a_refusal_logs_its_status_and_closed_code(monkeypatch, caplog):
    """운영에서 403인지 503인지, 어떤 검사였는지 로그 한 줄로 남는다."""
    store = _Store()
    request = _request(links=[{"mesh_node_id": PC, "link_id": LINK, "state": "active", "user_id": "else"}])
    verdict, sent = _execute(monkeypatch, store=store, request=request)
    assert verdict == {"action": "failed", "reason": "dispatch_denied"} and sent == []
    lines = [r.getMessage() for r in caplog.records if "pc_updater_dispatch_denied" in r.getMessage()]
    assert lines and "status=403" in lines[-1] and "oracle_mesh_device_unverified" in lines[-1]
    # A deployment that cannot answer the directory is 503, not a 403 target refusal.
    store = _Store()
    verdict, sent = _execute(monkeypatch, store=store, request=_request(identity=SimpleNamespace()))
    assert verdict == {"action": "failed", "reason": "dispatch_denied"} and sent == []
    lines = [r.getMessage() for r in caplog.records if "pc_updater_dispatch_denied" in r.getMessage()]
    assert "status=503" in lines[-1] and "oracle_mesh_unconfigured" in lines[-1]


def test_dropping_the_owner_proof_again_is_caught(monkeypatch):
    """변이: 예전처럼 증거를 넘기지 않으면 링크만 있는 PC가 다시 거절된다."""

    async def old_target(request, *, session, uid, link, owner_ref=None):
        if not await _check_mesh_grant(request, session, device_id=link["mesh_node_id"]):
            return None, JSONResponse({"error": {"code": "oracle_mesh_device_unverified"}}, 403)
        return {"node_ref": link["mesh_node_id"], "device_id": link["mesh_node_id"]}, None

    monkeypatch.setattr(routes, "_dispatch_target", old_target)
    store = _Store()
    verdict, sent = _execute(monkeypatch, store=store)
    assert verdict == {"action": "failed", "reason": "dispatch_denied"}
    assert sent == [] and store.reserved == []
