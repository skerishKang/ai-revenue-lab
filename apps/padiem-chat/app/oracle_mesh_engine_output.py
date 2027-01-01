"""Engine result lookup and image projection."""
from __future__ import annotations

import codecs
import hashlib
import json
import re
from io import BytesIO
from typing import Any
from starlette.responses import JSONResponse
from .history import HistoryForbidden, validate_conversation_id
from .claw_local_task_result_projection import result_message_id
from .oracle_mesh_http import _error, _response
from .oracle_mesh_pc_paths import _PC_FILES_SAFE_REF
from padiem_ai_core.pc_tool_limits import (
    IMAGE_BYTE_CAP_MEMBER,
    IMAGE_LONG_EDGE_MEMBER,
    MEMBER_LIMITS,
    PcToolLimits,
)


async def _engine_pc_public_output(history_store: Any, *, payload: dict, uid: str,
                                   dispatch: dict, output: str, device_id: str | None = None,
                                   force: bool = False) -> tuple[dict | None, JSONResponse | None]:
    """Project verified command text; the full original stays outside model context."""
    if len(output) <= 4096 and not force:
        return {"output": output}, None
    store = getattr(history_store, "store_pc_output", None)
    if not callable(store):
        return None, _error(503, "pc_output_store_unavailable")
    try:
        device_id = await _output_device(history_store, uid=uid, dispatch=dispatch, device_id=device_id,
                                         run_id=payload["run_id"])
        last_progress = None
        while True:
            ref = await store(user_id=uid, subject_id=payload["subject_id"],
                              run_id=payload["run_id"], device_id=device_id,
                              dispatch_id=dispatch["dispatch_id"], content=output)
            if not isinstance(ref, dict) or ref.get("pending") is not True:
                preview = _output_preview(ref)
                return {"output": preview, "output_ref": ref}, None
            progress = ref.get("offset") if type(ref.get("offset")) is int else None
            if progress is None or (last_progress is not None and progress <= last_progress):
                return None, _error(503, "pc_output_store_unavailable")
            last_progress = progress
    except Exception:
        return None, _error(503, "pc_output_store_unavailable")


async def _output_device(history_store, *, uid, dispatch, device_id, run_id):
    if device_id is None:
        owned = await history_store.get_pc_output_dispatch_for_owner(
            user_id=uid, dispatch_id=dispatch["dispatch_id"])
        if not isinstance(owned, dict) or owned.get("run_id") != run_id:
            raise ValueError("output dispatch unavailable")
        device_id = owned.get("device_id")
    if not isinstance(device_id, str) or not device_id:
        raise ValueError("output device unavailable")
    return device_id


def _output_preview(ref):
    if not isinstance(ref, dict) or not isinstance(ref.get("handle"), str):
        raise ValueError("output reference unavailable")
    return ref.get("head", "") + ("\n...\n" if ref.get("truncated") else "") + ref.get("tail", "")


