# Executed as one script block on Windows PowerShell 5.1 and newer.
$ErrorActionPreference = 'Stop'
$utf8 = [Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = $utf8
$OutputEncoding = $utf8
$noDescent = 2 -bor 4 -bor 1024
$maxDepth = [bigint]::Parse($config.depth)
$listing = $config.mode -ceq 'list'
$contentSearch = $config.mode -ceq 'content'
$checkpointVersion = 1

function Page-Error([string]$code) {
    @{ok=$false; error=$code} | ConvertTo-Json -Compress
}

function Folder-Path([string]$path) {
    $full = [IO.Path]::GetFullPath($path)
    $volume = [IO.Path]::GetPathRoot($full)
    if ($full.Length -eq $volume.Length) { return $volume }
    return $full.TrimEnd([char]92, [char]47)
}

function Folder-Prefix([string]$path) {
    return $path.TrimEnd([char]92, [char]47) + [char]92
}

function Test-Folder([string]$path, [int]$denied, [string]$approved = $path) {
    # Check every ancestor of the selected folder before enumerating it.
    $volume = [IO.Path]::GetPathRoot($path)
    $approvedPrefix = Folder-Prefix $approved
    $walk = $volume
    foreach ($part in ($path.Substring($volume.Length) -split '[\\/]')) {
        if (-not $part) { continue }
        $walk = [IO.Path]::Combine($walk, $part)
        $flags = [IO.File]::GetAttributes($walk)
        $mask = 1024
        if ($walk.Equals($approved, [StringComparison]::OrdinalIgnoreCase)) { $mask = $denied }
        elseif ($walk.StartsWith($approvedPrefix, [StringComparison]::OrdinalIgnoreCase)) {
            $mask = $noDescent
        }
        if (($flags -band $mask) -ne 0 -or ($flags -band 16) -eq 0) { return $false }
    }
    $flags = [IO.File]::GetAttributes($volume)
    # A Windows volume root normally carries both Hidden and System.
    return (($flags -band 1024) -eq 0 -and ($flags -band 16) -ne 0)
}

function Open-StateFolder {
    if ($config.test_state_root) { return [IO.Path]::GetFullPath($config.test_state_root) }
    # Receipts contain verified result snippets. Keep them in the executing
    # identity's private profile instead of the machine-wide data directory.
    $profileData = [Environment]::GetFolderPath('LocalApplicationData')
    if (-not $profileData -or -not (Test-Folder $profileData 1024)) { throw 'walk_state_unavailable' }
    $parent = [IO.Path]::Combine($profileData, 'Padiem')
    [void][IO.Directory]::CreateDirectory($parent)
    if (-not (Test-Folder $parent 1024)) { throw 'walk_state_unavailable' }
    $folder = [IO.Path]::Combine($parent, 'pc-walk')
    [void][IO.Directory]::CreateDirectory($folder)
    if (-not (Test-Folder $folder 1024)) { throw 'walk_state_unavailable' }
    return $folder
}

function Read-Checkpoint([string]$file) {
    if (-not [IO.File]::Exists($file)) { return $null }
    if (([IO.File]::GetAttributes($file) -band 1024) -ne 0) { throw 'walk_cursor_invalid' }
    return [IO.File]::ReadAllText($file, $utf8) | ConvertFrom-Json
}

function Save-Checkpoint([string]$file, $record) {
    $tempFile = [IO.Path]::Combine($stateRoot, [guid]::NewGuid().ToString('N') + '.tmp')
    try {
        [IO.File]::WriteAllText($tempFile, ($record | ConvertTo-Json -Depth 8 -Compress), $utf8)
        # #106: the session checkpoint is updated in place as pages advance;
        # Windows PowerShell's two-argument Move refuses an existing target.
        if ([IO.File]::Exists($file)) { [IO.File]::Delete($file) }
        [IO.File]::Move($tempFile, $file)
    } finally {
        if ([IO.File]::Exists($tempFile)) { [IO.File]::Delete($tempFile) }
    }
}

function New-Frame([string]$folder) {
    return [pscustomobject]@{folder=$folder; index=[long]0; stamp=[IO.Directory]::GetLastWriteTimeUtc($folder).Ticks}
}

function Format-Page($state, $page, $next, [bool]$budgetStop = $false) {
    $more = [bool]$next
    if ($listing) {
        return [ordered]@{ok=$true; offset=$state.rows_sent; has_more=$more; truncated=$false;
            next_cursor=$next; items=$page.rows.ToArray()}
    }
    $status = 'completed'
    $reason = 'none'
    if ($budgetStop) { $status = 'truncated'; $reason = $page.reason }
    elseif ($more) { $status = 'running'; $reason = $page.reason }
    elseif ([IO.File]::Exists($cancelFile)) { $status = 'cancelled'; $reason = 'cancelled' }
    elseif ($state.deferred + $page.deferred -gt 0) { $status = 'truncated'; $reason = 'content_deferred' }
    # A member grade row stops the search at its own total (results, scanned or
    # session time) with no resume cursor; the administrator row sends None for
    # all three, so those fields never fire for a verified administrator.
    return [ordered]@{ok=$true; status=$status; truncation_reason=$reason;
        mode=$config.mode; query=$config.query; engine='bounded-stream'; office=$page.office;
        search_id=$state.session; next_cursor=$next; continuation_allowed=$more;
        has_more=($more -or $budgetStop); truncated=($status -eq 'truncated');
        scan_truncated=($reason -eq 'scan_total_limit');
        time_truncated=($reason -eq 'session_time_limit');
        count=$page.rows.Count; entries=$page.rows.ToArray()}
}

function Add-ListRow($entry, [string]$relative, [int]$depth) {
    $isFolder = $entry -is [IO.DirectoryInfo]
    return [ordered]@{Name=$entry.Name; Length=$(if ($isFolder) { 0 } else { $entry.Length });
        Modified=$entry.LastWriteTimeUtc.ToString('o'); PSIsContainer=$isFolder;
        relative_path=$relative; depth=$depth}
}

function Invoke-Page($state) {
    $page = @{rows=[Collections.Generic.List[object]]::new(); reason='page_full'; office='none'; deferred=0}
    $stack = [Collections.Generic.List[object]]::new()
    foreach ($frame in $state.stack) { $stack.Add($frame) }
    $iterators = @{}
    $scanned = 0
    $documents = 0
    $bytes = 0
    $sliceMs = if ($null -ne $config.slice_ms) { [long]$config.slice_ms } else { 20000 }
    $clock = [Diagnostics.Stopwatch]::StartNew()
    # A grade's whole-search budget (None for a verified administrator) is read
    # from the same checkpoint as the page position, so a page later in the
    # search still stops at the row's number instead of restarting it.
    $budgetStop = $false
    if ($null -ne $config.session_ms) {
        try {
            $startedAt = [datetime]::Parse([string]$state.started, [Globalization.CultureInfo]::InvariantCulture, [Globalization.DateTimeStyles]::RoundtripKind)
            if (([datetime]::UtcNow - $startedAt.ToUniversalTime()).TotalMilliseconds -ge [double]$config.session_ms) {
                $page.reason = 'session_time_limit'
                $budgetStop = $true
            }
        } catch { }
    }
    try {
        while ($state.root_index -lt $config.roots.Count -and -not $budgetStop -and -not [IO.File]::Exists($cancelFile)) {
            if ($null -ne $config.total_scan_cap -and [long]$state.scanned -ge [long]$config.total_scan_cap) {
                $page.reason = 'scan_total_limit'; $budgetStop = $true; break
            }
            $root = $config.roots[$state.root_index]
            $folder = Folder-Path $root.path
            $prefix = Folder-Prefix $folder
            if ($stack.Count -eq 0) {
                if (-not [IO.Directory]::Exists($folder)) { throw 'path_not_found' }
                $stack.Add((New-Frame $folder))
            }
            $level = $stack.Count
            $frame = $stack[$level - 1]
            if (-not $iterators.ContainsKey($level)) {
                $current = Folder-Path $frame.folder
                $denied = if ($listing) { 1024 } else { $noDescent }
                if ((-not $current.Equals($folder, [StringComparison]::OrdinalIgnoreCase) -and
                        -not $current.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)) -or
                    -not (Test-Folder $current $denied $folder) -or
                    [IO.Directory]::GetLastWriteTimeUtc($current).Ticks -ne $frame.stamp) {
                    throw 'walk_directory_changed'
                }
                $iterator = [IO.DirectoryInfo]::new($current).EnumerateFileSystemInfos().GetEnumerator()
                $iterators[$level] = $iterator
                for ($i = 0L; $i -lt $frame.index; $i++) {
                    if (-not $iterator.MoveNext()) { throw 'walk_directory_changed' }
                }
            }
            $iterator = $iterators[$level]
            if (-not $iterator.MoveNext()) {
                $iterator.Dispose()
                $iterators.Remove($level)
                $stack.RemoveAt($level - 1)
                if ($stack.Count -eq 0) { $state.root_index++ }
                continue
            }
            # Work and wire budgets apply to one reply. The peeked entry is
            # still at frame.index and will be visited by the next command.
            if ($page.rows.Count -ge $state.page_size) { break }
            # tier-limit-keep: 4 2000 examined entries per reply; next_cursor resumes with no total quota.
            if ($scanned -ge 2000) { $page.reason = 'scan_page_limit'; break }
            # A completed office batch has its explicit cursor reason even when
            # starting that batch also consumed this command's time slice.
            $entry = $iterator.Current
            $relative = $entry.FullName.Substring($prefix.Length)
            $attributes = [IO.File]::GetAttributes($entry.FullName)
            if ($contentSearch -and $entry -is [IO.FileInfo] -and $entry.Extension -in $officeExtensions -and
                ($attributes -band ($noDescent -bor 4096 -bor 4194304)) -eq 0) {
                # Start only one batch of parser children per response.
                # tier-limit-keep: 4 parser child count per reply; next_cursor resumes remaining documents.
                if ($documents -ge 8) { $page.reason = 'office_page_limit'; break }
                $documents++
            }
            # A slice of time, not a cap: the page ends with a cursor. One entry is
            # always visited first, so every page makes progress.
            if ($scanned -gt 0 -and $clock.ElapsedMilliseconds -ge $sliceMs) { $page.reason = 'page_time_limit'; break }
            $row = if ($listing) {
                Add-ListRow $entry $relative $level
            } elseif (($attributes -band $noDescent) -eq 0) {
                Find-SearchRow $entry $attributes $root.label $relative $page
            }
            if ($null -ne $row) {
                $rowBytes = $utf8.GetByteCount(($row | ConvertTo-Json -Depth 4 -Compress)) + 1
                # tier-limit-keep: 4 one response JSON wire/memory budget; next_cursor resumes the row.
                if ($page.rows.Count -gt 0 -and $bytes + $rowBytes -gt 49152) { break }
                $page.rows.Add($row)
                $bytes += $rowBytes
            }
            $frame.index = [long]$frame.index + 1
            $scanned++
            $state.scanned = [long]$state.scanned + 1
            if ($null -ne $config.total_scan_cap -and [long]$state.scanned -ge [long]$config.total_scan_cap) {
                $page.reason = 'scan_total_limit'; $budgetStop = $true; break
            }
            if ($null -ne $config.max_results -and [long]$state.rows_sent + $page.rows.Count -ge [long]$config.max_results) {
                $page.reason = 'result_limit'; $budgetStop = $true; break
            }
            if ($entry -is [IO.DirectoryInfo] -and ($attributes -band $noDescent) -eq 0 -and
                (-not $listing -or $level -lt $maxDepth)) {
                $stack.Add((New-Frame $entry.FullName))
            }
        }
    } finally {
        foreach ($iterator in $iterators.Values) { $iterator.Dispose() }
    }
    $next = $null
    if ($state.root_index -lt $config.roots.Count -and -not $budgetStop -and -not [IO.File]::Exists($cancelFile)) {
        $next = 'walk_' + [guid]::NewGuid().ToString('N')
        $following = @{
            version=$checkpointVersion; binding=$config.binding; session=$state.session;
            root_index=$state.root_index; stack=$stack.ToArray(); page_size=$state.page_size;
            rows_sent=$state.rows_sent + $page.rows.Count; deferred=$state.deferred + $page.deferred;
            scanned=$state.scanned; started=$state.started
        }
        Save-Checkpoint (Join-Path $stateRoot ($next + '.json')) $following
        # #106: the session's own checkpoint follows the page, so a stop given
        # the search id resumes from where the sent rows ended instead of
        # replaying the whole walk from its first page.
        if ($state.session -cne $next) {
            Save-Checkpoint (Join-Path $stateRoot ($state.session + '.json')) $following
        }
    }
    return Format-Page $state $page $next $budgetStop
}

