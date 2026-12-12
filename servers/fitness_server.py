#!/usr/bin/env python3
"""Gym tracker: structured workout log, streaks, per-exercise progress/PRs,
and Apple Health daily stats (imported by scripts/health_import.py).

Workouts live in logs/workouts.jsonl; older free-text "workout" journal
entries are counted in stats too, so nothing logged before this is lost.
"""
from __future__ import annotations

import json
import sys
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from lib.guard import audit  # noqa: E402

from mcp.server.mcpserver import MCPServer  # noqa: E402

mcp = MCPServer("fitness")
_BASE = Path(__file__).resolve().parent.parent
WORKOUTS = _BASE / "logs" / "workouts.jsonl"
JOURNAL = _BASE / "logs" / "journal.jsonl"
HEALTH = _BASE / "config" / "health_daily.json"


def _read_jsonl(path: Path) -> list[dict]:
    try:
        return [json.loads(l) for l in path.read_text().splitlines() if l.strip()]
    except FileNotFoundError:
        return []


def _all_sessions() -> list[dict]:
    """Structured workouts plus legacy journal workout entries, oldest first."""
    sessions = _read_jsonl(WORKOUTS)
    logged_days = {s["date"] for s in sessions}
    for e in _read_jsonl(JOURNAL):
        d = e.get("ts", "")[:10]
        if e.get("category") == "workout" and d and d not in logged_days:
            sessions.append({"date": d, "type": "workout", "notes": e.get("text", ""), "exercises": []})
    return sorted(sessions, key=lambda s: s["date"])


@mcp.tool()
def log_workout(workout_type: str, exercises: list[dict] | None = None, duration_min: int = 0,
                notes: str = "", day: str = "") -> str:
    """Log a gym session. Use this (not the journal) whenever the user reports a workout.

    workout_type: e.g. "push", "pull", "legs", "upper", "full body", "cardio", "basketball".
    exercises: list of {"name": "bench press", "sets": 3, "reps": 8, "weight": 185} -
      weight in lb; for cardio use {"name": "run", "distance_mi": 2, "minutes": 18}.
      Normalize names (e.g. "bench" -> "bench press") so progress lines up over time.
    day: "YYYY-MM-DD" if it wasn't today.
    """
    entry = {"date": day or date.today().isoformat(), "type": workout_type.strip().lower(),
             "duration_min": duration_min, "exercises": exercises or [], "notes": notes.strip(),
             "logged_at": datetime.now().isoformat(timespec="seconds")}
    for ex in entry["exercises"]:
        ex["name"] = str(ex.get("name", "")).strip().lower()
    WORKOUTS.parent.mkdir(parents=True, exist_ok=True)
    with WORKOUTS.open("a") as fh:
        fh.write(json.dumps(entry) + "\n")
    audit("workout_logged", type=entry["type"], exercises=len(entry["exercises"]))

    prs = []
    for ex in entry["exercises"]:
        if ex.get("weight"):
            prev = [e.get("weight", 0) for s in _all_sessions()[:-1] for e in s.get("exercises", [])
                    if e.get("name") == ex["name"]]
            if prev and ex["weight"] > max(prev):
                prs.append(f"{ex['name']} {ex['weight']} lb (old best {max(prev)})")
    msg = f"Logged {entry['type']} on {entry['date']}" + (f" ({len(entry['exercises'])} exercises)" if entry["exercises"] else "")
    return msg + (". NEW PR: " + "; ".join(prs) if prs else ".")


