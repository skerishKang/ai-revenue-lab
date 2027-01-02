"""Gather the changes the model proposes in a Chat turn into one confirm card.

A change that would be asked about is not asked at once: it is noted, the model is
told it has not run, and when the model finishes the server shows everything
noted on one card. Nothing runs here. The card carries the noted actions with a
server signature, so the "네" that follows runs exactly them.
"""
from __future__ import annotations

from collections.abc import Mapping
import hashlib
import hmac
import json
import re

from kagent.pc_query_adapter import PC_CHAT_REQUEST_SCOPE_TOOLS, PCQueryStepError
from kagent.pc_remote_tools import operation_actions
from app.pc_action_harness import _normal, _observation_paths

_COLLECTED = {"claw.pc.mkdir": "mkdir", "claw.pc.move_file": "move"}
_SEPARATE = frozenset({"claw.pc.write_file", "claw.pc.edit_file", "claw.pc.delete_file"})
_TOOL = {operation: tool_id for tool_id, operation in _COLLECTED.items()}
_PLAN_LIMIT = 200  # tier-limit-keep: 3 확인 카드 한 장을 화면이 읽을 수 있는 크기; 이용량 한도가 아님
_SHOWN_NAMES = 4
_SHOWN_FOLDERS = 8
_BLOCK = re.compile(r"```a2ui\s*([\s\S]*?)```")

PLAN_GUIDE = (
    "Folder creation and moves are gathered into one plan that the user approves once; a gathered change "
    "has not run. Give every change the request needs, one per step or several at once with "
    "claw.pc.batch, then complete. "
)
_NOTED = ("계획에 담았음. 아직 실행하지 않았음. 더 있으면 이어서 도구를 부르고, 다 냈으면 complete로 마칠 것.")
_NOT_RUN = "이 동작은 계획과 함께 실행하지 않음. 남은 폴더 만들기와 옮기기를 내고 complete로 마칠 것."
_NOTHING_NOTED = ("아직 아무것도 바꾸지 않았고 계획에 담긴 것도 없음. 바꿀 일이 있으면 지금 도구를 부를 것"
                  "(바로 실행되지 않고 계획에 담김). 없으면 complete로 마칠 것.")


class PlanCard(dict):
    """The server's own closing step; a model answer can never be one."""


def _sign(secret: str, text: str, rows) -> str:
    body = json.dumps([text, rows], ensure_ascii=False, separators=(",", ":"))
    return hmac.new(secret.encode(), ("pc-plan:" + body).encode(), hashlib.sha256).hexdigest()


def signed_plan_actions(shown: str, secret) -> list[dict] | None:
    """The actions on a card this server signed, else None."""
    found = _BLOCK.search(shown) if isinstance(shown, str) and isinstance(secret, str) else None
    if found is None:
        return None
    try:
        payload = json.loads(found.group(1))
        rows, sig = payload["plan"]["rows"], payload["plan"]["sig"]
        if not hmac.compare_digest(_sign(secret, payload["text"], rows), sig):
            return None
        return [{"op": op, "path": path, **({"destination": to} if op == "move" else {})}
                for op, path, to in rows]
    except (KeyError, TypeError, ValueError):
        return None


def _parts(path: str) -> tuple[str, str]:
    parent, _, name = path.replace("\\", "/").rstrip("/").rpartition("/")
    return parent, name


def _listed(values: list[str], limit: int) -> str:
    rest = len(values) - limit
    return ", ".join(values[:limit]) + (f" 외 {rest}개" if rest > 0 else "")


def unplanned_count(rows, observations) -> int:
    """Files in the listed folder the plan moves from that the plan leaves there.

    A listing names files relative to the folder it listed, so a listing belongs to
    the plan when it shows a file the plan moves; a plan that only makes folders
    takes the single listing of the turn.
    """
    planned = {_parts(_normal(path))[1] for op, path, _to in rows if op == "move"}
    listings = [names for names in ({_parts(_normal(path))[1] for path in _observation_paths((row,))
                                     if isinstance(path, str)} for row in observations) if names]
    mine = [names for names in listings if names & planned] if planned else listings if len(listings) == 1 else []
    return len(set().union(*mine) - planned) if mine else 0


