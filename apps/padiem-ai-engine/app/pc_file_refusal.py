"""PC step refusal wording and argument validation."""
from __future__ import annotations

from typing import Any, Mapping

from padiem_ai_core._pc_core_invoke import pc_refusal_log
from padiem_ai_core.pc_tool_limits import MEMBER_LIMITS, PcToolLimits
from padiem_ai_core.pc_walk_arguments import valid_list_page
from padiem_ai_core.tool_runtime import ToolHandlerError

from .pc_file_transport import (
    _PC_ACTION_ATTEMPT,
    _PC_CALL_PROGRESS,
    _PC_PATH_RULE_STAGES,
    _PC_QUERY_OWNER,
    _PC_REFUSAL_GENERIC_HINT,
    _PC_REFUSAL_HINTS,
    _PC_REFUSAL_PATH_HINT,
    _PC_REFUSAL_RESULT_HINT,
    _PC_RESULT_LOOKUP_STAGES,
    _pc_progress_emitter,
)

def _pc_refusal_hint(stage) -> str:
    """The one sentence a closed stage may claim, never a guess at the cause."""
    known = _PC_REFUSAL_HINTS.get(stage) if isinstance(stage, str) else None
    if known is not None:
        return known
    if stage in _PC_RESULT_LOOKUP_STAGES:
        return _PC_REFUSAL_RESULT_HINT
    if stage in _PC_PATH_RULE_STAGES:
        return _PC_REFUSAL_PATH_HINT
    return _PC_REFUSAL_GENERIC_HINT


def _pc_refusal(stage):
    """Closed diagnostic data only: no exception message, path or output."""
    owner = _PC_QUERY_OWNER.get()
    if isinstance(owner, tuple) and len(owner) == 4:
        emit = _PC_CALL_PROGRESS.get() or _pc_progress_emitter(owner, "not_dispatched", "command")
        emit("refused")
    return {"ok": False, "stage": stage, "hint": _pc_refusal_hint(stage)}


def _pc_observing_handler(handler, *, tool_id, unexpected_stage="pc_files_internal_error"):
    from app.pc_work_metrics import observe_pc_handler

    handler = observe_pc_handler(handler, tool_id=tool_id)

    def unverified_mutation(stage=None):
        attempt = _PC_ACTION_ATTEMPT.get()
        if not isinstance(attempt, dict):
            return None
        from app.pc_action_verification import mutation_observation, unavailable_action

        verification = unavailable_action(**attempt)
        emit = _PC_CALL_PROGRESS.get()
        if emit is not None:
            emit("result")
        observation = mutation_observation(verification=verification)
        if isinstance(stage, str) and stage:
            observation["stage"] = stage
        return observation

    async def observed(arguments):
        token = _PC_CALL_PROGRESS.set(None)
        action_token = _PC_ACTION_ATTEMPT.set(None)
        try:
            print("pc_tool_invoke tool=%s args_present=%s" % (
                tool_id, arguments is not None), flush=True)
            result = await handler(arguments)
            ref = result.get("output_ref") if isinstance(result, dict) else None
            if isinstance(ref, dict) and isinstance(ref.get("handle"), str):
                from app.pc_work_metrics import current_pc_work_metrics
                metrics = current_pc_work_metrics()
                if metrics is not None:
                    metrics.mark_stored_output(ref["handle"])
            return result
        except ToolHandlerError as exc:
            unverified = unverified_mutation(exc.code)
            if unverified is not None:
                print("pc_files_chat_call mode=verification stage=check_unavailable", flush=True)
                return unverified
            print("pc_files_chat_call mode=refusal stage=%s" % exc.code, flush=True)
            pc_refusal_log(tool_id, exc.code)
            return _pc_refusal(exc.code)
        except Exception as exc:
            unverified = unverified_mutation(unexpected_stage)
            if unverified is not None:
                print("pc_files_chat_call mode=verification stage=check_unavailable", flush=True)
                return unverified
            # A handler bug is a refused observation, not an abandoned PC turn.
            # Cancellation still propagates; never log arguments or exception text.
            print("pc_files_chat_call mode=refusal stage=%s reason=%s" % (
                unexpected_stage, type(exc).__name__), flush=True)
            return _pc_refusal(unexpected_stage)
        finally:
            _PC_ACTION_ATTEMPT.reset(action_token)
            _PC_CALL_PROGRESS.reset(token)
    return observed


def _pc_path_against_verified_roots(path, context):
    """Only signed context roots can strip an absolute prefix; no OS guessing.

    Optional context.roots is a list of absolute path strings. Older Chat
    contexts omit it; those paths retain the existing fail-closed behavior.
    This changes a path representation, never a scope or target selection.
    """
    text = path.strip().replace("\\", "/")
    roots = context.get("roots") if isinstance(context, Mapping) else None
    if not isinstance(roots, list):
        return path
    for root in sorted((r for r in roots if isinstance(r, str)), key=len, reverse=True):
        base = root.strip().replace("\\", "/").rstrip("/")
        if not base or any(ord(ch) < 32 for ch in base):
            continue
        if not (base.startswith("/") or (len(base) >= 2 and base[1] == ":")):
            continue
        folded, prefix = text.casefold(), base.casefold()
        if folded.rstrip("/") == prefix:
            return "."
        if folded.startswith(prefix + "/"):
            return text[len(base) + 1:]
    return path


def _validate_pc_file_arguments(arguments):
    if not isinstance(arguments, Mapping) or set(arguments) != {"path"}:
        raise ToolHandlerError(
            "pc_file_arguments_invalid", "A PC file path is required",
        )
    path = arguments.get("path")
    if (
        not isinstance(path, str) or not path or len(path) > 2048
        or any(ord(ch) < 32 for ch in path)
    ):
        raise ToolHandlerError(
            "pc_file_arguments_invalid", "A PC file path is required",
        )
    return path


