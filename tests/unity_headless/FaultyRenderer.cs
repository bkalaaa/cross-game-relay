using System;
using System.Linq;
using System.Numerics;

namespace Relay
{
    /// <summary>Draws wrong pictures on purpose, so that a test can show that a check finds them.</summary>
    sealed class FaultyRenderer : IRenderer
    {
        readonly IRenderer inner;
        readonly string fault;
        double[] last;

        public string EngineName => inner.EngineName;
        public string EngineVersion => inner.EngineVersion;
        public string[] Platforms => inner.Platforms;
        public long FramesDrawn => inner.FramesDrawn;
        public IGpuPath Gpu => inner.Gpu;

        /// <param name="fault">"mirror": the monoliths stand on the wrong side of the avenue. "late": each picture shows
        /// the camera of the request before. "behind": the camera turns a little where the player is not.</param>
        public FaultyRenderer(IRenderer inner, Vespera world, string fault)
        {
            this.inner = inner;
            this.fault = fault;
            if (!new[] { "mirror", "late", "behind" }.Contains(fault)) throw new ArgumentException("unknown fault " + fault);
            if (fault != "mirror") return;
            MeshBuilder avenue = world.Nodes.Single(node => node.Name == "avenue").Mesh;
            var mirror = new Vector3(-1, 1, 1);
            for (int i = 0; i < avenue.Positions.Count; i++)
            {
                avenue.Positions[i] *= mirror;
                avenue.Normals[i] *= mirror;
            }
        }

        public void SetRange(double near, double far) { inner.SetRange(near, far); }

        public void Draw(FrameRequest request, Vespera world, Picture picture)
        {
            var wanted = new[] { request.X, request.Y, request.Z, request.Yaw, request.Pitch };
            if (fault == "late" && last != null) Look(request, last);
            if (fault == "behind" && !request.Active) request.Yaw += 0.03;
            inner.Draw(request, world, picture);
            Look(request, wanted);
            last = wanted;
        }

        static void Look(FrameRequest request, double[] pose)
        {
            request.X = pose[0];
            request.Y = pose[1];
            request.Z = pose[2];
            request.Yaw = pose[3];
            request.Pitch = pose[4];
        }
    }
}
