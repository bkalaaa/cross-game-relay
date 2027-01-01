# Relay Phase 2 Step 2B Hardware Verification Report

## Current run (commit `2caa418`)

> Archived unchanged from the local Windows run `.\run-local-windows.bat -VerifyPhase2B` on commit `2caa418` (clean tree).
>
> **Reading this run**
> - **All 9 gates pass** on the merged Phase 2 and Phase 3 code. Sun drew exactly 10,000 frames for 10,000 requests.
> - **Presented `p50` is `3.363` / `3.542` / `3.815 ms`** at 360p / 720p / 1080p, against `6.473` / `25.533` / `63.845 ms` over the CPU transport. On `04e5a01` it was `4.615` / `5.585` / `6.188 ms`; Sun then still drew nonstop (ADR-022).
> - **These times are without occlusion.** At this commit depth still went through the CPU and cost far more; since `fdffaa0` it is shared on the GPU: see [`phase3-report.md`](phase3-report.md).

- **Provenance:** `[HW: NVIDIA GeForce RTX 3060 Ti/PCIe/SSE2, GL 4.6.0 NVIDIA 595.71]`
- **Commit:** `2caa418e657ed3cfc7a73c3ab25c040968d981085dbd3e0bb1f4702ac60d16ce (clean tree)`
- **Overall Result:** `PASS`
- **Resolutions:** `640x360, 1280x720, 1920x1080`
- **DXGI AdapterLuid:** `0x00000000_0x0000e3b8`

| Gate | Status | Key Metrics |
| :--- | :---: | :--- |
| Same-backend dual-GPU parity (forward_plus CPU vs gpu_win32_nt) | **PASS** | worst MAE=0.001/255, worst p99=0.000/255, min SSIM=0.99995, gpu_bytes_rx=0; not gated: default engine backends (Godot gl_compatibility) vs forward_plus, both on the CPU transport: worst MAE=0.541/255, worst p99=9.000/255, min SSIM=0.99831 |
| 500-frame dual-GPU barcode integrity sweep | **PASS** | checked=1000/1000, tearing=0, stale=0, bytes_rx=0 |
| 10000-frame handle, memory and VRAM leak soak (host + sun + moon) | **PASS** | host: handles -3 (719->716), private +1.2 MB (516.3->516.8), VRAM +0.0 MB (66.7->66.7); sun: handles +1 (622->623), private +0.1 MB (414.1->414.1), VRAM +0.0 MB (153.2->153.2); moon: handles -13 (2697->2684), private +0.1 MB (435.6->435.4), VRAM +0.0 MB (8.5->8.5); presented=10000, readbacks=0, sun drew 10000 frames for 10000 requests; max=16.7 ms, frames>100ms=0 |
| Mid-frame adapter kill / bounded watchdog test (sun) | **PASS** | killed=sun, recovery=40.75 ms (< 500 ms, sealed in frame 1 after the kill), peer_state=SEALED_FALLBACK, survivor_state=ACTIVE after 60 more frames, stale=0 (barcode checks after the kill=60), handle_delta=-86 |
| Direct GPU present equals the surface output, without a CPU readback | **PASS** | window vs surface output: max diff=0/255 in 10 pictures, presented=120/120, readbacks=0; OpenGL window on NVIDIA GeForce RTX 3060 Ti/PCIe/SSE2, vsync requested off, swap interval 0 |
| 500-frame dual-GPU barcode sweep in a presented session | **PASS** | checked=1000/1000, tearing=0, stale=0, missed=0, presented=500/500, readbacks=0, GPU still busy when the host moved on in 220 frames, results up to 1 frames late; max=5.6 ms, frames>100ms=0 |
| Adapter kill in a presented session (sun) | **PASS** | killed=sun, recovery=40.52 ms (< 500 ms), sun=SEALED_FALLBACK, moon=ACTIVE after 60 more frames, presented=60, readbacks=0 |
| Playable build walkthrough (--transport gpu and cpu) | **PASS** | gpu: 78 frames, two crossings, scores kept, cpu: 78 frames, two crossings, scores kept, presented play: 120 frames, readbacks=0 (OpenGL window on NVIDIA GeForce RTX 3060 Ti/PCIe/SSE2, vsync requested on, swap interval 1) |
| Multi-resolution dual-GPU benchmark (640x360, 1280x720, 1920x1080) | **PASS** | [HW: NVIDIA GeForce RTX 3060 Ti/PCIe/SSE2, GL 4.6.0 NVIDIA 595.71] 640x360: gpu presented p50=3.363 ms (p95=3.996, p99=4.555, max=5.0 ms, frames>100ms=0, 500 frames), cpu presented p50=6.473 ms (p95=7.295, p99=8.295, max=9.2 ms, frames>100ms=0, 200 frames), 1.92x vs CPU transport, gpu composited p50=3.623 ms (p95=4.267, p99=4.763, max=5.3 ms, frames>100ms=0, 500 frames), cpu composited p50=6.680 ms (p95=7.808, p99=9.086, max=14.0 ms, frames>100ms=0, 200 frames), 1.84x vs CPU transport, 11.51x vs Phase 1 (presented, 640x360 baseline), 1.78x vs Step 2A (composited, 640x360 baseline); 1280x720: gpu presented p50=3.542 ms (p95=4.318, p99=5.007, max=5.3 ms, frames>100ms=0, 500 frames), cpu presented p50=25.533 ms (p95=30.827, p99=37.545, max=48.7 ms, frames>100ms=0, 200 frames), 7.21x vs CPU transport, gpu composited p50=5.770 ms (p95=6.903, p99=8.160, max=10.0 ms, frames>100ms=0, 500 frames), cpu composited p50=28.078 ms (p95=38.085, p99=41.767, max=48.2 ms, frames>100ms=0, 200 frames), 4.87x vs CPU transport; 1920x1080: gpu presented p50=3.815 ms (p95=4.642, p99=5.490, max=6.2 ms, frames>100ms=0, 500 frames), cpu presented p50=63.845 ms (p95=76.467, p99=85.273, max=90.9 ms, frames>100ms=0, 200 frames), 16.74x vs CPU transport, gpu composited p50=8.969 ms (p95=11.834, p99=12.760, max=14.8 ms, frames>100ms=0, 500 frames), cpu composited p50=69.495 ms (p95=82.309, p99=85.416, max=90.6 ms, frames>100ms=0, 200 frames), 7.75x vs CPU transport |

### Benchmark: GPU transport vs CPU transport

Same engine rendering backends, host compositor and pose mix; only the frame transport differs. End-to-end frame times in ms.

`presented` ends when the buffer swap has returned and the GPU has finished the frame; the time until the screen shows it is not measured. Swap interval is what the driver reports: 0 means no vsync, anything else that the times are capped. A driver control panel can force vsync without it showing here. `composited` ends when the picture has been read back, without any display, like the reports up to commit `4b013cd`.

| Resolution | Transport | Ends at | Swap interval | Frames | p50 | p95 | p99 | Max | p50 speedup vs CPU |
| ---: | :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| 640x360 | gpu | presented | 0 | 500 | 3.363 | 3.996 | 4.555 | 5.0 | 1.92x |
| 640x360 | cpu | presented | 0 | 200 | 6.473 | 7.295 | 8.295 | 9.2 | - |
| 640x360 | gpu | composited | - | 500 | 3.623 | 4.267 | 4.763 | 5.3 | 1.84x |
| 640x360 | cpu | composited | - | 200 | 6.680 | 7.808 | 9.086 | 14.0 | - |
| 1280x720 | gpu | presented | 0 | 500 | 3.542 | 4.318 | 5.007 | 5.3 | 7.21x |
| 1280x720 | cpu | presented | 0 | 200 | 25.533 | 30.827 | 37.545 | 48.7 | - |
| 1280x720 | gpu | composited | - | 500 | 5.770 | 6.903 | 8.160 | 10.0 | 4.87x |
| 1280x720 | cpu | composited | - | 200 | 28.078 | 38.085 | 41.767 | 48.2 | - |
| 1920x1080 | gpu | presented | 0 | 500 | 3.815 | 4.642 | 5.490 | 6.2 | 16.74x |
| 1920x1080 | cpu | presented | 0 | 200 | 63.845 | 76.467 | 85.273 | 90.9 | - |
| 1920x1080 | gpu | composited | - | 500 | 8.969 | 11.834 | 12.760 | 14.8 | 7.75x |
| 1920x1080 | cpu | composited | - | 200 | 69.495 | 82.309 | 85.416 | 90.6 | - |

### Resource growth: 10000-frame handle, memory and VRAM leak soak (host + sun + moon)

Limits: handles +16, private memory +64 MB, dedicated VRAM < +16 MB. Growth is judged by the highest later sample minus the first. Adapters are measured as whole process trees. If only the handle limit is exceeded, a second block of as many frames runs, and no process may gain more than the limit within it.

