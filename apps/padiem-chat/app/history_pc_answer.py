"""PC 일 하나에서 회원에게 보일 답. PC가 보낸 원문과 가려 읽는다.

PC가 보낸 원문은 명령마다 대화의 기록으로 남는다. 다음 질문에서 모델이 읽는 자료다. 회원의 답 자리에는
그 일이 스스로 저장한 답만 보이고, 답 없이 끝난 일은 어디까지 했는지를 짧게 말한다.

화면이 기다리는 시간이 끝난 뒤에도 엔진이 일하고 있으면 실행 기록에 표시해 둔다. 표시가 있는 동안은
명령이 다 끝났어도 끝난 일로 닫지 않는다.
"""
from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
import logging
from typing import Any

from .history_constants import CONNECTOR_RUN_TITLE_PREFIX, PC_CONTINUED_PREFIX
from .history_ids import general_answer_message_id
from .history_mesh_original import _MESH_RESULT_MESSAGE_ID_RE
from .history_text import _now_iso
from .pc_dispatch_ttl import answer_window_ended
from .pc_display_name import COMMAND_HEADER_PLAIN, COMMAND_HEADER_SUFFIX
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)

#: 한 차례에 명령을 여러 번 보내고 마지막에 답을 따로 저장하는 일.
_ANSWERED_ACTIONS = frozenset({"pc_drive_query", "pc_files_query", "pc_browser_query"})
#: 결과를 받는 길(oracle_mesh_result_projection)이 원문 앞에 붙이는 머리글.
_RECORD_HEADS = ("PC 파일 읽기 결과", "PC 파일 읽기 작업이 실패했습니다.", "로컬 러너 작업", COMMAND_HEADER_PLAIN)
_ENDED = frozenset({"completed", "failed", "timed_out"})
#: 실행 기록의 요약 맨 앞에 두는 표시. 뒤에 적은 때가 붙고, 명령의 요약은 그 뒤에 온다.
ANSWER_COMING = "answer_coming@"
_MARK_CHARS = len(ANSWER_COMING + _now_iso())
_WORK = {
    "ko": {"pc_drive_query": "드라이브 확인", "pc_files_query": "PC 파일 작업", "pc_browser_query": "PC 브라우저 작업"},
    "en": {"pc_drive_query": "drive check(s)", "pc_files_query": "PC file step(s)", "pc_browser_query": "PC browser step(s)"},
}


def unfinished_text(action: object, done: int, *, language: str = "ko") -> str:
    """답 없이 끝난 일. 무엇까지 했고 무엇을 못 했는지만 말한다."""
    if language == "en":
        work = _WORK["en"].get(action, "PC step(s)")
        did = f"{done} {work} finished, but " if done else "The PC work did not finish, and "
        return did + "no answer to your question could be made. Please check and ask again."
    work = _WORK["ko"].get(action, "PC 작업")
    did = f"{work} {done}개는 마쳤지만, " if done else "PC 작업을 끝내지 못해 "
    return did + "물어보신 것에 대한 답은 만들지 못했어요. 확인한 뒤 다시 물어봐 주세요."


def own_message_ids(run_id: str) -> tuple[str, ...]:
    """이 일이 스스로 저장하는 답의 번호. 명령의 원문은 여기에 없다."""
    return (run_id + "_final", run_id + "_answer", run_id + "_notice", run_id + "_saved",
            general_answer_message_id(run_id + ":chat-stream-answer"))


def _answers_itself(run: Mapping[str, Any]) -> bool:
    return (run.get("action") in _ANSWERED_ACTIONS
            and not str(run.get("title") or "").startswith(CONNECTOR_RUN_TITLE_PREFIX))


def is_pc_record(message_id: object, content: object) -> bool:
    """명령 하나가 남긴 원문인가. 보통 답도 번호의 모양은 같아서 서버가 붙인 머리글까지 본다."""
    if not _MESH_RESULT_MESSAGE_ID_RE.fullmatch(str(message_id)) or not isinstance(content, str):
        return False
    head = content.lstrip().split("\n", 1)[0].rstrip()
    return head.startswith(_RECORD_HEADS) or head.endswith(COMMAND_HEADER_SUFFIX)

