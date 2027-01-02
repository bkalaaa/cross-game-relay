# Relay Phase 4A Unity Hardware Report

This file holds three runs on the same PC, the newest first: all gates at `62bcedc`, the first run of the GPU path that passed, at `bbfc33e`, and the first run of Unity at `fdffaa0`, over the CPU path only.

## Walks, pictures and all three pairs, commit `62bcedc`

> Archived below the line, from the local Windows run `.\run-local-windows.bat -VerifyUnity` on commit `62bcedc` (clean tree); only the levels of its headings changed. The player was built from the same sources as the one in the run below (`b43bb658aedf`).
>
> **Reading this run**
> - **Walking through the doorway works in both directions with Unity**, with Sol and with Lune, and with Lune also while Vespera's doorway stands in a side wall: forwards, backwards and diagonally, four crossings each, and back to the start. At the doorway at most `0.28%` of the picture changes (limit `0.6%`). Of 32 frames drawn again in each walk, none differs in more than one pixel (limit 5).
> - **The picture checks of `-VerifyPhase3` pass for the same three layouts**, from both worlds: what hides the doorway, the clipped wall behind the exit (no pixel of it left), and the outlines within `1 px`. `most_edge_pixels_off` counts pixels at the edge of the test pillar, not a distance.
> - **Sol's pictures are equal on both transports too**, when it uses the renderer of its GPU path on both (6 views, mean difference `0.000`).
> - **`configs/pair_sol_lune.json` makes its round trip** with shared colour and depth, so all three pair files have passed.
> - **By hand:** the user also played both Unity pairs and reports that both look smooth. Nothing more was reported about what they look like.
> - **Not covered:** Linux, `-force-d3d12`, other versions of Unity and other graphics cards, a longer soak, and the walks and picture checks over the CPU transport and at `1920x1080`.

---

### Relay Unity verification [HW: NVIDIA GeForce RTX 3060 Ti, NVIDIA GeForce RTX 3060 Ti/PCIe/SSE2]

**Overall: PASS**

- Commit: 62bcedc3417574f571a101525367f74cf1404993713d3cac52975fc1295e2219 (clean tree)
- Build: Unity 6000.7.1f1, Mono2x, Direct3D11/Direct3D12; sources b43bb658aedf
- Engine: unity 6000.7.1f1
- Graphics API: Direct3D11 (Direct3D 11.0 [level 11.1])
- Renderer: NVIDIA GeForce RTX 3060 Ti
- Colour space Linear, batch mode True, threading SingleThreaded, readback AsyncGPUReadback
- GPU plugin: built in; GPU path offered
- Transport: CPU (RGB8 and depth over TCP), except in the gates of the GPU path and where a gate names it

