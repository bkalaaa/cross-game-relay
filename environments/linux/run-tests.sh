#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
GODOT_VERSION="${GODOT_VERSION:-4.8-stable}"
TOOLS_DIR="${TOOLS_DIR:-$ROOT_DIR/.tools/linux}"
GODOT_BIN="${GODOT:-$TOOLS_DIR/Godot_v${GODOT_VERSION}_linux.x86_64}"
PYTHON_BIN="${PYTHON:-$ROOT_DIR/.venv/bin/python}"
ARTIFACT_DIR="${ARTIFACT_DIR:-$ROOT_DIR/ci-artifacts/linux}"

mkdir -p "$ARTIFACT_DIR"

echo "=== [Linux Env] 1/3: Geometry & Portal Verification Unit Tests ==="
"$PYTHON_BIN" "$ROOT_DIR/test_geometry.py" -v
(cd "$ROOT_DIR" && "$PYTHON_BIN" -m unittest tests/test_portal_verification_unit.py -v)

echo "=== [Linux Env] 2/3: Live Systematic Portal & Render Verification (Godot + Panda3D) ==="
if [ ! -x "$GODOT_BIN" ]; then
  echo "ERROR: Godot binary not found at $GODOT_BIN. Run environments/linux/setup.sh first." >&2
  exit 1
fi

export SDL_AUDIODRIVER="${SDL_AUDIODRIVER:-dummy}"
export LIBGL_ALWAYS_SOFTWARE="${LIBGL_ALWAYS_SOFTWARE:-1}"

if command -v xvfb-run >/dev/null 2>&1 && [ -z "${DISPLAY:-}" ]; then
  xvfb-run -a -s "-screen 0 1280x720x24 -noreset" \
    "$PYTHON_BIN" "$ROOT_DIR/tests/verify_portals_live.py" --godot "$GODOT_BIN" --out-dir "$ARTIFACT_DIR/verify" --require-v02
else
  "$PYTHON_BIN" "$ROOT_DIR/tests/verify_portals_live.py" --godot "$GODOT_BIN" --out-dir "$ARTIFACT_DIR/verify" --require-v02
fi

echo "=== [Linux Env] 3/3: End-to-End Integration Check (Godot + Panda3D) ==="
if command -v xvfb-run >/dev/null 2>&1 && [ -z "${DISPLAY:-}" ]; then
  (cd "$ARTIFACT_DIR" && xvfb-run -a -s "-screen 0 1280x720x24 -noreset" "$PYTHON_BIN" "$ROOT_DIR/relay.py" --godot "$GODOT_BIN" --check)
else
  (cd "$ARTIFACT_DIR" && "$PYTHON_BIN" "$ROOT_DIR/relay.py" --godot "$GODOT_BIN" --check)
fi

echo "=== [Linux Env] PASS (artifacts in $ARTIFACT_DIR) ==="
