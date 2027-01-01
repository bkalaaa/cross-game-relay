# Relay Phase 2 Step 2A Hardware Verification Report

## Current run (commit `04e5a01`)

> Archived unchanged from the local Windows run `.\run-local-windows.bat -VerifyPhase2` on commit `04e5a01` (clean tree).

> **Reading this run**
> - **This run failed, and stays recorded as failed.** The host gained 17 handles over 10,000 frames (`717->734`, limit 16). The other seven gates pass, among them all three gates of the direct GPU present.
> - **The handles rose in one step, not steadily.** The table below shows the handle counts from this run's `report.json`. The host gained 21 between frames 6000 and 7000 and was flat before and after. The cause is unknown: the runner did not record which kind of handles they were. Step 2B runs the same host code and gained none. The runner now confirms such a step with a second block of frames and lists handles by type (ADR-018), but has not run on hardware since.
> - **Frame times are uneven.** Presented `p50 7.572 ms`, but `p95 18.628 ms`; Step 2B has `6.039 ms`. In the slowest frames the host waits 15 to 40 ms for the GPU, or up to 19 ms for Sun, which itself reports about 1 ms of rendering. One hypothesis, not proven: Sun drew frames nonstop that nobody had asked for, and these compete for the GPU. It now draws only on request (ADR-022). Whether that helps here needs a new hardware run.
>
> Handles after each block of measured frames:
>
> | Frame | host | sun | moon |
> | ---: | ---: | ---: | ---: |
> | 0 | 717 | 523 | 2694 |
> | 1000 | 717 | 523 | 2694 |
> | 2000 | 717 | 523 | 2694 |
> | 3000 | 714 | 523 | 2694 |
> | 4000 | 714 | 523 | 2694 |
> | 5000 | 714 | 523 | 2682 |
> | 6000 | 714 | 523 | 2682 |
> | 7000 | 735 | 523 | 2682 |
> | 8000 | 734 | 523 | 2682 |
> | 9000 | 734 | 517 | 2680 |
> | 10000 | 734 | 519 | 2680 |

- **Provenance:** `[HW: NVIDIA GeForce RTX 3060 Ti/PCIe/SSE2, GL 4.6.0 NVIDIA 595.71]`
- **Commit:** `04e5a01b3ae6840a67e579e4880aa18841e37f01da983682f2b904b3934cbeb0 (clean tree)`
- **Overall Result:** `FAIL`
- **Resolution:** `640x360`
- **DXGI AdapterLuid:** `0x00000000_0x0000e3b8`

| Gate | Status | Key Metrics |
| :--- | :---: | :--- |
| Same-backend parity (cpu vs gpu_win32_nt) | **PASS** | worst MAE=0.000/255, worst p99=0.000/255, min SSIM=0.99998 |
| 500-frame barcode integrity sweep | **PASS** | checked=1000, tearing=0, stale=0 |
| 10000-frame handle, memory and VRAM leak soak | **FAIL** | host: handles +17 (717->734), private +0.9 MB (513.0->513.7), VRAM +0.0 MB (47.0->47.0); sun: handles -4 (523->519), private +4.0 MB (157.8->161.6), VRAM +0.0 MB (26.4->26.4); moon: handles -14 (2694->2680), private +0.0 MB (435.4->435.1), VRAM +0.0 MB (9.4->9.4); FAILED: host handles grew by 17 (max 16); presented=10000, readbacks=0; max=23.6 ms, frames>100ms=0 |
| Mid-frame adapter kill / bounded watchdog test | **PASS** | recovery=37.07 ms (< 500 ms, sealed in frame 1 after the kill), peer_state=SEALED_FALLBACK, survivors=sun=ACTIVE after 60 more frames, stale=0 (barcode checks after the kill=60), handle_delta=-83 |
| Direct GPU present equals the surface output, without a CPU readback | **PASS** | window vs surface output: max diff=0/255 in 10 pictures, presented=120/120, readbacks=0; OpenGL window on NVIDIA GeForce RTX 3060 Ti/PCIe/SSE2, vsync requested off, swap interval 0 |
| 500-frame barcode sweep in a presented session | **PASS** | checked=1000/1000, tearing=0, stale=0, missed=0, presented=500/500, readbacks=0, GPU still busy when the host moved on in 500 frames, results up to 1 frames late; max=26.8 ms, frames>100ms=0 |
| Adapter kill in a presented session | **PASS** | killed=moon, recovery=26.33 ms (< 500 ms), sun=ACTIVE, moon=SEALED_FALLBACK after 60 more frames, presented=60, readbacks=0 |
| 500-frame throughput benchmark vs Phase 1 baseline | **PASS** | [HW: NVIDIA GeForce RTX 3060 Ti/PCIe/SSE2, GL 4.6.0 NVIDIA 595.71] presented p50=7.572 ms (p95=18.628, p99=23.073) vs Phase 1 38.707 ms (5.11x), 1.35x vs CPU transport (10.247 ms), max=49.7 ms, frames>100ms=0; composited, as in earlier reports: p50=10.340 ms (p95=27.110, p99=34.794), max=83.6 ms, frames>100ms=0; moon_readback=0.000 ms |

