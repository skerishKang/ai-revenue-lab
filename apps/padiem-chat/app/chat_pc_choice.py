"""어느 PC에서 할지 정해지지 않은 차례에 서버가 묻고, 고른 PC에서 앞의 질문을 한 번 잇는다.

PC의 목록과 이름은 언제나 이 회원의 연결에서 읽는다. 모델이 쓴 이름은 쓰지 않는다. 화면이 카드를 그리면
이미 있는 선택지 카드로, 그리지 않으면 같은 내용을 글로 묻는다. 고른 PC는 저장된 대화에서 다시 읽으므로
따로 적어 두지 않는다. 이름은 어느 PC인지만 정하고 권한은 주지 않는다. 실행할 때의 확인은 모두 그대로다.
"""
from __future__ import annotations

import json
import uuid
from collections.abc import Awaitable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

#: 저장된 대화에서 이 물음을 알아보는 첫 줄이기도 하다.
PROMPTS = {"ko": "어느 PC에서 할까요?", "en": "Which PC should I use?"}
NO_PC_ON = {
    "ko": "지금 켜져 있는 PC가 없어요. PC를 켠 다음 다시 물어봐 주세요.",
    "en": "None of your PCs is on right now. Turn one on and ask again.",
}
_CHANGING_TOOLS = ("files_write", "files_edit")
#: 카드를 그리는 쪽(a2ui-renderer.js)이 받는 선택지 수와 글자 수.
CARD_OPTIONS = range(2, 6 + 1)
CARD_LABEL_CHARS = 40  # tier-limit-keep: 3 카드를 그리는 쪽이 받는 단추 글자 길이. 넘는 이름은 글로 묻는다
_COPY = {
    "ko": {
        "card": "PC를 고르면 그 PC에서 이어서 할게요.", "text": "아래에서 PC 이름을 적어 주시면 이어서 할게요.",
        "off": "꺼져 있는 PC: ", "gone": "‘{name}’은(는) 지금 꺼져 있어요.",
        "unclear": "이름이 없거나 같아서 고를 수 없는 PC: {names}. 내 컴퓨터에서 별명을 붙이면 고를 수 있어요.",
        "nameless": "이름 없는 PC", "sent": "이 선택은 이미 보냈어요. 앞의 결과를 확인해 주세요.",
        "ask_on": "작업할 PC: ‘{name}’", "done_on": "작업한 PC: ‘{name}’",
        "moved": "이제 이 대화의 PC 작업은 ‘{name}’에서 할게요.",
    },
    "en": {
        "card": "Pick a PC and I will continue there.", "text": "Type one of these PC names and I will continue there.",
        "off": "PCs that are off: ", "gone": "“{name}” is off right now.",
        "unclear": "PCs that cannot be picked because the name is missing or shared: {names}. "
                   "Give them an alias in My Computer.",
        "nameless": "Unnamed PC", "sent": "This choice was already sent. Please check the result above.",
        "ask_on": "PC to use: “{name}”", "done_on": "PC used: “{name}”",
        "moved": "From now on, PC work in this chat will use “{name}”.",
    },
}


@dataclass(frozen=True, slots=True)
class PcQuestion:
    """물어야 할 때 서버가 아는 것: 켜진 PC와 꺼진 PC의 이름, 방금 고른 PC가 꺼졌으면 그 이름."""

    on: tuple[str, ...]
    off: tuple[str, ...] = ()
    unclear: tuple[str, ...] = ()
    gone: str | None = None


@dataclass(slots=True)
class PcTurn:
    """한 차례에서 정해진 PC. ``question``이 있으면 실행하지 않고 묻는다."""

    messages: list
    user_text: str
    said: str | None = None  # 회원이 실제로 보낸 글. 앞의 질문을 이을 때만 user_text와 다르다.
    device_id: str | None = None
    run_id: str | None = None
    cards: bool = False
    language: str = "ko"
    screen_device: str | None = None
    question: PcQuestion | None = field(default=None)
    asked: Any = None  # 이 차례의 "네"가 답하는 서버의 질문 (pc_yes_answer)
    places: str = ""  # 이 PC에서 열린 곳의 이름표를 첫 모델에게 알리는 글
    unclear: PcQuestion | None = None  # 이름이 분명하지 않아, 파일을 바꾸는 일이면 먼저 물을 것
    target: str = ""  # 화면에서 고른 PC가 아닌 곳에서 할 때 그 PC의 이름
    reply: dict | None = None


