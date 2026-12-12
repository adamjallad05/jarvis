#!/usr/bin/env python3
"""Apple Reminders MCP server (macOS). Local only, no credentials needed.

All access is via AppleScript against Reminders.app. Requires Automation
permission for Reminders.app on first use (same permission model as
imessage_server.py's Messages.app access).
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

mcp = MCPServer("reminders")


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
on run {reminderName, listName, dueStr}
  if dueStr is not "" then
    set dd to date dueStr
  end if
  tell application "Reminders"
    if not (exists list listName) then
      make new list with properties {name:listName}
    end if
    tell list listName
      if dueStr is "" then
        make new reminder with properties {name:reminderName}
      else
        make new reminder with properties {name:reminderName, due date:dd}
      end if
    end tell
  end tell
end run
"""

# Builds output by manual `&` concatenation, not `set AppleScript's text item
# delimiters ... / list as string` - that idiom silently returns "" on this
# OS build (confirmed directly). Also: per-item property access inside
# `repeat with r in reminders` is unreliable here; bulk specifiers like
# `name of every reminder whose completed is false` are not.
_LIST_SCRIPT = """
on run {listName, includeCompleted}
  tell application "Reminders"
    if not (exists list listName) then
      return ""
    end if
    tell list listName
      if includeCompleted is "true" then
        set nameList to name of every reminder
        set dueList to due date of every reminder
        set doneList to completed of every reminder
      else
        set nameList to name of every reminder whose completed is false
        set dueList to due date of every reminder whose completed is false
        set doneList to completed of every reminder whose completed is false
      end if
    end tell
  end tell
  set joined to ""
  repeat with i from 1 to count of nameList
    set nm to item i of nameList
    set ddItem to item i of dueList
    if ddItem is missing value then
      set ddStr to ""
    else
      set ddStr to ddItem as string
    end if
    set cmpStr to (item i of doneList) as string
    if i > 1 then set joined to joined & linefeed
    set joined to joined & nm & tab & ddStr & tab & cmpStr
  end repeat
  return joined
end run
"""

_COMPLETE_SCRIPT = """
on run {reminderName, listName}
  tell application "Reminders"
    tell list listName
      set matches to (reminders whose name is reminderName and completed is false)
      repeat with r in matches
        set completed of r to true
      end repeat
      return (count of matches) as string
    end tell
  end tell
end run
"""


@mcp.tool()
def create_reminder(name: str, due_date: str = "", list_name: str = "Reminders") -> str:
    """Create a reminder. due_date (optional): 'YYYY-MM-DD' or 'YYYY-MM-DDTHH:MM',
    defaults to 9am if only a date is given. Creates list_name if it doesn't exist."""
    due_arg = _to_applescript_date(due_date) if due_date else ""
    proc = run_app_script("Reminders", ["osascript", "-e", _CREATE_SCRIPT, name, list_name, due_arg], timeout=30, write=True)
    if proc.returncode != 0:
        err = proc.stderr.strip()
        audit("reminder_fail", name=name, error=err)
        return f"FAILED: {err or 'osascript returned nonzero'}"
    audit("reminder_created", name=name, list=list_name, due=due_date or None)
    return f'Reminder "{name}" created in {list_name}.' + (f" Due {due_date}." if due_date else "")


@mcp.tool()
def list_reminders(list_name: str = "Reminders", include_completed: bool = False) -> str:
    """List reminders in a list (default "Reminders"), incomplete only unless include_completed."""
    proc = run_app_script("Reminders", ["osascript", "-e", _LIST_SCRIPT, list_name, "true" if include_completed else "false"], timeout=30)
    if proc.returncode != 0:
        return f"FAILED: {proc.stderr.strip() or 'osascript returned nonzero'}"
    lines = [l for l in proc.stdout.splitlines() if l.strip()]
    audit("reminder_read", list=list_name, count=len(lines))
    if not lines:
        return f"No reminders in {list_name!r}."
    out = []
    for l in lines:
        parts = l.split("\t")
        nm = parts[0] if parts else ""
        due = parts[1] if len(parts) > 1 else ""
        cmp = parts[2] if len(parts) > 2 else "false"
        tag = " [done]" if cmp == "true" else ""
        out.append(f"{nm}{(' — due ' + due) if due else ''}{tag}")
    return "\n".join(out)


@mcp.tool()
def complete_reminder(name: str, list_name: str = "Reminders") -> str:
    """Mark a reminder (matched by exact name) as completed."""
    proc = run_app_script("Reminders", ["osascript", "-e", _COMPLETE_SCRIPT, name, list_name], timeout=30, write=True)
    if proc.returncode != 0:
        return f"FAILED: {proc.stderr.strip() or 'osascript returned nonzero'}"
    n = proc.stdout.strip()
    audit("reminder_completed", name=name, list=list_name, matched=n)
    if n == "0":
        return f"No incomplete reminder named {name!r} found in {list_name!r}."
    return f"Completed {n} reminder(s) named {name!r}."


if __name__ == "__main__":
    mcp.run()
