# Relay Phase 4A Unity Hardware Report

> Archived unchanged, below the line, from the local Windows run `.\run-local-windows.bat -VerifyUnity` on commit `fdffaa0` (clean tree). The player was built just before with `-BuildUnity` in 0.9 minutes.
>
> **Reading this run**
> - **Everything passes over the CPU path.** Unity needed no change to the host, Sol, Lune or protocol v1.0. The 17th conformance check, `shared_depth`, needs a GPU path, which Vespera does not have.
> - **From the console output** (the report does not hold these): axis markers 100% right in 4 views; 100% of the pillar's depth right in 4 views, within `0.006 mm`; exit clipping right in 5 views; `+0.7 MB` of private memory per 150 frames; exit code 0 after `shutdown`, 2 after a refused token or version; exit `0.6 s` after a lost connection.
> - **The long frames say little about Unity.** `40.97 ms` and `351.33 ms` were measured with the CPU reference compositor, which most likely takes most of that time (this report does not time it). Phase 1 measured `38.7 ms` at `640x360` for Sol and Lune, also with the CPU compositor, `32.1 ms` of it in the compositor. Vespera itself submits its drawing in about `0.2 ms` (CPU time) and waits for the GPU and reads back in `3.77` and `6.11 ms` (`p50`).
> - **The runner has changed since.** It now measures with the GPU compositor, up to the picture in the window, so later frame times do not compare with these. Frame times with the GPU compositor have **not been measured on hardware yet**.
> - **Not covered:** the GPU path (not built), Linux, `-force-d3d12`, other versions of Unity, walking backwards through a doorway, picture checks like those of `-VerifyPhase3` for the Unity pairs, playing by hand, and anything judged by eye.

---

# Relay Unity verification [HW: NVIDIA GeForce RTX 3060 Ti, NVIDIA GeForce RTX 3060 Ti/PCIe/SSE2]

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

## Frame times with Sol (ms, information only)

| Size | Frames | What | p50 | p95 | p99 |
| :--- | ---: | :--- | ---: | ---: | ---: |
| 640x360 | 300 | frame | 40.97 | 45.96 | 48.24 |
| 640x360 | 300 | vespera render | 0.23 | 0.28 | 0.38 |
| 640x360 | 300 | vespera readback | 3.77 | 7.12 | 10.68 |
| 1920x1080 | 300 | frame | 351.33 | 391.99 | 400.08 |
| 1920x1080 | 300 | vespera render | 0.24 | 0.34 | 0.45 |
| 1920x1080 | 300 | vespera readback | 6.11 | 13.56 | 16.85 |
