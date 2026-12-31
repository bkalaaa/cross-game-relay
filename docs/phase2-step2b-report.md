# Relay Phase 2 Step 2B Hardware Verification Report

## Current run (extended runner, ADR-018)

> Archived unchanged from the local Windows run `.\run-local-windows.bat -VerifyPhase2B`. The report does not record its commit. Its gates exist only since `42faffd`, so it ran on that commit or a later one.

> **Reading this run**
> - **Moon's leak is fixed on hardware.** Memory, VRAM and handles of all three processes are flat over 10,000 frames, and no frame took longer than `36.8 ms` (`275.8 ms` before).
> - **The benchmark stops before the picture reaches the window.** It includes copying the finished picture from the GPU back to the CPU, but not the CPU resize and display that follow in the game (`present_ms = 0` in the CSV). On-screen frame times are longer than these.

- **Provenance:** `[HW: NVIDIA GeForce RTX 3060 Ti/PCIe/SSE2, GL 4.6.0 NVIDIA 595.71]`
- **Overall Result:** `PASS`
- **Resolutions:** `640x360, 1280x720, 1920x1080`
- **DXGI AdapterLuid:** `0x00000000_0x0000e3b8`

| Gate | Status | Key Metrics |
| :--- | :---: | :--- |
| Same-backend dual-GPU parity (forward_plus CPU vs gpu_win32_nt) | **PASS** | worst MAE=0.000/255, worst p99=0.000/255, min SSIM=0.99998, gpu_bytes_rx=0; not gated: default engine backends (Godot gl_compatibility) vs forward_plus, both on the CPU transport: worst MAE=0.541/255, worst p99=9.000/255, min SSIM=0.99831 |
| 500-frame dual-GPU barcode integrity sweep | **PASS** | checked=1000/1000, tearing=0, stale=0, bytes_rx=0 |
| 10000-frame handle, memory and VRAM leak soak (host + sun + moon) | **PASS** | host: handles -4 (708->704), private -0.7 MB (496.6->495.5), VRAM +0.0 MB (54.7->54.7); sun: handles +0 (623->623), private -0.0 MB (411.3->411.2), VRAM +0.0 MB (153.2->153.2); moon: handles -13 (2694->2681), private +0.0 MB (435.3->435.2), VRAM +0.0 MB (8.5->8.5); max=36.8 ms, frames>100ms=0 |
| Mid-frame adapter kill / bounded watchdog test (sun) | **PASS** | killed=sun, recovery=45.53 ms (< 500 ms, sealed in frame 1 after the kill), peer_state=SEALED_FALLBACK, survivor_state=ACTIVE after 60 more frames, stale=0 (barcode checks after the kill=60), handle_delta=-86 |
| Playable build walkthrough (--transport gpu and cpu) | **PASS** | gpu: 78 frames, two crossings, scores kept, cpu: 78 frames, two crossings, scores kept |
| Multi-resolution dual-GPU benchmark (640x360, 1280x720, 1920x1080) | **PASS** | [HW: NVIDIA GeForce RTX 3060 Ti/PCIe/SSE2, GL 4.6.0 NVIDIA 595.71] 640x360: gpu p50=4.885 ms (p95=6.097, p99=6.999, max=8.3 ms, frames>100ms=0, 500 frames), cpu p50=7.383 ms (p95=8.351, p99=8.967, max=9.4 ms, frames>100ms=0, 200 frames), 1.51x vs CPU transport, 7.92x vs Phase 1 and 1.32x vs Step 2A (640x360 baselines); 1280x720: gpu p50=7.589 ms (p95=9.769, p99=10.282, max=10.6 ms, frames>100ms=0, 500 frames), cpu p50=28.191 ms (p95=37.806, p99=45.704, max=58.8 ms, frames>100ms=0, 200 frames), 3.71x vs CPU transport; 1920x1080: gpu p50=11.541 ms (p95=14.185, p99=15.676, max=18.8 ms, frames>100ms=0, 500 frames), cpu p50=68.913 ms (p95=76.297, p99=85.448, max=102.3 ms, frames>100ms=1, 200 frames), 5.97x vs CPU transport |

