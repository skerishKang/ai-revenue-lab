"""#6460 PC large-file reads: one bounded range of one approved file.

A file is never sent whole. The model asks for a byte range of a text file or a
character range of an already-extracted document, and this module builds the
one PowerShell script that answers it:

* text files are read as UTF-8 or BOM-marked UTF-16 and cut on a character
  boundary. ``next_offset`` is the first byte of the next chunk. Repeating
  the same request after an interruption returns exactly the same range;
* office/PDF/HWPX files use the fixed verified helper-release parser EXE
  when the server has a fresh exact paired-release report from this PC. Older
  or unpaired PCs keep the existing isolated Python child. Both use the
  PADIEM-PC-DOC/2 raw-binary stdin stream and preserve the UTF-16 character
  range, next_offset and eof contract; member source bytes use the central
  grade row and verified admins pass None.

Offsets are always server-declared: the caller may name a range, the PC never
expands it.
"""

from __future__ import annotations

import base64
from typing import Any
from padiem_ai_core.pc_tool_limits import MEMBER_LIMITS
from padiem_ai_core.powershell_literal import ps_literal
from .pc_file_direct import read_chunk_header, read_document_header, read_lines_header

#: One answer carries at most this many bytes/characters. The Engine sends an
#: explicit length from its own setting; this is the transport ceiling.
PC_READ_CHUNK_MAX_BYTES = 1_000_000  # tier-limit-keep: 4 one byte/char range response; next_offset resumes the file
# tier-limit-keep: 4 reviewed 1-TiB connector seek-address envelope to reject extreme sparse offsets;
# not a claim that Windows or FileStream has a 1-TiB maximum. Keep the receive/projection contract aligned.
PC_READ_OFFSET_MAX = 1 << 40
from .claw_pc_line_read import (
    PC_READ_LINE_MAX_COUNT, PC_READ_LINE_MAX_BYTES, pc_read_line_lines,
)
from .claw_pc_document_read import pc_document_lines, pc_office_text_lines
PC_READ_OFFICE_EXTENSIONS = (".docx", ".xlsx", ".pdf", ".hwpx")
PC_READ_OFFICE_MEDIA = {
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".pdf": "application/pdf",
    ".hwpx": "application/hwp+zip",
}

def pc_read_offset(value: Any) -> int | None:
    if type(value) is not int or value < 0 or value > PC_READ_OFFSET_MAX:
        return None
    return value


def pc_read_length(value: Any) -> int | None:
    if type(value) is not int or not 0 < value <= PC_READ_CHUNK_MAX_BYTES:
        return None
    return value


def is_office_name(filename: str) -> bool:
    return isinstance(filename, str) and filename.lower().endswith(
        PC_READ_OFFICE_EXTENSIONS
    )


def office_media_type(filename: str) -> str | None:
    text = filename.lower()
    for ext, media in PC_READ_OFFICE_MEDIA.items():
        if text.endswith(ext):
            return media
    return None


def _ps_literal(value: str) -> str:
    # #7559: PowerShell closes a string on five quote characters; the shared
    # literal doubles all of them (PowerShell's own escaping rule).
    return ps_literal(value)


def _ps_utf8_base64(value: str) -> str:
    # PowerShell 5.1 command transport can read non-ASCII source as ANSI.
    encoded = base64.b64encode(value.encode("utf-8")).decode("ascii")
    return "[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('" + encoded + "'))"


def _windows_root(value: str) -> str:
    """One Windows root ending in a single separator.

    ``"C:"`` is not the C: drive root on Windows - it is that drive's current
    folder - so the guard walks from ``"C:\\"`` instead. Both separators and a
    doubled trailing separator are folded into one, so a segment is never joined
    onto a drive-relative path.
    """
    text = value.strip().replace("/", "\\")
    if len(text) == 2 and text[1] == ":" and text[0].isalpha():
        return text + "\\"
    return text if text.endswith("\\") else text + "\\"


