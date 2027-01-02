# Relay — Engineering Roadmap (`v0.1` → `v1.0+`)

> **Status:** Living engineering roadmap anchored to [`docs/handoff-v0.1.md`](docs/handoff-v0.1.md) and commit `dd57c7f` (v0.1 baseline).  
> **Revision:** v1.2 (incorporates Vision/Scope, Protocol/Architecture, Systems/Graphics audit fixes, and modular capability-trait & drop-in adapter plugin architecture — ADR-015; Godot D3D12 render-target contract & dual-peer hardware gates — ADR-016; frame watchdog semantics & Step 2A soak correction — ADR-017; soak memory/VRAM gates & like-for-like benchmark — ADR-018; near/far agreement for depth sessions — ADR-019; exit clipping — ADR-020; direct GPU present through an OpenGL window — ADR-021; render only on request — ADR-022; doorways and worlds by id — ADR-023; camera pose, pitch and the 90° doorway — ADR-024; protocol v1.0 as built, its versions and its schema lock — ADR-025; occlusion on by default when playing — ADR-026; shared GPU depth plane — ADR-027; the Unity adapter — ADR-028; its GPU path — ADR-029; GPU compositor by default when playing — ADR-030).  
> **Current Phase:** Phase 1 **Complete** → Phase 2 **Complete**: on commit `2caa418` Step 2A passes 8/8 and Step 2B 9/9 gates on `[HW: RTX 3060 Ti]`, with Sun drawing only on request (ADR-022) → Phase 3 **Complete**: on commit `fdffaa0` its hardware runner `-VerifyPhase3` passes 12/12 gates on the same GPU, with depth shared on the GPU (`W3.1`, ADR-027): at 1080p occlusion adds `0.26 ms` to a frame. Phase 4A **Complete**: the Unity world Vespera passes `-VerifyUnity` on the same GPU, over the CPU path at `fdffaa0`, with colour and depth shared on the GPU at `bbfc33e` (at 1080p a frame with Sol takes `3.74 ms`), and with walks in both directions and picture checks at `62bcedc`. Protocol v1.0 is final, by the user's decision; Unity on Linux is still open. Next: Phase 4B. By the user's decision, Phase 4A started before Phases 2 and 3 had passed their last `[HW]` runs  
> **Target Platform:** **Windows (RTX 3060 Ti priority)**; **Linux** supported for cross-platform engines and CI.

---

## 1. Vision, Non-Negotiable Invariants & Prior Art

### Core Vision

Relay is a reusable portal runtime connecting **separately running game engines** so distinct games feel like neighboring places. Walk up to a doorway in a sunlit courtyard and see a midnight observatory from the correct perspective. Step sideways and see behind a pillar on the far side. Start a rotating mechanism in the observatory, walk back into the courtyard, and watch it keep turning through the doorway. Run backward through the opening and emerge still facing the courtyard at the same speed. Cross without a loading screen, then turn around and see the original world still running.

The **long-term demo** is a single uninterrupted trip through **three independently running games**, each preserving its own visual style, rules, and save state (illustrative: stylized forest cabin → realistic survival game → submerged gateway into an underwater world). Sol (Godot) and Lune (Panda3D) are the current test bed, not the final destination.

The **first useful release** lets a developer download an adapter template, connect a new scene, pass automated conformance checks, and demonstrate a seamless round trip.

### Non-Negotiable Invariants

Every PR, architecture decision, and phase transition MUST uphold these invariants:

1. **Separate processes, live worlds:** Engines run in independent OS processes and continue simulating whether active or viewed through a doorway. No merging games into a single engine process.
2. **One adapter per game, zero pair-specific host edits:** Adding a third game requires **one new adapter** that can pair with either existing world via configuration—no host branching by game name, no edits to existing adapters.
3. **Local state boundary:** Inventories, quests, combat, AI, and save files remain strictly local to each game until a specific pair explicitly agrees on a translation contract. Relay does not prescribe a universal gameplay schema.
4. **Playable build at every phase:** Every completed phase leaves a runnable, interactive demo from the repository root.
5. **CPU RGB golden reference preserved:** The packed RGB8 CPU path (`--transport cpu`, originating in v0.1) MUST remain working forever as the correctness oracle and visual pixel-diff baseline for GPU, depth, and protocol changes.
6. **Hardware vs. software provenance:** Every benchmark, FPS claim, and CI report MUST declare whether it ran on real GPU hardware (e.g., `[HW: RTX 3060 Ti]`) or software rendering (e.g., `[SW: llvmpipe]`, `[SW: WARP]`). Software frame counts validate correctness, never speed.
7. **Windows RTX 3060 Ti priority:** Architecture decisions optimize first for Windows desktop GPU interop on the target RTX 3060 Ti PC, while keeping Linux cross-platform builds and CI healthy via documented fallbacks.
8. **Prior art honesty:** No claim of first invention. Relay builds on the context demonstrated by **DryxioGTA's GTA trilogy multiverse demo** (traversable portals inside a shared process) and **Minecraft × GTA V Passthrough** (cross-game compositing). Relay's research question is how much portal runtime infrastructure can be cleanly reused across unrelated engines. Relay is completely independent of any earlier phone GPU experiment.

---

## 2. Roadmap Overview

```mermaid
flowchart LR
    P0["Phase 0: Prove the Illusion (COMPLETE)"]
    P1["Phase 1: Windows Perf Baseline (COMPLETE)"]
    P2["Phase 2: GPU Frames & Framing v0.2 (COMPLETE)"]
    P3["Phase 3: Convincing Rigid Doorway (COMPLETE)"]
    P4A["Phase 4A: Protocol v1.0 & Pair Matrix"]
    P4B["Phase 4B: 3-World Live Trip"]
    P5["Phase 5: Native Control Transfer"]
    P6["Phase 6: Optional Experiments (GATED)"]

    P0 --> P1 --> P2 --> P3 --> P4A --> P4B --> P5 --> P6
```

| Phase | Name | Status | Primary Proof | Key Deliverable |
| :--- | :--- | :--- | :--- | :--- |
| **0** | Prove the illusion | **Complete** | Two separate engines, live doorway, round-trip crossing & persistent scores | `relay.py`, `moon.py`, `sun/`, `adapters.json`, `test_geometry.py` |
| **1** | Windows performance baseline | **Complete** | `[HW: NVIDIA GeForce RTX 3060 Ti, Driver 595.71, 640x360]` baseline (`e2e` p50 `38.707 ms`, CPU compositing `82.9%`, all 6 GL interop exts present) | Dynamic resolution args, non-blocking recv, CSVs, [`docs/phase1-decision-memo.md`](docs/phase1-decision-memo.md) |
| **2** | Keep frames on the GPU | **Complete** | `[HW: NVIDIA GeForce RTX 3060 Ti, Driver 595.71]` commit `2caa418`. Step 2B **PASS** (9/9), presented at `640x360` / `1280x720` / `1920x1080`: `gpu p50 3.363` / `3.542` / `3.815 ms` vs `cpu p50 6.473` / `25.533` / `63.845 ms` (`1.92x` / `7.21x` / `16.74x`), kill recovery `40.75 ms`. Step 2A **PASS** (8/8; one settled step of host handles, confirmed flat over 10,000 more frames), presented `640x360`: `p50 5.241 ms`, `p95 7.081 ms`, kill recovery `30.55 ms`. Both: `SSIM >= 0.99995`, `0` tearing/stale in `1000` checks, also in a presented session, `0` readbacks, flat memory and VRAM | Framing v0.2 + `hello`/`hello_ack`, modular `relay/` split + trait registry, GPU shader compositor, ring FSM, Step 2A `moon` zero-copy + [`docs/phase2-step2a-report.md`](docs/phase2-step2a-report.md), [`docs/phase2-step2b-report.md`](docs/phase2-step2b-report.md), Step 2B `sun/gdext/` C++17 D3D12 GDExtension + `sun/world.gd` producer + generic `gpu_args` + `tools/verify_phase2_step2b_win32.py` |
| **3** | Make the doorway convincing | **Complete** (`W3.1` occlusion with depth shared on the GPU, `W3.2` exit clipping, `W3.3` doorways anywhere, worlds by id and swept crossing, `W3.4` looking up and down and `W3.5` the 90° doorway pass 12/12 gates on `[HW: RTX 3060 Ti]` at `fdffaa0`, [`docs/phase3-report.md`](docs/phase3-report.md); the user also played the 90° doorway by hand, before the shared depth plane existed; known limit: the recessed portal-frame lip of `W3.2` is not built, so an object within about 4 cm behind the exit can show while crossing) | Depth occlusion, exit-plane clip, rigid `SE(3)` doors, pitch, oblique & backward crossing | `R32_SFLOAT` depth, corrected Lengyel clip, string-ID portals, 90° door |
| **4A** | Prove the adapter model (pairs) | **Complete** (everything that needs no Unity works on `[SW]`: protocol document, schemas for all messages, fuzz suite, drop-in manifests, SDK, conformance suite, adapter discovery in CI, zero-edit proof with a test adapter; **the Unity adapter passes all 17 conformance checks and round trips with Sol and Lune on `[HW: RTX 3060 Ti]` at `bbfc33e`, over the CPU path and with shared colour and depth, and at `62bcedc` walks in both directions and the picture checks of Phase 3, [`docs/phase4a-unity-report.md`](docs/phase4a-unity-report.md); protocol v1.0 is final; still open, outside the exit criteria: Unity on Linux**) | Godot ↔ Unity and Panda3D ↔ Unity using same Unity adapter, zero host/peer edits | Protocol v1.0 freeze, JSON Schemas, SDK template, conformance suite, pair matrix |
| **4B** | Three-world uninterrupted trip | **In progress** (`relay/graph.py` N-node graph, depth-1 `skip_render` culling & 3-process RH+LH CPU trip landed) | Single uninterrupted trip across Godot, Unity & Panda3D simultaneously running | Non-recursive depth-1 3-world portal graph, visibility culling, live 3-engine demo |
| **5** | Transfer control between actual games | **In progress** (`relay/session/handoff.py` 2PC FSM & `tests/test_handoff_faults.py` landed) | Native controls on both sides, backward crossing, single input owner, crash rollback | Game rubric, `freeze`+2PC handoff FSM, `input_epoch` + OS input suppression, fault tests |
| **6** | Optional experiments | Gated *(see note)* | Deferred until Phases 4A, 4B & 5 exit criteria pass | Rigid-body 2PC, spatial audio, multi-actor, LAN, scaled/tilted portals |

