"""MCP 도구가 대상 PC를 고르는 한 자리(대표 요청 2026-11-04).

pc_devices가 돌려주는 표시 정보(라벨·기기 ID 끝 6자)와 도구 호출의 ``device``
인자를 소유자의 연결 PC 목록(``pc_device_links``, 단일 원천)으로 풀어 쓴다.
전체 기기 ID나 메시 노드 ID는 이 계층을 벗어나 클라이언트에 내려가지 않는다 —
목록은 끝 6자만 주고, 호출이 고른 PC는 서버가 소유자 목록으로 되풀이한다.

범위(device scope)는 동의 화면의 결정이 토큰에 새겨진 것(마이그레이션 100)을
읽는다. NULL은 이전에 발급된 단일 PC 토큰 — 토큰에 묶인 PC만 허용한다.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from padiem_ai_core.pc_device_identity import is_pc_device_id

from .pc_display_name import pc_display_label

_ID6_CHARS = 6
_MAX_LINKS = 20


class McpDeviceRefusal(Exception):
    """거절 이유 코드와 한국어 안내를 한 묶음으로 들고 있는 선택 실패."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def device_id6(device_id: Any) -> str:
    """클라이언트에 내려가는 유일한 기기 식별자: 끝 6자뿐이다.

    노드 형식(``node/<도메인>/<이름>``)과 구식(``id@도메인``) 모두 마지막
    조각의 끝에서부터 읽고, 식별자 문자셋 밖의 글자는 떼어 낸다. 소유자의 몇
    안 되는 기기 사이에서 겹치면 호출이 모호하다고 답하므로, 이 값은 식별에
    쓰이지 권한의 근거가 되지 않는다.
    """
    if not isinstance(device_id, str) or not device_id:
        return ""
    tail = device_id.rsplit("/", 1)[-1].rsplit("@", 1)[-1]
    cleaned = "".join(ch for ch in tail if ch.isalnum() or ch in "-_.")
    return cleaned[-_ID6_CHARS:] if cleaned else ""


def _link_targets(links: Any) -> list[dict[str, Any]]:
    """활성 링크 행을 (기기 ID, 라벨) 목록으로 접는다. 순서는 원본 유지."""
    targets: list[dict[str, Any]] = []
    seen: set[str] = set()
    for link in links if isinstance(links, list) else []:
        if not isinstance(link, dict):
            continue
        device_id = link.get("mesh_node_id")
        if not is_pc_device_id(device_id) or device_id in seen:
            continue
        seen.add(device_id)
        label = link.get("label")
        alias = link.get("alias")
        targets.append({
            "device_id": device_id,
            "label": label.strip() if isinstance(label, str) and label.strip() else None,
            "alias": alias.strip() if isinstance(alias, str) and alias.strip() else None,
            "id6": device_id6(device_id),
        })
        if len(targets) >= _MAX_LINKS:
            break
    return targets


def _allowed_device_ids(principal: Any, targets: list[dict[str, Any]]) -> set[str] | None:
    """토큰 범위가 허용하는 기기 ID 집합. None은 판정 불가(거급)."""
    scope = principal.get("device_scope") if isinstance(principal, dict) else None
    if scope == "all":
        return {item["device_id"] for item in targets}
    if scope == "selected":
        raw = principal.get("device_scope_json") if isinstance(principal, dict) else None
        try:
            chosen = json.loads(raw) if isinstance(raw, str) else None
        except ValueError:
            return None
        if not isinstance(chosen, list):
            return None
        return {item for item in chosen if is_pc_device_id(item)}
    # NULL(레거시 단일 PC 토큰)과 그 외 값: 토큰에 묶인 PC 하나만 허용한다.
    bound = principal.get("device_id") if isinstance(principal, dict) else None
    return {bound} if is_pc_device_id(bound) else None


