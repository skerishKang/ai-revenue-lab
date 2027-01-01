"""Engine result lookup and image projection."""
from __future__ import annotations

import hashlib
import json
import re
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
        if convert_document:
            try:
                output = await _pc_whole_file_text(name, content, suffix)
            except Exception as exc:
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
            else:
                content = encoded
                digest = hashlib.sha256(content).hexdigest()
        else:
            output = content.decode("utf-8")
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
    if image is not None and "output_ref" not in body:
        projected = output.encode("utf-8")
        digest, content = hashlib.sha256(projected).hexdigest(), projected
    return {**body, "image": image, "content_sha256": digest, "content_bytes": len(content)}, None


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
    parts = []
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
            parts.append("[This sheet is truncated by the read limit; the content is incomplete.]")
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