async def _engine_pc_result_body(history, *, uid, payload, dispatch, run, device_id, mode, limits):
    call_ref = dispatch.get("tool_request_ref")
    is_command = dispatch["kind"] == "command"
    range_result = (is_command and isinstance(call_ref, str)
                    and call_ref.startswith(payload["run_id"] + ":read_file_chunk:"))
    force_handle = mode == "job_output"
    file_name = str(dispatch.get("file_path") or "").replace("\\", "/").rsplit("/", 1)[-1]
    file_suffix = "." + file_name.rsplit(".", 1)[-1].lower() if "." in file_name else ""
    convert_document = (dispatch.get("kind") == "read" and file_suffix in
                        {".docx", ".hwpx", ".pdf", ".xlsx"})
    cid = validate_conversation_id((run or {}).get("conversation_id"))
    if not cid:
        return None, _error(404, "oracle_mesh_run_unavailable")
    try:
        message_id = result_message_id(conversation_id=cid, command_id=dispatch["command_id"],
                                       revision_ref=dispatch["revision_ref"])
        reference = getattr(history, "reference_pc_original", None)
        size = dispatch.get("result_bytes")
        if (callable(reference) and is_command and not convert_document and not range_result and type(size) is int
                and (size > 4096 or force_handle)):
            target = await _output_device(history, uid=uid, dispatch=dispatch, device_id=device_id,
                                          run_id=payload["run_id"])
            ref = await reference(user_id=uid, subject_id=payload["subject_id"], run_id=payload["run_id"],
                                  device_id=target, dispatch=dispatch, conversation_id=cid,
                                  message_id=message_id)
            return {"output": _output_preview(ref), "output_ref": ref, "content_bytes": size,
                    "content_sha256": dispatch["result_sha256"], "image": None}, None
        stored = await history.read_oracle_mesh_original(
            user_id=uid, dispatch_id=dispatch["dispatch_id"], conversation_id=cid, message_id=message_id)
        if stored is None:
            return None, _error(404, "oracle_mesh_original_unavailable")
        content, digest = stored
        if (not isinstance(content, bytes) or hashlib.sha256(content).hexdigest() != digest
                or digest != dispatch.get("result_sha256")):
            raise ValueError("invalid stored original")
        name = str(dispatch.get("file_path") or "").replace("\\", "/").rsplit("/", 1)[-1]
        suffix = "." + name.rsplit(".", 1)[-1].lower() if "." in name else ""
        capped = False
        if convert_document:
            try:
                output = await _pc_whole_file_text(name, content, suffix)
            except Exception as exc:
                if getattr(exc, "code", None) == "pdf_empty_text":
                    return None, _error(422, "pc_read_document_unreadable",
                                        "이 PDF에는 읽을 수 있는 글자가 없습니다. 종이를 스캔한 파일로 보입니다.")
                if not _pc_document_unreadable_error(exc):
                    raise
                return None, _error(422, "pc_read_document_unreadable",
                                    "이 파일은 암호가 걸려 있거나 깨져 있어 읽지 못했습니다.")
            if output is None:
                return None, _error(422, "pc_read_document_unreadable",
                                    "이 파일은 암호가 걸려 있거나 깨져 있어 읽지 못했습니다.")
            # Office/PDF extraction can expand beyond the source byte cap. Keep
            # the existing read budget and say plainly when the returned text is partial.
            from .oracle_mesh_pc_paths import PC_FILES_READ_MAX_BYTES
            encoded = output.encode("utf-8")
            if len(encoded) > PC_FILES_READ_MAX_BYTES:
                marker = "\n[내용이 읽기 제한으로 잘렸습니다. 전체 내용이 아닙니다.]"
                budget = max(0, PC_FILES_READ_MAX_BYTES - len(marker.encode("utf-8")))
                output = encoded[:budget].decode("utf-8", errors="ignore") + marker
                content = output.encode("utf-8")
                digest = hashlib.sha256(content).hexdigest()
                capped = True
            else:
                content = encoded
                digest = hashlib.sha256(content).hexdigest()
        else:
            output = _pc_text_decode(content, suffix)
        if convert_document and (not isinstance(output, str) or not output.strip()):
            return None, _error(422, "pc_read_document_unreadable",
                                "이 파일은 암호가 걸려 있거나 깨져 있어 읽지 못했습니다.")
    except Exception:
        return None, _error(503, "oracle_mesh_original_unavailable")
    image = None
    if dispatch["kind"] == "read" and dispatch.get("content_is_image") is True:
        output, image = _typed_pc_image_projection(output, limits=limits)
    elif (dispatch["kind"] == "read" and dispatch.get("content_is_image") is not False
          and output.startswith(PC_IMAGE_ENVELOPE_PREFIX)):
        output, image = _pc_image_projection(output, limits=limits)
    body = {"output": output}
    if force_handle or not range_result:
        # The inline-or-handle decision is made once, in _engine_pc_public_output.
        body, error = await _engine_pc_public_output(
            history, payload=payload, uid=uid, dispatch=dispatch, output=output,
            device_id=device_id, force=force_handle,
        )
        if error is not None:
            return None, error
    if (image is None and isinstance(body.get("output_ref"), dict)
            and body["output_ref"].get("truncated") is True):
        note = (_document_preview_note(suffix, output, body["output_ref"], capped)
                if convert_document else _text_preview_note(output, body["output_ref"]))
        if note:
            if convert_document:
                body["output"] = body.get("output", "") + note
            else:
                body["output"] = _text_preview_with_note(output, body["output_ref"], note)
    if image is not None and "output_ref" not in body:
        projected = output.encode("utf-8")
        digest, content = hashlib.sha256(projected).hexdigest(), projected
    return {**body, "image": image, "content_sha256": digest, "content_bytes": len(content)}, None


