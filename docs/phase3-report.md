# Relay Phase 3 Hardware Verification Report

## Current run (commit `fdffaa0`, shared GPU depth)

> Archived unchanged from the local Windows run `.\run-local-windows.bat -VerifyPhase3` on commit `fdffaa0` (clean tree). That commit is on `claude/phase4a-unity`; its `relay/`, `sun/`, `moon.py` and Phase 3 tools are those of `cd93e80`.
>
> **Reading this run**
> - **All 12 gates pass** at the default and at the 90° doorway. Both worlds kept their depth on the GPU wherever a gate asks for shared depth; a fallback to inline depth would have failed it. The two `INFO` rows are measurements without a limit.
> - **Occlusion is now cheap.** Shared depth adds `0.25 ms` to a frame at `640x360` and `0.26 ms` at `1920x1080` (`p50`), and no depth bytes cross the CPU. With exit clipping as well it is `0.59` and `0.54 ms`.
> - **Inline depth became faster too:** `+13.09 ms` at `1920x1080`, where the earlier run below has `+72.0 ms`. The likely reasons are that the host now receives planes straight into their buffers and no longer goes over the whole depth plane on the CPU to count pixels and mark the background, and that the Godot adapter no longer sleeps after every full socket buffer. These changes were not measured one by one.
> - **Shared and inline depth are the same:** no pixel differs beyond the check's tolerance, and depth one frame late would have been noticed (at least `112793` pixels off).
> - **No leaks:** over 3,000 frames with shared depth no process gained more than one handle, and VRAM stayed the same.
> - **Not covered:** nobody has reported playing with shared depth by hand yet. The clipping gates miss a clip plane up to about `0.3 m` (Godot) or `0.85 m` (Panda3D) too far back (ADR-024).

- **Provenance:** `[HW: NVIDIA GeForce RTX 3060 Ti/PCIe/SSE2, GL 4.6.0 NVIDIA 595.71]`
- **Commit:** `fdffaa0c5dfe6e01813d49626c8af3f9371123baef559feb4b0a921039944fa5 (clean tree)`
- **Overall Result:** `PASS`
- **Transport:** `gpu`; picture gates at `640x360`
- **Renderer of sun:** `NVIDIA GeForce RTX 3060 Ti`
- **Renderer of moon:** `NVIDIA GeForce RTX 3060 Ti/PCIe/SSE2`

`INFO` rows are measurements without an exit criterion. They fail only if they could not be taken.

| Gate | Status | Key Metrics |
| :--- | :---: | :--- |
| Frames around the first crossing (shader caches of earlier runs may be warm) | **INFO** | shared depth+clip: into moon first frame 5.3 ms, worst of the next 30 6.7 ms (before: p50 4.9 ms), into sun first frame 6.3 ms, worst of the next 30 7.3 ms (before: p50 3.5 ms); off: into moon first frame 3.7 ms, worst of the next 30 5.0 ms (before: p50 3.8 ms), into sun first frame 4.0 ms, worst of the next 30 3.7 ms (before: p50 3.0 ms) |
| Occlusion outline, default doorway | **PASS** | views=10, hidden_pixels=508277, most_edge_pixels_off=2 |
| Exit clipping and sky, default doorway | **PASS** | views=12, wall_pixels_unclipped=759413, wall_pixels_clipped=0, sky_pixels=301606 |
| Walk forwards, backwards and diagonally, default doorway | **PASS** | frames=357, crossings=4, worst_picture_jump=0.8694, frames_redrawn=32, most_pixels_off_when_redrawn=0, pixels_changed_at_start=0, worst_changed_share=0.002695 |
| Window equals the surface output with occlusion and clipping, default doorway | **PASS** | window vs surface output: max diff=0/255 in 10 pictures, presented=120/120, readbacks=0; OpenGL window on NVIDIA GeForce RTX 3060 Ti/PCIe/SSE2, vsync requested off, swap interval 0 |
| Occlusion outline, 90-degree doorway | **PASS** | views=10, hidden_pixels=502241, most_edge_pixels_off=3 |
| Exit clipping and sky, 90-degree doorway | **PASS** | views=12, wall_pixels_unclipped=758744, wall_pixels_clipped=0, sky_pixels=380033 |
| Walk forwards, backwards and diagonally, 90-degree doorway | **PASS** | frames=357, crossings=4, worst_picture_jump=0.8652, frames_redrawn=32, most_pixels_off_when_redrawn=1, pixels_changed_at_start=0, worst_changed_share=0.002804 |
| Window equals the surface output with occlusion and clipping, 90-degree doorway | **PASS** | window vs surface output: max diff=0/255 in 10 pictures, presented=120/120, readbacks=0; OpenGL window on NVIDIA GeForce RTX 3060 Ti/PCIe/SSE2, vsync requested off, swap interval 0 |
| Shared depth equals inline depth, frame by frame under a moving camera | **PASS** | 640x360={'judged_frames': 34, 'most_depth_pixels_off': 0, 'worst_near_depth_diff_mm': 0.00095367431640625, 'most_picture_pixels_off': 0, 'pillar_pixels_right': 1.0, 'pixels_off_if_a_frame_late': 112793}, 1920x1080={'judged_frames': 34, 'most_depth_pixels_off': 0, 'worst_near_depth_diff_mm': 0.00095367431640625, 'most_picture_pixels_off': 0, 'pillar_pixels_right': 1.0, 'pixels_off_if_a_frame_late': 1014988}, 640x360 again={'judged_frames': 34, 'most_depth_pixels_off': 0, 'worst_near_depth_diff_mm': 0.00095367431640625, 'most_picture_pixels_off': 0, 'pillar_pixels_right': 1.0, 'pixels_off_if_a_frame_late': 112793} |
| 3000-frame handle, memory and VRAM soak with shared depth | **PASS** | host: handles +0 (723->723), private +0.3 MB (613.6->613.8), VRAM +0.0 MB (520.0->520.0); sun: handles +1 (625->626), private +0.0 MB (418.6->415.7), VRAM +0.0 MB (163.8->163.8); moon: handles +0 (2722->2722), private +0.0 MB (452.5->452.5), VRAM +0.0 MB (22.9->22.9); presented=3000, readbacks=0, sun drew 3000 frames for 3000 requests, moon drew 3000 frames for 3000 requests; max=8.5 ms, frames>100ms=0 |
| relay.py --check on protocol v0.1 | **PASS** | frames=78 |
| relay.py --check on v0.2 with occlusion and exit clipping, both doorways | **PASS** | frames={'default': 78, 'side': 78} |
| Frame times without and with depth and clipping | **INFO** | 640x360: off p50=3.358 ms (p95=4.257, max=5.3), inline depth p50=4.314 ms (p95=5.284, max=6.4), shared depth p50=3.609 ms (p95=4.212, max=4.7), shared depth+clip p50=3.952 ms (p95=4.602, max=5.6); inline depth costs p50 +0.956 ms (p95 +1.028 ms), 921600 bytes; shared depth costs p50 +0.250 ms (p95 -0.045 ms), 0 bytes; 1920x1080: off p50=3.920 ms (p95=4.677, max=5.1), inline depth p50=17.014 ms (p95=20.272, max=32.3), shared depth p50=4.180 ms (p95=5.055, max=7.4), shared depth+clip p50=4.464 ms (p95=5.471, max=6.3); inline depth costs p50 +13.094 ms (p95 +15.595 ms), 8294400 bytes; shared depth costs p50 +0.261 ms (p95 +0.378 ms), 0 bytes |

