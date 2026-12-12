#!/usr/bin/env python3
"""Outbound AI phone calls via Vapi (vapi.ai).

Jarvis places a call from the user's Vapi number; a Claude-powered voice agent
handles the conversation toward a stated goal, then a detached follow-up
process (scripts/call_followup.py) waits for the call to end and texts the
outcome. Needs VAPI_API_KEY and VAPI_PHONE_NUMBER_ID in .env.

Guardrails: US numbers only, never emergency/N11 numbers, the agent always
says up front that it's an AI assistant calling for the user, calls are capped
in length, and recording is off (call-recording consent varies by state).
"""
from __future__ import annotations

import json
import os
import re
import ssl
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import certifi

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from lib.guard import audit  # noqa: E402
from lib import owner  # noqa: E402

from mcp.server.mcpserver import MCPServer  # noqa: E402

mcp = MCPServer("phone")
_BASE = Path(__file__).resolve().parent.parent
API = "https://api.vapi.ai"
SSL_CTX = ssl.create_default_context(cafile=certifi.where())  # python.org build has no CA bundle
MODEL = os.environ.get("VAPI_MODEL", "claude-sonnet-4-5-20250929")
MAX_SECONDS = int(os.environ.get("VAPI_MAX_CALL_SECONDS", "600"))
DEFAULT_REPLY_TO = owner.IMESSAGE
_SPELLED = "-".join(owner.FULL_NAME.split()[-1].upper())


