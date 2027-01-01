using System;
using System.Linq;
using System.Net;
using System.Net.Sockets;
using System.Numerics;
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
            Test("messages in pieces and together", Framing);
            Test("axes and camera rotation", Axes);
            Test("projection and depth", Depth);
            Test("clip plane", Clip);
            Test("scene variants", Variants);
            Test("start options", Options);
            Test("picture test", PictureTest);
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
