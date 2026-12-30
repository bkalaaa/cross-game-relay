# Relay Testing Environments (Windows & Linux)

Relay separates its testing environments into **Windows** and **Linux** so cross-platform engines (Godot, Panda3D, Unity) are verified on both operating systems while Windows-only engines and GPU/OS APIs (DXGI/D3D12 interop, Win32 Job Objects, Unreal/Windows-only games, Phase 5 moddable PC games) run exclusively in the Windows environment.

## Engine & Environment Matrix

| Engine / Suite | World / Role | Linux Environment (`test-linux.yml`) | Windows Environment (`test-windows.yml`) | Status |
| :--- | :--- | :---: | :---: | :--- |
| **Core Geometry & Protocol** | `test_geometry.py` | Active | Active | Runs on every push & PR |
| **Godot 4.8** | `Sol` (`sun/`) | Active (`Xvfb` + Mesa `llvmpipe`) | Active (Windows binary) | Runs on both OSes |
| **Panda3D 1.10** | `Lune` (`moon.py`) | Active (offscreen GL) | Active (offscreen GL) | Runs on both OSes |
| **Unity** | `Vespera` (`adapters/unity/`) | Ready (Linux runner) | Ready (Windows runner) | Auto-activates when `adapters/unity/` + `UNITY_LICENSE` exist |
| **Win32 / DXGI / D3D12** | `tests/windows/` | Excluded (Windows-only) | Active (`windows-only-engines`) | Runs only on Windows |
| **Moddable PC Game / Windows-Only Engines** | Phase 5 (`adapters/windows_game/`) | Excluded (Windows-only) | Ready (`windows-only-engines`) | Runs only on Windows |

> **Hardware vs. Software Provenance:** GitHub-hosted CI runners execute under software rendering (`[SW]`) and validate **correctness**, not 1080p60 GPU performance. Authoritative `[HW: RTX 3060 Ti]` frame-time benchmarks run locally on Windows using `environments/windows/run-tests.ps1` (or via an optional self-hosted Windows GPU runner).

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

## Enabling Unity on Both Windows and Linux CI (Phase 4)

Both `.github/workflows/test-linux.yml` and `.github/workflows/test-windows.yml` include a dedicated Unity test job that automatically activates once:
1. The Unity adapter project exists at `adapters/unity/ProjectSettings/ProjectVersion.txt`, and
2. Repository secrets `UNITY_LICENSE` (or `UNITY_EMAIL`, `UNITY_PASSWORD`, and `UNITY_SERIAL`) are configured in GitHub Settings → Secrets and variables → Actions.

Until then, the Unity jobs report a clean skipped status so pushes and PRs stay green while you build Phases 1–3.
