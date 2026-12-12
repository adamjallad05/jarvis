#!/usr/bin/env python3
"""Local Calendar.app MCP server (macOS). Local only, no credentials needed.

For events that should live on Google Calendar instead (already OAuth-wired
in google_server.py), use that server's create_event tool. This one is for
local Calendar.app calendars only. Requires Automation permission for
Calendar.app on first use.
"""
from __future__ import annotations

import subprocess
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from lib.guard import audit  # noqa: E402
from lib.macapps import run_app_script  # noqa: E402

from mcp.server.mcpserver import MCPServer  # noqa: E402

mcp = MCPServer("localcalendar")


def _to_applescript_date(value: str, default_time: str = "09:00:00") -> str:
    """'YYYY-MM-DD' or 'YYYY-MM-DDTHH:MM[:SS]' -> a string AppleScript's `date`
    coercion understands, e.g. 'September 23, 2026 09:00:00 AM'."""
    value = value.strip().replace(" ", "T", 1) if "T" not in value and ":" in value else value.strip()
    if "T" in value:
        fmt = "%Y-%m-%dT%H:%M:%S" if value.count(":") == 2 else "%Y-%m-%dT%H:%M"
        dt = datetime.strptime(value, fmt)
    else:
        dt = datetime.strptime(value, "%Y-%m-%d")
        h, m, s = (int(x) for x in default_time.split(":"))
        dt = dt.replace(hour=h, minute=m, second=s)
    return dt.strftime("%B %d, %Y %I:%M:%S %p")


_CREATE_SCRIPT = """
on run {summaryText, startStr, endStr, calName}
  set sd to date startStr
  set ed to date endStr
  tell application "Calendar"
    tell calendar calName
      set newEvt to make new event with properties {summary:summaryText, start date:sd, end date:ed}
      return uid of newEvt
    end tell
  end tell
end run
"""

# See the comment above reminders_server.py's _LIST_SCRIPT: manual `&`
# concatenation, not text-item-delimiters list-join (broken on this OS
# build), and bulk specifiers instead of per-item property access on a
# `whose`-filtered object list (also unreliable here).
_LIST_SCRIPT = """
on run {startStr, endStr, calName}
  set sd to date startStr
  set ed to date endStr
  tell application "Calendar"
    if calName is "" then
      set cals to calendars
    else
      set cals to {calendar calName}
    end if
    set joined to ""
    set isFirst to true
    repeat with c in cals
      set calNm to name of c
      -- Holiday/birthday/Siri Suggestions calendars take 5-8s EACH per query
      -- and never hold real plans; skipping them keeps reads under the timeout.
      if not (calName is "" and (calNm is in {"Birthdays", "Siri Suggestions", "Scheduled Reminders"} or calNm contains "olidays")) then
        tell c to set uidList to uid of every event whose start date >= sd and start date <= ed
        if (count of uidList) > 0 then
          tell c
            set summList to summary of every event whose start date >= sd and start date <= ed
            set sdList to start date of every event whose start date >= sd and start date <= ed
            set edList to end date of every event whose start date >= sd and start date <= ed
          end tell
          repeat with i from 1 to count of uidList
            if not isFirst then set joined to joined & linefeed
            set isFirst to false
            set joined to joined & (item i of uidList) & tab & calNm & tab & (item i of summList) & tab & ((item i of sdList) as string) & tab & ((item i of edList) as string)
          end repeat
        end if
      end if
    end repeat
    return joined
  end tell
end run
"""

_DELETE_SCRIPT = """
on run {eventUid, calName}
  tell application "Calendar"
    if calName is "" then
      set cals to calendars
    else
      set cals to {calendar calName}
    end if
    set deleted to 0
    repeat with c in cals
      set matches to (events of c whose uid is eventUid)
      repeat with e in matches
        delete e
        set deleted to deleted + 1
      end repeat
    end repeat
    return deleted as string
  end tell
end run
"""


@mcp.tool()
def create_event(summary: str, start: str, end: str, calendar: str = "Home") -> str:
    """Create a local Calendar.app event. start/end: 'YYYY-MM-DD' or 'YYYY-MM-DDTHH:MM'.
    Returns the event's id, needed later for delete_event."""
    args = [summary, _to_applescript_date(start), _to_applescript_date(end, default_time="23:59:00"), calendar]
    proc = run_app_script("Calendar", ["osascript", "-e", _CREATE_SCRIPT, *args], timeout=30, write=True)
    if proc.returncode != 0:
        err = proc.stderr.strip()
        audit("event_fail", summary=summary, error=err)
        return f"FAILED: {err or 'osascript returned nonzero'}"
    uid = proc.stdout.strip()
    audit("event_created", summary=summary, calendar=calendar, start=start, end=end, uid=uid)
    return f'Event "{summary}" created on {calendar} from {start} to {end}. id: {uid}'


@mcp.tool()
def list_events(range_start: str, range_end: str, calendar: str = "") -> str:
    """List events between two dates/times. calendar empty = search all calendars."""
    args = [_to_applescript_date(range_start), _to_applescript_date(range_end, default_time="23:59:00"), calendar]
    try:
        proc = run_app_script("Calendar", ["osascript", "-e", _LIST_SCRIPT, *args], timeout=90)
    except subprocess.TimeoutExpired:
        # Calendar.app's `whose` queries can crawl (large/subscribed calendars);
        # report it like any other failure instead of raising into the caller.
        audit("event_read_timeout", range_start=range_start, range_end=range_end, calendar=calendar or "all")
        return "FAILED: Calendar.app took too long to answer (timed out after 90s)"
    if proc.returncode != 0:
        return f"FAILED: {proc.stderr.strip() or 'osascript returned nonzero'}"
    lines = [l for l in proc.stdout.splitlines() if l.strip()]
    audit("event_read", range_start=range_start, range_end=range_end, calendar=calendar or "all", count=len(lines))
    if not lines:
        return f"No events between {range_start} and {range_end}."
    out = []
    for l in lines:
        parts = (l.split("\t") + [""] * 5)[:5]
        uid, cal, summ, sd, ed = parts
        out.append(f"{sd} - {ed} | {cal} | {summ}  [id: {uid}]")
    return "\n".join(out)


@mcp.tool()
def delete_event(event_id: str, calendar: str = "") -> str:
    """Delete an event by its id (from create_event/list_events). Destructive:
    the caller should confirm with the user before using this."""
    proc = run_app_script("Calendar", ["osascript", "-e", _DELETE_SCRIPT, event_id, calendar], timeout=30, write=True)
    if proc.returncode != 0:
        return f"FAILED: {proc.stderr.strip() or 'osascript returned nonzero'}"
    n = proc.stdout.strip()
    audit("event_deleted", id=event_id, calendar=calendar or "all", matched=n)
    if n == "0":
        return f"No event with id {event_id!r} found."
    return f"Deleted {n} event(s)."


if __name__ == "__main__":
    mcp.run()
