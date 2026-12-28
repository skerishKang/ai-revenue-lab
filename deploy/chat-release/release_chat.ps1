# release_chat.ps1 — one command releases chat.padiem.net end to end.
#
# Topology reference: docs/operations/CHAT_PADIEM_NET_REQUEST_TOPOLOGY_20261108.md
#   static/screen changes deploy ONLY through this script (the front Worker's
#   [assets] + the pages mirror); COM2's deploy_from_main.sh never ships them.
#
# Steps:
#   1. fresh `git fetch origin` (COM1's origin/main goes stale between releases),
#      then -Sha (or the repo's main ref) resolves and is part of main history.
#      The COM1 work folder may sit on any branch: everything below releases
#      the pinned SHA out of git objects, never out of the work folder. The
#      pinned SHA is then verified against COM2's fetched origin/main by
#      ancestry before any deploy step (main moving ahead is fine).
#   2. COM2 (the dep17.sh shape): ssh uploads a small generated sh, which
#      fetches origin inside the OPS checkout, verifies the SHA exists there,
#      then systemd-run --unit=<ts> --collect --quiet -p
#      "WorkingDirectory=$OPS" /bin/bash -c "bash
#      $OPS/deploy/host-com2/deploy_from_main.sh <sha> --apply
#      --ops-checkout $OPS". Poll the journal for COM2_DEPLOY_SUMMARY and
#      require chat:PASS or chat:SKIP (no chat change) and no :FAIL.
#   2b. Resolve the actively served Worker commits and compare their bundle
#       inputs to the pinned SHA. Run only the needed production workflows,
#       private STT/CP grant first and Chat edge next. Verify their results,
#       then check signed-in status and one voice transcription.
#   3. front Worker (padiem-chat-front): node --test, record the previous
#      Version ID (rollback point), npx wrangler deploy --keep-vars — all
#      from the SHA-extracted folder, never from the work folder. The front
#      has no package.json, so nothing is installed: tests run on node
#      builtins and wrangler comes from the npx cache.
#   4. pages mirror (padiem-chat.pages.dev): node build.mjs + wrangler pages
#      deploy, also from the SHA-extracted folder (same no-install rule).
#   5. verify: /health + /privacy 200 on chat.padiem.net, sha256 of
#      chat-transport.js and index.html equal the -Sha static blobs,
#      workers/domains chat.padiem.net -> padiem-chat-front, and the same
#      checks against padiem-chat.pages.dev. STEP 4 also captures the
#      immutable per-deployment host from wrangler's output: its index.html is
#      compared first, so the upload is confirmed without waiting on the
#      production alias. The alias itself is re-checked a few times (5 s
#      apart) and ONLY while an older ?v= still answers — the deployment
#      switch window. A same-version byte difference, a missing stamp or a
#      fetch error fails at once and is never retried away.
#   6. any failure after the front deploy rolls the front back to the
#      recorded Version and prints the summary.
#
# Secrets: this script never prints credential values. CLOUDFLARE_API_TOKEN is
# read from the environment for the read-only domains check; wrangler uses its
# own stored login. COM2 access is key-based (BatchMode, no passwords).
#
# Audit log (#7350): the script writes its own release_<n>.log in the user
# profile directory and owns the number — highest existing release_*.log
# number (.dryrun.log and .failed.log included) + 1; an existing file is
# never overwritten. A dry-run writes release_<n>.dryrun.log (shared number
# sequence) and never trips the 10-minute guard — only release_<n>.log and
# release_<n>.failed.log count there, so the standard “dry-run first, then
# the real deploy” flow never needs -Force. -LogPath overrides and is
# refused when the file already exists. A release log written in the last
# 10 minutes without a terminal marker stops a real run unless -Force
# (a dry-run only warns). Finished logs do not block a retry. The
# Cloudflare account is resolved at start, before any wrangler
# deployments-list call.
#
# The first real run belongs to the CTO; -DryRun prints this plan and runs
# only read-only pre-checks.

[CmdletBinding()]
param(
    # The commit to release. Empty defaults to the repo's main ref
    # (origin/main, else main, else HEAD); step 1 enforces main-history membership.
    [string]$Sha = "",
    # Print the plan and run read-only pre-checks only. Never deploys.
    [switch]$DryRun,
    # Audit log path. Empty: the script picks the user-profile
    # release_<n>.log itself — highest existing release_*.log number
    # (.failed.log included) + 1; an existing file is never overwritten.
    # Given: refused when the file already exists.
    [string]$LogPath = "",
    # Release anyway when a recent release log has no terminal marker
    # (another release may be in progress). A dry-run only warns.
    [switch]$Force,
    # Deploy every step unconditionally. Without -Full the script compares
    # the pinned SHA with the previous completed release's SHA and skips the
    # COM2 deploy unit and the front/pages steps only when the changed paths
    # prove their inputs untouched (see Get-ReleaseSkipPlan). Any doubt —
    # an unreadable previous SHA, a failed diff, an ambiguous path — deploys
    # everything. STEP 5 verification and the post-deploy AI check never skip.
    [switch]$Full
)

$ErrorActionPreference = "Stop"
# PowerShell 5.1: make HTTPS negotiate TLS 1.2 (github.com, api.cloudflare.com).
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.ServicePointManager]::Tls12

$Script:Com2SshTarget = "user@192.168.0.101"
$Script:Com2SshKey = "C:\Users\limone\.ssh\id_rsa"
$Script:Com2OpsCheckout = "/opt/padiem/com2-deploy/ops"
$Script:CloudflareAccountId = "9be14bb7b8974e65d0afba647ab16932"
$Script:FrontWorker = "padiem-chat-front"
$Script:PagesProject = "padiem-chat"
$Script:PagesHost = "https://padiem-chat.pages.dev"
$Script:PublicHost = "https://chat.padiem.net"
$Script:PollMaxRounds = 240  # 60 minutes at PollSeconds; a slow COM2 copy must not end STEP2 early
$Script:PollSeconds = 15
$Script:PollInactiveGraceRounds = 8
#: One journal/state read is a separate ssh process with its own wall clock.
#: A half-open connection or a stuck wsl used to block the whole poll round for
#: minutes (release_392 stalled ~20 minutes on one journal read while the COM2
#: unit had already finished). A timed-out read now drops that round only.
#: 60 s is far above a healthy read (connect timeout 10 s, output < 400 lines).
$Script:Com2PollCallTimeoutSeconds = 60
# Production-alias re-checks: the outgoing pages deployment can answer for a
# short window after `wrangler pages deploy` returns (measured 15-80 s on the
# platform). Six attempts 5 s apart cover most of it; anything longer stays a
# PAGES_VERIFY_FAIL instead of an infinite wait.
$Script:PagesAliasAttempts = 6
$Script:PagesAliasRetrySeconds = 5
# Deployment-host snapshot re-checks: the per-deployment host can still serve
# the outgoing copy for a short propagation window right after the upload
# (release 652: first snapshot check mismatched, a later check matched). The
# exact pinned hash is re-checked every 10 s for at most 3 minutes (19 checks
# = 18 intervals); a hash that still differs stays a PAGES_VERIFY_FAIL.
$Script:PagesSnapshotAttempts = 19  # tier-limit-keep: 3 받는 쪽 한계(CTO 승인) — 10 s x 18 = 3 min 최대 대기
$Script:PagesSnapshotRetrySeconds = 10  # tier-limit-keep: 3 받는 쪽 한계(CTO 승인) — 전파 재확인 간격
# The rollback runs non-interactively and under a bounded wait: a stalled
# rollback API call must not hold STEP 6 open forever. On timeout the release
# records FRONT_ROLLBACK_TIMEOUT and continues; the front then still serves the
# failed deployment, which the summary states explicitly.
$Script:RollbackTimeoutSeconds = 120
# GitHub reads (git fetch here and on the deploy server) that fail for a moment are tried again
# after a growing pause, at most five times. A definite answer stops at once.
$Script:GithubRetryDelays = @(2, 4, 8, 16, 30)

# Every npx call is npx.cmd on purpose: npm ships an npx.ps1 that runs
# Set-StrictMode and re-parses $MyInvocation.Line, re-evaluating the ORIGINAL
# command text in its own scope — any call argument carrying a
# $Script:-qualified variable dies there with "cannot be retrieved"
# (2026-11-10: the pages step and then the rollback both died that way, and a
# bare "npx" on PATH prefers npx.ps1 in pwsh). Pin the npx.cmd APPLICATION by
# full path on Windows; plain npx stays for the Linux CI runner's pwsh.
#
# 2026-11-15 (release_188): the old probe trusted the $env:OS variable and the
# pwsh-only IsWindows flag. A launch environment that strips standard
# variables carries no $env:OS, and IsWindows does not exist on Windows
# PowerShell 5.1, so the probe fell to the else branch, bare "npx" resolved to
# npx.ps1, and STEP 4 died on the $Script:-qualified pages project argument. Detect the host from the .NET
# runtime instead — OSVersion.Platform is set by the runtime itself and reads
# the same under every PowerShell in every environment. The Windows branch
# must resolve a real npx.cmd FILE; anything else stops the release with one
# explicit line before STEP 1 (never a silent fallback onto a re-parsing
# shim). The decision is assigned and printed right after Start-Transcript so
# the audit log carries it.
function Resolve-NpxRunner {
    $isWindowsHost = [System.Environment]::OSVersion.Platform -eq [System.PlatformID]::Win32NT
    if (-not $isWindowsHost) { return "npx" }
    $npxCmd = Get-Command npx.cmd -CommandType Application -ErrorAction SilentlyContinue |
        Select-Object -First 1 -ExpandProperty Source
    if ($npxCmd -and (Test-Path -LiteralPath $npxCmd -PathType Leaf)) { return $npxCmd }
    throw "RELEASE_OS_FAIL: no usable npx.cmd on PATH for the front and pages steps; refusing to run with a re-parsing npx shim"
}

function Get-PinnedWranglerVersion([string]$VersionFile = "") {
    # The version number lives in exactly one file. Every wrangler call in the
    # Chat release path uses this value, independent of the caller's folder or
    # anything installed under the user profile.
    if (-not $VersionFile) { $VersionFile = Join-Path $PSScriptRoot "wrangler-version.txt" }
    if (-not (Test-Path -LiteralPath $VersionFile -PathType Leaf)) {
        throw "WRANGLER_VERSION_FAIL: pinned wrangler version file is missing"
    }
    $value = ([IO.File]::ReadAllText($VersionFile)).Trim()
    if ($value -notmatch '^[0-9]+\.[0-9]+\.[0-9]+$') {
        throw "WRANGLER_VERSION_FAIL: pinned wrangler version is malformed"
    }
    return $value
}

function Invoke-BoundedCapture([string]$FilePath, [string[]]$Arguments, [int]$TimeoutSeconds = 60, [string]$Directory = "") {
    $work = Join-Path ([IO.Path]::GetTempPath()) ("padiem-probe-" + [Guid]::NewGuid().ToString("N").Substring(0, 8))
    New-Item -ItemType Directory -Path $work -Force | Out-Null
    $outPath = Join-Path $work "out.txt"
    $errPath = Join-Path $work "err.txt"
    try {
        $isWindowsHost = [System.Environment]::OSVersion.Platform -eq [System.PlatformID]::Win32NT
        $isBatch = $isWindowsHost -and ($FilePath -match '\.(cmd|bat)$')
        $psi = New-Object System.Diagnostics.ProcessStartInfo
        $useRedirect = $true
        if ($isBatch) {
            $wrapper = Join-Path $work "run.cmd"
            $parts = @($FilePath) + $Arguments
            $quoted = ($parts | ForEach-Object { '"' + ([string]$_ -replace '"', '\"') + '"' }) -join ' '
            $line = $quoted + ' > "' + $outPath + '" 2> "' + $errPath + '"'
            $ansi = [Text.Encoding]::GetEncoding([Globalization.CultureInfo]::CurrentCulture.TextInfo.ANSICodePage)
            [IO.File]::WriteAllText($wrapper, "@echo off`r`n" + $line + "`r`n", $ansi)
            $psi.FileName = $env:ComSpec
            $psi.Arguments = '/d /s /c ""{0}""' -f $wrapper
            $useRedirect = $false
        }
        elseif ($isWindowsHost) {
            $psi.FileName = $FilePath
            $quoted = ($Arguments | ForEach-Object { '"' + ([string]$_ -replace '"', '\"') + '"' }) -join ' '
            $psi.Arguments = $quoted
            $psi.RedirectStandardOutput = $true
            $psi.RedirectStandardError = $true
            $psi.StandardOutputEncoding = [Text.Encoding]::UTF8
            $psi.StandardErrorEncoding = [Text.Encoding]::UTF8
        }
        else {
            $psi.FileName = $FilePath
            foreach ($arg in $Arguments) { $psi.ArgumentList.Add([string]$arg) }
            $psi.RedirectStandardOutput = $true
            $psi.RedirectStandardError = $true
            $psi.StandardOutputEncoding = [Text.Encoding]::UTF8
            $psi.StandardErrorEncoding = [Text.Encoding]::UTF8
        }
        $psi.UseShellExecute = $false
        $psi.CreateNoWindow = $true
        if ($Directory) { $psi.WorkingDirectory = $Directory }
        $process = [System.Diagnostics.Process]::Start($psi)
        if ($useRedirect) {
            $outTask = $process.StandardOutput.ReadToEndAsync()
            $errTask = $process.StandardError.ReadToEndAsync()
        }
        $exited = $process.WaitForExit($TimeoutSeconds * 1000)
        if (-not $exited) {
            if ($isWindowsHost) {
                try { & taskkill /T /F /PID $process.Id 2>&1 | Out-Null } catch { }
            }
            else {
                $killedTree = $false
                try { $process.Kill($true); $killedTree = $true } catch { }
                if (-not $killedTree) { try { $process.Kill() } catch { } }
            }
            if (-not $process.HasExited) { try { $process.Kill() } catch { } }
            [void]$process.WaitForExit(5000)
            return [pscustomobject]@{ TimedOut = $true; ExitCode = -1; Output = "" }
        }
        $output = ""
        if ($isBatch) {
            if (Test-Path -LiteralPath $outPath) {
                try { $output = [IO.File]::ReadAllText($outPath, [Text.Encoding]::UTF8) } catch { $output = "" }
            }
        }
        elseif ($useRedirect) {
            $output = [string]$outTask.Result
            $null = $errTask.Result
        }
        return [pscustomobject]@{ TimedOut = $false; ExitCode = $process.ExitCode; Output = $output }
    }
    finally {
        Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction SilentlyContinue
    }
}

function Find-WranglerEntry([string]$PathValue, [string]$WranglerVersion) {
    foreach ($dir in ($PathValue -split [IO.Path]::PathSeparator)) {
        if (-not $dir) { continue }
        $parent = Split-Path -Path $dir -Parent
        $candidates = @(
            (Join-Path $dir "wrangler/package.json"),
            (Join-Path $parent "wrangler/package.json"),
            (Join-Path $dir "node_modules/wrangler/package.json")
        )
        foreach ($pkgPath in $candidates) {
            if (-not (Test-Path -LiteralPath $pkgPath -PathType Leaf)) { continue }
            try { $pkg = [IO.File]::ReadAllText($pkgPath) | ConvertFrom-Json } catch { continue }
            if ([string]$pkg.name -ne "wrangler") { continue }
            if ([string]$pkg.version -ne $WranglerVersion) {
                return [pscustomobject]@{ State = "version_mismatch"; Entry = "" }
            }
            $rel = "bin/wrangler.js"
            if ($pkg.bin -is [string]) { $rel = [string]$pkg.bin }
            elseif ($pkg.bin -and $pkg.bin.wrangler) { $rel = [string]$pkg.bin.wrangler }
            $entry = [IO.Path]::GetFullPath((Join-Path (Split-Path -Path $pkgPath -Parent) $rel))
            if (-not (Test-Path -LiteralPath $entry -PathType Leaf)) {
                return [pscustomobject]@{ State = "start_failed"; Entry = "" }
            }
            return [pscustomobject]@{ State = "ok"; Entry = $entry }
        }
    }
    return [pscustomobject]@{ State = "start_failed"; Entry = "" }
}

