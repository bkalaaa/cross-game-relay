# Relay Phase 2 Step 2A Hardware Verification Report

## Current run (extended runner, ADR-018)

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