def pc_read_chunk_command(
    *, root: str, relative: str, offset: int | None = None,
    length: int | None = None, start_line: int | None = None,
    line_count: int | None = None, page: int | None = None,
    page_count: int | None = None, sheet: str | None = None,
    cell_range: str | None = None,
    source_max_bytes: int | None = MEMBER_LIMITS.read_max_bytes,
    parser_ready: bool = False,
    selection_unbounded: bool = False,
    xlsx_list: bool = False,
) -> str:
    """Build the one range-read script for ``root/relative``.

    ``ValueError`` means the caller did not validate its own values; the route
    refuses instead of running a widened command.
    """
    if (
        not isinstance(root, str) or not root or len(root) > 32000
        or any(ord(ch) < 32 for ch in root)
    ):
        raise ValueError("approved root is not usable")
    if (
        not isinstance(relative, str) or not relative or len(relative) > 2048
        or any(ord(ch) < 32 for ch in relative)
    ):
        raise ValueError("relative path is not usable")
    line_mode = start_line is not None or line_count is not None
    document_mode = any(value is not None for value in (
        page, page_count, sheet, cell_range))
    if type(selection_unbounded) is not bool or (selection_unbounded and not document_mode):
        raise ValueError("document selection grade must be server-owned")
    if type(xlsx_list) is not bool or (xlsx_list and (
        not relative.lower().endswith(".xlsx") or line_mode or document_mode
        or offset is not None or length is not None
    )):
        raise ValueError("invalid XLSX metadata selection")
    if document_mode:
        if line_mode or offset is not None or length is not None:
            raise ValueError("PDF/XLSX selectors cannot be mixed with other ranges")
    elif line_mode:
        if (offset is not None or length is not None
                or type(start_line) is not int or not 1 <= start_line <= PC_READ_OFFSET_MAX
                or type(line_count) is not int or not 1 <= line_count <= PC_READ_LINE_MAX_COUNT):
            raise ValueError("start_line and line_count require a bounded pair without bytes")
    elif not xlsx_list and (pc_read_offset(offset) is None or pc_read_length(length) is None):
        raise ValueError("offset and length require a bounded pair")
    file_name = relative.replace("\\", "/").rsplit("/", 1)[-1]
    office = is_office_name(file_name)
    if line_mode and office:
        raise ValueError("line ranges require UTF-8 text; PDF/XLSX selection belongs to 3b")
    # Fail before building any PC command when an input selector is malformed.
    selector_lines = (pc_document_lines(
        name=file_name, page=page, page_count=page_count,
        sheet=sheet, cell_range=cell_range, source_max_bytes=source_max_bytes,
        parser_ready=parser_ready,
        selection_unbounded=selection_unbounded,
    ) if document_mode else None)
    lines = [
        "$ErrorActionPreference='SilentlyContinue'",
        "[Console]::OutputEncoding=New-Object Text.UTF8Encoding $false",
        "$OutputEncoding=New-Object Text.UTF8Encoding $false",
        "$path=" + _ps_utf8_base64(root.rstrip("/") + "/" + relative.replace("\\", "/")),
        *([] if document_mode or xlsx_list else [
            ("$startLine=[int64]" + str(start_line) if line_mode
             else "$offset=[int64]" + str(offset)),
            ("$lineCount=[int64]" + str(line_count) if line_mode
             else "$length=[int64]" + str(length)),
        ]),
        "$items=Get-Item -LiteralPath $path -Force -ErrorAction SilentlyContinue",
        "if($items -eq $null -or $items.PSIsContainer){",
        '  \'{"ok":false,"error":"not_a_file"}\'',
        "  return",
        "}",
        # #5994 D3 후속: a junction or a symbolic link below the granted root
        # must never carry a chunk read outside it. Every folder from the root
        # down to the file - and the file itself - is checked for the
        # ReparsePoint attribute before one byte is read, and the refusal
        # closes the read ({"ok":false,"error":"link_refused"}).
        "$guardRoot=" + _ps_utf8_base64(_windows_root(root)),
        "$relative=" + _ps_utf8_base64(relative.replace("\\", "/")),
        "$guardHit=$null",
        "try{",
        "  $walk=$guardRoot",
        "  foreach($seg in ($relative.Replace('\\','/') -split '/')){",
        "    if(-not $seg){continue}",
        "    $walk=Join-Path $walk $seg",
        "    if(-not (Test-Path -LiteralPath $walk)){break}",
        "    $item=Get-Item -LiteralPath $walk -Force -ErrorAction SilentlyContinue",
        "    if($item -and (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0)){$guardHit=$walk;break}",
        "  }",
        "}catch{$guardHit=$guardRoot}",
        "if($guardHit){",
        '  \'{"ok":false,"error":"link_refused","message":"이 위치는 바로가기 폴더를 거쳐서 읽을 수 없습니다."}\'',
        "  return",
        "}",
        "$size=[int64]$items.Length",
    ]
    header = ""
    # #9124: a document read may also say what it asks for, so a helper can fetch the file and the
    # server's own parser reads the part from it (empty unless switched on).
    if xlsx_list or document_mode or office:
        select = {"mode": "sheets"} if xlsx_list else {"mode": "extract", "offset": offset, "length": length}
        if document_mode:
            select = {"mode": "select", **({"page": page, "page_count": page_count} if sheet is None else {
                "sheet": sheet, "range": cell_range}), **({"unbounded": True} if selection_unbounded else {})}
        header = read_document_header(root=root, relative=relative, max_bytes=source_max_bytes, select=select)
    if xlsx_list:
        from .claw_pc_xlsx_sheet_list import xlsx_sheet_list_lines
        lines.extend(xlsx_sheet_list_lines(source_max_bytes))
    elif document_mode:
        lines.extend(selector_lines)
    elif line_mode:
        lines.extend(pc_read_line_lines())
        header = read_lines_header(root=root, relative=relative, start_line=start_line, line_count=line_count)
    elif office:
        lines.extend(pc_office_text_lines(
            name=file_name, media_type=office_media_type(file_name) or "",
            source_max_bytes=source_max_bytes, parser_ready=parser_ready,
        ))
    else:
        lines.extend(_text_lines())
        # #9124: a plain text byte range may also say what it asks for (empty unless switched on).
        header = read_chunk_header(root=root, relative=relative, offset=offset, length=length)
    return header + "\n".join(lines)


