#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
GODOT_VERSION="${GODOT_VERSION:-4.8-stable}"
TOOLS_DIR="${TOOLS_DIR:-$ROOT_DIR/.tools/linux}"
GODOT_ZIP="Godot_v${GODOT_VERSION}_linux.x86_64.zip"
GODOT_BIN="$TOOLS_DIR/Godot_v${GODOT_VERSION}_linux.x86_64"

echo "[linux-env] Setting up Relay Linux testing environment in $ROOT_DIR"
mkdir -p "$TOOLS_DIR"

if [ ! -d "$ROOT_DIR/.venv" ]; then
  python3 -m venv "$ROOT_DIR/.venv"
fi

"$ROOT_DIR/.venv/bin/python" -m pip install --upgrade pip -q
"$ROOT_DIR/.venv/bin/python" -m pip install -r "$ROOT_DIR/requirements.txt" -q

if [ ! -x "$GODOT_BIN" ]; then
  echo "[linux-env] Downloading Godot ${GODOT_VERSION} (Linux x86_64)..."
  curl -fsSL -o "$TOOLS_DIR/$GODOT_ZIP" \
    "https://github.com/godotengine/godot/releases/download/${GODOT_VERSION}/${GODOT_ZIP}"
  unzip -oq "$TOOLS_DIR/$GODOT_ZIP" -d "$TOOLS_DIR"
  chmod +x "$GODOT_BIN"
  rm -f "$TOOLS_DIR/$GODOT_ZIP"
fi

echo "[linux-env] Ready. Godot binary: $GODOT_BIN"
