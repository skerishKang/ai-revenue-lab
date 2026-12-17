using System;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;

public static class Fixture {
    [StructLayout(LayoutKind.Sequential)]
    private struct StartInfo {
        public int Size;
        public IntPtr Reserved, Desktop, Title;
        public int X, Y, XSize, YSize, XChars, YChars, Fill, Flags;
        public short Show, ReservedSize;
        public IntPtr ReservedBytes, Input, Output, Error;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct ProcessInfo {
        public IntPtr Process, Thread;
        public int Pid, Tid;
    }

    [DllImport("kernel32.dll", CharSet=CharSet.Unicode, SetLastError=true)]
    private static extern bool CreateProcessW(string application, StringBuilder arguments, IntPtr processAcl,
        IntPtr threadAcl, bool inheritHandles, uint flags, IntPtr environment, string directory,
        ref StartInfo startup, out ProcessInfo process);

    [DllImport("kernel32.dll")]
    private static extern bool CloseHandle(IntPtr handle);

    private static int StartDetached(string path) {
        var startup = new StartInfo();
        startup.Size = Marshal.SizeOf(typeof(StartInfo));
        ProcessInfo process;
        var arguments = new StringBuilder("\"" + path + "\" --fixture-leaf");
        if (!CreateProcessW(path, arguments, IntPtr.Zero, IntPtr.Zero, false, 0, IntPtr.Zero,
                           null, ref startup, out process)) {
            throw new System.ComponentModel.Win32Exception(Marshal.GetLastWin32Error());
        }
        CloseHandle(process.Thread);
        CloseHandle(process.Process);
        return process.Pid;
    }

    public static void Main(string[] args) {
        if (args[0] == "--pc-browser-child") {
            string mode = Environment.GetEnvironmentVariable("BR105_TEST_MODE");
            if (mode == "empty") { return; }
            if (mode == "raw") {
                using (var input = new MemoryStream()) {
                    Console.OpenStandardInput().CopyTo(input);
                    File.WriteAllBytes(Environment.GetEnvironmentVariable("BR105_TEST_PIDS"), input.ToArray());
                }
                using (var reply = new StreamWriter(Console.OpenStandardOutput(), new UTF8Encoding(false))) {
                    reply.Write("{\"ok\":\"true\"}");
                }
                return;
            }
            if (mode == "reply") {
                Console.Error.Write(new string('x', 131072));
                string input = new StreamReader(Console.OpenStandardInput(), Encoding.UTF8).ReadToEnd();
                using (var output = new StreamWriter(Console.OpenStandardOutput(), new UTF8Encoding(false))) {
                    output.Write(input);
                }
                return;
            }
            var launcher = Process.GetCurrentProcess();
            string path = launcher.MainModule.FileName;
            // An intentional detached process does not retain any reply pipe.
            int leafPid = mode == "persist" ? StartDetached(path) : Process.Start(
                new ProcessStartInfo(path, "--fixture-leaf") { UseShellExecute = false, CreateNoWindow = true }).Id;
            File.WriteAllText(Environment.GetEnvironmentVariable("BR105_TEST_PIDS"),
                              launcher.Id + " " + leafPid);
            if (mode == "orphan") { return; }
            if (mode == "persist") {
                using (var reply = new StreamWriter(Console.OpenStandardOutput(), new UTF8Encoding(false))) {
                    reply.Write("{\"ok\":\"true\"}");
                }
                return;
            }
        }
        Thread.Sleep(45000);
    }
}