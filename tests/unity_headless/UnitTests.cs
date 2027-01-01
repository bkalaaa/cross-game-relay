using System;
using System.Linq;
using System.Net;
using System.Net.Sockets;
using System.Numerics;
using System.Runtime.InteropServices;
using System.Text;

namespace Relay
{
    /// <summary>Tests of the parts that need no engine. Prints one line for each and returns the number of failures.</summary>
    static class UnitTests
    {
        static int failures;

        public static int Run()
        {
            Test("JSON values", Values);
            Test("JSON that is broken", Broken);
            Test("JSON writer", Writer);
            Test("no allocation per message", Allocation);
            Test("GPU requests, releases and failures", GpuSession);
            Test("messages in pieces and together", Framing);
            Test("axes and camera rotation", Axes);
            Test("projection and depth", Depth);
            Test("clip plane", Clip);
            Test("scene variants", Variants);
            Test("start options", Options);
            Test("picture test", PictureTest);
            Test("structures of relay_interop.h", Structures);
            return failures;
        }

        static void Values()
        {
            JsonReader r = Reader(" { \"a\" : -1.5e-3 , \"big\":18446744073709551615, \"s\":\"x\\\"\\u00e9\\n\", \"skip\":{\"d\":[1,{\"e\":\"]}\"},null]},\"t\":true,\"n\":null,\"e\":[] ,\"l\":[1, 2]} ");
            r.BeginObject();
            Check(r.NextKey() && r.KeyIs("a") && r.ReadDouble() == -0.0015);
            Check(r.NextKey() && r.KeyIs("big") && r.ReadUlong() == ulong.MaxValue);
            Check(r.NextKey() && r.ReadString() == "x\"\u00e9\n");
            Check(r.NextKey() && r.KeyIs("skip") && !r.KeyIs("ski") && !r.KeyIs("skipp"));
            r.Skip();
            Check(r.NextKey() && r.ReadBool());
            Check(r.NextKey() && r.IsNull());
            r.Skip();
            Check(r.NextKey());
            r.BeginArray();
            Check(!r.NextItem());
            Check(r.NextKey() && r.KeyIs("l"));
            r.BeginArray();
            Check(r.NextItem() && r.ReadDouble() == 1 && r.NextItem() && r.ReadDouble() == 2 && !r.NextItem());
            Check(!r.NextKey());
            string known = new string("frame_req".ToCharArray());
            r = Reader("\"frame_req\"");
            Check(ReferenceEquals(r.ReadString(known), known));
            r = Reader(new string('[', 200000) + new string(']', 200000));
            r.Skip();  // Deep nesting must not exhaust the stack.
        }

        static void Broken()
        {
            foreach (string text in new[] { "", "{", "{\"a", "{\"a\"", "{\"a\":", "{\"a\":tru}", "{\"a\":1", "{\"a\":[1,", "{\"a\":\"\\", "[1]", "{\"a\":x}" })
                Throws<FormatException>(() =>
                {
                    JsonReader r = Reader(text);
                    r.BeginObject();
                    while (r.NextKey()) r.Skip();
                });
            Throws<FormatException>(() => Reader("3.5").ReadUlong());
            Throws<FormatException>(() => Reader("-3").ReadUlong());
        }

        static void Writer()
        {
            var w = new JsonWriter();
            w.Begin('{').Key("a").Value(1.5).Key("b").Begin('[').Value(1L).Value(-2L).Begin('{').End('}').End(']')
                .Key("c").Value("\"\\\n\u00e9").Key("d").Value(false).Key("e").Strings("x", "y").Key("f").Value(ulong.MaxValue).End('}');
            Check(Text(w) == "{\"a\":1.5,\"b\":[1,-2,{}],\"c\":\"\\\"\\\\\\u000a\\u00e9\",\"d\":false,\"e\":[\"x\",\"y\"],\"f\":18446744073709551615}", Text(w));
            w.Clear().Value(new string('x', 20000));
            Check(w.Length == 20002);
            Throws<ArgumentException>(() => w.Clear().Value(double.NaN));
        }

