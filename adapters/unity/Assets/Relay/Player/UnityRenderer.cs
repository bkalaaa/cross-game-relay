using System;
using System.Collections.Generic;
using System.Diagnostics;
using Unity.Collections;
using UnityEngine;
using UnityEngine.Experimental.Rendering;
using UnityEngine.Rendering;
using Debug = UnityEngine.Debug;

namespace Relay
{
    /// <summary>Draws the world with one camera of the built-in render pipeline and reads the picture back.</summary>
    public sealed class UnityRenderer : IRenderer, IDisposable
    {
        readonly SceneView view;
        readonly Camera camera;
        readonly int width, height;
        readonly RenderTexture color, packedColor, metres;
        readonly Material packColor, depthToMetres;
        readonly PluginGpuPath gpu;
        bool asyncReadback = SystemInfo.supportsAsyncGPUReadback;
        long framesDrawn;
        double near, far;

        public string EngineName { get { return "unity"; } }
        public string EngineVersion { get { return Application.unityVersion; } }
        public string[] Platforms { get; } = { "windows" };
        /// <summary>Every picture that any camera of this process has finished; Unity itself reports each one.</summary>
        public long FramesDrawn { get { return framesDrawn; } }
        public IGpuPath Gpu { get { return gpu; } }

        /// <summary>Why this computer or project cannot draw the world, or null.</summary>
        public static string Problem()
        {
            if (SystemInfo.graphicsDeviceType == GraphicsDeviceType.Null)
                return "There is no graphics device. Start the player without -nographics";
            if (GraphicsSettings.currentRenderPipeline != null)
                return "This project must use the Built-in Render Pipeline";
            if (!SystemInfo.usesReversedZBuffer)
                return SystemInfo.graphicsDeviceType + " is not supported: use Direct3D 11, Direct3D 12 or Vulkan";
            return null;
        }

        public UnityRenderer(Vespera world, int width, int height)
        {
            this.width = width;
            this.height = height;
            // UNorm, not sRGB: the shaders write values as they go to the screen, encoded once, whatever the
            // colour space of the project.
            color = Target("colour", width, height, GraphicsFormat.R8G8B8A8_UNorm, GraphicsFormat.D32_SFloat);
            packedColor = Target("packed colour", width, (3 * height + 3) / 4, GraphicsFormat.R8G8B8A8_UNorm);
            metres = Target("metres", width, height, GraphicsFormat.R32_SFloat);
            view = new SceneView(world);
            camera = view.Camera;
            camera.targetTexture = color;  // With a target texture, Unity always draws into the whole of it.
            packColor = new Material(SceneView.FindShader("PackColor"));
            packColor.SetTexture("_Source", color, RenderTextureSubElement.Color);
            depthToMetres = new Material(SceneView.FindShader("DepthToMetres"));
            depthToMetres.SetTexture("_Source", color, RenderTextureSubElement.Depth);
            Camera.onPostRender += CountFrame;
            gpu = new PluginGpuPath(color, metres);
        }

        public void Dispose()
        {
            Camera.onPostRender -= CountFrame;
            gpu.Dispose();  // First: it holds the device and the textures.
            if (camera != null) camera.targetTexture = null;
            foreach (RenderTexture target in new[] { color, packedColor, metres })
                if (target != null) target.Release();
        }

        public void SetRange(double near, double far)
        {
            camera.nearClipPlane = (float)near;
            camera.farClipPlane = (float)far;
            // Use and report what the camera accepted.
            this.near = camera.nearClipPlane;
            this.far = camera.farClipPlane;
        }

        /// <summary>
        /// Draw one picture with everything in it, so that shaders and buffers exist, and then the test card, whose
        /// colours and depth must come back unchanged.
        /// </summary>
        public void WarmUp(Vespera world)
        {
            SetRange(0.025, 200);
            var request = new FrameRequest();
            request.Clear();
            request.Z = 4.3;
            request.WantDepth = true;
            Draw(request, world, new Picture());
            string wrong = SelfTest.Run(this, world, width, height);
            if (wrong != null) throw new InvalidOperationException(wrong + " (readback " + Readback + ")");
        }

        public void Draw(FrameRequest request, Vespera world, Picture picture)
        {
            long start = Stopwatch.GetTimestamp();
            view.Place(world);
            System.Numerics.Vector3 at = ViewMath.MirrorZ(new System.Numerics.Vector3((float)request.X, (float)request.Y, (float)request.Z));
            System.Numerics.Quaternion turn = ViewMath.MirrorZ(ViewMath.CameraRotation(request.Yaw, request.Pitch));
            camera.transform.SetPositionAndRotation(SceneView.ToUnity(at), SceneView.ToUnity(turn));
            double[,] projection = ViewMath.Projection(request.FovVerticalDeg, (double)width / height, near, far);
            if (request.HasClip) ViewMath.ClipNear(projection, request.Clip);
            Matrix4x4 matrix = default;
            for (int row = 0; row < 4; row++)
                for (int column = 0; column < 4; column++) matrix[row, column] = (float)projection[row, column];
            camera.projectionMatrix = matrix;
            camera.Render();

            // The plugin copies colour and metres themselves, whose rows and bytes are those of the planes below.
            if (!request.ShareColor) Graphics.Blit(null, packedColor, packColor);
            if (request.WantDepth)
            {
                Matrix4x4 gpu = GL.GetGPUProjectionMatrix(matrix, true);
                System.Numerics.Vector4 d = ViewMath.DepthToMetres(gpu.m00, gpu.m11, gpu.m20, gpu.m21, gpu.m22, gpu.m23);
                depthToMetres.SetVector("_Decode", new Vector4(d.X, d.Y, d.Z, d.W));
                depthToMetres.SetFloat("_Far", (float)far);
                Graphics.Blit(null, metres, depthToMetres);
            }
            long drawn = Stopwatch.GetTimestamp();

            int colorBytes = width * height * 3, depthBytes = width * height * 4;
            picture.ColorBytes = request.ShareColor ? 0 : colorBytes;
            picture.DepthBytes = request.WantDepth && !request.ShareDepth ? depthBytes : 0;
            picture.NearM = near;
            picture.FarM = far;
            if (picture.Planes.Length == 0) picture.Planes = new byte[colorBytes + depthBytes];
            if (picture.ColorBytes + picture.DepthBytes > 0) ReadBack(picture);
            picture.RenderMicros = Micros(drawn - start);
            picture.ReadbackMicros = Micros(Stopwatch.GetTimestamp() - drawn);
        }