### Benchmark: GPU transport vs CPU transport

Same engine rendering backends, host compositor and pose mix; only the frame transport differs. End-to-end frame times in ms.

| Resolution | Transport | Frames | p50 | p95 | p99 | Max | p50 speedup vs CPU |
| ---: | :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| 640x360 | gpu | 500 | 4.885 | 6.097 | 6.999 | 8.3 | 1.51x |
| 640x360 | cpu | 200 | 7.383 | 8.351 | 8.967 | 9.4 | - |
| 1280x720 | gpu | 500 | 7.589 | 9.769 | 10.282 | 10.6 | 3.71x |
| 1280x720 | cpu | 200 | 28.191 | 37.806 | 45.704 | 58.8 | - |
| 1920x1080 | gpu | 500 | 11.541 | 14.185 | 15.676 | 18.8 | 5.97x |
| 1920x1080 | cpu | 200 | 68.913 | 76.297 | 85.448 | 102.3 | - |

### Resource growth: 10000-frame handle, memory and VRAM leak soak (host + sun + moon)

Limits: handles +16, private memory +64 MB, dedicated VRAM < +16 MB. Memory growth is the highest later sample minus the first. Adapters are measured as whole process trees.

| Process | PIDs | Handles | Private memory | Dedicated VRAM |
| :--- | :--- | :--- | :--- | :--- |
| host | 78524 | -4 (708->704) | -0.7 MB (496.6->495.5) | +0.0 MB (54.7->54.7) |
| sun | 74424 | +0 (623->623) | -0.0 MB (411.3->411.2) | +0.0 MB (153.2->153.2) |
| moon | 78128, 40420 | -13 (2694->2681) | +0.0 MB (435.3->435.2) | +0.0 MB (8.5->8.5) |

Private memory / dedicated VRAM in MB after each block of measured frames:

| Frame | host | sun | moon |
| ---: | ---: | ---: | ---: |
| 0 | 496.6 / 54.7 | 411.3 / 153.2 | 435.3 / 8.5 |
| 1000 | 495.5 / 54.7 | 411.3 / 153.2 | 435.3 / 8.5 |
| 2000 | 495.7 / 54.7 | 411.3 / 153.2 | 435.3 / 8.5 |
| 3000 | 495.7 / 54.7 | 411.3 / 153.2 | 435.3 / 8.5 |
| 4000 | 495.6 / 54.7 | 411.3 / 153.2 | 435.4 / 8.5 |
| 5000 | 495.9 / 54.7 | 411.3 / 153.2 | 435.4 / 8.5 |
| 6000 | 495.6 / 54.7 | 411.2 / 153.2 | 435.2 / 8.5 |
| 7000 | 495.6 / 54.7 | 411.2 / 153.2 | 435.2 / 8.5 |
| 8000 | 495.6 / 54.7 | 411.2 / 153.2 | 435.2 / 8.5 |
| 9000 | 495.6 / 54.7 | 411.2 / 153.2 | 435.2 / 8.5 |
| 10000 | 495.5 / 54.7 | 411.2 / 153.2 | 435.2 / 8.5 |

### Slowest frames: 10000-frame handle, memory and VRAM leak soak (host + sun + moon)

10000 frames, p50 5.0 ms, 0 over 100 ms. All times in ms.

| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render |
| ---: | ---: | :--- | ---: | :--- | :--- |
| 3973 | 36.8 | moon | 3.9 / 6.9 | sun=0.0, moon=0.0 | sun=1.2, moon=7.0 |
| 2836 | 24.5 | moon | 3.1 / 16.7 | sun=0.0, moon=0.0 | sun=2.1, moon=12.5 |
| 2839 | 10.7 | moon | 2.0 / 2.1 | sun=0.0, moon=0.0 | sun=1.0, moon=3.0 |
| 3982 | 10.6 | sun | 2.1 / 0.5 | moon=0.0, sun=0.0 | sun=1.9, moon=1.1 |
| 3963 | 10.0 | sun | 4.2 / 0.3 | moon=0.0, sun=0.0 | sun=1.8, moon=3.4 |

