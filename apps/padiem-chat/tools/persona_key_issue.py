#!/usr/bin/env python3
"""Issue one AI-customer login key without the admin screen (#9377).

Runs on the operations host, like the other tools here. It calls the same
`issue_persona_key` the admin route calls. The key is never printed: it is written
only to the file named by --out (one file per customer, mode 600, outside the
repository, never overwritten). Preview is the default; only --apply issues.

    sudo -u root /opt/padiem/chat-com2/venv/bin/python \\
        /opt/padiem/com2-deploy/ops/apps/padiem-chat/tools/persona_key_issue.py \\
        --account usr_<32hex> --out /root/persona-keys/<name>.key [--apply]
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

_APP_ROOT = Path(__file__).resolve().parents[1]
_TOOLS_DIR = Path(__file__).resolve().parent
for _path in (_TOOLS_DIR, _APP_ROOT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from app.email_confirmation import confirm_persona_key_email
from app.persona_key_store import ACCOUNT_RE, PersonaKeyError, issue_persona_key
from feedback_ops import (CHAT_ENV_PATH, ToolError as OpsToolError, _assert_root,
                          _become_service_user, _load_env_file, _load_state,
                          _use_deployed_tree)

REPO_ROOT = _APP_ROOT.parents[1]


class ToolError(RuntimeError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def check_out_path(out: str, *, repo_root: Path = REPO_ROOT) -> Path:
    """The key file must be a new file outside the repository."""
    if not out:
        raise ToolError("OUT_REQUIRED")
    path = Path(out).expanduser().resolve()
    root = repo_root.resolve()
    if path == root or root in path.parents:
        raise ToolError("OUT_INSIDE_REPO")
    if path.exists():
        raise ToolError("OUT_EXISTS")
    if key_id_path(path).exists():
        raise ToolError("OUT_EXISTS")
    if not path.parent.is_dir():
        raise ToolError("OUT_DIR_MISSING")
    return path


def key_id_path(path: Path) -> Path:
    """Next to the key file: the key id (not the key, not its hash) for browser login."""
    return path.with_name(path.name + ".id")


def write_key_file(path: Path, key: str, key_id: str | None = None) -> None:
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="ascii") as handle:
        handle.write(key + "\n")
    if key_id is not None:
        fd = os.open(str(key_id_path(path)), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="ascii") as handle:
            handle.write(key_id + "\n")


async def run_issue(store, audit, *, account, out, apply=False, label="", admin_authority=None,
                    auth_state=None, repo_root: Path = REPO_ROOT):
    if not isinstance(account, str) or ACCOUNT_RE.fullmatch(account) is None:
        raise ToolError("ACCOUNT_INVALID")
    path = check_out_path(out, repo_root=repo_root)
    lines = [f"account={account}", "out=" + path.name]
    if not apply:
        lines.append("ok=true")
        return lines
    if store is None:
        raise ToolError("PERSONA_KEY_STORE_UNAVAILABLE")
    try:
        row, key = await issue_persona_key(store, audit, account_id=account, actor="ops-tool",
                                           label=label, admin_authority=admin_authority)
    except PersonaKeyError as exc:
        raise ToolError(exc.code.upper()) from None
    confirmation = None
    # #9475 후속: 구글 정준 행은 이메일을 이미 서버가 확인했으므로 확정 RPC가
    # 필요 없다(계약이 비밀번호 자격 시대를 묶는다). 다른 행은 지금처럼 확인하고
    # 실패면 즉시 폐기한다.
    if not await store.is_canonical_google_account(account):
        try:
            confirmation = await confirm_persona_key_email(auth_state, account)
        except Exception:
            try:
                await store.revoke(row["id"])  # auth failed: no usable key may survive
            except Exception:
                raise ToolError("PERSONA_KEY_ROLLBACK_FAILED") from None
            raise ToolError("PERSONA_EMAIL_CONFIRMATION_FAILED") from None
    try:
        write_key_file(path, key, row["id"])
    except Exception:
        await store.revoke(row["id"])      # a key nobody holds must not stay live
        raise ToolError("OUT_WRITE_FAILED") from None
    return [f"persona_key={row['id']}", *lines,
            (f"email_confirmation_updated={confirmation['updated']}" if confirmation
             else "email_confirmation_updated=not_required"), "ok=true"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--account", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--label", default="")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    try:
        store = audit = admin_authority = None
        if args.apply:
            _assert_root()
            _load_env_file(CHAT_ENV_PATH)
            _use_deployed_tree()
            _become_service_user()
            state = _load_state()
            store = getattr(state, "persona_key_store", None)
            audit = getattr(state, "ops_audit_store", None)
            admin_authority = getattr(state, "central_model_admin_authorizer", None)
        lines = asyncio.run(run_issue(store, audit, account=args.account, out=args.out,
                                       apply=args.apply, label=args.label, admin_authority=admin_authority,
                                       auth_state=state if args.apply else None))
    except (ToolError, OpsToolError) as exc:
        print("STOP " + exc.code)
        return 1
    except Exception:
        print("STOP PERSONA_KEY_REFUSED")
        return 1
    for line in lines:
        print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
