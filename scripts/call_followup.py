#!/usr/bin/env python3
"""Waits for a Vapi call to end, then texts its outcome.

Spawned detached by servers/phone_server.py's place_call with
<call_id> <recipient> <reply_to>. Polls every 10s, gives up after 30 min.
"""
from __future__ import annotations

import json
import os
import ssl
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import certifi

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
from dotenv import load_dotenv  # noqa: E402

load_dotenv(BASE / ".env")
from lib.guard import audit  # noqa: E402

SSL_CTX = ssl.create_default_context(cafile=certifi.where())  # python.org build has no CA bundle

_SEND_SCRIPT = """
on run {targetBuddy, targetMessage}
  tell application "Messages"
    set svc to 1st account whose service type = iMessage
    try
      set theBuddy to participant targetBuddy of svc
      send targetMessage to theBuddy
    on error
      send targetMessage to buddy targetBuddy of svc
    end try
  end tell
end run
"""


def _get(call_id: str) -> dict:
    req = urllib.request.Request(f"https://api.vapi.ai/call/{call_id}",
                                 headers={"Authorization": f"Bearer {os.environ['VAPI_API_KEY']}",
                                          "User-Agent": "jarvis-personal-agent/1.0"})
    with urllib.request.urlopen(req, timeout=30, context=SSL_CTX) as r:
        return json.loads(r.read())


def main() -> None:
    call_id, recipient, reply_to = sys.argv[1:4]
    deadline = time.time() + 30 * 60
    call: dict = {}
    while time.time() < deadline:
        try:
            call = _get(call_id)
        except Exception as exc:
            audit("call_followup_poll_error", call_id=call_id, error=str(exc))
        if call.get("status") == "ended":
            # the summary lands a few seconds after the call ends
            if not (call.get("analysis") or {}).get("summary"):
                time.sleep(10)
                try:
                    call = _get(call_id)
                except Exception:
                    pass
            break
        time.sleep(10)

    summary = (call.get("analysis") or {}).get("summary")
    reason = call.get("endedReason", "unknown")
    if call.get("status") != "ended":
        text = f"Call to {recipient}: still not finished after 30 min, stopped tracking it (id {call_id})."
    elif summary:
        text = f"Call to {recipient} done: {summary}"
    elif call.get("transcript"):
        tail = call["transcript"].strip()[-600:]
        text = f"Call to {recipient} ended ({reason}). How it went:\n{tail}"
    else:
        text = f"Call to {recipient} ended ({reason}) - nobody talked (no answer or voicemail?)."
    subprocess.run(["osascript", "-e", _SEND_SCRIPT, reply_to, text], capture_output=True, timeout=30)
    audit("call_finished", call_id=call_id, ended_reason=reason, reply_to=reply_to)


if __name__ == "__main__":
    main()
