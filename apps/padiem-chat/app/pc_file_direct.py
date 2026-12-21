"""Chat's half of the file lane's direct path (#9124, first slice): the header a staged read may carry.

Only the part of the file lane that builds its command asks this module for a header. It answers
an empty text unless MESH_QUEUE_PC_HELPER_FILES=on in the Chat host AND the operation is one the
header can say (see padiem_ai_core.pc_file_op_wire: one listing page, one text byte range, on a
local approved drive). An empty text means the command is exactly the command it always was; that
is the only thing a switch that is off, a share, a deep walk or a document read gets.

The header decides nothing. Who may read what is decided before the command exists (owner scope,
the account's own active link, its approved folders); whether a helper runs it is the queue's
decision when the row is staged. A header on a command nobody hands to a helper is a comment.
"""
from __future__ import annotations

import os
from typing import Any, Mapping

from padiem_ai_core.pc_file_op_wire import (
    OP_LIST, OP_READ_CHUNK, SWITCH_ENV, checked_file_op, file_op_header,
)


def files_switch_on(env: Mapping[str, str] | None = None) -> bool:
    values = os.environ if env is None else env
    return str(values.get(SWITCH_ENV, "") or "").strip().lower() == "on"


def _header(operation: dict[str, Any]) -> str:
    if not files_switch_on():
        return ""
    checked = checked_file_op(operation)
    return file_op_header(checked) if checked is not None else ""


def list_header(*, root: Any, relative: Any, offset: Any, page_size: Any) -> str:
    """The header of one folder page, or an empty text."""
    return _header({"v": 1, "op": OP_LIST, "root": root, "relative": relative,
                    "offset": offset, "page_size": page_size})


def read_chunk_header(*, root: Any, relative: Any, offset: Any, length: Any) -> str:
    """The header of one text byte range, or an empty text."""
    return _header({"v": 1, "op": OP_READ_CHUNK, "root": root, "relative": relative,
                    "offset": offset, "length": length})
