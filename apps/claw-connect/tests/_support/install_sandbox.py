"""Tests of the installer and the updater never reach the helper really installed on this PC.

Once a test run left its own values in the real install record, and that PC's updater refused every
run afterwards. A test names its folder itself, but the code under test also knows the real place, and
one call that forgets the folder it was given is enough. So each of the three programs is given to its
test in a form that cannot use the real place, and that stops before it writes when the place is not
inside the test's own temporary folder.
"""
from __future__ import annotations

REFUSED = "install_place_outside_sandbox"
#: The exit code of a compiled test program that was about to use a place outside the sandbox.
REFUSED_EXIT = 97

#: For the script that dot-sources the installer's helper block: right after it, before anything runs.
#: The sandbox is the folder of that script itself.
BLOCK_CHECK = r"""
$SandboxRoot = [IO.Path]::GetFullPath($PSScriptRoot).TrimEnd('\') + '\'
foreach ($SandboxPlace in @($PadiemUserHelperStateDir, $PadiemUserHelperExe, $PadiemUserHelperSecret, $PadiemUserHelperStatus)) {
  if (-not $SandboxPlace -or -not [IO.Path]::GetFullPath($SandboxPlace).StartsWith($SandboxRoot, [StringComparison]::OrdinalIgnoreCase)) {
    throw "install_place_outside_sandbox"
  }
}
"""

_REAL_PLACE = """            return Path.Combine(Environment.GetFolderPath(
                Environment.SpecialFolder.CommonApplicationData), "Padiem");
"""
_STOP = """            Console.WriteLine("SANDBOX=install_place_outside_sandbox");
            Console.Out.Flush();
            Environment.Exit(97);
"""
#: The sandbox of a compiled test program is pytest's own folder for this run: the one its folder is in.
_CHECK = """        static void SandboxOnly(string place)
        {
            string home = AppDomain.CurrentDomain.BaseDirectory.TrimEnd(Path.DirectorySeparatorChar);
            string root = Path.GetDirectoryName(home) + Path.DirectorySeparatorChar;
            if (Path.GetFullPath(place).StartsWith(root, StringComparison.OrdinalIgnoreCase)) return;
""" + _STOP + """        }

"""
_WRITERS = (
    ("""        internal static string ProtectHelperDirectory(string path, string userSid,
            HelperAccounts accounts)
        {
""", "path"),
    ("""        internal static void WriteLockedFile(string path, string kind, byte[] payload,
            string userSid, HelperAccounts accounts)
        {
""", "path"),
    ("""        internal static string InstallHelperFiles(string directory, string sourceExe,
            string sha256, string userSid, HelperAccounts accounts, string taskPath,
            string deviceId = null, string keepVersion = null, string ticket = null)
        {
""", "directory"),
)
_UPDATER_PLACE = "[Environment]::GetFolderPath('CommonApplicationData')"


def _once(text: str, old: str, new: str) -> str:
    assert text.count(old) == 1, "the install source changed; the sandbox no longer fits it: " + old.strip()[:80]
    return text.replace(old, new)


def sandboxed_program(source: str) -> str:
    """PadiemPcConnect.cs for a test program: asking for the real folder, or writing outside the sandbox, ends it."""
    source = source.replace("\r\n", "\n")
    source = _once(source, _REAL_PLACE, _STOP + "            return null;\n")
    for head, place in _WRITERS:
        source = _once(source, head, head + "            SandboxOnly(" + place + ");\n")
    return _once(source, _WRITERS[0][0], _CHECK + _WRITERS[0][0])


def sandboxed_updater(script: str) -> str:
    """update.ps1 for a test: every place a test does not set itself is beside the script, never the real one."""
    return _once(script, _UPDATER_PLACE, "(Join-Path $PSScriptRoot 'NotTheRealProgramData')")