### Benchmark: GPU transport vs CPU transport

Same engine rendering backends, host compositor and pose mix; only the frame transport differs. End-to-end frame times in ms.

`presented` ends when the buffer swap has returned and the GPU has finished the frame; the time until the screen shows it is not measured. Swap interval is what the driver reports: 0 means no vsync, anything else that the times are capped. A driver control panel can force vsync without it showing here. `composited` ends when the picture has been read back, without any display, like the reports up to commit `4b013cd`.

| Resolution | Transport | Ends at | Swap interval | Frames | p50 | p95 | p99 | Max | p50 speedup vs CPU |
| ---: | :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| 640x360 | gpu | presented | 0 | 500 | 7.572 | 18.628 | 23.073 | 49.7 | 1.35x |
| 640x360 | cpu | presented | 0 | 200 | 10.247 | 21.681 | 31.902 | 33.7 | - |
| 640x360 | gpu | composited | - | 500 | 10.340 | 27.110 | 34.794 | 83.6 | - |
| 640x360 | cpu | composited | no result | - | - | - | - | - | - |

### Resource growth: 10000-frame handle, memory and VRAM leak soak

Limits: handles +16, private memory +64 MB, dedicated VRAM < +16 MB. Memory growth is the highest later sample minus the first. Adapters are measured as whole process trees.

| Process | PIDs | Handles | Private memory | Dedicated VRAM |
| :--- | :--- | :--- | :--- | :--- |
| host | 76748 | +17 (717->734) | +0.9 MB (513.0->513.7) | +0.0 MB (47.0->47.0) |
| sun | 79064 | -4 (523->519) | +4.0 MB (157.8->161.6) | +0.0 MB (26.4->26.4) |
| moon | 79896, 79636 | -14 (2694->2680) | +0.0 MB (435.4->435.1) | +0.0 MB (9.4->9.4) |

Private memory / dedicated VRAM in MB after each block of measured frames:

| Frame | host | sun | moon |
| ---: | ---: | ---: | ---: |
| 0 | 513.0 / 47.0 | 157.8 / 26.4 | 435.4 / 9.4 |
| 1000 | 511.2 / 47.0 | 161.8 / 26.4 | 435.4 / 9.4 |
| 2000 | 511.2 / 47.0 | 161.8 / 26.4 | 435.4 / 9.4 |
| 3000 | 511.8 / 47.0 | 161.8 / 26.4 | 435.4 / 9.4 |
| 4000 | 513.7 / 47.0 | 161.8 / 26.4 | 435.4 / 9.4 |
| 5000 | 513.8 / 47.0 | 161.8 / 26.4 | 435.2 / 9.4 |
| 6000 | 513.6 / 47.0 | 161.8 / 26.4 | 435.2 / 9.4 |
| 7000 | 513.7 / 47.0 | 161.8 / 26.4 | 435.2 / 9.4 |
| 8000 | 513.8 / 47.0 | 161.8 / 26.4 | 435.2 / 9.4 |
| 9000 | 513.8 / 47.0 | 161.6 / 26.4 | 435.1 / 9.4 |
| 10000 | 513.7 / 47.0 | 161.6 / 26.4 | 435.1 / 9.4 |

