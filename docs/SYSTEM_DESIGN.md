# Relay — Visual System Design

> **Alignment:** 100% aligned with [`ROADMAP.md`](../ROADMAP.md) (**rev v1.2**) and anchored to [`docs/handoff-v0.1.md`](handoff-v0.1.md).  
> **Companion Docs:** [`ROADMAP.md`](../ROADMAP.md) (phased plan, ADRs, exit criteria) · [`docs/SYSTEM_DESIGN_AGENTS.md`](SYSTEM_DESIGN_AGENTS.md) (agent & implementation contracts)  
> **Target Platform:** **Windows (`RTX 3060 Ti` priority)**; **Linux** supported for cross-platform engines and PR-blocking CI.  
> **W1.6 Decision Status:** Phase 1 baseline completed on `[HW: NVIDIA GeForce RTX 3060 Ti, Driver 595.71, 640x360]` ([`docs/phase1-decision-memo.md`](phase1-decision-memo.md)). Locked Phase 2 order: (1) GPU shader compositor first (`W2.3`) to remove the `32.089 ms` (`82.9%`) CPU compositing bottleneck, (2) `skip_render` when `aperture_px == 0` (`hidden` vs `fullscreen = 0.95x`), (3) zero-copy GPU interop Step 2A `moon` (`GL_EXT_memory_object_win32` + `GL_EXT_semaphore_win32`; all 6 Windows GL interop extensions confirmed present → `shm_staging` contingency formally NOT needed) → Step 2B `sun` (Godot 4.8 `forward_plus`). On commit `04e5a01`, Step 2B passed all 9 gates on `[HW: RTX 3060 Ti]`, direct GPU present (ADR-021) included; Step 2A failed its handle gate. Phase 2 stays active until Step 2A passes and Sol's drawing on request (ADR-022) has run there. Phase 3 is worked on alongside; the merged code has not run on `[HW]`.

---

## Core Architectural Invariants

1. **Separate OS processes, live worlds:** Every game engine runs in its own OS process and keeps simulating whether active or viewed through a doorway.
2. **One adapter per game, zero pair-specific host edits:** Adding or swapping a game requires one adapter + declarative config — never host branching by game name or edits to peer adapters.
3. **Local state boundary:** Inventories, quests, combat, AI, and save states stay strictly local to each game.
4. **Permanent CPU RGB golden reference (`--transport cpu`):** Packed `RGB8` (plus `R32_SFLOAT` depth in Phase 3+) remains forever as the correctness oracle for same-backend pixel-diff parity and headless CI.
5. **Honest hardware provenance:** All metrics distinguish real GPU hardware (`[HW: RTX 3060 Ti]`) from software rendering (`[SW: llvmpipe]`, `[SW: WARP]`).

---

## 1. High-Level System Architecture & Process Topology

Relay separates **control messaging** (lightweight length-prefixed JSON), **OS handle transfer** (platform-specific zero-copy handoff), **bulk GPU frame data** (host-allocated triple-buffered VRAM rings), and the **CPU golden reference path** (`--transport cpu`) across independent OS processes supervised by the host.

```mermaid
flowchart LR
    subgraph HOST["Relay Host (relay.py facade + modular relay/ package)"]
        direction TB
        COORD["relay/session/: Supervision, Handshake, Session & Handoff FSM"]
        PORTAL["relay/portal/: Geometry, Depth Linearization & Oblique Clip"]
        CTRL["relay/transport/: Framing v0.2/v1.0, CPU TCP, Win32/Linux GPU & Trait Registry"]
        COMP["relay/compositor/: CPU RGB Oracle, GPU Compositor (OpenGL), Direct GPU Present & Trait Registry"]
        COORD --> PORTAL
        COORD --> CTRL
        COORD --> COMP
    end

    subgraph IPC["Transport & Memory Planes"]
        direction TB
        CP["Control Plane: Loopback TCP + RELAY_AUTH_TOKEN"]
        HT["OS Handle Transfer: Win32 DuplicateHandle + CloseHandle | Linux AF_UNIX SCM_RIGHTS"]
        RING["Host-Allocated Shared GPU Ring Buffers (SLOT_COUNT=3: RGBA8 Color + R32_SFLOAT Depth + Fence/Sem)"]
        INLINE["CPU Reference Bulk Plane: inline_planes[] (RGB8 / R32F, MAX_INLINE_BYTES=64 MiB)"]
    end

    subgraph ADAPTERS["Drop-In Engine Adapters (adapters/{engine}/adapter.json + Legacy sun/, moon.py)"]
        direction TB
        GODOT["Godot 4 Adapter — Sol (Forward+ SubViewport + GDExtension | gl_compat CPU)"]
        PANDA["Panda3D 1.10 Adapter — Lune (pandagl + GL_EXT_memory_object / WGL_NV_DX_interop2)"]
        UNITY["Unity Adapter — Vespera (adapters/unity/, RFloat CPU + D3D11.4 Plugin, LH->RH)"]
        WINGAME["Windows-Only Moddable PC Game — Phase 5 (adapters/{name}/, Hook + Native OS Input Suppression)"]
    end

    CTRL <--> CP
    COORD -.->|"Lifecycle & Orphan Kill"| ADAPTERS
    COMP <--> HT
    COMP <-->|"Zero-Copy VRAM Sample (Same AdapterLuid / deviceUUID)"| RING
    COMP <-->|"Golden Oracle Diff (--transport cpu)"| INLINE

    CP <--> GODOT
    CP <--> PANDA
    CP <--> UNITY
    CP <--> WINGAME

    HT -.->|"One-Time Surface & Sync Import"| GODOT
    HT -.->|"One-Time Surface & Sync Import"| PANDA
    HT -.->|"One-Time Surface & Sync Import"| UNITY
    HT -.->|"One-Time Surface & Sync Import"| WINGAME

    GODOT ==>|"1x VRAM Blit + Signal"| RING
    PANDA ==>|"1x VRAM Blit + Signal"| RING
    UNITY ==>|"1x VRAM Copy + Signal"| RING
    WINGAME ==>|"1x VRAM Blit + Signal"| RING

    GODOT -.->|"CPU Fallback"| INLINE
    PANDA -.->|"CPU Fallback"| INLINE
    UNITY -.->|"CPU Fallback"| INLINE
```