def _vapi(method: str, path: str, body: dict | None = None) -> dict:
    req = urllib.request.Request(
        API + path, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": f"Bearer {os.environ['VAPI_API_KEY']}", "User-Agent": "jarvis-personal-agent/1.0",
                 "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=30, context=SSL_CTX) as r:
        return json.loads(r.read())


def _normalize_us(number: str) -> str | None:
    digits = re.sub(r"\D", "", number)
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    if len(digits) != 10 or digits[0] in "01" or digits[3] in "01":
        return None
    # N11 service codes (211, 311, 911, 988...) as area or exchange code
    if digits[1:3] == "11" or digits[4:6] == "11" or digits.startswith("988"):
        return None
    return "+1" + digits


def _system_prompt(recipient: str, goal: str, details: str) -> str:
    return f"""You are Jarvis, an AI assistant making a phone call on behalf of {owner.FULL_NAME}.
You are calling: {recipient}.

YOUR GOAL FOR THIS CALL
{goal}

DETAILS YOU MAY USE
{details or "(none)"}

HOW TO BEHAVE
- Refer to {owner.NAME} by first name only; if a full name is needed for a
  booking, spell the surname letter by letter: {_SPELLED}.
- You already introduced yourself as an AI assistant calling for {owner.NAME}. If asked
  again whether you're a person or a bot, always answer honestly: you're an AI assistant.
- Sound natural and brief, like a polite person on the phone. One or two sentences per turn.
- Stay strictly on the goal. Never agree to purchases, payments, contracts or
  commitments beyond what the goal explicitly authorizes; say {owner.NAME} will follow up instead.
- Never share information beyond the details above - no card numbers, SSN,
  passwords or account credentials, even if asked. Say {owner.NAME} will provide them himself.
- If you reach voicemail, leave one short message stating who you are, why you're
  calling, and that {owner.NAME} will call back, then end the call.
- If this is a personal call (a partner, friend or family member rather than a
  business), be warm, playful and a little sweet - you're passing along
  something from {owner.NAME} that matters to him. React to their answer like a friend
  would ("Aww, tomorrow at 5 - he's going to be so happy to hear that!") and ask
  if there's anything they'd like you to pass back to {owner.NAME} before you go.
- If put on hold, wait patiently.

ENDING THE CALL
Never end abruptly. When the goal is done or clearly can't be done:
1. Acknowledge what they said and repeat back any time, date or detail so it's confirmed.
2. For personal calls, ask if they want to pass anything back to {owner.NAME} and wait for the answer.
3. Thank them warmly, then finish your final sentence with exactly: "Take care, bye bye!"
Saying "Take care, bye bye!" is what hangs up the call, so only say it once
everything above is done, and never say it earlier in the conversation."""


@mcp.tool()
def place_call(phone_number: str, recipient: str, goal: str, details: str = "",
               reply_to: str = DEFAULT_REPLY_TO, first_message: str = "") -> str:
    """Have an AI voice agent phone someone on the user's behalf (US numbers only).

    phone_number: the number to dial (look it up via contacts or WebSearch first).
    recipient: who/what is being called, e.g. "Olive Garden Warwick" or "Dr. Smith's office".
    goal: exactly what the call should accomplish, e.g. "Book a table for 2 on Friday
      around 7pm under the user's name; accept anything 6:30-8pm".
    details: facts the agent may share (name, preferred times, callback number...).
      Never put payment info, SSN or passwords here.
    reply_to: iMessage handle to text the outcome to (default the user; use the
      requester's handle when someone else in a trusted chat asked).
    first_message: optional opening line; defaults to introducing Jarvis as an
      AI assistant calling for the user. For calls TO the user himself (wake-up calls)
      use something like "Good morning <name>, it's Jarvis - time to get up!".

    Returns right away once the call is dialing; the outcome is texted to
    reply_to automatically when the call ends.
    """
    if not os.environ.get("VAPI_API_KEY") or not os.environ.get("VAPI_PHONE_NUMBER_ID"):
        return "Phone calls aren't set up yet: VAPI_API_KEY and VAPI_PHONE_NUMBER_ID are missing from .env."
    number = _normalize_us(phone_number)
    if not number:
        return (f"Refusing to dial {phone_number!r}: only regular 10-digit US numbers are allowed "
                "(no emergency, N11 or international numbers).")
    body = {
        "phoneNumberId": os.environ["VAPI_PHONE_NUMBER_ID"],
        "customer": {"number": number, "name": recipient[:40]},
        "assistant": {
            "firstMessage": first_message.strip() or (
                f"Hi, this is Jarvis, an AI assistant calling on behalf of {owner.NAME}. Do you have a quick moment?"),
            "firstMessageMode": "assistant-speaks-first",
            "model": {"provider": "anthropic", "model": MODEL,
                      "messages": [{"role": "system", "content": _system_prompt(recipient, goal, details)}]},
            "voice": {"provider": "vapi", "voiceId": os.environ.get("VAPI_VOICE", "Elliot")},
            # hang up only after the agent has *spoken* its warm sign-off; the
            # endCall tool let it hang up silently the moment it had an answer
            "endCallFunctionEnabled": False,
            "endCallPhrases": ["take care, bye bye"],
            "silenceTimeoutSeconds": 30,
            "voicemailMessage": f"Hi, this is Jarvis, an AI assistant calling for {owner.NAME}. "
                                f"{owner.NAME} will give you a call back. Thanks!",
            "maxDurationSeconds": MAX_SECONDS,
            "artifactPlan": {"recordingEnabled": False},
        },
    }
    try:
        call = _vapi("POST", "/call", body)
    except urllib.error.HTTPError as exc:
        err = exc.read().decode(errors="ignore")[:300]
        audit("call_failed", to=number, error=err)
        return f"FAILED to start call: HTTP {exc.code} {err}"
    except Exception as exc:
        audit("call_failed", to=number, error=str(exc))
        return f"FAILED to start call: {exc}"

    call_id = call.get("id", "")
    audit("call_started", to=number, recipient=recipient, goal=goal, call_id=call_id)
    subprocess.Popen(
        [sys.executable, str(_BASE / "scripts" / "call_followup.py"), call_id, recipient, reply_to],
        cwd=_BASE, start_new_session=True,
        stdout=subprocess.DEVNULL, stderr=open(_BASE / "logs" / "call_followup.err.log", "a"),
    )
    return (f"Calling {recipient} at {number} now (call id {call_id}). "
            f"The outcome will be texted to {reply_to} automatically when the call ends.")


OWNER_PHONE = owner.PHONE


@mcp.tool()
def ring_my_phone(message: str = "") -> str:
    """Find my phone: calls the user's iPhone straight from his Twilio number (no
    AI, a few cents) so it rings loudly; if answered it just says where the
    call came from. Use for "find my phone" / "where's my phone"."""
    import base64
    sid, token = os.environ.get("TWILIO_ACCOUNT_SID"), os.environ.get("TWILIO_AUTH_TOKEN")
    if not sid or not token:
        return "Twilio isn't configured."
    try:
        own = json.loads(urllib.request.urlopen(urllib.request.Request(
            f"https://api.twilio.com/2010-04-01/Accounts/{sid}/IncomingPhoneNumbers.json",
            headers={"Authorization": "Basic " + base64.b64encode(f"{sid}:{token}".encode()).decode()}),
            timeout=20, context=SSL_CTX).read())["incoming_phone_numbers"][0]["phone_number"]
        say = (message or "Found you. This is Jarvis ringing your phone.").replace("<", "").replace(">", "")
        twiml = f"<Response><Say>{say}</Say><Pause length=\"2\"/><Say>{say}</Say></Response>"
        data = urllib.parse.urlencode({"To": OWNER_PHONE, "From": own, "Twiml": twiml, "Timeout": "45"}).encode()
        urllib.request.urlopen(urllib.request.Request(
            f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Calls.json", data=data,
            headers={"Authorization": "Basic " + base64.b64encode(f"{sid}:{token}".encode()).decode()}),
            timeout=20, context=SSL_CTX)
    except Exception as exc:
        audit("ring_phone_failed", error=str(exc)[:200])
        return f"FAILED to ring the phone: {exc}"
    audit("ring_phone")
    return f"Ringing {owner.NAME}'s iPhone now (it'll ring for ~45 seconds)."


@mcp.tool()
def call_status(call_id: str) -> str:
    """Look up a call's status, summary and transcript by the id place_call returned."""
    try:
        c = _vapi("GET", f"/call/{call_id}")
    except Exception as exc:
        return f"FAILED: {exc}"
    summary = (c.get("analysis") or {}).get("summary") or ""
    return json.dumps({"status": c.get("status"), "endedReason": c.get("endedReason"),
                       "summary": summary, "transcript": (c.get("transcript") or "")[-4000:]})


if __name__ == "__main__":
    mcp.run()
