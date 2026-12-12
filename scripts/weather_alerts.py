#!/usr/bin/env python3
"""Severe-weather texts from the National Weather Service (free, no key).

Every 15 min (com.personalagent.jarvis.weatheralerts) checks active NWS
alerts for home and campus (from config/owner.json) and texts the owner
once per new Warning or Watch - or anything NWS rates Severe/Extreme.
Advisories and statements are skipped to keep it to things that matter.
"""
from __future__ import annotations

import json
import ssl
import subprocess
import sys
import urllib.request
from datetime import datetime
from pathlib import Path

import certifi

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
sys.path.insert(0, str(BASE / "scripts"))
from lib.guard import audit  # noqa: E402
from lib import owner  # noqa: E402
import call_followup  # noqa: E402

POINTS = {"home": owner.HOME, **({"campus": owner.SCHOOL_LOC} if owner.SCHOOL_LOC else {})}
STATE_FILE = BASE / "scripts" / "weather_alerts_state.json"
REPLY_TO = owner.IMESSAGE
CTX = ssl.create_default_context(cafile=certifi.where())


def _alerts(lat: float, lon: float) -> list[dict]:
    req = urllib.request.Request(f"https://api.weather.gov/alerts/active?point={lat},{lon}",
                                 headers={"User-Agent": f"jarvis-personal-agent ({owner.IMESSAGE})",
                                          "Accept": "application/geo+json"})
    with urllib.request.urlopen(req, timeout=20, context=CTX) as r:
        return [f["properties"] for f in json.loads(r.read()).get("features", [])]


def _matters(a: dict) -> bool:
    return (a.get("severity") in ("Severe", "Extreme")
            or a.get("event", "").endswith(("Warning", "Watch"))) and a.get("status") == "Actual"


def main() -> None:
    try:
        seen = set(json.loads(STATE_FILE.read_text()))
    except Exception:
        seen = set()
    new: dict[str, dict] = {}
    places: dict[str, list[str]] = {}
    for name, (lat, lon) in POINTS.items():
        try:
            for a in _alerts(lat, lon):
                if _matters(a) and a["id"] not in seen:
                    new[a["id"]] = a
                    places.setdefault(a["id"], []).append(name)
        except Exception as exc:
            audit("weather_alerts_error", point=name, error=str(exc)[:200])
    for aid, a in new.items():
        ends = a.get("ends") or a.get("expires") or ""
        until = f" until {datetime.fromisoformat(ends).strftime('%a %-I:%M %p')}" if ends else ""
        where = " & ".join(places[aid])
        advice = (a.get("instruction") or "").split(". ")[0].strip()
        msg = f"⚠️ {a['event']} ({where}){until}. {a.get('headline') or ''}".strip()
        if advice:
            msg += f"\n{advice[:220]}."
        subprocess.run(["osascript", "-e", call_followup._SEND_SCRIPT, REPLY_TO, msg], capture_output=True, timeout=30)
        audit("weather_alert_sent", alert=a["event"], where=where)
        seen.add(aid)
    STATE_FILE.write_text(json.dumps(sorted(seen)[-500:]))


if __name__ == "__main__":
    main()