async def _owner_targets(request: Any, owner_id: str) -> list[dict[str, Any]]:
    pairing = getattr(request.app.state, "pc_device_pairing_store", None)
    if not callable(getattr(pairing, "links_for_owner", None)):
        raise McpDeviceRefusal("device_directory_unavailable", "연결 PC 목록을 지금 읽을 수 없습니다.")
    try:
        links = await pairing.links_for_owner(user_id=owner_id)
    except Exception:
        raise McpDeviceRefusal("device_directory_unavailable", "연결 PC 목록을 지금 읽을 수 없습니다.")
    return _link_targets(links)


def _device_arg_matches(item: dict[str, Any], wanted: str) -> bool:
    """Whether the device argument names this PC: alias, machine name, shown shape or id6."""
    if item["id6"] and item["id6"] == wanted:
        return True
    shown = pc_display_label(item.get("label"), item.get("alias"))
    for candidate in (item.get("label"), item.get("alias"), shown):
        if isinstance(candidate, str) and candidate and candidate == wanted:
            return True
    return False


async def resolve_target_device(request: Any, *, owner_id: str, principal: Any,
                                device_arg: Any) -> dict[str, Any]:
    """``device`` 인자를 소유자의 연결 PC 하나로 풀어 쓴다.

    pc_devices가 준 끝 6자 식별자나 표시 이름으로 받는다. 소유자의 연결 PC가
    아니면 ``device_not_linked``, 토큰 범위 밖이면
    ``device_not_in_token_scope``, 두 기기가 같은 끝 6자(또는 같은 이름)를
    가지면 ``device_ambiguous``로 거절한다.
    """
    if not isinstance(device_arg, str) or not device_arg.strip():
        raise McpDeviceRefusal("device_not_linked", "대상 PC를 확인할 수 없습니다.")
    wanted = device_arg.strip()
    targets = await _owner_targets(request, owner_id)
    matches = [item for item in targets if _device_arg_matches(item, wanted)]
    if len(matches) > 1:
        raise McpDeviceRefusal("device_ambiguous", _with_candidates(
            "같은 이름의 PC가 여러 대라 어느 PC인지 정할 수 없습니다.", matches))
    if not matches:
        raise McpDeviceRefusal("device_not_linked", "요청한 PC를 이 계정의 연결 PC로 확인할 수 없습니다.")
    target = matches[0]
    if not _in_token_scope(principal, targets, target):
        raise McpDeviceRefusal("device_not_in_token_scope",
                               "이 연결(토큰)이 허용한 PC 범위 밖입니다.")
    return {"device_id": target["device_id"], "id6": target["id6"]}


def _same_pc_replacement(principal: Any, targets: list[dict[str, Any]], target: dict[str, Any]) -> bool:
    """True when target is the one live PC that replaced the token's bound PC (#94).

    The bound id is no longer a live link, and exactly one live PC of this owner
    carries its id6. A PC that re-registers keeps its name, so that PC is the same
    machine the token was issued for.
    """
    bound = principal.get("device_id") if isinstance(principal, dict) else None
    if not is_pc_device_id(bound) or any(item["device_id"] == bound for item in targets):
        return False
    same = [item["device_id"] for item in targets if item["id6"] == device_id6(bound)]
    return same == [target["device_id"]]


def _in_token_scope(principal: Any, targets: list[dict[str, Any]], target: dict[str, Any]) -> bool:
    """The one scope rule for the explicit and the default device (#94).

    A live PC is in scope when the token's allowed set holds it. A replacement of
    the PC the token was issued for is in scope when that bound PC is in the set.
    Other owners' PCs never reach this check: the owner's link list is the source.
    """
    allowed = _allowed_device_ids(principal, targets)
    if allowed is None:
        return False
    if target["device_id"] in allowed:
        return True
    bound = principal.get("device_id") if isinstance(principal, dict) else None
    return bound in allowed and _same_pc_replacement(principal, targets, target)


async def owner_linked_ids(request: Any, *, owner_id: str) -> list[str]:
    """The owner's active PC ids, in the order the directory answered with them.

    The consent screen validates its choice through this: a PC the directory no
    longer hands out may not be written into a token.
    """
    return [item["device_id"] for item in await _owner_targets(request, owner_id)]


