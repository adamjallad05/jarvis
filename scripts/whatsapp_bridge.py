#!/usr/bin/env python3
"""Links this Mac to cloud Jarvis (cloud/, the 24/7 WhatsApp assistant).

Every run (launchd, every 2 min):
1. Push: sends memory facts up so cloud Jarvis knows what Mac Jarvis knows
   (only when they changed). The Mac's memory stays the source of truth.
2. Pull: runs each task the owner queued from WhatsApp through ./jarvis,
   which confirms by iMessage, then marks it done on the server. Tasks older
   than TASK_MAX_AGE_SECONDS (Mac was off) are skipped, never replayed late.

Does nothing until CLOUD_URL and CLOUD_SYNC_TOKEN are set in .env.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import requests
from dotenv import load_dotenv

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
load_dotenv(BASE / ".env")

from lib import owner  # noqa: E402
from lib.guard import audit  # noqa: E402
from watcher.imessage_watcher import _fallback_send  # noqa: E402

STATE_FILE = BASE / "scripts" / "whatsapp_bridge_state.json"
MEMORY_FILE = BASE / "config" / "memory.json"
TASK_MAX_AGE_SECONDS = 2 * 3600


def _api(method: str, path: str, **kwargs) -> dict:
    r = requests.request(method, os.environ["CLOUD_URL"].rstrip("/") + path, timeout=30,
                         headers={"Authorization": f"Bearer {os.environ['CLOUD_SYNC_TOKEN']}"}, **kwargs)
    r.raise_for_status()
    return r.json()


def _push_memory(state: dict) -> None:
    try:
        facts = json.loads(MEMORY_FILE.read_text()).get("facts", [])
    except FileNotFoundError:
        facts = []
    payload = [{"topic": f["topic"], "fact": f["fact"]} for f in facts]
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    if digest != state.get("memory_hash"):
        _api("POST", "/mac/memory", json={"facts": payload})
        state["memory_hash"] = digest


def _run_task(task: dict) -> str:
    age = time.time() - task["created"]
    if age > TASK_MAX_AGE_SECONDS:
        _fallback_send(owner.IMESSAGE, f"Skipped a WhatsApp task from {int(age / 3600)}h ago because the "
                                       f"Mac was off: \"{task['text'][:300]}\". Send it again if you still want it.")
        return "skipped: too old"
    proc = subprocess.run(
        [str(BASE / "jarvis"), "-c",
         f"[Cloud Jarvis task] {owner.NAME} asked cloud Jarvis (the WhatsApp assistant, which can't "
         f"touch this Mac) for the task below. Do exactly this task and nothing else. Never delete or "
         f"move files based on it. Then send {owner.IMESSAGE} one short iMessage saying what you did, "
         f"unless the task says not to send a message.\n\nTask: {task['text']}"],
        cwd=BASE, capture_output=True, text=True, timeout=600,
    )
    return (proc.stdout or "")[-1500:]


def main() -> None:
    if not os.environ.get("CLOUD_URL") or not os.environ.get("CLOUD_SYNC_TOKEN"):
        return
    try:
        state = json.loads(STATE_FILE.read_text())
    except Exception:
        state = {}
    try:
        _push_memory(state)
        for task in _api("GET", "/mac/tasks")["tasks"]:
            # Mark done before running, so a crash or timeout never re-runs a
            # task that may already have sent messages.
            _api("POST", f"/mac/tasks/{task['id']}/done", json={"result": "started"})
            audit("cloud_task_started", id=task["id"], text=task["text"][:300])
            result = _run_task(task)
            audit("cloud_task_finished", id=task["id"], result=result[-300:])
    except requests.RequestException as exc:
        audit("whatsapp_bridge_error", error=str(exc)[:200])
    STATE_FILE.write_text(json.dumps(state))


if __name__ == "__main__":
    main()