try {
    $stateRoot = Open-StateFolder
    $currentId = if ($config.cursor) { $config.cursor } else { $config.start }
    if ($currentId -cnotmatch '^walk_[0-9a-f]{32}$') { Page-Error 'walk_cursor_invalid'; return }
    $checkpoint = Join-Path $stateRoot ($currentId + '.json')
    $receipt = Join-Path $stateRoot ($currentId + '.page')
    $lockPath = Join-Path $stateRoot ($currentId + '.lock')
    $lock = $null
    if (-not $config.cancel) {
        if ([IO.File]::Exists($lockPath) -and ([IO.File]::GetAttributes($lockPath) -band 1024) -ne 0) {
            Page-Error 'walk_cursor_invalid'; return
        }
        try {
            $lock = [IO.File]::Open($lockPath, 'OpenOrCreate', 'Write', 'None')
        } catch [IO.IOException] {
            Page-Error 'walk_page_busy'; return
        }
    }
    try {
        $state = Read-Checkpoint $checkpoint
        if ($null -eq $state) {
            if ($config.cursor) { Page-Error 'walk_cursor_unknown'; return }
            $state = [pscustomobject]@{version=$checkpointVersion; binding=$config.binding;
                session=$currentId; root_index=0; stack=@(); page_size=$config.page_size; rows_sent=0; deferred=0;
                scanned=[long]0; started=[datetime]::UtcNow.ToString('o')}
            Save-Checkpoint $checkpoint $state
        }
        # A checkpoint written before the grade budget was carried still resumes:
        # its whole-search counters start at zero and its session starts now.
        if ($null -eq $state.scanned) {
            $state | Add-Member -NotePropertyName scanned -NotePropertyValue ([long]0) -Force
        }
        if (-not $state.started) {
            $state | Add-Member -NotePropertyName started -NotePropertyValue ([datetime]::UtcNow.ToString('o')) -Force
        }
        if ($state.version -ne $checkpointVersion -or $state.binding -cne $config.binding -or
            $state.session -cnotmatch '^walk_[0-9a-f]{32}$') {
            Page-Error 'walk_cursor_invalid'; return
        }
        $cancelFile = Join-Path $stateRoot ($state.session + '.cancel')
        if ($config.cancel) {
            # Never follow a pre-existing marker or modify it. Its existence
            # alone is the signal to this session's current and future pages.
            try { ([IO.File]::Open($cancelFile, 'CreateNew', 'Write', 'Read')).Dispose() }
            catch [IO.IOException] { if (-not [IO.File]::Exists($cancelFile)) { throw } }
            # #106: a stop that still has rows to scan hands back a resume
            # cursor at the same position under a new session id. The old
            # session stays cancelled, so the stop is final for it; the caller
            # continues the remaining rows with the cursor like a page.
            $resume = $null
            if ($state.root_index -lt $config.roots.Count) {
                $resume = 'walk_' + [guid]::NewGuid().ToString('N')
                $following = @{
                    version=$checkpointVersion; binding=$config.binding; session=$resume;
                    root_index=$state.root_index; stack=$state.stack; page_size=$state.page_size;
                    rows_sent=$state.rows_sent; deferred=$state.deferred;
                    scanned=$state.scanned; started=$state.started
                }
                Save-Checkpoint (Join-Path $stateRoot ($resume + '.json')) $following
            }
            if ($null -ne $resume) {
                [ordered]@{ok=$true; status='cancellation_requested'; search_id=$resume;
                    next_cursor=$resume; continuation_allowed=$true} | ConvertTo-Json -Compress
            } else {
                @{ok=$true; status='cancellation_requested'} | ConvertTo-Json -Compress
            }
            return
        }
        $answer = Read-Checkpoint $receipt
        if ($null -eq $answer) {
            $answer = Invoke-Page $state
            Save-Checkpoint $receipt $answer
        }
        $answer | ConvertTo-Json -Depth 8 -Compress
    } finally {
        if ($null -ne $lock) { $lock.Dispose() }
    }
} catch {
    $code = $_.Exception.Message
    if ($code -cnotmatch '^(walk_directory_changed|walk_cursor_invalid|walk_state_unavailable|path_not_found|parser_unavailable|parser_manifest_invalid|parser_hash_mismatch|parser_version_mismatch|parser_execution_failed|parser_timeout|extractor_unavailable|response_bytes_limit)$') {
        $code = 'walk_read_failed'
    }
    Page-Error $code
}