| Gate | Result | Detail |
| :--- | :--- | :--- |
| Conformance, all checks | PASS | 17 checks passed and verified |
| Round trip with Sol, occlusion and exit clipping | PASS | PASS 78 paired frames, two crossings, persistent scores [3, 3]; Foreground occlusion: accepted depth frames {'sun': 44, 'vespera': 34}; Exit clipping: clipped frames requested {'sun': 18, 'vespera': 26} |
| Round trip with Lune, occlusion and exit clipping | PASS | PASS 78 paired frames, two crossings, persistent scores [3, 3]; Foreground occlusion: accepted depth frames {'moon': 44, 'vespera': 34}; Exit clipping: clipped frames requested {'moon': 18, 'vespera': 26} |
| Frame times with Sol | PASS | GPU compositor; 640x360: frame p50 7.02 ms, p99 14.11 ms; 1920x1080: frame p50 48.62 ms, p99 65.26 ms |
| GPU path: Round trip with Sol, occlusion and exit clipping | PASS | PASS 78 paired frames, two crossings, persistent scores [3, 3]; frames with shared colour and depth {'sun': {'shared': 44}, 'vespera': {'shared': 34}} |
| GPU path: Round trip with Lune, occlusion and exit clipping | PASS | PASS 78 paired frames, two crossings, persistent scores [3, 3]; frames with shared colour and depth {'moon': {'shared': 44}, 'vespera': {'shared': 34}} |
| GPU path: same pictures as the CPU path | PASS | 6 views, worst mean difference 0.000 of 255, worst p99 0.000 |
| GPU path: no late or torn frames, shared depth right | PASS | 640x360: judged_frames=34, most_depth_pixels_off=0, worst_near_depth_diff_mm=0, most_picture_pixels_off=0, pillar_pixels_right=1, pixels_off_if_a_frame_late=5.395e+04; 1920x1080: judged_frames=34, most_depth_pixels_off=0, worst_near_depth_diff_mm=0, most_picture_pixels_off=0, pillar_pixels_right=1, pixels_off_if_a_frame_late=4.857e+05 |
| GPU path: 3000 frames without leaks | PASS | host: handles +0 (626->626), private -12.4 MB (579.7->565.8), VRAM +0.0 MB (352.0->352.0); sun: handles +1 (625->626), private +0.0 MB (419.9->418.5), VRAM +0.0 MB (163.7->163.7); vespera: handles +0 (782->782), private +0.2 MB (318.5->318.7), VRAM +0.0 MB (30.9->30.9); presented=3000, readbacks=0, sun drew 3000 frames for 3000 requests, vespera drew 3000 frames for 3000 requests; max=6.0 ms, frames>100ms=0 |
| GPU path: Frame times with Sol | PASS | GPU compositor; 640x360: frame p50 3.09 ms, p99 4.78 ms; 1920x1080: frame p50 3.84 ms, p99 5.62 ms |
| GPU path: same pictures as the CPU path, with Sol | PASS | 6 views, worst mean difference 0.000 of 255, worst p99 0.000 |
| Round trip of Sol with Lune, occlusion and exit clipping | PASS | GPU transport; PASS 78 paired frames, two crossings, persistent scores [3, 3]; frames with shared colour and depth {'sun': {'shared': 44}, 'moon': {'shared': 34}} |
| Pictures with Sol: occlusion and exit clipping | PASS | GPU transport; occlusion: views=10, hidden_pixels=508071, most_edge_pixels_off=2; exit clipping: views=12, wall_pixels_unclipped=759422, wall_pixels_clipped=0, sky_pixels=337674 |
| Walk with Sol: forwards, backwards and diagonally | PASS | GPU transport; walk: frames=357, crossings=4, worst_picture_jump=0.899, frames_redrawn=32, most_pixels_off_when_redrawn=0, pixels_changed_at_start=0; seam: worst_changed_share=0.002695 |
| Pictures with Lune: occlusion and exit clipping | PASS | GPU transport; occlusion: views=10, hidden_pixels=495884, most_edge_pixels_off=2; exit clipping: views=12, wall_pixels_unclipped=759647, wall_pixels_clipped=0, sky_pixels=332492 |
| Walk with Lune: forwards, backwards and diagonally | PASS | GPU transport; walk: frames=357, crossings=4, worst_picture_jump=0.899, frames_redrawn=32, most_pixels_off_when_redrawn=0, pixels_changed_at_start=0; seam: worst_changed_share=0.00247 |
| Pictures with Lune, doorway in a side wall: occlusion and exit clipping | PASS | GPU transport; occlusion: views=10, hidden_pixels=501215, most_edge_pixels_off=3; exit clipping: views=12, wall_pixels_unclipped=759223, wall_pixels_clipped=0, sky_pixels=368163 |
| Walk with Lune, doorway in a side wall: forwards, backwards and diagonally | PASS | GPU transport; walk: frames=357, crossings=4, worst_picture_jump=0.8675, frames_redrawn=32, most_pixels_off_when_redrawn=1, pixels_changed_at_start=0; seam: worst_changed_share=0.002804 |

#### Frame times with Sol, CPU transport (ms, information only)

Host: GPU compositor, OpenGL window on NVIDIA GeForce RTX 3060 Ti/PCIe/SSE2, vsync requested off, swap interval 0. `frame` ends when the picture is in the window and the GPU is done.

