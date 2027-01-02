using System.Collections.Generic;
using System.Numerics;

namespace Relay
{
    /// <summary>Something to draw: a mesh in Relay's axes that moves as one piece.</summary>
    public sealed class Node
    {
        public readonly string Name;
        public readonly MeshBuilder Mesh;
        public Vector3 Position;
        public Quaternion Rotation = Quaternion.Identity;
        public bool Visible = true;

        public Node(string name, MeshBuilder mesh, Vector3 position = default)
        {
            Name = name;
            Mesh = mesh;
            Position = position;
        }
    }

    /// <summary>Flat-shaded triangles with a colour for each corner. A = 255 glows: light and fog do not change it.</summary>
    public sealed class MeshBuilder
    {
        public readonly List<Vector3> Positions = new List<Vector3>();
        public readonly List<Vector3> Normals = new List<Vector3>();
        public readonly List<uint> Colors = new List<uint>();  // 0xAABBGGRR
        public readonly List<int> Triangles = new List<int>();

        /// <summary>A box by its centre and full size. The colour is 0xRRGGBB as it goes to the screen.</summary>
        public MeshBuilder Box(Vector3 centre, Vector3 size, uint rgb, bool glows = false, Quaternion? turned = null)
        {
            Quaternion turn = turned ?? Quaternion.Identity;
            for (int axis = 0; axis < 3; axis++)
            {
                for (int side = -1; side <= 1; side += 2)
                {
                    Vector3 n = Unit(axis) * side, u = Unit((axis + 1) % 3), v = Unit((axis + 2) % 3) * side;
                    Vector3 Corner(int a, int b) { return centre + Vector3.Transform((n + u * a + v * b) * size / 2, turn); }
                    Polygon(rgb, glows, Corner(-1, -1), Corner(1, -1), Corner(1, 1), Corner(-1, 1));
                }
            }
            return this;
        }

        /// <summary>An octahedron whose two colours alternate from face to face.</summary>
        public MeshBuilder Gem(float radius, float height, uint rgb1, uint rgb2)
        {
            for (int i = 0; i < 4; i++)
            {
                Vector3 a = Ring(i) * radius, b = Ring(i + 1) * radius;
                Polygon(i % 2 == 0 ? rgb1 : rgb2, true, a, b, Vector3.UnitY * height);
                Polygon(i % 2 == 0 ? rgb2 : rgb1, true, b, a, -Vector3.UnitY * height);
            }
            return this;
        }

        /// <summary>A flat polygon, its corners counter-clockwise as seen from outside (right-handed axes).</summary>
        void Polygon(uint rgb, bool glows, params Vector3[] corners)
        {
            int first = Positions.Count;
            Vector3 normal = Vector3.Normalize(Vector3.Cross(corners[1] - corners[0], corners[2] - corners[0]));
            uint color = (rgb >> 16 & 0xff) | (rgb & 0xff00) | (rgb & 0xff) << 16 | (glows ? 0xff000000u : 0);
            foreach (Vector3 corner in corners)
            {
                Positions.Add(corner);
                Normals.Add(normal);
                Colors.Add(color);
            }
            for (int i = 2; i < corners.Length; i++) Triangles.AddRange(new[] { first, first + i - 1, first + i });
        }

        static Vector3 Unit(int axis) { return axis == 0 ? Vector3.UnitX : axis == 1 ? Vector3.UnitY : Vector3.UnitZ; }

        static Vector3 Ring(int i)
        {
            switch (i % 4)
            {
                case 0: return Vector3.UnitX;
                case 1: return -Vector3.UnitZ;
                case 2: return -Vector3.UnitX;
                default: return Vector3.UnitZ;
            }
        }
    }
}