def _key(value: Any) -> str:
    return " ".join(value.casefold().split()) if isinstance(value, str) else ""


def _pcs(links: Any) -> list[Mapping[str, Any]]:
    return [link for link in links or () if isinstance(link, Mapping)
            and isinstance(link.get("mesh_node_id"), str)
            and link.get("device_kind") in (None, "", "pc", "phone")]


def _named(text: Any, pcs: Sequence[Mapping[str, Any]]) -> list[str]:
    """글 전체가 PC의 이름(원래 이름 · 별명, 또는 그 가운데 하나)인 PC들."""
    from .pc_device_pairing_store import name_tokens

    said = _key(text)
    if not said:
        return []
    whole = [pc["mesh_node_id"] for pc in pcs if _key(pc.get("label")) == said]
    return whole or [pc["mesh_node_id"] for pc in pcs if said in name_tokens(pc.get("label"))]


def is_pc_question(message: Any) -> bool:
    return (isinstance(message, Mapping) and message.get("role") == "assistant"
            and isinstance(message.get("content"), str)
            and message["content"].startswith(tuple(PROMPTS.values())))


async def begin_pc_turn(
    request: Any, *, uid: str | None, store: Any, raw: Any, messages: list, user_text: str,
    conversation_id: str | None, eligible: bool,
) -> PcTurn:
    """이 차례의 PC를 정할 준비를 한다. 회원이 물음에 PC 이름으로 답했으면 앞의 질문으로 바꿔 잇는다."""
    from .pc_dispatch_wait_window import request_language
    from .pc_yes_answer import asked_change, change_tool
    from .request_contract import declared_a2ui_cards

    asked = raw.get("device_id") if isinstance(raw, Mapping) else None
    turn = PcTurn(list(messages), user_text, cards=declared_a2ui_cards(raw), language=request_language(request),
                  screen_device=asked if isinstance(asked, str) else None)
    if not eligible or uid is None or store is None:
        return turn
    request.state.pc_turn = turn
    if conversation_id is not None and change_tool(getattr(request.state, "pc_confirmation_text", None)) is not None:
        turn.asked = await asked_change(store, uid=uid, conversation_id=conversation_id)
    *before, now = messages
    if (conversation_id is not None and turn.asked is None
            and not getattr(request.state, "used_pc_card", False)
            and not getattr(request.state, "pc_confirmation_is_card", False)):
        from .pc_open_request import open_change_request

        said = await open_change_request(store, uid=uid, conversation_id=conversation_id, before=before, reply=user_text)
        if said is not None:
            # 모델이 지어낸 질문의 "네"는 허락이 아니다. 회원의 부탁으로 돌아가 서버가 묻게 한다.
            turn.messages = [*before, {**now, "content": said}]
            turn.user_text, turn.said, turn.run_id = said, user_text, "chat_pcq_" + uuid.uuid5(
                uuid.NAMESPACE_OID, json.dumps(["pc_open_request", uid, conversation_id, len(before)])).hex
            return turn
    questions = [at for at, message in enumerate(before) if is_pc_question(message)]
    if not questions or conversation_id is None:
        return turn
    from .pc_work_context import linked_pc_targets

    pcs = _pcs(await linked_pc_targets(request, uid))
    names = {at: _named(message.get("content"), pcs) for at, message in enumerate(messages)
             if at > questions[0] and message.get("role") == "user"}
    earlier = [found[0] for at, found in names.items() if len(found) == 1 and at < len(before)]
    turn.device_id = earlier[-1] if earlier else None
    said = names.get(len(before), [])
    if not said:
        return turn
    first = next((at for at in range(questions[-1] - 1, -1, -1)
                  if before[at].get("role") == "user" and not _named(before[at].get("content"), pcs)), None)
    if first is None:
        return turn
    # 물음 하나는 한 번만 이어진다. 번호가 물음마다 정해져 있어 두 번 눌러도, 두 화면에서 눌러도 같은 일이다.
    run_id = "chat_pcq_" + uuid.uuid5(uuid.NAMESPACE_OID, json.dumps(
        ["pc_choice", uid, conversation_id, len(questions)])).hex
    if await store.get_claw_run(uid, run_id) is not None:
        turn.reply = await _already_sent(turn, store, uid=uid, conversation_id=conversation_id, pcs=pcs, said=said)
        return turn
    skipped = {first, *questions, *(at for at, found in names.items() if found)}
    turn.messages = [message for at, message in enumerate(before) if at not in skipped] + [
        {**now, "content": before[first]["content"]}]
    turn.user_text, turn.said, turn.run_id = before[first]["content"], user_text, run_id
    turn.device_id = said[0] if len(said) == 1 else None
    return turn


