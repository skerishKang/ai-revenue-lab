"""끝 신호까지 온 채팅 답 하나의 마무리: 저장하고, 화면에 끝났다고 알린다."""
from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

from .answer_save_truth import answer_cut_short, answer_not_saved, keep_cut_answer
from .chat_stream_timing import ended_in_error
from .claw_general_run_history import project_completed_chat_turn
from .harness_tool_rules import strip_turn_status_footer, turn_status_fields
from .history import HistoryForbidden
from .public_chat import public_evidence


async def finished_answer_frames(
    request: Any, *, timing: Any, guard: Any, parts: list[str], event: Any,
    notice: dict[str, Any], prepared: Any, drive_sources: Any, sources: Any, saving: bool,
    question: str | None, project_id: str | None, project: Any, project_files_used: int,
) -> AsyncIterator[tuple[str, dict[str, Any]]]:
    """(신호 이름, 값)을 차례로 낸다. ``event``는 모델의 마지막 신호다: 길이에서 잘렸으면 일부 답으로 남긴다."""
    text = "".join(parts)
    done: dict[str, Any] = {"done": True, **turn_status_fields(text)}
    if "turn_status" not in done and answer_cut_short(event) is False and text.strip():
        done["turn_status"] = "complete"
    done.update(notice)
    if prepared is not None:
        done["answer_status"] = "answered_with_evidence"
        done["evidence"] = public_evidence(prepared.evidence)
        done["tool"] = {"id": "web_search", "title": "웹 검색"}
    if drive_sources:
        done["answer_status"] = "answered_with_evidence"
        done["evidence"] = sources
    if answer_cut_short(event):
        done.update(await keep_cut_answer(guard, text, done.get("evidence")))
    elif saving:
        answer = strip_turn_status_footer(text)
        try:
            # #9632 후속: 방금 실패로 저장된 턴의 답변 자리를 성공 답변으로 바꾼다(질문 중복 방지).
            saved_id = await guard.success(answer, done.get("evidence"), retry=True)
        except HistoryForbidden:
            ended_in_error(timing, "conversation_gone")
            yield "error", {"error": {"code": "conversation_not_found", "message": "대화를 찾을 수 없습니다."}}
            return
        except Exception as exc:
            saved_id = None
            done.update(answer_not_saved(request, exc, stage="stream_answer"))
        if saved_id is not None:
            done["conversation_id"] = saved_id
            if project_id is not None:
                done["project_id"] = project_id
                done["project"] = {"id": project.id, "name": project.name} if project is not None else None
        # #7297 공통 실행 기록 투영
        await project_completed_chat_turn(
            request, user_text=question, answer=answer, conversation_id=saved_id,
            action="web_search" if done.get("answer_status") == "answered_with_evidence" else "general")
    if project_files_used:
        done["project_files_used"] = project_files_used
    yield "done", done


__all__ = ["finished_answer_frames"]