def _pc_text_decode(content: bytes, suffix: str) -> str:
    """Decode a plain text read; a Korean Windows TXT/CSV may be cp949.

    A UTF-8 BOM is a file signature, not the first visible character. Decoding
    with ``utf-8-sig`` removes it so a CSV header cell never begins with an
    invisible U+FEFF for the model or the table view.
    """
    if content.startswith(codecs.BOM_UTF8):
        return content.decode("utf-8-sig")
    try:
        return content.decode("utf-8")
    except UnicodeDecodeError:
        if suffix in (".txt", ".csv"):
            return content.decode("cp949")
        raise


def _text_preview_note(output: str, ref: dict) -> str:
    """Tell the model the whole size, what it saw, and how to read the stored middle."""
    head, tail = str(ref.get("head") or ""), str(ref.get("tail") or "")
    total_chars, head_chars, tail_chars = len(output), len(head), len(tail)
    total_bytes = len(output.encode("utf-8"))
    head_bytes = len(head.encode("utf-8"))
    tail_bytes = len(tail.encode("utf-8"))
    handle = ref.get("handle")
    if not isinstance(handle, str) or not handle or total_chars <= 4096:
        return ""
    tail_start = max(head_bytes, total_bytes - tail_bytes)
    return (f"\n[읽기 안내] 전체 {total_chars:,}자(UTF-8 {total_bytes:,}바이트) 중 "
            f"앞 {head_chars:,}자와 뒤 {tail_chars:,}자만 보여 주었습니다. "
            f"가운데를 이어서 읽으려면 claw.pc.read_output을 handle=\"{handle}\", "
            f"offset={head_bytes}, length=65536으로 호출하세요. "
            f"offset과 length는 저장된 UTF-8 글의 바이트 위치이며 "
            f"(현재 본 범위: 0~{head_bytes}, {tail_start}~{total_bytes}), "
            f"결과의 next_offset으로 계속 읽습니다.")


def _text_preview_with_note(output: str, ref: dict, note: str) -> str:
    """Keep the plain-text preview and its next-read note under 4096 characters."""
    preview = _output_preview(ref)
    if len(preview) + len(note) <= 4095:
        return preview + note
    head = str(ref.get("head") or "")
    tail = str(ref.get("tail") or "")
    separator = "\n...\n" if ref.get("truncated") else ""
    available = 4095 - len(note) - len(separator)
    if available < 0:
        available = 0
    fitted_ref = ref
    fitted = preview
    fitted_note = note
    for _ in range(4):
        keep_head = available // 2
        if keep_head > len(head):
            keep_head = len(head)
        keep_tail = available - keep_head
        if keep_tail > len(tail):
            keep_tail = len(tail)
        if keep_head + keep_tail < available:
            keep_head = available - keep_tail
            if keep_head > len(head):
                keep_head = len(head)
        fitted_ref = {
            **ref,
            "head": head[:keep_head],
            "tail": tail[-keep_tail:] if keep_tail else "",
        }
        fitted = _output_preview(fitted_ref)
        fitted_note = _text_preview_note(output, fitted_ref)
        total = len(fitted) + len(fitted_note)
        if total <= 4095:
            return fitted + fitted_note
        available = available - (total - 4095)
        if available < 0:
            available = 0
    return fitted + fitted_note


