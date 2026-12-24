"""0단계: PC 실행 허가를 기기 소유(연결 기록) 하나로 맞춘다.

정호형(adopt 링크 1개·맵 0행·선택 없음) 도구 실행과 백틱 dispatch,
Claw 컴포저의 device_id 보충, 타 계정·상태 경계·다중 링크·phone·루트 경계·
저장소 조회 실패 fail-closed·레거시 맵 회귀·ORACLE_MESH_LEGACY_MAP_LANE off를
실제 lane/ dispatch 모듈로 확인한다.
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from app import chat_pc_command as chat_cmd
from app import chat_pc_drive as drive
from app import oracle_mesh_dispatch as mesh_dispatch
from app import oracle_mesh_pc_paths as mesh_paths
from app import oracle_mesh_read_return_routes as mesh_routes
from app import pc_helper_update_routes as helper_routes
from app import pc_owner_link as owner_links
from app import pc_work_context as pc_context
from app.claw_general_pc_intent import _DRIVE_LIST_QUERY, _natural_pc_query_command
from app.mcp_gateway_shell import build_pc_shell_user_material
from app.oracle_mesh_result_projection import _command_echo
from app.orchestration_bridge import B62EngineOrchestrationBridge

TIMEOUT_SECONDS = 30  # tier-limit-keep: 4 시험 한 번이 끝나는 조건(제한 시간)

OWNER = "usr_" + "a" * 32
OTHER = "usr_" + "b" * 32
NODE = "k0pVCZx5VqYn8P9FW23CaqTNZWHGSlLASVKF1tqJTPRjRGBOhcTfgZbmfi$D62t1"
NODE_B = "k0pVCZx5VqYn8P9FW23CaqTNZWHGSlLASVKF1tqJTPRjRGBOhcTfgZbmfi$D62t2"
WORKSPACE = "ws-261221"
CONVERSATION = "chat_" + "c" * 32
ROOTS = [{"root_ref": None, "label": "C", "path": "C:/approved", "state": "active"},
         {"root_ref": None, "label": "D", "path": "D:/work", "state": "active"}]


def _run(coro): return asyncio.run(asyncio.wait_for(coro, TIMEOUT_SECONDS))


def _link(node=NODE, **overrides):
    row = {
        "link_id": "link-261221", "user_id": OWNER, "mesh_node_id": node,
        "label": "시험PC", "state": "active", "paused_at": None,
        "device_kind": "pc", "roots": ROOTS, "managed_at": None,
        "pairing_code_id": None,
    }
    row.update(overrides)
    return row


class _Pairing:
    def __init__(self, links=None, *, error=None, owner_filter=True):
        self.links, self.error, self.owner_filter, self.asked = list(links or []), error, owner_filter, []

    async def links_for_owner(self, *, user_id):
        self.asked.append(("links", user_id))
        if self.error is not None:
            raise self.error
        return [r for r in self.links if not self.owner_filter or r.get("user_id") == user_id]

    async def list_helper_update_preferences(self, *, user_id):
        self.asked.append(("prefs", user_id))
        if self.error is not None:
            raise self.error
        return [r for r in self.links if r.get("user_id") == user_id]


class _MapSource:
    configured = True
    execution_mode = "mesh"

    def __init__(self, rows=None):
        self._rows = list(rows or [])

    def command_target_matches(self, *, account_ref, device_id=None, require_command_exec=True):
        return [row for row in self._rows
                if (not require_command_exec or row.get("command_exec") is True)
                and row.get("account_ref") == account_ref
                and (device_id is None or row.get("device_id") in (device_id, None)
                     or row.get("node_ref") == device_id)]

    def command_target(self, *, account_ref, device_id=None, require_command_exec=True):
        matches = self.command_target_matches(
            account_ref=account_ref, device_id=device_id, require_command_exec=require_command_exec)
        return dict(matches[0]) if len(matches) == 1 else None

    def mesh_node_ref_for_device(self, *, device_id):
        return None


class _Identity:
    async def resolve_connector_owner_scope(self, *, session_id):
        return {"account_ref": "acct-scope", "workspace_ref": WORKSPACE}


def _map_row(**overrides):
    row = {"account_ref": OWNER, "device_id": NODE, "node_ref": NODE,
           "root_ref": "root", "path_relative": "notes.txt",
           "file_path": "C:/approved/notes.txt", "command_exec": True}
    row.update(overrides)
    return row


def _grant_request(*, links=None, rows=None, error=None, owner_filter=True, legacy_map=None):
    state = SimpleNamespace(
        pc_device_pairing_store=_Pairing(links, error=error, owner_filter=owner_filter),
        oracle_mesh_return_source=_MapSource(rows), control_plane_identity_authority=_Identity(),
        oracle_mesh_legacy_map_lane=True if legacy_map is None else legacy_map,
    )
    return SimpleNamespace(app=SimpleNamespace(state=state))


def _grant(request, *, device=NODE, owner=OWNER, reason=None):
    return _run(drive._check_mesh_grant(
        request, SimpleNamespace(session_id="sess-1", tenant_id=WORKSPACE),
        device_id=device, owner_ref=owner, denied_reason=reason,
    ))


# --- 공통 해석기 ------------------------------------------------------------

def test_resolver_requires_explicit_owner_active_pc_and_single_target():
    pick = owner_links.select_owner_pc_link
    assert pick([_link()], owner_id=OWNER).resolved is True
    assert pick([_link(user_id=OTHER)], owner_id=OWNER).status == owner_links.LINK_STATUS_ABSENT
    assert pick([_link(state="paused")], owner_id=OWNER).resolved is False
    assert pick([_link(paused_at="2026-12-21T00:00:00Z")], owner_id=OWNER).resolved is False
    assert pick([_link(superseded_at="2026-12-21T00:00:00Z")], owner_id=OWNER).resolved is False
    assert pick([_link(device_kind="phone")], owner_id=OWNER).resolved is False
    pair = [_link(), _link(NODE_B, link_id="link-2")]
    assert pick(pair, owner_id=OWNER).status == owner_links.LINK_STATUS_AMBIGUOUS
    exact = pick(pair, owner_id=OWNER, device_id=NODE_B)
    assert exact.resolved and exact.link["mesh_node_id"] == NODE_B


def test_resolver_store_failure_is_unavailable_and_grant_fails_closed():
    request = _grant_request(links=[_link()], error=RuntimeError("store down"))
    reason = []
    assert _grant(request, device=None, reason=reason) is False
    assert reason == ["mesh_owner_link_lookup_failed"]
    resolved = _run(owner_links.resolve_owner_pc_link(request, owner_id=OWNER, device_id=None))
    assert resolved.status == owner_links.LINK_STATUS_UNAVAILABLE


def test_adopt_single_link_empty_map_no_selection_grants_without_device():
    request = _grant_request(links=[_link()], rows=[])
    assert _grant(request, device=None) is True
    assert _grant(_grant_request(links=[_link()], rows=[], legacy_map=False), device=None) is True


def test_paused_revoked_superseded_phone_and_other_owner_are_refused():
    for bad in (
        _link(state="paused"),
        _link(state="revoked"),
        _link(paused_at="2026-12-21T00:00:00Z"),
        _link(superseded_at="2026-12-21T00:00:00Z"),
        _link(device_kind="phone"),
    ):
        assert _grant(_grant_request(links=[bad], rows=[]), device=None) is False
    # A store that wrongly returns another owner's link still cannot pass the
    # explicit owner_id check in the shared resolver.
    other = _grant_request(links=[_link(user_id=OTHER)], rows=[], owner_filter=False)
    assert _grant(other, device=None) is False
    # Multiple links without a selection are not guessed; an exact one works.
    two = _grant_request(links=[_link(), _link(NODE_B, link_id="link-2")], rows=[])
    assert _grant(two, device=None) is False
    assert _grant(two, device=NODE_B) is True
    assert _grant(two, device="node/not-mine") is False


def test_presence_and_helper_ready_alone_never_grant():
    request = _grant_request(links=[], rows=[])
    request.app.state.mesh_device_presence_store = SimpleNamespace(
        load=lambda *, device_id: {"device_id": device_id, "connected": True, "source": "mesh"},
    )
    assert _grant(request, device=NODE) is False
    assert _grant(request, device=None) is False


def test_linkless_map_account_still_uses_legacy_map_with_owner_links():
    mapped = _grant_request(links=[], rows=[_map_row()])
    # Legacy map fallback without a request device is unchanged; a named
    # device still has to be an active link of that owner.
    assert _grant(mapped, device=None) is True
    assert _grant(mapped, device=NODE) is False
    both = _grant_request(links=[_link()], rows=[_map_row()], error=RuntimeError("no"))
    assert _grant(both, device=NODE) is False


# --- 스트림 문맥 · 실행 레인 -------------------------------------------------

def _ready_context(execution=NODE):
    return pc_context.PcWorkContext(
        broker_status="no_device", devices=(),
        execution=pc_context.PcExecutionTarget(status="ready", device_id=execution),
        mapping="unmapped", selected_device_id=None,
        saved_selection_status=pc_context.SAVED_SELECTION_NONE,
    )


def _stream_context(monkeypatch, *, links, rows=None, error=None, execution=NODE):
    state = SimpleNamespace(
        pc_device_pairing_store=_Pairing(links, error=error),
        oracle_mesh_return_source=_MapSource(rows),
        control_plane_identity_authority=_Identity(),
        oracle_mesh_legacy_map_lane=True,
    )
    request = SimpleNamespace(app=SimpleNamespace(state=state), state=SimpleNamespace(), cookies={})

    async def owner(req, uid):
        return SimpleNamespace(session_id="sess-1", tenant_id=WORKSPACE), "sub-1", WORKSPACE

    async def selection(req, *, owner_id, workspace_id):
        return pc_context.SavedDeviceSelection(status=pc_context.SAVED_SELECTION_NONE)

    async def targets(req, uid):
        return list(links)

    async def context(req, **kwargs):
        return _ready_context(execution)

    monkeypatch.setattr(drive, "_resolve_chat_owner", owner)
    monkeypatch.setattr(pc_context, "read_saved_device_selection", selection)
    monkeypatch.setattr(pc_context, "linked_pc_targets", targets)
    monkeypatch.setattr(pc_context, "resolve_pc_work_context", context)
    result = _run(drive.resolve_chat_pc_stream_context(
        request, uid=OWNER, requested_device_id=None,
        user_text="내 PC의 파일 목록 보여줘",
    ))
    return result, getattr(request.state, "pc_lane_closed", None)


def test_stream_context_offers_link_scopes_and_closes_for_bad_links(monkeypatch):
    result, closed = _stream_context(monkeypatch, links=[_link()], rows=[])
    assert closed is None and result is not None
    assert result["pc_tools"]["device_id"] == NODE
    assert set(result["pc_tools"]["allowed_scopes"]) == {
        "query_drives", "browser", "files_list", "files",
    }
    for bad in (
        _link(device_kind="phone"),
        _link(state="paused"),
        _link(state="revoked"),
        _link(user_id=OTHER),
    ):
        result, closed = _stream_context(monkeypatch, links=[bad], rows=[])
        assert result is None and closed == drive.PC_LANE_MESH_GRANT_UNAVAILABLE
    result, closed = _stream_context(
        monkeypatch, links=[_link()], rows=[], error=RuntimeError("store down"),
    )
    assert result is None and closed == drive.PC_LANE_AUTHORITY_UNREADABLE


class _Bridge(B62EngineOrchestrationBridge):
    def __init__(self):
        super().__init__(client=object(), store=object())
        self.requests = []

    async def start(self, **fields):
        self.requests.append(fields)
        return SimpleNamespace(answer="ok")


class _LaneStore:
    def __init__(self): self.staged, self.saved = [], []

    async def record_chat_pc_drive_run(self, **fields):
        self.staged.append(fields)
        return CONVERSATION


def _lane(monkeypatch, *, links, rows=None, error=None, device_id=None):
    bridge = _Bridge()
    store = _LaneStore()
    state = SimpleNamespace(
        pc_device_pairing_store=_Pairing(links, error=error),
        oracle_mesh_return_source=_MapSource(rows),
        control_plane_identity_authority=_Identity(),
        orchestration_bridge=bridge,
        history_store=store,
        oracle_mesh_legacy_map_lane=True,
    )
    request = SimpleNamespace(app=SimpleNamespace(state=state), cookies={}, state=SimpleNamespace())

    async def owner(req, uid):
        return SimpleNamespace(session_id="sess-1", tenant_id=WORKSPACE), "sub-1", WORKSPACE

    async def selection(req, *, owner_id, workspace_id):
        return pc_context.SavedDeviceSelection(status=pc_context.SAVED_SELECTION_NONE)

    async def targets(req, uid):
        return list(links)

    async def context(req, **kwargs):
        return _ready_context(NODE)

    async def always_true(*args, **kwargs):
        return True

    async def save_pair(*args, **kwargs):
        store.saved.append(kwargs)
        return CONVERSATION

    monkeypatch.setattr(drive, "auth_ready", lambda req: True)
    monkeypatch.setattr(drive, "current_user_id", lambda req: OWNER)
    monkeypatch.setattr(drive, "_resolve_chat_owner", owner)
    monkeypatch.setattr(drive, "_append_lane_answer", always_true)
    monkeypatch.setattr(drive, "_save_pair", save_pair)
    monkeypatch.setattr(pc_context, "read_saved_device_selection", selection)
    monkeypatch.setattr(pc_context, "linked_pc_targets", targets)
    monkeypatch.setattr(pc_context, "resolve_pc_work_context", context)
    monkeypatch.setattr(pc_context, "render_pc_work_context", lambda ctx: "pc context")
    result = _run(drive.execute_chat_pc_drive_lane(
        request, user_text="내 PC 파일 목록", skill=SimpleNamespace(id="auto"),
        model_id="m", conversation_id=None, device_id=device_id,
        selected_tool="files_list",
    ))
    return result, bridge, store


def test_execute_lane_passes_single_link_without_request_device(monkeypatch):
    result, bridge, store = _lane(monkeypatch, links=[_link()], rows=[])
    assert result == ("ok", CONVERSATION)
    assert bridge.requests[0]["tool_arguments"] == {"files_list": {"device_id": NODE}}
    assert store.saved == []


def test_execute_lane_refuses_bad_link_and_store_failure(monkeypatch):
    for kwargs in (
        {"links": [_link(device_kind="phone")], "rows": []},
        {"links": [_link(user_id=OTHER)], "rows": [], "error": None},
        {"links": [_link()], "rows": [], "error": RuntimeError("store down")},
    ):
        result, bridge, store = _lane(monkeypatch, **kwargs)
        assert bridge.requests == []
        assert result is not None and result[0].startswith("검증된 PC 연결을 확인하지 못해")
        assert store.saved and store.saved[-1]["answer"] == result[0]


# --- 백틱 · Claw 컴포저 ------------------------------------------------------

class _DispatchStore:
    def __init__(self): self.rows, self.runs = {}, {}

    async def begin_chat_stream_turn(self, **fields):
        return CONVERSATION

    async def record_claw_run(self, **fields):
        self.runs[fields["run_id"]] = {**fields, "conversation_id": CONVERSATION, "status": "waiting"}
        return True

    async def update_claw_run_status(self, uid, run_id, status): return True

    async def get_claw_run(self, user_id, run_id):
        if user_id != OWNER:
            return None
        return dict(self.runs.get(run_id) or {})

    async def get_local_task_correlation(self, user_id, run_id):
        return None

    async def create_oracle_mesh_dispatch(self, **fields):
        dispatch_id = "dsp_" + str(len(self.rows) + 1)
        row = {**fields, "dispatch_id": dispatch_id, "state": "pending"}
        self.rows[dispatch_id] = row
        return dict(row)


def _dispatch_env(monkeypatch, *, links, rows=None, legacy_map=True):
    store = _DispatchStore()
    state = SimpleNamespace(
        oracle_mesh_return_source=_MapSource(rows), control_plane_identity_authority=_Identity(),
        pc_device_pairing_store=_Pairing(links), history_store=store,
        oracle_mesh_legacy_map_lane=legacy_map,
    )
    request = SimpleNamespace(
        app=SimpleNamespace(state=state), state=SimpleNamespace(),
        headers={}, cookies={},
    )
    session = SimpleNamespace(session_id="sess-1", tenant_id=WORKSPACE)

    async def verified(req):
        return session, None

    async def workspace(req, uid):
        return WORKSPACE

    async def scope(req, **kwargs):
        return "acct-scope", WORKSPACE, False

    async def update_denial(*args, **kwargs):
        return None

    monkeypatch.setattr(mesh_dispatch, "_verified_owner_request", verified)
    monkeypatch.setattr(mesh_dispatch, "current_user_id", lambda req: OWNER)
    monkeypatch.setattr(mesh_dispatch, "_resolve_memory_workspace", workspace)
    monkeypatch.setattr(mesh_dispatch, "_command_owner_scope", scope)
    monkeypatch.setattr(helper_routes, "command_update_denial", update_denial)
    return request, store


def _chat_command(request, store, *, device_id=NODE):
    return _run(chat_cmd.dispatch_chat_pc_command(
        request, uid=OWNER, raw={}, user_text="내 PC에서 `Get-Date` 실행해",
        command="Get-Date", conversation_id=None, store=store,
        pc_context={
            "pc_tools": {"device_id": device_id, "allowed_scopes": ["query_drives"]},
            "subject_id": "sub-1", "workspace_id": WORKSPACE,
        },
    ))


def test_backtick_owner_link_dispatches_user_mode_one(monkeypatch):
    request, store = _dispatch_env(monkeypatch, links=[_link()], rows=[], legacy_map=False)
    response = _chat_command(request, store)
    assert response.status_code == 200
    row = next(iter(store.rows.values()))
    assert row["user_mode"] is True
    assert row["node_ref"] == NODE and row["device_id"] == NODE
    # A user-session helper accepts only the canonical JSON material.
    material = json.loads(row["command_text"])
    assert set(material) == {"shell", "command", "cwd", "timeout_seconds", "distro"}
    assert material["command"] == "Get-Date"


def test_backtick_legacy_map_account_keeps_user_mode_default(monkeypatch):
    request, store = _dispatch_env(monkeypatch, links=[_link()], rows=[_map_row()])
    response = _chat_command(request, store)
    assert response.status_code == 200
    row = next(iter(store.rows.values()))
    assert row["user_mode"] is False
    assert row["node_ref"] == NODE
    assert row["command_text"] == "Get-Date"


# --- 관리자 권한이 필요 없는 질의는 사용자 권한으로 ---------------------------

def _ask(request, store, command):
    return _run(chat_cmd.dispatch_chat_pc_command(
        request, uid=OWNER, raw={}, user_text="내 PC 확인", command=command, conversation_id=None, store=store,
        pc_context={"pc_tools": {"device_id": None}, "subject_id": "sub-1", "workspace_id": WORKSPACE}))


def test_the_pc_name_of_a_legacy_map_account_is_asked_as_the_signed_in_user(monkeypatch):
    request, store = _dispatch_env(monkeypatch, links=[_link()], rows=[_map_row()])
    assert _ask(request, store, "hostname.exe").status_code == 200
    (row,) = store.rows.values()
    assert (row["user_mode"], row["read_only"], row["node_ref"], row["device_id"]) == (True, True, NODE, NODE)
    assert json.loads(row["command_text"]) == {
        "shell": "powershell", "command": "hostname.exe", "cwd": None, "timeout_seconds": 0, "distro": None}


def test_with_two_linked_pcs_and_none_chosen_the_pc_name_is_asked_as_before(monkeypatch):
    request, store = _dispatch_env(monkeypatch, links=[_link(), _link(NODE_B)], rows=[_map_row()])
    assert _ask(request, store, "hostname.exe").status_code == 200
    (row,) = store.rows.values()
    assert (row["user_mode"], row["command_text"], row["read_only"]) == (False, "hostname.exe", True)


def test_without_a_linked_pc_nothing_is_sent_as_before(monkeypatch):
    request, store = _dispatch_env(monkeypatch, links=[], rows=[_map_row()])
    assert _ask(request, store, "hostname.exe").status_code == 502 and store.rows == {}


@pytest.mark.parametrize("command", [
    _DRIVE_LIST_QUERY, _natural_pc_query_command("데이터베이스"), "hostname", "hostname.exe; whoami", "whoami"])
def test_what_system_may_answer_differently_stays_as_it_was(monkeypatch, command):
    request, store = _dispatch_env(monkeypatch, links=[_link()], rows=[_map_row()])
    assert _ask(request, store, command).status_code == 200
    (row,) = store.rows.values()
    assert (row["user_mode"], row["command_text"]) == (False, command)


@pytest.mark.parametrize("sent,shown", [
    (build_pc_shell_user_material({"command": "Get-Date; '가'"}), "Get-Date; '가'"),
    ("Get-Date", "Get-Date"), ("{ 1 }", "{ 1 }"), ("{}", "{}"), ('{"command":"x"}', '{"command":"x"}'),
    *[(text, text) for text in (
        build_pc_shell_user_material({"command": "dir", "shell": "cmd"}),
        build_pc_shell_user_material({"command": "dir", "cwd": "C:/work"}))],
])
def test_a_result_names_the_command_and_not_the_request_around_it(sent, shown):
    assert _command_echo({"command_text": sent}) == shown


def test_a_refused_user_command_is_not_sent_again_as_system(monkeypatch):
    request, store = _dispatch_env(monkeypatch, links=[_link()], rows=[_map_row()])
    asked = []

    async def refuse(**fields):
        asked.append(fields["user_mode"])
        raise RuntimeError("the queue did not answer")

    store.create_oracle_mesh_dispatch = refuse
    assert _ask(request, store, "hostname.exe").status_code == 502
    assert asked == [True] and store.rows == {}


# --- 승인 폴더 · ORACLE_MESH_LEGACY_MAP_LANE off ---------------------------

def test_link_roots_are_authoritative_and_outside_path_is_refused():
    link_roots = [{"root_ref": None, "label": "승인", "path": "C:/approved", "state": "active"}]
    source = _MapSource([_map_row(file_path="Z:/map-root/leak.txt")])
    state = SimpleNamespace(
        oracle_mesh_return_source=source,
        control_plane_identity_authority=_Identity(),
        pc_device_pairing_store=_Pairing([_link(roots=link_roots)]),
    )
    request = SimpleNamespace(app=SimpleNamespace(state=state))

    async def resolve():
        return await mesh_routes._engine_pc_files_target(
            request, session=SimpleNamespace(session_id="sess-1", tenant_id=WORKSPACE),
            selected_device_id=NODE, user_id=OWNER,
        )

    target, error = _run(resolve())
    assert error is None and target["authorized"] is True
    assert target["target"]["node_ref"] == NODE
    assert target["roots"] == link_roots
    assert mesh_paths._pc_files_pick_root(link_roots, "D:/outside/secret.txt") is None
    assert mesh_paths._pc_files_pick_root(link_roots, "C:/approved/../secret.txt") is None
    assert mesh_paths._pc_files_pick_root(link_roots, "C:/approved/report.txt") == (
        "C:/approved", "report.txt",
    )
