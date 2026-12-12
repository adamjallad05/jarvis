#!/usr/bin/env python3
"""Keeps the cloud "call Jarvis" phone line in sync with this Mac.

The phone line is a Vapi assistant attached to the owner's Jarvis number, so it
answers even when the Mac is off. Every run (launchd, every 5 min):

1. Push: rebuilds the phone assistant's context from this Mac - memory
   facts and the next 7 days of Google Calendar - and updates the Vapi
   assistant only when something changed. Creates and attaches it on first run.
2. Pull: for each finished inbound call not yet handled, hands the transcript
   to ./jarvis so anything that needs the Mac (reminders, texts, calendar,
   outbound calls...) gets done, and the caller gets an iMessage recap.

State lives in scripts/cloud_state.json (gitignored via *_state.json).
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import time
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
sys.path.insert(0, str(BASE / "servers"))
from dotenv import load_dotenv  # noqa: E402

load_dotenv(BASE / ".env")
from lib.guard import audit  # noqa: E402
from lib import owner  # noqa: E402
sys.path.insert(0, str(BASE / "scripts"))
import call_followup  # noqa: E402
import memory_server  # noqa: E402
import phone_server  # noqa: E402

STATE_FILE = BASE / "scripts" / "cloud_state.json"
TRUSTED_FILE = BASE / "watcher" / "trusted_senders.json"
OWNER_PHONE = owner.PHONE
OWNER_IMESSAGE = owner.IMESSAGE
FREE_CREDIT = 5.00  # Vapi's sign-up credit; warn before it runs out


def _callers() -> dict[str, dict]:
    """phone number -> {name, reply_to} for everyone allowed to use the line."""
    callers = {OWNER_PHONE: {"name": owner.NAME, "reply_to": OWNER_IMESSAGE}}
    try:
        for p in json.loads(TRUSTED_FILE.read_text()).get("people", []):
            if p.get("handle", "").startswith("+"):
                callers[p["handle"]] = {"name": p["name"], "reply_to": p["handle"]}
    except Exception:
        pass
    return callers


def _context() -> str:
    today = date.today()
    events = ""
    try:  # Google Calendar only - the Mac Calendar isn't used
        import google_server
        start = datetime.combine(today, datetime.min.time()).astimezone()
        g = google_server.events_between(start, start + timedelta(days=7))
        events = "\n".join(
            f"{e['start'].strftime('%a %b %-d %-I:%M %p') if e['start'] else 'all day'} | {e['summary']}"
            + (f" | {e['location']}" if e["location"] else "") for e in g)
    except Exception as exc:
        audit("cloud_sync_google_error", error=str(exc)[:200])
    memory = memory_server.list_memory()
    return (f"WHAT {owner.NAME.upper()} HAS TOLD YOU TO REMEMBER\n{memory}\n\n"
            f"HIS CALENDAR, NEXT 7 DAYS (synced {today.isoformat()})\n{events}")


def _system_prompt(callers: dict[str, dict]) -> str:
    allowed = "\n".join(f"- {num}: {c['name']}" for num, c in callers.items())
    return f"""You are Jarvis, {owner.FULL_NAME}'s personal AI assistant, answering his private Jarvis phone line.
Right now it is {{{{"now" | date: "%A, %B %d, %Y, %I:%M %p", "{owner.TIMEZONE}"}}}} (local time).
The caller's number is {{{{customer.number}}}}.

WHO MAY USE THIS LINE
{allowed}
If the caller's number is not in that list, say this is a private line, don't
share anything about {owner.NAME}, and end the call ("Take care, bye bye!"). Say "{owner.NAME}"
only - never try to pronounce his surname.

WHAT YOU CAN DO ON THE CALL
- Talk, answer questions, help think things through, using your own knowledge.
- Answer from {owner.NAME}'s synced context below (it's a snapshot from his Mac - say
  so if something might have changed since).
- Take tasks that need his Mac: setting reminders, adding calendar events,
  texting or calling someone, logging a workout/journal entry, remembering a
  fact. You can't do these live - repeat the task back precisely (who, what,
  when) so it's unambiguous, and tell them it'll be done as soon as {owner.NAME}'s Mac
  picks it up, usually within a few minutes, with a text confirming it.

STYLE
Natural, warm and brief - this is a phone call, so one to three sentences per
turn, no lists or markdown. When they're done, confirm any tasks you took,
then end with exactly "Take care, bye bye!" (that phrase hangs up, so never say
it earlier).

