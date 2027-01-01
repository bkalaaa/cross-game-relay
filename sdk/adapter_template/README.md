# Relay Adapter SDK Template (Protocol `v1.0.0`)

A minimal, standalone reference adapter for connecting a new engine or scene to Relay with **zero edits** to `relay/`.

This directory uses only the Python standard library and `numpy` — copy it anywhere outside the repository and it runs immediately.

## 3-Step Integration Guide

1. **Copy the template and edit `adapter.json`**
   - Pick a unique `id`, HUD `title`, supported `platforms` (`"windows"`, `"linux"`), per-platform `command` (supporting `{python}` and `{adapter_dir}`), and accurate `capabilities`.
   - Optional: a short `name` for the window title, the `theme` colours (`base`, `line`, `light`, `trim`, sRGB `0`–`255`) of the wall around a doorway seen from your world, and a `goal` (`label`, `target`, `points`) if your world reports a `score` in `frame_resp.hud_kv`. Without them the host uses the `id`, neutral greys and no counter.
   - Never pass authentication tokens in `argv`; read `RELAY_AUTH_TOKEN`, `RELAY_HOST`, `RELAY_PORT` (or `--port`), and `RELAY_ADAPTER_ID` from the process environment.

2. **Implement Protocol `v1.0.0` in your engine adapter**
   - Frame messages as `uint32_le payload_len` + UTF-8 JSON + raw `inline_planes[]` bytes (see `schemas/protocol-v1.0/`).
   - Handle `hello`/`hello_ack`, `heartbeat`/`heartbeat_ack`, `frame_req`/`frame_resp` (including `skip_render: true` returning `inline_planes: []`), and `shutdown` (exit `0`).
   - Convert incoming Relay canonical RH Y-up `-Z`-forward coordinates (`+yaw` right, `+pitch` up) into your engine's basis (`docs/SYSTEM_DESIGN_AGENTS.md` §2.2). `camera.yaw` and `camera.pitch` are all you need. `camera.rot_quat` (`[qx, qy, qz, qw]`) is the same rotation for engines that prefer quaternions; use one of the two. `camera.vel` and `camera.ang_vel` (m/s and rad/s in world space) are there for effects that need motion. `camera.fov_v_deg` is the vertical field of view; if it is missing, use `60`. Use `camera.y` too: it is `1.6` only while the doorways stand at floor height. Keep the simulation ticking even when `skip_render` is `true`.
   - Render only on request: exactly one engine frame per `frame_req` without `skip_render`, and none in between. An engine whose main loop keeps drawing its own window competes for the GPU with the host and every other world, so stop its render loop and draw when a request arrives. Do not add a sleep of a millisecond or more to the loop that waits for requests. Report the engine's own frame counter as `telemetry.frames_drawn`, so that the conformance check can confirm it. If the engine draws nothing while its window is minimized, remove the minimize button or render without a window; otherwise requests go unanswered.
   - If you advertise `depth_plane`, send depth only when `frame_req.request_depth` is `true`: an extra `R32_SFLOAT` plane with the planar camera-space `-z` in metres (not Euclidean distance), in the same row order as color, and `far_m` where nothing was drawn. Without depth, set `depth_plane` to `false`: the world works, but its objects cannot hide the doorway.
   - If `hello_ack.projection` is present, give its `near_m` and `far_m` to your camera. Report the values that the camera really uses as `frame_resp.projection` with every depth plane. The host ignores depth with other values. If depth needs extra passes, prepare them when `projection` arrives, so that the first crossing does not stutter.
   - For the `depth_plane` check, support the scene variant `foreground_pillar`: when `RELAY_SCENE_VARIANT` has this value, add one opaque box (centre `(0.7, 1.3, 2.0)`, size `(0.4, 2.6, 0.4)`, canonical metres) and echo `"scene_variant": "foreground_pillar"` in `hello`. Keep it visible: your ground and other objects may cover at most 5% of it from `(0, 1.6, 4.3)` at (yaw, pitch) `(0, 0)`, `(-0.35, 0)`, `(0.1, 0.3)` and `(0.1, -0.3)`. Without the variant the check reports `PARTIAL`: your depth values were not verified.
   - If you advertise an `oblique_clip` mode, hide everything on the negative side of `frame_req.oblique_clip_plane` = `(nx, ny, nz, d)`: a point `P` in view space (right-handed, `-Z` forward, metres) is visible if `nx·Px + ny·Py + nz·Pz + d >= 0`. This removes what stands between the camera and the exit doorway.
     - Choose what suits your engine: `matrix` (oblique near plane in the projection matrix), `clip_plane` (hardware clip plane) or `shader_discard` (as in this template). In a left-handed view space with `+Z` forward, use `(nx, ny, -nz, d)`.
     - Apply it to exactly the frame that carries it. A request without the field must not be clipped.
     - In `matrix` mode the far plane moves too. If distant scenery vanishes while clipped, the far corner `Q` is wrong.
     - Never clip the sky or background. A sky dome around the camera must be exempt.
     - Without a mode, leave the list empty: the world works, but objects behind its doorway can block the view into it.
   - For the `exit_clip` check, support the scene variant `exit_wall`: an unlit magenta `(255, 0, 255)` box (centre `(0, 1.8, -0.8)`, size `(6, 3.6, 0.1)`), an unlit yellow `(255, 255, 0)` box (centre `(-0.9, 1.0, 0.06)`, size `(1, 1, 0.1)`), an unlit cyan `(0, 255, 255)` box far away (centre `(0, 16, 35)`, size `(12, 10, 1)`) and a uniform blue `(0, 0, 255)` sky, drawn the way your engine draws its sky. In this variant, move away your own objects that would hide these boxes from a camera up to 4.3 m behind the doorway, use the four colours for nothing else, and switch off effects that change or spread colours over the screen: bloom, vignette, fog, film grain, temporal antialiasing, motion blur. Tone mapping and spatial antialiasing may stay on. `RELAY_SCENE_VARIANT` can name several variants joined with `+`; echo those you have, joined the same way.
   - Optional: if `RELAY_SCENE_DOORWAY` is set (JSON `[x, y, z, yaw]`), place the objects of these variants relative to that doorway instead of the world's origin: its bottom centre is their `(0, 0, 0)` and its room side their `+Z`. The conformance checks never set it; it lets Relay's own picture tests use a doorway anywhere.
   - If your adapter drives rendering itself instead of running the engine's main loop, also run the engine's per-frame housekeeping (garbage collection, deferred deletes) on every frame, or it leaks memory.

