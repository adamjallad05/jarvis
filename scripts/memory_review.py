#!/usr/bin/env python3
"""Nightly self-learning: reviews the day's Jarvis conversations and saves
anything worth knowing long-term to memory (config/memory.json), so memory
grows without the owner having to say "remember that". Runs 11:45pm via
com.personalagent.jarvis.memoryreview; does nothing on days with no chats.
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
from lib.guard import audit  # noqa: E402
from lib import owner  # noqa: E402

HISTORY_FILE = BASE / "watcher" / "history.json"


def main() -> None:
    try:
        hist = json.loads(HISTORY_FILE.read_text())
    except Exception:
        return
    cutoff = time.time() - 24 * 3600
    turns = [f"request: {t['request']}\nreply: {t['reply']}"
             for chat in hist.values() for t in chat if t.get("ts", 0) >= cutoff]
    if not turns:
        return
    prompt = (
        "[Nightly memory review - automated, nobody is reading this console and you must not "
        "text anyone] Below are today's conversations people had with you over iMessage. "
        f"Save anything worth knowing long-term with the memory tool's remember: {owner.NAME}'s "
        "preferences, people in his life and who they are, routines, commitments and plans "
        "with dates, places he goes. Skip one-off tasks, anything already in memory (it's in "
        "your prompt), and anything trivial. Update an existing topic rather than adding a "
        "near-duplicate. If nothing qualifies, save nothing.\n\n" + "\n\n".join(turns[-60:])
    )
    out = subprocess.run([str(BASE / "jarvis"), "-c", prompt], cwd=BASE,
                         capture_output=True, text=True, timeout=600).stdout or ""
    audit("memory_review", turns=len(turns), saved=out.count("· remember"))


if __name__ == "__main__":
    main()