def member_pc_result(content: object) -> str | None:
    """Plain-language member view of a stored Mesh command result.

    Keep the durable message untouched: it is the verified record consumed by
    follow-up turns and connector lanes. This is only a projection at the
    member conversation boundary.
    """
    if not isinstance(content, str):
        return None
    lines = content.splitlines()
    if not lines or not (lines[0].endswith(COMMAND_HEADER_SUFFIX)
                         or lines[0] == COMMAND_HEADER_PLAIN):
        return None
    status = next((line.partition(":")[2].strip()
                   for line in lines if line.startswith("종료 상태:")), "")
    code = next((line.partition(":")[2].strip()
                 for line in lines if line.startswith("종료 코드:")), "")
    start = next((i for i, line in enumerate(lines)
                  if line.startswith("--- 출력 시작 ---")), None)
    end = next((i for i, line in enumerate(lines)
                if line.startswith("--- 출력 끝 ---")), None)
    output = "\n".join(lines[start + 1:end]).strip() if start is not None and end is not None and end > start else ""
    # Exit status strings and shell framing are implementation details. A
    # failed operation still names the outcome and carries its observed cause.
    if status == "exited" and code == "0":
        return "PC에서 요청한 작업을 마쳤어요." + ("\n결과:\n" + output if output else "")
    if status == "exited":
        reason = (" PC에서 실패 이유를 출력하지 않았습니다." if not output
                  else " PC가 돌려준 내용: " + output)
        return f"PC에서 작업을 마치지 못했어요. 종료 코드 {code or '확인되지 않음'}." + reason
    reason = output or status or "응답을 받지 못했습니다."
    return "PC 작업을 완료하지 못했어요. 까닭: " + reason


async def mark_answer_coming(store: Any, *, user_id: str, run_id: str) -> None:
    """화면은 떠났지만 답을 기다리는 쪽이 지금 살아 있다. 이미 끝난 일에는 적지 않는다."""
    mark = ANSWER_COMING + _now_iso()
    await store._run(
        "UPDATE claw_run_history SET result_summary=CASE WHEN COALESCE(result_summary,'')='' THEN ? "
        "WHEN result_summary LIKE ? THEN ? || substr(result_summary, ?) "
        "ELSE ? || '; ' || result_summary END WHERE run_id=? AND user_id=? AND status IN ('pending','running')",
        mark, ANSWER_COMING + "%", mark, _MARK_CHARS + 1, mark, run_id, user_id)


async def clear_answer_coming(store: Any, *, user_id: str, run_id: str) -> None:
    await store._run(
        "UPDATE claw_run_history SET result_summary=CASE WHEN length(result_summary)<=? THEN NULL "
        "ELSE substr(result_summary, ?) END WHERE run_id=? AND user_id=? AND result_summary LIKE ?",
        _MARK_CHARS, _MARK_CHARS + len("; ") + 1, run_id, user_id, ANSWER_COMING + "%")


def answer_coming(run: Any, *, now: datetime | None = None) -> bool:
    """답을 기다리는 쪽이 살아 있는가. 서버가 꺼지면 표시가 새로워지지 않아, 답 시간 하나가 지나면 믿지 않는다."""
    summary = str(run.get("result_summary") or "") if isinstance(run, Mapping) else ""
    if not summary.startswith(ANSWER_COMING):
        return False
    marked = {"updated_at": summary[len(ANSWER_COMING):_MARK_CHARS]}
    return not answer_window_ended(marked, now=(now or datetime.now(timezone.utc)).timestamp())


async def saved_answer(store: Any, *, user_id: str, run_id: str, conversation_id: str) -> str | None:
    """이 일이 저장한 답. 원문은 돌려주지 않는다."""
    ids = own_message_ids(run_id)
    row = await store._first(
        "SELECT m.content FROM messages m JOIN conversations c ON c.id=m.conversation_id "
        f"WHERE m.id IN ({','.join('?' * len(ids))}) AND m.role='assistant' AND c.id=? AND c.user_id=? "
        "AND c.deleted_at IS NULL ORDER BY m.sequence_number DESC LIMIT 1", *ids, conversation_id, user_id)
    content = row.get("content") if isinstance(row, Mapping) else None
    return content if isinstance(content, str) and content else None


async def finished_commands(store: Any, *, user_id: str, run_id: str) -> int:
    state = await store.get_oracle_mesh_run_open_state(user_id=user_id, run_id=run_id)
    rows = state.get("dispatches") if isinstance(state, Mapping) else None
    return sum(1 for row in rows or () if row.get("state") == "done")


