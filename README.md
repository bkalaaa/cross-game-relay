# Relay — Universal Cross-Game Portal Runtime

A reusable portal runtime connecting separately running game engines. Walk up to a doorway, see the other world from the correct perspective, cross without a loading screen, then turn around and see the original world still running.

## Current Prototype (v0.1)

- **Sol** (`sun/`) runs in **Godot 4**
- **Lune** (`moon.py`) runs in **Panda3D**
- **Relay Host** (`relay.py`) owns player locomotion, portal traversal, input, and CPU RGB compositing

## Quick Start

### Windows (PowerShell)

```powershell
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe relay.py --godot "C:\Tools\Godot.exe"
```

### Linux

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python relay.py --godot godot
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

## Documentation

- [Original Handoff (v0.1)](docs/handoff-v0.1.md)
- [Detailed Roadmap](ROADMAP.md)
- [Visual System Design](docs/SYSTEM_DESIGN.md)
- [Agent System Design Specification](docs/SYSTEM_DESIGN_AGENTS.md)
- [Testing Environments (Windows & Linux)](environments/README.md)