def _document_preview_note(suffix: str, output: str, ref: dict, capped: bool) -> str:
    """Tell the model the whole size, viewed parts and the next document range."""
    if suffix == ".xlsx":
        return ("\n[읽기 안내] 이 엑셀 파일은 시트별로 처음 500개 데이터 행까지만 미리 보여 주었습니다. "
                "전체 시트 이름과 행 수는 본문 첫머리의 [시트 목록], 다음에 읽을 범위는 [시트 잘림 안내]를 보세요. "
                "다음 부분은 claw.pc.read_file_chunk에 path, sheet, range를 주어 읽습니다.")
    head, tail = str(ref.get("head") or ""), str(ref.get("tail") or "")
    total_units = len(output.encode("utf-16-le")) // 2
    head_units = len(head.encode("utf-16-le")) // 2
    tail_units = len(tail.encode("utf-16-le")) // 2
    tail_start = max(head_units, total_units - tail_units)
    whole = ("문서 변환 결과가 20,000,000바이트 상한에 걸려 일부만 저장되었습니다"
             if capped else f"전체 {total_units:,}자입니다")
    return (f"\n[읽기 안내] {whole}. 지금은 앞 {head_units:,}자(0~{head_units:,})와 "
            f"뒤 {tail_units:,}자({tail_start:,}~{total_units:,})만 보여 주었습니다. "
            f"가운데를 이어서 읽으려면 claw.pc.read_file_chunk를 같은 path, "
            f"offset={head_units}, length=65536으로 호출하세요. "
            f"offset은 추출된 문서 글자의 위치이며 결과의 next_offset으로 계속 읽습니다.")


def _col_letter(index: int) -> str:
    letters = ""
    while index > 0:
        index, left = divmod(index - 1, 26)
        letters = chr(65 + left) + letters
    return letters or "A"


def _pc_xlsx_sheets_meta(content: bytes) -> list[dict[str, Any]]:
    """Sheet names, used ranges and row counts, read without loading cell values."""
    from openpyxl import load_workbook
    from padiem_ai_core.document_normalization import (
        _OOXML_MEMBER_BUDGET, _sanitized_ooxml_file, validate_ooxml_archive,
    )

    source = BytesIO(content)
    if source.read(8) == bytes.fromhex("d0cf11e0a1b11ae1"):
        return []
    source.seek(0)
    budget = _OOXML_MEMBER_BUDGET.set(None)
    try:
        validate_ooxml_archive(source)
        with _sanitized_ooxml_file(source) as safe:
            book = load_workbook(safe, read_only=True, keep_links=False)
            try:
                rows: list[dict[str, Any]] = []
                for sheet_name in book.sheetnames:
                    sheet = book[sheet_name]
                    try:
                        dimension = str(sheet.calculate_dimension() or "")
                    except Exception:
                        dimension = ""
                    match = re.fullmatch(
                        r"([A-Z]{1,3})([1-9][0-9]{0,6})(?::([A-Z]{1,3})([1-9][0-9]{0,6}))?",
                        dimension,
                    )
                    if match:
                        first_col, first_row = match.group(1), int(match.group(2))
                        last_col = match.group(3) or first_col
                        last_row = int(match.group(4) or match.group(2))
                    else:
                        first_col, first_row = "A", 1
                        last_col = _col_letter(max(1, int(getattr(sheet, "max_column", 1) or 1)))
                        last_row = max(1, int(getattr(sheet, "max_row", 1) or 1))
                    rows.append({
                        "name": sheet_name, "first_col": first_col, "last_col": last_col,
                        "first_row": first_row, "last_row": last_row,
                    })
                return rows
            finally:
                book.close()
    finally:
        _OOXML_MEMBER_BUDGET.reset(budget)