function Resolve-WranglerEntry([string]$NpxRunner, [string]$WranglerVersion, [string]$Directory = "", [int]$TimeoutSeconds = 60) {
    $packageSpec = "wrangler@" + $WranglerVersion
    $result = Invoke-BoundedCapture -FilePath $NpxRunner -Arguments @("--yes", "--package", $packageSpec, "node", "-p", "process.env.PATH") -TimeoutSeconds $TimeoutSeconds -Directory $Directory
    if ($result.TimedOut) { return [pscustomobject]@{ State = "timeout"; Entry = "" } }
    if ($result.ExitCode -ne 0) { return [pscustomobject]@{ State = "start_failed"; Entry = "" } }
    return Find-WranglerEntry ([string]$result.Output).Trim() $WranglerVersion
}

function Assert-WranglerResolution($Resolved, [string]$WranglerVersion) {
    if ($Resolved.State -eq "timeout") {
        throw "WRANGLER_TIMEOUT: wrangler가 제한 시간 안에 답하지 않음"
    }
    if ($Resolved.State -eq "version_mismatch") {
        throw "WRANGLER_VERSION_FAIL: wrangler 판이 다름 (required $WranglerVersion)"
    }
    if ($Resolved.State -ne "ok") {
        throw "WRANGLER_START_FAIL: wrangler가 켜지지 않음"
    }
    return $Resolved.Entry
}

function Test-WranglerPreflight([string]$NodeRunner, [string]$WranglerEntry, [string]$WranglerVersion, [string]$Directory = "", [int]$TimeoutSeconds = 60) {
    # Returns ok, start_failed, timeout, or version_mismatch. Raw Wrangler
    # output is never returned or printed so no credential can leak here.
    $result = Invoke-BoundedCapture -FilePath $NodeRunner -Arguments @($WranglerEntry, "--version") -TimeoutSeconds $TimeoutSeconds -Directory $Directory
    if ($result.TimedOut) { return "timeout" }
    if ($result.ExitCode -ne 0) { return "start_failed" }
    $text = [string]$result.Output
    $match = [regex]::Match($text, '(?i)wrangler[^0-9]*([0-9]+\.[0-9]+\.[0-9]+)')
    if (-not $match.Success) {
        $match = [regex]::Match($text, '(?<![0-9])([0-9]+\.[0-9]+\.[0-9]+)(?![0-9])')
    }
    if (-not $match.Success) { return "version_mismatch" }
    if ($match.Groups[1].Value -ne $WranglerVersion) { return "version_mismatch" }
    return "ok"
}

function Assert-WranglerPreflight([string]$NodeRunner, [string]$WranglerEntry, [string]$WranglerVersion, [string]$Directory = "", [int]$TimeoutSeconds = 60) {
    $state = Test-WranglerPreflight -NodeRunner $NodeRunner -WranglerEntry $WranglerEntry -WranglerVersion $WranglerVersion -Directory $Directory -TimeoutSeconds $TimeoutSeconds
    if ($state -eq "timeout") {
        throw "WRANGLER_TIMEOUT: wrangler가 제한 시간 안에 답하지 않음"
    }
    if ($state -eq "start_failed") {
        throw "WRANGLER_START_FAIL: wrangler가 켜지지 않음"
    }
    if ($state -eq "version_mismatch") {
        throw "WRANGLER_VERSION_FAIL: wrangler 판이 다름 (required $WranglerVersion)"
    }
    Write-Info "wrangler version = $WranglerVersion (preflight ok)"
}

function Get-NormalizedFolder([string]$Path) {
    if (-not $Path) { return "" }
    return [IO.Path]::GetFullPath($Path).TrimEnd('\', '/')
}

function Test-DeployFolder([string]$RepoRoot, [string]$Expected, [bool]$HasDirtyTree, [bool]$StatusUnknown) {
    # #9590: the designated deploy folder comes from the PADIEM_CHAT_DEPLOY_FOLDER
    # environment variable (never a local path baked into this public script).
    # A real run (not -DryRun) stops at the start when the variable is missing,
    # when this script's repo root differs from it, when the deploy folder's
    # tracked working tree carries uncommitted changes (untracked files never
    # count: the release ships a pinned SHA, so they cannot affect it), or
    # when git status itself failed (unknown state must not pass silently).
    # Returns "" (ok) or a fail token.
    if (-not $Expected) { return "deploy_folder_unset" }
    if ((Get-NormalizedFolder $RepoRoot) -ne (Get-NormalizedFolder $Expected)) {
        return "deploy_folder_mismatch"
    }
    if ($StatusUnknown) { return "deploy_folder_status_unknown" }
    if ($HasDirtyTree) { return "deploy_folder_dirty" }
    return ""
}

function Assert-DeployFolder([string]$RepoRoot, [string]$Expected, [bool]$IsDryRun, [bool]$HasDirtyTree, [bool]$StatusUnknown) {
    $reason = Test-DeployFolder $RepoRoot $Expected $HasDirtyTree $StatusUnknown
    $expectedText = if ($Expected) { [IO.Path]::GetFullPath($Expected) } else { "(unset)" }
    if ($reason) {
        Write-Host "RELEASE_ABORT=deploy_folder reason=$reason repo=$RepoRoot expected=$expectedText dry_run=$IsDryRun dirty=$HasDirtyTree status_unknown=$StatusUnknown"
        if ($IsDryRun) {
            Write-Host "STEP0_WARN: deploy folder check failed (reason=$reason, expected=$expectedText, actual=$RepoRoot); dry-run continues (CI)"
            return
        }
        if ($reason -eq "deploy_folder_unset") {
            throw "STEP0_FAIL: PADIEM_CHAT_DEPLOY_FOLDER is not set; set it to the designated deploy folder and run from there (actual $RepoRoot)"
        }
        if ($reason -eq "deploy_folder_status_unknown") {
            throw "STEP0_FAIL: git status failed in deploy folder $RepoRoot; refusing to release from an unknown tree state (fix git, then rerun)"
        }
        if ($reason -eq "deploy_folder_dirty") {
            throw "STEP0_FAIL: deploy folder $RepoRoot has uncommitted tracked changes; commit or stash them before a real release"
        }
        throw "STEP0_FAIL: run from the designated deploy folder (expected $expectedText, actual $RepoRoot); set PADIEM_CHAT_DEPLOY_FOLDER to name it"
    }
    if ($IsDryRun) {
        Write-Host "STEP0_OK: deploy folder ok (expected=$expectedText, actual=$RepoRoot); dry-run continues"
    }
}

function Test-TrackedTreeDirty([string]$RepoRoot) {
    # Returns "dirty", "clean", or "unknown". Only tracked changes count
    # (--untracked-files=no): the release is pinned by SHA, so files git does
    # not manage cannot affect the shipped result. A failed git status (exit
    # != 0 or an exception) is "unknown" — never silently clean.
    try {
        $savedPreference = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        try {
            $statusOut = & git -C $RepoRoot status --porcelain --untracked-files=no 2>$null
            $statusCode = $LASTEXITCODE
        } finally { $ErrorActionPreference = $savedPreference }
        if ($statusCode -ne 0) { return "unknown" }
        if ($statusOut) { return "dirty" }
        return "clean"
    } catch { return "unknown" }
}

# The asset stamper (deploy/chat-release/stamp_index_html.mjs) versions the
# deploy COPY of index.html; the repository file is never modified here.
$Script:Stamper = Join-Path $PSScriptRoot "stamp_index_html.mjs"
$Script:RepoRoot = (Resolve-Path (Join-Path (Join-Path $PSScriptRoot "..") "..")).Path
# #9590: the designated deploy folder is read from the operator's environment
# (PADIEM_CHAT_DEPLOY_FOLDER), never baked into this public script. A real run
# stops at the start when it is unset, mismatched, or dirty; a dry run only
# warns (CI checkouts are shallow by design and carry no such variable).
$Script:DeployFolder = [Environment]::GetEnvironmentVariable("PADIEM_CHAT_DEPLOY_FOLDER", "Process")
if (-not $Script:DeployFolder) {
    $Script:DeployFolder = [Environment]::GetEnvironmentVariable("PADIEM_CHAT_DEPLOY_FOLDER", "User")
}
$Script:DeployTreeState = Test-TrackedTreeDirty $Script:RepoRoot
$Script:DeployTreeDirty = ($Script:DeployTreeState -eq "dirty")
$Script:DeployStatusUnknown = ($Script:DeployTreeState -eq "unknown")
Assert-DeployFolder $Script:RepoRoot $Script:DeployFolder ([bool]$DryRun) $Script:DeployTreeDirty $Script:DeployStatusUnknown

$Script:Summary = New-Object System.Collections.Generic.List[string]

function Write-Step([string]$Text) {
    Write-Host ""
    Write-Host "STEP $Text"
}

function Write-Info([string]$Text) {
    Write-Host "  $Text"
}

function Add-Summary([string]$Text) {
    $Script:Summary.Add($Text) | Out-Null
}

function Show-Summary {
    Write-Host ""
    Write-Host "RELEASE SUMMARY"
    foreach ($line in $Script:Summary) { Write-Host "  $line" }
}

function Write-NewsDraftCandidates([string]$RepoRoot, [string]$Sha, [string]$ReleaseLogPath) {
    # #7847 4번: 성공한 배포 뒤 그 배포분 '새 소식' 초안 후보를 파일로 남긴다.
    # 게시(운영 DB 쓰기)는 하지 않는다. 이 단계는 배포 결과에 영향을 주지
    # 않는다: 무엇이 실패해도 경고 한 줄만 남기고 돌아온다(종료 코드 그대로).
    # 초안 폴더는 환경 변수 PADIEM_CHAT_NEWS_DRAFT_DIR (프로세스 → 사용자 범위)에서
    # 읽는다. 없으면 저장소 안에 쓰지 않고 건너뛰며 배포는 계속한다.
    $draftDir = [Environment]::GetEnvironmentVariable("PADIEM_CHAT_NEWS_DRAFT_DIR", "Process")
    if (-not $draftDir) {
        $draftDir = [Environment]::GetEnvironmentVariable("PADIEM_CHAT_NEWS_DRAFT_DIR", "User")
    }
    if (-not $draftDir) {
        Write-Info "news_draft_skipped reason=dir_unset (PADIEM_CHAT_NEWS_DRAFT_DIR not set; candidate draft not written; the release result is unchanged)"
        return
    }
    $candidateScript = Join-Path $PSScriptRoot "news_draft_candidates.py"
    if (-not (Test-Path -LiteralPath $candidateScript -PathType Leaf)) {
        Write-Info "NEWS_DRAFT_SKIP: candidate script missing (candidate draft not written; the release result is unchanged)"
        return
    }
    $savedPreference = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        # Windows PowerShell turns a redirected native stderr into an ErrorRecord
        # under Stop, so this call is judged by the exit code alone.
        $output = (& python $candidateScript --repo $RepoRoot --sha $Sha --release-log $ReleaseLogPath --out-dir $draftDir 2>&1 | Out-String).Trim()
        $exit = $LASTEXITCODE
    }
    catch {
        $output = ""
        $exit = -1
    }
    finally { $ErrorActionPreference = $savedPreference }
    $draftPath = ""
    $reason = "script_failed"
    foreach ($line in ($output -split "`r?`n")) {
        if ($line -match '^draft=(.+)$') { $draftPath = $Matches[1].Trim() }
        elseif ($line -match '^news_draft=skipped\s+reason=(\S+)') { $reason = $Matches[1] }
    }
    if ($exit -eq 0 -and $draftPath) {
        Write-Info "NEWS_DRAFT=$draftPath"
        Write-Info "next: review the candidate draft and publish it (deploy/chat-release/README.md)"
        return
    }
    Write-Info "NEWS_DRAFT_SKIP: $reason (candidate draft not written; the release result is unchanged)"
}

function Get-FileSha256Hex([string]$Path) {
    # .NET SHA256 on purpose: the built-in hash cmdlet is banned in this lane.
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try {
        $bytes = [System.IO.File]::ReadAllBytes($Path)
        return ([System.BitConverter]::ToString($sha.ComputeHash($bytes))).Replace("-", "").ToLowerInvariant()
    }
    finally {
        $sha.Dispose()
    }
}

function Invoke-Com2([string]$RemoteCommand) {
    # The SSH session lands in cmd.exe on COM2; every remote command here is a
    # single quote-free line so cmd passes it to wsl untouched.
    & ssh -i $Script:Com2SshKey -o BatchMode=yes -o LogLevel=ERROR -o ConnectTimeout=10 $Script:Com2SshTarget $RemoteCommand
    if ($LASTEXITCODE -ne 0) {
        throw "COM2 command failed (exit $LASTEXITCODE): $RemoteCommand"
    }
}

function Invoke-Com2PollRead([string]$RemoteCommand, [string]$SshExe = "ssh") {
    # Bounded READ for the STEP 2 poll only; never used for mutating commands.
    # The ssh call is a child process with its own wall clock, because a
    # half-open connection or a stuck wsl can hold the pipe open indefinitely
    # even when the remote unit already finished. ServerAlive* aborts a dead
    # transport; the process wait covers a live transport with a silent command.
    # Output goes to temp files through cmd/sh, not through PowerShell pipes:
    # a killed child that still inherits a pipe keeps the whole probe alive, so
    # the timeout must not depend on a stream ever closing. Returns Ok/Output,
    # or Failure = "timeout"|"error" so the caller can drop this round.
    $outFile = [IO.Path]::GetTempFileName()
    $errFile = [IO.Path]::GetTempFileName()
    try {
        $sshArgs = @(
            "-i", $Script:Com2SshKey, "-o", "BatchMode=yes", "-o", "LogLevel=ERROR",
            "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=15",
            "-o", "ServerAliveCountMax=2", $Script:Com2SshTarget, $RemoteCommand
        )
        $quoted = $sshArgs | ForEach-Object {
            if ($_ -match '[\s"]') { '"' + ($_ -replace '"', '\"') + '"' } else { $_ }
        }
        $line = '"' + $SshExe + '" ' + ($quoted -join " ")
        $psi = New-Object System.Diagnostics.ProcessStartInfo
        if ([Environment]::OSVersion.Platform -eq 'Win32NT') {
            $psi.FileName = "cmd.exe"
            $psi.Arguments = '/d /s /c "' + $line + ' > "' + $outFile + '" 2> "' + $errFile + '"'
        }
        else {
            # Arguments on Unix are split by ProcessStartInfo's own parser, which
            # does not honour the single quotes a shell script needs; add the
            # three argv entries directly so the script arrives whole.
            $psi.FileName = "/bin/sh"
            $psi.ArgumentList.Add("-c")
            $psi.ArgumentList.Add($line + ' > "' + $outFile + '" 2> "' + $errFile + '"')
        }
        $psi.UseShellExecute = $false
        $psi.CreateNoWindow = $true
        $proc = New-Object System.Diagnostics.Process
        $proc.StartInfo = $psi
        try {
            [void]$proc.Start()
        } catch {
            return [pscustomobject]@{ Ok = $false; Failure = "error"; Output = "" }
        }
        if (-not $proc.WaitForExit($Script:Com2PollCallTimeoutSeconds * 1000)) {
            if ([Environment]::OSVersion.Platform -eq 'Win32NT') {
                # Kill the tree: the shell is the direct child, ssh is below it.
                & taskkill /F /T /PID $proc.Id 2>$null | Out-Null
            } else {
                try { $proc.Kill() } catch { }
            }
            try { [void]$proc.WaitForExit(2000) } catch { }
            return [pscustomobject]@{ Ok = $false; Failure = "timeout"; Output = "" }
        }
        $lines = @(Get-Content -LiteralPath $outFile -ErrorAction SilentlyContinue)
        $out = ($lines -join "`n")
        if ($proc.ExitCode -ne 0) {
            return [pscustomobject]@{ Ok = $false; Failure = "error"; Output = $out }
        }
        return [pscustomobject]@{ Ok = $true; Failure = ""; Output = $out.TrimEnd() }
    }
    finally {
        Remove-Item -LiteralPath $outFile, $errFile -Force -ErrorAction SilentlyContinue
    }
}

