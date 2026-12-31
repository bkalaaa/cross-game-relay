# Relay Phase 2 Step 2A Hardware Verification Report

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

## Key Takeaway

Step 2A (Panda3D `moon` zero-copy `gpu_win32_nt` + `d3d12_fence` + host `GpuShaderCompositor` mixed-transport composition) is **hardware-verified complete** on the target RTX 3060 Ti:
- End-to-end median frame time dropped from **`38.707 ms`** (~25.8 FPS) to **`8.163 ms`** (~122.5 FPS, **4.74x faster**, well below the `16.67 ms` 60 Hz budget) with `0.000 ms` Panda3D CPU readback — even while `sun` (Godot 4.8) is still on `cpu_rgb8_tcp`.
- Zero visual drift (`SSIM = 0.99995`), zero tearing/stale frames across 1,000 barcode checks, zero NT handle leaks across 10,000 zero-copy frames, and `33.59 ms` bounded watchdog recovery on mid-frame `TerminateProcess` with zero TDRs.
- **Only remaining Phase 2 gate:** Step 2B (`sun` / Godot 4.8 `forward_plus` C++ GDExtension `.dll` for zero-copy Win32 NT handle export).