### Key Topology Rules
- **Adapter identity lock:** Host and adapters verify matching physical GPU `AdapterLuid` (Windows) or `deviceUUID` (Linux) during `hello` / `hello_ack`; mismatches emit `ERR_ADAPTER_MISMATCH` and fall back cleanly to `--transport cpu`.
- **Handle ownership hygiene:** On Windows, `DuplicateHandle()` is called *without* `DUPLICATE_CLOSE_SOURCE`; both host and adapter call `CloseHandle()` on their own handle copy after GPU import. On Linux (not built yet), kernel FDs travel strictly over `AF_UNIX` `SCM_RIGHTS` (never TCP loopback).
- **Non-blocking I/O discipline:** Host uses raw non-blocking `socket.recv()` with `selectors` + per-socket `bytearray` buffers (or dedicated reader threads) — never mixing `selectors` with Python's `conn.makefile("rb")`.
- **Composable trait selection & zero-edit universality:** Adapters declare composable capability traits (`transports`, `sync_kinds`, `origin`, `colorspace`, `depth_formats`, `oblique_clip`, `control_mode`, `platforms`) in `hello.capabilities` and `adapter.json`. `relay/transport/registry.py` and `relay/compositor/registry.py` select backends strictly by trait negotiation — never hardcoded `engine_type` enums or game-name branches. Adding Unity (`Vespera`) or a Phase 5 native game touches only `adapters/<name>/` and declarative config; `relay/` core remains untouched.

---

## 2. Per-Frame Execution & GPU Synchronization Sequence

Engines render in parallel so end-to-end latency tracks `max(adapter_pipeline)` rather than `sum(...)`. Producers obey the **submit-before-commit** invariant, and the host runs a **bounded fence check** before submitting compositor GPU waits so a crashed adapter can never trigger Windows TDR (`DXGI_ERROR_DEVICE_REMOVED`).

```mermaid
sequenceDiagram
    autonumber
    participant Host as Relay Host (CPU)
    participant Comp as GPU Compositor
    participant A as Adapter A (e.g. Godot Sol)
    participant B as Adapter B (e.g. Panda3D Lune)

    Host->>Host: Step pose / portal visibility (set skip_render if aperture_px == 0)
    par Parallel Frame Dispatch (Control Plane)
        Host->>A: frame_req(frame_id, slot=N, camera_A, oblique_clip=none)
    and
        Host->>B: frame_req(frame_id, slot=N, camera_B, oblique_clip=exit_plane)
    end

    par Parallel Engine Render & VRAM-to-VRAM Blit
        A->>A: GPU wait on prior release_fence / read_done[N]
        A->>A: Tick sim + Render color & R32F depth + 1x VRAM-to-VRAM blit to slot N
        A->>A: VK_QUEUE_FAMILY_EXTERNAL release + signal fence/sem + vkQueueSubmit / ExecuteCommandLists
        A-->>Host: frame_commit / frame_resp(frame_id, slot=N, fence_val=F_write)
    and
        B->>B: GPU wait on prior release_fence / read_done[N]
        B->>B: Tick sim + Render clipped view + 1x VRAM-to-VRAM blit to slot N
        B->>B: Signal fence/sem + glFlush / vkQueueSubmit (BEFORE commit!)
        B-->>Host: frame_commit / frame_resp(frame_id, slot=N, fence_val=F_write)
    end

    alt All Visible Adapters Commit Within frame_timeout_ms & Fence Ready
        Host->>Comp: Bounded host-side fence readiness check (no unbounded GPU wait!)
        Comp->>Comp: Acquire layout/queue + GPU wait F_write + Fullscreen Compositor Pass (Mask, Depth Occlusion, UV Flip, Facade, Trim)
        Comp->>Comp: Signal release_fence=F_read (or read_done[N]) + Scale, HUD & Window Swap, max 1 frame queued
        par Immediate Post-Submit Non-Stalling Release
            Host->>A: slot_release(surface_id, slot=N, release_fence_value=F_read)
        and
            Host->>B: slot_release(surface_id, slot=N, release_fence_value=F_read)
        end
    else Timeout Exceeded / Adapter Crash / Stale frame_id
        Host->>Host: Drop stale replies (frame_id < current)
        Host->>Host: Quarantine in-flight slot N (NEVER reuse in-flight slot!)
        Host->>Comp: Skip GPU wait on faulted peer; render SEALED_FALLBACK doorway
        Host->>Host: Tear down faulted peer ring -> FAULTED (0 TDR / GPU hangs)
    end
```

