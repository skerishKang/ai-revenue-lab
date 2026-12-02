"""Fixed, verified Windows PC document parser invocation.

This produces PowerShell fragments inside the existing registered-root and
ReparsePoint guards. No executable path, interpreter, module or document path
comes from the model. Raw file bytes use the PADIEM-PC-DOC/2 stdin frame.
"""
from __future__ import annotations

from padiem_ai_core.pc_tool_limits import MEMBER_LIMITS
from padiem_ai_core.powershell_literal import ps_literal, ps_utf8_literal

PARSER_MAX_REPORT_BYTES = 256 * 1024  # tier-limit-keep: 3 one received JSON frame
PARSER_MAX_HEADER_BYTES = 4096  # tier-limit-keep: 3 wire header and manifest receiver
PARSER_PARENT_TIMEOUT_MS = 130_000  # tier-limit-keep: 4 parent outlives the 120s parser supervisor

# These filenames and the ProgramData/Padiem root are the only execution paths.
_TRUST_AND_RUN = r"""
$installDir=Join-Path ([Environment]::GetFolderPath('CommonApplicationData')) 'Padiem'
$manifestPath=Join-Path $installDir 'pc-helper-manifest.json'
$statusPath=Join-Path $installDir 'helper-status.json'
$helperPath=Join-Path $installDir 'padiem-user-helper.exe'
$parserPath=Join-Path $installDir 'padiem-document-parser.exe'
$files=@($installDir,$manifestPath,$statusPath,$helperPath,$parserPath)
foreach($target in $files){
  $item=Get-Item -LiteralPath $target -Force -ErrorAction SilentlyContinue
  if($null -eq $item){
    '{"ok":false,"error":"parser_unavailable"}'
    return
  }
  if(($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0){
    '{"ok":false,"error":"parser_manifest_invalid"}'
    return
  }
}
try {
  $manifestBytes=[IO.File]::ReadAllBytes($manifestPath)
  if($manifestBytes.Length -gt __HEADER_BYTES__ -or $manifestBytes.Length -eq 0){throw 'manifest_size'}
  $manifest=ConvertFrom-Json -InputObject ([Text.Encoding]::UTF8.GetString($manifestBytes))
  $status=Get-Content -LiteralPath $statusPath -Raw -Encoding UTF8 | ConvertFrom-Json
  $items=@($manifest.artifacts)
  if($manifest.schema -ne 1 -or $items.Count -ne 2 -or
     $items[0].filename -cne 'padiem-user-helper.exe' -or
     $items[1].filename -cne 'padiem-document-parser.exe' -or
     $manifest.version -cnotmatch '^[0-9]{1,5}\.[0-9]{1,5}\.[0-9]{1,5}(?:-rc[0-9]{1,5})?$'){
    throw 'manifest_shape'
  }
  foreach($row in $items){
    if($row.sha256 -cnotmatch '^[0-9a-f]{64}$' -or
       $row.size_bytes -isnot [ValueType] -or [int64]$row.size_bytes -le 0){
      throw 'manifest_artifact'
    }
  }
  $manifestHash=(Get-FileHash -LiteralPath $manifestPath -Algorithm SHA256).Hash.ToLowerInvariant()
  if($status.release_manifest_sha256 -cne $manifestHash){
    throw 'manifest_digest'
  }
  if($status.version -cne $manifest.version -or
     $status.sha256 -cne $items[0].sha256 -or
     $status.parser_sha256 -cne $items[1].sha256){
    '{"ok":false,"error":"parser_version_mismatch"}'
    return
  }
} catch {
  '{"ok":false,"error":"parser_manifest_invalid"}'
  return
}
if((Get-Item -LiteralPath $helperPath).Length -ne [int64]$items[0].size_bytes -or
   (Get-Item -LiteralPath $parserPath).Length -ne [int64]$items[1].size_bytes){
  '{"ok":false,"error":"parser_hash_mismatch"}'
  return
}
if((Get-FileHash -LiteralPath $helperPath -Algorithm SHA256).Hash.ToLowerInvariant() -cne $items[0].sha256 -or
   (Get-FileHash -LiteralPath $parserPath -Algorithm SHA256).Hash.ToLowerInvariant() -cne $items[1].sha256){
  '{"ok":false,"error":"parser_hash_mismatch"}'
  return
}
$version=@(& $parserPath --version 2>$null)
if($LASTEXITCODE -ne 0 -or $version.Count -ne 1 -or $version[0] -cne $manifest.version){
  '{"ok":false,"error":"parser_version_mismatch"}'
  return
}
try {
  $headerBytes=[Text.Encoding]::UTF8.GetBytes($docHeader)
  if($headerBytes.Length -le 0 -or $headerBytes.Length -gt __HEADER_BYTES__){throw 'header'}
  $metaLength=[BitConverter]::GetBytes([uint32]$headerBytes.Length)
  [Array]::Reverse($metaLength)
  $psi=New-Object Diagnostics.ProcessStartInfo
  $psi.FileName=$parserPath
  $psi.UseShellExecute=$false
  $psi.RedirectStandardInput=$true
  $psi.RedirectStandardOutput=$true
  $psi.RedirectStandardError=$true
  $psi.CreateNoWindow=$true
  $proc=[Diagnostics.Process]::new()
  $proc.StartInfo=$psi
  if(-not $proc.Start()){throw 'start'}
  try {
    $stream=$proc.StandardInput.BaseStream
    $magic=[Text.Encoding]::ASCII.GetBytes("PADIEM-PC-DOC/2`n")
    $output=$proc.StandardOutput.ReadToEndAsync()
    $diagnostics=$proc.StandardError.BaseStream.CopyToAsync([IO.Stream]::Null)
    $stream.Write($magic,0,$magic.Length)
    $stream.Write($metaLength,0,4)
    $stream.Write($headerBytes,0,$headerBytes.Length)
    $inputFile=[IO.File]::OpenRead($path)
    try {
      if($inputFile.Length -ne $size){throw 'source_changed'}
      __SOURCE_GUARD__
      $inputFile.CopyTo($stream,65536)
    } finally { $inputFile.Dispose() }
    $stream.Close()
    if(-not $proc.WaitForExit(__PARENT_TIMEOUT_MS__)){throw 'parser_timeout'}
    [void]$diagnostics.GetAwaiter().GetResult()
    $raw=$output.GetAwaiter().GetResult()
    if($raw.Length -gt __REPORT_BYTES__ -or [Text.Encoding]::UTF8.GetByteCount($raw) -gt __REPORT_BYTES__){
      throw 'response_bytes_limit'
    }
    $report=ConvertFrom-Json -InputObject $raw
    if($null -eq $report -or $report.ok -isnot [bool]){throw 'report_shape'}
    $raw.TrimEnd([char]13,[char]10)
  } finally {
    if(-not $proc.HasExited){ $proc.Kill() }
    $proc.Dispose()
  }
} catch {
  $code=$_.Exception.Message
  if($code -cnotmatch '^(parser_timeout|response_bytes_limit|source_limit_exceeded|source_changed)$'){
    $code='parser_execution_failed'
  }
  [ordered]@{ok=$false;error=$code}|ConvertTo-Json -Compress
}
"""