### Slowest frames: benchmark 640x360 gpu

500 frames, p50 4.9 ms, 0 over 100 ms. All times in ms.

| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render |
| ---: | ---: | :--- | ---: | :--- | :--- |
| 514 | 8.3 | moon | 2.6 / 1.7 | sun=0.0, moon=0.0 | sun=0.6, moon=1.7 |
| 233 | 8.1 | moon | 2.5 / 0.6 | sun=0.0, moon=0.0 | sun=0.8, moon=1.9 |
| 366 | 7.7 | moon | 2.1 / 1.3 | sun=16.0, moon=0.0 | sun=0.6, moon=1.8 |
| 234 | 7.3 | moon | 2.6 / 1.0 | sun=0.0, moon=15.0 | sun=0.7, moon=1.8 |
| 235 | 7.0 | moon | 0.9 / 2.5 | sun=0.0, moon=0.0 | sun=0.5, moon=1.9 |

### Slowest frames: benchmark 640x360 cpu

200 frames, p50 7.4 ms, 0 over 100 ms. All times in ms.

| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render |
| ---: | ---: | :--- | ---: | :--- | :--- |
| 207 | 9.4 | moon | 4.4 / 1.7 | - | sun=0.7, moon=2.4 |
| 141 | 9.1 | moon | 2.9 / 1.9 | - | sun=0.4, moon=2.3 |
| 208 | 9.0 | moon | 4.5 / 1.6 | - | sun=0.7, moon=2.5 |
| 109 | 8.9 | sun | 5.3 / 0.9 | - | sun=1.2, moon=2.7 |
| 135 | 8.8 | moon | 3.3 / 0.9 | - | sun=0.6, moon=2.5 |

### Slowest frames: benchmark 1280x720 gpu

500 frames, p50 7.6 ms, 0 over 100 ms. All times in ms.

| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render |
| ---: | ---: | :--- | ---: | :--- | :--- |
| 280 | 10.6 | moon | 1.3 / 2.5 | sun=0.0, moon=0.0 | sun=0.6, moon=2.6 |
| 350 | 10.5 | moon | 1.1 / 1.7 | sun=0.0, moon=0.0 | sun=0.5, moon=1.8 |
| 236 | 10.5 | moon | 2.4 / 1.2 | sun=0.0, moon=0.0 | sun=0.7, moon=2.0 |
| 307 | 10.5 | moon | 1.3 / 2.2 | sun=0.0, moon=0.0 | sun=0.8, moon=1.9 |
| 254 | 10.4 | moon | 0.7 / 2.5 | sun=0.0, moon=0.0 | sun=0.5, moon=1.9 |

### Slowest frames: benchmark 1280x720 cpu

200 frames, p50 28.2 ms, 0 over 100 ms. All times in ms.

| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render |
| ---: | ---: | :--- | ---: | :--- | :--- |
| 233 | 58.8 | moon | 21.4 / 26.1 | - | sun=0.6, moon=10.0 |
| 215 | 45.8 | moon | 13.6 / 24.9 | - | sun=0.5, moon=3.1 |
| 213 | 45.7 | moon | 13.6 / 24.6 | - | sun=0.5, moon=3.3 |
| 241 | 45.2 | moon | 12.6 / 25.8 | - | sun=0.4, moon=3.1 |
| 140 | 45.1 | moon | 13.6 / 23.3 | - | sun=0.5, moon=3.4 |

### Slowest frames: benchmark 1920x1080 gpu

500 frames, p50 11.5 ms, 0 over 100 ms. All times in ms.

| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render |
| ---: | ---: | :--- | ---: | :--- | :--- |
| 248 | 18.8 | moon | 1.3 / 1.6 | sun=0.0, moon=0.0 | sun=0.5, moon=1.9 |
| 246 | 16.3 | moon | 2.4 / 1.2 | sun=16.0, moon=0.0 | sun=0.7, moon=1.8 |
| 305 | 16.3 | moon | 0.9 / 4.2 | sun=0.0, moon=0.0 | sun=0.4, moon=2.3 |
| 356 | 16.1 | moon | 3.0 / 1.7 | sun=0.0, moon=0.0 | sun=0.9, moon=2.0 |
| 240 | 15.8 | moon | 0.7 / 2.5 | sun=0.0, moon=0.0 | sun=0.4, moon=1.8 |

### Slowest frames: benchmark 1920x1080 cpu

200 frames, p50 68.9 ms, 1 over 100 ms. All times in ms.

| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render |
| ---: | ---: | :--- | ---: | :--- | :--- |
| 125 | 102.3 | moon | 52.7 / 30.5 | - | sun=0.5, moon=7.4 |
| 126 | 87.4 | moon | 45.8 / 26.6 | - | sun=0.9, moon=5.7 |
| 68 | 85.4 | moon | 52.9 / 17.3 | - | sun=1.6, moon=2.5 |
| 92 | 79.2 | moon | 41.6 / 25.9 | - | sun=0.6, moon=3.0 |
| 211 | 78.7 | moon | 48.9 / 17.3 | - | sun=0.5, moon=4.1 |

---

## Superseded run (commit `dce8c2f`)

> Archived unchanged from the local Windows run `.\run-local-windows.bat -VerifyPhase2B` on commit `dce8c2f`. All 5 gates of that commit's runner passed with both peers `ACTIVE`.

> **What this run does not show (ADR-018).** The runner has since gained gates that have **not run on hardware yet**, which is why the run above was needed.
> - **Moon leaked memory.** Its stalls at frames `1105`, `2257`, `4559` and `9169` come from a leak of about 120 KB per frame, reproduced and fixed on Linux `[SW: llvmpipe]`. The fix has not run on this machine.
> - **Handles, memory and VRAM.** Moon's handle count (`137->136`) is most likely that of the virtual environment's `python.exe` launcher, not of Moon. Host and Sun handles stand. Memory and VRAM were not measured.
> - **Benchmark.** The multiples "vs P1" and "vs 2A" at `1280x720` and `1920x1080` compare against `640x360` baselines and MUST NOT be quoted. "vs 2A" also uses the unconfirmed `8.163 ms`; against the current `6.436 ms` the `640x360` figure is `1.30x`. The `p50`/`p95` values stand.

- **Provenance:** `[HW: NVIDIA GeForce RTX 3060 Ti/PCIe/SSE2, GL 4.6.0 NVIDIA 595.71]`
- **Overall Result:** `PASS`
- **Resolutions:** `640x360, 1280x720, 1920x1080`
- **DXGI AdapterLuid:** `0x00000000_0x0000e3b8`

| Gate | Status | Key Metrics |
| :--- | :---: | :--- |
| Same-backend dual-GPU parity (forward_plus CPU vs gpu_win32_nt) | **PASS** | worst MAE=0.001/255, worst p99=0.000/255, min SSIM=0.99995, gpu_bytes_rx=0 |
| 500-frame dual-GPU barcode integrity sweep | **PASS** | checked=1000/1000, tearing=0, stale=0, bytes_rx=0 |
| 10000-frame NT handle leak soak (host + sun + moon) | **PASS** | host_delta=-6 (628->622), sun_delta=0 (623->623), moon_delta=-1 (137->136), max=275.8 ms, frames>100ms=2 |
| Mid-frame adapter kill / bounded watchdog test (sun) | **PASS** | killed=sun, recovery=44.81 ms (< 500 ms), peer_state=SEALED_FALLBACK, survivor_state=ACTIVE after 60 more frames, handle_delta=-84 |
| Multi-resolution dual-GPU benchmark (640x360, 1280x720, 1920x1080) | **PASS** | [HW: NVIDIA GeForce RTX 3060 Ti/PCIe/SSE2, GL 4.6.0 NVIDIA 595.71] 640x360: p50=4.963 ms (p95=6.763, max=11.3 ms, frames>100ms=0, 7.80x vs P1, 1.64x vs 2A); 1280x720: p50=7.466 ms (p95=9.868, max=20.5 ms, frames>100ms=0, 5.18x vs P1, 1.09x vs 2A); 1920x1080: p50=11.059 ms (p95=14.366, max=20.1 ms, frames>100ms=0, 3.50x vs P1, 0.74x vs 2A) |

