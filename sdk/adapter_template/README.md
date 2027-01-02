# Relay Adapter SDK Template (Protocol `v1.0.0`)

A minimal, standalone reference adapter for connecting a new engine or scene to Relay with **zero edits** to `relay/`.

This directory uses only the Python standard library and `numpy` — copy it anywhere outside the repository and it runs immediately.

| File | What for |
| :--- | :--- |
| `adapter.json` | Manifest: who you are, how to start you, what you can do |
| `adapter.py` | Complete adapter with a small software renderer |
| `basis.py` | Converts positions, directions and rotations to the axes of Godot, Panda3D, Unity or Unreal. Optional: the template does not need it |
| `relay_interop.h` | Structures, constants and fence rules for adapters in C or C++ that share GPU textures. Optional |

[`docs/protocol-v1.0.md`](../../docs/protocol-v1.0.md) in the Relay repository is the full and binding description of the protocol. This page is the short way in.

## 3-Step Integration Guide

1. **Copy the template and edit `adapter.json`**
   - Pick a unique `id`, HUD `title`, supported `platforms` (`"windows"`, `"linux"`), per-platform `command` (supporting `{python}` and `{adapter_dir}`), and accurate `capabilities`.
   - Optional: a short `name` for the window title, the `theme` colours (`base`, `line`, `light`, `trim`, sRGB `0`–`255`) of the wall around a doorway seen from your world, and a `goal` (`label`, `target`, `points`) if your world reports a `score` in `frame_resp.hud_kv`. Without them the host uses the `id`, neutral greys and no counter.
   - Never pass authentication tokens in `argv`; read `RELAY_AUTH_TOKEN`, `RELAY_HOST`, `RELAY_PORT` (or `--port`), and `RELAY_ADAPTER_ID` from the process environment.

