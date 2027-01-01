"""Compare post-action PC filesystem measurements with the requested result.

The server-built PC command measures the filesystem after the mutation, under
the same signed dispatch. An account's ``ok`` or output-envelope digest alone
is never proof that the requested bytes, move or deletion actually happened.
"""
from __future__ import annotations

from collections.abc import Mapping
import hashlib
import re
from typing import Any


FILE_MUTATION_OPERATIONS = frozenset({"write", "edit", "move", "delete", "mkdir"})

UTF8_BOM = b"\xef\xbb\xbf"

#: Member-facing question before replacing an existing same-name file.
SAME_NAME_QUESTION = (
    "같은 이름의 파일이 이미 있어요. 새 내용으로 바꿀까요? 예전 내용은 백업해 둡니다. "
    "그대로 두려면 다른 이름을 알려 주세요."
)

#: #9124 files: a change the PC helper makes runs with the signed-in member's own Windows rights.
PC_ACCESS_DENIED_ANSWER = (
    "이 PC에 로그인한 사용자의 권한으로는 그 위치에 쓸 수 없습니다. "
    "쓸 수 있는 폴더를 고르거나 PC에서 폴더 권한을 확인해 주세요.")
#: The same for a file it reads: nobody reads it again with other rights.
PC_READ_DENIED_ANSWER = (
    "이 PC에 로그인한 사용자의 권한으로는 이 파일을 읽을 수 없습니다. "
    "PC에서 파일 권한을 확인해 주세요.")
#: The file was saved while it was being read, so neither version was handed over.
PC_READ_CHANGED_ANSWER = "읽는 동안 파일이 바뀌어서 가져오지 않았습니다. 저장이 끝난 뒤 다시 읽어 주세요."
#: A delete the helper makes goes to the member's own Recycle Bin, or does not happen at all.
PC_RECYCLE_UNAVAILABLE_ANSWER = (
    "휴지통에 넣을 수 없어 지우지 않았습니다. 휴지통이 없는 드라이브이거나, 휴지통에 담기에 너무 크거나, "
    "휴지통을 쓰지 않도록 설정된 PC일 수 있습니다.")
#: The closed refusals that have one plain sentence of their own.
REFUSAL_ANSWERS = {"parent_missing": "부모 폴더가 없습니다.", "access_denied": PC_ACCESS_DENIED_ANSWER,
                   "recycle_unavailable": PC_RECYCLE_UNAVAILABLE_ANSWER}


def pc_written_bytes(path: Any, raw: bytes, *, append: bool = False) -> bytes:
    """The bytes a PC write puts on disk for the caller's request bytes.

    A whole-file write of a ``.ps1`` or ``.csv`` that carries non-ASCII text and
    no BOM gets the three UTF-8 BOM bytes in front. Windows PowerShell 5.1 reads
    a BOM-less script with the system ANSI code page, so Korean text arrives
    mangled and a broken quote can stop the whole script. Excel reads a BOM-less
    CSV with the same ANSI code page, so Korean cells look broken; the BOM makes
    the UTF-8 bytes visible there too. Every other write (another file type,
    ASCII only, a BOM already present, an append) keeps the request bytes
    exactly. The dispatch pins these bytes and the verifier compares against
    them, so what is written and what is checked cannot disagree.
    """
    if append or not isinstance(path, str) or not path.lower().endswith((".ps1", ".csv")):
        return raw
    if raw.startswith(UTF8_BOM) or not any(byte > 0x7F for byte in raw):
        return raw
    return UTF8_BOM + raw


def valid_mutation_job(operation: Any) -> bool:
    """The immutable expectations saved with a file dispatch, excluding file contents."""
    if not isinstance(operation, dict):
        return False
    op = operation.get("op")
    if not isinstance(op, str) or op not in FILE_MUTATION_OPERATIONS:
        return False
    keys = {"op", "path"}
    if op == "write":
        keys.update(("expected_bytes", "expected_sha256"))
        if "mode" in operation:
            if operation["mode"] == "attachment":
                # A chat attachment's last step also names the attachment, and a save Chat itself
                # started names what its result line needs.
                keys.update(("attachment_id", "chat_save") if "chat_save" in operation else ("attachment_id",))
                chat_save = operation.get("chat_save", {})
                if (not isinstance(operation.get("attachment_id"), str) or not operation["attachment_id"]
                        or not isinstance(chat_save, dict)
                        or not all(value is None or isinstance(value, str) for value in chat_save.values())
                        or not set(chat_save) <= {"name", "target_path"}):
                    return False
            elif operation["mode"] != "append":
                return False
            keys.add("mode")
        if (type(operation.get("expected_bytes")) is not int or operation["expected_bytes"] < 0
                or not isinstance(operation.get("expected_sha256"), str)
                or re.fullmatch("[a-f0-9]{64}", operation["expected_sha256"]) is None):
            return False
    elif op == "edit":
        keys.add("edit")
        if operation.get("edit") is not True:
            return False
    elif op == "move":
        keys.add("destination")
    paths = (operation.get(key) for key in keys & {"path", "destination"})
    return set(operation) == keys and all(
        isinstance(path, str) and path and not any(ord(ch) < 32 for ch in path) for path in paths)