function Get-Com2Journal([string]$UnitName) {
    # $null means this round's read timed out or failed; the poll loop drops
    # the round and continues (see Invoke-Com2PollRead).
    $read = Invoke-Com2PollRead "wsl journalctl -u $UnitName -o cat -n 400"
    if (-not $read.Ok) { return $null }
    return $read.Output
}

function Get-Com2UnitState([string]$UnitName) {
    # Read-only; a finished unit can answer inactive with a nonzero exit, so
    # never use Invoke-Com2 here. The journal is still read after it finishes.
    # "unknown" means the probe itself did not answer this round.
    $read = Invoke-Com2PollRead "wsl systemctl is-active $UnitName"
    if (-not $read.Ok) { return "unknown" }
    return $read.Output.Trim()
}

function Assert-Com2DeploySummary([string]$Summary) {
    # Every service word in the summary must carry one of the verdicts that
    # deploy_from_main.sh emits for a healthy run. Anything else (FAIL,
    # ROLLBACK_FAILED, ROLLBACK_REQUIRED, PREPARE_FAILED, NOT_ATTEMPTED, HELD,
    # ROLLBACK, WOULD_DEPLOY, an unknown word, a halt:<service> token or a
    # missing service token) stops the release here: 2026-12-22 06:44 the queue
    # rolled back with ROLLBACK_FAILED and the summary passed as if nothing
    # happened, so the Worker and front steps ran on top of a broken PC lane.
    #   chat p01 b14 queue executor             PASS or SKIP
    #   file-lane                               PASS, SKIP or INSTALL_PENDING
    #                                           (#8010: its installer runs later)
    #   queue_presence                          PASS, SKIP or UNVERIFIABLE (no PC
    #                                           was online before the deploy)
    #   tools_serialization                     PASS, SKIP or ERROR (#7155: a
    #                                           harness mismatch is a warning)
    #   cron_timer                              PASS, SKIP or ERROR (the COM2
    #                                           scheduled timer could not be
    #                                           started again after the deploy:
    #                                           a warning with its own command,
    #                                           never a reason to stop here)
    # Any ":FAIL" anywhere (the ai word included) still stops the release, as it
    # always did; the ai word has no other rule here.
    if (-not $Summary) {
        throw "STEP2_FAIL: COM2 deploy summary is empty ($Summary)"
    }
    if ($Summary -match ":FAIL") {
        throw "STEP2_FAIL: COM2 deploy summary carries a FAIL ($Summary)"
    }
    $allowed = @{
        "chat" = @("PASS", "SKIP"); "p01" = @("PASS", "SKIP"); "b14" = @("PASS", "SKIP")
        "queue" = @("PASS", "SKIP"); "executor" = @("PASS", "SKIP"); "file-lane" = @("PASS", "SKIP", "INSTALL_PENDING")
        "queue_presence" = @("PASS", "SKIP", "UNVERIFIABLE")
        "tools_serialization" = @("PASS", "SKIP", "ERROR")
        "cron_timer" = @("PASS", "SKIP", "ERROR")
    }
    foreach ($token in ($Summary -split "\s+")) {
        if ($token -notmatch "^([A-Za-z0-9_-]+):(.*)$") { continue }
        $name = $Matches[1]
        $word = $Matches[2]
        if ($name -eq "halt") {
            throw "STEP2_FAIL: COM2 deploy halted at $word ($Summary)"
        }
        if ($allowed.ContainsKey($name) -and ($allowed[$name] -cnotcontains $word)) {
            Write-Host "STEP2_FAIL: COM2 deploy summary carries $($name):$($word)"
            throw "STEP2_FAIL: COM2 deploy did not end every service healthy ($Summary)"
        }
    }
    foreach ($service in @("chat", "p01", "b14", "queue", "executor")) {
        if ($Summary -cnotmatch "(^|\s)$([regex]::Escape($service)):(PASS|SKIP)(\s|$)") {
            throw "STEP2_FAIL: COM2 deploy summary is missing the $service verdict ($Summary)"
        }
    }
}

function Get-GithubFailureReason([string]$Text, [int]$ExitCode) {
    # "" = a definite failure that another try cannot fix; otherwise a short reason
    # for a transient one. Only the reason is ever printed, never the text.
    $lowered = $Text.ToLowerInvariant()
    $status = $null
    if ($lowered -match 'http[/ ]?(?:\d(?:\.\d)?\s+)?(\d{3})') { $status = [int]$Matches[1] }
    elseif ($lowered -match 'returned error:\s*(\d{3})') { $status = [int]$Matches[1] }
    if ($null -ne $status) {
        if ($status -eq 403) {
            if ($lowered -match 'secondary rate limit|abuse') { return "http_403_secondary_rate_limit" }
            return ""
        }
        if ($status -eq 408 -or $status -eq 429 -or ($status -ge 500 -and $status -le 599)) { return "http_$status" }
        return ""
    }
    if ($lowered -match 'authentication failed|could not read username|permission denied|repository not found|bad credentials') { return "" }
    if ($lowered -match 'connection (reset|refused|timed out|closed)|timed out|could not resolve host|network is unreachable|failed to connect|unexpected eof|rpc failed|broken pipe|tls handshake') { return "connection_error" }
    return "exit_$ExitCode"
}

function Invoke-GithubRead([string]$Call, [scriptblock]$Action, [scriptblock]$Pause = { param($Seconds) Start-Sleep -Seconds $Seconds }, [int]$MaxRetries = -1) {
    # A READ that may be repeated safely. Returns Code and Output; the caller keeps
    # its own failure message. One line per retry: GITHUB_RETRY=<call> attempt=<n> reason=<kind>.
    # MaxRetries -1 = every pause in the list; a dry run asks for 0 (it pins from local refs).
    $limit = if ($MaxRetries -ge 0) { [Math]::Min($MaxRetries, $Script:GithubRetryDelays.Count) } else { $Script:GithubRetryDelays.Count }
    $attempt = 0
    while ($true) {
        $savedPreference = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        try { $output = & $Action 2>&1 } finally { $ErrorActionPreference = $savedPreference }
        $code = $LASTEXITCODE
        if ($code -eq 0) { return [pscustomobject]@{ Code = 0; Output = $output } }
        $reason = Get-GithubFailureReason ([string]($output | Out-String)) $code
        if (-not $reason -or $attempt -ge $limit) {
            return [pscustomobject]@{ Code = $code; Output = $output }
        }
        Write-Info "GITHUB_RETRY=$Call attempt=$($attempt + 1) reason=$reason"
        & $Pause $Script:GithubRetryDelays[$attempt]
        $attempt++
    }
}

function Stop-ReleaseShaNotMain([string]$Given, [string]$ShaCommit, [string]$MainCommit) {
    # One explicit line, then a non-zero exit. The STEP1_FAIL line stays: it is the
    # terminal marker the concurrency guard looks for.
    Write-Host "RELEASE_ABORT=sha_not_main sha=$ShaCommit main=$MainCommit"
    $name = if ($Given) { $Given } else { "the default ref" }
    Write-Host "STEP1_FAIL: $name ($ShaCommit) is not part of main history ($MainCommit). Merge it first, or pass a main commit."
    try { Stop-Transcript | Out-Null } catch { }
    exit 2
}

function Get-Com2OriginMain {
    # Read-only COM2-side freshness probe (the step-2 pin guard): fetch origin
    # in the OPS checkout, then read origin/main. Same cmd.exe->wsl rule as
    # Invoke-Com2 (quote-free lines only). Output is a single 40-char SHA;
    # never secrets (git refs only).
    $fetch = Invoke-GithubRead "com2_git_fetch" {
        & ssh -i $Script:Com2SshKey -o BatchMode=yes -o LogLevel=ERROR -o ConnectTimeout=30 $Script:Com2SshTarget "wsl git -C $Script:Com2OpsCheckout fetch -q origin"
    }
    if ($fetch.Code -ne 0) {
        throw "COM2 origin fetch failed (exit $($fetch.Code))"
    }
    $out = & ssh -i $Script:Com2SshKey -o BatchMode=yes -o LogLevel=ERROR -o ConnectTimeout=10 $Script:Com2SshTarget "wsl git -C $Script:Com2OpsCheckout rev-parse origin/main" 2>$null
    if ($LASTEXITCODE -ne 0) {
        throw "COM2 origin/main read failed (exit $LASTEXITCODE)"
    }
    return ((($out -join "`n") -replace "`r","") -replace '\s','').Trim()
}

function Test-Com2ShaOnMain([string]$ShaCommit) {
    # Ancestor probe on COM2 (its origin/main was just fetched): true when the
    # pinned SHA is part of that history, false for a diverged or unknown SHA.
    # Same quote-free ssh shape as Get-Com2OriginMain; the exit code is git's.
    & ssh -i $Script:Com2SshKey -o BatchMode=yes -o LogLevel=ERROR -o ConnectTimeout=10 $Script:Com2SshTarget "wsl git -C $Script:Com2OpsCheckout merge-base --is-ancestor $ShaCommit origin/main" 2>$null
    return $LASTEXITCODE -eq 0
}

function Get-BytesSha256Hex([byte[]]$Bytes) {
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try { return ([System.BitConverter]::ToString($sha.ComputeHash($Bytes))).Replace("-", "").ToLowerInvariant() }
    finally { $sha.Dispose() }
}

function Remove-InjectedBeacon([byte[]]$Bytes) {
    # Cloudflare Web Analytics (zone setting) injects its beacon <script> into
    # served HTML at the edge, so the live index.html never equals the bytes we
    # uploaded. Strip exactly that injected tag; every other byte must match.
    $html = (New-Object System.Text.UTF8Encoding $false).GetString($Bytes)
    $html = [regex]::Replace($html, '\r?\n?<script[^>]*static\.cloudflareinsights\.com/beacon\.min\.js[^>]*>\s*</script>', '')
    return (New-Object System.Text.UTF8Encoding $false).GetBytes($html)
}

function Get-LiveAssetSha256([string]$Url, [string]$Asset) {
    # Non-HTML assets are hashed as served; HTML loses only the injected
    # beacon tag before hashing.
    $bytes = Get-HttpBytes $Url
    if ($Asset -like "*.html") { $bytes = Remove-InjectedBeacon $bytes }
    return Get-BytesSha256Hex $bytes
}

function Get-PagesSnapshotHash([string]$BaseUrl) {
    # A throwaway query gives every check its own cache key, so an edge copy
    # cached during the deployment switch is not read again (#10171 shape).
    $bust = [Guid]::NewGuid().ToString("N")
    $url = $BaseUrl.TrimEnd("/") + "/?pc_check=" + $bust
    return Get-LiveAssetSha256 $url "index.html"
}

function Invoke-PagesSnapshotVerify {
    # Deployment-host snapshot: the uploaded bytes can trail behind for a short
    # propagation window after `wrangler pages deploy` returns. Re-check the
    # same exact pinned hash at a fixed interval; if every attempt differs the
    # caller still records PAGES_VERIFY_FAIL (the comparison is never relaxed).
    param(
        [string]$Pinned,
        [string]$BaseUrl,
        [scriptblock]$Probe = { param($Root) Get-PagesSnapshotHash $Root }
    )
    $max = [int]$Script:PagesSnapshotAttempts
    if ($max -lt 1) { $max = 1 }
    $attempts = 0
    $lastHash = ""
    $failure = "mismatch"
    while ($attempts -lt $max) {
        $attempts += 1
        try {
            $lastHash = & $Probe $BaseUrl
            $failure = "mismatch"
        }
        catch {
            $lastHash = "fetch_error:" + $_.Exception.GetType().Name
            $failure = $lastHash
        }
        if ($lastHash -eq $Pinned) {
            return [pscustomobject]@{ Matched = $true; Attempts = $attempts; Hash = $lastHash; Failure = "" }
        }
        if ($attempts -lt $max) { Start-Sleep -Seconds $Script:PagesSnapshotRetrySeconds }
    }
    return [pscustomobject]@{ Matched = $false; Attempts = $attempts; Hash = $lastHash; Failure = $failure }
}

function Get-PagesDeploymentUrl([string]$Output, [string]$Project) {
    # `wrangler pages deploy` prints the immutable per-deployment host
    # (https://<short-hash>.<project>.pages.dev) next to the moving branch
    # alias. Only the hash-labelled host proves WHAT was uploaded; the alias
    # can still answer from the previous deployment for a short window. A
    # non-hex label is the branch alias, never the snapshot.
    if (-not $Output -or -not $Project) { return $null }
    $pattern = 'https://[0-9a-f]{6,32}\.' + [regex]::Escape($Project) + '\.pages\.dev'
    $match = [regex]::Match($Output, $pattern, [System.Text.RegularExpressions.RegexOptions]::IgnoreCase)
    if (-not $match.Success) { return $null }
    return $match.Value.TrimEnd("/")
}

function Get-HtmlStampVersion([string]$Html) {
    # The stamper puts ?v=<8-char release sha> on every local reference, so the
    # first one names WHICH deployment answered a request.
    $match = [regex]::Match($Html, '\?v=([A-Za-z0-9_.-]{1,64})')
    if ($match.Success) { return $match.Groups[1].Value }
    return ""
}

function Test-PagesAliasRetryNeeded([string]$LiveStamp, [string]$ReleaseVersion) {
    # Only a DIFFERENT, non-empty stamp means the outgoing deployment still
    # answers. A missing stamp, or the release's own stamp with different
    # bytes, is a real mismatch: it fails at once instead of being retried.
    if (-not $LiveStamp) { return $false }
    return ($LiveStamp -ne $ReleaseVersion)
}

function Get-PagesAliasProbe {
    # One production-alias attempt: the served HTML hash (beacon-stripped, the
    # same rule as every other surface) plus the release stamp it carries.
    try { $bytes = Get-HttpBytes ($Script:PagesHost + "/index.html") }
    catch { return [pscustomobject]@{ Fetched = $false; Hash = ""; Stamp = "" } }
    $html = (New-Object System.Text.UTF8Encoding $false).GetString($bytes)
    return [pscustomobject]@{
        Fetched = $true
        Hash    = (Get-BytesSha256Hex (Remove-InjectedBeacon $bytes))
        Stamp   = (Get-HtmlStampVersion $html)
    }
}

