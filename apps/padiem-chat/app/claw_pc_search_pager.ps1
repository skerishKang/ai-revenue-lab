# #8953 4A. PC-only bounded search. All arguments are prepared by the trusted caller.
# No shell input is used as a command. The fixed state directory is provisioned
# by the trusted server/installer (or injected only by an owned test fixture).
$ErrorActionPreference='Stop'
[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
$OutputEncoding=[Text.UTF8Encoding]::new($false)
function Refuse([string]$code){
  [ordered]@{ok=$false;error=$code}|ConvertTo-Json -Compress
}
function Safe-Path([string]$path,[bool]$directory){
  try{
    $full=[IO.Path]::GetFullPath($path)
    if(-not $full.StartsWith($script:RootPrefix,[StringComparison]::OrdinalIgnoreCase) -and
       $full -cne $script:Root){return $false}
    $attributes=[IO.File]::GetAttributes($full)
    if(($attributes -band $searchDenied) -ne 0){return $false} # hidden, system, reparse
    if($directory -and ($attributes -band 16) -eq 0){return $false}
    return $true
  }catch{return $false}
}
function Test-Root-Ancestors([string]$path){
  # A granted-looking folder can itself be located below a junction.
  try{
    $volume=[IO.Path]::GetPathRoot($path)
    if(-not $volume -or $volume.StartsWith([string]([char]92)+[char]92)){return $false}
    $walk=$volume
    foreach($segment in ($path.Substring($volume.Length) -split '[\\/]')){
      if(-not $segment){continue}
      $walk=Join-Path $walk $segment
      if(([IO.File]::GetAttributes($walk) -band 1028) -ne 0){return $false}
    }
    return $true
  }catch{return $false}
}
function Digest([string]$value){
  $sha=[Security.Cryptography.SHA256]::Create()
  try{return [BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($value))).Replace('-','').ToLowerInvariant()}
  finally{$sha.Dispose()}
}
function Save-State($state){
  $tmp=Join-Path $StateRoot ("."+ $state.id + "." + [guid]::NewGuid().ToString('N'))
  $dest=Join-Path $StateRoot ("search_"+$state.id+".json")
  [IO.File]::WriteAllText($tmp,($state|ConvertTo-Json -Depth 12 -Compress),[Text.UTF8Encoding]::new($false))
  if(Test-Path -LiteralPath $dest){
    $backup=Join-Path $StateRoot ("."+ $state.id + "." + [guid]::NewGuid().ToString('N')+".bak")
    [IO.File]::Replace($tmp,$dest,$backup)
    if(Test-Path -LiteralPath $backup){Remove-Item -LiteralPath $backup -Force}
  }
  else{[IO.File]::Move($tmp,$dest)}
}
function Text-Match([string]$path,[string]$needle){
  # A bounded binary stream, never ReadAllText/Select-String on an entire file.
  if($null -ne $MaxContentBytes -and [IO.FileInfo]::new($path).Length -gt $MaxContentBytes){
    $script:DeferredFiles++;return $null
  }
  $reader=$null
  try{
    $reader=[IO.StreamReader]::new($path,[Text.UTF8Encoding]::new($false),$true,8192)
    $chars=New-Object char[] 8192
    $tail=''
    $line=1
    while(($read=$reader.Read($chars,0,$chars.Length)) -gt 0){
      if(($null -ne $PageTimeMs -and $script:Watch.ElapsedMilliseconds -ge $PageTimeMs) -or
         (Test-Path -LiteralPath $script:CancelPath)){
        $script:Interrupted=$true;return $null
      }
      $part=[string]::new($chars,0,$read)
      $combined=$tail+$part
      $index=$combined.IndexOf($needle,[StringComparison]::OrdinalIgnoreCase)
      if($index -ge 0){
        $before=$combined.Substring(0,$index)
        $line+=($before.Length-$before.Replace([string][char]10,'').Length)
        $start=[Math]::Max(0,$index-40)
        $length=[Math]::Min(200,$combined.Length-$start)
        return @{line=$line;snippet=$combined.Substring($start,$length).Trim()}
      }
      $line+=($part.Length-$part.Replace([string][char]10,'').Length)
      $keep=[Math]::Min($needle.Length+2,$combined.Length)
      $tail=$combined.Substring($combined.Length-$keep)
    }
    return $null
  }catch{$script:DeferredFiles++;return $null}
  finally{if($null -ne $reader){$reader.Dispose()}}
}
try{
  if($null -eq $Root -or $null -eq $StateRoot -or
     $Query.Length -lt 1 -or $Query.Length -gt 200 -or
     $Mode -notin @('name','content') -or
     $Owner -notmatch '^[A-Za-z0-9_.:@-]{1,128}$' -or
     $Device -notmatch '^[A-Za-z0-9_.:@-]{1,128}$' -or
     $PageSize -lt 1 -or $PageSize -gt 50 -or
     ($null -ne $PageScanCap -and ($PageScanCap -isnot [int] -or $PageScanCap -lt 1 -or $PageScanCap -gt 5000)) -or
     ($null -ne $TotalScanCap -and ($TotalScanCap -isnot [int] -or $TotalScanCap -lt 1 -or $TotalScanCap -gt 100000)) -or
     ($null -ne $MaxResults -and ($MaxResults -isnot [int] -or $MaxResults -lt 1 -or $MaxResults -gt 2000)) -or
     ($null -ne $MaxContentBytes -and ($MaxContentBytes -isnot [int64] -and $MaxContentBytes -isnot [int] -or $MaxContentBytes -lt 1 -or $MaxContentBytes -gt 67108864)) -or
     ($null -ne $PageTimeMs -and ($PageTimeMs -isnot [int] -or $PageTimeMs -lt 1)) -or
     ($null -ne $SessionTimeMs -and ($SessionTimeMs -isnot [int] -or $SessionTimeMs -lt 1))){
    Refuse 'search_arguments_invalid';return
  }
  $script:Root=[IO.Path]::GetFullPath($Root).TrimEnd([char]92,[char]47)
  if($script:Root.Length -eq 2 -and $script:Root[1] -eq ':'){$script:Root+=[char]92}
  $script:RootPrefix=if($script:Root.EndsWith([string][char]92)){
    $script:Root
  }else{$script:Root+[char]92}
  $isShare=$script:Root.StartsWith([string]([char]92)+[char]92)
  $shareOk=$false
  if($isShare -and $AllowShare){
    foreach($declared in @($padiemShareTargets)){
      if(-not($declared -is [string])){continue}
      $approved=[IO.Path]::GetFullPath($declared).TrimEnd([char]92,[char]47)
      if($script:Root.Equals($approved,[StringComparison]::OrdinalIgnoreCase) -or
         $script:Root.StartsWith($approved+[char]92,[StringComparison]::OrdinalIgnoreCase)){$shareOk=$true}
    }
  }
  if(($isShare -and -not $shareOk) -or
     (-not $isShare -and -not(Test-Root-Ancestors $script:Root)) -or
     -not(Safe-Path $script:Root $true) -or
     -not(Test-Path -LiteralPath $StateRoot -PathType Container)){
    Refuse 'search_root_invalid';return
  }
  $StateRoot=[IO.Path]::GetFullPath($StateRoot)
  $stateInfo=Get-Item -LiteralPath $StateRoot -Force
  if(($stateInfo.Attributes -band 1024) -ne 0){Refuse 'search_state_invalid';return}
  $fingerprint=Digest ($script:Root+'|'+$Query+'|'+$Mode)
  $constraints=Digest ([string]$PageSize+'|'+$PageScanCap+'|'+$TotalScanCap+'|'+$SessionTimeMs+'|'+$MaxResults+'|'+$MaxContentBytes+'|'+$ParserReady)
  if(-not $Cursor){
    $existing=@(Get-ChildItem -LiteralPath $StateRoot -Filter 'search_*.json' -File -Force)
    foreach($oldFile in $existing){
      if(($oldFile.Attributes -band 1024) -ne 0){continue}
      try{
        $oldData=([IO.File]::ReadAllText($oldFile.FullName)|ConvertFrom-Json)
        if($null -eq $oldData.expires){continue}
        if([DateTime]::UtcNow -ge [DateTime]::Parse($oldData.expires,[Globalization.CultureInfo]::InvariantCulture,[Globalization.DateTimeStyles]::RoundtripKind)){
          Remove-Item -LiteralPath $oldFile.FullName -Force
          $oldCancel=Join-Path $StateRoot ('search_'+$oldData.id+'.cancel')
          if(Test-Path -LiteralPath $oldCancel){Remove-Item -LiteralPath $oldCancel -Force}
        }
      }catch{}
    }
    if(@(Get-ChildItem -LiteralPath $StateRoot -Filter 'search_*.json' -File -Force).Count -ge 128){
      Refuse 'search_session_capacity_exceeded';return
    }
  }
  if($Cursor){
    if($Cursor -notmatch '^[a-f0-9]{32}$'){Refuse 'search_cursor_invalid';return}
    $stateFile=Join-Path $StateRoot ("search_"+$Cursor+".json")
    if(-not(Test-Path -LiteralPath $stateFile -PathType Leaf)){
      Refuse 'search_cursor_unknown';return
    }
    $info=Get-Item -LiteralPath $stateFile -Force
    if(($info.Attributes -band 1024) -ne 0){Refuse 'search_cursor_invalid';return}
    $raw=[IO.File]::ReadAllText($stateFile)
    if($raw.Length -gt 65536){Refuse 'search_cursor_invalid';return}
    $state=$raw|ConvertFrom-Json
    if($state.version -ne 1 -or $state.id -cne $Cursor -or
       $state.owner -cne $Owner -or $state.device -cne $Device -or
       $state.fingerprint -cne $fingerprint -or
       $state.constraints -cne $constraints){
      Refuse 'search_cursor_owner_mismatch';return
    }
    if($state.status -cne 'running'){Refuse 'search_already_finished';return}
    if($null -ne $state.expires -and
       [DateTime]::UtcNow -ge [DateTime]::Parse($state.expires,[Globalization.CultureInfo]::InvariantCulture,[Globalization.DateTimeStyles]::RoundtripKind)){
      Refuse 'search_cursor_expired';return
    }
  }else{
    $now=[DateTime]::UtcNow
    $state=[pscustomobject]@{
      version=1;id=[guid]::NewGuid().ToString('N')
      owner=$Owner;device=$Device;fingerprint=$fingerprint;constraints=$constraints
      created=$now.ToString('o');expires=$(if($null -eq $SessionTimeMs){$null}else{$now.AddMilliseconds($SessionTimeMs).ToString('o')})
      status='running';scanned=0;matches=0;deferred=0
      stack=@([pscustomobject]@{
        rel='';index=0
        stamp=[IO.Directory]::GetLastWriteTimeUtc($script:Root).ToString('o')
      })
    }
  }
  if($Cursor){
    foreach($frame in @($state.stack)){
      $directory=if($frame.rel){Join-Path $script:Root ([string]$frame.rel)}else{$script:Root}
      if(-not(Safe-Path $directory $true) -or
         [string]$frame.stamp -cne [IO.Directory]::GetLastWriteTimeUtc($directory).ToString('o')){
        Refuse 'search_directory_changed';return
      }
    }
  }
  $script:CancelPath=Join-Path $StateRoot ("search_"+$state.id+".cancel")
  $script:DeferredFiles=[int]$state.deferred
  $script:OfficeReader='none'
  $script:ParserError=''
  $script:Watch=[Diagnostics.Stopwatch]::StartNew()
  $script:CreatedUtc=[DateTime]::Parse($state.created,[Globalization.CultureInfo]::InvariantCulture,[Globalization.DateTimeStyles]::RoundtripKind)
  $script:Interrupted=$false
  $stack=[Collections.ArrayList]::new()
  foreach($frame in @($state.stack)){
    [void]$stack.Add([pscustomobject]@{
      rel=[string]$frame.rel;index=[int]$frame.index;stamp=[string]$frame.stamp
    })
  }
  $iters=@{}
  $validatedDirs=@{}
  $rows=[Collections.ArrayList]::new()
  $scannedPage=0
  $status='running';$reason='page_full'
  $ext=@('.txt','.md','.csv','.log','.json','.xml','.yml','.yaml','.html','.css','.js','.ts','.py','.ps1','.sql','.ini','.cfg','.bat','.sh')
  $office=@('.pdf','.docx','.xlsx','.hwpx')
  $officeMedia=@{
    '.pdf'='application/pdf'
    '.docx'='application/vnd.openxmlformats-officedocument.wordprocessingml.document'
    '.xlsx'='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    '.hwpx'='application/hwp+zip'
  }
  while($stack.Count -gt 0){
    if(Test-Path -LiteralPath $script:CancelPath){$status='cancelled';$reason='cancelled';break}
    if($null -ne $SessionTimeMs -and
       ([DateTime]::UtcNow-$script:CreatedUtc).TotalMilliseconds -ge $SessionTimeMs){
      $status='truncated';$reason='session_time_limit';break
    }
    if($null -ne $PageTimeMs -and $script:Watch.ElapsedMilliseconds -ge $PageTimeMs){$reason='page_time_limit';break}
    if($null -ne $PageScanCap -and $scannedPage -ge $PageScanCap){$reason='scan_page_limit';break}
    if($null -ne $TotalScanCap -and [int]$state.scanned -ge $TotalScanCap){
      $status='truncated';$reason='scan_total_limit';break
    }
    if($rows.Count -ge $PageSize){$reason='page_full';break}
    if($null -ne $MaxResults -and [int]$state.matches -ge $MaxResults){$status='truncated';$reason='result_limit';break}
    $depth=$stack.Count-1
    $frame=$stack[$depth]
    $dir=if($frame.rel){Join-Path $script:Root $frame.rel}else{$script:Root}
    if(-not $validatedDirs.ContainsKey($dir)){
      # Directory traversal is validated once when opened. Child names are
      # returned by the filesystem enumerator, not by the untrusted caller.
      if(-not(Safe-Path $dir $true)){
        $status='truncated';$reason='directory_changed';break
      }
      $validatedDirs[$dir]=$true
    }
    if(-not $iters.ContainsKey($depth)){
      try{
        $it=[IO.Directory]::EnumerateFileSystemEntries($dir).GetEnumerator()
        for($k=0;$k -lt [int]$frame.index;$k++){if(-not $it.MoveNext()){throw 'cursor_position_invalid'}}
        $iters[$depth]=$it
      }catch{$status='truncated';$reason='directory_changed';break}
    }
    $it=$iters[$depth]
    try{$hasNext=$it.MoveNext()}catch{$status='truncated';$reason='directory_changed';break}
    if(-not $hasNext){
      $it.Dispose()
      $iters.Remove($depth)
      $stack.RemoveAt($depth)
      continue
    }
    $path=[string]$it.Current
    $frame.index=[int]$frame.index+1
    $scannedPage++
    $state.scanned=[int]$state.scanned+1
    $attr=$null
    try{$attr=[IO.File]::GetAttributes($path)}catch{continue}
    if(($attr -band $searchDenied) -ne 0){continue}
    $info=if(($attr -band 16) -ne 0){[IO.DirectoryInfo]::new($path)}else{[IO.FileInfo]::new($path)}
    if(-not(Test-SafeSearchItem $info $script:Root)){continue}
    # Never follow links. Normal children are already beneath the validated
    # enumerated directory; avoid re-statting every ancestor of every file.
    if(-not $path.StartsWith($script:RootPrefix,
                            [StringComparison]::OrdinalIgnoreCase)){continue}
    if(($attr -band 16) -ne 0){
      $rel=$path.Substring($script:RootPrefix.Length)
      if($Mode -eq 'name' -and
         [IO.Path]::GetFileName($path).IndexOf($Query,[StringComparison]::OrdinalIgnoreCase) -ge 0){
        [void]$rows.Add([ordered]@{
          path=$rel;size_bytes=[int64]0
          modified_utc=[IO.Directory]::GetLastWriteTimeUtc($path).ToString('o')
          content_state='name_only';line=$null;snippet=''
        })
        $state.matches=[int]$state.matches+1
      }
      [void]$stack.Add([pscustomobject]@{
        rel=$rel;index=0;stamp=[IO.Directory]::GetLastWriteTimeUtc($path).ToString('o')
      })
      continue
    }
    $file=[IO.FileInfo]::new($path)
    $found=$null
    $nameHit=$file.Name.IndexOf($Query,[StringComparison]::OrdinalIgnoreCase) -ge 0
    if($Mode -eq 'name'){
      if($nameHit){
        $found=@{line=$null;snippet='';kind='name_only'}
      }
    }elseif($ext -contains $file.Extension.ToLowerInvariant()){
      $found=Text-Match $path $Query
      if($null -ne $found){$found.kind='matched'}
      if($script:Interrupted){
        # The file was not finished: the next page reads it again from the start.
        $frame.index=[int]$frame.index-1
        $state.scanned=[int]$state.scanned-1
        if(Test-Path -LiteralPath $script:CancelPath){$status='cancelled';$reason='cancelled'}
        else{$reason='page_time_limit'}
        break
      }
    }elseif($Mode -eq 'content' -and
            $office -contains $file.Extension.ToLowerInvariant()){
      if(-not $ParserReady){
        $script:OfficeReader='unavailable'
        $script:ParserError='parser_not_installed'
        $script:DeferredFiles++
        if($nameHit){$found=@{line=$null;snippet='';kind='deferred'}}
      }else{
        $script:OfficeReader='parser'
        $extension=$file.Extension.ToLowerInvariant()
        $match=Invoke-PadiemDocumentSearch -path $file.FullName -name $file.Name `
          -mediaType $officeMedia[$extension] -query $Query -size ([int64]$file.Length)
        if(Test-Path -LiteralPath $script:CancelPath){
          $frame.index=[int]$frame.index-1
          $state.scanned=[int]$state.scanned-1
          $status='cancelled';$reason='cancelled';break
        }
        if($match.ok){
          if($null -ne $match.snippet){
            $found=@{line=$null;snippet=[string]$match.snippet;kind='matched'}
          }elseif($nameHit){
            $found=@{line=$null;snippet='';kind='name_only'}
          }
        }else{
          $script:DeferredFiles++
          if($nameHit){$found=@{line=$null;snippet='';kind='deferred'}}
        }
      }
    }
    if($null -ne $found){
      [void]$rows.Add([ordered]@{
        path=$path.Substring($script:RootPrefix.Length)
        size_bytes=[int64]$file.Length
        modified_utc=$file.LastWriteTimeUtc.ToString('o')
        content_state=$found.kind
        line=$found.line;snippet=$found.snippet
      })
      $state.matches=[int]$state.matches+1
    }
  }
  foreach($it in $iters.Values){try{$it.Dispose()}catch{}}
  $state.stack=@($stack)
  $state.deferred=$script:DeferredFiles
  if($stack.Count -eq 0 -and $status -eq 'running'){
    $status=if($script:DeferredFiles -gt 0){'truncated'}else{'completed'}
    $reason=if($status -eq 'completed'){'none'}else{'content_deferred'}
  }
  if($null -ne $MaxResults -and [int]$state.matches -ge $MaxResults -and $status -eq 'running'){
    $status='truncated';$reason='result_limit'
  }
  $state.status=$status
  Save-State $state
  $more=($status -eq 'running' -or $status -eq 'truncated')
  [ordered]@{
    ok=$true;status=$status;truncation_reason=$reason
    search_id=$state.id;next_cursor=if($status -eq 'running'){$state.id}else{$null}
    continuation_allowed=($status -eq 'running')
    has_more=$more;truncated=($status -eq 'truncated')
    scan_truncated=(@('scan_total_limit','session_time_limit','directory_changed','result_limit','content_deferred') -contains $reason)
    engine=$(if($Mode -eq 'name'){'list'}else{'bounded-stream'})
    office=$script:OfficeReader
    parser_error=$script:ParserError
    page_size=$PageSize;session_time_ms=$SessionTimeMs
    count=$rows.Count;total_results=[int]$state.matches
    scanned_page=$scannedPage;scanned_total=[int]$state.scanned
    peak_buffer_chars=8192
    peak_working_set_bytes=[int64][Diagnostics.Process]::GetCurrentProcess().PeakWorkingSet64
    deferred_files=$script:DeferredFiles
    expires_utc=$state.expires;entries=@($rows)
  }|ConvertTo-Json -Compress -Depth 8
}catch{
  $code=$_.Exception.Message
  if($code -cnotmatch '^(parser_unavailable|parser_manifest_invalid|parser_hash_mismatch|parser_version_mismatch|parser_execution_failed|parser_timeout|extractor_unavailable|response_bytes_limit)$'){
    $code='search_execution_failed'
  }
  Refuse $code
}
