"""#6460 PC file search: the one PowerShell script the server will run.

The approved roots, the query and the mode are server-owned values; the model
contributes only the query text, optionally one folder to search, and whether
it means a file name or file contents. Everything (``es.exe``) is used for name
search when it is installed, ripgrep for text/code content, and plain cmdlets
are the fallback for both, so the tool works on a PC that has neither program.

Office, PDF and HWPX documents use the hash-verified companion parser EXE
only when the server has a fresh exact paired-release report from this PC.
Unpaired PCs keep the existing Python parser path. Only matching snippets reach
the model. Two file classes are never opened:

* A cloud placeholder (OneDrive and similar) carries the Offline or
  RecallOnDataAccess attribute. It is reported as ``not_downloaded`` and its
  bytes are never read, so a search never pulls a file down.
* A document over 64 MiB refuses with ``source_limit_exceeded``. It is never
  silently parsed from only its leading bytes.
"""

from __future__ import annotations

import unicodedata
from typing import Any, Iterable, Mapping
from padiem_ai_core.pc_tool_limits import MEMBER_LIMITS
from padiem_ai_core.powershell_literal import ps_literal, ps_utf8_literal
from .claw_pc_parser_exe import pc_parser_function_lines
from .claw_pc_search_legacy import legacy_office_search_lines
from .claw_pc_search_safety import safe_search_gate_lines
from .pc_share_timeout import registered_share_search_path

PC_SEARCH_MAX_LIMIT = MEMBER_LIMITS.legacy_search_max_results
PC_SEARCH_MAX_QUERY_CHARS = 200
PC_SEARCH_MODES = ("name", "content")
#: The most candidates one content search will look at across every root.
PC_SEARCH_SCAN_MAX_FILES = MEMBER_LIMITS.legacy_search_scan_cap
#: The most documents one content search opens with the parser child. Each one
#: is a separate process, so this bounds both the answer and its latency.
PC_SEARCH_MAX_OFFICE_FILES = MEMBER_LIMITS.legacy_search_max_office_files
#: Wire compatibility only; the fixed EXE reads the complete grade-bounded source.
PC_SEARCH_OFFICE_PREFIX_BYTES = MEMBER_LIMITS.legacy_search_office_prefix_bytes
PC_SEARCH_OFFICE_EXTENSIONS = (".docx", ".xlsx", ".pdf", ".hwpx")
PC_SEARCH_OFFICE_MEDIA = {
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".pdf": "application/pdf",
    ".hwpx": "application/hwp+zip",
}
PC_SEARCH_TEXT_EXTENSIONS = (
    ".txt", ".md", ".csv", ".log", ".json", ".xml", ".yml", ".yaml",
    ".html", ".css", ".js", ".ts", ".py", ".ps1", ".sql", ".ini", ".cfg",
    ".bat", ".sh",
)
PC_SEARCH_ENGINES = frozenset({"everything", "ripgrep", "select-string", "list"})
PC_SEARCH_OFFICE_READERS = frozenset({"none", "parser", "unavailable"})
PC_SEARCH_CONTENT_STATES = frozenset(
    {"matched", "name_only", "deferred", "not_downloaded", "partial"}
)
#: #8048: a recursive walk is bounded by wall-clock, not only by row count. A
#: large folder that would run past this returns the rows found so far with
#: ``truncated=$true`` instead of holding the executor's worker until the
#: silence bound cuts it. The bound is a ceiling on one search, never a claim
#: that the folder was fully walked.
PC_SEARCH_TIME_LIMIT_SECONDS = MEMBER_LIMITS.legacy_search_seconds
#: #8048: how often the walk writes a progress line to its side file. The
#: executor's silence clock reads this file's mtime; a live search keeps it
#: fresh, so a talking search is never mistaken for a dead PC.
PC_SEARCH_PROGRESS_INTERVAL_SECONDS = 15


