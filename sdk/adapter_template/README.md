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
   - Render only on request: exactly one engine frame per `frame_req` without `skip_render`, and none in between. An engine whose main loop keeps drawing its own window competes for the GPU with the host and every other world, so stop its render loop and draw when a request arrives. Do not add a sleep of a millisecond or more to the loop that waits for requests. Report the engine's own frame counter as `telemetry.frames_drawn`, so that the conformance check can confirm it. If the engine draws nothing while its window is minimized, remove the minimize button or render without a window; otherwise requests go unanswered.
   - If your adapter drives rendering itself instead of running the engine's main loop, also run the engine's per-frame housekeeping (garbage collection, deferred deletes) on every frame, or it leaks memory.

3. **Verify with the automated conformance harness**
   ```bash
   python tools/relay_conformance.py --manifest path/to/adapter.json --width 160 --height 90
   ```
   All 8 checks (`manifest`, `handshake_and_auth`, `heartbeat`, `axis_markers`, `skip_render`, `render_on_request`, `memory_growth`, `clean_shutdown`) must report `PASS` with exit code `0`. `memory_growth` fails only if private memory grows by more than 8 MB in each of ten 150-frame windows, so a garbage-collected heap passes once it has been collected. If yours is collected later than that, use a smaller heap for the check.

   `render_on_request` compares `telemetry.frames_drawn` with the number of rendered requests, also across pauses. Without that field it passes but says that it checked nothing.

   Place your finished adapter under `adapters/<name>/adapter.json` so Relay and CI can discover it declaratively.