| Size | Frames | What | p50 | p95 | p99 |
| :--- | ---: | :--- | ---: | ---: | ---: |
| 640x360 | 300 | frame | 7.02 | 8.82 | 14.11 |
| 640x360 | 300 | vespera render | 0.22 | 0.3 | 0.4 |
| 640x360 | 300 | vespera readback | 0.61 | 1.26 | 1.99 |
| 1920x1080 | 300 | frame | 48.62 | 61.66 | 65.26 |
| 1920x1080 | 300 | vespera render | 0.22 | 0.27 | 0.37 |
| 1920x1080 | 300 | vespera readback | 4.0 | 9.21 | 11.3 |

#### Frame times with Sol, GPU transport (ms, information only)

Host: GPU compositor, OpenGL window on NVIDIA GeForce RTX 3060 Ti/PCIe/SSE2, vsync requested off, swap interval 0. `frame` ends when the picture is in the window and the GPU is done.

| Size | Frames | What | p50 | p95 | p99 |
| :--- | ---: | :--- | ---: | ---: | ---: |
| 640x360 | 300 | frame | 3.09 | 4.05 | 4.78 |
| 640x360 | 300 | vespera render | 0.19 | 0.26 | 0.37 |
| 640x360 | 300 | vespera readback | 0.0 | 0.0 | 0.0 |
| 1920x1080 | 300 | frame | 3.84 | 5.02 | 5.62 |
| 1920x1080 | 300 | vespera render | 0.19 | 0.25 | 0.36 |
| 1920x1080 | 300 | vespera readback | 0.0 | 0.0 | 0.0 |

#### Resource growth: GPU path: 3000 frames without leaks

Limits: handles +16, private memory +64 MB, dedicated VRAM < +16 MB. Growth is judged by the highest later sample minus the first. Adapters are measured as whole process trees. If only the handle limit is exceeded, a second block of as many frames runs, and no process may gain more than the limit within it.

| Process | PIDs | Handles | Private memory | Dedicated VRAM |
| :--- | :--- | :--- | :--- | :--- |
| host | 80568 | +0 (626->626) | -12.4 MB (579.7->565.8) | +0.0 MB (352.0->352.0) |
| sun | 86824 | +1 (625->626) | +0.0 MB (419.9->418.5) | +0.0 MB (163.7->163.7) |
| vespera | 68756, 81020 | +0 (782->782) | +0.2 MB (318.5->318.7) | +0.0 MB (30.9->30.9) |

Handles / private memory in MB / dedicated VRAM in MB after each block of measured frames:

| Frame | host | sun | vespera |
| ---: | ---: | ---: | ---: |
| 0 | 626 / 579.7 / 352.0 | 625 / 419.9 / 163.7 | 782 / 318.5 / 30.9 |
| 300 | 626 / 567.3 / 352.0 | 626 / 419.9 / 163.7 | 782 / 318.5 / 30.9 |
| 600 | 626 / 567.1 / 352.0 | 626 / 419.8 / 163.7 | 782 / 318.6 / 30.9 |
| 900 | 626 / 563.2 / 352.0 | 626 / 419.8 / 163.7 | 782 / 318.6 / 30.9 |
| 1200 | 626 / 563.3 / 352.0 | 626 / 419.8 / 163.7 | 782 / 318.6 / 30.9 |
| 1500 | 626 / 565.3 / 352.0 | 626 / 418.5 / 163.7 | 782 / 318.6 / 30.9 |
| 1800 | 626 / 565.6 / 352.0 | 626 / 418.5 / 163.7 | 782 / 318.7 / 30.9 |
| 2100 | 626 / 564.9 / 352.0 | 626 / 418.5 / 163.7 | 782 / 318.7 / 30.9 |
| 2400 | 626 / 565.2 / 352.0 | 626 / 418.5 / 163.7 | 782 / 318.7 / 30.9 |
| 2700 | 626 / 565.2 / 352.0 | 626 / 418.5 / 163.7 | 782 / 318.7 / 30.9 |
| 3000 | 626 / 565.8 / 352.0 | 626 / 418.5 / 163.7 | 782 / 318.7 / 30.9 |