### Synchronization Modes (`sync_kind`)
| `sync_kind` | Target Platforms / APIs | Mechanism |
| :--- | :--- | :--- |
| **`d3d12_fence` / `timeline_fence`** | Windows D3D12/Vulkan native; Windows OpenGL (`GL_HANDLE_TYPE_D3D12_FENCE_EXT`) | Single monotonic counter across triple-buffered ring; non-blocking GPU pipelining |
| **`binary_semaphore_pair`** | Linux OpenGL (`GL_EXT_semaphore_fd`) & GL drivers lacking D3D12 fence interop | Per-slot `write_done[slot]` + `read_done[slot]` binary semaphores (`GL_EXT_semaphore` cannot import Vulkan timeline semaphores) |

---

## 3. Shared Surface Ring-Buffer Slot Lifecycle

Each shared plane (`color: R8G8B8A8_UNORM` in `srgb_encoded_unorm`, and Phase 3 `depth: R32_SFLOAT`) is allocated by the Relay Host as a triple-buffered ring (`SLOT_COUNT = 3`). Strict state transitions prevent tearing, stale frames, and Windows TDR hangs.

```mermaid
stateDiagram-v2
    [*] --> FREE: Host allocates ring (SLOT_COUNT=3) & transfers handles

    FREE --> WRITING: Host assigns slot N via frame_req(frame_id, slot=N)
    WRITING --> READY: Producer completes VRAM blit, layout/queue release, signal & flush BEFORE frame_commit
    READY --> COMPOSITING: Host bounded watchdog sees fence ready & submits compositor read pass
    COMPOSITING --> FREE: Host signals F_read / read_done[N] & sends slot_release IMMEDIATELY after submit

    WRITING --> QUARANTINED: no reply within frame_timeout_ms or peer disconnect (slot never reused)
    READY --> QUARANTINED: Bounded fence check fails / GPU device lost
    QUARANTINED --> FAULTED: Host tears down peer ring & seals doorway (SEALED_FALLBACK)
    FAULTED --> [*]: Clean handle close & peer termination
```

### Lifecycle Guarantees
- **Submit-before-commit:** Producers MUST call `vkQueueSubmit`, `ExecuteCommandLists + Signal`, or `glSignalSemaphoreEXT + glFlush` *before* writing `frame_commit` / `frame_resp` to the control socket.
- **Explicit layout & queue-family handoff:** Vulkan producers and consumers execute `VK_QUEUE_FAMILY_EXTERNAL` release/acquire barriers matching `handoff_layout` (`GENERAL` or `SHADER_READ_ONLY_OPTIMAL`) and OpenGL `srcLayouts`/`dstLayouts`.
- **Non-stalling release:** `slot_release` is sent right after compositor command submission; the producer waits GPU-side on `F_read` (or `read_done[N]`), avoiding CPU stalls on the host.
- **Producer copy contract (ADR-016):** Source and slot share one DXGI typeless family (Godot D3D12 targets are `R8G8B8A8_TYPELESS`) and the exact session resolution. Sol renders into a `SubViewport` independent of the OS window; the root viewport samples it in each rendered frame so it ends in the `SHADER_RESOURCE` layout (enhanced barriers) or the `PIXEL_SHADER_RESOURCE` state (legacy). The producer copy uses the same barrier model as Godot.
- **Frame watchdog (ADR-017):** `frame_timeout_ms` (`2,000 ms`) is one budget for a peer's reply and fence. After it ends, the host reads the socket and samples the fence once more, so a peer that delivered is never sealed because the host was late. Dead producers are detected by EOF or process exit, not by the timeout.
- **Housekeeping (ADR-018):** The host drives every frame, so an adapter runs its engine's own between-frames clean-up once per request, skipped frames included. The soak gate checks memory, VRAM and handles of every process. If only the handle limit is exceeded, a second block of frames tells one settled step from a leak. Its memory limit suits the current adapters and must be revisited for engines with a garbage-collected heap (done for Unity: it stays, ADR-029).
- **Render on request (ADR-022):** An adapter draws one engine frame per rendered request and none in between, so no world takes GPU time that nobody asked for. Sol switches Godot's render loop on for each request.
- **Sealed peers:** A quarantined peer's exit is expected and never ends the session. GPU hardware gates are valid only while both peers stay `ACTIVE`.

---

## 4. Portal Math, Depth Occlusion & Oblique Clipping Pipeline

Phase 3 replaces the v0.1 fixed `z = 0` half-turn with general **rigid `SE(3)` upright doorways** (`s = 1.0`; scaled/tilted non-Euclidean portals are strictly Phase 6.5), **corrected Lengyel oblique near-plane clipping**, and **planar camera-space `-z` foreground occlusion**.

