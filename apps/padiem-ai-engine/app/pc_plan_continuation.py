"""Run every action printed on a confirmed A2UI plan card to the end.

The mixin sits before the structured step driver. When the member answers a
multi-action plan card with a bare yes, it verifies the card, executes the
listed folder and move actions through the same guarded decision path, and
stops with a named report on failure, an unplanned action, or the owner's stop.
"""
from __future__ import annotations

from collections.abc import Mapping

from kagent.pc_query_adapter import PCQueryStepError, PC_WORK_FAILURE_ANSWERS
from app.pc_plan_actions import (
    _YES, TOOL_FOR, action_key, blocked_answer, confirmed_plan_actions, done_text,
    failed_answer, item_key, reissue_answer, reissue_plan_actions, stopped_answer,
)
from app.pc_plan_collect import signed_plan_actions

_MUTATIONS = {
    "claw.pc.write_file": "write", "claw.pc.edit_file": "edit",
    "claw.pc.move_file": "move", "claw.pc.delete_file": "delete",
    "claw.pc.mkdir": "mkdir",
}


def confirmed_signed_actions(records, secret) -> list[dict] | None:
    """A bare yes right after a card this server signed."""
    last_user = next((index for index in range(len(records or ()) - 1, -1, -1)
                      if records[index].get("role") == "user"), None)
    if (last_user is None or last_user == 0 or records[last_user - 1].get("role") != "assistant"
            or not _YES.fullmatch(str(records[last_user].get("content", "")))):
        return None
    return signed_plan_actions(records[last_user - 1].get("content", ""), secret)


