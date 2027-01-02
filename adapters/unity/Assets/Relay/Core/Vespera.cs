using System;
using System.Collections.Generic;
using System.Linq;
using System.Numerics;
using System.Text;

namespace Relay
{
    /// <summary>
    /// The world Vespera: an avenue of monoliths at dusk. Everything is in Relay's axes and metres, and its state
    /// depends only on the requests. Nothing here knows the engine, the host or the other worlds.
    /// </summary>
    public sealed class Vespera
    {
        const float CollectRadius = 0.8f;
        static readonly string[] KnownVariants = { "foreground_pillar", "exit_wall", "axis_markers", "clear_doorway" };

        public readonly List<Node> Nodes = new List<Node>();
        /// <summary>The names of RELAY_SCENE_VARIANT that this scene has, joined with "+".</summary>
        public readonly string Variant;
        /// <summary>The scene must not use fog: it would change the colours that a check looks for.</summary>
        public readonly bool Fog = true;
        /// <summary>A uniform blue sky instead of the dusk.</summary>
        public readonly bool FlatSky;

        readonly Node[] rings = new Node[3];
        readonly Node[] shards = new Node[3];
        readonly Node heart;

        /// <summary>Invisible; see SelfTest.</summary>
        public readonly Node TestCard = SelfTest.Card();

        public int Score { get; private set; }

        /// <param name="variants">RELAY_SCENE_VARIANT: names joined with "+"; unknown ones are left out.</param>
        /// <param name="doorway">RELAY_SCENE_DOORWAY: "[x, y, z, yaw]" of the doorway, or null for the origin.</param>
        public Vespera(string variants = null, string doorway = null)
        {
            string[] has = (variants ?? "").Split('+').Where(name => KnownVariants.Contains(name)).ToArray();
            Variant = string.Join("+", has);
            FlatSky = has.Contains("exit_wall");
            Fog = !FlatSky && !has.Contains("axis_markers");
            double[] door = ParseDoorway(doorway);
            var doorAt = new Vector3((float)door[0], (float)door[1], (float)door[2]);
            Quaternion doorTurn = ViewMath.CameraRotation(door[3], 0);
            Vector3 intoRoom = Vector3.Transform(Vector3.UnitZ, doorTurn);
            bool clear = has.Contains("clear_doorway");
            // With clear_doorway, nothing of this scene but the ground stands behind the doorway.
            bool Keep(Vector3 at) { return !clear || Vector3.Dot(at - doorAt, intoRoom) >= -0.01f; }

            Nodes.Add(new Node("ground", new MeshBuilder().Box(new Vector3(0, -0.1f, 10), new Vector3(90, 0.2f, 100), 0x211a2e)));
            Nodes.Add(new Node("avenue", Avenue(Keep)));
            for (int i = 0; i < rings.Length; i++)
            {
                rings[i] = new Node("ring " + i, Ring(1.9f - 0.45f * i, new uint[] { 0xff9d4d, 0xf0647e, 0x8be0d4 }[i]), new Vector3(0, 3.3f, 17));
                rings[i].Visible = Keep(rings[i].Position);
                Nodes.Add(rings[i]);
            }
            heart = new Node("heart", new MeshBuilder()
                .Box(Vector3.Zero, new Vector3(0.5f, 1.5f, 0.26f), 0x3a3050)
                .Box(Vector3.Zero, new Vector3(0.06f, 1.2f, 0.28f), 0xffc37a, true), new Vector3(0, 3.3f, 17));
            heart.Visible = Keep(heart.Position);
            Nodes.Add(heart);
            for (int i = 0; i < shards.Length; i++)
            {
                // The same places as goal.points in adapter.json.
                var at = new[] { new Vector3(0, 1.15f, 6.5f), new Vector3(-1.8f, 1.15f, 8.3f), new Vector3(1.8f, 1.15f, 8.3f) }[i];
                shards[i] = new Node("shard " + i, new MeshBuilder().Gem(0.27f, 0.4f, 0xffe0a0, 0xe59a4a), at);
                Nodes.Add(shards[i]);
            }

            var boxes = new MeshBuilder();
            if (has.Contains("foreground_pillar"))
                boxes.Box(new Vector3(0.7f, 1.3f, 2), new Vector3(0.4f, 2.6f, 0.4f), 0xb89ad8);
            if (has.Contains("exit_wall"))
                boxes.Box(new Vector3(0, 1.8f, -0.8f), new Vector3(6, 3.6f, 0.1f), 0xff00ff, true)
                    .Box(new Vector3(-0.9f, 1, 0.06f), new Vector3(1, 1, 0.1f), 0xffff00, true)
                    .Box(new Vector3(0, 16, 35), new Vector3(12, 10, 1), 0x00ffff, true);
            if (has.Contains("axis_markers"))
                boxes.Box(new Vector3(1.2f, 1.6f, 2), new Vector3(0.5f, 0.5f, 0.5f), 0xff0000, true)
                    .Box(new Vector3(0, 2.5f, 2), new Vector3(0.5f, 0.5f, 0.5f), 0x00ff00, true)
                    .Box(new Vector3(0, 1.6f, 1.5f), new Vector3(0.5f, 0.7f, 0.5f), 0x0000ff, true);
            if (boxes.Positions.Count > 0)
                Nodes.Add(new Node("variant", boxes, doorAt) { Rotation = doorTurn });
            Nodes.Add(TestCard);
            Advance(0, 0, 0, false);
        }

