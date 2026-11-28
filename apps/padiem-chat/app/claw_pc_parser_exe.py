"""#8953 3c PR2: fixed, verified Windows PC document parser invocation.

This produces one PowerShell command fragment inside the existing registered
root and ReparsePoint read guard. It never accepts an executable path from the
model or file content. Only the privileged bundled helper release can authorize
the parser. Raw file bytes are streamed to stdin without Base64 duplication.
"""
from __future__ import annotations

import json

from padiem_ai_core.powershell_literal import ps_literal

PARSER_MAX_SOURCE_BYTES = 64 * 1024 * 1024
PARSER_MAX_REPORT_BYTES = 256 * 1024
PARSER_MAX_HEADER_BYTES = 4096

# These filenames and the ProgramData/Padiem root are the only execution paths.
# No PYTHONPATH, python.exe, module name or executable from an input is admitted.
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
  if($manifestBytes.Length -gt 4096 -or $manifestBytes.Length -eq 0){throw 'manifest_size'}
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
  if($headerBytes.Length -le 0 -or $headerBytes.Length -gt 4096){throw 'header'}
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
    $magic=[Text.Encoding]::ASCII.GetBytes("PADIEM-PC-DOC/1`n")
    $stream.Write($magic,0,$magic.Length)
    $stream.Write($metaLength,0,4)
    $stream.Write($headerBytes,0,$headerBytes.Length)
    $inputFile=[IO.File]::OpenRead($path)
    try {
      if($inputFile.Length -gt 67108864){throw 'source_limit'}
      $inputFile.CopyTo($stream,65536)
    } finally { $inputFile.Dispose() }
    $stream.Close()
    # The signed, hash-verified console parent supervises its child with a
    # bounded 120s deadline and emits at most one 256KiB JSON line.
    $output=$proc.StandardOutput.ReadToEnd()
    if(-not $proc.WaitForExit(130000)){throw 'parser_deadline'}
    if($output.Length -gt 262144 -or [Text.Encoding]::UTF8.GetByteCount($output) -gt 262144){
      throw 'report_size'
    }
    $report=ConvertFrom-Json -InputObject $output
    if($null -eq $report -or $report.ok -isnot [bool]){throw 'report_shape'}
    $output.TrimEnd([char]13,[char]10)
  } finally {
    if(-not $proc.HasExited){ $proc.Kill() }
    $proc.Dispose()
  }
} catch {
  '{"ok":false,"error":"parser_execution_failed"}'
}
"""


def pc_parser_function_lines() -> list[str]:
    """Declare the fixed executable gate once in a PC PowerShell command."""
    return [
        "function Invoke-PadiemDocumentParser {",
        "param([string]$docHeader,[string]$path,[int64]$size)",
        "if($size -gt 67108864){",
        '  \'{"ok":false,"error":"source_limit_exceeded"}\'',
        "  return",
        "}",
        _TRUST_AND_RUN,
        "}",
    ]


def pc_parser_lines(header: dict) -> list[str]:
    """Invoke a fixed parser with server-validated metadata, not a caller path."""
    if not isinstance(header, dict) or not set(header) <= {
        "mode", "name", "media_type", "page", "page_count", "sheet", "range"
    } or header.get("mode") not in ("select", "extract"):
        raise ValueError("invalid fixed PC parser metadata")
    literal = ps_literal(json.dumps(header, ensure_ascii=False, separators=(",", ":")))
    return [*pc_parser_function_lines(),
            "$parserReply=@(Invoke-PadiemDocumentParser -docHeader " + literal
            + " -path $path -size $size)",
            "if($parserReply.Count -ne 1){",
            '  \'{"ok":false,"error":"parser_execution_failed"}\'',
            "  return",
            "}"]