        static void Allocation()
        {
            byte[] text = Encoding.UTF8.GetBytes("{\"type\":\"frame_req\",\"frame_id\":12,\"camera\":{\"x\":0.25,\"rot_quat\":[0,0,0,1]},\"new\":\"text\"}");
            var w = new JsonWriter();
            long before = 0;
            for (int i = 0; i < 200; i++)
            {
                if (i == 100) before = GC.GetAllocatedBytesForCurrentThread();
                var r = new JsonReader(text, 0, text.Length);
                r.BeginObject();
                while (r.NextKey())
                    if (r.KeyIs("type")) r.ReadString("frame_req");
                    else r.Skip();
                w.Clear().Begin('{').Key("frame_id").Value((ulong)i).Key("x").Value(0.1 * i).End('}');
            }
            long allocated = GC.GetAllocatedBytesForCurrentThread() - before;
            Check(allocated == 0, allocated + " bytes");
        }

        /// <summary>Notes what the session asks of the GPU, and does nothing.</summary>
        sealed class NoteRenderer : IRenderer, IGpuPath
        {
            public GpuFrame Last;
            public string Fault;
            public int Drawn;
            public bool SharedColor, SharedDepth;
            public string EngineName => "test";
            public string EngineVersion => "1";
            public string[] Platforms { get; } = { "windows" };
            public long FramesDrawn => 0;
            public IGpuPath Gpu => this;
            public string Problem => null;
            public string Luid => "0x00000000_0x0000abcd";
            public readonly System.Collections.Generic.List<string> Calls = new System.Collections.Generic.List<string>();
            public void SetRange(double near, double far) { }
            public void Draw(FrameRequest request, Vespera world, Picture picture)
            {
                Drawn++;
                (SharedColor, SharedDepth) = (request.ShareColor, request.ShareDepth);
                picture.ColorBytes = request.ShareColor ? 0 : 3;
                picture.DepthBytes = request.WantDepth && !request.ShareDepth ? 4 : 0;
                if (picture.Planes.Length == 0) picture.Planes = new byte[7];
            }
            public string Open(ref SharedSurface surface, bool isDepth)
            {
                Calls.Add((isDepth ? "depth " : "colour ") + surface.Width + "x" + surface.Height + " " + surface.SlotCount + " " + surface.FenceHandle);
                return Fault;
            }
            public void Close(bool onlyDepth) { Calls.Add(onlyDepth ? "close depth" : "close"); }
            public string Copy(ref GpuFrame frame) { Last = frame; return Fault; }
        }

