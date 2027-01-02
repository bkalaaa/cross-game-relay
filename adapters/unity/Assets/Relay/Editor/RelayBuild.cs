using System;
using System.IO;
using System.Linq;
using UnityEditor;
using UnityEditor.Build;
using UnityEditor.Build.Reporting;
using UnityEditor.SceneManagement;
using UnityEngine;
using UnityEngine.Rendering;
using UnityEngine.SceneManagement;

namespace Relay
{
    /// <summary>
    /// Builds the Windows player: Unity.exe -batchmode -buildTarget win64 -projectPath PATH -executeMethod Relay.RelayBuild.Windows
    /// -relayOutput FILE.exe. All project settings that matter are set here, so the repository needs no settings files.
    /// Lines that start with "[relay-build]" are for run-local-windows.ps1.
    /// </summary>
    public static class RelayBuild
    {
        const string ScenePath = "Assets/Relay/Generated.unity";

        public static void Windows()
        {
            try
            {
                string[] args = Environment.GetCommandLineArgs();
                int at = Array.IndexOf(args, "-relayOutput");
                if (at < 0 || at + 1 >= args.Length) throw new BuildFailedException("-relayOutput FILE.exe is missing");
                Build(args[at + 1]);
                EditorApplication.Exit(0);
            }
            catch (Exception e)
            {
                Debug.LogError("[relay-build] FAILED: " + e.Message);
                EditorApplication.Exit(1);
            }
        }

        static void Build(string output)
        {
            const BuildTarget target = BuildTarget.StandaloneWindows64;
            if (!BuildPipeline.IsBuildTargetSupported(BuildTargetGroup.Standalone, target))
                throw new BuildFailedException("This Editor has no Windows build support. Add the module in the Unity Hub");
            if (GraphicsSettings.defaultRenderPipeline != null)
                throw new BuildFailedException("This project must use the Built-in Render Pipeline");
            Configure(target);

            // The player needs a scene to start in. Everything in the world is made in code.
            Scene scene = EditorSceneManager.NewScene(NewSceneSetup.EmptyScene, NewSceneMode.Single);
            if (!EditorSceneManager.SaveScene(scene, ScenePath)) throw new BuildFailedException("Cannot save " + ScenePath);
            Shader[] shaders = Resources.LoadAll<Shader>("Relay");
            CheckShaders(shaders);
            if (shaders.Length != 4) throw new BuildFailedException("Found " + shaders.Length + " shaders instead of 4");

            Directory.CreateDirectory(Path.GetDirectoryName(output));
            BuildReport report = BuildPipeline.BuildPlayer(new BuildPlayerOptions
            {
                scenes = new[] { ScenePath },
                locationPathName = output,
                target = target,
                targetGroup = BuildTargetGroup.Standalone,
                options = BuildOptions.None,
            });
            BuildSummary summary = report.summary;
            // Unity builds a player in spite of shader errors. BuildOptions.StrictMode would stop that, but also stop for
            // the licensing client, which logs an error without an access token although the licence is fine.
            BuildStepMessage[] errors = report.steps.SelectMany(step => step.messages)
                .Where(m => m.type != LogType.Log && m.type != LogType.Warning).ToArray();
            foreach (BuildStepMessage message in errors.Take(20))
                Debug.Log("[relay-build] logged " + message.type + ": " + message.content.Split('\n')[0].Trim());
            int real = errors.Count(m => !m.content.TrimStart().StartsWith("[Licensing::", StringComparison.Ordinal));
            if (summary.result != BuildResult.Succeeded || !File.Exists(output) || real > 0)
                throw new BuildFailedException("Unity reports " + summary.result + " with " + real + " errors");
            CheckShaders(shaders);  // Again, because the build compiles more variants.
            Debug.Log("[relay-build] OK: Unity " + Application.unityVersion + ", "
                + PlayerSettings.GetScriptingBackend(NamedBuildTarget.Standalone) + ", "
                + string.Join("/", PlayerSettings.GetGraphicsAPIs(target).Select(api => api.ToString())));
        }

        static void CheckShaders(Shader[] shaders)
        {
            foreach (Shader shader in shaders)
                if (ShaderUtil.ShaderHasError(shader)) throw new BuildFailedException("Shader " + shader.name + " has errors");
        }

        static void Configure(BuildTarget target)
        {
            PlayerSettings.companyName = "Relay";
            PlayerSettings.productName = "Vespera";
            PlayerSettings.runInBackground = true;
            PlayerSettings.visibleInBackground = true;
            PlayerSettings.forceSingleInstance = false;
            PlayerSettings.fullScreenMode = FullScreenMode.Windowed;  // Only if it is started without -batchmode.
            PlayerSettings.defaultScreenWidth = 320;
            PlayerSettings.defaultScreenHeight = 180;
            PlayerSettings.resizableWindow = false;
            PlayerSettings.SplashScreen.show = false;  // Some licences ignore this.
            PlayerSettings.colorSpace = ColorSpace.Linear;
            PlayerSettings.SetUseDefaultGraphicsAPIs(target, false);
            // The first one is used. New Unity 6 projects prefer Direct3D 12, but nothing here gains from it: waiting
            // for one small picture is simpler on Direct3D 11. Direct3D 12 is there for -force-d3d12.
            PlayerSettings.SetGraphicsAPIs(target, new[] { GraphicsDeviceType.Direct3D11, GraphicsDeviceType.Direct3D12 });
            // Mono needs no extra module. An Editor without it keeps its own default.
            if (Enum.TryParse("Mono2x", out ScriptingImplementation mono))
                PlayerSettings.SetScriptingBackend(NamedBuildTarget.Standalone, mono);
        }
    }
}
