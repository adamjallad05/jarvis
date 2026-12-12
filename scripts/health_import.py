#!/usr/bin/env python3
"""Imports an Apple Health export into config/health_daily.json.

On the iPhone: Health -> profile picture -> Export All Health Data, then
AirDrop export.zip to this Mac. This job (every 30 min) notices a new
export*.zip in ~/Downloads, stream-parses export.xml and keeps per-day
steps, sleep, active calories, exercise minutes and workouts for the last
180 days. iPhone and Watch both record steps/energy, so each metric uses the
single source with the highest daily total instead of double-counting.
"""
from __future__ import annotations

import json
import sys
import zipfile
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from xml.etree.ElementTree import iterparse

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
from lib.guard import audit  # noqa: E402

OUT = BASE / "config" / "health_daily.json"
STATE = BASE / "scripts" / "health_import_state.json"
DAYS = 180
QUANTITIES = {"HKQuantityTypeIdentifierStepCount": "steps",
              "HKQuantityTypeIdentifierActiveEnergyBurned": "active_kcal",
              "HKQuantityTypeIdentifierAppleExerciseTime": "exercise_min"}


def _latest_export() -> Path | None:
    zips = sorted((Path.home() / "Downloads").glob("export*.zip"), key=lambda p: p.stat().st_mtime)
    return zips[-1] if zips else None


def _parse(zpath: Path) -> dict:
    cutoff = (datetime.now() - timedelta(days=DAYS)).strftime("%Y-%m-%d")
    per_source = defaultdict(lambda: defaultdict(lambda: defaultdict(float)))  # metric -> day -> source -> total
    workouts = defaultdict(list)
    with zipfile.ZipFile(zpath) as zf:
        xml_name = next(n for n in zf.namelist() if n.endswith("/export.xml") or n == "export.xml")
        with zf.open(xml_name) as fh:
            for _, el in iterparse(fh, events=("end",)):
                if el.tag == "Record":
                    a = el.attrib
                    t, start = a.get("type"), a.get("startDate", "")[:10]
                    if start >= cutoff:
                        if t in QUANTITIES:
                            per_source[QUANTITIES[t]][start][a.get("sourceName", "")] += float(a.get("value", 0))
                        elif t == "HKCategoryTypeIdentifierSleepAnalysis" and "Asleep" in a.get("value", ""):
                            s = datetime.fromisoformat(a["startDate"][:19])
                            e = datetime.fromisoformat(a["endDate"][:19])
                            per_source["sleep_hours"][a["endDate"][:10]][a.get("sourceName", "")] += (e - s).total_seconds() / 3600
                elif el.tag == "Workout":
                    a = el.attrib
                    if a.get("startDate", "")[:10] >= cutoff:
                        kind = a.get("workoutActivityType", "").replace("HKWorkoutActivityType", "")
                        mins = float(a.get("duration", 0) or 0)
                        workouts[a["startDate"][:10]].append(f"{kind} {mins:.0f}min")
                el.clear()
    daily = defaultdict(dict)
    for metric, days in per_source.items():
        for day, sources in days.items():
            daily[day][metric] = round(max(sources.values()), 2)
    for day, w in workouts.items():
        daily[day]["workouts"] = w
    return {k: daily[k] for k in sorted(daily)}


def main() -> None:
    z = _latest_export()
    if not z:
        return
    sig = f"{z}:{z.stat().st_mtime}"
    try:
        if json.loads(STATE.read_text()).get("last") == sig:
            return
    except Exception:
        pass
    try:
        daily = _parse(z)
    except Exception as exc:
        audit("health_import_failed", file=z.name, error=str(exc)[:200])
        return
    OUT.write_text(json.dumps({"exported": datetime.fromtimestamp(z.stat().st_mtime).strftime("%Y-%m-%d"),
                               "daily": daily}))
    STATE.write_text(json.dumps({"last": sig}))
    audit("health_imported", file=z.name, days=len(daily))


if __name__ == "__main__":
    main()