```mermaid
flowchart TD
    IN["Canonical Player Pose in World A (RH, +Y Up, -Z Forward, Meters): pos, rot_quat, vel, ang_vel"]

    subgraph BASIS["1. Coordinate Basis Normalization (Canonical RH Y-Up -Z-Fwd)"]
        B_G["Godot 4: RH +Y -Z (x, y, z) — negate yaw for Euler Y"]
        B_P["Panda3D: RH +Z +Y (x, -z, y) — det=+1, +90 deg X-rot"]
        B_U["Unity: LH +Y +Z (x, y, -z) — det=-1, quat (-qx, -qy, qz, qw)"]
    end

    SE3["2. Rigid SE(3) Portal Transform (s=1.0): T_AtoB = T_{P_B->W_B} * R_y(pi) * T_{W_A->P_A}"]
    CAMB["Virtual Camera B Pose & Velocity: T_{W_B->cam_B} = T_AtoB * T_{W_A->cam_A}, v_B = R_AtoB * v_A"]

    GUARD{"3. Frustum-Corner Straddle Guard: |dist(cam, plane)| < near * sqrt(1 + tan^2(fov_x/2) + tan^2(fov_y/2)) OR |C' . Q_clip| < 1e-4 ?"}
    BYPASS["Disable Oblique Clip on Crossing Frame + Recessed Portal-Frame Lip"]
    LENGYEL["4. Corrected Lengyel Oblique Near-Plane Clip (View-Space C in Numerator, clip_bias = -0.005 m)"]
    SKY["Remote Skybox Pass: Render Unclipped (or Hardware Depth Clamp) + Per-Engine Fallback (ClipPlaneAttrib / Shader Discard)"]

    subgraph DEPTH["5. Local R32_SFLOAT Depth Linearization (Sampled d in [0, 1] for GL, VK, D3D)"]
        D_STD["Forward-Z [0, 1]: z_local_m = (near * far) / (far - d * (far - near))"]
        D_REVF["Reversed-Z [1, 0] Finite Far: z_local_m = (near * far) / (near + d * (far - near))"]
        D_REVI["Reversed-Z [1, 0] Infinite Far: z_local_m = near / max(d, 1e-7)"]
    end

    PROJ["6. Unified PortalProjector: Analytical Ray-Plane Hit & Planar Camera-Space Depth z_portal_hit_m = dot(hit - cam_pos, cam_fwd)"]
    OCC{"7. Planar -z Occlusion Test (Unmodified Local Depth): (z_local_m + depth_epsilon_m) < z_portal_hit_m ?"}
    LOCAL_PX["Keep Local World A Pixel (Foreground Pillar Occludes Portal)"]
    REMOTE_PX["Composite Remote World B Pixel (UV-Flipped in Shader if bottom_left) + Facade/Trim"]

    IN --> BASIS
    BASIS --> SE3
    SE3 --> CAMB
    CAMB --> GUARD
    GUARD -- "Yes (Straddling / Degenerate)" --> BYPASS
    GUARD -- "No (Safe Distance)" --> LENGYEL
    LENGYEL --> SKY
    BYPASS --> SKY

    IN --> DEPTH
    IN --> PROJ
    DEPTH --> OCC
    PROJ --> OCC
    SKY --> REMOTE_PX
    OCC -- "True (Local Geometry Closer)" --> LOCAL_PX
    OCC -- "False (Portal Aperture Visible)" --> REMOTE_PX
```

### Exact Mathematical Contracts (Rev v1.1 Verified)
- **Corrected Lengyel Third Row `M_2'`** (with view-space exit plane `C = (nx, ny, nz, d)` biased by `-0.005 m`, clip-space plane `C' = (M^{-1})^T · C`, and `M_3 = (0, 0, -1, 0)`):
  - **OpenGL `[-1, 1]`:** `Q_clip = (sgn(C'_x), sgn(C'_y), +1, 1)` → `M_2' = C · (2 / (C' · Q_clip)) - M_3`
  - **Vulkan / D3D `[0, 1]` standard:** `Q_clip = (sgn(C'_x), sgn(C'_y), +1, 1)` → `M_2' = C · (1 / (C' · Q_clip))`
  - **Vulkan / D3D `[1, 0]` reversed-Z:** `Q_clip = (sgn(C'_x), sgn(C'_y), 0, 1)` → `M_2' = M_3 - C · (1 / (C' · Q_clip))`
