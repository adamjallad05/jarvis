#!/usr/bin/env python3
"""Identity resolver + cross-platform search for Jarvis.

Turns "text Jordan" into the right handle on the right platform, and lets one
question sweep every connected source at once.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

# Bulk specifiers (name/value of every person) rather than `repeat with p in
# people` - confirmed fast (958 contacts in ~2s) and reliable. Per-item
# object iteration and `list as string` (text item delimiters) both proved
# unreliable/broken on this OS build when the same watcher/reminders/calendar
# work was tested directly - see the comment on reminders_server.py's
# _LIST_SCRIPT. Joins below are manual `&` concatenation for the same reason.
_SYNC_SCRIPT = """
tell application "Contacts"
  set nameList to name of every person
  set phoneLists to value of phones of every person
  set emailLists to value of emails of every person
end tell
set joined to ""
set isFirst to true
repeat with i from 1 to count of nameList
  set nm to item i of nameList
  if nm is not missing value and nm is not "" then
    set phLst to item i of phoneLists
    set emLst to item i of emailLists
    set phStr to ""
    repeat with j from 1 to count of phLst
      if j > 1 then set phStr to phStr & ","
      set phStr to phStr & (item j of phLst)
    end repeat
    set emStr to ""
    repeat with j from 1 to count of emLst
      if j > 1 then set emStr to emStr & ","
      set emStr to emStr & (item j of emLst)
    end repeat
    if not isFirst then set joined to joined & linefeed
    set isFirst to false
    set joined to joined & nm & tab & phStr & tab & emStr
  end if
end repeat
return joined
"""

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from lib.guard import audit  # noqa: E402

from mcp.server.mcpserver import MCPServer  # noqa: E402

try:
    from rapidfuzz import fuzz, process as fuzzproc
except ImportError:
    fuzz = fuzzproc = None

mcp = MCPServer("contacts")
_BASE = Path(__file__).resolve().parent.parent
BOOK = _BASE / "config" / "contacts.json"
PLATFORMS = ["imessage", "whatsapp", "telegram", "signal", "email", "slack", "instagram"]


def _load() -> list[dict]:
    if not BOOK.exists():
        return []
    try:
        return json.loads(BOOK.read_text()).get("people", [])
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"{BOOK} is not valid JSON: {exc}")


@mcp.tool()
def resolve(name: str) -> str:
    """Look up someone's handles on every platform. Use this before sending anything."""
    people = _load()
    if not people:
        return (
            f"No contact book yet. Copy config/contacts.example.json to "
            f"config/contacts.json and add people. Without it, you must pass raw "
            f"handles (phone numbers, @usernames) directly to the send tools."
        )
    key = name.strip().lower()
    exact = [p for p in people if p["name"].lower() == key]
    if exact:
        return json.dumps(exact[0], indent=2)
    matches = [p for p in people if key in [a.lower() for a in p.get("aliases", [])]]
    if len(matches) == 1:
        return json.dumps(matches[0], indent=2)
    if len(matches) > 1:
        preferred = _preferences().get(key)
        chosen = [p for p in matches if p["name"] == preferred]
        if chosen:
            return (f"Using the user's saved preference: {key!r} means {preferred}.\n"
                    + json.dumps(chosen[0], indent=2))
        return (f"AMBIGUOUS: {len(matches)} contacts match {name!r}: "
                + "; ".join(f"{p['name']} ({p.get('imessage', '')})" for p in matches)
                + ". Do NOT guess - ask who they mean (list the full names), unless the request "
                  "itself already names one of them. Once they answer, save it with "
                  "set_contact_preference so it's automatic next time.")
    if fuzzproc:
        choices = {p["name"]: p for p in people}
        best = fuzzproc.extractOne(name, list(choices), scorer=fuzz.WRatio, score_cutoff=70)
        if best:
            return f"Closest match: {best[0]} (score {best[1]:.0f})\n" + json.dumps(choices[best[0]], indent=2)
    return f"No contact matching {name!r}. Known: {', '.join(p['name'] for p in people)}"


PREFS = _BASE / "config" / "contact_preferences.json"


def _preferences() -> dict:
    try:
        return json.loads(PREFS.read_text())
    except Exception:
        return {}


