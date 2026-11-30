"""The signed file-receipt vocabulary and the durable job key format."""

import hashlib
import re


MCP_FILE_RECEIPT_TOOLS = frozenset({
    "pc_list", "pc_read", "pc_search", "pc_search_contents", "pc_write", "pc_edit",
})
ENGINE_FILE_RECEIPT_TOOLS = frozenset({
    "claw.pc.list_files", "claw.pc.read_file", "claw.pc.read_file_chunk",
    "claw.pc.search_files", "claw.pc.search_contents", "claw.pc.write_file", "claw.pc.edit_file",
})
FILE_RETRY_KEY_PATTERN = r"[A-Za-z0-9._:-]{1,128}"
_FILE_RECEIPT_RUN = re.compile(r"mcp_file_[0-9a-f]{32}")


def valid_file_retry_key(value) -> bool:
    return isinstance(value, str) and re.fullmatch(FILE_RETRY_KEY_PATTERN, value) is not None


def valid_file_fingerprint(value) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def keyed_file_job_id(run_id: str) -> str:
    if not isinstance(run_id, str) or _FILE_RECEIPT_RUN.fullmatch(run_id) is None:
        raise ValueError("Invalid keyed file run")
    return "dsp_" + hashlib.sha256(run_id.encode("ascii")).hexdigest()[:32]  # tier-limit-keep: 1 cryptographic dispatch identifier size (128-bit)


def keyed_file_reference(run_id: str, call_ref: str, fingerprint: str) -> str:
    keyed_file_job_id(run_id)
    parts = call_ref.rsplit(":", 2) if isinstance(call_ref, str) else []
    if (len(parts) != 3 or parts[0] != run_id or "claw.pc." + parts[1] not in ENGINE_FILE_RECEIPT_TOOLS
            or not valid_file_fingerprint(fingerprint)):
        raise ValueError("Invalid keyed file reference")
    return f"{run_id}:{parts[1]}:{fingerprint}"