Handles by object type (diagnostic, never a reason to fail):

- host, change from frame 0 to 3000: none
  - frame 0: ALPC Port 9, Desktop 1, Directory 2, EtwRegistration 156, Event 134, File 34, IRTimer 4, IoCompletion 9, Job 1, Key 67, Mutant 55, Process 3, Section 35, Semaphore 69, Thread 29, Timer 7, TpWorkerFactory 2, WaitCompletionPacket 7, WindowStation 2
  - frame 3000: ALPC Port 9, Desktop 1, Directory 2, EtwRegistration 156, Event 134, File 34, IRTimer 4, IoCompletion 9, Job 1, Key 67, Mutant 55, Process 3, Section 35, Semaphore 69, Thread 29, Timer 7, TpWorkerFactory 2, WaitCompletionPacket 7, WindowStation 2
- sun, change from frame 0 to 3000: Event +1
  - frame 0: ALPC Port 18, Desktop 1, Directory 2, DxgkCompositionObject 1, DxgkSharedResource 3, DxgkSharedSyncObject 1, EtwRegistration 155, Event 165, File 29, IRTimer 8, IoCompletion 9, IoCompletionReserve 2, Key 38, Mutant 19, PowerRequest 1, Section 27, Semaphore 37, Thread 54, Timer 22, TpWorkerFactory 4, WaitCompletionPacket 27, WindowStation 2
  - frame 3000: ALPC Port 18, Desktop 1, Directory 2, DxgkCompositionObject 1, DxgkSharedResource 3, DxgkSharedSyncObject 1, EtwRegistration 155, Event 166, File 29, IRTimer 8, IoCompletion 9, IoCompletionReserve 2, Key 38, Mutant 19, PowerRequest 1, Section 27, Semaphore 37, Thread 54, Timer 22, TpWorkerFactory 4, WaitCompletionPacket 27, WindowStation 2
- vespera, change from frame 0 to 3000: none
  - frame 0: ALPC Port 10, Desktop 2, Directory 4, EtwRegistration 190, Event 180, File 27, IRTimer 14, IoCompletion 14, Key 30, Mutant 16, Process 2, Section 23, Semaphore 101, Thread 101, Timer 40, TpWorkerFactory 6, WaitCompletionPacket 18, WindowStation 4
  - frame 3000: ALPC Port 10, Desktop 2, Directory 4, EtwRegistration 190, Event 180, File 27, IRTimer 14, IoCompletion 14, Key 30, Mutant 16, Process 2, Section 23, Semaphore 101, Thread 101, Timer 40, TpWorkerFactory 6, WaitCompletionPacket 18, WindowStation 4

---

## GPU path, commit `bbfc33e`

> Archived below the line, from the local Windows run `.\run-local-windows.bat -VerifyUnity` on commit `bbfc33e` (clean tree); only the levels of its headings changed. The player was built with `-BuildUnity` at `fd37a01`, in 1.8 minutes together with the plugin. Its sources are the same in both commits, which the runner checks.
>
> **Reading this run**
> - **The GPU path works in Unity and with the NVIDIA driver.** Direct3D 11 opens the host's Direct3D 12 textures and fence. In the round trips with Sol and Lune every checked frame had shared colour and depth. The pictures equal those of the CPU path in 6 views with Lune, and with Sol none of 34 judged frames at each size was late or torn.
> - **Same host, other transport:** at `1920x1080` a frame with Sol takes `3.74` instead of `47.86 ms`, at `640x360` `3.03` instead of `6.99 ms` (`p50`, GPU compositor, occlusion and exit clipping on). That is the difference for both worlds together: Sol changes its transport too, and also its renderer (`gl_compatibility` on the CPU path, `forward_plus` with Direct3D 12 on the GPU path).
> - **No leaks:** over 3,000 frames Vespera gained `0.25 MB` of private memory, no handle and no video memory. So the `64 MB` limit of ADR-018 stays for Unity (ADR-029). A longer soak has not been run. The slowest frame took `5.9 ms`.
> - **From the console output** (the report does not hold these): `shared_depth` has 100% of the pillar right in 4 views, within `0.006 mm`, like the inline `depth_plane`.
> - **An earlier run at `fd37a01` ended with `FAIL`.** All GPU gates passed there too, with `3.26` and `3.76 ms` per frame. The conformance check `shared_depth` did not run because of a fault in Relay's own tool: it never told the handshake that the host takes shared textures. `bbfc33e` corrects the tool. Neither Unity nor the plugin changed.
> - **Not covered:** the cost of the wait for the render thread (this player reports `SingleThreaded`; it is not timed on its own), Linux, `-force-d3d12`, other versions of Unity and other graphics cards, walking backwards through a doorway and picture checks like those of `-VerifyPhase3` for the Unity pairs (see the run above), playing by hand, and anything judged by eye.