def unavailable_action(operation: str, path: str, *, destination: str | None = None,
                       reason: str = "check_unavailable") -> dict[str, Any]:
    result = {"status": "unavailable", "operation": operation, "path": path,
              "reason": reason, "label": "확인하지 못함"}
    if destination is not None:
        result["destination"] = destination
    return result


def _backup_missing(account: Mapping[str, Any], evidence: Mapping[str, Any],
                    result: dict[str, Any]) -> tuple[str, str] | None:
    """(status, reason) when a delete that keeps a backup copy cannot show one, else None."""
    if type(evidence.get("backup_exists")) is not bool:
        return "unavailable", "evidence_invalid"
    result["backup_exists"] = evidence["backup_exists"]
    if not evidence["backup_exists"]:
        return "failed", "backup_missing"
    # #71: a folder is backed up as a folder, so only a folder backup proves it.
    kind = "backup_is_dir" if account.get("kind") == "folder" else "backup_is_file"
    if type(evidence.get(kind)) is not bool:
        return "unavailable", "evidence_invalid"
    if not evidence[kind]:
        return "failed", "backup_missing"
    if not isinstance(account.get("backup"), str) or not account["backup"].strip():
        return "unavailable", "evidence_invalid"
    return None


def verify_pc_action(*, operation: str, path: str, extra: Mapping[str, str],
                     account: Mapping[str, Any] | None, state: str,
                     termination: Any, exit_code: Any,
                     expected_content: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Return a factual observation, including when a check is unavailable."""
    result = unavailable_action(operation, path, destination=extra.get("destination"))

    def finish(status: str, reason: str):
        result.update(status=status, reason=reason,
                      label={"verified": "검증됨", "failed": "검증 실패", "unavailable": "확인하지 못함"}[status])
        return result

    if not isinstance(account, Mapping):
        return finish("unavailable", "evidence_missing")
    if account.get("op") != operation or type(account.get("ok")) is not bool:
        return finish("unavailable", "evidence_invalid")
    # #9124-13: a member's write with a missing parent has its own closed
    # reason, so the caller can say "부모 폴더가 없습니다." exactly.
    if operation == "write" and account.get("ok") is False \
            and account.get("reason") == "target_exists":
        return finish("failed", "target_exists")
    if operation == "write" and account.get("ok") is False \
            and account.get("reason") == "parent_missing":
        return finish("failed", "parent_missing")
    if account.get("ok") is False and account.get("reason") in ("access_denied", "recycle_unavailable"):
        return finish("failed", account["reason"])
    # The PC's exact refusal must never be projected as a completed edit.
    if operation == "edit" and account.get("ok") is False:
        refused = account.get("reason")
        return finish("failed", refused if refused in {
            "edit_not_found", "edit_not_unique", "edit_conflict",
            "edit_encoding_unsupported", "edit_verification_failed",
            "backup_failed", "path_invalid",
        } else "execution_failed")
    evidence = account.get("verification")
    if not isinstance(evidence, Mapping):
        return finish("unavailable", "evidence_missing")
    if type(evidence.get("version")) is not int or evidence["version"] != 1:
        return finish("unavailable", "evidence_invalid")
    if evidence.get("status") == "unavailable":
        return finish("unavailable", "check_unavailable")
    if evidence.get("status") != "observed":
        return finish("unavailable", "evidence_invalid")

    if type(evidence.get("source_exists")) is not bool:
        return finish("unavailable", "evidence_invalid")
    # #7603: which postcondition an append must meet is decided by the request
    # the caller approved, never by a field the PC reported about itself.
    appending = extra.get("append") is True or (
        isinstance(expected_content, Mapping) and expected_content.get("mode") == "append")
    if operation in {"write", "edit", "move"}:
        if any(type(evidence.get(key)) is not bool for key in ("target_exists", "target_is_file")):
            return finish("unavailable", "evidence_invalid")
        result.update(source_exists=evidence["source_exists"], target_exists=evidence["target_exists"],
                      target_is_file=evidence["target_is_file"])
        if operation == "move" and evidence["source_exists"]:
            return finish("failed", "source_remaining")
        if not evidence["target_exists"]:
            return finish("failed", "target_missing")
        if not evidence["target_is_file"]:
            return finish("failed", "target_not_file")
    elif operation == "mkdir":
        # #7603: a folder exists and is not a file. An existing folder is the
        # success path, so only a missing target or a same-name file fails.
        if any(type(evidence.get(key)) is not bool
               for key in ("target_exists", "target_is_file")):
            return finish("unavailable", "evidence_invalid")
        result.update(target_exists=evidence["target_exists"],
                      target_is_file=evidence["target_is_file"])
        if not evidence["target_exists"]:
            return finish("failed", "target_missing")
        if evidence["target_is_file"]:
            return finish("failed", "target_exists")
    elif operation == "delete":
        result["source_exists"] = evidence["source_exists"]
        if evidence["source_exists"]:
            return finish("failed", "source_remaining")
        if evidence.get("recycled") is True:
            # The helper's delete: the way back is the member's Recycle Bin, not a backup copy.
            result["recycled"] = True
        else:
            missing = _backup_missing(account, evidence, result)
            if missing is not None:
                return finish(*missing)
    else:
        return finish("unavailable", "evidence_invalid")

    if operation == "edit":
        expected_digest = account.get("edit_expected_sha256")
        actual_digest = evidence.get("target_sha256")
        count = account.get("replacement_count")
        before_preview = account.get("before_context")
        after_preview = account.get("after_context")
        first_line, last_line = account.get("line_start"), account.get("line_end")
        if (evidence.get("edit_verified") is not True
                or type(count) is not int or count < 1
                or type(first_line) is not int or first_line < 1
                or type(last_line) is not int or last_line < first_line
                or type(account.get("newline_converted")) is not bool
                or type(account.get("truncated")) is not bool
                or not isinstance(before_preview, str) or not isinstance(after_preview, str)
                or len(before_preview.encode("utf-8")) + len(after_preview.encode("utf-8")) > 4096
                or type(evidence.get("target_bytes")) is not int
                or evidence["target_bytes"] != account.get("bytes")
                or not isinstance(expected_digest, str)
                or re.fullmatch("[a-f0-9]{64}", expected_digest) is None
                or not isinstance(actual_digest, str)
                or re.fullmatch("[a-fA-F0-9]{64}", actual_digest) is None):
            return finish("unavailable", "evidence_invalid")
        if actual_digest.lower() != expected_digest:
            return finish("failed", "content_mismatch")
        if not isinstance(account.get("backup"), str) or not account["backup"].strip():
            return finish("unavailable", "evidence_invalid")
        if evidence.get("backup_exists") is not True or evidence.get("backup_is_file") is not True:
            return finish("failed", "backup_missing")

    if operation == "write":
        if expected_content is None:
            content = extra.get("content")
            if not isinstance(content, str):
                return finish("unavailable", "evidence_invalid")
            encoded = pc_written_bytes(path, content.encode("utf-8"), append=appending)
            expected_size, expected_hash = len(encoded), hashlib.sha256(encoded).hexdigest()
        else:
            # Only the authenticated queue's original job metadata supplies this
            # projection; no model argument schema accepts these fields.
            expected_size = expected_content.get("expected_bytes")
            expected_hash = expected_content.get("expected_sha256")
            if (type(expected_size) is not int or expected_size < 0
                    or not isinstance(expected_hash, str)
                    or re.fullmatch(r"[a-f0-9]{64}", expected_hash) is None):
                return finish("unavailable", "evidence_invalid")
        if appending:
            # #7603: an append is measured where it lands, not over the whole
            # file: the target must now end with exactly the bytes that were
            # added, and the tail the command read back is that length. The
            # whole-file digest answers a different question and is not
            # compared with the added bytes here.
            tail_size = evidence.get("append_bytes")
            tail_digest = evidence.get("append_sha256")
            size = evidence.get("target_bytes")
            if (type(size) is not int or size < expected_size
                    or type(tail_size) is not int or tail_size != expected_size
                    or not isinstance(tail_digest, str)
                    or re.fullmatch(r"[a-fA-F0-9]{64}", tail_digest) is None):
                return finish("unavailable", "evidence_invalid")
            result.update(expected_bytes=expected_size, actual_bytes=tail_size,
                          expected_sha256=expected_hash, actual_sha256=tail_digest.lower())
            if tail_digest.lower() != expected_hash:
                return finish("failed", "content_mismatch")
        else:
            size, digest = evidence.get("target_bytes"), evidence.get("target_sha256")
            if (type(size) is not int or size < 0 or not isinstance(digest, str)
                    or re.fullmatch(r"[a-fA-F0-9]{64}", digest) is None):
                return finish("unavailable", "evidence_invalid")
            result.update(expected_bytes=expected_size, actual_bytes=size,
                          expected_sha256=expected_hash, actual_sha256=digest.lower())
            if size != expected_size or digest.lower() != expected_hash:
                return finish("failed", "content_mismatch")

    # A matching state does not turn a refused/failed command into a completed
    # action (for example, a pre-existing identical file after backup failure).
    # Mesh command consoles may have no exit code. Preserve that transport
    # contract: the independently measured postconditions above are the proof.
    terminal_ok = (
        isinstance(termination, str) and termination in {"exited", "no_exit_code", "output_too_large"}
        and ((type(exit_code) is int and exit_code == 0)
             or (exit_code is None and termination in {"no_exit_code", "output_too_large"}))
    )
    if account["ok"] is not True or state != "done" or not terminal_ok:
        return finish("failed", "execution_failed")
    return finish("verified", "postconditions_match")


def created_dirs_from_account(account) -> list[str]:
    """#9124-13: the folders a verified admin write reported creating.

    The PC builds these names itself (root-relative, top-down). They are still
    untrusted output: keep only plain relative segments so neither a drive
    path nor an absolute/UNC path can cross into a tool result or an audit
    count label.
    """
    raw = account.get("created_dirs") if isinstance(account, Mapping) else None
    if not isinstance(raw, list):
        return []
    dirs = []
    for value in raw[:64]:  # tier-limit-keep: 1 bound untrusted PC output
        if not isinstance(value, str) or not value or len(value) > 1024:  # tier-limit-keep: 1 bound one folder name
            continue
        if any(ord(ch) < 32 for ch in value) or ":" in value:
            continue
        text = value.replace("\\", "/")
        parts = text.split("/")
        if text.startswith("/") or any(part in ("", ".", "..") for part in parts):
            continue
        dirs.append("/".join(parts))
    return dirs


def mutation_observation(*, verification: Mapping[str, Any], account=None, final=None, dispatch_id=None):
    """Normal tool data, never a tool error/refusal or an automatic retry."""
    import json

    account = account if isinstance(account, Mapping) else {}
    final = final if isinstance(final, Mapping) else {}
    verified = verification["status"] == "verified"
    data = {"ok": verified, "op": verification["operation"], "target": account.get("target"),
            "backup": account.get("backup"), "bytes": account.get("bytes"),
            "action_verification": dict(verification)}
    # #9124-13: only a verified administrator write creates folders, so only
    # that account carries the list. The count goes to the audit metadata;
    # the paths stay root-relative and bounded.
    created_dirs = created_dirs_from_account(account)
    if created_dirs:
        data["created_dirs"] = created_dirs
    if account.get("rolled_back") is True:
        data["rolled_back"] = True
    refused = REFUSAL_ANSWERS.get(verification.get("reason"))
    if refused is not None:
        data["answer"] = refused
    # Only a verified edit may expose the bounded, two-sided preview to the
    # caller. It is tool output, never a new audit argument or trace entry.
    preview_keys = ("line_start", "line_end", "before_context", "after_context",
                    "replacement_count", "truncated", "newline_converted", "backup")
    if verified and verification["operation"] == "edit":
        data.update({key: account[key] for key in preview_keys if key in account})
    extra = {}
    if created_dirs:
        extra.update({"created_dirs": created_dirs,
                      "audit": {"created_dirs_count": len(created_dirs)}})
    if account.get("rolled_back") is True:
        extra["rolled_back"] = True
    if refused is not None:
        extra["answer"] = refused
    output = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return {"ok": verified, "dispatch_id": dispatch_id, "output": output, "content": output,
            **({key: data[key] for key in preview_keys if key in data}
               if verified and verification["operation"] == "edit" else {}),
            **extra,
            "content_bytes": len(output.encode("utf-8")), "execution_confirmed": verified,
            "action_verification": dict(verification), "termination": final.get("termination"),
            "exit_code": final.get("exit_code"), "result_sha256": final.get("result_sha256"),
            "content_sha256": final.get("content_sha256")}
