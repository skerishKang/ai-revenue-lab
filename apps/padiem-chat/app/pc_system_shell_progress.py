"""Write the byte-stable stdout prefix of a running SYSTEM shell."""

from padiem_ai_core.output_store import PC_OUTPUT_PART_BYTES
from padiem_ai_core.pc_shell_selection import SYSTEM_SHELL_PROGRESS_ENV

# Running pages reuse running.bin. The result still carries the original two
# streams for mixed encoding and CLIXML projection in the executor. Publish
# complete, unambiguous UTF-8 lines so a running page is always a prefix of
# that result. Other encodings and an incomplete line are read at completion.
_OPEN_PROGRESS = r"""
  $path=$env:@@PROGRESS@@
  [void]$start.EnvironmentVariables.Remove('@@PROGRESS@@')
  $live=$null
  if($path){
    try { $live=[IO.File]::Open($path,'Open','Write','ReadWrite') } catch {}
  }
""".replace("@@PROGRESS@@", SYSTEM_SHELL_PROGRESS_ENV)

_COPY_WITH_PROGRESS = r"""
    if($live){
      $reader=$process.StandardOutput.BaseStream
      $utf8=[Text.UTF8Encoding]::new($false,$true)
      $chunk=[byte[]]::new(@@BLOCK@@)
      $sent=0; $following=0; $publish=$true
      while(($read=$reader.Read($chunk,0,$chunk.Length)) -gt 0){
        $startOfChunk=[int]$out.Length
        $out.Write($chunk,0,$read)
        if(-not $publish){ continue }
        $lf=[Array]::LastIndexOf($chunk,[byte]10,$read-1,$read)
        if($lf -ge 0){ $following=$startOfChunk+$lf+1 }
        if($following -le $sent){ continue }
        try {
          $bytes=$out.GetBuffer()
          $line=$utf8.GetString($bytes,$sent,$following-$sent)
          if($line -match '[\x00-\x08\x0b\x0c\x0e-\x1f\uFEFF]'){ $publish=$false; continue }
          # A non-ASCII line with a bare LF needs lookahead: a following NUL
          # can make this a UTF-16 line in the final mixed-encoding decoder.
          if(($following -eq $out.Length -or $bytes[$following] -eq 0) -and
              $line -cmatch '[^\x00-\x7f][^\n]*(?<!\r)\n\z'){ continue }
          $live.Write($bytes,$sent,$following-$sent)
          $live.Flush()
          $sent=$following
        } catch { $publish=$false }
      }
    } else {
      $process.StandardOutput.BaseStream.CopyTo($out)
    }
""".replace("@@BLOCK@@", str(PC_OUTPUT_PART_BYTES))


def with_stdout_progress(script: str) -> str:
    return script.replace(
        "  $process=[Diagnostics.Process]::Start($start)\n  try {",
        _OPEN_PROGRESS + "  $process=$null\n  try {\n    $process=[Diagnostics.Process]::Start($start)",
    ).replace(
        "    $copyOut=$process.StandardOutput.BaseStream.CopyToAsync($out)\n", "",
    ).replace(
        "    $process.WaitForExit()\n    [void]$copyOut.GetAwaiter().GetResult()",
        _COPY_WITH_PROGRESS + "    $process.WaitForExit()",
    ).replace(
        "    $process.Dispose()", "    if($process){ $process.Dispose() }\n    if($live){ $live.Dispose() }",
    )