---

### Relay Unity verification [HW: NVIDIA GeForce RTX 3060 Ti, NVIDIA GeForce RTX 3060 Ti/PCIe/SSE2]

**Overall: PASS**

- Commit: bbfc33ec3059f03d7c05ab2e57659913624ceb47c064cd23ffd0641318d3bba6 (clean tree)
- Build: Unity 6000.7.1f1, Mono2x, Direct3D11/Direct3D12; sources b43bb658aedf
- Engine: unity 6000.7.1f1
- Graphics API: Direct3D11 (Direct3D 11.0 [level 11.1])
- Renderer: NVIDIA GeForce RTX 3060 Ti
- Colour space Linear, batch mode True, threading SingleThreaded, readback AsyncGPUReadback
- GPU plugin: built in; GPU path offered
- Transport: CPU (RGB8 and depth over TCP), except in the gates of the GPU path

| Gate | Result | Detail |
| :--- | :--- | :--- |
| Conformance, all checks | PASS | 17 checks passed and verified |
| Round trip with Sol, occlusion and exit clipping | PASS | PASS 78 paired frames, two crossings, persistent scores [3, 3]; Foreground occlusion: accepted depth frames {'sun': 44, 'vespera': 34}; Exit clipping: clipped frames requested {'sun': 18, 'vespera': 26} |
| Round trip with Lune, occlusion and exit clipping | PASS | PASS 78 paired frames, two crossings, persistent scores [3, 3]; Foreground occlusion: accepted depth frames {'moon': 44, 'vespera': 34}; Exit clipping: clipped frames requested {'moon': 18, 'vespera': 26} |
| Frame times with Sol | PASS | GPU compositor; 640x360: frame p50 6.99 ms, p99 14.27 ms; 1920x1080: frame p50 47.86 ms, p99 64.12 ms |
| GPU path: Round trip with Sol, occlusion and exit clipping | PASS | PASS 78 paired frames, two crossings, persistent scores [3, 3]; frames with shared colour and depth {'sun': {'shared': 44}, 'vespera': {'shared': 34}} |
| GPU path: Round trip with Lune, occlusion and exit clipping | PASS | PASS 78 paired frames, two crossings, persistent scores [3, 3]; frames with shared colour and depth {'moon': {'shared': 44}, 'vespera': {'shared': 34}} |
| GPU path: same pictures as the CPU path | PASS | 6 views, worst mean difference 0.000 of 255, worst p99 0.000 |
| GPU path: no late or torn frames, shared depth right | PASS | 640x360: judged_frames=34, most_depth_pixels_off=0, worst_near_depth_diff_mm=0, most_picture_pixels_off=0, pillar_pixels_right=1, pixels_off_if_a_frame_late=5.395e+04; 1920x1080: judged_frames=34, most_depth_pixels_off=0, worst_near_depth_diff_mm=0, most_picture_pixels_off=0, pillar_pixels_right=1, pixels_off_if_a_frame_late=4.857e+05 |
| GPU path: 3000 frames without leaks | PASS | host: handles +0 (626->626), private -13.3 MB (577.6->562.8), VRAM +0.0 MB (352.0->352.0); sun: handles +1 (625->626), private +0.0 MB (420.1->419.0), VRAM +0.0 MB (163.7->163.7); vespera: handles +0 (782->782), private +0.2 MB (318.3->318.6), VRAM +0.0 MB (30.9->30.9); presented=3000, readbacks=0, sun drew 3000 frames for 3000 requests, vespera drew 3000 frames for 3000 requests; max=5.9 ms, frames>100ms=0 |
| GPU path: Frame times with Sol | PASS | GPU compositor; 640x360: frame p50 3.03 ms, p99 4.31 ms; 1920x1080: frame p50 3.74 ms, p99 5.25 ms |