_PC_STEP_ARGUMENT_KEYS: dict[str, set[str]] = {
    "list": {"path", "depth", "offset", "cursor"},
    "read": {"path"},
    "delete": {"path"},
    # mode is optional: absent mode is the whole-file write this lane always
    # had, and "append" names the one other spelling.
    "write": {"path", "content", "mode"},
    # #7065: an edit names the piece to find and what to put there. replace_all
    # is optional, so its absence is the same as false.
    "edit": {"path", "old_text", "new_text", "replace_all"},
    "move": {"path", "destination"},
    "copy": {"path", "destination"},
    # One folder, not one file: the same write lane and approval, one argument.
    "mkdir": {"path"},
}


def _validate_pc_step_arguments(
    op: str, arguments, *, limits: PcToolLimits = MEMBER_LIMITS,
) -> tuple[str, dict[str, Any]]:
    """The path plus whatever else this operation has to name.

    A write carries bytes, a move carries where the file lands, a delete carries
    only the path it is removing. Nothing else crosses this boundary, and no
    field here is a size or time ceiling: what one command can carry is decided
    by the transport that already exists.
    """
    allowed = _PC_STEP_ARGUMENT_KEYS.get(op)
    if op == "edit" and isinstance(arguments, Mapping) and allowed is not None:
        # #7065: replace_all is optional; its absence means false, and a value
        # that is present must be a real boolean, never the string "false".
        if set(arguments) == allowed - {"replace_all"}:
            arguments = {**arguments, "replace_all": False}
    if op == "list" and isinstance(arguments, Mapping) and allowed is not None:
        # A listing without a depth or offset is the depth-1 first page it
        # always was; absent keys stay off the signed wire. A caller-named
        # depth is kept, never overwritten by the default.
        arguments = {"depth": 1, "offset": 0, **arguments}
        if "cursor" not in arguments:
            allowed = allowed - {"cursor"}
    if op == "write" and isinstance(arguments, Mapping) and allowed is not None:
        # The write mode is optional; its absence is the whole-file write this
        # lane always had, so the wire for that call stays byte for byte what
        # it was. Only the append spelling travels as its own field.
        if set(arguments) == allowed - {"mode"}:
            arguments = {**arguments, "mode": "overwrite"}
    confirmed = False
    if (op in ("move", "copy") and isinstance(arguments, Mapping)
            and "confirmed" in arguments and allowed is not None):
        if arguments.get("confirmed") is not True:
            raise ToolHandlerError(
                "pc_file_arguments_invalid", "A confirmation marker must be true",
            )
        confirmed = True
        arguments = {key: value for key, value in arguments.items() if key != "confirmed"}
        allowed = set(allowed)
    if not isinstance(arguments, Mapping) or allowed is None or set(arguments) != allowed:
        raise ToolHandlerError(
            "pc_file_arguments_invalid", "A PC file path is required",
        )
    if op == "list" and not valid_list_page({"depth": arguments["depth"]}, limits):
        raise ToolHandlerError(
            "pc_list_depth_invalid", "Listing depth is outside the caller's range",
        )
    if op == "list" and not valid_list_page(arguments, limits):
        raise ToolHandlerError(
            "pc_list_cursor_invalid" if "cursor" in arguments else "pc_list_offset_invalid",
            "A listing page must use a cursor for depth greater than one",
        )
    path = _validate_pc_file_arguments({"path": arguments.get("path")})
    extra: dict[str, object] = {}
    if op == "write":
        content = arguments.get("content")
        if not isinstance(content, str):
            raise ToolHandlerError(
                "pc_file_arguments_invalid", "File content must be text",
            )
        if arguments.get("mode", "overwrite") not in ("overwrite", "append"):
            raise ToolHandlerError(
                "pc_file_arguments_invalid", "File write mode is unknown",
            )
        extra["content"] = content
        if arguments.get("mode") == "append":
            # The append spelling is the only one that travels, and it travels
            # as its own boolean: the body's `mode` key is already the transport
            # mode (dispatch/result/...), and a plain write keeps the wire it
            # always had.
            extra["append"] = True
    if op == "edit":
        old_text, new_text = arguments.get("old_text"), arguments.get("new_text")
        replace_all = arguments.get("replace_all")
        if (not isinstance(old_text, str) or not old_text or not isinstance(new_text, str)
                or not isinstance(replace_all, bool)):
            raise ToolHandlerError(
                "pc_file_arguments_invalid",
                "The text to find and its replacement are required",
            )
        extra["old_text"] = old_text
        extra["new_text"] = new_text
        extra["replace_all"] = replace_all
    if op in ("move", "copy"):
        destination = arguments.get("destination")
        if (
            not isinstance(destination, str) or not destination or len(destination) > 2048
            or any(ord(ch) < 32 for ch in destination)
        ):
            raise ToolHandlerError(
                "pc_file_arguments_invalid", "A PC destination path is required",
            )
        extra["destination"] = destination
        if confirmed:
            extra["confirmed"] = True
    if op == "list" and arguments.get("depth", 1) != 1:
        # Only a caller-named depth crosses: the default 1 stays out of the
        # dispatch payload so an undepth dispatch is byte-identical to before.
        extra["depth"] = arguments["depth"]
    if op == "list" and arguments.get("offset", 0) != 0:
        extra["offset"] = arguments["offset"]
    if op == "list" and "cursor" in arguments:
        extra["cursor"] = arguments["cursor"]
    return path, extra