function Invoke-PagesAliasVerify {
    # Production alias: bounded re-checks for the deployment switch window and
    # nothing else. The probe is injectable so the decision path is testable
    # without a network.
    param([string]$Pinned, [string]$Version, [scriptblock]$Probe = { Get-PagesAliasProbe })
    $max = [int]$Script:PagesAliasAttempts
    if ($max -lt 1) { $max = 1 }
    # The loop variable must not be named $probe: it is the -Probe parameter
    # (PowerShell is case-insensitive, and the assignment target is bound
    # before the right-hand side runs, so `$probe = & $Probe` tries to invoke
    # the just-cleared slot and every attempt turns into fetch_error).
    $attempts = 0
    $result = $null
    while ($attempts -lt $max) {
        $attempts += 1
        $result = & $Probe
        if ([bool]$result.Fetched -and ($result.Hash -eq $Pinned)) {
            return [pscustomobject]@{ Matched = $true; Attempts = $attempts; Stamp = $result.Stamp; Failure = "" }
        }
        if (-not [bool]$result.Fetched) {
            return [pscustomobject]@{ Matched = $false; Attempts = $attempts; Stamp = ""; Failure = "fetch_error" }
        }
        if (-not (Test-PagesAliasRetryNeeded $result.Stamp $Version)) {
            return [pscustomobject]@{ Matched = $false; Attempts = $attempts; Stamp = $result.Stamp; Failure = "mismatch" }
        }
        if ($attempts -lt $max) { Start-Sleep -Seconds $Script:PagesAliasRetrySeconds }
    }
    return [pscustomobject]@{ Matched = $false; Attempts = $attempts; Stamp = $result.Stamp; Failure = "retry_exhausted" }
}

function Get-HtmlStampVersions([string]$Html) {
    # Every distinct ?v= stamp the page carries. One stamp names the deployment
    # that answered; two different stamps mean a half-switched page.
    $seen = New-Object System.Collections.Generic.List[string]
    foreach ($m in [regex]::Matches($Html, '\?v=([A-Za-z0-9_.-]{1,64})')) {
        $stamp = $m.Groups[1].Value
        if (-not $seen.Contains($stamp)) { $seen.Add($stamp) }
    }
    return $seen.ToArray()
}

function Get-FrontIndexProbe {
    # One public-host attempt: the served HTML hash (beacon-stripped, the same
    # rule as every other surface), the release stamp it carries and whether
    # the page mixes stamps.
    try { $bytes = Get-HttpBytes ($Script:PublicHost + "/index.html") }
    catch { return [pscustomobject]@{ Fetched = $false; Hash = ""; Stamp = ""; Mixed = $false } }
    $html = (New-Object System.Text.UTF8Encoding $false).GetString($bytes)
    $stamps = @(Get-HtmlStampVersions $html)
    $first = ""
    if ($stamps.Count -gt 0) { $first = $stamps[0] }
    return [pscustomobject]@{
        Fetched = $true
        Hash    = (Get-BytesSha256Hex (Remove-InjectedBeacon $bytes))
        Stamp   = $first
        Mixed   = ($stamps.Count -gt 1)
    }
}

function Invoke-FrontIndexVerify {
    # The public host can answer from the outgoing Worker for a short window
    # right after the new version deploys (release 680: the new version was
    # live at 21:06:50 and the first read got the previous ?v= page). Re-check
    # ONLY while an older, non-empty ?v= stamp answers: same attempt budget
    # and interval as the pages alias, no new numbers. A same-version page
    # with other bytes, a page mixing stamps, a missing stamp or a failed
    # fetch is a real failure at once; exhausting the re-checks fails too.
    param([string]$Pinned, [string]$Version, [scriptblock]$Probe = { Get-FrontIndexProbe })
    $max = [int]$Script:PagesAliasAttempts
    if ($max -lt 1) { $max = 1 }
    # The loop variable must not be named $probe (the -Probe parameter).
    $attempts = 0
    $result = $null
    while ($attempts -lt $max) {
        $attempts += 1
        $result = & $Probe
        if (-not [bool]$result.Fetched) {
            return [pscustomobject]@{ Matched = $false; Attempts = $attempts; Stamp = ""; Hash = ""; Failure = "fetch_error" }
        }
        if ([bool]$result.Mixed) {
            return [pscustomobject]@{ Matched = $false; Attempts = $attempts; Stamp = $result.Stamp; Hash = $result.Hash; Failure = "mixed_stamp" }
        }
        if ($result.Hash -eq $Pinned) {
            return [pscustomobject]@{ Matched = $true; Attempts = $attempts; Stamp = $result.Stamp; Hash = $result.Hash; Failure = "" }
        }
        if (-not (Test-PagesAliasRetryNeeded $result.Stamp $Version)) {
            return [pscustomobject]@{ Matched = $false; Attempts = $attempts; Stamp = $result.Stamp; Hash = $result.Hash; Failure = "mismatch" }
        }
        if ($attempts -lt $max) { Start-Sleep -Seconds $Script:PagesAliasRetrySeconds }
    }
    return [pscustomobject]@{ Matched = $false; Attempts = $attempts; Stamp = $result.Stamp; Hash = $result.Hash; Failure = "retry_exhausted" }
}

function Get-GitBlobSha256Hex([string]$Sha, [string]$BlobPath) {
    # Bytes of one file at a commit, straight from git, hashed in memory.
    # Returns "" when the commit or the file cannot be read (callers treat that
    # as "unknown", never as a match).
    if (-not $Sha -or -not $BlobPath) { return "" }
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = "git"
    $psi.Arguments = '-C "' + $Script:RepoRoot + '" show "' + $Sha + ':' + $BlobPath + '"'
    $psi.UseShellExecute = $false
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $psi.CreateNoWindow = $true
    $ms = New-Object System.IO.MemoryStream
    try {
        $proc = [System.Diagnostics.Process]::Start($psi)
        if ($null -eq $proc) { return "" }
        try {
            $proc.StandardOutput.BaseStream.CopyTo($ms)
            $proc.WaitForExit()
            if ($proc.ExitCode -ne 0 -or $ms.Length -eq 0) { return "" }
        }
        finally {
            try { $proc.Dispose() } catch { }
        }
    }
    catch { return "" }
    $hasher = [System.Security.Cryptography.SHA256]::Create()
    try {
        return ([System.BitConverter]::ToString($hasher.ComputeHash($ms.ToArray()))).Replace("-", "").ToLowerInvariant()
    }
    finally {
        $hasher.Dispose()
    }
}

function Get-PreviousTransportHash([string]$PreviousSha) {
    # The previous release's chat-transport.js, as the previous deployed SHA
    # has it in git. Unknown SHA or unreadable blob answers "" (no re-check).
    if (-not $PreviousSha) { return "" }
    return (Get-GitBlobSha256Hex $PreviousSha "apps/padiem-chat/static/chat-transport.js")
}

function Get-FrontTransportProbe {
    # One public-host read of chat-transport.js: the served bytes hash.
    try { $bytes = Get-HttpBytes ($Script:PublicHost + "/chat-transport.js") }
    catch { return [pscustomobject]@{ Fetched = $false; Hash = "" } }
    return [pscustomobject]@{ Fetched = $true; Hash = (Get-BytesSha256Hex $bytes) }
}

function Invoke-FrontTransportVerify {
    # chat-transport.js is served byte-for-byte. Right after the new Worker
    # version deploys the public host can answer with the previous release's
    # file for a short window - the same switch window index.html follows.
    # Re-check ONLY while the served bytes equal the previous release's file
    # (taken from the previous deployed SHA in git); an unknown previous SHA,
    # any other bytes or a failed fetch fails at once. Attempt count and
    # interval are the Pages alias values; no new numbers.
    param([string]$Pinned, [string]$PreviousSha, [scriptblock]$Probe = { Get-FrontTransportProbe })
    $max = [int]$Script:PagesAliasAttempts
    if ($max -lt 1) { $max = 1 }
    $previousHash = Get-PreviousTransportHash $PreviousSha
    # The loop variable must not be named $probe (the -Probe parameter).
    $attempts = 0
    $result = $null
    while ($attempts -lt $max) {
        $attempts += 1
        $result = & $Probe
        if (-not [bool]$result.Fetched) {
            return [pscustomobject]@{ Matched = $false; Attempts = $attempts; Hash = ""; Failure = "fetch_error" }
        }
        if ($result.Hash -eq $Pinned) {
            return [pscustomobject]@{ Matched = $true; Attempts = $attempts; Hash = $result.Hash; Failure = "" }
        }
        if (-not $previousHash -or ($result.Hash -ne $previousHash)) {
            return [pscustomobject]@{ Matched = $false; Attempts = $attempts; Hash = $result.Hash; Failure = "mismatch" }
        }
        if ($attempts -lt $max) { Start-Sleep -Seconds $Script:PagesAliasRetrySeconds }
    }
    return [pscustomobject]@{ Matched = $false; Attempts = $attempts; Hash = $result.Hash; Failure = "retry_exhausted" }
}

function Invoke-FrontSurfaceVerify {
    # The public host surface, in order: index.html first (its own re-check),
    # then chat-transport.js (re-check only against the previous release's
    # file). An index.html failure stops here and the transport file is never
    # read. Returns one entry per asset that was checked.
    param(
        [string]$PinnedIndex,
        [string]$PinnedTransport,
        [string]$PreviousSha,
        [string]$Version,
        [scriptblock]$IndexProbe = { Get-FrontIndexProbe },
        [scriptblock]$TransportProbe = { Get-FrontTransportProbe }
    )
    $index = Invoke-FrontIndexVerify -Pinned $PinnedIndex -Version $Version -Probe $IndexProbe
    $out = @([pscustomobject]@{
        Asset = "index.html"; Matched = [bool]$index.Matched; Attempts = $index.Attempts
        Hash = $index.Hash; Failure = $index.Failure
    })
    if (-not [bool]$index.Matched) { return $out }
    $transport = Invoke-FrontTransportVerify -Pinned $PinnedTransport -PreviousSha $PreviousSha -Probe $TransportProbe
    $out += [pscustomobject]@{
        Asset = "chat-transport.js"; Matched = [bool]$transport.Matched; Attempts = $transport.Attempts
        Hash = $transport.Hash; Failure = $transport.Failure
    }
    return $out
}

function Use-WranglerLoginForReadOnlyApi {
    # The domains check needs a bearer token. When none is in the environment,
    # reuse wrangler's own stored login (the account that just deployed) for
    # this process only. The value is never printed.
    if ($env:CLOUDFLARE_API_TOKEN) { return }
    # The launch environment may strip USERPROFILE (2026-11-15, release_188:
    # standard variables were absent there). A null profile folder must not
    # crash the STEP 5 domains lookup into the rollback path — ask the runtime
    # for the profile folder and bail out of the lookup quietly if it is
    # still unknown.
    $profileDir = if ($env:USERPROFILE) { $env:USERPROFILE } else { [System.Environment]::GetFolderPath([System.Environment+SpecialFolder]::UserProfile) }
    if (-not $profileDir) { return }
    $cfg = Join-Path $profileDir ".wrangler\config\default.toml"
    if (-not (Test-Path -LiteralPath $cfg)) { return }
    foreach ($line in [IO.File]::ReadAllLines($cfg)) {
        if ($line -match '^\s*oauth_token\s*=\s*"([^"]+)"') { $env:CLOUDFLARE_API_TOKEN = $Matches[1]; return }
    }
}

function Get-HttpBytes([string]$Url) {
    # Static hosts answer /index.html with a 308 to "/" and PS 5.1's
    # Invoke-WebRequest does not follow 308, so fetch the root directly.
    if ($Url.EndsWith("/index.html")) { $Url = $Url.Substring(0, $Url.Length - "index.html".Length) }
    # [IO.Path]::GetTempFileName(), not New-TemporaryFile: the cmdlet lives in
    # Microsoft.PowerShell.Utility, and a PowerShell 7 launch hands this script
    # a PSModulePath that points at 7's modules, so Windows PowerShell 5.1
    # cannot resolve it and STEP 5 dies before the first fetch. The .NET call
    # needs no module at all and behaves the same on 5.1 and 7.
    $tmp = [IO.Path]::GetTempFileName()
    try {
        Invoke-WebRequest -Uri $Url -OutFile $tmp -UseBasicParsing -TimeoutSec 40
        return [System.IO.File]::ReadAllBytes($tmp)
    }
    finally {
        Remove-Item -Force $tmp -ErrorAction SilentlyContinue
    }
}

function Get-HttpStatus([string]$Url) {
    try {
        $response = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec 40
        return [int]$response.StatusCode
    }
    catch {
        $response = $_.Exception.Response
        if ($null -ne $response) { return [int]$response.StatusCode }
        return 0
    }
}

function Get-FrontVersionIds {
    Push-Location $shaFrontDir
    try {
        # wrangler's text output has no "Version ID:" label and lists the oldest
        # deployment first, so read --json and take the newest deployment's
        # versions (highest traffic share first). Full 36-char UUIDs.
        $preference = $ErrorActionPreference
        try {
            # Windows PowerShell can throw for native stderr even when it is
            # redirected. This read is judged by Wrangler's exit code.
            $ErrorActionPreference = "Continue"
            $nodeRunner = "node"
            $wranglerEntry = $Script:WranglerEntry
            $out = (& $nodeRunner $wranglerEntry deployments list --json 2>$null | Out-String)
        }
        finally { $ErrorActionPreference = $preference }
        if ($LASTEXITCODE -ne 0) { return @() }
        try { $deps = @($out | ConvertFrom-Json | ForEach-Object { $_ }) } catch { return @() }
        if ($deps.Count -eq 0) { return @() }
        $latest = $deps | Sort-Object { [datetime]$_.created_on } -Descending | Select-Object -First 1
        return @($latest.versions | Sort-Object { [double]$_.percentage } -Descending | ForEach-Object { [string]$_.version_id })
    }
    finally { Pop-Location }
}

function Invoke-FrontRollbackCommand([string]$NodeRunner, [string]$WranglerEntry, [string]$Directory, [string]$Version, [int]$TimeoutSeconds) {
    # `wrangler rollback` asks for a message and then for a confirmation, which
    # is why the release used to sit on a prompt in a failure path. The current
    # rollback command defines both `--message` (skips the message and
    # confirmation prompts) and `--yes` (accepts the prompt defaults), so both
    # are passed here.
    #
    # The call runs through a generated .cmd wrapper: the npx path carries
    # spaces, and one quoted line inside a batch file is simpler to get right
    # than cmd /c nesting. The wrapper sends wrangler's output to a file (no
    # pipe to deadlock on, no PowerShell stream encoding in the way), and the
    # bounded WaitForExit plus a tree kill means a stalled rollback cannot hold
    # STEP 6 open: the caller records the timeout and moves on.
    #
    # The npx runner and directory are plain parameters — no $Script:-qualified
    # variable may reach the npx call arguments (npx.ps1 re-parse trap).
    if (-not $env:ComSpec) { throw "FRONT_ROLLBACK_FAIL: ComSpec is not set; cannot run wrangler rollback" }
    $work = Join-Path ([IO.Path]::GetTempPath()) ("padiem-rollback-" + [Guid]::NewGuid().ToString("N").Substring(0, 8))
    New-Item -ItemType Directory -Path $work -Force | Out-Null
    $wrapper = Join-Path $work "rollback.cmd"
    $logPath = Join-Path $work "rollback.log"
    try {
        $command = "`"{0}`" `"{1}`" rollback {2} --message release-step-failure --yes > `"{3}`" 2>&1" -f $NodeRunner, $WranglerEntry, $Version, $logPath
        # The wrapper is read by cmd.exe in the ANSI code page, so write it in
        # exactly that — [Text.Encoding]::Default is UTF-8 under PowerShell 7
        # and would garble a non-ASCII temp path.
        $ansi = [Text.Encoding]::GetEncoding([Globalization.CultureInfo]::CurrentCulture.TextInfo.ANSICodePage)
        [IO.File]::WriteAllText($wrapper, "@echo off`r`n" + $command + "`r`n", $ansi)
        $psi = New-Object System.Diagnostics.ProcessStartInfo
        $psi.FileName = $env:ComSpec
        $psi.Arguments = '/d /s /c ""{0}""' -f $wrapper
        $psi.WorkingDirectory = $Directory
        $psi.UseShellExecute = $false
        $psi.CreateNoWindow = $true
        $process = [System.Diagnostics.Process]::Start($psi)
        if (-not $process.WaitForExit($TimeoutSeconds * 1000)) {
            # Kill the whole tree (cmd -> npx -> node); leaving it behind would
            # keep a rollback running after the release already moved on.
            try { & taskkill /T /F /PID $process.Id 2>&1 | Out-Null } catch { }
            if (-not $process.HasExited) { try { $process.Kill() } catch { } }
            [void]$process.WaitForExit(5000)
            return [pscustomobject]@{ TimedOut = $true; Output = "" }
        }
        $output = ""
        if (Test-Path -LiteralPath $logPath) {
            $output = [string](Get-Content -LiteralPath $logPath -Raw -ErrorAction SilentlyContinue)
        }
        return [pscustomobject]@{ TimedOut = $false; Output = $output.TrimEnd() }
    }
    finally {
        Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction SilentlyContinue
    }
}

