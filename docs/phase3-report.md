# Relay Phase 3 Hardware Verification Report

## Current run (commit `2caa418`)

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