async def _already_sent(turn, store, *, uid, conversation_id, pcs, said) -> dict:
    from .history import PRODUCT_SCOPE_CHAT

    copy = _COPY[turn.language]
    if len(said) != 1 or said[0] == turn.device_id:
        return {"answer": copy["sent"], "conversation_id": conversation_id, "turn_status": "complete"}
    name = next(pc["label"] for pc in pcs if pc["mesh_node_id"] == said[0])
    answer = copy["moved"].format(name=name)
    await store.append_exchange(uid, conversation_id, turn.user_text, answer, product_scope=PRODUCT_SCOPE_CHAT)
    return {"answer": answer, "conversation_id": conversation_id, "turn_status": "complete"}


async def sent_once(turn: PcTurn, conversation_id: str | None, call: Awaitable[Any]) -> Any:
    """같은 물음에 두 화면이 동시에 답하면 하나만 일한다. 늦은 쪽에는 오류 대신 이미 보냈다고 알린다."""
    from .chat_pc_errors import ChatPCDriveError

    try:
        return await call
    except ChatPCDriveError as exc:
        if turn.run_id is None or exc.code != "chat_pc_run_id_conflict":
            raise
        return already_answered(turn.language, conversation_id)


def already_answered(language: str, conversation_id: str | None) -> Any:
    """이미 답한 물음에 다시 온 답. 일은 하지 않는다."""
    from .chat_pc_drive import _lane_outcome

    return _lane_outcome(_COPY[language]["sent"], conversation_id,
                         turn_status="needs_confirmation", pc_outcome="needs_info")