        static void GpuSession()
        {
            using var listener = new Socket(AddressFamily.InterNetwork, SocketType.Stream, ProtocolType.Tcp);
            listener.Bind(new IPEndPoint(IPAddress.Loopback, 0));
            listener.Listen(1);
            var gpu = new NoteRenderer();
            var options = new StartOptions { Host = "127.0.0.1", Port = ((IPEndPoint)listener.LocalEndPoint).Port, Token = "t", AdapterId = "w" };
            using var session = new Session(options, gpu, new Vespera(), text => { });
            using Socket host = listener.Accept();
            host.NoDelay = true;
            host.ReceiveTimeout = 5000;
            var buffer = new byte[65536];
            string Answer()
            {
                int length = host.Receive(buffer);
                return Encoding.UTF8.GetString(buffer, 4, BitConverter.ToInt32(buffer, 0));
            }
            string Ask(string json)
            {
                host.Send(Message(json));
                Check(session.Pump(50), "the session ended");
                return Answer();
            }
            void Tell(string json)
            {
                host.Send(Message(json));
                Check(session.Pump(20), "the session ended");
                Check(host.Available == 0, "an answer to " + json);
            }
            void Has(string text, string part) => Check(text.Contains(part), text + " lacks " + part);
            string Frame(int slot, string rest = "") => "{\"type\":\"frame_req\",\"frame_id\":7,\"surface_id\":\"c\",\"surface_slot\":" + slot + rest + "}";
            const string depth = ",\"request_depth\":true", sharedDepth = depth + ",\"depth_surface_id\":\"d\"";

            Has(Answer(), "\"adapter_luid\":\"0x00000000_0x0000abcd\"");
            Tell("{\"type\":\"hello_ack\",\"accepted\":true}");
            Has(Ask(Frame(0)), "\"type\":\"error\"");  // No ring yet.
            string init = "{\"type\":\"surface_init\",\"surface_id\":\"c\",\"plane\":\"color\",\"width\":4,\"height\":2,\"origin\":\"bottom_left\","
                + "\"adapter_luid\":\"0x00000000_0x0000abcd\",\"device_uuid\":null,\"slots\":[{\"slot\":0,\"handle\":\"0x10\",\"drm_modifier\":null},"
                + "{\"slot\":1,\"handle\":\"0x14\"}],\"sync\":{\"fence_handle\":\"0x18\"}}";
            Has(Ask(init), "\"ok\":true");
            Has(Ask(Frame(1)), "\"surface_slot\":1,\"fence_value\":1,");
            Check(gpu.SharedColor && gpu.Last.WaitValue == 0 && gpu.Last.SignalValue == 1 && gpu.Last.WriteDepth == 0);
            foreach ((int slot, int value) in new[] { (1, 2), (1, 1), (0, 6) })
                Tell("{\"type\":\"slot_release\",\"surface_id\":\"c\",\"slot\":" + slot + ",\"release_fence_value\":" + value + "}");
            Tell("{\"type\":\"slot_release\",\"surface_id\":\"other\",\"slot\":1,\"release_fence_value\":90}");
            string inline = Ask(Frame(1, sharedDepth));  // There is no depth ring: inline depth, and the host is not told otherwise.
            Has(inline, "\"inline_planes\":[{\"plane\":\"depth\"");
            Check(!inline.Contains("depth_surface_id") && !gpu.SharedDepth && gpu.Last.WaitValue == 2 && gpu.Last.SignalValue == 7, inline);

            string depthInit = init.Replace("\"c\"", "\"d\"").Replace("color", "depth").Replace("\"fence_handle\":\"0x18\"", "")
                .Replace("\"slots\"", "\"color_surface_id\":\"c\",\"slots\"");
            Has(Ask(depthInit.Replace("id\":\"c\"", "id\":\"x\"")), "another colour ring");
            Has(Ask(depthInit), "\"ok\":true");
            string shared = Ask(Frame(0, sharedDepth));
            Has(shared, "\"depth_surface_id\":\"d\"");
            Has(shared, "\"projection\"");
            Has(shared, "\"inline_planes\":[]");
            Check(gpu.Last.WriteDepth == 1 && gpu.Last.WaitValue == 6 && gpu.Last.SignalValue == 9);
            Has(Ask(Frame(0, depth)), "\"inline_planes\":[{\"plane\":\"depth\"");  // The host wants it inline.
            Check(gpu.Last.WriteDepth == 0);
            int drawn = gpu.Drawn;
            Has(Ask("{\"type\":\"frame_req\",\"frame_id\":8,\"skip_render\":true}"), "\"inline_planes\":[]");
            Check(gpu.Drawn == drawn, "a skipped request was drawn");

            // Nothing is allocated per frame, as in the CPU path.
            byte[] release = Message("{\"type\":\"slot_release\",\"surface_id\":\"c\",\"slot\":1,\"release_fence_value\":2}"), ask = Message(Frame(1, sharedDepth));
            long allocated = 0;
            for (int i = 0; i < 200; i++)
            {
                host.Send(release);
                host.Send(ask);
                long before = GC.GetAllocatedBytesForCurrentThread();
                session.Pump(5000);
                if (i >= 100) allocated += GC.GetAllocatedBytesForCurrentThread() - before;
                host.Receive(buffer);
            }
            Check(allocated == 0, allocated + " bytes in 100 frames");

            // A copy that fails is answered, and its fence value is never used again.
            ulong used = gpu.Last.SignalValue;
            gpu.Fault = "Signal failed: HRESULT 0x887A0005";
            string error = Ask(Frame(1));
            foreach (string part in new[] { "\"type\":\"error\"", "\"code\":2003", "\"fatal\":false", "HRESULT 0x887A0005", "\"frame_id\":7" }) Has(error, part);
            gpu.Fault = null;
            Ask(Frame(1));
            Check(gpu.Last.SignalValue == used + 4, "fence value " + gpu.Last.SignalValue);

            Tell("{\"type\":\"surface_teardown\",\"surface_id\":\"d\"}");
            Has(Ask(Frame(1, sharedDepth)), "\"plane\":\"depth\"");
            Tell("{\"type\":\"surface_teardown\",\"surface_id\":\"c\",\"reason\":\"test\"}");
            Has(Ask("{\"type\":\"frame_req\",\"frame_id\":9}"), "\"plane\":\"color\"");
            Check(!gpu.SharedColor);
            gpu.Fault = "no memory";
            Has(Ask(init), "\"ok\":false,\"error\":\"no memory\"");
            Has(Ask(Frame(0)), "\"type\":\"error\"");
            string[] calls =
            {
                "colour 4x2 2 24", "depth 4x2 2 0", "close depth", "depth 4x2 2 0", "close depth", "close", "colour 4x2 2 24",
            };
            Check(gpu.Calls.SequenceEqual(calls), string.Join(", ", gpu.Calls));
        }