#### Frame times with Sol, CPU transport (ms, information only)

Host: GPU compositor, OpenGL window on NVIDIA GeForce RTX 3060 Ti/PCIe/SSE2, vsync requested off, swap interval 0. `frame` ends when the picture is in the window and the GPU is done.

| Size | Frames | What | p50 | p95 | p99 |
| :--- | ---: | :--- | ---: | ---: | ---: |
| 640x360 | 300 | frame | 6.99 | 9.25 | 14.27 |
| 640x360 | 300 | vespera render | 0.22 | 0.26 | 0.39 |
| 640x360 | 300 | vespera readback | 0.66 | 1.72 | 2.65 |
| 1920x1080 | 300 | frame | 47.86 | 60.87 | 64.12 |
| 1920x1080 | 300 | vespera render | 0.23 | 0.27 | 0.39 |
| 1920x1080 | 300 | vespera readback | 4.73 | 9.15 | 13.41 |

#### Frame times with Sol, GPU transport (ms, information only)

Host: GPU compositor, OpenGL window on NVIDIA GeForce RTX 3060 Ti/PCIe/SSE2, vsync requested off, swap interval 0. `frame` ends when the picture is in the window and the GPU is done.

| Size | Frames | What | p50 | p95 | p99 |
| :--- | ---: | :--- | ---: | ---: | ---: |
| 640x360 | 300 | frame | 3.03 | 3.68 | 4.31 |
| 640x360 | 300 | vespera render | 0.18 | 0.24 | 0.32 |
| 640x360 | 300 | vespera readback | 0.0 | 0.0 | 0.0 |
| 1920x1080 | 300 | frame | 3.74 | 4.9 | 5.25 |
| 1920x1080 | 300 | vespera render | 0.18 | 0.24 | 0.33 |
| 1920x1080 | 300 | vespera readback | 0.0 | 0.0 | 0.0 |

#### Resource growth: GPU path: 3000 frames without leaks

Limits: handles +16, private memory +64 MB, dedicated VRAM < +16 MB. Growth is judged by the highest later sample minus the first. Adapters are measured as whole process trees. If only the handle limit is exceeded, a second block of as many frames runs, and no process may gain more than the limit within it.

| Process | PIDs | Handles | Private memory | Dedicated VRAM |
| :--- | :--- | :--- | :--- | :--- |
| host | 81780 | +0 (626->626) | -13.3 MB (577.6->562.8) | +0.0 MB (352.0->352.0) |
| sun | 75688 | +1 (625->626) | +0.0 MB (420.1->419.0) | +0.0 MB (163.7->163.7) |
| vespera | 21796, 62336 | +0 (782->782) | +0.2 MB (318.3->318.6) | +0.0 MB (30.9->30.9) |

Handles / private memory in MB / dedicated VRAM in MB after each block of measured frames:

