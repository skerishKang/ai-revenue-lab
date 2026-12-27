"""Run one background shell on the PC and use its console for short exchanges."""

from __future__ import annotations

import base64
from dataclasses import replace
import gzip
import hashlib
import re
import secrets
import time

from padiem_ai_core.pc_detached_page import (  # noqa: F401 - re-exported for callers and tests
    PAGE_MAX_BYTES,
    PART_PREFIX as _PART_PREFIX,
    parse_detached_output_page,
)
from .local_agent_meshcentral_command_port import (
    ENVELOPE_PREFIX,
    MeshCentralCommandOutcome,
    _envelope_tag,
    _wrap,
    parse_transcript,
)
from .local_agent_mesh_carried_look import WatchedJob, with_look
from .local_agent_mesh_console_minute import console_exchange
from .local_agent_meshcentral_dispatch_job import checked_dispatch_id, dispatch_job_stop_ps
from .local_agent_meshcentral_stop import MeshCentralCommandRefused
from .local_agent_meshcentral_system_shell import (
    LAUNCH_RECEIPT_CHECK,
    SystemShellLease,
    protected_launch_directory,
    protected_observation,
    protected_worker,
)
from .local_agent_output_page_envelope import value_chars
from .local_agent_pc_job_folder_retention import retention_days as job_folder_days, sweep_script

POLL_INTERVAL_SECONDS = 2
STATUS_EXCHANGE_TIMEOUT_SECONDS = 12  # tier-limit-keep: 4 PC 콘솔을 점유하는 상태 확인과 중지 교환만 제한
STATUS_NO_REPLY_SECONDS = 5 * 60  # tier-limit-keep: 4 무응답 PC에 콘솔 교환을 반복하는 시간 상한
# How long a launch waits for a task that is already short before it answers. Long tasks
# pay this once, before the console is handed on.
LAUNCH_GRACE_MS = 1500  # tier-limit-keep: 4 PC 쪽 대기 상한(요금 등급 값이 아니라 장치의 프로세스 대기 시간)
_STATE_PREFIX = b"PADIEM_DETACHED:"
_ENDED = (_STATE_PREFIX + b"finished", _STATE_PREFIX + b"stopped")

_FILES = r"""
$base=[Environment]::GetFolderPath([Environment+SpecialFolder]::LocalApplicationData)
if(-not $base){throw 'detached job storage unavailable'}
$dir=Join-Path $base 'Padiem-Shell-@@ID@@'
$existing=Get-Item -LiteralPath $dir -Force -ErrorAction SilentlyContinue
if($existing -and (-not $existing.PSIsContainer -or
    ($existing.Attributes -band [IO.FileAttributes]::ReparsePoint))){throw 'invalid detached job storage'}
$receipt=Join-Path $dir 'process.json'
$stdout=Join-Path $dir 'stdout.txt'
"""

_USER_DIRECTORY = r"""
if(Test-Path -LiteralPath $receipt){
  'PADIEM_DETACHED:started'; return
}
[void][IO.Directory]::CreateDirectory($dir)
"""
_USER_RECEIPT = r"""
  $stamp=$child.StartTime.ToFileTimeUtc()
  $data=@{pid=$child.Id;created=$stamp} | ConvertTo-Json -Compress
  $temporary=Join-Path $dir 'process.tmp'
  [IO.File]::WriteAllText($temporary,$data)
  [IO.File]::Move($temporary,$receipt)
"""

_START = r"""
$ErrorActionPreference='Stop'
@@DIRECTORY@@
$claim=Join-Path $dir 'launch'
try {
  $reservation=[IO.File]::Open($claim,'CreateNew','Write','None')
  $reservation.Dispose()
} catch [IO.IOException] {
  'PADIEM_DETACHED:unknown'; return
}
$worker=Join-Path $dir 'worker.ps1'
$zip=[IO.MemoryStream]::new([Convert]::FromBase64String('@@BODY@@'))
$gzip=[IO.Compression.GZipStream]::new($zip,[IO.Compression.CompressionMode]::Decompress)
$file=[IO.File]::Open($worker,'CreateNew','Write','None')
try { $gzip.CopyTo($file) } finally { $file.Dispose(); $gzip.Dispose(); $zip.Dispose() }
$child=Start-Process -FilePath (Join-Path $PSHOME 'powershell.exe') -WindowStyle Hidden -PassThru -ArgumentList @(
  '-NoProfile','-NonInteractive','-ExecutionPolicy','Bypass','-File',('"'+$worker+'"')
)
$exited=$false
try {
  @@RECEIPT@@
  @@SWEEP@@
  # A short task usually ends inside this grace. Its answer then comes back in
  # this same exchange, so the console is never handed on for it.
  $exited=$child.WaitForExit(@@GRACE_MS@@)
} finally { $child.Dispose() }
@@CHECK@@
if($exited){
  'PADIEM_DETACHED:finished'
  if(Test-Path -LiteralPath $stdout){ [IO.File]::ReadAllText($stdout,[Text.Encoding]::UTF8) }
  return
}
'PADIEM_DETACHED:started'
"""