- **No OpenGL `[0, 1]` double-remap:** Sampled OpenGL depth textures are already in `[0, 1]`; never apply `d * 0.5 + 0.5`.
- **Exit clipping today (`--exit-clip`, off by default, ADR-020):** the host computes the plane and sends it with each request to the world seen through the doorway, never to the active one. Each adapter applies it in its own way: the Godot world in its projection matrix, the Panda3D world as a hardware clip plane, the SDK template and the left-handed mock as a per-pixel discard. The sky is exempt. The user checked it by eye at commit `5bfe96a` on `[HW: RTX 3060 Ti]` with `--transport gpu` (the `gpu_win32_nt` path); the pixel tests have run on `[SW]` only.
- **Occlusion independence:** Foreground occlusion always compares the **local** camera's unmodified depth buffer against `z_portal_hit_m` — never the remote camera's oblique-clipped depth buffer. The host therefore asks only the active world for depth.
- **Compositor today:** when someone plays, the GPU compositor runs in the window, and the CPU reference compositor replaces it with a message if it cannot. `--check`, `--bench` and `--barcode-sweep` keep the CPU reference unless asked (ADR-030).
- **Depth path today:** foreground occlusion is on by default when someone plays, and off in `--check`, `--bench` and `--barcode-sweep` (ADR-026). On `gpu_win32_nt`, a world that offers `depth_shared` writes linear metres into a second `R32_SFLOAT` texture of its slot, under the same fence value as the color, and the compositor samples it without a readback (ADR-027; verified on `[HW: RTX 3060 Ti]` at `fdffaa0`, `+0.26 ms` per frame at `1080p`). Everywhere else, and if that texture cannot be set up, depth is an inline `R32_SFLOAT` plane: a readback, an upload and `8.3 MB` per frame at `1080p`. The host says which worlds do that, and the picture is the same. All worlds of a session with depth use one `near_m`/`far_m`, sent in `hello_ack` and reported back with each depth plane (ADR-019).
- **One doorway, one description:** a `PortalLink` (`link_id`, two `PortalFrame`s with `world_id` and `portal_id`) describes the doorway in every kind of session. The camera in the doorway's frame (`DoorView`) feeds the CPU masks, the pixel count, the hit depth and the shader's uniforms, so they cannot disagree *(ADR-023)*.
- **Swept crossing:** the whole step of a player is tested against the walls around the doorways. A step into the opening continues in the other world and ends at least `0.05 m` in front of the exit doorway, whatever else stands there; a step into the wall slides along it. In a corner too sharp to slide out of, it ends at the last place where the player can stand. Neither step length nor the direction of the face matters.
- **Backward crossing invariance:** Because `T_AtoB` transforms both camera orientation and linear velocity by `R_y(π)` (paired with the portal frames), running backward through any upright doorway emerges still facing the original world at identical speed `‖v_B‖ = ‖v_A‖`.

---

## 5. Phase 4B Three-World Portal Graph

Phase 4B delivers the long-term vision milestone: a single uninterrupted trip through **three independently running games** simultaneously (`Godot Sol ↔ Unity Vespera ↔ Panda3D Lune`), driven by a declarative `worlds[] / portals[] / links[]` graph and **non-recursive depth-1 visibility culling**.

```mermaid
flowchart LR
    subgraph W1["World 1: Godot 4 — Sol"]
        S_META["Style: Sunlit Amber Courtyard | Local Rules: 3 Cyan Shards, Spinning Rings | Local Save State"]
        S_P1["Portal: sol_east"]
    end

    subgraph W2["World 2: Unity — Vespera"]
        V_P1["Portal: vespera_west"]
        V_META["Style: Twilight Monolith | Local Rules: 3 Shards, Mechanism | Local Save State (LH->RH)"]
        V_P2["Portal: vespera_east"]
    end

    subgraph W3["World 3: Panda3D 1.10 — Lune"]
        L_P1["Portal: lune_west"]
        L_META["Style: Midnight Blue Observatory | Local Rules: 3 Amber Shards, Orbital Rings | Local Save State"]
    end

    subgraph ROUTER["Relay Host: relay/graph.py (Non-Recursive Depth-1 Router)"]
        R_RULE["Active World = Full Render | Linked Visible Doors (aperture_px > 0) = Depth-1 Render | Hidden/Non-Adjacent = skip_render: true (Sim Still Ticks!) | Depth-2 Apertures = Neutral Matte/Seal"]
        R_HUD["Config-Driven HUD Aggregator (Opaque Per-World hud_kv)"]
    end

    S_P1 <-->|"Link A (Rigid SE(3), Forward & Backward)"| V_P1
    V_P2 <-->|"Link B (Rigid SE(3), Forward & Backward)"| L_P1

    ROUTER -.->|"Orchestrates Active + Visible Depth-1 Views"| W1
    ROUTER -.->|"Orchestrates Active + Visible Depth-1 Views"| W2
    ROUTER -.->|"Orchestrates Active + Visible Depth-1 Views"| W3
```

### Multi-World Runtime Rules
- **Bounded GPU budget:** Non-recursive depth-1 culling guarantees at most **2 rendered views** when standing in `Sol` or `Lune` (the third world receives `skip_render: true` while continuing simulation ticks), and 2–3 views in `Vespera` only when both doorways are simultaneously on screen.
- **No recursive portal-in-portal:** Secondary doorways seen through a primary doorway render a clean neutral matte/emissive seal rather than stale pixels.
- **Strict state isolation:** Each engine tracks its own collectibles, animations, physics, and save files; Relay aggregates only opaque `hud_kv` display strings.

---

## 6. Phase 5 Two-Phase Native Game Handoff FSM

Phase 5 transitions from host-owned locomotion to **engine-native controls** across a real moddable PC game and a Relay world. The Relay Host coordinates an authoritative two-phase commit (`2PC`) with explicit **`handoff_freeze`**, monotonic **`input_epoch`**, and **active native OS input suppression** in the observer role.

