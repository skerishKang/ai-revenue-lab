#!/usr/bin/env python3
"""Mark a validated account as an AI customer. Preview is the default; apply writes."""
from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

_APP_ROOT = Path(__file__).resolve().parents[1]
_TOOLS_DIR = Path(__file__).resolve().parent
for _path in (_TOOLS_DIR, _APP_ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from app.persona_key_store import ACCOUNT_RE, PersonaKeyError, account_is_admin, mark_ai_customer
from feedback_ops import (CHAT_ENV_PATH, ToolError as OpsToolError, _assert_root,
                          _become_service_user, _load_env_file, _load_state,
                          _use_deployed_tree)


class ToolError(RuntimeError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


async def run_mark(store, audit, *, account, apply=False, admin_authority=None):
    if not isinstance(account, str) or ACCOUNT_RE.fullmatch(account) is None:
        raise ToolError("ACCOUNT_INVALID")
    if store is None:
        raise ToolError("PERSONA_KEY_STORE_UNAVAILABLE")
    if not await store.account_exists(account):
        raise ToolError("AI_CUSTOMER_ACCOUNT_NOT_FOUND")
    admin = await account_is_admin(admin_authority, account)
    if admin:
        raise ToolError("AI_CUSTOMER_ADMIN_REFUSED")
    status = "already_marked" if await store.is_ai_customer(account) else "will_mark"
    if not apply:
        return [f"account={account}", f"status={status}", "admin=false", "ok=true"]
    try:
        status = await mark_ai_customer(store, audit, account_id=account, actor="ops-tool",
                                        admin_authority=admin_authority)
    except PersonaKeyError as exc:
        raise ToolError(exc.code.upper()) from None
    return [f"account={account}", f"status={status}", "admin=false", "ok=true"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--account", required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    try:
        store = audit = admin_authority = None
        _assert_root()
        _load_env_file(CHAT_ENV_PATH)
        _use_deployed_tree()
        _become_service_user()
        state = _load_state()
        store = getattr(state, "persona_key_store", None)
        audit = getattr(state, "ops_audit_store", None)
        admin_authority = getattr(state, "central_model_admin_authorizer", None)
        lines = asyncio.run(run_mark(store, audit, account=args.account, apply=args.apply,
                                     admin_authority=admin_authority))
    except (ToolError, OpsToolError) as exc:
        print("STOP " + exc.code)
        return 1
    except Exception:
        print("STOP AI_CUSTOMER_MARK_REFUSED")
        return 1
    for line in lines:
        print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
