"""Bind history to the same verified PC grade decision used by Chat."""
from types import SimpleNamespace

from .member_grade_access import verified_pc_tool_limits


def bind_history_grade(app, store):
    bind = getattr(store, "set_history_grade_resolver", None)
    if callable(bind):
        async def resolve(user_id):
            return await verified_pc_tool_limits(SimpleNamespace(app=app), user_id)
        bind(resolve)