_OBSERVE = r"""
if(-not (Test-Path -LiteralPath $receipt)){
  'PADIEM_DETACHED:missing'; return
}
try {
  $record=Get-Content -LiteralPath $receipt -Raw -ErrorAction Stop | ConvertFrom-Json -ErrorAction Stop
  if ([int]$record.pid -le 0 -or [int64]$record.created -le 0) { throw 'invalid receipt' }
  @@SCOPE@@
  $child=Get-Process -Id ([int]$record.pid) -ErrorAction SilentlyContinue
  $running=$child -and $child.StartTime.ToFileTimeUtc() -eq [int64]$record.created
} catch { 'PADIEM_DETACHED:unknown'; return }
if($running){
  @@STOP@@
  'PADIEM_DETACHED:running'; return
}
$stopped=Join-Path $dir 'stopped'
@@EXPIRED@@
if(Test-Path -LiteralPath $stopped){ 'PADIEM_DETACHED:stopped' }
else { 'PADIEM_DETACHED:finished' }
if(Test-Path -LiteralPath $stdout){ [IO.File]::ReadAllText($stdout,[Text.Encoding]::UTF8) }
"""

_STOP = r"""
  @@STOP_JOB@@
  $ended=$__padiem_jobended
  if(-not $ended){
    $same=Get-Process -Id ([int]$record.pid) -ErrorAction SilentlyContinue
    if($same -and $same.StartTime.ToFileTimeUtc() -eq [int64]$record.created){
      & (Join-Path $env:SystemRoot 'System32\taskkill.exe') /PID $same.Id /T /F | Out-Null
      $ended=($LASTEXITCODE -eq 0)
    }
  }
  if($ended -and $child.WaitForExit(1000)){
    [IO.File]::WriteAllText((Join-Path $dir 'stopped'),'')
    'PADIEM_DETACHED:stopped'
    if(Test-Path -LiteralPath $stdout){ [IO.File]::ReadAllText($stdout,[Text.Encoding]::UTF8) }
    return
  }
"""


def detached_envelope_tag(dispatch_id: str, nonce: str) -> str:
    token = hashlib.sha256(("detached:" + nonce).encode("utf-8")).hexdigest()[:32]
    return _envelope_tag(dispatch_id, token)


