using System;
using System.Runtime.InteropServices;

namespace Relay
{
    /// <summary>Ends this process at once with an exit code, whatever the engine is doing.</summary>
    static class ProcessExit
    {
#if UNITY_STANDALONE_WIN
        [DllImport("kernel32.dll")]
        static extern IntPtr GetCurrentProcess();

        [DllImport("kernel32.dll")]
        static extern bool TerminateProcess(IntPtr process, uint exitCode);

        public static void Now(int code) { TerminateProcess(GetCurrentProcess(), (uint)code); }
#else
        [DllImport("libc", EntryPoint = "_exit")]
        static extern void Exit(int code);

        public static void Now(int code) { Exit(code); }
#endif
    }
}