### Resource growth: 3000-frame handle, memory and VRAM soak with shared depth

Limits: handles +16, private memory +64 MB, dedicated VRAM < +16 MB. Growth is judged by the highest later sample minus the first. Adapters are measured as whole process trees. If only the handle limit is exceeded, a second block of as many frames runs, and no process may gain more than the limit within it.

| Process | PIDs | Handles | Private memory | Dedicated VRAM |
| :--- | :--- | :--- | :--- | :--- |
| host | 75156 | +0 (723->723) | +0.3 MB (613.6->613.8) | +0.0 MB (520.0->520.0) |
| sun | 51640 | +1 (625->626) | +0.0 MB (418.6->415.7) | +0.0 MB (163.8->163.8) |
| moon | 83944, 48392 | +0 (2722->2722) | +0.0 MB (452.5->452.5) | +0.0 MB (22.9->22.9) |

Handles / private memory in MB / dedicated VRAM in MB after each block of measured frames:

| Frame | host | sun | moon |
| ---: | ---: | ---: | ---: |
| 0 | 723 / 613.6 / 520.0 | 625 / 418.6 / 163.8 | 2722 / 452.5 / 22.9 |
| 300 | 723 / 613.6 / 520.0 | 626 / 418.6 / 163.8 | 2722 / 452.5 / 22.9 |
| 600 | 723 / 613.2 / 520.0 | 626 / 415.8 / 163.8 | 2722 / 452.5 / 22.9 |
| 900 | 723 / 613.5 / 520.0 | 626 / 415.8 / 163.8 | 2722 / 452.5 / 22.9 |
| 1200 | 723 / 613.5 / 520.0 | 626 / 415.7 / 163.8 | 2722 / 452.5 / 22.9 |
| 1500 | 723 / 613.9 / 520.0 | 626 / 415.7 / 163.8 | 2722 / 452.5 / 22.9 |
| 1800 | 723 / 613.2 / 520.0 | 626 / 415.7 / 163.8 | 2722 / 452.5 / 22.9 |
| 2100 | 723 / 613.2 / 520.0 | 626 / 415.7 / 163.8 | 2722 / 452.5 / 22.9 |
| 2400 | 723 / 613.5 / 520.0 | 626 / 415.7 / 163.8 | 2722 / 452.5 / 22.9 |
| 2700 | 723 / 613.7 / 520.0 | 626 / 415.7 / 163.8 | 2722 / 452.5 / 22.9 |
| 3000 | 723 / 613.8 / 520.0 | 626 / 415.7 / 163.8 | 2722 / 452.5 / 22.9 |

Handles by object type (diagnostic, never a reason to fail):

- host, change from frame 0 to 3000: none
  - frame 0: ALPC Port 16, Desktop 1, Directory 2, EtwRegistration 181, Event 146, File 44, IRTimer 6, IoCompletion 11, IoCompletionReserve 1, Job 1, Key 79, Mutant 58, Process 3, Section 37, Semaphore 69, Thread 35, Timer 9, TpWorkerFactory 3, WaitCompletionPacket 19, WindowStation 2
  - frame 3000: ALPC Port 16, Desktop 1, Directory 2, EtwRegistration 181, Event 146, File 44, IRTimer 6, IoCompletion 11, IoCompletionReserve 1, Job 1, Key 79, Mutant 58, Process 3, Section 37, Semaphore 69, Thread 35, Timer 9, TpWorkerFactory 3, WaitCompletionPacket 19, WindowStation 2
