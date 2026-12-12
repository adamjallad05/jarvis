"""Prayer times and Sunnah fasting days, computed locally - no network needed.

Prayer times use the standard astronomical method (praytimes.org algorithm)
for the owner's home in config/owner.json. Method and Asr school are set in
owner.json under "prayer", e.g. {"method": "ISNA", "asr": "standard"}.
Defaults: ISNA (Fajr/Isha 15 degrees), standard (Shafi'i) Asr.

Hijri dates use the Umm al-Qura calendar (hijridate). Local moonsighting can
put a month start a day off, so Ramadan/Eid/Arafah dates are flagged as
"confirm with your masjid".

  python3 lib/deen.py            today's prayer times + next 14 days of fasts
"""
from __future__ import annotations

import json
import math
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from hijridate import Gregorian

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from lib import owner  # noqa: E402

METHODS = {  # fajr angle, isha angle (or minutes after maghrib)
    "ISNA": (15.0, 15.0),
    "MWL": (18.0, 17.0),
    "Egypt": (19.5, 17.5),
    "Makkah": (18.5, "90min"),
    "Karachi": (18.0, 18.0),
}
HIJRI_MONTHS = ["Muharram", "Safar", "Rabi al-Awwal", "Rabi al-Thani", "Jumada al-Ula",
                "Jumada al-Akhirah", "Rajab", "Sha'ban", "Ramadan", "Shawwal",
                "Dhul Qa'dah", "Dhul Hijjah"]
PRAYERS = ["fajr", "sunrise", "dhuhr", "asr", "maghrib", "isha"]

_cfg = json.loads(owner.OWNER_FILE.read_text()).get("prayer") or {}
METHOD = _cfg.get("method", "ISNA")
ASR_FACTOR = 2 if _cfg.get("asr", "standard").lower() == "hanafi" else 1
LAT, LON = owner.HOME
TZ = ZoneInfo(owner.TIMEZONE)


# --- prayer times -----------------------------------------------------------

def _dsin(d): return math.sin(math.radians(d))
def _dcos(d): return math.cos(math.radians(d))
def _dtan(d): return math.tan(math.radians(d))
def _darcsin(x): return math.degrees(math.asin(x))
def _darccos(x): return math.degrees(math.acos(x))
def _darctan2(y, x): return math.degrees(math.atan2(y, x))
def _darccot(x): return math.degrees(math.atan(1 / x))
def _fix(a, b): return a - b * math.floor(a / b)


def _sun(jd: float) -> tuple[float, float]:
    """(declination, equation of time) for a Julian date."""
    d = jd - 2451545.0
    g = _fix(357.529 + 0.98560028 * d, 360)
    q = _fix(280.459 + 0.98564736 * d, 360)
    lon = _fix(q + 1.915 * _dsin(g) + 0.020 * _dsin(2 * g), 360)
    e = 23.439 - 0.00000036 * d
    ra = _fix(_darctan2(_dcos(e) * _dsin(lon), _dcos(lon)) / 15, 24)
    return _darcsin(_dsin(e) * _dsin(lon)), q / 15 - ra