class PcPlanContinuationMixin:
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._plan_state = None
        self._plan_disabled = False
        self._plan_pending = None
        self._plan_exact = None
        self._plan_seen = 0

    def _load_plan(self):
        harness = getattr(self, "_action_harness", None)
        if harness is None:
            return None
        signed = confirmed_signed_actions(harness.records, getattr(self, "plan_secret", None))
        actions = signed or confirmed_plan_actions(harness.records)
        if not actions:
            reissue = reissue_plan_actions(harness.records)
            return {"reissue": reissue} if reissue else None
        return {"items": [{**item, "status": "pending"} for item in actions],
                "signed": bool(signed), "model_checked": False, "done": [], "active": None, "chosen": None}

    def _plan_approved(self, invocation) -> bool:
        exact, self._plan_exact = self._plan_exact, None
        return (exact is not None and invocation.tool_id == exact[0]
                and dict(invocation.arguments) == exact[1])

    def _plan_observe(self, state, new_observations):
        item = state["active"]
        state["active"] = None
        self._plan_pending = None
        observation = next((row for row in reversed(new_observations)
                            if isinstance(row, Mapping)), None)
        output = observation.get("output") if observation else None
        output = output if isinstance(output, Mapping) else {}
        codes = self._output_codes(output)
        if (output.get("stopped_by_owner") is True
                or output.get("termination") == "cancelled"
                or "pc_run_stopped" in codes or "oracle_mesh_run_stopped" in codes
                or "cancelled" in codes):
            remaining = sum(1 for row in state["items"] if row["status"] in {"pending", "active"})
            return self._finish(stopped_answer(state["done"], remaining), "stopped")
        verification = output.get("action_verification")
        if isinstance(verification, Mapping) and verification.get("status") == "verified":
            item["status"] = "done"
            state["done"].append(item)
            return None
        item["status"] = "failed"
        remaining = sum(1 for row in state["items"] if row["status"] == "pending")
        return self._finish(failed_answer(state["done"], item, remaining), "plan_incomplete")

    def _plan_model_decision(self, state, decision):
        if not isinstance(decision, Mapping) or decision.get("action") != "tool":
            return None
        tool_id = decision.get("tool_id")
        operation = _MUTATIONS.get(tool_id)
        if operation is None:
            return None
        arguments = decision.get("arguments") if isinstance(decision.get("arguments"), Mapping) else {}
        item = {"op": operation, "path": arguments.get("path"),
                "destination": arguments.get("destination")}
        if operation in {"delete", "write", "edit"} or operation not in {"mkdir", "move"}:
            return self._finish(blocked_answer(item, outside_plan=True), "needs_confirmation")
        key = action_key(operation, str(arguments.get("path") or ""), arguments.get("destination"))
        match = next((row for row in state["items"]
                      if row["status"] == "pending" and item_key(row) == key), None)
        if match is None:
            return self._finish(blocked_answer(item, outside_plan=True), "needs_confirmation")
        first = next(row for row in state["items"] if row["status"] == "pending")
        if match is first:
            state["chosen"] = match
        return None

    def _plan_run_next(self, state, observations):
        item = state.pop("chosen", None)
        if item is None:
            item = next((row for row in state["items"] if row["status"] == "pending"), None)
        if item is None:
            return self._finish(done_text(state["done"]), "completed")
        if item["op"] in {"delete", "write", "edit"}:
            return self._finish(blocked_answer(item), "needs_confirmation")
        arguments = {"path": item["path"]}
        if item["op"] == "move":
            arguments["destination"] = item["destination"]
        # The signed card already holds exactly this action; the same ceiling still applies.
        self._plan_exact = (TOOL_FOR[item["op"]], arguments) if state["signed"] else None
        decision = {"action": "tool", "tool_id": TOOL_FOR[item["op"]], "arguments": arguments}
        try:
            selected = self._decision(decision, observations)
        except PCQueryStepError as exc:
            self._log_refused(decision, exc)
            if observations and callable(self._checkpoint_answer):
                return self._finish(self._checkpoint_answer(
                    observations, reason="model_step_invalid"), "completed")
            return self._finish(PC_WORK_FAILURE_ANSWERS["step_invalid"], "failed", "step_invalid")
        if selected.invocation is None:
            return selected
        item["status"] = "active"
        state["active"] = item
        self._plan_pending = item
        self._plan_seen = len(observations)
        return selected

    async def _plan_next_step(self, context, compiled_profile):
        resolved = await context.resolve_tool_results()
        observations = [{"tool_id": result.tool_id, "event": result.event.to_public_dict(),
                         "output": result.output_copy()} for result in resolved]
        state = self._plan_state
        first = "claim" not in self.scope_state
        for row in state["items"]:
            if row["op"] in {"delete", "write", "edit"}:
                item = {"op": row["op"], "path": row["path"]}
                return self._finish(blocked_answer(item), "needs_confirmation")
        if state["active"] is not None and self._plan_seen < len(observations):
            new = observations[self._plan_seen:]
            self._plan_seen = len(observations)
            finished = self._plan_observe(state, new)
            if finished is not None:
                return finished
        # A signed card is run as it is: nothing the model says now can change or stop it.
        if not state["model_checked"] and not (state["signed"] and "claim" in self.scope_state):
            decision = await self._select_step(
                context=context, compiled_profile=compiled_profile,
                observations=tuple(observations))
            if self._request_scope_enabled and "claim" not in self.scope_state:
                self._admit_request_scope(decision if isinstance(decision, Mapping) else {})
                if first:
                    await self._record_admitted_scope()
            state["model_checked"] = True
            blocked = self._plan_model_decision(state, decision)
            if blocked is not None and not state["signed"]:
                return blocked
        return self._plan_run_next(state, observations)

    async def next_step(self, context, compiled_profile):
        self._last_user_text = getattr(context, "input_text", "")
        if self._request_scope_enabled and self.declared_plan is not None and "claim" not in self.scope_state:
            self._admit_request_scope({})
            await self._record_admitted_scope()
        if self._plan_state is None and not self._plan_disabled:
            self._plan_state = self._load_plan()
            if self._plan_state is None:
                self._plan_disabled = True
        if self._plan_state is None:
            return await super().next_step(context, compiled_profile)
        if "reissue" in self._plan_state:
            return self._finish(reissue_answer(self._plan_state["reissue"]), "needs_confirmation")
        return await self._plan_next_step(context, compiled_profile)
