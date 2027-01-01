using System;
using System.Diagnostics;
using System.Numerics;

namespace Relay
{
    /// <summary>
    /// Draws the world the way Unity does on Direct3D, in software: objects and camera in Unity's left-handed axes,
    /// the OpenGL-style projection matrix of Camera.projectionMatrix, its conversion to reversed depth and a flipped
    /// picture, a depth buffer, and the same colours as the shaders. It shows that the mathematics, the scene and the
    /// protocol fit together. It cannot show that Unity behaves as assumed here.
    /// </summary>
    public sealed class SoftwareRenderer : IRenderer
    {
        static readonly Vector3 Sun = new Vector3(0.2404f, 0.1301f, -0.9619f);

        readonly int width, height;
        readonly float[] depth;
        readonly byte[] rgba, metres;  // In place of Unity's two render textures.
        double near, far;

        public string EngineName => "unity_headless_test";
        public string EngineVersion => "1.0";
        public string[] Platforms { get; } = { "windows", "linux" };
        public long FramesDrawn { get; private set; }
        public IGpuPath Gpu { get; }

        public SoftwareRenderer(int width, int height)
        {
            this.width = width;
            this.height = height;
            depth = new float[width * height];
            rgba = new byte[width * height * 4];
            metres = new byte[width * height * 4];
            Gpu = new FileGpuPath(rgba, metres);
        }

        public void SetRange(double near, double far)
        {
            // Unity keeps both as floats.
            this.near = (float)near;
            this.far = (float)far;
        }

        public void Draw(FrameRequest request, Vespera world, Picture picture)
        {
            long start = Stopwatch.GetTimestamp();
            picture.ColorBytes = request.ShareColor ? 0 : width * height * 3;
            picture.DepthBytes = request.WantDepth && !request.ShareDepth ? metres.Length : 0;
            if (picture.Planes.Length == 0) picture.Planes = new byte[width * height * 7];

            Vector3 eye = ViewMath.MirrorZ(new Vector3((float)request.X, (float)request.Y, (float)request.Z));
            Quaternion turn = ViewMath.MirrorZ(ViewMath.CameraRotation(request.Yaw, request.Pitch));
            Quaternion back = Quaternion.Conjugate(turn);
            double[,] projection = ViewMath.Projection(request.FovVerticalDeg, (double)width / height, near, far);
            if (request.HasClip) ViewMath.ClipNear(projection, request.Clip);
            float[,] gpu = ToGpu(projection);

            DrawSky(turn, gpu, world.FlatSky);
            Array.Clear(depth, 0, depth.Length);  // Reversed depth: 0 is far.
            var corners = new Vector3[3];
            foreach (Node node in world.Nodes)
            {
                if (!node.Visible) continue;
                Vector3 at = ViewMath.MirrorZ(node.Position);
                Quaternion spin = ViewMath.MirrorZ(node.Rotation);
                MeshBuilder mesh = node.Mesh;
                for (int i = 0; i < mesh.Triangles.Count; i += 3)
                {
                    int first = mesh.Triangles[i];
                    for (int k = 0; k < 3; k++)
                        corners[k] = at + Vector3.Transform(ViewMath.MirrorZ(mesh.Positions[mesh.Triangles[i + k]]), spin);
                    Vector3 normal = Vector3.Transform(ViewMath.MirrorZ(mesh.Normals[first]), spin);
                    Triangle(corners, normal, mesh.Colors[first], eye, back, gpu, world.Fog);
                }
            }
            FramesDrawn++;
            for (int i = 0; i < picture.ColorBytes; i++) picture.Planes[i] = rgba[i / 3 * 4 + i % 3];
            if (request.WantDepth) WriteDepth(gpu);
            Array.Copy(metres, 0, picture.Planes, picture.ColorBytes, picture.DepthBytes);
            picture.NearM = near;
            picture.FarM = far;
            picture.RenderMicros = (Stopwatch.GetTimestamp() - start) * 1000000 / Stopwatch.Frequency;
        }

        /// <summary>What GL.GetGPUProjectionMatrix(m, true) does on Direct3D: y flipped, depth from 1 (near) to 0.</summary>
        static float[,] ToGpu(double[,] m)
        {
            var gpu = new float[4, 4];
            for (int i = 0; i < 4; i++)
            {
                gpu[0, i] = (float)m[0, i];
                gpu[1, i] = (float)-m[1, i];
                gpu[2, i] = (float)((m[3, i] - m[2, i]) / 2);
                gpu[3, i] = (float)m[3, i];
            }
            return gpu;
        }

