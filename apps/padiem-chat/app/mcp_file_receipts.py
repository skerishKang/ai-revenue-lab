"""Owner- and token-bound replay of a file receipt, before approval consumption."""

import hashlib
import json
from collections.abc import Mapping

from padiem_ai_core.pc_file_receipts import (
    MCP_FILE_RECEIPT_TOOLS, keyed_file_job_id, valid_file_retry_key,
)


def keyed_file_intent(identity, tool_name, arguments):
    if (tool_name not in MCP_FILE_RECEIPT_TOOLS or not isinstance(arguments, Mapping)
            or "retry_key" not in arguments):
        return None
    key = arguments["retry_key"]
    if not valid_file_retry_key(key) or "job_id" in arguments:
        raise ValueError("Invalid file retry key")
    owner, token = identity["user_id"], identity["token_id"]
    run_key = json.dumps([owner, token, key], separators=(",", ":"))
    run_id = "mcp_file_" + hashlib.sha256(run_key.encode()).hexdigest()[:32]  # tier-limit-keep: 1 cryptographic receipt identifier size (128-bit)
    payload = {name: value for name, value in arguments.items() if name not in {"retry_key", "device"}}
    material = json.dumps([identity["device_id"], tool_name, payload], sort_keys=True,
                          separators=(",", ":"))
    return run_id, hashlib.sha256(material.encode()).hexdigest()


async def replay_file_receipt(request, *, identity, tool_name, intent):
    if intent is None:
        return None
    run_id, fingerprint = intent
    job_id = keyed_file_job_id(run_id)
    store = getattr(request.app.state, "history_store", None)
    read = getattr(store, "get_pc_output_dispatch_for_owner", None)
    if not callable(read):
        return None
    try:
        row = await read(user_id=identity["user_id"], dispatch_id=job_id)
    except Exception:
        return {"status": "unavailable", "code": "pc_file_receipt_unavailable",
                "answer": "기존 PC 작업을 확인할 수 없습니다. 같은 retry_key로 다시 요청하세요."}
    if row is None:
        return None
    reference = row.get("tool_request_ref") if isinstance(row, dict) else None
    if (not isinstance(row, dict) or row.get("user_id") != identity["user_id"]
            or row.get("device_id") != identity["device_id"] or row.get("dispatch_id") != job_id
            or row.get("run_id") != run_id or row.get("kind") not in {"command", "read"}
            or not isinstance(reference, str) or not reference.endswith(":" + fingerprint)):
        return {"status": "denied", "code": "pc_file_retry_conflict",
                "answer": "같은 retry_key가 이미 다른 PC 작업에 사용되었습니다."}
    return {"status": "queued", "job_id": job_id, "run_id": run_id, "_job_receipt": job_id,
            "resume": {"tool": tool_name, "argument": "job_id", "job_id": job_id},
            "answer": "이미 접수한 PC 작업입니다. 같은 도구에 job_id를 넣어 결과를 읽으세요."}