def card_text(rows, *, unplanned: int, separate: int, after_reading: bool) -> str:
    made = [path for op, path, _to in rows if op == "mkdir"]
    moved = [(path, to) for op, path, to in rows if op == "move"]
    parents = {_parts(path)[0] for path in made} | {_parts(path)[0] for path, _to in moved}
    base = next(iter(parents)) if len(parents) == 1 else ""

    def place(folder: str) -> str:
        if base and folder.startswith(base + "/"):
            return folder[len(base) + 1:]
        return folder or "."

    groups: dict[str, list[str]] = {}
    renamed = []
    for path, to in moved:
        (source_parent, name), (folder, new_name) = _parts(path), _parts(to)
        if name == new_name:
            groups.setdefault(place(folder), []).append(name)
        elif "." in name and "." not in new_name:
            groups.setdefault(place(to.replace("\\", "/").rstrip("/")), []).append(name)
        elif folder == source_parent:
            renamed.append(f"{name} → {new_name}")
        else:
            renamed.append(f"{name} → {place(folder)}/{new_name}")
    asked = "폴더를 만들고 파일을 옮길까요" if made and moved else "파일을 옮길까요" if moved else "폴더를 만들까요"
    lines = [("읽은 자료를 바탕으로 세운 계획이에요. " if after_reading else "")
             + f"아직 아무것도 바꾸지 않았어요. 아래대로 {asked}?"]
    if base:
        lines.append(f"위치: {base}")
    if made:
        lines.append(f"만들 폴더 {len(made)}개: " + _listed([place(p.replace('\\', '/')) for p in made], _SHOWN_FOLDERS))
    if moved:
        lines.append(f"옮길 파일 {len(moved)}개")
        shown = list(groups.items())
        lines += [f"- {folder} 폴더로 {len(names)}개: {_listed(names, _SHOWN_NAMES)}"
                  for folder, names in shown[:_SHOWN_FOLDERS]]
        if len(shown) > _SHOWN_FOLDERS:
            lines.append(f"- 외 {len(shown) - _SHOWN_FOLDERS}개 폴더")
        if renamed:
            lines.append(f"- 이름 바꾸기 {len(renamed)}개: {_listed(renamed, _SHOWN_NAMES)}")
    if unplanned:
        lines.append(f"같은 폴더의 파일 {unplanned}개는 계획에 없어 그대로 둡니다.")
    if separate:
        lines.append(f"저장·고치기·지우기 {separate}건은 이 계획에 넣지 않았어요. 끝난 뒤 따로 말씀해 주세요.")
    return "\n".join(lines)


