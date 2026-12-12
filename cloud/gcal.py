"""Google Calendar for cloud Jarvis, using the same OAuth token as the Mac
(config/google_token.json, passed in as the GOOGLE_TOKEN_JSON secret)."""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build

SCOPES = ["https://www.googleapis.com/auth/calendar"]
TZ = ZoneInfo(os.environ.get("OWNER_TIMEZONE", "UTC"))


def _service():
    creds = Credentials.from_authorized_user_info(json.loads(os.environ["GOOGLE_TOKEN_JSON"]), SCOPES)
    if not creds.valid:
        creds.refresh(Request())
    return build("calendar", "v3", credentials=creds, cache_discovery=False)


def list_events(days: int = 7, start_date: str = "") -> str:
    start = (datetime.fromisoformat(start_date).replace(tzinfo=TZ) if start_date
             else datetime.now(TZ).replace(hour=0, minute=0, second=0, microsecond=0))
    end = start + timedelta(days=max(1, min(days, 31)))
    items = _service().events().list(
        calendarId="primary", timeMin=start.isoformat(), timeMax=end.isoformat(),
        singleEvents=True, orderBy="startTime", maxResults=100).execute().get("items", [])
    if not items:
        return "No events in that range."
    lines = []
    for e in items:
        s = e["start"].get("dateTime")
        when = (datetime.fromisoformat(s).astimezone(TZ).strftime("%a %b %-d %-I:%M %p") if s
                else f"{e['start'].get('date')} (all day)")
        lines.append(f"{when} | {e.get('summary', '(no title)')}"
                     + (f" | {e['location']}" if e.get("location") else ""))
    return "\n".join(lines)


def create_event(title: str, start: str, end: str = "", location: str = "", description: str = "") -> str:
    """start/end are local ISO datetimes ("2026-10-05T14:00") or dates ("2026-10-05") for all-day."""
    if "T" in start:
        s = datetime.fromisoformat(start).replace(tzinfo=TZ)
        e = datetime.fromisoformat(end).replace(tzinfo=TZ) if end else s + timedelta(hours=1)
        body = {"start": {"dateTime": s.isoformat()}, "end": {"dateTime": e.isoformat()}}
        when = s.strftime("%a %b %-d %-I:%M %p")
    else:
        day = datetime.fromisoformat(start).date()
        body = {"start": {"date": day.isoformat()}, "end": {"date": (day + timedelta(days=1)).isoformat()}}
        when = f"{day.strftime('%a %b %-d')} (all day)"
    body.update(summary=title, location=location, description=description)
    _service().events().insert(calendarId="primary", body=body).execute()
    return f"Added: {title}, {when}."