        static Vector4 Project(float[,] m, Vector3 p)
        {
            float Row(int i) => m[i, 0] * p.X + m[i, 1] * p.Y + m[i, 2] * p.Z + m[i, 3];
            return new Vector4(Row(0), Row(1), Row(2), Row(3));
        }

        void Triangle(Vector3[] world, Vector3 normal, uint color, Vector3 eye, Quaternion back, float[,] gpu, bool fog)
        {
            Span<Vector4> clip = stackalloc Vector4[10], other = stackalloc Vector4[10];
            Span<Vector3> place = stackalloc Vector3[10], otherPlace = stackalloc Vector3[10];
            int count = 3;
            for (int i = 0; i < 3; i++)
            {
                Vector3 view = Vector3.Transform(world[i] - eye, back);
                clip[i] = Project(gpu, new Vector3(view.X, view.Y, -view.Z));  // Unity's view space has -Z ahead.
                place[i] = world[i];
            }
            // Clip against all six planes, as the GPU does. With a slanted near plane the near and far plane alone
            // would leave corners beside the eye (w near 0), which have no place on the screen.
            for (int plane = 0; plane < 6; plane++)
            {
                int kept = 0;
                for (int i = 0; i < count; i++)
                {
                    int j = (i + 1) % count;
                    float a = Inside(clip[i], plane), b = Inside(clip[j], plane);
                    if (a >= 0) { other[kept] = clip[i]; otherPlace[kept++] = place[i]; }
                    if (a >= 0 != b >= 0)
                    {
                        float t = a / (a - b);
                        other[kept] = Vector4.Lerp(clip[i], clip[j], t);
                        otherPlace[kept++] = Vector3.Lerp(place[i], place[j], t);
                    }
                }
                count = kept;
                other.Slice(0, count).CopyTo(clip);
                otherPlace.Slice(0, count).CopyTo(place);
            }
            for (int i = 2; i < count; i++)
                Fill(clip[0], clip[i - 1], clip[i], place[0], place[i - 1], place[i], normal, color, eye, fog);
        }

        static float Inside(Vector4 p, int plane) => plane switch
        {
            0 => p.W - p.Z,  // near
            1 => p.Z,        // far
            2 => p.W - p.X,
            3 => p.W + p.X,
            4 => p.W - p.Y,
            _ => p.W + p.Y,
        };

        void Fill(Vector4 a, Vector4 b, Vector4 c, Vector3 pa, Vector3 pb, Vector3 pc, Vector3 normal, uint color, Vector3 eye, bool fog)
        {
            // Row 0 of a Direct3D target is the top of clip space.
            Vector2 Screen(Vector4 p) => new Vector2((p.X / p.W + 1) * width / 2, (1 - p.Y / p.W) * height / 2);
            Vector2 sa = Screen(a), sb = Screen(b), sc = Screen(c);
            double area = Cross(sa, sb, sc);
            if (Math.Abs(area) < 1e-9) return;
            int x0 = Math.Max(0, (int)Math.Min(sa.X, Math.Min(sb.X, sc.X))), x1 = Math.Min(width - 1, (int)Math.Max(sa.X, Math.Max(sb.X, sc.X)));
            int y0 = Math.Max(0, (int)Math.Min(sa.Y, Math.Min(sb.Y, sc.Y))), y1 = Math.Min(height - 1, (int)Math.Max(sa.Y, Math.Max(sb.Y, sc.Y)));
            for (int y = y0; y <= y1; y++)
            {
                for (int x = x0; x <= x1; x++)
                {
                    var p = new Vector2(x + 0.5f, y + 0.5f);
                    double wa = Cross(sb, sc, p) / area, wb = Cross(sc, sa, p) / area, wc = 1 - wa - wb;
                    if (wa < 0 || wb < 0 || wc < 0) continue;
                    float z = (float)(wa * a.Z / a.W + wb * b.Z / b.W + wc * c.Z / c.W);
                    int pixel = y * width + x;
                    if (z < depth[pixel]) continue;
                    depth[pixel] = z;
                    double ia = wa / a.W, ib = wb / b.W, ic = wc / c.W, sum = ia + ib + ic;
                    Vector3 at = (pa * (float)ia + pb * (float)ib + pc * (float)ic) / (float)sum;
                    Put(pixel, Shade(at, normal, color, eye, fog));
                }
            }
        }

