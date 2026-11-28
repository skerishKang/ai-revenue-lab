<#
.SYNOPSIS
  Connect this Windows PC to one PADIEM account (#5573 PR-4b).

.DESCRIPTION
  One path, one prompt: type the pairing code the browser showed you, and this
  script asks PADIEM for the installer link and the tag that belongs to that
  code, then installs the agent the way the double-click program does - the
  downloaded agent is copied into %ProgramFiles%\PADIEM, the one "Mesh Agent"
  service is registered from there with -install (a re-run updates it in
  place; a second service is never registered), it is started, and the
  service's own status is read back. The server recognises the tag in the
  agent's name and finishes the pairing - this PC never has to name itself,
  and no account password is ever asked for or stored here.

  It then provisions the optional user-session helper: the deployment's
  versioned helper EXE is downloaded, its SHA-256 checked, and it is placed in
  %ProgramData%\Padiem with a 32-byte secret, a per-user ONLOGON/Limited task
  and a local helper-status.json. That folder is locked first (#7564): only
  SYSTEM and administrators can write there, the console user can read and
  run, a folder another account made first is refused with its reason, and the
  secret is new on every install. A helper that cannot be provisioned never
  undoes the agent connection above.

  Nothing about the pairing is written to disk: the code, the tag and the link
  live in this process only. Re-running the script on an already-installed PC
  skips the download and re-submits the pairing for the code you type now.

.PARAMETER ChatOrigin
  The https origin of your PADIEM Chat, e.g. https://chat.padiem.net

.PARAMETER Code
  Never use this. It exists only so the automated check can exercise the
  validation path; a real run is always prompted, because a command-line value
  lands in shell history.

.EXAMPLE
  Set-ExecutionPolicy -Scope Process Bypass
  .\install-padiem-pc.ps1 -ChatOrigin https://chat.padiem.net
#>
[CmdletBinding()]
param(
  [string] $ChatOrigin = "",
  [string] $Code = "",
  [string] $AgentInstallDir = "${env:ProgramFiles(x86)}\Mesh Services",
  [switch] $DryRun
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$HandoffPath = "/api/pc/pairings/handoff"
$Copy = @{
  Prompt          = "PADIEM에서 표시한 12자리 연결 코드를 입력하세요 (화면에 표시되지 않습니다): "
  BadCode         = "연결 코드 형식이 올바르지 않습니다. 코드를 다시 확인하거나 새 코드를 발급하세요."
  BadOrigin       = "Chat 주소는 https로 시작해야 합니다."
  NotReady        = "서버가 아직 PC 연결 준비 중입니다. 잠시 후 다시 실행하세요."
  Renewing = "이 PC에는 에이전트가 이미 설치되어 있습니다. 같은 서비스 이름으로 갱신 설치합니다(중복 서비스 없음)."
  RenewalLinkMissing = "에이전트가 이미 설치되어 있습니다. 이 배포에는 갱신 설치에 쓰는 설치 링크가 아직 설정되지 않았습니다. 설정이 준비되면 다시 실행하세요."
  RenewalFailed = "에이전트 갱신 설치에 실패했습니다. 기존 연결 설정은 바뀌지 않았습니다. 다시 실행해 주세요."
  Installed       = "에이전트 설치를 시작했습니다. 이름에 연결 표식이 붙고 서버가 이 PC를 확인하면 연결이 완료됩니다."
  Waiting         = "서버 확인 대기 중 — PADIEM의 '내 PC 연결'에서 자동으로 '연결됨'으로 바뀝니다."
  LinkPending     = "이 PC에 에이전트가 아직 없고 서버가 아직 설치 링크를 내려주지 않았습니다. 설치 링크가 준비되면 이 프로그램을 다시 실행하세요. 연결 코드는 10분 안에 만료되니 새 코드로 다시 시도하세요."
  DryRunNote      = "(점검 실행: 설치 프로그램은 실행하지 않았습니다)"
  InstallFailed   = "에이전트 설치를 마치지 못했습니다. 잠시 후 다시 시도해 주세요."
  ElevationNeeded = "관리자 권한 승인 창이 나타나면 [예]를 눌러 주세요. 설치에는 관리자 권한이 필요합니다."
  ElevationRefused = "설치 권한이 거부되었습니다. 이 스크립트를 관리자 권한으로 다시 실행해 주세요."
  ElevationFailed = "PC 연결 설치 프로그램을 실행하지 못했습니다. 잠시 후 다시 시도해 주세요."
  HelperInstalled = "사용자 세션 도우미를 설치했습니다."
  HelperUnavailable = "사용자 세션 도우미는 설치하지 못했습니다. PC 연결은 계속 진행됩니다."
}

# ---- the agent install sequence the double-click program runs ----
# Measured on the tagged Windows agent of 2026-10-28 (PadiemPcConnect.cs):
# -fullinstall exited 0 and registered nothing, while -install registered the
# service from the folder it ran from. So the copy into the product's own
# folder under Program Files is this script's job, and -install runs from
# there - never -fullinstall, never out of a temp folder.
$PadiemAgentServiceName = "Mesh Agent"
# The durable folder lives under the real Program Files. A validation-only
# run on a host without it (CI Linux, pwsh) must reach its own refusal, not
# die here: the install walk below only runs on a Windows PC that has it.
$PadiemAgentDurableDir = if ($env:ProgramFiles) { Join-Path $env:ProgramFiles "PADIEM" } else { $null }
$PadiemAgentDurableExe = if ($PadiemAgentDurableDir) { Join-Path $PadiemAgentDurableDir "MeshAgent.exe" } else { $null }

function Set-PadiemAgentServiceRecovery {
  # Windows SCM restarts the existing service on unexpected termination.
  $sc = Join-Path $env:SystemRoot 'System32\sc.exe'
  if (-not (Test-Path -LiteralPath $sc -PathType Leaf)) { return $false }
  try {
    & $sc failure $PadiemAgentServiceName 'reset=' '86400' 'actions=' 'restart/5000/restart/5000/restart/5000' | Out-Null
    return ($LASTEXITCODE -eq 0)
  } catch { return $false }
}

function Install-PadiemAgentService {
  # Stops an existing service through the binary its own record names, copies
  # the downloaded agent into the durable folder, registers the same single
  # service from there with -install, starts it, and answers whether the
  # service is registered afterwards. Never registers a second service: the
  # name is the one constant above, so a re-run updates in place.
  param([string] $SourceExe, [string] $AgentName)
  $record = "HKLM:\SYSTEM\CurrentControlSet\Services\" + $PadiemAgentServiceName
  $item = Get-ItemProperty -Path $record -Name ImagePath -ErrorAction SilentlyContinue
  $registered = $null
  if ($item) { $registered = ([string] $item.ImagePath).Trim() }
  if ($registered) {
    if ($registered.StartsWith('"')) {
      $closing = $registered.IndexOf('"', 1)
      $registered = if ($closing -gt 1) { $registered.Substring(1, $closing - 1) } else { $null }
    } else {
      $space = $registered.IndexOf(' ')
      $registered = if ($space -ge 0) { $registered.Substring(0, $space) } else { $registered }
    }
  }
  if ($registered -and (Test-Path -LiteralPath $registered)) {
    # The stop is asked of the agent binary itself, the way the double-click
    # program does it; a refusal here is not a failure - the copy below
    # retries over a file a still-running agent holds.
    try {
      Start-Process -FilePath $registered -ArgumentList "-stop" -Wait -WindowStyle Hidden | Out-Null
    } catch { }
  }
  New-Item -ItemType Directory -Path $PadiemAgentDurableDir -Force | Out-Null
  $copied = $false
  for ($attempt = 0; $attempt -lt 3; $attempt++) {
    try {
      Copy-Item -LiteralPath $SourceExe -Destination $PadiemAgentDurableExe -Force
      $copied = $true
      break
    } catch {
      Start-Sleep -Seconds 1
    }
  }
  if (-not $copied) { return $false }
  try {
    $installed = Start-Process -FilePath $PadiemAgentDurableExe -ArgumentList @("-install", ('--agentName="' + $AgentName + '"')) -Wait -PassThru -WindowStyle Hidden
  } catch {
    return $false
  }
  if (-not $installed -or $installed.ExitCode -ne 0) { return $false }
  # -install registers; it does not launch. The start is what makes a fresh PC
  # answer the server's first call instead of waiting for the next restart.
  try {
    Start-Process -FilePath $PadiemAgentDurableExe -ArgumentList "-start" -Wait -WindowStyle Hidden | Out-Null
  } catch { }
  $service = Get-Service -Name $PadiemAgentServiceName -ErrorAction SilentlyContinue
  if ($service -and -not (Set-PadiemAgentServiceRecovery)) {
    Write-Warning "PC 연결 서비스의 Windows 복구 설정을 적용하지 못했습니다."
  }
  return ($null -ne $service)
}

function Register-PadiemHelperUpdater {
  $b=[Convert]::FromBase64String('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');$ms=[IO.MemoryStream]::new($b);$gz=[IO.Compression.GZipStream]::new($ms,[IO.Compression.CompressionMode]::Decompress);$reader=[IO.StreamReader]::new($gz);$source=$reader.ReadToEnd();$reader.Dispose();& ([scriptblock]::Create($source)) -Register -SourceText $source
}
# #8895: no watcher registration during new installations.
# ---- the user-session helper the one-click install also provisions ----
# The helper is a per-user process, not a service: it listens on this PC's
# named pipe and runs one request per process (see claw_connect.user_helper_service).
# It is optional. The MeshCentral agent above is the connection; a helper that
# cannot be provisioned here is recorded in helper-status.json and never undoes
# the agent install or asks for a second elevation.
$PadiemUserHelperTaskName = "PadiemUserSessionHelper"
$PadiemUserHelperTaskFolder = "\Padiem\"
$PadiemUserHelperFileName = "padiem-user-helper.exe"
$PadiemUserHelperStateDir = if ($env:ProgramData) { Join-Path $env:ProgramData "Padiem" } else { $null }
$PadiemUserHelperExe = if ($PadiemUserHelperStateDir) { Join-Path $PadiemUserHelperStateDir $PadiemUserHelperFileName } else { $null }
$PadiemUserHelperSecret = if ($PadiemUserHelperStateDir) { Join-Path $PadiemUserHelperStateDir "helper.secret" } else { $null }
$PadiemUserHelperStatus = if ($PadiemUserHelperStateDir) { Join-Path $PadiemUserHelperStateDir "helper-status.json" } else { $null }
# #7564: who may touch the helper's folder. The ProgramData folder lets every
# local account create files inside a child folder, so nothing here is left to
# inheritance: the folder, the program, the secret and the status each carry
# their own security descriptor. SYSTEM and the Administrators group have full
# control, the console user who runs the helper may read (and run), and no
# other account is named. Accounts are written as SIDs, never as display names
# a localized Windows spells differently. (No percent sign anywhere in this
# block: the server-rendered lane fills its template with one.)
$PadiemHelperSystemSid = "S-1-5-18"
$PadiemHelperAdministratorsSid = "S-1-5-32-544"
$PadiemHelperOwnerSid = $PadiemHelperAdministratorsSid

function Get-PadiemConsoleUser {
  param([ref] $Reason)
  # Never fall back to the elevated installer's identity.
  try {
    $computer = Get-CimInstance -ClassName Win32_ComputerSystem -ErrorAction Stop
    $name = [string] $computer.UserName
    if ($name -and $name -match '^[^\\/\s]+\\[^\\/\s]+$') { return $name }
    $Reason.Value = "wmi_no_user"
  } catch {
    $Reason.Value = "wmi_failed:" + $_.Exception.GetType().Name
  }
  try {
    if (-not ('PadiemSessionLookup' -as [type])) {
      Add-Type -ErrorAction Stop -TypeDefinition @'
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Text.RegularExpressions;
public static class PadiemSessionLookup
{
    const int WTSUserName = 5;
    const int WTSDomainName = 7;
    const int WTSClientProtocolType = 16;
    const int WTSActive = 0;
    const short RdpProtocol = 2;

    [StructLayout(LayoutKind.Sequential)]
    struct SessionInfo
    {
        public uint SessionId;
        public IntPtr StationName;
        public int State;
    }

    [DllImport("kernel32.dll")]
    static extern uint WTSGetActiveConsoleSessionId();

    [DllImport("wtsapi32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    static extern bool WTSQuerySessionInformation(IntPtr server, uint sessionId,
        int infoClass, out IntPtr buffer, out int bytes);

    [DllImport("wtsapi32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    static extern bool WTSEnumerateSessions(IntPtr server, int reserved,
        int version, out IntPtr sessions, out int count);

    [DllImport("wtsapi32.dll")]
    static extern void WTSFreeMemory(IntPtr buffer);

    static T Query<T>(uint sessionId, int infoClass, Func<IntPtr, int, T> read)
    {
        IntPtr buffer;
        int bytes;
        if (!WTSQuerySessionInformation(IntPtr.Zero, sessionId, infoClass, out buffer, out bytes))
            throw new System.ComponentModel.Win32Exception(Marshal.GetLastWin32Error());
        try { return read(buffer, bytes); }
        finally { WTSFreeMemory(buffer); }
    }

    static string SessionText(uint sessionId, int infoClass)
    {
        return Query<string>(sessionId, infoClass, delegate(IntPtr buffer, int bytes)
        {
            return bytes > 2 ? Marshal.PtrToStringUni(buffer) : "";
        });
    }

    public static bool ValidName(string name)
    {
        return !string.IsNullOrEmpty(name)
            && Regex.IsMatch(name, @"^[^\\/\s]+\\[^\\/\s]+$", RegexOptions.CultureInvariant);
    }

    static string SessionUser(uint sessionId)
    {
        string user = SessionText(sessionId, WTSUserName);
        string domain = SessionText(sessionId, WTSDomainName);
        string name = domain + "\\" + user;
        return ValidName(name) ? name : null;
    }

    public static string ConsoleUser()
    {
        uint sessionId = WTSGetActiveConsoleSessionId();
        return sessionId == uint.MaxValue ? null : SessionUser(sessionId);
    }

    // The cardinality is for sessions, not unique user names. Never choose
    // an arbitrary user if more than one remote desktop is active.
    public static uint? SingleRdpSession(IEnumerable<uint> ids)
    {
        uint? selected = null;
        foreach (uint id in ids)
        {
            if (selected.HasValue)
                throw new InvalidOperationException("ambiguous_active_rdp");
            selected = id;
        }
        return selected;
    }

    public static string RdpUser()
    {
        IntPtr sessions;
        int count;
        if (!WTSEnumerateSessions(IntPtr.Zero, 0, 1, out sessions, out count))
            throw new System.ComponentModel.Win32Exception(Marshal.GetLastWin32Error());
        try
        {
            List<uint> activeRdp = new List<uint>();
            int size = Marshal.SizeOf(typeof(SessionInfo));
            for (int i = 0; i < count; i++)
            {
                SessionInfo session = (SessionInfo)Marshal.PtrToStructure(
                    IntPtr.Add(sessions, checked(i * size)), typeof(SessionInfo));
                if (session.State != WTSActive || session.SessionId == 0) continue;
                short protocol = Query<short>(session.SessionId, WTSClientProtocolType,
                    delegate(IntPtr buffer, int bytes)
                    {
                        if (bytes < 2) throw new InvalidOperationException("invalid_wts_protocol");
                        return Marshal.ReadInt16(buffer);
                    });
                if (protocol == RdpProtocol) activeRdp.Add(session.SessionId);
            }
            uint? selected = SingleRdpSession(activeRdp);
            return selected.HasValue ? SessionUser(selected.Value) : null;
        }
        finally { WTSFreeMemory(sessions); }
    }

    public static string Resolve(Func<string> wmi, Func<string> console,
        Func<string> rdp, out string reason)
    {
        List<string> failures = new List<string>();
        Func<string>[] lookups = { wmi, console, rdp };
        string[] names = { "wmi", "wts_console", "wts_rdp" };
        for (int i = 0; i < lookups.Length; i++)
        {
            try
            {
                string user = lookups[i]();
                if (ValidName(user))
                {
                    reason = string.Join(";", failures.ToArray());
                    return user;
                }
                failures.Add(names[i] + "_no_user");
            }
            catch (Exception error)
            {
                // Type only: exception messages may contain account data.
                failures.Add(names[i] + "_failed:" + error.GetType().Name);
            }
        }
        reason = string.Join(";", failures.ToArray());
        return null;
    }
}
'@
    }
    $fallbackReason = ""
    $name = [PadiemSessionLookup]::Resolve(
      [Func[string]] { return $null },
      [Func[string]] { [PadiemSessionLookup]::ConsoleUser() },
      [Func[string]] { [PadiemSessionLookup]::RdpUser() },
      [ref] $fallbackReason)
    # The synthetic first lookup was already performed by Get-CimInstance.
    $Reason.Value += ($fallbackReason -replace '^wmi_no_user', '')
    return $name
  } catch {
    $Reason.Value += ";wts_failed:" + $_.Exception.GetType().Name
    return $null
  }
}

function Get-PadiemAccountSid {
  param([string] $Account)
  # The SID Windows resolves the account to. A name that does not resolve is
  # not an account this installer may grant anything to.
  try {
    $resolved = (New-Object System.Security.Principal.NTAccount($Account)).Translate([System.Security.Principal.SecurityIdentifier]).Value
    if ($resolved -match '^S-1-[0-9]+(-[0-9]+)+$') { return $resolved }
  } catch { }
  return $null
}

function Get-PadiemHelperDeviceId {
  param([string] $Tag)
  # The pairing tag is the identifier the server and this PC already share, so
  # it is the helper's device id by default. A tag that is not a safe raw id
  # gets a fresh 32-hex id; PR-3 reads whichever value this task carries out
  # of its own argument and derives the same pipe name from it.
  if ($Tag -and $Tag -match '^[A-Za-z0-9_.$:@+\-]{1,256}$') { return $Tag }
  return [guid]::NewGuid().ToString("N")
}

function Get-PadiemSha256 {
  param([string] $Path)
  $sha = [System.Security.Cryptography.SHA256]::Create()
  try {
    $stream = [System.IO.File]::OpenRead($Path)
    try {
      return ([BitConverter]::ToString($sha.ComputeHash($stream))).Replace("-", "").ToLowerInvariant()
    } finally { $stream.Dispose() }
  } finally { $sha.Dispose() }
}

function Get-PadiemHelperTrustedOwnerSids {
  # Whose folder this installer will work in: SYSTEM, the Administrators
  # group, and the administrator account running this very install - with
  # account control off, Windows records that account, not the group, as the
  # owner of what an administrator creates. A folder any other account made
  # first is never adopted.
  $trusted = @($PadiemHelperSystemSid, $PadiemHelperAdministratorsSid)
  try {
    $identity = [System.Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object System.Security.Principal.WindowsPrincipal($identity)
    if ($principal.IsInRole([System.Security.Principal.WindowsBuiltInRole]::Administrator)) {
      $trusted += $identity.User.Value
    }
  } catch { }
  return $trusted
}

function Get-PadiemHelperSddl {
  param([string] $Kind, [string] $UserSid)
  # One descriptor per kind of object. "P" cuts inheritance. The folder's
  # entries carry OICI, so a file created inside starts from the same three
  # accounts. 0x1200a9 is read and execute (folder, program); 0x120089 is
  # read (secret, status). Without a user only SYSTEM and Administrators stay.
  $pattern = '^S-1-[0-9]+(-[0-9]+)+$'
  if ($PadiemHelperOwnerSid -notmatch $pattern) { throw "padiem_helper_owner_sid" }
  if ($UserSid -and ($UserSid -notmatch $pattern)) { throw "padiem_helper_user_sid" }
  $inherit = if ($Kind -eq "folder") { "OICI" } else { "" }
  $rights = if ($Kind -eq "data") { "0x120089" } else { "0x1200a9" }
  $sddl = "O:" + $PadiemHelperOwnerSid + "D:PAI(A;" + $inherit + ";FA;;;" + $PadiemHelperSystemSid + ")(A;" + $inherit + ";FA;;;" + $PadiemHelperAdministratorsSid + ")"
  if ($UserSid) { $sddl += "(A;" + $inherit + ";" + $rights + ";;;" + $UserSid + ")" }
  return $sddl
}

function New-PadiemHelperSecurity {
  param([string] $Kind, [string] $UserSid)
  # The descriptor as the object the file APIs take. Only the owner and the
  # access list are set, so applying it never asks for the audit privilege.
  $security = if ($Kind -eq "folder") { New-Object System.Security.AccessControl.DirectorySecurity } else { New-Object System.Security.AccessControl.FileSecurity }
  $sections = [System.Security.AccessControl.AccessControlSections]::Owner -bor [System.Security.AccessControl.AccessControlSections]::Access
  $security.SetSecurityDescriptorSddlForm((Get-PadiemHelperSddl -Kind $Kind -UserSid $UserSid), $sections)
  return $security
}

function Get-PadiemHelperSecurityFacts {
  param($Security)
  # Owner, whether inheritance is cut, and every entry: what it takes to say
  # two descriptors grant the same things to the same accounts.
  $sid = [System.Security.Principal.SecurityIdentifier]
  $rules = @($Security.GetAccessRules($true, $true, $sid) | ForEach-Object {
    "{0}/{1}/{2}/{3}/{4}/{5}" -f $_.IdentityReference.Value, [int] $_.AccessControlType, [int] $_.FileSystemRights, [int] $_.InheritanceFlags, [int] $_.PropagationFlags, [int] $_.IsInherited
  } | Sort-Object)
  return "{0};{1};{2}" -f $Security.GetOwner($sid).Value, [int] $Security.AreAccessRulesProtected, ($rules -join ",")
}

function Test-PadiemHelperSecurity {
  param([string] $Path, [string] $Kind, [string] $UserSid)
  # Reads back what the disk holds. That the call which set a descriptor did
  # not fail is not the fact; the descriptor that is there now is. A link is
  # never the object this installer made.
  try {
    $item = Get-Item -LiteralPath $Path -Force
    if (($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) { return $false }
    if ($item.PSIsContainer -ne ($Kind -eq "folder")) { return $false }
    $actual = if ($Kind -eq "folder") { [System.IO.Directory]::GetAccessControl($Path) } else { [System.IO.File]::GetAccessControl($Path) }
    $expected = New-PadiemHelperSecurity -Kind $Kind -UserSid $UserSid
    return ((Get-PadiemHelperSecurityFacts $actual) -eq (Get-PadiemHelperSecurityFacts $expected))
  } catch {
    return $false
  }
}

function Test-PadiemHelperFolderAdoptable {
  param([string] $Path)
  # "" when the folder that is already there may be worked in, otherwise why
  # not. It is adopted only from an owner this installer trusts, and never
  # when it is a link that leads somewhere else.
  $item = Get-Item -LiteralPath $Path -Force
  if (-not $item.PSIsContainer) { return "state_dir_not_a_folder" }
  if (($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) { return "state_dir_is_a_link" }
  $owner = $null
  try {
    $owner = [System.IO.Directory]::GetAccessControl($Path).GetOwner([System.Security.Principal.SecurityIdentifier]).Value
  } catch { $owner = $null }
  if (-not $owner -or (@(Get-PadiemHelperTrustedOwnerSids) -notcontains $owner)) { return "state_dir_owner_untrusted" }
  return ""
}

function Protect-PadiemHelperStateDir {
  param([string] $Path, [string] $UserSid)
  # "" when the folder is this installer's own and locked, otherwise the reason
  # it will not be used. A folder that is not there is created already carrying
  # its descriptor - there is no moment it exists with the inherited one. A
  # folder that is there is checked before it is touched, and what the disk
  # holds afterwards is read back either way.
  $security = New-PadiemHelperSecurity -Kind "folder" -UserSid $UserSid
  if (Test-Path -LiteralPath $Path) {
    $refusal = Test-PadiemHelperFolderAdoptable -Path $Path
    if ($refusal) { return $refusal }
    try { [System.IO.Directory]::SetAccessControl($Path, $security) } catch { return "state_dir_acl_failed" }
  } else {
    try { [void] [System.IO.Directory]::CreateDirectory($Path, $security) } catch { return "state_dir_create_failed" }
  }
  if (-not (Test-PadiemHelperSecurity -Path $Path -Kind "folder" -UserSid $UserSid)) { return "state_dir_acl_unverified" }
  return ""
}

function New-PadiemHelperLockedFile {
  param([string] $Path, [string] $Kind, [string] $UserSid)
  # A write stream on a file that is created already carrying its descriptor.
  # CreateNew refuses a name that exists, so a file somebody left there is
  # never written through.
  $security = New-PadiemHelperSecurity -Kind $Kind -UserSid $UserSid
  return New-Object System.IO.FileStream($Path, [System.IO.FileMode]::CreateNew, [System.Security.AccessControl.FileSystemRights]::Write, [System.IO.FileShare]::None, 4096, [System.IO.FileOptions]::None, $security)
}

function Move-PadiemHelperFileIntoPlace {
  param([string] $Source, [string] $Target)
  # A rename inside the locked folder keeps the descriptor the new file was
  # created with. The old file is removed first, not replaced in place:
  # replacing would hand the new bytes to whatever owner and entries the old
  # file had. A file that was just in use can stay held for a moment after its
  # process ends; three short waits is the whole retry.
  for ($attempt = 0; ; $attempt++) {
    try {
      if (Test-Path -LiteralPath $Target) {
        [System.IO.File]::SetAttributes($Target, [System.IO.FileAttributes]::Normal)
        [System.IO.File]::Delete($Target)
      }
      [System.IO.File]::Move($Source, $Target)
      return
    } catch {
      if ($attempt -ge 3) { throw }
      Start-Sleep -Milliseconds 500
    }
  }
}

function Copy-PadiemHelperProgram {
  param([string] $Source, [string] $Target, [string] $Sha256, [string] $UserSid)
  # The program is copied into a new file that already carries its descriptor,
  # hashed where it now lies, and only then given its name. True when the
  # bytes that were placed are the reviewed ones.
  $pending = $Target + "." + [guid]::NewGuid().ToString("N") + ".new"
  try {
    $writer = New-PadiemHelperLockedFile -Path $pending -Kind "program" -UserSid $UserSid
    try {
      $reader = [System.IO.File]::OpenRead($Source)
      try { $reader.CopyTo($writer) } finally { $reader.Dispose() }
    } finally { $writer.Dispose() }
    if ((Get-PadiemSha256 -Path $pending) -ne $Sha256) { return $false }
    Move-PadiemHelperFileIntoPlace -Source $pending -Target $Target
    return $true
  } finally {
    if (Test-Path -LiteralPath $pending) { Remove-Item -LiteralPath $pending -Force -ErrorAction SilentlyContinue }
  }
}

function New-PadiemHelperSecret {
  param([string] $Path, [string] $UserSid)
  # 32 random bytes, written as 64 lowercase hex characters - the shape the
  # Connector's own provisioning lane already writes. Every install makes a new
  # one: a file that is already there is never read back or kept, because
  # whoever wrote it knows what is in it. The new file carries its descriptor
  # from the moment it exists and gets its name only once it is complete. The
  # value stays in this process and on this file; it is never written to the
  # console or the status.
  $bytes = New-Object byte[] 32
  $random = [System.Security.Cryptography.RandomNumberGenerator]::Create()
  try { $random.GetBytes($bytes) } finally { $random.Dispose() }
  $hex = -join ($bytes | ForEach-Object { $_.ToString("x2") })
  $payload = (New-Object System.Text.UTF8Encoding($false)).GetBytes($hex + "`n")
  $pending = $Path + "." + [guid]::NewGuid().ToString("N") + ".new"
  try {
    $stream = New-PadiemHelperLockedFile -Path $pending -Kind "data" -UserSid $UserSid
    try { $stream.Write($payload, 0, $payload.Length) } finally { $stream.Dispose() }
    Move-PadiemHelperFileIntoPlace -Source $pending -Target $Path
  } finally {
    if (Test-Path -LiteralPath $pending) { Remove-Item -LiteralPath $pending -Force -ErrorAction SilentlyContinue }
  }
}

function Stop-PadiemUserHelper {
  param([string] $HelperExe)
  # A helper that is still running keeps the old secret in memory and its
  # program file open, so a re-install ends it first: the task instance, then
  # any process still running this exact file. True when none is left and the
  # task record no longer says "running" - a start that Windows still counts
  # as a second instance would be ignored.
  try {
    Stop-ScheduledTask -TaskName $PadiemUserHelperTaskName -TaskPath $PadiemUserHelperTaskFolder -ErrorAction SilentlyContinue
  } catch { }
  $name = [System.IO.Path]::GetFileNameWithoutExtension($HelperExe)
  for ($attempt = 0; $attempt -lt 40; $attempt++) {
    $running = @()
    foreach ($process in @(Get-Process -Name $name -ErrorAction SilentlyContinue)) {
      $image = $null
      try { $image = $process.MainModule.FileName } catch { $image = $null }
      if ($image -and [string]::Equals($image, $HelperExe, [System.StringComparison]::OrdinalIgnoreCase)) { $running += $process }
    }
    if ($running.Count -eq 0) {
      $task = $null
      try {
        $task = Get-ScheduledTask -TaskName $PadiemUserHelperTaskName -TaskPath $PadiemUserHelperTaskFolder -ErrorAction SilentlyContinue
      } catch { $task = $null }
      if (-not $task -or ([string] $task.State -ne "Running")) { return $true }
    }
    foreach ($process in $running) { try { $process.Kill() } catch { } }
    Start-Sleep -Milliseconds 250
  }
  return $false
}

function Move-PadiemHelperForeignContent {
  param([string] $StateDir)
  # Once the folder is locked, only plain files owned by SYSTEM or an
  # administrator stay in it. Anything else - a file another account put there
  # while the folder was open to it, a subfolder, a link - is moved, by one
  # rename each and never by a walk through its contents, into a sibling
  # folder only SYSTEM and administrators can open. True when nothing of the
  # kind is left.
  $trusted = @(Get-PadiemHelperTrustedOwnerSids)
  $foreign = @()
  foreach ($child in @(Get-ChildItem -LiteralPath $StateDir -Force)) {
    $owner = $null
    if (-not $child.PSIsContainer -and (($child.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -eq 0)) {
      try {
        $owner = [System.IO.File]::GetAccessControl($child.FullName).GetOwner([System.Security.Principal.SecurityIdentifier]).Value
      } catch { $owner = $null }
    }
    if (-not $owner -or ($trusted -notcontains $owner)) { $foreign += $child }
  }
  if ($foreign.Count -eq 0) { return $true }
  $stamp = [DateTime]::UtcNow.ToString("yyyyMMddHHmmss", [System.Globalization.CultureInfo]::InvariantCulture)
  $quarantine = $StateDir.TrimEnd('\') + ".quarantine-" + $stamp + "-" + [guid]::NewGuid().ToString("N").Substring(0, 8)
  [void] [System.IO.Directory]::CreateDirectory($quarantine, (New-PadiemHelperSecurity -Kind "folder" -UserSid $null))
  if (-not (Test-PadiemHelperSecurity -Path $quarantine -Kind "folder" -UserSid $null)) { return $false }
  $moved = 0
  foreach ($child in $foreign) {
    try {
      $destination = Join-Path $quarantine $child.Name
      if ($child.PSIsContainer) {
        [System.IO.Directory]::Move($child.FullName, $destination)
      } else {
        [System.IO.File]::Move($child.FullName, $destination)
      }
      $moved++
    } catch { }
  }
  Write-Host ("도우미 설치 폴더에 있던, 관리자나 SYSTEM 소유가 아닌 항목 " + $moved + "개를 " + $quarantine + " 폴더로 옮겼습니다.")
  return ($moved -eq $foreign.Count)
}

function Get-PadiemHelperInstallFault {
  param([string] $UserSid)
  # Reads the finished install back before the helper is allowed to start from
  # it. "" when the folder, the program and the secret each carry exactly
  # their own descriptor.
  if (-not (Test-PadiemHelperSecurity -Path $PadiemUserHelperStateDir -Kind "folder" -UserSid $UserSid)) { return "state_dir_acl_unverified" }
  if (-not (Test-PadiemHelperSecurity -Path $PadiemUserHelperExe -Kind "program" -UserSid $UserSid)) { return "program_acl_unverified" }
  if (-not (Test-PadiemHelperSecurity -Path $PadiemUserHelperSecret -Kind "data" -UserSid $UserSid)) { return "secret_acl_failed" }
  return ""
}

function Write-PadiemHelperStatus {
  param([hashtable] $Status, [string] $UserSid)
  # Local evidence only. The secret is never a member of this hashtable. The
  # status is written only into a folder this installer would adopt, as a new
  # file that already carries its descriptor and is then renamed into place -
  # never through a file that was already lying there, and with the writer
  # instead of the cmdlets the wrapper bans for pairing data.
  if (-not $PadiemUserHelperStatus) { return }
  $pending = $null
  try {
    if (-not (Test-Path -LiteralPath $PadiemUserHelperStateDir)) { return }
    if (Test-PadiemHelperFolderAdoptable -Path $PadiemUserHelperStateDir) { return }
    $json = $Status | ConvertTo-Json -Compress
    $payload = (New-Object System.Text.UTF8Encoding($false)).GetBytes($json + "`n")
    $pending = $PadiemUserHelperStatus + "." + [guid]::NewGuid().ToString("N") + ".new"
    $stream = New-PadiemHelperLockedFile -Path $pending -Kind "data" -UserSid $UserSid
    try { $stream.Write($payload, 0, $payload.Length) } finally { $stream.Dispose() }
    Move-PadiemHelperFileIntoPlace -Source $pending -Target $PadiemUserHelperStatus
  } catch {
  } finally {
    if ($pending -and (Test-Path -LiteralPath $pending)) { Remove-Item -LiteralPath $pending -Force -ErrorAction SilentlyContinue }
  }
}

function Write-PadiemHelperFailure {
  param([hashtable] $Status, [string] $UserSid)
  # An install that stops says why: on the console, and - when the folder is
  # one this installer may write in - in helper-status.json. The reason is a
  # fixed code; no pairing value is ever part of it.
  Write-PadiemHelperStatus -Status $Status -UserSid $UserSid
  $reason = [string] $Status["reason"]
  if ($reason -eq "state_dir_owner_untrusted") {
    Write-Host ("도우미 설치 폴더 " + $PadiemUserHelperStateDir + " 의 소유자가 관리자나 SYSTEM이 아니어서, 그 폴더를 쓰지 않고 도우미 설치를 멈췄습니다. 관리자가 폴더를 확인해 지운 뒤 다시 설치해 주세요.")
  }
  Write-Host ("사용자 세션 도우미 설치를 멈춘 이유: " + $reason)
}

function Register-PadiemUserHelperTask {
  param([string] $HelperExe, [string] $SecretPath, [string] $DeviceId, [string] $ConsoleUser)
  # ONLOGON, Interactive, Limited: the helper starts in the console user's own
  # session and never runs elevated. Registering for that user from this
  # already-elevated process does not ask Windows for another approval.
  $arguments = '--device-id "' + $DeviceId + '" --secret-file "' + $SecretPath + '"'
  $action = New-ScheduledTaskAction -Execute $HelperExe -Argument $arguments -WorkingDirectory $PadiemUserHelperStateDir
  $trigger = New-ScheduledTaskTrigger -AtLogOn -User $ConsoleUser
  $principal = New-ScheduledTaskPrincipal -UserId $ConsoleUser -LogonType Interactive -RunLevel Limited
  $settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
  Register-ScheduledTask -TaskName $PadiemUserHelperTaskName -TaskPath $PadiemUserHelperTaskFolder -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Description "PADIEM user-session helper (#7108). One request per process." -Force | Out-Null
  Start-ScheduledTask -TaskName $PadiemUserHelperTaskName -TaskPath $PadiemUserHelperTaskFolder
  return $true
}

function Install-PadiemUserHelper {
  # Lock the folder, download, verify, end a running helper, clear what does
  # not belong, place, new secret, read the install back, logon task, status:
  # the same order in both PowerShell lanes and the double-click program.
  # Every failure returns false after saying its reason; nothing here throws
  # into the caller.
  param([string] $Url, [string] $Sha256, [string] $DeviceId)
  $status = @{ status = "not_installed"; task = $PadiemUserHelperTaskName; device_id = $DeviceId }
  if (-not $Url -or -not $Sha256) { return $false }
  if (-not $PadiemUserHelperStateDir) {
    $status.reason = "state_dir_missing"
    Write-PadiemHelperFailure -Status $status -UserSid $null
    return $false
  }
  $temp = $null
  $userSid = $null
  $stopped = $false
  $verified = $false
  try {
    $lookupReason = ""
    $consoleUser = Get-PadiemConsoleUser -Reason ([ref] $lookupReason)
    if ($consoleUser) { $userSid = Get-PadiemAccountSid -Account $consoleUser }
    if (-not $userSid) {
      $status.reason = if ($consoleUser) { "console_user_unresolved" } else { "no_console_user;" + $lookupReason }
      Write-PadiemHelperFailure -Status $status -UserSid $null
      return $false
    }
    # Nothing is downloaded, stopped or written until the folder is this
    # installer's own: a folder another account made first is refused here,
    # before anything on this PC has changed.
    $refusal = Protect-PadiemHelperStateDir -Path $PadiemUserHelperStateDir -UserSid $userSid
    if ($refusal) {
      $status.reason = $refusal
      Write-PadiemHelperFailure -Status $status -UserSid $userSid
      return $false
    }
    $temp = Join-Path $env:TEMP ("padiem-user-helper-" + [guid]::NewGuid().ToString("N") + ".exe")
    Invoke-WebRequest -Uri $Url -OutFile $temp -UseBasicParsing -TimeoutSec 180
    $expected = $Sha256.ToLowerInvariant()
    $actual = Get-PadiemSha256 -Path $temp
    if ($actual -ne $expected) {
      $status.reason = "sha256_mismatch"
      Write-PadiemHelperFailure -Status $status -UserSid $userSid
      return $false
    }
    if (-not (Stop-PadiemUserHelper -HelperExe $PadiemUserHelperExe)) {
      $status.reason = "helper_still_running"
      Write-PadiemHelperFailure -Status $status -UserSid $userSid
      return $false
    }
    $stopped = $true
    if (-not (Move-PadiemHelperForeignContent -StateDir $PadiemUserHelperStateDir)) {
      $status.reason = "state_dir_foreign_content"
      Write-PadiemHelperFailure -Status $status -UserSid $userSid
      return $false
    }
    if (-not (Copy-PadiemHelperProgram -Source $temp -Target $PadiemUserHelperExe -Sha256 $expected -UserSid $userSid)) {
      $status.reason = "sha256_mismatch"
      Write-PadiemHelperFailure -Status $status -UserSid $userSid
      return $false
    }
    New-PadiemHelperSecret -Path $PadiemUserHelperSecret -UserSid $userSid
    $fault = Get-PadiemHelperInstallFault -UserSid $userSid
    if ($fault) {
      $status.reason = $fault
      Write-PadiemHelperFailure -Status $status -UserSid $userSid
      return $false
    }
    $verified = $true
    if (-not (Register-PadiemUserHelperTask -HelperExe $PadiemUserHelperExe -SecretPath $PadiemUserHelperSecret -DeviceId $DeviceId -ConsoleUser $consoleUser)) {
      $status.reason = "task_registration_failed"
      Write-PadiemHelperFailure -Status $status -UserSid $userSid
      return $false
    }
    $status.status = "installed"
    $status.sha256 = $expected
    # Only an immutable release path supplies a version. Its verified digest
    # above binds the version to the installed bytes.
    if ($Url -match '^https://downloads\.padiem\.net/pc-helper/([0-9]{1,5}\.[0-9]{1,5}\.[0-9]{1,5}(?:-rc[0-9]{1,5})?)/padiem-user-helper\.exe$') {
      $status.version = $Matches[1]
    }
    $status.user = $consoleUser
    if ($lookupReason) { $status.reason = $lookupReason }
    Write-PadiemHelperStatus -Status $status -UserSid $userSid
    try {
      if (-not $status.ContainsKey("version")) { throw "version_unavailable" }
      Register-PadiemHelperUpdater
    } catch {
      # Report only a bounded code, never an exception containing device data.
      $status.update_result = "registration_failed"
      $reason = [string] $_.Exception.Message
      $status.update_registration_error = if ($reason -in @("updater_running", "missing_fixed_source", "invalid_install_record", "installed_digest_mismatch", "version_unavailable")) { $reason } else { "task_registration_failed" }
      $registrationReason = "update_registration_failed:" + $status.update_registration_error
      $status.reason = if ($status.ContainsKey("reason") -and $status.reason) { $status.reason + ";" + $registrationReason } else { $registrationReason }
      Write-PadiemHelperStatus -Status $status -UserSid $userSid
      Write-Host ("자동 업데이트 작업 등록 실패: " + $status.update_registration_error)
    }
    return $true
  } catch {
    $status.status = "not_installed"
    $status.reason = "provision_failed"
    $status.error = $_.Exception.GetType().Name
    Write-PadiemHelperFailure -Status $status -UserSid $userSid
    return $false
  } finally {
    if ($temp) { Remove-Item -LiteralPath $temp -Force -ErrorAction SilentlyContinue }
    if ($stopped -and -not $verified) {
      # The old helper was ended and the new install did not pass its
      # read-back. Without a secret the helper refuses to start, so a folder
      # that was not verified is never served from.
      Remove-Item -LiteralPath $PadiemUserHelperSecret -Force -ErrorAction SilentlyContinue
    }
  }
}

function Format-PadiemCode {
  param([string] $Value)
  # Codes are issued from an unambiguous alphabet; accept the code whether the
  # human typed it lower-case, upper-case or with a stray space.
  if ($null -eq $Value) { return $null }
  $trimmed = ($Value -replace '\s', '').ToUpperInvariant()
  if ($trimmed -notmatch '^[23456789ABCDEFGHJKLMNPQRSTUVWXYZ]{12}$') { return $null }
  return $trimmed
}

function Get-PadiemOrigin {
  param([string] $Value)
  # A plain https origin with a host and nothing else: no credentials, no path,
  # no port tricks. The installer is fetched from this origin, so an http hop or
  # a caller-supplied path is refused the same way the server-side validator
  # refuses it - as no configuration at all.
  if ($null -eq $Value) { return $null }
  $origin = $Value.Trim().TrimEnd('/')
  if ($origin -match '@') { return $null }
  if ($origin -notmatch '^https://[A-Za-z0-9.-]+(:[0-9]{1,5})?$') { return $null }
  return $origin
}

function Test-PadiemAgentInstalled {
  param([string] $Directory)
  if ([string]::IsNullOrWhiteSpace($Directory)) { return $false }
  if (-not (Test-Path -LiteralPath $Directory -PathType Container)) { return $false }
  return (@(Get-ChildItem -LiteralPath $Directory -Filter '*.exe' -ErrorAction SilentlyContinue).Count -gt 0)
}

function Invoke-PadiemHandoff {
  param([string] $Origin, [string] $PairingCode)
  $body = @{ code = $PairingCode } | ConvertTo-Json -Compress
  try {
    return Invoke-RestMethod -Method Post -Uri ($Origin + $HandoffPath) `
      -ContentType 'application/json' -Body $body -TimeoutSec 30
  } catch {
    return $null
  }
}

function Get-PadiemDriveRoots {
  # A linked PC works over its whole local drives by default (#5573, Owner
  # decision), so the PC names the fixed drives it actually has. Network drives
  # carry a DisplayRoot and stay out of the grants. A failed query reports
  # nothing at all: the server then says the drive lookup failed instead of
  # guessing a scope.
  try {
    return @(Get-PSDrive -PSProvider FileSystem -ErrorAction Stop |
      Where-Object { $null -eq $_.DisplayRoot } |
      ForEach-Object { $_.Name.ToUpperInvariant() + ':' } | Sort-Object -Unique)
  } catch {
    return @()
  }
}

function Get-PadiemShareCandidates {
  # #8036: a mapped drive or a shared folder is only a CANDIDATE. Its real UNC
  # address is reported so an administrator can approve that one share unit;
  # nothing here grants access and no credential is ever part of this value.
  try {
    return @(Get-PSDrive -PSProvider FileSystem -ErrorAction Stop |
      Where-Object { $null -ne $_.DisplayRoot -and $_.DisplayRoot -match '^\\\\[^\\]+\\[^\\]+' } |
      Select-Object -First 8 |
      ForEach-Object {
        $root = '//' + $_.DisplayRoot.TrimStart('\').Replace('\', '/')
        $_.Name.ToUpperInvariant() + ':=' + $root
      } | Sort-Object -Unique)
  } catch {
    return @()
  }
}

function Invoke-PadiemUserHelperInstall {
  param([string] $Url, [string] $Sha256, [string] $Tag)
  # Optional and best-effort: an unconfigured deployment says nothing, and a
  # configured one says which of the two happened without changing the exit code.
  # Defined with the other functions, before the $installed branch that can call it.
  if (-not $Url -or -not $Sha256) { return }
  try {
    $deviceId = Get-PadiemHelperDeviceId -Tag $Tag
    if (Install-PadiemUserHelper -Url $Url -Sha256 $Sha256 -DeviceId $deviceId) {
      Write-Host $Copy.HelperInstalled
    } else {
      Write-Host $Copy.HelperUnavailable
    }
  } catch {
    Write-Host $Copy.HelperUnavailable
  }
}

function Read-PadiemCode {
  # Read-Host -AsSecureString keeps the typed proof off the console and off the
  # command line; it is converted here and never leaves this scope.
  $secure = Read-Host -Prompt $Copy.Prompt -AsSecureString
  $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
  try { return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr) }
  finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr) }
}

function Save-PadiemInstaller {
  param([string] $Url)
  # The installer itself is downloaded to a temp path and removed after the
  # attempt, so the pairing information never persists in a file. The service
  # sequence that follows runs the durable copy, never this one.
  $target = Join-Path $env:TEMP ("padiem-agent-" + [guid]::NewGuid().ToString('N') + ".exe")
  Invoke-WebRequest -Uri $Url -OutFile $target -UseBasicParsing -TimeoutSec 120
  return $target
}

function Test-PadiemAdministrator {
  $identity = [Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
  return $identity.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Assert-PadiemElevation {
  # The copy into Program Files and the service work below need the
  # administrator token, and one approval covers the whole sequence - the same
  # single prompt the double-click program asks for before it connects. The
  # origin (and a caller-supplied check code) travel into the elevated console;
  # a typed code never does, because a command line is not where it belongs.
  if (Test-PadiemAdministrator) { return }
  Write-Host $Copy.ElevationNeeded
  $arguments = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", ('"' + $PSCommandPath + '"'))
  if ($ChatOrigin) { $arguments += @("-ChatOrigin", $ChatOrigin) }
  if ($Code) { $arguments += @("-Code", $Code) }
  try {
    Start-Process -FilePath "powershell.exe" -ArgumentList $arguments -Verb RunAs
  } catch [System.ComponentModel.Win32Exception] {
    Write-Error $Copy.ElevationRefused
    exit 5
  } catch {
    Write-Error $Copy.ElevationFailed
    exit 6
  }
  exit 0
}

$origin = Get-PadiemOrigin -Value $ChatOrigin
if (-not $origin) { Write-Error $Copy.BadOrigin; exit 2 }

# A command-line code is the automated check's input, and a badly shaped one is
# refused before anything asks for elevation: a broken check run never prompts.
if (-not [string]::IsNullOrWhiteSpace($Code) -and -not (Format-PadiemCode -Value $Code)) {
  Write-Error $Copy.BadCode
  exit 2
}

if (-not $DryRun) { Assert-PadiemElevation }

$rawCode = if ([string]::IsNullOrWhiteSpace($Code)) { Read-PadiemCode } else { $Code }
$pairingCode = Format-PadiemCode -Value $rawCode
if (-not $pairingCode) { Write-Error $Copy.BadCode; exit 2 }

$handoff = Invoke-PadiemHandoff -Origin $origin -PairingCode $pairingCode
if (-not $handoff -or -not $handoff.handoff) { Write-Error $Copy.NotReady; exit 3 }
$agentUrl = [string] $handoff.handoff.agent_url
$tag = [string] $handoff.handoff.install_tag
$helperUrl = [string] $handoff.handoff.user_helper_url
$helperSha = [string] $handoff.handoff.user_helper_sha256
$installed = Test-PadiemAgentInstalled -Directory $AgentInstallDir

if (-not $agentUrl -and -not $installed) {
  # The code is still good and the tag was issued; only the download target is
  # not configured yet. Saying so is the whole answer - an already installed PC
  # continues below without ever needing a link.
  Write-Host $Copy.LinkPending
  exit 0
}

if ($installed) {
  # The agent already exists: the renewal walk below updates the one service
  # in place with the new tag in the agent name, the same walk the card
  # install file and the double-click program run. The observation lane
  # finishes the pairing from that name - the code is consumed and the link
  # activated server-side, so no claim and no node id typed by anyone is
  # needed here (R3: a PC added to another account, or re-paired after a
  # revoke, renews instead of submitting a claim).
  Write-Host $Copy.Renewing
}

if (-not $agentUrl) {
  # An already installed PC without a download target: this deployment has no
  # installer link configured, so a renewal cannot run. Nothing was consumed
  # and nothing on this PC changed.
  Write-Host $Copy.RenewalLinkMissing
  exit 0
}

function Format-PadiemAgentName {
  param([string] $Tag, [string[]] $Drives, [string[]] $Shares)
  # The name the agent reports to the server is what completes the pairing: the
  # tag inside it decides the account, and the drive letters after it are the
  # same self-report a claiming PC posts. Anything that is not one bare letter
  # is dropped rather than guessed at.
  $letters = @($Drives |
    ForEach-Object { (($_ -replace ':', '')).ToUpperInvariant() } |
    Where-Object { $_ -match '^[A-Z]$' } | Sort-Object -Unique)
  # #8036: share units go in a separate brace group so the drive group keeps its
  # exact old shape. They are candidates only; an administrator approves one.
  $shareText = ''
  $candidates = @($Shares | Where-Object { $_ -match '^[A-Za-z]:=//[^/]+/[^/]+' } | Select-Object -First 8)
  if ($candidates.Count -gt 0) { $shareText = ' {' + ($candidates -join ';') + '}' }
  # The trailing word is the name Windows gave this machine. The server reads
  # the tag to decide the account, the letters to grant whole drives, and that
  # name to call the PC by until its owner renames it. Dns.GetHostName() is
  # the whole DNS name; $env:COMPUTERNAME is the 15-character NetBIOS form and
  # would store a truncated name as the link's first label.
  $machine = try { [System.Net.Dns]::GetHostName() } catch { $env:COMPUTERNAME }
  if (-not $machine) { $machine = $env:COMPUTERNAME }
  if ($letters.Count -eq 0) {
    if (-not $machine) { return $Tag + $shareText }
    return $Tag + $shareText + ' ' + $machine
  }
  if (-not $machine) { return $Tag + ' [' + ($letters -join ' ') + ']' + $shareText }
  return $Tag + ' [' + ($letters -join ' ') + ']' + $shareText + ' ' + $machine
}

if ($DryRun) {
  $agentName = Format-PadiemAgentName -Tag $tag -Drives (Get-PadiemDriveRoots) -Shares (Get-PadiemShareCandidates)
  Write-Host ("{0} -> {1}" -f $Copy.Installed, $agentUrl)
  Write-Host ("설치 위치 " + $PadiemAgentDurableExe)
  Write-Host ("실행 명령 MeshAgent.exe -install --agentName=`"" + $agentName + "`"")
  Write-Host $Copy.DryRunNote
  exit 0
}

$agentName = Format-PadiemAgentName -Tag $tag -Drives (Get-PadiemDriveRoots) -Shares (Get-PadiemShareCandidates)
$installer = Save-PadiemInstaller -Url $agentUrl
try {
  if (-not (Install-PadiemAgentService -SourceExe $installer -AgentName $agentName)) {
    if ($installed) {
      # The renewal walk stopped the running agent before it failed: bring the
      # registered service back so the already connected accounts keep this PC,
      # and say the failure instead of a confirmation wait.
      try { Start-Service -Name $PadiemAgentServiceName -ErrorAction Stop } catch { }
      Write-Error $Copy.RenewalFailed
    } else {
      Write-Error $Copy.InstallFailed
    }
    exit 6
  }
  $service = Get-Service -Name $PadiemAgentServiceName -ErrorAction SilentlyContinue
  if ($service) {
    Write-Host ("에이전트 서비스 상태: " + $service.Status + " - " + $PadiemAgentDurableExe)
  }
} finally {
  Remove-Item -LiteralPath $installer -Force -ErrorAction SilentlyContinue
}
Invoke-PadiemUserHelperInstall -Url $helperUrl -Sha256 $helperSha -Tag $tag
Write-Host $Copy.Installed
Write-Host ("{0} (표식 {1})" -f $Copy.Waiting, $tag)