```mermaid
stateDiagram-v2
    [*] --> ACTIVE_SOURCE: Single input owner (input_epoch = E)

    ACTIVE_SOURCE --> APPROACHING: dist <= prepare_radius OR inward velocity toward portal (forward OR backward, any facing!)
    APPROACHING --> ACTIVE_SOURCE: Player leaves volume or reservation TTL expires
    APPROACHING --> SEALED_FALLBACK: Dest disconnect / handoff_ready(false) / timeout

    APPROACHING --> FREEZING: Swept crossing AND dest ready == true (if ready == false, clamp safely at threshold)
    FREEZING --> COMMITTING: handoff_freeze_ack received (exact frozen_pose, frozen_vel, held_actions saved)
    FREEZING --> ROLLBACK: Freeze timeout / source error

    COMMITTING --> AWAITING_ACK: handoff_commit sent (input_epoch = E+1, exact_pose, held_actions)
    AWAITING_ACK --> ACTIVE_DEST: handoff_ack(accepted == true) -> host flips owner & sends handoff_finalize
    AWAITING_ACK --> ROLLBACK: handoff_ack(accepted == false) / timeout / dest crash

    ROLLBACK --> ACTIVE_SOURCE: handoff_abort -> restore exact frozen_pose & unfreeze (input_epoch = E+2), seal door
    SEALED_FALLBACK --> ACTIVE_SOURCE: Player safe in source; retry when peer reconnects

    ACTIVE_DEST --> ACTIVE_SOURCE: Symmetric reverse crossing (forward OR backward)
    ACTIVE_DEST --> EMERGENCY_EXIT: Active world crashes -> transfer to surviving peer safe portal exit (or clean shutdown)
    EMERGENCY_EXIT --> [*]
```

### Single-Owner Input & Fault-Safety Invariants
- **Backward crossing support:** `APPROACHING` triggers on proximity (`dist <= prepare_radius_m`) **or** inward velocity toward the portal plane — never requiring the camera to face the doorway. Fast-path sprints/teleports clamp safely at the threshold while running prepare + freeze.
- **Zero-drift rollback:** `handoff_freeze` / `handoff_freeze_ack` locks source locomotion *before* `handoff_commit`, ensuring any NACK, spawn collision (`SPAWN_BLOCKED`), or crash restores the exact frozen pose/velocity under `input_epoch + 2`.
- **Single input owner:** Relay Host owns the single visible foreground window and RawInput capture (avoiding Win32 `SetForegroundWindow` races). Any adapter with `role == "observer"` or a stale `input_epoch` MUST actively suppress its own native OS polling (DirectInput / RawInput / `GetAsyncKeyState` / SDL pump).
- **Clean key-state carry-over:** `held_actions` (`W/A/S/D`, `Shift`, `Space`, crouch) captured at `FREEZING` synthesize `key_up` on source at `handoff_finalize` and `key_down` on destination so holding `W` or `S` crosses seamlessly without stuck keys.

---

## 7. Windows vs. Linux Platform & Testing Architecture

Windows (`RTX 3060 Ti`) is the authoritative performance and GPU interop target; Linux (`Xvfb` + Mesa `llvmpipe`/`lavapipe`) provides fast, deterministic, PR-blocking CI for geometry, framing, protocol conformance, CPU reference diffs, and handoff fault injection.

```mermaid
flowchart TB
    subgraph WIN["Windows Target Platform — Authoritative [HW: RTX 3060 Ti]"]
        direction TB
        W_HOST["Relay Host: OpenGL GPU Compositor + OpenGL Window (Direct Present, ADR-021)"]
        W_SUP["Supervision: Win32 Job Object (JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE) + File Logs"]
        W_IPC["Control & Handle Transfer: Loopback TCP (127.0.0.1) + DuplicateHandle (No DUPLICATE_CLOSE_SOURCE) + CloseHandle"]
        W_SYNC["GPU Sync: d3d12_fence / timeline_fence (GL_HANDLE_TYPE_D3D12_FENCE_EXT for Panda3D)"]
        W_ENG["Engines: Godot 4 Forward+ (SubViewport), Panda3D pandagl (Ext-Mem / WGL_NV_DX_interop2), Unity D3D12/VK, Windows-Only Moddable PC Game"]
        W_GATES["Mandatory Release Gates: P1/P2/P4B HW Benchmarks, Zero-Copy Pixel-Diff Parity, 500-Frame Barcode Tearing Test, 10k-Frame Handle Soak, Live 3-Engine Trip, Live Native Handoff"]
        W_HOST --> W_SUP
        W_HOST --> W_IPC
        W_IPC --> W_SYNC
        W_SYNC --> W_ENG
        W_ENG --> W_GATES
    end

    subgraph LIN["Linux Platform & PR-Blocking CI — [SW: llvmpipe / lavapipe via Xvfb]"]
        direction TB
        L_HOST["Relay Host: --transport cpu Reference Path + Vulkan 1.3 / Software Shader Unit Tests"]
        L_SUP["Supervision: PR_SET_PDEATHSIG(SIGTERM) / start_new_session + Bounded Terminate/Kill"]
        L_IPC["Control & Handle Transfer: AF_UNIX Domain Socket + SCM_RIGHTS FD Passing (Never over TCP)"]
        L_SYNC["GPU Sync (Optional Linux GPU): DMA-BUF + VK_KHR_external_semaphore_fd + binary_semaphore_pair for GL"]
        L_ENG["CI Targets: Godot 4 gl_compat (Xvfb), Panda3D Offscreen Mesa, sdk/adapter_template, LH-Basis Mock Adapter (Unity CI Optional/Licensed)"]
        L_GATES["PR-Blocking CI Gates: test_geometry.py (SE(3), Lengyel, Depth, Backward), v0.2/v1.0 Framing Fuzz, relay_conformance.py, 3-World CPU Graph, test_handoff_faults.py (Never ms Thresholds)"]
        L_HOST --> L_SUP
        L_HOST --> L_IPC
        L_IPC --> L_SYNC
        L_SYNC --> L_ENG
        L_ENG --> L_GATES
    end
```