@mcp.tool()
def workout_stats(days: int = 30) -> str:
    """Summary for the last N days: sessions, streaks, split by type, days
    since each type, and weekly average."""
    sessions = _all_sessions()
    if not sessions:
        return "No workouts logged yet."
    today = date.today()
    cutoff = (today - timedelta(days=days)).isoformat()
    recent = [s for s in sessions if s["date"] >= cutoff]
    active_days = sorted({s["date"] for s in sessions})

    streak, d = 0, today  # consecutive days, allowing today to not be done yet
    if d.isoformat() not in active_days:
        d -= timedelta(days=1)
    while d.isoformat() in active_days:
        streak += 1
        d -= timedelta(days=1)

    def days_in_week(start: date) -> int:
        return len({x for x in active_days if start.isoformat() <= x < (start + timedelta(days=7)).isoformat()})

    # consecutive weeks with 3+ training days; the current week only counts
    # once it gets there, and never breaks the streak while still in progress
    wk = today - timedelta(days=today.weekday())
    week_streak = 1 if days_in_week(wk) >= 3 else 0
    wk -= timedelta(days=7)
    while days_in_week(wk) >= 3:
        week_streak += 1
        wk -= timedelta(days=7)

    by_type = Counter(s["type"] for s in recent)
    last_by_type = {}
    for s in sessions:
        last_by_type[s["type"]] = s["date"]
    since = ", ".join(f"{t} {(today - date.fromisoformat(d)).days}d ago" for t, d in
                      sorted(last_by_type.items(), key=lambda kv: kv[1], reverse=True)[:6])
    return (f"Last {days} days: {len(recent)} sessions on {len({s['date'] for s in recent})} days "
            f"(~{len(recent) / max(days / 7, 1):.1f}/week). Split: "
            + ", ".join(f"{t} x{n}" for t, n in by_type.most_common())
            + f".\nDaily streak: {streak} day(s). Weeks in a row with 3+ sessions: {week_streak}."
            + f"\nLast done: {since}.")


@mcp.tool()
def exercise_progress(exercise: str) -> str:
    """History and personal record for one lift, e.g. "bench press"."""
    name = exercise.strip().lower()
    rows = [(s["date"], e) for s in _all_sessions() for e in s.get("exercises", []) if name in e.get("name", "")]
    if not rows:
        return f"No logged sets for {exercise!r} yet."
    lines = [f"{d}: {e.get('sets', '?')}x{e.get('reps', '?')} @ {e.get('weight', '?')} lb" for d, e in rows[-12:]]
    best = max(rows, key=lambda r: (r[1].get("weight") or 0, r[1].get("reps") or 0))
    first, last = rows[0][1].get("weight"), rows[-1][1].get("weight")
    change = f" Change since first log: {first} -> {last} lb." if first and last else ""
    return (f"{exercise}: PR {best[1].get('weight')} lb x{best[1].get('reps')} on {best[0]}.{change}\n"
            + "\n".join(lines))


@mcp.tool()
def health_summary(days: int = 7) -> str:
    """Apple Health daily stats (steps, sleep, active calories, exercise
    minutes, Watch/iPhone workouts) from the latest import. Needs the user to
    export Health data from his iPhone - see the health_import notes."""
    try:
        data = json.loads(HEALTH.read_text())
    except Exception:
        return ("No Apple Health data imported yet. On the iPhone: Health app -> profile picture -> "
                "Export All Health Data -> AirDrop the export.zip to the Mac; Jarvis imports it from "
                "Downloads automatically within ~30 min.")
    daily = data.get("daily", {})
    keys = sorted(daily)[-days:]
    if not keys:
        return "Health import has no recent days."
    lines = []
    for k in keys:
        d = daily[k]
        parts = [f"{d.get('steps', 0):,} steps"]
        if d.get("sleep_hours"):
            parts.append(f"{d['sleep_hours']:.1f}h sleep")
        if d.get("active_kcal"):
            parts.append(f"{d['active_kcal']:.0f} active kcal")
        if d.get("exercise_min"):
            parts.append(f"{d['exercise_min']:.0f} exercise min")
        if d.get("workouts"):
            parts.append("workouts: " + ", ".join(d["workouts"]))
        lines.append(f"{k}: " + ", ".join(parts))
    return f"Apple Health (exported {data.get('exported', '?')}):\n" + "\n".join(lines)


if __name__ == "__main__":
    mcp.run()