function Invoke-FrontRollbackIfNeeded {
    # Step 6: any failure after the front deploy puts the previous Version
    # back; the summary records it. The recorded version can be missing when
    # the failure lands before step 3 stored it — re-read the deployments list
    # once instead of silently skipping the rollback. The version travels in a
    # LOCAL variable: no call argument may carry a $Script:-qualified variable
    # (the npx.ps1 re-parse trap, see $Script:Npx above).
    if (-not $Script:FrontDeployed) { return }
    $rollbackVersion = $Script:PrevFrontVersion
    if (-not $rollbackVersion) {
        $rollbackVersion = @(Get-FrontVersionIds)[0]
    }
    if (-not $rollbackVersion) {
        Write-Info "FRONT_ROLLBACK_SKIPPED: no previous Version ID resolvable"
        Add-Summary "FRONT_ROLLBACK_SKIPPED=no_version_id"
        return
    }
    Write-Info "rolling the front back to $rollbackVersion"
    $nodeRunner = "node"
    $wranglerEntry = $Script:WranglerEntry
    $rollback = Invoke-FrontRollbackCommand -NodeRunner $nodeRunner -WranglerEntry $wranglerEntry -Directory $shaFrontDir -Version $rollbackVersion -TimeoutSeconds $Script:RollbackTimeoutSeconds
    if ($rollback.Output) { Write-Host $rollback.Output }
    if ($rollback.TimedOut) {
        Write-Info "FRONT_ROLLBACK_TIMEOUT: wrangler rollback did not finish within $($Script:RollbackTimeoutSeconds)s; continuing"
        Add-Summary "FRONT_ROLLBACK_TIMEOUT=$($Script:RollbackTimeoutSeconds)s"
        return
    }
    Add-Summary "FRONT_ROLLED_BACK_TO=$rollbackVersion"
}

# -- release audit log: the script owns the number (#7350) -------------------
# The runner used to pick the release_NN.log number by hand and two
# same-numbered writes on 2026-11-10 destroyed existing audit logs.
function Get-ReleaseLogMaxNumber([string]$Dir) {
    # The number sequence is shared by all three log kinds: the next release
    # takes max(existing .log, .dryrun.log, .failed.log) + 1.
    $max = 0
    Get-ChildItem -Path (Join-Path $Dir "release_*.log") -File -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -match '^release_(\d+)(\.dryrun|\.failed)?\.log$' } |
        ForEach-Object { $n = [int]$Matches[1]; if ($n -gt $max) { $max = $n } }
    return $max
}

function Resolve-ReleaseLogPath([string]$Given, [string]$Dir, [switch]$DryRun) {
    if ($Given) {
        if (Test-Path -LiteralPath $Given) {
            throw "RELEASE_LOG_FAIL: -LogPath '$Given' already exists; a release log is never overwritten (pick another name or omit -LogPath)"
        }
        $parent = Split-Path -Parent $Given
        if (-not (Test-Path -LiteralPath $parent)) {
            throw "RELEASE_LOG_FAIL: -LogPath directory does not exist: $parent"
        }
        return $Given
    }
    # A dry-run transcript carries the .dryrun marker so the 10-minute guard
    # can tell it apart from a real release attempt (see Get-RecentReleaseLogs).
    $suffix = ""
    if ($DryRun) { $suffix = ".dryrun" }
    $n = (Get-ReleaseLogMaxNumber $Dir) + 1
    $candidate = Join-Path $Dir ("release_{0}{1}.log" -f $n, $suffix)
    while (Test-Path -LiteralPath $candidate) {
        $n = $n + 1
        $candidate = Join-Path $Dir ("release_{0}{1}.log" -f $n, $suffix)
    }
    return $candidate
}

function Test-ReleaseLogFinished([string]$Path) {
    # Inspect only the tail; do not print transcript contents. A missing or
    # unreadable terminal marker must not release the concurrency guard.
    try {
        $tail = @(Get-Content -LiteralPath $Path -Encoding UTF8 -Tail 120 -ErrorAction Stop)
    }
    catch { return $false }

    # A caught failure can be followed by a rollback that is still running.
    # A later progress marker supersedes the earlier termination marker.
    $finished = $false
    foreach ($line in $tail) {
        if ($line -match '^\s*(?:STEP (?:[1-5]|2b)/6(?:\s|$)|rolling the front back to\s)') {
            $finished = $false
        }
        elseif ($line -match '^\s*(?:STEP 6/6 report\s*$|release complete(?:;|$))' -or
                $line -match '^\s*(?:Exception:\s*|PS>TerminatingError\([^)]*\):\s*"?|\+\s*throw\s+"?)?(?:STEP\d+_FAIL|RELEASE_LOG_FAIL):' -or
                $line -match '^\s*(?:Windows )?PowerShell (?:transcript end|(?:\uB300\uD654 \uB0B4\uC6A9 )?\uAE30\uB85D \uB05D)\s*$') {
            $finished = $true
        }
    }
    return $finished
}

function Get-RecentReleaseLogs([string]$Dir) {
    # Only recent real-run logs without a terminal marker can be in progress.
    # A dry-run never blocks the real deploy that immediately follows it.
    $cutoff = (Get-Date).AddMinutes(-10)
    return @(Get-ChildItem -Path (Join-Path $Dir "release_*.log") -File -ErrorAction SilentlyContinue |
        Where-Object { $_.LastWriteTime -ge $cutoff -and $_.Name -match '^release_\d+(\.failed)?\.log$' -and
            -not (Test-ReleaseLogFinished $_.FullName) })
}

function Invoke-Com2Capture([string]$RemoteCommand) {
    # Get-Com2Journal's shape for arbitrary capture: output travels back as
    # lines, failures throw. Used only for non-secret reads (git refs, env
    # NAMES); the AI-check credential VALUES move straight into the child
    # process environment and are never printed or written anywhere.
    $out = & ssh -i $Script:Com2SshKey -o BatchMode=yes -o LogLevel=ERROR -o ConnectTimeout=10 $Script:Com2SshTarget $RemoteCommand 2>$null
    if ($LASTEXITCODE -ne 0) {
        throw "COM2 command failed (exit $LASTEXITCODE): $RemoteCommand"
    }
    return ($out -join "`n")
}

function Resolve-PostDeployAiNeed([string]$SummaryLine) {
    # 'already-verified' when the COM2 deploy unit itself produced an AI
    # verdict: ai:PASS or ai:DEGRADED (11-24, external model delay). A
    # degraded verdict is still a verdict, so spending another model call
    # during the same delay is not useful. A skipped unit reports ai:SKIP —
    # and checkout-only summaries carry no ai token at all — so the release
    # cannot end without a fresh verdict.
    if ($SummaryLine -match 'ai:(PASS|DEGRADED)') { return 'already-verified' }
    return 'run-check'
}

function Get-PreviousReleaseSha([string]$Dir, [string]$CurrentLogPath) {
    # The previous completed release's pinned SHA, read back from its own
    # audit log. Only a log that reached "release complete" counts: a failed
    # or still-running release proves nothing about what is serving now.
    # Any doubt returns $null and the caller deploys everything.
    try {
        $resolved = [System.IO.Path]::GetFullPath($CurrentLogPath)
    }
    catch { return $null }
    $logs = @(Get-ChildItem -Path $Dir -Filter "release_*.log" -File -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -match '^release_\d+\.log$' -and $_.FullName -ne $resolved } |
        Sort-Object LastWriteTime -Descending)
    foreach ($log in $logs) {
        try {
            $lines = @(Get-Content -LiteralPath $log.FullName -Encoding UTF8 -ErrorAction Stop)
        }
        catch { continue }
        $text = $lines -join "`n"
        # Transcript lines carry a two-space indent from Write-Info; the
        # markers are matched with optional leading whitespace (the same
        # shape Test-ReleaseLogFinished accepts).
        if ($text -notmatch '(?m)^\s*release complete(?:;|$)') { continue }
        $shaMatch = [regex]::Match($text, '(?m)^\s*release SHA = ([0-9a-f]{40}) ')
        if ($shaMatch.Success) { return $shaMatch.Groups[1].Value }
    }
    return $null
}

function Get-Com2RunningShas {
    # Both live links point into per-SHA mirrors. Read them independently:
    # one unreadable link must not hide the other link's actual commit, and
    # an empty value makes the caller deploy instead of trusting the record.
    $chat = ""
    try {
        $rawChat = Invoke-Com2Capture "wsl readlink -f /opt/padiem/chat-com2/app"
        $chatMatch = [regex]::Match("$rawChat", '[0-9a-f]{40}')
        if ($chatMatch.Success) { $chat = $chatMatch.Value }
    }
    catch { $chat = "" }

    $b14 = ""
    try {
        $rawB14 = Invoke-Com2Capture "wsl readlink -f /opt/padiem/b14/app"
        $b14Match = [regex]::Match("$rawB14", '[0-9a-f]{40}')
        if ($b14Match.Success) { $b14 = $b14Match.Value }
    }
    catch { $b14 = "" }

    return [pscustomobject]@{ Chat = $chat; B14 = $b14 }
}

function Test-Com2ExcludedPath([string]$Path) {
    # Mirror of deploy_path_exclusion in deploy/host-com2/deploy_from_main.sh:
    # test, documentation and sample-environment changes never justify a
    # service restart on COM2. Keep the two lists in step by hand.
    $base = $Path.Substring($Path.LastIndexOf("/") + 1)
    if ($Path -match '(^|/)tests?/') { return $true }
    if ($base -match '^test_.*\.py$' -or $base -match '^.*_test\.py$' -or
        $base -eq 'conftest.py' -or $base -eq 'pytest.ini' -or $base -like '*.test.mjs' -or
        $base -eq '.env.example' -or $base -eq '.gitignore' -or $base -eq 'progress.md') {
        return $true
    }
    if ($Path -match '(^|/)docs/') { return $true }
    if ($base -like '*.md') { return $true }
    return $false
}

function Test-FrontInputPath([string]$Path) {
    # Everything STEP 3 (front Worker) and STEP 4 (pages mirror) actually
    # ship: the front app tree, the static tree both surfaces serve, the
    # pages build, and the stamper this script copies into the extraction.
    # The release script itself counts too: a changed stamper copy rides
    # along with it, and an ambiguous script change must deploy, not skip.
    return ($Path -like 'apps/padiem-chat-front/*' -or
            $Path -like 'apps/padiem-chat/static/*' -or
            $Path -like 'apps/padiem-chat-pages/*' -or
            $Path -eq 'deploy/chat-release/stamp_index_html.mjs' -or
            $Path -eq 'deploy/chat-release/release_chat.ps1')
}

function Get-ReleaseSkipPlan([string]$PreviousSha, [string]$ShaCommit, [string]$RepoRoot,
        $RunningSha = $null, $B14RunningSha = $null) {
    # Changed-path verdicts for STEP 2 (COM2 unit) and STEP 3/4 (front/pages).
    # STEP 2b keeps its own served-version comparison and STEP 5 never skips.
    # The COM2 unit itself re-judges by content once launched; this plan only
    # avoids launching it when every changed path is a COM2-excluded one, and
    # avoids the front/pages redeploy only when their inputs are untouched.
    # Any doubt deploys: no previous SHA, a failed diff, or any path the
    # rules below do not prove irrelevant.
    $deployAll = @{ Com2 = 'deploy'; Front = 'deploy'; Reason = '' }
    if (-not $PreviousSha) {
        $deployAll.Reason = 'no-previous-sha'
        return $deployAll
    }
    $paths = @()
    try {
        $raw = & git -C $RepoRoot diff --name-only $PreviousSha $ShaCommit 2>$null
        if ($LASTEXITCODE -ne 0) {
            $deployAll.Reason = 'diff-failed'
            return $deployAll
        }
        if ($raw) { $paths = @($raw | ForEach-Object { "$($_)".Trim() } | Where-Object { $_ }) }
    }
    catch {
        $deployAll.Reason = 'diff-failed'
        return $deployAll
    }
    $frontNeeded = @($paths | Where-Object { Test-FrontInputPath $_ }).Count -gt 0
    $com2Needed = @($paths | Where-Object { -not (Test-Com2ExcludedPath $_) }).Count -gt 0
    $plan = @{
        Com2 = $(if ($com2Needed) { 'deploy' } else { 'skip' })
        Front = $(if ($frontNeeded) { 'deploy' } else { 'skip' })
        Reason = $(if (-not $com2Needed -and -not $frontNeeded) { 'unchanged-inputs' } else { 'changed-inputs' })
    }
    # #9894: the record alone never proves what Chat, B14, or the static
    # surfaces are serving. If either measured live link is unreadable or
    # differs from the completed record, both COM2 and front/pages deploy.
    # Reusing the previous asset stamp in that state would make STEP 5 compare
    # against the stale release instead of the SHA being released now.
    $runningUnknown = (($null -ne $RunningSha -and -not $RunningSha) -or
        ($null -ne $B14RunningSha -and -not $B14RunningSha))
    $runningMismatch = (($RunningSha -and $RunningSha -ne $PreviousSha) -or
        ($B14RunningSha -and $B14RunningSha -ne $PreviousSha))
    if (($plan.Com2 -eq 'skip' -or $plan.Front -eq 'skip') -and
        ($runningUnknown -or $runningMismatch)) {
        $plan.Com2 = 'deploy'
        $plan.Front = 'deploy'
        $plan.Reason = $(if ($runningUnknown) { 'running-sha-unknown' } else { 'running-sha-mismatch' })
    }
    return $plan
}

function Get-ReleaseAssetVersion([string]$FrontAction, [string]$PreviousSha,
        [string]$ShaCommit, [switch]$DryRun) {
    # Only a genuine front skip keeps the old live stamp for STEP 5. Any
    # front deploy, including a live-SHA mismatch repair, uses this SHA.
    if (-not $DryRun -and $FrontAction -eq 'skip' -and $PreviousSha) {
        return $PreviousSha.Substring(0, 8)
    }
    return $ShaCommit.Substring(0, 8)
}