def _pc_document_unreadable_error(exc: Exception) -> bool:
    from padiem_ai_core.document_normalization import DocumentNormalizationError
    return isinstance(exc, DocumentNormalizationError) and exc.code in {
        "ooxml_malformed", "ooxml_encrypted", "ooxml_invalid_xml",
        "docx_missing_part", "docx_empty", "hwpx_missing_part", "hwpx_empty",
        "pdf_invalid", "pdf_encrypted", "pdf_empty_text", "pdf_page_text_invalid",
        "xlsx_invalid", "xlsx_empty", "xlsx_no_sheets", "xlsx_no_headers",
        "invalid_binary_payload",
    }


async def _pc_whole_file_text(name: str, content: bytes, suffix: str) -> str | None:
    """Extract supported whole-file reads through Chat's existing isolated readers."""
    from .document_read_threads import read_document_off_loop
    if suffix == ".xlsx":
        return await read_document_off_loop(_pc_xlsx_text, name, content)
    if (suffix in {".docx", ".hwpx"} and not content.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08"))):
        return None
    if suffix == ".pdf" and not content.startswith(b"%PDF-"):
        return None
    return await read_document_off_loop(_pc_document_suffix_text, name, content, suffix)


def _pc_document_suffix_text(name: str, content: bytes, suffix: str) -> str | None:
    """Select the binary parser by verified suffix, never by text sniffing."""
    from padiem_ai_core.document_normalization import (
        _extract_docx_blocks, extract_hwpx_text, _extract_pdf_text,
    )
    if suffix == ".docx":
        text, segments = _extract_docx_blocks(content)
        marked = []
        for segment in segments:
            locator = getattr(segment, "locator", None)
            kind = getattr(locator, "kind", None) if locator is not None else None
            if locator is not None and getattr(kind, "value", None) == "row":
                marked.append(f"[DOCX table row {locator.value}; source evidence]\n{segment.text}")
            else:
                marked.append(segment.text)
        return "\n".join(marked) or text
    if suffix == ".hwpx":
        return extract_hwpx_text(content)
    if suffix == ".pdf":
        return _extract_pdf_text(content)
    return None


def _pc_xlsx_text(name: str, content: bytes) -> str | None:
    """Render each bounded worksheet; formula cells without caches stay explicit."""
    from padiem_ai_core.document_normalization import read_xlsx_table, _extract_xlsx_text

    # Canonical extractor sanitizes the archive and pairs data_only values with
    # formulas. Any failure here is converted to the same safe refusal upstream.
    formulas = _extract_xlsx_text(content)
    metas = _pc_xlsx_sheets_meta(content)
    summary = ["[시트 목록]"]
    for meta in metas:
        max_row = meta["last_row"]
        data_rows = max(0, max_row - 1)
        line = (f"- {meta['name']}: 범위 {meta['first_col']}{meta['first_row']}:"
                f"{meta['last_col']}{max_row}, 전체 {data_rows}행(머리글 포함 {max_row}행)")
        if max_row > 501:  # tier-limit-keep: 3 기존 시트 미리보기 500데이터행과 머리글 한 줄
            next_range = f"{meta['first_col']}502:{meta['last_col']}{max_row}"
            line += f", 처음 500행 표시, 다음 읽기 sheet=\"{meta['name']}\", range=\"{next_range}\""
        summary.append(line)
    show_summary = bool(metas[1:]) or any(
        meta["last_row"] > 501 for meta in metas)  # tier-limit-keep: 3 기존 시트 미리보기 500데이터행과 머리글 한 줄
    parts = ["\n".join(summary)] if show_summary else []
    index = 0
    while True:
        try:
            table = read_xlsx_table(
                name=name, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                payload=content, sheet_index=index,
            )
        except Exception as exc:
            from padiem_ai_core.document_normalization import DocumentNormalizationError
            if isinstance(exc, DocumentNormalizationError) and exc.code == "xlsx_sheet_missing":
                break
            raise
        rows = [table.headers, *table.rows]
        parts.append(f"[Sheet: {table.sheet_title}]\n" + "\n".join("\t".join(row) for row in rows))
        if table.truncated:
            meta = metas[index] if index < len(metas) else None
            shown = len(table.rows)
            next_excel_row = 2 + shown
            if meta is not None:
                max_row = meta["last_row"]
                data_rows = max(0, max_row - 1)
                next_range = f"{meta['first_col']}{next_excel_row}:{meta['last_col']}{max_row}"
                parts.append(
                    f"[시트 잘림 안내] '{table.sheet_title}' 시트는 처음 {shown}개 데이터 행"
                    f"(Excel 2~{1 + shown}행)만 보여 주었습니다. 전체 {data_rows}개 데이터 행"
                    f"(Excel 1~{max_row}행) 중입니다. 다음 데이터 행 {shown + 1}번째는 "
                    f"Excel {next_excel_row}행입니다. 다음 부분은 claw.pc.read_file_chunk로 "
                    f"path, sheet=\"{table.sheet_title}\", range=\"{next_range}\"를 지정해 읽으세요."
                )
            else:
                parts.append(
                    f"[시트 잘림 안내] '{table.sheet_title}' 시트는 처음 {shown}개 데이터 행만 보여 주었습니다. "
                    f"다음 부분은 claw.pc.read_file_chunk로 path, sheet, range를 지정해 읽으세요."
                )
        index += 1
    missing_cache = [line for line in formulas.splitlines() if "(no cached value)" in line]
    if missing_cache:
        parts.append("[Formula cells without cached values]\n" + "\n".join(missing_cache))
    return "\n\n".join(parts) or None


def _engine_pc_job_response(response: JSONResponse, mode: str) -> JSONResponse:
    if mode != "job_start" or response.status_code != 200:
        return response
    dispatch = json.loads(response.body)["dispatch"]
    return _response({"ok": True, "result": {
        "job_id": dispatch["dispatch_id"], "state": dispatch["state"],
        "device_id": dispatch["device_id"], "kind": dispatch["kind"],
    }})


async def _engine_pc_output_call(history_store: Any, *, payload: dict, uid: str, device_id: str) -> JSONResponse:
    """Read only the current authenticated owner/run/device's opaque output."""
    mode = payload["mode"]
    owner = {"user_id": uid, "subject_id": payload["subject_id"],
             "run_id": payload["run_id"], "device_id": device_id}
    try:
        if mode == "store_output":
            if (payload.get("source") != "pc_batch" or not isinstance(payload.get("output"), str)
                or not isinstance(payload.get("tool_call_ref"), str)
                or _PC_FILES_SAFE_REF.fullmatch(payload["tool_call_ref"]) is None):
                return _error(422, "pc_output_source_invalid")
            method = getattr(history_store, "store_pc_output", None)
            if not callable(method):
                return _error(503, "pc_output_store_unavailable")
            result = await method(**owner, dispatch_id="", content=payload["output"],
                                  source="pc_batch:" + payload["tool_call_ref"])
        else:
            handle = payload.get("handle")
            if not isinstance(handle, str) or re.fullmatch(r"[0-9a-f]{64}", handle) is None:
                return _error(422, "pc_output_handle_invalid")
            if mode == "read_output":
                method = getattr(history_store, "read_pc_output", None)
                if not callable(method):
                    return _error(503, "pc_output_store_unavailable")
                result = await method(**owner, handle=handle, offset=payload["offset"], length=payload["length"])
            else:
                query = payload.get("query")
                if not isinstance(query, str) or not query:
                    return _error(422, "pc_output_query_invalid")
                method = getattr(history_store, "search_pc_output", None)
                if not callable(method):
                    return _error(503, "pc_output_store_unavailable")
                result = await method(**owner, handle=handle, query=query)
        if not isinstance(result, dict):
            raise ValueError("invalid output response")
        return _response({"ok": True, "result": result})
    except (FileNotFoundError, PermissionError, HistoryForbidden):
        return _error(404, "pc_output_unavailable")
    except Exception:
        return _error(503, "pc_output_store_unavailable")


PC_IMAGE_ENVELOPE_PREFIX = "PADIEM_IMAGE_CONTENT:"
PC_IMAGE_LONG_EDGE_MAX = IMAGE_LONG_EDGE_MEMBER
PC_IMAGE_BYTE_CAP = IMAGE_BYTE_CAP_MEMBER
_PC_IMAGE_FORMATS = {"image/png": "PNG", "image/jpeg": "JPEG", "image/webp": "WEBP", "image/gif": "GIF"}


def _pc_image_matches_mime(raw: bytes, mime: object) -> bool:
    """Use the shared Chat-side image inspector without changing the bytes."""
    expected = _PC_IMAGE_FORMATS.get(mime) if isinstance(mime, str) else None
    if expected is None:
        return False
    try:
        from padiem_ai_core.image_helpers import inspect_image

        return inspect_image(raw).format == expected
    except (ImportError, ValueError):
        return False


def _typed_pc_image_projection(output: str, limits: PcToolLimits | None = None):
    """Validate an explicitly identified image without reinterpreting text."""
    import base64

    invalid = ("이미지 데이터가 올바르지 않아 그림을 보내지 못했습니다.",
               {"type": "error", "code": "pc_image_invalid"})
    if not output.startswith(PC_IMAGE_ENVELOPE_PREFIX):
        return invalid
    mime, separator, encoded = output[len(PC_IMAGE_ENVELOPE_PREFIX):].partition(":")
    if not separator:
        return invalid
    try:
        raw = base64.b64decode(encoded, validate=True)
    except ValueError:
        return invalid
    if not _pc_image_matches_mime(raw, mime.strip()):
        # An unusable original above the member cap cannot be sent unscaled.
        cap = (MEMBER_LIMITS if limits is None else limits).image_byte_cap
        if cap is not None and len(raw) > cap:
            return ("이미지 크기 제한을 초과하여 그림을 보내지 못했습니다.",
                    {"type": "error", "code": "pc_image_size_limit_exceeded",
                     "resized": False, "original_size": None, "result_size": None,
                     "original_bytes": len(raw), "result_bytes": len(raw)})
        return invalid
    projected, block = _pc_image_projection(output, limits=limits)
    if isinstance(block, dict) and block.get("type") == "error":
        return projected, block
    if not isinstance(block, dict) or block.get("type") != "image":
        return invalid
    try:
        delivered = base64.b64decode(block["data"], validate=True)
    except (KeyError, TypeError, ValueError):
        return invalid
    return (projected, block) if _pc_image_matches_mime(delivered, block.get("mimeType")) else invalid


def _pc_image_projection(
    output: str, limits: PcToolLimits | None = None,
) -> tuple[str, dict[str, str] | None]:
    """#7447: one image envelope becomes a bounded note + one MCP image block.

    This handler is where the MCP/file lanes read a stored PC read result, so
    the envelope the PC agent frames is projected here as well as in the
    Engine driver. Anything that does not parse returns untouched.
    """
    if not output.startswith(PC_IMAGE_ENVELOPE_PREFIX):
        return output, None
    head, _, encoded = output[len(PC_IMAGE_ENVELOPE_PREFIX):].partition(":")
    mime = head.strip()
    if mime not in ("image/png", "image/jpeg", "image/webp", "image/gif") or not encoded:
        return output, None
    import base64
    try:
        raw = base64.b64decode(encoded, validate=True)
    except Exception:
        return output, None
    note = (f"이미지 파일을 읽었습니다: {mime}, {len(raw):,}바이트. "
            "(축소 없이 원본 그대로)")
    limits = MEMBER_LIMITS if limits is None else limits
    if limits.images_unbounded:
        # The administrator lane has no image bound of ours (owner decision
        # 2026-11-29): the original bytes travel as-is, with no downscale and
        # no re-encode. A receiving side that refuses reports its own error.
        return (note, {"type": "image", "mimeType": mime,
                       "data": base64.b64encode(raw).decode("ascii"),
                       "resized": False, "original_size": None, "result_size": None,
                       "original_bytes": len(raw), "result_bytes": len(raw)})
    try:
        import io
        from PIL import Image

        image = Image.open(io.BytesIO(raw))
        source_size = image.size
        long_edge = max(image.size)
        if long_edge > limits.image_long_edge:
            ratio = limits.image_long_edge / long_edge
            image = image.resize(
                (max(1, round(image.size[0] * ratio)),
                 max(1, round(image.size[1] * ratio))))
            note_extra = f" 긴 변 {long_edge}px를 {limits.image_long_edge}px로 축소."
        else:
            note_extra = ""
        fmt = "PNG" if mime == "image/png" else (
            "JPEG" if mime == "image/jpeg" else "PNG")
        buf = io.BytesIO()
        image.save(buf, format=fmt)
        if len(buf.getvalue()) > limits.image_byte_cap:
            converted = image.convert("RGB")
            for quality, edge in ((80, None), (50, 1280), (35, 800)):
                buf = io.BytesIO()
                step = converted
                if edge and max(step.size) > edge:
                    ratio = edge / max(step.size)
                    step = step.resize((max(1, round(step.size[0] * ratio)),
                                        max(1, round(step.size[1] * ratio))))
                step.save(buf, format="JPEG", quality=quality)
                fmt = "JPEG"
                if len(buf.getvalue()) <= limits.image_byte_cap:
                    break
            image = step
            note_extra = f" 용량 상한에 맞춰 JPEG({quality})로 재부호화.{note_extra}"
        out_mime = {"PNG": "image/png", "JPEG": "image/jpeg"}[fmt]
        data = buf.getvalue()
        if len(data) > limits.image_byte_cap:
            # Three compression passes are not a proof of a bound. Fail closed.
            return ("이미지 크기 제한을 초과하여 그림을 보내지 못했습니다.",
                    {"type": "error", "code": "pc_image_size_limit_exceeded",
                     "resized": image.size != source_size,
                     "original_size": list(source_size),
                     "result_size": list(image.size),
                     "original_bytes": len(raw), "result_bytes": len(data)})
        note = (
            f"이미지 파일을 읽었습니다: {mime}, "
            f"{source_size[0]}x{source_size[1]} → {image.size[0]}x{image.size[1]}, "
            f"{len(data):,}바이트.{note_extra}"
        )
    except Exception:
        # Pillow unavailable or an undecodable frame: the projection still
        # carries what the PC actually read, with no downscale claim — but an
        # original above limits.image_byte_cap never ships unscaled. Without
        # Pillow there is no way to meet the cap, so the caller gets the
        # bounded text only (CTO decision 2026-11-13, #7447 follow-up).
        if len(raw) > limits.image_byte_cap:
            return ("이미지 크기 제한을 초과하여 그림을 보내지 못했습니다.",
                    {"type": "error", "code": "pc_image_size_limit_exceeded",
                     "resized": False, "original_size": None, "result_size": None,
                     "original_bytes": len(raw), "result_bytes": len(raw)})
        return note, {"type": "image", "mimeType": mime,
                      "data": base64.b64encode(raw).decode("ascii"),
                      "resized": False, "original_size": None, "result_size": None,
                      "original_bytes": len(raw), "result_bytes": len(raw)}
    return note, {"type": "image", "mimeType": out_mime,
                  "data": base64.b64encode(data).decode("ascii"),
                  "resized": image.size != source_size,
                  "original_size": list(source_size), "result_size": list(image.size),
                  "original_bytes": len(raw), "result_bytes": len(data)}
