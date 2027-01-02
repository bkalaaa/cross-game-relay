using System;
using System.Diagnostics;
using System.IO;
using System.Net.Sockets;

namespace Relay
{
    /// <summary>How the host started this process (protocol section 3).</summary>
    public sealed class StartOptions
    {
        public string Host, Token, AdapterId, SceneVariant, SceneDoorway, MetaOut;
        public int Port, Width = 640, Height = 360;

        /// <summary>The token comes from the environment only and is never printed.</summary>
        public static StartOptions Read(string[] args, Func<string, string> environment)
        {
            string Variable(string name, string fallback)
            {
                string value = environment(name);
                return string.IsNullOrEmpty(value) ? fallback : value;
            }

            var options = new StartOptions
            {
                Host = Variable("RELAY_HOST", "127.0.0.1"),
                Token = Variable("RELAY_AUTH_TOKEN", ""),
                AdapterId = Variable("RELAY_ADAPTER_ID", "vespera"),
                SceneVariant = Variable("RELAY_SCENE_VARIANT", ""),
                SceneDoorway = Variable("RELAY_SCENE_DOORWAY", ""),
                MetaOut = Variable("RELAY_META_OUT", ""),
            };
            int.TryParse(Variable("RELAY_PORT", "0"), out options.Port);
            for (int i = 0; i + 1 < args.Length; i++)
            {
                if (args[i] == "--port") int.TryParse(args[i + 1], out options.Port);
                else if (args[i] == "--width") int.TryParse(args[i + 1], out options.Width);
                else if (args[i] == "--height") int.TryParse(args[i + 1], out options.Height);
            }
            return options;
        }

        /// <summary>What is missing, or null.</summary>
        public string Problem()
        {
            if (Token.Length == 0) return "RELAY_AUTH_TOKEN is not set: start this program through Relay";
            if (Port <= 0 || Port > 65535) return "RELAY_PORT or --port is missing";
            if (Width <= 0 || Height <= 0) return "--width and --height must be positive";
            return null;
        }
    }

    /// <summary>One frame_req, reused for every request.</summary>
    public sealed class FrameRequest
    {
        public ulong FrameId;
        public double Time, X, Y, Z, Yaw, Pitch, FovVerticalDeg;
        public bool Active, SkipRender, WantDepth, HasClip;
        public readonly double[] Clip = new double[4];

        /// <summary>The textures that the host wants written. Slot is -1 if it names none.</summary>
        public string Surface, DepthSurface;
        public int Slot;
        /// <summary>Set by the session: this plane is copied on the GPU, so it is not read back.</summary>
        public bool ShareColor, ShareDepth;

        /// <summary>Optional fields hold for one request only.</summary>
        public void Clear()
        {
            FrameId = 0;
            Time = X = Z = Yaw = Pitch = 0;
            Y = 1.6;
            FovVerticalDeg = 60;
            Active = SkipRender = WantDepth = HasClip = ShareColor = ShareDepth = false;
            Surface = DepthSurface = null;
            Slot = -1;
        }
    }

    /// <summary>A picture that the renderer made, reused for every frame.</summary>
    public sealed class Picture
    {
        public byte[] Planes = new byte[0];  // RGB8, then R32_SFLOAT.
        public int ColorBytes, DepthBytes;   // 0 for a plane that nobody asked for, or that is copied on the GPU.
        public double NearM, FarM;           // What the camera really used.
        public long RenderMicros, ReadbackMicros;
    }

    /// <summary>What the engine does for the session. The tests have another one, without Unity.</summary>
    public interface IRenderer
    {
        string EngineName { get; }
        string EngineVersion { get; }
        string[] Platforms { get; }
        /// <summary>The number of pictures that the engine itself has drawn, wanted or not.</summary>
        long FramesDrawn { get; }
        IGpuPath Gpu { get; }
        void SetRange(double near, double far);
        void Draw(FrameRequest request, Vespera world, Picture picture);
    }

