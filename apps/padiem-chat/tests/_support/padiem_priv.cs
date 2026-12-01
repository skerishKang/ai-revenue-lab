// 테스트 전용: 현재 토큰에서 권한을 켠다(소유자를 SYSTEM으로 두려면 SeRestorePrivilege가 필요하다).
using System;
using System.Runtime.InteropServices;

public static class PadiemPriv
{
    [StructLayout(LayoutKind.Sequential)]
    struct TokenPrivileges
    {
        public uint Count;
        public uint LowPart;
        public int HighPart;
        public uint Attributes;
    }

    [DllImport("advapi32.dll", SetLastError = true)]
    static extern bool OpenProcessToken(IntPtr process, uint access, out IntPtr token);

    [DllImport("advapi32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    static extern bool LookupPrivilegeValue(string system, string name, out long luid);

    [DllImport("advapi32.dll", SetLastError = true)]
    static extern bool AdjustTokenPrivileges(IntPtr token, bool disableAll, ref TokenPrivileges state,
        int length, IntPtr previous, IntPtr returnLength);

    public static bool Enable(string name)
    {
        IntPtr token;
        long luid;
        if (!OpenProcessToken(System.Diagnostics.Process.GetCurrentProcess().Handle, 0x28, out token)) return false;
        if (!LookupPrivilegeValue(null, name, out luid)) return false;
        TokenPrivileges state = new TokenPrivileges();
        state.Count = 1;
        state.LowPart = (uint)(luid & 0xFFFFFFFF);
        state.HighPart = (int)(luid >> 32);
        state.Attributes = 0x2;
        bool ok = AdjustTokenPrivileges(token, false, ref state, 0, IntPtr.Zero, IntPtr.Zero);
        return ok && Marshal.GetLastWin32Error() == 0;
    }
}
