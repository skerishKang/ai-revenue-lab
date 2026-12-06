"""Project captured PowerShell streams without treating native stderr as XML."""

from __future__ import annotations

import base64
import re
from xml.etree import ElementTree

from padiem_ai_core.output_store import PC_OUTPUT_PART_BYTES
from padiem_ai_core.pc_shell_selection import PC_SHELL_STREAMS_PREFIX

_HEADER = re.compile(rb"(?:\xef\xbb\xbf)?#< CLIXML\r?\n")
# tier-limit-keep: 4 XML 파싱은 저장 출력 한 페이지까지만 (넘으면 원본 유지)
MAX_CLIXML_BYTES = PC_OUTPUT_PART_BYTES
_DECLARATION = re.compile(rb"<!\s*(?:DOCTYPE|ENTITY)", re.IGNORECASE)
_NS = "{http://schemas.microsoft.com/powershell/2004/04}"
_ROOT = re.compile(rb'<Objs(?:\s[^<>]*)?\sxmlns="http://schemas\.microsoft\.com/powershell/2004/04"[^<>]*>')
_END = b"</Objs>"
_XML_ESCAPE = re.compile(r"_x([0-9a-fA-F]{4})_")


def _clixml_messages(document: bytes) -> bytes | None:
    # A document over one stored output page, or one that declares a DTD or an
    # entity, is left as the original stderr bytes: parsing it is not worth the
    # memory and entity expansion it would allow.
    if len(document) > MAX_CLIXML_BYTES or _DECLARATION.search(document):
        return None
    try:
        root = ElementTree.fromstring(document)
    except (ElementTree.ParseError, ValueError):
        return None
    if root.tag != _NS + "Objs" or (root.text or "").strip():
        return None
    messages = []
    for record in root:
        if (record.tail or "").strip():
            return None
        if record.tag == _NS + "S" and not len(record):
            messages.append(record.text or "")
        elif record.tag == _NS + "Obj":
            display = record.findtext(_NS + "ToString")
            if display is None:
                return None
            messages.append(display)
        else:
            return None
    if not messages:
        return None
    text = _XML_ESCAPE.sub(lambda match: chr(int(match[1], 16)), "".join(messages))
    # CLI XML escapes UTF-16 code units. Join a surrogate pair before UTF-8.
    return text.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace").encode("utf-8")


def render_powershell_stderr(stderr: bytes) -> bytes:
    """Replace complete tagged documents and leave every native byte intact."""
    head = _HEADER.search(stderr)
    if head is None:
        return stderr
    parts = []
    cursor = 0
    while head is not None:
        following = _HEADER.search(stderr, head.end())
        limit = following.start() if following is not None else len(stderr)
        root = _ROOT.search(stderr, head.end(), limit)
        if root is not None:
            close = stderr.find(_END, root.end(), limit)
            if close != -1:
                end = close + len(_END)
                # A declaration before the root is outside the slice handed to
                # ElementTree; reject that region here as well.
                messages = (
                    None if _DECLARATION.search(stderr, head.end(), end)
                    else _clixml_messages(stderr[root.start():end])
                )
                if messages is not None:
                    # Native stderr can surround the marker or precede the XML without a newline.
                    parts.extend((stderr[cursor:head.start()], stderr[head.end():root.start()], messages))
                    cursor = end
        head = following
    parts.append(stderr[cursor:])
    return b"".join(parts)


def combine_process_streams(stdout: bytes, stderr: bytes) -> bytes:
    return stdout + render_powershell_stderr(stderr)


def read_system_shell_streams(body: bytes) -> tuple[bytes, bytes] | None:
    """Unpack the single ASCII record from the system PowerShell dispatcher."""
    prefix = PC_SHELL_STREAMS_PREFIX.encode("ascii")
    record = body.rstrip(b"\r\n")
    if not record.startswith(prefix):
        return None
    stdout, delimiter, stderr = record[len(prefix):].partition(b":")
    if not delimiter:
        return None
    try:
        return base64.b64decode(stdout, validate=True), base64.b64decode(stderr, validate=True)
    except ValueError:
        return None
