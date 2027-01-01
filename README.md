# Relay — Universal Cross-Game Portal Runtime

A reusable portal runtime connecting separately running game engines. Walk up to a doorway, see the other world from the correct perspective, cross without a loading screen, then turn around and see the original world still running.

## Current Prototype (v0.1)

- **Sol** (`sun/`) runs in **Godot 4**
- **Lune** (`moon.py`) runs in **Panda3D**
- **Relay Host** (`relay.py`) owns player locomotion, portal traversal, input, and CPU RGB compositing

## Quick Start

### Windows — One-Command Local Test Environment (Recommended)

Requires 64-bit **Python 3.12+** and Git. Automatically creates `.venv`, installs dependencies, downloads Godot 4.8-stable (win64) into `.tools\windows\`, reports your local GPU (`[HW]` vs `[SW]`), and runs the full Windows test suite (geometry tests, Windows-only Win32 checks, and the 78-frame Godot + Panda3D end-to-end check):

```powershell
git clone https://github.com/bkalaaa/universal-cross-game-portal-runtime.git
cd universal-cross-game-portal-runtime

# Run full local Windows setup + tests (bypasses PowerShell execution policy)
.\run-local-windows.bat

# Or launch the playable interactive demo directly
.\run-local-windows.bat -Play

# Play with shared GPU textures and direct GPU present (run -BuildGdext once first)
.\run-local-windows.bat -Play -Transport gpu

# Or use an existing local Godot 4 binary
.\run-local-windows.bat -GodotPath "C:\Tools\Godot.exe"
```

### Windows — Manual Setup (PowerShell)

```powershell
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe relay.py --godot "C:\Tools\Godot.exe"
```

### Linux

```bash
bash environments/linux/setup.sh
bash environments/linux/run-tests.sh
```

### Display path

`--present auto` (default) shows the picture straight from the GPU when the GPU compositor is used, and otherwise uses the CPU display path. `--present gpu` fails instead of falling back; `--present cpu` always uses the CPU path. With `--compositor auto`, Relay also switches to the CPU compositor and display path, with a message, if the GPU compositor fails in the window.

```bash
python relay.py --protocol v0.2 --transport auto --compositor gpu
```

### Controls

- `W A S D` — Move / strafe
- `Left / Right Arrow` or `Left Mouse Drag` — Turn
- `R` — Recenter without resetting score
- `Esc` — Exit

## Tests

```bash
python test_geometry.py
python relay.py --check
```

## Documentation & Agent Guardrails

- [Original Handoff (v0.1)](docs/handoff-v0.1.md)
- [Detailed Roadmap](ROADMAP.md)
- [Visual System Design](docs/SYSTEM_DESIGN.md)
- [Agent System Design Specification](docs/SYSTEM_DESIGN_AGENTS.md)
- [Testing Environments (Windows & Linux)](environments/README.md)
- [Always-On Agent Rules](AGENTS.md) & [End-of-Task Roadmap Sync Skill](.agents/skills/roadmap-sync/SKILL.md)