---

## 8. Component & Data Contract Overview

### Modular Host Package (`relay/`) & Drop-In Adapter (`adapters/<engine>/`) Map

Starting in **Phase 2 (W2.1)**, monolithic `relay.py` decomposes into a trait-driven package while root [`relay.py`](../relay.py) stays a 100%-compatible thin CLI/import facade (`Player`, `mask`, `facade`, `Session`, `W`, `H`, `U`, `V`, `HALF`, `BENCH_COLUMNS`):

```text
relay.py                          # Thin CLI & import facade (100% backward-compatible)
docs/protocol-v1.0.md              # Normative protocol text for adapters (ADR-025)
schemas/protocol-v1.0/            # One schema per message, manifest and graph; lock.json per version
sdk/adapter_template/             # adapter.py, adapter.json, basis.py, relay_interop.h
relay/
  transport/                      # framing.py, cpu_tcp.py, gpu_win32.py, gpu_linux.py, registry.py
  compositor/                     # cpu_rgb.py, gpu_compositor.py, registry.py
  portal/                         # transforms.py (P3), geometry.py, theme.py (P3), depth.py (P3), oblique.py (P3)
  session/                        # supervision.py, handshake.py, session.py, worlds.py (P3), discovery.py, replies.py (P4A), handoff.py (P5)
  graph.py                        # Multi-world depth-1 router (P4B)
adapters/<engine>/                # Self-contained drop-in plugins (new engines)
  adapter.json                    # id, title, platforms, command.{windows,linux}, capabilities, name?, theme?, goal?
sun/, moon.py, adapters.json      # Backward-compatible v0.1 reference worlds
```

- **Trait negotiation only:** `relay/transport/registry.py` and `relay/compositor/registry.py` select backends strictly from `hello.capabilities` / `adapter.json` traits — zero `engine_type` enums or game-name branches.
- **Declarative CI discovery:** `.github/workflows/test-linux.yml` and `.github/workflows/test-windows.yml` run `tools/check_adapters.py`, which finds adapters in `adapters/*/adapter.json` and `environments/engines.json`, running Windows-only engines only on Windows and cross-platform engines on both OSes without YAML copy-paste.

### Module-to-Phase Mapping

| Component / Path | Phase(s) | Responsibility | Key Contracts & Verification |
| :--- | :---: | :--- | :--- |
| `relay.py` facade, `relay/controls.py` (mouse and keys) + `relay/session/` (`supervision.py`, `handshake.py`, `session.py`, `worlds.py`) | P0 → P5 | Thin CLI/import facade, process supervision, `hello`/`hello_ack` negotiation, session loop, `--transport cpu` oracle | `test_geometry.py`, `relay.py --check`, zero game-name / `engine_type` grep lint (P4A) |
| `relay/transport/` (`framing.py`, `cpu_tcp.py`, `gpu_win32.py`, `gpu_linux.py`, `registry.py`) | P2 | `uint32_le` framing, CPU TCP inline plane reader, Win32 NT & Linux `SCM_RIGHTS` backends, trait-based transport selection | Framing fuzz suite, `ERR_ADAPTER_MISMATCH` fallback, zero engine-name branches |
| `analyze_bench.py`, `validate_bench.py` | P1, P2 | Deterministic `--bench` (`hidden`/`partial`/`fullscreen`, `--uncapped`), CSV schema validation, p50/p95/p99 analysis | `bench_frames.csv`, `env_*.json`, mandatory `renderer_kind` tag |
| `compositor/` + `relay/compositor/` (`cpu_rgb.py`, `gpu_compositor.py`, `present.py`, `barcode_probe.py`, `registry.py`) | P2, P3, P4B | CPU RGB8 oracle, OpenGL GPU compositor, direct GPU present through an OpenGL window (ADR-021), trait-based compositor selection, GPU compositor by default when playing (ADR-030) | Presented picture equals the surface output, 0 readbacks, same-backend pixel diff (`MAE <= 1.5/255`, `SSIM >= 0.995`), barcode 0 tearing/stale, 10k-frame soak |
| `relay/portal/` (`transforms.py`, `geometry.py`, `theme.py`, `depth.py`, `oblique.py`) | P2 (`geometry`) / P3 | Camera pose and motion (one yaw/pitch → quaternion conversion, ADR-024), unified `PortalProjector`, rigid `SE(3)` `T_AtoB`, corrected Lengyel oblique clip, frustum-corner guard, planar `-z` depth linearization | Round-trip `< 1e-5`, backward crossing, 0 magenta leak, `<= 1 px` pillar occlusion |
| `docs/protocol-v1.0.md`, `schemas/` | P2 (`v0.2`) → P4A (`v1.0`) | Length-prefixed JSON framing (`MAX_CONTROL_MSG=1 MiB`), `inline_planes[]` (`64 MiB`), `SharedSurfaceDesc`, capability traits, error codes (`1000–5999`), version rules (an adapter announces the minimum it needs and offers the rest as capabilities; the host confirms what it uses). `v1.0` is final, by the user's decision, after a third engine, Unity, had run with it over the CPU path and with its GPU messages *(ADR-025)* | Fuzz suite with fixed seeds, every live message against its schema, schema lock, `--protocol v0.1` shim |
| `sdk/adapter_template/`, `tools/relay_conformance.py`, `tools/check_adapters.py` | P4A | Developer template + `adapter.json`, basis helpers, C interop header, automated conformance & RGB axis-marker validator (all checks described for adapter authors), adapter discovery for CI | Clean-dir conformance pass and round trip, zero-edit proof with an adapter made at test time, `adapter.json` trait match, LH-basis mock and a Node.js adapter in CI |
| `configs/doorway_90.json`, `tools/_phase3_checks.py`, `tools/verify_phase3_win32.py` | P3 | Doorway in a side wall; picture and walk checks shared by the tests, the Phase 3 hardware runner and `tools/verify_unity_win32.py` | Outlines `<= 1 px`, 0 magenta, walks forwards, backwards and at `+35°` pitch at both doorways |
| `sun/`, `moon.py` (`adapters.json`) & `adapters/<engine>/adapter.json` | P0 → P4B | Independent engine adapters (`Sol`, `Lune`, `Vespera`, future engines) supporting `--transport gpu` and `--transport cpu` | Pairwise matrix (`Sol↔Lune`, `Sol↔Vespera`, `Lune↔Vespera`) + Engine Capability Gap matrix |
| `relay/graph.py`, `configs/triple_sol_vespera_lune.json` | P4B | Arbitrary `N`-world `worlds[]`/`portals[]`/`links[]` router, depth-1 visibility culling (`skip_render`), config-driven `hud_kv` | Uncut 3-world live trip (`Godot → Unity → Panda3D → Unity → Godot`) |
| `relay/session/handoff.py`, `tests/test_handoff_faults.py` | P5 | Authoritative 2PC handoff FSM (`APPROACHING` → `FREEZING` → `COMMITTING` → `AWAITING_ACK` → `ACTIVE_DEST`), `input_epoch`, OS input suppression, rollback & `EMERGENCY_EXIT` | Fault injection at every state, 0 dual-input timestamps, uncut native round trip |
| Phase 6 Experiments *(strictly gated)* | P6 (after P4A+4B+5) | Single rigid-body 2PC (`6.1`), spatial audio (`6.2`), multi-actor (`6.3`), LAN mTLS + NVENC (`6.4`), scaled/tilted portals (`6.5`) | Opt-in feature flags; P6.5 scales `near_m`, `far_m`, `clip_bias`, and velocity by `s_{A→B}` |