async def owner_devices(request: Any, *, owner_id: str) -> list[dict[str, Any]]:
    """The owner's active PCs with the facts ``pc_devices`` shows for each.

    ``pc_devices`` and the consent screen both answer from this one function on
    the one store the deployment is switched to, so "a PC a tool can reach" and
    "a PC the owner may approve" cannot drift apart.
    """
    targets = await _owner_targets(request, owner_id)
    presence = getattr(request.app.state, "mesh_device_presence_store", None)
    loader = getattr(presence, "load", None)
    now = datetime.now(timezone.utc)
    devices: list[dict[str, Any]] = []
    for item in targets:
        online = away = False
        load = "no_store"
        row = None
        if callable(loader):
            load = "ok"
            try:
                row = loader(device_id=item["device_id"])
                if hasattr(row, "__await__"):
                    row = await row
            except Exception:
                row = None
                load = "failed"
            # 읽는 동안에도 비트는 들어온다. 읽기 전에 잡아 둔 시각으로 재면 그 사이에 쓰인
            # 영수증이 미래 시각으로 보여 켜져 있는 PC가 꺼짐으로 표시된다(#261202).
            now = datetime.now(timezone.utc)
            # 함수 수입: 워커 임포트 그래프에 이 경로의 PC 계층을 끌어들이지
            # 않기 위해, 실행 시점에만 온라인 판정기를 읽는다.
            from .mesh_presence_rule import mesh_presence_connected
            from .pc_helper_away import row_says_helper_away
            online = mesh_presence_connected(row, device_id=item["device_id"], now=now)
            away = row_says_helper_away(row, device_id=item["device_id"], now=now)
        from .mesh_presence_diagnostics import log_display_judgement

        log_display_judgement(device_id=item["device_id"], load=load, row=row, now=now, display=online)
        devices.append({
            "device_id": item["device_id"],
            "name": pc_display_label(item.get("label"), item.get("alias")),
            "id6": item["id6"],
            "online": online,
            **({"helper_away": True} if away else {}),
        })
    return devices


def _with_candidates(lead: str, rows: list[dict[str, Any]]) -> str:
    """A refusal sentence that names the PCs the caller may pass as device."""
    if not rows:
        return f"{lead} 이 계정에 연결된 PC가 없습니다."
    names = ", ".join(
        f"{pc_display_label(item.get('label'), item.get('alias')) or item['id6']}(id6 {item['id6']})"
        for item in rows[:_MAX_LINKS]
    )
    return f"{lead} device 인자에 고를 PC의 이름이나 id6를 넣어 주세요: {names}"


async def resolve_default_device(request: Any, *, owner_id: str, principal: Any) -> dict[str, Any]:
    """The PC a call that names no device runs on: the token default PC (#94).

    The token keeps the PC it was issued for. A PC that re-registers under a new
    node id keeps its name, so its id6 stays the same. When the bound id is no
    longer one of the owner live PCs, the one live PC with that id6 is the same
    PC. Any other case is refused with the candidates named, never guessed.

    Returns device_id, replaced and online. replaced is False when the bound id
    is itself live, or when the owner directory cannot be read: then the call keeps
    the behaviour it had before this resolution existed.
    """
    bound = principal.get("device_id") if isinstance(principal, dict) else None
    if not is_pc_device_id(bound):
        return {"device_id": bound, "replaced": False, "online": None}
    try:
        targets = await _owner_targets(request, owner_id)
    except McpDeviceRefusal:
        return {"device_id": bound, "replaced": False, "online": None}
    if any(item["device_id"] == bound for item in targets):
        return {"device_id": bound, "replaced": False, "online": None}
    same = [item for item in targets if item["id6"] == device_id6(bound)]
    if not same:
        raise McpDeviceRefusal("default_device_unavailable", _with_candidates(
            "토큰의 기본 PC를 이 계정의 연결 PC에서 찾을 수 없습니다.", targets))
    if same[1:]:  # more than one live PC carries that id6
        raise McpDeviceRefusal("device_ambiguous", _with_candidates(
            "기본 PC와 같은 끝 6자를 가진 PC가 여러 대입니다.", same))
    target = same[0]
    if not _in_token_scope(principal, targets, target):
        raise McpDeviceRefusal("device_not_in_token_scope",
                               "이 연결(토큰)이 허용한 PC 범위 밖입니다.")
    devices = await owner_devices(request, owner_id=owner_id)
    found = next((item for item in devices if item["device_id"] == target["device_id"]), {})
    return {"device_id": target["device_id"], "replaced": True, "online": found.get("online") is True,
            "label": target["label"], "id6": target["id6"],
            **({"helper_away": True} if found.get("helper_away") else {})}


