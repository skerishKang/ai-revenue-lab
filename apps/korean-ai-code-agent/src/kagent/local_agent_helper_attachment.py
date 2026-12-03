"""PowerShell client for the authenticated Windows user helper pipe."""
from __future__ import annotations

import re


def pipe_client_template(action: str | None, scope: str | None, receipt: str) -> str:
    """Build the legacy or reattachable client over the same pipe framing."""
    sections = ("BEGIN", "SENT", "FRAME", "FINAL", "RECOVER", "CANCEL")
    values = _attachment_sections(action, scope, receipt) if action is not None else ("",) * len(sections)
    script = USER_HELPER_PIPE_CLIENT_PS
    for marker, value in zip(sections, values):
        script = script.replace("@@CONTROL_" + marker + "@@", value)
    return script


def _attachment_sections(action: str, scope: str | None, receipt: str) -> tuple[str, ...]:
    if (action not in ("start", "attach", "stop", "ack") or not isinstance(scope, str)
            or not re.fullmatch("[0-9a-f]{64}", scope)
            or not re.fullmatch("[0-9a-f]{32}" if action == "ack" else "", receipt)):
        raise ValueError("invalid helper command control")
    begin = r"""
  $jobAction='ACTION'; $scope='SCOPE'; $receipt='RECEIPT'; $handedOver=$false
  while($true){
    $sent=$false; $gotFrame=$false
    try {
      if($jobAction){
        $material=[string]::Join([char]10, @('user-command-v1',$jobAction,$scope,$nonce,$receipt))
        $proof=-join ($hmac.ComputeHash([Text.Encoding]::ASCII.GetBytes($material)) | ForEach-Object { $_.ToString('x2') })
        $control=@{action=$jobAction; scope=$scope; receipt=$receipt; proof=$proof}
        $req | Add-Member -NotePropertyName job_control -NotePropertyValue $control -Force
      } else { $req.PSObject.Properties.Remove('job_control') }
""".replace("ACTION", action).replace("SCOPE", scope).replace("RECEIPT", receipt)
    check = r"""
    if($frame.request_id -cne $req.request_id){ Fail 'user_helper_bad_reply' 'request id mismatch' }
    if($jobAction -and -not $gotFrame -and $frame.status -eq 'error' -and
       $frame.error_code -eq 'user_helper_bad_request' -and
       $frame.stderr_b64 -ceq 'cmVxdWVzdCBjYXJyaWVzIGFuIHVua25vd24gZmllbGQ='){
      # The verified older peer rejected the extension before it admitted a command.
      if($jobAction -eq 'start'){ $client.Dispose(); $jobAction=''; break }
      $frame.status='legacy_helper'
    }
    if($jobAction -eq 'attach' -and $frame.status -eq 'error' -and -not $frame.job_receipt){
      Write-Output (@{request_id=$req.request_id; status='attachment_lost'} | ConvertTo-Json -Compress)
      $client.Dispose(); return
    }
    $gotFrame=$true
    # On the new helper, started confirms that the request is attachable.
    # The per-frame wait still detects a dead pipe while running frames keep it live.
    if($jobAction -and $frame.status -eq 'started' -and $frame.job_protocol -eq 1){ $__deadline=0 }
    if($jobAction -in @('start','attach') -and (CancelCheck)){ throw 'padiem_cancelled' }
"""
    finish = r"""
    if($frame.job_receipt){
      if($frame.status -eq 'ok' -and ($stdout.Count -ne $frame.stdout_bytes -or $stderr.Count -ne $frame.stderr_bytes)){
        Fail 'user_helper_bad_reply' 'incomplete command output'
      }
      $reply.job_receipt=[string]$frame.job_receipt
    }
"""
    recover = r"""
    } catch {
      $problem=$_
      try { $client.Dispose() } catch {}
      if($jobAction -in @('start','attach') -and $problem.Exception.Message -eq 'padiem_cancelled'){
        $jobAction='stop'; continue
      }
      if($sent -and ($jobAction -eq 'start' -or ($jobAction -eq 'attach' -and $gotFrame)) -and
         ($problem.Exception -is [IO.IOException] -or $problem.Exception.InnerException -is [IO.IOException] -or
          $problem.Exception.Message -match 'short header|short body|helper write timeout|ReadAsync|WriteAsync|pipe.*broken')){
        # A partial header, body or output is ambiguous. Only read the prior job.
        $jobAction='attach'; continue
      }
      if($handedOver -and $jobAction -in @('start','attach','stop')){
        $status='attachment_lost'
        if($jobAction -eq 'stop'){ $status='stop_pending' }
        Write-Output (@{request_id=$req.request_id; status=$status} | ConvertTo-Json -Compress)
        return
      }
      throw $problem
    }
  }
"""
    return begin, "  $sent=$true; $handedOver=$true", check, finish, recover, "  if($jobAction -in @('stop','ack')){ return $false }"