### Slowest frames: 10000-frame handle, memory and VRAM leak soak

10000 frames, p50 6.0 ms, 0 over 100 ms. All times in ms. Composite, scale and swap are the CPU time to issue the work; the GPU's time shows up in readback (which includes the copy into a surface), in the GPU wait or, before the next request, in the release wait. Rest is the time in no other column.

| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render | Release wait | Dispatch | Composite | Readback | Scale | Swap / GPU wait | Rest |
| ---: | ---: | :--- | ---: | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 6526 | 23.6 | sun | 2.0 / 18.5 | moon=0.0 | sun=1.1, moon=1.5 | 0.1 | 0.1 | 0.3 | 0.0 | 0.0 | 0.1 / 0.0 | 2.5 |
| 5824 | 23.1 | sun | 1.7 / 18.6 | moon=0.3 | sun=1.1, moon=0.8 | 0.0 | 0.1 | 0.3 | 0.0 | 0.1 | 0.1 / 0.1 | 2.1 |
| 2971 | 22.4 | sun | 3.3 / 16.7 | moon=0.2 | sun=0.9, moon=2.7 | 0.0 | 0.1 | 0.3 | 0.0 | 0.2 | 0.0 / 0.0 | 1.7 |
| 3722 | 22.4 | sun | 1.5 / 18.6 | moon=0.4 | sun=0.7, moon=0.7 | 0.0 | 0.1 | 0.3 | 0.0 | 0.0 | 0.0 / 0.0 | 1.7 |
| 7350 | 22.1 | sun | 1.1 / 18.6 | moon=0.1 | sun=0.9, moon=0.7 | 0.0 | 0.1 | 0.3 | 0.0 | 0.0 | 0.2 / 0.0 | 1.6 |

### Slowest frames: 500-frame barcode sweep in a presented session

500 frames, p50 10.3 ms, 0 over 100 ms. All times in ms. Composite, scale and swap are the CPU time to issue the work; the GPU's time shows up in readback (which includes the copy into a surface), in the GPU wait or, before the next request, in the release wait. Rest is the time in no other column.

| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render | Release wait | Dispatch | Composite | Readback | Scale | Swap / GPU wait | Rest |
| ---: | ---: | :--- | ---: | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 361 | 26.8 | sun | 2.4 / 15.7 | moon=0.0 | sun=0.4, moon=2.0 | 6.1 | 0.4 | 0.3 | 0.0 | 0.1 | 0.0 / 0.0 | 1.7 |
| 200 | 23.4 | sun | 2.4 / 13.7 | moon=0.0 | sun=0.4, moon=1.9 | 4.2 | 0.2 | 0.4 | 0.0 | 0.0 | 0.0 / 0.0 | 2.4 |
| 98 | 23.2 | sun | 1.4 / 12.5 | moon=0.0 | sun=0.4, moon=0.9 | 6.8 | 0.3 | 0.3 | 0.0 | 0.0 | 0.1 / 0.0 | 1.9 |
| 69 | 23.0 | sun | 2.5 / 2.3 | moon=0.2 | sun=0.4, moon=1.7 | 15.6 | 0.4 | 0.3 | 0.0 | 0.0 | 0.0 / 0.0 | 1.8 |
| 273 | 22.0 | sun | 2.4 / 2.1 | moon=0.1 | sun=0.5, moon=1.8 | 15.0 | 0.3 | 0.3 | 0.0 | 0.0 | 0.0 / 0.0 | 1.7 |

