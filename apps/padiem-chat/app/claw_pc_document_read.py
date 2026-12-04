"""Stream an approved document to the fixed, verified PC parser EXE.

The caller already checked the owner-approved root and every ReparsePoint. A
fresh exact paired-release report selects the fixed SYSTEM-installed parser;
an unpaired PC keeps the existing isolated Python child. The PADIEM-PC-DOC/2
frame carries raw source bytes on stdin and keeps the existing PDF/XLSX
selectors and DOCX/HWPX UTF-16 cursor contract.
"""
from __future__ import annotations

import re

from .claw_pc_parser_exe import pc_parser_lines, pc_text_literal

PC_DOCUMENT_RESPONSE_MAX_BYTES = 256 * 1024  # tier-limit-keep: 3 one physical JSON response envelope
PC_PDF_MAX_PAGES = 10  # tier-limit-keep: 4 pages per response; next_cursor resumes the original selection
PC_XLSX_MAX_CELLS = 2000  # tier-limit-keep: 4 cells per response; next_cursor resumes the original rectangle
_RANGE = re.compile(r"([A-Z]{1,3})([1-9][0-9]{0,6}):([A-Z]{1,3})([1-9][0-9]{0,6})\Z")


def valid_xlsx_range(
    cell_range: str, *, max_cells: int | None = PC_XLSX_MAX_CELLS,
) -> bool:
    if not isinstance(cell_range, str):
        return False
    match = _RANGE.fullmatch(cell_range)
    if match is None:
        return False
    a, first, b, last = match.groups()

    def col_index(value: str) -> int:
        index = 0
        for char in value:
            index = index * 26 + ord(char) - 64
        return index

    x, y = col_index(a), col_index(b)
    r, s = int(first), int(last)
    return (1 <= x <= y <= 16384 and 1 <= r <= s <= 1048576
            and (max_cells is None or (y - x + 1) * (s - r + 1) <= max_cells))


def pc_document_lines(*, name: str, page: int | None = None,
                      page_count: int | None = None,
                      sheet: str | None = None, cell_range: str | None = None,
                      source_max_bytes: int | None,
                      parser_ready: bool = False,
                      selection_unbounded: bool = False) -> list[str]:
    pdf = page is not None or page_count is not None
    xlsx = sheet is not None or cell_range is not None
    if pdf == xlsx:
        raise ValueError("select one exact PDF or XLSX range")
    if type(selection_unbounded) is not bool:
        raise ValueError("document selection grade must be server-owned")
    if pdf:
        if (not name.lower().endswith(".pdf") or type(page) is not int
                or not 1 <= page <= (1 << 40) or type(page_count) is not int
                or page_count < 1
                or (not selection_unbounded and page_count > PC_PDF_MAX_PAGES)):
            raise ValueError("invalid PDF page range")
        selector = "$frame=[ordered]@{mode='select';size_bytes=$size;name=" + pc_text_literal(name)
        selector += ";media_type='application/pdf';page=" + str(page)
        selector += ";page_count=" + str(page_count)
        header = {"mode": "select", "name": name, "media_type": "application/pdf",
                  "page": page, "page_count": page_count}
    else:
        if (not name.lower().endswith(".xlsx") or not isinstance(sheet, str)
                or not 0 < len(sheet) <= 128
                or any(ord(c) < 32 for c in sheet)
                or not valid_xlsx_range(
                    cell_range, max_cells=None if selection_unbounded else PC_XLSX_MAX_CELLS)):
            raise ValueError("invalid XLSX sheet or rectangle")
        selector = "$frame=[ordered]@{mode='select';size_bytes=$size;name=" + pc_text_literal(name)
        selector += ";media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'"
        selector += ";sheet=" + pc_text_literal(sheet)
        selector += ";range=" + pc_text_literal(cell_range)
        header = {
            "mode": "select", "name": name,
            "media_type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "sheet": sheet, "range": cell_range,
        }
    if selection_unbounded:
        # This marker is generated only from a server-verified admin grade.
        selector += ";unbounded=$true"
        header["unbounded"] = True
    selector += "}"
    if not parser_ready:
        return _legacy_document_stream_lines(selector, source_max_bytes=source_max_bytes)
    return [
        *pc_parser_lines(header, source_max_bytes=source_max_bytes),
        "$parserReply[0]",
    ]


def pc_office_text_lines(*, name: str, media_type: str,
                         source_max_bytes: int | None,
                         parser_ready: bool = False) -> list[str]:
    if not parser_ready:
        frame = (
            "$frame=[ordered]@{mode='extract';size_bytes=$size;name="
            + pc_text_literal(name) + ";media_type=" + pc_text_literal(media_type)
            + ";offset=$offset;length=$length}"
        )
        return _legacy_document_stream_lines(frame, source_max_bytes=source_max_bytes)
    header = {"mode": "extract", "name": name, "media_type": media_type}
    return [
        *pc_parser_lines(header, source_max_bytes=source_max_bytes),
        "$parserReply[0]",
    ]


_LEGACY_PROBE = """import importlib.util
import sys

modules = [
    ('kagent', 'legacy_kagent_missing'),
    ('padiem_ai_core', 'legacy_core_missing'),
    ('kagent.pc_document_binary_wire', 'legacy_parser_module_missing'),
]
if sys.argv[1] == 'application/pdf':
    modules.append(('pypdf', 'legacy_pdf_dependency_missing'))
elif sys.argv[1] == 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet':
    modules.append(('openpyxl', 'legacy_xlsx_dependency_missing'))
for name, code in modules:
    if importlib.util.find_spec(name) is None:
        print(code)
        break
else:
    print('ready')
"""


