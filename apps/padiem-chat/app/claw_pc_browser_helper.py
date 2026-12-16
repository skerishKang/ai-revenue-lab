"""Bounded stdio for the verified, windowed PC browser helper (#105)."""
from __future__ import annotations

import base64

from padiem_ai_core.powershell_literal import ps_literal

from .claw_pc_browser_broker import BROKER_SOURCE, JOB_SOURCE

# Leave time for the reply within the executor's default step budget.
BROWSER_HELPER_TIMEOUT_MS = 22_000  # tier-limit-keep: 5 one PC browser child deadline
BROWSER_HELPER_REAP_MS = 2_000  # tier-limit-keep: 4 bounded wait after closing the helper Job


def browser_helper_process_ps() -> str:
    """Run inside the dispatch Job; isolate the managed helper launcher for timeout."""
    job_source = " ".join(line.strip() for line in JOB_SOURCE.splitlines())
    encoded = base64.b64encode(BROKER_SOURCE.encode("utf-16-le")).decode("ascii")
    broker_args = "-NoLogo -NoProfile -NonInteractive -EncodedCommand " + encoded
    return (
        "$browserBroker=[Diagnostics.Process]::new();$browserStarted=$false;$browserAssigned=$false;"
        "$browserJob=[IntPtr]::Zero;$browserClock=[Diagnostics.Stopwatch]::StartNew();"
        "$browserRemaining={[int][Math]::Max(0,"
        f"{BROWSER_HELPER_TIMEOUT_MS}-$browserClock.ElapsedMilliseconds)}};"
        "try{"
        "if(-not ('PadiemBrowser105.Lifetime' -as [type])){"
        "Add-Type -TypeDefinition " + ps_literal(job_source) + " -ErrorAction Stop};"
        "$browserJob=[PadiemBrowser105.Lifetime]::Create();"
        "if($browserJob -eq [IntPtr]::Zero){throw 'browser_job_unavailable'};"
        "$info=$browserBroker.StartInfo;$info.FileName=Join-Path ([Environment]::SystemDirectory)"
        " 'WindowsPowerShell/v1.0/powershell.exe' -ErrorAction Stop;"
        "$info.Arguments=" + ps_literal(broker_args) + ";"
        "$info.EnvironmentVariables['PADIEM_BR_HELPER_PATH']=$helperPath;"
        "$info.EnvironmentVariables['PADIEM_BR_MODE']='--pc-browser-child';"
        "$info.UseShellExecute=$false;$info.CreateNoWindow=$true;"
        "$info.RedirectStandardInput=$true;$info.RedirectStandardOutput=$true;$info.RedirectStandardError=$true;"
        "$info.StandardOutputEncoding=[Text.Encoding]::UTF8;"
        "$browserStarted=$browserBroker.Start();if(-not $browserStarted){throw 'start'};"
        "$browserAssigned=[PadiemBrowser105.Lifetime]::AssignProcessToJobObject($browserJob,$browserBroker.Handle);"
        "if(-not $browserAssigned){throw 'browser_job_unavailable'};"
        "$stdout=$browserBroker.StandardOutput.ReadToEndAsync();$stderr=$browserBroker.StandardError.ReadToEndAsync();"
        "$inputPipe=$browserBroker.StandardInput.BaseStream;"
        "$requestBytes=[Text.Encoding]::UTF8.GetBytes(\"PADIEM-PC-BROWSER-START`n\"+$req);"
        # Flush/close can block too, so the wait covers both on a worker task.
        "$write=[PadiemBrowser105.Lifetime]::SendRequestAndClose($inputPipe,$requestBytes);"
        "if(-not $write.Wait((& $browserRemaining))){throw 'browser_child_timeout'};"
        "if(-not $browserBroker.WaitForExit((& $browserRemaining))){throw 'browser_child_timeout'};"
        "if(-not [Threading.Tasks.Task]::WaitAll([Threading.Tasks.Task[]]@($stdout,$stderr),"
        "(& $browserRemaining))){throw 'browser_child_timeout'};"
        "$reply=$stdout.GetAwaiter().GetResult().Trim();"
        "if(-not $reply){throw 'browser_child_no_answer'};"
        # Keep a browser opened on success. Never relax the outer Job here.
        "if($browserBroker.ExitCode -eq 0 -and -not [PadiemBrowser105.Lifetime]::SetKillOnClose($browserJob,$false))"
        "{throw 'browser_job_unavailable'};"
        "$global:LASTEXITCODE=$browserBroker.ExitCode;$reply;"
        "}catch{"
        "$code=$_.Exception.Message;"
        "if($code -cnotin @('browser_job_unavailable','browser_child_timeout','browser_child_no_answer'))"
        "{$code='browser_child_execution_failed'};"
        "$global:LASTEXITCODE=1;@{ok='false';code=$code}|ConvertTo-Json -Compress;"
        "}finally{"
        "if($browserJob -ne [IntPtr]::Zero){[void][PadiemBrowser105.Lifetime]::CloseHandle($browserJob)};"
        # Assignment failure leaves a broker waiting for its permit, not a
        # helper. This fallback targets only the exact started process handle.
        "try{if($browserStarted){if(-not $browserAssigned -and -not $browserBroker.HasExited){$browserBroker.Kill()};"
        f"$null=$browserBroker.WaitForExit({BROWSER_HELPER_REAP_MS})}}}}catch{{}}finally{{$browserBroker.Dispose()}}"
        "}"
    )
