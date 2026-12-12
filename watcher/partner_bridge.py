#!/usr/bin/env python3
"""your partner's assistant on its own WhatsApp number, via Kapso (official Cloud API).

Same polling design as watcher/kapso_bridge.py, but a separate number and a
separate brain (lib/partner_assistant.py) that has no access to anything of the owner's.
Only your partner's phone (config/partner.json "phone") is answered; everyone else is logged
and ignored.

- Messages are batched: a burst of forwards (or forwards + "what do I need to
  do?") is answered once, after the burst goes quiet.
- Chat exports (WhatsApp > chat > Export chat, without media) are read too.
- Reminders are sent from here. WhatsApp only allows free-form messages within
  24h of her last message; outside it, a reminder goes out as the approved
  template PARTNER_REMINDER_TEMPLATE if set, otherwise it waits for her next text.

.env: KAPSO_API_KEY, PARTNER_KAPSO_PHONE_NUMBER_ID, optional PARTNER_REMINDER_TEMPLATE
(utility template, one body variable) and PARTNER_TEMPLATE_LANG (default en_US).
Run: .venv/bin/python watcher/partner_bridge.py   (--once to poll a single time)
"""
from __future__ import annotations

import io
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from dotenv import load_dotenv

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
sys.path.insert(0, str(BASE / "watcher"))
load_dotenv(BASE / ".env")
from lib import partner_assistant as partner  # noqa: E402
from lib.guard import audit  # noqa: E402
from kapso_bridge import _api, _digits, send  # noqa: E402

STATE_FILE = BASE / "watcher" / "partner_state.json"
POLL_SECONDS = 4
QUIET_TEXT = 6          # answer a plain text after this many quiet seconds
QUIET_FORWARDS = 20     # wait longer while she's still forwarding a batch
MAX_EXPORT_CHARS = 150_000
MAX_DOWNLOAD = 20 * 1024 * 1024
HISTORY_TURNS = 8
RATE_LIMIT_PER_HOUR = 40
WINDOW = timedelta(hours=23, minutes=50)   # a little inside WhatsApp's 24h

PARTNER_WA = _digits(partner.CFG.get("phone", ""))


def _load_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text())
    except Exception:
        # First run: only answer messages from now on, never replay history.
        return {"since": datetime.now(timezone.utc).isoformat(timespec="seconds"), "seen": [], "sent": [],
                "pending": [], "history": [], "held": [], "last_inbound": None}


def _save_state(state: dict) -> None:
    state["seen"] = state["seen"][-300:]
    state["sent"] = [t for t in state["sent"] if t > time.time() - 3600]
    state["history"] = state["history"][-HISTORY_TURNS * 2:]
    STATE_FILE.write_text(json.dumps(state))


def _download(m: dict, pid: str) -> bytes:
    url = (m.get("kapso") or {}).get("media_url")
    if not url:
        media_id = (m.get("document") or {}).get("id")
        url = _api("GET", f"{media_id}", query={"phone_number_id": pid}).get("url")
    req = urllib.request.Request(url, headers={"X-API-Key": os.environ["KAPSO_API_KEY"]})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read(MAX_DOWNLOAD + 1)[:MAX_DOWNLOAD]


def _export_text(raw: bytes, filename: str) -> str:
    """Text of a WhatsApp chat export (.txt, or the .zip iPhones produce)."""
    if raw[:2] == b"PK":
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            txt = [i for i in z.infolist() if i.filename.endswith(".txt")]
            if not txt:
                return ""
            with z.open(max(txt, key=lambda i: i.file_size)) as fh:
                raw = fh.read(MAX_EXPORT_CHARS * 4)
    text = raw.decode("utf-8", "replace")
    return text[-MAX_EXPORT_CHARS:]   # most recent part if it's huge


