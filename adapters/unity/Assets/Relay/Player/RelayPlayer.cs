using System;
using System.IO;
using System.Threading;
using UnityEngine;

namespace Relay
{
    /// <summary>
    /// Runs the world in a built player. The engine's main loop runs on, but it waits in Update for the host's next
    /// request, and the only camera is off: a picture is drawn only when Draw asks for it.
    /// </summary>
    public sealed class RelayPlayer : MonoBehaviour
    {
        const int WaitMs = 250;  // Then the main loop runs once, so that a window (if there is one) stays alive.

        Session session;
        UnityRenderer unityRenderer;

        [RuntimeInitializeOnLoadMethod(RuntimeInitializeLoadType.AfterSceneLoad)]
        static void StartPlayer()
        {
            StartOptions options = StartOptions.Read(Environment.GetCommandLineArgs(), Environment.GetEnvironmentVariable);
            if (Application.isEditor && options.Token.Length == 0)
            {
                // Play mode without a host: show the scene, so that it can be looked at.
                new GameObject("Vespera preview").AddComponent<Preview>();
                return;
            }
            var player = new GameObject("Relay").AddComponent<RelayPlayer>();
            DontDestroyOnLoad(player.gameObject);
            // The host shows the last lines of this log if something fails. Stack traces would push the reason out.
            foreach (LogType type in new[] { LogType.Log, LogType.Warning, LogType.Error })
                Application.SetStackTraceLogType(type, StackTraceLogType.None);
            Debug.Log("[relay] " + Engine());
            string problem;
            try
            {
                problem = options.Problem() ?? UnityRenderer.Problem();
                if (problem == null) player.Connect(options);
            }
            catch (Exception e)
            {
                Debug.LogError("[relay] " + e);
                problem = e.Message;
            }
            if (problem == null) return;
            Debug.LogError("[relay] FAILED to start: " + problem + ". [" + Engine() + "]");
            player.Exit(Session.ExitFailed);
        }

        static string Engine()
        {
            return "Unity " + Application.unityVersion + ", " + SystemInfo.graphicsDeviceType + ", " + SystemInfo.graphicsDeviceName
                + ", " + SystemInfo.graphicsDeviceVersion;
        }

        void Connect(StartOptions options)
        {
            Application.runInBackground = true;
            QualitySettings.vSyncCount = 0;
            Application.targetFrameRate = -1;
            var world = new Vespera(options.SceneVariant, options.SceneDoorway);
            unityRenderer = new UnityRenderer(world, options.Width, options.Height);
            unityRenderer.WarmUp(world);  // Shaders are built before the connection, not in the first frame.
            if (options.MetaOut.Length > 0) File.WriteAllText(options.MetaOut, unityRenderer.Describe(options));
            session = new Session(options, unityRenderer, world, text => Debug.Log("[relay] " + text));
        }

        void Update()
        {
            if (session == null || session.Pump(WaitMs)) return;
            int code = session.ExitCode;
            session = null;
            Exit(code);
        }

        void Exit(int code)
        {
            enabled = false;
            // The host terminates a world that still runs one second after shutdown, and Unity can take longer.
            var guard = new Thread(() =>
            {
                Thread.Sleep(600);
                ProcessExit.Now(code);
            }) { IsBackground = true };
            if (!Application.isEditor) guard.Start();
            Application.Quit(code);
        }

        void OnDestroy()
        {
            session?.Dispose();
            unityRenderer?.Dispose();
        }
    }
}
