"""Shared, fail-closed PC search visibility guard (#8953 4A).

No hidden/system/reparse item, parent, UNC path, or lexical escape can
participate in either legacy search. A later explicit hidden option must
be admitted separately, never by weakening this default.
"""
from __future__ import annotations

def safe_search_gate_lines() -> list[str]:
    return [
        "$searchDenied=2 -bor 4 -bor 1024",
        "function Test-SafeSearchItem([object]$item,[string]$base){",
        "  if($null -eq $item -or -not $base){return $false}",
        "  try {",
        "    $root=[IO.Path]::GetFullPath($base).TrimEnd([char]92,[char]47)",
        "    if($root.StartsWith([string]([char]92)+[char]92)){return $false}",
        "    if($root.Length -eq 2 -and $root[1] -eq ':'){$root+=[char]92}",
        "    $prefix=if($root.EndsWith([string][char]92)){$root}else{$root+[char]92}",
        "    $full=[IO.Path]::GetFullPath($item.FullName)",
        "    if(-not $full.StartsWith($prefix,[StringComparison]::OrdinalIgnoreCase)){return $false}",
        "    $rootItem=Get-Item -LiteralPath $root -Force -ErrorAction Stop",
        "    if(($rootItem.Attributes -band $searchDenied) -ne 0){return $false}",
        "    $part=$full.Substring($prefix.Length)",
        "    $current=$root",
        "    foreach($segment in ($part -split '[\\\\/]')){",
        "      if(-not $segment){return $false}",
        "      $current=Join-Path $current $segment",
        "      $node=Get-Item -LiteralPath $current -Force -ErrorAction Stop",
        "      if(($node.Attributes -band $searchDenied) -ne 0){return $false}",
        "    }",
        "    return $true",
        "  } catch {return $false}",
        "}",
    ]