### Slowest frames: benchmark 640x360 gpu

500 frames, p50 7.6 ms, 0 over 100 ms. All times in ms. Composite, scale and swap are the CPU time to issue the work; the GPU's time shows up in readback (which includes the copy into a surface), in the GPU wait or, before the next request, in the release wait. Rest is the time in no other column.

| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render | Release wait | Dispatch | Composite | Readback | Scale | Swap / GPU wait | Rest |
| ---: | ---: | :--- | ---: | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 339 | 49.7 | sun | 2.1 / 5.2 | moon=0.1 | sun=0.4, moon=1.8 | 0.0 | 0.2 | 0.3 | 0.0 | 0.1 | 0.3 / 39.1 | 2.3 |
| 438 | 33.4 | sun | 2.2 / 0.9 | moon=0.1 | sun=0.4, moon=1.8 | 0.0 | 0.2 | 0.3 | 0.0 | 0.1 | 0.2 / 28.6 | 1.0 |
| 266 | 25.9 | sun | 2.2 / 1.0 | moon=0.0 | sun=0.4, moon=1.8 | 0.0 | 0.2 | 0.3 | 0.0 | 0.1 | 0.2 / 20.3 | 1.6 |
| 343 | 25.6 | sun | 2.2 / 1.3 | moon=0.1 | sun=0.6, moon=1.8 | 0.0 | 0.2 | 0.5 | 0.0 | 0.1 | 0.1 / 19.4 | 1.8 |
| 295 | 23.9 | sun | 2.6 / 0.6 | moon=0.0 | sun=0.4, moon=1.8 | 0.0 | 0.1 | 0.3 | 0.0 | 0.1 | 0.2 / 18.4 | 1.6 |

### Slowest frames: benchmark 640x360 cpu

200 frames, p50 10.2 ms, 0 over 100 ms. All times in ms. Composite, scale and swap are the CPU time to issue the work; the GPU's time shows up in readback (which includes the copy into a surface), in the GPU wait or, before the next request, in the release wait. Rest is the time in no other column.

| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render | Release wait | Dispatch | Composite | Readback | Scale | Swap / GPU wait | Rest |
| ---: | ---: | :--- | ---: | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 249 | 33.7 | moon | 3.3 / 1.1 | - | sun=0.4, moon=2.2 | 0.0 | 0.2 | 0.4 | 0.0 | 0.1 | 0.2 / 27.7 | 0.8 |
| 192 | 32.5 | moon | 3.2 / 1.2 | - | sun=0.3, moon=2.2 | 0.0 | 0.2 | 0.5 | 0.0 | 0.1 | 0.2 / 26.5 | 0.8 |
| 195 | 31.9 | moon | 3.3 / 1.3 | - | sun=0.3, moon=2.4 | 0.0 | 0.2 | 0.4 | 0.0 | 0.1 | 0.2 / 25.7 | 0.8 |
| 178 | 26.1 | moon | 3.4 / 1.3 | - | sun=0.4, moon=2.2 | 0.0 | 0.2 | 0.4 | 0.0 | 0.1 | 0.2 / 19.0 | 1.4 |
| 159 | 23.4 | moon | 3.6 / 1.3 | - | sun=0.4, moon=2.3 | 0.0 | 0.4 | 0.5 | 0.0 | 0.1 | 0.2 / 16.0 | 1.5 |

### Slowest frames: benchmark 640x360 gpu composited

500 frames, p50 10.3 ms, 0 over 100 ms. All times in ms. Composite, scale and swap are the CPU time to issue the work; the GPU's time shows up in readback (which includes the copy into a surface), in the GPU wait or, before the next request, in the release wait. Rest is the time in no other column.

| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render | Release wait | Dispatch | Composite | Readback | Scale | Swap / GPU wait | Rest |
| ---: | ---: | :--- | ---: | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 545 | 83.6 | sun | 2.8 / 0.7 | moon=0.2 | sun=0.3, moon=2.0 | 31.2 | 0.2 | 0.3 | 46.7 | - | - / - | 1.8 |
| 363 | 49.7 | sun | 3.0 / 0.6 | moon=0.0 | sun=0.4, moon=1.9 | 4.4 | 0.2 | 0.4 | 39.3 | - | - / - | 1.9 |
| 312 | 48.0 | sun | 2.5 / 1.0 | moon=0.3 | sun=0.4, moon=1.8 | 21.2 | 0.2 | 0.3 | 20.8 | - | - / - | 1.9 |
| 542 | 39.3 | sun | 2.5 / 0.7 | moon=0.0 | sun=0.4, moon=1.9 | 10.1 | 0.3 | 0.3 | 24.2 | - | - / - | 1.1 |
| 258 | 34.9 | sun | 2.2 / 0.8 | moon=0.1 | sun=0.4, moon=1.8 | 14.6 | 0.3 | 0.3 | 14.0 | - | - / - | 2.7 |

---

## Superseded run (extended runner, ADR-018)

> Archived unchanged from the local Windows run `.\run-local-windows.bat -VerifyPhase2`. The report does not record its commit. Its gates exist only since `42faffd`, so it ran on that commit or a later one.

> **Reading this run**
> - **Moon's leak is fixed on hardware.** Private memory stays at `435 MB` over 10,000 frames, and the stalls at frames `1105`, `2257`, `4559` and `9169` are gone.
> - **Slower than the run on `dce8c2f`:** `p50 8.997 ms` against `6.436 ms`, `p95 19.785` against `8.947 ms`. In four of the five slowest frames the adapters answered within about `5 ms`; the rest of the time was spent in the host. The cause is not known. Step 2B did not get slower.
> - **The benchmark stops before the picture reaches the window.** It includes copying the finished picture from the GPU back to the CPU, but not the CPU resize and display that follow in the game (`present_ms = 0` in the CSV). On-screen frame times are longer than these.

- **Provenance:** `[HW: NVIDIA GeForce RTX 3060 Ti/PCIe/SSE2, GL 4.6.0 NVIDIA 595.71]`
- **Overall Result:** `PASS`
- **Resolution:** `640x360`
- **DXGI AdapterLuid:** `0x00000000_0x0000e3b8`

| Gate | Status | Key Metrics |
| :--- | :---: | :--- |
| Same-backend parity (cpu vs gpu_win32_nt) | **PASS** | worst MAE=0.000/255, worst p99=0.000/255, min SSIM=0.99998 |
| 500-frame barcode integrity sweep | **PASS** | checked=1000, tearing=0, stale=0 |
| 10000-frame handle, memory and VRAM leak soak | **PASS** | host: handles -4 (707->703), private -0.3 MB (498.5->498.1), VRAM +0.0 MB (37.0->37.0); sun: handles -4 (523->519), private +4.0 MB (160.5->164.4), VRAM +0.0 MB (26.4->26.4); moon: handles -16 (2694->2678), private +0.0 MB (435.0->434.7), VRAM +0.0 MB (9.4->9.4); max=47.4 ms, frames>100ms=0 |
| Mid-frame adapter kill / bounded watchdog test | **PASS** | recovery=35.81 ms (< 500 ms, sealed in frame 1 after the kill), peer_state=SEALED_FALLBACK, survivors=sun=ACTIVE after 60 more frames, stale=0 (barcode checks after the kill=60), handle_delta=-83 |
| 500-frame throughput benchmark vs Phase 1 baseline | **PASS** | [HW: NVIDIA GeForce RTX 3060 Ti/PCIe/SSE2, GL 4.6.0 NVIDIA 595.71] p50=8.997 ms (p95=19.785, p99=24.833) vs Phase 1 38.707 ms (4.30x), moon_readback=0.000 ms, max=30.7 ms, frames>100ms=0 |

### Resource growth: 10000-frame handle, memory and VRAM leak soak

