using System;
using System.Runtime.InteropServices;
using System.Text;
using UnityEngine;
using UnityEngine.Rendering;

namespace Relay
{
    /// <summary>
    /// The GPU path through native/relay_unity_interop.cpp, which build_win64.ps1 compiles into the player if there is
    /// a C++ compiler. It needs Direct3D 11.
    /// </summary>
    sealed class PluginGpuPath : IGpuPath, IDisposable
    {
        const string Library = "relay_unity_interop";
        const int Version = 1;         // kInteropVersion of the plugin.
        const uint CopyWaitMs = 1000;  // The host gives a frame 2 s, and must still hear what went wrong.

        readonly IntPtr renderEvent;

        public string Problem { get; }
        public string Luid { get; }

        /// <summary>Both textures must live as long as this object.</summary>
        public PluginGpuPath(RenderTexture color, RenderTexture metres)
        {
            if (SystemInfo.graphicsDeviceType != GraphicsDeviceType.Direct3D11)
            {
                Problem = "it needs Direct3D 11, and Unity runs on " + SystemInfo.graphicsDeviceType;
                return;
            }
            try
            {
                int version = relay_unity_version();
                var luid = new byte[22];
                if (version != Version) Problem = "the plugin has version " + version + " instead of " + Version;
                else if (relay_unity_open_device(color.GetNativeTexturePtr(), metres.GetNativeTexturePtr(), luid) == 0) Problem = Error();
                else
                {
                    Luid = Text(luid);
                    renderEvent = relay_unity_event();
                    // Nothing to copy yet: this shows that Unity calls the plugin.
                    Problem = relay_unity_submit(IntPtr.Zero) == 0 ? Error() : RunEvent();
                }
                if (Problem != null) relay_unity_close_device();
            }
            catch (DllNotFoundException)
            {
                Problem = "the player has no " + Library + ".dll, or Windows cannot load it. Without a C++ compiler it is built without";
            }
            catch (EntryPointNotFoundException)
            {
                Problem = Library + ".dll lacks a function: build the player again";
            }
        }

        public void Dispose() { if (Problem == null) relay_unity_close_device(); }

        public string Open(ref SharedSurface surface, bool isDepth)
        {
            return relay_unity_open_ring(ref surface, isDepth ? 1 : 0) == 0 ? Error() : null;
        }

        public void Close(bool onlyDepth) { relay_unity_close_rings(onlyDepth ? 1 : 0); }

        public string Copy(ref GpuFrame frame) { return relay_unity_submit(ref frame) == 0 ? Error() : RunEvent(); }

        /// <summary>Unity runs the event on its render thread, after everything that was drawn before it.</summary>
        string RunEvent()
        {
            GL.IssuePluginEvent(renderEvent, 0);
            if (SystemInfo.graphicsMultiThreaded) GL.Flush();  // So that the render thread does not wait for more to do.
            return relay_unity_wait(CopyWaitMs) == 0 ? Error() : null;
        }

        static string Error()
        {
            var text = new byte[512];
            relay_unity_error(text, text.Length);
            return Text(text);
        }

        static string Text(byte[] text) { return Encoding.ASCII.GetString(text, 0, Math.Max(0, Array.IndexOf(text, (byte)0))); }

        [DllImport(Library)] static extern int relay_unity_version();
        [DllImport(Library)] static extern int relay_unity_open_device(IntPtr color, IntPtr depth, byte[] luid);
        [DllImport(Library)] static extern int relay_unity_open_ring(ref SharedSurface surface, int isDepth);
        [DllImport(Library)] static extern void relay_unity_close_rings(int onlyDepth);
        [DllImport(Library)] static extern void relay_unity_close_device();
        [DllImport(Library)] static extern int relay_unity_submit(ref GpuFrame frame);
        [DllImport(Library)] static extern int relay_unity_submit(IntPtr noFrame);
        [DllImport(Library)] static extern IntPtr relay_unity_event();
        [DllImport(Library)] static extern int relay_unity_wait(uint timeoutMs);
        [DllImport(Library)] static extern void relay_unity_error(byte[] text, int size);
    }
}
