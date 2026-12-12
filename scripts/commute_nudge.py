#!/usr/bin/env python3
"""Traffic-aware commute nudge for class days.

Checks today's first Google Calendar event (weekdays only). At 60 and 30
minutes before its start, fetches live drive time from home to the
destination in config/commute.json via the Google Maps Routes API (needs GOOGLE_MAPS_API_KEY
in .env - silently no-ops until that's set) and texts a heads-up. Runs
every 5 min via com.personalagent.jarvis.commutenudge.

See config/commute.json for home/destination/lead times.
"""
from __future__ import annotations

import json
import ssl
import os
import subprocess
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

import certifi

SSL_CTX = ssl.create_default_context(cafile=certifi.where())  # python.org build has no CA bundle
BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
from dotenv import load_dotenv  # noqa: E402

load_dotenv(BASE / ".env")
from lib.guard import audit  # noqa: E402
from lib import owner  # noqa: E402

CONFIG_FILE = BASE / "config" / "commute.json"
STATE_FILE = BASE / "scripts" / "commute_state.json"
REPLY_TO = owner.IMESSAGE
API_KEY = os.environ.get("GOOGLE_MAPS_API_KEY", "")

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


def _first_event_today():
    """Today's first timed Google Calendar event as (id, summary, start, location).
    Google only - scripting the unused Mac Calendar relaunched Calendar.app every run."""
    now = datetime.now()
    start_of_day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    try:
        sys.path.insert(0, str(BASE / "servers"))
        import google_server
        timed = [e for e in google_server.events_between(start_of_day.astimezone(), (start_of_day + timedelta(days=1)).astimezone())
                 if e["start"]]
        if timed:
            e = timed[0]
            return e["id"], e["summary"], e["start"].astimezone().replace(tzinfo=None), e["location"]
    except Exception as exc:
        audit("commute_nudge_google_error", error=str(exc)[:200])
    return None


def _drive_time(home: str, dest: str):
    """Returns (traffic_minutes, normal_minutes) via the Routes API - the
    legacy Directions API is not available to new Cloud projects."""
    if not API_KEY:
        audit("commute_nudge_no_api_key")
        return None
    body = json.dumps({
        "origin": {"address": home},
        "destination": {"address": dest},
        "travelMode": "DRIVE",
        "routingPreference": "TRAFFIC_AWARE",
    }).encode()
    req = urllib.request.Request(
        "https://routes.googleapis.com/directions/v2:computeRoutes", data=body,
        headers={"Content-Type": "application/json", "X-Goog-Api-Key": API_KEY,
                 "X-Goog-FieldMask": "routes.duration,routes.staticDuration"},
    )
    try:
        with urllib.request.urlopen(req, timeout=15, context=SSL_CTX) as r:
            route = json.loads(r.read())["routes"][0]
        return int(route["duration"].rstrip("s")) // 60, int(route["staticDuration"].rstrip("s")) // 60
    except Exception as exc:
        audit("commute_nudge_api_error", error=str(exc))
        return None


def main() -> None:
    if datetime.now().weekday() >= 5:  # weekends off
        return
    try:
        cfg = json.loads(CONFIG_FILE.read_text())
    except Exception:
        return

    event = _first_event_today()
    if not event:
        return
    uid, summary, start, location = event
    destination = location or cfg["destination"]

    try:
        state = json.loads(STATE_FILE.read_text())
    except Exception:
        state = {}
    notified = set(state.get(uid, []))

    now = datetime.now()
    for lead in cfg.get("lead_minutes", [60, 30]):
        if lead in notified:
            continue
        target = start - timedelta(minutes=lead)
        # bounded window: fire once due, but never on a stale/missed check
        if target <= now <= target + timedelta(minutes=15) and now < start:
            result = _drive_time(cfg["home"], destination)
            if result is None:
                continue
            mins, normal = result
            delay = mins - normal
            traffic = f"{delay} min slower than usual" if delay >= 5 else "traffic is normal"
            leave_by = (start - timedelta(minutes=mins + 10)).strftime("%-I:%M %p")
            _send(f'Traffic check for "{summary}" at {start.strftime("%-I:%M %p")}: '
                  f'{mins} min to {"campus" if destination == cfg["destination"] else destination.split(",")[0]} right now ({traffic}). Leave by {leave_by}.')
            audit("commute_nudge_sent", uid=uid, lead=lead)
            notified.add(lead)

    state[uid] = list(notified)
    if len(state) > 30:  # unbounded-growth guard
        state = {uid: state[uid]}
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state))


if __name__ == "__main__":
    main()
