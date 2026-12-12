#!/usr/bin/env python3
"""Fires due jobs from config/schedules.json (see servers/schedule_server.py).

Runs every minute via com.personalagent.jarvis.schedules. One-off jobs fire
once and are removed; recurring jobs fire once per matching day. If the Mac
was off at the scheduled time, a job still fires when it comes back, as long
as it's within GRACE of the scheduled time - older ones are skipped (with a
note for one-offs) rather than firing hours late.
"""
from __future__ import annotations

import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
sys.path.insert(0, str(BASE / "servers"))
sys.path.insert(0, str(BASE / "watcher"))
from lib.guard import audit  # noqa: E402
import schedule_server  # noqa: E402
from imessage_watcher import _fallback_send, _final_text, _sent_via_tool  # noqa: E402

GRACE = timedelta(hours=2)
DAY_NAMES = schedule_server.DAY_NAMES


def _run(job: dict, late_by: timedelta) -> None:
    late = f" (running {int(late_by.total_seconds() // 60)} min late - the Mac was off or asleep)" \
        if late_by > timedelta(minutes=5) else ""
    prompt = (f"[Scheduled task firing now{late}] Earlier you scheduled this for yourself:\n"
              f"{job['task']}\n\nDo it now. Deliver the result by sending an iMessage to "
              f"{job['reply_to']} with the imessage tool's send_message - nobody reads this console.")
    try:
        out = subprocess.run([str(BASE / "jarvis"), "-c", prompt], cwd=BASE,
                             capture_output=True, text=True, timeout=600).stdout or ""
    except subprocess.TimeoutExpired:
        audit("schedule_timeout", id=job["id"])
        return
    if not _sent_via_tool(out):
        _fallback_send(job["reply_to"], _final_text(out))
    audit("schedule_fired", id=job["id"])


def main() -> None:
    now = datetime.now()
    jobs = schedule_server.load()
    due, keep = [], []
    for j in jobs:
        if "at" in j:
            when = datetime.fromisoformat(j["at"])
            if now < when:
                keep.append(j)
            elif now - when <= GRACE:
                due.append((j, now - when))
            else:
                _fallback_send(j["reply_to"], f"Missed a scheduled task because the Mac was off: {j['task']}")
                audit("schedule_missed", id=j["id"])
            continue
        keep.append(j)
        hh, mm = map(int, j["time"].split(":"))
        when = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if (DAY_NAMES[now.weekday()] in j["days"] and when <= now <= when + GRACE
                and j.get("last_run") != now.date().isoformat()):
            j["last_run"] = now.date().isoformat()
            due.append((j, now - when))
    if due or len(keep) != len(jobs):
        schedule_server.save(keep)  # persist before running so a slow job can't double-fire
    for job, late_by in due:
        _run(job, late_by)


if __name__ == "__main__":
    main()