@mcp.tool()
def set_contact_preference(nickname: str, full_name: str) -> str:
    """Remember which contact a shared first name/nickname means, e.g.
    "mom" -> "Jane Smith", so resolve() stops asking."""
    people = {p["name"]: p for p in _load()}
    if full_name not in people:
        return f"No contact named {full_name!r}."
    prefs = _preferences()
    prefs[nickname.strip().lower()] = full_name
    PREFS.write_text(json.dumps(prefs, indent=2))
    audit("contact_preference", nickname=nickname, full_name=full_name)
    return f"Got it - {nickname!r} now means {full_name}."


@mcp.tool()
def list_contacts() -> str:
    """List everyone in the contact book and which platforms they're reachable on."""
    people = _load()
    if not people:
        return "Contact book is empty. See config/contacts.example.json."
    out = []
    for p in people:
        have = [k for k in PLATFORMS if p.get(k)]
        out.append(f"{p['name']}  ->  {', '.join(have) or 'no handles'}")
    return "\n".join(out)


@mcp.tool()
def add_contact(name: str, imessage: str = "", whatsapp: str = "", telegram: str = "",
                signal: str = "", email: str = "", slack: str = "", notes: str = "") -> str:
    """Add or update someone in the contact book."""
    BOOK.parent.mkdir(parents=True, exist_ok=True)
    data = {"people": _load()} if BOOK.exists() else {"people": []}
    entry = {k: v for k, v in {
        "name": name, "imessage": imessage, "whatsapp": whatsapp, "telegram": telegram,
        "signal": signal, "email": email, "slack": slack, "notes": notes,
    }.items() if v}
    for i, p in enumerate(data["people"]):
        if p["name"].lower() == name.lower():
            data["people"][i] = {**p, **entry}
            BOOK.write_text(json.dumps(data, indent=2))
            audit("contact_update", name=name)
            return f"Updated {name}."
    data["people"].append(entry)
    BOOK.write_text(json.dumps(data, indent=2))
    audit("contact_add", name=name)
    return f"Added {name}."


@mcp.tool()
def where_can_i_reach(name: str) -> str:
    """Given a name, say which platforms Jarvis can actually message them on."""
    raw = resolve(name)
    try:
        p = json.loads(raw.split("\n", 1)[-1] if raw.startswith("Closest") else raw)
    except json.JSONDecodeError:
        return raw
    have = [k for k in PLATFORMS if p.get(k)]
    if not have:
        return f"{p['name']} has no handles on file."
    lines = [f"{p['name']} is reachable on:"]
    for k in have:
        lines.append(f"  {k}: {p[k]}")
    return "\n".join(lines)


@mcp.tool()
def sync_from_macos() -> str:
    """Pull real contacts from macOS Contacts.app into the local book. Adds new
    people only (matched by name); never overwrites an existing entry's
    fields. Safe to rerun. May take a minute or two on a large address book.
    """
    proc = subprocess.run(["osascript", "-e", _SYNC_SCRIPT], capture_output=True, text=True, timeout=180)
    if proc.returncode != 0:
        return f"FAILED: {proc.stderr.strip() or 'osascript returned nonzero'}"

    existing = _load()
    example = BOOK.parent / "contacts.example.json"
    try:
        if example.exists() and BOOK.exists() and BOOK.read_text() == example.read_text():
            existing = []  # never-customized placeholder book - start fresh
    except OSError:
        pass

    by_name = {p["name"].lower(): p for p in existing}
    added = 0
    for line in proc.stdout.splitlines():
        parts = line.split("\t")
        if not parts or not parts[0].strip():
            continue
        name = parts[0].strip()
        phones = [x.strip() for x in (parts[1] if len(parts) > 1 else "").split(",") if x.strip()]
        emails = [x.strip() for x in (parts[2] if len(parts) > 2 else "").split(",") if x.strip()]
        if not phones and not emails:
            continue
        key = name.lower()
        if key in by_name:
            continue
        entry: dict = {"name": name, "aliases": [name.split()[0].lower()]}
        if phones:
            entry["imessage"] = phones[0]
        if emails:
            entry["email"] = emails[0]
        by_name[key] = entry
        added += 1

    BOOK.parent.mkdir(parents=True, exist_ok=True)
    BOOK.write_text(json.dumps({"people": list(by_name.values())}, indent=2))
    audit("contact_sync", added=added, total=len(by_name))
    return f"Synced from macOS Contacts: added {added} new, {len(by_name)} total in the book."


if __name__ == "__main__":
    mcp.run()
