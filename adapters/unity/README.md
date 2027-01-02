# Vespera, the Unity world

A Unity world behind Relay's protocol v1.0: dusk over dark monoliths, a machine of turning rings and three shards to collect. The project holds only text; the scene, its meshes and materials are made by code.

> **Status:** the CPU path and the GPU path are **verified on `[HW: RTX 3060 Ti]`** with Unity 6000.7.1f1, Direct3D 11 and batch mode, at commit `62bcedc`: all 17 conformance checks, round trips with Sol and Lune with occlusion and exit clipping, and, on the GPU path only, picture checks and walks through the doorway in both directions ([report](../../docs/phase4a-unity-report.md)). Not tried: Linux, `-force-d3d12`, other versions of Unity, and the small window instead of batch mode. Played by hand with Sol and with Lune. CI runs the parts that need no engine under plain .NET with a software renderer in Unity's place.

## Build and check (Windows)

For the GPU path you also need a C++ compiler, the same as for Sol's extension: Visual Studio or its Build Tools with "Desktop development with C++". Without one, `-BuildUnity` says so and builds a player for the CPU path only.

You need Unity **6000.7** ("Unity 6.7 LTS", the version this is written for) with a licence; the free Personal licence is enough, and so is the Mono build support that comes with the Editor.

```powershell
.\run-local-windows.bat -BuildUnity     # a minute or more the first time, no window
.\run-local-windows.bat -BuildGdext     # Sol's extension, needed for the GPU path of the pair with Sol
.\run-local-windows.bat -VerifyUnity    # conformance, round trips, frame times, GPU path, pictures, walks
```

`-BuildUnity` uses, in this order: `-UnityEditor "D:\...\Unity.exe"`, the environment variable `UNITY_EDITOR`, the Editors that the `unity` command-line tool lists, and `C:\Program Files\Unity\Hub\Editor`. It builds in a copy of this project in `%LOCALAPPDATA%\Relay\unity\<version>` and puts the player into `build\win64` here, which git ignores. The copy keeps the repository clean, and keeps Unity's `Library` folder (hundreds of megabytes) out of OneDrive if the repository lies there. OneDrive still uploads `build\`; if it holds a file, the script tries again for a few seconds and then says so. You can delete the copy at any time. The script deletes and replaces files only in folders that it made itself (they contain a file `.relay-unity`), and stops if it finds another folder there.

`-VerifyUnity` runs only if the player was built completely and from the present sources: `-BuildUnity` leaves a hash of them in `build\build.json`. If the player has the plugin, the round trips and frame times are done a second time with `--transport gpu`, where every frame of both worlds must be shared, together with a comparison of the pictures, a search for late and torn frames and a 3,000-frame soak. Without the plugin these gates are `NOT RUN` and the result is `CPU ONLY`. Last come a round trip of Sol with Lune, and for both Unity pairs the picture checks of `-VerifyPhase3` and a walk through the doorway forwards, backwards and diagonally, also with Vespera's doorway in a side wall; they use the GPU path if there is one. If a picture is wrong, it is in the gate's folder as `wrong_*.png`. Frame times are measured with Relay's GPU compositor. It writes `report.md` and `report.json` to `%TEMP%\relay-unity`. Nothing in them names you or your computer. Unity's own log can, so look through it before you share it.

To play:

```powershell
.venv\Scripts\python.exe relay.py --godot .tools\windows\Godot_v4.8-stable_win64.exe --config configs\pair_sol_vespera.json
```

or with `pair_lune_vespera.json`. Add `--transport gpu` for shared textures (Sol needs `-BuildGdext`): with Sol a frame at `1920x1080` then takes `3.74` instead of `47.86 ms` (benchmark without VSync) `[HW: RTX 3060 Ti]`. Relay puts the picture together on the GPU. If it says that it uses the CPU compositor instead, expect about 24 frames per second (41 ms per frame, measured at `640x360` `[HW: RTX 3060 Ti]`).

You can also open this folder in the Editor and press Play: without a host, a slowly turning camera shows the scene.

If the player does not start, its output says why in a line with `[relay] FAILED to start`, together with the Unity version, the graphics API and the graphics card. If the build fails, the script shows the errors from Unity's log.

## How it works

| Part | Content |
| :--- | :--- |
| `Assets/Relay/Core` | Protocol client, JSON, view mathematics and the scene. No Unity in it, so it also runs under plain .NET ([`tests/unity_headless`](../../tests/unity_headless)) |
| `Assets/Relay/Player` | Unity's part: GameObjects, camera, readback, start and exit |
| `native` | The plugin for shared textures, its build script and its test on a software adapter |
| `Assets/Relay/Resources/Relay` | The four shaders. They lie in a `Resources` folder because a build leaves out shaders that no asset uses |
| `Assets/Relay/Editor/RelayBuild.cs` | The build. It sets every project setting that matters |