| Process | PIDs | Handles | Private memory | Dedicated VRAM |
| :--- | :--- | :--- | :--- | :--- |
| host | 60164 | -3 (719->716) | +1.2 MB (516.3->516.8) | +0.0 MB (66.7->66.7) |
| sun | 68748 | +1 (622->623) | +0.1 MB (414.1->414.1) | +0.0 MB (153.2->153.2) |
| moon | 81772, 36116 | -13 (2697->2684) | +0.1 MB (435.6->435.4) | +0.0 MB (8.5->8.5) |

Handles / private memory in MB / dedicated VRAM in MB after each block of measured frames:

| Frame | host | sun | moon |
| ---: | ---: | ---: | ---: |
| 0 | 719 / 516.3 / 66.7 | 622 / 414.1 / 153.2 | 2697 / 435.6 / 8.5 |
| 1000 | 719 / 515.0 / 66.7 | 623 / 414.2 / 153.2 | 2697 / 435.6 / 8.5 |
| 2000 | 719 / 515.2 / 66.7 | 623 / 414.2 / 153.2 | 2697 / 435.6 / 8.5 |
| 3000 | 719 / 515.2 / 66.7 | 623 / 414.2 / 153.2 | 2697 / 435.6 / 8.5 |
| 4000 | 719 / 517.3 / 66.7 | 623 / 414.2 / 153.2 | 2697 / 435.6 / 8.5 |
| 5000 | 719 / 517.5 / 66.7 | 623 / 414.2 / 153.2 | 2697 / 435.6 / 8.5 |
| 6000 | 716 / 516.8 / 66.7 | 623 / 414.2 / 153.2 | 2697 / 435.6 / 8.5 |
| 7000 | 716 / 516.8 / 66.7 | 623 / 414.2 / 153.2 | 2697 / 435.6 / 8.5 |
| 8000 | 716 / 516.8 / 66.7 | 623 / 414.2 / 153.2 | 2697 / 435.7 / 8.5 |
| 9000 | 716 / 517.5 / 66.7 | 623 / 414.1 / 153.2 | 2684 / 435.4 / 8.5 |
| 10000 | 716 / 516.8 / 66.7 | 623 / 414.1 / 153.2 | 2684 / 435.4 / 8.5 |

Handles by object type (diagnostic, never a reason to fail):

- host, change from frame 0 to 10000: ALPC Port -1, Event -1, Thread -1
  - frame 0: ALPC Port 20, Desktop 1, Directory 2, EtwRegistration 181, Event 145, File 44, IRTimer 6, IoCompletion 11, IoCompletionReserve 1, Job 1, Key 79, Mutant 58, Process 3, Section 31, Semaphore 69, Thread 34, Timer 9, TpWorkerFactory 3, WaitCompletionPacket 19, WindowStation 2
  - frame 10000: ALPC Port 19, Desktop 1, Directory 2, EtwRegistration 181, Event 144, File 44, IRTimer 6, IoCompletion 11, IoCompletionReserve 1, Job 1, Key 79, Mutant 58, Process 3, Section 31, Semaphore 69, Thread 33, Timer 9, TpWorkerFactory 3, WaitCompletionPacket 19, WindowStation 2
- sun, change from frame 0 to 10000: Event +1
  - frame 0: ALPC Port 18, Desktop 1, Directory 2, DxgkCompositionObject 1, DxgkSharedResource 3, DxgkSharedSyncObject 1, EtwRegistration 155, Event 165, File 29, IRTimer 8, IoCompletion 9, IoCompletionReserve 2, Key 38, Mutant 19, PowerRequest 1, Section 24, Semaphore 37, Thread 54, Timer 22, TpWorkerFactory 4, WaitCompletionPacket 27, WindowStation 2
  - frame 10000: ALPC Port 18, Desktop 1, Directory 2, DxgkCompositionObject 1, DxgkSharedResource 3, DxgkSharedSyncObject 1, EtwRegistration 155, Event 166, File 29, IRTimer 8, IoCompletion 9, IoCompletionReserve 2, Key 38, Mutant 19, PowerRequest 1, Section 24, Semaphore 37, Thread 54, Timer 22, TpWorkerFactory 4, WaitCompletionPacket 27, WindowStation 2
- moon, change from frame 0 to 10000: ALPC Port -2, Event -7, IoCompletion -1, Key -1, Section -1, Thread -1
  - frame 0: ALPC Port 11, Desktop 1, Directory 4, EtwRegistration 164, Event 2294, File 32, IRTimer 8, IoCompletion 11, Job 1, Key 29, Mutant 18, Process 1, Section 13, Semaphore 67, Thread 24, TpWorkerFactory 4, WaitCompletionPacket 13, WindowStation 2
  - frame 10000: ALPC Port 9, Desktop 1, Directory 4, EtwRegistration 164, Event 2287, File 32, IRTimer 8, IoCompletion 10, Job 1, Key 28, Mutant 18, Process 1, Section 12, Semaphore 67, Thread 23, TpWorkerFactory 4, WaitCompletionPacket 13, WindowStation 2

### Slowest frames: 10000-frame handle, memory and VRAM leak soak (host + sun + moon)

10000 frames, p50 3.3 ms, 0 over 100 ms. All times in ms. Composite, scale and swap are the CPU time to issue the work; the GPU's time shows up in readback (which includes the copy into a surface), in the GPU wait or, before the next request, in the release wait. Rest is the time in no other column.

| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render | Release wait | Dispatch | Composite | Readback | Scale | Swap / GPU wait | Rest |
| ---: | ---: | :--- | ---: | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 3185 | 16.7 | moon | 1.8 / 12.2 | sun=0.0, moon=0.0 | sun=1.1, moon=4.9 | 0.0 | 0.3 | 0.2 | 0.0 | 0.1 | 0.1 / 0.0 | 2.1 |
| 9805 | 13.1 | moon | 1.3 / 10.2 | sun=0.0, moon=0.0 | sun=0.8, moon=2.5 | 0.0 | 0.1 | 0.1 | 0.0 | 0.0 | 0.1 / 0.0 | 1.2 |
| 9603 | 13.1 | moon | 1.5 / 10.1 | sun=0.1, moon=0.0 | sun=0.9, moon=7.8 | 0.0 | 0.2 | 0.1 | 0.0 | 0.0 | 0.1 / 0.0 | 1.1 |
| 7036 | 9.6 | moon | 2.7 / 5.2 | sun=0.0, moon=0.0 | sun=1.9, moon=1.2 | 0.0 | 0.2 | 0.1 | 0.0 | 0.0 | 0.0 / 0.0 | 1.3 |
| 9587 | 9.0 | moon | 1.6 / 2.6 | sun=0.3, moon=0.0 | sun=0.9, moon=2.2 | 0.0 | 0.2 | 0.2 | 0.0 | 0.1 | 0.1 / 0.0 | 4.3 |

### Slowest frames: 500-frame dual-GPU barcode sweep in a presented session

500 frames, p50 3.5 ms, 0 over 100 ms. All times in ms. Composite, scale and swap are the CPU time to issue the work; the GPU's time shows up in readback (which includes the copy into a surface), in the GPU wait or, before the next request, in the release wait. Rest is the time in no other column.

| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render | Release wait | Dispatch | Composite | Readback | Scale | Swap / GPU wait | Rest |
| ---: | ---: | :--- | ---: | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 420 | 5.6 | moon | 1.6 / 1.7 | sun=0.0, moon=0.0 | sun=1.0, moon=2.4 | 0.0 | 0.6 | 0.1 | 0.0 | 0.0 | 0.0 / 0.0 | 1.3 |
| 401 | 5.4 | moon | 1.5 / 1.9 | sun=0.0, moon=0.0 | sun=1.1, moon=2.8 | 0.0 | 1.0 | 0.1 | 0.0 | 0.0 | 0.0 / 0.0 | 0.8 |
| 291 | 5.3 | moon | 1.0 / 2.7 | sun=0.0, moon=0.0 | sun=0.8, moon=1.8 | 0.0 | 0.5 | 0.1 | 0.0 | 0.0 | 0.0 / 0.0 | 0.9 |
| 20 | 5.3 | moon | 1.2 / 1.9 | sun=0.0, moon=0.0 | sun=0.9, moon=2.2 | 0.0 | 0.5 | 0.1 | 0.0 | 0.1 | 0.0 / 0.0 | 1.4 |
| 173 | 5.2 | moon | 3.1 / 0.1 | sun=1.0, moon=0.0 | sun=1.6, moon=2.0 | 0.0 | 0.8 | 0.1 | 0.0 | 0.0 | 0.0 / 0.0 | 0.9 |

### Slowest frames: benchmark 640x360 gpu

500 frames, p50 3.4 ms, 0 over 100 ms. All times in ms. Composite, scale and swap are the CPU time to issue the work; the GPU's time shows up in readback (which includes the copy into a surface), in the GPU wait or, before the next request, in the release wait. Rest is the time in no other column.

| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render | Release wait | Dispatch | Composite | Readback | Scale | Swap / GPU wait | Rest |
| ---: | ---: | :--- | ---: | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 305 | 5.0 | moon | 1.1 / 2.5 | sun=0.0, moon=0.0 | sun=0.8, moon=1.7 | 0.0 | 0.2 | 0.1 | 0.0 | 0.0 | 0.0 / 0.3 | 0.7 |
| 346 | 4.6 | moon | 1.0 / 2.1 | sun=0.0, moon=1.1 | sun=0.6, moon=1.6 | 0.0 | 0.1 | 0.1 | 0.0 | 0.0 | 0.0 / 0.4 | 0.9 |
| 473 | 4.6 | moon | 1.0 / 2.2 | sun=0.0, moon=1.0 | sun=0.6, moon=1.7 | 0.0 | 0.1 | 0.1 | 0.0 | 0.0 | 0.0 / 0.4 | 0.7 |
| 379 | 4.6 | moon | 1.4 / 1.6 | sun=0.0, moon=0.0 | sun=0.8, moon=2.3 | 0.0 | 0.2 | 0.1 | 0.0 | 0.0 | 0.1 / 0.4 | 0.9 |
| 350 | 4.6 | moon | 1.4 / 1.2 | sun=0.0, moon=0.0 | sun=0.8, moon=2.1 | 0.0 | 0.2 | 0.1 | 0.0 | 0.0 | 0.0 / 0.9 | 0.8 |

### Slowest frames: benchmark 640x360 cpu

200 frames, p50 6.5 ms, 0 over 100 ms. All times in ms. Composite, scale and swap are the CPU time to issue the work; the GPU's time shows up in readback (which includes the copy into a surface), in the GPU wait or, before the next request, in the release wait. Rest is the time in no other column.

| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render | Release wait | Dispatch | Composite | Readback | Scale | Swap / GPU wait | Rest |
| ---: | ---: | :--- | ---: | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 175 | 9.2 | moon | 5.1 / 1.7 | - | sun=1.4, moon=3.9 | 0.0 | 0.3 | 0.6 | 0.0 | 0.0 | 0.1 / 1.0 | 0.5 |
| 181 | 8.3 | moon | 4.7 / 1.3 | - | sun=1.2, moon=3.2 | 0.0 | 0.3 | 0.7 | 0.0 | 0.0 | 0.0 / 0.8 | 0.5 |
| 180 | 8.3 | moon | 4.2 / 1.3 | - | sun=1.0, moon=2.9 | 0.0 | 0.2 | 0.8 | 0.0 | 0.0 | 0.0 / 1.0 | 0.6 |
| 176 | 8.1 | moon | 3.7 / 2.2 | - | sun=0.9, moon=3.3 | 0.0 | 0.3 | 0.5 | 0.0 | 0.0 | 0.1 / 0.9 | 0.5 |
| 179 | 8.1 | moon | 4.3 / 1.5 | - | sun=1.1, moon=3.2 | 0.0 | 0.2 | 0.7 | 0.0 | 0.0 | 0.1 / 0.9 | 0.5 |

### Slowest frames: benchmark 640x360 gpu composited

500 frames, p50 3.6 ms, 0 over 100 ms. All times in ms. Composite, scale and swap are the CPU time to issue the work; the GPU's time shows up in readback (which includes the copy into a surface), in the GPU wait or, before the next request, in the release wait. Rest is the time in no other column.

| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render | Release wait | Dispatch | Composite | Readback | Scale | Swap / GPU wait | Rest |
| ---: | ---: | :--- | ---: | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 437 | 5.3 | moon | 1.2 / 1.0 | sun=0.0, moon=0.1 | sun=0.9, moon=1.8 | 0.0 | 0.1 | 0.1 | 0.5 | - | - / - | 2.3 |
| 291 | 5.2 | moon | 1.0 / 1.0 | sun=0.0, moon=0.1 | sun=0.8, moon=1.7 | 0.0 | 0.1 | 0.2 | 2.0 | - | - / - | 0.8 |
| 305 | 5.1 | moon | 1.0 / 2.5 | sun=0.0, moon=0.0 | sun=0.7, moon=1.7 | 0.0 | 0.1 | 0.1 | 0.5 | - | - / - | 0.8 |
| 74 | 5.0 | sun | 1.7 / 0.3 | moon=0.2, sun=0.1 | sun=1.4, moon=0.8 | 0.0 | 0.3 | 0.4 | 0.7 | - | - / - | 1.7 |
| 75 | 4.8 | sun | 1.5 / 0.5 | moon=0.2, sun=0.0 | sun=1.4, moon=0.7 | 0.0 | 0.2 | 0.2 | 1.4 | - | - / - | 1.0 |

### Slowest frames: benchmark 640x360 cpu composited

200 frames, p50 6.7 ms, 0 over 100 ms. All times in ms. Composite, scale and swap are the CPU time to issue the work; the GPU's time shows up in readback (which includes the copy into a surface), in the GPU wait or, before the next request, in the release wait. Rest is the time in no other column.

| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render | Release wait | Dispatch | Composite | Readback | Scale | Swap / GPU wait | Rest |
| ---: | ---: | :--- | ---: | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 217 | 14.0 | moon | 4.1 / 6.6 | - | sun=1.1, moon=7.8 | 0.0 | 0.2 | 1.0 | 1.2 | - | - / - | 0.8 |
| 218 | 9.7 | moon | 3.9 / 2.8 | - | sun=1.0, moon=4.1 | 0.0 | 0.3 | 1.0 | 1.2 | - | - / - | 0.5 |
| 220 | 9.1 | moon | 4.9 / 1.3 | - | sun=0.8, moon=2.9 | 0.0 | 0.2 | 0.9 | 1.2 | - | - / - | 0.5 |
| 219 | 8.9 | moon | 4.8 / 1.2 | - | sun=1.1, moon=2.8 | 0.0 | 0.2 | 0.9 | 1.2 | - | - / - | 0.5 |
| 177 | 8.5 | moon | 3.1 / 2.1 | - | sun=0.8, moon=2.6 | 0.0 | 0.2 | 0.7 | 2.0 | - | - / - | 0.5 |

### Slowest frames: benchmark 1280x720 gpu

500 frames, p50 3.5 ms, 0 over 100 ms. All times in ms. Composite, scale and swap are the CPU time to issue the work; the GPU's time shows up in readback (which includes the copy into a surface), in the GPU wait or, before the next request, in the release wait. Rest is the time in no other column.

| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render | Release wait | Dispatch | Composite | Readback | Scale | Swap / GPU wait | Rest |
| ---: | ---: | :--- | ---: | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 140 | 5.3 | sun | 3.4 / 0.1 | moon=2.0, sun=0.0 | sun=1.3, moon=0.8 | 0.0 | 0.2 | 0.1 | 0.0 | 0.1 | 0.1 / 0.6 | 0.8 |
| 351 | 5.3 | moon | 2.4 / 0.4 | sun=1.0, moon=0.3 | sun=1.0, moon=2.0 | 0.0 | 0.2 | 0.1 | 0.0 | 0.2 | 0.0 / 0.6 | 1.3 |
| 305 | 5.3 | moon | 0.9 / 2.7 | sun=0.0, moon=0.0 | sun=0.6, moon=1.6 | 0.0 | 0.1 | 0.1 | 0.0 | 0.0 | 0.0 / 0.4 | 1.0 |
| 353 | 5.2 | moon | 1.3 / 1.7 | sun=0.0, moon=0.0 | sun=0.9, moon=2.4 | 0.0 | 0.2 | 0.1 | 0.0 | 0.0 | 0.1 / 0.5 | 1.3 |
| 266 | 5.2 | moon | 1.3 / 1.8 | sun=0.0, moon=0.1 | sun=0.9, moon=2.7 | 0.0 | 0.2 | 0.1 | 0.0 | 0.0 | 0.0 / 0.7 | 1.0 |

### Slowest frames: benchmark 1280x720 cpu

200 frames, p50 25.5 ms, 0 over 100 ms. All times in ms. Composite, scale and swap are the CPU time to issue the work; the GPU's time shows up in readback (which includes the copy into a surface), in the GPU wait or, before the next request, in the release wait. Rest is the time in no other column.

| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render | Release wait | Dispatch | Composite | Readback | Scale | Swap / GPU wait | Rest |
| ---: | ---: | :--- | ---: | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 211 | 48.7 | moon | 20.4 / 23.3 | - | sun=0.8, moon=12.4 | 0.0 | 0.2 | 1.6 | 0.0 | 0.0 | 0.0 / 2.5 | 0.6 |
| 209 | 37.7 | moon | 14.6 / 18.2 | - | sun=0.7, moon=7.3 | 0.0 | 0.2 | 1.6 | 0.0 | 0.0 | 0.0 / 2.5 | 0.5 |
| 215 | 37.5 | moon | 17.9 / 8.5 | - | sun=0.8, moon=10.2 | 0.0 | 0.2 | 2.3 | 0.0 | 0.0 | 0.0 / 7.8 | 0.7 |
| 214 | 33.5 | moon | 15.8 / 7.6 | - | sun=0.7, moon=4.9 | 0.0 | 0.2 | 1.7 | 0.0 | 0.0 | 0.0 / 7.5 | 0.5 |
| 217 | 33.3 | moon | 15.3 / 7.8 | - | sun=0.7, moon=4.9 | 0.0 | 0.2 | 1.8 | 0.0 | 0.0 | 0.0 / 7.6 | 0.5 |

### Slowest frames: benchmark 1280x720 gpu composited

500 frames, p50 5.8 ms, 0 over 100 ms. All times in ms. Composite, scale and swap are the CPU time to issue the work; the GPU's time shows up in readback (which includes the copy into a surface), in the GPU wait or, before the next request, in the release wait. Rest is the time in no other column.

| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render | Release wait | Dispatch | Composite | Readback | Scale | Swap / GPU wait | Rest |
| ---: | ---: | :--- | ---: | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 483 | 10.0 | moon | 1.8 / 1.9 | sun=0.0, moon=0.1 | sun=1.2, moon=2.8 | 0.0 | 0.3 | 0.3 | 3.4 | - | - / - | 2.5 |
| 484 | 9.7 | moon | 2.0 / 1.7 | sun=0.0, moon=0.2 | sun=1.3, moon=3.0 | 0.0 | 0.3 | 0.2 | 3.2 | - | - / - | 2.2 |
| 524 | 9.4 | moon | 3.1 / 0.2 | sun=2.0, moon=0.1 | sun=0.9, moon=1.8 | 0.0 | 0.2 | 0.3 | 4.1 | - | - / - | 1.5 |
| 500 | 9.2 | moon | 1.2 / 2.8 | sun=0.1, moon=1.1 | sun=0.8, moon=2.4 | 0.0 | 0.2 | 0.2 | 2.7 | - | - / - | 2.0 |
| 437 | 8.9 | moon | 1.2 / 1.4 | sun=0.1, moon=0.3 | sun=0.7, moon=1.9 | 0.0 | 0.2 | 0.2 | 2.6 | - | - / - | 3.4 |

### Slowest frames: benchmark 1280x720 cpu composited

200 frames, p50 28.1 ms, 0 over 100 ms. All times in ms. Composite, scale and swap are the CPU time to issue the work; the GPU's time shows up in readback (which includes the copy into a surface), in the GPU wait or, before the next request, in the release wait. Rest is the time in no other column.

| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render | Release wait | Dispatch | Composite | Readback | Scale | Swap / GPU wait | Rest |
| ---: | ---: | :--- | ---: | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 128 | 48.2 | moon | 24.9 / 8.3 | - | sun=1.1, moon=17.4 | 0.0 | 0.2 | 3.0 | 11.0 | - | - / - | 0.8 |
| 130 | 43.2 | moon | 23.8 / 5.4 | - | sun=0.9, moon=7.9 | 0.0 | 0.2 | 2.2 | 10.6 | - | - / - | 0.9 |
| 129 | 41.8 | sun | 27.8 / 2.3 | - | sun=0.8, moon=6.5 | 0.0 | 0.2 | 2.4 | 8.2 | - | - / - | 0.8 |
| 109 | 41.6 | moon | 23.1 / 6.6 | - | sun=1.1, moon=12.0 | 0.0 | 0.2 | 2.0 | 9.1 | - | - / - | 0.6 |
| 204 | 41.2 | moon | 24.5 / 9.5 | - | sun=1.6, moon=6.1 | 0.0 | 0.3 | 1.8 | 4.2 | - | - / - | 0.9 |

### Slowest frames: benchmark 1920x1080 gpu

500 frames, p50 3.8 ms, 0 over 100 ms. All times in ms. Composite, scale and swap are the CPU time to issue the work; the GPU's time shows up in readback (which includes the copy into a surface), in the GPU wait or, before the next request, in the release wait. Rest is the time in no other column.

| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render | Release wait | Dispatch | Composite | Readback | Scale | Swap / GPU wait | Rest |
| ---: | ---: | :--- | ---: | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 305 | 6.2 | moon | 1.5 / 2.6 | sun=0.1, moon=0.0 | sun=1.0, moon=2.1 | 0.0 | 0.3 | 0.1 | 0.0 | 0.0 | 0.0 / 0.5 | 1.0 |
| 320 | 5.8 | moon | 1.3 / 1.0 | sun=0.0, moon=0.1 | sun=1.0, moon=1.9 | 0.0 | 0.2 | 0.1 | 0.0 | 0.0 | 0.1 / 2.0 | 1.1 |
| 333 | 5.6 | moon | 2.8 / 0.3 | sun=1.4, moon=0.2 | sun=1.0, moon=2.1 | 0.0 | 0.1 | 0.1 | 0.0 | 0.0 | 0.0 / 0.9 | 1.2 |
| 515 | 5.6 | moon | 2.7 / 1.1 | sun=1.6, moon=1.0 | sun=0.8, moon=1.9 | 0.0 | 0.2 | 0.1 | 0.0 | 0.0 | 0.0 / 0.4 | 1.0 |
| 321 | 5.6 | moon | 1.4 / 1.5 | sun=0.0, moon=0.0 | sun=1.0, moon=2.2 | 0.0 | 0.3 | 0.1 | 0.0 | 0.3 | 0.1 / 0.5 | 1.3 |

### Slowest frames: benchmark 1920x1080 cpu

200 frames, p50 63.8 ms, 0 over 100 ms. All times in ms. Composite, scale and swap are the CPU time to issue the work; the GPU's time shows up in readback (which includes the copy into a surface), in the GPU wait or, before the next request, in the release wait. Rest is the time in no other column.

| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render | Release wait | Dispatch | Composite | Readback | Scale | Swap / GPU wait | Rest |
| ---: | ---: | :--- | ---: | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 195 | 90.9 | moon | 42.5 / 34.5 | - | sun=0.8, moon=21.0 | 0.0 | 0.3 | 3.4 | 0.0 | 0.0 | 0.0 / 9.3 | 0.8 |
| 75 | 85.7 | moon | 50.7 / 19.7 | - | sun=1.1, moon=22.2 | 0.0 | 0.2 | 3.6 | 0.0 | 0.0 | 0.0 / 11.2 | 0.3 |
| 77 | 85.3 | sun | 46.1 / 23.0 | - | sun=1.1, moon=4.3 | 0.0 | 0.2 | 5.6 | 0.0 | 0.0 | 0.0 / 9.9 | 0.4 |
| 74 | 80.4 | sun | 55.1 / 13.1 | - | sun=1.0, moon=4.7 | 0.0 | 0.2 | 3.8 | 0.0 | 0.0 | 0.0 / 7.8 | 0.3 |
| 231 | 80.3 | moon | 37.6 / 30.3 | - | sun=0.7, moon=11.5 | 0.0 | 0.2 | 5.7 | 0.0 | 0.4 | 0.0 / 3.7 | 2.2 |

### Slowest frames: benchmark 1920x1080 gpu composited

500 frames, p50 9.0 ms, 0 over 100 ms. All times in ms. Composite, scale and swap are the CPU time to issue the work; the GPU's time shows up in readback (which includes the copy into a surface), in the GPU wait or, before the next request, in the release wait. Rest is the time in no other column.

| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render | Release wait | Dispatch | Composite | Readback | Scale | Swap / GPU wait | Rest |
| ---: | ---: | :--- | ---: | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 429 | 14.8 | moon | 7.6 / 0.1 | sun=6.5, moon=0.0 | sun=0.8, moon=1.9 | 0.0 | 0.2 | 0.2 | 4.6 | - | - / - | 2.1 |
| 409 | 13.6 | moon | 7.1 / 0.1 | sun=6.1, moon=0.0 | sun=0.7, moon=1.9 | 0.0 | 0.1 | 0.2 | 4.0 | - | - / - | 2.0 |
| 528 | 13.4 | moon | 6.3 / 0.1 | sun=5.2, moon=0.0 | sun=0.7, moon=1.9 | 0.0 | 0.1 | 0.2 | 4.8 | - | - / - | 1.8 |
| 348 | 13.0 | moon | 3.9 / 0.1 | sun=2.7, moon=0.0 | sun=0.9, moon=1.9 | 0.0 | 0.2 | 0.3 | 5.8 | - | - / - | 2.7 |
| 442 | 13.0 | moon | 5.9 / 0.1 | sun=4.8, moon=0.0 | sun=0.8, moon=1.9 | 0.0 | 0.1 | 0.2 | 4.5 | - | - / - | 2.0 |