2. **Implement Protocol `v1.0.0` in your engine adapter**
   - Frame messages as `uint32_le payload_len` + UTF-8 JSON + raw `inline_planes[]` bytes (every message has a schema in `schemas/protocol-v1.0/`). Announce version `1.0.0`: it is what you need, not the newest that you know. Ignore fields and message types that you do not know, and answer a `heartbeat` at any time.
   - Handle `hello`/`hello_ack`, `heartbeat`/`heartbeat_ack`, `frame_req`/`frame_resp` (including `skip_render: true` returning `inline_planes: []`), and `shutdown` (exit `0`; after one second the host terminates you). If the connection closes without it, or `hello_ack` refuses you, exit too, with another code than `0`.
   - Convert incoming Relay canonical RH Y-up `-Z`-forward coordinates (`+yaw` right, `+pitch` up) into your engine's basis (`basis.py`, or section 6 of the protocol). `camera.yaw` and `camera.pitch` are all you need. `camera.rot_quat` (`[qx, qy, qz, qw]`) is the same rotation for engines that prefer quaternions; use one of the two. `camera.vel` and `camera.ang_vel` (m/s and rad/s in world space) are there for effects that need motion. `camera.fov_v_deg` is the vertical field of view; if it is missing, use `60`. Use `camera.y` too: it is `1.6` only while the doorways stand at floor height. Keep the simulation ticking even when `skip_render` is `true`.
   - Render only on request: exactly one engine frame per `frame_req` without `skip_render`, and none in between. An engine whose main loop keeps drawing its own window competes for the GPU with the host and every other world, so stop its render loop and draw when a request arrives. Do not add a sleep of a millisecond or more to the loop that waits for requests. Report the engine's own frame counter as `telemetry.frames_drawn`, so that the conformance check can confirm it. If the engine draws nothing while its window is minimized, remove the minimize button or render without a window; otherwise requests go unanswered.
   - If you advertise `depth_plane`, send depth only when `frame_req.request_depth` is `true`: an extra `R32_SFLOAT` plane with the planar camera-space `-z` in metres (not Euclidean distance), in the same row order as color, and `far_m` where nothing was drawn. Without depth, set `depth_plane` to `false`: the world works, but its objects cannot hide the doorway.
   - Optional, and only with `gpu_win32_nt`: `depth_shared`. Inline depth is 8.3 MB per frame at 1920x1080, which the graphics card must hand to the CPU and back. With `depth_shared` you write the same values into a second shared texture instead ([section 9](../../docs/protocol-v1.0.md#depth-in-shared-textures) of the protocol). Keep the inline way too: the host uses it on the CPU transport, and when the shared texture cannot be opened.
   - If `hello_ack.projection` is present, give its `near_m` and `far_m` to your camera. Report the values that the camera really uses as `frame_resp.projection` with every depth plane. The host ignores depth with other values. If depth needs extra passes, prepare them when `projection` arrives, so that the first crossing does not stutter.
   - If you advertise an `oblique_clip` mode, hide everything on the negative side of `frame_req.oblique_clip_plane` = `(nx, ny, nz, d)`: a point `P` in view space (right-handed, `-Z` forward, metres) is visible if `nx·Px + ny·Py + nz·Pz + d >= 0`. This removes what stands between the camera and the exit doorway.
     - Choose what suits your engine: `matrix` (oblique near plane in the projection matrix), `clip_plane` (hardware clip plane) or `shader_discard` (as in this template). In a left-handed view space with `+Z` forward, use `(nx, ny, -nz, d)`.
     - Apply it to exactly the frame that carries it. A request without the field must not be clipped.
     - In `matrix` mode the far plane moves too. If distant scenery vanishes while clipped, the far corner `Q` is wrong.
     - Never clip the sky or background. A sky dome around the camera must be exempt.
     - Without a mode, leave the list empty: the world works, but objects behind its doorway can block the view into it.
   - Support the three small [test scenes](#the-test-scenes). Without them your picture, depth and clipping cannot be verified.
   - If your adapter drives rendering itself instead of running the engine's main loop, also run the engine's per-frame housekeeping (garbage collection, deferred deletes) on every frame, or it leaks memory.

3. **Verify with the automated conformance harness**
   ```bash
   python tools/relay_conformance.py --manifest path/to/adapter.json --width 160 --height 90
   ```
   Every check must report `PASS`, with exit code `0`. `PARTIAL` means that the tool could not see enough to decide, for example because your scene lacks a test scene; it is not a failure. In your CI, add `--checks all --require-verified`: then `PARTIAL` fails, and so does a check that did not run because you do not advertise the feature. `shared_depth` is the exception: name it in `--checks` to insist on it, on a Windows computer with a graphics card. If the command in your manifest has a placeholder of your own, such as `{game}`, add `--var game=PATH`. `--out-dir DIR` keeps your adapter's output, the pictures of `axis_markers` and a report. [The checks in detail](#the-checks-in-detail) says what each one does.

   Place your finished adapter under `adapters/<name>/adapter.json` so Relay and CI can discover it declaratively. `python tools/check_adapters.py` then finds and checks it on the operating systems in its `platforms`. An optional `conformance` object in the manifest adjusts that:

   | Field | Meaning |
   | :--- | :--- |
   | `checks` | The checks that must run and verify something, such as `["heartbeat", "axis_markers"]`, or `["all"]`. They then also fail if you do not advertise the feature. Without this field all run, and features that you do not advertise may be missing. A world without the test scenes must name the checks it can pass, because `PARTIAL` is a failure here |
   | `platforms` | Where CI can run the adapter, if it cannot on all of its `platforms` |
   | `requires_file` | A file per platform that a build creates. While it is missing, the adapter is reported as not built and skipped |
   | `requires_program` | A program that must be on the `PATH`, such as `node`. Without it the adapter is reported and skipped |

4. **Play it with any other world**

   Write a portal graph with both worlds and the doorway between them. This one pairs the template with Lune. Save it as `pair.json` in Relay's folder:
   ```json
   {
     "worlds": [
       {"world_id": "my_world", "manifest_path": "sdk/adapter_template/adapter.json"},
       {"world_id": "moon"}
     ],
     "links": [{
       "link_id": "door",
       "portal_a": {"world_id": "my_world", "portal_id": "a", "x": 0, "y": 0, "z": 0, "yaw": 0},
       "portal_b": {"world_id": "moon", "portal_id": "b", "x": 0, "y": 0, "z": 0, "yaw": 0}
     }]
   }
   ```
   ```bash
   python relay.py --config pair.json
   ```
   Put the path of your own manifest there, relative to the graph file. Without `manifest_path`, Relay looks for an adapter whose `id` is the `world_id`: first in `adapters/<name>/adapter.json` next to your graph file, then in its own folder. The reference worlds are `sun` (Sol, made with Godot) and `moon` (Lune, made with Panda3D). Sol needs `--godot PATH`, or the path in the `GODOT` variable. Placeholders of your own in the command get their value from `--var NAME=VALUE`, also here.

   `portal_a` and `portal_b` give the bottom centre of the doorway in each world; at `yaw` `0` it faces `+Z`, the side where the player stands. `bounds` (`min_x`, `max_x`, `min_z`, `max_z` in metres) is the room that the player can walk in, and the floor in front of the whole doorway must lie inside it. Without `bounds` the room is `x` from `-3` to `3` and `z` from `0.001` to `11`, so a doorway elsewhere or in a side wall needs them: `x` `2`, `z` `1.5`, `yaw` `1.5708` (90°) reaches to `z` `-0.15`, for example. `yaw` turns right, so `1.5708` faces `-X` and `-1.5708` faces `+X`; `configs/doorway_90.json` is a complete example. A `scene_variant` next to `worlds` is passed to both adapters, for a scene that must make room for its doorway. The player needs an opening wider than `0.28 m` and at least `1.74 m` high.

## The test scenes

Some checks compare your picture with boxes in known places. Add those boxes to your normal scene when `RELAY_SCENE_VARIANT` names the scene, and echo its name as `scene_variant` in `hello`. The variable can hold several names joined with `+`; echo those that you have, joined the same way, and ignore the others.

Places and sizes are in Relay's axes and in metres: `+X` right, `+Y` up, `-Z` ahead. A centre is the middle of the box. Colours are the sRGB values of the finished picture. "Unlit" means that light and shadow do not change the colour.

| Scene | Box | Centre | Full size | Colour |
| :--- | :--- | :--- | :--- | :--- |
| `axis_markers` | red | `(1.2, 1.6, 2)` | `(0.5, 0.5, 0.5)` | `(255, 0, 0)`, unlit |
| | green | `(0, 2.5, 2)` | `(0.5, 0.5, 0.5)` | `(0, 255, 0)`, unlit |
| | blue | `(0, 1.6, 1.5)` | `(0.5, 0.7, 0.5)` | `(0, 0, 255)`, unlit |
| `foreground_pillar` | pillar | `(0.7, 1.3, 2)` | `(0.4, 2.6, 0.4)` | any, opaque |
| `exit_wall` | wall | `(0, 1.8, -0.8)` | `(6, 3.6, 0.1)` | magenta `(255, 0, 255)`, unlit |
| | marker | `(-0.9, 1, 0.06)` | `(1, 1, 0.1)` | yellow `(255, 255, 0)`, unlit |
| | backdrop | `(0, 16, 35)` | `(12, 10, 1)` | cyan `(0, 255, 255)`, unlit |
| | sky | everywhere behind | | blue `(0, 0, 255)`, drawn the way your engine draws its sky |

- Nothing of your own may hide the boxes from the cameras below. In `exit_wall`, move objects away that stand between the boxes and a camera up to 4.3 m behind the doorway.
- In `axis_markers` and `exit_wall`, switch off effects that change or spread colours over the screen: bloom, vignette, fog, film grain, temporal antialiasing, motion blur. Tone mapping and spatial antialiasing may stay on. In `exit_wall`, use its four colours for nothing else.
- Optional: if `RELAY_SCENE_DOORWAY` is set (JSON `[x, y, z, yaw]`), place the boxes relative to that doorway instead of the world's origin: its bottom centre is their `(0, 0, 0)` and its room side their `+Z`. The conformance checks never set it; it lets Relay's own picture tests use a doorway anywhere.

## The checks in detail

Cameras are given as `(x, y, z, yaw, pitch)` in metres and radians, always with a vertical field of view of 60°. The picture is 160x90 unless you say `--width` and `--height`; a landscape size smaller than that shows too little for some checks, which then say `PARTIAL`. "Inside" a box means pixels whose eight neighbours show the same box, so an edge that your engine draws a pixel further does not matter.

The first process of your adapter answers `handshake_and_auth`, `heartbeat`, `skip_render`, `render_on_request`, `camera_rotation`, `memory_growth` and `clean_shutdown`. The others each start it again, after the previous process has exited.

| Check | What happens and what must be right |
| :--- | :--- |
| `manifest` | `adapter.json` fits its schema and its command can be filled in. Names that version 1.0 does not know are listed, in case they are typing errors, but pass. |
| `handshake_and_auth` | You connect within 25 s and send `hello`. `adapter_id` is right, and `capabilities` are the same as in the manifest; only a GPU transport or `depth_shared` may be missing, if this computer cannot do it. |
| `heartbeat` | A `heartbeat` with `seq` 1 is answered with the same `seq`, within 5 s and before any frame. |
| `axis_markers` | Scene `axis_markers`, cameras `(0, 1.6, 4.3, 0, 0)`, `(0, 1.6, 4.3, 0.35, 0)`, `(0, 1.6, 4.3, 0, 0.25)` and `(0.5, 2, 3.8, -0.2, -0.1)`. In each, 95% of the pixels inside the boxes must have the box's colour: that channel at least 100, the other two at most half of it. The message names a mirrored or upside-down picture and swapped red and blue. Without the scene: `PARTIAL`. |
| `skip_render` | A request with `skip_render` is answered with status `ok` or `skipped` and no planes. |
| `render_on_request` | Four requests, the second with `skip_render`, each followed by a pause of 0.25 s. `telemetry.frames_drawn` rises by exactly 1 from one rendered request to the next. Without that field: `PARTIAL`. |
| `camera_rotation` | Your normal scene, from `(x, z, yaw)` = `(0, 4.3, 0)`, `(-2.9, 2, 1.571)` and `(0.3, 0.3, 2.8)` at `y` 1.6: once level, and turned by (yaw, pitch) `(0, 0.3)`, `(0, -0.3)`, `(0.3, 0.25)` and `(-0.3, -0.25)`. The tool turns the level picture itself and compares. Explained below. |
| `memory_growth` | 60 frames to warm up, then windows of 150 frames, a quarter of them skipped. It passes at the first window in which the private memory of your processes grows by at most 8 MB, and fails if none of 10 does. So a garbage-collected heap passes once it has been collected; if yours is collected later than that, use a smaller heap for the check. |
| `clean_shutdown` | After `shutdown` you exit within 3 s with code 0. In a session you have 1 s. |
| `depth_plane` | Scene `foreground_pillar`, near and far planes 0.1 m and 40 m in `hello_ack.projection`, camera at `(0, 1.6, 4.3)` with (yaw, pitch) `(0, 0)`, `(-0.35, 0)`, `(0.1, 0.3)` and `(0.1, -0.3)`. A request without `request_depth` gets no depth. Every other one gets values above 0 and up to 40, and a `projection` that reports both planes. Inside the pillar, 95% of the pixels must be right within 5 mm. Without the scene: `PARTIAL`. |
| `shared_depth` | Only on Windows with a graphics card that can share textures, and only if you advertise `depth_shared`; otherwise the message says why it did not run. That is also so if the host cannot use your offer, for example because you draw on another graphics card. An offer without `depth_plane`, `R32_SFLOAT`, `gpu_win32_nt` or `d3d12_fence` fails. The tool starts you with your `gpu_args`, makes the textures as a host does and uses the scene, the cameras and the limits of `depth_plane`. A request without `depth_surface_id` gets a picture and no depth. The next four name it: `frame_resp` names it too, carries no inline planes, and comes after you have submitted the work that signals the fence, which must arrive within 2 s. Then a request with `request_depth` but without `depth_surface_id` gets the depth inline. |
| `exit_clip` | Scene `exit_wall`, seen from behind the doorway: `(x, z, yaw, pitch)` = `(0, -4.3, 3.142, 0)`, `(1.6, -3, 3.142, 0)`, `(-2.2, -2.6, 2.642, 0)`, `(0, -4, 3.142, 0.35)` and `(-0.6, -3, 3.342, -0.2)`. In each view: a frame without a plane, one with the doorway's plane, a skipped one with it, one without, one with a plane at `z` -0.87, just behind the wall, and one at -0.73, just in front of it. The wall must be gone, to the last pixel, with the doorway's plane and the one in front of it, and visible in the other frames. With the doorway's plane, marker, backdrop and the sky above the horizon must stay as they are. Your tone mapping may change the colours: the tool takes the median of the pixels inside a box, whose low channel must be at least 25 below the other two, and 95% of the pixels must lie within 12 of it in each channel. Without the scene, or if no view shows 100 pixels of sky: `PARTIAL`. |
| `capability_fallback` | `hello_ack` confirms none of your optional features. The picture comes inline and alone. If you offer `gpu_win32_nt`, a `surface_init` with handles that cannot be opened comes first, and you answer `surface_ack` with `ok: false`. |
| `rejection` | `hello_ack` refuses you, once for the token (`1001`) and once for the version (`1002`). You exit within 5 s with a code other than 0. |
| `disconnect` | The connection closes after one frame, without `shutdown`. You exit within 5 s, with any code. |
| `newer_host` | A host of a later 1.x: `hello_ack`, its `selected_features` and `projection`, `frame_req`, its `camera`, `heartbeat` and `shutdown` have a field that you do not know, and there is a message of an unknown type. You ignore all of it and go on. |
| `messages` | Every message that you sent during the other checks fits its JSON Schema. |

`camera_rotation` needs no test scene, because a picture taken from one spot turns in a way that follows from the angles alone. It fails for the usual mistakes and names them: pitch or yaw ignored or with the wrong sign, pitch too large, the two applied in the wrong order, a horizon that is not level. It compares only detail (each picture minus its own average over a tenth of its height in every direction), so a vignette or a changing exposure matters little. A mistake is found if it explains your pictures clearly better than the right camera: what the right one leaves unexplained must be at least 1.8 times what the mistake leaves, and the mistake must leave at most 0.6 of the difference between the two. The camera is right if it leaves at most 0.6 of what each mistake leaves. Anything between is `PARTIAL`, and so is a scene that shows too little to tell. A HUD, a view model, film grain or a wrong field of view can cause that; switch them off for the check. It cannot see a mirrored picture, which is why there is `axis_markers`.