def detached_launch_script(
    command: str, dispatch_id: str, *, envelope_tag: str, host_tag=None, retention_days=None,
    system_lease: SystemShellLease | None = None,
) -> str:
    """The script that starts one job. ``retention_days`` (None: off) also removes this lane's old, ended job
    folders on the PC, see local_agent_pc_job_folder_retention; None leaves the script as it always was."""
    job = checked_dispatch_id(dispatch_id)
    # ShellExecute launches with its own handles. The worker writes its own
    # transcript, so the launch console has no redirected pipe to wait for.
    # Stream each completed PowerShell output record to a durable, flushed file
    # while the detached worker is still running. The old final envelope is kept
    # until the server-side byte-cursor consumer is integrated separately.
    stream_command = (
        "$__partial=[IO.File]::Open((Join-Path $PSScriptRoot 'partial.bin'),"
        "'CreateNew','Write','ReadWrite');"
        "$__writer=[IO.StreamWriter]::new($__partial,[Text.UTF8Encoding]::new($false));"
        "try { & { " + command + " } 2>&1 | Out-String -Stream | ForEach-Object {"
        "$__writer.WriteLine([string]$_);$__writer.Flush()"
        "} } catch { $__writer.WriteLine(($_ | Out-String));$__writer.Flush() }"
        "finally { $__writer.Dispose() }"
    )
    # SYSTEM's supervisor owns the Windows job. The inner worker only writes
    # the same output envelope and never drops the supervisor's kill-on-close.
    wrapped = _wrap(stream_command, job if system_lease is None else None, host_tag, envelope_tag=envelope_tag)
    marker = ENVELOPE_PREFIX + envelope_tag + ":"
    worker = "$__detachedResult=(& {\n" + wrapped + "\n} | Out-String)\n" + (
        "$__partialBytes=[IO.File]::ReadAllBytes((Join-Path $PSScriptRoot 'partial.bin'))\n"
        "$__detachedResult=$__detachedResult.Replace("
        + repr(marker) + "," + repr(marker)
        + "+[Convert]::ToBase64String($__partialBytes))\n"
    ) + r"""
$temporary=Join-Path $PSScriptRoot 'output.tmp'
[IO.File]::WriteAllText($temporary,$__detachedResult,[Text.UTF8Encoding]::new($false))
[IO.File]::Move($temporary,(Join-Path $PSScriptRoot 'stdout.txt'))
"""
    directory, receipt, check = _USER_DIRECTORY, _USER_RECEIPT, ""
    if system_lease is not None:
        directory, receipt, check = protected_launch_directory(system_lease), "", LAUNCH_RECEIPT_CHECK
        worker = protected_worker(job, worker, system_lease, poll_seconds=POLL_INTERVAL_SECONDS)
    payload = base64.b64encode(gzip.compress(worker.encode("utf-8-sig"), mtime=0)).decode("ascii")
    return _FILES.replace("@@ID@@", job) + (
        _START.replace("@@BODY@@", payload).replace("@@GRACE_MS@@", str(int(LAUNCH_GRACE_MS)))
        .replace("@@SWEEP@@", sweep_script(retention_days))
        .replace("@@DIRECTORY@@", directory).replace("@@RECEIPT@@", receipt).replace("@@CHECK@@", check)
    )


def detached_status_script(
    dispatch_id: str, *, stop: bool = False, system_lease: SystemShellLease | None = None, carried: bool = False,
) -> str:
    """The script that looks at one job. ``carried``: at the end of another command's launch, where an
    ended job's output comes along only when it fits in one output page (local_agent_mesh_carried_look)."""
    job = checked_dispatch_id(dispatch_id)
    files = _FILES.replace("@@ID@@", job)
    scope, expired = "", ""
    if system_lease is not None:
        scope, control = protected_observation(system_lease, stop=stop)
        expired = ("if([IO.File]::Exists($stopped) -and [IO.File]::ReadAllText($stopped) -ceq 'lease_expired')"
                   "{ 'PADIEM_DETACHED:expired'; return }")
    else:
        control = _STOP.replace("@@STOP_JOB@@", dispatch_job_stop_ps(job)) if stop else ""
    observe = _OBSERVE.replace("@@STOP@@", control).replace("@@SCOPE@@", scope).replace("@@EXPIRED@@", expired)
    if carried:
        head, ended, read = observe.rpartition("if(Test-Path -LiteralPath $stdout){")
        observe = head + "if((Test-Path -LiteralPath $stdout) -and [IO.FileInfo]::new($stdout).Length -le " + str(
            PAGE_MAX_BYTES) + "){" + read
    return "try {\n" + files + "} catch { 'PADIEM_DETACHED:unknown'; return }\n" + observe