class PcPlanCollectMixin:
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.plan_secret = None
        self._collected: dict[tuple, dict] = {}
        self._collect_feedback: list[dict] = []
        self._separate: set[tuple] = set()
        self._repeats = 0
        self._nudged = False
        inner = self._select_step

        async def select_step(*, context, compiled_profile, observations):
            return await self._collecting_step(inner, context, compiled_profile, observations)

        self._select_step = select_step

    def collects_plan(self) -> bool:
        """Only a Chat turn admitted to change files, with no confirmed plan already running."""
        return (bool(self.plan_secret) and getattr(self, "_pc_gateway", None) is None
                and getattr(self, "_plan_state", None) is None
                and self._request_scope_enabled and self._scope_table is PC_CHAT_REQUEST_SCOPE_TOOLS
                and getattr(self, "_required_action", None) == "write"
                and self.scope_state.get("claim", {}).get("admitted") == "files_write")

    async def _collecting_step(self, inner, context, compiled_profile, observations):
        while True:
            try:
                decision = await inner(context=context, compiled_profile=compiled_profile,
                                       observations=tuple(observations) + tuple(self._collect_feedback))
            except PCQueryStepError:
                if not self._collected:
                    raise
                return self._close_plan(observations)
            if not self.collects_plan() or not isinstance(decision, Mapping):
                return decision
            if decision.get("action") == "complete":
                if self._collected:
                    return self._close_plan(observations)
                if self._worth_a_nudge(decision, observations):
                    self._nudged = True
                    self._collect_feedback.append({"event": "nothing_planned", "note": _NOTHING_NOTED})
                    continue
                return decision
            if decision.get("action") != "tool" or not self._note(decision, observations):
                return decision
            if self._repeats >= 2 or len(self._collected) >= _PLAN_LIMIT:  # tier-limit-keep: 3 위 카드 크기와 같음
                return self._close_plan(observations)

    def _worth_a_nudge(self, decision, observations) -> bool:
        """A change was asked for, files were listed, and the model only talked about it."""
        tools = {row.get("tool_id") for row in observations if isinstance(row, Mapping)}
        return (not self._nudged and decision.get("needs_info") is not True
                and "claw.pc.list_files" in tools and not tools & (set(_COLLECTED) | _SEPARATE)
                and bool(_observation_paths(observations)))

    def _proposed(self, decision) -> list[tuple]:
        tool_id, arguments = decision.get("tool_id"), decision.get("arguments")
        if tool_id in _COLLECTED or tool_id in _SEPARATE:
            return [(tool_id, arguments)]
        if tool_id not in {"claw.pc.batch", "claw.pc.start_job"} or not isinstance(arguments, Mapping):
            return []
        try:
            return list(operation_actions(arguments, batch=tool_id == "claw.pc.batch"))
        except (TypeError, ValueError):
            return []

    def _would_ask(self, tool_id, arguments, observations):
        """What this one action would be asked as; None when it is refused or needs no question."""
        try:
            step = self._decision({"action": "tool", "tool_id": tool_id, "arguments": arguments}, observations)
            return None if step.invocation is not None else (step.answer, self.pc_outcome)
        except PCQueryStepError:
            return None
        finally:
            self.pc_outcome = self.pc_failure_reason = None

    def _note(self, decision, observations) -> bool:
        """Keep the changes this step proposes. False leaves the step to run or be asked as before."""
        proposed = self._proposed(decision)
        changes = [(tool_id, arguments) for tool_id, arguments in proposed
                   if tool_id in _COLLECTED or tool_id in _SEPARATE]
        if not changes:
            return False
        noted, repeated, separate = 0, 0, 0
        for tool_id, arguments in changes:
            if not isinstance(arguments, Mapping):
                continue
            path = arguments.get("path")
            to = arguments.get("destination") if tool_id == "claw.pc.move_file" else ""
            if not isinstance(path, str) or not path.strip() or not isinstance(to, str):
                continue
            if tool_id in _SEPARATE:
                if self._collected:
                    self._separate.add((tool_id, _normal(path)))
                    separate += 1
                continue
            key = (tool_id, _normal(path))
            held = self._collected.get(key)
            if held is not None and _normal(held["row"][2]) == _normal(to):
                repeated += 1
                continue
            asked = self._would_ask(tool_id, dict(arguments), observations)
            if asked is None and not (self._collected and self._in_scope(tool_id, arguments, observations)):
                continue
            self._collected[key] = {"row": [_COLLECTED[tool_id], path, to],
                                    "asked": asked or (None, None)}
            noted += 1
        if not (noted or repeated or separate):
            return False
        self._repeats = 0 if noted else self._repeats + 1
        note = {"event": "planned_not_executed", "executed": False, "planned": len(self._collected),
                "note": _NOTED}
        if repeated and not noted:
            note["note"] = "이미 계획에 담긴 동작임. " + _NOTED
        if separate:
            note["note"] = _NOT_RUN
        if len(proposed) > len(changes):
            note["reads_not_run"] = "함께 낸 읽기는 실행하지 않았음. 필요하면 따로 부를 것."
        self._collect_feedback.append(note)
        return True

    def _in_scope(self, tool_id, arguments, observations) -> bool:
        """An action that needs no question of its own still waits once a plan has begun."""
        try:
            step = self._decision({"action": "tool", "tool_id": tool_id, "arguments": dict(arguments)},
                                  observations)
            return step.invocation is not None
        except PCQueryStepError:
            return False

    def _close_plan(self, observations) -> PlanCard:
        held = list(self._collected.values())
        rows = [item["row"] for item in held]
        if len(rows) == 1 and held[0]["asked"][0]:
            answer, outcome = held[0]["asked"]
            if self._separate:
                answer += (f"\n\n저장·고치기·지우기 {len(self._separate)}건은 함께 하지 않아요. "
                           "끝난 뒤 따로 말씀해 주세요.")
            return PlanCard(action="pc_plan", answer=str(answer), outcome=outcome)
        after_reading = any(str(item["asked"][0]).startswith("읽은 자료에 이어") for item in held)
        text = card_text(rows, unplanned=unplanned_count(rows, observations),
                         separate=len(self._separate), after_reading=after_reading)
        card = {"card": "confirm", "text": text, "yes": "네, 진행", "no": "아니요",
                "plan": {"rows": rows, "sig": _sign(self.plan_secret, text, rows)}}
        answer = "```a2ui\n" + json.dumps(card, ensure_ascii=False) + "\n```"
        return PlanCard(action="pc_plan", answer=answer, outcome="needs_confirmation")


__all__ = ["PLAN_GUIDE", "PcPlanCollectMixin", "PlanCard", "card_text", "signed_plan_actions",
           "unplanned_count"]
