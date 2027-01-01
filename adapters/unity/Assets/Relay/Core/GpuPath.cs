using System;
using System.Globalization;
using System.Runtime.InteropServices;

namespace Relay
{
    /// <summary>One texture of a ring: relay_surface_slot of sdk/adapter_template/relay_interop.h.</summary>
    [StructLayout(LayoutKind.Sequential)]
    public struct SurfaceSlot
    {
        public ulong Handle, OffsetBytes;
        public uint Slot, StrideBytes;
    }

    /// <summary>A ring of textures that the host shares: relay_surface of relay_interop.h.</summary>
    [StructLayout(LayoutKind.Sequential)]
    public struct SharedSurface
    {
        public const int MaxSlots = 8;

        public ulong AllocationSizeBytes, FenceHandle;
        public int LuidHigh;
        public uint LuidLow, Width, Height, BottomLeft, SlotCount;
        // No array, because this is passed to native code as it is.
        SurfaceSlot slot0, slot1, slot2, slot3, slot4, slot5, slot6, slot7;

        /// <summary>A slot after the last possible one is only counted, so that the ring is refused.</summary>
        public void Add(SurfaceSlot slot)
        {
            if (SlotCount < MaxSlots) MemoryMarshal.CreateSpan(ref slot0, MaxSlots)[(int)SlotCount] = slot;
            SlotCount++;
        }

        /// <summary>Read the LUID of a graphics card, "0x00000000_0x0000abcd".</summary>
        public void SetLuid(string text)
        {
            string[] parts = text.Split('_');
            if (parts.Length != 2) throw new FormatException("adapter_luid is no LUID");
            LuidHigh = (int)(uint)Hex(parts[0]);
            LuidLow = (uint)Hex(parts[1]);
        }

        /// <summary>Read a number such as the handle "0x00001A2C".</summary>
        public static ulong Hex(string text)
        {
            if (text.StartsWith("0x", StringComparison.Ordinal)
                && ulong.TryParse(text.Substring(2), NumberStyles.AllowHexSpecifier, CultureInfo.InvariantCulture, out ulong value)) return value;
            throw new FormatException("surface_init: expected a number such as 0x00001A2C");
        }
    }

    /// <summary>What to copy for one request: relay_gpu_frame of relay_interop.h.</summary>
    [StructLayout(LayoutKind.Sequential)]
    public struct GpuFrame
    {
        public ulong FrameId, WaitValue, SignalValue;
        public uint Slot, WriteDepth;

        /// <summary>relay_next_fence_value of relay_interop.h: adapters signal odd values, always above all earlier ones.</summary>
        public static ulong NextFenceValue(ulong lastSignal, ulong lastRelease)
        {
            ulong last = Math.Max(lastSignal, lastRelease);
            return last + 1 + (last & 1);
        }
    }

    /// <summary>Copies the renderer's last picture into textures of the host. Methods return null, or what went wrong.</summary>
    public interface IGpuPath
    {
        /// <summary>Why pictures can only go through the CPU, or null if the methods below can be used.</summary>
        string Problem { get; }
        /// <summary>The graphics card that draws, as in hello.adapter_luid.</summary>
        string Luid { get; }
        /// <summary>Open a ring and close all its handles, also if it fails. The colour ring comes before the depth ring.</summary>
        string Open(ref SharedSurface surface, bool isDepth);
        void Close(bool onlyDepth);
        /// <summary>Copy on the GPU and signal the fence. Everything must be submitted when this returns null.</summary>
        string Copy(ref GpuFrame frame);
    }
}