USER_HELPER_PIPE_CLIENT_PS = r"""
$ErrorActionPreference='Stop'
$ProgressPreference='SilentlyContinue'
$ConfirmPreference='None'
function Trace($m){ try{ if([IO.File]::Exists('C:\ProgramData\Padiem\client-trace.enabled')){ [IO.File]::AppendAllText('C:\ProgramData\Padiem\client-trace.log',((Get-Date).ToString('o')+' '+[string]$m+"`r`n")) } }catch{} }
Trace 'client start'
# #7215: the owner's stop reaches this command through a public, per-dispatch-token
# read, polled every few seconds while we wait. The PC's MeshAgent console lane echoes
# input instead of running it, so the executor's taskkill never fires (R4 #7188 wires
# the process lane); this is how a stop ends a user-mode command that has left the
# queue. Empty url disables it. Any request failure is swallowed and the wait
# continues - a check that cannot be read never cuts a healthy long command.
$__cancelUrl='@@CANCEL_URL@@'
$__dispatchId='@@DISPATCH_ID@@'
$__cancelToken='@@CANCEL_TOKEN@@'
$__nextCancel=0
$__slice=2500
function CancelCheck(){
@@CONTROL_CANCEL@@
  if(-not $__cancelUrl){ return $false }
  $tc=[Environment]::TickCount
  if($tc -lt $script:__nextCancel){ return $false }
  $script:__nextCancel=$tc+3000
  try {
    $__cb=@{dispatch_id=$__dispatchId; token=$__cancelToken} | ConvertTo-Json -Compress
    $__cr=Invoke-RestMethod -Method Post -Uri $__cancelUrl -Body $__cb -ContentType 'application/json' -TimeoutSec 3
    if($__cr.cancelled -eq $true){ return $true }
  } catch {}
  return $false
}
$mat=[Convert]::FromBase64String('@@MAT_B64@@')
$reqB64='@@REQ_B64@@'
# #7182b: never 'exit' from this client. The SYSTEM lane runs it inside
# ``& { <client> } 2>&1 | Out-String`` and prints the reply envelope and the
# ``__PADIEM_EXIT__`` sentinel only AFTER that block returns; an 'exit' ends
# PowerShell first, so the transcript carried no sentinel at all and every
# user-mode command - a success as much as a refusal - was read back as
# 'no reply'. Fail therefore throws a code-prefixed message. The client puts
# the answer on the pipeline and returns to the wrapper.
function Fail($code,$msg){ throw [string]($code+': '+$msg) }
# #7184c: a wait that ran out says which bound ran out, so the executor's reply
# names the actual stop instead of a generic read timeout.
function Timeout(){
  if($__firstBy -gt 0 -and [Environment]::TickCount -ge $__firstBy){ throw 'user_helper_timeout: first-frame deadline expired' }
  if($__deadline -gt 0 -and [Environment]::TickCount -ge $__deadline){ throw 'user_helper_timeout: overall deadline expired' }
  throw 'user_helper_timeout: frame read deadline expired'
}
@@PIPE_GUARD@@
try {@@ARGUMENTS_SOURCE@@
  $deviceId=$null
  if($arg -match '--device-id\s+"([^"]+)"'){ $deviceId=$Matches[1] }
  elseif($arg -match "--device-id\s+'([^']+)'"){ $deviceId=$Matches[1] }
  elseif($arg -match '--device-id\s+([^\s]+)'){ $deviceId=$Matches[1] }
  if(-not $deviceId){ Fail 'user_session_unavailable' 'helper device id is not configured' }
  if($deviceId -notmatch '^[A-Za-z0-9_.$:@+\-]{1,256}$'){ Fail 'user_session_unavailable' 'helper device id is not valid' }
  $sha=[System.Security.Cryptography.SHA256]::Create()
  $digest=-join ($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($deviceId)) | ForEach-Object { $_.ToString('x2') })
  $pipeName='padiem-user-helper-dev_'+$digest.Substring(0,32)
  $pipePath='\\.\pipe\'+$pipeName
  Trace 'device id ok, pipe computed'
  $secretFile=$null
  if($arg -match '--secret-file\s+"([^"]+)"'){ $secretFile=$Matches[1] }
  elseif($arg -match "--secret-file\s+'([^']+)'"){ $secretFile=$Matches[1] }
  elseif($arg -match '--secret-file\s+([^\s]+)'){ $secretFile=$Matches[1] }
  if(-not $secretFile){ Fail 'user_session_unavailable' 'helper secret file is not configured' }
@@SECRET_GUARD@@
  $raw=[System.IO.File]::ReadAllBytes($secretFile)
  $secretText=[System.Text.Encoding]::UTF8.GetString($raw).Trim()
  $secret=[System.Text.Encoding]::UTF8.GetBytes($secretText)
  if($secret.Length -eq 0){ Fail 'user_session_unavailable' 'helper secret is unavailable' }
  $hmac=New-Object System.Security.Cryptography.HMACSHA256 -ArgumentList (,$secret)
  $nonce=-join ($hmac.ComputeHash($mat) | ForEach-Object { $_.ToString('x2') })
  $req=[System.Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($reqB64)) | ConvertFrom-Json
  $req | Add-Member -NotePropertyName nonce -NotePropertyValue $nonce -Force
@@CONTROL_BEGIN@@
  $body=[System.Text.Encoding]::UTF8.GetBytes(($req | ConvertTo-Json -Compress -Depth 5))
  $len=[System.BitConverter]::GetBytes([int]$body.Length); [Array]::Reverse($len)
  $client=New-Object System.IO.Pipes.NamedPipeClientStream('.',$pipeName,[System.IO.Pipes.PipeDirection]::InOut,[System.IO.Pipes.PipeOptions]::None,[System.Security.Principal.TokenImpersonationLevel]::Identification)
  # #7106: every pipe step is bounded. Connect 5s, each write 5s, each frame
  # 15s. A helper that accepted and then died fails here instead of holding
  # the executor's single dispatch loop open forever. The 15s read window is
  # per frame, not a command deadline: while a stage-2 command runs the helper
  # sends a heartbeat every 5s, so a long command keeps its lane.
  $client.Connect(5000)
  Trace 'pipe connected'
@@PIPE_SERVER_CHECK@@
  # #7184c: the wait for the helper's FIRST frame is a communication wait and is
  # bounded (30s default, PADIEM_MESH_USER_HELPER_FIRST_FRAME_SECONDS). After
  # that frame the wait is the work itself: the helper heartbeats while the user
  # child runs, and the owner ends that through pc_shell_stop.
  # #7196: an overall backstop (PADIEM_MESH_USER_HELPER_REPLY_SECONDS, default
  # max(180, timeout+120), <0 disables) also bounds the whole wait, so a helper
  # that accepts and then neither finishes nor drops cannot hold forever.
  $__firstFrame=30; try{ $__v=[int]$env:PADIEM_MESH_USER_HELPER_FIRST_FRAME_SECONDS; if($__v -gt 0){ $__firstFrame=$__v } }catch{}
  # #7196: the overall backstop defaults to max(180, timeout+120) (baked below).
  # The operator switch overrides it: a positive value sets the seconds, a negative
  # value turns the backstop off. The request timeout is never the deadline itself.
  $__overall=@@OVERALL_SECONDS@@
  try{ $__cap=[int]$env:PADIEM_MESH_USER_HELPER_REPLY_SECONDS; if($__cap -gt 0){ $__overall=$__cap } elseif($__cap -lt 0){ $__overall=0 } }catch{}
  $__firstBy=[Environment]::TickCount + ($__firstFrame*1000)
  $__deadline=0
  $__queuedSeen=$false
  if($__overall -gt 0){ $__deadline=[Environment]::TickCount + ($__overall*1000) }
@@CONTROL_SENT@@
  $w=$client.WriteAsync($len,0,4); if(-not $w.Wait(5000)){ throw 'helper write timeout' }
  $w=$client.WriteAsync($body,0,$body.Length); if(-not $w.Wait(5000)){ throw 'helper write timeout' }
  $client.Flush()
  Trace 'request sent'
  # #7107: the helper streams stdout/stderr as chunks. Accumulate them in
  # memory and emit one reply object; there is no 256 KiB cut and no fixed
  # command deadline. The 15s read window is per frame, and a 5s heartbeat
  # keeps a healthy long command alive.
  $stdout=New-Object System.Collections.Generic.List[byte]
  $stderr=New-Object System.Collections.Generic.List[byte]
  $__got=0
  while($true){
    if($__firstBy -gt 0 -and [Environment]::TickCount -gt $__firstBy){ throw 'user_helper_timeout: first-frame deadline expired' }
    if($__deadline -gt 0 -and [Environment]::TickCount -gt $__deadline){ throw 'user_helper_timeout: overall deadline expired' }
    # A frame window may be shorter than 15s, never longer than the bound that
    # contains it: a 15s read would otherwise swallow a 3s first-frame bound.
    $__wait=15000
    if($__firstBy -gt 0){ $__left=$__firstBy-[Environment]::TickCount; if($__left -lt $__wait){ $__wait=$__left } }
    if($__deadline -gt 0){ $__left=$__deadline-[Environment]::TickCount; if($__left -lt $__wait){ $__wait=$__left } }
    if($__wait -lt 1){ $__wait=1 }
    $hdr=New-Object byte[] 4; $read=0
    while($read -lt 4){
      $t=$client.ReadAsync($hdr,$read,4-$read); $__by=[Environment]::TickCount+$__wait
      while(-not $t.Wait($__slice)){ if([Environment]::TickCount -ge $__by){ Timeout }; if(CancelCheck){ throw 'padiem_cancelled' } }
      $n=$t.Result; if($n -le 0){ throw 'short header' }; $read+=$n
    }
    [Array]::Reverse($hdr); $rlen=[System.BitConverter]::ToInt32($hdr,0)
    if($rlen -lt 0 -or $rlen -gt 2097152){ throw 'bad frame length' }
    $rbody=New-Object byte[] $rlen; $read=0
    while($read -lt $rlen){
      $t=$client.ReadAsync($rbody,$read,$rlen-$read); $__by=[Environment]::TickCount+$__wait
      while(-not $t.Wait($__slice)){ if([Environment]::TickCount -ge $__by){ Timeout }; if(CancelCheck){ throw 'padiem_cancelled' } }
      $n=$t.Result; if($n -le 0){ throw 'short body' }; $read+=$n
    }
    $text=[System.Text.Encoding]::UTF8.GetString($rbody)
    $frame=$text | ConvertFrom-Json; $__firstBy=0
@@CONTROL_FRAME@@
@@TRANSPORT_HEARTBEAT@@
    # A helper that is busy with another command says "running, queued" while it
    # waits. That wait belongs to the line, not to this command: the overall backstop
    # is paused and starts again with the first frame of the real run.
    if($frame.status -eq 'running' -and $frame.queued -eq $true){ $__deadline=0; $__queuedSeen=$true; continue }
    if($__queuedSeen){ $__queuedSeen=$false; if($__overall -gt 0){ $__deadline=[Environment]::TickCount + ($__overall*1000) } }
    if($frame.status -eq 'started' -or $frame.status -eq 'running'){ continue }
    if($frame.status -eq 'stdout'){
      $__b=[byte[]][Convert]::FromBase64String([string]$frame.data_b64)
      $stdout.AddRange($__b)
      # #74: the one reply is printed after the last frame, so a read of the running job found nothing.
      # Inside a job folder (the worker's partial.bin is there) the bytes are also spooled to running.bin
      # as they arrive; the page script serves it while it exists. A re-attach replays the frames from
      # the start, so only bytes past the end of the file are written. A spool that fails is switched
      # off for good: it never touches the command or its reply.
      if(-not $__spoolOff){
        try {
          if($null -eq $__live){
            if(-not [IO.File]::Exists((Join-Path $PSScriptRoot 'partial.bin'))){ throw 'not a job folder' }
            $__live=[IO.File]::Open((Join-Path $PSScriptRoot 'running.bin'),'Create','Write','ReadWrite')
          }
          if($__got+$__b.Length -gt $__live.Length){
            $__from=[int][Math]::Max(0,$__live.Length-$__got)
            $__live.Write($__b,$__from,$__b.Length-$__from); $__live.Flush()
          }
        } catch { $__spoolOff=$true; try { $__live.Dispose() } catch {}; $__live=$null }
      }
      $__got+=$__b.Length
      continue
    }
    if($frame.status -eq 'stderr'){
      $stderr.AddRange([byte[]][Convert]::FromBase64String([string]$frame.data_b64)); continue
    }
    $__finalOut=[string]$frame.stdout_b64; $__finalErr=[string]$frame.stderr_b64
    if($stdout.Count -eq 0 -and $__finalOut){ $stdout.AddRange([byte[]][Convert]::FromBase64String($__finalOut)) }
    if($stderr.Count -eq 0 -and $__finalErr){ $stderr.AddRange([byte[]][Convert]::FromBase64String($__finalErr)) }
    $reply=[ordered]@{
      request_id=$frame.request_id; status=$frame.status; exit_code=$frame.exit_code;
      stdout_b64=[Convert]::ToBase64String($stdout.ToArray());
      stderr_b64=[Convert]::ToBase64String($stderr.ToArray());
      truncated=$false; error_code=$frame.error_code; duration_ms=$frame.duration_ms
    }
@@CONTROL_FINAL@@
    Trace 'reply_received'
    try { $__live.Dispose() } catch {}
    $client.Dispose()
    Write-Output ($reply | ConvertTo-Json -Compress)
    [Console]::Out.Flush()
    return
  }
@@CONTROL_RECOVER@@
} catch {
  try { $client.Dispose() } catch {}
  try { $__live.Dispose() } catch {}
  [Console]::Out.Flush()
  $detail=[string]$_.Exception.Message
  if($detail -eq 'padiem_cancelled'){
    # #7215: the owner stopped this dispatch. The pipe is now closed, so the helper
    # ends the legacy user child; we return a cancelled reply, which the
    # executor maps to a stop and the console then exits, freeing the agent slot.
    Trace 'cancelled by owner'
    $__cid=''; try { $__cid=[string]$req.request_id } catch {}
    Write-Output (@{request_id=$__cid; status='cancelled'} | ConvertTo-Json -Compress)
    return
  }
  if($req.shell -eq 'session' -or $detail -notmatch '^[a-z_]+: '){ $detail='user_session_unavailable: helper pipe is not available' }
  Trace 'transport_failed'
  Write-Output $detail
  return
}
""".strip()