def offline_default_refusal(default: dict[str, Any]) -> McpDeviceRefusal:
    """The refusal for a default PC that was replaced and is switched off."""
    from .pc_helper_away import HELPER_AWAY_TEXT

    named = f"기본 PC({pc_display_label(default.get('label'), default.get('alias')) or default.get('id6')}, id6 {default.get('id6')})"
    lead = f"{named}: {HELPER_AWAY_TEXT}" if default.get("helper_away") else f"{named}가 꺼져 있습니다."
    return McpDeviceRefusal(
        "device_offline",
        f"{lead} 다른 PC를 쓰려면 device 인자에 그 PC의 이름이나 id6를 넣어 주세요.")

async def list_owner_devices(request: Any, *, owner_id: str, principal: Any) -> list[dict[str, Any]]:
    """``pc_devices`` 답변: 표시 이름·끝 6자·온라인 여부·기본 PC 여부."""
    devices = await owner_devices(request, owner_id=owner_id)
    targets = [{"device_id": item["device_id"]} for item in devices]
    allowed = _allowed_device_ids(principal, targets) or set()
    token_device = principal.get("device_id") if isinstance(principal, dict) else None
    try:
        default_device = (await resolve_default_device(
            request, owner_id=owner_id, principal=principal))["device_id"]
    except McpDeviceRefusal:
        default_device = token_device
    from .chat_pc_drive import _resolve_chat_owner, pc_execution_readiness
    from .chat_pc_errors import ChatPCDriveError
    from .connector_token_account import resolve_connector_owner
    from .pc_helper_away import HELPER_AWAY_TEXT
    from .pc_work_context import resolve_pc_work_context

    session = None
    workspace = None
    login_refusal = None
    try:
        session, _subject, workspace = await resolve_connector_owner(
            request, owner_id, _resolve_chat_owner)
    except ChatPCDriveError as exc:
        # 401 is only the ended login; its message says what to do. Any other
        # refusal stays ``owner_unverified``: signing in again would not help.
        login_refusal = exc if exc.status_code == 401 else None
    except Exception:
        pass

    results = []
    for item in devices:
        in_scope = item["device_id"] in allowed
        reason = "ready"
        if not in_scope:
            reason = "device_not_in_token_scope"
        elif not item["online"]:
            reason = "device_offline"
        elif session is None:
            reason = login_refusal.code if login_refusal else "owner_unverified"
        else:
            try:
                context = await resolve_pc_work_context(
                    request, owner_id=owner_id, workspace_id=workspace,
                    session_id=session.session_id,
                    selected_device_id=item["device_id"],
                    execution_device_id=item["device_id"],
                )
                _ready, reason = await pc_execution_readiness(
                    request, session, owner_ref=owner_id,
                    device_id=item["device_id"], context=context,
                )
            except Exception:
                reason = "pc_not_verified"
        results.append({
            "name": item["name"],
            "id6": item["id6"],
            "online": item["online"],
            "default": item["device_id"] == default_device,
            "in_scope": in_scope,
            "ready": reason == "ready",
            "reason": reason,
            **({"guidance": login_refusal.user_message} if login_refusal
               else {"guidance": HELPER_AWAY_TEXT} if item.get("helper_away") else {}),
        })
    return results