_ENVELOPE_PROBE = r"""  # The PC helper's reply is one JSON text; the executor cuts pages from its unwrapped output, which is
  # what the finished job's output is made of. A reply that fits in one exchange is handed over whole.
  # Of a larger one only the asked characters of the stdout_b64 value go, with the reply around it:
  # output byte n is in character n/3*4 of the value. local_agent_output_page_envelope reads both lines.
  $head=[byte[]]::new(14)
  $seen=$stream.Read($head,0,14)
  if($seen -eq 14 -and [Text.Encoding]::ASCII.GetString($head) -eq '{"request_id":'){
    $take=[int][Math]::Min([int64]@@WHOLE@@,$total)
    $whole=[byte[]]::new($take)
    [void]$stream.Seek(0,'Begin')
    $got=$stream.Read($whole,0,$take)
    $key=[Text.Encoding]::ASCII.GetString($whole,0,$got).IndexOf('"stdout_b64":"',[StringComparison]::Ordinal)
    if($got -ge $total -or $key -lt 0){
      Write-Output ('PADIEM_DETACHED_ENVELOPE:'+ [string]$total + ':' + [Convert]::ToBase64String($whole,0,$got)); return
    }
    $value=[int64]$key+14
    $before=[Convert]::ToBase64String($whole,0,[int]$value)
    # The value is Base64, so its first quote closes it. Before that quote is written the value is open.
    $end=[int64]-1; $at=$value
    [void]$stream.Seek($value,'Begin')
    while($end -lt 0 -and $at -lt $total){
      $n=$stream.Read($whole,0,[int][Math]::Min([int64]$take,$total-$at))
      if($n -le 0){ break }
      $i=[Array]::IndexOf($whole,[byte]34,0,$n)
      if($i -ge 0){ $end=$at+$i } else { $at+=$n }
    }
    if($end -ge 0){ $chars=$end-$value } else { $chars=$total-$value }
    $upto=[Math]::Min([int64]@@UPTO@@,$chars); $piece=''
    if(@@FROM@@ -lt $upto){
      $cut=[byte[]]::new([int]($upto-@@FROM@@))
      [void]$stream.Seek($value+@@FROM@@,'Begin')
      $n=$stream.Read($cut,0,$cut.Length)
      $piece=[Text.Encoding]::ASCII.GetString($cut,0,$n)
    }
    $full=$chars-($chars%4); $last=''
    if($full -ge 4){
      [void]$stream.Seek($value+$full-4,'Begin')
      $n=$stream.Read($head,0,4)
      $last=[Text.Encoding]::ASCII.GetString($head,0,$n)
    }
    $rest=''
    if($end -ge 0 -and ($total-$end) -le @@WHOLE@@){
      $tail=[byte[]]::new([int]($total-$end))
      [void]$stream.Seek($end,'Begin')
      $n=$stream.Read($tail,0,$tail.Length)
      $rest=[Convert]::ToBase64String($tail,0,$n)
    }
    Write-Output ('PADIEM_DETACHED_ENVELOPE_RANGE:'+ [string]$chars + ':' + [string][int]($end -ge 0) + ':' + $before + ':' + $last + ':' + $piece + ':' + $rest); return
  }"""


def detached_output_page_script(dispatch_id: str, offset: int, length: int = 32768, *, probe: bool = True) -> str:
    """Read a bounded byte range while the detached worker is still writing.

    The committed byte count is taken from the file handle opened with
    FileShare.ReadWrite. Offsets are raw UTF-8 bytes, never text positions.

    #74: a job run through the PC helper leaves its reply in partial.bin only when the helper has
    answered, so the client also spools the child's stdout to running.bin as it arrives. While that file
    exists the page is cut from it as plain output (the bytes of the finished output, so offset and
    committed mean the same before and after the job ends) and the reply probe is not applied to it.
    """
    job = checked_dispatch_id(dispatch_id)
    if type(offset) is not int or offset < 0:
        raise ValueError("detached byte offset must be nonnegative")
    if type(length) is not int or not 1 <= length <= 65536:  # tier-limit-keep: 3 받는 쪽 한계(이어 읽기)
        raise ValueError("detached page must fit one transport exchange")
    script = r"""
$pos=@@OFFSET@@
$cap=@@LENGTH@@
$part=Join-Path $dir 'partial.bin'
$live=Join-Path $dir 'running.bin'
$raw=$false
if(Test-Path -LiteralPath $live){ $part=$live; $raw=$true }
if(-not (Test-Path -LiteralPath $part)){
  Write-Output ('PADIEM_DETACHED_PART:'+ [string]$pos + ':0:'); return
}
$stream=[IO.File]::Open($part,'Open','Read','ReadWrite')
try {
  $total=$stream.Length
  if(-not $raw){
@@ENVELOPE@@
  }
  if($pos -gt $total){ Write-Output 'PADIEM_DETACHED_PART_GAP'; return }
  $count=[int][Math]::Min([int64]$cap,($total-$pos))
  $bytes=[byte[]]::new($count)
  [void]$stream.Seek($pos,'Begin')
  $actual=$stream.Read($bytes,0,$count)
  Write-Output ('PADIEM_DETACHED_PART:'+ [string]$pos + ':' + [string]$total + ':' + [Convert]::ToBase64String($bytes,0,$actual))
} finally { $stream.Dispose() }
"""
    first, upto = value_chars(offset, length)
    envelope = (_ENVELOPE_PROBE.replace("@@WHOLE@@", str(PAGE_MAX_BYTES))
                .replace("@@FROM@@", str(first)).replace("@@UPTO@@", str(upto)))
    return (_FILES.replace("@@ID@@", job)
            + script.replace("@@OFFSET@@", str(offset)).replace("@@LENGTH@@", str(length))
            .replace("@@ENVELOPE@@", envelope if probe else ""))


