"""Shared constants and image projection for PC file tools."""
from __future__ import annotations

from padiem_ai_core.pc_tool_limits import (
    IMAGE_BYTE_CAP_MEMBER,
    IMAGE_LONG_EDGE_MEMBER,
    MEMBER_LIMITS,
    READ_MAX_BYTES_MEMBER,
    PcToolLimits,
)

CLAW_ENGINE_PC_FILES_URL = "https://padiem-chat.internal/internal/claw/engine-pc-files"
CHAT_ENGINE_PC_FILES_URL = "https://padiem-chat.internal/internal/chat/engine-pc-files"
PC_FILE_ERROR_PREFIX = "PADIEM_PC_FILE_ERROR:"
#: One line the write, move and delete commands print: the machine-readable
#: account of what happened, including where the original was backed up to.
PC_WRITE_ACCOUNT_PREFIX = "PADIEM_PC_ACCOUNT="
#: The closed reason namespace one change may report. Anything else is the
#: generic failure, so a PC-side message never becomes part of a refusal code.
PC_WRITE_REASONS = frozenset({"backup_failed", "target_exists", "path_invalid", "failed",
                               # #9124-13: a member's write whose parent folder is absent.
                               "parent_missing",
                               # #9124 files: the PC helper writes with the member's own rights.
                               "access_denied",
                               # Its delete goes to the member's Recycle Bin or does not happen.
                               "recycle_unavailable",
                               # #7065: the ways a find-and-replace refuses: the text
                               # was not there, it was there more than once, or the
                               # file is not UTF-8 at all (a cp949/ANSI file would
                               # lose its other Korean letters to the rewrite).
                               "edit_not_found", "edit_not_unique", "edit_conflict",
                               "edit_verification_failed", "edit_encoding_unsupported"})
#: 한 번의 읽기 답이 담는 양(#5882 A). 파일 전체 크기 제한이 아니라 한
#: 답의 크기다: 이보다 큰 파일은 read_file이 첫 구간 + 전체 크기 +
#: next_offset을 돌려주고 read_file_chunk로 이어진다. Chat 읽기 레인과
#: 설치된 커넥터의 읽기 봉투가 같은 숫자를 쓴다.
PC_FILES_READ_MAX_BYTES = READ_MAX_BYTES_MEMBER
#: #7447: the ASCII envelope the PC agent frames an image read in. The engine
#: parses it, downscales toward the wire limits and projects one MCP image
#: block; the plain text answer carries what the model lane needs instead.
PC_IMAGE_ENVELOPE_PREFIX = "PADIEM_IMAGE_CONTENT:"
PC_IMAGE_LONG_EDGE_MAX = IMAGE_LONG_EDGE_MEMBER
PC_IMAGE_BYTE_CAP = IMAGE_BYTE_CAP_MEMBER

#: Picture names the MCP lane can turn into one image block.
_PC_IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".webp")


def _pc_image_path(value) -> bool:
    return isinstance(value, str) and value.lower().endswith(_PC_IMAGE_SUFFIXES)


def _pc_image_projection(
    output: str, limits: PcToolLimits | None = None,
) -> tuple[str, dict[str, str] | None]:
    """Turn one image envelope into a bounded note + one MCP image block.

    The envelope is the PC agent's own ASCII frame
    (``PADIEM_IMAGE_CONTENT=<mime>:<base64>``); anything that does not parse
    is returned untouched so an ordinary text read never changes shape.
    Downscaling reuses Pillow (the receipt-verified 12.3.0 runtime) toward
    the wire limits — long edge 2000, byte cap 300 KB — and says so in the
    note; without Pillow, or for a frame Pillow refuses (multi-frame GIF),
    the original bytes travel with no downscale claim.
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
        # Administrator lane: no image bound of ours; original bytes travel.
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
            # One pass is rarely enough for a noisy capture; at most three
            # bounded steps (JPEG quality, then the long edge) walk the size
            # down, and the note reports wherever this actually landed.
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
        # Pillow missing or an undecodable frame: the projection still carries
        # what the PC actually read, with no downscale claim — but an original
        # above limits.image_byte_cap never ships unscaled. Without Pillow there
        # is no way to meet the cap, so the caller gets the bounded text only
        # (CTO decision 2026-11-13, #7447 follow-up).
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
