using System;
using System.Numerics;

namespace Relay
{
    /// <summary>
    /// Draws a card of four known colours and compares every byte that comes back. The conformance markers use only 0
    /// and 255, which look the same if the engine converts the colours once too often; middle values do not.
    /// </summary>
    public static class SelfTest
    {
        // 0xRRGGBB and metres, by [row, column]; row 0 is the lower half.
        static readonly uint[,] Colors = { { 0xc89664, 0x103050 }, { 0x4080c0, 0xa0a0a0 } };
        static readonly float[] Metres = { 4, 2 };
        static readonly Vector3 Place = new Vector3(0, 1000, 0);  // Nothing else is in view there.

        /// <summary>The card, invisible except during the test. Both halves are larger than any view.</summary>
        public static Node Card()
        {
            var mesh = new MeshBuilder();
            for (int row = 0; row < 2; row++)
                for (int column = 0; column < 2; column++)
                    mesh.Box(new Vector3(column * 100 - 50, row * 100 - 50, -Metres[row] - 0.5f), new Vector3(100, 100, 1), Colors[row, column], true);
            return new Node("test card", mesh, Place) { Visible = false };
        }

        /// <summary>What is wrong with the renderer's pictures, or null.</summary>
        public static string Run(IRenderer renderer, Vespera world, int width, int height)
        {
            var request = new FrameRequest();
            request.Clear();
            request.X = Place.X;
            request.Y = Place.Y;
            request.Z = Place.Z;
            request.WantDepth = true;
            var picture = new Picture();
            world.TestCard.Visible = true;
            try { renderer.Draw(request, world, picture); }
            finally { world.TestCard.Visible = false; }
            return Check(picture.Planes, width, height);
        }

        public static string Check(byte[] planes, int width, int height)
        {
            for (int y = 0; y < height; y++)
            {
                for (int x = 0; x < width; x++)
                {
                    // The middle belongs to no half.
                    if (Math.Abs(2 * y + 1 - height) < 3 || Math.Abs(2 * x + 1 - width) < 3) continue;
                    int row = 2 * y < height ? 0 : 1, column = 2 * x < width ? 0 : 1, pixel = y * width + x;
                    uint colour = Colors[row, column];
                    if (!Near(planes[3 * pixel], colour >> 16) || !Near(planes[3 * pixel + 1], colour >> 8) || !Near(planes[3 * pixel + 2], colour))
                    {
                        int[] got = { planes[3 * pixel], planes[3 * pixel + 1], planes[3 * pixel + 2] };
                        return Where(x, y) + "is colour (" + string.Join(", ", got) + ") instead of (" + string.Join(", ", Bytes(colour)) + "). " + Why(got, row, column);
                    }
                    float metres = BitConverter.ToSingle(planes, 3 * width * height + 4 * pixel);
                    if (!(Math.Abs(metres - Metres[row]) < 0.01f))
                        return Where(x, y) + "has depth " + metres + " m instead of " + Metres[row] + " m";
                }
            }
            return null;
        }

        // Runs for every pixel, so it must not allocate.
        static bool Near(byte got, uint want) { return Math.Abs(got - (int)(want & 255)) <= 1; }

        static string Where(int x, int y) { return "Picture test: row " + y + " from the bottom, column " + x + ", "; }

        static string Why(int[] got, int row, int column)
        {
            int[] want = Bytes(Colors[row, column]);
            if (Same(got, Array.ConvertAll(want, Encode), 2)) return "The colours were converted to sRGB once too often";
            if (Same(got, Array.ConvertAll(want, Decode), 2)) return "The colours were converted from sRGB to linear";
            if (Same(got, Bytes(Colors[1 - row, column]), 1)) return "The rows are upside down";
            if (Same(got, Bytes(Colors[row, 1 - column]), 1)) return "Left and right are exchanged";
            if (Same(got, new[] { want[2], want[1], want[0] }, 1)) return "Red and blue are exchanged";
            return Same(got, new int[3], 1) ? "Nothing was drawn or read back" : "The reason is unknown";
        }

        static bool Same(int[] a, int[] b, int tolerance)
        {
            for (int i = 0; i < 3; i++)
                if (Math.Abs(a[i] - b[i]) > tolerance) return false;
            return true;
        }

        static int[] Bytes(uint rgb) { return new[] { (int)(rgb >> 16 & 255), (int)(rgb >> 8 & 255), (int)(rgb & 255) }; }

        static int Encode(int value)
        {
            double v = value / 255.0;
            return (int)Math.Round(255 * (v <= 0.0031308 ? 12.92 * v : 1.055 * Math.Pow(v, 1 / 2.4) - 0.055));
        }

        static int Decode(int value)
        {
            double v = value / 255.0;
            return (int)Math.Round(255 * (v <= 0.04045 ? v / 12.92 : Math.Pow((v + 0.055) / 1.055, 2.4)));
        }
    }
}
