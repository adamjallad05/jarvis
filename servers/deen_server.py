#!/usr/bin/env python3
"""Prayer times, Sunnah fasting days, and prayer-aware free time.

All computed locally (lib/deen.py) - works offline. free_time also reads the
owner's Google Calendar so it can find real gaps around classes and prayers.
"""
from __future__ import annotations

import sys
from datetime import date, datetime, time, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from lib import deen  # noqa: E402

from mcp.server.mcpserver import MCPServer  # noqa: E402

mcp = MCPServer("deen")
PRAYER_BLOCK = timedelta(minutes=20)       # time set aside from each adhan
JUMUAH = (time(12, 45), time(14, 0))      # Friday prayer (~1pm; set to your masjid)


def _day(s: str) -> date:
    return date.fromisoformat(s) if s else datetime.now(deen.TZ).date()


@mcp.tool()
def prayer_times(day: str = "") -> str:
    """Adhan times at home for a date ("YYYY-MM-DD", default today), plus the
    Hijri date and whether it's a fasting day."""
    d = _day(day)
    times = deen.prayer_times(d)
    lines = [f"{d:%A %b} {d.day} - {deen.hijri_label(d)} ({deen.owner.HOME_LABEL}, {deen.METHOD})"]
    lines += [f"{name.capitalize()}: {deen.fmt(t)}" for name, t in times.items()]
    if d.weekday() == 4:
        lines.append("Jumu'ah: ~1:00 PM (check your masjid)")
    info = deen.fasting_info(d)
    if info["reasons"] or info["forbidden"]:
        lines.append("Fasting: " + deen.describe(d, info))
    return "\n".join(lines)


@mcp.tool()
def fasting_days(start: str = "", days: int = 30, include_mon_thu: bool = True) -> str:
    """Sunnah and obligatory fasting days from `start` (default today) for `days`
    days (max 400): Ramadan, Mondays/Thursdays, White Days (13-15 of each Hijri
    month), Arafah, Ashura/Tasu'a, first 9 of Dhul Hijjah, six of Shawwal - and
    days fasting is forbidden (Eids, Tashreeq). Set include_mon_thu=False to
    list only the special days."""
    out = []
    for d, info in deen.fasting_days(_day(start), max(1, min(days, 400))):
        if not include_mon_thu and not info["forbidden"] and set(info["reasons"]) <= {"Monday", "Thursday"}:
            continue
        out.append(deen.describe(d, info))
    return "\n".join(out) or "No fasting days in that range."


def _google_busy(d: date) -> list[tuple[datetime, datetime, str]]:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import google_server
    start = datetime.combine(d, time.min, deen.TZ)
    busy = []
    for e in google_server.events_between(start, start + timedelta(days=1)):
        if e.get("start") and e.get("end"):
            busy.append((e["start"].astimezone(deen.TZ), e["end"].astimezone(deen.TZ), e.get("summary", "event")))
    return busy


@mcp.tool()
def free_time(day: str = "", from_time: str = "", to_time: str = "23:00", min_minutes: int = 30) -> str:
    """Free blocks on a date that avoid both Google Calendar events and prayer
    times (20 min from each adhan; Jumu'ah 12:45-2:00 on Fridays). Use for
    "when can I study tonight", or before suggesting/scheduling anything.
    from_time/to_time are "HH:MM" (from_time defaults to now if today, else 08:00)."""
    d = _day(day)
    now = datetime.now(deen.TZ)
    if from_time:
        start = datetime.combine(d, time.fromisoformat(from_time), deen.TZ)
    else:
        start = now.replace(second=0, microsecond=0) if d == now.date() else datetime.combine(d, time(8), deen.TZ)
    end = datetime.combine(d, time.fromisoformat(to_time), deen.TZ)

    blocks = [(t, t + PRAYER_BLOCK, name.capitalize()) for name, t in deen.prayer_times(d).items()
              if name != "sunrise" and not (name == "dhuhr" and d.weekday() == 4)]
    if d.weekday() == 4:
        blocks.append((datetime.combine(d, JUMUAH[0], deen.TZ), datetime.combine(d, JUMUAH[1], deen.TZ), "Jumu'ah"))
    note = ""
    try:
        blocks += _google_busy(d)
    except Exception as exc:
        note = f"\n(Couldn't read Google Calendar - only prayers were considered: {str(exc)[:120]})"

    gaps, cursor = [], start
    for b_start, b_end, _ in sorted(blocks):
        if b_end <= cursor:
            continue
        if b_start > cursor and (min(b_start, end) - cursor) >= timedelta(minutes=min_minutes):
            gaps.append((cursor, min(b_start, end)))
        cursor = max(cursor, b_end)
        if cursor >= end:
            break
    if end - cursor >= timedelta(minutes=min_minutes):
        gaps.append((cursor, end))

    busy = "; ".join(f"{name} {deen.fmt(s)}" for s, _, name in sorted(blocks) if start <= s < end)
    if not gaps:
        return f"No free block of {min_minutes}+ min between {deen.fmt(start)} and {deen.fmt(end)}. Busy: {busy}{note}"
    free = "\n".join(f"{deen.fmt(s)} - {deen.fmt(e)} ({int((e - s).total_seconds() // 60)} min)" for s, e in gaps)
    return f"Free on {d:%a %b} {d.day}:\n{free}\nAround: {busy}{note}"


if __name__ == "__main__":
    mcp.run()