        void ReadBack(Picture picture)
        {
            bool withColor = picture.ColorBytes > 0, withDepth = picture.DepthBytes > 0;
            if (asyncReadback)
            {
                // Both requests first, so that the GPU is waited for only once. The formats are those of the targets:
                // TextureFormat.RGBA32 would mean sRGB in a Linear project, and the bytes would be converted again.
                AsyncGPUReadbackRequest colorRead = withColor ? AsyncGPUReadback.Request(packedColor, 0, GraphicsFormat.R8G8B8A8_UNorm) : default;
                AsyncGPUReadbackRequest depthRead = withDepth ? AsyncGPUReadback.Request(metres, 0, GraphicsFormat.R32_SFloat) : default;
                if (withColor) colorRead.WaitForCompletion();
                if (withDepth) depthRead.WaitForCompletion();
                if (!(withColor && colorRead.hasError) && !(withDepth && depthRead.hasError))
                {
                    if (withColor)
                        NativeArray<byte>.Copy(colorRead.GetData<byte>(), 0, picture.Planes, 0, picture.ColorBytes);
                    if (withDepth)
                        NativeArray<byte>.Copy(depthRead.GetData<byte>(), 0, picture.Planes, picture.ColorBytes, picture.DepthBytes);
                    return;
                }
                Debug.LogWarning("[relay] AsyncGPUReadback failed; using ReadPixels from now on");
                asyncReadback = false;
            }
            if (withColor) ReadPixels(packedColor, TextureFormat.RGBA32, picture.Planes, 0, picture.ColorBytes);
            if (withDepth) ReadPixels(metres, TextureFormat.RFloat, picture.Planes, picture.ColorBytes, picture.DepthBytes);
        }

        string Readback { get { return asyncReadback ? "AsyncGPUReadback" : "ReadPixels"; } }

        readonly Dictionary<RenderTexture, Texture2D> copies = new Dictionary<RenderTexture, Texture2D>();

        void ReadPixels(RenderTexture source, TextureFormat format, byte[] target, int offset, int count)
        {
            if (!copies.TryGetValue(source, out Texture2D copy))
                copies[source] = copy = new Texture2D(source.width, source.height, format, false, true);
            RenderTexture.active = source;
            copy.ReadPixels(new Rect(0, 0, source.width, source.height), 0, 0, false);
            RenderTexture.active = null;
            NativeArray<byte>.Copy(copy.GetRawTextureData<byte>(), 0, target, offset, count);
        }

        /// <summary>The renderer as JSON for RELAY_META_OUT. Nothing in it identifies the computer or its user.</summary>
        public string Describe(StartOptions options)
        {
            JsonWriter json = new JsonWriter().Begin('{')
                .Key("adapter_id").Value(options.AdapterId)
                .Key("engine").Value(EngineName)
                .Key("engine_version").Value(EngineVersion)
                .Key("os").Value(SystemInfo.operatingSystemFamily.ToString())
                .Key("graphics_api").Value(SystemInfo.graphicsDeviceType.ToString())
                .Key("video_adapter_name").Value(SystemInfo.graphicsDeviceName)
                .Key("video_adapter_vendor").Value(SystemInfo.graphicsDeviceVendor)
                .Key("video_adapter_api_version").Value(SystemInfo.graphicsDeviceVersion)
                .Key("color_space").Value(QualitySettings.activeColorSpace.ToString())
                .Key("render_pipeline").Value("built-in")
                .Key("batch_mode").Value(Application.isBatchMode)
                .Key("graphics_jobs").Value(SystemInfo.renderingThreadingMode.ToString())
                .Key("readback").Value(Readback)
                .Key("gpu_path").Value(gpu.Problem ?? "offered")
                .Key("width").Value((long)width)
                .Key("height").Value((long)height)
                .End('}');
            return System.Text.Encoding.UTF8.GetString(json.Data, 0, json.Length);
        }

        void CountFrame(Camera finished) { framesDrawn++; }

        static long Micros(long ticks) { return ticks * 1000000 / Stopwatch.Frequency; }

        static RenderTexture Target(string name, int width, int height, GraphicsFormat format, GraphicsFormat depth = GraphicsFormat.None)
        {
            var wanted = new RenderTextureDescriptor(width, height, RenderTextureFormat.ARGB32, 0, 1, RenderTextureReadWrite.Linear)
            {
                graphicsFormat = format,
                depthStencilFormat = depth,
                msaaSamples = 1,
            };
            var target = new RenderTexture(wanted) { name = name, filterMode = FilterMode.Point };
            if (!target.Create()) throw new InvalidOperationException("Cannot create a render target of format " + format);
            return target;
        }
    }
}