    /// <summary>An adapter's side of Relay protocol 1.0. Call Pump until it returns false, then exit with ExitCode.</summary>
    public sealed class Session : IDisposable
    {
        public const int ExitOk = 0, ExitHostGone = 1, ExitRefused = 2, ExitFailed = 3;

        readonly StartOptions options;
        readonly IRenderer renderer;
        readonly Vespera world;
        readonly Connection connection;
        readonly Action<string> log;
        readonly JsonWriter json = new JsonWriter();
        readonly FrameRequest request = new FrameRequest();
        readonly Picture picture = new Picture();
        readonly Stopwatch clock = Stopwatch.StartNew();
        string type = "";
        double nearM = 0.025, farM = 200;
        bool accepted;

        // The rings that are open, or null, and their fence.
        string colorRing, depthRing;
        readonly ulong[] released = new ulong[SharedSurface.MaxSlots];
        ulong lastRelease, lastSignal;

        // Fields of messages other than frame_req.
        ulong sequence, releaseValue;
        bool isAccepted, isDepthPlane;
        string detail, ringOfDepth;
        int releasedSlot;
        SharedSurface surface;

        public int ExitCode { get; private set; }

        public Session(StartOptions options, IRenderer renderer, Vespera world, Action<string> log)
        {
            this.options = options;
            this.renderer = renderer;
            this.world = world;
            this.log = log;
            renderer.SetRange(nearM, farM);
            connection = Connection.Open(options.Host, options.Port);
            SendHello();
        }

        /// <summary>
        /// Answer messages until one frame is done or nothing comes for <paramref name="waitMs"/>, so that the
        /// engine's own loop can run in between. Returns false when this process must exit.
        /// </summary>
        public bool Pump(int waitMs)
        {
            try
            {
                while (connection.TryReceive(waitMs, out JsonReader message))
                {
                    Parse(message);
                    switch (type)
                    {
                        case "hello_ack":
                            if (!isAccepted) return End(ExitRefused, "The host refused this world: " + detail);
                            accepted = true;
                            renderer.SetRange(nearM, farM);
                            break;
                        case "frame_req":
                            if (!accepted) return End(ExitFailed, "frame_req before hello_ack");
                            Answer();
                            return true;
                        case "heartbeat":
                            connection.Send(json.Clear().Begin('{').Key("type").Value("heartbeat_ack")
                                .Key("seq").Value(sequence).Key("monotonic_ms").Value(clock.ElapsedMilliseconds).End('}'));
                            break;
                        case "surface_init":
                            OpenRing();
                            break;
                        case "slot_release":
                            if (request.Surface != colorRing || releasedSlot < 0 || releasedSlot >= released.Length) break;
                            released[releasedSlot] = Math.Max(released[releasedSlot], releaseValue);
                            lastRelease = Math.Max(lastRelease, releaseValue);
                            break;
                        case "surface_teardown":
                            if (request.Surface != null) CloseRing(request.Surface);
                            break;
                        case "shutdown":
                            return End(ExitOk, "Shutdown: " + detail);
                        case "error":
                            return End(ExitFailed, "The host reported an error: " + detail);
                    }
                }
                return true;
            }
            catch (Exception e) when (e is EndOfStreamException || e is SocketException)
            {
                return End(ExitHostGone, "The host is gone: " + e.Message);
            }
            catch (Exception e)
            {
                log(e.ToString());
                TrySendError(e.GetType().Name + ": " + e.Message);
                return End(ExitFailed, "This world cannot go on");
            }
        }

        public void Dispose() { connection.Dispose(); }

        bool End(int code, string why)
        {
            ExitCode = code;
            log(why);
            connection.Dispose();
            return false;
        }