- sun, change from frame 0 to 3000: Event +1
  - frame 0: ALPC Port 18, Desktop 1, Directory 2, DxgkCompositionObject 1, DxgkSharedResource 3, DxgkSharedSyncObject 1, EtwRegistration 155, Event 165, File 29, IRTimer 8, IoCompletion 9, IoCompletionReserve 2, Key 38, Mutant 19, PowerRequest 1, Section 27, Semaphore 37, Thread 54, Timer 22, TpWorkerFactory 4, WaitCompletionPacket 27, WindowStation 2
  - frame 3000: ALPC Port 18, Desktop 1, Directory 2, DxgkCompositionObject 1, DxgkSharedResource 3, DxgkSharedSyncObject 1, EtwRegistration 155, Event 166, File 29, IRTimer 8, IoCompletion 9, IoCompletionReserve 2, Key 38, Mutant 19, PowerRequest 1, Section 27, Semaphore 37, Thread 54, Timer 22, TpWorkerFactory 4, WaitCompletionPacket 27, WindowStation 2
- moon, change from frame 0 to 3000: none
  - frame 0: ALPC Port 11, Desktop 1, Directory 4, EtwRegistration 164, Event 2317, File 32, IRTimer 8, IoCompletion 11, Job 1, Key 29, Mutant 18, Process 1, Section 16, Semaphore 67, Thread 23, TpWorkerFactory 4, WaitCompletionPacket 13, WindowStation 2
  - frame 3000: ALPC Port 11, Desktop 1, Directory 4, EtwRegistration 164, Event 2317, File 32, IRTimer 8, IoCompletion 11, Job 1, Key 29, Mutant 18, Process 1, Section 16, Semaphore 67, Thread 23, TpWorkerFactory 4, WaitCompletionPacket 13, WindowStation 2

### Slowest frames: 3000-frame handle, memory and VRAM soak with shared depth

3000 frames, p50 3.8 ms, 0 over 100 ms. All times in ms. Composite, scale and swap are the CPU time to issue the work; the GPU's time shows up in readback (which includes the copy into a surface), in the GPU wait or, before the next request, in the release wait. Rest is the time in no other column.

| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render | Release wait | Dispatch | Composite | Readback | Scale | Swap / GPU wait | Rest |
| ---: | ---: | :--- | ---: | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1483 | 8.5 | moon | 3.0 / 2.5 | sun=0.0, moon=0.0 | sun=2.2, moon=4.4 | 0.0 | 0.5 | 0.2 | 0.0 | 0.0 | 0.0 / 0.0 | 2.1 |
| 1327 | 7.4 | moon | 4.1 / 1.8 | sun=2.6, moon=1.7 | sun=1.1, moon=2.2 | 0.0 | 0.4 | 0.1 | 0.0 | 0.0 | 0.0 / 0.0 | 0.9 |
| 1790 | 7.2 | moon | 3.0 / 0.3 | sun=0.1, moon=0.0 | sun=1.8, moon=1.4 | 0.0 | 0.4 | 0.2 | 0.0 | 0.1 | 0.1 / 0.1 | 3.1 |
| 1792 | 6.7 | sun | 4.2 / 0.4 | moon=2.2, sun=0.0 | sun=1.3, moon=1.3 | 0.0 | 0.4 | 0.2 | 0.0 | 0.0 | 0.0 / 0.0 | 1.4 |
| 1786 | 6.5 | sun | 4.7 / 0.2 | moon=3.2, sun=0.0 | sun=1.3, moon=1.2 | 0.0 | 0.4 | 0.1 | 0.0 | 0.0 | 0.1 / 0.0 | 1.0 |

### Slowest frames: frame_times 640x360 off

150 frames, p50 3.4 ms, 0 over 100 ms. All times in ms. Composite, scale and swap are the CPU time to issue the work; the GPU's time shows up in readback (which includes the copy into a surface), in the GPU wait or, before the next request, in the release wait. Rest is the time in no other column.

| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render | Release wait | Dispatch | Composite | Readback | Scale | Swap / GPU wait | Rest |
| ---: | ---: | :--- | ---: | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 143 | 5.3 | moon | 1.8 / 1.5 | sun=0.0, moon=0.0 | sun=1.2, moon=2.8 | 0.0 | 0.3 | 0.1 | 0.0 | 0.0 | 0.0 / 0.5 | 1.0 |
| 110 | 4.7 | moon | 1.1 / 2.1 | sun=0.0, moon=1.0 | sun=0.8, moon=1.8 | 0.0 | 0.2 | 0.1 | 0.0 | 0.0 | 0.0 / 0.4 | 0.8 |
| 71 | 4.6 | sun | 2.3 / 0.1 | moon=1.4, sun=0.0 | sun=0.9, moon=0.5 | 0.0 | 0.2 | 0.1 | 0.0 | 0.0 | 0.1 / 1.2 | 0.6 |
| 146 | 4.6 | moon | 1.4 / 1.0 | sun=0.0, moon=0.0 | sun=1.0, moon=2.0 | 0.0 | 0.2 | 0.1 | 0.0 | 0.0 | 0.0 / 0.9 | 0.8 |
| 144 | 4.5 | moon | 1.9 / 1.1 | sun=0.0, moon=0.0 | sun=1.2, moon=2.5 | 0.0 | 0.2 | 0.1 | 0.0 | 0.0 | 0.0 / 0.4 | 0.8 |

### Slowest frames: frame_times 640x360 inline depth

150 frames, p50 4.3 ms, 0 over 100 ms. All times in ms. Composite, scale and swap are the CPU time to issue the work; the GPU's time shows up in readback (which includes the copy into a surface), in the GPU wait or, before the next request, in the release wait. Rest is the time in no other column.

| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render | Release wait | Dispatch | Composite | Readback | Scale | Swap / GPU wait | Rest |
| ---: | ---: | :--- | ---: | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 112 | 6.4 | sun | 3.5 / 0.4 | moon=0.0, sun=0.0 | sun=1.3, moon=2.1 | 0.0 | 0.2 | 0.3 | 0.0 | 0.0 | 0.1 / 0.8 | 1.2 |
| 128 | 6.0 | sun | 2.7 / 0.5 | moon=0.0, sun=0.0 | sun=1.1, moon=1.9 | 0.0 | 0.2 | 0.2 | 0.0 | 0.0 | 0.0 / 1.3 | 1.0 |
| 111 | 5.9 | moon | 3.0 / 0.2 | sun=0.0, moon=0.0 | sun=1.1, moon=2.4 | 0.0 | 0.2 | 0.3 | 0.0 | 0.2 | 0.1 / 0.5 | 1.4 |
| 51 | 5.5 | sun | 1.0 / 2.8 | moon=0.0, sun=0.0 | sun=2.1, moon=0.6 | 0.0 | 0.2 | 0.2 | 0.0 | 0.2 | 0.0 / 0.4 | 0.7 |
| 106 | 5.4 | sun | 3.0 / 0.3 | moon=0.0, sun=0.0 | sun=1.2, moon=2.0 | 0.0 | 0.2 | 0.2 | 0.0 | 0.0 | 0.1 / 0.7 | 0.9 |

### Slowest frames: frame_times 640x360 shared depth

150 frames, p50 3.6 ms, 0 over 100 ms. All times in ms. Composite, scale and swap are the CPU time to issue the work; the GPU's time shows up in readback (which includes the copy into a surface), in the GPU wait or, before the next request, in the release wait. Rest is the time in no other column.

| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render | Release wait | Dispatch | Composite | Readback | Scale | Swap / GPU wait | Rest |
| ---: | ---: | :--- | ---: | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 190 | 4.7 | moon | 1.2 / 1.3 | sun=0.0, moon=0.3 | sun=0.8, moon=1.7 | 0.0 | 0.1 | 0.1 | 0.0 | 0.0 | 0.0 / 0.9 | 0.9 |
| 152 | 4.5 | moon | 1.3 / 1.4 | sun=0.0, moon=0.0 | sun=0.9, moon=1.9 | 0.0 | 0.2 | 0.1 | 0.0 | 0.0 | 0.0 / 0.4 | 0.9 |
| 174 | 4.4 | moon | 1.3 / 1.7 | sun=0.0, moon=1.0 | sun=0.8, moon=1.6 | 0.0 | 0.1 | 0.1 | 0.0 | 0.0 | 0.0 / 0.3 | 0.7 |
| 192 | 4.4 | moon | 1.4 / 1.2 | sun=0.0, moon=0.0 | sun=0.9, moon=2.0 | 0.0 | 0.2 | 0.2 | 0.0 | 0.0 | 0.0 / 0.5 | 0.9 |
| 105 | 4.3 | moon | 1.5 / 1.3 | sun=0.0, moon=0.5 | sun=1.0, moon=1.8 | 0.0 | 0.2 | 0.1 | 0.0 | 0.0 | 0.1 / 0.4 | 0.8 |

### Slowest frames: frame_times 640x360 shared depth+clip

150 frames, p50 4.0 ms, 0 over 100 ms. All times in ms. Composite, scale and swap are the CPU time to issue the work; the GPU's time shows up in readback (which includes the copy into a surface), in the GPU wait or, before the next request, in the release wait. Rest is the time in no other column.

| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render | Release wait | Dispatch | Composite | Readback | Scale | Swap / GPU wait | Rest |
| ---: | ---: | :--- | ---: | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 141 | 5.6 | moon | 1.5 / 2.1 | sun=0.0, moon=1.0 | sun=1.0, moon=2.2 | 0.0 | 0.4 | 0.1 | 0.0 | 0.2 | 0.0 / 0.4 | 0.8 |
| 101 | 5.2 | moon | 1.6 / 1.6 | sun=0.0, moon=0.0 | sun=1.1, moon=2.6 | 0.0 | 0.4 | 0.1 | 0.0 | 0.0 | 0.0 / 0.5 | 0.9 |
| 194 | 5.0 | moon | 1.8 / 1.6 | sun=0.0, moon=0.1 | sun=1.2, moon=2.9 | 0.0 | 0.3 | 0.1 | 0.0 | 0.0 | 0.0 / 0.4 | 0.7 |
| 137 | 4.9 | moon | 1.5 / 1.0 | sun=0.0, moon=0.0 | sun=1.0, moon=2.1 | 0.0 | 0.4 | 0.1 | 0.0 | 0.0 | 0.0 / 1.1 | 0.8 |
| 55 | 4.8 | sun | 3.0 / 0.2 | moon=1.6, sun=0.0 | sun=1.6, moon=0.8 | 0.0 | 0.4 | 0.1 | 0.0 | 0.0 | 0.0 / 0.4 | 0.6 |

### Slowest frames: frame_times 1920x1080 off

150 frames, p50 3.9 ms, 0 over 100 ms. All times in ms. Composite, scale and swap are the CPU time to issue the work; the GPU's time shows up in readback (which includes the copy into a surface), in the GPU wait or, before the next request, in the release wait. Rest is the time in no other column.

| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render | Release wait | Dispatch | Composite | Readback | Scale | Swap / GPU wait | Rest |
| ---: | ---: | :--- | ---: | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 118 | 5.1 | moon | 1.3 / 1.3 | sun=0.0, moon=0.0 | sun=0.8, moon=2.0 | 0.0 | 0.2 | 0.1 | 0.0 | 0.0 | 0.1 / 0.4 | 1.6 |
| 138 | 5.1 | moon | 1.4 / 1.4 | sun=0.0, moon=0.0 | sun=0.9, moon=2.2 | 0.0 | 0.2 | 0.1 | 0.0 | 0.1 | 0.1 / 0.5 | 1.3 |
| 141 | 4.9 | moon | 1.3 / 1.4 | sun=0.0, moon=0.1 | sun=0.9, moon=2.2 | 0.0 | 0.2 | 0.1 | 0.0 | 0.3 | 0.0 / 0.5 | 1.1 |
| 130 | 4.9 | moon | 2.9 / 0.1 | sun=1.0, moon=0.0 | sun=1.4, moon=2.1 | 0.0 | 0.2 | 0.1 | 0.0 | 0.0 | 0.0 / 0.4 | 1.1 |
| 195 | 4.7 | moon | 1.1 / 1.4 | sun=0.0, moon=0.0 | sun=0.8, moon=1.8 | 0.0 | 0.2 | 0.3 | 0.0 | 0.0 | 0.0 / 0.4 | 1.4 |

### Slowest frames: frame_times 1920x1080 inline depth

150 frames, p50 17.0 ms, 0 over 100 ms. All times in ms. Composite, scale and swap are the CPU time to issue the work; the GPU's time shows up in readback (which includes the copy into a surface), in the GPU wait or, before the next request, in the release wait. Rest is the time in no other column.

| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render | Release wait | Dispatch | Composite | Readback | Scale | Swap / GPU wait | Rest |
| ---: | ---: | :--- | ---: | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 174 | 32.3 | sun | 4.3 / 23.8 | moon=1.8, sun=0.0 | sun=0.9, moon=1.8 | 0.0 | 0.2 | 1.2 | 0.0 | 0.0 | 0.0 / 0.7 | 2.1 |
| 181 | 28.5 | sun | 4.2 / 18.7 | moon=1.6, sun=0.0 | sun=1.0, moon=2.0 | 0.0 | 0.2 | 1.4 | 0.0 | 0.0 | 0.1 / 1.4 | 2.4 |
| 180 | 24.6 | sun | 6.0 / 13.3 | moon=3.2, sun=0.0 | sun=1.3, moon=2.2 | 0.0 | 0.2 | 1.6 | 0.0 | 0.0 | 0.1 / 1.1 | 2.4 |
| 70 | 23.4 | sun | 1.2 / 16.7 | moon=0.0, sun=0.0 | sun=1.5, moon=0.6 | 0.0 | 0.2 | 1.8 | 0.0 | 0.1 | 0.1 / 1.1 | 2.2 |
| 56 | 22.5 | sun | 0.9 / 17.9 | moon=0.0, sun=0.0 | sun=1.4, moon=0.5 | 0.0 | 0.2 | 1.2 | 0.0 | 0.0 | 0.0 / 0.5 | 1.7 |

### Slowest frames: frame_times 1920x1080 shared depth

150 frames, p50 4.2 ms, 0 over 100 ms. All times in ms. Composite, scale and swap are the CPU time to issue the work; the GPU's time shows up in readback (which includes the copy into a surface), in the GPU wait or, before the next request, in the release wait. Rest is the time in no other column.

| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render | Release wait | Dispatch | Composite | Readback | Scale | Swap / GPU wait | Rest |
| ---: | ---: | :--- | ---: | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 108 | 7.4 | moon | 1.9 / 3.4 | sun=0.1, moon=0.0 | sun=1.2, moon=4.4 | 0.0 | 0.2 | 0.1 | 0.0 | 0.0 | 0.0 / 0.5 | 1.2 |
| 125 | 5.6 | moon | 1.7 / 1.4 | sun=0.0, moon=0.1 | sun=1.2, moon=2.6 | 0.0 | 0.2 | 0.1 | 0.0 | 0.0 | 0.0 / 1.0 | 1.1 |
| 126 | 5.5 | moon | 1.8 / 1.5 | sun=0.0, moon=0.0 | sun=1.3, moon=2.4 | 0.0 | 0.2 | 0.1 | 0.0 | 0.0 | 0.0 / 0.5 | 1.2 |
| 95 | 5.3 | sun | 1.2 / 2.4 | moon=0.0, sun=1.3 | sun=1.9, moon=0.7 | 0.0 | 0.2 | 0.1 | 0.0 | 0.0 | 0.1 / 0.5 | 0.9 |
| 109 | 5.2 | moon | 1.6 / 1.0 | sun=0.1, moon=0.0 | sun=1.0, moon=2.0 | 0.0 | 0.2 | 0.1 | 0.0 | 0.1 | 0.1 / 0.8 | 1.3 |

### Slowest frames: frame_times 1920x1080 shared depth+clip

150 frames, p50 4.5 ms, 0 over 100 ms. All times in ms. Composite, scale and swap are the CPU time to issue the work; the GPU's time shows up in readback (which includes the copy into a surface), in the GPU wait or, before the next request, in the release wait. Rest is the time in no other column.

| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render | Release wait | Dispatch | Composite | Readback | Scale | Swap / GPU wait | Rest |
| ---: | ---: | :--- | ---: | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 112 | 6.3 | moon | 1.6 / 2.5 | sun=0.1, moon=1.3 | sun=1.1, moon=2.4 | 0.0 | 0.4 | 0.1 | 0.0 | 0.0 | 0.1 / 0.5 | 1.1 |
| 101 | 6.0 | moon | 1.8 / 1.5 | sun=0.0, moon=0.0 | sun=1.2, moon=2.5 | 0.0 | 0.4 | 0.2 | 0.0 | 0.0 | 0.1 / 0.4 | 1.6 |
| 114 | 5.8 | moon | 1.8 / 1.2 | sun=0.2, moon=0.0 | sun=1.2, moon=2.3 | 0.0 | 0.4 | 0.1 | 0.0 | 0.0 | 0.1 / 1.1 | 1.1 |
| 138 | 5.6 | moon | 2.8 / 0.3 | sun=1.0, moon=0.2 | sun=1.4, moon=2.3 | 0.0 | 0.4 | 0.1 | 0.0 | 0.0 | 0.1 / 0.6 | 1.3 |
| 135 | 5.6 | moon | 1.5 / 1.8 | sun=0.2, moon=0.1 | sun=1.0, moon=2.9 | 0.0 | 0.4 | 0.1 | 0.0 | 0.0 | 0.0 / 0.5 | 1.1 |