def _validated_source_limit(source_max_bytes: int | None) -> int | None:
    if source_max_bytes is not None and (
            type(source_max_bytes) is not int or source_max_bytes < 1):
        raise ValueError("invalid document source limit")
    return source_max_bytes


def _trust_and_run(source_max_bytes: int | None) -> str:
    source_guard = "" if source_max_bytes is None else (
        "if($inputFile.Length -gt [int64]" + str(source_max_bytes)
        + "){throw 'source_limit_exceeded'}"
    )
    return (_TRUST_AND_RUN
            .replace("__HEADER_BYTES__", str(PARSER_MAX_HEADER_BYTES))
            .replace("__REPORT_BYTES__", str(PARSER_MAX_REPORT_BYTES))
            .replace("__PARENT_TIMEOUT_MS__", str(PARSER_PARENT_TIMEOUT_MS))
            .replace("__SOURCE_GUARD__", source_guard))


def pc_parser_function_lines(
        *, source_max_bytes: int | None = MEMBER_LIMITS.search_max_content_file_bytes,
) -> list[str]:
    """Declare the fixed executable gate once in a PC PowerShell command."""
    source_max_bytes = _validated_source_limit(source_max_bytes)
    lines = [
        "function Invoke-PadiemDocumentParser {",
        "param([string]$docHeader,[string]$path,[int64]$size)",
    ]
    if source_max_bytes is not None:
        lines.extend([
            "if($size -gt [int64]" + str(source_max_bytes) + "){",
            '  \'{"ok":false,"error":"source_limit_exceeded"}\'',
            "  return",
            "}",
        ])
    lines.extend([_trust_and_run(source_max_bytes), "}"])
    return lines