def _to_item(m: dict, pid: str) -> dict | None:
    kind = m.get("type")
    forwarded = bool((m.get("context") or {}).get("forwarded") or (m.get("context") or {}).get("frequently_forwarded"))
    text = ((m.get("text") or {}).get("body") or "").strip()
    if kind == "text" and text:
        return {"kind": "forward" if forwarded else "text", "text": text}
    if kind == "document":
        doc = m.get("document") or {}
        name = doc.get("filename") or "file"
        if not re.search(r"\.(txt|zip)$", name, re.I):
            return {"kind": "note", "text": f"[She sent a file I can't read: {name}]"}
        try:
            body = _export_text(_download(m, pid), name)
        except Exception as e:
            audit("partner_download_error", error=str(e)[:200])
            body = ""
        if not body:
            return {"kind": "note", "text": f"[She sent {name} but it couldn't be opened]"}
        return {"kind": "export", "text": body, "name": name}
    caption = ((m.get(kind) or {}) if isinstance(m.get(kind), dict) else {}).get("caption") or \
        (m.get("kapso") or {}).get("content") or ""
    return {"kind": "forward" if forwarded else "note", "text": f"[{kind}{': ' + caption if caption else ''}]"}


def _prompt(items: list[dict], held: list[str]) -> str:
    out = []
    for it in items:
        if it["kind"] == "text":
            out.append(f"{partner.NAME}: {it['text']}")
        elif it["kind"] == "forward":
            out.append(f"<forwarded>\n{it['text']}\n</forwarded>")
        elif it["kind"] == "export":
            out.append(f"<chat_export file=\"{it['name']}\">\n{it['text']}\n</chat_export>")
        else:
            out.append(it["text"])
    if not any(it["kind"] == "text" for it in items):
        out.append(f"({partner.NAME} sent only the forwarded/exported material above with no question - summarize it.)")
    if held:
        out.append("(These reminders came due while WhatsApp wouldn't let you message her - put them at the top "
                   "of your reply: " + "; ".join(held) + ")")
    return "\n\n".join(out)


def _history_text(state: dict) -> str:
    if not state["history"]:
        return ""
    return "Earlier in this chat:\n" + "\n".join(state["history"]) + "\n\nNew:\n"


def _answer(pid: str, state: dict) -> None:
    if len(state["sent"]) >= RATE_LIMIT_PER_HOUR:
        audit("partner_rate_limited")
        state["pending"] = []
        return
    items, held = state["pending"], state["held"]
    last = state["last_inbound"]
    partner.CONTEXT.update(last_inbound=datetime.fromisoformat(last) if last else None,
                       has_template=bool(os.environ.get("PARTNER_REMINDER_TEMPLATE")))
    audit("partner_request", items=len(items), kinds=sorted({i["kind"] for i in items}))
    try:
        text = partner.reply(_history_text(state), _prompt(items, held))
    except Exception as e:
        audit("partner_error", error=str(e)[:200])
        text = ""
    text = text or "Sorry - I couldn't finish that one. Try again?"
    send(pid, PARTNER_WA, text)
    state["pending"], state["held"] = [], []   # only once delivered
    state["sent"].append(time.time())
    asked = " / ".join(i["text"][:300] for i in items if i["kind"] == "text") or f"[{len(items)} forwarded/exported items]"
    state["history"] += [f"{partner.NAME}: {asked}", f"{partner.ASSISTANT}: {text[:600]}"]
    audit("partner_reply", chars=len(text))


def _send_reminder(pid: str, text: str, state: dict) -> bool:
    """True if delivered now, False if it has to wait for her next message."""
    last = state["last_inbound"]
    if last and datetime.now(timezone.utc) - datetime.fromisoformat(last) < WINDOW:
        send(pid, PARTNER_WA, f"⏰ Reminder: {text}")
        return True
    template = os.environ.get("PARTNER_REMINDER_TEMPLATE")
    if not template:
        return False
    _api("POST", f"{pid}/messages", {
        "messaging_product": "whatsapp", "to": PARTNER_WA, "type": "template",
        "template": {"name": template, "language": {"code": os.environ.get("PARTNER_TEMPLATE_LANG", "en_US")},
                     "components": [{"type": "body", "parameters": [{"type": "text", "text": text[:900]}]}]}})
    return True