def _text_lines() -> list[str]:
    return [
        "if($offset -gt $size){",
        "  '{\"ok\":false,\"error\":\"offset_out_of_range\",\"size_bytes\":' + $size + '}'",
        "  return",
        "}",
        # #30: Windows PowerShell 5.1 writes `>`/Out-File output as UTF-16LE, so
        # a log or build file that starts with a text BOM is text, not binary.
        # The BOM picks the encoding; a file without one keeps the unchanged
        # UTF-8 rule below, and a real binary with no BOM is still refused.
        "$probe=[IO.File]::OpenRead($path)",
        "$head=New-Object byte[] 3",
        "$headRead=$probe.Read($head,0,3)",
        "$probe.Close()",
        "$bom=0",
        "if($headRead -ge 3 -and $head[0] -eq 239 -and $head[1] -eq 187 -and $head[2] -eq 191){ $bom=3 }",
        "elseif($headRead -ge 2 -and $head[0] -eq 255 -and $head[1] -eq 254){ $bom=-2 }",
        "elseif($headRead -ge 2 -and $head[0] -eq 254 -and $head[1] -eq 255){ $bom=2 }",
        # Empty files, an exhausted range, and a file containing only its BOM
        # are valid terminal ranges with no text to decode.
        "if($offset -eq $size -or ($offset -eq 0 -and $size -eq [Math]::Abs($bom))){",
        "  [ordered]@{ok=$true;unit='bytes';size_bytes=$size;offset=$offset;"
        "length_bytes=($size-$offset);next_offset=$size;eof=$true;text=''}"
        " | ConvertTo-Json -Compress -Depth 4",
        "  return",
        "}",
        "if($bom -eq -2 -or $bom -eq 2){",
        # UTF-16 is two bytes per code unit, so a range starts on an even byte,
        # ends on a code unit, and never ends between the two halves of a
        # surrogate pair. The answer is still UTF-8 text with byte offsets.
        "  if(($offset % 2) -ne 0){",
        "    '{\"ok\":false,\"error\":\"utf16_offset_unaligned\",\"message\":\"UTF-16 파일은 짝수 바이트 위치에서만 나눠 읽습니다.\"}'",
        "    return",
        "  }",
        "  $start=[int64]$offset",
        "  if($start -lt 2){ $start=2 }",
        "  $want=[int][Math]::Min($length,$size-$start)",
        "  $want=$want-($want % 2)",
        "  if($want -le 0){",
        "    '{\"ok\":false,\"error\":\"no_complete_character\",\"size_bytes\":' + $size + '}'",
        "    return",
        "  }",
        "  $ufs=[IO.File]::OpenRead($path)",
        "  $buf=New-Object byte[] $want",
        "  [void]$ufs.Seek($start,[IO.SeekOrigin]::Begin)",
        "  [void]$ufs.Read($buf,0,$want)",
        "  $ufs.Close()",
        # Check the raw code unit before the decoder can turn a split
        # surrogate into a replacement character.
        "  $bigEndian=($bom -eq 2)",
        "  $firstByte=[int]$buf[$want-2]",
        "  $secondByte=[int]$buf[$want-1]",
        "  $lastUnit=if($bigEndian){($firstByte -shl 8) -bor $secondByte}"
        "else{($secondByte -shl 8) -bor $firstByte}",
        "  if([char]::IsHighSurrogate([char]$lastUnit)){ $want=$want-2 }",
        "  if($want -eq 0){",
        "    '{\"ok\":false,\"error\":\"no_complete_character\",\"size_bytes\":' + $size + '}'",
        "    return",
        "  }",
        "  $enc=if($bigEndian){[Text.Encoding]::BigEndianUnicode}else{[Text.Encoding]::Unicode}",
        "  $enc=$enc.Clone()",
        "  $enc.DecoderFallback=[Text.DecoderFallback]::ExceptionFallback",
        "  try{ $text=$enc.GetString($buf,0,$want) }catch{",
        "    '{\"ok\":false,\"error\":\"encoding_unsupported\"}'",
        "    return",
        "  }",
        "  $next=[int64]($start+$want)",
        "  $eof=($next -ge $size)",
        "  if($text.IndexOf([char]0) -ge 0){",
        "    '{\"ok\":false,\"error\":\"binary_text_rejected\",\"size_bytes\":' + $size + '}'",
        "    return",
        "  }",
        "  [ordered]@{ok=$true;unit='bytes';"
        "encoding=$(if($bigEndian){'utf-16-be'}else{'utf-16-le'});"
        "size_bytes=$size;offset=$offset;length_bytes=$want;next_offset=$next;eof=$eof;text=$text}"
        " | ConvertTo-Json -Compress -Depth 4",
        "  return",
        "}",
        "$fs=[IO.File]::OpenRead($path)",
        "$want=[int][Math]::Min($length+3,$size-$offset)",
        "$buf=New-Object byte[] $want",
        "[void]$fs.Seek($offset,[IO.SeekOrigin]::Begin)",
        "[void]$fs.Read($buf,0,$want)",
        "$fs.Close()",
        # Align the start: a model may name any offset (a search hit), so a
        # leading continuation byte moves to the next character's first byte.
        "$start=0",
        "while($start -lt $want -and ($buf[$start] -band 0xC0) -eq 0x80 -and $start -lt 3){ $start++ }",
        "$n=$want-$start",
        "$cut=0",
        "if($n -ge 0){",
        "  $i=0",
        # The lookahead can finish a character that started inside the page.
        "  while($i -lt $n -and ($start+$i) -lt $length){",
        "    $b=$buf[$start+$i]",
        "    $need=1",
        "    if(($b -band 0xE0) -eq 0xC0){ $need=2 }",
        "    elseif(($b -band 0xF0) -eq 0xE0){ $need=3 }",
        "    elseif(($b -band 0xF8) -eq 0xF0){ $need=4 }",
        "    if($i+$need -gt $n){ break }",
        "    $i=$i+$need",
        "  }",
        "  $cut=$i",
        "}",
        "if($cut -le 0){",
        "  '{\"ok\":false,\"error\":\"no_complete_character\",\"size_bytes\":' + $size + '}'",
        "  return",
        "}",
        "$text=[Text.Encoding]::UTF8.GetString($buf,$start,$cut)",
        # The UTF-8 BOM is a signature, not the file's first character.
        "if($offset -eq 0 -and $bom -eq 3 -and $text.Length -gt 0 -and $text[0] -eq [char]0xFEFF){ $text=$text.Substring(1) }",
        "$next=$offset+$start+$cut",
        "$eof=($next -ge $size)",
        "if($text.IndexOf([char]0) -ge 0){",
        "  '{\"ok\":false,\"error\":\"binary_text_rejected\",\"size_bytes\":' + $size + '}'",
        "  return",
        "}",
        "[ordered]@{ok=$true;unit='bytes';size_bytes=$size;offset=$offset;"
        "length_bytes=($start+$cut);next_offset=$next;eof=$eof;text=$text}"
        " | ConvertTo-Json -Compress -Depth 4",
    ]


__all__ = [
    "PC_READ_CHUNK_MAX_BYTES",
    "PC_READ_LINE_MAX_BYTES",
    "PC_READ_LINE_MAX_COUNT",
    "PC_READ_OFFICE_EXTENSIONS",
    "PC_READ_OFFICE_MEDIA",
    "PC_READ_OFFSET_MAX",
    "is_office_name",
    "office_media_type",
    "pc_read_chunk_command",
    "pc_read_length",
    "pc_read_offset",
]
