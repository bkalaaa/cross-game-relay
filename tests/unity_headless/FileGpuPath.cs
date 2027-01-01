using System;
using System.IO;

namespace Relay
{
    /// <summary>
    /// The adapter's side of tests/shared_surface_doubles.py: a texture or a fence is a file, and a handle names it.
    /// It stands in for the plugin, and refuses what Direct3D would refuse or wait for without end.
    /// </summary>
    sealed class FileGpuPath : IGpuPath
    {
        readonly string folder = Environment.GetEnvironmentVariable("RELAY_TEST_SHARED_DIR");
        readonly string fault = Environment.GetEnvironmentVariable("RELAY_TEST_GPU_FAULT") ?? "";
        readonly byte[] color, metres;
        readonly string[][] rings = new string[2][];
        string fence;
        int copies;

        public string Problem { get; }
        public string Luid => "0x00000000_0x00014a3c";

        /// <summary>The bytes of the last picture, RGBA8 and R32_SFLOAT.</summary>
        public FileGpuPath(byte[] color, byte[] metres)
        {
            this.color = color;
            this.metres = metres;
            Problem = string.IsNullOrEmpty(folder) ? "this test renderer has none" : fault == "plugin" ? "no plugin" : null;
        }

        public string Open(ref SharedSurface surface, bool isDepth)
        {
            // The slots are private, so they are read the way the plugin gets them.
            var files = new string[surface.SlotCount];
            string wrong = surface.LuidHigh != 0 || surface.LuidLow != 0x14a3c || surface.BottomLeft != 1 ? "wrong surface" : null;
            foreach (SurfaceSlot slot in UnitTests.Slots(surface))
            {
                files[slot.Slot] = Take(slot.Handle);
                if (new FileInfo(files[slot.Slot]).Length != color.Length) wrong = "wrong size";
            }
            if (surface.FenceHandle != 0) fence = Take(surface.FenceHandle);
            if (isDepth == (surface.FenceHandle != 0)) wrong = "a fence too many or too few";
            if (fault == (isDepth ? "depth" : "color")) wrong = "refused for a test";
            if (wrong == null) rings[isDepth ? 1 : 0] = files;
            return wrong;
        }

        public void Close(bool onlyDepth)
        {
            rings[1] = null;
            if (!onlyDepth) rings[0] = null;
        }

        public string Copy(ref GpuFrame frame)
        {
            if (fault == "copy" && ++copies > 2) return "ID3D11DeviceContext4::Signal(5) failed: HRESULT 0x887A0005";
            ulong now = BitConverter.ToUInt64(File.ReadAllBytes(fence));
            if (now < frame.WaitValue) return "the GPU would wait for " + frame.WaitValue + " at " + now;
            if (frame.SignalValue <= now || frame.SignalValue % 2 == 0) return "fence value " + frame.SignalValue + " after " + now;
            File.WriteAllBytes(rings[0][frame.Slot], color);
            if (frame.WriteDepth != 0) File.WriteAllBytes(rings[1][frame.Slot], metres);
            using var file = new FileStream(fence, FileMode.Open, FileAccess.Write, FileShare.ReadWrite);
            file.Write(BitConverter.GetBytes(frame.SignalValue));
            return null;
        }

        string Take(ulong handle)
        {
            File.AppendAllText(Path.Combine(folder, "closed.log"), "0x" + handle.ToString("x") + "\n");
            return Path.Combine(folder, (handle >> 4).ToString("x4") + ".bin");
        }
    }
}