def pc_text_literal(value: str) -> str:
    """A PowerShell value for server text: the quoted literal, or UTF-8 Base64 past ASCII.

    The PC's agent hands the command to Windows PowerShell on standard input, which
    decodes it with the machine's legacy code page (cp949 on a Korean installation).
    A Korean file or sheet name written as characters arrived as other characters,
    and one of them could swallow the closing quote so the whole command stopped
    parsing. Past ASCII the value is rebuilt on the PC from its UTF-8 bytes. The
    result is an expression: it stands wherever a value does (an assignment, a
    hashtable entry), never as a bare command argument.
    """
    return ps_literal(value) if value.isascii() else ps_utf8_literal(value)


def _ps_value(value: object) -> str:
    if type(value) is int:
        return str(value)
    if isinstance(value, str):
        return pc_text_literal(value)
    raise ValueError("invalid fixed PC parser value")


def pc_parser_lines(header: dict, *, source_max_bytes: int | None) -> list[str]:
    """Invoke the fixed V2 parser with server metadata and raw source bytes."""
    if not isinstance(header, dict) or not set(header) <= {
        "mode", "name", "media_type", "page", "page_count", "sheet", "range",
        "unbounded",
    } or header.get("mode") not in ("select", "extract"):
        raise ValueError("invalid fixed PC parser metadata")
    if "unbounded" in header and (header["mode"] != "select"
                                  or header["unbounded"] is not True):
        raise ValueError("invalid fixed PC parser unbounded marker")
    fields = []
    for key, value in header.items():
        if key == "unbounded":
            continue
        fields.append(key + "=" + _ps_value(value))
        if key == "mode":
            fields.append("size_bytes=$size")
    if header["mode"] == "extract":
        fields.extend(["offset=$offset", "length=$length"])
    if header.get("unbounded") is True:
        # Server-owned admin marker; the parser refuses it unless it is exactly true.
        fields.append("unbounded=$true")
    frame = "$docHeader=[ordered]@{" + ";".join(fields) + "}|ConvertTo-Json -Compress -Depth 4"
    return [
        *pc_parser_function_lines(source_max_bytes=source_max_bytes),
        frame,
        "$parserReply=@(Invoke-PadiemDocumentParser -docHeader $docHeader -path $path -size $size)",
        "if($parserReply.Count -ne 1){",
        '  \'{"ok":false,"error":"parser_execution_failed"}\'',
        "  return",
        "}",
    ]


def pc_parser_search_lines() -> list[str]:
    """Search one document inside the fixed EXE; no host Python or text reply."""
    return [r"""
function Invoke-PadiemDocumentSearch {
  param([string]$path,[string]$name,[string]$mediaType,[string]$query,[int64]$size)
  $docHeader=[ordered]@{mode='search';size_bytes=$size;name=$name;media_type=$mediaType;query=$query}|ConvertTo-Json -Compress -Depth 4
  $reply=@(Invoke-PadiemDocumentParser -docHeader $docHeader -path $path -size $size)
  if($reply.Count -ne 1){throw 'parser_execution_failed'}
  try{$parsed=([string]$reply[0]|ConvertFrom-Json -ErrorAction Stop)}catch{throw 'parser_execution_failed'}
  if($null -eq $parsed -or $parsed.ok -isnot [bool]){throw 'parser_execution_failed'}
  if($parsed.ok -eq $true){return $parsed}
  $code=([string]$parsed.error -replace '[^a-z0-9_]','')
  if($code.Length -gt 40){$code='parse_failed'}
  if($code -in @('parser_unavailable','parser_manifest_invalid','parser_hash_mismatch',
      'parser_version_mismatch','parser_execution_failed','parser_timeout',
      'extractor_unavailable','response_bytes_limit')){throw $code}
  return @{ok=$false;reason=$code}
}
"""]
