using System;
using System.Numerics;

namespace Relay
{
    /// <summary>
    /// Coordinates and camera mathematics, without the engine. Relay is right-handed with -Z ahead and Unity is
    /// left-handed with +Z ahead: this file is the only place that knows both.
    /// </summary>
    public static class ViewMath
    {
        /// <summary>A position or direction of Relay in Unity's axes, and back.</summary>
        public static Vector3 MirrorZ(Vector3 v) { return new Vector3(v.X, v.Y, -v.Z); }

        /// <summary>A rotation of Relay in Unity's axes, and back.</summary>
        public static Quaternion MirrorZ(Quaternion q) { return new Quaternion(-q.X, -q.Y, q.Z, q.W); }

        /// <summary>The camera's rotation in Relay's axes: first pitch about +X, then yaw; +yaw turns right.</summary>
        public static Quaternion CameraRotation(double yaw, double pitch)
        {
            double sy = Math.Sin(yaw / 2), cy = Math.Cos(yaw / 2), sp = Math.Sin(pitch / 2), cp = Math.Cos(pitch / 2);
            return new Quaternion((float)(cy * sp), (float)(-sy * cp), (float)(sy * sp), (float)(cy * cp));
        }

        /// <summary>
        /// A projection matrix as Camera.projectionMatrix takes it: view space with -Z ahead, depth from -1 to 1,
        /// m[row, column]. The same on every graphics API; Unity converts it.
        /// </summary>
        public static double[,] Projection(double fovVerticalDeg, double aspect, double near, double far)
        {
            double f = 1 / Math.Tan(fovVerticalDeg * Math.PI / 360);
            return new[,]
            {
                { f / aspect, 0, 0, 0 },
                { 0, f, 0, 0 },
                { 0, 0, -(far + near) / (far - near), -2 * far * near / (far - near) },
                { 0, 0, -1, 0 },
            };
        }

        /// <summary>
        /// Replace the near plane by <paramref name="plane"/> (nx, ny, nz, d in view space): points with
        /// n.P + d below 0 disappear. The far plane is scaled so that it still holds the far corner of the view.
        /// </summary>
        public static void ClipNear(double[,] projection, double[] plane)
        {
            double[] c = plane;
            // The corner of the view on the far plane that is furthest along the plane's normal.
            double x = Math.Sign(c[0]) / projection[0, 0], y = Math.Sign(c[1]) / projection[1, 1];
            double farZ = projection[2, 3] / (1 + projection[2, 2]);  // The distance of the far plane.
            double corner = (c[0] * x + c[1] * y - c[2]) * farZ + c[3];
            if (!(corner > 1e-6)) return;  // Nothing in view is on the visible side; the host never asks for this.
            double scale = 2 * farZ / corner;
            for (int i = 0; i < 4; i++) projection[2, i] = scale * c[i] - projection[3, i];
        }

        /// <summary>
        /// How a shader turns a depth-buffer value d at (x, y) in clip space, both from -1 to 1, into metres along
        /// the direction of view: X / (d + Y + Z * x + W * y). The arguments are entries of the matrix that the GPU
        /// uses (GL.GetGPUProjectionMatrix), with depth from 0 to 1 in either direction; a clip plane may be in it.
        /// </summary>
        public static Vector4 DepthToMetres(float m00, float m11, float m20, float m21, float m22, float m23)
        {
            return new Vector4(m23, m22, -m20 / m00, -m21 / m11);
        }
    }
}
