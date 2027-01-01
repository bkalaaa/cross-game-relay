using System;
using System.Linq;
using UnityEngine;
using UnityEngine.Rendering;

namespace Relay
{
    /// <summary>The GameObjects, materials and camera that show a Vespera world.</summary>
    public sealed class SceneView
    {
        public readonly Camera Camera;

        readonly GameObject[] objects;

        public SceneView(Vespera world)
        {
            var root = new GameObject("Vespera").transform;
            Camera = new GameObject("Camera").AddComponent<Camera>();
            Camera.transform.SetParent(root, false);
            Camera.enabled = false;  // It draws only when Render is called.
            Camera.clearFlags = CameraClearFlags.SolidColor;
            Camera.backgroundColor = Color.black;
            Camera.allowHDR = false;
            Camera.allowMSAA = false;
            Camera.renderingPath = RenderingPath.Forward;

            var surface = new Material(FindShader("Surface"));
            surface.SetFloat("_Fog", world.Fog ? 1 : 0);
            objects = world.Nodes.Select(node => Make(node.Name, ToUnity(node.Mesh), surface, root)).ToArray();

            var skyMaterial = new Material(FindShader("Sky"));
            skyMaterial.SetFloat("_Flat", world.FlatSky ? 1 : 0);
            Make("sky", SkyMesh(), skyMaterial, root);
        }

        /// <summary>Move the objects to where the world has them.</summary>
        public void Place(Vespera world)
        {
            for (int i = 0; i < objects.Length; i++)
            {
                Node node = world.Nodes[i];
                if (objects[i].activeSelf != node.Visible) objects[i].SetActive(node.Visible);
                objects[i].transform.SetPositionAndRotation(
                    ToUnity(ViewMath.MirrorZ(node.Position)), ToUnity(ViewMath.MirrorZ(node.Rotation)));
            }
        }

        /// <summary>The shaders lie in a Resources folder, so every build contains them although no asset uses them.</summary>
        public static Shader FindShader(string name)
        {
            var shader = Resources.Load<Shader>("Relay/" + name);
            if (shader == null || !shader.isSupported)
                throw new InvalidOperationException("The shader Relay/" + name + " is missing or does not work here");
            return shader;
        }

        public static Vector3 ToUnity(System.Numerics.Vector3 v) { return new Vector3(v.X, v.Y, v.Z); }

        public static Quaternion ToUnity(System.Numerics.Quaternion q) { return new Quaternion(q.X, q.Y, q.Z, q.W); }

        static Mesh ToUnity(MeshBuilder source)
        {
            // Mirroring z turns counter-clockwise triangles into clockwise ones, which is what Unity wants.
            var mesh = new Mesh
            {
                vertices = source.Positions.Select(v => ToUnity(ViewMath.MirrorZ(v))).ToArray(),
                normals = source.Normals.Select(v => ToUnity(ViewMath.MirrorZ(v))).ToArray(),
                colors32 = source.Colors.Select(c => new Color32((byte)c, (byte)(c >> 8), (byte)(c >> 16), (byte)(c >> 24))).ToArray(),
            };
            if (source.Positions.Count > 65535) throw new InvalidOperationException("Too many corners for 16-bit indices");
            mesh.triangles = source.Triangles.ToArray();
            mesh.RecalculateBounds();
            return mesh;
        }

        /// <summary>A rectangle in view space that is larger than any view. The shader puts it at the far plane.</summary>
        static Mesh SkyMesh()
        {
            return new Mesh
            {
                vertices = new[] { new Vector3(-9, -9, -1), new Vector3(9, -9, -1), new Vector3(9, 9, -1), new Vector3(-9, 9, -1) },
                triangles = new[] { 0, 1, 2, 0, 2, 3 },
                bounds = new Bounds(Vector3.zero, Vector3.one * 10000),  // Never culled: its place is not its real one.
            };
        }

        static GameObject Make(string name, Mesh mesh, Material material, Transform parent)
        {
            var made = new GameObject(name);
            made.transform.SetParent(parent, false);
            made.AddComponent<MeshFilter>().sharedMesh = mesh;
            var renderer = made.AddComponent<MeshRenderer>();
            renderer.sharedMaterial = material;
            renderer.shadowCastingMode = ShadowCastingMode.Off;
            renderer.receiveShadows = false;
            renderer.lightProbeUsage = LightProbeUsage.Off;
            renderer.reflectionProbeUsage = ReflectionProbeUsage.Off;
            return made;
        }
    }
}
