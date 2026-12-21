"""PC 연결 0단계 마무리 회귀 시험 (정호 5-3 재발 방지).

- 기기 주인 링크의 브라우저 문맥/실행이 레거시 맵 0행에서도 같은 링크를 쓴다.
- Engine 파일 문맥의 tools 는 서명된 실행 상한(ops)을 그대로 보여 준다.
- 실패한 PC 명령 run 도 저장된 검증 결과 본문이 있으면 대화에 돌려준다.
- 앞단 PC 실행 폴링은 그 실패 결과 본문을 보여 주되 완료로 바꾸지 않는다.
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

from _support import pc_read_dispatch as fixtures
from app import claw_pc_browser_routes as browser
from app import claw_routes
from app import oracle_mesh_engine_files as engine_files


OWNER = fixtures.OWNER
SUBJECT = fixtures.SUBJECT
RUN = fixtures.RUN
DEVICE = fixtures.DEVICE
WORKSPACE = fixtures.WORKSPACE


def _owner_link(**overrides):
    row = {
        "link_id": "link-owner-finish",
        "user_id": OWNER,
        "mesh_node_id": DEVICE,
        "label": "PWN-PC",
        "state": "active",
        "paused_at": None,
        "device_kind": "pc",
        "roots": [{
            "root_ref": "pcroot_owner_finish",
            "label": "C:",
            "path": "C:",
            "state": "active",
        }],
    }
    row.update(overrides)
    return row


class _EmptyMapSource:
    configured = True
    execution_mode = "mesh"

    def command_target(self, *, account_ref, device_id=None, require_command_exec=True):
        return None

    def command_target_matches(self, *, account_ref, device_id=None, require_command_exec=True):
        return []

    def mesh_node_ref_for_device(self, *, device_id):
        return None


def _state(monkeypatch, *, links):
    # No legacy ownership-map row for this owner: the owner link is the only
    # execution authority, exactly like the freshly adopted PC.
    state = fixtures._state(monkeypatch, fixtures._History(), links=links)
    state.oracle_mesh_return_source = _EmptyMapSource()
    return state


def _browser_call(state, payload):
    from app.claw_pc_browser_command import PC_BROWSER_OPS, browser_scope_claim

    claim = {"version": 1, "requested": "browser", "admitted": "browser",
             "source": "declared", "ops": list(PC_BROWSER_OPS), "app_id": "padiem-chat"}
    assert browser_scope_claim({key: value for key, value in claim.items() if key != "app_id"})
    response = asyncio.run(browser.oracle_mesh_engine_chat_browser_call(
        fixtures._SignedRequest(state, payload, scope=claim),
    ))
    return response.status_code, json.loads(response.body)


def test_browser_context_and_dispatch_use_owner_link_when_map_is_empty(monkeypatch):
    state = _state(monkeypatch, links=[_owner_link()])
    context = {"subject_id": SUBJECT, "run_id": RUN, "device_id": None, "mode": "context"}
    status, body = _browser_call(state, context)
    assert status == 200, body
    assert body["device"]["device_id"] == DEVICE
    assert "claw.pc.browser_open" in body["tools"]
    dispatch = {
        "subject_id": SUBJECT, "run_id": RUN, "device_id": None, "mode": "dispatch",
        "op": "browser_open", "arguments": {"url": "https://example.com"},
        "page_url": None, "tool_call_ref": "pc_browser_" + "a" * 64,
    }
    status, body = _browser_call(state, dispatch)
    assert status == 200, body
    assert body["dispatch"]["user_mode"] is False
    row = next(iter(state.history_store.rows.values()))
    assert row["device_id"] == DEVICE and row["node_ref"] == DEVICE
    # Browser needs the console helper Job; USER mode is refused by the PC
    # executor for browser_job_required dispatches, so the owner link stays
    # on the SYSTEM console lane.
    assert row["user_mode"] == 0


def test_browser_map_pc_keeps_the_system_console_mode(monkeypatch):
    # Legacy deployment-map account: existing map target and SYSTEM mode.
    state = fixtures._state(monkeypatch, fixtures._History())
    dispatch = {
        "subject_id": SUBJECT, "run_id": RUN, "device_id": DEVICE, "mode": "dispatch",
        "op": "browser_open", "arguments": {"url": "https://example.com"},
        "page_url": None, "tool_call_ref": "pc_browser_" + "a" * 64,
    }
    status, body = _browser_call(state, dispatch)
    assert status == 200, body
    assert body["dispatch"]["device_id"] == DEVICE
    assert body["dispatch"]["user_mode"] is False
    row = next(iter(state.history_store.rows.values()))
    assert row["device_id"] == DEVICE and row["node_ref"] == "node-1"
    assert row["user_mode"] == 0


def test_browser_other_owners_link_is_not_used(monkeypatch):
    state = _state(monkeypatch, links=[_owner_link(user_id="usr_" + "b" * 32)])
    context = {"subject_id": SUBJECT, "run_id": RUN, "device_id": None, "mode": "context"}
    status, body = _browser_call(state, context)
    assert status == 403, body
    assert body["error"]["code"] == "oracle_mesh_command_unverified"
    assert state.history_store.rows == {}


def _files_request(state, payload, claim):
    return fixtures._SignedRequest(state, payload, scope=claim)


def _files_call(state, payload, claim):
    response = asyncio.run(engine_files.oracle_mesh_engine_chat_files_call(
        _files_request(state, payload, claim),
    ))
    return response.status_code, json.loads(response.body)


def _claim(admitted, ops):
    return {"version": 1, "requested": admitted, "admitted": admitted,
            "source": "declared", "ops": list(ops), "app_id": "padiem-chat"}


def test_context_tools_follow_the_admitted_write_scope(monkeypatch):
    state = _state(monkeypatch, links=[_owner_link()])
    payload = {"subject_id": SUBJECT, "run_id": RUN, "device_id": DEVICE, "mode": "context"}
    claim = _claim("files_write", ["write", "edit", "move", "delete", "mkdir"])
    status, body = _files_call(state, payload, claim)
    assert status == 200, body
    assert body["tools"] == [
        "claw.pc.write_file", "claw.pc.edit_file", "claw.pc.move_file",
        "claw.pc.delete_file", "claw.pc.mkdir",
    ]
    assert "claw.pc.read_file" not in body["tools"]


def test_context_tools_follow_the_admitted_read_scope(monkeypatch):
    state = _state(monkeypatch, links=[_owner_link()])
    payload = {"subject_id": SUBJECT, "run_id": RUN, "device_id": DEVICE, "mode": "context"}
    status, body = _files_call(state, payload, _claim("files_list", ["list", "search_name"]))
    assert status == 200, body
    assert body["tools"] == ["claw.pc.list_files", "claw.pc.search_files"]


def test_context_tools_without_claim_list_the_lane_vocabulary_including_writes(monkeypatch):
    state = _state(monkeypatch, links=[_owner_link()])
    payload = {"subject_id": SUBJECT, "run_id": RUN, "device_id": DEVICE, "mode": "context"}
    response = asyncio.run(engine_files.oracle_mesh_engine_chat_files_call(
        fixtures._SignedRequest(state, payload),
    ))
    assert response.status_code == 200
    tools = json.loads(response.body)["tools"]
    assert "claw.pc.read_file" in tools and "claw.pc.write_file" in tools
    assert "claw.pc.mkdir" in tools


def test_closed_window_with_open_run_keeps_the_claim_beat_for_a_late_dispatch():
    from datetime import datetime, timedelta, timezone
    from app.pc_dispatch_ttl import (
        PC_DISPATCH_TTL_SLACK_SECONDS, chat_pc_dispatch_ttl, dispatch_ttl_seconds,
    )

    old = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat(
        timespec="milliseconds").replace("+00:00", "Z")

    @chat_pc_dispatch_ttl
    async def _turn(row):
        return dispatch_ttl_seconds(row)

    assert asyncio.run(_turn({"updated_at": old, "status": "pending"})) == int(
        PC_DISPATCH_TTL_SLACK_SECONDS)
    assert asyncio.run(_turn({"updated_at": old, "status": "running"})) == int(
        PC_DISPATCH_TTL_SLACK_SECONDS)
    assert asyncio.run(_turn({"updated_at": old, "status": "failed"})) == 1


def test_pc_tool_summary_does_not_claim_a_read_only_capability_set():
    from app import pc_work_context

    assert "저장" in pc_work_context.PC_TOOL_SUMMARY
    assert "브라우저" in pc_work_context.PC_TOOL_SUMMARY
    assert "읽기뿐" not in pc_work_context.PC_TOOL_SUMMARY


def _pending_request(history):
    request = SimpleNamespace(
        path_params={"run_id": "chat_pcq_" + "e" * 32},
        app=SimpleNamespace(state=SimpleNamespace(history_store=history)),
    )
    return request


class _FailedPcHistory:
    def __init__(self, *, answer="실행되지 않음: user_session_unavailable"):
        self.answer = answer

    async def get_claw_run(self, user_id, run_id):
        return {"run_id": run_id, "conversation_id": "chat_" + "d" * 32,
                "status": "failed", "action": "pc_command",
                "result_summary": "not_executed"}

    async def get_claw_run_result(self, user_id, run_id, conversation_id):
        if self.answer is None:
            return None
        return {"answer": self.answer, "answer_source": "pc_command_result"}


def test_pending_result_returns_the_verified_body_of_a_failed_pc_command(monkeypatch):
    monkeypatch.setattr(claw_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(claw_routes, "current_user_id", lambda request: OWNER)
    response = asyncio.run(claw_routes.claw_pending_result(
        _pending_request(_FailedPcHistory()),
    ))
    assert response.status_code == 200
    payload = json.loads(response.body)["result"]
    assert payload["status"] == "failed"
    assert payload["answer"] == "실행되지 않음: user_session_unavailable"
    assert payload["answer_source"] == "pc_command_result"


def test_pending_result_failed_without_receipt_keeps_no_answer(monkeypatch):
    monkeypatch.setattr(claw_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(claw_routes, "current_user_id", lambda request: OWNER)
    response = asyncio.run(claw_routes.claw_pending_result(
        _pending_request(_FailedPcHistory(answer=None)),
    ))
    assert response.status_code == 200
    payload = json.loads(response.body)["result"]
    assert payload["status"] == "failed"
    assert "answer" not in payload


def test_front_renders_failed_verified_body_without_claiming_completion():
    import shutil
    import subprocess

    node = shutil.which("node")
    assert node is not None, "node is required for the PC run module contract"
    from _support import general_run_result_lookup_source as sheets

    script = r"""
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const staticDir = process.argv[1];
const strictSrc = fs.readFileSync(path.join(staticDir, "..", "tests", "_r5_strict_deps.js"), "utf8");
const modSrc = fs.readFileSync(path.join(staticDir, "chat-pc-run-module.js"), "utf8");
const events = [];
const pollPayload = {
  run_id: "run_failed_1", conversation_id: "c1", status: "failed",
  answer: "COM1 명령 실행 결과\\n실행되지 않음", answer_source: "pc_command_result",
};
const authState = { authenticated: true, user: { id: "u1" } };
const ctx = vm.createContext({
  fetch: async () => ({ ok: true, json: async () => ({ result: pollPayload }) }),
  document: { documentElement: { lang: "ko" }, createElement: (tag) => ({ tag, textContent: "" }) },
  window: {
    fetch: () => { throw new Error("no fetch"); },
    setTimeout: (fn) => { fn(); return 1; },
    PadiemChatPcRecovery: { create: () => ({ recoverOnce: async () => ({ kind: "failed" }), waitForResult: async () => ({ kind: "pending" }) }) },
    PadiemClawRunEventProjection: { label: (kind) => "label:" + kind },
    PadiemChatPcScopeNotice: { render: () => {} },
    PadiemChatLifecycle: {
      setTaskHint: (_a, v) => events.push("hint:" + String(v)),
      releasePreparingRuntimeLabel: () => events.push("release_preparing"),
      applyRuntimeLabel: (_a, txt, mode) => events.push("label:" + mode + ":" + txt),
    },
  },
  PadiemChatLifecycle: { set: (_a, state) => events.push("lifecycle:" + state) },
  Proxy, Reflect, Promise, encodeURIComponent,
});
vm.runInContext(strictSrc + "\n" + modSrc, ctx, { filename: "chat-pc-run-module.js" });
const article = {
  isConnected: true,
  querySelector: () => ({
    replaceChildren: () => events.push("replace_children"),
    appendChild: () => events.push("append_answer"),
  }),
};
const deps = ctx.r5StrictDeps({
  get MESSAGE_LIFECYCLE() { return { STREAMING: "streaming", COMPLETED: "completed", FAILED: "failed" }; },
  get authState() { return authState; },
  get conversationProduct() { return "chat"; },
  get conversationState() { return { getConversationId: () => "c1", setProduct: () => {}, commitAssistant: () => events.push("commit") }; },
  get loadRecentConversations() { return () => {}; },
  get renderStoredPcAnswer() { return () => false; },
  get renderStreamError() { return () => {}; },
  get showPcRuntimeStatus() { return (...a) => mod.showPcRuntimeStatus(...a); },
  get uiT() { return (k) => k; },
}, "deps");
const mod = ctx.window.PadiemChatPcRunModule.create(deps);
(async () => {
  await mod.waitForAcceptedPcRun(article, { run_id: "run_failed_1", conversation_id: "c1" }, [], { aborted: false }, "chat");
  assert.ok(events.includes("append_answer"), JSON.stringify(events));
  assert.ok(events.includes("lifecycle:failed"), JSON.stringify(events));
  assert.ok(!events.includes("lifecycle:completed"), JSON.stringify(events));
  assert.ok(!events.includes("commit"), JSON.stringify(events));
})().catch((err) => { console.error(err); process.exit(1); });
"""
    completed = subprocess.run(
        [node, "-e", script, sheets.static_dir()],
        capture_output=True, text=True, encoding="utf-8", timeout=30,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
