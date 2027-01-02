using UnityEngine;

namespace Relay
{
    /// <summary>Shows the scene in the Editor's play mode without a host. Never part of a session.</summary>
    public sealed class Preview : MonoBehaviour
    {
        Vespera world;
        SceneView view;

        void Start()
        {
            world = new Vespera();
            view = new SceneView(world);
            view.Camera.farClipPlane = 200;
            view.Camera.nearClipPlane = 0.025f;
            view.Camera.enabled = true;
        }

        void Update()
        {
            world.Advance(Time.timeAsDouble, 0, 0, false);
            view.Place(world);
            // From behind the doorway into the avenue, turning slowly.
            float yaw = Mathf.PI + 0.5f * Mathf.Sin(Time.time * 0.2f);
            view.Camera.transform.SetPositionAndRotation(
                new Vector3(0, 1.6f, 3), SceneView.ToUnity(ViewMath.MirrorZ(ViewMath.CameraRotation(yaw, 0.08))));
        }
    }
}
