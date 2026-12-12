#!/usr/bin/env python3
"""Pre-meeting nudge: texts the owner ~10 min before each Google Calendar event.

Runs every 5 min via the com.personalagent.jarvis.meetingnudge LaunchAgent.
Google Calendar only - the Mac Calendar isn't used, and scripting Calendar.app
from here relaunched it every run. Deliberately pure Python, no LLM call - fast, free, and
simple enough to be reliable running this often. Tracks already-notified
event uids in nudge_state.json so nobody gets double-texted for one event.
"""
from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
from lib.guard import audit  # noqa: E402
from lib import owner  # noqa: E402

STATE_FILE = BASE / "scripts" / "nudge_state.json"
NUDGE_LEAD_MINUTES = 10
REPLY_TO = owner.IMESSAGE

_SEND_SCRIPT = """
on run {targetBuddy, targetMessage}
  tell application "Messages"
    set svc to 1st account whose service type = iMessage
    try
      set theBuddy to participant targetBuddy of svc
      send targetMessage to theBuddy
    on error
      send targetMessage to buddy targetBuddy of svc
    end try
  end tell
end run
"""


def _send(text: str) -> None:
    subprocess.run(["osascript", "-e", _SEND_SCRIPT, REPLY_TO, text], capture_output=True, text=True, timeout=30)


def _google_events(now, window_end) -> list[tuple[str, str]]:
    """The owner's real schedule (classes etc.) lives in Google Calendar."""
    try:
        sys.path.insert(0, str(BASE / "servers"))
        import google_server
        return [(e["id"], e["summary"]) for e in google_server.events_between(now.astimezone(), window_end.astimezone())
                if e["start"] and e["start"] >= now.astimezone()]
    except Exception as exc:
        audit("nudge_google_error", error=str(exc)[:200])
        return []


def main() -> None:
    now = datetime.now()
    window_end = now + timedelta(minutes=NUDGE_LEAD_MINUTES)
    try:
        notified = set(json.loads(STATE_FILE.read_text()))
    except Exception:
        notified = set()

    changed = False
    for uid, summary in _google_events(now, window_end):
        if uid in notified:
            continue
        _send(f'Heads up: "{summary}" starts in about {NUDGE_LEAD_MINUTES} min.')
        audit("meeting_nudge_sent", uid=uid, summary=summary)
        notified.add(uid)
        changed = True

    if changed:
        if len(notified) > 500:  # simple unbounded-growth guard
            notified = set(list(notified)[-500:])
        STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        STATE_FILE.write_text(json.dumps(list(notified)))


if __name__ == "__main__":
    main()