def _legacy_python_probe_lines() -> list[str]:
    """Check the exact selected interpreter before streaming any source bytes."""
    return [
        "$probeCode=" + pc_text_literal(_LEGACY_PROBE),
        "$probe=@(& $py.Source -P -c $probeCode ([string]$frame.media_type) 2>$null)",
        "if($LASTEXITCODE -ne 0 -or $probe.Count -ne 1){",
        '  \'{"ok":false,"error":"legacy_python_probe_failed"}\'',
        "  return",
        "}",
        "if($probe[0] -cne 'ready'){",
        "  $probeError=[string]$probe[0]",
        "  if($probeError -cnotin @('legacy_kagent_missing','legacy_core_missing',",
        "      'legacy_parser_module_missing','legacy_pdf_dependency_missing','legacy_xlsx_dependency_missing')){",
        "    $probeError='legacy_python_probe_failed'",
        "  }",
        "  [ordered]@{ok=$false;error=$probeError}|ConvertTo-Json -Compress",
        "  return",
        "}",
    ]


def _legacy_document_stream_lines(frame: str, *, source_max_bytes: int | None) -> list[str]:
    source_guard = []
    if source_max_bytes is not None:
        if type(source_max_bytes) is not int or source_max_bytes < 1:
            raise ValueError("invalid document source limit")
        source_guard = [
            f"if($size -gt [int64]{source_max_bytes}){{",
            '  \'{"ok":false,"error":"source_limit_exceeded"}\'',
            "  return",
            "}",
        ]
    return [
        *source_guard,
        "$py=Get-Command python -ErrorAction SilentlyContinue | Select-Object -First 1",
        "if($null -eq $py){",
        '  \'{"ok":false,"error":"legacy_python_missing"}\'',
        "  return",
        "}",
        frame,
        *_legacy_python_probe_lines(),
        "$utf8=New-Object Text.UTF8Encoding $false",
        "$header=$utf8.GetBytes((ConvertTo-Json -InputObject $frame -Compress -Depth 4))",
        "$headerSize=[BitConverter]::GetBytes([Net.IPAddress]::HostToNetworkOrder([int]$header.Length))",
        "$magic=$utf8.GetBytes(\"PADIEM-PC-DOC/2`n\")",
        "$source=$null; $child=$null; $started=$false",
        "try{",
        "  $source=[IO.File]::OpenRead($path)",
        "  if($source.Length -ne $size){",
        '    \'{"ok":false,"error":"source_changed"}\'',
        "    return",
        "  }",
        "  $info=New-Object Diagnostics.ProcessStartInfo",
        "  $info.FileName=$py.Source",
        "  $info.Arguments='-P -m kagent.pc_document_binary_wire'",
        "  $info.UseShellExecute=$false",
        "  $info.CreateNoWindow=$true",
        "  $info.RedirectStandardInput=$true",
        "  $info.RedirectStandardOutput=$true",
        "  $info.RedirectStandardError=$true",
        "  $info.StandardOutputEncoding=$utf8",
        "  $child=New-Object Diagnostics.Process",
        "  $child.StartInfo=$info",
        "  $started=$child.Start()",
        "  if(-not $started){throw 'legacy_parser_execution_failed'}",
        "  $response=$child.StandardOutput.ReadToEndAsync()",
        "  $diagnostics=$child.StandardError.BaseStream.CopyToAsync([IO.Stream]::Null)",
        "  $pipe=$child.StandardInput.BaseStream",
        "  try{",
        "    $pipe.Write($magic,0,$magic.Length)",
        "    $pipe.Write($headerSize,0,$headerSize.Length)",
        "    $pipe.Write($header,0,$header.Length)",
        # tier-limit-keep: 4 one bounded pipe CopyTo buffer; all declared source bytes reach the v2 spooled receiver.
        "    $source.CopyTo($pipe,65536)",
        "  }finally{$pipe.Dispose()}",
        "  $child.WaitForExit()",
        "  [void]$diagnostics.GetAwaiter().GetResult()",
        "  if($child.ExitCode -ne 0){throw 'legacy_parser_execution_failed'}",
        "  $raw=$response.GetAwaiter().GetResult().Trim()",
        "  try{$report=ConvertFrom-Json -InputObject $raw -ErrorAction Stop}",
        "  catch{throw 'legacy_parser_response_invalid'}",
        "  if($report.ok -isnot [bool]){throw 'legacy_parser_response_invalid'}",
        "  $raw",
        "}catch{",
        "  if($source -eq $null){",
        '    \'{"ok":false,"error":"read_failed"}\'',
        "  }else{",
        "    $errorCode=$_.Exception.Message",
        "    if($errorCode -cne 'legacy_parser_response_invalid'){$errorCode='legacy_parser_execution_failed'}",
        "    [ordered]@{ok=$false;error=$errorCode}|ConvertTo-Json -Compress",
        "  }",
        "}finally{",
        "  if($source){$source.Dispose()}",
        "  if($child){",
        "    if($started -and -not $child.HasExited){try{$child.Kill()}catch{}}",
        "    $child.Dispose()",
        "  }",
        "}",
    ]