Limits: handles +16, private memory +64 MB, dedicated VRAM < +16 MB. Memory growth is the highest later sample minus the first. Adapters are measured as whole process trees.

| Process | PIDs | Handles | Private memory | Dedicated VRAM |
| :--- | :--- | :--- | :--- | :--- |
| host | 47916 | -4 (707->703) | -0.3 MB (498.5->498.1) | +0.0 MB (37.0->37.0) |
| sun | 64828 | -4 (523->519) | +4.0 MB (160.5->164.4) | +0.0 MB (26.4->26.4) |
| moon | 41660, 77884 | -16 (2694->2678) | +0.0 MB (435.0->434.7) | +0.0 MB (9.4->9.4) |

Private memory / dedicated VRAM in MB after each block of measured frames:

| Frame | host | sun | moon |
| ---: | ---: | ---: | ---: |
| 0 | 498.5 / 37.0 | 160.5 / 26.4 | 435.0 / 9.4 |
| 1000 | 498.2 / 37.0 | 164.5 / 26.4 | 435.0 / 9.4 |
| 2000 | 498.2 / 37.0 | 164.5 / 26.4 | 435.1 / 9.4 |
| 3000 | 498.1 / 37.0 | 164.5 / 26.4 | 434.8 / 9.4 |
| 4000 | 498.2 / 37.0 | 164.5 / 26.4 | 434.9 / 9.4 |
| 5000 | 498.1 / 37.0 | 164.5 / 26.4 | 434.9 / 9.4 |
| 6000 | 498.1 / 37.0 | 164.5 / 26.4 | 434.9 / 9.4 |
| 7000 | 498.1 / 37.0 | 164.4 / 26.4 | 434.7 / 9.4 |
| 8000 | 498.1 / 37.0 | 164.4 / 26.4 | 434.7 / 9.4 |
| 9000 | 498.1 / 37.0 | 164.4 / 26.4 | 434.7 / 9.4 |
| 10000 | 498.1 / 37.0 | 164.4 / 26.4 | 434.7 / 9.4 |

### Slowest frames: 10000-frame handle, memory and VRAM leak soak

10000 frames, p50 8.0 ms, 0 over 100 ms. All times in ms.

| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render |
| ---: | ---: | :--- | ---: | :--- | :--- |
| 1311 | 47.4 | sun | 2.7 / 1.4 | moon=0.0 | sun=0.5, moon=2.1 |
| 483 | 39.2 | sun | 3.0 / 1.5 | moon=0.0 | sun=0.4, moon=1.9 |
| 7279 | 37.9 | sun | 2.9 / 1.0 | moon=0.0 | sun=0.4, moon=1.8 |
| 3795 | 33.8 | sun | 3.0 / 1.0 | moon=0.0 | sun=0.4, moon=2.0 |
| 8567 | 32.5 | sun | 2.6 / 1.2 | moon=0.0 | sun=0.5, moon=2.0 |

### Slowest frames: 500-frame throughput benchmark vs Phase 1 baseline

500 frames, p50 9.0 ms, 0 over 100 ms. All times in ms.

| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render |
| ---: | ---: | :--- | ---: | :--- | :--- |
| 388 | 30.7 | sun | 2.4 / 1.6 | moon=0.0 | sun=0.5, moon=1.9 |
| 356 | 27.8 | moon | 3.4 / 20.1 | moon=31.0 | sun=0.4, moon=3.1 |
| 457 | 25.9 | sun | 3.0 / 0.7 | moon=0.0 | sun=0.3, moon=1.8 |
| 355 | 25.1 | sun | 2.7 / 0.7 | moon=0.0 | sun=0.4, moon=1.8 |
| 537 | 25.1 | sun | 2.8 / 1.2 | moon=0.0 | sun=0.3, moon=1.8 |

---

## Superseded run (commit `dce8c2f`)

> Archived unchanged from the local Windows run `.\run-local-windows.bat -VerifyPhase2` on commit `dce8c2f`. All 5 gates of that commit's runner passed with both worlds `ACTIVE` (Moon on the GPU, Sun on `cpu_rgb8_tcp`).

