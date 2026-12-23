"""#10273 — re-running the install file leaves a newer helper alone: what the lanes say.

The behaviour itself is exercised against real Windows PowerShell and the compiled
program in the connector's Windows tests. What is pinned here is the shipped text of
the three lanes: the one-click ``.ps1`` the server renders, the wrapper script, and the
double-click program's source and built bytes.
"""
from __future__ import annotations

from pathlib import Path

from app.pc_device_pairing_routes import render_install_script
from app.pc_pairing_agent_install import render_user_helper_install_block
from app.pc_pairing_connect_exe_asset import PC_PAIRING_CONNECT_EXE_SHA256

REPO = Path(__file__).resolve().parents[3]
WRAPPER = REPO / "scripts" / "pc_pairing" / "install-padiem-pc.ps1"
PROGRAM = REPO / "scripts" / "pc_pairing" / "connect-exe" / "PadiemPcConnect.cs"
KEPT_LINE = "이미 더 새 버전이 있어 그대로 두었습니다"
PROGRAM_SHA256 = "b1dffed59dc059fd435ecc58131417486c835a223be8b2da5d5fa91698ee4380"

TAG = "pd-1234abcd"
AGENT_URL = "https://mesh.example.padiem.net/meshagents?id=4&meshid=c9yfFkUpi38"
HELPER_URL = "https://downloads.padiem.net/pc-helper/0.3.0-rc9/padiem-user-helper.exe"
HELPER_SHA = "0123456789abcdef" * 4


def _script() -> str:
    script = render_install_script(
        install_tag=TAG, agent_url=AGENT_URL,
        user_helper_url=HELPER_URL, user_helper_sha256=HELPER_SHA,
    )
    assert script is not None
    return script


def _ps_install() -> str:
    block = render_user_helper_install_block()
    return block[block.index("function Install-PadiemUserHelper {"):]


def _cs_method(source: str, signature: str) -> str:
    start = source.index(signature)
    end = source.index("\n        }\n", start)
    return source[start:end]


def test_the_rendered_file_says_the_kept_newer_line_beside_the_installed_one() -> None:
    script = _script()
    kept = (
        "      if ($script:PadiemHelperKeptNewer) { Write-Host \""
        + KEPT_LINE + ".\" } else { Write-Host \"사용자 세션 도우미를 설치했습니다.\" }\n"
    )
    assert kept in script
    assert "사용자 세션 도우미는 설치하지 못했습니다. PC 연결은 계속 진행됩니다." in script
    assert script.count(KEPT_LINE) == 1


def test_the_wrapper_names_the_kept_newer_line_and_prints_it() -> None:
    wrapper = WRAPPER.read_text(encoding="utf-8-sig")
    assert 'HelperKeptNewer = "' + KEPT_LINE + '."' in wrapper
    install = wrapper.index("function Invoke-PadiemUserHelperInstall {")
    branch = wrapper[install:wrapper.index("function Read-PadiemCode {")]
    assert (
        "if ($script:PadiemHelperKeptNewer) { Write-Host $Copy.HelperKeptNewer } "
        "else { Write-Host $Copy.HelperInstalled }"
    ) in branch
    assert render_user_helper_install_block() in wrapper