        void OpenRing()
        {
            string ring = request.Surface ?? "", problem = renderer.Gpu.Problem;
            if (problem == null)
            {
                problem = renderer.Gpu.Open(ref surface, isDepthPlane);
                if (problem == null && !isDepthPlane)
                {
                    colorRing = ring;
                    depthRing = null;
                    Array.Clear(released, 0, released.Length);
                    lastRelease = lastSignal = 0;
                }
                else if (problem == null && ringOfDepth == colorRing) depthRing = ring;
                else if (problem == null)
                {
                    problem = "The depth ring belongs to another colour ring";
                    renderer.Gpu.Close(true);
                }
            }
            string what = (isDepthPlane ? "depth " : "colour ") + surface.Width + "x" + surface.Height + " in " + surface.SlotCount + " slots";
            log(problem == null ? "GPU path: opened " + what : "GPU path: refused " + what + ": " + problem);
            json.Clear().Begin('{').Key("type").Value("surface_ack").Key("surface_id").Value(ring).Key("ok").Value(problem == null);
            if (problem != null) json.Key("error").Value(problem);
            connection.Send(json.End('}'));
        }

        void CloseRing(string ring)
        {
            if (ring != colorRing && ring != depthRing) return;
            renderer.Gpu.Close(ring == depthRing);
            log("GPU path: closed " + ring + (detail.Length > 0 ? ": " + detail : ""));
            depthRing = null;
            if (ring == colorRing) colorRing = null;
        }

        /// <summary>Copy the picture into the slot that the request names. Returns what went wrong, or null.</summary>
        string Share()
        {
            if (colorRing == null || request.Surface != colorRing || request.Slot >= released.Length)
                return "The request names slot " + request.Slot + " of a ring that is not open";
            // Taken before the copy, so that no value is ever used twice.
            lastSignal = GpuFrame.NextFenceValue(lastSignal, lastRelease);
            var frame = new GpuFrame
            {
                FrameId = request.FrameId, WaitValue = released[request.Slot], SignalValue = lastSignal,
                Slot = (uint)request.Slot, WriteDepth = request.ShareDepth ? 1u : 0,
            };
            return renderer.Gpu.Copy(ref frame);
        }

        void Answer()
        {
            world.Advance(request.Time, request.X, request.Z, request.Active);
            if (!request.SkipRender)
            {
                request.ShareColor = request.Slot >= 0;
                request.ShareDepth = request.ShareColor && request.WantDepth && depthRing != null && request.DepthSurface == depthRing;
                renderer.Draw(request, world, picture);
                string problem = request.ShareColor ? Share() : null;
                if (problem != null)
                {
                    // The host waits for a fence value that will not come. This makes it give up the GPU path, and with
                    // it this world, whose doorway it then closes.
                    log("GPU path: frame " + request.FrameId + " failed: " + problem);
                    connection.Send(json.Clear().Begin('{').Key("type").Value("error").Key("code").Value(2003L).Key("fatal").Value(false)
                        .Key("detail").Value(problem).Key("frame_id").Value(request.FrameId).End('}'));
                    return;
                }
            }
            json.Clear().Begin('{').Key("type").Value("frame_resp").Key("frame_id").Value(request.FrameId)
                .Key("status").Value("ok").Key("hud_kv").Begin('{').Key("score").Value((long)world.Score).End('}')
                .Key("events").Begin('[').End(']');
            if (request.SkipRender)
            {
                connection.Send(json.Key("inline_planes").Begin('[').End(']').End('}'));
                return;
            }
            if (request.ShareColor)
                json.Key("transport").Value("gpu_win32_nt").Key("surface_id").Value(colorRing)
                    .Key("surface_slot").Value((long)request.Slot).Key("fence_value").Value(lastSignal);
            if (request.ShareDepth) json.Key("depth_surface_id").Value(depthRing);
            json.Key("telemetry").Begin('{').Key("render_us").Value(picture.RenderMicros)
                .Key("readback_us").Value(picture.ReadbackMicros).Key("frames_drawn").Value(renderer.FramesDrawn).End('}')
                .Key("inline_planes").Begin('[');
            if (picture.ColorBytes > 0) Plane("color", "RGB8", picture.ColorBytes);
            if (picture.DepthBytes > 0) Plane("depth", "R32_SFLOAT", picture.DepthBytes);
            json.End(']');
            if (request.WantDepth)
                json.Key("projection").Begin('{').Key("near_m").Value(picture.NearM).Key("far_m").Value(picture.FarM).End('}');
            connection.Send(json.End('}'), picture.Planes, picture.ColorBytes + picture.DepthBytes);
        }