### Slowest frames: benchmark 1920x1080 cpu composited

200 frames, p50 69.5 ms, 0 over 100 ms. All times in ms. Composite, scale and swap are the CPU time to issue the work; the GPU's time shows up in readback (which includes the copy into a surface), in the GPU wait or, before the next request, in the release wait. Rest is the time in no other column.

| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render | Release wait | Dispatch | Composite | Readback | Scale | Swap / GPU wait | Rest |
| ---: | ---: | :--- | ---: | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 81 | 90.6 | moon | 58.5 / 17.0 | - | sun=1.2, moon=18.1 | 0.0 | 0.2 | 3.9 | 10.1 | - | - / - | 0.9 |
| 59 | 89.4 | sun | 59.9 / 9.1 | - | sun=1.0, moon=4.2 | 0.0 | 0.3 | 4.9 | 14.3 | - | - / - | 0.9 |
| 115 | 85.4 | moon | 52.8 / 14.9 | - | sun=1.0, moon=17.8 | 0.0 | 0.2 | 3.7 | 12.9 | - | - / - | 0.9 |
| 214 | 85.2 | moon | 52.6 / 12.8 | - | sun=0.7, moon=13.0 | 0.0 | 0.2 | 3.9 | 14.5 | - | - / - | 1.2 |
| 80 | 85.0 | moon | 58.5 / 7.8 | - | sun=1.0, moon=6.5 | 0.0 | 0.2 | 4.8 | 12.9 | - | - / - | 0.9 |

---

## Superseded run (commit `04e5a01`)

> Archived unchanged from the local Windows run `.\run-local-windows.bat -VerifyPhase2B` on commit `04e5a01` (clean tree).

> **Reading this run**
> - **All 9 gates pass, and the direct GPU present is verified on hardware for the first time.** The window equals the surface output exactly, without a CPU readback, and the picture looked smooth to the user.
> - **Presented `p50` is `4.615` / `5.585` / `6.188 ms`** at 360p / 720p / 1080p, against `7.482` / `26.178` / `58.999 ms` over the CPU transport. `Presented` ends when the GPU has finished the frame, not when the screen shows it.
> - **The console stood still after the parity gate until the user pressed Esc.** The runner waits for no key there. The likely cause, not proven, is QuickEdit: a click into the Windows console starts a selection, and the next `print` then blocks until the selection ends. Both runners now turn QuickEdit off while they run. No gate that times frames saw one over `100 ms`, so the stall is in none of the figures below.
> - **Sun still drew nonstop in this run.** It has since changed to draw only on request (ADR-022), so these figures do not describe the current Sun.

- **Provenance:** `[HW: NVIDIA GeForce RTX 3060 Ti/PCIe/SSE2, GL 4.6.0 NVIDIA 595.71]`
- **Commit:** `04e5a01b3ae6840a67e579e4880aa18841e37f01da983682f2b904b3934cbeb0 (clean tree)`
- **Overall Result:** `PASS`
- **Resolutions:** `640x360, 1280x720, 1920x1080`
- **DXGI AdapterLuid:** `0x00000000_0x0000e3b8`

| Gate | Status | Key Metrics |
| :--- | :---: | :--- |
| Same-backend dual-GPU parity (forward_plus CPU vs gpu_win32_nt) | **PASS** | worst MAE=0.001/255, worst p99=0.000/255, min SSIM=0.99994, gpu_bytes_rx=0; not gated: default engine backends (Godot gl_compatibility) vs forward_plus, both on the CPU transport: worst MAE=0.541/255, worst p99=9.000/255, min SSIM=0.99831 |
| 500-frame dual-GPU barcode integrity sweep | **PASS** | checked=1000/1000, tearing=0, stale=0, bytes_rx=0 |
| 10000-frame handle, memory and VRAM leak soak (host + sun + moon) | **PASS** | host: handles +0 (711->711), private +0.8 MB (514.8->515.5), VRAM +0.0 MB (66.7->66.7); sun: handles +0 (623->623), private +0.9 MB (407.6->408.4), VRAM +0.0 MB (153.2->153.2); moon: handles -13 (2694->2681), private +0.1 MB (435.3->435.2), VRAM +0.0 MB (10.3->10.3); presented=10000, readbacks=0; max=15.3 ms, frames>100ms=0 |
| Mid-frame adapter kill / bounded watchdog test (sun) | **PASS** | killed=sun, recovery=37.20 ms (< 500 ms, sealed in frame 1 after the kill), peer_state=SEALED_FALLBACK, survivor_state=ACTIVE after 60 more frames, stale=0 (barcode checks after the kill=60), handle_delta=-86 |
| Direct GPU present equals the surface output, without a CPU readback | **PASS** | window vs surface output: max diff=0/255 in 10 pictures, presented=120/120, readbacks=0; OpenGL window on NVIDIA GeForce RTX 3060 Ti/PCIe/SSE2, vsync requested off, swap interval 0 |
| 500-frame dual-GPU barcode sweep in a presented session | **PASS** | checked=1000/1000, tearing=0, stale=0, missed=0, presented=500/500, readbacks=0, GPU still busy when the host moved on in 497 frames, results up to 1 frames late; max=22.3 ms, frames>100ms=0 |
| Adapter kill in a presented session (sun) | **PASS** | killed=sun, recovery=38.75 ms (< 500 ms), sun=SEALED_FALLBACK, moon=ACTIVE after 60 more frames, presented=60, readbacks=0 |
| Playable build walkthrough (--transport gpu and cpu) | **PASS** | gpu: 78 frames, two crossings, scores kept, cpu: 78 frames, two crossings, scores kept, presented play: 120 frames, readbacks=0 (OpenGL window on NVIDIA GeForce RTX 3060 Ti/PCIe/SSE2, vsync requested on, swap interval 1) |
| Multi-resolution dual-GPU benchmark (640x360, 1280x720, 1920x1080) | **PASS** | [HW: NVIDIA GeForce RTX 3060 Ti/PCIe/SSE2, GL 4.6.0 NVIDIA 595.71] 640x360: gpu presented p50=4.615 ms (p95=6.039, p99=6.837, max=9.1 ms, frames>100ms=0, 500 frames), cpu presented p50=7.482 ms (p95=9.396, p99=9.873, max=10.4 ms, frames>100ms=0, 200 frames), 1.62x vs CPU transport, gpu composited p50=4.494 ms (p95=5.811, p99=6.846, max=10.9 ms, frames>100ms=0, 500 frames), cpu composited p50=7.186 ms (p95=9.229, p99=9.586, max=9.8 ms, frames>100ms=0, 200 frames), 1.60x vs CPU transport, 8.39x vs Phase 1 (presented, 640x360 baseline), 1.43x vs Step 2A (composited, 640x360 baseline); 1280x720: gpu presented p50=5.585 ms (p95=7.676, p99=8.810, max=10.2 ms, frames>100ms=0, 500 frames), cpu presented p50=26.178 ms (p95=31.064, p99=37.299, max=40.0 ms, frames>100ms=0, 200 frames), 4.69x vs CPU transport, gpu composited p50=6.963 ms (p95=9.071, p99=9.717, max=12.0 ms, frames>100ms=0, 500 frames), cpu composited p50=26.957 ms (p95=31.749, p99=40.209, max=41.7 ms, frames>100ms=0, 200 frames), 3.87x vs CPU transport; 1920x1080: gpu presented p50=6.188 ms (p95=9.254, p99=10.378, max=11.6 ms, frames>100ms=0, 500 frames), cpu presented p50=58.999 ms (p95=71.338, p99=73.834, max=79.6 ms, frames>100ms=0, 200 frames), 9.53x vs CPU transport, gpu composited p50=10.131 ms (p95=13.191, p99=15.791, max=21.3 ms, frames>100ms=0, 500 frames), cpu composited p50=62.461 ms (p95=72.517, p99=78.708, max=87.3 ms, frames>100ms=0, 200 frames), 6.17x vs CPU transport |

### Benchmark: GPU transport vs CPU transport

Same engine rendering backends, host compositor and pose mix; only the frame transport differs. End-to-end frame times in ms.

`presented` ends when the buffer swap has returned and the GPU has finished the frame; the time until the screen shows it is not measured. Swap interval is what the driver reports: 0 means no vsync, anything else that the times are capped. A driver control panel can force vsync without it showing here. `composited` ends when the picture has been read back, without any display, like the reports up to commit `4b013cd`.

