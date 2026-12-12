"""SQLite state for cloud Jarvis: chat history, the Mac task queue, the
memory snapshot pushed from the Mac, and seen WhatsApp message ids.

Lives on the server's persistent volume (DATA_DIR, /data on Fly)."""
from __future__ import annotations

import json
import os
import sqlite3
import time
import uuid
from pathlib import Path

DB_PATH = Path(os.environ.get("DATA_DIR", "./data")) / "jarvis_cloud.db"
HISTORY_TURNS = 12
HISTORY_MAX_AGE_SECONDS = 12 * 3600


def _con() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.executescript("""
        CREATE TABLE IF NOT EXISTS history (number TEXT, ts REAL, role TEXT, text TEXT);
        CREATE TABLE IF NOT EXISTS tasks (id TEXT PRIMARY KEY, created REAL, text TEXT,
                                          status TEXT DEFAULT 'queued', result TEXT);
        CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE IF NOT EXISTS seen (id TEXT PRIMARY KEY, ts REAL);
    """)
    return con


# ---------- dedupe (Meta retries webhooks) ----------

def first_time_seen(message_id: str) -> bool:
    with _con() as con:
        con.execute("DELETE FROM seen WHERE ts < ?", (time.time() - 7 * 86400,))
        try:
            con.execute("INSERT INTO seen VALUES (?, ?)", (message_id, time.time()))
            return True
        except sqlite3.IntegrityError:
            return False


# ---------- per-number chat history ----------

def history(number: str) -> list[dict]:
    with _con() as con:
        rows = con.execute(
            "SELECT role, text FROM history WHERE number = ? AND ts > ? ORDER BY ts DESC LIMIT ?",
            (number, time.time() - HISTORY_MAX_AGE_SECONDS, HISTORY_TURNS * 2)).fetchall()
    turns = [{"role": r["role"], "content": r["text"]} for r in reversed(rows)]
    while turns and turns[0]["role"] != "user":  # the API needs a user turn first
        turns.pop(0)
    return turns


def record(number: str, user_text: str, reply: str) -> None:
    now = time.time()
    with _con() as con:
        con.execute("INSERT INTO history VALUES (?, ?, 'user', ?)", (number, now, user_text))
        con.execute("INSERT INTO history VALUES (?, ?, 'assistant', ?)", (number, now + 0.001, reply))


# ---------- tasks for the Mac ----------

def queue_task(text: str) -> str:
    task_id = uuid.uuid4().hex[:12]
    with _con() as con:
        con.execute("INSERT INTO tasks (id, created, text) VALUES (?, ?, ?)", (task_id, time.time(), text))
    return task_id


def queued_tasks() -> list[dict]:
    with _con() as con:
        return [dict(r) for r in con.execute(
            "SELECT id, created, text FROM tasks WHERE status = 'queued' ORDER BY created").fetchall()]


def finish_task(task_id: str, result: str) -> bool:
    with _con() as con:
        cur = con.execute("UPDATE tasks SET status = 'done', result = ? WHERE id = ? AND status = 'queued'",
                          (result[:2000], task_id))
        return cur.rowcount == 1


# ---------- key/value: memory snapshot, Mac heartbeat ----------

def put(key: str, value) -> None:
    with _con() as con:
        con.execute("INSERT OR REPLACE INTO kv VALUES (?, ?)", (key, json.dumps(value)))


def get(key: str, default=None):
    with _con() as con:
        row = con.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
    return json.loads(row["value"]) if row else default
