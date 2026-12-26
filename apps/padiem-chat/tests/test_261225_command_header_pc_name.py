"""PC 명령 결과 머리글은 실제로 실행된 PC의 이름을 쓴다.

머리글 첫 줄은 늘 "COM1 명령 실행 결과" 였다. 이제 dispatch 의 device_id 로
그 PC 의 표시 이름(pc_device_links.label)을 찾아 "이름 명령 실행 결과" 로 쓰고,
이름을 찾지 못하면 "명령 실행 결과" 로만 쓴다. 지금 골라 둔 PC
(claw_pc_device_selection)는 보지 않는다 — 실행 뒤에 바뀔 수 있다.

이 파일은 다른 시험 파일을 import 하지 않는다(#8054 래칫). 접수 경계가 부르는
최소 스토어 더블과 요청 더블을 이 파일 안에 둔다.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import secrets
from types import SimpleNamespace

import pytest

from app import oracle_mesh_read_return_routes as routes
from app import oracle_mesh_result_projection as projection
from app.pc_display_name import command_header_title, pc_display_name

DISPATCH = "dsp-" + "a" * 28
NONCE = "nonce-fixture-0123456789"
SECRET = secrets.token_urlsafe(32)
OUTPUT_TEXT = "PADIEM MESHCENTRAL SINGLE-PC TXT TEST\nEND_OF_FILE\n"
CONVERSATION_ID = "chat_" + "a" * 32
OWNER = "product-user-1"
DEVICE_A = "node//" + "a" * 24
DEVICE_B = "node//" + "b" * 24


def command_dispatch(device_id: str) -> dict:
    return {
        "dispatch_id": DISPATCH, "run_id": "run-oracle-1", "user_id": OWNER,
        "claim": "first", "kind": "command", "command_id": "cmd-1",
        "revision_ref": "rev-1", "command_text": "dir", "termination": "exited",
        "device_id": device_id,
    }


def result_body(exit_code=0) -> dict:
    raw = OUTPUT_TEXT.encode("utf-8")
    return {
        "dispatch_id": DISPATCH, "nonce": NONCE,
        "termination": "exited", "exit_code": exit_code,
        "content_utf8": OUTPUT_TEXT,
        "content_sha256": hashlib.sha256(raw).hexdigest(),
        "content_bytes": len(raw),
    }


class Request:
    def __init__(self, data, state):
        self.app = SimpleNamespace(state=state)
        raw = json.dumps(data).encode("utf-8")
        self.headers = {"content-type": "application/json",
                        "content-length": str(len(raw))}
        self._data = raw

    async def body(self):
        return self._data


def call(handler, request):
    response = asyncio.run(handler(request))
    return response.status_code, json.loads(response.body), response.headers


class FakeHistory:
    """접수 경계가 부르는 메서드만 응답하는 최소 스토어 더블."""

    def __init__(self, dispatch):
        self.dispatch = dispatch
        self.append_args = None

    async def consume_oracle_mesh_dispatch(self, **kwargs):
        return self.dispatch

    async def finish_oracle_mesh_dispatch(self, **kwargs):
        return True

    async def mark_oracle_mesh_store_failed(self, **kwargs):
        return True

    async def record_oracle_mesh_first_result(self, **kwargs):
        return True

    async def store_oracle_mesh_original(self, **kwargs):
        return b"ok"

    async def get_claw_run(self, *args, **kwargs):
        return {"run_id": "run-oracle-1", "conversation_id": CONVERSATION_ID,
                "workspace_id": "ws-1", "status": "waiting"}

    async def append_local_task_result(self, **kwargs):
        self.append_args = kwargs
        return True

    async def seal_run_terminal(self, **kwargs):
        return True


class PairingStore:
    """이 계정의 연결 PC 목록. 다른 계정의 링크는 섞이지 않는다."""

    def __init__(self, links):
        self.links = links

    async def list_links(self, *, user_id):
        return [link for link in self.links if link["user_id"] == user_id]

    async def links_for_owner(self, *, user_id):
        return [link for link in self.links
                if link["user_id"] == user_id and link.get("state") == "active"]


class SelectionStore:
    """지금 골라 둔 PC. 머리글은 이 값을 읽으면 안 된다."""

    def __init__(self, device_id):
        self.device_id = device_id
        self.reads = 0

    async def get_selected(self, **kwargs):
        self.reads += 1
        return self.device_id


def _link(user_id, device_id, label):
    return {"link_id": "link-" + device_id[-6:], "user_id": user_id,
            "mesh_node_id": device_id, "label": label, "state": "active"}


def _state(history, links, selected=None):
    return SimpleNamespace(
        history_store=history,
        pc_device_pairing_store=PairingStore(links),
        claw_pc_device_selection_store=SelectionStore(selected),
        oracle_mesh_return_source=SimpleNamespace(),
        control_plane_identity_authority=SimpleNamespace(),
        mesh_device_presence_store=None,
    )


def _run(monkeypatch, *, device_id, links, selected=None):
    history = FakeHistory(command_dispatch(device_id))
    monkeypatch.setattr(routes, "_channel_source", lambda request: object())
    monkeypatch.setattr(projection, "_channel_source", lambda request: object())
    monkeypatch.setattr(routes, "_channel_proof", lambda request, source: True)
    monkeypatch.setattr(projection, "_channel_proof", lambda request, source: True)
    request = Request(result_body(), _state(history, links, selected))
    status, payload, _ = call(routes.oracle_mesh_read_result, request)
    return status, payload, history


def _first_line(history) -> str:
    return history.append_args["content"].splitlines()[0]


def test_each_pc_shows_its_own_name(monkeypatch):
    links = [_link(OWNER, DEVICE_A, "작업실 PC"), _link(OWNER, DEVICE_B, "서재 PC")]
    _, _, first = _run(monkeypatch, device_id=DEVICE_A, links=links)
    _, _, second = _run(monkeypatch, device_id=DEVICE_B, links=links)
    assert _first_line(first) == "작업실 PC 명령 실행 결과"
    assert _first_line(second) == "서재 PC 명령 실행 결과"


def test_the_name_does_not_follow_the_pc_selected_afterwards(monkeypatch):
    links = [_link(OWNER, DEVICE_A, "작업실 PC"), _link(OWNER, DEVICE_B, "서재 PC")]
    _, _, history = _run(monkeypatch, device_id=DEVICE_A, links=links,
                         selected=DEVICE_B)
    assert _first_line(history) == "작업실 PC 명령 실행 결과"


def test_no_name_shows_no_pc_name_and_never_a_device_id(monkeypatch):
    links = [_link(OWNER, DEVICE_B, "서재 PC")]
    _, _, history = _run(monkeypatch, device_id=DEVICE_A, links=links)
    assert _first_line(history) == "명령 실행 결과"
    assert DEVICE_A not in history.append_args["content"]


def test_another_accounts_name_is_never_used(monkeypatch):
    links = [_link("someone-else", DEVICE_A, "남의 PC")]
    _, _, history = _run(monkeypatch, device_id=DEVICE_A, links=links)
    assert _first_line(history) == "명령 실행 결과"
    assert "남의 PC" not in history.append_args["content"]


def test_the_header_title_is_built_in_one_place():
    assert command_header_title("작업실 PC") == "작업실 PC 명령 실행 결과"
    assert command_header_title(None) == "명령 실행 결과"
    assert command_header_title("   ") == "명령 실행 결과"


def test_an_old_answer_keeps_its_old_header():
    # 저장된 옛 답은 "COM1 명령 실행 결과" 로 시작한다. 그 글자를 읽는 코드는
    # 없고(첫 줄은 화면에 그대로 나온다), 옛 답은 그대로 읽힌다.
    old = "COM1 명령 실행 결과\n명령: hostname.exe\n--- 출력 시작 ---\nPC\n--- 출력 끝 ---"
    assert old.splitlines()[0] == "COM1 명령 실행 결과"
    assert "--- 출력 시작 ---" in old


def test_pc_display_name_reads_only_the_dispatch_device(monkeypatch):
    links = [_link(OWNER, DEVICE_A, "작업실 PC")]
    request = Request({}, _state(FakeHistory(command_dispatch(DEVICE_A)), links))
    assert asyncio.run(pc_display_name(
        request, owner_id=OWNER, device_id=DEVICE_A)) == "작업실 PC"
    assert asyncio.run(pc_display_name(
        request, owner_id=OWNER, device_id=DEVICE_B)) is None
    assert asyncio.run(pc_display_name(
        request, owner_id="", device_id=DEVICE_A)) is None


@pytest.mark.parametrize("label", [None, "", "   ", 7])
def test_a_label_that_is_not_text_names_nothing(monkeypatch, label):
    links = [_link(OWNER, DEVICE_A, label)]
    _, _, history = _run(monkeypatch, device_id=DEVICE_A, links=links)
    assert _first_line(history) == "명령 실행 결과"