> **What this run does not show (ADR-018).** The runner has since gained checks that have **not run on hardware yet**, which is why the run above was needed.
> - **Moon leaked memory.** Its stalls at frames `1105`, `2257`, `4559` and `9169` come from a leak of about 120 KB per frame, reproduced and fixed on Linux `[SW: llvmpipe]`. The fix has not run on this machine.
> - **Moon's handles are still not established.** `137->134` is most likely the count of the virtual environment's `python.exe` launcher, which is the pid the runner watched, not of Moon. Memory and VRAM were not measured.

- **Provenance:** `[HW: NVIDIA GeForce RTX 3060 Ti/PCIe/SSE2, GL 4.6.0 NVIDIA 595.71]`
- **Overall Result:** `PASS`
- **Resolution:** `640x360`
- **DXGI AdapterLuid:** `0x00000000_0x0000e3b8`

| Gate | Status | Key Metrics |
| :--- | :---: | :--- |
| Same-backend parity (cpu vs gpu_win32_nt) | **PASS** | worst MAE=0.000/255, worst p99=0.000/255, min SSIM=1.00000 |
| 500-frame barcode integrity sweep | **PASS** | checked=1000, tearing=0, stale=0 |
| 10000-frame NT handle leak soak | **PASS** | host_delta=-4 (625->621), moon_delta=-3 (137->134), max=300.2 ms, frames>100ms=2 |
| Mid-frame adapter kill / bounded watchdog test | **PASS** | recovery=32.64 ms (< 500 ms), peer_state=SEALED_FALLBACK, survivors=sun=ACTIVE after 60 more frames, handle_delta=-83 |
| 500-frame throughput benchmark vs Phase 1 baseline | **PASS** | [HW: NVIDIA GeForce RTX 3060 Ti/PCIe/SSE2, GL 4.6.0 NVIDIA 595.71] p50=6.436 ms (p95=8.947, p99=19.406) vs Phase 1 38.707 ms (6.01x), moon_readback=0.000 ms, max=25.7 ms, frames>100ms=0 |

### Slowest frames: 10000-frame NT handle leak soak

10000 frames, p50 7.3 ms, 2 over 100 ms. All times in ms.

| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render |
| ---: | ---: | :--- | ---: | :--- | :--- |
| 9169 | 300.2 | moon | 3.9 / 291.8 | moon=0.0 | sun=0.4, moon=295.2 |
| 4559 | 137.1 | moon | 4.1 / 129.6 | moon=0.0 | sun=0.4, moon=133.1 |
| 2257 | 68.6 | moon | 4.3 / 61.1 | moon=0.0 | sun=0.5, moon=64.8 |
| 1105 | 38.8 | moon | 4.5 / 30.5 | moon=0.0 | sun=0.5, moon=34.5 |
| 3204 | 38.4 | sun | 1.5 / 2.3 | moon=0.0 | sun=0.8, moon=0.7 |

### Slowest frames: 500-frame throughput benchmark vs Phase 1 baseline

500 frames, p50 6.4 ms, 0 over 100 ms. All times in ms.

| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render |
| ---: | ---: | :--- | ---: | :--- | :--- |
| 347 | 25.7 | moon | 6.7 / 5.4 | moon=0.0 | sun=0.7, moon=11.5 |
| 351 | 22.9 | sun | 3.2 / 11.9 | moon=0.0 | sun=0.8, moon=2.9 |
| 248 | 21.1 | sun | 2.9 / 14.0 | moon=0.0 | sun=0.4, moon=2.1 |
| 353 | 20.6 | moon | 7.7 / 4.1 | moon=0.0 | sun=0.9, moon=11.2 |
| 547 | 19.5 | sun | 0.9 / 16.6 | moon=0.0 | sun=0.8, moon=0.5 |

---

## Superseded run (commit `79fc03a`)