function Get-Com2QaCredentials {
    # The AI check authenticates the public origin with the QA pair from
    # COM2's /etc/padiem/qa-smoke.env — the same file the deploy unit sources.
    # The values land in the child process environment only.
    $raw = Invoke-Com2Capture "wsl cat /etc/padiem/qa-smoke.env"
    $credentials = @{}
    foreach ($line in ($raw -split "`r?`n")) {
        if ($line -match '^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$') {
            # /etc/padiem/qa-smoke.env keeps the values single-quoted for the
            # shell that sources it. The check process needs the raw value: a
            # quoted password reached the login as a wrong password and the
            # release stopped at ai:FAIL qa_login_refused (release_114/117).
            $value = $Matches[2].Trim()
            if ($value.Length -ge 2) {
                $first = $value.Substring(0, 1)
                $last = $value.Substring($value.Length - 1, 1)
                if (($first -eq "'" -and $last -eq "'") -or ($first -eq '"' -and $last -eq '"')) {
                    $value = $value.Substring(1, $value.Length - 2)
                }
            }
            $credentials[$Matches[1]] = $value
        }
    }
    if (-not $credentials.ContainsKey("QA_DEPLOY_USERNAME") -or
        -not $credentials.ContainsKey("QA_DEPLOY_PASSWORD")) {
        throw "STEP2_FAIL: the COM2 qa-smoke env does not carry the AI-check credentials (QA_DEPLOY_USERNAME/PASSWORD)"
    }
    return $credentials
}

function Invoke-PostDeployAiCheck {
    # Runs the release's post_deploy_ai_answer_check.py from COM1 against the
    # public origin. ai:PASS passes; ai:DEGRADED (the provider stayed slow
    # after the bounded retries) also passes but is reported by name. Every
    # other failure mode — non-200, empty answer, any other error code —
    # stops the release; -Force has no path into this function's callers.
    param(
        [string]$ScriptPath,
        [string]$BaseUrl,
        [scriptblock]$CredentialLoader
    )
    $credentials = & $CredentialLoader
    foreach ($key in $credentials.Keys) { Set-Item -Path ("env:" + $key) -Value $credentials[$key] }
    $output = (& python $ScriptPath --base-url $BaseUrl 2>&1 | Out-String).Trim()
    if ($output -match 'ai:PASS') {
        Write-Info "post-deploy AI check = PASS"
        return 'PASS'
    }
    # Bounded code shape only; a bare "ai:DEGRADED" with no code is not a
    # verdict and falls through to STEP2_FAIL.
    if ($output -match 'ai:DEGRADED\s+error_code=([a-z][a-z0-9_]{0,80})') {
        $code = $Matches[1]
        Write-Info "post-deploy AI check = DEGRADED error_code=$code (external model delay)"
        return 'DEGRADED'
    }
    $head = $output.Substring(0, [Math]::Min(200, $output.Length))
    throw "STEP2_FAIL: post-deploy AI check did not pass (output: $head)"
}

function Invoke-WorkerReleaseSmoke([string]$SmokeScript) {
    $credentials = Get-Com2QaCredentials
    $savedUsername = $env:QA_SMOKE_USERNAME
    $savedPassword = $env:QA_SMOKE_PASSWORD
    try {
        $env:QA_SMOKE_USERNAME = $credentials["QA_DEPLOY_USERNAME"]
        $env:QA_SMOKE_PASSWORD = $credentials["QA_DEPLOY_PASSWORD"]
        & python -B $SmokeScript | ForEach-Object { Write-Info $_; Add-Summary $_ }
        if ($LASTEXITCODE -ne 0) { throw "STEP2_FAIL: post-Worker login or voice smoke failed" }
    }
    finally {
        $env:QA_SMOKE_USERNAME = $savedUsername
        $env:QA_SMOKE_PASSWORD = $savedPassword
    }
}

$Script:LogDir = $env:USERPROFILE
if (-not $Script:LogDir) { $Script:LogDir = $env:HOME }
if (-not $Script:LogDir) {
    throw "RELEASE_LOG_FAIL: no user profile directory (USERPROFILE/HOME) to hold the release audit log"
}
$recentLogs = Get-RecentReleaseLogs $Script:LogDir
if ($recentLogs.Count -gt 0) {
    $recentNames = ($recentLogs | ForEach-Object { $_.Name }) -join ', '
    if ($DryRun) {
        Write-Info "WARNING: unfinished release log(s) written in the last 10 minutes ($recentNames) — another release may be in progress; a real run stops here unless -Force (a dry-run only warns)"
    }
    elseif (-not $Force) {
        throw "RELEASE_LOG_FAIL: unfinished release log(s) written in the last 10 minutes ($recentNames) — another release may be in progress. Pass -Force to release anyway."
    }
    else {
        Write-Info "unfinished release log(s) written in the last 10 minutes ($recentNames) — continuing on -Force"
    }
}
$Script:ReleaseLogPath = Resolve-ReleaseLogPath $LogPath $Script:LogDir -DryRun:$DryRun
$null = Start-Transcript -Path $Script:ReleaseLogPath
Write-Info "release log = $Script:ReleaseLogPath (the script owns the number; existing files are never overwritten)"

# Resolve the npx runner INSIDE the transcript so the audit log carries the
# host decision — and a RELEASE_OS_FAIL stops the release before STEP 1 with
# the reason in the log, not just on the console.
$Script:Npx = Resolve-NpxRunner
Write-Info "npx runner = $Script:Npx (host probe: $([System.Environment]::OSVersion.Platform))"
$Script:WranglerVersion = Get-PinnedWranglerVersion (Join-Path $PSScriptRoot "wrangler-version.txt")
$wranglerResolved = Resolve-WranglerEntry -NpxRunner $Script:Npx -WranglerVersion $Script:WranglerVersion
$Script:WranglerEntry = Assert-WranglerResolution $wranglerResolved $Script:WranglerVersion
Assert-WranglerPreflight -NodeRunner "node" -WranglerEntry $Script:WranglerEntry -WranglerVersion $Script:WranglerVersion

# (가): resolve the Cloudflare account BEFORE any wrangler deployments-list
# call. Get-FrontVersionIds runs in step 3; with more than one account in the
# stored wrangler login a bare call fails there and the release stops without
# a rollback point (release_32, 2026-11-10). The value stays local to this
# process and is never printed.
if ($env:CLOUDFLARE_ACCOUNT_ID -and $env:CLOUDFLARE_ACCOUNT_ID -ne $Script:CloudflareAccountId) {
    throw "STEP1_FAIL: configured Cloudflare account does not match the Chat release account"
}
$env:CLOUDFLARE_ACCOUNT_ID = $Script:CloudflareAccountId

# -- pre-flight freshness (SHA-staleness guard) -----------------------------
# 2026-11-09: release_49 pinned a stale COM1 origin/main (d4c7316) while COM2's
# freshly fetched origin/main had already advanced past it; deploy_from_main
# refused with SHA_NOT_ORIGIN_MAIN deep inside the systemd unit, and the
# release paid its whole 60x15s poll window before failing. Freshness is now
# enforced here, before any unit exists: (a) refresh COM1's own origin/main so
# the pin is taken from fresh refs; (b) verify the pinned SHA is part of the
# COM2-side origin/main history (which the launcher would fetch anyway) and
# abort in seconds with an actionable message if the pin is off-main entirely.
# Main moving ahead of the pin is fine: the ancestor relation, not equality, is
# what keeps a stale or diverged pin out.
function Fetch-OriginFresh {
    $fetched = Invoke-GithubRead "git_fetch" { & git -C $RepoRoot fetch -q origin } -MaxRetries $(if ($DryRun) { 0 } else { -1 })
    if ($fetched.Code -ne 0) {
        if ($DryRun) {
            # No deploy risk in dry-run: pin from the refs we have.
            Write-Info "[DRYRUN] git fetch origin failed; pinning from the local refs (the COM2 origin/main check still guards every real run)."
        }
        else {
            throw "STEP1_FAIL: git fetch origin failed; refusing to pin from stale refs. Check network/origin, then rerun."
        }
    }
    else {
        Write-Info "git fetch origin ok (origin/main refreshed)"
    }
}

# ── step 1 ───────────────────────────────────────────────────────────────────
Write-Step "1/6 resolve and pin the release commit"
Fetch-OriginFresh
function Resolve-CommitRef([string]$Ref) {
    # CI checkouts (actions/checkout, depth 1) carry no origin/main ref: fall
    # back main -> HEAD so the dry-run contract runs anywhere.
    foreach ($candidate in @($Ref, "origin/main", "main", "HEAD")) {
        if (-not $candidate) { continue }
        $resolved = & git -C $RepoRoot rev-parse --verify --quiet "$candidate^{commit}" 2>$null
        if ($LASTEXITCODE -eq 0 -and $resolved) { return ("$resolved").Trim() }
    }
    throw "STEP1_FAIL: could not resolve a commit for '$Ref'"
}
$mainCommit = Resolve-CommitRef "origin/main"
$shaCommit = Resolve-CommitRef $Sha
& git -C $RepoRoot merge-base --is-ancestor $shaCommit $mainCommit 2>$null
if ($LASTEXITCODE -ne 0) {
    Stop-ReleaseShaNotMain $Sha $shaCommit $mainCommit
}
Write-Info "release SHA = $shaCommit (on main history)"
Add-Summary "SHA=$shaCommit"

# Changed-path skip plan (-Full turns it off). The previous SHA comes from
# the last completed release log; without one everything deploys. STEP 5
# verification and the post-deploy AI check are never part of the plan.
$Script:PreviousReleaseSha = $null
$Script:SkipPlan = @{ Com2 = 'deploy'; Front = 'deploy'; Reason = 'full-forced' }
if ($Full) {
    Write-Info "skip plan: full deploy forced (-Full)"
    Add-Summary "SKIP_PLAN=full prev=forced"
}
else {
    $Script:PreviousReleaseSha = Get-PreviousReleaseSha (Split-Path $Script:ReleaseLogPath -Parent) $Script:ReleaseLogPath
    $Script:SkipPlan = Get-ReleaseSkipPlan $Script:PreviousReleaseSha $shaCommit $RepoRoot
    if (-not $DryRun -and ($Script:SkipPlan.Com2 -eq 'skip' -or $Script:SkipPlan.Front -eq 'skip')) {
        # Re-judge every remaining skip against both live links (#9894): the
        # completed log can name a SHA that one service is not actually using,
        # and the front can be stale from the same interrupted release.
        $runningShas = Get-Com2RunningShas
        $Script:SkipPlan = Get-ReleaseSkipPlan $Script:PreviousReleaseSha $shaCommit $RepoRoot -RunningSha $runningShas.Chat -B14RunningSha $runningShas.B14
        $chatRunningShown = $(if ($runningShas.Chat) { $runningShas.Chat.Substring(0, 8) } else { 'unknown' })
        $b14RunningShown = $(if ($runningShas.B14) { $runningShas.B14.Substring(0, 8) } else { 'unknown' })
        Write-Info "com2 running sha = chat:$chatRunningShown b14:$b14RunningShown (skips re-judged against the host)"
    }
    $prevShown = $(if ($Script:PreviousReleaseSha) { $Script:PreviousReleaseSha.Substring(0, 8) } else { 'none' })
    Write-Info "skip plan: com2=$($Script:SkipPlan.Com2) front=$($Script:SkipPlan.Front) prev=$prevShown reason=$($Script:SkipPlan.Reason)"
    Add-Summary "SKIP_PLAN com2=$($Script:SkipPlan.Com2) front=$($Script:SkipPlan.Front) prev=$prevShown reason=$($Script:SkipPlan.Reason)"
}

if ($DryRun) {
    Write-Info "[DRYRUN] step 1 passed; no deployment will happen below."
}

# ── step 2 ───────────────────────────────────────────────────────────────────
Write-Step "2/6 COM2 deploy (deploy_from_main.sh --apply via systemd-run, dep17.sh shape)"
$unitName = "padiem-chat-release-{0}" -f (Get-Date -Format "yyyyMMddHHmmss")
# The launcher is generated as a literal sh file and uploaded base64-encoded:
# systemd-run needs -p "WorkingDirectory=..." plus a nested /bin/bash -c, and
# PS 5.1 -> ssh -> cmd -> wsl quoting cannot carry that reliably. One small
# file on the COM2 side carries the real quoting instead.
$remoteShTemplate = @'
#!/bin/sh
# Generated by release_chat.ps1 - one-shot COM2 release launcher.
set -eu
OPS=/opt/padiem/com2-deploy/ops
SHA="__SHA__"
UNIT="__UNIT__"
n=0
until git -C "$OPS" fetch -q origin; do
  rc=$?
  n=$((n + 1))
  [ "$n" -le 5 ] || exit 1
  echo "GITHUB_RETRY=com2_launcher_git_fetch attempt=$n reason=exit_$rc"
  sleep $((n * 3))
done
git -C "$OPS" cat-file -e "$SHA^{commit}"
# The ops working tree is still on the PREVIOUS release: the deploy script
# only moves that checkout to $SHA inside its own run, and it reads its own
# HEAD as the previous release. Running the worktree copy therefore always
# runs the previous release's script (release 680: the new cron_timer word and
# its timer pause were missing from the summary). Run the script of the
# commit being released, taken from the git object.
#
# The extracted script runs as root, so it lives in a fresh 0700 directory
# under /run made by mktemp - not in the world-writable /tmp. The unit removes
# that directory on exit (success or failure); the extract must succeed and
# be non-empty before the unit is started.
LAUNCH_DIR_BASE="${PADIEM_COM2_LAUNCHER_DIR:-/run}"
RUN_DIR=$(mktemp -d "$LAUNCH_DIR_BASE/padiem-deploy.XXXXXX")
SCRIPT="$RUN_DIR/deploy_from_main.sh"
if ! git -C "$OPS" show "$SHA:deploy/host-com2/deploy_from_main.sh" > "$SCRIPT" || [ ! -s "$SCRIPT" ]; then
  echo "COM2_LAUNCHER_FAILED reason=script_extract_failed unit=$UNIT"
  rm -rf -- "$RUN_DIR"
  rm -f -- "$0"
  exit 1
fi
chmod 0700 "$SCRIPT"
if ! systemd-run --unit="$UNIT" --collect --quiet -p "WorkingDirectory=$OPS" \
  /bin/bash -c "trap 'rm -rf -- $RUN_DIR' EXIT; bash $SCRIPT $SHA --apply --ops-checkout $OPS"; then
  echo "COM2_LAUNCHER_FAILED reason=unit_start_failed unit=$UNIT"
  rm -rf -- "$RUN_DIR"
  rm -f -- "$0"
  exit 1
fi
rm -f -- "$0"
'@
$remoteSh = $remoteShTemplate.Replace("__SHA__", $shaCommit).Replace("__UNIT__", $unitName)
# LF only: the template inherits this file's CRLF on Windows checkouts and
# sh would read "set -eu\r". The file goes up with scp (the same path dep17.sh
# uses) because a pipe or ">" inside the ssh command is parsed by cmd.exe on
# COM2, not by wsl. It lands in the COM2 user's home and runs with plain
# "bash <file>", exactly like "ssh ... bash dep17.sh".
$remoteSh = $remoteSh -replace "`r`n", "`n"
$remoteShPath = "padiem-release-$unitName.sh"