        static void Framing()
        {
            using var listener = new Socket(AddressFamily.InterNetwork, SocketType.Stream, ProtocolType.Tcp);
            listener.Bind(new IPEndPoint(IPAddress.Loopback, 0));
            listener.Listen(1);
            using Connection adapter = Connection.Open("127.0.0.1", ((IPEndPoint)listener.LocalEndPoint).Port);
            using Socket host = listener.Accept();
            host.NoDelay = true;

            byte[] one = Message("{\"type\":\"a\"}"), big = Message("{\"text\":\"" + new string('x', 100000) + "\"}");
            Check(!adapter.TryReceive(1, out _));
            host.Send(one.AsSpan(0, 2));
            Check(!adapter.TryReceive(20, out _));
            host.Send(one.AsSpan(2, 5));
            Check(!adapter.TryReceive(20, out _));
            // The rest of the first, a whole second and the start of a big third one.
            host.Send(one.Skip(7).Concat(one).Concat(big.Take(10)).ToArray());
            Check(adapter.TryReceive(1000, out _) && adapter.TryReceive(1000, out _) && !adapter.TryReceive(20, out _));
            var sending = System.Threading.Tasks.Task.Run(() => host.Send(big.AsSpan(10)));
            Check(adapter.TryReceive(1000, out JsonReader r));
            r.BeginObject();
            Check(r.NextKey() && r.ReadString().Length == 100000);
            sending.Wait();

            adapter.Send(new JsonWriter().Begin('{').End('}'), new byte[] { 1, 2, 3, 4 }, 3);
            var got = new byte[9];
            for (int n = 0; n < 9;) n += host.Receive(got, n, 9 - n, SocketFlags.None);
            Check(got.SequenceEqual(new byte[] { 2, 0, 0, 0, (byte)'{', (byte)'}', 1, 2, 3 }));

            host.Send(new byte[] { 0, 0, 0, 0 });
            Throws<System.IO.InvalidDataException>(() => adapter.TryReceive(1000, out _));
            using Connection left = Connection.Open("127.0.0.1", ((IPEndPoint)listener.LocalEndPoint).Port);
            listener.Accept().Dispose();
            Throws<System.IO.EndOfStreamException>(() => left.TryReceive(1000, out _));
        }

        static void Axes()
        {
            foreach (double yaw in new[] { 0, 0.4, -1.3, Math.PI, 4 })
            {
                foreach (double pitch in new[] { 0, 0.3, -1.2 })
                {
                    // The directions of section 6 of the protocol, in Unity's axes, against a rotation of Unity's forward.
                    Quaternion unity = ViewMath.MirrorZ(ViewMath.CameraRotation(yaw, pitch));
                    Near(Vector3.Transform(Vector3.UnitZ, unity), ViewMath.MirrorZ(new Vector3(
                        (float)(Math.Sin(yaw) * Math.Cos(pitch)), (float)Math.Sin(pitch), (float)(-Math.Cos(yaw) * Math.Cos(pitch)))));
                    Near(Vector3.Transform(Vector3.UnitX, unity), ViewMath.MirrorZ(new Vector3((float)Math.Cos(yaw), 0, (float)Math.Sin(yaw))));
                    // Quaternion.Euler(-pitch, yaw, 0) of Unity turns about z, x and then y.
                    Quaternion euler = Quaternion.CreateFromAxisAngle(Vector3.UnitY, (float)yaw) * Quaternion.CreateFromAxisAngle(Vector3.UnitX, (float)-pitch);
                    Check(Math.Abs(Math.Abs(Quaternion.Dot(euler, unity)) - 1) < 1e-5, yaw + " " + pitch);
                }
            }
            // A turned object: converting its corners one by one, or its position and rotation, must agree.
            Quaternion q = Quaternion.Normalize(new Quaternion(0.3f, -0.5f, 0.2f, 0.7f));
            var p = new Vector3(1, 2, 3);
            Near(ViewMath.MirrorZ(Vector3.Transform(p, q)), Vector3.Transform(ViewMath.MirrorZ(p), ViewMath.MirrorZ(q)));
        }