### Slowest frames: 10000-frame NT handle leak soak (host + sun + moon)

10000 frames, p50 5.2 ms, 2 over 100 ms. All times in ms.

| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render |
| ---: | ---: | :--- | ---: | :--- | :--- |
| 9169 | 275.8 | moon | 1.4 / 271.3 | sun=0.0, moon=0.0 | sun=0.5, moon=272.2 |
| 4559 | 136.3 | moon | 1.2 / 131.9 | sun=0.0, moon=0.0 | sun=0.5, moon=131.9 |
| 2257 | 61.9 | moon | 1.6 / 57.4 | sun=0.0, moon=0.0 | sun=0.5, moon=57.5 |
| 1105 | 35.4 | moon | 1.4 / 28.4 | sun=0.0, moon=0.0 | sun=0.5, moon=28.3 |
| 3805 | 23.9 | moon | 1.6 / 2.2 | sun=0.0, moon=0.0 | sun=0.6, moon=2.7 |

### Slowest frames: benchmark 640x360

500 frames, p50 5.0 ms, 0 over 100 ms. All times in ms.

| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render |
| ---: | ---: | :--- | ---: | :--- | :--- |
| 327 | 11.3 | moon | 1.1 / 7.4 | sun=0.0, moon=0.0 | sun=0.5, moon=7.5 |
| 267 | 8.7 | moon | 2.5 / 1.7 | sun=0.0, moon=0.0 | sun=0.7, moon=2.3 |
| 197 | 8.4 | moon | 1.0 / 2.6 | sun=0.0, moon=0.0 | sun=0.5, moon=2.7 |
| 219 | 8.2 | moon | 1.0 / 3.9 | sun=0.0, moon=0.0 | sun=0.4, moon=4.4 |
| 189 | 8.2 | moon | 1.0 / 3.1 | sun=0.0, moon=16.0 | sun=0.5, moon=2.8 |

### Slowest frames: benchmark 1280x720

500 frames, p50 7.5 ms, 0 over 100 ms. All times in ms.

| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render |
| ---: | ---: | :--- | ---: | :--- | :--- |
| 220 | 20.5 | moon | 0.8 / 13.0 | sun=0.0, moon=0.0 | sun=0.4, moon=12.9 |
| 327 | 13.8 | moon | 1.0 / 7.0 | sun=0.0, moon=0.0 | sun=0.4, moon=6.9 |
| 247 | 11.8 | moon | 0.9 / 1.8 | sun=0.0, moon=15.0 | sun=0.4, moon=1.8 |
| 331 | 11.4 | moon | 1.0 / 2.2 | sun=0.0, moon=0.0 | sun=0.4, moon=2.3 |
| 219 | 11.2 | moon | 1.1 / 4.2 | sun=0.0, moon=0.0 | sun=0.4, moon=4.2 |

### Slowest frames: benchmark 1920x1080

500 frames, p50 11.1 ms, 0 over 100 ms. All times in ms.

| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render |
| ---: | ---: | :--- | ---: | :--- | :--- |
| 318 | 20.1 | moon | 0.8 / 2.8 | sun=0.0, moon=0.0 | sun=0.4, moon=2.2 |
| 493 | 19.5 | moon | 0.7 / 10.7 | sun=0.0, moon=0.0 | sun=0.4, moon=10.2 |
| 320 | 19.4 | moon | 1.7 / 2.6 | sun=0.0, moon=16.0 | sun=0.9, moon=2.6 |
| 327 | 19.0 | moon | 1.1 / 7.4 | sun=0.0, moon=0.0 | sun=0.4, moon=7.4 |
| 487 | 18.6 | moon | 0.9 / 9.6 | sun=0.0, moon=0.0 | sun=0.5, moon=9.4 |
