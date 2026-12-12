#!/usr/bin/env python3
"""Self-scheduling: Jarvis sets up its own one-off and recurring jobs.

"Text me in 20 minutes to take the chicken out", "every weekday at 8:30 send
me my reminders", "every Sunday night check flight prices to Lisbon".
Jobs live in config/schedules.json; scripts/run_schedules.py (launchd, every
minute) runs whatever is due through ./jarvis and texts the result.
"""
from __future__ import annotations

import json
import sys
import uuid
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from lib.guard import audit  # noqa: E402
from lib import owner  # noqa: E402

from mcp.server.mcpserver import MCPServer  # noqa: E402

mcp = MCPServer("schedule")
SCHEDULES_FILE = Path(__file__).resolve().parent.parent / "config" / "schedules.json"
DAY_NAMES = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
DAY_ALIASES = {"daily": DAY_NAMES, "everyday": DAY_NAMES, "weekdays": DAY_NAMES[:5], "weekends": DAY_NAMES[5:]}


def load() -> list[dict]:
    try:
        return json.loads(SCHEDULES_FILE.read_text())
    except Exception:
        return []


def save(jobs: list[dict]) -> None:
    SCHEDULES_FILE.parent.mkdir(parents=True, exist_ok=True)
    SCHEDULES_FILE.write_text(json.dumps(jobs, indent=2))


def _parse_days(days: str) -> list[str] | None:
    out: list[str] = []
    for part in days.lower().replace(" ", "").split(","):
        if part in DAY_ALIASES:
            out += DAY_ALIASES[part]
        elif part[:3] in DAY_NAMES:
            out.append(part[:3])
        elif part:
            return None
    return sorted(set(out), key=DAY_NAMES.index) or None


@mcp.tool()
def schedule_task(task: str, at: str = "", time: str = "", days: str = "",
                  reply_to: str = owner.IMESSAGE) -> str:
    """Schedule something for Jarvis to do later - once or on repeat.

    task: what to do when it fires, written as a full instruction to yourself,
      e.g. "Text me: take the chicken out of the freezer" or "Check my
      open reminders and text him a short list".
    One-off: at = local date-time "YYYY-MM-DD HH:MM" (compute it from now for
      "in 20 minutes"). Recurring: time = "HH:MM" (24h) plus days = "daily",
      "weekdays", "weekends" or e.g. "mon,wed,fri".
    reply_to: who gets texted the result (the requester's handle).
    """
    job = {"id": uuid.uuid4().hex[:8], "task": task.strip(), "reply_to": reply_to,
           "created": datetime.now().isoformat(timespec="minutes")}
    if at:
        try:
            when = datetime.strptime(at.strip(), "%Y-%m-%d %H:%M")
        except ValueError:
            return 'at must look like "2026-09-24 18:30".'
        if when <= datetime.now():
            return f"{at} is in the past."
        job["at"] = when.isoformat(timespec="minutes")
        desc = when.strftime("%a %b %-d at %-I:%M %p")
    elif time:
        try:
            datetime.strptime(time.strip(), "%H:%M")
        except ValueError:
            return 'time must be 24h "HH:MM", e.g. "08:30".'
        parsed = _parse_days(days or "daily")
        if not parsed:
            return 'days must be "daily", "weekdays", "weekends" or like "mon,wed,fri".'
        job.update(time=time.strip(), days=parsed)
        desc = f"{', '.join(parsed)} at {datetime.strptime(time.strip(), '%H:%M').strftime('%-I:%M %p')}"
    else:
        return "Give either at (one-off) or time + days (recurring)."
    jobs = load()
    if len(jobs) >= 50:
        return "There are already 50 scheduled jobs - cancel some first."
    jobs.append(job)
    save(jobs)
    audit("schedule_added", id=job["id"], task=task[:200], when=desc)
    return f"Scheduled (id {job['id']}): {desc} - {task}"


@mcp.tool()
def list_schedules() -> str:
    """List every scheduled job with its id."""
    jobs = load()
    if not jobs:
        return "Nothing scheduled."
    lines = []
    for j in jobs:
        when = (f"once {j['at']}" if "at" in j else f"{','.join(j['days'])} {j['time']}")
        lines.append(f"{j['id']}: {when} - {j['task']}")
    return "\n".join(lines)


@mcp.tool()
def cancel_schedule(job_id: str) -> str:
    """Cancel a scheduled job by id (see list_schedules)."""
    jobs = load()
    kept = [j for j in jobs if j["id"] != job_id.strip()]
    if len(kept) == len(jobs):
        return f"No job with id {job_id}."
    save(kept)
    audit("schedule_cancelled", id=job_id)
    return f"Cancelled {job_id}."



# ---------- arrive / leave triggers ----------
# Fired by the iMessage watcher when the user's iPhone automations text
# "jarvis: arrived <place>" / "jarvis: left <place>".

TRIGGERS_FILE = SCHEDULES_FILE.parent / "location_triggers.json"


def load_triggers() -> list[dict]:
    try:
        return json.loads(TRIGGERS_FILE.read_text())
    except Exception:
        return []


def save_triggers(items: list[dict]) -> None:
    TRIGGERS_FILE.write_text(json.dumps(items, indent=2))


@mcp.tool()
def add_location_trigger(place: str, event: str, task: str, repeat: bool = False,
                         reply_to: str = owner.IMESSAGE) -> str:
    """Do something when the user arrives at or leaves a place, e.g. "remind me to
    grab my gym bag when I leave home", "text my brother when I get to campus".

    place: short name matching his iPhone automation - "home", "campus", "gym"...
    event: "arrive" or "leave".
    task: full instruction to your future self, e.g. "Text me: grab your gym bag".
    repeat: True to fire every time, False (default) to fire once then delete.
    Only works for places the user has set up an iPhone automation for - if unsure,
    tell him which one to create (see the setup steps Jarvis gave him).
    """
    event = event.strip().lower()
    if event not in ("arrive", "leave"):
        return 'event must be "arrive" or "leave".'
    items = load_triggers()
    item = {"id": uuid.uuid4().hex[:8], "place": place.strip().lower(), "event": event,
            "task": task.strip(), "repeat": repeat, "reply_to": reply_to}
    items.append(item)
    save_triggers(items)
    audit("location_trigger_added", id=item["id"], place=item["place"], kind=event)
    return f"Will {'every time' if repeat else 'next time'} you {event} {item['place']}: {task} (id {item['id']})"


@mcp.tool()
def list_location_triggers() -> str:
    """List arrive/leave triggers."""
    items = load_triggers()
    return "\n".join(f"{t['id']}: {t['event']} {t['place']}{' (every time)' if t['repeat'] else ''} - {t['task']}"
                     for t in items) or "No location triggers."


@mcp.tool()
def cancel_location_trigger(trigger_id: str) -> str:
    """Delete an arrive/leave trigger by id."""
    items = load_triggers()
    kept = [t for t in items if t["id"] != trigger_id.strip()]
    save_triggers(kept)
    return "Cancelled." if len(kept) != len(items) else f"No trigger {trigger_id}."


if __name__ == "__main__":
    mcp.run()
