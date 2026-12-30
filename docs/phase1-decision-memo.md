# Relay Phase 1 — W1.6 Phase 2 Decision Memo

> **Status:** Locked (Phase 1 Complete → Phase 2 Active)  
> **Source Dataset:** `bench_frames.csv` (`env_host.json`, `env_sun.json`, `env_moon.json`)  
> **Provenance:** `[HW: NVIDIA GeForce RTX 3060 Ti, Driver 595.71, 640x360]` (`renderer_kind=hardware`)  
> **Companion Specs:** [`ROADMAP.md`](../ROADMAP.md) §4–§5 · [`docs/SYSTEM_DESIGN_AGENTS.md`](SYSTEM_DESIGN_AGENTS.md) §4 & §8

---

## 1. Benchmark Run & Captured Environment Metadata

- **Dataset:** `1080` non-warmup frames analyzed (`180` warmup discarded, `1260` total) across `3` independent runs (`[1, 2, 3]`) at `640x360`, `uncapped`.
- **Payload size (p50):** `1,382,400 B/frame` (2 packed `RGB8` views).
- **Straggler distribution:** `moon`: `567` frames, `sun`: `513` frames.
- **Telemetry caveat:** Adapter-reported `sun_ipc_send_ms` and `moon_ipc_send_ms` lag by 1 frame (each reply header carries the previous frame's send duration).
- **Host (`env_host.json`):** `Windows-10-10.0.19045-SP0`, Python `3.11.9`, numpy `2.4.6`, pygame `2.5.9`, panda3d `1.10.16`, `nvidia-smi`: `NVIDIA GeForce RTX 3060 Ti, 595.71, 8192 MiB`, display adapters: `['NVIDIA GeForce RTX 3060 Ti']`.
- **Sun (`env_sun.json`):** Godot `4.8.0`, rendering method `gl_compatibility`, adapter `NVIDIA GeForce RTX 3060 Ti` (NVIDIA), API `3.3.0 NVIDIA 595.71`, `RenderingDevice` available `False`, `vsync_mode = 0`.
- **Moon (`env_moon.json`):** Panda3D pipe `OpenGL`, renderer `NVIDIA GeForce RTX 3060 Ti/PCIe/SSE2` (NVIDIA Corporation), driver `4.6.0 NVIDIA 595.71`.
  - **Windows GL interop extensions PRESENT (all 6):**
    - `GL_EXT_memory_object`
    - `GL_EXT_memory_object_win32`
    - `GL_EXT_semaphore`
    - `GL_EXT_semaphore_win32`
    - `WGL_NV_DX_interop`
    - `WGL_NV_DX_interop2`
  - **Linux-only extensions absent (expected on Windows):** `GL_EXT_memory_object_fd`, `GL_EXT_semaphore_fd`.

> **Unmeasured follow-ups:** Diagnostic `1280x720` and `1920x1080` runs were not part of this `640x360` dataset and will be captured alongside `gpu` vs `cpu` comparisons in Phase 2 `W2.6`.

---

## 2. Measured Baseline Results — `[HW: NVIDIA GeForce RTX 3060 Ti, Driver 595.71, 640x360]`

### Overall Stage Timings (`1080` Non-Warmup Frames)

| Stage | p50 (ms) | p95 (ms) | p99 (ms) | max (ms) | IQR (ms) |
| :--- | ---: | ---: | ---: | ---: | ---: |
| `dispatch_ms` | 0.135 | 0.200 | 0.249 | 0.333 | 0.020 |
| `sun_render_ms` | 0.464 | 0.937 | 1.805 | 3.334 | 0.199 |
| `sun_readback_ms` | 0.990 | 2.207 | 3.764 | 15.820 | 0.556 |
| `sun_convert_ms` | 0.466 | 0.680 | 0.808 | 1.045 | 0.074 |
| `sun_ipc_send_ms` | 0.611 | 0.951 | 1.171 | 2.041 | 0.146 |
| `moon_render_ms` | 2.572 | 3.904 | 5.804 | 9.515 | 1.754 |
| `moon_readback_ms` | 0.588 | 0.913 | 1.097 | 1.433 | 0.086 |
| `moon_convert_ms` | 0.048 | 0.093 | 0.112 | 0.163 | 0.011 |
| `moon_ipc_send_ms` | 0.449 | 0.666 | 0.796 | 0.980 | 0.108 |
| `host_wait_first_ms` | 3.838 | 5.376 | 6.759 | 12.837 | 0.792 |
| `host_wait_second_ms` | 1.425 | 2.790 | 4.586 | 13.914 | 0.635 |
| `ipc_overhead_ms` | 1.777 | 2.828 | 3.343 | 3.613 | 0.891 |
| `flip_ms` | 0.015 | 0.022 | 0.033 | 0.247 | 0.002 |
| `mask_ms` | 2.240 | 3.241 | 3.811 | 4.302 | 0.607 |
| `copy_blend_ms` | 2.205 | 3.389 | 3.956 | 5.007 | 0.912 |
| **`facade_trim_ms`** | **26.134** | **33.300** | **36.872** | **46.126** | **3.519** |
| `upload_scale_ms` | 1.139 | 1.604 | 1.875 | 8.267 | 0.119 |
| `present_ms` | 0.465 | 0.677 | 0.813 | 2.495 | 0.112 |
| **`e2e_frame_ms`** | **38.707** | **48.048** | **52.026** | **61.115** | **4.732** |

### Per-Regime Summary (`360` Frames Each)

| Regime | Aperture px (min/p50/max) | p50 Coverage | `moon_render_ms` p50 | `sun_render_ms` p50 | `facade_trim_ms` p50 | `e2e_frame_ms` p50 | `e2e_frame_ms` p95 |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| `hidden` | `0 / 0 / 0` | `0.0%` | 1.170 ms | 0.488 ms | 25.331 ms | **36.526 ms** | 42.928 ms |
| `partial` | `30336 / 92286 / 230400` | `40.1%` | 2.983 ms | 0.373 ms | 28.477 ms | **40.915 ms** | 50.610 ms |
| `fullscreen` | `0 / 230400 / 230400` | `100.0%` | 1.855 ms | 0.555 ms | 25.729 ms | **38.541 ms** | 47.684 ms |

### Overlapping Critical Path Check

- `sun_total` p50: **`2.687 ms`** (p95 `4.222 ms`, p99 `5.804 ms`, max `17.420 ms`)
- `moon_total` p50: **`3.663 ms`** (p95 `5.151 ms`, p99 `6.947 ms`, max `10.627 ms`)
- `max(sun_total, moon_total)` p50: `3.800 ms` vs `sum(sun_total, moon_total)` p50: `6.150 ms`
- `host_wait_total` (`first + second`) p50: `5.367 ms` (`Wait / max = 1.41x`, `Wait / sum = 0.87x` — warning: serialized or high IPC stall via `ipc_overhead_ms = 1.777 ms`)

---

## 3. Phase 2 Decision Gates (`ROADMAP.md` §4)

| Gate | Observed (p50 / p95) | Status | Action |
| :--- | :--- | :---: | :--- |
| Host CPU compositing >= 30% | **`32.089 ms` (`82.9%` of `38.707 ms` e2e)**; `facade_trim_ms = 26.134 ms` | **TRIGGERED** | Move mask/facade/blend/upscale into Phase 2 GPU shader pass first (`W2.3`). |
| Hidden ~= Fullscreen (wasted invisible render) | **`hidden = 36.526 ms`, `fullscreen = 38.541 ms` (`0.95x`)** | **TRIGGERED** | Add `skip_render` optimization for `aperture_px == 0` in Phase 2 (keep sim ticking). |
| Engine asymmetry > 2x | `sun_render_ms = 0.464 ms`, `moon_render_ms = 2.572 ms` (`moon` `5.55x` slower) | **TRIGGERED** | Profile `moon` first; prototype Phase 2 Step 2A with `moon` producer. |
| Readback + convert + send + IPC >= 45% | `4.153 ms` (`10.7%` of `38.707 ms` e2e) | CLEAR | Below 45% at 360p solely because CPU compositing dominates; still eliminated by zero-copy interop before 1080p (`746.5 MB/s` theoretical raw RGB8). |
| `sun_render_ms` > 10 ms @ 360p (HW) | `0.464 ms` @ `640x360` | CLEAR | Godot 360p render time healthy; confirm `vsync_mode=0` and GPU identity. |
| Frame pacing jitter `p95 / p50 > 2.0` | `48.048 / 38.707` (`1.24x`) | CLEAR | Frame pacing variance within 2x median. |

---

## 4. Locked W1.6 Engineering Decisions for Phase 2

1. **GPU Shader Compositor First (`W2.3`):**
   - Immediately move analytic portal `mask()`, `facade()` ribs/emblem, trim glow, active/remote blend, and vertical UV flip (`origin == "bottom_left"`) into a single GLSL 330 fullscreen shader pass (`relay/compositor/gpu_compositor.py` via `moderngl` first, then native DXGI `FLIP_DISCARD` / Vulkan 1.3 swapchain compositor for zero-copy VRAM sampling).
   - **Rationale:** Host CPU compositing consumes **`32.089 ms` (`82.9%`)** of total `38.707 ms` frame time on RTX 3060 Ti (`facade_trim_ms` alone is `26.134 ms`). Eliminating this bottleneck yields the largest immediate speedup while preserving `CpuRgbCompositor` (`--transport cpu`) permanently as the golden correctness oracle (`INV-05`).

2. **`skip_render` Optimization When `aperture_px == 0`:**
   - Enable `skip_render: true` on `v0.2` `frame_req` (and opt-in `--skip-hidden-render`) when the portal aperture covers `0` pixels, **while keeping the remote world simulation ticking** (`INV-01`).
   - **Rationale:** `hidden` (`36.526 ms`) currently costs `0.95x` of `fullscreen` (`38.541 ms`).

3. **Zero-Copy GPU Interop Order & Contingency Closure (`W2.2` / `W2.4`):**
   - Standardize on the host-allocated triple-buffered ring (`SLOT_COUNT = 3`, `SharedSurfaceDesc`, TDR-safe watchdog & slot quarantine in `relay/transport/ring.py`).
   - **Step 2A target — `moon` (Panda3D, `pandagl`):** Use **`GL_EXT_memory_object_win32` + `GL_EXT_semaphore_win32`** (`GL_HANDLE_TYPE_D3D12_FENCE_EXT` / timeline fence path; `WGL_NV_DX_interop2` available as fallback). `moon` is the render straggler (`2.572 ms` vs `0.464 ms`, `5.55x`; total `3.663 ms` vs `2.687 ms`).
   - **`shm_staging` contingency formally NOT needed:** All 6 Windows GL interop extensions (`GL_EXT_memory_object`, `GL_EXT_memory_object_win32`, `GL_EXT_semaphore`, `GL_EXT_semaphore_win32`, `WGL_NV_DX_interop`, `WGL_NV_DX_interop2`) are confirmed present on Driver `595.71`. Per `ROADMAP.md` ADR-006, `shm_staging` will NOT be built.
   - **Step 2B target — `sun` (Godot 4.8 `forward_plus`):** Upgrade the GPU adapter profile to `forward_plus` (`RenderingDevice` external memory import + 1 VRAM-to-VRAM blit) while keeping `gl_compatibility` intact for `--transport cpu` CI (`INV-05`).

4. **Secondary Diagnostic Items Tracked for `W2.6`:**
   - Investigate `ipc_overhead_ms = 1.777 ms` (`host_wait_total / max = 1.41x`) after moving compositing off CPU and switching to `v0.2` framing / zero-copy interop.
   - Fix the 1-frame lag in adapter-reported `*_ipc_send_ms` telemetry headers when updating adapters.
   - Capture `640x360`, `1280x720`, and `1920x1080` `cpu` vs `gpu` comparisons tagged `[HW: NVIDIA GeForce RTX 3060 Ti, Driver 595.71, <WxH>]` in `W2.6`.