def _observed(outcome: MeshCentralCommandOutcome) -> tuple[bytes, bytes]:
    if outcome.termination not in ("exited", "no_exit_code"):
        return b"", b""
    first, _, transcript = outcome.output.partition(b"\n")
    if not first.startswith(_STATE_PREFIX):
        return b"", b""
    return first[len(_STATE_PREFIX):].rstrip(b"\r"), transcript


_CONSOLE_WRAP = rb"(?:\r\n)?"


def _loose(literal: bytes) -> bytes:
    """A pattern for the literal that also matches when the PC console wrapped the line between bytes."""
    return b"".join(re.escape(bytes([byte])) + _CONSOLE_WRAP for byte in literal)


# (phrase before the path, word for the line, word for the column) as the PC's PowerShell writes them.
_LOCATION_STYLES = (
    ("위치 ", "줄:", " 문자:"),
    ("At ", "line:", " char:"),
)


def _without_worker_location(output: bytes, job: str) -> bytes:
    """Keep the PC's own work-file path out of an answer.

    The task runs from a worker script in its job folder, so a PowerShell error
    names that file, and the console wraps the long line. The synchronous path
    names only the line, in the same wording, so the same shape is kept here:
    the location becomes "<phrase> <line word>N <column word>M" with no file.
    The error text itself is left as it was.
    """
    folder = _loose(b"Padiem-Shell-" + job.encode("ascii"))
    result = output
    for lead, line_word, column_word in _LOCATION_STYLES:
        located = re.compile(
            _loose(lead.encode("utf-8"))
            + rb"[A-Za-z]:\\(?:[^\r\n]|\r\n)*?" + folder
            + rb"(?:[^\r\n]|\r\n)*?" + _loose(b"\\worker.ps1") + rb":"
            + rb"((?:\d" + _CONSOLE_WRAP + rb")*\d)"
            + _loose(column_word.encode("utf-8"))
            + rb"((?:\d" + _CONSOLE_WRAP + rb")*\d)"
        )

        def canonical(match, lead=lead, line_word=line_word, column_word=column_word):
            line, column = (value.replace(b"\r\n", b"") for value in match.group(1, 2))
            return (lead + line_word).encode("utf-8") + line + column_word.encode("utf-8") + column

        result = located.sub(canonical, result)
    leftover = re.compile(rb"[A-Za-z]:\\(?:[^\r\n]|\r\n)*?" + folder + rb"(?:\\[^\r\n ]*)?")
    return leftover.sub(b"", result)


def _brought_the_ending(outcome) -> bool:
    """True when a status answer says the task ended; its output comes in that same answer."""
    output = getattr(outcome, "output", None)
    return (getattr(outcome, "termination", None) in ("exited", "no_exit_code")
            and isinstance(output, (bytes, bytearray)) and output.startswith(_ENDED))