## Earlier run (commit `2caa418`, inline depth)

> A second run with the same inline depth, at `23b8079` (clean tree), also passed 10/10 gates. Presented `p50`: `3.545 -> 8.035 ms` at `640x360` and `4.016 -> 76.876 ms` at `1920x1080`.
>
> Archived unchanged from the local Windows run `.\run-local-windows.bat -VerifyPhase3` on commit `2caa418` (clean tree).
>
> **Reading this run**
> - **All 10 gates pass** at the default and at the 90° doorway, with both worlds on the GPU. The two `INFO` rows are measurements without a limit.
> - **Occlusion is expensive at 1080p.** Depth still goes through the CPU. It adds `4.7 ms` to a frame at `640x360` (`p50 3.512 -> 8.198 ms`) and `72.0 ms` at `1920x1080` (`3.816 -> 75.815 ms`, about 13 frames per second). The shared GPU depth plane (`W3.1`) is meant to remove this copy.
> - **Exit clipping adds nothing measurable** on top of occlusion.
> - **The first crossing does not stall:** the first frame in Moon takes `18.2 ms` with occlusion and clipping. Shader caches of earlier runs may have been warm.
> - **Played by hand too:** the user confirmed by eye, on the same machine, that mouse look, walking through the 90° doorway forwards, backwards and looking up, and both presses of `Esc` are good, and that Sol's window has no minimize button. Transport and options of that session were not recorded.
> - **Not covered:** the clipping gates miss a clip plane up to about `0.3 m` (Godot) or `0.85 m` (Panda3D) too far back (ADR-024).

- **Provenance:** `[HW: NVIDIA GeForce RTX 3060 Ti/PCIe/SSE2, GL 4.6.0 NVIDIA 595.71]`
- **Commit:** `2caa418e657ed3cfc7a73c3ab25c040968d981085dbd3e0bb1f4702ac60d16ce (clean tree)`
- **Overall Result:** `PASS`
- **Transport:** `gpu`; picture gates at `640x360`
- **Renderer of sun:** `NVIDIA GeForce RTX 3060 Ti`
- **Renderer of moon:** `NVIDIA GeForce RTX 3060 Ti/PCIe/SSE2`

`INFO` rows are measurements without an exit criterion. They fail only if they could not be taken.

| Gate | Status | Key Metrics |
| :--- | :---: | :--- |
| Frames around the first crossing (shader caches of earlier runs may be warm) | **INFO** | occlusion+clip: into moon first frame 18.2 ms, worst of the next 30 18.2 ms (before: p50 8.2 ms), into sun first frame 9.8 ms, worst of the next 30 10.3 ms (before: p50 11.5 ms); off: into moon first frame 4.0 ms, worst of the next 30 5.1 ms (before: p50 4.3 ms), into sun first frame 2.5 ms, worst of the next 30 4.0 ms (before: p50 2.9 ms) |
| Occlusion outline, default doorway | **PASS** | views=10, hidden_pixels=508277, most_edge_pixels_off=2 |
| Exit clipping and sky, default doorway | **PASS** | views=12, wall_pixels_unclipped=759413, wall_pixels_clipped=0, sky_pixels=301606 |
| Walk forwards, backwards and diagonally, default doorway | **PASS** | frames=357, crossings=4, worst_picture_jump=0.8694, frames_redrawn=32, most_pixels_off_when_redrawn=1, pixels_changed_at_start=0, worst_changed_share=0.002695 |
| Window equals the surface output with occlusion and clipping, default doorway | **PASS** | window vs surface output: max diff=0/255 in 10 pictures, presented=120/120, readbacks=0; OpenGL window on NVIDIA GeForce RTX 3060 Ti/PCIe/SSE2, vsync requested off, swap interval 0 |
| Occlusion outline, 90-degree doorway | **PASS** | views=10, hidden_pixels=502241, most_edge_pixels_off=3 |
| Exit clipping and sky, 90-degree doorway | **PASS** | views=12, wall_pixels_unclipped=758744, wall_pixels_clipped=0, sky_pixels=380033 |
| Walk forwards, backwards and diagonally, 90-degree doorway | **PASS** | frames=357, crossings=4, worst_picture_jump=0.8675, frames_redrawn=32, most_pixels_off_when_redrawn=0, pixels_changed_at_start=0, worst_changed_share=0.002804 |
| Window equals the surface output with occlusion and clipping, 90-degree doorway | **PASS** | window vs surface output: max diff=0/255 in 10 pictures, presented=120/120, readbacks=0; OpenGL window on NVIDIA GeForce RTX 3060 Ti/PCIe/SSE2, vsync requested off, swap interval 0 |
| relay.py --check on protocol v0.1 | **PASS** | frames=78 |
| relay.py --check on v0.2 with occlusion and exit clipping, both doorways | **PASS** | frames={'default': 78, 'side': 78} |
| Frame times without and with depth and clipping | **INFO** | 640x360: off p50=3.512 ms (p95=4.274, max=5.6), occlusion p50=8.198 ms (p95=10.038, max=11.6), occlusion+clip p50=8.244 ms (p95=9.759, max=12.8); the inline depth plane costs +4.686 ms, 921600 bytes; 1920x1080: off p50=3.816 ms (p95=4.490, max=5.0), occlusion p50=75.815 ms (p95=89.521, max=102.4), occlusion+clip p50=77.104 ms (p95=90.400, max=97.2); the inline depth plane costs +71.999 ms, 8294400 bytes |

