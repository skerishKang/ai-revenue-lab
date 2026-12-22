"""A plain progress checkpoint when a PC turn cannot safely continue in context.

This is not an error projection: the turn has verified observations, and the
answer tells the owner what was checked, what is next, and how to resume. The
next conversation turn already contains this answer, so the same PC scope can
continue there without a new store or a hidden retry.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
import json
import re

_ACTION_LABELS = {
    "claw.pc.query_drives": "드라이브",
    "claw.pc.list_files": "폴더 목록",
    "claw.pc.search_files": "파일 이름 검색",
    "claw.pc.search_contents": "파일 내용 검색",
    "claw.pc.read_file": "파일 읽기",
    "claw.pc.read_file_chunk": "파일 구간 읽기",
    "claw.pc.read_output": "보관된 출력",
    "claw.pc.search_output": "보관된 출력 검색",
    "claw.pc.write_file": "파일 저장",
    "claw.pc.move_file": "파일 이동",
    "claw.pc.delete_file": "파일 삭제",
    "claw.pc.mkdir": "폴더 만들기",
    "claw.pc.start_job": "백그라운드 작업",
    "claw.pc.job_status": "작업 상태",
    "claw.pc.job_output": "작업 출력",
    "claw.pc.batch": "여러 파일 작업",
    "claw.pc.recall_context": "이전 대화 원문",
}


def _path_of(output: Mapping) -> str:
    for key in ("path", "relative_path", "file_path", "root", "destination"):
        value = output.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _output_row(observation: Mapping) -> Mapping:
    output = observation.get("output")
    row = dict(output) if isinstance(output, Mapping) else {}
    inner = row.get("output")
    if isinstance(inner, str) and inner.lstrip().startswith("{"):
        try:
            parsed = json.loads(inner)
        except (TypeError, ValueError):
            parsed = None
        if isinstance(parsed, Mapping):
            for key, value in parsed.items():
                row.setdefault(key, value)
    return row


def _int_value(row: Mapping, key: str) -> int | None:
    value = row.get(key)
    return value if type(value) is int and value >= 0 else None


def _read_progress(observations: Sequence[Mapping]) -> str:
    chunks = 0
    path = ""
    furthest = -1
    total: int | None = None
    eof = False
    for observation in observations:
        if not isinstance(observation, Mapping):
            continue
        tool_id = observation.get("tool_id")
        if tool_id not in {"claw.pc.read_file_chunk", "claw.pc.read_file"}:
            continue
        row = _output_row(observation)
        candidate = _path_of(row)
        if candidate:
            path = candidate
        if tool_id == "claw.pc.read_file_chunk":
            chunks += 1
            next_offset = _int_value(row, "next_offset")
            if next_offset is not None and next_offset > furthest:
                furthest = next_offset
        else:
            bytes_read = _int_value(row, "content_bytes")
            if bytes_read is not None:
                furthest = max(furthest, bytes_read)
                total = total if total is not None else bytes_read
        size = _int_value(row, "size_bytes")
        if size is not None:
            total = size
        if row.get("eof") is True:
            eof = True
    if chunks == 0 and furthest < 0:
        return ""
    label = "파일 구간 읽기" if chunks else "파일 읽기"
    where = ""
    if total is not None and furthest >= 0:
        where = " (" + f"{total:,}바이트 중 {furthest:,}바이트까지 확인"
        if eof or total == furthest:
            where += ", 끝까지 확인)"
        else:
            where += ", 아직 남음)"
    elif furthest >= 0 and chunks:
        where = f" ({furthest:,}바이트까지 확인)"
    if path:
        label += ": " + path
    return label + where


def _is_code_request(text: object) -> bool:
    return isinstance(text, str) and re.search(
        r"(코드|소스|원문|그대로\s*보여|script|source\s*code|\bcode\b)",
        text, re.IGNORECASE,
    ) is not None


_TOOL_NAME = re.compile(r"claw\.pc\.[a-z_]+|pc_shell_read|pc_(?:files|output)_[a-z_]+")
_CODE_LIKE = re.compile(
    r"(?m)^\s*(?:def|class|function|import|from|const|let|var|return|#include|package)"
)
_CHUNK_KEYS = frozenset({
    "ok", "unit", "size_bytes", "offset", "next_offset", "eof", "text",
    "partial", "text_chars", "encoding", "truncated", "truncation_reason",
    "has_more", "next_cursor", "source_complete",
})
_CHUNK_REQUIRED = frozenset({
    "ok", "unit", "size_bytes", "offset", "next_offset", "eof", "text",
})
_LINE_KEYS = frozenset({
    "ok", "unit", "size_bytes", "start_line", "line_count", "text", "eof",
    "partial", "truncated", "truncation_reason", "has_more", "next_cursor",
    "source_complete",
})
_LINE_REQUIRED = frozenset({
    "ok", "unit", "size_bytes", "start_line", "line_count", "text", "eof",
    "truncated", "source_complete",
})


def _is_tool_envelope(value: object) -> bool:
    if isinstance(value, dict):
        keys = set(value)
        tool_id = value.get("tool_id")
        if (isinstance(tool_id, str) and tool_id.startswith("claw.pc.")
                and "output" in keys):
            return True
        if keys - {"needs_info"} == {"action", "answer"} and value.get("action") == "complete":
            return isinstance(value.get("answer"), str)
        if _CHUNK_REQUIRED <= keys <= _CHUNK_KEYS:
            return True
        if _LINE_REQUIRED <= keys <= _LINE_KEYS:
            return True
        return False
    if isinstance(value, list):
        return bool(value) and all(_is_tool_envelope(item) for item in value)
    return False


def _unwrap(value: object) -> str:
    if isinstance(value, dict):
        tool_id = value.get("tool_id")
        if isinstance(tool_id, str) and tool_id.startswith("claw.pc."):
            return _unwrap(value.get("output"))
        for key in ("answer", "text", "content", "message", "output"):
            inner = value.get(key)
            if isinstance(inner, str):
                stripped = inner.strip()
                if stripped.startswith(("{", "[")):
                    try:
                        nested = _unwrap(json.loads(stripped))
                    except (TypeError, ValueError):
                        nested = ""
                    if nested:
                        return nested
                return inner
            if isinstance(inner, (dict, list)):
                nested = _unwrap(inner)
                if nested:
                    return nested
        return ""
    if isinstance(value, list):
        parts = [_unwrap(item) for item in value]
        return "\n".join(part for part in parts if part)
    if isinstance(value, str):
        return value
    return ""


def plain_user_answer(text: object, *, user_text: object = "") -> str:
    """Unwrap only a definite tool envelope; keep file content and code intact."""
    if not isinstance(text, str):
        return ""
    raw = text.strip()
    if not raw:
        return raw
    if raw.startswith(("{", "[")):
        try:
            parsed_raw = json.loads(raw)
        except (TypeError, ValueError):
            parsed_raw = None
        if _is_tool_envelope(parsed_raw):
            unwrapped = _unwrap(parsed_raw)
            if unwrapped.strip():
                return unwrapped.strip()
        return raw
    if _is_code_request(user_text) or _CODE_LIKE.search(raw):
        return raw
    return _TOOL_NAME.sub("PC 작업", raw)

def _status_of(observation: Mapping) -> str:
    output = observation.get("output")
    output = output if isinstance(output, Mapping) else {}
    if output.get("ok") is False:
        return "확인하지 못함"
    event = observation.get("event")
    if isinstance(event, Mapping):
        status = event.get("status")
        if isinstance(status, str) and status and status != "completed":
            return "확인하지 못함"
    return "완료"


def _next_step(observations: Sequence[Mapping]) -> str:
    for observation in reversed(observations):
        output = observation.get("output")
        output = output if isinstance(output, Mapping) else {}
        if output.get("next_offset") is not None and output.get("eof") is False:
            return "파일의 다음 구간을 이어서 읽기"
        if observation.get("tool_id") in {"claw.pc.search_files", "claw.pc.search_contents"}:
            return "검색 결과에서 고른 파일 읽기"
        if observation.get("tool_id") == "claw.pc.list_files":
            return "목록에서 고른 파일 읽기"
    return "남은 PC 작업 확인"


def _facts(observations: Sequence[Mapping]) -> list[str]:
    facts: list[str] = []
    used = 0
    progress = _read_progress(observations)
    if progress:
        facts.append(progress)
        used += 1
    for observation in observations:
        if not isinstance(observation, Mapping):
            continue
        tool_id = observation.get("tool_id")
        if not isinstance(tool_id, str) or tool_id not in _ACTION_LABELS:
            continue
        if tool_id in {"claw.pc.read_file_chunk", "claw.pc.read_file"} and progress:
            continue
        output = observation.get("output")
        output = output if isinstance(output, Mapping) else {}
        path = _path_of(output)
        fact = _ACTION_LABELS[tool_id] + " " + _status_of(observation)
        if path:
            fact += ": " + path
        if fact not in facts:
            facts.append(fact)
            used += 1
        if used >= 5:
            break
    return facts


def checkpoint_answer(observations: Sequence[Mapping], *, reason: str) -> str:
    """A truthful, non-error progress answer with a next step and resume note."""
    facts = _facts(observations)
    lines = ["여기까지 확인했습니다."]
    if facts:
        lines.extend("- " + fact for fact in facts)
    else:
        lines.append("- 아직 확인된 PC 결과가 없습니다.")
    lines.append("다음은 " + _next_step(observations) + "입니다.")
    lines.append("이어서 진행하려면 다음 메시지에 '계속'이라고 적어 주세요.")
    return "\n".join(lines)


def unreadable_step_answer(observations: Sequence[Mapping], raw_answer: object, *,
                           user_text: object = "", reason: str = "model_response_not_json") -> str:
    """Keep what was read and say plainly how far the reading reached."""
    cleaned = plain_user_answer(raw_answer, user_text=user_text)
    progress = _read_progress(observations)
    if not cleaned:
        return checkpoint_answer(observations, reason=reason)
    if progress and progress not in cleaned:
        return cleaned.rstrip() + "\n\n" + progress + "입니다."
    return cleaned


__all__ = ["checkpoint_answer", "plain_user_answer", "unreadable_step_answer"]