        static void Depth()
        {
            foreach ((double near, double far) in new[] { (0.025, 200.0), (0.1, 40.0) })
            {
                double[,] m = ViewMath.Projection(60, 16.0 / 9, near, far);
                foreach (double metres in new[] { near, 0.5, 3, 39.9 })
                {
                    foreach (bool reversed in new[] { true, false })
                    {
                        double Gpu(int i) => ((reversed ? -1 : 1) * m[2, i] + m[3, i]) / 2;
                        Vector4 c = ViewMath.DepthToMetres((float)m[0, 0], (float)m[1, 1], (float)Gpu(0), (float)Gpu(1), (float)Gpu(2), (float)Gpu(3));
                        double d = (Gpu(2) * -metres + Gpu(3)) / metres;
                        double formula = reversed ? near * far / (near + d * (far - near)) : near * far / (far - d * (far - near));
                        Check(Math.Abs(formula - metres) < 1e-6 * metres, "formula " + formula);
                        double got = c.X / (d + c.Y);
                        Check(Math.Abs(got - metres) < 2e-3 * metres, got + " instead of " + metres);
                    }
                }
            }
        }

        static void Clip()
        {
            var random = new Random(7);
            for (int i = 0; i < 200; i++)
            {
                Vector3 n = Vector3.Normalize(new Vector3((float)random.NextDouble() - 0.5f, (float)random.NextDouble() - 0.5f, -0.3f));
                double[] plane = { n.X, n.Y, n.Z, -0.3 - random.NextDouble() * 4 };
                double[,] plain = ViewMath.Projection(60, 1.5, 0.025, 200), clipped = ViewMath.Projection(60, 1.5, 0.025, 200);
                ViewMath.ClipNear(clipped, plane);
                for (int k = 0; k < 50; k++)
                {
                    double metres = 0.05 + 199.9 * Math.Pow(random.NextDouble(), 3);
                    double[] p =
                    {
                        (random.NextDouble() * 2 - 1) * metres / plain[0, 0], (random.NextDouble() * 2 - 1) * metres / plain[1, 1], -metres, 1,
                    };
                    double Row(int row) => Enumerable.Range(0, 4).Sum(j => clipped[row, j] * p[j]);
                    double side = Enumerable.Range(0, 4).Sum(j => plane[j] * p[j]), z = Row(2), w = Row(3);
                    if (Math.Abs(side) < 1e-6) continue;
                    Check(z + w > 0 == side > 0, "near plane");
                    if (side > 0) Check(z <= w + 1e-6, "the far plane cuts off something in view");
                    // Depth still turns into metres, here for depth from 0 to 1 (not reversed).
                    double Gpu(int j) => (clipped[2, j] + clipped[3, j]) / 2;
                    Vector4 c = ViewMath.DepthToMetres((float)clipped[0, 0], (float)clipped[1, 1], (float)Gpu(0), (float)Gpu(1), (float)Gpu(2), (float)Gpu(3));
                    double got = c.X / ((z + w) / 2 / w + c.Y + c.Z * Row(0) / w + c.W * Row(1) / w);
                    if (metres < 20) Check(Math.Abs(got - metres) < 0.01 * metres, got + " instead of " + metres);
                }
            }
            // A plane with nothing in view on its visible side must not break the picture.
            double[,] same = ViewMath.Projection(60, 1.5, 0.025, 200);
            ViewMath.ClipNear(same, new double[] { 0, 0, 1, -1 });
            Check(same.Cast<double>().SequenceEqual(ViewMath.Projection(60, 1.5, 0.025, 200).Cast<double>()));
        }