def test_the_block_ends_and_clears_before_deciding_and_shares_one_flow() -> None:
    install = _ps_install()
    lock = install.index("$refusal = Protect-PadiemHelperStateDir")
    fields = install.index("$pairFields = Get-PadiemHelperPairFields -Path $PadiemUserHelperStatus")
    pairs = [
        match.start()
        for match in __import__("re").finditer(r"Get-PadiemInstalledHelperPair -Url \$Url", install)
    ]
    assert len(pairs) == 2
    hint, decide = pairs
    downloads = [
        match.start()
        for match in __import__("re").finditer(r"Invoke-WebRequest -Uri \$Url -OutFile \$temp", install)
    ]
    assert len(downloads) == 2
    download, fallback = downloads
    verify = install.index("$actual = Get-PadiemSha256 -Path $temp")
    mismatch = install.index('$status.reason = "sha256_mismatch"')
    stop = install.index("Stop-PadiemUserHelper -HelperExe $PadiemUserHelperExe")
    clear = install.index("Move-PadiemHelperForeignContent -StateDir $PadiemUserHelperStateDir")
    loop = install.index("foreach ($mode in $attempts) {")
    offered = install.index('if ($mode -eq "offered") {')
    place = install.index("Copy-PadiemHelperProgram -Source $temp -Target $PadiemUserHelperExe")
    secret = install.index("New-PadiemHelperSecret -Path $PadiemUserHelperSecret")
    fault = install.index("$fault = Get-PadiemHelperInstallFault -UserSid $userSid -Paired:$paired")
    ticket_end = install.index("$verified = $true")
    task = install.index("Register-PadiemUserHelperTask -HelperExe $PadiemUserHelperExe")
    kept_flag = install.index("$script:PadiemHelperKeptNewer = $true")
    updater = install.index("Register-PadiemHelperUpdater")
    # Ordinary install: fetch and verify before anything is stopped or cleared.
    assert lock < fields < hint < download < verify < mismatch < stop < clear
    # The final judgement sits on the cleared folder and alone opens the keep path;
    # the offered side fetches again only when the hint said keep and the decision did not.
    assert clear < decide < loop < offered < fallback < place
    assert place < secret < fault < ticket_end < task < kept_flag < updater
    # The download and the placement are the only steps on the offered side of the flow;
    # the secret, the read-back, the ticket, the task and the updater run for both.
    assert install.count("New-PadiemHelperSecret -Path $PadiemUserHelperSecret") == 1
    assert install.count("$fault = Get-PadiemHelperInstallFault") == 1
    assert install.count("Register-PadiemUserHelperTask -HelperExe $PadiemUserHelperExe") == 1
    assert install.count("Write-PadiemHelperFailure -Status $status -UserSid $userSid -Pair $pairFields") == 8
    assert "$keptStatus" not in install
    offered_branch = install[offered:install.index("\n      }\n", offered)]
    assert "Invoke-WebRequest" in offered_branch and "Copy-PadiemHelperProgram" in offered_branch
    assert "New-PadiemHelperSecret" not in offered_branch
    assert "$pairFields = $null" in offered_branch
    # The kept record takes this run's identity and leaves the file pair values alone.
    assert '$status["device_id"] = $DeviceId' in install
    assert '$status["user"] = $consoleUser' in install
    assert '$status["task"] = $PadiemUserHelperTaskName' in install
    assert "foreach ($property in $keptRecord.PSObject.Properties) { $status[$property.Name] = $property.Value }" in install
    assert install.count('$status.version = $Matches[1]') == 1
    assert kept_flag < install.index('$status.version = $Matches[1]')
    assert 'ContainsKey("parser_sha256")' in install and 'ContainsKey("release_manifest_sha256")' in install
    assert "$status[\"status\"] = \"installed\"" in install


def test_the_block_counts_the_rc_number_and_leaves_a_plain_release_above_it() -> None:
    block = render_user_helper_install_block()
    assert (
        r"if ([string] $Value -notmatch '^([0-9]{1,5})\.([0-9]{1,5})\.([0-9]{1,5})(?:-rc([0-9]{1,5}))?$') { return $null }"
        in block
    )
    assert "$rank = if ($Matches[4]) { [int] $Matches[4] } else { 100000 }" in block
    start = block.index("function Get-PadiemInstalledHelperPair {")
    pair = block[start:block.index("\nfunction ", start + 1)]
    assert 'if ((Compare-PadiemReleaseVersion -Left $installed -Right $offered) -ne 1) { return $null }' in pair
    for needed in (
        "(Get-PadiemSha256 -Path $PadiemUserHelperExe) -ne $helperSha",
        "(Get-PadiemSha256 -Path $parserPath) -ne $parserSha",
        "(Get-PadiemSha256 -Path $manifestPath) -ne $manifestSha",
        "$files[0].filename -cne \"padiem-user-helper.exe\" -or $files[1].filename -cne \"padiem-document-parser.exe\"",
        "([string] $files[0].sha256) -cne $helperSha -or ([string] $files[1].sha256) -cne $parserSha",
        "} elseif ((Test-Path -LiteralPath $parserPath) -or (Test-Path -LiteralPath $manifestPath)) {",
    ):
        assert needed in pair, needed
    assert "PadiemUserHelperSecret" not in pair
    fault = block[block.index("function Get-PadiemHelperInstallFault {"):]
    fault = fault[:fault.index("\nfunction ")]
    assert '-Kind "program" -UserSid $UserSid)) { return "parser_acl_unverified" }' in fault
    assert '-Kind "program" -UserSid $UserSid)) { return "manifest_acl_unverified" }' in fault