| Resolution | Transport | Ends at | Swap interval | Frames | p50 | p95 | p99 | Max | p50 speedup vs CPU |
| ---: | :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| 640x360 | gpu | presented | 0 | 500 | 4.615 | 6.039 | 6.837 | 9.1 | 1.62x |
| 640x360 | cpu | presented | 0 | 200 | 7.482 | 9.396 | 9.873 | 10.4 | - |
| 640x360 | gpu | composited | - | 500 | 4.494 | 5.811 | 6.846 | 10.9 | 1.60x |
| 640x360 | cpu | composited | - | 200 | 7.186 | 9.229 | 9.586 | 9.8 | - |
| 1280x720 | gpu | presented | 0 | 500 | 5.585 | 7.676 | 8.810 | 10.2 | 4.69x |
| 1280x720 | cpu | presented | 0 | 200 | 26.178 | 31.064 | 37.299 | 40.0 | - |
| 1280x720 | gpu | composited | - | 500 | 6.963 | 9.071 | 9.717 | 12.0 | 3.87x |
| 1280x720 | cpu | composited | - | 200 | 26.957 | 31.749 | 40.209 | 41.7 | - |
| 1920x1080 | gpu | presented | 0 | 500 | 6.188 | 9.254 | 10.378 | 11.6 | 9.53x |
| 1920x1080 | cpu | presented | 0 | 200 | 58.999 | 71.338 | 73.834 | 79.6 | - |
| 1920x1080 | gpu | composited | - | 500 | 10.131 | 13.191 | 15.791 | 21.3 | 6.17x |
| 1920x1080 | cpu | composited | - | 200 | 62.461 | 72.517 | 78.708 | 87.3 | - |

### Resource growth: 10000-frame handle, memory and VRAM leak soak (host + sun + moon)

Limits: handles +16, private memory +64 MB, dedicated VRAM < +16 MB. Memory growth is the highest later sample minus the first. Adapters are measured as whole process trees.

| Process | PIDs | Handles | Private memory | Dedicated VRAM |
| :--- | :--- | :--- | :--- | :--- |
| host | 51464 | +0 (711->711) | +0.8 MB (514.8->515.5) | +0.0 MB (66.7->66.7) |
| sun | 79604 | +0 (623->623) | +0.9 MB (407.6->408.4) | +0.0 MB (153.2->153.2) |
| moon | 16320, 74712 | -13 (2694->2681) | +0.1 MB (435.3->435.2) | +0.0 MB (10.3->10.3) |

Private memory / dedicated VRAM in MB after each block of measured frames:

| Frame | host | sun | moon |
| ---: | ---: | ---: | ---: |
| 0 | 514.8 / 66.7 | 407.6 / 153.2 | 435.3 / 10.3 |
| 1000 | 513.5 / 66.7 | 408.4 / 153.2 | 435.3 / 10.3 |
| 2000 | 513.5 / 66.7 | 408.4 / 153.2 | 435.3 / 10.3 |
| 3000 | 513.5 / 66.7 | 408.4 / 153.2 | 435.3 / 10.3 |
| 4000 | 515.5 / 66.7 | 408.4 / 153.2 | 435.4 / 10.3 |
| 5000 | 515.6 / 66.7 | 408.4 / 153.2 | 435.4 / 10.3 |
| 6000 | 515.6 / 66.7 | 408.4 / 153.2 | 435.4 / 10.3 |
| 7000 | 515.6 / 66.7 | 408.4 / 153.2 | 435.3 / 10.3 |
| 8000 | 515.5 / 66.7 | 408.4 / 153.2 | 435.2 / 10.3 |
| 9000 | 515.5 / 66.7 | 408.4 / 153.2 | 435.2 / 10.3 |
| 10000 | 515.5 / 66.7 | 408.4 / 153.2 | 435.2 / 10.3 |

### Slowest frames: 10000-frame handle, memory and VRAM leak soak (host + sun + moon)

10000 frames, p50 3.9 ms, 0 over 100 ms. All times in ms. Composite, scale and swap are the CPU time to issue the work; the GPU's time shows up in readback (which includes the copy into a surface), in the GPU wait or, before the next request, in the release wait. Rest is the time in no other column.

| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render | Release wait | Dispatch | Composite | Readback | Scale | Swap / GPU wait | Rest |
| ---: | ---: | :--- | ---: | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 2717 | 15.3 | sun | 3.0 / 9.6 | moon=0.0, sun=1.1 | sun=1.4, moon=2.3 | 0.0 | 0.2 | 0.1 | 0.0 | 0.0 | 0.0 / 0.0 | 2.3 |
| 2535 | 11.8 | moon | 2.2 / 6.5 | sun=0.7, moon=0.0 | sun=0.8, moon=8.0 | 0.0 | 0.1 | 0.1 | 0.0 | 0.1 | 0.0 / 0.0 | 2.7 |
| 3494 | 11.4 | sun | 1.4 / 1.1 | moon=0.0, sun=0.0 | sun=1.4, moon=0.9 | 0.0 | 0.1 | 0.1 | 0.0 | 0.1 | 0.4 / 0.1 | 8.1 |
| 5601 | 10.2 | moon | 1.5 / 0.8 | sun=0.0, moon=0.0 | sun=0.9, moon=1.9 | 0.0 | 0.1 | 0.1 | 0.0 | 0.1 | 0.1 / 0.0 | 7.6 |
| 5589 | 10.1 | moon | 4.2 / 2.6 | sun=0.0, moon=0.0 | sun=1.5, moon=5.7 | 0.0 | 0.1 | 0.1 | 0.0 | 0.1 | 0.0 / 0.0 | 3.0 |

### Slowest frames: 500-frame dual-GPU barcode sweep in a presented session

500 frames, p50 5.5 ms, 0 over 100 ms. All times in ms. Composite, scale and swap are the CPU time to issue the work; the GPU's time shows up in readback (which includes the copy into a surface), in the GPU wait or, before the next request, in the release wait. Rest is the time in no other column.

| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render | Release wait | Dispatch | Composite | Readback | Scale | Swap / GPU wait | Rest |
| ---: | ---: | :--- | ---: | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 35 | 22.3 | moon | 3.1 / 11.7 | sun=0.0, moon=0.0 | sun=1.4, moon=7.1 | 0.0 | 2.3 | 0.1 | 0.0 | 0.1 | 0.1 / 0.0 | 5.0 |
| 31 | 14.8 | moon | 2.9 / 5.9 | sun=0.0, moon=0.0 | sun=1.4, moon=5.1 | 0.0 | 1.5 | 0.1 | 0.0 | 0.4 | 0.1 / 0.1 | 3.7 |
| 40 | 10.4 | moon | 2.0 / 3.3 | sun=0.0, moon=0.0 | sun=1.2, moon=3.6 | 0.0 | 1.3 | 0.1 | 0.0 | 0.1 | 0.1 / 0.0 | 3.6 |
| 30 | 9.1 | moon | 2.7 / 0.4 | sun=0.0, moon=0.0 | sun=1.2, moon=2.4 | 0.0 | 0.7 | 0.1 | 0.0 | 0.1 | 0.1 / 0.1 | 4.9 |
| 32 | 8.9 | moon | 2.0 / 2.4 | sun=0.0, moon=0.0 | sun=1.1, moon=3.1 | 0.0 | 1.0 | 0.1 | 0.0 | 0.1 | 0.3 / 0.1 | 3.0 |

### Slowest frames: benchmark 640x360 gpu

500 frames, p50 4.6 ms, 0 over 100 ms. All times in ms. Composite, scale and swap are the CPU time to issue the work; the GPU's time shows up in readback (which includes the copy into a surface), in the GPU wait or, before the next request, in the release wait. Rest is the time in no other column.

| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render | Release wait | Dispatch | Composite | Readback | Scale | Swap / GPU wait | Rest |
| ---: | ---: | :--- | ---: | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 305 | 9.1 | moon | 2.3 / 2.9 | sun=0.3, moon=0.0 | sun=0.8, moon=2.8 | 0.1 | 0.2 | 0.1 | 0.0 | 0.1 | 0.2 / 1.2 | 1.9 |
| 453 | 7.8 | moon | 2.6 / 1.2 | sun=1.1, moon=1.0 | sun=0.6, moon=1.9 | 0.0 | 0.2 | 0.1 | 0.0 | 0.1 | 0.2 / 2.4 | 1.0 |
| 285 | 7.1 | moon | 1.1 / 2.1 | sun=0.0, moon=0.2 | sun=0.6, moon=2.1 | 0.0 | 0.1 | 0.2 | 0.0 | 0.1 | 0.3 / 0.7 | 2.5 |
| 249 | 7.1 | moon | 1.0 / 1.4 | sun=0.0, moon=0.3 | sun=0.5, moon=1.7 | 0.1 | 0.3 | 0.2 | 0.0 | 0.1 | 0.3 / 1.4 | 2.4 |
| 306 | 6.9 | moon | 2.5 / 0.5 | sun=1.1, moon=0.3 | sun=0.7, moon=1.8 | 0.0 | 0.1 | 0.1 | 0.0 | 0.1 | 0.2 / 1.1 | 2.2 |

### Slowest frames: benchmark 640x360 cpu

