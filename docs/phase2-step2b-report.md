# Relay Phase 2 Step 2B Hardware Verification Report

> Archived unchanged from the local Windows run `.\run-local-windows.bat -VerifyPhase2B` on commit `dce8c2f`. All 5 gates of that commit's runner passed with both peers `ACTIVE`.

> **What this run does not show (ADR-018).** The runner has since gained gates that have **not run on hardware yet**, so Step 2B needs one more run.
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