### Wire & Surface Data Contracts Summary

| Contract | Plane | Key Fields | Defined In |
| :--- | :--- | :--- | :--- |
| **Control Frame (`v0.2` / `v1.0`)** | Control | `uint32_le payload_len` + UTF-8 JSON (`<= 1 MiB`), followed by ordered `inline_planes[]` (`<= 64 MiB`) on CPU fallback only | [`ROADMAP.md` §5, §7](../ROADMAP.md) |
| **`hello` / `hello_ack`** | Control | `protocol_version`, `adapter_id`, `RELAY_AUTH_TOKEN` proof, `pid`, `adapter_luid`/`device_uuid`, `capabilities` (`transports`, `sync_kinds`, `origin`, `colorspace`, `depth_formats`, `oblique_clip`, `control_mode`, `platforms`), `theme`, `selected_transport`, `projection?` (`near_m`, `far_m`) | [`ROADMAP.md` §5, §7](../ROADMAP.md) |
| **`SharedSurfaceDesc` (`surface_init`)** | Control + OS Handle | `surface_id`, `plane` (`color` \| `depth`), `transport`, `format` (`R8G8B8A8_UNORM` \| `R32_SFLOAT`), `colorspace` (`srgb_encoded_unorm`), `origin`, `handoff_layout`, `slot_count=3`, `slots[]`, `sync_kind`, depth metadata (`depth_range`, `reversed_z`, `infinite_far`, `near_m`, `far_m`) | [`ROADMAP.md` §5, §6](../ROADMAP.md) |
| **`frame_req` / `frame_resp` / `slot_release`** | Control | `frame_id`, `sim_time_s`, `dt_s`, `active`, `skip_render`, `camera` (`x`, `y`, `z`, `yaw`, `pitch`; optional for adapters: `rot_quat`, `vel`, `ang_vel`, `fov_v_deg`; near and far are in `hello_ack.projection`), `oblique_clip_plane?`, `surface_slot`, `fence_value`, `release_fence_value`, `hud_kv`, `telemetry?`, `request_depth?`, `projection?` | [`ROADMAP.md` §5, §7](../ROADMAP.md) |
| **Handoff Messages (`v1.1` / `v1.0` ext)** | Control | `handoff_prepare`, `handoff_ready`, `handoff_freeze` / `handoff_freeze_ack`, `handoff_commit`, `handoff_ack`, `handoff_finalize`, `handoff_abort` (`reservation_id`, `crossing_seq`, `input_epoch`, `held_actions[]`) | [`ROADMAP.md` §9](../ROADMAP.md) |

> For detailed engineering milestones, ADRs, risk mitigations, and exit criteria, see [`ROADMAP.md`](../ROADMAP.md). For agent execution protocols, invariants, and module handoff contracts, see [`docs/SYSTEM_DESIGN_AGENTS.md`](SYSTEM_DESIGN_AGENTS.md).