async def settle_turn_pc(request: Any, *, uid: str, saved: Any) -> str | None:
    """이 차례의 PC. 하나로 정해지지 않으면 물을 것을 남기고 None을 돌려준다."""
    from .mesh_presence_diagnostics import LOAD_OK
    from .pc_device_pairing_store import link_named_in
    from .pc_name_in_words import pcs_in_words, unclear
    from .pc_work_context import (
        SAVED_SELECTION_NONE, SAVED_SELECTION_SELECTED, SAVED_SELECTION_UNCONFIGURED,
        _mesh_presence_probe, linked_pc_targets,
    )
    from .phone_file_lane import device_kind_choice, is_phone_link

    turn = getattr(getattr(request, "state", None), "pc_turn", None)
    if turn is not None and turn.asked is not None and turn.asked.device_id is not None:
        # "네"는 질문한 그 PC에서 하라는 말이다. 그사이 화면의 선택이 바뀌어도 다른 PC로 가지 않는다.
        turn.device_id = turn.asked.device_id
        return turn.device_id
    on_screen = saved.device_id if saved.status == SAVED_SELECTION_SELECTED else None
    if turn is None:
        return on_screen
    if on_screen is None and saved.status not in (SAVED_SELECTION_NONE, SAVED_SELECTION_UNCONFIGURED):
        return None
    turn.question = turn.unclear = None
    turn.target = ""
    links = _pcs(await linked_pc_targets(request, uid))
    kind, candidates = device_kind_choice(links, turn.user_text)
    if kind == "phone_missing":
        return None
    if kind == "pc_missing" and turn.said is None:
        return None
    if kind == "phone" and len(candidates) == 1:
        turn.device_id = candidates[0]["mesh_node_id"]
        return turn.device_id
    if kind == "pc":
        pcs = [pc for pc in links if not is_phone_link(pc)]
        if on_screen not in {pc["mesh_node_id"] for pc in pcs}:
            on_screen = None
    elif kind == "phone":
        pcs = list(candidates)
        on_screen = None
    else:
        pcs = links
    if len(pcs) < 2:
        if on_screen is not None and turn.said is None:
            turn.device_id = None
        return on_screen
    ids = {pc["mesh_node_id"] for pc in pcs}
    named = link_named_in(turn.user_text, pcs)
    if named is not None or unclear(*pcs_in_words(turn.user_text, pcs)):
        # 이번 말에 적힌 이름이 화면에서 고른 PC보다 앞선다. 꺼져 있으면 다른 PC로 바꾸지 않고 묻는다.
        devices = await _selection_devices(request, pcs, now=datetime.now(timezone.utc))
        if devices is not None:
            # 켜졌는지 알 수 없으면 말한 PC로 간다. 실행하는 쪽이 그 PC를 다시 확인한다.
            online, _receipt, read = (await _mesh_presence_probe(request, device_id=named, now=datetime.now(timezone.utc))
                                      if named is not None else (True, None, None))
            if online is not True and read == LOAD_OK:
                turn.question = _question(devices, gone=named)
                return None
            if unclear(*pcs_in_words(turn.user_text, pcs)):
                turn.unclear = _question(devices, gone=None)
    if on_screen is not None:
        picked = named if named is not None else turn.device_id if turn.said is not None else None
        turn.device_id = picked
        if picked is not None and picked != on_screen:
            turn.target = next((pc["label"] for pc in pcs if pc["mesh_node_id"] == picked and pc.get("label")), "")
        return picked or on_screen
    device_id = named or (turn.screen_device if turn.screen_device in ids else None) or turn.device_id
    if named is not None or (device_id is not None and device_id == turn.screen_device):
        turn.device_id = device_id
        return device_id
    devices = await _selection_devices(request, pcs, now=datetime.now(timezone.utc))
    if devices is None:
        return None
    on = [device for device in devices if device.usable]
    if any(device.device_id == turn.device_id for device in on):
        return turn.device_id
    if len(on) == 1 and turn.device_id is None:
        turn.device_id = on[0].device_id
        return turn.device_id
    turn.question = _question(devices, gone=turn.device_id)
    return None


async def _selection_devices(request: Any, pcs: list[Mapping[str, Any]], *, now: datetime) -> list | None:
    """Directory rows for the spoken choice: PCs by presence, an active phone link as usable."""
    from .pc_work_context import PcWorkDevice, _link_devices_with_presence
    from .phone_file_lane import is_phone_link

    pc_rows = [pc for pc in pcs if not is_phone_link(pc)]
    devices = (
        await _link_devices_with_presence(request, pc_rows, now=now) if pc_rows else []
    )
    if devices is None:
        return None
    for phone in (pc for pc in pcs if is_phone_link(pc)):
        label = phone.get("label")
        devices.append(PcWorkDevice(
            device_id=phone["mesh_node_id"],
            name=label if isinstance(label, str) and label else None,
            state="CONNECTED",
            usable=True,
        ))
    return devices


async def pc_name_line(request: Any, *, uid: str, device_id: str | None, done: bool) -> str:
    """파일을 바꾸는 질문과 결과의 끝에 붙이는 PC 이름. PC가 한 대뿐이거나 이름이 없으면 빈 글이다.

    질문의 첫 줄은 그대로 둔다. 엔진이 "네"를 받을 때 그 줄을 견준다.
    """
    from .pc_dispatch_wait_window import request_language
    from .pc_work_context import linked_pc_targets

    pcs = _pcs(await linked_pc_targets(request, uid))
    name = next((pc.get("label") for pc in pcs if pc["mesh_node_id"] == device_id), None)
    if len(pcs) < 2 or not isinstance(name, str) or not name.strip():
        return ""
    return "\n\n" + _COPY[request_language(request)]["done_on" if done else "ask_on"].format(name=name)