        void Plane(string name, string format, int bytes)
        {
            json.Begin('{').Key("plane").Value(name).Key("format").Value(format).Key("byte_len").Value((long)bytes).End('}');
        }

        void TrySendError(string text)
        {
            try
            {
                // 2003: the only code of the protocol for an adapter whose rendering failed.
                connection.Send(json.Clear().Begin('{').Key("type").Value("error").Key("code").Value(2003L)
                    .Key("fatal").Value(true).Key("detail").Value(text).End('}'));
            }
            catch (Exception e) when (e is SocketException || e is ObjectDisposedException)
            {
                log("The error could not be sent: " + e.Message);
            }
        }

        void SendHello()
        {
            json.Clear().Begin('{').Key("type").Value("hello").Key("protocol_version").Value("1.0.0")
                .Key("adapter_id").Value(options.AdapterId).Key("token").Value(options.Token);
            using (Process self = Process.GetCurrentProcess()) json.Key("pid").Value((long)self.Id);
            json.Key("engine").Begin('{').Key("name").Value(renderer.EngineName)
                .Key("version").Value(renderer.EngineVersion).End('}');
            string noGpu = renderer.Gpu.Problem;
            log("GPU path: " + (noGpu == null ? "offered" : "not offered: " + noGpu));
            if (noGpu == null) json.Key("adapter_luid").Value(renderer.Gpu.Luid);
            // The same as capabilities in adapter.json, except for a GPU path that does not work here. A test compares them.
            json.Key("capabilities").Begin('{');
            if (noGpu == null)
                json.Key("transports").Strings("gpu_win32_nt", "cpu_rgb8_tcp").Key("sync_kinds").Strings("d3d12_fence")
                    .Key("depth_shared").Value(true);
            else
                json.Key("transports").Strings("cpu_rgb8_tcp").Key("sync_kinds").Strings()
                    .Key("depth_shared").Value(false).Key("depth_shared_reason").Value(noGpu);
            json.Key("depth_plane").Value(true).Key("depth_formats").Strings("R32_SFLOAT")
                .Key("oblique_clip").Strings("matrix").Key("origin").Value("bottom_left")
                .Key("colorspace").Value("srgb_encoded_unorm").Key("control_mode").Value("host_locomotion")
                .Key("platforms").Strings(renderer.Platforms).End('}');
            if (world.Variant.Length > 0) json.Key("scene_variant").Value(world.Variant);
            connection.Send(json.End('}'));
        }