| Frame | host | sun | vespera |
| ---: | ---: | ---: | ---: |
| 0 | 626 / 577.6 / 352.0 | 625 / 420.1 / 163.7 | 782 / 318.3 / 30.9 |
| 300 | 626 / 564.3 / 352.0 | 626 / 420.1 / 163.7 | 782 / 318.6 / 30.9 |
| 600 | 626 / 564.2 / 352.0 | 626 / 420.0 / 163.7 | 782 / 318.6 / 30.9 |
| 900 | 626 / 560.3 / 352.0 | 626 / 420.0 / 163.7 | 782 / 318.6 / 30.9 |
| 1200 | 626 / 559.9 / 352.0 | 626 / 420.0 / 163.7 | 782 / 318.6 / 30.9 |
| 1500 | 626 / 562.5 / 352.0 | 626 / 419.0 / 163.7 | 782 / 318.6 / 30.9 |
| 1800 | 626 / 562.5 / 352.0 | 626 / 419.0 / 163.7 | 782 / 318.6 / 30.9 |
| 2100 | 626 / 562.5 / 352.0 | 626 / 419.0 / 163.7 | 782 / 318.6 / 30.9 |
| 2400 | 626 / 562.7 / 352.0 | 626 / 419.0 / 163.7 | 782 / 318.6 / 30.9 |
| 2700 | 626 / 562.7 / 352.0 | 626 / 419.0 / 163.7 | 782 / 318.6 / 30.9 |
| 3000 | 626 / 562.8 / 352.0 | 626 / 419.0 / 163.7 | 782 / 318.6 / 30.9 |

Handles by object type (diagnostic, never a reason to fail):

- host, change from frame 0 to 3000: none
  - frame 0: ALPC Port 9, Desktop 1, Directory 2, EtwRegistration 156, Event 134, File 34, IRTimer 4, IoCompletion 9, Job 1, Key 67, Mutant 55, Process 3, Section 35, Semaphore 69, Thread 29, Timer 7, TpWorkerFactory 2, WaitCompletionPacket 7, WindowStation 2
  - frame 3000: ALPC Port 9, Desktop 1, Directory 2, EtwRegistration 156, Event 134, File 34, IRTimer 4, IoCompletion 9, Job 1, Key 67, Mutant 55, Process 3, Section 35, Semaphore 69, Thread 29, Timer 7, TpWorkerFactory 2, WaitCompletionPacket 7, WindowStation 2
- sun, change from frame 0 to 3000: Event +1
  - frame 0: ALPC Port 18, Desktop 1, Directory 2, DxgkCompositionObject 1, DxgkSharedResource 3, DxgkSharedSyncObject 1, EtwRegistration 155, Event 165, File 29, IRTimer 8, IoCompletion 9, IoCompletionReserve 2, Key 38, Mutant 19, PowerRequest 1, Section 27, Semaphore 37, Thread 54, Timer 22, TpWorkerFactory 4, WaitCompletionPacket 27, WindowStation 2
  - frame 3000: ALPC Port 18, Desktop 1, Directory 2, DxgkCompositionObject 1, DxgkSharedResource 3, DxgkSharedSyncObject 1, EtwRegistration 155, Event 166, File 29, IRTimer 8, IoCompletion 9, IoCompletionReserve 2, Key 38, Mutant 19, PowerRequest 1, Section 27, Semaphore 37, Thread 54, Timer 22, TpWorkerFactory 4, WaitCompletionPacket 27, WindowStation 2
- vespera, change from frame 0 to 3000: none
  - frame 0: ALPC Port 10, Desktop 2, Directory 4, EtwRegistration 190, Event 180, File 27, IRTimer 14, IoCompletion 14, Key 30, Mutant 16, Process 2, Section 23, Semaphore 101, Thread 101, Timer 40, TpWorkerFactory 6, WaitCompletionPacket 18, WindowStation 4
  - frame 3000: ALPC Port 10, Desktop 2, Directory 4, EtwRegistration 190, Event 180, File 27, IRTimer 14, IoCompletion 14, Key 30, Mutant 16, Process 2, Section 23, Semaphore 101, Thread 101, Timer 40, TpWorkerFactory 6, WaitCompletionPacket 18, WindowStation 4

---

## First run, CPU path, commit `fdffaa0`

