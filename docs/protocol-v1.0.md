# Relay Adapter Protocol 1.0

Everything an adapter needs to know to put its game or engine behind a Relay doorway. This document is normative for adapters. Together with the JSON Schemas in [`schemas/protocol-v1.0/`](../schemas/protocol-v1.0/) and the template in [`sdk/adapter_template/`](../sdk/adapter_template/) it is all you need: you do not have to read or change the host's code.

**MUST**, **MUST NOT**, **SHOULD** and **MAY** have their usual meaning (RFC 2119).

**Status: final.** Two reference worlds, the template and a left-handed test adapter speak it. So does a third real engine, Unity, on Windows, with its pictures sent through the CPU and with the GPU messages (section 9); it needed no change to the protocol. A test fails if a schema changes without a new version number (section 2). What an adapter can rely on in 1.0 does not change any more: corrections that keep right adapters right come with a patch version, optional additions with a minor version, and only a major version can break an adapter that is right.

Contents: [1 Overview](#1-overview) · [2 Versions](#2-versions) · [3 Start](#3-start-of-the-adapter) · [4 Framing](#4-framing) · [5 Handshake](#5-handshake) · [6 Coordinates](#6-coordinates-and-camera) · [7 Frames](#7-frames) · [8 Pictures](#8-pictures) · [9 GPU](#9-shared-textures-on-the-gpu) · [10 Other messages](#10-other-messages-errors-and-timeouts) · [11 Manifest and graph](#11-manifest-and-portal-graph) · [12 Checks](#12-check-your-adapter) · [13 Notes for some engines](#13-notes-for-left-handed-d3d-engines-with-their-own-main-loop) · [14 Not in 1.0](#14-not-in-10)

## 1. Overview

- Every world runs in its own process. The **host** starts it, and your **adapter** (a script, plugin or mod in the game) connects back to the host.
- The host owns the player while they are in a Relay session: it says where the camera is, and your world draws what that camera sees. Your world owns its simulation, its rules and its progress.
- The host asks for one frame at a time and waits for the answer. Nothing is sent unasked except heartbeats and errors.

```text
adapter                                   host
   | <- process start, environment --------- |
   | -- TCP connection ---------------------> |
   | -- hello ------------------------------> |
   | <- hello_ack --------------------------- |
   | <- surface_init ------------------------ |  \ only if a GPU transport
   | -- surface_ack ------------------------> |  / was selected; twice with shared depth
   | <- frame_req --------------------------- |  \
   | -- frame_resp (+ pixels) --------------> |   > repeats
   | <- slot_release (GPU only) ------------- |  /
   | <- shutdown ---------------------------- |
   | exit code 0                              |
```

The smallest useful adapter handles `hello_ack`, `frame_req`, `heartbeat` and `shutdown`, and sends RGB pixels inline. Depth, clipping and GPU sharing are optional.

## 2. Versions

A version is `MAJOR.MINOR.PATCH`, three decimal numbers.

| Part | Rises when | Examples |
| :--- | :--- | :--- |
| `PATCH` | a rule is corrected or made clearer, and adapters that were right stay right | a limit that the host always had is written down |
| `MINOR` | something optional is added | a new optional field, capability, message type or error code |
| `MAJOR` | an adapter that was right could break | a field is removed, renamed, becomes required or changes its meaning |

The rule for adapters:

1. **`hello.protocol_version` is the minimum you need**: the lowest version without which your adapter cannot work. Today that is `1.0.0`. It is not the newest version that you know.
2. **Optional features are offered as capabilities, whatever version you announce.** If 1.3 adds a feature that your adapter can use but does without, announce `1.0.0` and offer it. An older host then still accepts you, and a newer one still gives you the feature.
3. **The host uses only what it knows.** It ignores capabilities, entries of lists (`transports`, `sync_kinds`, `depth_formats`, `oblique_clip`, `platforms`) and fields that it does not know, and confirms what it will use in `hello_ack`: `selected_transport`, `selected_sync_kind`, `selected_features`. Do not use an optional feature that is not confirmed there.

`origin`, `colorspace` and `control_mode` are different: they have one value and say what every picture is, so the host refuses a value that it does not know with `2004`. A minor version that adds another value therefore adds a new capability for it, not a new value.

- A host of 1.0 accepts `1.0.x`, and `0.2.x` from older adapters, and refuses everything else with `1002`. Every later 1.x host MUST accept every 1.y adapter with y not above x.
- `hello_ack.protocol_version` has the major and minor number that you announced. That is the basis of this session. In a refusal (`accepted: false`) the field means nothing; read `error_code` and `detail`. Anything newer happens only if you offered it and the host confirmed it.
- **Unknown fields MUST be ignored**, by both sides, at every level of a message and of `adapter.json`. Do not fail on them, and do not rely on the other side to notice yours.
- An adapter MUST ignore messages with an unknown `type`. The host refuses unknown types from an adapter with `2004`.
- `0.2` is the same protocol under development. Differences from `1.0`: none that an adapter would notice, but new adapters SHOULD say `1.0.0`. `0.1` is another, older format for the two reference worlds only, and is not described here.

**How it is frozen.** `schemas/protocol-v1.0/lock.json` holds a digest of every schema for each version. Descriptions do not count. If the schemas change and the version does not, the tests fail.

## 3. Start of the adapter

The host starts the command from your manifest (section 11) and appends `--port <n> --width <w> --height <h>`. It sets these environment variables:

| Variable | Meaning |
| :--- | :--- |
| `RELAY_AUTH_TOKEN` | secret of this session; send it back in `hello.token` |
| `RELAY_HOST` | address to connect to, `127.0.0.1` |
| `RELAY_PORT` | TCP port, the same as `--port` |
| `RELAY_ADAPTER_ID` | name of this world in the session; send it back in `hello.adapter_id`. It can differ from the `id` in your manifest. |
| `RELAY_META_OUT` | optional. Path for a JSON file about your renderer, used only by benchmarks. MAY be ignored. |
| `RELAY_SCENE_VARIANT` | optional. Names of test scenes joined with `+` (section 12). |
| `RELAY_SCENE_DOORWAY` | optional, with the variable above. JSON `[x, y, z, yaw]` of the doorway around which the test objects stand. |

- The **token** comes only through the environment. It MUST NOT appear in command lines, logs or files. An adapter without a token SHOULD exit with an error.
- Width and height are the size of every picture in pixels. They do not change during a session.
- Do not rely on the working directory. Use paths relative to your own files.
- Standard output and error go to a log file or nowhere. They are not part of the protocol.
- Connect within the time the host allows for starting, normally 25 s. If your game has to load first, connect when it is ready to draw. The host notices at once if your process ends.
- The host listens on the loopback interface only and there is no encryption.

## 4. Framing

One TCP connection carries all messages in both directions. Each message is:

```text
uint32, little-endian     n bytes                sum of byte_len
+---------------------+----------------------+-----------------------------+
| n = length of JSON  | JSON object, UTF-8   | raw planes, in listed order |
+---------------------+----------------------+-----------------------------+
```

- `n` MUST be from 1 to 1,048,576 (1 MiB). Check it before you allocate memory. There is no terminator and no padding.
- Only a message with `inline_planes` is followed by raw bytes: each plane directly after the other, each exactly its `byte_len` long, 67,108,864 (64 MiB) at most in total. Only adapters send planes.
- The JSON is one object with a string `type`. No byte order mark, no comments. Do not repeat a key in an object: which one counts is not defined.
- Numbers MUST be finite: no `NaN` or `Infinity`. Where the schema says integer, write it without fraction and exponent: `3`, not `3.0` or `3e0`. Integers go up to 2⁶⁴−1 (`fence_value`), more than a double can hold exactly.
- TCP is a byte stream. A read can return half a message or several at once, so collect bytes until a message is complete. Write a message with its planes as one unit: if several threads send, use a lock.
- Set `TCP_NODELAY`. Without it small messages can be delayed by up to 40 ms.

A violation ends the session: length or plane sizes out of bounds with `1003`, anything else with `2004` (section 10).

## 5. Handshake

### `hello` (adapter to host)

MUST be the first message, complete within 5 s of the connection. The host serves one new connection at a time, so send it at once. For the same reason the answer can take a while if another world is still being set up: wait for `hello_ack` for up to 60 s, as long as the connection is open.

```json
{
  "type": "hello",
  "protocol_version": "1.0.0",
  "adapter_id": "my_world",
  "token": "0f3a…",
  "pid": 4711,
  "engine": {"name": "my_engine", "version": "3.2"},
  "capabilities": {
    "transports": ["cpu_rgb8_tcp"],
    "sync_kinds": [],
    "depth_plane": true,
    "depth_formats": ["R32_SFLOAT"],
    "oblique_clip": ["matrix"],
    "origin": "top_left",
    "colorspace": "srgb_encoded_unorm",
    "control_mode": "host_locomotion",
    "platforms": ["windows", "linux"]
  }
}
```

| Field | Required | Meaning |
| :--- | :---: | :--- |
| `type` | yes | name of the message, in every message |
| `protocol_version` | yes | section 2 |
| `adapter_id` | yes | value of `RELAY_ADAPTER_ID` |
| `token` | yes | value of `RELAY_AUTH_TOKEN` |
| `pid` | yes | process that renders. GPU handles are made valid in it, so it must be the process that opens them, not a launcher. |
| `engine` | yes | `name` and `version`, for logs. The host makes no decision by them. |
| `capabilities` | yes | below |
| `theme` | no | `title`. The host does not use it; what it shows comes from the manifest. |
| `adapter_luid` | for `gpu_win32_nt` | GPU that renders (section 9) |
| `device_uuid` | no | reserved for Linux GPU sharing |
| `scene_variant` | if it has one | those names of `RELAY_SCENE_VARIANT` that your scene really shows, joined with `+` |

#### Capabilities

`hello` and the manifest carry the same object. They MUST be equal, with one exception: leave out a GPU transport (and its `sync_kinds`) and `depth_shared` in `hello` if the graphics driver of this computer cannot do it.

| Field | Values | Default | Meaning |
| :--- | :--- | :--- | :--- |
| `transports` | `cpu_rgb8_tcp`, `gpu_win32_nt` | required | `cpu_rgb8_tcp` MUST be in the list: it is the fallback for everything. Order has no meaning. |
| `sync_kinds` | `d3d12_fence` | `[]` | needed with `gpu_win32_nt` |
| `depth_plane` | boolean | `false` | you can send depth (section 8) |
| `depth_formats` | `R32_SFLOAT` | `[]` | needed with `depth_plane` |
| `depth_shared` | boolean | `false` | on `gpu_win32_nt` you can write depth into a shared texture (section 9). Needs `depth_plane`. |
| `depth_shared_reason` | text | none | only in `hello`, informative: why `depth_shared` is false here although you know the feature. The host shows it. |
| `oblique_clip` | `matrix`, `clip_plane`, `shader_discard` | `[]` | how you can clip (section 8). The host treats all alike. |
| `origin` | `top_left`, `bottom_left` | `top_left` | which row of the picture comes first |
| `colorspace` | `srgb_encoded_unorm` | the same | 8 bits per channel, encoded for display. Nothing else is accepted. |
| `control_mode` | `host_locomotion`, `native_handoff` | `host_locomotion` | use `host_locomotion`. The other is reserved: a host of 1.0 only repeats it in `selected_features`, and that confirms nothing. A later version that hands over control offers and confirms it with a new capability. |
| `platforms` | `windows`, `linux` | all | where the adapter runs |
| `native_control_handoff` | boolean | `false` | reserved. MUST be true exactly if `control_mode` is `native_handoff`. |
| `rigid_body_transfer`, `audio_stream`, `multi_portal` | boolean | `false` | reserved: leave it out or send `false` |
| `max_resolution` | `[width, height]` | none | informative |

### `hello_ack` (host to adapter)

```json
{
  "type": "hello_ack",
  "protocol_version": "1.0.0",
  "accepted": true,
  "selected_transport": "cpu_rgb8_tcp",
  "selected_sync_kind": null,
  "selected_features": {
    "depth_plane": true,
    "oblique_clip": ["matrix"],
    "origin": "top_left",
    "colorspace": "srgb_encoded_unorm",
    "control_mode": "host_locomotion"
  },
  "projection": {"near_m": 0.025, "far_m": 200.0}
}
```

| Field | Meaning |
| :--- | :--- |
| `accepted` | `false`: the host closes the connection. Exit with a code other than 0. |
| `error_code`, `detail` | why not. Always there if `accepted` is `false`. |
| `protocol_version` | version of this session |
| `selected_transport` | the transport to use, `null` if refused |
| `selected_sync_kind` | `d3d12_fence` with a GPU transport, else `null` |
| `selected_features` | the part of your capabilities that the host can use. A feature that is missing or off is never requested. `depth_shared` is there, and `true`, only if a second `surface_init` follows. |
| `projection` | optional. Near and far plane in metres. If present, you MUST give them to your camera. |
| `fallback_reason` | optional. Why the CPU is used although you offer a GPU transport: `compositor_unavailable`, `adapter_mismatch` or `surface_init_failed`. |

The reasons to refuse, in the order in which the host looks for them:

1. wrong token: `1001`
2. version: `1002`
3. unknown `adapter_id`: `1001`
4. a world with this `adapter_id` is already connected: `1004`. The one that is connected stays.
5. capabilities missing, of the wrong type, without `cpu_rgb8_tcp` or for another platform: `2004`
6. the user insists on the GPU and it is not possible: `2001` for two different GPUs, `2002` or `2004` otherwise

After a refusal the host goes on waiting for the real adapter until its start time has run out.

## 6. Coordinates and camera

Relay's own axes are **right-handed: `+X` right, `+Y` up, `-Z` forward**. Lengths are in metres, times in seconds, angles in radians. A yaw of 0 looks along `-Z`; **`+yaw` turns right, `+pitch` looks up**. There is no roll. Both can be outside ±π.

```text
forward = ( sin(yaw)·cos(pitch),  sin(pitch),  -cos(yaw)·cos(pitch) )
right   = ( cos(yaw),             0,            sin(yaw) )
```

`frame_req.camera`:

| Field | Required | Meaning |
| :--- | :---: | :--- |
| `x`, `y`, `z` | yes | position of the eye in your world. Use `y` too: it is not always 1.6. |
| `yaw`, `pitch` | yes | direction of view |
| `rot_quat` | no | the same direction as a unit quaternion `[qx, qy, qz, qw]`, from camera to world. Use this or the angles, not both. |
| `vel` | no | velocity of the eye `[x, y, z]` in world axes, m/s |
| `ang_vel` | no | angular velocity `[x, y, z]` in world axes, rad/s, right-handed |
| `fov_v_deg` | no | vertical field of view in degrees; 60 if absent. The horizontal one follows from width and height. |

Use the pose as it is. Do not smooth it, add head bobbing or collide with your scene.

Convert to your engine's axes like this:

| Axes | Up | Forward | Position | Quaternion | Angles |
| :--- | :---: | :---: | :--- | :--- | :--- |
| **Godot**, OpenGL | `+Y` | `-Z` | `(x, y, z)` | `(qx, qy, qz, qw)` | `rotation = (pitch, -yaw, 0)` |
| **Panda3D** | `+Z` | `+Y` | `(x, -z, y)` | `(qx, -qz, qy, qw)` | `setHpr(-deg(yaw), deg(pitch), 0)` |
| **Unity** | `+Y` | `+Z`, left-handed | `(x, y, -z)` | `(-qx, -qy, qz, qw)` | `Euler(-deg(pitch), deg(yaw), 0)` |
| **Unreal** | `+Z` | `+X`, left-handed, cm | `(-z·100, x·100, y·100)` | `(qz, -qx, -qy, qw)` | `Rotator(pitch, yaw, 0)` in degrees |

`vel` converts like a position. `ang_vel` converts like the first three parts of the quaternion, without the 100 for centimetres. [`basis.py`](../sdk/adapter_template/basis.py) has all of this as code, for other axes too. The rows for Godot and Panda3D are proven by running worlds. So are the position and quaternion of the Unity row, in `adapters/unity/`; its Euler angles, and the whole row for Unreal, are derived and tested as mathematics only.

A doorway is a rectangle with its origin in the middle of its sill. With yaw 0 it faces `+Z`, which is the side where the player stands. **You do not need to know where it is**: everything you need for a frame is in the request.

## 7. Frames

### `frame_req` (host to adapter)

```json
{
  "type": "frame_req",
  "frame_id": 812,
  "sim_time_s": 13.533,
  "dt_s": 0.0167,
  "active": false,
  "skip_render": false,
  "camera": {
    "x": 0.4, "y": 1.6, "z": -2.1, "yaw": 3.1416, "pitch": 0.0,
    "rot_quat": [0.0, -1.0, 0.0, 0.0], "vel": [0.0, 0.0, 0.0], "ang_vel": [0.0, 0.0, 0.0], "fov_v_deg": 60.0
  },
  "oblique_clip_plane": [0.0, 0.0, -1.0, -2.095]
}
```

| Field | Required | Meaning |
| :--- | :---: | :--- |
| `frame_id` | yes | rises with every request |
| `sim_time_s` | yes | time of the world. Animate by it, not by a clock of your own, so that the same request gives the same picture. |
| `dt_s` | yes | time since the last request, 0 in the first |
| `active` | yes | the player is in this world. Collect things and trigger events only then; at other times `camera` is a view through a doorway. |
| `skip_render` | yes | nobody sees this world now. Advance the simulation, draw nothing and answer without a picture. |
| `camera` | yes | section 6 |
| `request_depth` | no | `true`: also send depth |
| `depth_surface_id` | no | only with `request_depth` and a slot: write the depth there instead of sending it (section 9) |
| `oblique_clip_plane` | no | clip this frame (section 8) |
| `surface_id`, `surface_slot` | no | both or none: draw into this slot of this ring (section 9) |
| `telemetry` | no | `true`: please measure. You MAY send `telemetry` in any case. |
| `debug_barcode` | no | test aid: the reference worlds draw the frame number into the picture. Ignore it. |

Optional fields are valid for the request that carries them. **Without the field, the feature is off for that frame.** Do not keep a clip plane from the request before.

The host sends the next request only after it has your answer, or has given you up. So there is never a queue of requests, but always read on: a `slot_release`, `heartbeat` or `shutdown` can come at any time.

### `frame_resp` (adapter to host)

```json
{
  "type": "frame_resp",
  "frame_id": 812,
  "status": "ok",
  "hud_kv": {"score": 2},
  "events": [],
  "telemetry": {"render_us": 3100, "readback_us": 900, "frames_drawn": 790},
  "projection": {"near_m": 0.025, "far_m": 200.0},
  "inline_planes": [
    {"plane": "color", "format": "RGB8", "byte_len": 691200},
    {"plane": "depth", "format": "R32_SFLOAT", "byte_len": 921600}
  ]
}
```

| Field | Required | Meaning |
| :--- | :---: | :--- |
| `frame_id` | yes | the one of the request. An older one is dropped as late; a newer one is an error. |
| `status` | yes | `ok`. `skipped` is allowed only if `skip_render` was set, where `ok` is right too. `error`: you cannot go on; prefer an `error` message, which says why. |
| `hud_kv` | yes | free key-value pairs about your world's progress; `{}` is fine. The host only understands `score`, a whole number that it shows if your manifest has a `goal`. |
| `events` | yes | reserved, send `[]` |
| `inline_planes` | with pixels | `plane`, `format` and `byte_len` of each plane that follows. `[]` or absent if none follows. |
| `projection` | with depth | near and far plane that your camera really used |
| `surface_id`, `surface_slot`, `fence_value` | on the GPU | section 9 |
| `depth_surface_id` | with shared depth | the one of the request: this frame's depth is in the slot (section 9) |
| `transport` | no | informative: name of the transport that carries this picture |
| `telemetry` | no | whole microseconds `render_us`, `readback_us`, `convert_us`, `ipc_send_us`, and `frames_drawn` (below). Only reported, never acted on. |

### Draw on request only

- Draw exactly one engine frame for each request without `skip_render`, and none in between. An engine that keeps drawing its own window takes the GPU away from the host and every other world. Stop its render loop and draw when a request arrives.
- A loop that waits for requests MUST NOT sleep for a millisecond or more.
- Do your engine's normal work between frames (garbage collection, deferred deletes) once per request, also for skipped ones, best after the answer. Otherwise memory grows.
- SHOULD: report your engine's **own** frame counter, not a count of requests, as `telemetry.frames_drawn`. Then the conformance tool can confirm all this.
- If your engine draws nothing while its window is minimized, render without a window or remove the minimize button. Requests must be answered.

## 8. Pictures

**Colour**: one plane `color`, format `RGB8`: width × height × 3 bytes, rows without padding, in the order of `origin`. The values are as they go to the screen, sRGB-encoded after tone mapping. Draw only the world: no HUD, no cursor, no letterbox. Exactly one colour plane per inline picture.

**Depth** (only if `request_depth` is `true`): one more plane `depth`, format `R32_SFLOAT`: width × height × 4 bytes, little-endian 32-bit floats, rows in the same order. Each value is the distance **along the direction of view**, view space `-z`, in metres. It is not the distance to the eye and not the value in the depth buffer. Where nothing was drawn, and for the sky, send `far_m`. All values are above 0 and at most `far_m`. On a GPU transport too the depth plane comes inline, unless you offer shared textures for it ([section 9](#depth-in-shared-textures)).

Always report `projection` with depth. If it differs from what `hello_ack` asked for, the host does not use your depth, and things in front of the doorway no longer cover it.

To convert a depth-buffer value `d` in `[0, 1]`: `near·far / (far - d·(far - near))` if 0 is near, `near·far / (near + d·(far - near))` if 1 is near (reversed Z).

**Clipping** (`oblique_clip_plane`): four numbers `[nx, ny, nz, d]` in **view space, right-handed with `-Z` forward, in metres**, whatever your engine uses. Draw only points `P` with `nx·Px + ny·Py + nz·Pz + d >= 0`. This removes what stands between the camera and the doorway, for example the wall behind it.

- Use what suits your engine: an oblique near plane in the projection matrix (`matrix`), a hardware clip plane (`clip_plane`), or a test in your shaders (`shader_discard`).
- Never clip the sky or background.
- In `matrix` mode the far plane moves with the near plane. Scale it by the far corner of the view, or distant scenery vanishes.
- In axes with `+Z` forward the plane is `[nx, ny, -nz, d]`. Many engines use `-Z` forward for the view space of their matrices even if the world is left-handed. Then nothing changes. Try it with the conformance tool.
- Depth of a clipped frame is not requested in 1.0, but there is no promise. Answer it like any other.

## 9. Shared textures on the GPU

Optional. Without it every picture crosses the connection as bytes, which is fine at small sizes. 1.0 has one GPU transport: **`gpu_win32_nt`**, Windows NT handles to D3D12 textures and a D3D12 fence, which D3D11, D3D12, Vulkan and OpenGL (`GL_EXT_memory_object_win32`, `GL_EXT_semaphore_win32`) can open. The names `gpu_linux_dmabuf`, `timeline_fence` and `binary_semaphore_pair` are reserved for Linux; no host of 1.0 selects them.

To offer it, add `gpu_win32_nt` and `d3d12_fence` to your capabilities, and send `hello.adapter_luid`: the LUID of the GPU that renders, as `0x<high, 8 hex digits>_0x<low, 8 hex digits>` in lower case, for example `0x00000000_0x0000abcd`. Both sides must use the same GPU. You still MUST be able to send pixels inline. [`relay_interop.h`](../sdk/adapter_template/relay_interop.h) has the structures, constants and helpers in C.

### `surface_init` (host to adapter)

Comes directly after `hello_ack`. It describes a ring of textures that the host made.

| Field | Meaning |
| :--- | :--- |
| `surface_id` | name of the ring; it returns in all messages about it |
| `plane` | `color`; `depth` only if you offer `depth_shared` (below) |
| `transport` | `gpu_win32_nt` |
| `width`, `height`, `format`, `colorspace` | size; `R8G8B8A8_UNORM`; `srgb_encoded_unorm`. Write display-encoded values: with an sRGB render target, use a typeless or UNORM view so that they are not encoded twice. Alpha is not used. |
| `origin` | your `origin`. Row 0 of the texture is the first row of the picture. |
| `slot_count`, `slots` | the textures, 3 as a rule. Each has `slot` (its number), `handle`, `stride_bytes`, `offset_bytes` and `drm_modifier` (`null` on Windows). |
| `sync_kind`, `sync` | `d3d12_fence`; `sync.fence_handle` is one fence for the whole ring |
| `adapter_luid` | GPU on which they were made |
| `device_uuid` | `null` on Windows |
| `allocation_size_bytes`, `dedicated_allocation`, `handoff_layout` | needed to import the texture as memory in Vulkan or OpenGL. `GENERAL`: leave the texture in a state that others can read, in D3D12 `COMMON`. |

Handles are hexadecimal text, `0x00001A2C`, and already valid in the process `hello.pid`. They belong to you: open the textures (`OpenSharedHandle` or your API's import) and then close **every** handle, also if something fails.

### `surface_ack` (adapter to host)

`{"type": "surface_ack", "surface_id": "…", "ok": true}`, within 15 s. If the import failed: `"ok": false` and `error`, a text. The session then goes on with inline pixels, unless the user insisted on the GPU. Clean up what you opened and stay connected.

### Order of work in a frame

With `surface_id` and `surface_slot` in the request, and a picture to draw:

1. Let your GPU queue **wait** for the slot's last `release_fence_value`, if it has one. Let the queue wait, not the CPU.
2. Draw or copy into the texture of `surface_slot`.
3. Let the queue **signal** the fence with `fence_value`, and submit (flush) all of it.
4. **Only then** send `frame_resp`, with `surface_id`, `surface_slot`, `fence_value` and no colour plane.

`fence_value` MUST be higher than every value signalled before on this fence. You use odd values and the host the even one above each: 1, 3, 5 and so on, always above the highest `release_fence_value` you have seen. If you send the answer before the work is submitted, the host waits for a signal that may not come.

A skipped request names no slot. Do not touch the textures at any other time.

### Depth in shared textures

Optional. Without it the depth of every frame goes from the graphics card to the CPU, through the connection and back: 8.3 MB at 1920x1080. To offer it, set `depth_shared` besides `depth_plane`, whatever version you announce.

If `hello_ack.selected_features.depth_shared` is `true`, a second `surface_init` comes after you have accepted the colour ring and before the first frame. Answer it with a `surface_ack` of its own. What is different in it:

| Field | Meaning |
| :--- | :--- |
| `plane` | `depth` |
| `color_surface_id` | the colour ring it belongs to. Size, number of slots, `origin` and GPU are the same. |
| `format`, `colorspace` | `R32_SFLOAT`, an ordinary colour format with one channel, not a depth format; `none` |
| `sync` | `{}`: there is no second fence, and no other handle than those of the slots |

Each slot now has two textures. Its `fence_value` and its `release_fence_value` stand for both, so colour and depth of a picture cannot come from different frames. `slot_release` names only the colour ring.

- If the request has `depth_surface_id`, write the depth into the same `surface_slot` of that ring, in step 2, before the one signal. The values are those of section 8: metres along the direction of view, `far_m` where nothing was drawn, rows in the order of `origin`. Your depth buffer has other values, so fill the texture with a small shader, by the formula of section 8. No value may be left from an earlier frame.
- Then answer with the same `depth_surface_id` and with `projection`, and send no depth plane. `depth_surface_id` in the answer is the only sign that the slot has this frame's depth. Without it the host does not look at the texture.
- A request with `request_depth` but without `depth_surface_id` wants the depth inline, also in a session that has the ring. A request without `request_depth` wants none: leave the depth texture alone. A skipped request names no slot, so neither texture is touched.
- If you cannot write the texture any more, send the depth inline and leave out `depth_surface_id`. The host then goes on with inline depth until the end of the session, and says so.
- If you refuse this `surface_init` (`"ok": false`), the colour ring stays in use, and depth comes inline, even if the user insisted on the GPU. The picture is the same, only slower, and the host reports your `error`. Close every handle all the same.
- `surface_teardown` with the `surface_id` of this ring ends only the shared depth. With that of the colour ring it ends both; no second message follows.

### `slot_release` (host to adapter)

`surface_id`, `slot`, `release_fence_value`: the host has submitted its work with this slot and will signal that value. Remember it for step 1. It comes before the next request that names the slot.

### `surface_teardown` (host to adapter)

`surface_id`, and the optional `reason`: give up the ring. Finish or drop work that uses it, and release textures and fence. There is no answer. If requests follow, they name no slot, and the picture goes inline.

## 10. Other messages, errors and timeouts

### `heartbeat` and `heartbeat_ack` (both directions)

`seq` and `monotonic_ms` (your own clock, informative). Whoever gets a `heartbeat` MUST answer with a `heartbeat_ack` that has the same `seq`.

The host of 1.0 sends none itself; the conformance tool and later hosts do. An adapter MAY send them, for example during a long frame, but the host answers only while it waits for you, and a heartbeat does **not** extend any timeout. The host knows that you are gone from the end of your process, the end of the connection, or a frame that does not come.

### `shutdown` (host to adapter)

`reason` is a text. Close the connection and exit with code 0, at once. An adapter that still runs 1 s later is terminated, together with the processes it started. So save progress while you run, not at the end. The conformance tool allows 3 s.

If the connection ends **without** `shutdown`, the host is gone: you MUST exit within 5 s, with any code. The same goes for a read error. Never stay behind as a process without a host.

### `error` (both directions)

```json
{"type": "error", "code": 2003, "fatal": true, "detail": "device removed", "frame_id": 812}
```

| Field | Required | Meaning |
| :--- | :---: | :--- |
| `code` | yes | from the table below |
| `fatal` | yes | `true`: the sender closes the connection. Always the case in 1.0. |
| `detail` | yes | text for a person. Do not parse it. |
| `frame_id` | no | the request that it is about |

If you send one, the host ends the session with it, or, in a GPU session, closes this world's doorway and goes on. If you get one, log it and exit: your adapter has broken a rule, and `detail` says which.

| Code | Name | Meaning | Who sends it in 1.0 |
| :--- | :--- | :--- | :--- |
| `1001` | `ERR_BAD_TOKEN` | wrong token or unknown `adapter_id` | host, in `hello_ack` |
| `1002` | `ERR_VERSION_MISMATCH` | version not supported | host, in `hello_ack` |
| `1003` | `ERR_FRAME_TOO_LARGE` | a length of 0 or over its limit | host |
| `1004` | `ERR_DUPLICATE_ID` | this world is already connected | host, in `hello_ack` |
| `2001` | `ERR_ADAPTER_MISMATCH` | the two sides use different GPUs | host, in `hello_ack` |
| `2002` | `ERR_HANDLE_IMPORT` | shared textures could not be made or opened | both |
| `2003` | `ERR_GPU_DEVICE_LOST` | the GPU device was lost | adapters |
| `2004` | `ERR_FORMAT_UNSUPPORTED` | everything else that breaks this document: JSON, types, fields, formats, sizes, order | host |
| `3001` | `ERR_INVALID_PORTAL` | reserved | – |
| `3002` | `ERR_CLIP_DEGENERATE` | reserved | – |
| `4001` | `ERR_CONNECT_TIMEOUT` | no complete `hello` in time | host |
| `4002` | `ERR_FRAME_TIMEOUT` | no complete answer in time | host |
| `4003` | `ERR_HEARTBEAT_LOST` | reserved | – |
| `5001` | `ERR_HANDOFF_NACK` | reserved for handing over control | – |
| `5002` | `ERR_RESERVATION_EXPIRED` | reserved for handing over control | – |
| `5003` | `ERR_INPUT_EPOCH_STALE` | reserved for handing over control | – |

### Timeouts

| What | Time | If it runs out |
| :--- | ---: | :--- |
| start of the process to an accepted `hello`, all worlds | 25 s, plus the time in which other worlds import their textures | the host gives up |
| connection to a complete `hello` | 5 s | `4001`, connection closed |
| `surface_init` to `surface_ack` | 15 s | inline pixels instead, or the host gives up; for the depth ring: inline depth |
| `frame_req` to a complete `frame_resp`, inline | 10 s | `4002`, session ends |
| the same, and the fence, on the GPU | 2 s | the host gives up this world and closes its doorway; the other world goes on |
| `shutdown` to the end of the process | 1 s | the process is terminated |
| connection lost to the end of the process | 5 s | your duty; nobody may be left to kill you |

The times are limits, not targets. A session at 60 pictures per second leaves each world a few milliseconds.

## 11. Manifest and portal graph

### `adapter.json`

One folder per adapter, with a manifest that says how to start it. Schema: `adapter.schema.json`.

```json
{
  "id": "my_world",
  "title": "MY WORLD",
  "name": "My World",
  "platforms": ["windows", "linux"],
  "command": {
    "windows": ["{adapter_dir}/build/game.exe", "-relay"],
    "linux": ["{adapter_dir}/build/game.x86_64", "-relay"]
  },
  "capabilities": {
    "transports": ["cpu_rgb8_tcp"],
    "sync_kinds": [],
    "depth_plane": false,
    "depth_formats": [],
    "oblique_clip": [],
    "origin": "top_left",
    "colorspace": "srgb_encoded_unorm",
    "control_mode": "host_locomotion",
    "platforms": ["windows", "linux"]
  },
  "goal": {"label": "STARS", "target": 3, "points": [[0, 6], [-1.8, 7.8], [1.8, 7.8]]}
}
```

- `id` has letters, digits, `_`, `.` and `-`, and is unique. `title` is shown in the HUD; `name` (default: `id`) in the window title.
- `platforms` lists where the adapter runs, at least one of `windows` and `linux`; `command` has one entry for each of them, and `capabilities.platforms` MUST be equal to it.
- In `command`, `gpu_args` and `gpu_requires_file`, `{adapter_dir}` is the folder of this file, `{python}` the host's Python and `{root}` the host's folder. Write `{{` and `}}` for literal braces. Other names such as `{my_engine}` are filled in by the user with `--var my_engine=<path>`.
- `theme`: optional colours `base`, `line`, `light`, `trim` (`[r, g, b]`, 0 to 255) of the wall that the host draws around a doorway seen from your world.
- `goal`: optional. The host shows `hud_kv.score` out of `target` under `label`. `points` are places `[x, z]` where standing raises the score by one; `relay.py --check` visits them.
- `gpu_args` and `gpu_requires_file`: optional, per platform. Extra arguments for sessions that may use the GPU, and a file without which they are not used.
- Fields and list entries that the host does not know are ignored. `tools/relay_conformance.py` lists them, in case they are typing errors.
- `conformance`: optional, how the repository's CI checks the adapter (section 12).

Put the folder into `adapters/` in the host's folder, or into a folder `adapters/` next to your portal graph. Both are searched; the one next to the graph wins.

### Portal graph

Which worlds a session has, and how their doorways are connected. Schema: `graph.schema.json`. This one joins the two reference worlds: Sol, made with Godot, is the adapter `sun`, and Lune, made with Panda3D, is `moon`. Save it as `pair.json` in Relay's folder and start it with `python relay.py --config pair.json --godot <path of Godot>`. Sol needs `--godot`, or the path in the variable `GODOT`; a pair without it does not.

```json
{
  "worlds": [
    {"world_id": "sun"},
    {"world_id": "night", "adapter_id": "moon", "bounds": {"min_x": -3, "max_x": 3, "min_z": 0.001, "max_z": 11}}
  ],
  "links": [
    {
      "link_id": "door",
      "portal_a": {"world_id": "sun", "portal_id": "north", "x": 0, "y": 0, "z": 0, "yaw": 0},
      "portal_b": {"world_id": "night", "portal_id": "entrance", "x": 0, "y": 0, "z": 0, "yaw": 0}
    }
  ]
}
```

- `worlds`: `world_id` is the name in this session. The adapter is found by `adapter_id` (default: the `world_id`), or by `manifest_path`, relative to this file. `config` replaces `title`, `name`, `theme` and `goal` of the manifest and nothing else. `bounds` is the room the player can walk in. The player starts in the first world.
- `links`: two doorways of equal size, `portal_a` and `portal_b`. `(x, y, z)` is the middle of the sill, `yaw` its direction (0 faces `+Z`, `+yaw` turns it towards `-X`). `width_m`, `height_m` and `trim_m` are optional. A world can have several doorways, each with its own `portal_id`.
- `projection`: optional `near_m` and `far_m` for all worlds. `scene_variant`: optional, for scenes that have to make room for the doorway.
- This file is for the host and not for adapters, so here fields that are not in the schema are an error. A typing mistake does not go unnoticed.
- It can be used with any protocol version of the host from `v0.2`. To play, nothing needs to be said; `--check`, `--bench` and `--barcode-sweep` start with `v0.1` and need `--protocol v1.0`.

`relay.py` plays graphs with two worlds and one link. Sessions with more worlds exist as a library (`relay/graph.py`) without a display of their own.

## 12. Check your adapter

```bash
python tools/relay_conformance.py --manifest path/to/adapter.json
```

It starts your adapter several times and checks the manifest, both ways of ending, refusals, heartbeats, pictures, axes, camera, depth, clipping, memory and every message against the schemas. It also plays a host of a later version, which sends fields and a message that you do not know. The [SDK README](../sdk/adapter_template/README.md#the-checks-in-detail) describes each check with its scene, cameras, colours, sizes and limits. Some need a small [test scene](../sdk/adapter_template/README.md#the-test-scenes): `axis_markers`, `foreground_pillar` and `exit_wall`, named in `RELAY_SCENE_VARIANT` and echoed in `hello.scene_variant`. `PASS` for everything is the goal; `PARTIAL` means that the tool could not see enough to decide.

The repository's CI runs `tools/check_adapters.py`, which does this for every adapter in `adapters/` on the systems in its `platforms`. The optional manifest field `conformance` adjusts it: `checks` names the checks that must run (`["all"]` for all, optional features included, except `shared_depth`, which must be named), `platforms` leaves out a system whose CI cannot run the adapter, `requires_file` names a file per platform without which the adapter counts as not built, and `requires_program` a program that must be on the `PATH`. There `PARTIAL` is a failure, so a world without the test scenes names the checks it can pass.

On Windows it checks shared depth, and with it the GPU transport, if you offer `depth_shared`. For this check it starts your adapter with its `gpu_args`. Otherwise it cannot test the GPU transport beyond a failed import. Nor can it test a connection that the host refuses for real reasons. Play a session with another world for that.

## 13. Notes for left-handed D3D engines with their own main loop

These are the places where such an engine needs care. [`adapters/unity/`](../adapters/unity/README.md) follows them and runs in Unity, with its pictures sent through the CPU and with shared textures.

- **Threads.** The socket, the simulation and the rendering usually live in three threads. Receive in one, hand the request to the main thread, and send the answer only after the render thread has submitted its work (section 9). One lock around every send.
- **One frame per request.** The engine's main loop runs on its own. Block it until a request is there, or switch automatic rendering off and draw the camera yourself. V-sync and frame-rate limits must be off.
- **Loading.** Connect after the scene has loaded. A connection without `hello` for 5 s is closed.
- **Pause.** The engine must not pause when its window loses the focus: the host's window has it.
- **Axes.** The Unity row in section 6, and a field of view that is vertical. Check what view space your engine's oblique-projection function expects; its documentation usually says `-Z` forward even if the world is left-handed.
- **Picture.** Render targets are often upside down on D3D compared with OpenGL: say `bottom_left` or flip, and let the `axis_markers` check decide, with its test scene. Depth is usually reversed (1 is near).
- **Colour.** In a linear-colour project the texture must receive sRGB-encoded values, encoded once.
- **Textures.** D3D11 opens the handles with `ID3D11Device1::OpenSharedResource1` and the fence with `ID3D11Device5::OpenSharedFence`; its context signals and waits (`ID3D11DeviceContext4`). D3D12 opens both with `ID3D12Device::OpenSharedHandle` and uses the engine's own direct queue. Copying into the shared texture is easier than rendering into it.
- **LUID.** Report the GPU of the engine's device, not the first one in the system.
- **Garbage collection.** A heap that grows between collections is fine; the memory check allows for it.

## 14. Not in 1.0

Not part of this version, so do not wait for it: a message that describes doorways (`configure_portal` in older drafts), GPU sharing on Linux, handing the player's input to the game (`native_handoff`), objects and sound through the doorway, changing the resolution during a session, and connections from another computer. New optional features come with a minor version.