        void Parse(JsonReader message)
        {
            // One pass for every type, because the key "type" can stand anywhere.
            type = "";
            request.Clear();
            sequence = 0;
            isAccepted = false;
            detail = "";
            releaseValue = 0;
            releasedSlot = -1;
            isDepthPlane = false;
            ringOfDepth = null;
            surface = default;
            message.BeginObject();
            while (message.NextKey())
            {
                if (message.IsNull()) message.Skip();
                else if (message.KeyIs("type")) type = message.ReadString("frame_req", "slot_release");
                else if (message.KeyIs("frame_id")) request.FrameId = message.ReadUlong();
                else if (message.KeyIs("sim_time_s")) request.Time = message.ReadDouble();
                else if (message.KeyIs("active")) request.Active = message.ReadBool();
                else if (message.KeyIs("skip_render")) request.SkipRender = message.ReadBool();
                else if (message.KeyIs("request_depth")) request.WantDepth = message.ReadBool();
                else if (message.KeyIs("camera")) ParseCamera(ref message);
                else if (message.KeyIs("oblique_clip_plane")) ParseClip(ref message);
                else if (message.KeyIs("seq")) sequence = message.ReadUlong();
                else if (message.KeyIs("accepted")) isAccepted = message.ReadBool();
                else if (message.KeyIs("projection")) ParseProjection(ref message);
                else if (message.KeyIs("surface_id")) request.Surface = message.ReadString(colorRing);
                else if (message.KeyIs("surface_slot")) request.Slot = ReadSlot(ref message);
                else if (message.KeyIs("depth_surface_id")) request.DepthSurface = message.ReadString(depthRing);
                else if (message.KeyIs("slot")) releasedSlot = ReadSlot(ref message);
                else if (message.KeyIs("release_fence_value")) releaseValue = message.ReadUlong();
                else if (message.KeyIs("plane")) isDepthPlane = message.ReadString() == "depth";
                else if (message.KeyIs("color_surface_id")) ringOfDepth = message.ReadString(colorRing);
                else if (message.KeyIs("adapter_luid")) surface.SetLuid(message.ReadString());
                else if (message.KeyIs("width")) surface.Width = (uint)message.ReadUlong();
                else if (message.KeyIs("height")) surface.Height = (uint)message.ReadUlong();
                else if (message.KeyIs("origin")) surface.BottomLeft = message.ReadString() == "bottom_left" ? 1u : 0;
                else if (message.KeyIs("allocation_size_bytes")) surface.AllocationSizeBytes = message.ReadUlong();
                else if (message.KeyIs("slots")) ParseSlots(ref message);
                else if (message.KeyIs("sync")) ParseSync(ref message);
                else if (message.KeyIs("detail") || message.KeyIs("reason")) detail = message.ReadString(detail);
                else message.Skip();
            }
        }

        static int ReadSlot(ref JsonReader message) { return (int)Math.Min(message.ReadUlong(), int.MaxValue); }

        void ParseSlots(ref JsonReader message)
        {
            message.BeginArray();
            while (message.NextItem())
            {
                SurfaceSlot slot = default;
                message.BeginObject();
                while (message.NextKey())
                {
                    if (message.KeyIs("slot")) slot.Slot = (uint)ReadSlot(ref message);
                    else if (message.KeyIs("handle")) slot.Handle = SharedSurface.Hex(message.ReadString());
                    else if (message.KeyIs("stride_bytes")) slot.StrideBytes = (uint)message.ReadUlong();
                    else if (message.KeyIs("offset_bytes")) slot.OffsetBytes = message.ReadUlong();
                    else message.Skip();
                }
                surface.Add(slot);
            }
        }

        void ParseSync(ref JsonReader message)
        {
            message.BeginObject();
            while (message.NextKey())
            {
                if (message.KeyIs("fence_handle")) surface.FenceHandle = SharedSurface.Hex(message.ReadString());
                else message.Skip();
            }
        }

        void ParseCamera(ref JsonReader message)
        {
            message.BeginObject();
            while (message.NextKey())
            {
                if (message.KeyIs("x")) request.X = message.ReadDouble();
                else if (message.KeyIs("y")) request.Y = message.ReadDouble();
                else if (message.KeyIs("z")) request.Z = message.ReadDouble();
                else if (message.KeyIs("yaw")) request.Yaw = message.ReadDouble();
                else if (message.KeyIs("pitch")) request.Pitch = message.ReadDouble();
                else if (message.KeyIs("fov_v_deg")) request.FovVerticalDeg = message.ReadDouble();
                else message.Skip();
            }
        }

        void ParseClip(ref JsonReader message)
        {
            int count = 0;
            message.BeginArray();
            while (message.NextItem())
            {
                double value = message.ReadDouble();
                if (count < 4) request.Clip[count] = value;
                count++;
            }
            if (count != 4) throw new FormatException("oblique_clip_plane has " + count + " numbers, not 4");
            request.HasClip = true;
        }

        void ParseProjection(ref JsonReader message)
        {
            message.BeginObject();
            while (message.NextKey())
            {
                if (message.KeyIs("near_m")) nearM = message.ReadDouble();
                else if (message.KeyIs("far_m")) farM = message.ReadDouble();
                else message.Skip();
            }
        }
    }
}