- **One frame per request.** Unity's main loop waits in `Update` for the next request. The only camera is switched off and draws with `Camera.Render()`, so nothing is drawn in between. `frames_drawn` counts Unity's own `Camera.onPostRender`. V-sync, frame-rate limits and a lost focus have no effect.
- **Built-in Render Pipeline.** It needs no downloaded package and no asset. The three built-in modules in `Packages/manifest.json` are only there so that the Editor does not have to start with an empty list, which nothing documents. Unity calls it deprecated since 6.5 and supports it through the whole life of 6.7 LTS. After that the shaders and `SceneView.cs` must move to URP.
- **Picture.** The shaders write colours as they go to the screen, into a target without sRGB conversion (`R8G8B8A8_UNorm`). A shader packs them as RGB8, and the readback asks for that same `GraphicsFormat`; `TextureFormat.RGBA32` would mean sRGB in a Linear project. Rows go from bottom to top (`bottom_left`).
- **Picture test.** Before it connects, the player draws a card with four known mid-tone colours at two distances and compares every pixel. If Unity converts colours, turns the rows round or gives wrong depths, the player ends and says which.
- **Depth.** The depth part of the camera's target texture (`RenderTextureSubElement.Depth`), turned into metres by a shader. The scene is not drawn twice.
- **Clipping** (`matrix`). The near plane is tilted onto the doorway, with our own mathematics instead of `CalculateObliqueMatrix`, so that the far plane cuts off nothing in view. The sky has a fixed depth and is never clipped.
- **Exit.** `Application.Quit`, and if Unity needs longer than 0.6 s, the process ends itself: the host waits for only one second. Exit codes: 0 after `shutdown`, 1 if the host is gone, 2 if it refused, 3 for anything else.

### `-batchmode` and `-nographics`

The player runs with `-batchmode`: no window, but a graphics device. **`-nographics` must not be added**, because then there is no device and nothing can be drawn; the player says so and ends. If batch mode causes trouble on some computer, replace `"-batchmode"` in `adapter.json` by `"-screen-fullscreen", "0", "-screen-width", "320", "-screen-height", "180", "-popupwindow"`. That shows a small window, which may be covered or lose the focus.

`-force-d3d12` or `-force-d3d11` chooses the graphics API; the default is Direct3D 11. A graphics API whose depth is not reversed, such as OpenGL, is refused.

### Other versions of Unity

Written for 6000.7. Nothing in it is known to be missing in 2022.3 or 6000.0, but nobody has tried. `-BuildUnity` accepts 2022.3 and newer.

## The GPU path

With `--transport gpu` Vespera writes its colour and its depth in metres into textures that the host shares, and reads nothing back. The reasons for the choices are in ADR-029 of the [roadmap](../../ROADMAP.md).

**Direct3D 11, not 12.** Relay's textures and fence are Direct3D 12 objects that Direct3D 11.4 can open too ([protocol](../../docs/protocol-v1.0.md#9-shared-textures-on-the-gpu)). `RenderTexture.GetNativeTexturePtr()` gives the plugin Unity's device, and `GL.IssuePluginEvent` calls it on the render thread. So it needs none of Unity's licensed headers. On Direct3D 12 it would have to follow Unity's tracking of resource states.

1. **Start.** The plugin takes the device from the two textures, checks their formats, asks for `ID3D11Device5`, `ID3D11DeviceContext4` and the device's LUID, and Unity must run one empty event. Only then does `hello` offer `gpu_win32_nt`, `d3d12_fence` and `depth_shared`.
2. **Rings.** `surface_init` opens the host's textures and fence. Every handle is closed once, also if something fails. Another graphics card, size or format is refused with a reason in `surface_ack`, and the picture goes inline. If only the depth is refused, the colour stays shared.
3. **Frame.** After `Camera.Render()` the event does `Wait(release value)`, `CopyResource` for colour and depth, one `Signal(fence value)` and `Flush()`, all on the GPU. `frame_resp` follows once the event has run.
4. **Failure.** If the event does not run within a second or a call fails, the host gets an `error` with the call and its HRESULT, and closes this world's doorway. There is no way back to inline pictures in the middle of a session; start again with `--transport cpu`.

Every reason is in the player's output, in a line that begins with `[relay] GPU path:`. What the file `env_vespera.json` says under `gpu_path` is the reason why the path was not offered.

| Tested | How |
| :--- | :--- |
| `Session.cs`: rings, releases, fence values, teardown, refusals, failing copies | With the real host and Lune, and files in place of shared textures (`tests/unity_headless/FileGpuPath.cs`) `[SW]` |
| The plugin | `native/test_interop_warp.cpp` on WARP, in the Windows workflow: `native\build_plugin.ps1 -BuildDir <folder> -WarpTest` `[SW]` |
| Both in Unity, on a graphics card | `-VerifyUnity`, passed at `bbfc33e` `[HW: RTX 3060 Ti]` |

Not known: what waiting for the render thread costs on its own, and how other graphics cards and drivers behave.
