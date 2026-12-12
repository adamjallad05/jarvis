#!/usr/bin/env python3
"""Sign Jarvis in to Google again (Gmail + Calendar).

Only needed if the login is revoked (the Google app has been "In production"
since 13 Nov 2026, so it no longer expires weekly). Opens a browser tab, waits
for you to approve, then saves config/google_token.json.
"""
import json
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE / "servers"))

from google_auth_oauthlib.flow import InstalledAppFlow  # noqa: E402

import google_server  # noqa: E402

creds = InstalledAppFlow.from_client_secrets_file(str(google_server.SECRETS), google_server.SCOPES).run_local_server(
    port=0, timeout_seconds=600, authorization_prompt_message="Opening Google sign-in in your browser...")
google_server.TOKEN.write_text(creds.to_json())
state_file = BASE / "scripts" / "google_login_check_state.json"  # read by google_login_check.py
state_file.write_text(json.dumps({"login_at": time.time()}))
print("Signed in. Saved", google_server.TOKEN)