if ($DryRun) {
    Write-Info "[DRYRUN] would fetch origin on COM2 and verify the pinned SHA is part of COM2-side origin/main history before launching the unit (aborts only if the pin is not on main at all)"
    Write-Info "[DRYRUN] after the COM2 summary, the post-deploy AI check runs unconditionally — an ai:SKIP unit (same-SHA rerun, -Force or not) cannot end the release without a fresh AI verdict"
}
else {
    $com2Main = Get-Com2OriginMain
    Write-Info "COM2 origin/main = $com2Main"
    if (-not (Test-Com2ShaOnMain $shaCommit)) {
        throw "STEP2_FAIL: pinned release SHA ($shaCommit) is not part of COM2 origin/main ($com2Main) history; the pin is off-main or unknown. Rerun release_chat.ps1 to re-fetch and re-pin, or pass -Sha $com2Main"
    }
}

if (-not $DryRun -and $Script:SkipPlan.Com2 -eq 'skip') {
    # Every changed path is COM2-excluded (tests/docs/samples): the COM2
    # unit would end NO_SERVICE_CHANGES without touching a service, so the
    # launch and its journal poll are skipped. The ai:SKIP summary below
    # keeps the unconditional post-deploy AI check in force — skipping the
    # unit never skips the AI verdict.
    Write-Info "STEP 2/6 SKIP(unchanged: COM2 대상 변경 없음, prev=$($Script:PreviousReleaseSha), reason=$($Script:SkipPlan.Reason))"
    $summaryLine = "chat:SKIP p01:SKIP b14:SKIP queue:SKIP executor:SKIP ai:SKIP tools_serialization:SKIP file-lane:SKIP"
    Write-Info "COM2_DEPLOY_SUMMARY=$summaryLine"
    Add-Summary "COM2_DEPLOY_SUMMARY=$summaryLine"
    Assert-Com2DeploySummary $summaryLine
    if ((Resolve-PostDeployAiNeed $summaryLine) -eq 'run-check') {
        $aiScript = Join-Path $RepoRoot (Join-Path ".github" (Join-Path "scripts" "post_deploy_ai_answer_check.py"))
        if (-not (Test-Path -LiteralPath $aiScript)) {
            throw "STEP2_FAIL: the post-deploy AI check script is missing from the release checkout ($aiScript)"
        }
        $aiResult = Invoke-PostDeployAiCheck -ScriptPath $aiScript -BaseUrl "https://chat.padiem.net" -CredentialLoader ${function:Get-Com2QaCredentials}
        Add-Summary "AI_CHECK=$aiResult (COM1 side)"
    }
}
elseif ($DryRun) {
    Write-Info "[DRYRUN] launcher sh uploaded to $remoteShPath would be:"
    foreach ($line in ($remoteSh -split "`n")) { Write-Info "    | $line" }
    Write-Info "[DRYRUN] would run: scp -i $Script:Com2SshKey -o BatchMode=yes <local LF copy> $($Script:Com2SshTarget):$remoteShPath"
    Write-Info "[DRYRUN] would run: ssh ... `"bash $remoteShPath`""
    Write-Info "[DRYRUN] then poll: wsl journalctl -u $unitName -o cat -n 400 (max $($Script:PollMaxRounds)x$($Script:PollSeconds)s) for COM2_DEPLOY_SUMMARY=... chat:PASS"
}
else {
    $localSh = Join-Path ([IO.Path]::GetTempPath()) $remoteShPath
    [IO.File]::WriteAllText($localSh, $remoteSh, (New-Object Text.UTF8Encoding $false))
    try {
        & scp -i $Script:Com2SshKey -o BatchMode=yes -o LogLevel=ERROR -o ConnectTimeout=10 $localSh "$($Script:Com2SshTarget):$remoteShPath"
        if ($LASTEXITCODE -ne 0) { throw "COM2 launcher upload failed (scp exit $LASTEXITCODE)" }
    }
    finally { Remove-Item -LiteralPath $localSh -Force -ErrorAction SilentlyContinue }
    Invoke-Com2 "bash $remoteShPath"
    Write-Info "systemd unit $unitName started; polling the journal (max $($Script:PollMaxRounds)x$($Script:PollSeconds)s)"
    $summaryLine = $null
    $inactiveRounds = 0
    $maintenanceWarned = $false
    for ($round = 0; $round -lt $Script:PollMaxRounds; $round++) {
        Start-Sleep -Seconds $Script:PollSeconds
        $journal = Get-Com2Journal $unitName
        if ($null -eq $journal) {
            # release_392: one stuck ssh read stalled the whole release. Drop
            # only this round; the next round starts a fresh bounded ssh.
            Write-Info "poll round $($round + 1)/$($Script:PollMaxRounds): journal read timed out or failed; dropping this round"
            continue
        }
        if (-not $maintenanceWarned -and $journal -match '(?m)^COM2_DEPLOY_MESH_MAINTENANCE=WARN\s*$') {
            Write-Warning "감독기 표식 명령에 실패했습니다. 배포 상태 확인을 계속합니다."
            $maintenanceWarned = $true
        }
        $match = [regex]::Match($journal, "COM2_DEPLOY_SUMMARY=(.+)")
        if ($match.Success) { $summaryLine = $match.Groups[1].Value.Trim(); break }
        # The unit may still be copying a large worktree when the old 15-minute
        # window expired. Keep waiting while it is active; once it has ended
        # and the journal still has no summary, a few rounds are enough to
        # flush the last lines before failing.
        $unitState = Get-Com2UnitState $unitName
        if ($unitState -eq "active") { $inactiveRounds = 0 }
        elseif ($unitState -eq "inactive" -or $unitState -eq "failed") { $inactiveRounds++ }
        # "unknown" (a dropped probe round) neither resets nor advances the
        # grace count; the next answered round decides.
        if ($inactiveRounds -ge $Script:PollInactiveGraceRounds) { break }
    }
    if (-not $summaryLine) {
        $tail = Get-Com2Journal $unitName
        if ($null -eq $tail) { $tail = "" }
        Write-Host $tail
        throw "STEP2_FAIL: no COM2_DEPLOY_SUMMARY after unit $unitName ended (state=$unitState)"
    }
    Write-Info "COM2_DEPLOY_SUMMARY=$summaryLine"
    Add-Summary "COM2_DEPLOY_SUMMARY=$summaryLine"
    # #8010: the file-lane installer is never run by this release. When this
    # SHA changes the file-lane source, the deploy unit reports the approval
    # action; carry it into the report so the next step is visible.
    if ($journal -match 'FILE_LANE_INSTALL_ACTION=APPROVAL_REQUIRED') {
        Add-Summary "FILE_LANE_INSTALL=APPROVAL_REQUIRED"
        Write-Info "file-lane source changed: installer needs approval (not run here)"
    }
    Assert-Com2DeploySummary $summaryLine
    # The COM2 scheduled timer was running and could not be started again after
    # the deploy. The services already run the new release, so this is a
    # warning: it stays in the release summary with the command that starts it.
    if ($summaryLine -match "(^|\s)cron_timer:ERROR(\s|$)") {
        Add-Summary "CRON_TIMER_WARNING=COM2 scheduled timer not restarted after the deploy"
        Add-Summary "CRON_TIMER_ACTION=systemctl start padiem-chat-cron-com2.timer (on COM2)"
        Write-Info "WARNING: the COM2 scheduled timer could not be started again after the deploy; start it with: systemctl start padiem-chat-cron-com2.timer"
    }
    # 11-24: a provider delay reads as ai:DEGRADED, never ai:FAIL, so the
    # validation above passes it through. Name it in the log as well — the
    # full summary line with its error_code is already in Add-Summary above.
    if ($summaryLine -match 'ai:DEGRADED') {
        Write-Info "COM2 AI check DEGRADED (external model delay); verdict kept in the summary"
    }
    # (release_70/71 hole): a -Force rerun lands on the same COM2 SHA, the
    # deploy unit reports ai:SKIP — or a checkout-only summary carries no ai
    # token at all — and the release went green without a single AI verdict.
    # The post-deploy AI check is unconditional on this side: -Force lifts
    # only the 10-minute guard, never this check. When the COM2 unit already
    # produced ai:PASS, that verdict stands and no second AI call is spent.
    if ((Resolve-PostDeployAiNeed $summaryLine) -eq 'run-check') {
        $aiScript = Join-Path $RepoRoot (Join-Path ".github" (Join-Path "scripts" "post_deploy_ai_answer_check.py"))
        if (-not (Test-Path -LiteralPath $aiScript)) {
            throw "STEP2_FAIL: the post-deploy AI check script is missing from the release checkout ($aiScript)"
        }
        $aiResult = Invoke-PostDeployAiCheck -ScriptPath $aiScript -BaseUrl "https://chat.padiem.net" -CredentialLoader ${function:Get-Com2QaCredentials}
        Add-Summary "AI_CHECK=$aiResult (COM1 side)"
    }
    elseif ($summaryLine -match 'ai:DEGRADED') {
        Write-Info "post-deploy AI check = DEGRADED (the COM2 deploy unit produced the verdict)"
        Add-Summary "AI_CHECK=DEGRADED (COM2 unit)"
    }
    else {
        Write-Info "post-deploy AI check = PASS (the COM2 deploy unit produced the verdict)"
        Add-Summary "AI_CHECK=PASS (COM2 unit)"
    }
}

# ── step 2b ──────────────────────────────────────────────────────────────────
Write-Step "2b/6 private STT and Chat edge Worker workflows"
$workerScript = Join-Path $PSScriptRoot "release_workers.py"
$workerArgs = @("--repo", $RepoRoot, "--target-sha", $shaCommit, "--npx", $Script:Npx, "--wrangler-entry", $Script:WranglerEntry)
if (-not $DryRun) { $workerArgs += "--apply" }
& python -B -u $workerScript @workerArgs | ForEach-Object { Write-Info $_; Add-Summary $_ }
if ($LASTEXITCODE -ne 0) { throw "STEP2_FAIL: Worker release stopped; see the recorded run and recovery guidance" }
if ($DryRun -and $Script:Summary.Contains("WORKER_SMOKE_REQUIRED=YES")) {
    Write-Info "[DRYRUN] would verify signed-in status and voice transcription after the Worker workflows"
}
elseif (-not $DryRun -and $Script:Summary.Contains("WORKER_SMOKE_REQUIRED=YES")) {
    try {
        Invoke-WorkerReleaseSmoke (Join-Path $PSScriptRoot "release_worker_smoke.py")
    }
    catch {
        Write-Info "WORKER_RECOVERY=Use the recorded previous versions and the release README."
        throw
    }
}

# ── step 3 ───────────────────────────────────────────────────────────────────
Write-Step "3/6 front Worker (padiem-chat-front) test, version pin, deploy"

# Static blobs for the step 5 comparison come from the pinned SHA, not the
# working tree: git archive extracts them read-only. Zip + Expand-Archive on
# purpose — PATH-resolved tar is not the same binary on every machine. The
# extraction also carries apps/padiem-chat-pages so step 4 builds the mirror
# from the pinned SHA, and it keeps the repo-relative layout, which makes the
# front's [assets] path (../padiem-chat/static) resolve inside the extraction.
$tmpRoot = Join-Path ([System.IO.Path]::GetTempPath()) ("chat-release-" + [System.Guid]::NewGuid().ToString("N").Substring(0, 8))
New-Item -ItemType Directory -Path $tmpRoot | Out-Null
$archiveZip = Join-Path $tmpRoot "release.zip"
& git -C $RepoRoot archive --format=zip -o $archiveZip $shaCommit -- apps/padiem-chat-front apps/padiem-chat/static apps/padiem-chat-pages
if ($LASTEXITCODE -ne 0) { throw "STEP3_FAIL: git archive failed" }
Expand-Archive -Path $archiveZip -DestinationPath $tmpRoot -Force
# The extracted pages build (post-merge) imports the stamper from deploy/;
# the archive pins the SHA's app trees, so the running script ships its own
# stamper copy into the extraction (identical bytes on a clean main checkout).
New-Item -ItemType Directory -Path (Join-Path $tmpRoot "deploy/chat-release") -Force | Out-Null
Copy-Item $Script:Stamper (Join-Path $tmpRoot "deploy/chat-release/stamp_index_html.mjs") -Force
$shaFrontDir = Join-Path $tmpRoot "apps/padiem-chat-front"
$shaPagesDir = Join-Path $tmpRoot "apps/padiem-chat-pages"
$shaStaticDir = Join-Path $tmpRoot "apps/padiem-chat/static"
# The front's wrangler.toml points [assets] at ../padiem-chat/static; that
# relative walk must exist inside the extraction or the deploy would ship a
# stale/empty asset set.
if (-not (Test-Path (Join-Path $shaFrontDir "../padiem-chat/static/index.html"))) {
    throw "STEP3_FAIL: [assets] relative path broken inside the extraction ($shaFrontDir)"
}

# Version-stamp a COPY of the pinned static tree: every local script/link
# reference in the HTML entries gains ?v=<8-char sha> and every JS/CSS
# literal that loads another static file carries the same version, so a
# deploy is a fresh cache key for already-open tabs and mobile browsers.
# The repository files stay untouched; the stamped copy ships via the
# wrangler --assets override below and pins the step 5 comparison. The
# stamper (stamp_index_html.mjs) is archived into the extraction too: the
# extracted pages build imports it. Kept in a separate file so this script
# only orchestrates.
# STEP 3/4 skips keep serving the previous release's stamp, so the comparison
# copy uses that old version. Every actual front deploy uses the current SHA,
# including a deploy forced by a live-SHA mismatch or unknown link.
$assetVersion = Get-ReleaseAssetVersion $Script:SkipPlan.Front $Script:PreviousReleaseSha $shaCommit -DryRun:$DryRun
$stampStaticDir = Join-Path $tmpRoot "stamped-static"
Copy-Item $shaStaticDir $stampStaticDir -Recurse
& node $Script:Stamper $stampStaticDir $assetVersion
if ($LASTEXITCODE -ne 0) { throw "STEP3_FAIL: index.html asset stamping failed" }
Write-Info "asset version stamp = $assetVersion"
Add-Summary "ASSET_VERSION=$assetVersion"

Push-Location $shaFrontDir
$Script:FrontDeployed = $false
$Script:PrevFrontVersion = $null
$Script:NewFrontVersion = $null
try {
    if (-not $DryRun -and $Script:SkipPlan.Front -eq 'skip') {
        Write-Info "STEP 3/6 SKIP(unchanged: front·static·pages 입력 무변경, prev=$($Script:PreviousReleaseSha), reason=$($Script:SkipPlan.Reason))"
        Add-Summary "FRONT_DEPLOY=SKIP(unchanged)"
    }
    else {
    & node --test test/worker.test.mjs
    if ($LASTEXITCODE -ne 0) { throw "STEP3_FAIL: node --test test/worker.test.mjs failed" }

    $prevIds = @(Get-FrontVersionIds)
    if ($prevIds.Count -eq 0) {
        if ($DryRun) {
            Write-Info "[DRYRUN] current front Version ID unreadable on this machine (wrangler auth needed); a real run aborts here unless it resolves - no rollback point, no deploy."
        }
        else {
            throw "STEP3_FAIL: could not read the current front Version ID (Version ID를 못 읽음); no rollback point, refusing to deploy"
        }
    }
    else {
        $Script:PrevFrontVersion = $prevIds[0]
        Write-Info "previous front Version ID = $($Script:PrevFrontVersion)"
        Add-Summary "FRONT_VERSION_PREV=$($Script:PrevFrontVersion)"
    }

    if ($DryRun) {
        Write-Info "[DRYRUN] would run: npx --yes wrangler@$($Script:WranglerVersion) deploy --keep-vars --assets $stampStaticDir (account $($Script:CloudflareAccountId))"
    }
    else {
        $env:CLOUDFLARE_ACCOUNT_ID = $Script:CloudflareAccountId
        # The stamped static copy replaces the wrangler.toml [assets] directory
        # for this deploy: the Worker ships the version-stamped index.html.
        $nodeRunner = "node"
        $wranglerEntry = $Script:WranglerEntry
        & $nodeRunner $wranglerEntry deploy --keep-vars --assets $stampStaticDir
        if ($LASTEXITCODE -ne 0) { throw "STEP3_FAIL: wrangler deploy failed" }
        $Script:FrontDeployed = $true
        $newIds = @(Get-FrontVersionIds)
        if ($newIds.Count -gt 0 -and $newIds[0] -ne $Script:PrevFrontVersion) {
            $Script:NewFrontVersion = $newIds[0]
        }
        Write-Info "front deployed; new Version ID = $(if ($Script:NewFrontVersion) { $Script:NewFrontVersion } else { '(unparsed; see deploy output)' })"
        Add-Summary "FRONT_VERSION_NEW=$($Script:NewFrontVersion)"
    }
    }
}
catch {
    Invoke-FrontRollbackIfNeeded
    Pop-Location
    throw
}
Pop-Location

# ── steps 4 and 5 ────────────────────────────────────────────────────────────
# Pages mirror then surface verification. A FRONT failure (chat.padiem.net
# itself) rolls the front back — a half-released screen is worse than the
# previous one. A PAGES-MIRROR-ONLY failure must not touch the front: the
# mirror is a convenience host, so it is recorded as PAGES_VERIFY_FAIL and the
# release exits 1 with the front still serving.
#
# STEP 4 captures the immutable per-deployment host from wrangler's output;
# STEP 5 compares that snapshot when present and falls back to the production
# alias alone when the output cannot be parsed.
$Script:PagesDeploymentUrl = $null
try {
    Write-Step "4/6 pages mirror (padiem-chat.pages.dev)"
    if (-not $DryRun -and $Script:SkipPlan.Front -eq 'skip') {
        Write-Info "STEP 4/6 SKIP(unchanged: front·static·pages 입력 무변경, prev=$($Script:PreviousReleaseSha), reason=$($Script:SkipPlan.Reason))"
        Add-Summary "PAGES_DEPLOY=SKIP(unchanged)"
    }
    elseif ($DryRun) {
        Write-Info "[DRYRUN] would run (in $shaPagesDir): node build.mjs ; npx --yes wrangler@$($Script:WranglerVersion) pages deploy dist --project-name $Script:PagesProject --branch main"
        Write-Info "[DRYRUN] then read the immutable deployment host from that output for the STEP 5 snapshot comparison (production alias only when absent)"
    }
    else {
        Push-Location $shaPagesDir
        try {
            # build.mjs stamps dist/index.html with the same asset version as
            # the Worker copy, so both surfaces answer identical bytes.
            $env:PADIEM_ASSET_VERSION = $assetVersion
            & node build.mjs
            if ($LASTEXITCODE -ne 0) { throw "STEP4_FAIL: pages build failed" }
            # The pages project travels in a LOCAL variable: no call argument
            # may carry a $Script:-qualified variable (the npx.ps1 re-parse
            # trap, see $Script:Npx above).
            $pagesProject = $Script:PagesProject
            # Capture the output so the deployment host can be read, without
            # PS 5.1's NativeCommandError: a redirected native stderr becomes
            # an ErrorRecord, and under the release-wide
            # $ErrorActionPreference=Stop that fails the step (measured: both
            # `2>&1 | Out-String` and `*>` throw with wrangler's progress
            # stream). Continue is scoped to the call and restored at once;
            # the exit code is checked immediately after.
            $releaseEap = $ErrorActionPreference
            $ErrorActionPreference = "Continue"
            try {
                $nodeRunner = "node"
                $wranglerEntry = $Script:WranglerEntry
                $pagesDeployOutput = ([string](& $nodeRunner $wranglerEntry pages deploy dist --project-name $pagesProject --branch main 2>&1 | Out-String)).TrimEnd()
                $pagesExit = $LASTEXITCODE
            }
            finally { $ErrorActionPreference = $releaseEap }
            if ($pagesDeployOutput) { Write-Host $pagesDeployOutput }
            if ($pagesExit -ne 0) { throw "STEP4_FAIL: wrangler pages deploy failed" }
            $Script:PagesDeploymentUrl = Get-PagesDeploymentUrl $pagesDeployOutput $pagesProject
            if ($Script:PagesDeploymentUrl) {
                Write-Info "pages deployment snapshot = $($Script:PagesDeploymentUrl)"
                Add-Summary "PAGES_DEPLOYMENT=$($Script:PagesDeploymentUrl)"
            }
            else {
                Write-Info "PAGES_DEPLOYMENT_UNPARSED: no deployment host in the wrangler output; verifying the production alias only"
                Add-Summary "PAGES_DEPLOYMENT=unparsed"
            }
        }
        finally { Pop-Location }
    }

    Write-Step "5/6 verify the release surfaces"
    $verify = New-Object System.Collections.Generic.List[string]
    $Script:PagesVerifyFailed = New-Object System.Collections.Generic.List[string]

    # A single-element pair list must be comma-preserved: @(@("a", "b"))
    # FLATTENS in PowerShell and $pair[1] becomes the second CHARACTER of the
    # host ("h"), which the verify then requests as a bogus host (the 4th
    # deploy's STEP5_FAIL). Two-or-more element lists iterate correctly.
    $frontStatusPairs = @(
        @("chat.padiem.net /health", "$Script:PublicHost/health"),
        @("chat.padiem.net /privacy", "$Script:PublicHost/privacy")
    )
    $frontAssetHosts = @(,@("chat.padiem.net", "$Script:PublicHost"))
    $pagesStatusPairs = @(,@("padiem-chat.pages.dev /privacy", "$Script:PagesHost/privacy"))
    $pagesAssetHosts = @(,@("padiem-chat.pages.dev", $Script:PagesHost))

    if ($DryRun) {
        # Expand the URL list without sending anything: this is what the
        # contract test asserts the shape of.
        Write-Info "[DRYRUN] would verify:"
        foreach ($pair in $frontStatusPairs) { Write-Info "  GET $($pair[1]) (expect 200)" }
        foreach ($pair in $frontAssetHosts) {
            Write-Info "  GET $($pair[1])/index.html (expect sha256 == the pinned SHA static; re-check while an older ?v= answers, up to $Script:PagesAliasAttempts attempts, $Script:PagesAliasRetrySeconds s apart)"
            Write-Info "  GET $($pair[1])/chat-transport.js (expect sha256 == the pinned SHA static; re-check while the previous release's file answers, up to $Script:PagesAliasAttempts attempts, $Script:PagesAliasRetrySeconds s apart; only after index.html passes)"
        }
        Write-Info "  check: workers/domains chat.padiem.net -> $Script:FrontWorker"
        foreach ($pair in $pagesStatusPairs) { Write-Info "  GET $($pair[1]) (expect 200)" }
        foreach ($pair in $pagesAssetHosts) {
            foreach ($asset in @("chat-transport.js", "index.html")) {
                Write-Info "  GET $($pair[1])/$asset (expect sha256 == the pinned SHA static)"
            }
        }
        Write-Info "  check: pages deployment snapshot /index.html when wrangler printed the deployment host"
        Write-Info "  snapshot re-check: exact hash, up to $Script:PagesSnapshotAttempts attempts, $Script:PagesSnapshotRetrySeconds s apart"
        Write-Info "  alias re-check: only while an older ?v= answers (up to $Script:PagesAliasAttempts attempts, $Script:PagesAliasRetrySeconds s apart)"
    }
    else {
        foreach ($pair in $frontStatusPairs) {
            $status = Get-HttpStatus $pair[1]
            $verify.Add("$($pair[0])=$status") | Out-Null
            if ($status -ne 200) { throw "STEP5_FAIL: $($pair[0]) returned $status" }
        }

        foreach ($pair in $frontAssetHosts) {
            # Public host surface: index.html first, then chat-transport.js.
            # index.html is compared against the STAMPED copy (the bytes both
            # surfaces must serve); chat-transport.js against its pinned blob.
            # Both re-check only while the previous deployment still answers;
            # an index.html failure stops before the transport file is read.
            $pinnedIndex = Get-FileSha256Hex (Join-Path $stampStaticDir "index.html")
            $pinnedTransport = Get-FileSha256Hex (Join-Path $stampStaticDir "chat-transport.js")
            $frontChecks = @(Invoke-FrontSurfaceVerify -PinnedIndex $pinnedIndex -PinnedTransport $pinnedTransport -PreviousSha $Script:PreviousReleaseSha -Version $assetVersion)
            foreach ($check in $frontChecks) {
                $asset = [string]$check.Asset
                $pinned = $pinnedTransport
                if ($asset -like "*.html") { $pinned = $pinnedIndex }
                $ok = [bool]$check.Matched
                $verifyLine = "$($pair[0])/$asset sha256=$(if ($ok) { 'match' } else { 'MISMATCH' }) attempts=$($check.Attempts)"
                $verify.Add($verifyLine) | Out-Null
                if (-not $ok) {
                    Write-Info $verifyLine
                    throw "STEP5_FAIL: $($pair[0])/$asset sha256 mismatch (live $($check.Hash) vs sha $pinned) ($($check.Failure) after $($check.Attempts) attempt(s))"
                }
            }
        }

        Use-WranglerLoginForReadOnlyApi
        if (-not $env:CLOUDFLARE_API_TOKEN) {
            throw "STEP5_FAIL: CLOUDFLARE_API_TOKEN missing in the environment (read-only domains check; the value is never printed)"
        }
        $domains = Invoke-RestMethod `
            -Uri "https://api.cloudflare.com/client/v4/accounts/$($Script:CloudflareAccountId)/workers/domains?hostname=chat.padiem.net" `
            -Headers @{ Authorization = "Bearer $env:CLOUDFLARE_API_TOKEN" } `
            -TimeoutSec 40
        $entries = @($domains.result | Where-Object { $_.hostname -eq "chat.padiem.net" })
        if ($entries.Count -ne 1 -or $entries[0].service -ne $Script:FrontWorker) {
            throw "STEP5_FAIL: chat.padiem.net custom domain is not on $Script:FrontWorker"
        }
        $verify.Add("workers/domains chat.padiem.net=$($entries[0].service)") | Out-Null

        # PAGES mirror checks: the mirror is a convenience host (the front
        # Worker owns chat.padiem.net), so a mirror-only failure must NOT roll
        # the front back — it is recorded as PAGES_VERIFY_FAIL and fails the
        # release with exit 1 after the summary.
        if ($Script:PagesDeploymentUrl) {
            # The immutable deployment host answers with the tree that was
            # uploaded, but right after `wrangler pages deploy` returns its
            # propagation can trail briefly (release 652: first check
            # mismatched, a later check matched). Re-check the exact pinned
            # hash at a fixed interval; the same mismatch after the window
            # stays a PAGES_VERIFY_FAIL.
            $snapshotPinned = Get-FileSha256Hex (Join-Path $stampStaticDir "index.html")
            $snapshot = Invoke-PagesSnapshotVerify -Pinned $snapshotPinned -BaseUrl $Script:PagesDeploymentUrl
            $verify.Add("pages deployment snapshot/index.html sha256=$(if ($snapshot.Matched) { 'match' } else { 'MISMATCH' }) attempts=$($snapshot.Attempts)") | Out-Null
            if (-not $snapshot.Matched) {
                $Script:PagesVerifyFailed.Add("deployment snapshot index.html sha256 mismatch") | Out-Null
            }
        }
        foreach ($asset in @("chat-transport.js", "index.html")) {
            # The pages build stamps dist with the same ?v=<sha8>, so the
            # mirror must serve the STAMPED bytes too.
            # A mirror fetch error must stay a mirror failure; it must never
            # escape into the catch below that rolls the front back.
            $pinned = Get-FileSha256Hex (Join-Path $stampStaticDir $asset)
            if ($asset -like "*.html") {
                # The production alias can answer from the outgoing deployment
                # for a short window, and its ?v= names that deployment. Re-check
                # ONLY while an older stamp answers — a same-version byte
                # difference, a missing stamp or a fetch error fails at once.
                $alias = Invoke-PagesAliasVerify -Pinned $pinned -Version $assetVersion
                $verify.Add("padiem-chat.pages.dev/$asset sha256=$(if ($alias.Matched) { 'match' } else { 'MISMATCH' }) attempts=$($alias.Attempts)") | Out-Null
                if (-not $alias.Matched) {
                    $Script:PagesVerifyFailed.Add("$asset sha256 mismatch ($($alias.Failure) after $($alias.Attempts) attempt(s))") | Out-Null
                }
                continue
            }
            try { $liveHash = Get-LiveAssetSha256 ($Script:PagesHost + "/" + $asset) $asset }
            catch { $liveHash = "fetch_error:" + $_.Exception.GetType().Name }
            $ok = $liveHash -eq $pinned
            $verify.Add("padiem-chat.pages.dev/$asset sha256=$(if ($ok) { 'match' } else { 'MISMATCH' })") | Out-Null
            if (-not $ok) {
                $Script:PagesVerifyFailed.Add("$asset sha256 mismatch") | Out-Null
            }
        }
        try { $pagesPrivacy = Get-HttpStatus ($Script:PagesHost + "/privacy") } catch { $pagesPrivacy = 0 }
        $verify.Add("padiem-chat.pages.dev/privacy=$pagesPrivacy") | Out-Null
        if ($pagesPrivacy -ne 200) {
            $Script:PagesVerifyFailed.Add("/privacy returned $pagesPrivacy") | Out-Null
        }
    }
}
catch {
    # Store the ORIGINAL failure first, then roll back: a rollback failure must
    # never replace the step failure in the log (2026-11-10: the rollback
    # crash hid the STEP4 pages failure completely and the release ended
    # without any failure reason).
    $releaseFailure = $_
    try { Invoke-FrontRollbackIfNeeded }
    catch {
        Write-Host "FRONT_ROLLBACK_FAILED: $($_.Exception.Message)"
        Add-Summary "FRONT_ROLLBACK_FAILED"
    }
    throw $releaseFailure
}

