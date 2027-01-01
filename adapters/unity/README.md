# Vespera, the Unity world

A Unity world behind Relay's protocol v1.0: dusk over dark monoliths, a machine of turning rings and three shards to collect. The project holds only text; the scene, its meshes and materials are made by code.

> **Status:** the CPU path is **verified on `[HW: RTX 3060 Ti]`** with Unity 6000.7.1f1, Direct3D 11 and batch mode, at commit `fdffaa0`: 16 conformance checks (all but `shared_depth`, which needs a GPU path) and round trips with Sol and Lune, with occlusion and exit clipping ([report](../../docs/phase4a-unity-report.md)). Not built: the GPU path. Not tried: Linux, `-force-d3d12`, other versions of Unity, the small window instead of batch mode, and playing by hand. CI runs the parts that need no engine under plain .NET with a software renderer in Unity's place.

## Build and check (Windows)

You need Unity **6000.7** ("Unity 6.7 LTS", the version this is written for) with a licence; the free Personal licence is enough, and so is the Mono build support that comes with the Editor.

```powershell
.\run-local-windows.bat -BuildUnity     # a minute or more the first time, no window
.\run-local-windows.bat -VerifyUnity    # conformance, round trips with Sol and Lune, frame times
```

`-BuildUnity` uses, in this order: `-UnityEditor "D:\...\Unity.exe"`, the environment variable `UNITY_EDITOR`, the Editors that the `unity` command-line tool lists, and `C:\Program Files\Unity\Hub\Editor`. It builds in a copy of this project in `%LOCALAPPDATA%\Relay\unity\<version>` and puts the player into `build\win64` here, which git ignores. The copy keeps the repository clean, and keeps Unity's `Library` folder (hundreds of megabytes) out of OneDrive if the repository lies there. OneDrive still uploads `build\`; if it holds a file, the script tries again for a few seconds and then says so. You can delete the copy at any time. The script deletes and replaces files only in folders that it made itself (they contain a file `.relay-unity`), and stops if it finds another folder there.

`-VerifyUnity` runs only if the player was built completely and from the present sources: `-BuildUnity` leaves a hash of them in `build\build.json`. Frame times are measured with Relay's GPU compositor. It writes `report.md` and `report.json` to `%TEMP%\relay-unity`. Nothing in them names you or your computer. Unity's own log can, so look through it before you share it.

To play:

```powershell
.venv\Scripts\python.exe relay.py --godot .tools\windows\Godot_v4.8-stable_win64.exe --config configs\pair_sol_vespera.json --compositor gpu
```

or with `pair_lune_vespera.json`. Without `--compositor gpu` the picture is put together on the CPU, at about 24 frames per second (41 ms per frame, measured at `640x360` `[HW: RTX 3060 Ti]`).

You can also open this folder in the Editor and press Play: without a host, a slowly turning camera shows the scene.

If the player does not start, its output says why in a line with `[relay] FAILED to start`, together with the Unity version, the graphics API and the graphics card. If the build fails, the script shows the errors from Unity's log.

## How it works

| Part | Content |
| :--- | :--- |
| `Assets/Relay/Core` | Protocol client, JSON, view mathematics and the scene. No Unity in it, so it also runs under plain .NET ([`tests/unity_headless`](../../tests/unity_headless)) |
| `Assets/Relay/Player` | Unity's part: GameObjects, camera, readback, start and exit |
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

## The GPU path (designed, not built)

The pictures go through the CPU today, and `adapter.json` offers nothing else. This is the plan for shared textures.

**Use Direct3D 11, not 12.** Relay's textures and fence are Direct3D 12 objects that Direct3D 11.4 can open too ([protocol](../../docs/protocol-v1.0.md#9-shared-textures-on-the-gpu)). On Direct3D 11 a plugin needs none of Unity's interfaces: `RenderTexture.GetNativeTexturePtr()` gives an `ID3D11Resource`, that gives its device and context, and `GL.IssuePluginEvent` calls a plain C function on the render thread. So none of Unity's licensed headers are needed, not even at build time. On Direct3D 12 the plugin would have to follow Unity's tracking of resource states and its command queue through `IUnityGraphicsD3D12`, whose versions differ between Editors.

1. **Plugin** (`native/relay_unity_interop.cpp`, one DLL, built like [`sun/gdext`](../../sun/gdext) with `relay_interop.h` and its layout check). Functions: `open(texture, handles…)` with `ID3D11Device1::OpenSharedResource1` and `ID3D11Device5::OpenSharedFence`, closing every handle on every path; `luid()` from the device's DXGI adapter; `render_event(id)`; `status()`; `close()`.
2. **Frame.** After `Camera.Render()`, C# writes slot, wait value and signal value into a small ring and issues the event. On the render thread: `ID3D11DeviceContext4::Wait(release value)`, `CopyResource(slot, colour)`, `Signal(fence value)`, `Flush()`. `frame_resp` may go out **only after** the event has run, so C# waits for a Win32 event that the plugin sets, for at most the frame timeout.
3. **Rows.** The copy changes nothing, so `bottom_left` stays true.
4. **Session.** `Session.cs` answers `surface_init`, `slot_release` and `surface_teardown`, and `IRenderer` gets one more method for a picture that goes into a slot. Without the GPU it behaves as today.
5. **Offer it only if it works.** `gpu_win32_nt` and `d3d12_fence` go into `hello` only if the plugin is there, the API is Direct3D 11, and the device offers `ID3D11Device5`. A different GPU shows in the LUID. Every other failure ends in `surface_ack` with `ok: false`, and the pictures go inline.
6. **Depth** stays inline. The metres are a texture already, so a second shared plane would be one more `CopyResource`.

The CPU path has passed `-VerifyUnity`, so it can be the reference that the GPU pictures get compared with. Open questions for the first try: whether the driver lets Direct3D 11 open the textures with the flags that Relay uses, and what waiting for the render thread costs.