> Archived from local Windows RTX 3060 Ti run (`.\run-local-windows.bat -VerifyPhase2`) on commit `79fc03a`.

> **Correction (ADR-017).** The figures below are archived unchanged, but not all of them support a PASS. The runner of commit `79fc03a` never checked that `moon` stayed on the GPU path.
> - **Handle soak: not established.** `moon_delta = -137 (137 -> 0)` means the `moon` process had exited before the soak ended, because a live process never has 0 handles. The claim of zero NT handle leaks over 10,000 frames is withdrawn. When and why `moon` exited is unknown.
> - **Benchmark: unconfirmed.** Nothing in this report shows that `moon` was still delivering frames. `moon_readback = 0.000 ms` is not evidence, because a sealed adapter also reports `0`. `p50 = 8.163 ms` and `4.74x` need a re-run.
> - **Parity, barcode and kill stand as reported.** Barcode is direct evidence: `1000` checks over 500 frames means both adapters were checked on every frame, and a sealed adapter is not checked. The kill gate did not record that `moon` was `ACTIVE` before the kill.
>
> The runner now requires every peer to be `ACTIVE` in each gate and fails on a zero handle count. It also keeps `sun` on `cpu_rgb8_tcp`, as in this run, even if the Step 2B interop library has been built since. Step 2A needs a re-run.

- **Provenance:** `[HW: NVIDIA GeForce RTX 3060 Ti/PCIe/SSE2, GL 4.6.0 NVIDIA 595.71]`
- **Overall Result:** `PASS` (5 / 5 gates)
- **Resolution:** `640x360`
- **DXGI AdapterLuid:** `0x00000000_0x0000e3b8`

| Gate | Status | Key Metrics |
| :--- | :---: | :--- |
| Same-backend parity (`cpu` vs `gpu_win32_nt`) | **PASS** | worst MAE = `0.001/255`, worst p99 = `0.000/255`, min SSIM = `0.99995` |
| 500-frame barcode integrity sweep | **PASS** | checked = `1000`, tearing = `0`, stale = `0` |
| 10,000-frame NT handle leak soak | **PASS** | `host_delta = -77` (`627 -> 550`), `moon_delta = -137` (`137 -> 0`) |
| Mid-frame adapter kill / bounded watchdog test | **PASS** | recovery = `33.59 ms` (`< 500 ms`), `peer_state = SEALED_FALLBACK`, `handle_delta = -83`, `0` TDRs |
| 500-frame throughput benchmark vs Phase 1 baseline | **PASS** | `[HW: NVIDIA GeForce RTX 3060 Ti/PCIe/SSE2, GL 4.6.0 NVIDIA 595.71]` **p50 = `8.163 ms`** (`p95 = 17.220 ms`, `p99 = 24.531 ms`) vs Phase 1 `38.707 ms` (**4.74x speedup**), `moon_readback = 0.000 ms` |

### Key Takeaway (superseded)

Step 2A (Panda3D `moon` zero-copy `gpu_win32_nt` + `d3d12_fence` + host `GpuShaderCompositor` mixed-transport composition) is **hardware-verified complete** on the target RTX 3060 Ti:
- End-to-end median frame time dropped from **`38.707 ms`** (~25.8 FPS) to **`8.163 ms`** (~122.5 FPS, **4.74x faster**, well below the `16.67 ms` 60 Hz budget) with `0.000 ms` Panda3D CPU readback — even while `sun` (Godot 4.8) is still on `cpu_rgb8_tcp`.
- Zero visual drift (`SSIM = 0.99995`), zero tearing/stale frames across 1,000 barcode checks, zero NT handle leaks across 10,000 zero-copy frames, and `33.59 ms` bounded watchdog recovery on mid-frame `TerminateProcess` with zero TDRs.
- **Only remaining Phase 2 gate:** Step 2B (`sun` / Godot 4.8 `forward_plus` C++ GDExtension `.dll` for zero-copy Win32 NT handle export).
