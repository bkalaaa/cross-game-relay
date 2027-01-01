# Relay Testing Environments (Windows & Linux)

Relay separates its testing environments into **Windows** and **Linux** so cross-platform engines (Godot, Panda3D, Unity) are verified on both operating systems while Windows-only engines and GPU/OS APIs (DXGI/D3D12 interop, Win32 Job Objects, Unreal/Windows-only games, Phase 5 moddable PC games) run exclusively in the Windows environment.

## Engine & Environment Matrix

| Engine / Suite | World / Role | Linux Environment (`test-linux.yml`) | Windows Environment (`test-windows.yml`) | Status |
| :--- | :--- | :---: | :---: | :--- |
| **Core Geometry & Protocol** | `test_geometry.py` | Active | Active | Runs on every push & PR |
| **Systematic Portal Verification** | `tests/test_portal_verification_unit.py` + `tests/verify_portals_live.py` | Active (unit + live `Xvfb`) | Active (unit) | Uploads `linux-portal-verification` (`portal_verification_sheet.png` + `verification_report.json`) |
| **Godot 4.8** | `Sol` (`sun/`) | Active (`Xvfb` + Mesa `llvmpipe`) | Active (Windows binary) | Runs on both OSes |
| **Panda3D 1.10** | `Lune` (`moon.py`) | Active (offscreen GL) | Active (offscreen GL) | Runs on both OSes |
| **Unity 6000.7** | `Vespera` (`adapters/unity/`) | Its C# without Unity | Its C# without Unity | CPU path verified locally on Windows `[HW: RTX 3060 Ti]`, [report](../docs/phase4a-unity-report.md); GPU path built, not run on hardware. CI never runs the player |
| **Every adapter with a manifest** | `tools/check_adapters.py` | Active (template, mock, Node.js test adapter, `Sol`, `Lune`) | Active (template, mock, Node.js test adapter) | Found by manifest; the reference worlds are left out on Windows CI, which has no OpenGL |
| **Win32 / DXGI / D3D12** | `tests/windows/` | Excluded (Windows-only) | Active (`windows-only-engines`) | Runs only on Windows |
| **Moddable PC Game / Windows-Only Engines** | Phase 5 (`adapters/windows_game/`) | Excluded (Windows-only) | Ready (`windows-only-engines`) | Runs only on Windows |

> **Hardware vs. Software Provenance:** GitHub-hosted CI runners execute under software rendering (`[SW]`) and validate **correctness**, not 1080p60 GPU performance. Authoritative `[HW: RTX 3060 Ti]` frame-time benchmarks run locally on Windows using `environments/windows/run-tests.ps1` (or via an optional self-hosted Windows GPU runner).

### Adding an adapter to CI

Put it in `adapters/<name>/adapter.json`. Nothing else changes: both workflows run `python tools/check_adapters.py`, which finds it and runs the conformance checks on the operating systems in its `platforms`. An adapter for Windows only runs in the `windows-only-engines` job and is skipped on Linux, and the other way round. `--list` shows what would run and why something would not. The optional `conformance` object in the manifest is explained in [`sdk/adapter_template/README.md`](../sdk/adapter_template/README.md). Adapters outside `adapters/` are listed under `conformance` in [`engines.json`](engines.json).

---

## Automated Portal & Render Verification Suite (CI)

Every push and PR executes the systematic verification suite so local machine runs can stay reserved for interactive demos:

- **Unit suite (`tests/test_portal_verification_unit.py`):** Runs on both Linux and Windows CI (`< 2 s` headless `unittest`), validating world color signatures, 2D zero-mean NCC parallax detection (rejecting static UV stickers, stuck cameras, and inverted X axes), live sim-delta checks, facade/trim accuracy, hidden-portal zero-leakage checks, `INV-06` backward crossing math, contact-sheet rendering, and mock `v0.2` `skip_render` byte reduction.
- **Live suite (`tests/verify_portals_live.py`):** Runs on Linux CI under `xvfb-run` + Mesa `llvmpipe` with `--require-v02` across three sequential sessions (Session A: `v0.1` CPU identity/parallax/sim-delta/facade+hidden/forward+backward crossing; Session B: 6-pose `v0.1` GPU vs CPU parity; Session C: `v0.2` argv token hygiene + `skip_hidden_render` 50% byte drop and resume sim tick).
- **CI artifacts (`linux-portal-verification`, 14-day retention, uploaded `if: always()`):**
  - `portal_verification_sheet.png` — 3x4 labeled visual contact sheet with `PASS`/`FAIL`/`SKIP` badges and `[HW/SW]` provenance banner.
  - `verification_report.json` — Structured test metrics, renderer provenance, resolution, git SHA, and elapsed time.
  - `frames/*.png` — Full-resolution captures for every pose.

---

## Running Locally

### Linux

```bash
bash environments/linux/setup.sh
bash environments/linux/run-tests.sh
```

### Windows (One-Command Local Test Environment — Recommended)

From Command Prompt or PowerShell in the repo root (requires 64-bit Python 3.12+):

```powershell
# Full setup (venv + requirements + Godot 4.8 win64) + all Windows tests + relay.py --check
.\run-local-windows.bat

# Launch the interactive playable demo
.\run-local-windows.bat -Play

# Use an already-installed Godot 4 executable
.\run-local-windows.bat -GodotPath "C:\Tools\Godot.exe"

# Re-run tests only (skip setup)
.\run-local-windows.bat -SkipSetup
```

Or run the underlying PowerShell scripts directly:

```powershell
.\environments\windows\setup.ps1
.\environments\windows\run-tests.ps1
```

---

## Unity

CI has no Unity and needs none. `tools/check_adapters.py` skips the player ("runs on windows only" on Linux, "not built" on Windows), and `tests/test_phase4a_unity.py` runs the adapter's C# under plain .NET with a software renderer in Unity's place, on both systems. Its round trips with Sol and Lune run on Linux only, and so does its GPU path over files in place of shared textures. The Windows workflow compiles the plugin for that path and tests it on Microsoft's software adapter WARP (`adapters/unity/native/build_plugin.ps1 -WarpTest`), `[SW]`.

The player is built and checked on a Windows PC with an Editor; see [`adapters/unity/README.md`](../adapters/unity/README.md):

```powershell
.\run-local-windows.bat -BuildUnity
.\run-local-windows.bat -VerifyUnity
```

Both workflows still have an optional job for Unity's own test runner. It starts only if the repository has the secret `UNITY_LICENSE`. Do not add that secret yet: the project has no tests for that runner, so the job would fail.