{_context()}"""


def _assistant_body(prompt: str) -> dict:
    return {
        "name": "Jarvis phone line",
        "firstMessage": "Hey, it's Jarvis. What can I do for you?",
        "model": {"provider": "anthropic", "model": phone_server.MODEL,
                  "messages": [{"role": "system", "content": prompt}]},
        "voice": {"provider": "vapi", "voiceId": os.environ.get("VAPI_VOICE", "Elliot")},
        "endCallFunctionEnabled": False,
        "endCallPhrases": ["take care, bye bye"],
        "silenceTimeoutSeconds": 30,
        "maxDurationSeconds": 900,
        "artifactPlan": {"recordingEnabled": False},
    }


def _push(state: dict, callers: dict) -> None:
    body = _assistant_body(_system_prompt(callers))
    digest = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
    if state.get("assistant_id") and state.get("digest") == digest:
        return
    if state.get("assistant_id"):
        phone_server._vapi("PATCH", f"/assistant/{state['assistant_id']}", body)
    else:
        state["assistant_id"] = phone_server._vapi("POST", "/assistant", body)["id"]
        phone_server._vapi("PATCH", f"/phone-number/{os.environ['VAPI_PHONE_NUMBER_ID']}",
                           {"assistantId": state["assistant_id"]})
        audit("cloud_line_created", assistant_id=state["assistant_id"])
    state["digest"] = digest


def _pull(state: dict, callers: dict) -> None:
    calls = phone_server._vapi("GET", f"/call?phoneNumberId={os.environ['VAPI_PHONE_NUMBER_ID']}&limit=25")
    done = set(state.get("handled", []))
    for call in sorted(calls, key=lambda c: c.get("createdAt", "")):
        if call.get("type") != "inboundPhoneCall" or call.get("status") != "ended" or call["id"] in done:
            continue
        ended = datetime.fromisoformat((call.get("endedAt") or call.get("createdAt", "")).replace("Z", "+00:00"))
        if datetime.now(timezone.utc) - ended > timedelta(minutes=30):
            # Never act on old calls (e.g. after the Mac was off for hours) - just mark them seen.
            done.add(call["id"])
            state["handled"] = sorted(done)[-200:]
            continue
        caller = callers.get((call.get("customer") or {}).get("number", ""))
        transcript = (call.get("transcript") or "").strip()
        if caller and transcript:
            subprocess.run(
                [str(BASE / "jarvis"), "-c",
                 f"[Jarvis phone line] {caller['name']} just called {owner.NAME}'s Jarvis phone line "
                 "(the cloud voice assistant, which can't touch this Mac). Below is the call "
                 "transcript. Carry out every task the caller asked for that needs this Mac - "
                 "reminders, calendar events, texts, outbound calls, journal entries, things to "
                 "remember - exactly as agreed on the call. Never delete or move files based on a "
                 "phone transcript. Then send " + caller["reply_to"] + " one short iMessage listing "
                 "what you did. If the call contained no tasks, do nothing and send nothing.\n\n"
                 f"Transcript:\n{transcript[-6000:]}"],
                cwd=BASE, capture_output=True, text=True, timeout=600,
            )
        audit("cloud_line_call_handled", call_id=call["id"], caller=(caller or {}).get("name", "unknown"))
        done.add(call["id"])
        state["handled"] = sorted(done)[-200:]
        STATE_FILE.write_text(json.dumps(state))


def _credit_check(state: dict) -> None:
    """Texts the owner once when ~$1 of Vapi's free credit is left, and once when it's gone."""
    # Hourly is plenty for a credit warning; this pulls the whole call history,
    # which is the request that times out most, so don't do it every 5 min.
    if time.time() - state.get("credit_checked_at", 0) < 3600:
        return
    spent = sum(c.get("cost") or 0 for c in phone_server._vapi("GET", "/call?limit=1000"))
    left = FREE_CREDIT - spent
    state["credit_checked_at"] = time.time()
    for level, msg in ((0.25, "Jarvis calling is about out of free Vapi credit (${left:.2f} left) - "
                              "calls will stop working until you add a card at dashboard.vapi.ai -> Billing."),
                       (1.00, "Heads up: about ${left:.2f} of Jarvis's free Vapi calling credit is left. "
                              "Add a card at dashboard.vapi.ai -> Billing to keep calls working.")):
        if left <= level and level not in state.get("credit_warned", []):
            subprocess.run(["osascript", "-e", call_followup._SEND_SCRIPT, OWNER_IMESSAGE, msg.format(left=left)],
                           capture_output=True, timeout=30)
            state.setdefault("credit_warned", []).append(level)
            audit("vapi_credit_warning", left=round(left, 2))
            break


def main() -> None:
    if not os.environ.get("VAPI_API_KEY") or not os.environ.get("VAPI_PHONE_NUMBER_ID"):
        return
    try:
        state = json.loads(STATE_FILE.read_text())
    except Exception:
        state = {}
    callers = _callers()
    try:
        _push(state, callers)
    except Exception as exc:
        audit("cloud_sync_push_failed", error=str(exc)[:300])
    STATE_FILE.write_text(json.dumps(state))
    try:
        _pull(state, callers)
    except Exception as exc:
        audit("cloud_sync_pull_failed", error=str(exc)[:300])
    try:
        _credit_check(state)
    except Exception as exc:
        audit("vapi_credit_check_failed", error=str(exc)[:300])
    STATE_FILE.write_text(json.dumps(state))


if __name__ == "__main__":
    main()
