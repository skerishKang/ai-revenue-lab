"""The one sentence Chat says when the helper left folders out because it may not open them (#10273).

The helper's ``walk`` and ``search_page`` answers carry ``skipped_folders``: how many folders below
the start the signed-in user could not open (permission denied) and the helper therefore left out.
The helper never names them. When the count is above zero the answer must not read as if everything
below the folder had been searched, so both PC-answering lanes put one sentence in front of the
caller: the gateway's ``answer`` text and the interactive tool result the model reads.
"""
from __future__ import annotations

from collections.abc import Mapping

SKIPPED_FOLDERS_KEY = "skipped_folders"


def skipped_folders_of(answer: Mapping) -> int | None:
    """The count a helper answer reports, or None when the answer carries none (the command cannot)."""
    if not isinstance(answer, Mapping):
        return None
    value = answer.get(SKIPPED_FOLDERS_KEY)
    if type(value) is not int or value < 0:
        return None
    return value


def skipped_folders_note(count: int | None) -> str:
    """The sentence the caller (and so Chat's final answer) has to pass on; empty when none were skipped."""
    if not count:
        return ""
    return (f"열 수 없어 건너뛴 폴더 {count}개. 그 폴더 안은 찾지 못했으니 전부 찾아본 것처럼 말하지 마세요.")


__all__ = ["SKIPPED_FOLDERS_KEY", "skipped_folders_note", "skipped_folders_of"]