### Slowest frames: frame_times 640x360 off

150 frames, p50 3.5 ms, 0 over 100 ms. All times in ms. Composite, scale and swap are the CPU time to issue the work; the GPU's time shows up in readback (which includes the copy into a surface), in the GPU wait or, before the next request, in the release wait. Rest is the time in no other column.

| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render | Release wait | Dispatch | Composite | Readback | Scale | Swap / GPU wait | Rest |
| ---: | ---: | :--- | ---: | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 152 | 5.6 | moon | 1.1 / 1.0 | sun=0.0, moon=0.1 | sun=0.8, moon=1.8 | 0.0 | 0.2 | 0.1 | 0.0 | 0.0 | 0.0 / 2.4 | 0.7 |
| 122 | 5.0 | moon | 1.1 / 2.4 | sun=0.1, moon=1.4 | sun=0.7, moon=1.7 | 0.0 | 0.1 | 0.1 | 0.0 | 0.0 | 0.0 / 0.4 | 0.8 |
| 154 | 4.8 | moon | 1.5 / 1.6 | sun=0.0, moon=0.0 | sun=1.1, moon=2.6 | 0.0 | 0.2 | 0.1 | 0.0 | 0.0 | 0.0 / 0.5 | 0.9 |
| 156 | 4.7 | moon | 1.3 / 1.2 | sun=0.0, moon=0.0 | sun=0.9, moon=2.0 | 0.0 | 0.2 | 0.1 | 0.0 | 0.0 | 0.1 / 0.8 | 1.0 |
| 101 | 4.6 | moon | 2.4 / 0.5 | sun=1.1, moon=0.0 | sun=1.0, moon=2.3 | 0.0 | 0.2 | 0.1 | 0.0 | 0.0 | 0.0 / 0.4 | 0.9 |

### Slowest frames: frame_times 640x360 occlusion

150 frames, p50 8.2 ms, 0 over 100 ms. All times in ms. Composite, scale and swap are the CPU time to issue the work; the GPU's time shows up in readback (which includes the copy into a surface), in the GPU wait or, before the next request, in the release wait. Rest is the time in no other column.

| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render | Release wait | Dispatch | Composite | Readback | Scale | Swap / GPU wait | Rest |
| ---: | ---: | :--- | ---: | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 68 | 11.6 | sun | 2.6 / 3.2 | moon=1.6, sun=0.0 | sun=1.5, moon=0.6 | 0.0 | 0.2 | 0.3 | 0.0 | 0.0 | 0.1 / 1.0 | 4.3 |
| 69 | 11.3 | sun | 1.3 / 4.0 | moon=0.0, sun=0.0 | sun=2.0, moon=0.7 | 0.0 | 0.3 | 0.3 | 0.0 | 0.1 | 0.1 / 0.8 | 4.6 |
| 71 | 10.8 | sun | 1.4 / 3.8 | moon=0.0, sun=0.0 | sun=1.6, moon=0.7 | 0.0 | 0.2 | 0.3 | 0.0 | 0.0 | 0.0 / 0.5 | 4.5 |
| 70 | 10.6 | sun | 1.1 / 3.9 | moon=0.0, sun=0.0 | sun=1.6, moon=0.6 | 0.0 | 0.2 | 0.3 | 0.0 | 0.0 | 0.1 / 0.5 | 4.4 |
| 191 | 10.5 | sun | 3.4 / 1.7 | moon=0.0, sun=0.0 | sun=1.2, moon=2.4 | 0.0 | 0.2 | 0.3 | 0.0 | 0.0 | 0.1 / 0.5 | 4.2 |

### Slowest frames: frame_times 640x360 occlusion+clip

150 frames, p50 8.2 ms, 0 over 100 ms. All times in ms. Composite, scale and swap are the CPU time to issue the work; the GPU's time shows up in readback (which includes the copy into a surface), in the GPU wait or, before the next request, in the release wait. Rest is the time in no other column.

| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render | Release wait | Dispatch | Composite | Readback | Scale | Swap / GPU wait | Rest |
| ---: | ---: | :--- | ---: | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 66 | 12.8 | sun | 1.2 / 4.6 | moon=0.0, sun=0.1 | sun=1.8, moon=0.6 | 0.0 | 0.4 | 0.4 | 0.0 | 0.1 | 0.1 / 0.7 | 5.4 |
| 67 | 12.6 | sun | 1.4 / 4.9 | moon=0.0, sun=0.0 | sun=2.1, moon=0.8 | 0.0 | 0.6 | 0.3 | 0.0 | 0.0 | 0.1 / 0.7 | 4.5 |
| 63 | 10.3 | sun | 1.2 / 4.0 | moon=0.0, sun=0.0 | sun=1.5, moon=0.6 | 0.0 | 0.4 | 0.2 | 0.0 | 0.0 | 0.0 / 0.9 | 3.4 |
| 187 | 10.2 | moon | 4.6 / 0.1 | sun=0.0, moon=0.0 | sun=1.1, moon=2.6 | 0.0 | 0.5 | 0.2 | 0.0 | 0.0 | 0.0 / 0.6 | 4.1 |
| 186 | 10.2 | sun | 3.5 / 0.9 | moon=0.0, sun=0.0 | sun=1.2, moon=2.4 | 0.0 | 0.3 | 0.2 | 0.0 | 0.0 | 0.1 / 0.9 | 4.2 |