> Archived below the line, from the local Windows run `.\run-local-windows.bat -VerifyUnity` on commit `fdffaa0` (clean tree); only the levels of its headings changed. The player was built just before with `-BuildUnity` in 0.9 minutes.
>
> **Reading this run**
> - **Everything passes over the CPU path.** Unity needed no change to the host, Sol, Lune or protocol v1.0. The 17th conformance check, `shared_depth`, needs a GPU path, which Vespera did not have then.
> - **From the console output** (the report does not hold these): axis markers 100% right in 4 views; 100% of the pillar's depth right in 4 views, within `0.006 mm`; exit clipping right in 5 views; `+0.7 MB` of private memory per 150 frames; exit code 0 after `shutdown`, 2 after a refused token or version; exit `0.6 s` after a lost connection.
> - **The long frames say little about Unity.** `40.97 ms` and `351.33 ms` were measured with the CPU reference compositor, which most likely takes most of that time (this report does not time it). Phase 1 measured `38.7 ms` at `640x360` for Sol and Lune, also with the CPU compositor, `32.1 ms` of it in the compositor. Vespera itself submits its drawing in about `0.2 ms` (CPU time) and waits for the GPU and reads back in `3.77` and `6.11 ms` (`p50`).
> - **The runner has changed since.** It now measures with the GPU compositor, up to the picture in the window, so later frame times do not compare with these. The run above has frame times with the GPU compositor.
> - **Not covered:** the GPU path (not built at that time; see the run above), Linux, `-force-d3d12`, other versions of Unity, walking backwards through a doorway, picture checks like those of `-VerifyPhase3` for the Unity pairs, playing by hand, and anything judged by eye.

---

### Relay Unity verification [HW: NVIDIA GeForce RTX 3060 Ti, NVIDIA GeForce RTX 3060 Ti/PCIe/SSE2]

**Overall: PASS**

- Commit: fdffaa0c5dfe6e01813d49626c8af3f9371123baef559feb4b0a921039944fa5 (clean tree)
- Build: Unity 6000.7.1f1, Mono2x, Direct3D11/Direct3D12; sources 022be34a6d7f
- Engine: unity 6000.7.1f1
- Graphics API: Direct3D11 (Direct3D 11.0 [level 11.1])
- Renderer: NVIDIA GeForce RTX 3060 Ti
- Colour space Linear, batch mode True, threading SingleThreaded, readback AsyncGPUReadback
- Transport: CPU (RGB8 over TCP), depth over TCP

| Gate | Result | Detail |
| :--- | :--- | :--- |
| Conformance, all checks | PASS | 16 checks passed and verified; not run: shared_depth |
| Round trip with Sol, occlusion and exit clipping | PASS | PASS 78 paired frames, two crossings, persistent scores [3, 3]; Foreground occlusion: accepted depth frames {'sun': 44, 'vespera': 34}; Exit clipping: clipped frames requested {'sun': 18, 'vespera': 26} |
| Round trip with Lune, occlusion and exit clipping | PASS | PASS 78 paired frames, two crossings, persistent scores [3, 3]; Foreground occlusion: accepted depth frames {'moon': 44, 'vespera': 34}; Exit clipping: clipped frames requested {'moon': 18, 'vespera': 26} |
| Frame times with Sol | PASS | 640x360: frame p50 40.97 ms, p99 48.24 ms; 1920x1080: frame p50 351.33 ms, p99 400.08 ms |

#### Frame times with Sol (ms, information only)

| Size | Frames | What | p50 | p95 | p99 |
| :--- | ---: | :--- | ---: | ---: | ---: |
| 640x360 | 300 | frame | 40.97 | 45.96 | 48.24 |
| 640x360 | 300 | vespera render | 0.23 | 0.28 | 0.38 |
| 640x360 | 300 | vespera readback | 3.77 | 7.12 | 10.68 |
| 1920x1080 | 300 | frame | 351.33 | 391.99 | 400.08 |
| 1920x1080 | 300 | vespera render | 0.24 | 0.34 | 0.45 |
| 1920x1080 | 300 | vespera readback | 6.11 | 13.56 | 16.85 |