def check_reminders(pid: str, state: dict) -> None:
    data = partner.load_data()
    now = datetime.now(timezone.utc)
    changed = False
    for r in list(data["reminders"]):
        due = datetime.fromisoformat(r["due"])
        if due > now:
            continue
        changed = True
        if _send_reminder(pid, r["text"], state):
            audit("partner_reminder_sent")
        else:
            state["held"].append(f"{r['text']} (was due {partner._local(r['due'])})")
            audit("partner_reminder_held")
        if r.get("repeat"):
            step = timedelta(days=7 if r["repeat"] == "weekly" else 1)
            while due <= now:
                due += step
            r["due"] = due.isoformat()
        else:
            data["reminders"].remove(r)
    if changed:
        partner.save_data(data)


def poll(pid: str, state: dict) -> None:
    res = _api("GET", f"{pid}/messages", query={"direction": "inbound", "since": state["since"], "limit": 50})
    msgs = sorted(res.get("data", []), key=lambda m: int(m.get("timestamp") or 0))
    for m in msgs:
        mid = m.get("id")
        if not mid or mid in state["seen"]:
            continue
        state["seen"].append(mid)
        sender = _digits(m.get("from") or (m.get("kapso") or {}).get("phone_number") or "")
        if sender[-10:] != PARTNER_WA[-10:]:  # Kapso may omit the country code
            audit("partner_ignored", sender=sender[-4:], type=m.get("type"))
            continue
        item = _to_item(m, pid)
        if item:
            item["at"] = time.time()
            state["pending"].append(item)
        state["last_inbound"] = datetime.now(timezone.utc).isoformat()
    if msgs:
        last = max(int(m.get("timestamp") or 0) for m in msgs)
        # small overlap so nothing at the boundary is missed; "seen" dedupes
        state["since"] = (datetime.fromtimestamp(last, timezone.utc) - timedelta(seconds=5)).isoformat(timespec="seconds")

    if state["pending"]:
        quiet = time.time() - max(i["at"] for i in state["pending"])
        forwarding = any(i["kind"] in ("forward", "export") for i in state["pending"])
        if quiet >= (QUIET_FORWARDS if forwarding else QUIET_TEXT):
            _answer(pid, state)
    check_reminders(pid, state)
    _save_state(state)


def main() -> None:
    if not os.environ.get("KAPSO_API_KEY"):
        sys.exit("KAPSO_API_KEY missing from .env")
    if not PARTNER_WA:
        sys.exit('config/partner.json needs "phone"')
    pid = os.environ.get("PARTNER_KAPSO_PHONE_NUMBER_ID")
    if not pid:
        sys.exit("PARTNER_KAPSO_PHONE_NUMBER_ID missing from .env - set up her number in Kapso first")
    if pid == os.environ.get("KAPSO_PHONE_NUMBER_ID"):
        sys.exit("PARTNER_KAPSO_PHONE_NUMBER_ID is Jarvis's number - she needs her own")
    state = _load_state()
    print(f"Partner bridge polling phone_number_id {pid} every {POLL_SECONDS}s; answering only {partner.NAME}.", flush=True)
    while True:
        try:
            poll(pid, state)
        except urllib.error.HTTPError as e:
            audit("partner_http_error", code=e.code)
            print(f"HTTP {e.code}: {e.read()[:200]!r}", flush=True)
            time.sleep(60 if e.code == 429 else POLL_SECONDS * 3)
        except Exception as e:
            audit("partner_bridge_error", error=str(e)[:200])
            print(f"error: {e}", flush=True)
            time.sleep(POLL_SECONDS * 3)
        if "--once" in sys.argv:
            break
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    main()
