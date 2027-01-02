# Relay — Agent-Readable System Design Specification

> **Document Class:** Normative Engineering Specification for AI Coding Agents  
> **Authority:** Anchored to [`ROADMAP.md`](../ROADMAP.md) (rev `v1.2`, unanimously approved), [`docs/handoff-v0.1.md`](handoff-v0.1.md), and [`relay.py`](../relay.py) (`v0.1` baseline, commit `dd57c7f`).  
> **Normative Keywords:** `MUST`, `MUST NOT`, `SHALL`, `SHOULD`, `MAY` follow RFC 2119.  
> **Rule of Use:** Every coding agent MUST read this document before designing, implementing, or reviewing any PR. Any deviation requires an explicit ADR update in `ROADMAP.md` first.

---

## 1. Non-Negotiable Vision & Scope Invariants

### 1.1 Hard Invariants (`MUST` / `MUST NOT`)

| ID | Rule | Enforcement / Verification |
| :--- | :--- | :--- |
| **INV-01** | **Separate OS Processes, Live Worlds:** Every game engine MUST run in its own independent OS process and continue simulating whether active or observer. Agents MUST NOT merge games into a single process or pause inactive worlds. | Process list shows Host + `N` independent engine PIDs; animations keep advancing when viewed through a doorway. |
| **INV-02** | **One Adapter Per Game, Zero Pair-Specific Host Edits:** Adding or swapping a game MUST require only one new adapter + config JSON (`adapters/<name>/adapter.json`). Host transport, sync, and compositor backends MUST be selected purely via composable capability-trait negotiation (`relay/transport/registry.py`, `relay/compositor/registry.py`) — `relay/` MUST NOT define hardcoded `engine_type` enums or branch on game/engine names (`sun`, `moon`, `godot`, `panda3d`, `unity`, `unreal`, `vespera`), and existing adapters MUST NOT be edited to support a new peer. | `git diff` zero-edit gate in Phase 4A; grep lint rejecting engine/world identifiers and `engine_type` switches inside `relay/`. |
| **INV-03** | **Local State Boundary:** Inventories, quests, combat, AI, and save files MUST remain strictly local to each game unless a specific pair explicitly opts into a pairwise translation contract. Relay core MUST NOT define a universal gameplay schema. | `frame_resp.hud_kv` is opaque key-value display data only; no RPG/inventory fields in core protocol. |
| **INV-04** | **Playable Build Every Phase:** Every completed phase and every merged PR MUST leave a runnable, interactive demo launchable from the repository root (`python relay.py ...`). | Interactive launch smoke test + `--check` pass before merge. |
| **INV-05** | **Permanent `--transport cpu` Golden Reference:** The packed `RGB8` CPU path (originating in `v0.1`) MUST remain functional forever as the deterministic correctness oracle, headless CI backend, and visual pixel-diff baseline. Agents MUST NOT delete or break `--transport cpu`. | PR-blocking Linux CI runs `--transport cpu` on every commit. |
| **INV-06** | **Backward Traversal Preservation:** Running backward (`S` / velocity opposite camera forward) through any doorway MUST emerge still facing the original world at identical speed (`‖v_B‖ == ‖v_A‖`). Traversal and Phase 5 handoff MUST NOT require a `facing portal` guard. | Dedicated backward-crossing unit + live tests in Phases 3, 4A, 4B, and 5. |
| **INV-07** | **Hardware vs. Software Provenance:** Every benchmark, FPS number, CSV, PR description, and CI report MUST explicitly tag its execution environment: `[HW: RTX 3060 Ti, Driver X, WxH]` vs `[SW: llvmpipe]` / `[SW: WARP]` and populate `renderer_kind` (`hardware` \| `software` \| `mixed`). Software frame counts validate correctness only — NEVER speed. | `validate_bench.py` rejects missing/ambiguous `renderer_kind`; PR review rejects untagged numbers. |
| **INV-08** | **Windows RTX 3060 Ti Priority:** GPU interop, swapchain, and performance decisions MUST optimize first for Windows desktop on the target RTX 3060 Ti PC, while keeping Linux cross-platform builds and headless CI healthy via documented fallbacks. | Phase 1/2/3/4B/5 release gates require `[HW: RTX 3060 Ti]` verification; Linux CI remains PR-blocking. |
| **INV-09** | **Prior Art Honesty & Scope Hygiene:** Docs and comments MUST NOT claim "first ever" invention (acknowledge **DryxioGTA's GTA trilogy multiverse demo** and **Minecraft × GTA V Passthrough**; Relay is completely independent of any earlier phone GPU experiment). Generated artifacts (`*.png`, `*.csv`, logs) MUST NOT be left in the repository root. | `--out-dir` flag enforced from Phase 1; `.gitignore` + `git status` clean check. |
| **INV-10** | **Explicit Non-Goals (Permanent Unless Re-Scoped):** Relay MUST NOT implement recursive portal-inside-portal rendering (depth-1 only), MMO/multi-client authoritative sync, universal cross-engine physics solvers, or anti-cheat bypasses. | Architecture review gate. |

### 1.2 Explicit Phase Boundaries

Agents MUST stay strictly inside the active phase. Do **NOT** sneak future-phase features into an earlier PR.

| Phase | Allowed Scope | Explicitly Forbidden Until Later Phase |
| :--- | :--- | :--- |
| **P0** *(Done)* | Fixed `z=0` doorway, 2 engines (`Sol`/`Lune`), `v0.1` NDJSON + raw RGB8 over TCP, 5 geometry tests. | — |
| **P1** *(Next)* | Partial-write/short-read I/O hardening, dynamic `--width`/`--height`, `--out-dir`, process supervision (Job Object / `PR_SET_PDEATHSIG`, `proc.poll()` in `accept()`, log files), non-blocking `selectors` + `bytearray`, `v0.1+telemetry`, `--bench` + `analyze_bench.py` + `validate_bench.py`, RTX 3060 Ti baseline CSV, P2 decision memo. | GPU interop, framing `v0.2`, depth buffers, oblique clipping, 3rd engine. |
| **P2** | Modular `relay/` package split (keeping root `relay.py` as thin CLI/import facade) + trait-based registries, framing `v0.2` (`uint32_le + UTF-8 JSON`, `hello`/`hello_ack`, `RELAY_AUTH_TOKEN`), host-allocated 3-slot GPU texture ring + 1 VRAM-to-VRAM producer blit, GPU compositor with direct GPU present (OpenGL window, ADR-021), Step 2A (1 engine) → Step 2B (2 engines), watchdog/quarantine, barcode test, same-backend CPU vs GPU parity. (`shm_staging` ONLY if Panda3D GL interop spike fails.) | Depth transport, oblique clip, non-`z=0` portals, 3rd engine, native handoff. |
| **P3** | Portable `R32_SFLOAT` depth plane + planar `-z` occlusion, corrected Lengyel oblique near-plane clip + skybox/straddle guards, rigid `SE(3)` upright doorways (`s = 1.0`, arbitrary pos + yaw, 90° door), camera pitch, swept capsule crossing + `0.05 m` hysteresis, string-ID addressing (`world_id`, `portal_id`, `link_id`). | Scaled portals (`s != 1.0`) or tilted/rolled doors (**gated to P6.5**), 3rd engine, Protocol v1.0 freeze. |
| **P4A** | Freeze Protocol `v1.0` + JSON Schemas, `sdk/adapter_template/`, `tools/relay_conformance.py` + LH-basis mock, Unity adapter (`Vespera`), pairwise swap matrix (`Sol↔Lune`, `Sol↔Vespera`, `Lune↔Vespera`) with zero host/peer edits, completed capability gap matrix. | Simultaneous 3-world runtime (P4B), native game control transfer (P5). |
| **P4B** | Multi-world `N`-node portal graph (`relay/graph.py`), non-recursive depth-1 visibility culling (`skip_render`), config-driven per-world `hud_kv`, live 3-engine uninterrupted trip (`Godot ↔ Unity ↔ Panda3D`). | Recursive portals (non-goal), native game handoff (P5). |
| **P5** | Moddable single-player PC game rubric (no anti-cheat bypass), authoritative 2PC handoff FSM with `handoff_freeze`, `input_epoch` + active native OS input polling suppression, key-state carry-over, rollback + `SEALED_FALLBACK` + `EMERGENCY_EXIT`, `test_handoff_faults.py`. | Phase 6 experiments. |
| **P6** *(Gated)* | **Strictly gated until P4A + P4B + P5 ALL pass:** 6.1 single rigid-body 2PC, 6.2 spatial audio, 6.3 multi-actor, 6.4 LAN/mTLS + NVENC, 6.5 scaled (`s != 1.0`) & tilted/rolled portals. Every P6 item behind opt-in feature flag. | Merging unflagged P6 code or starting P6 before P4A+P4B+P5 exit criteria pass. |

---

## 2. Canonical Coordinate System & Basis Conversion Table

### 2.1 Relay Canonical Frame

- **Handedness:** Right-Handed (RH).
- **Axes:** `+X` right, `+Y` up, `-Z` forward (at `yaw = 0, pitch = 0`).
- **Units:** Meters (`m`), seconds (`s`), radians (`rad`) on the wire.
- **Default Camera (v0.1):** Eye height `1.6 m`, vertical FOV `60°` (`F = (H / 2) / tan(pi / 6)`), `near_m` & `far_m` agreed per session when depth is used (Section 5.4).
- **Yaw / Pitch Sign Convention (Verified against [`relay.py:179-184`](../relay.py#L179-L184), `sun/world.gd:82`, `moon.py:90`):**
  - `+yaw` = turn **right** (clockwise looking down `-Y`, i.e., RH rotation `R_y(-yaw)`).
  - `+pitch` = look **up** (RH rotation `R_x(+pitch)` around camera local `+X`, pitching `-Z` toward `+Y`).
  - **Camera forward unit vector:**
    ```text
    forward = ( sin(yaw) * cos(pitch),  sin(pitch),  -cos(yaw) * cos(pitch) )
    ```
    *(At `pitch = 0`: `(sin(yaw), 0, -cos(yaw))`, exact match to `relay.py`.)*
  - **Camera right unit vector (roll = 0):**
    ```text
    right   = ( cos(yaw),  0,  sin(yaw) )
    ```
  - **Camera rotation matrix (camera-to-world, roll = 0):** `R_cam = R_y(-yaw) · R_x(+pitch)`.
  - **Quaternion wire layout:** `[qx, qy, qz, qw]` (unit quaternion, scalar last, camera to world).
  - **One source of truth *(ADR-024)*:** The host state is `(yaw, pitch)` and their rates; roll is `0`. `rotation_quaternion()` in `relay/portal/transforms.py` is the only conversion: with half angles, `q = (cy·sp, -sy·cp, sy·sp, cy·cp)`. `camera.rot_quat` and `camera.ang_vel = (pitch_rate·cos(yaw), -yaw_rate, pitch_rate·sin(yaw))` are derived from it. Agents MUST NOT store them or convert elsewhere.
  - **Facing of a doorway:** a doorway with `yaw` faces `(-sin(yaw), 0, cos(yaw))`, the side where the player stands. `yaw = 0` faces `+Z`, `yaw = +pi/2` faces `-X`. As a right-handed rotation about `+Y` the latter is `-90°`.

### 2.2 Engine Basis Conversion Table

Given Relay Canonical position `p = (x, y, z)`, linear velocity `v = (vx, vy, vz)`, unit quaternion `q = (qx, qy, qz, qw)`, and upright Euler angles `(yaw, pitch)` in radians (`deg(a) = a * 180 / pi`):

| Engine / Space | Handedness | Up | Forward | Unit | Position Map `p_eng` | Velocity Map `v_eng` | Quaternion Map `q_eng` | Upright Euler `(yaw, pitch)` |
| :--- | :---: | :---: | :---: | :---: | :--- | :--- | :--- | :--- |
| **Relay Canonical** | RH | `+Y` | `-Z` | `m` | `(x, y, z)` | `(vx, vy, vz)` | `(qx, qy, qz, qw)` | `(yaw, pitch)` |
| **Godot 4** | RH | `+Y` | `-Z` | `m` | `(x, y, z)` | `(vx, vy, vz)` | `(qx, qy, qz, qw)` | `rotation = Vector3(+pitch, -yaw, 0)` *(YXZ)* |
| **Panda3D** | RH | `+Z` | `+Y` | `m` | `(x, -z, y)` | `(vx, -vz, vy)` | `q_basis · q · q_basis⁻¹` *(det `+1`, `+90°` X-rot: `(qx, -qz, qy, qw)`)* | `setHpr(-deg(yaw), +deg(pitch), 0)` |
| **Unity** | LH | `+Y` | `+Z` | `m` | `(x, y, -z)` | `(vx, vy, -vz)` | `(-qx, -qy, qz, qw)` *(det `-1` Z-mirror)* | `Euler(-deg(pitch), +deg(yaw), 0)` *(YXZ)* |
| **Unreal** *(future)* | LH | `+Z` | `+X` | `cm` | `(-z·100, x·100, y·100)` | `(-vz·100, vx·100, vy·100)` | `(qz, -qx, -qy, qw)` *(det `-1`; not yet verified with the engine)* | `Rotator(Pitch=+deg(pitch), Yaw=+deg(yaw), Roll=0)` |

> **Verification Requirement (Phase 4A):** Every adapter MUST pass the `tools/relay_conformance.py` **asymmetric RGB axis-marker test** (`+X` red, `+Y` green, `-Z` blue, scene variant `axis_markers`) proving zero sign flips or handedness inversions, and its `camera_rotation` check. Without the variant the first one is `PARTIAL`: `camera_rotation` still finds wrong turns, but a mirrored picture or swapped colours stay unnoticed. That one needs no markers, but it does need a scene with visible detail, and whatever is drawn over the picture can leave it `PARTIAL` (section 3.6.2).

---

## 3. Wire Protocol & Framing Contract (`v0.1` → `v0.2` → `v1.0`)

### 3.1 Evolution & Backward Compatibility

| Version | Introduced | Framing | Auth Transport | Status |
| :--- | :---: | :--- | :--- | :--- |
| **`v0.1`** | Phase 0 | NDJSON (`\n`-delimited) + ASCII header `<id> <score> <byte_count>\n` + raw `RGB8` | `<port> <token>` in CLI `argv` | Legacy baseline; retained behind `--protocol v0.1` shim during P2 transition. |
| **`v0.1+telemetry`** | Phase 1 | Opt-in via `"telemetry": true`; reply header accepts 3 tokens (legacy) or 7 tokens (`<id> <score> <bytes> <t_render_us> <t_readback_us> <t_convert_us> <t_ipc_send_us>\n`). Startup metadata written to `--out-dir/env_<id>.json`. | Same as `v0.1` | Phase 1 benchmark extension only. |
| **`v0.2`** | Phase 2 | `uint32_le payload_len` + UTF-8 JSON body + optional `inline_planes[]` raw bytes | `RELAY_AUTH_TOKEN` env var (NEVER `argv`) | Active during Phases 2–3; adds `hello`/`hello_ack`, `surface_init`, `slot_release`. |
| **`v1.0`** | Phase 4A | Same binary framing as `v0.2` (frozen) + formal JSON Schemas + semantic versioning (`MAJOR.MINOR.PATCH`) | `RELAY_AUTH_TOKEN` env var | **Final** *(ADR-025)*, by the user's decision, after a third engine, Unity, had run with it over the CPU path and with its GPU messages `[HW: RTX 3060 Ti]`. Agents MUST NOT change what an adapter for 1.0 relies on; optional additions need a minor version. Phase 5 adds `handoff_*` messages as `v1.1`. |

**Authority:** [`docs/protocol-v1.0.md`](protocol-v1.0.md) is normative for adapters, and the JSON Schemas in `schemas/protocol-v1.0/` for the fields of every message, the manifest and the portal graph. This section holds the rules for agents who change the host. If they disagree, find out which is right and fix all of them.

- **Versions *(ADR-025)*:** `hello.protocol_version` states the **minimum** that an adapter needs. Optional features are offered as capabilities whatever version is announced; the host uses only what it knows, MUST ignore the rest (unknown capabilities, fields, and entries of `transports`, `sync_kinds`, `depth_formats`, `oblique_clip`, `platforms`; a wrong type is still `2004`), and confirms what it uses in `selected_transport`, `selected_sync_kind` and `selected_features`. An adapter MUST NOT use an optional feature that is not confirmed. `origin`, `colorspace` and `control_mode` have one value that describes every picture, so an unknown one is refused with `2004`; a minor version MUST NOT add values to them, but a new capability. A minor version MUST only add optional fields, messages, capabilities or codes; both sides MUST ignore unknown fields at every level; an adapter MUST ignore unknown message types. So no object in the schemas of messages and of `adapter.json` may have `additionalProperties: false`; only the graph file, which no adapter reads, is closed. The host accepts exactly `0.2.<patch>` and `1.0.<patch>`; a host of a later `1.x` MUST also accept every lower `1.y`.
- **Schema lock:** `schemas/protocol-v1.0/lock.json` holds a digest per schema and version, without descriptions. Agents MUST NOT edit an entry of a version that is already recorded. To change a rule, raise `PROTOCOL_VERSION_V10` and run `tools/lock_schemas.py`.
- **Faults of an adapter:** Whatever an adapter sends MUST end in bounded time with a `ProtocolError` and a documented code, and the host sends that code in an `error` message before it closes the connection. It MUST NOT surface as another exception (`tests/test_phase4a_protocol.py`, fixed seeds).

### 3.2 Exact Framing Rules (`v0.2` & `v1.0`)

```text
+---------------------------+----------------------------------+-------------------------------------+
| uint32_le  payload_len    | UTF-8 JSON bytes (payload_len B) | Optional raw inline_planes[] bytes  |
+---------------------------+----------------------------------+-------------------------------------+
  4 bytes, little-endian      payload_len <= MAX_CONTROL_MSG     sum(byte_len) <= MAX_INLINE_BYTES
```

1. **`MAX_CONTROL_MSG = 1,048,576` (1 MiB):** Receivers MUST check `payload_len` BEFORE allocating buffers. If `payload_len == 0` or `payload_len > MAX_CONTROL_MSG`, emit `ERR_FRAME_TOO_LARGE` (`1003`) and close the connection. JSON that is not one object in UTF-8, has `NaN` or `Infinity`, or nests or counts too far for the parser gets `2004`.
2. **`inline_planes[]` (pixels with `--transport cpu`; depth on every transport without a shared plane):** When `frame_resp` carries raw pixel/depth planes inline, the JSON body MUST include:
   ```json
   "inline_planes": [
     {"plane": "color", "format": "RGB8", "byte_len": 691200},
     {"plane": "depth", "format": "R32_SFLOAT", "byte_len": 921600}
   ]
   ```
   The raw binary bytes MUST immediately follow the JSON body in the exact order listed in `inline_planes[]`, with zero padding between planes.
3. **`MAX_INLINE_BYTES = 67,108,864` (64 MiB):** Total `sum(p.byte_len for p in inline_planes)` MUST NOT exceed `MAX_INLINE_BYTES`. Reject violations with `ERR_FRAME_TOO_LARGE`.
4. **Single-Writer Lock:** Every sender (host and adapter) MUST serialize writes to its control socket under a single-writer lock so a JSON header and its trailing `inline_planes[]` bytes are NEVER interleaved with `heartbeat`, `error`, or other control frames.
5. **Auth Secret Rule:** In `v0.2+`, the per-session random token (`secrets.token_hex(12)` or stronger) MUST be passed to child processes via the **`RELAY_AUTH_TOKEN`** environment variable. Agents MUST NOT pass auth tokens on the command line (`argv`) in `v0.2+`.
6. **Loopback Binding:** In `v0.1–v1.0`, listeners MUST bind strictly to `127.0.0.1` (Windows) or a user-private `AF_UNIX` socket path (Linux; not built, the host uses TCP loopback there too). Non-loopback/LAN connections are forbidden until Phase 6.4 with mTLS.

### 3.3 OS Handle Transfer Rules

| Platform | Control / Handle Channel | Handle Transfer Mechanism | Mandatory Cleanup & Forbidden Patterns |
| :--- | :--- | :--- | :--- |
| **Windows** | TCP loopback `127.0.0.1:0` (or Named Pipe) | Host calls `OpenProcess(PROCESS_DUP_HANDLE, False, child_pid)` + `DuplicateHandle()` into child process (or restricted-DACL named NT handle), sending duplicated handle value (hex string) in `SharedSurfaceDesc`. | **BOTH** host and adapter MUST call `CloseHandle()` on their own NT handle copy **after** GPU API import completes. **MUST NOT** pass `DUPLICATE_CLOSE_SOURCE` (prematurely invalidates source handle). |
| **Linux** *(channel code only, no session uses it yet)* | **`AF_UNIX` domain socket** (as control plane or dedicated handle-setup sideband) | Pass kernel FDs via `sendmsg`/`recvmsg` ancillary data (`SCM_RIGHTS`). `SharedSurfaceDesc.slots[i].fd_index` indexes into the received FD array. | **MUST NOT** attempt FD passing over TCP loopback (impossible on Linux). Receiver MUST `close()` every received FD after GPU import completes. |

### 3.4 Message Catalog (`v0.2` / `v1.0`)

| `type` | Direction | Required Fields | Semantics |
| :--- | :--- | :--- | :--- |
| `hello` | Adapter → Host | `protocol_version`, `adapter_id`, `token`, `pid`, `engine: {name, version}`, `capabilities`, `theme?`, `scene_variant?` | Auth + capability advertisement. Reject duplicate `adapter_id` (`ERR_DUPLICATE_ID`). |
| `hello_ack` | Host → Adapter | `protocol_version`, `accepted`, `selected_transport`, `selected_features`, `projection?: {near_m, far_m}`, `error_code?` | Version check + negotiated common denominator. `projection` is present if the session uses depth or sets the planes; the adapter MUST then give it to its camera. |
| `surface_init` | Host → Adapter | `surface_id`, `plane`, `transport`, `slots[]`, `sync_kind`, `sync` and the rest of `SharedSurfaceDesc` | One host-allocated ring of GPU textures. Comes after `hello_ack` if a GPU transport was selected. With `selected_features.depth_shared` a second one for `plane: "depth"` follows after the first `surface_ack` *(ADR-027)*. There is no `configure_portal`: adapters do not learn where doorways are *(ADR-025)*. |
| `surface_ack` | Adapter → Host | `surface_id`, `ok`, `error?` | Acknowledges import (and handle close) of a `surface_init` ring; `ok=false` triggers `auto` CPU fallback or `gpu` strict error; for a depth ring it always means inline depth *(ADR-027)*. |
| `surface_teardown` | Host → Adapter | `surface_id`, `reason?` | Directs adapter to release imported GPU ring resources cleanly (e.g., on fallback, quarantine, or shutdown). |
| `frame_req` | Host → Adapter | `frame_id`, `sim_time_s`, `dt_s`, `active`, `skip_render`, `camera`, `oblique_clip_plane?`, `surface_id?`, `surface_slot?`, `request_depth?`, `depth_surface_id?`, `telemetry?`, `debug_barcode?` | Tick simulation always; render view unless `skip_render == true`. `camera` has `x`, `y`, `z`, `yaw`, `pitch`, and since ADR-024 also `rot_quat`, `vel`, `ang_vel` (world space) and `fov_v_deg`. An adapter may ignore the new fields except that it SHOULD use `fov_v_deg` (`60` if absent). |
| `frame_resp` | Adapter → Host | `frame_id`, `status`, `surface_id?`, `surface_slot?`, `depth_surface_id?`, `fence_value?`, `hud_kv`, `events[]`, `telemetry?`, `inline_planes?`, `projection?` | Commits GPU slot (ONLY after GPU submit + flush!) OR delivers inline CPU planes. An inline `depth` plane may accompany either, or `depth_surface_id` says that the slot has this frame's depth; `projection` then reports the camera's real planes. |
| `slot_release` | Host → Adapter | `surface_id`, `slot`, `release_fence_value` | Sent immediately after compositor GPU submit; permits GPU-side reuse of slot. |
| `heartbeat` / `heartbeat_ack` | Bidirectional | `seq`, `monotonic_ms` | Whoever gets a `heartbeat` MUST answer with the same `seq`. The host sends none in `v1.0` and answers while it waits for a reply. |
| `shutdown` | Host → Adapter | `reason` | Clean teardown prior to EOF / Job Object termination. |
| `error` | Bidirectional | `code`, `fatal`, `detail`, `frame_id?` | Structured error reporting. |

#### Capability Object Schema (`hello.capabilities`)

Adapters declare **composable capability traits** — NOT hardcoded `engine_type` enums. The host's `relay/transport/registry.py` and `relay/compositor/registry.py` match these traits dynamically without engine-name conditionals (`INV-02`).

```json
{
  "transports": ["gpu_win32_nt", "cpu_rgb8_tcp"],
  "sync_kinds": ["d3d12_fence"],
  "depth_plane": true,
  "depth_formats": ["R32_SFLOAT"],
  "depth_shared": true,
  "oblique_clip": ["matrix", "clip_plane"],
  "origin": "top_left",
  "colorspace": "srgb_encoded_unorm",
  "control_mode": "host_locomotion",
  "platforms": ["windows", "linux"],
  "native_control_handoff": false,
  "rigid_body_transfer": false,
  "audio_stream": false,
  "multi_portal": false,
  "max_resolution": [1920, 1080]
}
```

- **`control_mode`:** MUST be `"host_locomotion"` or `"native_handoff"` (reserved; the 1.0 host repeats it without any handoff, so Phase 5 MUST offer and confirm handoff with a new capability). Legacy boolean `native_control_handoff` is retained for compatibility and MUST equal `(control_mode == "native_handoff")`.
- **`depth_shared` *(ADR-027)*:** optional, default `false`. The adapter can write depth into a shared texture on `gpu_win32_nt`. The host confirms it in `selected_features` only if the session wants depth, `depth_plane` and `R32_SFLOAT` are offered too, that transport was selected, and the host could make the ring. `hello` MAY say `false` where the manifest says `true`, with the reason in `depth_shared_reason`.
- **`platforms`:** Non-empty subset of `["windows", "linux"]` declaring which OSes the adapter builds/runs on.

### 3.5 Error Code Ranges & Timeout Hierarchy

The constants in `relay/transport/framing.py` are the only list in code; `docs/protocol-v1.0.md` and `relay_interop.h` repeat them, and tests compare all three.

| Range | Category | Codes | In use in `v1.0` |
| :--- | :--- | :--- | :--- |
| `1000–1999` | Auth / Framing | `1001 ERR_BAD_TOKEN`, `1002 ERR_VERSION_MISMATCH`, `1003 ERR_FRAME_TOO_LARGE`, `1004 ERR_DUPLICATE_ID` | all |
| `2000–2999` | Graphics / Interop | `2001 ERR_ADAPTER_MISMATCH`, `2002 ERR_HANDLE_IMPORT`, `2003 ERR_GPU_DEVICE_LOST`, `2004 ERR_FORMAT_UNSUPPORTED` | all; `2003` only from adapters |
| `3000–3999` | Geometry | `3001 ERR_INVALID_PORTAL`, `3002 ERR_CLIP_DEGENERATE` | reserved |
| `4000–4999` | Lifecycle | `4001 ERR_CONNECT_TIMEOUT`, `4002 ERR_FRAME_TIMEOUT`, `4003 ERR_HEARTBEAT_LOST` | `4001`, `4002`; `4003` reserved |
| `5000–5999` | Handoff (Phase 5) | `5001 ERR_HANDOFF_NACK`, `5002 ERR_RESERVATION_EXPIRED`, `5003 ERR_INPUT_EPOCH_STALE` | inside `handoff.py` only, not on the wire |

**Mandatory Timeouts:**
- `connect_timeout_ms = 25,000` (with `proc.poll()` fail-fast in `accept()` loop)
- `handshake_timeout_ms = 5,000`
- `frame_timeout_ms = 2,000` for a world on the GPU (`DEFAULT_FRAME_TIMEOUT_MS`, also its cap, ADR-017) / `10,000` for inline planes, in every mode
- `shutdown`: an adapter that still runs after `1,000` is terminated
- No heartbeat timeout in `v1.0` *(ADR-025)*: the end of the process or the connection and the frame timeout find a lost adapter.

### 3.6 Modular Host Boundaries, Drop-In `adapter.json` & CI Discovery *(ADR-015)*

#### 3.6.1 Normative `relay/` Package Boundaries (Starting Phase 2 / W2.1)

Starting in **Phase 2 (W2.1)**, monolithic `relay.py` MUST be decomposed into the modular `relay/` package while preserving root [`relay.py`](../relay.py) as a **100%-compatible thin CLI/import facade**:

- **Root facade invariant:** `Player`, `mask`, `facade`, `Session`, `W`, `H`, `U`, `V`, `HALF`, and `BENCH_COLUMNS` (the columns for the worlds of `adapters.json`; `bench_columns(world_ids)` for others) MUST remain importable directly from `relay.py`.
- **Subpackage boundaries:**

| Package / Module | Phase | Required Responsibility | Hard Boundary Rule |
| :--- | :---: | :--- | :--- |
| `relay/transport/framing.py`, `cpu_tcp.py`, `gpu_win32.py`, `gpu_linux.py`, `registry.py` | P2 | `uint32_le` framing, inline CPU RGB/R32F plane reader, Win32 NT handle & Linux `AF_UNIX` `SCM_RIGHTS` backends, trait-based transport registry | `registry.py` MUST negotiate solely on `hello.capabilities` / `adapter.json` traits; zero engine-name branches |
| `relay/compositor/cpu_rgb.py`, `gpu_compositor.py`, `registry.py` | P2 | Permanent `--transport cpu` RGB8 reference compositor (`INV-05`), wrapper around native GPU compositor (`compositor/`), trait-based compositor registry | `registry.py` selects backend solely from negotiated transport/origin/colorspace/depth traits |
| `relay/compositor/barcode_probe.py` | P2 | `BarcodeProbe`: barcode checks of shared source textures in presented sessions without a CPU wait *(ADR-021)* | Debug only: created with a presenter **and** `debug_barcode` |
| `relay/compositor/present.py` | P2 | `GlWindowPresenter`: OpenGL window whose context the compositor uses; scaling, HUD labels, swap, bounded frame queue *(ADR-021)* | Optional. Surface output MUST stay the `Session` default, and the `pygame` display path MUST stay available (`--present cpu`) |
| `relay/portal/transforms.py`, `geometry.py`, `theme.py`, `depth.py`, `oblique.py` | P2 (`geometry.py`) / P3 | Unified `PortalProjector`, rigid `SE(3)` transforms, swept crossing, planar `-z` depth linearization, corrected Lengyel oblique clip & straddle guard | Pure math / zero socket or subprocess I/O |
| `relay/session/supervision.py`, `handshake.py`, `session.py`, `worlds.py`, `handoff.py` | P2 (`supervision`, `handshake`, `session`) / P5 (`handoff`) | Process supervision (migrated from root `supervision.py`), `hello`/`hello_ack` negotiation, session loop, Phase 5 2PC handoff FSM | Zero hardcoded engine/world names or `engine_type` enums |
| `relay/controls.py` | P3 | `PlayerControls`: mouse look with capture and release, keys, HUD line *(ADR-024)* | The only module that turns window events into motion; no session or engine knowledge |
| `relay/graph.py` | P4B | Multi-world `worlds[]`/`portals[]`/`links[]` router and depth-1 `skip_render` visibility culling | Driven strictly by config graph |

- **Dependency rule:** Modules inside `relay/` MUST NOT import from `adapters/`, `sun/`, or `moon.py`.

#### 3.6.2 Drop-In Adapter Layout & `adapter.json` Schema (`adapters/<engine>/`)

Every new engine or game adapter (Unity, Unreal, moddable PC games, community adapters) MUST live in a self-contained directory `adapters/<name>/` containing a declarative `adapter.json` manifest:

```json
{
  "id": "vespera",
  "title": "VESPERA   /   UNITY",
  "platforms": ["windows"],
  "command": {
    "windows": ["{adapter_dir}/build/win64/Vespera.exe", "-batchmode", "-logFile", "-"]
  },
  "capabilities": {
    "transports": ["gpu_win32_nt", "cpu_rgb8_tcp"],
    "sync_kinds": ["d3d12_fence"],
    "depth_plane": true,
    "depth_shared": true,
    "depth_formats": ["R32_SFLOAT"],
    "oblique_clip": ["matrix"],
    "origin": "bottom_left",
    "colorspace": "srgb_encoded_unorm",
    "control_mode": "host_locomotion",
    "platforms": ["windows"]
  }
}
```

- **Required top-level fields:** `id` (unique string matching `hello.adapter_id`), `title` (HUD display string), `platforms` (at least one of `["windows", "linux"]`; unknown names are ignored), `command` (map containing command arrays for every OS listed in `platforms`; MUST NOT pass auth tokens in `argv` for `v0.2+`), and `capabilities` (composable trait object whose `platforms` MUST match top-level `platforms`).
- **The Unity adapter *(ADR-028)*:** `adapters/unity/Assets/Relay/Core` MUST NOT use `UnityEngine`: `tests/test_phase4a_unity.py` runs it without Unity on both CI systems. A change to a colour, matrix or depth formula in a shader MUST also be made in `tests/unity_headless/SoftwareRenderer.cs`, and a change to the static scene in `Vespera.cs` also in `vespera_world()` of `tests/analytic_scene.py`, or the picture checks judge the old scene. Results of that renderer MUST NOT be reported as results of Unity. The player MUST check colours and depth with `SelfTest` before it connects, and `AsyncGPUReadback` MUST be given the `GraphicsFormat` of the target, never a `TextureFormat`. `-VerifyUnity` MUST refuse a player whose `build/build.json` does not match the sources, and MUST measure frame times with the GPU compositor: the CPU one takes most of a frame and hides the engine.
- **The Unity adapter's GPU path *(ADR-029; verified `[HW: RTX 3060 Ti]`)*:** `native/relay_unity_interop.cpp` MUST NOT need Unity's headers, MUST link the static CRT, and MUST NOT go into git as a binary. Everything that uses the immediate context MUST run inside the plugin event. For each frame that is `Wait(release value)`, `CopyResource` of the colour and, if asked, of the metres, one `Signal`, `Flush`. `frame_resp` MUST NOT go out before the event has run, and an event that runs after the wait has ended MUST do nothing. A fence value MUST be taken before the copy and never again, also if the copy fails. The player MUST offer `gpu_win32_nt`, `d3d12_fence` and `depth_shared` only after a probe event has run, and MUST name the reason otherwise. A failed copy MUST be answered with `error` `2003` and its `frame_id`. C# and plugin share the structures of `relay_interop.h`; a change to a function MUST raise the version in both. `-VerifyUnity` MUST NOT report `PASS` if the GPU gates did not run.
- **Optional `conformance` field *(ADR-025)*:** `checks`, `platforms` (where CI can run it), `requires_file` (per platform; while it is missing the adapter counts as not built) and `requires_program` (must be on the `PATH`). Read by `tools/check_adapters.py` only, never at run time.
- **Discovery *(ADR-025)*:** A graph names a world by `adapter_id` (default `world_id`). The manifest is looked up in `adapters/*/adapter.json` next to the graph file, then in the host's folder, then in an `adapters.json` of either. `manifest_path` overrides that. Two drop-in adapters with one `id` in the same place MUST be refused. `{name}` placeholders other than `{python}`, `{adapter_dir}` and `{root}` come from `--var`.
- **Optional GPU launch fields:** `gpu_args` (per-platform map of extra CLI args inserted before `"--"` when present, else appended, for `v0.2+` sessions with `--transport gpu|auto`) and `gpu_requires_file` (per-platform map of prerequisite file paths, relative to repo root or using `{root}`/`{adapter_dir}`; when missing on disk, `gpu_args` are skipped cleanly). Both can use the placeholders of `command`. Allows adapters to select GPU rendering backends without host-side engine branches (`INV-02`).
- **Optional presentation fields** *(ADR-023)*: `name` (short name for the window title and saved pictures; default `id`), `theme` (`base`, `line`, `light`, `trim` as `[r, g, b]`: wall and frame around a doorway seen from this world; default neutral greys) and `goal` (`label`, `target`, optional `points` `[x, z]`: the HUD counts `hud_kv.score` out of `target`, and `--check` visits the points; default no counter). The host MUST NOT hold titles, colors or goals of a game.
- **Portal graph file:** `relay.py --config graph.json` runs `worlds[]` (`world_id`, `manifest_path`, optional `adapter_id`, `config` with `title`, `name`, `theme` or `goal` of the manifest and nothing else, `bounds`) and `links[]` (`link_id`, `portal_a`, `portal_b`). The app needs exactly two worlds and one link, and `v0.2+`. An optional top-level `scene_variant` is joined with `--scene-variant` and given to every world, for scenes that must make room for the doorway (`configs/doorway_90.json`) *(ADR-024)*. A world without `bounds` gets the default room (`x` from `-3` to `3 m`, `z` from `0.001` to `11 m`), and a doorway that does not fit into its room is refused. In `MultiWorldSession` a world without `bounds` is unlimited. Unknown keys in a graph file MUST be refused. Each world's adapter runs under its `world_id` (`RELAY_ADAPTER_ID`).
- **Camera height:** An adapter MUST use `camera.y`. It differs from `1.6` if a doorway is raised.
- **Conformance gate:** `tools/relay_conformance.py` MUST validate `adapter.json` schema and confirm declared traits match live `hello.capabilities`. Its `memory_growth` check renders and skips frames in windows of `150` and MUST fail only if the private memory of the adapter's process tree grows by more than `8 MB` in each of `10` windows. It passes at the first window within the limit, because a garbage-collected heap (JVM, .NET, Unity) grows until its first collection without leaking *(ADR-018)*. Its `render_on_request` check MUST fail if `telemetry.frames_drawn` does not rise by exactly one per rendered request across skipped requests and pauses; without that field it is `PARTIAL` *(ADR-022, ADR-025)*. Its `axis_markers` check runs in a process of its own with the variant `axis_markers` and 4 cameras (straight, turned right, looking up, moved and turned); in each, at least 95% of the boxes' inner pixels MUST have their colour, and the message MUST name a mirrored or upside-down picture and swapped red and blue. Without the variant or a suitable size it is `PARTIAL` *(ADR-025)*. Its `camera_rotation` check turns the camera on the spot and compares each picture with the level picture from the same spot, moved as the agreed rotation demands. It compares detail only, not brightness, leaves out pixels that are the same in all pictures, and needs no markers or variant. It MUST fail for an adapter that ignores or flips pitch or yaw, applies them in the wrong order or rolls, and only if that mistake explains the pictures clearly better than the right camera does. Everything in between is `PARTIAL`, and the message MUST name the possible causes (HUD, view model, vignette, automatic exposure, film grain, wrong field of view); so is a scene that shows too little *(ADR-024)*. Its `depth_plane` check runs for every adapter that advertises `depth_plane`, with near/far `0.1` / `40 m` and the `foreground_pillar` variant. It uses a second process and MUST start it only after the first has exited: a game may allow one instance only, and an adapter may drop a silent host. For every world it checks depth only on request, all values in `(0, far_m]`, and the agreed planes reported. With the pillar it also checks the content: in each of 4 yaw/pitch views, at least 95% of the pillar's inner pixels MUST lie within `5 mm` of the analytic planar `-z` range of their 3×3 neighbourhood, which allows for sub-pixel jitter. Without the variant, or at a size that does not show the pillar, the check passes as `PARTIAL` ("content not verified", listed in `unverified` in the report), which is not evidence of correct depth. Its `exit_clip` check runs in a third process for every adapter that advertises an `oblique_clip` mode, with the `exit_wall` variant and 5 cameras behind the doorway (straight, strafed, oblique, looking up, looking down). Each frame is judged on its own. With the plane at the doorway, no pixel may show the wall, and at least 95% of the marker, of the backdrop `35 m` away and of the sky above the horizon must stay. The backdrop finds a wrong far corner in `matrix` mode. With a plane `2 cm` behind the wall, and without a plane right after clipped and skipped frames, at least 95% of the wall must be back; with a plane `2 cm` in front of the wall it must be gone. This finds a plane about `2 cm` too far beyond the doorway, but one too far behind it only from about `12 cm`; smaller offsets pass. Colours are taken from the adapter's own images, so tone mapping is allowed. Without the variant, a suitable size or a visible sky it is `PARTIAL`. Its `shared_depth` check MUST negotiate as a session does: with the transports that the host can take, the LUID of the card that holds its textures, and the adapter's `gpu_args`. It MUST wait for each of its release signals before the next request (ADR-021). If shared depth is not negotiated, the message MUST give the real reason. It counts as not run if the adapter does not offer it or the host cannot use the offer, and as failed if the offer lacks what it needs (`depth_plane`, `R32_SFLOAT`, `gpu_win32_nt`, `d3d12_fence`). `--require-verified` makes any `PARTIAL` a failure, and with `--checks` (a list or `all`) also a named check that did not run because the feature is not advertised. *(ADR-025)* The declared traits MUST equal the live ones in both directions; only a GPU transport and its `sync_kinds` may be missing live. `capability_fallback` uses none of the optional features, and if the adapter offers the GPU here, sends a `surface_init` with null handles: `surface_ack` with `ok: false` and then inline pictures MUST follow. `rejection` refuses `hello` for its token and for its version, and the adapter MUST exit within `5 s` with a code other than 0. `disconnect` closes the connection without `shutdown`, and it MUST exit within `5 s`. `newer_host` plays a host of a later 1.x with unknown fields in `hello_ack`, `selected_features`, `projection`, `frame_req`, `camera`, `heartbeat` and `shutdown` and one unknown message type, and the adapter MUST go on. `messages` compares every message of all these processes with its JSON Schema. The scenes, cameras, colours and limits of every check MUST be described in [`sdk/adapter_template/README.md`](../sdk/adapter_template/README.md#the-checks-in-detail), and a test compares that table with the constants: an adapter author must not have to read the tool. CI runs everything through `tools/check_adapters.py`.
- **Render only on request *(ADR-022)*:** An adapter MUST draw exactly one engine frame per `frame_req` without `skip_render`, and none for skipped requests or while it waits. Frames that an engine draws before the first request are exempt. A pass that `hello_ack` asks for (depth) SHOULD be warmed up then; an engine whose loop is stopped MUST start it for that, or the work waits for the first request. An engine whose main loop draws on its own MUST have that loop stopped between requests, and MUST NOT sleep for a millisecond or more in the loop that waits for them. An adapter SHOULD report its engine's own frame counter as `telemetry.frames_drawn`, not a count of requests. An engine that stops drawing while its window is minimized MUST NOT let the user minimize it, or MUST render without the window.
- **Per-frame housekeeping:** The host drives every frame, so an engine's own main loop may never run. An adapter that renders frames itself MUST run whatever its engine normally does between frames (freeing unused states, deferred deletes, deferred resource releases) once per `frame_req`, including `skip_render` frames, preferably after the reply *(ADR-018)*.
- **Backward compatibility:** Existing v0.1 reference worlds (`sun/` and `moon.py`, referenced by root [`adapters.json`](../adapters.json)) MUST remain supported. New adapters MUST use `adapters/<name>/adapter.json`.

#### 3.6.3 Declarative CI Discovery

- Both workflows MUST run `tools/check_adapters.py` and MUST NOT name an adapter's manifest. It finds `adapters/*/adapter.json` and the entries under `conformance` in [`environments/engines.json`](../environments/engines.json) (adapters outside `adapters/`: the template, the left-handed mock, the Node.js test adapter, the reference worlds), all with every check, and filters by the manifest's `platforms`.
- An adapter for one operating system MUST run only there; a cross-platform one on both (`--scope single` is the `windows-only-engines` job, `--scope shared` the main one). An adapter that is skipped or not built MUST be reported with its reason. Every check that runs MUST be verified, and checks that an adapter names MUST run.
- Every `tests/test_*.py` MUST run in both workflows (`tests/test_phase4a_discovery.py` checks it).


---

## 4. GPU Shared-Surface & Sync Invariants

### 4.1 Ownership & Adapter Matching

1. **Host-Allocated Ring Buffer:** The Relay Host MUST allocate all shared texture rings (`SLOT_COUNT = 3`) and export handles/FDs to each producer. Producers MUST NOT allocate and export disparate native swapchains/viewports directly.
2. **One Producer Copy/Blit:** Each producer renders into its own internal render target and performs **1 VRAM-to-VRAM GPU copy/blit** into the assigned host-owned ring slot on the render thread.
   - **Format:** Source and slot MUST belong to the same DXGI typeless family (`R8G8B8A8_TYPELESS`, `_UNORM`, `_UNORM_SRGB`); producers MUST reject anything else. Godot's D3D12 driver always creates RGBA8 render targets as `R8G8B8A8_TYPELESS` *(ADR-016)*.
   - **Size:** The render target MUST be exactly the session `width`×`height` and MUST NOT depend on the OS window size (Windows can clamp a decorated window to the desktop; most likely the cause of the first 1080p failure).
   - **Godot:** Render into a `SubViewport` that the root viewport samples in every rendered frame. For each request set `UPDATE_ONCE` and `RenderingServer.render_loop_enabled = true`, and switch the loop off again in `frame_post_draw` *(ADR-022)*; `force_draw()` in `_process` MUST NOT be used, because it draws the previous tick. The copy expects the source in the `SHADER_RESOURCE` layout (enhanced barriers) or the `PIXEL_SHADER_RESOURCE` state (legacy) and MUST return it there; an unsampled `SubViewport` texture ends the frame as `RENDER_TARGET`. The producer copy MUST use the barrier model Godot uses: enhanced when `OPTIONS12.EnhancedBarriersSupported`, otherwise legacy. The two MUST NOT be mixed on one texture.
3. **Strict Adapter LUID / UUID Match:** Host MUST verify `adapter_luid` (Windows DXGI) or `device_uuid` (Linux Vulkan) matches the compositor GPU. On mismatch, emit `ERR_ADAPTER_MISMATCH` and fall back cleanly to `--transport cpu`.
4. **Contingency Policy:** `shm_staging` (PBO async readback) MUST NOT be built unless the Phase 2 Panda3D Windows GL interop spike (`GL_EXT_memory_object_win32` / `WGL_NV_DX_interop2`) fails on RTX 3060 Ti, and MUST NEVER be labeled zero-copy.

5. **Depth in the same slot *(ADR-027)*:** A world with `depth_shared` has two textures per slot: color and `R32_SFLOAT` depth.
   - **One state, one fence:** The slot machine, its generation and its fence values belong to the slot, not to a texture. One `fence_value` and one `release_fence_value` cover both textures, and `slot_release` names the color ring only. The producer MUST write both before its single signal; the host's GPU wait and release MUST name both textures.
   - **Pairing:** The host sends `depth_surface_id` with `request_depth` and the slot. Only the same id in `frame_resp` says that the slot holds the depth of this frame; otherwise the host MUST NOT sample the texture. Any other id is `2004`. An adapter MUST NOT leave values of an earlier frame in a texture that it reports.
   - **No depth wanted** (no `request_depth`, or the world is not active): the depth texture is not touched. `skip_render`: no slot, so neither is.
   - **Life:** Created after the color ring and before the first frame, never resized; another size means a new session and new rings. Quarantine keeps both textures of the slot out of use. Sealing and the teardown of the color ring end the depth ring without a message of its own; `surface_teardown` with the depth ring's id ends only that ring.
   - **Handles:** As in section 3.3: each side closes each of its handles exactly once, also if an import fails.
   - **Fallback:** If the depth ring cannot be made, handed over or imported, or the adapter later answers with inline depth, the world MUST go on with inline depth and shared color, also with `--transport gpu`, and the host MUST print why. `last_metrics["depth_transport"]` is `shared`, `inline` or empty. Verification of shared depth MUST fail on a fallback.
   - **Version of a native producer:** An adapter MUST NOT offer `depth_shared` if its native part is too old for it. The Godot world needs version 2 of its extension (`kInteropVersion`, `MIN_DEPTH_INTEROP_VERSION`). A change to what the script calls MUST raise both.
   - **No readback:** Normal play MUST NOT read the shared depth back (`Session.capture_depth` is for verification). `aperture_px` comes from an occlusion query. A presented frame does not wait for it: until the count is there, `aperture_px` is the doorway's without objects in front of it and `aperture_exact` is `False`. Visibility culling MUST NOT depend on the exact count.

### 4.2 `SharedSurfaceDesc` Exact Schema

```json
{
  "type": "surface_init",
  "surface_id": "sun_color",
  "plane": "color",
  "transport": "gpu_win32_nt",
  "adapter_luid": "0x00000000_0x00014a3c",
  "device_uuid": null,
  "width": 1920,
  "height": 1080,
  "format": "R8G8B8A8_UNORM",
  "colorspace": "srgb_encoded_unorm",
  "origin": "top_left",
  "handoff_layout": "GENERAL",
  "allocation_size_bytes": 8388608,
  "dedicated_allocation": true,
  "slot_count": 3,
  "slots": [
    {"slot": 0, "handle": "0x000003A4", "stride_bytes": 7680, "offset_bytes": 0, "drm_modifier": null},
    {"slot": 1, "handle": "0x000003A8", "stride_bytes": 7680, "offset_bytes": 0, "drm_modifier": null},
    {"slot": 2, "handle": "0x000003AC", "stride_bytes": 7680, "offset_bytes": 0, "drm_modifier": null}
  ],
  "sync_kind": "d3d12_fence",
  "sync": {"fence_handle": "0x000003B0"}
}
```

- **Required fields (all planes):** `allocation_size_bytes`, `dedicated_allocation`, `stride_bytes`, `offset_bytes`, `drm_modifier`, `sync_kind`, `handoff_layout`, `origin`, `colorspace`.
- **Linux DMA-BUF / Vulkan FD variant:** `transport: "gpu_linux_dmabuf"`, `device_uuid` populated, `slots[i].handle` replaced by `slots[i].fd_index` referencing the `SCM_RIGHTS` FD array, `drm_modifier` populated from exporter.
- **Depth ring (`plane == "depth"`) *(ADR-027)*:** the same message with
  ```json
  "surface_id": "sun_depth",
  "plane": "depth",
  "color_surface_id": "sun_color",
  "format": "R32_SFLOAT",
  "colorspace": "none",
  "sync": {}
  ```
  - It adds one texture to each slot of the color ring `color_surface_id`. Size, `slot_count`, `origin` and adapter MUST be equal, and it MUST NOT have a fence handle.
  - It holds linear planar `-z` in metres (section 5.4), so it has no `depth_range`, `reversed_z`, `infinite_far`, `near_m` or `far_m`. Near and far are in `hello_ack.projection` and in each `frame_resp.projection`.

### 4.3 Supported `sync_kind` Modes

| `sync_kind` | Platforms / APIs | Mechanism |
| :--- | :--- | :--- |
| **`d3d12_fence`** / **`timeline_fence`** | D3D12, Vulkan native; Windows OpenGL via `GL_HANDLE_TYPE_D3D12_FENCE_EXT` + `GL_D3D12_FENCE_VALUE_EXT` | Single monotonic `uint64` counter across the 3-slot ring (`write_done = F_write`, `release_fence_value = F_read`). |
| **`binary_semaphore_pair`** | Linux OpenGL (`GL_EXT_semaphore_fd`) and any GL driver lacking D3D12 fence interop | Per-slot binary semaphore pair: `write_done[slot]` + `read_done[slot]`. *(Required because standard `GL_EXT_semaphore` CANNOT import Vulkan timeline semaphores.)* |

*(Note: `IDXGIKeyedMutex` is permitted ONLY in a throwaway D3D11 spike with a bounded `100 ms` timeout; never in production rings.)*

### 4.4 Strict Ordering, Queue Handoff & TDR-Safe Watchdog

1. **Submit-Before-Commit Invariant:** The producer MUST execute `vkQueueSubmit` / `ExecuteCommandLists + Signal` / `glSignalSemaphoreEXT + glFlush` **BEFORE** sending `frame_resp`/`frame_commit` on the control socket.
   - **Godot 4 Trap:** `RenderingServer.frame_post_draw` is **CPU post-submit, NOT GPU-complete**. Godot adapters MUST synchronize explicitly through `RenderingDevice` on the render thread.
2. **Queue-Family & Layout Handoff:** Vulkan producers and consumers MUST execute explicit `VK_QUEUE_FAMILY_EXTERNAL` release/acquire barriers transitioning to/from the exact `handoff_layout` (`GENERAL` or `SHADER_READ_ONLY_OPTIMAL`) matched in OpenGL `dstLayouts`/`srcLayouts`.
3. **Immediate Non-Stalling `slot_release`:** The host MUST signal `F_read` (or `read_done[N]`) and send `slot_release(surface_id, slot=N, release_fence_value=F_read)` **IMMEDIATELY after** submitting the compositor command buffer. Host MUST NOT CPU-wait for compositor completion before sending `slot_release`; producer waits GPU-side.
4. **Bounded Host Watchdog & Slot Quarantine (Windows TDR Prevention):**
   - Before queuing a compositor GPU wait on a producer's fence/semaphore, the host MUST verify readiness within a bounded watchdog (`frame_timeout_ms`).
   - Host MUST **NEVER** submit an unbounded GPU wait on a potentially dead producer (prevents Windows TDR / `DXGI_ERROR_DEVICE_REMOVED`).
   - **Expiry semantics *(ADR-017)*:** `frame_timeout_ms` is **one budget per frame**, started at dispatch and shared by a peer's reply and its fence.
     - Elapsed time alone MUST NOT seal a peer: the host itself may be late (descheduled, or blocked on another peer's fence). After the deadline the host MUST read the peer's socket without blocking and process any complete reply, then sample the fence once more. A delivered reply with a complete fence MUST be accepted. A reply already part-way through the socket gets at most `100 ms` to finish; after that the host only reads what the socket already holds, so a reply completed while the host was stalled is still accepted.
     - A peer with no reply, or whose fence is still incomplete at that sample, MUST be sealed. The host's receive phase therefore blocks for at most `frame_timeout_ms + 100 ms` per frame, plus a fixed number of non-blocking reads, whatever the number of GPU peers (excluding OS scheduling delays, socket sends and inline CPU peers).
     - Producer death MUST be detected by socket EOF or process exit, including while polling its fence (every `50 ms`), and MUST NOT wait for the budget to run out: a killed producer's fence may never signal. This applies on frames that skip the peer (`skip_render`) too: a dead GPU peer is sealed and MUST NOT end the session.
     - Timeout messages MUST name the peer, the phase (`no reply`, `reply incomplete`, `fence not complete`) and the milliseconds since dispatch.
   - On timeout or producer disconnect: host MUST **NEVER** reuse the in-flight slot. Transition slot to `QUARANTINED`, transition peer to `FAULTED` / `SEALED_FALLBACK`, drop any late replies where `frame_id < current_frame_id`, and tear down the peer's ring cleanly.
   - A sealed peer's process is expected to exit. Host liveness checks MUST skip quarantined peers, and MUST still detect the death of any other peer.
5. **Release Check & GPU Completion *(ADR-021)*:** Without a readback nothing makes the CPU wait for the GPU, so the host MUST do it explicitly. The first rule applies to **every** session with a GPU peer, the others to presented sessions:
   - **Release before the next request (every GPU session, presented or surface output):** before sending a `frame_req`, the host MUST check, within `frame_timeout_ms`, that the GPU has executed its last release signal. Host and producer share one timeline; a late, lower release signal would move the fence backwards. If the check fails, the peer is sealed. `slot_release` itself is still sent without waiting (rule 3). The wait is reported as `release_wait_ms`, not as part of `dispatch_ms`.
   - **Frames in flight:** at most one unfinished frame may remain when `present()` returns. Every GPU wait MUST have a limit.
   - **Teardown:** the host MUST drain the presenter (bounded) before deleting imported textures or semaphores, and the window MUST outlive the session.
   - **Context:** every entry into the compositor or presenter MUST make the window's context current; creating or releasing any other OpenGL context changes it.
   - **Fallback:** if no OpenGL window can be created, `--present auto` MUST fall back to the CPU display path with a message, and `--present gpu` MUST fail. If the window opens but the shader compositor fails in it, `--compositor auto` MUST fall back to the CPU compositor and display path with one message; `--compositor gpu` and `--present gpu` MUST fail. Without a window of its own, `--compositor auto` MUST also name the reason when it uses the CPU compositor.
   - **Defaults *(ADR-030)*:** Playing with `relay.py` uses `--compositor auto`. `--check`, `--bench` and `--barcode-sweep` MUST keep `cpu` unless asked, so results stay comparable. `--transport gpu` means `gpu` in every mode, and an explicit `--compositor` always wins. `run-local-windows.ps1` MUST follow the same rule for `-Play`. `Session(compositor=...)` stays `cpu` by default.

#### Ring Slot State Transition Table

| From State | Event / Trigger | Action | Next State |
| :--- | :--- | :--- | :--- |
| `FREE` | Host dispatches `frame_req(frame_id, slot=N)` | Mark slot `N` owned by producer for `frame_id` | `WRITING` |
| `WRITING` | Producer sends `frame_resp` after GPU submit + flush | Watchdog verifies bounded fence readiness | `READY` |
| `READY` | Watchdog passes | Acquire `VK_QUEUE_FAMILY_EXTERNAL` / layout; submit compositor read | `READING` |
| `READING` | Compositor command buffer submitted | Signal `F_read` / `read_done[N]`; immediately send `slot_release` | `FREE` |
| `WRITING` | No reply or incomplete fence when `frame_timeout_ms` ends, or socket EOF/error/process exit | Do NOT queue GPU wait; do NOT reuse slot `N` | `QUARANTINED` |
| `QUARANTINED` | Cleanup handler runs | Tear down peer ring; transition peer to `SEALED_FALLBACK` | `FAULTED` |

### 4.5 Locked Color Contract & Same-Backend Parity Gate

- **Locked Color Contract:** Post-tonemap, sRGB-encoded `u8` stored in **`R8G8B8A8_UNORM`** (`colorspace: "srgb_encoded_unorm"`).
- **Orientation:** Compositor shader handles vertical flip (`v = 1.0 - v` when `origin == "bottom_left"`), eliminating CPU `data[::-1]`.
- **Same-Backend Pixel-Diff Parity Gate (`tests/diff_frames.py`):** Comparing `--transport gpu` vs `--transport cpu` MUST be executed on the **exact same engine rendering backend** (e.g., Godot `forward_plus` vs `forward_plus`; Panda3D `pandagl` vs `pandagl`) and MUST satisfy:
  - **MAE ≤ `1.5 / 255`**
  - **p99 ≤ `6.0 / 255`**
  - **SSIM ≥ `0.995`**
  *(Any visual delta between Godot `gl_compatibility` and `forward_plus` MUST be documented separately, never conflated with interop bugs.)*
- **Hardware Gate Validity:** The host keeps compositing after a GPU fallback, so metrics alone can look healthy with one adapter rendering nothing. Every dual-GPU gate MUST fail unless both peers are still `ACTIVE` in `Session.peer_states` after its measured frames (kill gate: both before the kill, the survivor after it) *(ADR-016)*. The Step 2A gates MUST apply the same checks. They compare one GPU peer against the CPU path, so every other adapter MUST run without its `gpu_args` (CPU reference included) and a GPU gate MUST fail if one negotiates anything but `cpu_rgb8_tcp`, even when its interop library is built *(ADR-017)*. The 10k-frame soak MUST measure the host and every adapter, each adapter as the whole process tree below the pid Relay spawned (that pid can be a launcher). It MUST fail if an observed process has exited (0 handles or gone), if handles grow by more than `16`, private memory by more than `64 MB` or dedicated VRAM by `16 MB` or more, and if any of these cannot be measured (a failed or incomplete VRAM reading is retried for about one second first). Growth, of handles too, is the highest later sample minus the first after warmup. If only the handle limit is exceeded, the gate MUST run one more block of as many frames in the same session, and MUST pass only if no process rises more than `16` above its count at the start of that block at any sample and all other limits hold over both blocks; it MUST report the step. There is at most one such block. The breakdown of handles by object type is diagnostic and MUST NOT decide a gate. The `64 MB` limit suits the current adapters; it MUST be revisited when a garbage-collected engine is added, because its heap can grow by more without leaking (done for Unity: the limit stays, ADR-029). The kill gate MUST terminate the adapter's whole process tree and time the recovery up to the frame in which the peer is sealed *(ADR-018)*. GPU benchmarks MUST be compared with `--transport cpu` on the same engine backends, compositor and resolution; a multiple of an older baseline MUST only be given at that baseline's resolution *(ADR-018)*. A benchmark MUST state where its frames end. *Presented* means after the swap **and** a GPU fence behind it, because a swap that returns is not a finished frame; it is not the time the picture appears on the screen. *Composited* ends when the session returns the surface. The two MUST NOT be mixed in one comparison. Gates of a presented session MUST compare the window's picture with the surface output, MUST fail if a presented frame made a counted readback or was not presented, and MUST fail, not fall back, without an OpenGL window *(ADR-021)*. A presented benchmark MUST report the swap interval that the driver reports and MUST fail unless it is `0`. The barcode gate that reads each source back in its own frame makes the CPU wait, which can hide a missing fence, so both runners MUST also run a barcode sweep in a presented session without that wait: `relay/compositor/barcode_probe.py` queues the barcode cells of every shared source texture before and after the compositor's sampling, ahead of the release signal, into a buffer with a fence, and reads the buffer in a later frame once the fence has signalled (polled with timeout `0`). Exactly one good result per peer and `frame_id` is required; a missing one fails the gate. The probe MUST NOT exist in normal sessions *(ADR-021)*. Both runners MUST turn off QuickEdit in their Windows console while they run and restore the previous mode afterwards, because a selection blocks the next `print` until it ends (the likely, unproven cause of a stall in the Step 2B run on `04e5a01`). Soak and benchmark gates MUST report the maximum frame time, the number of frames over `100 ms` and the slowest frames in both `report.json` and `report.md`, also when the gate ends early *(ADR-017)*.

---

## 5. Portal Math, Depth Occlusion & Oblique Clipping Exact Formulas

### 5.1 Rigid `SE(3)` Upright Doorway Transform (`s = 1.0` in Phase 3)

- **Scope:** Phase 3 implements **rigid `SE(3)` upright doorways** (`scale_factor = 1.0`, arbitrary world position + yaw rotation, camera pitch supported, roll locked `0°` on upright links). Scaled (`s != 1.0`) and tilted/rolled portals are **strictly gated to Phase 6.5** (where velocity, `near_m`, `far_m`, and `clip_bias` MUST all scale by `s_{A→B}`).
- **String-ID Addressing:** From Phase 3 onward, integer `side` (`0`/`1`) is retired in favor of string IDs (`world_id`, `portal_id`, `link_id`). Host state MUST be keyed by `world_id`, and one `PortalLink` with two `PortalFrame`s MUST describe a doorway in two-world and multi-world sessions alike. Only a compatibility layer still accepts numbers (`Player.side`, lookups in `WorldMap`, the `side` metric and CSV column); new code MUST NOT use it, and no `v0.2+` message carries a side *(ADR-023)*.
- **One size per link:** Both ends of a link MUST have the same opening (`s = 1.0`); others are rejected.
- **Portal Local Frame (`T_{W → P}`):** Right-handed frame with origin at aperture bottom-center, `+X` right, `+Y` up, `+Z` outward normal pointing into the room where the player stands.
- **Pair Transform (`A → B`):**
  ```text
  R_y(pi) = diag(-1, 1, -1, 1)
  T_AtoB  = T_{P_B -> W_B} * R_y(pi) * T_{W_A -> P_A}
  ```
  - **Camera / Player Pose:** `T_{W_B -> cam_B} = T_AtoB * T_{W_A -> cam_A}`
  - **Linear Velocity:** `v_B = R_{AtoB} * v_A`
  - **Angular Velocity:** `omega_B = R_{AtoB} * omega_A`
- **Swept Crossing & Hysteresis:**
  - Test 3D swept segment / capsule (`player_radius_m`) in portal-local space for strict sign change `d_prev > 0 && d_next <= 0` inside aperture width/height; slide smoothly along jambs/lintel when outside aperture.
  - Apply `0.05 m` exit hysteresis after crossing to prevent seam bounce / double-crossing. It is a distance, not a timer or a lock: a crossing ends at least `0.05 m` in front of the exit doorway, and the way back is open at once. That also holds where another wall or the room's bounds push the player back. It MUST stay larger than the straddle distance (Section 5.3) up to an aspect ratio of `21:9`, so that clipping is on in the first frame after a crossing. Wider images have a larger straddle distance (`0.059 m` at `32:9`, `near_m = 0.025`): there clipping can stay off until the player is that far from the doorway.
  - Every session MUST move players with `move_through_doorways()`: the whole step is swept, at most one doorway is crossed per step, and the rest of the step continues in the other world. The wall around a doorway fills its plane, so the room is the `+Z` side. `RoomBounds` limits each world; the default is `x` in `[-3, 3]`, `z` in `[0.001, 11]` for a two-world session and none in a graph.
  - The player's height is the eye (`1.6 m`): it MUST stay `player_radius_m` below the lintel. Steps and thresholds do not block *(ADR-023)*.
  - Unify `mask()` and `facade()` into a single `PortalProjector` sharing exact aperture vertices. `DoorView` (the camera in the doorway's frame, with the doorway's size) MUST be the only source of the CPU masks, the pixel count, the hit depth and the shader's uniforms.

### 5.2 Exact Lengyel Oblique Near-Plane Clipping Formulas

Let `C = (nx, ny, nz, d)` be the **view-space** exit portal plane facing *into* the destination world (`C · P_view >= 0` is visible), biased by `clip_bias = -0.005 m` into destination space to prevent seam z-fighting.

Compute clip-space plane `C' = (M^{-1})^T · C`. Let `M_3 = (0, 0, -1, 0)` (fourth row of RH `-Z`-forward perspective projection `M`).

> **CRITICAL INVARIANT:** The numerator of `M_2'` MUST use **view-space `C`** (NOT clip-space `C'`!), because `M_2'` multiplies view-space `P_view`. The denominator uses `C' · Q_clip` (`== C · Q_view`).

| API / Depth Convention | Far Corner `Q_clip` | Replacement Third Row `M_2'` | Verification (`C·P=0` / `Q_view`) |
| :--- | :--- | :--- | :--- |
| **OpenGL `[-1, 1]`** | `(sgn(C'_x), sgn(C'_y), +1, 1)` | **`C * (2 / (C' · Q_clip)) - M_3`** | `z_ndc = -1` / `+1` |
| **Vulkan / D3D `[0, 1]` standard** | `(sgn(C'_x), sgn(C'_y), +1, 1)` | **`C * (1 / (C' · Q_clip))`** | `z_ndc = 0` / `+1` |
| **Vulkan / D3D `[1, 0]` reversed-Z** | `(sgn(C'_x), sgn(C'_y),  0, 1)` | **`M_3 - C * (1 / (C' · Q_clip))`** | `z_ndc = +1` / `0` |

- **Bias direction:** the plane lies `5 mm` on the **camera's** side of the doorway plane, so the threshold itself stays visible.
- **Who does what *(ADR-020)*:** With `exit_clip` (`relay.py --exit-clip`, off by default, `v0.2+`) the host computes `C` per frame from the exit doorway and the virtual camera (`relay/portal/oblique.py: exit_clip_plane`) and sends it as `frame_req.oblique_clip_plane`, in Relay view space (RH, `-Z` forward, metres). It does so in `Session` and `MultiWorldSession`, and only for a world that is rendered, not active, and advertises at least one `oblique_clip` mode. A world without a mode works unclipped; the host says so once. The host also sends `hello_ack.projection`, because the straddle guard depends on `near_m`.
- **Per frame, no state:** An adapter MUST apply a plane to exactly the frame whose request carries it. A request without the field MUST be rendered unclipped, also right after clipped or skipped frames. That is what makes a crossing safe.
- **Adapter modes (`oblique_clip`):** the adapter chooses; the host does not care which.
  - `matrix`: the third-row replacement above. It also moves the far plane: a wrong far corner `Q` (sign or position) tilts that plane into the scene, and distant scenery vanishes while everything near the doorway looks right. Covers every object whatever its material. Used by the Godot world through `RenderingServer.camera_set_xr_projections` with one matrix, because `Camera3D` has no projection property; the matrix is in OpenGL convention in every Godot renderer. An engine that derives near/far distances from the matrix (in Godot: clustered omni/spot lights, directional shadow splits, fog, SSAO/SSIL) MUST be checked with those features on, or use another mode. The Godot world uses none of them.
  - `clip_plane`: a hardware clip plane, e.g. Panda3D `ClipPlaneAttrib`.
  - `shader_discard`: discard in every shader. Shown by the SDK template, and in a left-handed engine by `tests/mock_lh_adapter.py` (flip the normal's `z`).
- **Depth:** the host never sends a plane and `request_depth` in one request, so occlusion always uses unclipped depth. The depth of a request with both is unspecified.

### 5.3 Frustum-Corner Straddle Guard & Skybox Rule

1. **Exact Frustum-Corner Straddle Guard:** Disable oblique clipping on the crossing frame (and rely on recessed/extruded portal-frame lip geometry) whenever `|C' · Q_clip| < 1e-4` **OR**:
   ```text
   |distance(cam, portal_plane)| < near_m * sqrt(1 + tan^2(fov_x / 2) + tan^2(fov_y / 2))
   ```
   Agents MUST NOT substitute a naive scalar `near_m * 1.5`, which misses frustum corners piercing the portal plane during oblique approaches.
   The host applies the guard: it sends no plane on those frames, nor when nothing beyond the doorway is in view. For that long, an object within the straddle distance (about `4 cm` at `near_m = 0.025`) behind the doorway can show.
2. **Skybox Unclipped Rule:** The remote world's skybox MUST be rendered **without** the oblique clip plane (or with hardware depth clamping enabled) so the tilted far plane never clips out the sky. This holds for any background: a sky dome or box stands between the camera and the doorway, so an adapter that clips its whole scene MUST exempt it (Panda3D: `setClipPlaneOff()`). A sky that the engine draws without depth (Godot `Sky`, a clear colour) needs nothing.
3. **Test variant `exit_wall`:** adds to a world's normal scene, in canonical metres and unlit: a magenta `(255, 0, 255)` wall with centre `(0, 1.8, -0.8)` and size `(6, 3.6, 0.1)`; a yellow `(255, 255, 0)` marker just in front of the doorway with centre `(-0.9, 1.0, 0.06)` and size `(1, 1, 0.1)`; a cyan `(0, 255, 255)` backdrop far beyond it with centre `(0, 16, 35)` and size `(12, 10, 1)`; and a uniform blue `(0, 0, 255)` sky, drawn with whatever the engine normally uses for its sky. The world's own objects MUST leave at least 95% of the wall (unclipped), the marker and the backdrop (both clipped) visible from the check cameras (`CLIP_CHECK_VIEWS` in `tools/relay_conformance.py`), and MUST NOT use the four test colours in this variant. Effects that change or spread colours over the screen (bloom, vignette, fog, film grain, temporal antialiasing, motion blur) MUST be off in it; tone mapping and spatial antialiasing may stay on. Variants can be combined with `+` (`foreground_pillar+exit_wall`); an adapter echoes those it has, and the host names the missing ones.
   **Test variant `axis_markers` *(ADR-025)*:** adds three unlit boxes: red `(255, 0, 0)` with centre `(1.2, 1.6, 2.0)` and size `(0.5, 0.5, 0.5)`, green `(0, 255, 0)` with centre `(0, 2.5, 2.0)` and the same size, and blue `(0, 0, 255)` with centre `(0, 1.6, 1.5)` and size `(0.5, 0.7, 0.5)`. The same rules for visibility and effects hold from `MARKER_CHECK_VIEWS`.
4. **Variants at any doorway *(ADR-024)*:** With a variant, a two-world session also sets `RELAY_SCENE_DOORWAY` to the JSON list `[x, y, z, yaw]` of the doorway in that world. An adapter that supports it MUST place the variant's objects in the frame of that doorway (bottom centre, `+Z` into the room); without it they stand at the origin. The reference worlds, the SDK template and the LH mock support it. `clear_doorway` is a variant of the reference worlds only: it removes their own objects behind the doorway and extends the ground.

### 5.4 Portable Depth Transport, Linearization & Planar `-z` Occlusion

1. **Portable Depth Surface:** Default cross-API depth transport MUST use a host-allocated **`R32_SFLOAT` color surface** (copied/resolved from each engine's depth buffer). Raw `D32_SFLOAT`/`R32_TYPELESS` is an optional same-API optimization only. It is used on `gpu_win32_nt` if the adapter offers `depth_shared` (section 4.1, rule 5). Everywhere else depth travels as an inline `R32_SFLOAT` plane, also next to a `gpu_win32_nt` color slot. Both hold the same values, and `--transport cpu` with the inline plane stays the reference. Inline depth costs a GPU readback and `w·h·4` bytes per frame; agents MUST NOT call it zero-copy. Measured at `1920x1080` on `[HW: RTX 3060 Ti]` at `fdffaa0`, presented `p50`: shared `+0.26 ms`, inline `+13.09 ms`.
   - **Request:** The host sets `frame_req.request_depth` only for the **active** world, and only if it negotiated `depth_plane` with `R32_SFLOAT`. This also holds for `MultiWorldSession`. An adapter MUST NOT send depth otherwise, and SHOULD spend nothing on it. An adapter that needs extra passes for depth SHOULD prepare them when `hello_ack.projection` arrives, not on the first request, which is the frame of a crossing. A pair in which only one world has depth MUST work.
   - **Defaults *(ADR-026)*:** Playing with `relay.py` uses `v0.2` with occlusion. An explicit `--protocol v0.1` plays without it, and only an explicit `--occlusion` on `v0.1` is an error. `--check`, `--bench` and `--barcode-sweep` MUST keep `v0.1` without occlusion unless asked, so results stay comparable; the CSV `notes` and `barcode_report.json` name the worlds with depth switched on, or `off`. `Session(request_depth=...)` stays `False` by default: callers such as the hardware runners set it themselves.
   - **Content:** Planar camera-space `-z` in metres, in the row order of the color plane, and `far_m` where nothing was drawn. The host treats background as infinitely far.
   - **Near/far agreement (L7, ADR-019):** One range per session (`Session(near_m, far_m)`, `--near-m`/`--far-m`, or `projection` in a portal graph; default `0.025` / `200 m`), sent as `hello_ack.projection` when depth or exit clipping is requested or the range is set. On a mismatch (relative tolerance `1e-5`) the host MUST drop that world's depth, warn once and keep the world running. Without any of these, and on `v0.1`, adapters keep their own planes, so this does not change the images of the scripted modes.
   - **Test variant:** `RELAY_SCENE_VARIANT=foreground_pillar` (host: `--scene-variant`, never set by default) adds one opaque axis-aligned box to a world's normal scene: centre `(0.7, 1.3, 2.0)`, size `(0.4, 2.6, 0.4)`, canonical metres. The world's own ground and objects MUST leave at least 95% of the pillar visible from `(0, 1.6, 4.3)` in the four check views, (yaw, pitch) = `(0, 0)`, `(-0.35, 0)`, `(0.1, 0.3)` and `(0.1, -0.3)`. An adapter that has the variant echoes it as `hello.scene_variant`. The host passes the name on without interpreting it. Section 5.3 defines the second variant, `exit_wall`, which also has a distant backdrop.
2. **No OpenGL `[0, 1]` Remap Bug:** Sampled depth texture value `d` is **already in `[0, 1]`** across OpenGL (`gl_FragCoord.z`), Vulkan, and D3D. Agents MUST NOT apply `d * 0.5 + 0.5` for OpenGL!
3. **Exact Linearization Formulas (returning positive planar camera-space `-z` in meters):**
   ```glsl
   // Standard forward-Z [0, 1] (OpenGL sampled depth, D3D/VK standard):
   float z_view_std(float d, float near_m, float far_m) {
       return (near_m * far_m) / (far_m - d * (far_m - near_m));
   }

   // Reversed-Z [1, 0], finite far (reversed_z == true && infinite_far == false):
   float z_view_rev_finite(float d, float near_m, float far_m) {
       return (near_m * far_m) / (near_m + d * (far_m - near_m));
   }

   // Reversed-Z [1, 0], infinite far (reversed_z == true && infinite_far == true):
   float z_view_rev_inf(float d, float near_m) {
       return near_m / max(d, 1e-7);
   }
   ```
4. **Mandatory Planar Camera-Space `-z` Comparison:**
   - Foreground occlusion MUST compare the **local** camera's unmodified depth buffer (`z_local_m`) against the analytical portal-quad hit depth (`z_portal_hit_m`) — NEVER the remote camera's oblique-clipped depth buffer.
   - `z_portal_hit_m` MUST be **planar camera-space `-z`**, NEVER Euclidean ray length `length(hit - cam_pos)`:
     ```glsl
     float z_portal_hit_m = dot(portal_hit_world - cam_pos_world, cam_forward_unit);
     bool occluded = (z_local_m + depth_epsilon_m) < z_portal_hit_m;
     ```

---

## 6. Process Supervision & Crash Recovery Contract

1. **OS-Level Child Process Cleanup (Zero Orphans):**
   - **Windows:** Host MUST create a Win32 Job Object configured with `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` and assign every spawned adapter process to it immediately upon creation.
   - **Linux:** Host MUST spawn children with `start_new_session=True` and/or `PR_SET_PDEATHSIG(SIGTERM)` via `preexec_fn` (or C helper) and tear down via bounded `terminate(timeout=2) → kill() → wait()` on the process group.
2. **No Undrained Pipes:** Host MUST redirect child `stdout`/`stderr` to files under `--out-dir/logs/<id>.log` (or `DEVNULL`). Agents MUST NOT attach `subprocess.PIPE` without a continuously draining reader thread (prevents OS pipe buffer deadlocks).
3. **Fail-Fast Startup `accept()` Loop:** Inside the connection `accept()` loop, Host MUST use short accept poll intervals and call `proc.poll()` on all spawned children so an early adapter crash fails immediately (`< 2 s`) instead of hanging for the full `25 s` connect timeout.
4. **Non-Blocking Socket I/O (`selectors` + Raw `recv()`/`bytearray`):**
   - Host MUST use `selectors` + raw non-blocking `socket.recv()` + per-socket `bytearray` accumulation buffers (or one dedicated reader thread per adapter with explicit `recv_exact()`).
   - **FORBIDDEN:** Agents MUST **NEVER** mix `selectors` with `conn.makefile("rb")`. Python's `BufferedReader` reads ahead into userspace buffers, starving OS readiness notifications and causing deadlocks.
   - **Partial Write / Short Read Safety:** Every sender MUST loop until all bytes are written (Godot MUST use a `put_partial_data()` retry loop; never fire-and-forget `put_data()`). Every receiver MUST loop until exact `payload_len` + `inline_planes` byte counts are accumulated.
5. **Cross-Process Timing Discipline:** Agents MUST compute stage durations strictly inside each process (`time.perf_counter_ns()` in Python/Panda3D, `Time.get_ticks_usec()` in Godot). NEVER subtract raw wall-clock or monotonic timestamps across different OS processes.
6. **Runtime Crash Containment:** If an adapter disconnects, times out, or reports `ERR_GPU_DEVICE_LOST`: quarantine in-flight GPU slots (Section 4.4), mark peer `FAULTED` / `SEALED_FALLBACK`, reject stale frames, and keep the host responsive.

---

## 7. Phase 5 Two-Phase Handoff FSM Transition Table

### 7.1 Hard Handoff Invariants

1. **NO `facing portal` Guard:** `APPROACHING` MUST trigger on proximity (`dist <= prepare_radius_m`, e.g., `3.0 m`) **OR** inward velocity toward the portal plane — **regardless of camera facing**. Backward crossings MUST traverse identically to forward crossings. If a sprint/teleport crosses without prior approach frames, clamp safely at threshold while executing prepare + freeze.
2. **Strict `ready == true` Gate:** `APPROACHING → FREEZING` MUST NOT fire unless `dest.ready == true`. If the player reaches the threshold while `ready == false`, clamp safely at the threshold (or enter `SEALED_FALLBACK` on timeout/NACK).
3. **Mandatory `handoff_freeze` Before `handoff_commit`:** Host MUST send `handoff_freeze` and receive `handoff_freeze_ack` (containing exact `frozen_pose`, `frozen_vel`, `ang_vel`, `held_actions[]`) BEFORE sending `handoff_commit`, guaranteeing exact zero-drift rollback if `handoff_commit` fails.
4. **Single-Owner Input & Active OS Polling Suppression:**
   - At zero instants may both source and destination consume the same keyboard/mouse event for locomotion.
   - Monotonic `input_epoch: uint64` MUST increment on every state transition; adapters MUST drop packets with stale `input_epoch`.
   - Real-game adapters MUST **actively suppress native OS input polling** (DirectInput / RawInput / `GetAsyncKeyState` / SDL event pump) whenever `role == "observer"` or `input_epoch` mismatches — NOT merely ignore Relay-forwarded packets.
   - On Windows, Relay Host owns the single top-level foreground window + RawInput capture (eliminating `SetForegroundWindow` races) and forwards normalized input exclusively to the active `input_epoch` owner.
5. **Key-State Carry-Over:** Snapshot `held_actions` (`W/A/S/D`, `Shift`, `Space`, crouch) at `FREEZING`; synthesize clean `key_up` on source at `handoff_finalize` and `key_down` on destination so holding `W` or `S` crosses with zero stuck keys or hitching.

### 7.2 Exact State Transition Table

| From State | Event / Trigger | Guard Condition | Host Actions / Wire Messages | Next State |
| :--- | :--- | :--- | :--- | :--- |
| `ACTIVE_SOURCE` | Player approaches portal | `dist <= prepare_radius_m` **OR** `dot(vel, -portal_normal) > 0` *(NO facing guard!)* | Send `handoff_prepare(reservation_id, portal_id, predicted_pose, predicted_vel, ttl_ms)` to dest | `APPROACHING` |
| `APPROACHING` | Player moves away / TTL expires | Outside prepare volume OR `ttl_ms` elapsed | Send `handoff_abort(reservation_id)` to dest | `ACTIVE_SOURCE` |
| `APPROACHING` | Dest disconnect / NACK / timeout | `handoff_ready(ready=false)` or peer fault | Seal doorway; show HUD notice; keep source active | `SEALED_FALLBACK` |
| `APPROACHING` | Swept crossing occurs | `dest.ready == true` *(if `false`: clamp player at threshold)* | Send `handoff_freeze(crossing_seq)` to source; pause locomotion dispatch | `FREEZING` |
| `FREEZING` | Source replies `handoff_freeze_ack` | Valid `crossing_seq`; exact `frozen_pose`, `frozen_vel`, `held_actions` saved | Increment `input_epoch += 1`; send `handoff_commit(reservation_id, crossing_seq, input_epoch, exact_pose, exact_vel, ang_vel, held_actions)` to dest | `COMMITTING` |
| `FREEZING` | Freeze timeout / source error | `timeout` or socket error | Abort crossing; restore/unfreeze or escalate if source dead | `ROLLBACK` |
| `COMMITTING` | `handoff_commit` flushed on wire | Wire write succeeded | Start bounded ACK timer | `AWAITING_ACK` |
| `AWAITING_ACK` | Dest replies `handoff_ack` | `accepted == true` AND matching `crossing_seq` & `input_epoch` | Flip active owner to dest; send `handoff_finalize(new_role="observer")` to source (suppress OS polling, release `held_actions`); apply `held_actions` on dest | `ACTIVE_DEST` |
| `AWAITING_ACK` | Dest NACK / timeout / crash | `accepted == false` (e.g., `SPAWN_BLOCKED`) OR timeout OR peer disconnect | Send `handoff_abort` to dest | `ROLLBACK` |
| `ROLLBACK` | Entered from `FREEZING` / `AWAITING_ACK` | Source peer still healthy | Increment `input_epoch += 1`; send `handoff_abort` to source with exact `frozen_pose`/`frozen_vel` to unfreeze; seal doorway | `ACTIVE_SOURCE` *(door sealed)* |
| `ACTIVE_DEST` | Reverse crossing (forward or backward) | Symmetric trigger on return portal | Roles swap (`dest` becomes `source`) | `ACTIVE_SOURCE` |
| `ACTIVE_DEST` | Inactive peer crashes | Active world still healthy | Seal return doorway; keep player uninterrupted in `ACTIVE_DEST` | `ACTIVE_DEST` *(door sealed)* |
| `ACTIVE_DEST` / `ACTIVE_SOURCE` | **Active** world crashes / disconnects | Surviving healthy peer exists (else clean exit) | If surviving peer healthy: transfer player to surviving peer's **last safe portal exit pose**, seal dead world's doorway, display HUD recovery notice; else clean session exit + diagnostic dump | `EMERGENCY_EXIT` |
| `SEALED_FALLBACK` | Player safe in source | Peer later reconnects & passes `hello_ack` | Unseal doorway when peer healthy | `ACTIVE_SOURCE` |

### 7.3 Handoff Message Summary (`Protocol v1.1` / `v1.0` Extension)

| Message `type` | Key Fields | Semantics |
| :--- | :--- | :--- |
| `handoff_prepare` | `reservation_id`, `portal_id`, `predicted_pose`, `predicted_vel`, `ttl_ms` | Warm destination chunks/physics/render target; DO NOT transfer control. |
| `handoff_ready` | `reservation_id`, `ready: bool`, `reason?` | Destination signals readiness for instant commit. |
| `handoff_freeze` / `handoff_freeze_ack` | `crossing_seq`, `frozen_pose`, `frozen_vel`, `ang_vel`, `held_actions[]` | Source locks input and reports exact rollback snapshot before commit. |
| `handoff_commit` | `reservation_id`, `crossing_seq`, `input_epoch`, `exact_pose`, `exact_vel`, `ang_vel`, `held_actions[]` | Destination places player, runs capsule overlap check, suppresses observer input. |
| `handoff_ack` | `reservation_id`, `crossing_seq`, `input_epoch`, `accepted: bool`, `actual_pose?`, `reason?` | Atomic acceptance point; host flips active owner on `accepted == true`. |
| `handoff_finalize` | `crossing_seq`, `input_epoch`, `new_role: "observer" \| "active"` | Source switches to observer, suppresses native OS polling, releases held keys. |
| `handoff_abort` | `reservation_id`, `crossing_seq`, `input_epoch`, `reason` | Unfreezes source at exact `frozen_pose` / cancels reservation. |

---

## 8. Phase Gate & Pre-Merge Verification Checklist

### 8.1 Universal Pre-Merge Gate (Every PR)

An agent MUST verify every item below before opening or merging a PR:

- [ ] **Unit tests pass:** `python test_geometry.py` exits `0` (all tests green).
- [ ] **CPU golden reference intact:** `--transport cpu` passes `--check` (`PASS 78 paired frames ... [3, 3]` for v0.1 Sol/Lune config).
- [ ] **Playable build intact:** `python relay.py --godot <path>` launches and runs interactively.
- [ ] **Zero pair-specific coupling:** No `engine_type` enums or game/engine name branches (`sun`, `moon`, `godot`, `panda3d`, `unity`, `unreal`, `vespera`) inside `relay/`; registries negotiate on traits only; new adapters supply valid `adapters/<name>/adapter.json`.
- [ ] **Clean repo root:** `git status` shows zero stray `*.png`, `*.csv`, or log files in repository root.
- [ ] **Provenance tagging:** Every reported metric is prefixed `[HW: RTX 3060 Ti, ...]` or `[SW: llvmpipe / WARP, ...]`.
- [ ] **Safety invariants audited:** No `DUPLICATE_CLOSE_SOURCE`, no `SCM_RIGHTS` over TCP, no `selectors` + `makefile("rb")`, no unbounded GPU fence waits, no undrained child pipes, no secrets in `argv` (`v0.2+`), no `d * 0.5 + 0.5` on OpenGL sampled depth, view-space `C` in Lengyel numerator, planar `-z` occlusion comparison, frustum-corner straddle guard, no `facing portal` guard in handoff.
- [ ] **Documentation integrity:** All unrelated existing comments and docstrings preserved.

### 8.2 Phase-Specific Commands & Assertions (Linux CI `[SW]` vs. Windows Local `[HW: RTX 3060 Ti]`)

| Phase | Linux CI (`[SW: llvmpipe / lavapipe]` via `Xvfb` — PR-Blocking) | Windows Local (`[HW: RTX 3060 Ti]` — Release Gate) |
| :--- | :--- | :--- |
| **P0** | `python test_geometry.py` (5/5 pass). | `python test_geometry.py` + `python relay.py --check --godot <path>` (`PASS 78 paired frames ... [3, 3]`). |
| **P1** | `python test_geometry.py`; `xvfb-run -a -s "-screen 0 1280x720x24 -noreset" python relay.py --bench --smoke --out-dir artifacts/ci` (10 frames, `renderer_kind=software`, dynamic `--width 1280 --height 720`, child kill fail-fast `< 2 s`, 0 orphans); `python validate_bench.py artifacts/ci/bench_frames.csv`. **Never enforce ms thresholds on `[SW]`.** | `python relay.py --check --out-dir artifacts/phase1 --godot <path>`; full 3-run × 3-regime (`hidden`, `partial`, `fullscreen`) benchmark (`640×360` + `720p`/`1080p` probe, 60 warmup frames discarded); `validate_bench.py` + `analyze_bench.py` (`renderer_kind=hardware`, `aperture_px == 0` on `hidden`, `host_wait_ms ~ max(adapter_total_ms)`); Phase 2 decision memo committed. |
| **P2** | `v0.2` framing fuzz tests (coalesced, split UTF-8, `> MAX_CONTROL_MSG`, `> MAX_INLINE_BYTES`, `inline_planes[]` lock); compositor shader vs CPU `mask()`/`facade()` pixel-diff; ring slot FSM + timeout quarantine unit tests; direct GPU present (`tests/test_phase2_present.py`). | Step 2A (1 engine) → Step 2B (2 engines) `--transport gpu`; `tests/diff_frames.py` same-backend parity (**MAE ≤ `1.5/255`**, **p99 ≤ `6/255`**, **SSIM ≥ `0.995`**); `--debug-frame-barcode` 500-frame yaw sweep (`tearing_frames == 0`, `stale_frames == 0`); 10k-frame soak (flat OS handle count, VRAM delta `< 16 MB`, private memory growth `<= 64 MB`, all processes); mid-frame kill test (0 TDRs, clean `SEALED_FALLBACK`, 0 stale frames); scripted walkthrough on `gpu` and `cpu`; presented picture equals the surface output with 0 readbacks, also after a kill; 500-frame presented barcode sweep without a CPU wait (0 torn, stale or missing); P1 benchmark rerun (`gpu` vs `cpu`, presented and composited). |
| **P3** | Expanded `test_geometry.py`: rigid `SE(3)` round-trip `A→B→A` (`pos < 1e-5 m`, `rot < 1e-5 rad`, `vel < 1e-5 m/s`), 90° doorway, backward crossing, swept jamb rejection, frustum-corner straddle guard, algebraic check of all 3 Lengyel matrices + all 3 depth linearizers + planar `-z`; synthetic `R32_SFLOAT` occlusion & exit-clip tests under `--transport cpu`; `tests/test_phase3_occlusion.py` (live pillar silhouette `≤ 1 px` in both reference worlds and in the SDK template / LH mock pair, both compositors); `tests/test_phase3_exit_clip.py` (magenta wall, sky and frame-by-frame crossings in both reference worlds, both compositors; plane requests; mutations of the conformance check); `tests/test_phase3_doorways.py` (random doorways: projector vs a ray caster, both compositors, swept crossing at many step lengths; default images and v0.1 requests unchanged; worlds with other names through `relay.py`); `tests/test_phase3_pitch.py` (pose, wire fields, controls, mutations of `camera_rotation`); `tests/test_phase3_side_doorway.py` (silhouette, clipping, seam and walks forwards, backwards and at `+35°` pitch, at `z = 0` and at the 90° doorway; the checks in `tools/_phase3_checks.py` must find injected faults, such as 1 to 4 black, misplaced or frozen pictures after a crossing, and depth one frame late); `tests/test_phase3_verifier.py` (logic of the hardware runner); `tests/test_phase3_shared_depth.py` (the shared depth plane: negotiation, slots, fences, handles, sampling, hostile messages, both real adapters over doubles of the Windows calls, depth one frame late). | Live Sol ↔ Lune with foreground pillar (silhouette match `≤ 1 px`), magenta wall at `z = -0.8 m` (`0` magenta pixels in aperture, unclipped skybox), 90°-rotated doorway with `+35°` pitch + diagonal strafe + backward crossing; v0.1 `z=0` 78-frame regression pass; shared depth against inline depth and the analytic pillar with a moving camera, a soak with it, and frame times without occlusion, with inline and with shared depth (reported, without a limit). All of it: `tools/verify_phase3_win32.py` (`-VerifyPhase3`). Its `--transport cpu` rehearsal MUST NOT be reported as `[HW]`. |
| **P4A** | Protocol `v1.0` JSON Schema + fuzz tests; `tools/relay_conformance.py` against `sdk/adapter_template/` (copied to clean temp dir), Godot, Panda3D, and **LH-basis mock adapter** (`--transport cpu`), and a small Node.js adapter (`tests/node_adapter/`) written from the protocol document alone; grep lint verifying zero engine names in `relay/`. | Full GPU zero-copy pairwise matrix (`Sol↔Lune`, `Sol↔Vespera`, `Lune↔Vespera`) using identical Unity binary + zero edits to `relay/`, `sun/`, `moon.py` (`git diff` verified); same-backend pixel-diff parity; completed capability gap matrix (zero TBDs). |
| **P4B** | Automated 3-world CPU graph test (`Sol ↔ Vespera-mock ↔ Lune`) verifying depth-1 routing, `skip_render` culling, and independent `[3, 3, 3]` state persistence. | Uncut live 3-engine trip (`Godot → Unity → Panda3D → Unity → Godot`) with zero loading screens, backward crossing, `skip_render` verified on non-adjacent world, VRAM & p50/p95 logged `[HW: RTX 3060 Ti]`. |
| **P5** | `pytest tests/test_handoff_faults.py`: inject kills/timeouts/NACKs in `APPROACHING`, `FREEZING`, `COMMITTING`, `AWAITING_ACK`, post-ACK pre-finalize, inactive crash, and **active-world crash**; verify backward crossing without facing, `ready == false` clamping, stale `input_epoch` drop, 0 dual-owner timestamps. | Uncut recorded round trip (Moddable PC Game ↔ Relay world) with native controls on both sides (forward + backward crossings), 20-crossing trace (`0` dual-owner timestamps, `0` stuck keys, verified observer OS input suppression), live kill recovery tests, independent save states intact. |