def test_the_program_runs_the_same_flow_and_only_skips_the_replacement() -> None:
    source = PROGRAM.read_text(encoding="utf-8")
    assert "internal static bool InstalledHelperIsNewerVersion(string offered, string directory)" in source
    files = _cs_method(source, "internal static string InstallHelperFiles(")
    stop = files.index("StopUserHelper(program, taskPath)")
    clear = files.index("QuarantineForeignContent(directory, accounts,")
    decide = files.index("InstalledHelperIsNewerVersion(keepVersion, directory)")
    place = files.index("PlaceHelperProgram(sourceExe, program, sha256, userSid, accounts)")
    secret = files.index("WriteHelperSecret(secret, userSid, accounts)")
    fault = files.index("HelperInstallFault(directory, userSid, accounts, keep)")
    ticket = files.index("WriteInstallTicket(directory, userSid, accounts, deviceId, ticket)")
    verified = files.index("verified = true;")
    assert stop < clear < decide < place < secret < fault < ticket < verified
    assert files.count("WriteHelperSecret(secret, userSid, accounts)") == 1
    assert files.count("WriteInstallTicket(") == 1
    assert "keep = !HelperKeepRefused && keepVersion != null && keepVersion.Length > 0" in files
    assert "if (!keep && !PlaceHelperProgram(" not in files
    assert "if (sourceExe == null)\n                    {\n                        return HelperKeptNotPossible;" in files
    assert "return keep ? HelperKeptNotPossible : fault;" not in files
    assert "HelperKeepRefused = true;" in files and "HelperStatusKeepsOldPair = false;" in files
    assert 'return keep ? "kept" : "";' in files
    provision = _cs_method(source, "static string ProvisionUserHelper(")
    protect = provision.index("ProtectHelperDirectory(directory, userSid, accounts)")
    hint = provision.index("InstalledHelperIsNewerVersion(release, directory)")
    fetch = provision.index("kit.Fetch(url, temp)")
    check = provision.index("Sha256Hex(temp)")
    first = provision.index("InstallHelperFiles(directory, fetched ? temp : null, sha, userSid, accounts,")
    second = provision.index("InstallHelperFiles(directory, temp, sha, userSid, accounts, taskPath,")
    register = provision.index("kit.RegisterTask(")
    assert protect < hint < fetch < check < first < second < register
    assert provision.count("InstallHelperFiles(") == 2 and provision.count("kit.RegisterTask(") == 1
    assert provision.count("kit.Fetch(url, temp)") == 2
    assert "if (reason == \"kept\")" in provision and "else if (reason == HelperKeptNotPossible)" in provision
    kit = source[source.index("internal sealed class HelperInstallKit"):]
    kit = kit[:kit.index("\n        }\n")]
    assert "public Func<string, string, bool> Fetch;" in kit
    assert "Fetch = delegate(string address, string target) { return Download(address, target) > 0; }," in source
    newer = _cs_method(source, "static bool InstalledHelperIsNewerVersion(string offered, string directory)")
    assert '"status"' not in newer
    assert "internal static List<KeyValuePair<string, string>> HelperPairFields(string record)" in source
    assert "internal static byte[] UserHelperFailureStatusPayload(" in source
    assert "static void WriteFailureUserHelperStatus(" in source
    install = source[source.index("internal static bool InstallUserHelperIn("):]
    install = install[:install.index("\n        }\n")]
    assert "WriteKeptUserHelperStatus(kit," in install
    assert "WriteFailureUserHelperStatus(kit," in install
    assert "HelperStatusKeepsOldPair" in install
    assert "WriteOfferedUserHelperStatus(kit," in install
    assert "kit.RegisterUpdater" in install
    assert 'Say(UserHelperKeptNewer\n                        ? "' + KEPT_LINE + '."' in source
    assert "int rank = match.Groups[4].Success" in source and ": 100000;" in source
    assert PC_PAIRING_CONNECT_EXE_SHA256 == PROGRAM_SHA256


def test_the_pair_record_no_longer_needs_a_status_word_and_keeps_its_values_on_failure() -> None:
    block = render_user_helper_install_block()
    start = block.index("function Get-PadiemInstalledHelperPair {")
    pair = block[start:block.index("\nfunction ", start + 1)]
    assert '-cne "installed"' not in pair and "record.status" not in pair
    assert "Compare-PadiemReleaseVersion -Left $installed -Right $offered" in pair
    fields = block[block.index("function Get-PadiemHelperPairFields {"):]
    fields = fields[:fields.index("\nfunction ")]
    assert '@("version", "sha256", "parser_sha256", "release_manifest_sha256")' in fields
    assert "status" not in fields
    install = _ps_install()
    # Read before the stop for the failure record and the hint, once; the final
    # judgement reads the pair again after the clear.
    # Set at the start, and cleared before the offered release is used and before the
    # fallback after a failed keep read-back.
    assert install.count("$pairFields = $null") == 3
    assert "$keptStatus" not in install
    reset = install.index('$pairFields = $null\n      $status = @{ status = "not_installed"; task = $PadiemUserHelperTaskName; device_id = $DeviceId }')
    after = install[reset:]
    assert after.index('$pairFields = $null') < after.index('Write-PadiemHelperFailure -Status $status -UserSid $userSid -Pair $pairFields')
    source = PROGRAM.read_text(encoding="utf-8")
    newer = _cs_method(source, "static bool InstalledHelperIsNewerVersion(string offered, string directory)")
    assert '"status"' not in newer and "JsonValue(record, \"status\")" not in newer
    payload = _cs_method(source, "internal static byte[] UserHelperFailureStatusPayload(")
    assert "HelperPairFields(previousRecord)" in payload
    assert "FlatJsonFields(fresh)" in payload
