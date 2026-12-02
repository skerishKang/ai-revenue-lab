"""Fixed paired-parser document-search block for the legacy multi-root lane."""
from __future__ import annotations

from padiem_ai_core.pc_tool_limits import MEMBER_LIMITS


def fixed_office_search_lines(
    max_content_file_bytes: int | None = MEMBER_LIMITS.search_max_content_file_bytes,
) -> list[str]:
    """The paired-parser office block for one caller grade (#9098).

    The source ceiling is the grade row's ``search_max_content_file_bytes``; a
    verified administrator row holds none, so the guard is left out entirely and
    the fixed EXE reads the complete source. A file the receiving side cannot
    take is that side's own refusal, not a silently shortened document.
    """
    return [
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
        *([] if max_content_file_bytes is None else [
            "      if($o.item.Length -gt " + str(max_content_file_bytes) + "){",
            "        Add-Row $o.item $o.label 'deferred' $null '' 'source_limit_exceeded' $o.root $null",
            "        continue",
            "      }"]),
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
    ]


__all__ = ["fixed_office_search_lines"]
