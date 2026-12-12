#!/usr/bin/env python3
"""launchd entry point for the WhatsApp bridge (bridges/whatsapp).

Runs node as a child of the venv Python so it inherits Python's macOS
permission to read ~/Documents (a bare zsh/node job is blocked: exit 78).
Loads .env so the bridge gets WHATSAPP_BRIDGE_TOKEN.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
NODE = shutil.which("node") or str(Path.home() / ".local/share/node-v24.21.0-darwin-arm64/bin/node")


def load_env() -> dict[str, str]:
    env = dict(os.environ)
    for line in (BASE / ".env").read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, _, value = line.partition("=")
            env[key.strip()] = value.strip().strip('"').strip("'")
    return env


if __name__ == "__main__":
    sys.exit(subprocess.call([NODE, "bridge.js"], cwd=BASE / "bridges" / "whatsapp", env=load_env()))