> **Intentional tightening note:** [`docs/handoff-v0.1.md:69`](docs/handoff-v0.1.md#L69) suggested Phase 6 experiments could wait until the three-engine adapter test passed. This roadmap **tightens** the gate to require **Phase 4A, Phase 4B, and Phase 5** completion before starting Phase 6, keeping core focus on the seamless three-game trip and native control handoff first.
>
> **Companion documentation (referenced from [`README.md`](README.md)):** [`docs/handoff-v0.1.md`](docs/handoff-v0.1.md) holds the immutable v0.1 handoff archive; `docs/SYSTEM_DESIGN.md`, `docs/SYSTEM_DESIGN_AGENTS.md`, and `environments/README.md` capture visual design, agent contracts, and host setup guides as they are authored.

---

## 3. Phase 0 — Prove the Illusion *(Complete)*

### Goal

Prove the core illusion end-to-end with two unrelated engines running in separate OS processes, connected by a minimal host that owns motion, portal projection, input, and compositing.

### Verified Baseline & Source Inventory

| File | Role | Key Facts (Verified Against Current Repo) |
| :--- | :--- | :--- |
| [`relay.py`](relay.py) | Host, traversal, TCP broker, CPU RGB compositor | `640×360`, 60° vFOV (`F = 311.77 px`), `HALF = 1.65 m`, height `3.5 m`, eye `1.6 m`; pygame-ce `1152×648` window @ 60 Hz cap; `Player` swept crossing on `z = 0` |
| [`sun/project.godot`](sun/project.godot) | Godot 4 project config (`Sol`) | `config_version=5`, `640×360`, `vsync_mode=0`, `resizable=false`, `renderer/rendering_method="gl_compatibility"` |
| [`sun/world.gd`](sun/world.gd) | Godot 4 adapter (`Sol`) | `SceneTree` script; amber courtyard, 4 spinning rings, 3 cyan gems at `z = 7 + |x|`; `camera.near = 0.025`, default `far = 4000.0`; `StreamPeerTCP` |
| [`moon.py`](moon.py) | Panda3D adapter (`Lune`) | Offscreen `ShowBase`, `framebuffer-srgb false`, `RTMCopyRam` color readback; blue observatory, 3 orbital rings, 3 amber gems at `z = 6 + |x|`; `setNearFar(0.025, 200)` |
| [`adapters.json`](adapters.json) | Static 2-entry manifest | `sun` (`bottom_up: false`, `--audio-driver Dummy`, `--position 0,0`), `moon` (`bottom_up: true`) |
| [`test_geometry.py`](test_geometry.py) | Unit tests (5 tests) | `test_blocked`, `test_sweep`, `test_velocity`, `test_back`, `test_off_axis` |
| [`requirements.txt`](requirements.txt) | Python dependencies | `pygame-ce>=2.5,<3`, `numpy>=1.26,<3`, `panda3d>=1.10.15,<1.11` |

#### Coordinate & Wire Contract (`v0.1`)

- **Canonical space:** Meters, right-handed Y-up (`+X` right, `+Y` up, `-Z` forward at `yaw = 0`), eye height `1.6 m`, vertical FOV `60°`, forward vector `(sin(yaw), 0, -cos(yaw))`.
- **Walkable half-space:** Each scene occupies `z > 0` and keeps `z < 0` clear so the opposite virtual camera at `(-x, 1.6, -z)` looking inward is unobstructed.
- **Startup auth:** Host binds `127.0.0.1:0` (25 s listen timeout), generates 24-hex token (`secrets.token_hex(12)` at [`relay.py:96`](relay.py#L96)), appends `<port> <token>` to each command (`--` delimiter for Godot). Adapter sends `<id> <token>\n` (ASCII, ≤ 80 bytes).
- **Per-tick request (host → adapter, NDJSON):** `{"id": int, "t": float, "x": float, "z": float, "yaw": float, "active": bool}\n`.
- **Per-tick reply (adapter → host):** `<id> <score> <byte_count>\n` + exact `691,200` bytes packed `RGB8` (`640 × 360 × 3`).
- **Verification provenance:**
  - Reported in [`docs/handoff-v0.1.md:27,85`](docs/handoff-v0.1.md#L27): `[SW: Linux software rendering]` — Godot 4.8, Panda3D 1.10.16, pygame-ce 2.5.9; 5 geometry tests passed; `relay.py --check` rendered **78 paired frames** (8 interactive + 4 spawn + 1 angled + 26 forward + 33 return + 6 pickup checks), crossed twice, and finished with scores `[3, 3]`.
  - Re-verified directly in this environment: `[SW/Headless: Linux Python 3.12.16, numpy 2.6.0, panda3d 1.10.16, pygame-ce 2.5.9, SDL 2.32.10]` — `test_geometry.py` passed **5/5 in 0.034 s**. (`relay.py --check` was not re-run in this headless roadmap pass; Windows, NVIDIA hardware, 1080p, and 60 FPS remain **unverified**.)

### Known Limitations & Technical Debt in `v0.1`

| # | Limitation / Subtle Bug | Exact Location | Addressed In |
| :--- | :--- | :--- | :--- |
| L1 | Synchronous GPU→RAM readback on every frame (`RTMCopyRam` + `getRamImageAs("RGB")`; `get_texture().get_image()` + `convert(FORMAT_RGB8)` + `get_data()`). | [`moon.py:29,104`](moon.py#L29), [`sun/world.gd:97-99`](sun/world.gd#L97-L99) | Phase 2 |
| L2 | Bulk raw pixels sent over TCP loopback (`1.38 MB/pair` @ 360p; `746.5 MB/s` @ 1080p60 before copies) plus ≥ 4 CPU buffer copies on host (`copy()`, `tobytes()`, `frombuffer()`, `convert()` + `scale()`). | [`relay.py:141-148,187`](relay.py#L141-L148) | Phase 2 |
| L3 | Hardcoded 2-world assumptions: `while len(self.links) < 2`, `images[1 - p.side]`, 2-tuple facade palette, HUD `SHARDS {score} / 6`, window caption `"RELAY / Sol + Lune"`. **Fixed** (`W3.3`, ADR-023): state is keyed by `world_id`; names, colors and goals come from the manifests; `--config` runs any pair. The interactive app still shows two worlds (Phase 4B). | [`relay.py:77-80,108,145,147,164,198`](relay.py#L108) | Phase 3 (string IDs) / 4A–4B |
| L4 | Hardcoded `z = 0` plane, 180° Y half-turn, `pitch = 0`, `roll = 0`, `eye_y = 1.6`, and `x ∈ [-3, 3], z ∈ [0.001, 11]` clamp. **Fixed for `v0.2+`** (`W3.3`): any upright doorway pose and height, bounds per world, pitch since `W3.1`; the old values are the defaults. `roll = 0` stays (Phase 6.5), and `v0.1` cannot carry height or pitch. | [`relay.py:27-46,49-85`](relay.py#L27-L46) | Phase 3 |
| L5 | No depth buffer transport → foreground pillars cannot occlude the doorway. **Fixed for `v0.2+`** (inline CPU depth, or a shared texture on `gpu_win32_nt`, `W3.1`, verified on `[HW: RTX 3060 Ti]`; on by default when playing, ADR-026 and ADR-027); by design unchanged with `--no-occlusion`, on `v0.1` and in the scripted modes unless asked. | [`relay.py:143-147`](relay.py#L143-L147) | Phase 3 |
| L6 | No oblique near-plane clipping → geometry in `z < 0` blocks the virtual exit camera. **Fixed for `v0.2+` with `--exit-clip`** (`W3.2`, ADR-020) for worlds whose adapter has a clip mode; by design unchanged without the flag and on `v0.1`. | [`docs/handoff-v0.1.md:110`](docs/handoff-v0.1.md#L110) | Phase 3 |
| L7 | Camera far-plane mismatch: Panda3D `far = 200` vs Godot default `far = 4000`. **Fixed whenever depth is on or the planes are set** (`hello_ack.projection`, ADR-019); otherwise, and on `v0.1`, each world keeps its own planes, so the images of `--check` do not change. | [`moon.py:27`](moon.py#L27), [`sun/world.gd:26-27`](sun/world.gd#L26-L27) | Phase 3 |
| L8 | Fragile TCP framing: Godot `put_data()` ignores partial writes; `relay.py` assumes `stream.read(size)` returns full frame; Godot `buffer += get_utf8_string(...)` breaks on coalesced JSON or split UTF-8. | [`sun/world.gd:75-78,100-101`](sun/world.gd#L75-L78), [`relay.py:141`](relay.py#L141) | **P1** (partial/short I/O) & **P2** (len-prefix) |
| L9 | Always renders both engines even when 0 aperture pixels are visible. | [`relay.py:129-131`](relay.py#L129-L131) | Phase 1 (measure) / P2–P4B (`skip_render`) |
| L10 | Godot uses `gl_compatibility` (OpenGL 3.3 / ANGLE), not Vulkan/D3D12, and opens a visible `640×360` desktop window (`--position 0,0`). | [`sun/project.godot:10`](sun/project.godot#L10), [`adapters.json:3`](adapters.json#L3) | Phase 2 |
| L11 | Panda3D 1.10.16 defaults to OpenGL (`pandagl`) and has no native D3D11/D3D12 or production Vulkan display module (only legacy `pandadx9`). | [`moon.py:12-20`](moon.py#L12-L20) | Phase 2 |
| L12 | Vertical flip handled on CPU (`data[::-1]`) via `bottom_up` manifest flag. | [`adapters.json:2,4`](adapters.json#L2-L4), [`relay.py:142`](relay.py#L142) | Phase 2 |
| L13 | `mask()` and `facade()` duplicate ray-plane intersection math instead of sharing a single `PortalProjector`. **Fixed** (`W3.3`). | [`relay.py:49-85`](relay.py#L49-L85) | Phase 3 |
| L14 | No protocol version, capability negotiation, heartbeat, or child process supervision (`terminate` waits 1 s, no Job Object / `PR_SET_PDEATHSIG`, no `proc.poll()` during accept). | [`relay.py:108-125,150-159`](relay.py#L108-L125) | **P1** (supervision) / **P2–P4A** (protocol) |
| L15 | `check()` writes `sol.png`, `angle.png`, `lune.png` directly into the current working directory. | [`relay.py:212,215,228`](relay.py#L212) | Phase 1 |
| L16 | No engine-native player or input ownership transfer; host owns all movement and blits into a separate pygame window. | [`relay.py:162-204`](relay.py#L162-L204) | Phase 5 |
| L17 | `Player.move()` checks `abs(at) < HALF - 0.14` against segment intersection only (no capsule collision against jambs; post-crossing clamp runs on `nx, nz` even for huge `dt`). **Fixed** (`W3.3`): swept motion with sliding, in every session. | [`relay.py:34-46`](relay.py#L34-L46) | Phase 3 |
| L18 | Undocumented negated-yaw basis mapping duplicated across adapters (`-req.yaw` in Godot, `-degrees(yaw)` in Panda3D). **Fixed** (`W3.4`, ADR-024): the convention and each engine's row are documented and tested, and `camera_rotation` checks any adapter for it. Each adapter still converts for its own engine. | [`sun/world.gd:82`](sun/world.gd#L82), [`moon.py:90`](moon.py#L90) | Phase 3 / Phase 4A |
| L19 | Sequential `stream.readline` / `read` loop waits on adapter 0 then adapter 1 (renders overlap, but host cannot tell which adapter actually finished first). | [`relay.py:129-142`](relay.py#L129-L142) | Phase 1 |
| L20 | Audio is disabled in both adapters (`--audio-driver Dummy`, `audio-library-name null`). | [`adapters.json:3`](adapters.json#L3), [`moon.py:16`](moon.py#L16) | Phase 6 |
| L21 | Hardcoded `640×360` resolution in `relay.py`, `moon.py`, and `sun/project.godot` prevents `720p`/`1080p` probing without code edits. | [`relay.py:11`](relay.py#L11), [`moon.py:15`](moon.py#L15), [`sun/project.godot:5-6`](sun/project.godot#L5-L6) | Phase 1 |
| L22 | Auth token passed on CLI (`sys.argv[2]` / cmdline user args), potentially visible in OS process listings; `adapters.json` has no per-platform command map. | [`relay.py:101-107`](relay.py#L101-L107), [`adapters.json`](adapters.json) | Phase 2 / Phase 4A |

---

## 4. Phase 1 — Establish a Windows Performance Baseline *(Complete)*

> **Verified Result (`[HW: NVIDIA GeForce RTX 3060 Ti, Driver 595.71, 640x360]`):** Recorded `1080` non-warmup frames (`180` warmup discarded, `3` runs, `uncapped`) — `e2e_frame_ms` p50 **`38.707 ms`**, p95 **`48.048 ms`**, p99 **`52.026 ms`**; host CPU compositing **`32.089 ms` (`82.9%`)** with `facade_trim_ms = 26.134 ms`; `hidden` (`36.526 ms`) vs `fullscreen` (`38.541 ms`) = **`0.95x`**; `sun_total` **`2.687 ms`** vs `moon_total` **`3.663 ms`** (`moon_render_ms` `2.572 ms` vs `sun_render_ms` `0.464 ms`, `5.55x`); all 6 Windows GL interop extensions confirmed present on Driver `595.71` (`shm_staging` contingency formally NOT needed). Full analysis and locked W1.6 decisions: [`docs/phase1-decision-memo.md`](docs/phase1-decision-memo.md).
>
> **Priority rule:** The **minimum viable baseline** (W1.1–W1.4 yielding a valid RTX 3060 Ti `bench_frames.csv` across 3 runs × 3 regimes + Phase 2 decision memo) takes strict priority over benchmark tooling polish or fancy charts.

### Goal

Quantify exactly where frame time goes on the target **Windows RTX 3060 Ti** PC across the existing v0.1 pipeline *before* committing to Phase 2's GPU interop stack. Distinguish overlapping per-adapter render/readback time from true end-to-end host frame time.

### Prerequisites

- Phase 0 complete.
- Access to the target Windows PC (RTX 3060 Ti, 64-bit Python 3.12, Godot 4.x executable, `.venv` from [`requirements.txt`](requirements.txt)).
- Graphical desktop session active (do not minimize the Godot window: Godot then draws nothing and answers no request. Its minimize button is removed, `window/size/minimize_disabled`, which has not been checked on Windows).

### Concrete Workstreams & Sub-Tasks

1. **W1.1 — Transport I/O hardening, dynamic resolution & process supervision** *(fixes L8 partial/short I/O, L14 supervision, L15, L21)*
   - Harden `sun/world.gd` writes with a `put_partial_data()` retry loop until all bytes are sent (or error/disconnect) so `720p`/`1080p` frames never silently truncate.
   - Harden `relay.py` reads with explicit `recv_exact()` / `bytearray` accumulation loops (never assuming a single `read(size)` returns the full frame).
   - Add `--width` and `--height` CLI flags to `relay.py`, `moon.py` (`loadPrcFileData` `win-size`), and `sun/world.gd` (viewport/window size resize, recalculating `F` dynamically in `relay.py`).
   - Add `--out-dir` flag to `relay.py --check` so preview images do not clutter the repository root.
   - **Process supervision & cleanup (baseline):**
     - Redirect child `stdout`/`stderr` to files under `--out-dir/logs/<id>.log` (never undrained OS pipes that can deadlock).
     - Poll `proc.poll()` inside the `accept()` loop so an early child crash fails immediately instead of stalling 25 s.
     - On **Windows**, attach child processes to a Win32 Job Object with `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`. On **Linux**, spawn with `start_new_session=True` and/or `PR_SET_PDEATHSIG(SIGTERM)` and tear down via bounded `terminate(timeout=2) → kill() → wait()`.
2. **W1.2 — Windows bring-up & renderer identity capture**
   - Run `test_geometry.py` and `relay.py --check --out-dir artifacts/phase1` on Windows RTX 3060 Ti.
   - Capture system metadata JSON once per run: OS version/build, CPU model, GPU name & VRAM, NVIDIA driver version, active display refresh rate, Python / numpy / Panda3D / pygame-ce / Godot versions, power mode.
   - Query the **actual active graphics API and GPU renderer string** inside each adapter (Godot `RenderingServer.get_video_adapter_name()` + `get_video_adapter_api_version()`; Panda3D `gsg.getDriverRenderer()` + `gsg.getDriverVendor()` + display pipe name) and probe available interop extensions (`GL_EXT_memory_object_win32`, `GL_EXT_semaphore_win32`, `WGL_NV_DX_interop2`, Godot Vulkan/D3D12 availability) to inform Phase 2's stack choice.
3. **W1.3 — High-resolution instrumentation (non-blocking socket I/O)** *(fixes L19)*
   - Replace sequential `makefile("rb")` reads with **raw non-blocking `socket.recv()` + per-socket `bytearray` buffers driven by `selectors`**, OR **one dedicated reader thread per adapter** pushing timestamped frames onto a queue. *(Do **NOT** mix `selectors` with `conn.makefile("rb")`, because Python's `BufferedReader` buffers ahead and breaks OS readiness notifications.)*
   - Instrument host stages with `time.perf_counter_ns()`. Record adapter-side *durations* (never raw cross-process timestamps) via optional opt-in telemetry header tokens.
4. **W1.4 — Deterministic benchmark camera path (`relay.py --bench`)**
   - Fixed simulation clock (`t = frame_idx / 60.0`), `--uncapped` flag (skips `clock.tick(60)` and excludes VSync/swapchain-acquire stalls from pipeline timing!).
   - Three coverage regimes (120 logged frames each after warm-up):
     - **`hidden` (`0%` aperture pixels):** Spawn at `(0, 4.3, side=0)`, yaw `= π` (facing away), strafe `x ∈ [-1.5, 1.5]`.
     - **`partial` (`~15%–40%` aperture pixels):** Oblique approach `(-2.2, 6.0) → (-0.4, 2.2)` with yaw sweep `-0.45 → +0.25 rad` + brief threshold pause `(0.0, 0.35)`.
     - **`fullscreen` (`~90%–100%` aperture pixels):** Centered `(0.0, 0.15, yaw=0.0)`, cross forward `(vz = -3.8)`, turn `180°`, pause, return.
5. **W1.5 — Warm-up, multi-run protocol & analyzer (`analyze_bench.py`)**
   - Discard first `60` frames (shader compilation, boost clocks, working-set warm-up).
   - **3 independent runs** (fresh subprocess launch each run) × **3 coverage regimes** at `640×360` baseline, plus 1 diagnostic probe each at `1280×720` and `1920×1080` if stable.
   - Sample background GPU/CPU utilization out-of-band (`nvidia-smi` 1 Hz polling).
   - Compute **median (p50), p95, p99, max, IQR** per stage and end-to-end; verify `host_wait_ms` tracks `max(adapter_total_ms)` — **never** `sum(adapter_total_ms)`.
6. **W1.6 — Phase 2 decision gate memo**
   - Select Phase 2's compositor API, Godot driver, Panda3D interop path, and first prototype producer directly from Phase 1's RTX 3060 Ti CSV + API probe.

### Technical Architecture & Telemetry Schema

#### Optional Opt-In Telemetry Reply Extension (`v0.1+telemetry`)

Preserve v0.1 defaults; enable only when `--bench` or `--telemetry` is passed:

- **Request field added:** `"telemetry": true` (ignored by unmodified v0.1 adapters).
- **Reply header (extended when adapter supports telemetry):**
  ```text
  <id> <score> <byte_count> [t_render_us t_readback_us t_convert_us t_ipc_send_us]\n
  <raw RGB8 bytes...>
  ```
  Host accepts either 3 tokens (legacy v0.1) or 7 tokens (instrumented).
- **Startup metadata:** written to `--out-dir/env_<id>.json` so the 80-byte v0.1 hello contract stays unchanged.

#### Per-Frame CSV Schema (`bench_frames.csv`)

| Column | Type | Unit | Definition |
| :--- | :--- | :--- | :--- |
| `run_id` | int | — | Run index (`1..3`) |
| `segment` | string | — | `hidden` \| `partial` \| `fullscreen` |
| `resolution` | string | px | e.g. `640x360`, `1280x720`, `1920x1080` |
| `renderer_kind` | string | — | `hardware` \| `software` \| `mixed` (MUST be explicitly set) |
| `frame_id` | int | — | Host `Session.serial` |
| `is_warmup` | int | 0/1 | `1` during first 60 discarded frames |
| `side` | int | 0/1 | Active world index |
| `aperture_px` | int | px | Count of `True` pixels in `mask(p)[0]`. In a presented frame with the GPU compositor and depth, it can still be the doorway without the objects in front of it (`aperture_exact` is `False`, ADR-027) |
| `aperture_frac` | float | 0..1 | `aperture_px / (W * H)` |
| `release_wait_ms` | float | ms | Host wait, before the requests, for the GPU to execute its last release signal (ADR-021); `0` without GPU peers. Missing in files from before ADR-021 |
| `dispatch_ms` | float | ms | Host time to serialize & send JSON requests to both adapters |
| `sun_render_ms` | float | ms | Godot scene update + render submit/draw duration (adapter-reported) |
| `sun_readback_ms` | float | ms | Godot `get_texture().get_image()` duration |
| `sun_convert_ms` | float | ms | Godot `convert(RGB8) + get_data()` duration |
| `sun_ipc_send_ms` | float | ms | Godot `put_partial_data()` loop duration (adapter-side write) |
| `moon_render_ms` | float | ms | Panda3D `renderFrame()` duration (adapter-reported) |
| `moon_readback_ms` | float | ms | Panda3D `getRamImageAs("RGB")` duration |
| `moon_convert_ms` | float | ms | Panda3D `tobytes()` copy duration |
| `moon_ipc_send_ms` | float | ms | Panda3D `sendall()` duration (adapter-side write) |
| `host_wait_first_ms` | float | ms | Dispatch end → first adapter completes full frame receipt |
| `host_wait_second_ms` | float | ms | First done → second (straggler) completes full frame receipt |
| `ipc_overhead_ms` | float | ms | `(host_wait_first_ms + host_wait_second_ms) - max(adapter_total_ms)` (queue/OS/loopback delta) |
| `straggler_id` | string | — | `sun` \| `moon` |
| `bytes_rx_total` | int | B | Total payload bytes received (`1,382,400` @ 360p) |
| `flip_ms` | float | ms | `data[::-1]` orientation normalization cost |
| `mask_ms` | float | ms | `mask(p)` ray-plane calculation |
| `copy_blend_ms` | float | ms | `images[side].copy()` + `np.copyto()` |
| `facade_trim_ms` | float | ms | `facade(out, p)` + trim coloring |
| `upload_scale_ms` | float | ms | `tobytes()` + `frombuffer()` + `convert()` + `scale()` |
| `present_ms` | float | ms | HUD blit + `pg.display.flip()` (note VSync state separately) |
| `e2e_frame_ms` | float | ms | Tick start → `pg.display.flip()` end (excluding idle `clock.tick` sleep) |
| `notes` | string | — | Conditions of the run, such as `uncapped;present=gpu;occlusion=off` (`occlusion` names the worlds with depth switched on, ADR-026) |

#### Overlapping Renderer Timeline

```text
Host tick: [dispatch]----[wait_first]---[wait_second]--[flip+mask+blend+facade+upload+present]
Sun:                 [render][readback][conv][ipc_send]
Moon:                  [render  ][readback][conv][ipc_send]  <-- straggler sets critical path
E2E critical path = dispatch + max(sun_pipeline, moon_pipeline) + ipc_overhead + host_composite + present
```

#### Phase 2 Decision Gates (Driven by Phase 1 CSV)

| Observed Phase 1 Signal (p50 / p95) | Interpretation | Primary Engineering Action |
| :--- | :--- | :--- |
| `readback_ms + convert_ms + ipc_send_ms + ipc_overhead_ms` ≥ 45% of `e2e_frame_ms` (or > 8 ms @ 1080p) | Readback & CPU transport dominate | **Prioritize Phase 2 zero-copy GPU textures immediately.** |
| `sun_render_ms` >> `moon_render_ms` (or vice versa) by > 2× | Asymmetric engine bottleneck | Profile straggler engine first; prototype Phase 2A with the straggler producer. |
| `hidden` `e2e_frame_ms` ≈ `fullscreen` `e2e_frame_ms` | Paying full cost for invisible portal | Add `skip_render` optimization for `aperture_px == 0` in Phase 2 (keep sim ticking!). |
| `mask_ms + facade_trim_ms + copy_blend_ms + upload_scale_ms` ≥ 30% of `e2e_frame_ms` | Host CPU compositing dominates | Move mask/facade/blend/upscale into Phase 2 GPU shader pass first. |
| `sun_render_ms` > 10 ms @ 360p on RTX 3060 Ti | Wrong GPU / GL driver overhead / VSync active | Verify renderer string (`env_sun.json`), power plan, and `vsync_mode=0`. |
| `p95 / p50 > 2.0` despite low median | GC / TCP buffering / OS scheduling jitter | Investigate chunking, Python GC pauses, and Windows timer resolution. |

### Key Risks & Mitigations

- **Hybrid GPU laptop picks iGPU or software renderer:** Log & inspect adapter vendor/name in `env_*.json`; document NVIDIA high-performance GPU override.
- **`clock.tick(60)` or VSync hides real throughput:** Add `--uncapped` for benchmarks and log `vsync_mode` explicitly.
- **Clock skew across Windows processes:** Compute durations strictly inside each process using `Time.get_ticks_usec()` (Godot) and `time.perf_counter_ns()` (Python/Panda3D).
- **Large frames stall/truncate in Godot `put_data()`:** Fixed upfront in W1.1 via `put_partial_data()` loop.

### Windows vs. Linux Test Strategy

| Check | Linux CI (Software) | Windows Local (`[HW: RTX 3060 Ti]`) |
| :--- | :--- | :--- |
| `test_geometry.py` | Runs every PR (headless) | Run once at baseline |
| `relay.py --bench --smoke` (10 frames, verifies CSV schema, dynamic `--width`/`--height`, child cleanup) | Runs under `Xvfb` + `[SW: llvmpipe]`; tags `renderer_kind=software`; **never** enforces ms thresholds | Smoke sanity check |
| Full 3-run × 3-regime benchmark (`640×360` + `720p`/`1080p` probe) | Optional sanity only | **Authoritative Phase 1 dataset** (`renderer_kind=hardware`) |

### Exit Criteria & Automated Acceptance Tests

- [ ] `test_geometry.py` passes (5/5) and `relay.py --check --out-dir artifacts/phase1` prints `PASS 78 paired frames ... [3, 3]` on Windows RTX 3060 Ti.
- [ ] Partial-write / short-read / dynamic `--width 1280 --height 720` smoke tests pass; killing a child during startup fails fast (< 2 s) and leaves **0 orphaned processes**.
- [ ] `bench_frames.csv` + `env_*.json` produced across **3 runs × 3 regimes** (`hidden`, `partial`, `fullscreen`) after discarding 60 warm-up frames.
- [ ] Report lists **median, p95, p99, max** for individual overlapping stages AND `e2e_frame_ms`, explicitly tagged `[HW: RTX 3060 Ti]` with driver/API/extension probe strings.
- [ ] Automated CSV validator (`validate_bench.py`) confirms valid schema, `renderer_kind`, `aperture_px == 0` on `hidden`, non-zero `aperture_px` on `partial`/`fullscreen`, monotonic `frame_id`.
- [ ] Written **Phase 2 Priority Decision Memo** selecting the concrete GPU stack and first producer for Step 2A.
- [ ] **Playable build preserved:** `python relay.py --godot <path>` still runs interactively.

---

## 5. Phase 2 — Keep Frames on the GPU *(+ Control Framing v0.2)* *(Active)*

> **W1.6 Locked Priorities ([`docs/phase1-decision-memo.md`](docs/phase1-decision-memo.md)):**
> 1. **GPU Shader Compositor first (`W2.3`):** Eliminates the measured `32.089 ms` (`82.9%`) CPU compositing bottleneck (`facade_trim_ms = 26.134 ms`).
> 2. **`skip_render` optimization** when `aperture_px == 0` (targets `hidden` vs `fullscreen = 0.95x`; keeps simulation ticking).
> 3. **Zero-copy GPU interop (`W2.2`/`W2.4`):** Step 2A targets `moon` (Panda3D) via `GL_EXT_memory_object_win32` + `GL_EXT_semaphore_win32` (all 6 Windows GL interop extensions confirmed present on Driver `595.71` → **`shm_staging` contingency formally NOT needed**), followed by Step 2B `sun` (Godot 4.8 `forward_plus`).
>
> **Workstream status:** `W2.1` **Complete** · `W2.2` **Complete** (`ring.py`, `d3d12_ring.py`, `win32_gl_interop.py`, `gpu_win32.py`, `gpu_linux.py`) · `W2.3` **Complete, verified on `[HW]`** (`moderngl` GLSL 330 shader compositor with mixed CPU + external GL texture composition, `--compositor {auto,gpu,cpu}`, `skip_render`, `--dump-frame`; direct present through an OpenGL window with `--present {auto,gpu,cpu}`, no CPU readback, ADR-021; Step 2B presents at `p50 3.363` / `3.542` / `3.815 ms` at 360p / 720p / 1080p) · `W2.4` **Complete: Step 2A passes 8/8 and Step 2B 9/9** on commit `2caa418`, with both worlds `ACTIVE` (`[HW: NVIDIA GeForce RTX 3060 Ti/PCIe/SSE2, GL 4.6.0 NVIDIA 595.71]`, [`docs/phase2-step2a-report.md`](docs/phase2-step2a-report.md), [`docs/phase2-step2b-report.md`](docs/phase2-step2b-report.md)); **Step 2B code** (`sun/gdext/relay_d3d12_interop.cpp`, `sun/gdext/build_win64.ps1`, `sun/relay_godot_interop.gdextension`, `sun/world.gd` zero-copy producer, generic `gpu_args`/`gpu_requires_file`, `tools/verify_phase2_step2b_win32.py`, Windows CI MSVC build + `sun/gdext/test_interop_warp.cpp` WARP copy test + `tests/test_phase2_step2b.py`). Earlier Step 2B runs failed: run 1 because Sun never delivered a GPU frame (ADR-016), run 2 in the handle soak, where a Moon stall met the old `100 ms` watchdog at frame `4559` (ADR-017). The stalls came from a memory leak in Moon, fixed since and confirmed on this hardware by the extended runners, which also gate private memory, VRAM, whole adapter process trees, crossing poses, stale frames after the kill, the playable build and `gpu` vs `cpu` at three resolutions (ADR-018) · `W2.5` **Complete** (`barcode.py` 16-bit tearing/stale detector + `--barcode-sweep` + pure-GPU scissor barcode stamping + Godot `CanvasLayer` barcode overlay).

### Goal

Eliminate CPU frame readbacks, CPU orientation flips, and TCP bulk pixel copies by sharing **host-allocated** GPU textures between engine processes and a GPU compositor on the same physical GPU adapter. Upgrade the control plane early to **length-prefixed JSON framing (`v0.2`)** with minimal `hello`/`hello_ack` negotiation (retaining a `--protocol v0.1` shim), and preserve `--transport cpu` as the golden reference.

**Discipline from handoff:** Implement and verify **Step 2A (one producer → GPU compositor)** before extending to **Step 2B (both engines)**.

### Prerequisites

- Phase 1 complete with RTX 3060 Ti baseline CSV, extension probe, and decision memo.

### Provisional Graphics API Inventory & Interop Strategy

| Process | Current `v0.1` API | Provisional Windows (`RTX 3060 Ti`) Strategy | Provisional Linux Strategy | Key Caveat |
| :--- | :--- | :--- | :--- | :--- |
| **Relay Host Compositor** | `pygame-ce` (SDL2 CPU blit) | Thin native module (`relay_compositor`, **Vulkan 1.3** or **D3D12** — finalized in P1 memo); **DXGI Flip Model** (`DXGI_SWAP_EFFECT_FLIP_DISCARD`) swapchain; C ABI / control pipe keeps Python GIL off the render/present path. **Built instead:** OpenGL compositor in Python (`moderngl`) presenting through an OpenGL window (ADR-021) | **Vulkan 1.3** (`VK_KHR_external_memory_fd` + `VK_KHR_external_semaphore_fd` / DMA-BUF) | Exclude VSync/acquire stalls when running `--uncapped`. |
| **Godot 4 (`Sol`)** | `gl_compatibility` (OpenGL 3.3 / ANGLE) | Upgrade to `forward_plus` (`d3d12` or `vulkan`). Render into a `SubViewport` of exactly the session resolution, independent of the small OS window, which samples it in every rendered frame (ADR-016); draw only when a frame is requested (ADR-022). **Host-allocated** shared texture imported via GDExtension + **1 VRAM-to-VRAM GPU copy/blit** on the render thread (`RenderingDevice`). Keep `gl_compatibility` profile intact for `--transport cpu` CI. | `vulkan` driver + `VK_KHR_external_memory_fd` import via same GDExtension | Godot viewport textures cannot be exported directly with external-mem flags, and `RenderingServer.frame_post_draw` is **CPU post-submit, NOT GPU-complete**—synchronize explicitly via `RenderingDevice`! |
| **Panda3D 1.10 (`Lune`)** | `pandagl` (OpenGL) | **No native D3D11/D3D12 or Vulkan backend in Panda3D 1.10.x** (only legacy `pandadx9`). Import host-allocated shared ring into `pandagl` via thin C++ shim: **Primary:** `GL_EXT_memory_object_win32` + `GL_EXT_semaphore_win32` (`GL_HANDLE_TYPE_D3D12_FENCE_EXT`). **Alt:** `WGL_NV_DX_interop2`. Perform 1 GPU-side blit from Panda3D's render target into the active ring slot. | `GL_EXT_memory_object_fd` + `GL_EXT_semaphore_fd` (`binary_semaphore_pair`, NOT timeline!) or EGL/DMA-BUF | Verify Windows GL extensions in a 100-line spike first. **Contingency only:** `shm_staging` (PBO async readback) is built **only if** the Panda3D GL interop spike fails on RTX 3060 Ti (never labeled zero-copy). |

### Concrete Workstreams & Sub-Tasks

1. **W2.1 — Modular `relay/` split, control framing `v0.2` & trait-based handshake** *(moved forward from Phase 4; fixes L8, L22; ADR-015)*
   - **Decompose monolithic `relay.py` into `relay/`** while preserving `relay.py` at the repo root as a 100%-compatible thin CLI/import facade (`Player`, `mask`, `facade`, `Session`, `W`, `H`, `U`, `V`, `HALF`, and `BENCH_COLUMNS` stay importable from `relay.py`):
     - `relay/transport/` — `framing.py`, `cpu_tcp.py`, `gpu_win32.py`, `gpu_linux.py`, `registry.py`
     - `relay/compositor/` — `cpu_rgb.py`, `gpu_compositor.py`, `registry.py`
     - `relay/portal/` — `geometry.py`, `depth.py` *(P3)*, `oblique.py` *(P3)*
     - `relay/session/` — `supervision.py` *(migrated from root `supervision.py`)*, `handshake.py`, `session.py`, `handoff.py` *(P5)*
   - Switch control plane framing to **`uint32_le payload_len` + UTF-8 JSON body** (`MAX_CONTROL_MSG = 1 MiB`) with a separate `MAX_INLINE_BYTES` limit (`64 MiB` default) when raw inline frames travel on `--transport cpu`.
   - Retain `--protocol v0.1` compatibility shim during transition.
   - Pass session auth token via `RELAY_AUTH_TOKEN` env var (fallback CLI flag for v0.1 shim); keep v0.1 `adapters.json` (`sun/`, `moon.py`) backward-compatible while supporting per-platform `command: {"windows": [...], "linux": [...]}` and drop-in `adapters/<name>/adapter.json` manifests.
   - Add minimal **`hello` / `hello_ack`** exchanging `protocol_version: "0.2.0"`, `pid`, GPU `adapter_luid` / `device_uuid`, and **composable capability traits** (`transports`, `sync_kinds`, `origin`, `colorspace`, `depth_formats`, `oblique_clip`, `control_mode`, `platforms`) — never hardcoded `engine_type` enums. `relay/transport/registry.py` and `relay/compositor/registry.py` select backends purely via trait negotiation (zero engine-name `if/elif` branches in `relay/`).
   - **OS-specific handle-transfer transport:**
     - **Windows:** TCP loopback (`127.0.0.1`) control plane (or Named Pipes) + `DuplicateHandle()` using `OpenProcess(PROCESS_DUP_HANDLE, False, child_pid)` (or restricted-DACL named NT handles). **Both** host and adapter MUST call `CloseHandle()` on their own NT handle copy **after** GPU import completes (do **NOT** use `DUPLICATE_CLOSE_SOURCE`, which can prematurely invalidate the source handle).
     - **Linux:** **`AF_UNIX` domain socket** (either as the control plane itself or a dedicated handle-setup sideband) using `SCM_RIGHTS` FD passing. *(Passing kernel FDs over TCP loopback is impossible on Linux.)*
2. **W2.2 — API probe, GPU adapter LUID matching & host-allocated ring**
   - Standardize on **host-allocated** triple-buffered texture rings (`SLOT_COUNT = 3`) imported into each producer, guaranteeing uniform format, usage flags, lifetime, and DACL security across engines.
   - Producer performs **1 VRAM-to-VRAM GPU copy/blit** from its internal render target into the assigned host-owned slot.
   - Enforce **strict `AdapterLuid` / `deviceUUID` match**; on mismatch emit `ERR_ADAPTER_MISMATCH` and fall back cleanly to `--transport cpu`.
   - Lock **color surface format & colorspace contract**: **post-tonemap, sRGB-encoded `u8` stored in `R8G8B8A8_UNORM`** (`colorspace: "srgb_encoded_unorm"`), sampled and blended with explicit sRGB rules matching the compositor swapchain.
3. **W2.3 — Host GPU compositor (`compositor/` wrapped by `relay/compositor/gpu_compositor.py`)**
   - Single fullscreen shader/compute pass performing analytic ray-plane portal mask, inset facade ribs, trim glow, UV vertical flip (`v = 1.0 - v` when `origin == "bottom_left"`, zero CPU cost!), and direct present without a CPU readback (OpenGL window; ADR-021 replaces the planned DXGI `FLIP_DISCARD`).
   - Used by default when someone plays, with a fallback to the CPU reference compositor; the scripted modes keep the reference unless asked (ADR-030).
   - Expose `--dump-frame <id> <path.png>` test hook (never used during normal gameplay).
   - Add `skip_render: true` hint when `aperture_px == 0` (if confirmed worthwhile by Phase 1 CSV; destination simulation still ticks!).
4. **W2.4 — Step 2A: First producer zero-copy prototype → Step 2B: Both engines**
   - Complete the 100-line Panda3D GL interop spike first (if Panda3D is selected) or Godot `RenderingDevice` spike.
   - Prove Step 2A end-to-end (sync, barcode, pixel-diff, handle lifetime) on one engine before connecting the second in Step 2B.
   - Transport CLI flags: `--transport auto|gpu|cpu` (**contingency only:** add `shm_staging` only if Panda3D GL interop spike fails on RTX 3060 Ti).
5. **W2.5 — GPU watchdog, timeout recovery & tearing/stale-frame barcode suite**
   - Implement host-side bounded fence-readiness polling / watchdog *before* queuing compositor GPU waits (prevents a crashed adapter from triggering Windows TDR / `DXGI_ERROR_DEVICE_REMOVED`!).
   - Add `--debug-frame-barcode` mode rendering a high-contrast 16-bit binary `frame_id` stripe inside each scene; drive rapid sinusoidal yaw sweeps (`±1.2 rad @ 3 Hz`, 500+ frames) and verify 0 tearing & 0 stale frames.
6. **W2.6 — Re-run Phase 1 benchmark**
   - Compare `cpu` vs `gpu` CSVs on RTX 3060 Ti at `640×360`, `1280×720`, and `1920×1080`.

### Technical Architecture & Synchronization Protocol

#### `SharedSurfaceDesc` (Host → Adapter over Control Plane)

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

*Linux DMA-BUF / Vulkan FD fields:* `transport: "gpu_linux_dmabuf"`, `device_uuid` populated, `handle` replaced by `fd_index` referencing `SCM_RIGHTS` ancillary array over `AF_UNIX`, and `drm_modifier` populated from exporter.  
*When `plane == "depth"` (Phase 3, ADR-027):* `format: "R32_SFLOAT"`, `colorspace: "none"`, `color_surface_id` names the color ring whose slots and fence it shares, and `sync` is empty. The values are linear metres, so the descriptor says nothing about an engine's depth range.

#### Supported Synchronization Modes (`sync_kind`)

| `sync_kind` | Where Used | Why Required |
| :--- | :--- | :--- |
| **`d3d12_fence` / `timeline_fence`** | D3D12/Vulkan native; Windows OpenGL via `GL_HANDLE_TYPE_D3D12_FENCE_EXT` + `GL_D3D12_FENCE_VALUE_EXT` | Single monotonic counter across triple-buffered ring; non-blocking pipelining |
| **`binary_semaphore_pair`** | Linux OpenGL `GL_EXT_semaphore_fd` and any GL driver lacking D3D12 fence interop | Standard `GL_EXT_semaphore` **cannot** import Vulkan timeline semaphores; uses per-slot `write_done[slot]` + `read_done[slot]` binary semaphores |

*(Note: `IDXGIKeyedMutex` is permitted only as a throwaway D3D11 prototype with bounded `100 ms` timeout.)*

#### Strict GPU Sync Ordering & Crash-Safe Slot Lifecycle

```mermaid
stateDiagram-v2
    [*] --> FREE
    FREE --> WRITING: Host sends frame_req(frame_id, slot=N)
    WRITING --> READY: Producer submits GPU blit + VK_QUEUE_FAMILY_EXTERNAL release + fence/sem signal + flushes BEFORE frame_commit
    READY --> READING: Host watchdog sees ready (bounded), acquires layout/queue, submits compositor read
    READING --> FREE: Host signals release_fence=F_read (or read_done[N]) & sends slot_release IMMEDIATELY after submit
    WRITING --> QUARANTINED: frame_timeout_ms exceeded (never reuse in-flight slot)
    QUARANTINED --> FAULTED: Tear down ring, transition peer to SEALED_FALLBACK
```

1. **Submit-before-commit invariant:** Producer MUST call `vkQueueSubmit` / `ExecuteCommandLists + Signal` / `glSignalSemaphoreEXT + glFlush` **before** sending `frame_commit` over control socket.
2. **Queue-family & layout handoff:** Vulkan producers/consumers perform explicit `VK_QUEUE_FAMILY_EXTERNAL` release/acquire barriers and use the exact `handoff_layout` (`GENERAL` or `SHADER_READ_ONLY_OPTIMAL`) matched in OpenGL `dstLayouts` / `srcLayouts`.
3. **Non-stalling release:** Host sends `slot_release(surface_id, slot=N, release_fence_value=F_read)` **immediately after** submitting the compositor command buffer (producer waits GPU-side on `F_read` / `read_done[N]`; host does not CPU-stall).
4. **Timeout / crash safety:** If an adapter has not replied, or its fence is not complete, when `frame_timeout_ms` ends (judged on a fresh sample, ADR-017), the host **never** waits unconditionally on the GPU fence (preventing Windows TDR) and **never** reuses the in-flight slot. It quarantines the slot, transitions the peer to `FAULTED` / `SEALED_FALLBACK`, drops stale replies where `frame_id < current_frame_id`, and tears down the peer's ring cleanly.

#### Inline Binary Payload Rule (CPU Fallback Plane Only)

When using `--transport cpu` with length-prefixed framing (`v0.2+`), raw bytes immediately follow the JSON header under a **single-writer lock** (no interleaved control frames):

```json
"inline_planes": [
  {"plane": "color", "format": "RGB8", "byte_len": 691200}
]
```

#### Bandwidth & 1080p60 (`16.67 ms`) Budget Analysis

*All figures below are **theoretical calculations / target budgets**, NOT measured results.*

| Resolution | Format | Bytes / View | Bytes / Pair (2 Views) | Raw Bandwidth @ 60 FPS | 1 GbE Ratio (P6 context) |
| :--- | :--- | ---: | ---: | ---: | ---: |
| `640×360` | `RGB8` (v0.1 ref) | `691,200 B` | `1.38 MB` | `82.9 MB/s` | `0.66×` (fits) |
| `1280×720` | `RGB8` | `2,764,800 B` | `5.53 MB` | `331.8 MB/s` | `2.65×` |
| `1920×1080` | `RGB8` | `6,220,800 B` | `12.44 MB` | **`746.5 MB/s`** | `5.97×` |
| `1920×1080` | `RGBA8` | `8,294,400 B` | `16.59 MB` | **`995.3 MB/s`** | `7.96×` |
| `1920×1080` | `RGBA8 + R32F` (Phase 3) | `16,588,800 B` | `33.18 MB` | **`1,990.7 MB/s`** | `15.93×` |

On RTX 3060 Ti (`~448 GB/s` spec-sheet VRAM bandwidth), sampling `33.18 MB` in VRAM takes `< 0.5 ms` theoretically, avoiding multi-GB/s CPU/PCIe copy amplification.

| `16.67 ms` Frame Budget Slot (`1080p60` Target) | Budget (ms) | Notes |
| :--- | :---: | :--- |
| Host input, pose step, control dispatch | `0.5` | Python/host CPU |
| `max(Sun GPU render+blit, Moon GPU render+blit)` *(overlapped)* | `11.0` | Includes 1 VRAM-to-VRAM copy + fence signal |
| Cross-process GPU fence/barrier handoff | `0.5` | Timeline fence or binary semaphore wait on GPU |
| GPU portal composite + facade + depth compare (P3) | `1.2` | Single fullscreen pass @ 1080p |
| GPU scale + HUD + window swap (ADR-021) | `1.0` | No CPU scaling. Not measured on its own; in Step 2B `[HW]` a presented frame takes about as long as a composited one with its readback at `640x360` (`p50 3.363` vs `3.623 ms`) and less above it (`3.815` vs `8.969 ms` at `1920x1080`) |
| **Unallocated safety headroom** | **`2.47`** | Absorbs p95 frame spikes |
| **Total** | **`16.67`** | Target, to be verified on RTX 3060 Ti |

### Key Risks & Mitigations

- **Panda3D Windows GL interop spike fails:** Try `WGL_NV_DX_interop2` second; only if both fail invoke the `shm_staging` contingency (clearly tagged non-zero-copy).
- **Godot `gl_compatibility` → `forward_plus` visual drift:** Compare GPU vs. CPU **on the same engine backend** (`forward_plus` vs. `forward_plus`) for interop parity; document `gl_compatibility` delta separately.
- **NT handle / FD leaks or premature close:** Call `CloseHandle()` on each side *after* import (no `DUPLICATE_CLOSE_SOURCE`); assert flat handle count, memory and VRAM across 10k-frame soak, on whole process trees (ADR-018).
- **Crashed producer stalls compositor into TDR:** Mandatory bounded host-side fence check / watchdog before submitting compositor wait; slot quarantine on timeout.

### Windows vs. Linux Test Strategy

| Suite | Linux CI (`[SW: llvmpipe / lavapipe]`) | Windows Local (`[HW: RTX 3060 Ti]`) |
| :--- | :--- | :--- |
| `v0.2` length-prefixed framing fuzz (coalesced, split UTF-8, oversized `MAX_CONTROL_MSG` / `MAX_INLINE_BYTES`, `inline_planes` ordering) | **PR-blocking CI** | Runs in CI |
| Compositor shader vs CPU `mask()`/`facade()` pixel-diff + ring slot FSM / timeout quarantine tests | **PR-blocking CI** (software GL/VK) | Runs against live engines |
| Step 2A/2B zero-copy interop, `CloseHandle` soak, TDR-safe kill test | Optional on Linux GPU (`AF_UNIX` + DMA-BUF) | **Mandatory gate** (`--transport gpu`) |
| Barcode tearing & stale-frame rapid-yaw test (500+ frames) | Synthetic check | **Mandatory gate** |
| Phase 1 benchmark re-run (`cpu` vs `gpu` @ 360p/720p/1080p) | N/A (software only) | **Mandatory gate** (`bench_phase2.csv`) |

### Exit Criteria & Automated Acceptance Tests

- [x] **Direct GPU present (`W2.3`, ADR-021):** With the GPU compositor, the window shows the picture without a CPU readback and equals the surface output; both extended runners pass their present gates, including the presented barcode sweep. *(Evidence `2caa418` `[HW]`: in both steps the window differs from the surface output by `0/255` in 10 pictures, `0` readbacks, presented barcode sweep `1000/1000` with `0` tearing, stale or missed, and the kill in a presented session is sealed in `27.60` and `40.52 ms`. `[SW: llvmpipe]`: `tests/test_phase2_present.py`.)*
- [x] **Framing v0.2 & handle safety:** Length-prefixed JSON + `inline_planes[]` + minimal `hello`/`hello_ack` pass fuzzing; `--protocol v0.1` shim still runs; `RELAY_AUTH_TOKEN` env var used. *(Evidence `[SW: llvmpipe]`: `tests/test_phase2_protocol.py`, live v0.1 and v0.2 `--check` in Linux CI.)*
- [x] **Same-backend pixel-diff parity (`tests/diff_frames.py`):** Matching frames (`sol`, `angle`, `lune`, crossing mid-frame) comparing `--transport gpu` vs `--transport cpu` **on the exact same engine backend** (e.g., Godot `forward_plus` vs `forward_plus`, Panda3D `pandagl` vs `pandagl`) achieve **MAE ≤ 1.5/255**, **p99 ≤ 6/255**, **SSIM ≥ 0.995**. Any `gl_compatibility` vs `forward_plus` delta is documented separately. *(Evidence `2caa418` `[HW]`: worst `MAE 0.001`, worst `p99 0.000`, min `SSIM 0.99995` in Steps 2A and 2B, crossing frames included. Godot `gl_compatibility` vs `forward_plus`, not gated: `MAE 0.541`, `p99 9.000`, `SSIM 0.99831`.)*
- [x] **Zero tearing / stale frames:** Barcode reader over 500 rapid sinusoidal yaw-sweep frames reports `tearing_frames == 0` and `stale_frames == 0`. *(Evidence `2caa418` `[HW]`: `0`/`0` in `1000` checks, in Step 2A and in Step 2B.)*
- [x] **Zero handle/VRAM leaks & crash safety:** 10,000-frame soak shows flat OS handle count, VRAM delta `< 16 MB` and private memory growth `<= 64 MB` for the host and for every adapter's whole process tree; an unmeasured value fails (ADR-018). Killing one adapter mid-frame triggers `FAULTED` / `SEALED_FALLBACK` with **0 TDR / GPU hangs** and 0 stale frame acceptance. *(Evidence `2caa418` `[HW]`: Step 2B is flat over 10,000 frames (at most `+1` handle in any process). In Step 2A the host rose once by 21 handles, between frames 8000 and 9000, and then not at all over the 10,000 frames of the confirmation block: a settled step under ADR-018, point 7. It is mostly thread-pool objects by type; the owner is not known. A step of the same size failed the older runner on `04e5a01`. Private memory grew by at most `1.7 MB` and VRAM by `0.0 MB` in both; both kills sealed in the first frame, `30.55` and `40.75 ms`, `0` stale in 60 checks after each. A TDR is not detected directly: the runner infers its absence from the survivor rendering 60 more frames.)*
- [x] **Both peers on the GPU path:** Every Step 2A and 2B gate above confirms both adapters are still `ACTIVE` after its measured frames (kill gate: the survivor; Step 2A: Moon on the GPU, Sun on `cpu_rgb8_tcp`), and no observed process reports 0 handles; results from a run with a sealed or exited peer are invalid (ADR-016, ADR-017). *(Evidence `[HW]`: checked by both extended runners in every gate, on whole process trees.)*
- [x] **Benchmark comparison:** Phase 1 benchmark rerun completed on RTX 3060 Ti comparing `gpu` vs `cpu` (p50/p95/p99) at `640×360`, `1280×720`, and `1920×1080`. *(Evidence `2caa418` `[HW]`, Step 2B, presented `p50`/`p95`/`p99` in ms, without occlusion: `gpu 3.363/3.996/4.555`, `3.542/4.318/5.007`, `3.815/4.642/5.490`; `cpu 6.473/7.295/8.295`, `25.533/30.827/37.545`, `63.845/76.467/85.273`. A frame ends when the GPU has finished it after the swap.)*
- [x] **Playable build preserved** in both `--transport gpu` and `--transport cpu`. *(Evidence `[HW]`: the scripted walkthrough passes on both transports, 78 frames and two crossings each. It is not a hand-played session. The user reports that the presented picture looked smooth.)*

---

## 6. Phase 3 — Make the Doorway Convincing

### Goal

Turn the flat rectangular window into a physically convincing 3D **rigid** doorway: local foreground objects occlude the portal correctly, geometry behind the destination exit plane never leaks into the view, upright doorways sit at arbitrary rigid `SE(3)` positions and yaw orientations (including `90°` rotated doors), and camera pitch, oblique entrances, and **backward crossings** work seamlessly. *(Scaled portals `s ≠ 1` and tilted/rolled non-Euclidean portals are explicitly demoted to Phase 6.5 stretch goals.)*

### Prerequisites

- Phase 2 complete (host-allocated GPU ring, framing `v0.2`, compositor shader, CPU golden reference). *(By the user's decision, Phase 3 started before the last Phase 2 hardware gates had passed. They passed on `2caa418`.)*

### Concrete Workstreams & Sub-Tasks

1. **W3.1 — Portable depth buffer transport & foreground occlusion**
   > **Status:** done; works over the shared GPU depth plane and over the inline CPU path. The user checked it by eye at commit `5bfe96a` on `[HW: RTX 3060 Ti]` with `--transport gpu`, with inline depth: occlusion works. The pixel gates of `-VerifyPhase3` pass on the same GPU with inline depth at `2caa418` and with shared depth at `fdffaa0`. Occlusion is **on by default when playing** (`relay.py`, `v0.2`), by the user's decision; `--no-occlusion` turns it off, and the scripted modes keep it off unless asked (ADR-026). It lets the active world's foreground hide doorway, wall and trim on both compositors. Both reference worlds, the SDK template and the LH mock send planar `R32_SFLOAT` depth; a world without depth still works, without occlusion. `--scene-variant foreground_pillar` adds the test pillar.
   >
   > **Shared GPU depth plane (ADR-027):** done, verified on `[HW: RTX 3060 Ti]` at `fdffaa0`. With `gpu_win32_nt` the host allocates a second `R32_SFLOAT` texture per slot, and an adapter that offers `depth_shared` writes its depth there on the GPU, in linear metres. Color and depth of a slot share one fence value. The compositor samples the texture directly, in the presented and in the normal path, and nothing is read back. The Godot and the Panda3D world both offer it; the Godot extension must be rebuilt (`-BuildGdext`). Any adapter without it sends inline depth as before, and so does one whose set-up fails, with a message.
   >
   > *Evidence:* `tests/test_phase3_shared_depth.py` runs both real adapters and the real host over doubles of the Windows calls `[SW: llvmpipe, lavapipe]`. Shared and inline depth of the same frame differ by at most `0.07 mm` within 20 m, the pictures are equal, and depth of an earlier frame is found. The extension's copy and its checks ran on `[SW: vkd3d on lavapipe, through Wine, legacy barriers only]`. On `[HW: RTX 3060 Ti]` at `fdffaa0`, shared and inline depth of the same frame differ by less than `0.001 mm` within 20 m and the pictures are equal, in 34 frames under a moving camera at each of `640x360`, `1920x1080` and `640x360` again. 3,000 frames with shared depth leave handles, memory and VRAM flat (at most `+1` handle).
   >
   > **What occlusion costs, `[HW: RTX 3060 Ti]` at `fdffaa0`, `--transport gpu`, presented `p50`, all modes in one run:**
   >
   > | Resolution | Off | Inline depth | Shared depth | Shared depth + exit clipping |
   > | :--- | ---: | ---: | ---: | ---: |
   > | `640x360` | `3.358 ms` | `4.314 ms` (`+0.96`) | `3.609 ms` (`+0.25`) | `3.952 ms` (`+0.59`) |
   > | `1920x1080` | `3.920 ms` | `17.014 ms` (`+13.09`) | `4.180 ms` (`+0.26`) | `4.464 ms` (`+0.54`) |
   >
   > **Inline depth** stays the way for `--transport cpu`, for adapters without `depth_shared` and as the fallback. **It became faster too:** before ADR-027 and the changes below it cost `+4.7 ms` at `640x360` and `+72.0 ms` at `1920x1080` (`[HW: RTX 3060 Ti]`, `2caa418`; a second run at `23b8079` gave `+4.5` and `+72.9 ms`); at `fdffaa0` it costs `+0.96` and `+13.09 ms`. Without the shared plane, `--no-occlusion` is the way out if that is too slow. The host now receives planes straight into their buffers, without joining and cutting the chunks: a `1080p` depth plane takes about `2.2 ms` instead of `4.1 ms` from socket to array `[SW: this container, loopback]`. The Godot adapter sends in blocks of 1 MiB and no longer sleeps after every full socket buffer. With the GPU compositor the host also no longer goes over the whole depth plane on the CPU to count pixels and mark the background (ADR-027). These changes together are the likely reason for the faster inline path on Windows; they were not measured one by one there. *Possible follow-up:* larger socket buffers (`SO_SNDBUF`, `SO_RCVBUF`), to be tried on Windows first.
   >
   > **First crossing with occlusion and clipping on `[HW]` at `fdffaa0`, shared depth:** the first frame took `5.3 ms` into Moon and `6.3 ms` into Sun, so it does not stall (`18.2` and `9.8 ms` with inline depth at `2caa418`). Shader caches of earlier runs may have been warm. The Godot adapter builds and draws its depth pass at the handshake, because building it on the first request delayed that frame by 22–55 ms on `[SW]`.
   - Add a second host-allocated shared plane (`plane: "depth"`) using a portable **`R32_SFLOAT` color surface** (linear planar `-z` in metres, converted by each engine from its depth buffer) as the default cross-API format. *(Raw `D32_SFLOAT` / `R32_TYPELESS` is an optional same-API optimization only.)* Support CPU `R32_SFLOAT` depth in `--transport cpu` for CI tests.
   - **Fix L7:** Synchronize `near_m` and `far_m` across all adapters via portal config.
   - Compare **planar camera-space `-z`** (`dot(hit - cam_pos, cam_forward)`) — **never Euclidean ray distance** — between linearized local depth `z_local_m` and analytical portal-quad hit depth `z_portal_hit_m`.
   - Add a foreground **occluding pillar** in Sol & Lune test variants to verify partial occlusion while strafing.
2. **W3.2 — Corrected Lengyel oblique near-plane clipping & skybox guard**
   > **Status:** works end to end. The user checked it by eye at commit `5bfe96a` on `[HW: RTX 3060 Ti]` with `--transport gpu`: it works with the flag on and off. The pixel gates of `-VerifyPhase3` pass on the same GPU at `2caa418`: `0` magenta pixels in 12 views at each doorway. `relay.py --exit-clip` (off by default, `v0.2+`, combines with `--occlusion`) hides what stands behind the exit doorway, in two-world and multi-world sessions. The host computes the plane and applies the straddle guard. Godot uses the `matrix` mode, Panda3D `clip_plane`, the SDK template and the LH mock `shader_discard`; a world without a mode still works, unclipped. `--scene-variant exit_wall` adds the magenta wall, a near marker, a distant backdrop (finds a far plane tilted into the scene) and a real sky object.
   >
   > **Limits:** in the straddle zone (about 4 cm) clipping is off as specified, so an object that close behind the doorway can still show; the recessed portal-frame lip is not built.
   - Implement **Lengyel oblique near-plane clipping** using view-space plane `C` in the numerator (see exact math below) across GL `[-1, 1]`, Vulkan/D3D standard `[0, 1]`, and Vulkan/D3D reversed-Z `[1, 0]`.
   - Offset exit clip plane by `clip_bias = -0.005 m` into destination space to prevent seam z-fighting.
   - Provide per-engine fallback when modifying `M[2]` degrades reversed-Z precision, SSAO/SSR, or shadows: **Panda3D** `ClipPlaneAttrib`; **Godot** shader/global clip-plane `discard` option or dedicated portal camera. *(The Godot reference world does not need it: ADR-020.)*
   - **Occlusion independence note:** Foreground occlusion compares the **local** camera's unmodified depth buffer against the portal quad plane — **not** the remote camera's oblique-clipped depth buffer.
   - **Skybox handling:** Render the remote skybox *without* the oblique clip plane (or enable hardware depth clamping) so the tilted far plane never clips out the sky!
   - **Frustum-corner straddle guard:** Disable oblique clipping on the crossing frame (and apply recessed/extruded portal-frame lip geometry) whenever distance from camera to portal plane satisfies:
     ```text
     |distance(cam, portal_plane)| < near_m * sqrt(1 + tan²(fov_x / 2) + tan²(fov_y / 2))
     ```
     *(Replaces naive scalar `near_m * 1.5`, which misses frustum corners piercing the portal plane!)*
   - Place a solid bright-magenta blocking wall behind `z = -0.8 m` in Sol & Lune test variants to prove the `z < 0` empty-room requirement is gone.
3. **W3.3 — Rigid `SE(3)` paired doorway transforms & string-ID addressing** *(fixes L3 ID foundation, L4, L13, L17)*
   > **Status:** done; passes `-VerifyPhase3` on `[HW: RTX 3060 Ti]` at `2caa418` with the reference pair. Other pairs ran on `[SW: llvmpipe]` only. Worlds and doorways are addressed by id everywhere, one projector feeds both compositors, and two-world and multi-world sessions share one swept crossing with sliding and hysteresis (ADR-023). A doorway can stand at any place, height and yaw inside the room of its world (`bounds`, or the default room). `relay.py --config` runs any two adapters; the SDK template and the left-handed mock pass `--check` that way, also with a doorway turned by 90°. The default pair sends the same `v0.1` bytes and gives the same CPU images as before, except that a crossing now ends at least `0.05 m` in front of the exit, also where another wall or the bounds push the player back. With direct GPU present (ADR-021) the window equals the surface output with occlusion, clipping and a turned doorway `[SW]`.
   >
   > **Limits:** the player stops `0.015 m` in front of a wall as before; `player_radius_m` counts at the jambs and the lintel. Every doorway's wall fills its whole plane, so nobody can walk around a doorway. Where two walls, or a wall and the bounds, meet too sharply to slide along, a step ends at the last place where the player can stand. The host moves the player only on the floor plan; two doorways at different heights work because height is kept relative to the doorway.
   - Replace integer `side` (`0`/`1`) with **string-ID addressing** (`world_id`, `portal_id`, `link_id`) across host state and wire messages (`PortalDef`, `PortalLink`), paving the way for Phase 4A/4B.
   - Unify `mask()` and `facade()` math into a single `PortalProjector` sharing exact portal vertices, aperture bounds, and frame trim dimensions.
   - Upgrade collision/crossing to **3D swept segment / capsule test in portal-local space** with jamb/lintel sliding collision (`player_radius_m`) and strict sign-change crossing (`d_prev > 0 && d_next <= 0`) + `0.05 m` exit hysteresis to stop double-crossing bounce.
4. **W3.4 — Camera pitch, upright horizon lock & basis conventions** *(fixes L18)*
   - Upgrade camera state from `(x, z, yaw)` to 3D pose `(pos[3], rot_quat[4], vel[3], ang_vel[3], fov_v_deg, near_m, far_m)`.
   - Phase 3 requires **upright doorways** (arbitrary position + yaw rotation; pitch/oblique camera view supported; roll stays `0°` on upright links).
   - *Landed with `W3.1`:* both compositors draw the doorway, trim and wall at the camera's pitch. Before, only the adapters applied it, so a pitched view showed the doorway in the wrong place.
   > **Status:** done; scripted walks at `+35°` pass on `[HW: RTX 3060 Ti]` at `2caa418`, and the user confirmed by hand that mouse look, its speed and `Esc` work well there (ADR-024). The app looks around with the mouse or the arrow keys, up and down by at most 80° (`v0.2+`); walking stays level. Yaw, pitch, velocity and turning rates pass through the doorway, and `frame_req.camera` carries them with `rot_quat` and `fov_v_deg`. `near_m`/`far_m` stay in `hello_ack.projection`. The conformance check `camera_rotation` finds an adapter that ignores or flips pitch or yaw, mixes up their order, or rolls. The start view, the default images and the `v0.1` requests are unchanged.
5. **W3.5 — Config test scene: `90°`-rotated doorway**
   - Declarative config placing Sol's doorway at `(+2.0, 0.0, 1.5)` rotated `90°` around `+Y` (facing `-X`) paired with Lune's doorway at `(-1.0, 0.0, 2.0)` facing `+Z`.
   > **Status:** done; passes `-VerifyPhase3` on `[HW: RTX 3060 Ti]` at `2caa418`. Run it with `relay.py --protocol v0.2 --config configs/doorway_90.json`. Facing `-X` is Relay yaw `+90°`, because Relay's yaw turns right; as a right-handed rotation about `+Y` it is `-90°`. The scene variant `clear_doorway` removes the scenes' own objects behind the two doorways; the default scenes are unchanged.
   >
   > **Hardware runner:** `.\run-local-windows.bat -VerifyPhase3` (`tools/verify_phase3_win32.py`) turns the `[HW]` criteria below into gates at both doorways, and measures frame times and the first crossing. On `[HW: RTX 3060 Ti]` it passed 12/12 gates with shared depth at `fdffaa0`, and 10/10 with inline depth at `2caa418` ([`docs/phase3-report.md`](docs/phase3-report.md)). The gates `shared_depth` and `shared_depth_soak` came with ADR-027; they need the rebuilt extension, and the runner says so if it is old.

### Technical Architecture & Mathematical Specification

#### Rigid `SE(3)` Portal Transform Math (`s = 1.0` in Phase 3)

Each `PortalDef` defines a local right-handed portal frame `T_{W → P}` (origin at aperture bottom-center, `+X` right, `+Y` up, `+Z` outward normal facing into the room where the player stands):

```text
T_AtoB = T_{P_B → W_B} · R_y(π) · T_{W_A → P_A}
```

where `R_y(π) = diag(-1, 1, -1, 1)` turns inward motion (`-Z_A`) into outward motion (`+Z_B`).

- **Camera / player pose:** `T_{W_B → cam_B} = T_AtoB · T_{W_A → cam_A}`
- **Linear velocity:** `v_B = R_{AtoB} · v_A`
- **Angular velocity:** `ω_B = R_{AtoB} · ω_A`
- **Backward crossing check:** Walking backward (`v_A = +forward_A` inverted, i.e., `v_A` along `-Z_A` while `cam_forward_A` points `+Z_A`) transforms both `cam_forward` and `v` by `R_y(π)` → camera emerges facing `-Z_B` (straight back at the doorway into World A!) moving backward along `+Z_B` at identical speed `‖v_B‖ = ‖v_A‖`.

#### Corrected Lengyel Oblique Near-Plane Clipping Variants

Given view-space exit plane `C = (nx, ny, nz, d)` facing *into* the destination world (`C · P_view >= 0` visible; biased by `clip_bias = -0.005 m`), compute clip-space plane `C' = (M^{-1})^T · C`. The denominator uses `C' · Q_clip` (`= C · Q_view`), and the **numerator uses view-space `C`** (because `M_2'` multiplies view-space `P_view`!):

| API / Depth Convention | Far Corner `Q_clip` | Replacement Third Row `M_2'` (`M_3 = (0, 0, -1, 0)`, RH `-Z` forward) |
| :--- | :--- | :--- |
| **OpenGL `[-1, 1]`** | `(sgn(C'_x), sgn(C'_y), +1, 1)` | **`C · (2 / (C' · Q_clip)) - M_3`** |
| **Vulkan / D3D `[0, 1]` standard** | `(sgn(C'_x), sgn(C'_y), +1, 1)` | **`C · (1 / (C' · Q_clip))`** |
| **Vulkan / D3D `[1, 0]` reversed-Z** | `(sgn(C'_x), sgn(C'_y),  0, 1)` | **`M_3 - C · (1 / (C' · Q_clip))`** |

*Check:* On clip plane `C · P_view = 0`, `M_2' · P_view` yields `z_ndc = -1` (GL), `0` (VK/D3D std), and `1` (reversed-Z). At `Q_view`, `M_2' · Q_view` yields `+1` (GL), `+1` (VK/D3D std), and `0` (reversed-Z). When `|C' · Q_clip| < 1e-4` or camera fails the frustum-corner distance check, trigger the **straddle guard**.

#### Sampled Depth Linearization (Planar Camera-Space `-z`)

Sampled depth textures `d` are in **`[0, 1]` for OpenGL, Vulkan, and D3D** (OpenGL `gl_FragCoord.z` / sampled depth texture is **already `[0, 1]`** — do **NOT** apply `d * 0.5 + 0.5`!):

```glsl
// Standard forward-Z [0, 1] (OpenGL texture, D3D/VK standard):
float z_view_std(float d, float near_m, float far_m) {
    return (near_m * far_m) / (far_m - d * (far_m - near_m));
}

// Reversed-Z [1, 0], finite far:
float z_view_rev_finite(float d, float near_m, float far_m) {
    return (near_m * far_m) / (near_m + d * (far_m - near_m));
}

// Reversed-Z [1, 0], infinite far (infinite_far == true):
float z_view_rev_inf(float d, float near_m) {
    return near_m / max(d, 1e-7);
}

// Portal quad hit distance MUST also be planar camera-space -z (NOT Euclidean length!):
float z_portal_hit_m = dot(portal_hit_world - cam_pos_world, cam_forward_unit);
bool occluded = (z_local_m + depth_epsilon_m) < z_portal_hit_m;
```

#### Canonical Coordinate Basis Conversion Table

| Engine / Space | Handedness | Up | Forward | Unit | Position Map from Relay `(x, y, z)` | Rotation Conjugation |
| :--- | :---: | :---: | :---: | :---: | :--- | :--- |
| **Relay Canonical** | RH | `+Y` | `-Z` | m | `(x, y, z)` | Identity |
| **Godot 4** | RH | `+Y` | `-Z` | m | `(x, y, z)` | Identity (`yaw` negated for Euler Y!) |
| **Panda3D** | RH | `+Z` | `+Y` | m | `(x, -z, y)` | `det=+1` (`+90°` X-rot) |
| **Unity** | LH | `+Y` | `+Z` | m | `(x, y, -z)` | `det=-1`; quat `(-qx, -qy, qz, qw)` |
| **Unreal** *(future)* | LH | `+Z` | `+X` | cm | `(-z·100, x·100, y·100)` | `det=-1`; swap basis + scale `100` |

### Key Risks & Mitigations

- **Z-fighting / edge shimmer around foreground pillars:** `R32_SFLOAT` depth, matched `near`/`far`, tunable `depth_epsilon_m`.
- **Oblique clip breaks reversed-Z precision, skybox, or post-FX:** Separate unclipped skybox pass (or depth clamp), plus per-adapter `oblique_clip` mode (`matrix | clip_plane | shader_discard`).
- **Frustum corner clips into portal during oblique approach:** Exact frustum-corner straddle guard + recessed/extruded portal frame lip.
- **Double-crossing / bounce at seam:** Strict signed-plane crossing + `0.05 m` hysteresis.

### Windows vs. Linux Test Strategy

- **Linux CI (`[SW]` — PR-blocking):** Expanded `test_geometry.py` (rigid `SE(3)` transforms, 90° doorway, round-trip `A → B → A`, velocity conservation, **backward crossing**, swept jamb rejection, frustum-corner straddle guard, algebraic verification of all 3 **corrected** Lengyel matrices + all 3 depth linearization formulas including finite-far reversed-Z & planar `-z`!). Synthetic `R32_SFLOAT` occlusion & exit-clip tests under `--transport cpu`.
- **Windows Local (`[HW: RTX 3060 Ti]`):** Live Sol ↔ Lune scenes with foreground pillar, magenta wall at `z = -0.8 m`, skybox verification, and 90°-rotated doorway config.

### Exit Criteria & Automated Acceptance Tests

*The `[HW]` gates named below with `2caa418` passed again at `fdffaa0` with shared depth.*

- [x] **Round-trip rigid geometry tolerance:** Automated unit tests confirm `A → B → A` position error **`< 1e-5 m`**, orientation error **`< 1e-5 rad`**, linear velocity error **`< 1e-5 m/s`** across identity and 90°-rotated upright portals. *(Met by `tests/test_phase3_portal_math.py`.)*
- [x] **Backward-traversal test (unit + scripted live):** Running **backward** (`S` / velocity opposite camera forward) through both the `z = 0` and `90°`-rotated doorways emerges **still facing the original world** at the **same speed** (direction and magnitude within `< 1e-5` math / `< 0.05 m` quantized interactive). *(Unit part met by `tests/test_phase3_doorways.py` for random doorways, facing forwards, backwards and sideways. The scripted live walk through both doorways, forwards and backwards, is met on `[SW: llvmpipe]` by `tests/test_phase3_side_doorway.py`, and on `[HW: RTX 3060 Ti]` at `2caa418`: 357 frames and 4 crossings at each doorway.)*
- [x] **Foreground occlusion test:** Sideways strafe behind pillar shows clean occlusion; pixel mask matches analytical planar-depth silhouette within **≤ 1 px** boundary tolerance. *(Met on `[SW: llvmpipe]` by `tests/test_phase3_occlusion.py`: both worlds, both compositors, `640x360` and `320x180`, 6 strafe/turn/pitch views each; at the 90° doorway by `tests/test_phase3_side_doorway.py`. On `[HW: RTX 3060 Ti]` at `2caa418`, 10 views at each doorway stay within 1 px, with at most 3 edge pixels off.)*
- [x] **Exit-plane & skybox test:** Solid magenta wall at `z = -0.8 m` behind exit portal yields **0 magenta pixels** inside aperture across straight-on and oblique views, while remote skybox renders unclipped. *(Met on `[SW: llvmpipe]` by `tests/test_phase3_exit_clip.py`: both directions, both compositors, `640x360` and `320x180`, 6 straight/strafed/oblique/pitched views each, plus a frame-by-frame crossing there and back; at the 90° doorway by `tests/test_phase3_side_doorway.py`. On `[HW: RTX 3060 Ti]` at `2caa418`: `0` magenta pixels in 12 views at each doorway, about 759,000 without clipping, and the sky is drawn.)*
- [x] **Interactive 90°-rotated doorway test:** Look up (`pitch +35°`), strafe diagonally across 90°-rotated doorway, return to spawn cleanly. *(Met as a scripted walk on `[SW: llvmpipe]` by `tests/test_phase3_side_doorway.py`: every picture around a crossing is the one its pose gives when drawn again, none jumps, and the last picture equals the first. The same walk passes on `[HW: RTX 3060 Ti]` at `2caa418`, and the user played it there by hand: forwards, backwards and looking up, without jumps or flashes.)*
- [x] **Backward compatibility:** v0.1 Sol/Lune `z = 0` config passes all 78 check frames. *(Met on `[SW: llvmpipe]` and on `[HW: RTX 3060 Ti]` at `2caa418`.)*
- [x] **Playable build preserved.** *(`--check` passes on `[SW: llvmpipe]` and on `[HW: RTX 3060 Ti]` at `2caa418`, on `v0.1`, and on `v0.2` also with occlusion, exit clipping and the 90° doorway.)*

---

## 7. Phase 4A — Prove the Adapter Model *(Protocol v1.0 & Pair Matrix)* *(Complete)*

> **Status:** all exit criteria are met. The part that needs no Unity works on `[SW: llvmpipe]`. **The Unity adapter (`W4A.3`) and its two pairs work on `[HW: RTX 3060 Ti]`**, over the CPU path since `fdffaa0` and with shared GPU textures since `bbfc33e`: the user built the player with Unity 6000.7.1f1, and `-VerifyUnity` passed on both commits and, with walks and picture checks, at `62bcedc` ([`docs/phase4a-unity-report.md`](docs/phase4a-unity-report.md)). `W4A.1` is done: protocol v1.0 is **final**, by the user's decision. `W4A.2` is done, `W4A.4` works for all three pairs and has an automatic zero-edit proof with a left-handed test adapter, and `W4A.5` is done. The user has played both Unity pairs by hand. **Open:** Unity on Linux, which is part of the goal but of no exit criterion. Decisions: ADR-025, ADR-028, ADR-029.

### Goal

Freeze and publish **Adapter Protocol v1.0** (building on Phase 2's framing `v0.2` and Phase 3's string-ID portals), ship a minimal developer adapter template/SDK and conformance suite, integrate **Unity as the third engine** (Windows + Linux), and prove **Godot ↔ Unity** and **Panda3D ↔ Unity** using the **exact same Unity adapter** with **zero host edits and zero pair-specific code**.

### Prerequisites

- Phase 3 complete (depth, corrected oblique clip, rigid `SE(3)` portals, string-ID addressing).

### Concrete Workstreams & Sub-Tasks

1. **W4A.1 — Freeze Protocol v1.0 (`docs/protocol-v1.0.md` + JSON Schemas)**
   > **Status:** done; v1.0 is final. [`docs/protocol-v1.0.md`](docs/protocol-v1.0.md) is the normative text for adapters, and every message, the manifest and the portal graph have a schema. `schemas/protocol-v1.0/lock.json` and a test stop a change of the schemas without a new version. `tests/test_phase4a_protocol.py` checks every message that host and adapters really send, in both directions, and attacks the host with fixed-seed fuzzing: each fault ends in bounded time with a documented code. Features of a later version are tested in both directions: the host ignores what it does not know and confirms the rest, and the conformance tool sends adapters unknown fields and an unknown message. The GPU messages are checked with the real producer of Lune over doubles of the GPU calls, **not** with a live GPU session. A third engine, Unity, has now run with it over the CPU path without needing a change `[HW: RTX 3060 Ti]`, `fdffaa0`. At `bbfc33e` it used the GPU messages too, in live sessions with Sol and Lune, again without a change to the schemas. The user then declared v1.0 final.
   - Freeze the length-prefixed UTF-8 JSON framing (`uint32_le + UTF-8`, `MAX_CONTROL_MSG = 1 MiB`) and `inline_planes[]` (`MAX_INLINE_BYTES = 64 MiB`) introduced in Phase 2.
   - Publish full capability negotiation, error codes, heartbeat/timeout hierarchy, and semantic versioning (`MAJOR.MINOR.PATCH`).
   - Finalize v1.0 **world & portal graph manifest** (`worlds[]` and `links[]` with both doorway ends in each link; colors moved into the manifests, ADR-023) and **drop-in `adapters/<name>/adapter.json` manifest** (`id`, `title`, `platforms`, per-platform `command: {"windows": [...], "linux": [...]}`, `capabilities`), keeping v0.1 `adapters.json` (`sun/`, `moon.py`) backward-compatible and eliminating L3 permanently.
2. **W4A.2 — Minimal Reference Adapter Template / SDK (`sdk/adapter_template/`) & Conformance Suite**
   > **Status:** done on `[SW]`. Copied to an empty folder, the template passes the 16 checks that need no shared GPU textures and makes a round trip through `relay.py --config`, with no repository on its `PYTHONPATH`. `basis.py` converts to the axes of Godot, Panda3D, Unity and Unreal; `relay_interop.h` compiles as C99 and C++11. New checks: `capability_fallback`, `rejection`, `disconnect`, `newer_host`, `messages`. `axis_markers` needs the small scene of that name, which Sol and Lune have too; without it the check is `PARTIAL`, so a real game can pass. The SDK README describes the scene, cameras, colours and limits of every check. `shared_depth` negotiates as a session does, and if it does not run, it says whether the adapter offered nothing or the host could not use the offer. `tools/check_adapters.py` finds the adapters for both workflows and runs all checks for each. One of them, `tests/node_adapter/`, is written in JavaScript from the protocol document alone. The template is about 370 lines, not about 150, because it also draws the test scenes.
   - ~150-line documented reference template + canonical coordinate basis helper library + native interop C header + `adapter.json`.
   - `tools/relay_conformance.py`: automated validator verifying `adapter.json` schema & live trait match, handshake/token/version rejection, capability fallback, **asymmetric RGB axis-marker basis check** (+X red, +Y green, -Z blue), depth ordering (`R32_SFLOAT`), oblique clip, skybox, heartbeat, shutdown, and disconnect handling — plus an **LH-basis mock adapter** verifying left-handed math inside PR-blocking CI even when Unity is unavailable!
   - **Declarative CI discovery:** `test-linux.yml` and `test-windows.yml` discover adapters from `environments/engines.json` / `adapters/*/adapter.json` so Windows-only engines run only on Windows and cross-platform engines run on both OSes without YAML copy-paste.
3. **W4A.3 — Unity third engine adapter (`adapters/unity/` with `adapter.json`)**
   > **Status:** the CPU path is **verified on `[HW: RTX 3060 Ti]`** at `fdffaa0` with Unity 6000.7.1f1, Mono, Direct3D 11 and `-batchmode`, on Windows ([`docs/phase4a-unity-report.md`](docs/phase4a-unity-report.md)). All 16 conformance checks that need no GPU path pass, among them: axis markers 100% right in 4 views, depth of the pillar within `0.006 mm` in 4 views, exit clipping in 5 views, one engine frame per request, and `+0.7 MB` of private memory per 150 frames. Round trips with Sol and with Lune pass with occlusion and exit clipping. Vespera submits a frame in `0.23 ms` (CPU time; the GPU's drawing is not timed separately) and needs `3.77 ms` at `640x360` and `6.11 ms` at `1920x1080` to wait for the GPU and read the picture back (`p50`). The whole frame took `40.97` and `351.33 ms`, but most of that is most likely the CPU reference compositor, which the report does not time; `-VerifyUnity` now uses the GPU compositor, and so does playing (ADR-030). At `bbfc33e` a frame with Sol takes `6.99` and `47.86 ms` with it over the CPU path. **Not shown:** Linux, `-force-d3d12`, other versions of Unity, and anything judged by eye.
   >
   > Its protocol client, scene, axes, projection, clip plane and depth conversion need no engine. In CI they pass the 16 conformance checks that need no GPU path and a round trip with the real Sol and Lune, with occlusion and exit clipping, `[SW: the test's own software renderer in Unity's place]` (`tests/test_phase4a_unity.py`; the checks run in both workflows, the round trips only on Linux, because Windows runners have no OpenGL). That says nothing about Unity itself. `run-local-windows.bat -BuildUnity` builds the player and `-VerifyUnity` checks it, but only if it was built from the present sources. At every start the player draws a card of known mid-tone colours and depths, and ends with a reason if they do not come back unchanged. Linux is open.
   >
   > **GPU path: verified on `[HW: RTX 3060 Ti]`** at `bbfc33e` (ADR-029): all 17 conformance checks; round trips with Sol and Lune in which every checked frame shared colour and depth; pictures equal to those of the CPU path in 6 views with Lune; no late or torn frame among 34 with Sol at `640x360` and at `1920x1080`; 3,000 frames with `+0.25 MB` of private memory, no new handle and no more video memory in Vespera. A frame with Sol takes `3.03 ms` at `640x360` and `3.74 ms` at `1920x1080` (`p50`, to the picture in the window). A plugin of our own (`native/relay_unity_interop.cpp`, Direct3D 11.4, none of Unity's headers) copies Vespera's colour and its depth in metres into the host's shared textures, without a readback and without a change to the host or the other worlds. `-BuildUnity` compiles it if there is a C++ compiler. Without it, on another API than Direct3D 11, or if the device refuses, the player offers the CPU path only and says why. Also tested, without Unity: the C# side against the real host and the real Lune, with files in place of shared textures (rings, releases, fence values, teardown, refusals, a failing copy) `[SW: doubles]`; the plugin's own logic once by hand against a fake Direct3D that is not in the repository `[SW]`; and the plugin on Microsoft's software adapter WARP in the Windows workflow, where Direct3D 11 copies into Direct3D 12 textures byte for byte `[SW: WARP]`. `-VerifyUnity` has seven more gates for it: round trips with Sol and Lune in which every frame must be shared, the pictures against those of the CPU path with Lune and with Sol, late or torn frames under a moving camera, a 3,000-frame soak, and frame times. Without the plugin they are listed as not run and the result says `CPU ONLY`.
   - Scene *Vespera* (distinct twilight monolith aesthetic, 3 collectibles, rotating mechanism, foreground pillar, magenta wall behind `z < 0`).
   - LH Y-up `+Z` forward conversion (`z → -z`, quat `(-qx, -qy, qz, qw)`).
   - Dual transport:
     - **CPU reference (`--transport cpu`):** `AsyncGPUReadback` / `Texture2D.ReadPixels` + **depth blit to `RFloat` (`R32_SFLOAT`)** for CI parity.
     - **GPU zero-copy (`--transport gpu`):** Native plugin with Direct3D 11.4 through `GetNativeTexturePtr` on Windows, importing the host's ring and copying with `CopyResource` *(changed by ADR-028 and ADR-029; before: `IUnityGraphicsD3D11`/`D3D12` and `Graphics.CopyTexture`)*; `IUnityGraphicsVulkan` on Linux once the host has a ring there.
   - Document Unity standalone build flags (`-batchmode` vs `-nographics`).
4. **W4A.4 — Config-driven world swapping & pairwise matrix**
   > **Status:** `configs/pair_sol_lune.json` works `[SW]`. The two Unity pairs pass their round trips on `[HW: RTX 3060 Ti]`, over the CPU path at `fdffaa0` and on both paths at `bbfc33e`, with one and the same player, occlusion and exit clipping; commit `838cbf9`, which added Unity, changes nothing in `relay/`, `relay.py`, `sun/` or `moon.py`. In CI they run `[SW]` with the headless build of the adapter (W4A.3). The zero-edit proof in `tests/test_phase4a_sdk.py` makes a left-handed adapter with a random name in a temporary folder and pairs the same files with Sol and with Lune: round trip, scores, depth, clipping and backward crossing pass `[SW]`. **All three pairs, walks and pictures, `[HW: RTX 3060 Ti]` at `62bcedc`:** `-VerifyUnity` also makes the round trip of `configs/pair_sol_lune.json`, and for Vespera with Sol, with Lune, and with Lune while Vespera's doorway stands in a side wall, it makes the picture checks of `-VerifyPhase3` (what hides the doorway, exit clipping, outlines to `1 px`) and walks through the doorway forwards, backwards and diagonally, with a look at the seam. They pass there, and `[SW]` with the headless build, and fail with that build with a mirrored scene, objects on the wrong side, a turned camera or a late frame. They use the GPU path if the player has the plugin. The zero-edit proof shows that the host needs no edits; Unity has confirmed that for a real engine, over the CPU path and with shared textures.
   - Three configs using the **identical** host binary and **identical** adapter executables:
     - `configs/pair_sol_lune.json` (Godot ↔ Panda3D)
     - `configs/pair_sol_vespera.json` (Godot ↔ Unity)
     - `configs/pair_lune_vespera.json` (Panda3D ↔ Unity)
   - **Zero-edit gate:** Adding Unity touches only `adapters/unity/`, `configs/`, and docs — **zero lines changed** in `relay/` host core, `sun/`, or `moon.py` (`git diff` + grep lint rejecting adapter names in `relay/`).
5. **W4A.5 — Completed engine capability gap matrix**
   > **Status:** Godot and Panda3D verified from code and tests (below). Unity verified with `-VerifyUnity` `[HW: RTX 3060 Ti]`, its two GPU rows at `bbfc33e`.
   - Record every honest gap across Godot 4, Panda3D 1.10, and Unity.

### Adapter Protocol v1.0 Specification Summary

#### Message Catalog

[`docs/protocol-v1.0.md`](docs/protocol-v1.0.md) and the schemas are authoritative. In short:

| Message `type` | Direction | Purpose |
| :--- | :--- | :--- |
| `hello` / `hello_ack` | Adapter → Host / Host → Adapter | Token, version, capabilities / what the session uses, or a refusal with `error_code` |
| `surface_init` / `surface_ack` / `surface_teardown` | Host → Adapter / Adapter → Host / Host → Adapter | Ring of shared textures and its fence (`SharedSurfaceDesc`), whether the import worked, and its end |
| `frame_req` / `frame_resp` | Host → Adapter / Adapter → Host | Tick the simulation and draw unless `skip_render` / GPU slot or inline planes, `hud_kv`, telemetry |
| `slot_release` | Host → Adapter | Permits GPU-side reuse of a ring slot |
| `heartbeat` / `heartbeat_ack` | Bidirectional | Whoever gets a heartbeat answers it |
| `shutdown` | Host → Adapter | Clean end |
| `error` | Bidirectional | Structured error before the connection closes |

The planned `configure_portal` is not part of v1.0: an adapter does not need to know where doorways are, and the surfaces have a message of their own (ADR-025).

#### Capability Object, Error Ranges & Timeouts

```json
{
  "transports": ["gpu_win32_nt", "cpu_rgb8_tcp"],
  "sync_kinds": ["d3d12_fence"],
  "depth_plane": true,
  "depth_formats": ["R32_SFLOAT"],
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

- **Error codes:** `1000–1999` Auth/Framing (`ERR_BAD_TOKEN`, `ERR_VERSION_MISMATCH`, `ERR_FRAME_TOO_LARGE`, `ERR_DUPLICATE_ID`) · `2000–2999` Graphics/Interop (`ERR_ADAPTER_MISMATCH`, `ERR_HANDLE_IMPORT`, `ERR_GPU_DEVICE_LOST`, `ERR_FORMAT_UNSUPPORTED`) · `3000–3999` Geometry (`ERR_INVALID_PORTAL`, `ERR_CLIP_DEGENERATE`) · `4000–4999` Lifecycle (`ERR_CONNECT_TIMEOUT`, `ERR_FRAME_TIMEOUT`, `ERR_HEARTBEAT_LOST`) · `5000–5999` Handoff (`ERR_HANDOFF_NACK`, `ERR_RESERVATION_EXPIRED`, `ERR_INPUT_EPOCH_STALE`).
- **Timeouts:** `connect = 25,000 ms` (with `proc.poll()` fail-fast), `handshake = 5,000 ms`, `frame = 2,000 ms` (GPU) / `10,000 ms` (inline planes). The host sends no heartbeats in v1.0: a lost adapter shows by its process, its connection or the frame timeout, so `ERR_HEARTBEAT_LOST` is reserved (ADR-025).

#### Engine Capability Gap Matrix (Populated & Verified in Phase 4A)

Godot and Panda3D columns: taken from the two reference adapters as they are, with their tests. Unity column: verified by `-VerifyUnity` `[HW: RTX 3060 Ti]`, over the CPU path at `fdffaa0` and with the GPU path at `bbfc33e`, except where it says otherwise.

| Capability | Godot 4.8 (`sun/`) | Panda3D 1.10.16 (`moon.py`) | Unity 6000.7 (`adapters/unity/`, Windows) |
| :--- | :--- | :--- | :--- |
| Windows zero-copy interop | Yes: D3D12 GDExtension (`sun/gdext/`), `forward_plus` with the `d3d12` driver only. Verified in Step 2B `[HW: RTX 3060 Ti]` | Yes: OpenGL `EXT_memory_object_win32` + `EXT_semaphore_win32`. Verified in Step 2A/2B `[HW: RTX 3060 Ti]` | Yes: a Direct3D 11.4 plugin without Unity's headers (ADR-029). Direct3D 12 in the player: no. Verified in `-VerifyUnity` `[HW: RTX 3060 Ti]` |
| Linux zero-copy interop | **No.** Inline pixels only | **No.** Inline pixels only | Not planned before the host has it |
| Exit clipping | `matrix` through `RenderingServer.camera_set_xr_projections`; `[]` in Godot versions without that call. Same plane in both renderers `[SW: llvmpipe, lavapipe]` | `clip_plane` (`ClipPlaneAttrib`) `[SW: llvmpipe]` | `matrix`: own oblique projection through `Camera.projectionMatrix` `[HW: RTX 3060 Ti]` |
| Depth range | Reversed Z in `[0, 1]`, finite far plane, in every renderer (`sun/world.gd`) | Standard `[0, 1]` | Reversed Z in `[0, 1]` (run with Direct3D 11); the code refuses an API without it, which has not been tried |
| Depth to the host | Inline `R32_SFLOAT`. Godot cannot read a depth buffer back, so two more viewports draw the scene again and pack the value (24 bits of `far_m`) | Inline `R32_SFLOAT` from an extra offscreen buffer (`RTPDepth`, 24 bits) that draws the scene again | Inline `R32_SFLOAT` from the camera's own depth buffer, converted to metres by a shader; the scene is not drawn twice. Within `0.006 mm` of the test pillar `[HW: RTX 3060 Ti]` |
| Depth on the GPU | Yes (`depth_shared`): the packed depth viewport is copied into the `R32_SFLOAT` slot by the extension, version 2. Verified in `-VerifyPhase3` `[HW: RTX 3060 Ti]` | Yes (`depth_shared`): a full-screen pass turns the depth texture into metres, then a blit into the slot. Verified in `-VerifyPhase3` `[HW: RTX 3060 Ti]` | Yes (`depth_shared`): the texture with the metres is copied by the same plugin under the same fence value (ADR-029). Within `0.006 mm` of the test pillar. Verified in `-VerifyUnity` `[HW: RTX 3060 Ti]` |
| Window | Needs a small window and a display (`Xvfb` on Linux); the world is drawn in a `SubViewport` | None (`window-type offscreen`), but an OpenGL context | None (`-batchmode`, never `-nographics`); a small window as documented fallback, not tried |
| Row order | `top_left` | `bottom_left` | `bottom_left` |
| Draws only on request | Yes, confirmed with `frames_drawn` | Yes, confirmed with `frames_drawn` (the frame count of Panda3D's clock) | Yes: camera off, `Camera.Render()` per request, `frames_drawn` from `Camera.onPostRender` |
| Pitch, height, field of view | Yes | Yes | Yes. Pitch and height verified; other fields of view than 60° not tried with it |
| Native control, rigid bodies, sound | **No** | **No** | **No** |

### Key Risks & Mitigations

- **Unity license/CI automation friction:** Split CI cleanly (see below) so PRs never block on Unity licensing.
- **Hidden host coupling (`if world_id == "unity"`):** Automated grep lint rejecting engine/game names inside `relay/` core.
- **LH/RH basis flip bugs:** Mandatory `relay_conformance.py` axis-marker test with the `axis_markers` scene.

### Windows vs. Linux Test Strategy

- **PR-blocking Linux CI (`[SW]`):** Protocol v1.0 JSON Schema & framing fuzz tests, `relay_conformance.py` against **`sdk/adapter_template`**, **Godot**, **Panda3D**, and an **LH-basis mock adapter** (`--transport cpu`).
- **Optional / licensed Unity CI:** Runs automatically when Unity license & standalone build runner are configured.
- **Windows Local (`[HW: RTX 3060 Ti]` — Mandatory Phase 4A Exit):** Full GPU zero-copy pairwise matrix (`Sol ↔ Lune`, `Sol ↔ Vespera`, `Lune ↔ Vespera`), pixel-diff vs same-backend CPU ref, interactive walkthroughs. *(So far: both Unity pairs over the CPU path and with shared textures, `-VerifyUnity` at `bbfc33e`, with a pixel-diff for the pair with Lune and a search for late frames in the pair with Sol; `Sol ↔ Lune` in `-VerifyPhase2B` and `-VerifyPhase3`. Since `62bcedc` also the pixel-diff for the pair with Sol, in which Sol keeps the renderer of its GPU path on the CPU transport too, walks in both directions, and `configs/pair_sol_lune.json`. The user has played both Unity pairs by hand.)*

### Exit Criteria & Automated Acceptance Tests

- [x] `docs/protocol-v1.0.md` + JSON Schemas frozen and published; fuzz suite passes. *(Published, locked against silent changes, and the fuzz suite passes `[SW]`. Unity has run with it over the CPU path and with the GPU messages without needing a change `[HW: RTX 3060 Ti]`. The user has declared it final.)*
- [x] `sdk/adapter_template/` copied to a clean temp dir passes `relay_conformance.py` and completes a round trip. *(`[SW: software renderer of the template]`: `tests/test_phase4a_conformance.py`, `tests/test_phase4a_sdk.py`.)*
- [x] **Zero-edit swap proof:** `Sol ↔ Unity` and `Panda3D ↔ Unity` pass round-trip, depth occlusion, oblique clip, backward crossing, and persistent score tests using the **exact same Unity adapter** with **zero edits** to `relay/`, `sun/`, or `moon.py` (`git diff` verified). *(Passes `[SW: llvmpipe]` with a left-handed test adapter in Unity's place, and with the Unity adapter's own C# without Unity. With Unity itself, round trips, occlusion, exit clipping and scores pass for both pairs `[HW: RTX 3060 Ti]`, over the CPU path at `fdffaa0` and with shared textures at `bbfc33e`. Backward crossing passes for both pairs at `62bcedc`, with shared textures. `git diff`: the commits that added Unity (`838cbf9`) and its GPU path (`958edb9`) change nothing in `relay/`, `relay.py`, `sun/` or `moon.py`. The later host change `fd37a01` (ADR-030) only changes the default compositor for playing and its messages, and is not for Unity.)*
- [x] Engine Capability Gap matrix completed with verified entries (zero TBDs). *(Unity's two GPU rows were the last, at `bbfc33e`. What nobody has tried is named in the matrix.)*
- [x] **Playable build preserved** for all three pairwise configs. *(The two Unity pairs pass `--check` `[HW: RTX 3060 Ti]` at `fdffaa0`, and on both transports at `bbfc33e`, and `configs/pair_sol_lune.json` at `62bcedc`, with shared textures. The user has played both Unity pairs by hand and reports that they look smooth.)*

---

## 8. Phase 4B — Three-World Uninterrupted Live Trip *(In Progress)*

> **Status:** `relay/graph.py` (`WorldNode`, `PortalGraph`, `load_portal_graph`, `MultiWorldSession`) and `tests/test_phase4b_three_world.py` (depth-1 `skip_render` culling, INV-06 multi-hop traversal, and live 3-process RH+LH CPU trip) landed; live 3-engine `[HW: RTX 3060 Ti]` `Godot ↔ Unity ↔ Panda3D` trip, `configs/triple_sol_vespera_lune.json`, and multi-portal compositor remain pending.

### Goal

Deliver the roadmap's **long-term vision milestone** using the controlled test-bed engines: a **single uninterrupted trip through three independently running games simultaneously** (**Godot `Sol` ↔ Unity `Vespera` ↔ Panda3D `Lune`**), each maintaining its own visual style, rules, animations, and save state, using **non-recursive depth-1 portal visibility culling**.

### Prerequisites

- Phase 4A complete (all 3 pairwise matrices green, zero host edits verified).

### Concrete Workstreams & Sub-Tasks

1. **W4B.1 — Multi-world portal graph router (`relay/graph.py`)**
   - Load arbitrary `N`-world `worlds[]` / `portals[]` / `links[]` graph from config (`configs/triple_sol_vespera_lune.json`: e.g., `Sol` has 1 portal to `Vespera`; `Vespera` has 2 portals — one back to `Sol`, one forward to `Lune`; `Lune` has 1 portal back to `Vespera`).
   - Support **non-recursive depth-1 rendering**: render the active world + *only* directly linked neighboring worlds whose doorway has `aperture_px > 0` in the current frame (`skip_render: true` for hidden/non-adjacent worlds; **keep all 3 world simulations ticking**!).
   - Recursive portal-inside-portal views remain **explicitly out of scope** (show neutral matte/seal inside secondary doorway seen through a primary doorway).
2. **W4B.2 — N-world HUD & independent state isolation**
   - Replace `SHARDS {score} / 6` with config-driven per-world `hud_kv` aggregation (each game reports opaque local progress independently).
   - Multi-portal support in host compositor (renders up to `K` visible portal masks in active world with depth occlusion per doorway).
3. **W4B.3 — Uninterrupted 3-engine trip & persistence verification**
   - Automated + recorded walkthrough: start in `Sol` (start animation/collect shard #1) → cross to `Vespera` (collect shard, trigger mechanism) → cross to `Lune` (collect shard, turn around, verify `Vespera` still animated) → cross back (including one backward crossing!) → `Vespera` → `Sol`, confirming all 3 worlds preserved state independently with zero loading screens.

### Key Risks & Mitigations

- **3 simultaneous 1080p renderers exceed GPU/VRAM budget:** Strict non-recursive depth-1 visibility culling guarantees **at most 2–3 rendered views** even in a 3-world chain (typically 2 views in `Sol` or `Lune`, 2–3 in `Vespera` only when both doors face camera!). Benchmark and log `[HW: RTX 3060 Ti]` frame times honestly.
- **Secondary doorway recursion artifact:** Render clean non-recursive matte/emissive frame inside depth-2 apertures rather than stale/garbage pixels.

### Windows vs. Linux Test Strategy

- **PR-blocking Linux CI (`[SW]`):** Automated 3-world graph test (`Sol ↔ Vespera-mock ↔ Lune` under `--transport cpu`) verifying routing, `skip_render` culling, and independent `[3, 3, 3]` state persistence.
- **Windows Local (`[HW: RTX 3060 Ti]`):** Uncut live 3-engine trip (`Godot ↔ Unity ↔ Panda3D`), recording VRAM usage and p50/p95 frame times.

### Exit Criteria & Automated Acceptance Tests

- [ ] **Single uninterrupted 3-world trip** (`Godot → Unity → Panda3D → Unity → Godot`) recorded uncut with zero loading screens, distinct visual styles, independent animations ticking throughout, and all per-world state/scores intact.
- [ ] **Culling verified:** When standing in `Sol` facing `Vespera`, `Lune` receives `skip_render: true` while continuing simulation ticks; VRAM & p50/p95 frame times logged tagged `[HW: RTX 3060 Ti]`.
- [ ] **Playable build preserved** (`configs/triple_sol_vespera_lune.json`).

---

## 9. Phase 5 — Transfer Control Between Actual Games *(In Progress)*

> **Status:** `relay/session/handoff.py` (`HandoffFSM`, `HandoffState`, `HandoffAction`), error codes `5001`–`5003` (`ERR_HANDOFF_NACK`, `ERR_RESERVATION_EXPIRED`, `ERR_INPUT_EPOCH_STALE`), and `tests/test_handoff_faults.py` (INV-06 backward crossing, `ready == false` clamping, full-state fault injection, active-world crash recovery, stale `input_epoch` rejection, and 20-crossing trace) landed; W5.1 moddable PC game rubric, native OS input suppression adapter wiring, and `[HW: RTX 3060 Ti]` uncut live round trip remain pending.

### Goal

Move beyond host-owned locomotion: pair **one real moddable PC game** with an original Relay world, prepare the destination on approach (**forward OR backward**), freeze and hand off pose/velocity and **exclusive native input ownership** at crossing, and cleanly roll back into the source world if the destination fails or disconnects mid-crossing.

### Prerequisites

- Phase 4A and Phase 4B complete.

### Concrete Workstreams & Sub-Tasks

1. **W5.1 — Moddable PC game selection rubric (evaluate before committing)**
   Score candidate single-player games/runtimes (offline only; **no anti-cheat bypass**) on `0–3`; minimum `2/3` required in every mandatory row:
   - **Mandatory:** Camera pose read/write & custom FOV/oblique clip hook; player entity pose + linear/angular velocity read/write; reliable native OS input suppression / cursor-lock control; direct GPU render target capture (D3D11/D3D12/Vulkan); offline single-player mod stability & clear EULA/modding policy.
   - **Preferred:** Open-source/source-available or mature modding API (candidates to evaluate: open-source engines like Luanti/Minetest, or documented single-player mod ecosystems like Minecraft Fabric/Forge, Skyrim SKSE, GTA V ScriptHook).
   - **Explicit non-goal:** Translating inventories, quests, stats, or combat between games.
2. **W5.2 — Two-phase crossing FSM with explicit `handoff_freeze` (`relay/session/handoff.py`)**
   - Authoritative coordinator inside Relay Host.
   - `APPROACHING` triggers on **proximity** (`dist <= prepare_radius_m`, e.g., `3.0 m`) **OR** inward velocity toward portal plane — **NEVER** requiring `facing portal`, so **backward crossings** work identically! Also handle a fast-path if a teleport/sprint crosses without prior approach frames (clamp safely at threshold while running prepare + freeze).
   - Gate `APPROACHING → COMMITTING` strictly on **`ready == true`**; if destination is not yet ready at the threshold, clamp player safely at threshold or enter `SEALED_FALLBACK`.
   - Insert **`handoff_freeze` / `handoff_freeze_ack`** *before* `handoff_commit` so rollback restores an exact frozen pose with zero input drift during the ACK window!
3. **W5.3 — Single-owner input guarantee (`input_epoch` + native OS input suppression)**
   - **Hard invariant:** At zero instants may both source and destination consume the same keyboard/mouse event for locomotion.
   - Monotonic `input_epoch: uint64` incremented on every transition; adapters drop stale-epoch packets.
   - **Active native OS input suppression:** Real-game adapters MUST actively disable/suppress their own native OS input polling (DirectInput / RawInput / `GetAsyncKeyState` / SDL pump) whenever `role == "observer"` or `input_epoch` mismatches — not merely ignoring Relay-forwarded packets.
   - **Windows focus/input architecture:** Relay Host owns the single top-level visible window + RawInput capture (avoiding `SetForegroundWindow` races), forwarding normalized input exclusively to the active `input_epoch` owner.
   - **Key-state carry-over:** Snapshot `held_actions` (`W/A/S/D`, `Shift`, `Space`, crouch) at `FREEZE`; synthesize clean `key_up` on source at `finalize` and `key_down` on destination so holding `W` or `S` crosses smoothly without leaving the source avatar running off a cliff!
4. **W5.4 — Transactional rollback, active-world crash & doorway sealing**
   - On `handoff_nack`, timeout, disconnect, or `DXGI_ERROR_DEVICE_REMOVED` during `APPROACHING` / `FREEZING` / `COMMITTING` / `AWAITING_ACK`: unfreeze source at the exact frozen pose/velocity under `input_epoch + 1`, seal doorway (`SEALED_FALLBACK`).
   - If the *inactive* peer crashes during `ACTIVE_DEST`: keep player uninterrupted in `ACTIVE_DEST` and seal the return doorway.
   - **Active-world crash transition:** If the *currently active* world crashes/disconnects, immediately transition to the surviving peer's **last safe portal exit pose** (if healthy, showing clear HUD recovery notice and sealing the dead world's doorway) — or perform clean session termination with diagnostic dump if no healthy peer survives.
5. **W5.5 — Automated fault-injection harness (`tests/test_handoff_faults.py`)**
   - Inject kills/timeouts/NACKs at **every state** (`APPROACHING`, `FREEZING`, `COMMITTING`, `AWAITING_ACK`, post-ACK pre-finalize, inactive-peer crash, **and active-world crash**).

### Two-Phase Crossing State Machine

```mermaid
stateDiagram-v2
    [*] --> ACTIVE_SOURCE
    ACTIVE_SOURCE --> APPROACHING: dist <= prepare_radius OR inward vel toward portal (any facing!)
    APPROACHING --> ACTIVE_SOURCE: leaves volume / TTL expires
    APPROACHING --> SEALED_FALLBACK: dest disconnect / NACK / timeout
    APPROACHING --> FREEZING: swept crossing AND dest ready==true (else clamp at threshold)
    FREEZING --> COMMITTING: handoff_freeze_ack (exact frozen pose saved)
    FREEZING --> ROLLBACK: freeze timeout / error
    COMMITTING --> AWAITING_ACK: handoff_commit sent (input_epoch+1, held_actions)
    AWAITING_ACK --> ACTIVE_DEST: handoff_ack(accepted=true)
    AWAITING_ACK --> ROLLBACK: NACK / timeout / dest crash
    ROLLBACK --> ACTIVE_SOURCE: restore exact frozen pose & unfreeze (epoch+2), seal door
    ACTIVE_DEST --> ACTIVE_SOURCE: reverse crossing (symmetric, forward or backward)
    ACTIVE_DEST --> EMERGENCY_EXIT: active world crashes -> surviving peer safe exit (or clean exit)
    SEALED_FALLBACK --> ACTIVE_SOURCE: player safe; retry when peer reconnects
```

#### Handoff Message Schemas (`Protocol v1.1`, optional)

A host of 1.0 repeats `control_mode: "native_handoff"` in `hello_ack` although it has no handoff. So v1.1 offers and confirms handoff with a **new capability**, and an adapter must not take the repeated `control_mode` as a yes.

| Message | Key Fields | Semantics |
| :--- | :--- | :--- |
| `handoff_prepare` | `reservation_id`, `portal_id`, `predicted_pose`, `predicted_vel`, `ttl_ms` | Warm destination chunks/physics/render target; DO NOT transfer control |
| `handoff_ready` | `reservation_id`, `ready: bool`, `reason?` | Destination ready for instant commit |
| `handoff_freeze` / `handoff_freeze_ack` | `crossing_seq`, `frozen_pose`, `frozen_vel`, `ang_vel`, `held_actions[]` | Source locks input & reports exact rollback snapshot before commit |
| `handoff_commit` | `reservation_id`, `crossing_seq`, `input_epoch`, `exact_pose`, `exact_vel`, `ang_vel`, `held_actions[]` | Destination places player, validates non-colliding spawn, suppresses observer input |
| `handoff_ack` | `reservation_id`, `crossing_seq`, `input_epoch`, `accepted: bool`, `actual_pose?`, `reason?` | Atomic acceptance point — host flips active owner |
| `handoff_finalize` | `crossing_seq`, `input_epoch`, `new_role: "observer" \| "active"` | Source switches to observer, suppresses native OS polling, clears held keys |
| `handoff_abort` | `reservation_id`, `crossing_seq`, `input_epoch`, `reason` | Unfreezes source at exact `frozen_pose` / cancels reservation |

### Key Risks & Mitigations

- **Observer game still reads OS keyboard/mouse directly:** W5.3 mandates active native OS polling suppression inside real-game adapters when `role == "observer"`.
- **Win32 focus fighting / cursor pop:** Relay Host owns single foreground window.
- **Destination spawn blocked by dynamic obstacle:** Quick capsule overlap check returns `accepted=false, reason="SPAWN_BLOCKED"` → exact frozen-pose rollback.
- **Real game crash kills entire session:** Active-world crash transitions cleanly to surviving peer's safe portal exit (or clean exit if none).

### Windows vs. Linux Test Strategy

- **PR-blocking Linux CI (`[SW]`):** `test_handoff_faults.py` driving mock/template adapters through every state (including backward crossing without prior facing, `ready == false` clamping, `FREEZING` rollback, duplicate `crossing_seq`, stale `input_epoch`, inactive crash, and **active-world crash**).
- **Windows Local (`[HW: RTX 3060 Ti]`):** Uncut live round trip (Game ↔ Relay world) with native controls on both sides, forward + backward crossings, plus deliberate live adapter kills during `APPROACHING`, `FREEZING`, and `COMMITTING`.

### Exit Criteria & Automated Acceptance Tests

- [ ] Rubric document committed selecting one moddable PC game with verified camera, pose/velocity, native input suppression, and GPU capture APIs (zero anti-cheat conflict).
- [ ] **Uncut recorded round trip** (Game ↔ Relay world) with native controls on both sides, continuous world animation, and zero loading screens.
- [ ] **Backward-crossing test (native controls):** Running **backward** through the doorway emerges **still facing the original world** at the **same speed** with zero camera snap or key hitch.
- [ ] **Single-owner input trace:** Across 20 forward/backward crossings, **0 timestamps** show both adapters accepting locomotion input, **0 stuck keys**, and verified observer native OS input suppression.
- [ ] **Fault-injection recovery:** Killing/disconnecting destination in `APPROACHING`, `FREEZING`, `COMMITTING`, and `AWAITING_ACK` restores player at the exact frozen pose in source with doorway sealed; killing active world executes safe surviving-peer emergency exit (or clean shutdown) with **0 hangs**.
- [ ] **Independent save states verified** after round trip.
- [ ] **Playable build preserved.**

---

## 10. Phase 6 — Optional Experiments *(Strictly Gated)*

> [!IMPORTANT]
> **Gate Rule (intentional tightening of [`docs/handoff-v0.1.md:69`](docs/handoff-v0.1.md#L69)):** Do NOT begin any Phase 6 workstream until **Phase 4A**, **Phase 4B**, and **Phase 5** pass all exit criteria. Every experiment lives behind an explicit opt-in feature flag or separate branch.

### 6.1 Single Rigid-Body Ownership Transfer
- Pass **one** rigid body (e.g., crate) through a portal using authoritative ledger (`object_id`, `owner_adapter_id`, `object_epoch`, `transfer_id`) and 2PC (`PREPARE → GHOST_STRADDLE → COMMIT → ACK → FINALIZE`). While straddling, owner simulates physics and peer renders a kinematic ghost proxy. Non-goal: no joints, ragdolls, or fluids.
- **Exit test:** Throw **100** rigid bodies back and forth with mid-flight drop injection; assert `count(authoritative_live_bodies) == 100` always (**0 lost, 0 duplicated**).

### 6.2 Cross-Portal Spatial Audio
- Both v0.1 adapters currently mute audio (`--audio-driver Dummy`, `audio-library-name null`). Transform active listener pose (`T_AtoB · listener_A`) and mix destination audio through a virtual aperture emitter (distance attenuation + occlusion LPF) via WASAPI/PipeWire or adapter stem bus.
- **Exit test:** Source behind doorway pans properly on strafe and muffles when occluded or facing away.

### 6.3 Multi-Player / Independent Actors
- Array of actor states with independent `world_id` and `input_epoch`. Cap view budget per actor (cost grows up to `2N`+ views).
- **Exit test:** Two actors occupy opposite worlds, see each other through the doorway, and cross independently.

### 6.4 Remote / LAN Machines
- Uncompressed 1080p60 RGB8 requires `5.97 Gbps` (`746.5 MB/s`), saturating `1 GbE`. Requires GPU low-latency video codec (NVENC H.264/HEVC/AV1 over UDP/SRT/WebRTC) + yaw timewarp reprojection. Loopback tokens are **localhost-only**; LAN requires **mTLS**.
- **Exit test:** Playable two-PC LAN demo reporting glass-to-glass p50/p95 latency honestly vs. same-PC zero-copy baseline.

### 6.5 Scaled & Tilted Non-Euclidean Portals *(demoted from Phase 3)*
- Support `scale_factor != 1.0` and tilted/rolled doors (`upright_lock: false`, full quaternion roll transfer).
- **Critical scaling invariant:** When `scale_factor = s_{A→B} ≠ 1.0`, transform **must** scale velocity (`s_{A→B} · R · v`), **and** scale remote **`near_m`, `far_m`, and `clip_bias` by `s_{A→B}`** so perspective depth, near-plane clipping, and straddle guards match the scaled world geometry!
- **Exit test:** `A → B → A` round trip within `< 1e-5` math error for `s ∈ {0.5, 2.0}` and `pitch=20°, roll=15°` portals with intact skybox and clip precision.

---

## 11. Windows vs. Linux Testing & Engine Matrix

### Environment Roles

| Environment | GPU / Renderer Tag | Primary Purpose | Automated in CI? |
| :--- | :--- | :--- | :---: |
| **Linux CI (headless)** | `[SW: llvmpipe / lavapipe]` via `Xvfb` | Unit tests, framing/protocol fuzzing, conformance (`sdk`, Godot, Panda3D, LH mock), CPU ref pixel diffs, CSV schema, FSM fault injection, 3-world CPU graph | **Yes (PR-blocking)** |
| **Windows CI (optional)** | `[SW: WARP]` | Windows build validation, Job Object / compile checks, `test_geometry.py` | Optional |
| **Licensed Unity CI (optional)** | `[SW / HW]` | Unity adapter build & CPU `RFloat` conformance matrix when license present | Optional / licensed |
| **Windows Local Target PC** | **`[HW: RTX 3060 Ti]`** | **Authoritative** benchmarks (P1/P2/P4B), Win32 NT handle zero-copy interop, TDR/barcode tests, live depth/clip/skybox tests, 3-engine live trip (P4B), native game handoff (P5) | **Local release gate** |
| **Linux Local GPU (optional)** | `[HW: Linux GPU]` | `AF_UNIX` `SCM_RIGHTS` + DMA-BUF / `binary_semaphore_pair` zero-copy validation | Optional |

### Engine-by-Environment Matrix

| Engine / Component | Windows RTX 3060 Ti (`HW`) | Windows CI (`SW`) | Linux CI (`SW: Xvfb`) | Notes |
| :--- | :--- | :--- | :--- | :--- |
| **Relay Host (`relay.py` + compositor)** | Full GPU (OpenGL window, ADR-021) + CPU ref | CPU ref + build | CPU ref + shader unit | Keeps `--transport cpu` green everywhere |
| **Godot 4 (`Sol`)** | `Forward+` (`SubViewport` + tiny window) + `gl_compat` | `gl_compat` CPU ref | `gl_compat` under `Xvfb` | `--headless` disables rendering; needs display |
| **Panda3D 1.10 (`Lune`)** | `pandagl` + ext-mem/WGL shim | Offscreen CPU ref | Offscreen Mesa under `Xvfb` | No native D3D11/12 or Vulkan in 1.10.x |
| **Unity (`Vespera`, P4A/B)** | CPU path verified at `fdffaa0`, GPU path at `bbfc33e` (`-VerifyUnity`, `D3D11`, ADR-029) | Its C# without Unity (.NET) | Its C# without Unity (.NET) | LH-basis mock and the headless build cover PR-blocking CI |
| **Moddable PC Game (P5)** | Native game + hook + OS input suppression | Mock adapter only | Mock adapter only | Real game tests run locally |

> **Reporting Rule:** Every benchmark table, PR note, and commit message citing performance MUST prefix metrics with its environment tag (e.g., `[HW: RTX 3060 Ti, Driver 5xx.xx, 1080p]` or `[SW: llvmpipe, Xvfb, 360p]`).

---

## 12. Risk Register

| ID | Risk | Likelihood | Impact | Phase | Mitigation |
| :--- | :--- | :---: | :---: | :---: | :--- |
| R1 | Panda3D 1.10 GL ext-mem/WGL interop fails or hits driver quirks | Med | High | P2 | 100-line spike first; try `WGL_NV_DX_interop2`; `shm_staging` contingency only if spike fails. |
| R2 | Godot `gl_compatibility` → `forward_plus` alters sRGB/tonemapping vs. v0.1 | High | Med | P2 | Lock `srgb_encoded_unorm` contract; compare GPU vs CPU **same backend**, log `gl_compat` delta separately. |
| R3 | Hybrid laptop / multi-GPU runs adapters on different GPUs | Med | High | P1–P2 | Assert DXGI `AdapterLuid` / VK `deviceUUID`; downgrade cleanly to CPU ref with warning. |
| R4 | Crashed adapter stalls GPU fence wait → Windows TDR kills host/peer | Med | High | P2+ | Bounded host-side fence check/watchdog before GPU wait; quarantine slot → `FAULTED` / `SEALED_FALLBACK`. |
| R5 | Lengyel oblique clip breaks reversed-Z precision, skybox, or post-FX | High | Med | P3 | Corrected view-space `C` numerator; unclipped skybox pass; frustum-corner straddle guard; `clip_plane`/`shader_discard` fallbacks. |
| R6 | Observer game continues reading raw OS keyboard/mouse or focus steals | High | High | P5 | Active OS input suppression in observer role + `handoff_freeze` + `input_epoch` + Relay-owned window. |
| R7 | Commercial game update or anti-cheat blocks modding/capture | Med | High | P5 | Score offline single-player moddable games; never bypass anti-cheat; pin tested build version. |
| R8 | Orphaned adapter subprocesses survive host crash / deadlock on pipe | Med | Med | P1+ | Windows Job Object (`KILL_ON_JOB_CLOSE`), Linux `PR_SET_PDEATHSIG`/pgroup, `proc.poll()` in accept, file logs. |
| R9 | Scope creep into shared inventories, scaled/tilted doors, or Phase 6 | High | High | All | Local-state boundary, scaled/tilted demoted to P6.5, strict P4A+P4B+P5 gate before P6. |
| R10 | Software CI results mistaken for RTX 3060 Ti performance | Med | Med | P1+ | Mandatory `renderer_kind` CSV column and `[HW]`/`[SW]` prefixing. |
| R11 | Pair-specific hacks (`if world_id == "unity"`) erode universality | Med | High | P4A+ | Zero-edit swap gate + grep lint rejecting adapter names inside `relay/` core. |
| R12 | Loopback token auth exposed on LAN in Phase 6 | Low | High | P6 | Bind strictly to `127.0.0.1` / `AF_UNIX` in v0.1–v1.0; require mTLS for non-loopback. |

---

## 13. Architectural Decision Records (ADRs)

| ADR | Decision | Status | Rationale | Alternatives Rejected |
| :--- | :--- | :---: | :--- | :--- |
| **ADR-001** | Separate OS processes per engine + Relay host + OS job supervision | Accepted | Matches distinct games, isolates crashes, cleans up orphans cleanly (Job Object / `PR_SET_PDEATHSIG`). | Single-process DLL merge; unsupervised subprocesses. |
| **ADR-002** | Retain CPU `RGB8` path (`--transport cpu`) permanently | Accepted | Deterministic golden oracle for same-backend pixel diffs and headless CI. | Deleting CPU path after Phase 2. |
| **ADR-003** | Split control plane (length-prefixed JSON) and bulk plane (shared GPU VRAM) | Accepted | Framing hardened in P2 (`v0.2`) and frozen in P4A (`v1.0`); `AF_UNIX` `SCM_RIGHTS` on Linux, TCP + `DuplicateHandle` + `CloseHandle` on Windows. | `SCM_RIGHTS` over TCP (impossible); raw 1080p60 over TCP; NDJSON. |
| **ADR-004** | Host-allocated shared texture rings + 1 VRAM-to-VRAM producer blit | Proposed (P2) | Uniform lifetime/format/DACL security; avoids non-exportable Godot viewports and `frame_post_draw` timing traps. | Producer-allocated disparate handles. |
| **ADR-005** | Two sync modes: `d3d12_fence`/`timeline_fence` AND `binary_semaphore_pair` | Proposed (P2) | `GL_EXT_semaphore` cannot import Vulkan timeline semaphores; binary pair keeps Linux GL clean. | Assuming timeline semaphores work everywhere in OpenGL. |
| **ADR-006** | `shm_staging` is contingency-only; P2 GPU stack provisional pending P1 memo | Accepted | Prevents premature complexity before RTX 3060 Ti API probe proves what is needed. | Committing to a 3-tier transport matrix before measuring. |
| **ADR-007** | Portable `R32_SFLOAT` color surface for cross-API depth + planar `-z` comparison | Accepted; the shared GPU surface is built as in ADR-027 and verified on `[HW: RTX 3060 Ti]` | Cross-API raw `D32_SFLOAT` interop is brittle; planar `-z` matches linearized depth (no GL `[0,1]` remap!). | Comparing raw NDC depth or Euclidean ray distance. |
| **ADR-008** | Corrected Lengyel oblique clip (view-space `C` numerator) + skybox & frustum-corner guards | Accepted (P3; implemented by ADR-020) | Eliminates `z < 0` empty-room constraint while preventing tilted-plane sky clipping & corner straddling. | Clip-space `C'` numerator (bug); scalar `1.5*near` guard. |
| **ADR-009** | Rigid `SE(3)` upright portals in P3; scaled & tilted portals in P6.5 | Accepted | Keeps P3 focused on believable doorways; ensures `s ≠ 1` properly scales `near`/`far`/`clip_bias` later. | Premature non-Euclidean math inside P3 exit gate. |
| **ADR-010** | Canonical Relay basis: RH, Y-up, `-Z` forward, meters; string IDs from P3 | Accepted | Matches existing `relay.py`/Godot math; string IDs eliminate 2-slot `side` limits before P4A/4B. | Z-up/LH canonical basis; permanent `0/1` slot indexing. |
| **ADR-011** | Keep inventories, quests, and combat strictly local to each game | Accepted | Universal runtime without an impossible global RPG schema. | Global gameplay ontology inside Relay core. |
| **ADR-012** | Phase 4A pairwise matrix → Phase 4B live 3-world trip (non-recursive depth-1) | Accepted | Isolates adapter bugs in pairs first, then delivers the core 3-game uninterrupted trip vision before P5. | Leaving 3-world routing unscheduled. |
| **ADR-013** | Authoritative host FSM with `handoff_freeze`, proximity-only approach, `input_epoch` + OS input suppression | Proposed (P5) | Supports forward & backward crossing, guarantees single input owner, and rolls back to an exact frozen pose. | Requiring `facing portal` (breaks backward walk); dropping packets without suppressing OS polling. |
| **ADR-014** | Explicit non-goals: no recursive portals, no MMO sync, no universal physics solver, no anti-cheat bypass | Accepted | Protects focus until core 3-game trip and P5 handoff succeed. | Premature platformization before P4B/P5. |
| **ADR-015** | Composable capability traits & modular `relay/` + `adapters/<engine>/` plugin architecture (thin root `relay.py` facade, declarative `adapter.json`, trait-based registries, declarative CI discovery) | Accepted | Avoids unmaintainable `engine_type` conditionals as engines scale; enforces `INV-02` structurally; keeps v0.1 `relay.py` imports and `adapters.json` backward-compatible; eliminates per-engine CI YAML copy-paste. | Hardcoded `engine_type` enums; monolithic `relay.py`; copy-pasted per-engine CI jobs. |
| **ADR-016** | Godot D3D12 producer contract: (1) the producer copy requires the same DXGI typeless family as the ring (`R8G8B8A8_{TYPELESS,UNORM,UNORM_SRGB}`), not the identical format; (2) Sun renders into a `SubViewport` of exactly the session resolution, decoupled from the OS window, and the root viewport MUST sample it every frame; (3) a hardware gate passes only if **both** peers are still `ACTIVE` after its measured frames (kill gate: both before the kill, the survivor after it) | Accepted | The first Step 2B run on `[HW: NVIDIA GeForce RTX 3060 Ti, Driver 595.71]` **FAILED**. Godot creates RGBA8 render targets as `R8G8B8A8_TYPELESS`, so every Sun copy was rejected (`src=27 dst=28`; the bytes are already sRGB-encoded, so the color contract is unchanged). The 1080p source was also smaller than the ring, most likely because Windows clamped the decorated 1920×1080 window (the log had no sizes; the error now prints them). Root sampling leaves the texture in the `SHADER_RESOURCE` layout (enhanced barriers) or the `PIXEL_SHADER_RESOURCE` state (legacy). Godot uses only enhanced barriers when `OPTIONS12.EnhancedBarriersSupported`, and D3D12 forbids a legacy barrier on a texture with an enhanced layout other than `COMMON`, so the producer copy uses the same barrier model as Godot. Sun was sealed in every GPU session, so that run's barcode, kill and benchmark **PASS results were invalid and its Step 2B timings MUST NOT be quoted**. The host also treated the sealed peer's normal exit as a crash; liveness checks now skip quarantined peers. `[SW: WARP]` copy test added to Windows CI (legacy barriers always, enhanced barriers when the device supports them). | Forcing a typed format in Godot (engine fork); borderless or larger OS window (still tied to the desktop size); overriding the barrier state via `RELAY_GODOT_SRC_STATE` (fragile); always using legacy barriers (out of spec on enhanced layouts); trusting gate metrics without checking peer state. |
| **ADR-017** | Frame watchdog semantics: (1) `frame_timeout_ms` is one budget per frame covering a peer's reply **and** its fence, default `2,000 ms` everywhere (`DEFAULT_FRAME_TIMEOUT_MS`); (2) the clock alone never seals a peer: after the deadline the host reads the peer's socket and samples its fence once more, and accepts a delivered reply with a complete fence; (3) a dead producer is detected by EOF or process exit, also during a fence wait or on a frame that skips the peer, never by waiting out the budget; (4) hardware gates report hitches (max frame, frames > `100 ms`, slowest 5 frames) without a threshold, every Step 2A gate also requires all peers `ACTIVE` (kill gate: the survivor, after 60 more frames), and a zero handle count fails the soak; (5) Step 2A always runs Sun on `cpu_rgb8_tcp`, because `--transport auto` makes Sun a second GPU peer on another renderer once its Step 2B library is built, which would invalidate the parity reference and the comparison with earlier runs | Accepted | The second Step 2B run on `[HW: NVIDIA GeForce RTX 3060 Ti, Driver 595.71]` passed 4/5 gates; the soak failed when Moon was sealed at frame `4559` (`GPU frame_resp watchdog timeout`). Two defects were found. The implementation defaulted to `100 ms`, undocumented drift from the specified `2,000 ms`, so one `100 ms` hitch permanently sealed a world. The host could also seal a peer that had already replied, because it judged expiry without reading the socket while its own clock ran during another peer's fence wait or a host stall (reproduced `[SW]`). **Cause of the hardware failure (corrected by ADR-018):** almost certainly a real Moon stall. Moon leaked memory, and in both later runs a table resize at the same frame `4559` took about `132 ms`, more than the `100 ms` budget. The false seal is a separate defect that this run did not need. Timeout messages now give the phase and elapsed time. **Correction:** the Step 2A soak recorded Moon's handles as `137 -> 0`. A live process never has 0 handles, so Moon had exited before the soak ended and the "0 handle leaks over 10,000 frames" claim is withdrawn. **Known deviations from Section 3.5:** the GPU watchdog is capped at `2,000 ms`, so `--check` uses that instead of `10,000 ms`; inline CPU frames use `10,000 ms` in interactive mode too; a GPU peer that is alive but does not answer a `skip_render` frame has no GPU deadline, so it ends the session after `10,000 ms` instead of being sealed. | Keeping `100 ms` (seals on ordinary hitches); only raising the timeout (keeps the false seal, hides hitches, and a producer killed between its reply and its fence would stall the host for `2 s`); a separate budget per peer (host block grows with peer count); failing a gate on hitches (no evidence yet for a threshold). |
| **ADR-018** | Engine-agnostic leak and benchmark gates: (1) an adapter that drives its own frames MUST run its engine's per-frame housekeeping, on skipped frames too; (2) the 10,000-frame soak gates private memory (`<= 64 MB`) and dedicated VRAM (`< 16 MB`) as well as handles, for the host and for **every** adapter, over 10 samples after 300 warmup frames; a value that still cannot be measured after about a second of retries fails the gate. **The `64 MB` limit suits the current adapters only:** a garbage-collected engine (Unity, JVM, .NET) can grow by more without leaking, so it must be revisited when one is added (done for Unity: it stays, ADR-029); (3) each adapter is measured, and in the kill gate terminated, as the whole process tree below the pid Relay spawned, and recovery is timed up to the frame in which the peer is sealed; (4) the conformance tool has a short `memory_growth` check that needs no GPU. It fails only if memory grows by more than `8 MB` in each of ten 150-frame windows, so a heap that is collected within them passes; (5) the Step 2B benchmark measures `gpu` and `cpu` on the same engine backends and compositor at every resolution, and compares with the Phase 1 and Step 2A baselines only at `640x360`; (6) the Step 2B runner also gates the scripted walkthrough on both transports, both runners gate crossing poses and frames accepted after the kill, and Step 2B records the `gl_compatibility` vs `forward_plus` delta without gating it; (7) **added after commit `04e5a01`:** growth of handles is also the highest later sample minus the first. If a process exceeds the limit of `16` handles, and nothing else fails, the same session runs **one** second block of as many frames. The gate then passes only if no process rises more than `16` above its count at the start of that block at any sample, and every other limit holds over the whole run. The step is always reported. Handles are listed by object type at the start, after a rise of more than 4 and at the end of each block, as a diagnostic only | Accepted | Runs of both steps on commit `dce8c2f` passed 5/5 on `[HW: NVIDIA GeForce RTX 3060 Ti, Driver 595.71]`, yet Moon stalled at the same frames in both (`1105`, `2257`, `4559`, `9169`; rising from about `30` to `295 ms`). Moon calls `renderFrame()` itself, so Panda3D's task that frees unused states never ran: about 120 KB leaked per frame and the state table stalled the process each time it doubled. `[SW: llvmpipe]`, 10,000 frames of the real `moon.py`: `110 -> 1274 MB` with spikes up to `176 ms` before the fix, `74.9 -> 74.9 MB` and at most `11.5 ms` after it. The fix is confirmed on hardware: Moon stays at `435 MB` over 10,000 frames without the stalls. No gate could see the leak, because only handles were counted. For Moon even those were most likely the wrong process: a Windows virtual environment's `python.exe` only launches the real interpreter, so ADR-017's `137 -> 0` and the later `137 -> 134` probably describe the launcher (its behavior was confirmed with CPython 3.12 for Windows under Wine, not on the target PC). **Why a second block:** on `04e5a01` Step 2A failed with host handles `717, 717, 717, 714, 714, 714, 714, 735, 734, 734, 734` after each 1,000 frames: one step of `+21`, flat before and after. A leak in the frame path would grow steadily, but one settled step and a rare recurring one look the same in a single block. Reading the presented path found no handle that is left open per frame, and Step 2B with the same host code gained none, so the cause is unknown. That run stays recorded as failed. **What it can miss:** a step that recurs less often than once per block. Per-process VRAM comes from the Windows performance counter `GPU Process Memory`, the source Task Manager uses, so no adapter has to cooperate. | A Moon-only memory check (the next engine can leak too); Panda3D's `garbage-collect-states 0` (Moon failed with it); running all of Panda3D's task manager (it would also render); VRAM through NVML (per-process use is not available under WDDM) or DXGI (own process only); reporting unmeasured VRAM as a pass; multiples against a `640x360` baseline at other resolutions; raising the handle limit (hides a slow leak); judging the last sample only (misses a spike); repeating the confirmation until it passes. |
| **ADR-019** | One near/far range per session, negotiated only when it matters: (1) the host sends `projection {near_m, far_m}` in `hello_ack` if depth is requested or the planes are set (default `0.025` / `200 m`), and nothing otherwise; (2) an adapter MUST apply it and report the camera's real values with every depth plane; (3) on a mismatch the host drops that world's depth, warns once and keeps the world running | Accepted | Depth from different ranges cannot be compared or checked. But changing a far plane moves depth-tied edge pixels: measured `[SW]`, `far = 200` changed 1 pixel in each of 2 of 9 views of the Godot world and the golden `angle.png`, and `far = 4000` changed the Panda3D world instead. Sending the range only when needed does not change default images. (They are not byte-identical from run to run anyway: the Panda3D world already varied between two outputs before this change.) **Compatibility:** an adapter that advertises depth but does not report `projection` still runs (the host warns once) but now fails the conformance check. | Always sending one default (changes golden images in one world or the other); failing the session on a mismatch (a wrong far plane only affects occlusion). |
| **ADR-020** | Exit clipping: the host sends one view-space plane per request, the adapter chooses how to apply it. (1) The host computes plane and straddle guard, so no adapter repeats that math; (2) no field means no clipping, so nothing can be left over after a crossing; (3) opt-in (`--exit-clip`), because it also sends `projection`, which can move single edge pixels (ADR-019); (4) the Godot world uses `matrix` through `RenderingServer.camera_set_xr_projections` with a single matrix; (5) the sky is always exempt | Accepted | This roadmap expected a shader `discard` for Godot, because `Camera3D` offers no custom projection. The `RenderingServer` call does, in both renderers. It covers every object whatever its material, leaves colours alone, and no difference in frame time was measurable `[SW]`. The call is meant for XR, so the adapter advertises the mode only if the engine has it. **Limit:** Godot derives near/far distances for clustered lights, shadow splits, fog and SSAO from the matrix. The reference world has none of these; a Godot game that does must check them or use `shader_discard`. | Shader `discard` in every material (must reach each material of a game, and disables early depth tests); clip state set by separate messages (can go stale at a crossing); letting each adapter compute the plane (repeats portal math per engine). |
| **ADR-021** | Direct GPU present through an OpenGL window instead of a DXGI `FLIP_DISCARD` swapchain: (1) `GlWindowPresenter` (`relay/compositor/present.py`) opens a `pygame` OpenGL window whose context the compositor also uses; it scales and draws the HUD in a shader and swaps; (2) `Session(presenter=...)` asks for presented output, the default stays a surface, and `read_surface()` reads a presented frame back on demand; (3) at most one unfinished frame is queued when `present()` returns, every GPU wait has a limit, and the GPU is drained (bounded) before shared textures are deleted; (4) before the next `frame_req` the host checks, bounded, that the GPU has executed its last release signal; (5) `--present {auto,gpu,cpu}`: `auto` uses the GPU window with the GPU compositor and falls back to the `pygame` path with one message, `gpu` fails instead, `cpu` is the permanent reference; VSync is requested for play and the capped benchmark and is off for `--uncapped`; (6) both hardware runners gate the presented picture against the surface output, count readbacks, repeat the kill in a presented session, soak a presented session, time frames up to GPU completion after the swap (failing if the driver reports VSync), with the older composited figure kept apart, and sweep the barcodes of both peers for 500 presented frames without making the CPU wait for the frame being checked (`relay/compositor/barcode_probe.py`) | Accepted (verified `[HW: NVIDIA GeForce RTX 3060 Ti, Driver 595.71]` on `04e5a01`: every present gate of both steps passes) | The shared D3D12 textures and fences are already imported into OpenGL (ADR-016 to ADR-018). A window in that same context needs no second interop step, no native module, and works on Linux CI too. A DXGI swapchain would need either `WGL_NV_DX_interop2` or a D3D12/Vulkan rewrite of the compositor. **What is lost:** explicit flip-model control, a waitable swapchain for latency control, tearing and HDR control; a driver setting can override VSync without the reported swap interval showing it. The time at which a picture reaches the screen is not measured. **Cost `[SW: llvmpipe]`:** no gain; `p50` per frame rises by about `2` to `4 ms` (`640x360`: about `15` to `17 ms`; `1280x720`: about `38` to `42 ms`), because scaling and the window copy then run in the software renderer. **On `[HW]` (Step 2B)** presenting is slightly slower than compositing with a readback at `640x360` and faster above it: `p50 4.615` vs `4.494 ms` at `640x360`, `5.585` vs `6.963 ms` at `1280x720`, `6.188` vs `10.131 ms` at `1920x1080`. **Why a second barcode sweep:** the first one reads every source back in its own frame, and that wait is just what a presented session lacks. The probe stores the barcode cells with transform feedback, because `glReadPixels` into a buffer still waited for all queued work on `llvmpipe`. **Three findings:** the readback had hidden an ordering hazard. Host and producer signal one timeline, so a release signal still queued behind the producer's next, higher value would move the fence backwards and could get a healthy peer sealed; point 4 prevents that. And `fence_wait_ms` was read from a clock that ticks in `15.6 ms` steps on Windows before Python 3.13, which explains the exact `15`/`16`/`31 ms` values in earlier hardware tables (now fixed); it does not explain the Step 2A slowdown from `6.436` to `8.997 ms`, whose cause is unknown. The slowest-frames tables now list the host stages. Third, on Linux SDL draws the `pygame` window with its own OpenGL context and assumed it was still current, so `--bench --compositor gpu` composited a wrong picture or crashed; the CPU display path now keeps SDL off OpenGL when the compositor runs on the GPU. Not observed on Windows, but not tested there either. **Correction:** the Phase 1 baseline of `38.707 ms` includes scaling and display (about `1.6 ms`), while the Step 2A/2B figures so far ended at the composited picture, so their multiples were not quite like for like. The runners now compare the presented figure with Phase 1. | DXGI `FLIP_DISCARD` swapchain now (second interop layer or compositor rewrite; revisit if hardware numbers or latency call for it); keeping the CPU readback; dropping the `pygame` path. |
| **ADR-022** | Render only on request: (1) an adapter MUST draw exactly one engine frame per `frame_req` without `skip_render`, and none in between. The exception is what an engine draws before the first request: its startup frame and, in Sun, the warm-up of the depth pass; (2) it does this without a sleep that adds latency to the wait for requests; (3) an adapter SHOULD report its engine's own frame counter as the optional `telemetry.frames_drawn`. The conformance check `render_on_request` compares it with the requests, and says that it checked nothing if the field is missing; both soaks report it without gating it; (4) Sun switches Godot's render loop on for a request and off in `frame_post_draw`, and its `SubViewport` uses `UPDATE_ONCE` | Accepted (tested `[SW: llvmpipe]` and `[SW: lavapipe]`; on `[HW: RTX 3060 Ti]` at `2caa418` Sun drew exactly as many frames as requested in both soaks) | The host drives every frame, but Godot's own main loop kept drawing Sun's window and `SubViewport` with VSync off. `[SW: llvmpipe]`, `640x360`: between `2375` and `3271` draws for `420` requests before, `421` after (one at startup), and Sun's CPU use while no request was pending fell from at least `150 %` to about `75 %` of a core. **Frame times on that software renderer hardly change:** over 8 alternating pairs of runs the median `p50` went from `28.3` to `25.9 ms`, with single runs scattered between `24` and `32 ms`; `p95` shows no clear change, and Sun's own `render_ms` rose by about `1 ms`. On a GPU such frames compete with the host and the other worlds. **Hypothesis, not proven:** this explains the uneven Step 2A times on `04e5a01` (waits of 15 to 40 ms for the GPU, Sun replies of 18 ms with 1 ms of rendering). On `2caa418` Step 2A is more even (`p95 18.628 → 7.081 ms`), which fits, but other code changed too, and single slow Sun replies of up to 19 ms remain. **What remains:** Sun still polls its socket in Godot's main loop. On Windows the shortest sleep is about a millisecond, so it does not sleep. Forward+ can still run a draw that only frees resources; it renders no scene and is not counted. The window repaints with the next requested frame. Moon and the adapter template block on their socket and already complied. | A frame cap or sleep in Sun's loop (adds latency); `RenderingServer.force_draw()` in `_process` (draws before Godot applies the new transforms, so it shows the previous tick); a conformance limit on CPU use (some engines have to poll). |
| **ADR-023** | Worlds and doorways by id, one doorway model for all sessions: (1) host state is keyed by `world_id`, and a `PortalLink` describes the doorway in two-world sessions too; (2) numbers stay as a thin layer over the ids: `Player.side`, lookups by position in per-world maps, the `side` metric and CSV column, and `BENCH_COLUMNS` for the default pair; (3) names, colors and goals are optional manifest fields with neutral defaults, and `relay.py --config` runs any two worlds of a portal graph file; (4) every session moves players with `move_through_doorways()`; (5) the `0.05 m` hysteresis is a push-out: a crossing ends at least that far in front of the exit doorway, also where another wall or the bounds push back; (6) `player_radius_m` narrows the opening at jambs and lintel, while a wall still stops the player at `0.015 m`; (7) both ends of a link must have the same size; (8) worlds of a two-world session have the old room as default bounds, worlds of a graph have none | Accepted | Two ideas of a doorway had already drifted apart: only the multi-world code knew position, yaw and hysteresis. The numbers stay because tests, the hardware runners and recorded CSVs use them; they are derived, so they cannot disagree. A push-out needs no state, does not block a player who turns round in the doorway, and is larger than the straddle zone (about `0.039 m` at 16:9), so exit clipping is on in the first frame after a crossing up to about 21:9. **Changed for the default pair:** only the position after a crossing that would have ended closer than `0.05 m`. A radius in front of the wall would have changed where the player stands in existing runs. **Limit:** the straddle zone is larger than the hysteresis if `near_m` is raised above about `0.032 m`, or at very wide images (`0.059 m` at 32:9); there clipping can stay off for the first centimetres after a crossing. | A lock or timer after a crossing (blocks turning back, needs state in every session); requiring `0.05 m` of travel behind the plane before crossing (the camera would look at the scene behind the doorway); renaming every `side` at once (breaks runners and saved CSVs for no gain); colors in the graph file only (each pair would repeat them). |
| **ADR-024** | Camera pose, pitch and doorways in any wall: (1) yaw and pitch with their rates are the only stored orientation; `rot_quat` and `ang_vel` are derived in one place, and roll is `0`; (2) the new camera fields `rot_quat`, `vel`, `ang_vel` and `fov_v_deg` are added next to `x`, `y`, `z`, `yaw`, `pitch`, and no existing adapter needs them; (3) there is no `pos` list and no per-frame `near_m`/`far_m`, because `x`, `y`, `z` and `hello_ack.projection` already carry them; (4) a click gives the mouse to the view, `Esc` or losing focus frees it, and `Esc` quits only while it is free; pitch is limited to ±80° and missing on `v0.1`, which cannot send it; (5) the host tells adapters with a scene variant where the doorway is (`RELAY_SCENE_DOORWAY`), and they place the test objects relative to it; (6) a portal graph can name a `scene_variant`; (7) the conformance check `camera_rotation` compares an adapter's pictures with each other, so it needs no markers; it fails only for a known mistake that clearly explains them, and is `PARTIAL` if it cannot tell; (8) the picture and walk checks are one module that both the tests and the hardware runner use | Accepted | Section 6 asked for a pose with `pos`, `rot_quat`, `near_m` and `far_m` in every request. Sending the same value twice invites two adapters to use different copies. Holding the mouse button to turn cannot look around freely, and hiding the cursor needs a clear way back. Test objects fixed at `z = 0` cannot test a doorway elsewhere. The reference worlds have no colour markers, so `axis_markers` never checked their rotation. **Limits:** nothing uses `vel` and `ang_vel` yet; `clear_doorway` exists only in the reference worlds; `camera_rotation` cannot judge a scene without visible detail, and a large HUD or view model, a strong vignette, automatic exposure, film grain or a wrong field of view can leave it `PARTIAL`. The walk check redraws the 3 pictures before and the 5 from each crossing on, and allows 5 differing pixels, because Panda3D was seen to change one between two draws of one pose. The picture checks miss a clip plane that lies too far back: with `clip_plane` up to 0.85 m, where the far side of the `exit_wall` is, and with Godot's `matrix` mode up to 0.3 m (measured on `[SW: llvmpipe]`). The conformance check finds it from about 12 cm. | Quaternion as the stored state (needs a rule to keep roll at `0`, and drifts); replacing `yaw`/`pitch` on the wire (breaks every adapter); moving the scenes' objects for good (changes the default images); a separate set of checks in the hardware runner (two meanings of one criterion). |
| **ADR-025** | Protocol v1.0 as built: (1) no `configure_portal`; a request holds all that an adapter needs, and GPU surfaces have `surface_init`, `surface_ack` and `surface_teardown`; (2) `protocol_version` states the minimum that an adapter needs; optional features are offered as capabilities whatever version is announced; the host uses only what it knows, ignores the rest at every level and confirms what it uses in `selected_features`; a minor version only adds optional things, and the host accepts `1.0.x` and `0.2.x`; (3) a digest per schema and version (`lock.json`) makes a test fail if the rules change and the version does not, and v1.0 is a candidate until a third engine has run; (4) every fault of an adapter ends with an `error` message and a documented code, and nothing it sends may surface as another exception; (5) the host answers heartbeats but sends none; (6) a portal graph finds adapters by id in `adapters/` next to the graph file, then in the host's folder, then in `adapters.json`, and refuses unknown keys; (7) CI runs `tools/check_adapters.py`, which finds adapters by manifest; those outside `adapters/` are listed in `environments/engines.json`; (8) the conformance tool has its own small schema validator; (9) the axis markers are a scene variant (`axis_markers`), and what a check could not see is `PARTIAL`, also `render_on_request` without `frames_drawn` (before: `PASS` with a note); every check is described in the SDK README; (10) in a graph file, `config` replaces `title`, `name`, `theme` and `goal` only | Accepted. On (3): Unity has run with v1.0 over the CPU path (`fdffaa0`) and with its GPU messages (`bbfc33e`) without needing a change; the user then declared it final | (1) and (5) describe what the code has done since Phase 2; a message that nobody reads would only be one more thing to get wrong, and a hung adapter already meets the frame timeout. (2) Announcing the newest version would lock an adapter out of every older host for nothing, and a host that refuses what it does not know would do the same. Values that describe every picture (`origin`, `colorspace`, `control_mode`) cannot be ignored, so a later version adds a new capability instead. (4) Before, the host closed the connection without a word, and deeply nested JSON, huge numbers or a wrong type could end it with a traceback. (6) A new adapter needs a folder and no edit anywhere. (8) No new dependency for adapter authors; it agreed with `jsonschema` on 21,000 random messages. (9) No real game has red, green and blue boxes in those places, so the check failed for everyone but the template. (10) The file described a whole manifest in `config`, which the code only half supported | Doorways in the protocol; heartbeats with a miss limit now; `jsonschema` as a requirement; one CI step per engine; leaving `axis_markers` out for every real world; calling v1.0 final without a third engine |
| **ADR-026** | Foreground occlusion is on by default when someone plays: (1) `relay.py` without `--check`, `--bench` or `--barcode-sweep` defaults to `v0.2` with occlusion; `--no-occlusion` turns it off; (2) an explicit `--protocol v0.1` plays without occlusion and says so, and is an error only together with an explicit `--occlusion`; (3) the scripted modes keep `v0.1` without occlusion unless asked; (4) every run prints whether occlusion is on, the CSV `notes` and `barcode_report.json` record the worlds with depth switched on, and `env_host.json` what was requested; (5) the library default `Session(request_depth=False)` stays | Accepted (the user's decision; tested `[SW: llvmpipe]`) | A doorway that is drawn over a column in front of it breaks the illusion. Benchmarks and golden images must stay comparable with earlier runs, and the hardware runners choose depth themselves. The default scenes do look different: their columns and gems stand in front of the doorway's wall, which hid them before. In 24 views, with either compositor, every pixel that depth changed shows an object in front of that wall; the agreed near/far planes moved one pixel in 4 of them (ADR-019). **Cost:** depth travels inline through the CPU on every transport, except where the shared depth plane of `W3.1` is used (ADR-027): `+4.7 ms` per frame at `640x360`, the default size, and `+72.0 ms` at `1920x1080` when this was decided (`[HW: RTX 3060 Ti]`, `2caa418`, `--transport gpu`); since ADR-027 `+0.25` and `+0.26 ms` with the shared plane, `+0.96` and `+13.09 ms` inline (`fdffaa0`). | Waiting for the shared depth plane (hides a working feature); occlusion in every mode (breaks comparisons); `v0.1` as the default for playing (cannot carry depth) |
| **ADR-027** | Depth in a second shared texture per slot: (1) the host allocates a ring `plane: "depth"`, `R32_SFLOAT`, next to the colour ring of a `gpu_win32_nt` world; it has the same size, slots, `origin` and **the same fence values**, no fence of its own, and no life of its own: quarantine, sealing and teardown of the colour ring cover it. (2) It is the optional capability `depth_shared`, offered whatever version is announced and confirmed in `selected_features`; a request names it with `depth_surface_id`, and only the same field in the answer says that the slot holds this frame's depth. (3) If its set-up fails on either side, or the adapter later sends its depth inline, that world **falls back to inline depth**, also with `--transport gpu`, and the host prints the reason; `last_metrics["depth_transport"]` records how the depth came, and the hardware gates fail on a fallback. (4) The texture holds linear metres. The planned fields `depth_range`, `reversed_z`, `infinite_far`, `near_m` and `far_m` of the descriptor are dropped; near and far stay in `hello_ack.projection` and are reported per frame (ADR-019). (5) The GPU compositor samples it directly and counts `aperture_px` with an occlusion query. A presented frame does not wait for that count: until the GPU has it, `aperture_px` is that of the doorway without anything in front of it, and the new metric `aperture_exact` is `False`. (6) The Godot extension has a version number (`get_interop_version`); an older build keeps shared colour and sends its depth inline, with a message that says how to rebuild it. (7) The schemas of `1.0.0` were recorded again in `lock.json`, because nothing of 1.0 is published yet | Accepted; verified on `[HW: RTX 3060 Ti]` at `fdffaa0` (12/12 gates of `-VerifyPhase3`) | Occlusion is on by default, and inline depth cost `p50` +72.0 ms per frame at `1920x1080` and +4.7 ms at `640x360` `[HW: RTX 3060 Ti, driver 595.71, commit 2caa418]`, while drawing the picture costs about 1 ms. Measured with the shared plane on the same GPU at `fdffaa0`: +0.26 and +0.25 ms. (1) One fence value for both textures makes it impossible to combine colour and depth of different frames, and adds no state to the slot machine. (3) `--transport gpu` is strict because a CPU picture would falsify what the user asked to see or measure. Here the picture is the same and only slower, and ending the session over an optimisation would be worse; the message and the metric keep it from going unnoticed. (4) Those fields describe a raw depth buffer, which each engine stores in another way. If the producer converts, no host code depends on an engine's depth range. (5) The pixel count used to come from the depth array on the CPU, which no longer exists; waiting for the GPU would stall every presented frame. Nothing in the host decides by the exact count: culling uses geometry | Raw `D32_SFLOAT` handles (not portable between APIs; each engine has another format); a second fence (two values that could disagree); failing the session if the depth ring fails; a silent fallback; reading the depth back for `aperture_px` |
| **ADR-028** | How the Unity adapter is built: (1) Built-in Render Pipeline with our own shaders and no downloaded packages; (2) the player uses Mono and Direct3D 11, runs with `-batchmode` and never `-nographics`; (3) everything that needs no engine (protocol, scene, view mathematics) is in C# without `UnityEngine`, and CI runs it under plain .NET with a software renderer; (4) it is built in a copy outside the repository; (5) Windows only at first, written for Unity 6000.7; (6) the GPU plugin uses Direct3D 11 through `GetNativeTexturePtr`, not `IUnityGraphicsD3D12` | Accepted. (1), (2) and (4) **verified on `[HW: RTX 3060 Ti]`** with Unity 6000.7.1f1 at `fdffaa0`; (6) built as ADR-029 describes, and verified there too at `bbfc33e` | (1) It works without any asset or set-up. Unity deprecates it, but supports it through the whole life of 6.7 LTS; URP would need a pipeline asset and a package that changes with every version. The manifest lists three built-in modules (IMGUI, UI Elements, JSON) that the code does not need: nothing documents how an Editor in batch mode behaves with none at all. (2) Mono comes with every Windows Editor, and one picture at a time gains nothing from D3D12. (3) CI has no Unity licence, and this way the parts where sign errors hide are tested on every push. (4) Opening the project would change tracked files, and `Library` must not lie in a synced folder. (6) Relay's textures and fence can be opened by D3D11.4 too, which needs none of Unity's licensed headers and no tracking of its resource states |
| **ADR-029** | The GPU path of the Unity adapter: (1) one plugin of our own shares colour **and** depth under one fence value; the metres are a texture already; (2) the work runs in `GL.IssuePluginEvent`, so after the camera's draws in the same command stream; `frame_resp` goes out only once that event has run, and the wait for it ends after `1 s`, before the host's frame timeout of `2 s`. After that the frame is given up, and no other is tried, so a fence value is never signalled late; (3) before `hello` the player opens the device and sends one empty event. `gpu_win32_nt`, `d3d12_fence` and `depth_shared` are offered only if that worked, otherwise `depth_shared_reason` says why not; (4) a refused ring falls back to inline pixels, but a copy that fails later ends in `error` `2003` with its `frame_id`, and the host closes that world's doorway, as for Sol; (5) a PC without a C++ compiler gets a player for the CPU path only; `build.json` and `-VerifyUnity` say so, and the result is then `CPU ONLY`, never `PASS`; (6) the soak keeps the `64 MB` limit of ADR-018 for Unity | Accepted, verified on `[HW: RTX 3060 Ti]` at `bbfc33e` ([`docs/phase4a-unity-report.md`](docs/phase4a-unity-report.md)), and in CI `[SW]`: the C# against the real host over doubles, the plugin on WARP | (1) The design in the adapter's README left depth inline. With occlusion on, which is the default, that would keep a readback in every frame, and Relay has had a shared depth plane since ADR-027. (2) Unity may render on another thread, and a reply before the signal would let the host sample an unfinished slot. (3) The DLL being there does not show that Unity calls it or that the driver has fences. (4) The host has no way back to inline pixels once a slot is in use, and changing that is not an adapter's business. (5) The CPU path is the reference and must stay easy to build. (6) ADR-018 asks for a new look when a garbage-collected engine is added: the session allocates nothing per frame, which a test checks, and the CPU path grew by `+0.7 MB` in 150 frames. On hardware Vespera grew by `+0.25 MB` in 3,000 frames on the GPU path, so the limit stays | Depth inline; `IUnityGraphicsD3D11` (licensed headers for nothing more than the device); `CommandBuffer.IssuePluginEventAndData` (a pointer to keep alive per frame, where a struct in the plugin does); waiting on the CPU for the host's release; a binary plugin in git; failing the build without a compiler |
| **ADR-030** | The GPU compositor is the default when someone plays: (1) `relay.py` without `--check`, `--bench` or `--barcode-sweep` defaults to `--compositor auto`, and `--present auto` then shows the picture from the GPU; (2) where OpenGL 3.3 or the shader does not work, the CPU reference compositor takes over, with a message that says why; (3) the scripted modes keep `cpu`, `--transport gpu` keeps the strict `gpu` in every mode, and an explicit `--compositor` always wins; (4) `run-local-windows.ps1 -Play` follows the same rule, also with `-Transport auto`, which was strict `gpu` before; (5) the default of `--transport` stays `cpu`, and so does `Session(compositor="cpu")` | Accepted (after the user asked why it was not the default; tested `[SW: llvmpipe]`, as a default not yet tried on hardware) | With the CPU reference compositor a frame took `38.7 ms` at `640x360` (Phase 1) and `40.97 ms` with Unity (`fdffaa0`), about 25 frames per second. With the GPU compositor and the same CPU transport it took `6.473 ms` (Step 2B, `2caa418`, without occlusion); all `[HW: RTX 3060 Ti]`. Whoever did not know the option got the slow picture. CI checks that both compositors draw the same picture (`SSIM >= 0.995`), and `INV-05` is untouched: the CPU path stays the reference for tests and the fallback. **Side effect:** on Windows `--transport auto` shares textures only with a GPU compositor, so when playing it now does so without `--compositor gpu`. **Software OpenGL** gets no special case: on `llvmpipe` playing Sol and Lune took `44.6 ms` per frame (`p50`) with the GPU compositor and `57.5 ms` with the reference at `640x360`, and `275` and `408 ms` at `1920x1080` `[SW: llvmpipe, one thread, one run each]`. Windows without a graphics driver has only OpenGL 1.1 and falls back | `gpu` as the default (no picture at all where it fails); `auto` in every mode (benchmarks and checks would change, and depend on the computer); `--transport auto` as the default (a separate decision; Sol needs its extension built, and Unity's GPU path has not run on hardware); choosing the CPU reference on software renderers (it was slower there too) |

---

## 14. Vision Anchor & Anti-Context-Rot Checklist

Every contributor and AI agent MUST run this checklist before opening or merging a PR:

- [ ] **Vision preserved:** Does this move us closer to a live, perspective-correct doorway between *separately running* games (forward **and** backward crossing, zero loading screens, both worlds running)?
- [ ] **Zero pair-specific hacks:** Does adding/swapping a game require only **one adapter + config**, with zero game-name branches inside `relay/`?
- [ ] **Local-state boundary intact:** Are inventories, quests, combat, and save files kept local unless explicitly scoped as an opt-in pairwise contract?
- [ ] **Playable build check:** Does the demo still launch and run interactively after this PR?
- [ ] **CPU reference & same-backend parity intact:** Does `--transport cpu` stay green, and do GPU diffs compare against the **same engine backend**?
- [ ] **Honest hardware provenance:** Are all numbers prefixed `[HW: RTX 3060 Ti]` vs. `[SW: llvmpipe / WARP]`, with provisional choices & theoretical budgets clearly labeled?
- [ ] **Phase gate respected:** Are we staying inside the active phase without sneaking in Phase 6 experiments (including scaled/tilted portals, audio, rigid bodies, LAN)?
- [ ] **Sync, safety & cleanup intact:** No `DUPLICATE_CLOSE_SOURCE` misuse, no `SCM_RIGHTS` over TCP, no `selectors` + `makefile("rb")`, no unbounded GPU fence waits, no undrained child pipes, and Job Object / `PR_SET_PDEATHSIG` cleanup intact?
- [ ] **Math accuracy:** View-space `C` in Lengyel numerator, OpenGL sampled depth treated as `[0, 1]`, planar camera-space `-z` comparison, frustum-corner straddle guard, string `world_id`/`portal_id`?
- [ ] **Prior art & scope hygiene:** Free of "first ever" claims (acknowledging DryxioGTA and Minecraft × GTA V Passthrough); unrelated comments preserved; zero generated `*.png`/`*.csv` files left in repo root?