def _question(devices, *, gone: str | None) -> PcQuestion:
    keys = [_key(device.name) for device in devices]
    clear, unclear = [], []
    for device, key in zip(devices, keys, strict=True):
        if device.usable:
            (clear if key and keys.count(key) == 1 else unclear).append(device.name or "")
    return PcQuestion(
        on=tuple(clear), unclear=tuple(unclear),
        off=tuple(device.name or "" for device in devices if not device.usable),
        gone=next((device.name for device in devices if device.device_id == gone and not device.usable), None))


def ask_note(request: Any) -> str:
    """모델이 어느 PC인지 스스로 묻거나 이름을 지어내지 않게 한다. PC가 정해졌으면 열린 곳을 알린다."""
    if pending_question(request) is None:
        turn = getattr(getattr(request, "state", None), "pc_turn", None)
        target = getattr(turn, "target", "")
        here = (f"[이번 PC] 이번 작업은 회원이 말한 PC에서 합니다: {json.dumps(target, ensure_ascii=False)}. "
                "화면에서 고른 PC가 아니어도 다시 묻지 마세요.") if target else ""
        return "\n\n".join(part for part in (here, getattr(turn, "places", "")) if part)
    return ("[PC 고르기] 어느 PC에서 할지 아직 정해지지 않았습니다. PC를 묻거나 고르거나 PC 이름을 적지 마세요. "
            "PC 일이면 맞는 PC 도구를 부르세요. 어느 PC인지는 서버가 사용자에게 묻습니다.")


def pending_question(request: Any, *, tool: str | None = None) -> str | None:
    """PC 도구가 골라졌지만 PC가 정해지지 않은 차례의 답. 물을 것이 없으면 None.

    파일을 바꾸는 ``tool``이면 이름이 분명히 하나와 맞아야 한다.
    """
    turn = getattr(getattr(request, "state", None), "pc_turn", None)
    if turn is None:
        return None
    picked = turn.said is not None and turn.device_id is not None
    asked = turn.question or (turn.unclear if tool in _CHANGING_TOOLS and not picked else None)
    if asked is None:
        return None
    language, copy = turn.language, _COPY[turn.language]

    def listed(names: tuple[str, ...]) -> str:
        return ", ".join(name or copy["nameless"] for name in names)

    if not asked.on and not asked.unclear:
        return NO_PC_ON[language]
    notes = ([copy["gone"].format(name=asked.gone)] if asked.gone else []) + (
        [copy["off"] + listed(asked.off)] if asked.off else []) + (
        [copy["unclear"].format(names=listed(asked.unclear))] if asked.unclear else [])
    if (turn.cards and len(asked.on) in CARD_OPTIONS
            and all(len(name) <= CARD_LABEL_CHARS for name in asked.on)):
        card = json.dumps(_card(asked.on, [copy["card"], *notes]), ensure_ascii=False)
        return f"{PROMPTS[language]}\n\n```a2ui\n{card}\n```"
    lines = [PROMPTS[language], *([copy["text"], "", *("- " + name for name in asked.on), ""] if asked.on else []), *notes]
    return "\n".join(lines).strip()


def _card(names: Sequence[str], notes: Sequence[str]) -> dict:
    parts, texts, buttons = [], [], []
    for at, note in enumerate(notes):
        texts.append(f"note_{at}")
        parts.append({"id": f"note_{at}", "component": "Text", "text": note, **({"variant": "caption"} if at else {})})
    for at, name in enumerate(names):
        buttons.append(f"pc_{at}")
        parts += [{"id": f"name_{at}", "component": "Text", "text": name},
                  {"id": f"pc_{at}", "component": "Button", "child": f"name_{at}",
                   "action": {"event": {"name": f"choose_pc_{at}", "userMessage": name}}}]
    return {"version": "1.0", "createSurface": {
        "surfaceId": "pc_choice_card", "catalogId": "padiem-chat-v1", "dataModel": {}, "components": [
            {"id": "root", "component": "Card", "child": "box"},
            {"id": "box", "component": "Column", "children": [*texts, "pcs"]},
            {"id": "pcs", "component": "Row", "children": buttons}, *parts]}}


__all__ = [
    "PROMPTS", "PcTurn", "already_answered", "ask_note", "begin_pc_turn", "is_pc_question", "pc_name_line", "pending_question", "sent_once",
    "settle_turn_pc",
]
