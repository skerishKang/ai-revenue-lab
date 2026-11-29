"""#6460 PC large-file reads: one bounded range of one approved file.

A file is never sent whole. The model asks for a byte range of a text file or a
character range of an already-extracted document, and this module builds the
one PowerShell script that answers it:

* text files are read as UTF-8 and cut on a character boundary, so the answer
  never ends inside a multi-byte Korean character; ``next_offset`` is the
  first byte of the next chunk, and repeating the same request after an
  interruption returns exactly the same range;
* office/PDF/HWPX files are parsed by the existing reviewed parser child
  (``kagent.document_parser_child`` -> Core ``document_normalization``), never
  by a new parser, and the extracted text is sliced by characters. A document
  larger than the prefix bound is parsed from its leading bytes and says so.

Offsets are always server-declared: the caller may name a range, the PC never
expands it.
"""

from __future__ import annotations

from typing import Any
from padiem_ai_core.powershell_literal import ps_literal

#: One answer carries at most this many bytes/characters. The Engine sends an
#: explicit length from its own setting; this is the transport ceiling.
PC_READ_CHUNK_MAX_BYTES = 1_000_000
PC_READ_OFFSET_MAX = 1 << 40
from .claw_pc_line_read import (
    PC_READ_LINE_MAX_COUNT, PC_READ_LINE_MAX_BYTES, pc_read_line_lines,
)
from .claw_pc_document_read import pc_document_lines
PC_READ_OFFICE_EXTENSIONS = (".docx", ".xlsx", ".pdf", ".hwpx")
PC_READ_OFFICE_MEDIA = {
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".pdf": "application/pdf",
    ".hwpx": "application/hwp+zip",
}
PC_READ_OFFICE_PREFIX_BYTES = 16 * 1024 * 1024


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
    if document_mode:
        if line_mode or offset is not None or length is not None:
            raise ValueError("PDF/XLSX selectors cannot be mixed with other ranges")
    elif line_mode:
        if (offset is not None or length is not None
                or type(start_line) is not int or not 1 <= start_line <= PC_READ_OFFSET_MAX
                or type(line_count) is not int or not 1 <= line_count <= PC_READ_LINE_MAX_COUNT):
            raise ValueError("start_line and line_count require a bounded pair without bytes")
    elif pc_read_offset(offset) is None or pc_read_length(length) is None:
        raise ValueError("offset and length require a bounded pair")
    file_name = relative.replace("\\", "/").rsplit("/", 1)[-1]
    office = is_office_name(file_name)
    if line_mode and office:
        raise ValueError("line ranges require UTF-8 text; PDF/XLSX selection belongs to 3b")
    # Fail before building any PC command when an input selector is malformed.
    selector_lines = (pc_document_lines(
        name=file_name, page=page, page_count=page_count,
        sheet=sheet, cell_range=cell_range,
    ) if document_mode else None)
    lines = [
        "$ErrorActionPreference='SilentlyContinue'",
        "[Console]::OutputEncoding=New-Object Text.UTF8Encoding $false",
        "$OutputEncoding=New-Object Text.UTF8Encoding $false",
        "$path=" + _ps_literal(root.rstrip("/") + "/" + relative.replace("\\", "/")),
        *([] if document_mode else [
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
        "$guardRoot=" + _ps_literal(_windows_root(root)),
        "$guardHit=$null",
        "try{",
        "  $walk=$guardRoot",
        "  foreach($seg in (" + _ps_literal(relative.replace("\\", "/")) + ".Replace('\\','/') -split '/')){",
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
    if document_mode:
        lines.extend(selector_lines)
    elif line_mode:
        lines.extend(pc_read_line_lines())
    elif office:
        lines.extend(_office_lines(file_name))
    else:
        lines.extend(_text_lines())
    return "\n".join(lines)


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
        "  $enc=if($bom -eq -2){[Text.Encoding]::Unicode}else{[Text.Encoding]::BigEndianUnicode}",
        "  $text=$enc.GetString($buf,0,$want)",
        "  if($text.Length -gt 0 -and [char]::IsHighSurrogate($text[$text.Length-1])){",
        "    $text=$text.Substring(0,$text.Length-1); $want=$want-2",
        "  }",
        "  $next=[int64]($start+$want)",
        "  $eof=($next -ge $size)",
        "  if($text.IndexOf([char]0) -ge 0){",
        "    '{\"ok\":false,\"error\":\"binary_text_rejected\",\"size_bytes\":' + $size + '}'",
        "    return",
        "  }",
        "  [ordered]@{ok=$true;unit='bytes';"
        "encoding=$(if($bom -eq -2){'utf-16-le'}else{'utf-16-be'});"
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

def _office_lines(file_name: str) -> list[str]:
    media = office_media_type(file_name) or ""
    return [
        "$py=Get-Command python -ErrorAction SilentlyContinue | Select-Object -First 1",
        "if($py -eq $null){",
        '  \'{"ok":false,"error":"extractor_unavailable","size_bytes":\' + $size + \'}\'',
        "  return",
        "}",
        "$prefix=[int64]" + str(PC_READ_OFFICE_PREFIX_BYTES),
        "$len=[int][Math]::Min($size,$prefix)",
        "$fs=[IO.File]::OpenRead($path)",
        "$buf=New-Object byte[] $len",
        "[void]$fs.Read($buf,0,$len)",
        "$fs.Close()",
        "$partial=($size -gt $len)",
        "$envelope=@{name=" + _ps_literal(file_name) + ";media_type="
        + _ps_literal(media) + ";base64=[Convert]::ToBase64String($buf)}"
        " | ConvertTo-Json -Compress",
        "$report=@($envelope | & $py.Source -P -m kagent.document_parser_child 2>$null)",
        "$parsed=$null",
        "try { $parsed=(($report -join '') | ConvertFrom-Json) } catch { $parsed=$null }",
        "if($parsed -eq $null -or $parsed.ok -ne $true -or $parsed.text -isnot [string]){",
        "  $code=if($parsed -ne $null -and $parsed.code){ ([string]$parsed.code"
        " -replace '[^a-z0-9_]','') } else { 'read_failed' }",
        "  if($code.Length -gt 40){ $code=$code.Substring(0,40) }",
        '  \'{"ok":false,"error":"\' + $code + \'","size_bytes":\' + $size + \'}\'',
        "  return",
        "}",
        "$text=$parsed.text",
        "$chars=[int64]$text.Length",
        "if($offset -gt $chars){",
        '  \'{"ok":false,"error":"offset_out_of_range","size_bytes":\' + $size'
        ' + \',"text_chars":\' + $chars + \'}\'',
        "  return",
        "}",
        "$take=[int][Math]::Min($length,$chars-$offset)",
        "$slice=if($take -gt 0){ $text.Substring([int]$offset,$take) } else { '' }",
        "$next=$offset+$take",
        "$eof=($next -ge $chars) -and (-not $partial)",
        "[ordered]@{ok=$true;unit='chars';size_bytes=$size;text_chars=$chars;"
        "offset=$offset;length_chars=$take;next_offset=$next;eof=$eof;"
        "partial=$partial;text=$slice} | ConvertTo-Json -Compress -Depth 4",
    ]


__all__ = [
    "PC_READ_CHUNK_MAX_BYTES",
    "PC_READ_LINE_MAX_BYTES",
    "PC_READ_LINE_MAX_COUNT",
    "PC_READ_OFFICE_EXTENSIONS",
    "PC_READ_OFFICE_MEDIA",
    "PC_READ_OFFICE_PREFIX_BYTES",
    "PC_READ_OFFSET_MAX",
    "is_office_name",
    "office_media_type",
    "pc_read_chunk_command",
    "pc_read_length",
    "pc_read_offset",
]