def prayer_times(day: date | None = None) -> dict[str, datetime]:
    """Local prayer times for `day` (default today) at the owner's home."""
    day = day or datetime.now(TZ).date()
    jd = (367 * day.year - (7 * (day.year + (day.month + 9) // 12)) // 4
          + (275 * day.month) // 9 + day.day + 1721013.5) - LON / (15 * 24)

    def noon(t): return _fix(12 - _sun(jd + t)[1], 24)

    def angle_time(angle, t, ccw=False):
        decl = _sun(jd + t)[0]
        x = (-_dsin(angle) - _dsin(decl) * _dsin(LAT)) / (_dcos(decl) * _dcos(LAT))
        span = _darccos(max(-1.0, min(1.0, x))) / 15
        return noon(t) + (-span if ccw else span)

    fajr_angle, isha_rule = METHODS.get(METHOD, METHODS["ISNA"])
    decl_asr = _sun(jd + 13 / 24)[0]
    h = {
        "fajr": angle_time(fajr_angle, 5 / 24, ccw=True),
        "sunrise": angle_time(0.833, 6 / 24, ccw=True),
        "dhuhr": noon(12 / 24),
        "asr": angle_time(-_darccot(ASR_FACTOR + _dtan(abs(LAT - decl_asr))), 13 / 24),
        "maghrib": angle_time(0.833, 18 / 24),
    }
    h["isha"] = (h["maghrib"] + int(isha_rule[:-3]) / 60 if isinstance(isha_rule, str)
                 else angle_time(isha_rule, 18 / 24))

    midnight_utc = datetime(day.year, day.month, day.day, tzinfo=ZoneInfo("UTC"))
    out = {}
    for name in PRAYERS:
        utc_hours = h[name] - LON / 15  # solar time -> UTC
        out[name] = (midnight_utc + timedelta(hours=utc_hours, seconds=30)).astimezone(TZ).replace(second=0, microsecond=0)
    return out


# --- fasting calendar -------------------------------------------------------

def hijri(day: date) -> tuple[int, int, int]:
    h = Gregorian(day.year, day.month, day.day).to_hijri()
    return h.year, h.month, h.day


def hijri_label(day: date) -> str:
    y, m, d = hijri(day)
    return f"{d} {HIJRI_MONTHS[m - 1]} {y}"


def fasting_info(day: date) -> dict:
    """Why `day` is a fasting day. Keys: reasons (list), forbidden (str|None),
    obligatory (bool), confirm (bool: moonsighting-sensitive date)."""
    _, m, d = hijri(day)
    reasons: list[str] = []
    info = {"reasons": reasons, "forbidden": None, "obligatory": False, "confirm": False}

    if m == 10 and d == 1:
        info.update(forbidden="Eid al-Fitr - fasting not allowed", confirm=True)
        return info
    if m == 12 and d == 10:
        info.update(forbidden="Eid al-Adha - fasting not allowed", confirm=True)
        return info
    if m == 12 and d in (11, 12, 13):
        info.update(forbidden="Days of Tashreeq - fasting not allowed", confirm=True)
        return info

    if m == 9:
        reasons.append("Ramadan")
        info.update(obligatory=True, confirm=d in (1, 29, 30))
        return info
    if m == 12 and d == 9:
        reasons.append("Day of Arafah")
        info["confirm"] = True
    elif m == 12 and d <= 8:
        reasons.append("first days of Dhul Hijjah")
    if m == 1 and d == 10:
        reasons.append("Ashura")
    if m == 1 and d == 9:
        reasons.append("Tasu'a (day before Ashura)")
    if m == 10 and d >= 2:
        reasons.append("six days of Shawwal (any 6)")
    if d in (13, 14, 15):
        reasons.append("White Day")
    wd = day.weekday()
    if wd == 0:
        reasons.append("Monday")
    elif wd == 3:
        reasons.append("Thursday")
    return info


def fasting_days(start: date, days: int) -> list[tuple[date, dict]]:
    """Every day in the range that's a fast (or a forbidden day worth knowing)."""
    out = []
    for i in range(days):
        d = start + timedelta(days=i)
        info = fasting_info(d)
        if info["reasons"] or info["forbidden"]:
            out.append((d, info))
    return out


def describe(day: date, info: dict) -> str:
    when = f"{day:%a %b} {day.day} ({hijri_label(day)})"
    if info["forbidden"]:
        text = f"{when}: {info['forbidden']}"
    else:
        text = f"{when}: " + " + ".join(info["reasons"]) + (" - obligatory" if info["obligatory"] else "")
    return text + (" - confirm date with your masjid" if info["confirm"] else "")


def fmt(t: datetime) -> str:
    return t.strftime("%-I:%M %p")


if __name__ == "__main__":
    today = datetime.now(TZ).date()
    print(f"{owner.HOME_LABEL} - {METHOD}, {'Hanafi' if ASR_FACTOR == 2 else 'standard'} Asr - {hijri_label(today)}")
    for name, t in prayer_times(today).items():
        print(f"  {name:8} {fmt(t)}")
    print("\nNext 14 days:")
    for d, info in fasting_days(today, 14):
        print("  " + describe(d, info))
