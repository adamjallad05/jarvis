"""Who this Jarvis belongs to.

Everything personal - name, where Jarvis texts you, your phone number, home
location - lives in config/owner.json (gitignored), so the code itself can be
shared. Copy config/owner.example.json to config/owner.json and fill it in.

  python3 lib/owner.py env    prints OWNER_* shell variables (for scripts/*.sh)
"""
from __future__ import annotations

import json
import shlex
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
OWNER_FILE = BASE / "config" / "owner.json"

try:
    _o = json.loads(OWNER_FILE.read_text())
except FileNotFoundError:
    raise SystemExit(f"Missing {OWNER_FILE} - copy config/owner.example.json to "
                     "config/owner.json and fill in your details.")

NAME: str = _o["name"]
FULL_NAME: str = _o.get("full_name") or NAME
IMESSAGE: str = _o["imessage"]          # where Jarvis texts you (Apple ID email or phone)
PHONE: str = _o.get("phone", "")        # your cell, for wake-up calls / find my phone
TIMEZONE: str = _o.get("timezone", "UTC")
AREA_CODE: str = str(_o.get("area_code", ""))
PARTNER: str = _o.get("partner", "")

_home = _o.get("home") or {}
HOME_LABEL: str = _home.get("label", "home")
HOME: tuple[float, float] = (_home.get("lat") or 0.0, _home.get("lon") or 0.0)

_school = _o.get("school") or {}
SCHOOL: str = _school.get("short") or _school.get("name") or ""   # "" = not a student
SCHOOL_NAME: str = _school.get("name") or SCHOOL
SCHOOL_LOC: tuple[float, float] | None = (
    (_school["lat"], _school["lon"]) if _school.get("lat") is not None and _school.get("lon") is not None else None
)


def fill(text: str) -> str:
    """Substitute {NAME}, {IMESSAGE}, ... placeholders in prompt templates."""
    for key, val in {
        "NAME": NAME, "FULL_NAME": FULL_NAME, "IMESSAGE": IMESSAGE, "PHONE": PHONE,
        "TIMEZONE": TIMEZONE, "HOME_LABEL": HOME_LABEL, "SCHOOL": SCHOOL,
        "PARTNER": PARTNER or "them", "BASE": str(BASE),
    }.items():
        text = text.replace("{" + key + "}", val)
    return text


if __name__ == "__main__" and sys.argv[1:] == ["env"]:
    for key, val in {
        "OWNER_NAME": NAME, "OWNER_IMESSAGE": IMESSAGE, "OWNER_TZ": TIMEZONE,
        "OWNER_HOME_LABEL": HOME_LABEL, "OWNER_HOME_LAT": HOME[0], "OWNER_HOME_LON": HOME[1],
    }.items():
        print(f"{key}={shlex.quote(str(val))}")
