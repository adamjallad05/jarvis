#!/usr/bin/env python3
"""Jarvis's own WhatsApp number, via Kapso (official WhatsApp Cloud API).

Polls Kapso for new inbound messages every few seconds - no webhook, so the
Mac needs no public URL or tunnel. Only the owner's phone (config/owner.json
"phone") is answered; everyone else is logged and ignored. Each message runs
through ./jarvis and the reply goes back on WhatsApp.

.env: KAPSO_API_KEY (required), KAPSO_PHONE_NUMBER_ID (defaults to the sandbox).
Run: .venv/bin/python watcher/kapso_bridge.py   (--once to poll a single time)
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from dotenv import load_dotenv

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
sys.path.insert(0, str(BASE / "watcher"))
load_dotenv(BASE / ".env")
from lib import owner  # noqa: E402
from lib.guard import audit  # noqa: E402
from imessage_watcher import (MAX_MESSAGE_AGE_SECONDS, _final_text, _history_block,  # noqa: E402
                              _record_history, _run_jarvis)

HISTORY_KEY = "whatsapp"  # this chat's key in watcher/history.json (read by memory_review.py)

API = "https://api.kapso.ai/meta/whatsapp/v24.0"
SANDBOX_PHONE_NUMBER_ID = os.environ.get("KAPSO_PHONE_NUMBER_ID", "")
STATE_FILE = BASE / "watcher" / "kapso_state.json"
POLL_SECONDS = 4
MAX_REPLY = 4000
RATE_LIMIT_PER_HOUR = 30


def _digits(s: str) -> str:
    return re.sub(r"\D", "", s or "")


OWNER_WA = _digits(owner.PHONE)


def _api(method: str, path: str, body: dict | None = None, query: dict | None = None) -> dict:
    url = f"{API}/{path}"
    if query:
        url += "?" + "&".join(f"{k}={urllib.parse.quote(str(v))}" for k, v in query.items())
    req = urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body else None,
                                 headers={"X-API-Key": os.environ["KAPSO_API_KEY"],
                                          "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read() or b"{}")


def send(pid: str, to: str, text: str) -> None:
    _api("POST", f"{pid}/messages", {"messaging_product": "whatsapp", "recipient_type": "individual",
                                     "to": to, "type": "text", "text": {"body": text[:MAX_REPLY]}})


def _load_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text())
    except Exception:
        # First run: only answer messages from now on, never replay history.
        return {"since": datetime.now(timezone.utc).isoformat(timespec="seconds"), "seen": [], "sent": []}


def _save_state(state: dict) -> None:
    state["seen"] = state["seen"][-300:]
    state["sent"] = [t for t in state["sent"] if t > time.time() - 3600]
    STATE_FILE.write_text(json.dumps(state))


def _prompt(text: str) -> str:
    return (f"This request is from {owner.NAME} himself, sent to your own WhatsApp number (Kapso). "
            f"Do NOT reply via iMessage or the whatsapp tool - your final answer is sent back to him "
            f"on this WhatsApp chat automatically, so just end with the reply text itself (plain text, "
            f"no markdown tables). Carry out the request as usual.\n\nRequest: {text}")


def poll(pid: str, state: dict) -> None:
    res = _api("GET", f"{pid}/messages", query={"direction": "inbound", "since": state["since"], "limit": 50})
    msgs = sorted(res.get("data", []), key=lambda m: int(m.get("timestamp") or 0))
    for m in msgs:
        mid = m.get("id")
        if not mid or mid in state["seen"]:
            continue
        state["seen"].append(mid)
        sender = _digits(m.get("from") or (m.get("kapso") or {}).get("phone_number") or "")
        text = ((m.get("text") or {}).get("body") or (m.get("kapso") or {}).get("content") or "").strip()
        if sender[-10:] != OWNER_WA[-10:]:  # Kapso may omit the country code
            audit("kapso_ignored", sender=sender[-4:], type=m.get("type"))
            continue
        age = time.time() - int(m.get("timestamp") or 0)
        if age > MAX_MESSAGE_AGE_SECONDS:
            # Sent while the bridge was down; acting on it now replays a stale request.
            audit("kapso_skipped_old", age_min=int(age / 60))
            continue
        if not text:
            send(pid, sender, "I can only read text messages here for now.")
            continue
        if len(state["sent"]) >= RATE_LIMIT_PER_HOUR:
            audit("kapso_rate_limited")
            continue
        audit("kapso_request", chars=len(text))
        reply = _final_text(_run_jarvis(_history_block(HISTORY_KEY) + _prompt(text))) or "Sorry - I couldn't finish that one. Try again?"
        send(pid, sender, reply)
        _record_history(HISTORY_KEY, text, reply)
        state["sent"].append(time.time())
        audit("kapso_reply", chars=len(reply))
        _save_state(state)
    if msgs:
        last = max(int(m.get("timestamp") or 0) for m in msgs)
        # small overlap so nothing at the boundary is missed; "seen" dedupes
        state["since"] = (datetime.fromtimestamp(last, timezone.utc) - timedelta(seconds=5)).isoformat(timespec="seconds")
    _save_state(state)


def main() -> None:
    if not os.environ.get("KAPSO_API_KEY"):
        sys.exit("KAPSO_API_KEY missing from .env")
    if not OWNER_WA:
        sys.exit('config/owner.json needs "phone"')
    pid = os.environ.get("KAPSO_PHONE_NUMBER_ID", SANDBOX_PHONE_NUMBER_ID)
    state = _load_state()
    print(f"Kapso bridge polling phone_number_id {pid} every {POLL_SECONDS}s; answering only the owner.", flush=True)
    while True:
        try:
            poll(pid, state)
        except urllib.error.HTTPError as e:
            audit("kapso_http_error", code=e.code)
            print(f"HTTP {e.code}: {e.read()[:200]!r}", flush=True)
            time.sleep(60 if e.code == 429 else POLL_SECONDS * 3)
        except Exception as e:
            audit("kapso_error", error=str(e)[:200])
            print(f"error: {e}", flush=True)
            time.sleep(POLL_SECONDS * 3)
        if "--once" in sys.argv:
            break
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    main()