200 frames, p50 7.5 ms, 0 over 100 ms. All times in ms. Composite, scale and swap are the CPU time to issue the work; the GPU's time shows up in readback (which includes the copy into a surface), in the GPU wait or, before the next request, in the release wait. Rest is the time in no other column.

| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render | Release wait | Dispatch | Composite | Readback | Scale | Swap / GPU wait | Rest |
| ---: | ---: | :--- | ---: | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 161 | 10.4 | moon | 4.5 / 1.4 | - | sun=0.5, moon=2.5 | 0.0 | 0.3 | 0.6 | 0.0 | 0.1 | 0.3 / 1.1 | 2.0 |
| 134 | 10.4 | moon | 4.0 / 1.7 | - | sun=0.6, moon=2.4 | 0.0 | 0.2 | 0.7 | 0.0 | 0.1 | 0.3 / 1.0 | 2.4 |
| 149 | 9.9 | moon | 3.5 / 1.8 | - | sun=0.4, moon=2.5 | 0.0 | 0.1 | 1.0 | 0.0 | 0.1 | 0.4 / 1.1 | 2.0 |
| 138 | 9.6 | moon | 3.5 / 1.7 | - | sun=0.5, moon=2.3 | 0.0 | 0.4 | 0.7 | 0.0 | 0.1 | 0.2 / 1.0 | 2.0 |
| 162 | 9.6 | moon | 3.4 / 1.5 | - | sun=0.4, moon=2.4 | 0.0 | 0.5 | 0.8 | 0.0 | 0.1 | 0.2 / 1.0 | 2.0 |

### Slowest frames: benchmark 640x360 gpu composited

500 frames, p50 4.5 ms, 0 over 100 ms. All times in ms. Composite, scale and swap are the CPU time to issue the work; the GPU's time shows up in readback (which includes the copy into a surface), in the GPU wait or, before the next request, in the release wait. Rest is the time in no other column.

| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render | Release wait | Dispatch | Composite | Readback | Scale | Swap / GPU wait | Rest |
| ---: | ---: | :--- | ---: | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 425 | 10.9 | moon | 1.2 / 6.5 | sun=0.0, moon=0.0 | sun=0.5, moon=2.1 | 0.0 | 0.1 | 0.2 | 0.8 | - | - / - | 2.0 |
| 290 | 9.1 | moon | 2.7 / 1.1 | sun=1.0, moon=1.0 | sun=0.7, moon=1.9 | 1.1 | 0.1 | 0.1 | 2.1 | - | - / - | 1.8 |
| 427 | 8.1 | moon | 1.3 / 2.1 | sun=0.0, moon=0.1 | sun=0.5, moon=2.7 | 0.1 | 0.2 | 0.3 | 1.3 | - | - / - | 2.9 |
| 426 | 7.9 | moon | 1.6 / 1.9 | sun=0.0, moon=0.1 | sun=0.6, moon=2.7 | 0.0 | 0.2 | 0.2 | 1.1 | - | - / - | 2.9 |
| 291 | 7.3 | moon | 2.5 / 0.3 | sun=1.0, moon=0.3 | sun=0.7, moon=1.7 | 0.4 | 0.1 | 0.1 | 2.0 | - | - / - | 1.8 |

### Slowest frames: benchmark 640x360 cpu composited

200 frames, p50 7.2 ms, 0 over 100 ms. All times in ms. Composite, scale and swap are the CPU time to issue the work; the GPU's time shows up in readback (which includes the copy into a surface), in the GPU wait or, before the next request, in the release wait. Rest is the time in no other column.

| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render | Release wait | Dispatch | Composite | Readback | Scale | Swap / GPU wait | Rest |
| ---: | ---: | :--- | ---: | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 132 | 9.8 | moon | 3.7 / 1.5 | - | sun=0.4, moon=2.2 | 0.0 | 0.3 | 0.8 | 1.3 | - | - / - | 2.2 |
| 155 | 9.6 | moon | 3.5 / 1.6 | - | sun=0.4, moon=2.3 | 0.0 | 0.1 | 0.8 | 1.5 | - | - / - | 2.1 |
| 200 | 9.6 | moon | 4.3 / 1.7 | - | sun=0.4, moon=2.7 | 0.0 | 0.1 | 0.9 | 1.3 | - | - / - | 1.3 |
| 202 | 9.4 | moon | 3.9 / 2.5 | - | sun=0.5, moon=3.2 | 0.0 | 0.2 | 0.7 | 1.3 | - | - / - | 0.9 |
| 239 | 9.4 | moon | 4.0 / 1.8 | - | sun=0.4, moon=2.5 | 0.0 | 0.1 | 0.8 | 1.2 | - | - / - | 1.4 |

### Slowest frames: benchmark 1280x720 gpu

500 frames, p50 5.6 ms, 0 over 100 ms. All times in ms. Composite, scale and swap are the CPU time to issue the work; the GPU's time shows up in readback (which includes the copy into a surface), in the GPU wait or, before the next request, in the release wait. Rest is the time in no other column.

| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render | Release wait | Dispatch | Composite | Readback | Scale | Swap / GPU wait | Rest |
| ---: | ---: | :--- | ---: | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 260 | 10.2 | moon | 2.3 / 1.7 | sun=1.0, moon=1.6 | sun=0.7, moon=1.9 | 0.0 | 0.1 | 0.2 | 0.0 | 0.1 | 0.2 / 2.3 | 3.2 |
| 484 | 10.1 | moon | 1.5 / 5.0 | sun=0.0, moon=0.0 | sun=0.9, moon=5.8 | 0.0 | 0.2 | 0.2 | 0.0 | 0.2 | 0.3 / 0.4 | 2.3 |
| 290 | 9.9 | moon | 0.9 / 1.5 | sun=0.0, moon=0.4 | sun=0.4, moon=1.7 | 0.0 | 0.1 | 0.1 | 0.0 | 0.1 | 0.3 / 0.9 | 5.9 |
| 259 | 9.4 | moon | 0.8 / 2.4 | sun=0.0, moon=0.0 | sun=0.5, moon=2.6 | 0.0 | 0.1 | 0.1 | 0.0 | 0.1 | 0.2 / 2.5 | 3.2 |
| 305 | 9.1 | moon | 0.8 / 3.9 | sun=0.0, moon=0.0 | sun=0.5, moon=1.7 | 0.0 | 0.1 | 0.1 | 0.0 | 0.1 | 0.2 / 0.8 | 3.0 |

### Slowest frames: benchmark 1280x720 cpu

200 frames, p50 26.2 ms, 0 over 100 ms. All times in ms. Composite, scale and swap are the CPU time to issue the work; the GPU's time shows up in readback (which includes the copy into a surface), in the GPU wait or, before the next request, in the release wait. Rest is the time in no other column.

| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render | Release wait | Dispatch | Composite | Readback | Scale | Swap / GPU wait | Rest |
| ---: | ---: | :--- | ---: | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 211 | 40.0 | moon | 20.0 / 11.6 | - | sun=0.4, moon=3.3 | 0.0 | 0.2 | 2.5 | 0.0 | 0.2 | 0.3 / 2.8 | 2.3 |
| 212 | 39.9 | moon | 21.3 / 11.7 | - | sun=0.4, moon=3.3 | 0.0 | 0.5 | 2.2 | 0.0 | 0.1 | 0.2 / 1.6 | 2.2 |
| 213 | 37.3 | moon | 19.2 / 11.6 | - | sun=0.4, moon=3.4 | 0.0 | 0.3 | 1.9 | 0.0 | 0.2 | 0.3 / 1.4 | 2.4 |
| 242 | 35.4 | sun | 16.7 / 12.3 | - | sun=0.4, moon=3.0 | 0.0 | 0.2 | 2.2 | 0.0 | 0.1 | 0.3 / 1.4 | 2.2 |
| 183 | 34.0 | moon | 12.7 / 15.1 | - | sun=0.5, moon=2.9 | 0.0 | 0.1 | 1.6 | 0.0 | 0.1 | 0.2 / 1.4 | 2.8 |

### Slowest frames: benchmark 1280x720 gpu composited

500 frames, p50 7.0 ms, 0 over 100 ms. All times in ms. Composite, scale and swap are the CPU time to issue the work; the GPU's time shows up in readback (which includes the copy into a surface), in the GPU wait or, before the next request, in the release wait. Rest is the time in no other column.

| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render | Release wait | Dispatch | Composite | Readback | Scale | Swap / GPU wait | Rest |
| ---: | ---: | :--- | ---: | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 256 | 12.0 | moon | 1.3 / 1.5 | sun=0.0, moon=0.2 | sun=0.5, moon=1.9 | 0.0 | 0.2 | 0.2 | 3.0 | - | - / - | 5.9 |
| 383 | 11.1 | moon | 0.8 / 1.8 | sun=0.0, moon=0.3 | sun=0.4, moon=1.7 | 0.0 | 0.1 | 0.1 | 2.6 | - | - / - | 5.7 |
| 306 | 10.8 | moon | 0.7 / 1.6 | sun=0.0, moon=0.3 | sun=0.4, moon=1.7 | 0.0 | 0.1 | 0.3 | 3.1 | - | - / - | 5.0 |
| 307 | 10.8 | moon | 1.0 / 1.5 | sun=0.0, moon=0.3 | sun=0.4, moon=1.7 | 0.0 | 0.2 | 0.2 | 3.3 | - | - / - | 4.6 |
| 303 | 9.7 | moon | 1.1 / 2.4 | sun=0.0, moon=0.2 | sun=0.5, moon=2.7 | 0.0 | 0.2 | 0.2 | 2.1 | - | - / - | 3.8 |

### Slowest frames: benchmark 1280x720 cpu composited

200 frames, p50 27.0 ms, 0 over 100 ms. All times in ms. Composite, scale and swap are the CPU time to issue the work; the GPU's time shows up in readback (which includes the copy into a surface), in the GPU wait or, before the next request, in the release wait. Rest is the time in no other column.

| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render | Release wait | Dispatch | Composite | Readback | Scale | Swap / GPU wait | Rest |
| ---: | ---: | :--- | ---: | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 205 | 41.7 | moon | 15.5 / 19.4 | - | sun=0.5, moon=3.6 | 0.0 | 0.2 | 1.8 | 2.9 | - | - / - | 1.8 |
| 193 | 40.4 | moon | 11.8 / 22.5 | - | sun=0.4, moon=2.9 | 0.0 | 0.1 | 1.7 | 2.5 | - | - / - | 1.7 |
| 232 | 40.2 | moon | 19.5 / 14.2 | - | sun=0.8, moon=4.1 | 0.0 | 0.2 | 1.8 | 2.7 | - | - / - | 1.8 |
| 95 | 39.8 | moon | 20.1 / 10.3 | - | sun=1.2, moon=1.8 | 0.0 | 0.2 | 4.4 | 4.3 | - | - / - | 0.5 |
| 122 | 35.8 | moon | 11.5 / 17.1 | - | sun=0.4, moon=2.8 | 0.0 | 0.1 | 1.6 | 2.3 | - | - / - | 3.1 |

### Slowest frames: benchmark 1920x1080 gpu

500 frames, p50 6.2 ms, 0 over 100 ms. All times in ms. Composite, scale and swap are the CPU time to issue the work; the GPU's time shows up in readback (which includes the copy into a surface), in the GPU wait or, before the next request, in the release wait. Rest is the time in no other column.

| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render | Release wait | Dispatch | Composite | Readback | Scale | Swap / GPU wait | Rest |
| ---: | ---: | :--- | ---: | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 266 | 11.6 | moon | 0.7 / 1.6 | sun=0.0, moon=0.3 | sun=0.4, moon=1.7 | 0.0 | 0.1 | 0.3 | 0.0 | 0.1 | 0.2 / 0.8 | 7.7 |
| 231 | 10.9 | moon | 2.3 / 1.8 | sun=1.0, moon=1.0 | sun=0.7, moon=2.6 | 0.0 | 0.1 | 0.1 | 0.0 | 0.3 | 0.2 / 1.5 | 4.6 |
| 381 | 10.7 | moon | 0.8 / 1.8 | sun=0.0, moon=0.4 | sun=0.5, moon=1.7 | 0.0 | 0.1 | 0.1 | 0.0 | 0.3 | 0.2 / 0.8 | 6.5 |
| 235 | 10.6 | moon | 0.8 / 4.0 | sun=0.0, moon=1.6 | sun=0.5, moon=2.5 | 0.0 | 0.1 | 0.1 | 0.0 | 0.1 | 0.2 / 0.7 | 4.6 |
| 273 | 10.5 | moon | 0.8 / 1.8 | sun=0.0, moon=0.3 | sun=0.5, moon=1.8 | 0.0 | 0.1 | 0.2 | 0.0 | 0.2 | 0.3 / 0.7 | 6.3 |

### Slowest frames: benchmark 1920x1080 cpu

200 frames, p50 59.0 ms, 0 over 100 ms. All times in ms. Composite, scale and swap are the CPU time to issue the work; the GPU's time shows up in readback (which includes the copy into a surface), in the GPU wait or, before the next request, in the release wait. Rest is the time in no other column.

| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render | Release wait | Dispatch | Composite | Readback | Scale | Swap / GPU wait | Rest |
| ---: | ---: | :--- | ---: | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 210 | 79.6 | moon | 43.8 / 26.4 | - | sun=0.8, moon=5.1 | 0.0 | 0.1 | 4.4 | 0.0 | 0.2 | 0.2 / 1.5 | 2.9 |
| 129 | 74.1 | moon | 39.2 / 22.8 | - | sun=0.5, moon=3.7 | 0.0 | 0.1 | 4.3 | 0.0 | 0.1 | 0.6 / 1.3 | 5.7 |
| 138 | 73.8 | moon | 42.5 / 19.9 | - | sun=0.7, moon=5.2 | 0.0 | 0.1 | 3.8 | 0.0 | 0.1 | 0.3 / 1.3 | 5.8 |
| 76 | 73.4 | moon | 52.0 / 14.9 | - | sun=0.9, moon=3.3 | 0.0 | 0.2 | 3.8 | 0.0 | 0.1 | 0.2 / 2.1 | 0.1 |
| 125 | 72.8 | moon | 44.9 / 16.4 | - | sun=0.6, moon=4.0 | 0.0 | 0.2 | 4.0 | 0.0 | 0.1 | 0.2 / 2.9 | 4.2 |

### Slowest frames: benchmark 1920x1080 gpu composited

500 frames, p50 10.1 ms, 0 over 100 ms. All times in ms. Composite, scale and swap are the CPU time to issue the work; the GPU's time shows up in readback (which includes the copy into a surface), in the GPU wait or, before the next request, in the release wait. Rest is the time in no other column.

| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render | Release wait | Dispatch | Composite | Readback | Scale | Swap / GPU wait | Rest |
| ---: | ---: | :--- | ---: | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 359 | 21.3 | moon | 3.7 / 0.1 | sun=0.0, moon=0.0 | sun=1.3, moon=3.1 | 0.1 | 0.2 | 0.2 | 6.0 | - | - / - | 11.0 |
| 360 | 20.5 | moon | 1.5 / 1.8 | sun=0.0, moon=0.0 | sun=0.8, moon=2.7 | 0.2 | 0.2 | 0.2 | 6.6 | - | - / - | 9.9 |
| 246 | 19.5 | moon | 1.1 / 1.4 | sun=0.0, moon=0.0 | sun=0.4, moon=1.9 | 0.0 | 0.1 | 0.2 | 5.5 | - | - / - | 11.1 |
| 361 | 16.0 | moon | 1.1 / 1.7 | sun=0.0, moon=0.4 | sun=0.4, moon=1.8 | 0.1 | 0.1 | 0.2 | 5.7 | - | - / - | 7.2 |
| 283 | 15.9 | moon | 0.9 / 1.6 | sun=0.0, moon=0.3 | sun=0.4, moon=1.8 | 0.0 | 0.1 | 0.2 | 6.0 | - | - / - | 7.1 |

### Slowest frames: benchmark 1920x1080 cpu composited

200 frames, p50 62.5 ms, 0 over 100 ms. All times in ms. Composite, scale and swap are the CPU time to issue the work; the GPU's time shows up in readback (which includes the copy into a surface), in the GPU wait or, before the next request, in the release wait. Rest is the time in no other column.

| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render | Release wait | Dispatch | Composite | Readback | Scale | Swap / GPU wait | Rest |
| ---: | ---: | :--- | ---: | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 161 | 87.3 | moon | 43.9 / 25.1 | - | sun=0.4, moon=4.4 | 0.0 | 0.2 | 4.5 | 7.0 | - | - / - | 6.6 |
| 222 | 78.7 | moon | 49.6 / 16.2 | - | sun=0.8, moon=5.3 | 0.0 | 0.2 | 4.1 | 5.8 | - | - / - | 2.9 |
| 162 | 78.7 | moon | 44.7 / 16.8 | - | sun=0.4, moon=4.3 | 0.0 | 0.2 | 4.5 | 6.1 | - | - / - | 6.4 |
| 217 | 77.9 | moon | 39.2 / 24.0 | - | sun=0.4, moon=3.7 | 0.0 | 0.2 | 4.0 | 6.5 | - | - / - | 4.0 |
| 177 | 77.1 | moon | 46.4 / 17.5 | - | sun=0.4, moon=4.3 | 0.0 | 0.2 | 3.6 | 4.7 | - | - / - | 4.7 |

---

## Superseded run (extended runner, ADR-018)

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