        void DrawSky(Quaternion turn, float[,] gpu, bool flat)
        {
            for (int y = 0; y < height; y++)
            {
                for (int x = 0; x < width; x++)
                {
                    float cx = (x + 0.5f) / width * 2 - 1, cy = 1 - (y + 0.5f) / height * 2;
                    var view = new Vector3(cx / gpu[0, 0], cy / gpu[1, 1], 1);
                    Put(y * width + x, flat ? Vector3.UnitZ : Dusk(Vector3.Normalize(Vector3.Transform(view, turn))));
                }
            }
        }

        /// <summary>The same as DepthToMetres.shader.</summary>
        void WriteDepth(float[,] gpu)
        {
            Vector4 m = ViewMath.DepthToMetres(gpu[0, 0], gpu[1, 1], gpu[2, 0], gpu[2, 1], gpu[2, 2], gpu[2, 3]);
            for (int i = 0; i < depth.Length; i++)
            {
                float x = (i % width + 0.5f) / width * 2 - 1, y = 1 - (i / width + 0.5f) / height * 2;
                float value = depth[i] <= 0 ? (float)far
                    : Math.Clamp(m.X / (depth[i] + m.Y + m.Z * x + m.W * y), 1e-6f, (float)far);
                BitConverter.TryWriteBytes(new Span<byte>(metres, 4 * i, 4), value);
            }
        }

        /// <summary>The same as Surface.shader.</summary>
        static Vector3 Shade(Vector3 at, Vector3 normal, uint color, Vector3 eye, bool fog)
        {
            var rgb = new Vector3(color & 255, color >> 8 & 255, color >> 16 & 255) / 255;
            if (color >> 24 > 127) return rgb;
            Vector3 light = Vector3.Lerp(new Vector3(0.34f, 0.24f, 0.34f), new Vector3(0.62f, 0.56f, 0.95f), normal.Y * 0.5f + 0.5f)
                + new Vector3(1.9f, 1.05f, 0.62f) * Saturate(Vector3.Dot(normal, Sun));
            static float Lit(float c, float l) => MathF.Pow(Saturate(MathF.Pow(c, 2.2f) * l), 1 / 2.2f);
            var shown = new Vector3(Lit(rgb.X, light.X), Lit(rgb.Y, light.Y), Lit(rgb.Z, light.Z));
            Vector3 away = at - eye;
            float haze = fog ? 1 - MathF.Exp(-away.LengthSquared() * 0.0011f) : 0;
            away.Y = 0;
            return Vector3.Lerp(shown, Dusk(Vector3.Normalize(away + new Vector3(0, 0.0001f, 0))), haze);
        }

        /// <summary>The same as Dusk.cginc.</summary>
        static Vector3 Dusk(Vector3 direction)
        {
            float up = direction.Y, toSun = Vector3.Dot(direction, Sun);
            Vector3 horizon = new Vector3(0.93f, 0.50f, 0.37f) * (0.5f + 0.5f * (toSun * 0.5f + 0.5f));
            Vector3 color = Vector3.Lerp(horizon, new Vector3(0.40f, 0.23f, 0.45f), Smooth(0, 0.24f, up));
            color = Vector3.Lerp(color, new Vector3(0.07f, 0.06f, 0.17f), Smooth(0.15f, 0.8f, up));
            color *= 1 - 0.7f * Saturate(-up * 6);
            float glow = MathF.Pow(Saturate(toSun), 24) * 0.3f + Smooth(0.9968f, 0.9978f, toSun) * 0.6f;
            return Vector3.Clamp(color + new Vector3(1, 0.72f, 0.45f) * glow, Vector3.Zero, Vector3.One);
        }

        static double Cross(Vector2 a, Vector2 b, Vector2 c)
        {
            return ((double)b.X - a.X) * ((double)c.Y - a.Y) - ((double)b.Y - a.Y) * ((double)c.X - a.X);
        }

        static float Saturate(float v) => Math.Clamp(v, 0, 1);

        static float Smooth(float low, float high, float v)
        {
            float t = Saturate((v - low) / (high - low));
            return t * t * (3 - 2 * t);
        }

        void Put(int pixel, Vector3 color)
        {
            rgba[4 * pixel] = (byte)(color.X * 255 + 0.5f);
            rgba[4 * pixel + 1] = (byte)(color.Y * 255 + 0.5f);
            rgba[4 * pixel + 2] = (byte)(color.Z * 255 + 0.5f);
        }
    }
}
