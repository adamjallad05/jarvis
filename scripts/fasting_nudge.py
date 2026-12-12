#!/usr/bin/env python3
"""Night-before fasting heads-up: texts the owner when tomorrow is a fast.

Runs at 9pm via com.personalagent.jarvis.fastingnudge. Covers Ramadan,
Mondays/Thursdays, White Days, Arafah, Ashura, Dhul Hijjah and Shawwal, and
warns on Eid. Pure Python, no LLM - same idea as meeting_nudge.py. If the Mac
was asleep at 9pm, launchd runs it on wake; it still sends as long as tomorrow's
Fajr hasn't passed, and never twice for the same day.
"""
from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
from lib import deen, owner  # noqa: E402
from lib.guard import audit  # noqa: E402

STATE_FILE = BASE / "scripts" / "fasting_nudge_state.json"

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


def message_for(day, label: str = "Tomorrow") -> str | None:
    info = deen.fasting_info(day)
    when = f"{day:%a %b} {day.day} ({deen.hijri_label(day)})"
    confirm = " Confirm the date with your masjid." if info["confirm"] else ""
    if info["forbidden"]:
        return f"{label}, {when}: {info['forbidden']}.{confirm}" if "Eid" in info["forbidden"] else None
    if not info["reasons"]:
        return None
    t = deen.prayer_times(day)
    kind = " + ".join(info["reasons"]) + (" (obligatory)" if info["obligatory"] else " fast")
    return (f"{label}, {when}: {kind}. Suhoor ends at Fajr {deen.fmt(t['fajr'])}, "
            f"iftar at Maghrib {deen.fmt(t['maghrib'])}.{confirm}")


def main(dry_run: bool = False) -> None:
    now = datetime.now(deen.TZ)
    # Normally 9pm for tomorrow; if launchd fires late (after midnight), "tomorrow" is today.
    target = now.date() if now.hour < 12 else now.date() + timedelta(days=1)
    if now >= deen.prayer_times(target)["fajr"]:
        return
    try:
        sent = json.loads(STATE_FILE.read_text())
    except Exception:
        sent = []
    if target.isoformat() in sent:
        return
    text = message_for(target, "Today" if target == now.date() else "Tomorrow")
    if not text:
        return
    if dry_run:
        print(text)
        return
    subprocess.run(["osascript", "-e", _SEND_SCRIPT, owner.IMESSAGE, text], capture_output=True, text=True, timeout=30)
    audit("fasting_nudge_sent", day=target.isoformat())
    STATE_FILE.write_text(json.dumps((sent + [target.isoformat()])[-60:]))


if __name__ == "__main__":
    main(dry_run="--dry-run" in sys.argv)