def pc_search_query(value: Any) -> str | None:
    """The one caller-supplied search text, or None when it is not usable."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not 0 < len(text) <= PC_SEARCH_MAX_QUERY_CHARS:
        return None
    if any(ord(ch) < 32 for ch in text):
        return None
    try:
        # #7974: a decomposed (NFD) Korean query is the same search text as its
        # precomposed (NFC) form. Normalize once here so both spellings match the
        # names the PC answers with, and refuse text that cannot be encoded.
        return unicodedata.normalize("NFC", text)
    except (TypeError, ValueError):
        return None


def pc_search_mode(value: Any) -> str | None:
    return value if isinstance(value, str) and value in PC_SEARCH_MODES else None


def pc_search_path(value: Any) -> str | None:
    """The optional folder the owner named: "" for all approved roots.

    A folder is a label the owner sees, optionally followed by a relative
    folder ("문서/2026"). Absolute paths and drive prefixes are refused here the
    same way the file tools refuse them; the server picks the real root.
    """
    if value is None:
        return ""
    if not isinstance(value, str) or len(value) > 2048:
        return None
    text = value.strip()
    if not text or text == ".":
        return ""
    if any(ord(ch) < 32 for ch in text):
        return None
    text = text.replace("\\", "/").rstrip("/")
    if text.startswith("/") or (len(text) >= 2 and text[1] == ":"):
        return None
    parts = text.split("/")
    if any(part in ("", ".", "..") or ":" in part for part in parts):
        return None
    return text


def pc_search_roots(value: Any) -> list[tuple[str, str]] | None:
    """The approved roots as ``(label, path)`` pairs, or None when malformed."""
    if not isinstance(value, Iterable) or isinstance(value, (str, bytes, Mapping)):
        return None
    roots: list[tuple[str, str]] = []
    for entry in value:
        if not isinstance(entry, Mapping):
            return None
        label, path = entry.get("label"), entry.get("path")
        if (
            not isinstance(label, str) or not label or len(label) > 120
            or any(ord(ch) < 32 for ch in label)
            or not isinstance(path, str) or not path or len(path) > 32000
            or any(ord(ch) < 32 for ch in path)
        ):
            return None
        roots.append((label, path))
    return roots or None


def _ps_literal(value: str) -> str:
    # #7559: PowerShell closes a string on five quote characters; the shared
    # literal doubles all of them (PowerShell's own escaping rule).
    return ps_literal(value)


def _ps_array(values: Iterable[str]) -> str:
    return ",".join(_ps_literal(value) for value in values)


def pc_search_command(
    *, roots: Iterable[Any], query: str, mode: str,
    limit: int = PC_SEARCH_MAX_LIMIT,
    dispatch_id: str | None = None,
    time_limit_seconds: int | None = PC_SEARCH_TIME_LIMIT_SECONDS,
    office_file_limit: int | None = PC_SEARCH_MAX_OFFICE_FILES,
    registered_share_roots: Iterable[str] | None = None,
    parser_ready: bool = False,
) -> str:
    """Build the search script for the approved roots.

    Raises ``ValueError`` for anything the caller did not already validate; the
    route refuses the request instead of running a widened command.

    #8048: ``dispatch_id`` names the side file the walk keeps fresh while it
    runs (``$env:TEMP\\padiem_search_<id>.progress``). The executor's silence
    clock reads that file's mtime, so a live recursive search is never cut off
    at the silence bound. ``time_limit_seconds`` bounds one walk; on exceed the
    rows found so far return with ``truncated=$true`` (a partial result, not a
    failure).
    """
    if mode not in PC_SEARCH_MODES:
        raise ValueError("unsupported search mode")
    if type(limit) is not int or not 0 < limit <= PC_SEARCH_MAX_LIMIT:
        raise ValueError("search limit out of range")
    if time_limit_seconds is not None and (
        type(time_limit_seconds) is not int or time_limit_seconds < 1
    ):
        raise ValueError("search time limit out of range")
    if office_file_limit is not None and (
        type(office_file_limit) is not int
        or not 1 <= office_file_limit <= PC_SEARCH_MAX_OFFICE_FILES
    ):
        raise ValueError("search office file count out of range")
    if dispatch_id is not None and (
        not isinstance(dispatch_id, str) or not dispatch_id
        or len(dispatch_id) > 128 or any(ord(ch) < 32 for ch in dispatch_id)
    ):
        raise ValueError("search dispatch id is not usable")
    text = pc_search_query(query)
    if text is None:
        raise ValueError("search query is not usable")
    parsed_roots = pc_search_roots(roots)
    if parsed_roots is None:
        raise ValueError("approved roots are not usable")
    selected_roots = []
    for label, path in parsed_roots:
        if path.startswith("//") or path.startswith(chr(92)*2):
            approved = registered_share_search_path(path, registered_share_roots)
            if approved is None:
                raise ValueError("UNC search root is not registered")
            selected_roots.append((label, approved))
        else:
            selected_roots.append((label, path))
    # #7973/#7974: labels, paths and the query are base64 of their UTF-8 bytes
    # so the command text stays ASCII and a Korean console code page cannot
    # change what the PC receives. The scope check above is unchanged.
    root_literals = ",".join(
        "@{label=(" + ps_utf8_literal(label) + ");path=(" + ps_utf8_literal(path) + ")}"
        for label, path in selected_roots
    )
    media_literals = ";".join(
        ps_literal(ext) + "=" + ps_literal(media)
        for ext, media in PC_SEARCH_OFFICE_MEDIA.items()
    )
    lines = [
        # The transcript is one JSON document: a non-terminating cmdlet error
        # must not print beside it, and UTF-8 keeps Korean names and snippets
        # out of the console code page.
        "$ErrorActionPreference='SilentlyContinue'",
        "[Console]::OutputEncoding=New-Object Text.UTF8Encoding $false",
        "$OutputEncoding=New-Object Text.UTF8Encoding $false",
        "$query=" + ps_utf8_literal(text),
        "$mode=" + _ps_literal(mode),
        "$limit=" + str(limit),
        "$scan=" + str(PC_SEARCH_SCAN_MAX_FILES),
        "$maxOffice=" + ("$null" if office_file_limit is None else str(office_file_limit)),
        "$prefix=[int64]" + str(PC_SEARCH_OFFICE_PREFIX_BYTES),
        "$roots=@(" + root_literals + ")",
        "$multi=($roots.Count -gt 1)",
        "$office=@(" + _ps_array(PC_SEARCH_OFFICE_EXTENSIONS) + ")",
        "$officeMedia=@{" + media_literals + "}",
        "$textExt=@(" + _ps_array(PC_SEARCH_TEXT_EXTENSIONS) + ")",
        # Offline = 0x1000, RecallOnDataAccess = 0x400000: a cloud placeholder
        # is never opened for content.
        "$offlineMask=4096 -bor 4194304",
        "$rows=New-Object System.Collections.ArrayList",
        # A hashtable, not a script-scope variable: the transport runs this as
        # a command, where `$script:` is not the scope these names live in.
        "$flags=@{truncated=$false;scan=$false;engine='list';office='none';time=$false}",
        # #8048: one walk is bounded by wall-clock. The stopwatch starts before
        # the walk and every loop checks it; on exceed the rows found so far
        # return with truncated=$true (a partial result, never a failure). The
        # progress side file is what the executor's silence clock reads: a live
        # walk keeps it fresh, so a talking search is not mistaken for a dead PC.
        "$sw=[Diagnostics.Stopwatch]::StartNew()",
        "$timeLimit=" + ("$null" if time_limit_seconds is None else str(time_limit_seconds)),
        "$progressFile=" + (
            "($env:TEMP + " + ps_literal("\\padiem_search_" + dispatch_id + ".progress") + ")"
            if dispatch_id is not None else "$null"
        ),
        "$lastProgress=[datetime]::MinValue",
        *(pc_parser_function_lines(
            source_max_bytes=MEMBER_LIMITS.search_max_content_file_bytes,
        ) if mode == "content" and parser_ready else []),
        *(["function Test-OfficeSafePath([string]$full,[string]$root){",
        "  $base=[IO.Path]::GetFullPath($root).TrimEnd([char]92,[char]47)",
        "  $path=[IO.Path]::GetFullPath($full)",
        "  if(-not($path.StartsWith($base+[char]92,[StringComparison]::OrdinalIgnoreCase))) {return $false}",
        "  $walk=$base",
        "  foreach($segment in @('')+@($path.Substring($base.Length).TrimStart([char]92,[char]47) -split '[\\\\/]')){",
        "    if($segment){$walk=Join-Path $walk $segment}",
        "    $node=Get-Item -LiteralPath $walk -Force -ErrorAction SilentlyContinue",
        "    if($null -eq $node -or (($node.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0)){return $false}",
        "  }",
        "  return $true",
        "}"] if mode == "content" and parser_ready else []),

        "function Test-Time {",
        "  if($null -ne $timeLimit -and $sw.Elapsed.TotalSeconds -ge $timeLimit){ $flags.time=$true; return $true }",
        "  if($null -ne $progressFile -and $sw.Elapsed.TotalSeconds - $lastProgress.TotalSeconds -ge "
        + str(PC_SEARCH_PROGRESS_INTERVAL_SECONDS) + "){",
        "    try { Set-Content -LiteralPath $progressFile -Value ([datetime]::UtcNow.ToString('o')) -Encoding ascii } catch { }",
        "    $lastProgress=[datetime]::UtcNow",
        "  }",
        "  return $false",
        "}",
        *safe_search_gate_lines(),
        "function Add-Row([object]$item,[string]$label,[string]$kind,[object]$line,"
        "[string]$text,[string]$reason,[string]$base,[object]$byteOffset){",
        "  if($rows.Count -ge $limit){ $flags.truncated=$true; return }",
        "  $rel=$item.FullName.Substring($base.Length).TrimStart([char]92,[char]47)",
        "  if($multi){ $rel=$label + '/' + $rel }",
        "  [void]$rows.Add([ordered]@{path=$rel;size_bytes=[int64]$item.Length;"
        "modified_utc=$item.LastWriteTimeUtc.ToString('o');content_state=$kind;"
        "line=$line;snippet=$text;reason=$reason;byte_offset=$byteOffset})",
        "}",
        "if($mode -eq 'name'){",
        "  $es=Get-Command es.exe -ErrorAction SilentlyContinue | Select-Object -First 1",
        "  if($es -and -not $query.StartsWith('-')){",
        "    $flags.engine='everything'",
        "    foreach($r in $roots){",
        "      $hits=@(& $es.Source -path $r.path -n ($limit+1) $query)",
        "      foreach($p in $hits){",
        "        if($rows.Count -ge $limit){ $flags.truncated=$true; break }",
        "        $full=([string]$p).Replace('/','\\')",
        "        if(-not $full){ continue }",
        "        if(-not $full.StartsWith($r.path.Replace('/','\\'),[StringComparison]::OrdinalIgnoreCase)){ continue }",
        "        $i=Get-Item -LiteralPath $full -Force -ErrorAction SilentlyContinue",
        # #7974: a folder whose name matches is a result too, not something to
        # drop just because it cannot be opened as a text file.
        "        if(-not(Test-SafeSearchItem $i $r.path)){continue}",
        "        $off=(($i.Attributes -band $offlineMask) -ne 0)",
        "        Add-Row $i $r.label $(if($off){'not_downloaded'}else{'name_only'}) $null '' '' $r.path $null",
        "      }",
        "    }",
        "  } else {",
        "    foreach($r in $roots){",
        "      $seen=0",
        "      foreach($i in (Get-ChildItem -LiteralPath $r.path -Recurse -Force -ErrorAction SilentlyContinue)){",
        "        if(-not(Test-SafeSearchItem $i $r.path)){continue}",
        "        $seen++",
        "        if($seen -gt $scan){ $flags.scan=$true; break }",
        "        if($rows.Count -ge $limit){ $flags.truncated=$true; break }",
        "        if(Test-Time){ $flags.truncated=$true; break }",
        "        $nameC=$i.Name.Normalize([Text.NormalizationForm]::FormC)",
        "        if($nameC.IndexOf($query,[StringComparison]::OrdinalIgnoreCase) -lt 0){ continue }",
        "        $off=(($i.Attributes -band $offlineMask) -ne 0)",
        "        Add-Row $i $r.label $(if($off){'not_downloaded'}else{'name_only'}) $null '' '' $r.path $null",
        "      }",
        "    }",
        "  }",
        "}",
        "if($mode -eq 'content'){",
        "  $texts=New-Object System.Collections.ArrayList",
        "  $byPath=@{}",
        "  $offices=New-Object System.Collections.ArrayList",
        "  foreach($r in $roots){",
        # The scan budget is per approved root: one large folder must never
        # consume the budget of the folders that come after it.
        "    $seen=0",
        "    foreach($i in (Get-ChildItem -LiteralPath $r.path -Recurse -File -Force -ErrorAction SilentlyContinue)){",
        "      if(-not(Test-SafeSearchItem $i $r.path)){continue}",
        "      $seen++",
        "      if($seen -gt $scan){ $flags.scan=$true; break }",
        "      if($rows.Count -ge $limit){ $flags.truncated=$true; break }",
        "      if(Test-Time){ $flags.truncated=$true; break }",
        "      $ext=$i.Extension.ToLowerInvariant()",
        "      $nameHit=($i.Name.Normalize([Text.NormalizationForm]::FormC).IndexOf($query,[StringComparison]::OrdinalIgnoreCase) -ge 0)",
        "      $off=(($i.Attributes -band $offlineMask) -ne 0)",
        "      if($off){",
        "        if($nameHit){ Add-Row $i $r.label 'not_downloaded' $null '' '' $r.path } $null",
        "        continue",
        "      }",
        "      if($office -contains $ext){",
        "        [void]$offices.Add([pscustomobject]@{item=$i;label=$r.label;root=$r.path;type=$officeMedia[$ext]})",
        "        continue",
        "      }",
        "      if($textExt -contains $ext){",
        "        $entry=[pscustomobject]@{item=$i;label=$r.label;root=$r.path}",
        "        [void]$texts.Add($entry)",
        "        $byPath[$i.FullName]=$entry",
        "        continue",
        "      }",
        "      if($nameHit){ Add-Row $i $r.label 'name_only' $null '' '' $r.path } $null",
        "    }",
        "  }",
        "  $rg=Get-Command rg.exe -ErrorAction SilentlyContinue | Select-Object -First 1",
        "  if($texts.Count -gt 0 -and $rg){",
        "    $flags.engine='ripgrep'",
        "    for($start=0; $start -lt $texts.Count; $start+=100){",
        "      if($rows.Count -ge $limit){ $flags.truncated=$true; break }",
        "      $end=[Math]::Min($start+99,$texts.Count-1)",
        "      $paths=@()",
        "      for($n=$start;$n -le $end;$n++){ $paths+=$texts[$n].item.FullName }",
        # -H keeps the file name on the row even when a chunk holds exactly
        # one path; the parser below reads path:line:byte:text.
        "      $hits=@(& $rg.Source -H --no-heading --line-number --byte-offset --color never"
        " --no-messages --fixed-strings --max-count 1 -- $query $paths)",
        "      foreach($line in $hits){",
        "        if($rows.Count -ge $limit){ $flags.truncated=$true; break }",
        "        if($line -match '^(.*?):(\\d+):(\d+):(.*)$'){",
        "          $snippet=$matches[4].Trim()",
        "          if($snippet.Length -gt 200){ $snippet=$snippet.Substring(0,200) }",
        "          $entry=$byPath[$matches[1]]",
        "          if($entry -eq $null){ continue }",
        "          Add-Row $entry.item $entry.label 'matched' ([int]$matches[2]) $snippet '' $entry.root ([int64]$matches[3])",
        "        }",
        "      }",
        "    }",
        "  } elseif($texts.Count -gt 0){",
        "    $flags.engine='select-string'",
        "    foreach($f in $texts){",
        "      if($rows.Count -ge $limit){ $flags.truncated=$true; break }",
        "      $hit=Select-String -LiteralPath $f.item.FullName -SimpleMatch -Pattern $query"
        " -List -ErrorAction SilentlyContinue | Select-Object -First 1",
        "      if($hit){",
        "        $snippet=$hit.Line.Trim()",
        "        if($snippet.Length -gt 200){ $snippet=$snippet.Substring(0,200) }",
        "        Add-Row $f.item $f.label 'matched' $hit.LineNumber $snippet '' $f.root $null",
        "      }",
        "    }",
        "  }",
        *(legacy_office_search_lines(PC_SEARCH_OFFICE_PREFIX_BYTES)
          if not parser_ready else [
        "  if($offices.Count -gt 0){",
        "    $flags.office='parser'",
        "    $opened=0",
        "    foreach($o in $offices){",
        "      if($rows.Count -ge $limit){ $flags.truncated=$true; break }",
        "      $nameHit=($o.item.Name.Normalize([Text.NormalizationForm]::FormC).IndexOf($query,[StringComparison]::OrdinalIgnoreCase) -ge 0)",
        "      if($null -ne $maxOffice -and $opened -ge $maxOffice){",
        "        if($nameHit){ Add-Row $o.item $o.label 'deferred' $null '' 'office_cap' $o.root } $null",
        "        else { $flags.truncated=$true }",
        "        continue",
        "      }",
        "      $opened++",
        "      if(-not(Test-OfficeSafePath $o.item.FullName $o.root)){",
        "        Add-Row $o.item $o.label 'deferred' $null '' 'link_refused' $o.root $null",
        "        continue",
        "      }",
        "      if($o.item.Length -gt " + str(MEMBER_LIMITS.search_max_content_file_bytes) + "){",
        "        Add-Row $o.item $o.label 'deferred' $null '' 'source_limit_exceeded' $o.root $null",
        "        continue",
        "      }",
        "      $partial=$false",
        "      $header=[ordered]@{mode='search';size_bytes=[int64]$o.item.Length;name=$o.item.Name;media_type=$o.type;query=$query}|ConvertTo-Json -Compress -Depth 4",
        "      $report=@(Invoke-PadiemDocumentParser -docHeader $header -path $o.item.FullName -size ([int64]$o.item.Length)",
        "      )",
        "      $parsed=$null",
        "      try { $parsed=(($report -join '') | ConvertFrom-Json) } catch { $parsed=$null }",
        "      if($parsed -ne $null -and $parsed.ok -eq $false -and $parsed.error -in @(",
        "          'parser_unavailable','parser_manifest_invalid','parser_hash_mismatch',",
        "          'parser_version_mismatch','parser_execution_failed','parser_timeout',",
        "          'extractor_unavailable','response_bytes_limit')){",
        "        [ordered]@{ok=$false;error=([string]$parsed.error)} | ConvertTo-Json -Compress",
        "        return",
        "      }",
        "      if($parsed -ne $null -and $parsed.ok -eq $true){",
        "        if($null -ne $parsed.snippet){",
        "          $lineText=([string]$parsed.snippet).Trim()",
        "          if($lineText.Length -gt 200){ $lineText=$lineText.Substring(0,200) }",
        "          Add-Row $o.item $o.label 'matched' $null $lineText '' $o.root $null",
        "        } elseif($nameHit){",
        "          Add-Row $o.item $o.label 'name_only' $null '' '' $o.root $null",
        "        }",
        "      } elseif($nameHit){",
        "        $code=if($parsed -ne $null -and $parsed.error){ ([string]$parsed.error -replace '[^a-z0-9_]','') } else { 'read_failed' }",
        "        if($code.Length -gt 40){ $code=$code.Substring(0,40) }",
        "        Add-Row $o.item $o.label 'deferred' $null '' $code $o.root $null",
        "      }",
        "    }",
        "  }",
        ]),
        "}",
        "[ordered]@{ok=$true;mode=$mode;query=$query;engine=$($flags.engine);"
        "office=$($flags.office);count=$($rows.Count);truncated=$($flags.truncated);"
        "time_truncated=$($flags.time);scan_truncated=$($flags.scan);entries=$rows}"
        " | ConvertTo-Json -Compress -Depth 5",
    ]
    # The SYSTEM console lane streams this script to ``powershell -command -``
    # over open stdin, line by line. A final statement with no trailing newline
    # is never flushed by that console's line parser, so the JSON reply is never
    # emitted and the command ends in silent_timeout (observed 2026-11-22 on a
    # small folder: 210 s, 17 bytes). The trailing newline is load-bearing.
    return "\n".join(lines) + "\n"


__all__ = [
    "PC_SEARCH_CONTENT_STATES",
    "PC_SEARCH_ENGINES",
    "PC_SEARCH_MAX_LIMIT",
    "PC_SEARCH_MAX_OFFICE_FILES",
    "PC_SEARCH_MAX_QUERY_CHARS",
    "PC_SEARCH_MODES",
    "PC_SEARCH_OFFICE_EXTENSIONS",
    "PC_SEARCH_OFFICE_MEDIA",
    "PC_SEARCH_OFFICE_PREFIX_BYTES",
    "PC_SEARCH_OFFICE_READERS",
    "PC_SEARCH_SCAN_MAX_FILES",
    "PC_SEARCH_TEXT_EXTENSIONS",
    "PC_SEARCH_TIME_LIMIT_SECONDS",
    "PC_SEARCH_PROGRESS_INTERVAL_SECONDS",
    "pc_search_command",
    "pc_search_mode",
    "pc_search_path",
    "pc_search_query",
    "pc_search_roots",
]