        static void Variants()
        {
            var plain = new Vespera();
            Check(plain.Variant == "" && plain.Fog && !plain.FlatSky && plain.Nodes.All(node => node.Name != "variant"));
            var all = new Vespera("foreground_pillar+unknown+exit_wall", "[2, 0.5, 1.5, 1.5707963]");
            Check(all.Variant == "foreground_pillar+exit_wall" && !all.Fog && all.FlatSky);
            Node boxes = all.Nodes.Single(node => node.Name == "variant");
            // A doorway with yaw 90 degrees faces -X: one metre into its room is one metre towards -X.
            Near(boxes.Position + Vector3.Transform(Vector3.UnitZ, boxes.Rotation), new Vector3(1, 0.5f, 1.5f));
            var clear = new Vespera("clear_doorway", "[-1, 0, 2, 0]");
            MeshBuilder avenue = clear.Nodes.Single(node => node.Name == "avenue").Mesh;
            Check(avenue.Positions.Count > 0 && avenue.Positions.Min(v => v.Z) > 1);

            // Counter-clockwise triangles whose normals point outwards.
            foreach (Node node in all.Nodes)
            {
                MeshBuilder m = node.Mesh;
                for (int i = 0; i < m.Triangles.Count; i += 3)
                {
                    Vector3 a = m.Positions[m.Triangles[i]], b = m.Positions[m.Triangles[i + 1]], c = m.Positions[m.Triangles[i + 2]];
                    Near(Vector3.Normalize(Vector3.Cross(b - a, c - a)), m.Normals[m.Triangles[i]]);
                }
            }
            MeshBuilder box = new MeshBuilder().Box(Vector3.Zero, Vector3.One, 0), gem = new MeshBuilder().Gem(1, 1, 0, 0);
            foreach (MeshBuilder m in new[] { box, gem })
                for (int i = 0; i < m.Positions.Count; i++) Check(Vector3.Dot(m.Positions[i], m.Normals[i]) > 0, "an inward normal");

            plain.Advance(1, 0, 6.5, false);
            Check(plain.Score == 0);
            foreach (double x in new[] { 0, 0, 0.5, -1.8, 1.8 }) plain.Advance(2, x, Math.Abs(x) < 1 ? 6.5 : 8.3, true);
            Check(plain.Score == 3, plain.Score.ToString());
        }

        static void Options()
        {
            string Environment(string name) => name == "RELAY_AUTH_TOKEN" ? "secret" : name == "RELAY_PORT" ? "77" : null;
            StartOptions o = StartOptions.Read(new[] { "x.exe", "-batchmode", "--port", "123", "--width", "160", "--height", "90" }, Environment);
            Check(o.Port == 123 && o.Width == 160 && o.Height == 90 && o.Token == "secret" && o.Problem() == null);
            Check(StartOptions.Read(new string[0], Environment).Port == 77);
            Check(StartOptions.Read(new string[0], name => null).Problem().Contains("RELAY_AUTH_TOKEN"));
        }

        static void PictureTest()
        {
            const int width = 64, height = 36;
            var renderer = new SoftwareRenderer(width, height);
            renderer.SetRange(0.025, 200);
            var world = new Vespera();
            string wrong = SelfTest.Run(renderer, world, width, height);
            Check(wrong == null && !world.TestCard.Visible, wrong);

            var request = new FrameRequest();
            request.Clear();
            request.Y = 1000;
            request.WantDepth = true;
            byte[] Broken(Action<byte[]> spoil)
            {
                var picture = new Picture();
                world.TestCard.Visible = true;
                renderer.Draw(request, world, picture);
                spoil(picture.Planes);
                return picture.Planes;
            }
            void Finds(string reason, Action<byte[]> spoil)
            {
                string found = SelfTest.Check(Broken(spoil), width, height);
                Check(found != null && found.Contains(reason), reason + ": " + found);
            }
            void Colours(byte[] planes, Func<double, double> change)
            {
                for (int i = 0; i < width * height * 3; i++) planes[i] = (byte)Math.Round(255 * change(planes[i] / 255.0));
            }
            void Flip(byte[] planes, int start, int stride)
            {
                byte[] old = planes.ToArray();
                for (int y = 0; y < height; y++) Array.Copy(old, start + (height - 1 - y) * stride, planes, start + y * stride, stride);
            }
            Finds("sRGB once too often", planes => Colours(planes, v => 1.055 * Math.Pow(v, 1 / 2.4) - 0.055));
            Finds("from sRGB to linear", planes => Colours(planes, v => Math.Pow((v + 0.055) / 1.055, 2.4)));
            Finds("upside down", planes => Flip(planes, 0, width * 3));
            Finds("has depth 2 m instead of 4 m", planes => Flip(planes, width * height * 3, width * 4));
            Finds("Nothing was drawn", planes => Array.Clear(planes, 0, planes.Length));
            Finds("reason is unknown", planes => planes[3 * 70] += 2);  // One byte of one pixel.
            Finds("has depth NaN", planes => BitConverter.GetBytes(float.NaN).CopyTo(planes, width * height * 3));
            Check(SelfTest.Check(Broken(planes => planes[3 * 70] += 1), width, height) == null, "a rounding step");
        }

