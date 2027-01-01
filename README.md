# Relay — Universal Cross-Game Portal Runtime

A reusable portal runtime connecting separately running game engines. Walk up to a doorway, see the other world from the correct perspective, cross without a loading screen, then turn around and see the original world still running.

## Current Prototype (v0.1)

- **Sol** (`sun/`) runs in **Godot 4**
- **Lune** (`moon.py`) runs in **Panda3D**
- **Relay Host** (`relay.py`) owns player locomotion, portal traversal, input, and compositing (on the GPU, with a CPU reference)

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

When you play, Relay puts the picture together on the GPU and shows it straight from there. If that does not work on your computer, it uses the CPU instead and says why. You need no option for this (`--compositor auto` and `--present auto` are the defaults).

- `--compositor cpu` always uses the CPU. That is the slower reference that the GPU picture is checked against. `--compositor gpu` fails instead of falling back to it.
- `--present cpu` shows the picture through the CPU display path. `--present gpu` fails instead of falling back to it.
- `--transport gpu` also shares the worlds' pictures on the GPU, and needs the GPU compositor.

`--check`, `--bench` and `--barcode-sweep` still use the CPU compositor unless you give `--compositor` or `--transport gpu`, so their results stay comparable with earlier runs.

### Controls

- `W A S D` — Move / strafe
- `Arrow keys` — Look around. Looking up and down needs protocol `v0.2` or newer, the default when you play
- `Left click` — Look around with the mouse; the cursor disappears
- `R` — Recenter without resetting score
- `Esc` — Free the mouse. If it is already free: exit

Switching to another window also frees the mouse. You can look up and down by at most 80°, and walking speed does not depend on it.

### Foreground occlusion (on by default)

```bash
python relay.py --scene-variant foreground_pillar
python relay.py --no-occlusion
```

Objects in front of the doorway hide it: the worlds' own columns and crystals, and the test pillar that `--scene-variant foreground_pillar` adds. This needs protocol `v0.2` or newer. `--protocol v0.1` still works, without occlusion.

**Occlusion costs frame time.** Without a GPU transport, the world you stand in sends its depth through the CPU: `width × height × 4` bytes per frame (`8.3 MB` at 1080p), and the GPU has to wait for the copy. With `--transport gpu` both worlds share their depth on the GPU instead, and nothing is copied back. Measured with `--transport gpu` on an RTX 3060 Ti, shared depth makes a frame about `0.3 ms` longer, at the default `640x360` and at 1080p; depth through the CPU makes it about `1 ms` and `13 ms` longer. Sun needs its extension rebuilt for it (`.\run-local-windows.bat -BuildGdext`); with an older build it says so and sends its depth as before. If the game runs too slowly, turn occlusion off with `--no-occlusion` (`.\run-local-windows.bat -Play -NoOcclusion`).

`--check`, `--bench` and `--barcode-sweep` do not change their defaults: protocol `v0.1`, occlusion off. That keeps results comparable with earlier runs. Add `--protocol v0.2 --occlusion` to include it. Every run says whether occlusion is on, and the benchmark and barcode files record it.

### Exit clipping (optional)

```bash
python relay.py --exit-clip --scene-variant exit_wall
```

`--exit-clip` hides whatever stands behind the exit doorway in the world you look into. `--scene-variant exit_wall` puts a magenta wall there to try it with: without `--exit-clip` it blocks the view. It works together with occlusion: `--exit-clip --scene-variant foreground_pillar+exit_wall`.

### Another pair of worlds (optional)

```bash
python relay.py --config tests/pair_template_mock.json
python relay.py --config configs/pair_sol_lune.json
```

`--config` runs the two worlds and the doorway of a portal graph file instead of `adapters.json`, so any two adapters can be paired without changing Relay. The doorway can have any place, height and turn inside the room that the player walks in. That room reaches from `-3` to `3 m` in `x` and from `0` to `11 m` in `z` unless the file sets `bounds` for the world. [`sdk/adapter_template/README.md`](sdk/adapter_template/README.md) explains the file and how to write an adapter. The first example joins two small test scenes, the second is the default pair. With `--check`, `--bench` or `--barcode-sweep`, add `--protocol v1.0`.

A graph file names worlds by the `id` of their adapter: `sun` is Sol and `moon` is Lune, and a new game has the `id` from its `adapter.json`. Relay finds them in `adapters/<name>/` next to the graph file or in this repository, so a new game needs a folder there and no other change. If its command has a placeholder such as `{game}`, give the value with `--var game=PATH`. [`docs/protocol-v1.0.md`](docs/protocol-v1.0.md) describes everything that an adapter sends and receives.

### A Unity world (optional, Windows)

`adapters/unity/` is a third world, Vespera, made with Unity. It needs an installed Unity Editor. It passes its checks with Unity 6000.7 on an RTX 3060 Ti, with its pictures sent through the CPU ([report](docs/phase4a-unity-report.md)). Shared GPU textures (`--transport gpu`) are built too, but nobody has run them on a graphics card yet:

```powershell
.\run-local-windows.bat -BuildUnity
.\run-local-windows.bat -VerifyUnity
```

After that you can walk between it and Sol, or Lune with `pair_lune_vespera.json`:

```powershell
.venv\Scripts\python.exe relay.py --godot .tools\windows\Godot_v4.8-stable_win64.exe --config configs\pair_sol_vespera.json
```

[`adapters/unity/README.md`](adapters/unity/README.md) has the details.

### A doorway in a side wall (optional)

```bash
python relay.py --config configs/doorway_90.json
```

Sol's doorway stands in the right-hand wall and leads to one in Lune that faces another way: walk towards `+X` and you come out towards `+Z`. Add `--exit-clip` to clip there too.

## Tests

```bash
python test_geometry.py
python relay.py --check
```

On a Windows PC with an NVIDIA GPU, `.\run-local-windows.bat -VerifyPhase3` checks occlusion, the shared depth plane, exit clipping, both doorways and frame times on the GPU path in a few minutes. It prints one line per check and writes `report.md` to `%TEMP%\relay-phase3`.

## Documentation & Agent Guardrails

- [Write an adapter for your game or engine](sdk/adapter_template/README.md)
- [Adapter Protocol 1.0](docs/protocol-v1.0.md)
- [Original Handoff (v0.1)](docs/handoff-v0.1.md)
- [Detailed Roadmap](ROADMAP.md)
- [Visual System Design](docs/SYSTEM_DESIGN.md)
- [Agent System Design Specification](docs/SYSTEM_DESIGN_AGENTS.md)
- [Testing Environments (Windows & Linux)](environments/README.md)
- [Always-On Agent Rules](AGENTS.md) & [End-of-Task Roadmap Sync Skill](.agents/skills/roadmap-sync/SKILL.md)
