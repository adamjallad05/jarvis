#!/usr/bin/env python3
"""Daily Jarvis self-check. Returns problems in plain words; silent when all is well.

Run by scripts/email_scan.py once each morning (it texts the owner only if
something is wrong), or by hand:  .venv/bin/python scripts/health_check.py

Catches the failures seen so far: a job that should be off quietly coming back
(voice memos after the account move), a job that should be on dying, iCloud
offloading code files (Oct 2026 outage), Gmail access breaking, the kill
switch left on, and a full disk.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
from lib.guard import AUDIT_LOG, KILL_FILE  # noqa: E402

PREFIX = "com.personalagent.jarvis."
# The owner's choices. Update these lists when you turn jobs on/off.
SHOULD_RUN = ["watcher", "kapso"]                       # always-on, must have a live process
SHOULD_BE_LOADED = ["emailscan", "schedules", "memoryreview", "googlelogincheck"]
SHOULD_BE_OFF = ["voicememos", "voice", "cloudsync", "briefing", "healthimport", "pricewatch",
                 "weatheralerts", "commutenudge", "meetingnudge", "weeklyreview", "progresspics",
                 "whatsappnode"]
CODE_DIRS = ["lib", "watcher", "scripts", "servers", "config"]


def _launchd() -> dict[str, str]:
    """job label suffix -> PID ('-' when loaded but not running)."""
    out = subprocess.run(["launchctl", "list"], capture_output=True, text=True).stdout
    jobs = {}
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) == 3 and parts[2].startswith(PREFIX):
            jobs[parts[2][len(PREFIX):]] = parts[0]
    return jobs


def _recent_events(hours: int) -> list[dict]:
    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
    events = []
    try:
        with AUDIT_LOG.open("rb") as fh:  # only the tail; the log is several MB
            fh.seek(0, 2)
            fh.seek(max(0, fh.tell() - 2_000_000))
            tail = fh.read().decode("utf-8", "ignore").splitlines()[1:]
    except FileNotFoundError:
        return []
    for line in tail:
        try:
            d = json.loads(line)
            if datetime.fromisoformat(d["ts"]) >= cutoff:
                events.append(d)
        except (ValueError, KeyError):
            continue
    return events


def check() -> list[str]:
    problems: list[str] = []
    jobs = _launchd()

    for j in SHOULD_RUN:
        if j not in jobs:
            problems.append(f"{j} job isn't loaded")
        elif jobs[j] == "-":
            problems.append(f"{j} isn't running")
    for j in SHOULD_BE_LOADED:
        if j not in jobs:
            problems.append(f"{j} job isn't loaded")
    came_back = [j for j in SHOULD_BE_OFF if j in jobs]
    if came_back:
        problems.append("jobs you turned off came back on: " + ", ".join(came_back))
    ps = subprocess.run(["pgrep", "-f", "voice_listener.py"], capture_output=True, text=True).stdout.strip()
    if ps:
        problems.append("voice listening is running (you turned it off)")

    ev = _recent_events(24)
    scans = [e for e in ev if e.get("event") == "email_scan"]
    last_scan = max((e["ts"] for e in scans), default="")
    if not last_scan or datetime.fromisoformat(last_scan) < datetime.now(timezone.utc) - timedelta(hours=3):
        problems.append("email scan hasn't run in 3+ hours")
    errs = [e for e in ev if e.get("event") in {"email_scan_error", "email_scan_timeout"}]
    if len(errs) >= 3:
        problems.append(f"email scan failed {len(errs)} times in 24h ({(errs[-1].get('error') or 'timeout')[:80]})")
    fails = [e for e in ev if e.get("event") == "send_fail"]
    if fails:
        problems.append(f"{len(fails)} text(s) failed to send in 24h")

    if KILL_FILE.exists():
        problems.append("kill switch is ON, so Jarvis can't send anything")

    dataless = subprocess.run(["find", *[str(BASE / d) for d in CODE_DIRS], "-flags", "+dataless"],
                              capture_output=True, text=True).stdout.split()
    if dataless:
        problems.append(f"iCloud offloaded {len(dataless)} Jarvis file(s), which crashed it in October")

    free_gb = shutil.disk_usage("/").free / 1e9
    if free_gb < 10:
        problems.append(f"disk almost full ({free_gb:.0f} GB free)")
    return problems


if __name__ == "__main__":
    found = check()
    print("\n".join(f"- {p}" for p in found) or "All good.")
