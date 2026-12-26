"""Tests of the installer and the updater never reach the helper really installed on this PC.

Once a test run left its own values in the real install record, and that PC's updater refused every
run afterwards. A test names its folder itself, but the code under test also knows the real place, and
one call that forgets the folder it was given is enough. So each of the three programs is given to its
test in a form that cannot use the real place, and that stops before it writes when the place is not
inside the test's own temporary folder.

The same three forms cannot change a scheduled task or a service of the PC either: the script forms carry the gate
(real_pc_gate.py) and know the tasks only by stand-in names, and the compiled program starts no program outside the
sandbox but the task tool for a task of a test's own.
"""
from __future__ import annotations

from real_pc_gate import GATE, MARK, TEST_NAME
from real_pc_gate import REFUSED as CHANGE_REFUSED
from real_pc_guard import stand_in_names

REFUSED = "install_place_outside_sandbox"
#: What the sandboxed forms call the helper's task and the updater's task. No PC has tasks of these names.
HELPER_TASK = stand_in_names("PadiemUserSessionHelper")
UPDATE_TASK = stand_in_names("PadiemUserHelperUpdater")
#: The exit code of a compiled test program that was about to use a place outside the sandbox.
REFUSED_EXIT = 97

#: For the script that dot-sources the installer's helper block: right after it, before anything runs.
#: The sandbox is the folder of that script itself.
BLOCK_CHECK = GATE + r"""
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
_START = "Process.Start(start)"
#: The sandbox of a compiled test program is pytest's own folder for this run: the one its folder is in.
_CHECK = """        // """ + MARK + """
        static bool SandboxHolds(string place)
        {
            string home = AppDomain.CurrentDomain.BaseDirectory.TrimEnd(Path.DirectorySeparatorChar);
            string root = Path.GetDirectoryName(home) + Path.DirectorySeparatorChar;
            return Path.GetFullPath(place).StartsWith(root, StringComparison.OrdinalIgnoreCase);
        }

        static void SandboxOnly(string place)
        {
            if (SandboxHolds(place)) return;
""" + _STOP + """        }

        static Process SandboxStart(ProcessStartInfo start)
        {
            // A program of the test's own folder, or the task tool for a task of a test's own name. Nothing else.
            string file = start.FileName ?? "";
            if (file.IndexOf(Path.DirectorySeparatorChar) >= 0 && SandboxHolds(file)) return Process.Start(start);
            System.Text.RegularExpressions.Match task = System.Text.RegularExpressions.Regex.Match(
                start.Arguments ?? "", @"/TN \\x22(?:[^\\x22]*\\\\)?(?<name>[^\\x22\\\\]*)\\x22");
            if (string.Equals(Path.GetFileName(file), "schtasks.exe", StringComparison.OrdinalIgnoreCase)
                && System.Text.RegularExpressions.Regex.IsMatch(task.Groups["name"].Value, "^""" + TEST_NAME.pattern + """$"))
            {
                return Process.Start(start);
            }
            Console.WriteLine("SANDBOX=""" + CHANGE_REFUSED + """");
            Console.Out.Flush();
            Environment.Exit(97);
            return null;
        }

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
#: The wrapper's first lines of work, right after its parameters.
_WRAPPER_FIRST = '\nSet-StrictMode -Version Latest\n$ErrorActionPreference = "Stop"\n'


def _once(text: str, old: str, new: str) -> str:
    assert text.count(old) == 1, "the install source changed; the sandbox no longer fits it: " + old.strip()[:80]
    return text.replace(old, new)


def sandboxed_program(source: str) -> str:
    """PadiemPcConnect.cs for a test program: asking for the real folder, or writing outside the sandbox, ends it."""
    source = source.replace("\r\n", "\n")
    source = _once(source, _REAL_PLACE, _STOP + "            return null;\n")
    for head, place in _WRITERS:
        source = _once(source, head, head + "            SandboxOnly(" + place + ");\n")
    assert _START in source, "the install source changed; the sandbox no longer fits it: " + _START
    source = source.replace(_START, "SandboxStart(start)")
    return _once(source, _WRITERS[0][0], _CHECK + _WRITERS[0][0])


def sandboxed_block(text: str) -> str:
    """The installer's helper block for a test: it knows the helper's task only by its stand-in name."""
    return stand_in_names(text)


def sandboxed_wrapper(script: str) -> str:
    """install-padiem-pc.ps1 for a test: stand-in names for its task and its service, and the gate before its
    first line of work. The shipped file itself is never handed to PowerShell by a test."""
    script = script.replace("\r\n", "\n")
    return stand_in_names(_once(script, _WRAPPER_FIRST, "\n" + GATE + _WRAPPER_FIRST[1:]))


def sandboxed_updater(script: str) -> str:
    """update.ps1 for a test: every place a test does not set itself is beside the script, never the real one.

    The tasks and the two signals it shares with a running helper have stand-in names, and the gate comes before
    its first line of work: a helper really running on this PC never hears a test's updater.
    """
    script = _once(script, _UPDATER_PLACE, "(Join-Path $PSScriptRoot 'NotTheRealProgramData')")
    for signal in ("Drain", "Ready"):
        script = _once(script, "'Global\\PadiemHelperUpdate" + signal + "'", "'Global\\PadiemTestHelperUpdate" + signal + "'")
    first = "$script:UpdateTask = "
    return stand_in_names(_once(script, first, GATE + first))