async def answer_of_run(
    store: Any, *, user_id: str, run_id: str, conversation_id: str, language: str = "ko",
) -> dict[str, Any] | None:
    """결과를 묻는 화면에 줄 답. 답을 따로 저장하지 않는 일이면 None이다."""
    run = await store._first(
        "SELECT action, title FROM claw_run_history WHERE run_id=? AND user_id=?", run_id, user_id)
    if not isinstance(run, Mapping) or not _answers_itself(run):
        return None
    answer = await saved_answer(store, user_id=user_id, run_id=run_id, conversation_id=conversation_id)
    if answer is not None:
        return {"answer": answer, "answer_source": "pc_command_result"}
    done = await finished_commands(store, user_id=user_id, run_id=run_id)
    return {"answer": unfinished_text(run["action"], done, language=language),
            "answer_source": "pc_command_result", "unfinished": True}


async def with_member_answers(
    store: Any, conversation: Mapping[str, Any], *, user_id: str, language: str = "ko",
) -> Mapping[str, Any]:
    """회원이 보는 대화. PC 원문을 빼고, 답 없이 끝난 일은 그 자리에 짧은 말을 둔다."""
    if not callable(getattr(store, "_all", None)) or not conversation.get("messages"):
        return conversation
    try:
        runs = await store._all(
            "SELECT run_id, action, title, status, created_at, result_summary FROM claw_run_history "
            "WHERE conversation_id=? AND user_id=? ORDER BY created_at, rowid", conversation["id"], user_id)
        if not any(_answers_itself(run) for run in runs):
            return conversation
        rows = await store._all(
            "SELECT id, role, created_at FROM messages WHERE conversation_id=? "
            "AND role IN ('user','assistant') ORDER BY sequence_number ASC", conversation["id"])
    except Exception as exc:
        log_swallowed_failure(_LOG, event="history_pc_answer", stage="member_view", exc=exc)
        return conversation
    return {**conversation, "messages": _member_messages(conversation["messages"], rows, runs, language)}


def _member_messages(messages: list, rows: list, runs: list, language: str) -> list:
    raw = _raw_rows(messages, rows, runs)
    told = _told_instead(rows, raw, language)
    shown = []
    for at, message in enumerate(messages):
        if at in told:
            shown.append({"role": "assistant", "content": told[at]})
        elif (at not in raw and message.get("role") == "assistant"
              and (plain := member_pc_result(message.get("content"))) is not None):
            shown.append({**message, "content": plain})
        elif at not in raw:
            shown.append(message)
    return shown


def _raw_rows(messages: list, rows: list, runs: list) -> dict[int, Mapping[str, Any]]:
    """원문이 놓인 자리와 그 원문을 부른 일."""
    raw = {}
    for at, (message, row) in enumerate(zip(messages, rows)):
        if row["role"] != "assistant" or not is_pc_record(row["id"], message.get("content")):
            continue
        owner = next((run for run in reversed(runs) if str(run["created_at"]) <= str(row["created_at"])), None)
        if owner is not None and _answers_itself(owner):
            raw[at] = owner
    return raw


def _told_instead(rows: list, raw: dict[int, Mapping[str, Any]], language: str) -> dict[int, str]:
    """답 없이 끝난 일마다, 원문이 처음 놓인 자리에 둘 말."""
    ids = {str(row.get("id")) for row in rows}
    told, seen = {}, set()
    for at, run in raw.items():
        run_id = run["run_id"]
        if run_id in seen:
            continue
        seen.add(run_id)
        if str(run.get("result_summary") or "").startswith(PC_CONTINUED_PREFIX):
            continue  # 답은 이어서 하는 일이 한다
        if run["status"] not in _ENDED or ids.intersection(own_message_ids(run_id)) or _answered(rows, raw, at):
            continue
        done = {str(rows[i]["id"]).split("_p")[0] for i, owner in raw.items() if owner is run}
        told[at] = unfinished_text(run["action"], len(done), language=language)
    return told


def _answered(rows: list, raw: dict[int, Any], at: int) -> bool:
    """같은 질문 아래에 이미 다른 답이 있는가. 권한을 알리는 말은 답이 아니다."""
    start = next((i for i in range(at, -1, -1) if rows[i]["role"] == "user"), -1) + 1
    end = next((i for i in range(at, len(rows)) if rows[i]["role"] == "user"), len(rows))
    return any(i not in raw and not str(rows[i]["id"]).endswith("_scope") for i in range(start, end))


__all__ = [
    "ANSWER_COMING", "answer_coming", "answer_of_run", "clear_answer_coming", "finished_commands",
    "is_pc_record", "mark_answer_coming", "own_message_ids", "saved_answer", "unfinished_text", "with_member_answers",
]
