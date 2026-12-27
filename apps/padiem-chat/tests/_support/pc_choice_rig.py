"""PC가 여러 대인 회원의 채팅 차례를 끝까지 돌린다. 채팅 길, PC를 정하는 코드, 엔진, 저장소가 모두 실제 것이다.

대역은 첫 모델(어느 도구를 고르는지), 엔진의 모델(다음 단계), 로그인 확인, PC다.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from types import SimpleNamespace

from starlette.requests import Request

from _support import engine_over_loopback as loopback, queue_backed_command_store as stores
from _support.pc_tool_lanes import PcModel, event, tool_call
from _support.turn_save import ANSWER, chat_app
from app import chat_pc_drive, chat_routes, claw_memory_routes, orchestration_routes

FOUND = "D드라이브에는 견적서.xlsx가 있습니다."
LIST_STEPS = [{"plan": "files_list", "action": "tool", "tool_id": "claw.pc.list_files", "arguments": {"path": "D:"}},
              {"action": "complete", "answer": FOUND}]
DESK, LAPTOP, THIRD = "node//" + "c" * 64, "node//" + "o" * 64, "node//" + "t" * 64


class _Presence:
    def __init__(self, on):
        self.on = set(on)

    async def load(self, *, device_id):
        if device_id not in self.on:
            return None
        now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        return {"device_id": device_id, "connected": True, "received_at": now, "source": "mesh",
                "credential_generation": None, "last_connected_at": now, "judged_by": "helper"}


class _Selection:
    def __init__(self):
        self.saved = None

    async def load(self, *, owner_id, workspace_id):
        return self.saved


class Asking(PcModel):
    """PC 도구를 받으면 폴더 목록 보기를 고른다. 받은 글도 남긴다."""

    def __init__(self):
        super().__init__(*([(tool_call("files_list"),)] * 40))
        self.heard: list[list[dict]] = []
        self.context: list[str] = []
        self.choice = ("files_list", {})  # 첫 모델이 고르는 도구와 적는 칸

    async def stream_text_auto(self, messages, *, tools=(), tool_choice="auto", **options):
        self.heard.append([dict(item) for item in messages])
        self.context.append(options.get("additional_system_context") or "")
        name, arguments = self.choice
        chosen = event(tool_call=SimpleNamespace(name=name, arguments=arguments))
        events = (chosen,) if tools else (event(delta_content=ANSWER), event(done=True))
        self.calls += 1
        for item in events:
            yield item


class Member(loopback.Turn):
    def __init__(self, monkeypatch, tmp_path, *, names, on, steps=None, others=(), folders=()):
        links = [{**loopback.link(node), "label": name} for node, name in names.items()]
        for one in links:
            one["roots"] = [*one["roots"], *(
                {"root_ref": "root-" + label, "label": label, "path": path, "state": "active"} for label, path in folders)]
        links += [{**loopback.link(loopback.STRANGERS[:-1] + "x", owner="usr-somebody-else"), "label": name} for name in others]
        super().__init__(monkeypatch, tmp_path, steps=steps if steps is not None else LIST_STEPS * 6, links=links)
        from app import oracle_mesh_read_return_routes as mesh
        self.chat.state.oracle_mesh_return_source = mesh.build_oracle_mesh_return_source([{
            "account_ref": loopback.OWNER, "device_id": node, "node_ref": node, "root_ref": "fixture",
            "path_relative": "a.txt", "file_path": "D:/a.txt", "command_exec": True} for node in names],
            stores.SECRET, mesh.EXECUTION_MODE_MESH)
        self.presence, self.selection, self.model = _Presence(on), _Selection(), Asking()
        self.app = chat_app(self.store, self.model)
        for name, value in vars(self.chat.state)["_state"].items():
            setattr(self.app.state, name, value)
        for state in (self.app.state, self.chat.state):
            state.mesh_device_presence_store = self.presence
            state.claw_pc_device_selection_store = self.selection

        async def owner(_request, uid):
            assert uid == loopback.OWNER
            session = SimpleNamespace(session_id="session.canonical.owner.1", tenant_id=stores.TENANT_WS,
                                      subject=SimpleNamespace(subject_id=loopback.OWNER))
            return session, loopback.OWNER, stores.TENANT_WS

        async def declares(_request, _model_id):
            return True

        async def workspace(_request, _uid):
            return stores.TENANT_WS

        for module in (chat_routes, orchestration_routes, chat_pc_drive):
            monkeypatch.setattr(module, "auth_ready", lambda _request: True)
            monkeypatch.setattr(module, "current_user_id", lambda _request: loopback.OWNER)
        monkeypatch.setattr(chat_pc_drive, "_resolve_chat_owner", owner)
        monkeypatch.setattr(chat_pc_drive, "chat_pc_route_declares_tools", declares)
        monkeypatch.setattr(claw_memory_routes, "_resolve_memory_workspace", workspace)

    async def say(self, text, *, conversation=None, cards=True, language="ko", **extra):
        """화면이 보내는 것과 같은 요청 하나. (답, 마지막 신호의 값)을 돌려준다."""
        self.app.state.orchestration_bridge = self.chat.state.orchestration_bridge
        payload = {"messages": [{"role": "user", "content": text}], **({"a2ui_cards": True} if cards else {}), **extra}
        if conversation:
            payload["conversation_id"] = conversation
        raw = json.dumps(payload).encode()

        async def receive():
            return {"type": "http.request", "body": raw, "more_body": False}

        response = await chat_routes.api_chat_stream(Request({
            "type": "http", "method": "POST", "path": "/api/chat/stream", "query_string": b"", "app": self.app, "state": {},
            "headers": [(b"content-type", b"application/json"), (b"accept-language", language.encode()),
                        (b"x-padiem-card-form", b"content")]}, receive))
        if not hasattr(response, "body_iterator"):
            return None, json.loads(response.body)
        said, last = "", {}
        async for chunk in response.body_iterator:
            for frame in chunk.decode().strip().split("\n\n"):
                rows = frame.split("\n")
                if not rows[0].startswith("event: "):
                    continue
                last = json.loads(rows[1][6:])
                said += last.get("delta", "") if rows[0] == "event: delta" else ""
        return said, last

    def members_words(self):
        return [row["content"] for row in self.db.execute(
            "SELECT content FROM messages WHERE role='user' ORDER BY rowid")]


def card_of(answer):
    return json.loads(answer.split("```a2ui\n", 1)[1].split("\n```", 1)[0])


def buttons(card):
    parts = {part["id"]: part for part in card["createSurface"]["components"]}
    return [parts[parts[part]["child"]]["text"] for part in parts["pcs"]["children"]]


def notes(card):
    return [part["text"] for part in card["createSurface"]["components"] if part["id"].startswith("note_")]


__all__ = ["DESK", "FOUND", "LAPTOP", "LIST_STEPS", "Member", "THIRD", "buttons", "card_of", "notes"]