        /// <summary>Move the world to a time. The player collects shards only while they are in this world.</summary>
        public void Advance(double time, double x, double z, bool playerIsHere)
        {
            for (int i = 0; i < rings.Length; i++)
            {
                double spin = time * (0.35 + 0.2 * i) * (i == 1 ? -1 : 1);
                rings[i].Rotation = Turn(Vector3.UnitY, 0.5 * Math.Sin(time * 0.43 + i * 2))
                    * Turn(Vector3.UnitX, 0.6 * Math.Sin(time * 0.61 + i * 1.3)) * Turn(Vector3.UnitZ, spin);
            }
            heart.Rotation = Turn(Vector3.UnitY, time * 0.8);
            foreach (Node shard in shards)
            {
                shard.Position.Y = 1.15f + 0.13f * (float)Math.Sin(time * 2 + shard.Position.X);
                shard.Rotation = Turn(Vector3.UnitY, time * 1.6);
                double dx = x - shard.Position.X, dz = z - shard.Position.Z;
                if (playerIsHere && shard.Visible && dx * dx + dz * dz < CollectRadius * CollectRadius)
                {
                    shard.Visible = false;
                    Score++;
                }
            }
        }

        static MeshBuilder Avenue(Func<Vector3, bool> keep)
        {
            var mesh = new MeshBuilder();
            void Add(float x, float y, float z, float w, float h, float d, uint rgb, bool glows = false)
            {
                var at = new Vector3(x, y, z);
                if (keep(at)) mesh.Box(at, new Vector3(w, h, d), rgb, glows);
            }

            for (int side = -1; side <= 1; side += 2)
            {
                for (int i = 0; i < 9; i++)
                {
                    float height = 4.4f + 2.2f * (float)Math.Abs(Math.Sin(i * 1.9 + side));
                    float x = side * (5.3f + 0.8f * (i * 7 % 3)), z = 0.9f + 2.9f * i;
                    Add(x, height / 2, z, 1.3f, height, 0.85f, i % 2 == 0 ? 0x3b3354u : 0x463a5cu);
                    // A seam of light in the side that faces the avenue, and another that faces the doorway.
                    Add(x - side * 0.66f, height * 0.47f, z, 0.03f, height * 0.8f, 0.07f, i % 3 == 0 ? 0xf0647eu : 0xff9d4du, true);
                    Add(x - side * 0.3f, height * 0.6f, z - 0.43f, 0.05f, height * 0.5f, 0.03f, 0xffc37a, true);
                }
                for (int i = 0; i < 13; i++) Add(side * 3.4f, 0.02f, 1 + 2 * i, 0.06f, 0.04f, 1.9f, 0xff9d4d, true);
                // Dark silhouettes far behind the doorway.
                for (int i = 0; i < 4; i++)
                {
                    float height = 3.5f + 1.7f * ((i * 5 + side + 1) % 4);
                    float x = side * (1.6f + 3.1f * i), z = -10 - 2.3f * (i * 3 % 4);
                    Add(x, height / 2, z, 1.5f, height, 1, 0x332b48);
                    Add(x, height * 0.55f, z + 0.51f, 0.08f, height * 0.7f, 0.03f, i % 2 == 0 ? 0x8be0d4u : 0xf0647eu, true);
                }
            }
            for (int i = 0; i < 12; i++)  // Slabs across the avenue.
                Add(0, 0.006f, 1.2f + 2 * i, 6.7f, 0.012f, 0.09f, 0x6a5684);
            Add(0, 3.7f, 27, 3, 7.4f, 1.2f, 0x2e2744);  // The great monolith at the end.
            Add(-0.8f, 3.7f, 26.38f, 0.07f, 6.4f, 0.04f, 0xffc37a, true);
            Add(0.8f, 3.7f, 26.38f, 0.07f, 6.4f, 0.04f, 0xffc37a, true);
            return mesh;
        }

        static MeshBuilder Ring(float radius, uint rgb)
        {
            var mesh = new MeshBuilder();
            const int parts = 20;
            for (int i = 0; i < parts; i++)
            {
                Quaternion turn = Turn(Vector3.UnitZ, 2 * Math.PI * i / parts);
                bool glows = i % 5 == 0;
                mesh.Box(Vector3.Transform(new Vector3(radius, 0, 0), turn), new Vector3(0.16f, radius * 0.24f, 0.22f),
                    glows ? rgb : 0x54486e, glows, turn);
            }
            return mesh;
        }

        static Quaternion Turn(Vector3 axis, double angle) { return Quaternion.CreateFromAxisAngle(axis, (float)angle); }

        static double[] ParseDoorway(string json)
        {
            var pose = new double[4];
            if (string.IsNullOrWhiteSpace(json)) return pose;
            byte[] text = Encoding.UTF8.GetBytes(json);
            var reader = new JsonReader(text, 0, text.Length);
            reader.BeginArray();
            for (int i = 0; reader.NextItem(); i++)
            {
                double value = reader.ReadDouble();
                if (i < 4) pose[i] = value;
            }
            return pose;
        }
    }
}
