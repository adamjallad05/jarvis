#!/usr/bin/env python3
"""One-time phone setup: get a Twilio number, import it into Vapi, and save
its Vapi id to .env as VAPI_PHONE_NUMBER_ID. Reads TWILIO_ACCOUNT_SID,
TWILIO_AUTH_TOKEN and VAPI_API_KEY from .env; never prints secrets.

Reuses a number already on the Twilio account; otherwise buys one in the
area code from config/owner.json (on a trial account this uses trial credit).
"""
from __future__ import annotations

import base64
import json
import os
import re
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import certifi
from dotenv import load_dotenv

BASE = Path(__file__).resolve().parent.parent
ENV = BASE / ".env"
load_dotenv(ENV)
sys.path.insert(0, str(BASE))
from lib import owner  # noqa: E402
CTX = ssl.create_default_context(cafile=certifi.where())
UA = "jarvis-personal-agent/1.0"
SID, TOKEN, VAPI = (os.environ.get(k, "") for k in ("TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN", "VAPI_API_KEY"))


def _req(url, data=None, headers=None, method=None):
    req = urllib.request.Request(url, data=data, headers={"User-Agent": UA, **(headers or {})}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30, context=CTX) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as exc:
        sys.exit(f"HTTP {exc.code} from {url.split('?')[0]}: {exc.read().decode(errors='ignore')[:300]}")


def twilio(path, params=None):
    auth = base64.b64encode(f"{SID}:{TOKEN}".encode()).decode()
    url = f"https://api.twilio.com/2010-04-01/Accounts/{SID}/{path}"
    data = urllib.parse.urlencode(params).encode() if params else None
    return _req(url, data, {"Authorization": f"Basic {auth}"})


def main() -> None:
    missing = [k for k, v in (("TWILIO_ACCOUNT_SID", SID), ("TWILIO_AUTH_TOKEN", TOKEN), ("VAPI_API_KEY", VAPI)) if not v]
    if missing:
        sys.exit(f"Missing in .env: {', '.join(missing)}")

    owned = twilio("IncomingPhoneNumbers.json")["incoming_phone_numbers"]
    if owned:
        number = owned[0]["phone_number"]
        print(f"Using existing Twilio number {number}")
    else:
        avail = twilio(f"AvailablePhoneNumbers/US/Local.json?AreaCode={owner.AREA_CODE}&VoiceEnabled=true&PageSize=1")["available_phone_numbers"]
        if not avail:
            avail = twilio("AvailablePhoneNumbers/US/Local.json?VoiceEnabled=true&PageSize=1")["available_phone_numbers"]
        if not avail:
            sys.exit("No US numbers available right now.")
        number = twilio("IncomingPhoneNumbers.json", {"PhoneNumber": avail[0]["phone_number"]})["phone_number"]
        print(f"Got Twilio number {number}")

    existing = _req("https://api.vapi.ai/phone-number", headers={"Authorization": f"Bearer {VAPI}"})
    match = next((p for p in existing if p.get("number") == number), None)
    if match:
        vapi_id = match["id"]
        print("Number already imported into Vapi")
    else:
        vapi_id = _req("https://api.vapi.ai/phone-number", json.dumps({
            "provider": "twilio", "number": number, "twilioAccountSid": SID,
            "twilioAuthToken": TOKEN, "name": "Jarvis",
        }).encode(), {"Authorization": f"Bearer {VAPI}", "Content-Type": "application/json"})["id"]
        print("Imported into Vapi")

    s = ENV.read_text()
    s = re.sub(r"(?m)^VAPI_PHONE_NUMBER_ID=.*$", f"VAPI_PHONE_NUMBER_ID={vapi_id}", s)
    ENV.write_text(s)
    print(f"Saved VAPI_PHONE_NUMBER_ID. Jarvis will call from {number}.")


if __name__ == "__main__":
    main()
