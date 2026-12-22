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
        retried = False
        while True:
            try:
                ref = await store(user_id=uid, subject_id=payload["subject_id"],
                                  run_id=payload["run_id"], device_id=device_id,
                                  dispatch_id=dispatch["dispatch_id"], content=output)
            except Exception:
                if retried:
                    return None, _error(503, "pc_output_store_unavailable")
                retried = True
                continue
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
    cid = validate_conversation_id((run or {}).get("conversation_id"))
    if not cid:
        return None, _error(404, "oracle_mesh_run_unavailable")
    try:
        message_id = result_message_id(conversation_id=cid, command_id=dispatch["command_id"],
                                       revision_ref=dispatch["revision_ref"])
        reference = getattr(history, "reference_pc_original", None)
        size = dispatch.get("result_bytes")
        if (callable(reference) and is_command and not range_result and type(size) is int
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
        output = content.decode("utf-8")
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
