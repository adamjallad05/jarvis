#!/usr/bin/env python3
"""Personal journal MCP server. Local file, no credentials needed.

Freeform categorized entries (workout, food, mood, note, anything) appended
to logs/journal.jsonl. Built for voice-dictated entries via the iMessage
watcher: "jarvis: I just did legs and 2 miles of cardio" should get logged
under "workout" without the user having to say the word "log".
"""
from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from lib.guard import audit  # noqa: E402

from mcp.server.mcpserver import MCPServer  # noqa: E402

mcp = MCPServer("journal")
_BASE = Path(__file__).resolve().parent.parent
LOG = _BASE / "logs" / "journal.jsonl"

NOTES_NAME = "Jarvis Journal"
# Creating a note with the return char baked into the initial `body:`
# property merges it onto one line - confirmed directly. So always create
# bare (title only) if missing, then unconditionally append via a second
# `set body to` call, which reliably starts a new line (also confirmed).
_MIRROR_SCRIPT = """
on run {noteName, lineText}
  tell application "Notes"
    tell account "iCloud"
      if not (exists note noteName) then
        make new note with properties {name:noteName}
      end if
      set theNote to note noteName
      set body of theNote to (body of theNote) & return & lineText
    end tell
  end tell
end run
"""


def _mirror_to_notes(line: str) -> None:
    """Best-effort human-readable mirror in Notes.app. Never blocks the real
    journal write - failures here are swallowed, not raised."""
    try:
        subprocess.run(
            ["osascript", "-e", _MIRROR_SCRIPT, NOTES_NAME, line],
            capture_output=True, text=True, timeout=15,
        )
    except Exception:
        pass


@mcp.tool()
def log_entry(category: str, text: str) -> str:
    """Append a journal entry. category examples: workout, food, mood, note -
    or anything freeform that fits. Use this whenever the user describes
    something worth recording, even if he didn't explicitly say "log this"."""
    LOG.parent.mkdir(parents=True, exist_ok=True)
    entry = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "category": category.strip().lower() or "note",
        "text": text.strip(),
    }
    with LOG.open("a") as fh:
        fh.write(json.dumps(entry) + "\n")
    audit("journal_entry", category=entry["category"])
    line = f"{entry['ts'][:16].replace('T', ' ')} [{entry['category']}] {entry['text']}"
    _mirror_to_notes(line)
    return f'Logged under "{entry["category"]}": {entry["text"]}'


@mcp.tool()
def on_this_day(period: str = "month") -> str:
    """Journal entries from around this exact date in the past (+/- 1 day).
    period: "week", "month", or "year" ago."""
    if not LOG.exists():
        return "No journal entries yet."
    offset = {"week": 7, "month": 30, "year": 365}.get(period.strip().lower())
    if offset is None:
        return 'period must be "week", "month", or "year".'
    target = datetime.now(timezone.utc) - timedelta(days=offset)
    out = []
    for line in LOG.read_text().splitlines():
        if not line.strip():
            continue
        try:
            e = json.loads(line)
            ts = datetime.fromisoformat(e["ts"])
        except Exception:
            continue
        if abs((ts - target).days) <= 1:
            out.append(e)
    audit("journal_on_this_day", period=period, count=len(out))
    if not out:
        return f"Nothing logged around this time {period} ago."
    lines = [f"{e['ts'][:16].replace('T', ' ')} [{e['category']}] {e['text']}" for e in out]
    return "\n".join(lines)


@mcp.tool()
def get_entries(category: str = "", days: int = 7) -> str:
    """Read back journal entries from the last N days, optionally filtered to
    one category. Use for things like "how many times did I work out this
    week" or "what did I eat yesterday"."""
    if not LOG.exists():
        return "No journal entries yet."
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    cat = category.strip().lower()
    out = []
    for line in LOG.read_text().splitlines():
        if not line.strip():
            continue
        try:
            e = json.loads(line)
            ts = datetime.fromisoformat(e["ts"])
        except Exception:
            continue
        if cat and e.get("category") != cat:
            continue
        if ts < cutoff:
            continue
        out.append(e)
    audit("journal_read", category=cat or "all", days=days, count=len(out))
    if not out:
        return f"No entries in the last {days} day(s)" + (f' for "{cat}"' if cat else "") + "."
    lines = [f"{e['ts'][:16].replace('T', ' ')} [{e['category']}] {e['text']}" for e in out]
    return "\n".join(lines)


if __name__ == "__main__":
    mcp.run()
