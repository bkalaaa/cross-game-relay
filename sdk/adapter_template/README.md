# Relay Adapter SDK Template (Protocol `v1.0.0`)

A minimal, standalone reference adapter for connecting a new engine or scene to Relay with **zero edits** to `relay/`.

This directory uses only the Python standard library and `numpy` — copy it anywhere outside the repository and it runs immediately.

## 3-Step Integration Guide

1. **Copy the template and edit `adapter.json`**
   - Pick a unique `id`, HUD `title`, supported `platforms` (`"windows"`, `"linux"`), per-platform `command` (supporting `{python}` and `{adapter_dir}`), and accurate `capabilities`.
   - Never pass authentication tokens in `argv`; read `RELAY_AUTH_TOKEN`, `RELAY_HOST`, `RELAY_PORT` (or `--port`), and `RELAY_ADAPTER_ID` from the process environment.

2. **Implement Protocol `v1.0.0` in your engine adapter**
   - Frame messages as `uint32_le payload_len` + UTF-8 JSON + raw `inline_planes[]` bytes (see `schemas/protocol-v1.0/`).
   - Handle `hello`/`hello_ack`, `heartbeat`/`heartbeat_ack`, `frame_req`/`frame_resp` (including `skip_render: true` returning `inline_planes: []`), and `shutdown` (exit `0`).
   - Convert incoming Relay canonical RH Y-up `-Z`-forward coordinates (`+yaw` right, `+pitch` up) into your engine's basis (`docs/SYSTEM_DESIGN_AGENTS.md` §2.2), keeping simulation ticking even when `skip_render` is `true`.
   - If you advertise `depth_plane`, send depth only when `frame_req.request_depth` is `true`: an extra `R32_SFLOAT` plane with the planar camera-space `-z` in metres (not Euclidean distance), in the same row order as color, and `far_m` where nothing was drawn. Without depth, set `depth_plane` to `false`: the world works, but its objects cannot hide the doorway.
   - If `hello_ack.projection` is present, give its `near_m` and `far_m` to your camera. Report the values that the camera really uses as `frame_resp.projection` with every depth plane. The host ignores depth with other values. If depth needs extra passes, prepare them when `projection` arrives, so that the first crossing does not stutter.
   - For the `depth_plane` check, support the scene variant `foreground_pillar`: when `RELAY_SCENE_VARIANT` has this value, add one opaque box (centre `(0.7, 1.3, 2.0)`, size `(0.4, 2.6, 0.4)`, canonical metres) and echo `"scene_variant": "foreground_pillar"` in `hello`. Keep it visible: your ground and other objects may cover at most 5% of it from `(0, 1.6, 4.3)` at (yaw, pitch) `(0, 0)`, `(-0.35, 0)`, `(0.1, 0.3)` and `(0.1, -0.3)`. Without the variant the check reports `PARTIAL`: your depth values were not verified.
   - If your adapter drives rendering itself instead of running the engine's main loop, also run the engine's per-frame housekeeping (garbage collection, deferred deletes) on every frame, or it leaks memory.

3. **Verify with the automated conformance harness**
   ```bash
   python tools/relay_conformance.py --manifest path/to/adapter.json --width 160 --height 90
   ```
   All 8 checks (`manifest`, `handshake_and_auth`, `heartbeat`, `axis_markers`, `skip_render`, `memory_growth`, `clean_shutdown`, `depth_plane`) must report `PASS` with exit code `0`. `depth_plane` starts your adapter a second time, after the first process has exited. Use a landscape size of at least 160x90. `memory_growth` fails only if private memory grows by more than 8 MB in each of ten 150-frame windows, so a garbage-collected heap passes once it has been collected. If yours is collected later than that, use a smaller heap for the check.

   Place your finished adapter under `adapters/<name>/adapter.json` so Relay and CI can discover it declaratively.