def run_detached_shell(
    port, *, node_ref, dispatch_id, nonce, command, console_lock, on_started,
    cancel_probe, phase_observer, keep_dispatch_ids=(), user_mode=False,
    system_lease: SystemShellLease | None = None, reconnect=False,
) -> MeshCentralCommandOutcome:
    """Use the console to start or inspect the process, with no execution deadline."""
    tag = detached_envelope_tag(dispatch_id, nonce)
    job = checked_dispatch_id(dispatch_id)
    if not reconnect and cancel_probe():
        return MeshCentralCommandOutcome("cancelled", None, b"")
    if system_lease is not None and not reconnect:
        system_lease.refresh()
        if not system_lease.live:
            return MeshCentralCommandOutcome("not_executed", None, b"")

    def exchange(script, kind, *, timeout_seconds=None, **options):
        # ``kind`` and ``seen`` only feed the console minute line; the exchange is unchanged.
        with console_exchange(kind, node_ref, user_mode) as seen:
            outcome = port.run_command(
                node_ref=node_ref, command=script, timeout_seconds=timeout_seconds,
                phase_observer=phase_observer, keep_dispatch_ids=keep_dispatch_ids, **options,
            )
            if kind == "status" and _brought_the_ending(outcome):
                seen.kind = "output"
            return outcome

    def launched_with_look(script, **options):
        # The look is chosen when the turn has come, so it is of a job that still runs.
        with console_lock:
            script, take = with_look(port, node_ref, script)
            outcome = exchange(script, "start", **options)
            return outcome if take is None else replace(outcome, output=take(outcome.output))

    started, launched = b"", b""
    if not reconnect:
        launch = detached_launch_script(
            command, dispatch_id, envelope_tag=tag, host_tag=getattr(port, "_host_tag", None),
            retention_days=job_folder_days(), system_lease=system_lease,
        )
        try:
            start_options = ({"timeout_seconds": STATUS_EXCHANGE_TIMEOUT_SECONDS, "reap_idle_on_timeout": False}
                             if system_lease is not None else {})
            started, launched = _observed(launched_with_look(
                launch, deliver_as_file=True, dispatch_id="dsp_" + secrets.token_hex(16), **start_options,
            ))
        except MeshCentralCommandRefused:
            pass
    if started == b"finished":
        # The task ended inside the launch exchange: its answer is already here,
        # and the console was never released, so there is nothing to hand back.
        termination, code, output = parse_transcript(launched, tag)
        return MeshCentralCommandOutcome(termination, code, _without_worker_location(output, job))
    with WatchedJob(port, node_ref, lambda: detached_status_script(
            dispatch_id, system_lease=system_lease, carried=True)) as watched:
        return _watch(
            watched, exchange, dispatch_id=dispatch_id, tag=tag, started=started, console_lock=console_lock,
            on_started=on_started, cancel_probe=cancel_probe, system_lease=system_lease)


def _carried_answer(watched, asked, tag):
    """What a launch brought back about this job while its look waited, or None to look for itself.

    Only a running job or a whole ending counts; anything else is asked again, as it always was.
    """
    answer = watched.answer_since(asked)
    if answer is None:
        return None
    state, transcript = _observed(MeshCentralCommandOutcome("exited", 0, answer))
    if state == b"running" or (
            state == b"finished" and parse_transcript(transcript, tag)[0] not in ("no_reply", "bad_reply")):
        return state, transcript
    return None


def _watch(watched, exchange, *, dispatch_id, tag, started, console_lock, on_started, cancel_probe,
           system_lease) -> MeshCentralCommandOutcome:
    """Look at the started job until it has ended, and bring its answer."""
    job = checked_dispatch_id(dispatch_id)
    acknowledged = False
    # Until the first running response, measure from the end of the launch exchange.
    last_reply_at = time.monotonic()
    while True:
        # A transport failure during launch is ambiguous. Inspect the same job
        # instead of issuing the command a second time.
        if started == b"started" and not acknowledged:
            acknowledged = on_started()
        stopping = cancel_probe()
        if system_lease is not None and not stopping:
            system_lease.refresh()
        revoked = system_lease is not None and system_lease.revoked
        control = stopping or revoked
        try:
            script = detached_status_script(dispatch_id, stop=control, system_lease=system_lease)
            asked = time.monotonic()
            with console_lock:
                seen = None if control else _carried_answer(watched, asked, tag)
                if seen is None:
                    seen = _observed(exchange(
                        script, "control" if control else "status",
                        timeout_seconds=STATUS_EXCHANGE_TIMEOUT_SECONDS, reap_idle_on_timeout=False,
                    ))
                    watched.looked_at = time.monotonic()
            state, transcript = seen
        except MeshCentralCommandRefused:
            state, transcript = b"", b""
        if state in (b"finished", b"stopped"):
            termination, code, output = parse_transcript(transcript, tag)
            if state == b"stopped" and termination in ("no_reply", "bad_reply"):
                return MeshCentralCommandOutcome("no_reply" if revoked and not stopping else "cancelled", None, b"")
            return MeshCentralCommandOutcome(termination, code, _without_worker_location(output, job))
        if state in (b"missing", b"expired"):
            return MeshCentralCommandOutcome("no_reply", None, b"")
        if state == b"running":
            started = b"started"
            last_reply_at = time.monotonic()
        elif time.monotonic() - last_reply_at >= STATUS_NO_REPLY_SECONDS:
            return MeshCentralCommandOutcome("no_reply", None, b"")
        time.sleep(POLL_INTERVAL_SECONDS)
