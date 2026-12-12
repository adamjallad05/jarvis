"""Promise tracker: things the owner said he'd do, and things others said they'd do for him.

Stored in config/promises.json (gitignored with the rest of config/). The email
scan adds and closes promises through the memory server's track_promise /
close_promise tools; scripts/email_scan.py texts reminders the day before a
promise is due, on the day, and once two days after if it's still open.
"""
from __future__ import annotations

import json
import uuid
from datetime import date, datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
FILE = BASE / "config" / "promises.json"
REMIND_OFFSETS = (-1, 0, 2)   # days relative to due date
EXPIRE_AFTER_DAYS = 14        # open promises this far past due are dropped from reminders


def _load() -> list[dict]:
    try:
        return json.loads(FILE.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return []


def _save(items: list[dict]) -> None:
    FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(items, indent=1, ensure_ascii=False))
    tmp.replace(FILE)


def _parse_due(due: str) -> date | None:
    try:
        return date.fromisoformat(due.strip()[:10]) if due else None
    except ValueError:
        return None


def add(direction: str, who: str, what: str, due: str = "", source: str = "") -> dict:
    direction = "mine" if direction.strip().lower() in {"mine", "me", "i", "owner", "made"} else "theirs"
    items = _load()
    key = (direction, who.strip().lower(), what.strip().lower())
    for p in items:  # same promise seen again (e.g. a reminder email) -> update, don't duplicate
        if p["status"] == "open" and (p["direction"], p["who"].lower(), p["what"].lower()) == key:
            if due and _parse_due(due):
                p["due"] = due[:10]
            _save(items)
            return p
    p = {"id": uuid.uuid4().hex[:6], "direction": direction, "who": who.strip(), "what": what.strip(),
         "due": due[:10] if _parse_due(due) else "", "source": source.strip()[:200],
         "created": datetime.now().isoformat(timespec="minutes"), "status": "open", "reminded": []}
    items.append(p)
    _save(items)
    return p


def close(pid: str, status: str = "kept", note: str = "") -> dict | None:
    items = _load()
    for p in items:
        if p["id"] == pid.strip():
            p["status"] = status if status in {"kept", "dropped"} else "kept"
            p["closed"] = datetime.now().isoformat(timespec="minutes")
            if note:
                p["note"] = note[:200]
            _save(items)
            return p
    return None


def open_items() -> list[dict]:
    return [p for p in _load() if p["status"] == "open"]


def describe(p: dict) -> str:
    due = f" by {p['due']}" if p.get("due") else ""
    if p["direction"] == "mine":
        return f"[{p['id']}] you promised {p['who']}: {p['what']}{due}"
    return f"[{p['id']}] {p['who']} promised you: {p['what']}{due}"


def due_reminders(today: date, mark: bool = True) -> list[str]:
    """Reminder lines for today. With mark=True they're recorded as sent so each
    fires once; pass mark=False to preview, then call mark_reminded(today) after
    the text actually went out."""
    items = _load()
    lines, changed = [], False
    for p in items:
        d = _parse_due(p.get("due", ""))
        if p["status"] != "open" or not d:
            continue
        offset = (today - d).days
        if offset > EXPIRE_AFTER_DAYS:
            continue
        if offset not in REMIND_OFFSETS or today.isoformat() in p.get("reminded", []):
            continue
        when = {-1: "tomorrow", 0: "today"}.get(offset, f"{offset} days ago")
        if p["direction"] == "mine":
            lines.append(f"You told {p['who']} you'd {p['what']} - due {when}.")
        elif offset > 0:
            lines.append(f"{p['who']} said they'd {p['what']} by {d:%b %-d} - did it happen?")
        else:
            lines.append(f"{p['who']} said they'd {p['what']} - due {when}.")
        if mark:
            p.setdefault("reminded", []).append(today.isoformat())
            changed = True
    if changed:
        _save(items)
    return lines


def mark_reminded(today: date) -> None:
    due_reminders(today, mark=True)


if __name__ == "__main__":
    for p in open_items():
        print(describe(p))