foreach ($line in $verify) { Write-Info $line; Add-Summary "VERIFY $line" }
if ($Script:PagesVerifyFailed.Count -gt 0) {
    foreach ($line in $Script:PagesVerifyFailed) {
        Write-Info "PAGES_VERIFY_FAIL: $line"
        Add-Summary "PAGES_VERIFY_FAIL $line"
    }
}

# ── step 6 ───────────────────────────────────────────────────────────────────
Write-Step "6/6 report"
if ($Script:PagesVerifyFailed.Count -gt 0) {
    Write-Info "the front is intact; the pages mirror regressed — investigate before the next release"
}
Write-Info "release complete; the summary below is the deploy record"
Show-Summary
if (-not $DryRun -and $Script:PagesVerifyFailed.Count -eq 0) {
    # #7847 4번: 성공한 배포분 '새 소식' 초안 후보를 파일로 남긴다. 게시는 하지
    # 않는다. 이 단계가 실패해도 배포 결과(종료 코드)는 바뀌지 않는다.
    Write-NewsDraftCandidates -RepoRoot $Script:RepoRoot -Sha $shaCommit -ReleaseLogPath $Script:ReleaseLogPath
}
if ($DryRun) {
    Write-Host "DRYRUN: nothing was deployed."
}
try { Stop-Transcript | Out-Null } catch { }
if ($Script:PagesVerifyFailed.Count -gt 0) { exit 1 }
