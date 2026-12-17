"""Fixed PowerShell broker and native lifetime declarations for the browser helper."""

JOB_SOURCE = """
using System;
using System.IO;
using System.Runtime.InteropServices;
using System.Threading.Tasks;

namespace PadiemBrowser105 {
    public static class Lifetime {
        [StructLayout(LayoutKind.Sequential)]
        private struct BasicLimits {
            public long ProcessTime, JobTime;
            public uint Flags;
            public UIntPtr MinSet, MaxSet;
            public uint Processes;
            public UIntPtr Affinity;
            public uint PriorityClass, SchedulingClass;
        }
        [StructLayout(LayoutKind.Sequential)]
        private struct IoCounters {
            public ulong Reads, Writes, OtherOperations, ReadBytes, WrittenBytes, OtherBytes;
        }
        [StructLayout(LayoutKind.Sequential)]
        private struct Limits {
            public BasicLimits Basic;
            public IoCounters IO;
            public UIntPtr ProcessMemory, JobMemory, PeakProcessMemory, PeakJobMemory;
        }
        [DllImport("kernel32.dll", CharSet=CharSet.Unicode, SetLastError=true)]
        private static extern IntPtr CreateJobObjectW(IntPtr attributes, string name);
        [DllImport("kernel32.dll", SetLastError=true)]
        public static extern bool AssignProcessToJobObject(IntPtr job, IntPtr process);
        [DllImport("kernel32.dll", SetLastError=true)]
        private static extern bool SetInformationJobObject(IntPtr job, int kind, ref Limits limits, uint length);
        [DllImport("kernel32.dll", SetLastError=true)]
        public static extern bool CloseHandle(IntPtr handle);

        public static IntPtr Create() {
            IntPtr job = CreateJobObjectW(IntPtr.Zero, null);
            if (job == IntPtr.Zero || SetKillOnClose(job, true)) return job;
            CloseHandle(job);
            return IntPtr.Zero;
        }
        public static bool SetKillOnClose(IntPtr job, bool kill) {
            var limits = new Limits();
            limits.Basic.Flags = kill ? 0x2000u : 0u;
            return SetInformationJobObject(job, 9, ref limits, (uint)Marshal.SizeOf(typeof(Limits)));
        }
        public static Task SendRequestAndClose(Stream pipe, byte[] request) {
            return Task.Run(() => { using (pipe) { pipe.Write(request, 0, request.Length); } });
        }
    }
}
"""

# The first line is a launch permit, withheld until the broker belongs to the
# helper-only Job; EOF alone (or a .NET stream preamble) cannot launch it.
BROKER_SOURCE = """
$ErrorActionPreference='Stop'
try {
    $utf8=[Text.UTF8Encoding]::new($false)
    $reader=[IO.StreamReader]::new([Console]::OpenStandardInput(),$utf8,$true)
    if($reader.ReadLine() -cne 'PADIEM-PC-BROWSER-START'){exit 1}
    $request=$utf8.GetBytes($reader.ReadToEnd())
    $reader.Dispose()
    # .NET Framework initializes its StandardInput writer from this encoding.
    # Use BOM-free UTF-8 in this isolated broker, not the calling console.
    [Console]::InputEncoding=$utf8
    $child=[Diagnostics.Process]::new()
    $info=$child.StartInfo
    $info.FileName=$env:PADIEM_BR_HELPER_PATH
    $info.Arguments=$env:PADIEM_BR_MODE
    $info.UseShellExecute=$false
    $info.CreateNoWindow=$true
    $info.RedirectStandardInput=$true
    $info.RedirectStandardOutput=$true
    $info.RedirectStandardError=$true
    if(-not $child.Start()){throw 'start'}
    $capture=[IO.MemoryStream]::new()
    try {
        $stdout=$child.StandardOutput.BaseStream.CopyToAsync($capture)
        $stderr=$child.StandardError.BaseStream.CopyToAsync([IO.Stream]::Null)
        $pipe=$child.StandardInput.BaseStream
        try {$pipe.Write($request,0,$request.Length)} finally {$pipe.Close()}
        $child.WaitForExit()
        [Threading.Tasks.Task]::WaitAll([Threading.Tasks.Task[]]@($stdout,$stderr))
        $data=$capture.ToArray()
        $exitCode=$child.ExitCode
    } finally {$capture.Dispose();$child.Dispose()}
} catch {
    $data=[Text.Encoding]::ASCII.GetBytes('{"ok":"false","code":"browser_child_execution_failed"}')
    $exitCode=1
}
$output=[Console]::OpenStandardOutput()
$output.Write($data,0,$data.Length)
exit $exitCode
"""