        /// <summary>The bytes of the slots, where the plugin reads them.</summary>
        public static SurfaceSlot[] Slots(SharedSurface surface)
        {
            ReadOnlySpan<byte> bytes = MemoryMarshal.AsBytes(MemoryMarshal.CreateReadOnlySpan(ref surface, 1));
            return MemoryMarshal.Cast<byte, SurfaceSlot>(bytes.Slice(40)).Slice(0, (int)surface.SlotCount).ToArray();
        }

        static void Structures()
        {
            Check(Marshal.SizeOf<SurfaceSlot>() == 24 && Marshal.SizeOf<SharedSurface>() == 40 + 24 * 8 && Marshal.SizeOf<GpuFrame>() == 32);
            foreach ((string name, int at) in new[]
            {
                ("AllocationSizeBytes", 0), ("FenceHandle", 8), ("LuidHigh", 16), ("LuidLow", 20), ("Width", 24), ("Height", 28),
                ("BottomLeft", 32), ("SlotCount", 36),
            }) Check((int)Marshal.OffsetOf<SharedSurface>(name) == at, name);
            SharedSurface surface = default;
            for (uint i = 0; i < 10; i++)
            {
                surface.Add(new SurfaceSlot { Slot = i, Handle = 100 + i });
                if (i < 8) Check(Slots(surface).Select(slot => slot.Handle).SequenceEqual(Enumerable.Range(100, (int)i + 1).Select(h => (ulong)h)));
            }
            Check(surface.SlotCount == 10, "a slot too many must be counted");
            surface.SetLuid("0xffffffff_0x0000abcd");
            Check(surface.LuidHigh == -1 && surface.LuidLow == 0xabcd);
            Check(SharedSurface.Hex("0xffffffffffffffff") == ulong.MaxValue && SharedSurface.Hex("0x00001A2C") == 0x1a2c);
            foreach (string text in new[] { "", "0x", "1A2C", "0x1g", "-0x1", "0x10000000000000000" }) Throws<FormatException>(() => SharedSurface.Hex(text));
            ulong signal = 0;
            foreach ((ulong release, ulong want) in new[] { (0ul, 1ul), (2ul, 3ul), (2ul, 5ul), (9ul, 11ul), (4ul, 13ul) })
                Check((signal = GpuFrame.NextFenceValue(signal, release)) == want, signal + " instead of " + want);
        }

        static JsonReader Reader(string text)
        {
            byte[] bytes = Encoding.UTF8.GetBytes("??" + text + "}");  // What stands around the text must not matter.
            return new JsonReader(bytes, 2, bytes.Length - 3);
        }

        static byte[] Message(string json)
        {
            byte[] body = Encoding.UTF8.GetBytes(json);
            return BitConverter.GetBytes((uint)body.Length).Concat(body).ToArray();
        }

        static string Text(JsonWriter w) { return Encoding.UTF8.GetString(w.Data, 0, w.Length); }

        static void Near(Vector3 a, Vector3 b) { Check((a - b).Length() < 1e-3f, a + " instead of " + b); }

        static void Check(bool good, string what = "") { if (!good) throw new InvalidOperationException("wrong " + what); }

        static void Throws<T>(Action action) where T : Exception
        {
            try { action(); }
            catch (T) { return; }
            throw new InvalidOperationException("no " + typeof(T).Name);
        }

        static void Test(string name, Action test)
        {
            try
            {
                test();
                Console.WriteLine("ok   " + name);
            }
            catch (Exception e)
            {
                failures++;
                Console.WriteLine("FAIL " + name + ": " + e);
            }
        }
    }
}
