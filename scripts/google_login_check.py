#!/usr/bin/env python3
"""Texts the owner before the Google login expires.

Since 13 Nov 2026 the Google app is "In production", so the login no longer
expires every 7 days. Runs daily (launchd) and only texts if Google has
actually revoked the login (invalid_grant). At most one text per day.
"""
import json
import sys
from datetime import date
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
sys.path.insert(0, str(BASE / "servers"))

from lib import owner  # noqa: E402
from lib.guard import audit  # noqa: E402
from watcher.imessage_watcher import _fallback_send  # noqa: E402

import google_server  # noqa: E402

STATE_FILE = BASE / "scripts" / "google_login_check_state.json"
HOW = "Open Claude Code and say \"redo the Jarvis Google login\" - it takes one click in the browser."


def main() -> None:
    state = json.loads(STATE_FILE.read_text()) if STATE_FILE.exists() else {}
    if state.get("last_sent") == date.today().isoformat():
        return
    msg = None
    try:
        google_server._creds()  # refreshes if needed; raises once Google has revoked it
    except Exception as exc:  # noqa: BLE001
        if "invalid_grant" not in str(exc):
            audit("google_login_check_error", error=str(exc)[:200])
            return
        msg = f"Jarvis's Google login has expired, so Gmail and Calendar are off. {HOW}"
    if msg:
        _fallback_send(owner.IMESSAGE, msg)
        audit("google_login_reminder", text=msg[:100])
        state["last_sent"] = date.today().isoformat()
    STATE_FILE.write_text(json.dumps(state))


if __name__ == "__main__":
    main()
