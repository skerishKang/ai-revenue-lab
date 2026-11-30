"""Bind history to the same verified PC grade decision used by Chat."""
from types import SimpleNamespace

from .history_store_core import StoreCore
from .member_grade_access import verified_pc_tool_limits


def bind_history_grade(app, store):
    # Do not inspect proxy attributes: lazy SQLite stores may open a connection
    # on this setup thread, then fail when the ASGI request uses another thread.
    if isinstance(store, StoreCore):
        async def resolve(user_id):
            return await verified_pc_tool_limits(SimpleNamespace(app=app), user_id)
        store._verified_pc_limits_for_owner = resolve
