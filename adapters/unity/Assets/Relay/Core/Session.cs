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

        /// <summary>Optional fields hold for one request only.</summary>
        public void Clear()
        {
            FrameId = 0;
            Time = X = Z = Yaw = Pitch = 0;
            Y = 1.6;
            FovVerticalDeg = 60;
            Active = SkipRender = WantDepth = HasClip = false;
        }
    }

    /// <summary>A picture that the renderer made, reused for every frame.</summary>
    public sealed class Picture
    {
        public byte[] Planes = new byte[0];  // RGB8, then R32_SFLOAT if asked for.
        public int ColorBytes, DepthBytes;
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
        string type = "", surfaceId = "";
        double nearM = 0.025, farM = 200;
        bool accepted;

        // Fields of messages other than frame_req.
        ulong sequence;
        bool isAccepted;
        string detail;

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
                            connection.Send(json.Clear().Begin('{').Key("type").Value("surface_ack")
                                .Key("surface_id").Value(surfaceId).Key("ok").Value(false)
                                .Key("error").Value("This adapter sends its pictures inline").End('}'));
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

        void Answer()
        {
            world.Advance(request.Time, request.X, request.Z, request.Active);
            json.Clear().Begin('{').Key("type").Value("frame_resp").Key("frame_id").Value(request.FrameId)
                .Key("status").Value("ok").Key("hud_kv").Begin('{').Key("score").Value((long)world.Score).End('}')
                .Key("events").Begin('[').End(']');
            if (request.SkipRender)
            {
                connection.Send(json.Key("inline_planes").Begin('[').End(']').End('}'));
                return;
            }
            renderer.Draw(request, world, picture);
            json.Key("telemetry").Begin('{').Key("render_us").Value(picture.RenderMicros)
                .Key("readback_us").Value(picture.ReadbackMicros).Key("frames_drawn").Value(renderer.FramesDrawn).End('}')
                .Key("inline_planes").Begin('[');
            Plane("color", "RGB8", picture.ColorBytes);
            if (request.WantDepth) Plane("depth", "R32_SFLOAT", picture.DepthBytes);
            json.End(']');
            if (request.WantDepth)
                json.Key("projection").Begin('{').Key("near_m").Value(picture.NearM).Key("far_m").Value(picture.FarM).End('}');
            connection.Send(json.End('}'), picture.Planes, picture.ColorBytes + (request.WantDepth ? picture.DepthBytes : 0));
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
            // The same as capabilities in adapter.json; a test compares them.
            json.Key("capabilities").Begin('{')
                .Key("transports").Strings("cpu_rgb8_tcp").Key("sync_kinds").Strings()
                .Key("depth_plane").Value(true).Key("depth_formats").Strings("R32_SFLOAT")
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
            message.BeginObject();
            while (message.NextKey())
            {
                if (message.IsNull()) message.Skip();
                else if (message.KeyIs("type")) type = message.ReadString("frame_req");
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
                else if (message.KeyIs("surface_id")) surfaceId = message.ReadString(surfaceId);
                else if (message.KeyIs("detail") || message.KeyIs("reason")) detail = message.ReadString(detail);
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