3. **Verify with the automated conformance harness**
   ```bash
   python tools/relay_conformance.py --manifest path/to/adapter.json --width 160 --height 90
   ```
   All 11 checks (`manifest`, `handshake_and_auth`, `heartbeat`, `axis_markers`, `skip_render`, `render_on_request`, `camera_rotation`, `memory_growth`, `clean_shutdown`, `depth_plane`, `exit_clip`) must report `PASS` with exit code `0`. `depth_plane` and `exit_clip` each start your adapter again, after the previous process has exited. `PARTIAL` means that your images were not verified; add `--checks all --require-verified` in your CI to make that a failure, and also a check that did not run because your adapter does not advertise the feature. Use a landscape size of at least 160x90. `memory_growth` fails only if private memory grows by more than 8 MB in each of ten 150-frame windows, so a garbage-collected heap passes once it has been collected. If yours is collected later than that, use a smaller heap for the check.

   `render_on_request` compares `telemetry.frames_drawn` with the number of rendered requests, also across pauses. Without that field it passes but says that it checked nothing.

   `camera_rotation` turns the camera on the spot and compares your pictures with each other, so it needs no markers. It fails for the usual mistakes and names them: pitch or yaw ignored or with the wrong sign, the two applied in the wrong order, a rolled horizon. It is `PARTIAL` if it cannot tell: your scene shows too little, or a HUD, a view model, a vignette, automatic exposure or film grain covers the turn. Switch those off for the check; a wrong field of view gives the same message.

   Place your finished adapter under `adapters/<name>/adapter.json` so Relay and CI can discover it declaratively.

4. **Play it with any other world**

   Write a portal graph with both worlds and the doorway between them (see `tests/pair_template_mock.json`), then:
   ```bash
   python relay.py --config path/to/pair.json --protocol v0.2
   ```
   `portal_a` and `portal_b` give the bottom centre of the doorway in each world; at `yaw` `0` it faces `+Z`, the side where the player stands. `bounds` (`min_x`, `max_x`, `min_z`, `max_z` in metres) is the room that the player can walk in, and the floor in front of the whole doorway must lie inside it. Without `bounds` the room is `x` from `-3` to `3` and `z` from `0.001` to `11`, so a doorway elsewhere or in a side wall needs them: `x` `2`, `z` `1.5`, `yaw` `1.5708` (90°) reaches to `z` `-0.15`, for example. `yaw` turns right, so `1.5708` faces `-X` and `-1.5708` faces `+X`; `configs/doorway_90.json` is a complete example. A `scene_variant` next to `worlds` is passed to both adapters, for a scene that must make room for its doorway. The player needs an opening wider than `0.28 m` and at least `1.74 m` high.