### Slowest frames: frame_times 1920x1080 off

150 frames, p50 3.8 ms, 0 over 100 ms. All times in ms. Composite, scale and swap are the CPU time to issue the work; the GPU's time shows up in readback (which includes the copy into a surface), in the GPU wait or, before the next request, in the release wait. Rest is the time in no other column.

| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render | Release wait | Dispatch | Composite | Readback | Scale | Swap / GPU wait | Rest |
| ---: | ---: | :--- | ---: | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 144 | 5.0 | moon | 1.6 / 1.1 | sun=0.0, moon=0.1 | sun=1.2, moon=2.2 | 0.0 | 0.2 | 0.1 | 0.0 | 0.0 | 0.1 / 0.9 | 1.1 |
| 159 | 4.8 | moon | 2.3 / 0.2 | sun=1.0, moon=0.1 | sun=0.9, moon=2.1 | 0.0 | 0.1 | 0.1 | 0.0 | 0.0 | 0.0 / 0.8 | 1.1 |
| 141 | 4.8 | moon | 1.2 / 1.2 | sun=0.0, moon=0.1 | sun=0.8, moon=1.9 | 0.0 | 0.2 | 0.1 | 0.0 | 0.3 | 0.1 / 0.7 | 1.0 |
| 195 | 4.7 | moon | 0.9 / 1.6 | sun=0.0, moon=0.0 | sun=0.6, moon=1.9 | 0.0 | 0.1 | 0.1 | 0.0 | 0.0 | 0.0 / 0.5 | 1.3 |
| 191 | 4.6 | moon | 0.9 / 2.1 | sun=0.0, moon=1.0 | sun=0.6, moon=1.6 | 0.0 | 0.1 | 0.1 | 0.0 | 0.0 | 0.0 / 0.4 | 1.0 |

### Slowest frames: frame_times 1920x1080 occlusion

150 frames, p50 75.8 ms, 2 over 100 ms. All times in ms. Composite, scale and swap are the CPU time to issue the work; the GPU's time shows up in readback (which includes the copy into a surface), in the GPU wait or, before the next request, in the release wait. Rest is the time in no other column.

| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render | Release wait | Dispatch | Composite | Readback | Scale | Swap / GPU wait | Rest |
| ---: | ---: | :--- | ---: | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 79 | 102.4 | sun | 32.0 / 33.1 | moon=30.8, sun=0.0 | sun=1.6, moon=0.5 | 0.0 | 0.2 | 1.1 | 0.0 | 0.0 | 0.1 / 0.6 | 35.3 |
| 67 | 102.2 | sun | 4.7 / 60.3 | moon=3.3, sun=0.0 | sun=1.3, moon=0.6 | 0.0 | 0.2 | 1.1 | 0.0 | 0.0 | 0.1 / 1.9 | 33.8 |
| 73 | 96.5 | sun | 30.0 / 33.8 | moon=28.7, sun=0.0 | sun=1.4, moon=0.6 | 0.0 | 0.2 | 1.4 | 0.0 | 0.0 | 0.1 / 0.7 | 30.2 |
| 83 | 93.1 | sun | 26.4 / 32.4 | moon=25.3, sun=0.0 | sun=1.4, moon=0.5 | 0.0 | 0.2 | 1.0 | 0.0 | 0.0 | 0.0 / 0.7 | 32.3 |
| 80 | 92.4 | sun | 30.6 / 29.9 | moon=29.1, sun=0.0 | sun=2.2, moon=0.7 | 0.0 | 0.2 | 1.1 | 0.0 | 0.0 | 0.1 / 2.0 | 28.6 |

### Slowest frames: frame_times 1920x1080 occlusion+clip

150 frames, p50 77.1 ms, 0 over 100 ms. All times in ms. Composite, scale and swap are the CPU time to issue the work; the GPU's time shows up in readback (which includes the copy into a surface), in the GPU wait or, before the next request, in the release wait. Rest is the time in no other column.

| Frame | End to end | Straggler | Host wait 1st / 2nd | Fence wait | Render | Release wait | Dispatch | Composite | Readback | Scale | Swap / GPU wait | Rest |
| ---: | ---: | :--- | ---: | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 70 | 97.2 | sun | 4.4 / 59.4 | moon=3.3, sun=0.0 | sun=1.3, moon=0.5 | 0.0 | 0.4 | 1.1 | 0.0 | 0.0 | 0.0 / 0.7 | 31.1 |
| 75 | 96.0 | sun | 4.5 / 51.2 | moon=3.3, sun=0.0 | sun=1.3, moon=0.5 | 0.0 | 0.4 | 1.0 | 0.0 | 0.0 | 0.1 / 6.7 | 32.1 |
| 80 | 93.1 | sun | 4.6 / 55.4 | moon=3.7, sun=0.0 | sun=1.5, moon=0.5 | 0.0 | 0.5 | 1.1 | 0.0 | 0.0 | 0.0 / 0.7 | 30.8 |
| 79 | 92.8 | sun | 16.9 / 38.1 | moon=15.7, sun=0.0 | sun=1.5, moon=0.5 | 0.0 | 0.4 | 1.3 | 0.0 | 0.0 | 0.0 / 4.8 | 31.2 |
| 178 | 92.8 | sun | 15.6 / 44.5 | moon=12.9, sun=0.0 | sun=0.9, moon=2.1 | 0.0 | 0.4 | 1.1 | 0.0 | 0.0 | 0.0 / 1.4 | 29.7 |
