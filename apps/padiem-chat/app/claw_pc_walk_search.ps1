function Find-TextMatch([string]$path) {
    $reader = [IO.StreamReader]::new($path, $utf8, $true, 8192)
    try {
        $buffer = New-Object char[] 8192
        $tail = ''
        $line = 1L
        while (($read = $reader.Read($buffer, 0, $buffer.Length)) -gt 0) {
            if ([IO.File]::Exists($cancelFile)) { return $null }
            $text = $tail + [string]::new($buffer, 0, $read)
            $index = $text.IndexOf($config.query, [StringComparison]::OrdinalIgnoreCase)
            if ($index -ge 0) {
                $before = $text.Substring(0, $index)
                $line += $before.Length - $before.Replace([string][char]10, '').Length
                $start = [Math]::Max($before.LastIndexOf([char]10) + 1, $index - 40)
                $end = $text.IndexOf([char]10, $index)
                if ($end -lt 0) { $end = $text.Length }
                return @{line=$line; snippet=$text.Substring($start, [Math]::Min(200, $end - $start)).Trim()}
            }
            $keep = [Math]::Min($config.query.Length - 1, $text.Length)
            $prefix = $text.Substring(0, $text.Length - $keep)
            $line += $prefix.Length - $prefix.Replace([string][char]10, '').Length
            $tail = $text.Substring($prefix.Length)
        }
    } finally {
        $reader.Dispose()
    }
}

function Find-DocumentMatch($entry) {
    # The member grade row's content file ceiling; a verified administrator
    # sends None for it, so nothing is cut there.
    if ($null -ne $config.content_max_bytes -and $entry.Length -gt [int64]$config.content_max_bytes) {
        return @{ok=$false; reason='source_limit_exceeded'; snippet=$null}
    }
    $media = @{
        '.pdf'='application/pdf'
        '.docx'='application/vnd.openxmlformats-officedocument.wordprocessingml.document'
        '.xlsx'='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        '.hwpx'='application/hwp+zip'
    }
    return Invoke-PadiemDocumentSearch -path $entry.FullName -name $entry.Name `
        -mediaType $media[$entry.Extension.ToLowerInvariant()] -query $config.query -size ([int64]$entry.Length)
}

function Find-SearchRow($entry, [int]$attributes, [string]$label, [string]$relative, $page) {
    $directory = $entry -is [IO.DirectoryInfo]
    $name = $entry.Name.Normalize([Text.NormalizationForm]::FormC)
    $nameHit = $name.IndexOf($config.query, [StringComparison]::OrdinalIgnoreCase) -ge 0
    $offline = ($attributes -band (4096 -bor 4194304)) -ne 0
    $kind = 'name_only'
    $reason = ''
    $line = $null
    $snippet = ''
    if ($config.mode -ceq 'name' -or $offline) {
        if (-not $nameHit -or ($directory -and $config.mode -ceq 'content')) { return $null }
        if ($offline) { $kind = 'not_downloaded' }
    } elseif ($directory) {
        return $null
    } elseif ($entry.Extension -in $textExtensions) {
        try { $match = Find-TextMatch $entry.FullName }
        catch { $page.deferred++; return $null }
        if ($null -eq $match) { return $null }
        $kind = 'matched'
        $line = $match.line
        $snippet = $match.snippet
    } elseif ($entry.Extension -in $officeExtensions) {
        $match = Find-DocumentMatch $entry
        if ([IO.File]::Exists($cancelFile)) { return $null }
        if ($match.ok) {
            $page.office = 'parser'
            if ($null -ne $match.snippet) { $kind = 'matched'; $snippet = $match.snippet }
            elseif (-not $nameHit) { return $null }
        } else {
            if ($page.office -eq 'none' -and $match.reason -eq 'extractor_unavailable') {
                $page.office = 'unavailable'
            }
            $page.deferred++
            if (-not $nameHit) { return $null }
            $kind = 'deferred'
            $reason = $match.reason
        }
    } elseif (-not $nameHit) {
        return $null
    }
    $path = if ($config.roots.Count -gt 1) { $label + '/' + $relative } else { $relative }
    return [ordered]@{path=$path; size_bytes=$(if ($directory) { 0 } else { $entry.Length });
        modified_utc=$entry.LastWriteTimeUtc.ToString('o'); content_state=$kind;
        line=$line; snippet=$snippet; reason=$reason}
}
