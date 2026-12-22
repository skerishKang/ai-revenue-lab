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


def test_the_rendered_file_says_the_kept_newer_line_beside_the_installed_one() -> None:
    script = _script()
    kept = (
        "      if ($script:PadiemHelperKeptNewer) { Write-Host \""
        + KEPT_LINE + ".\" } else { Write-Host \"사용자 세션 도우미를 설치했습니다.\" }\n"
    )
    assert kept in script
    # The failure line is still the only answer for a helper that could not be installed.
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


def test_the_block_reads_the_installed_state_before_any_download_or_stop() -> None:
    block = render_user_helper_install_block()
    install = block[block.index("function Install-PadiemUserHelper {"):]
    lock = install.index("$refusal = Protect-PadiemHelperStateDir")
    decide = install.index("if ((Get-PadiemInstalledHelperState -Url $Url) -eq \"kept\")")
    task = install.index("Register-PadiemUserHelperTask -HelperExe $keptHelper")
    download = install.index("Invoke-WebRequest -Uri $Url -OutFile $temp")
    stop = install.index("Stop-PadiemUserHelper -HelperExe $PadiemUserHelperExe")
    assert lock < decide < task < download < stop
    # A kept helper never rewrites the record that names the pair nor touches the secret.
    kept = install[decide:download]
    assert "Write-PadiemHelperStatus" not in kept and "New-PadiemHelperSecret" not in kept
    assert "$script:PadiemHelperKeptNewer = $true" in kept
    # The logon task and the updater registration are still made for a kept helper.
    assert "Register-PadiemHelperUpdater" in kept


def test_the_block_counts_the_rc_number_and_leaves_a_plain_release_above_it() -> None:
    block = render_user_helper_install_block()
    assert (
        r"if ([string] $Value -notmatch '^([0-9]{1,5})\.([0-9]{1,5})\.([0-9]{1,5})(?:-rc([0-9]{1,5}))?$') { return $null }"
        in block
    )
    assert "$rank = if ($Matches[4]) { [int] $Matches[4] } else { 100000 }" in block
    start = block.index("function Get-PadiemInstalledHelperState {")
    state = block[start:block.index("\nfunction ", start + 1)]
    assert 'if ((Compare-PadiemReleaseVersion -Left $installed -Right $offered) -ne 1) { return "install" }' in state
    # Only permission-free evidence counts: the record, the digests, and the manifest pair.
    for needed in (
        "(Get-PadiemSha256 -Path $PadiemUserHelperExe) -ne $helperSha",
        "(Get-PadiemSha256 -Path $parserPath) -ne $parserSha",
        "(Get-PadiemSha256 -Path $manifestPath) -ne $manifestSha",
        "$files[0].filename -cne \"padiem-user-helper.exe\" -or $files[1].filename -cne \"padiem-document-parser.exe\"",
        "([string] $files[0].sha256) -cne $helperSha -or ([string] $files[1].sha256) -cne $parserSha",
        "} elseif ((Test-Path -LiteralPath $parserPath) -or (Test-Path -LiteralPath $manifestPath)) {",
    ):
        assert needed in state, needed
    # Nothing in the decision reads the secret.
    assert "PadiemUserHelperSecret" not in state


def test_the_program_checks_the_installed_pair_before_downloading() -> None:
    source = PROGRAM.read_text(encoding="utf-8")
    assert "internal static bool InstalledHelperIsNewer(string offeredUrl, string directory)" in source
    assert "internal static int? CompareReleaseVersion(string left, string right)" in source
    provision = source[source.index("static string ProvisionUserHelper("):]
    decide = provision.index("if (InstalledHelperIsNewer(url, directory))")
    download = provision.index("Download(url, temp)")
    stop = provision.index("InstallHelperFiles(directory, temp, sha, userSid, accounts,")
    assert decide < download < stop
    kept = provision[decide:download]
    assert "UserHelperKeptNewer = true;" in kept and "return \"\";" in kept
    assert "RegisterUserHelperTask(" not in kept
    # The kept record is never rewritten; the logon task and the updater registration are made.
    install = source[source.index("static bool InstallUserHelper(string tag)"):]
    kept_branch = install[install.index("if (UserHelperKeptNewer)"):install.index("return FinishUserHelperInstall(")]
    assert "WriteUserHelperStatus(" not in kept_branch
    assert "RegisterUserHelperTask(UserHelperPath(), UserHelperSecretPath(), deviceId, user)" in kept_branch
    assert "RegisterHelperUpdater" in kept_branch
    assert 'Say(UserHelperKeptNewer\n                        ? "' + KEPT_LINE + '."' in source
    # The version ranks count the rc number; a plain release ranks above every rc of the same numbers.
    assert "int rank = match.Groups[4].Success" in source and ": 100000;" in source
    # The built bytes are the ones this source builds to (the build script pins the digest).
    assert PC_PAIRING_CONNECT_EXE_SHA256 == "c1eded682fba87774d553646f59c3a07debe1c17c83e3c9e705c8201dbe9a72a"
