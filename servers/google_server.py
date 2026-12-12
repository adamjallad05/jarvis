#!/usr/bin/env python3
"""Gmail + Google Calendar MCP server. Official API, OAuth, no scraping."""
from __future__ import annotations

import base64
import os
import sys
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from lib.guard import Halted, _project_path, audit, guard_send, record_send, wrap_untrusted  # noqa: E402

from google.auth.transport.requests import Request  # noqa: E402
from google.oauth2.credentials import Credentials  # noqa: E402
from google_auth_oauthlib.flow import InstalledAppFlow  # noqa: E402
from googleapiclient.discovery import build  # noqa: E402
from mcp.server.mcpserver import MCPServer  # noqa: E402

mcp = MCPServer("google")

SCOPES = [
    "https://www.googleapis.com/auth/gmail.modify",
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/calendar",
]
_BASE = Path(__file__).resolve().parent.parent
SECRETS = _project_path("GOOGLE_CLIENT_SECRETS", _BASE / "config" / "google_client_secret.json")
TOKEN = _project_path("GOOGLE_TOKEN_STORE", _BASE / "config" / "google_token.json")
_svc: dict = {}


def _creds() -> Credentials:
    creds = None
    if TOKEN.exists():
        creds = Credentials.from_authorized_user_file(str(TOKEN), SCOPES)
    if creds and creds.valid:
        return creds
    if creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())
    else:
        if not SECRETS.exists():
            raise RuntimeError(f"{SECRETS} missing. See SETUP.md for the Google OAuth step.")
        creds = InstalledAppFlow.from_client_secrets_file(str(SECRETS), SCOPES).run_local_server(port=0)
    TOKEN.parent.mkdir(parents=True, exist_ok=True)
    TOKEN.write_text(creds.to_json())
    return creds


def _api(name: str, ver: str):
    if name not in _svc:
        _svc[name] = build(name, ver, credentials=_creds(), cache_discovery=False)
    return _svc[name]


# ---------------- Gmail ----------------

@mcp.tool()
def search_email(query: str = "is:unread", limit: int = 20) -> str:
    """Search Gmail using normal Gmail query syntax (from:, subject:, newer_than:2d...)."""
    g = _api("gmail", "v1")
    res = g.users().messages().list(userId="me", q=query, maxResults=limit).execute()
    ids = [m["id"] for m in res.get("messages", [])]
    out = []
    for mid in ids:
        m = g.users().messages().get(userId="me", id=mid, format="metadata",
                                     metadataHeaders=["From", "Subject", "Date"]).execute()
        h = {x["name"]: x["value"] for x in m["payload"].get("headers", [])}
        out.append(f"[{mid}] {h.get('Date','')} | {h.get('From','')} | {h.get('Subject','(no subject)')}\n    {m.get('snippet','')}")
    audit("gmail_search", query=query, count=len(out))
    return wrap_untrusted("\n".join(out)) if out else f"No mail matching {query!r}."


@mcp.tool()
def read_email(message_id: str) -> str:
    """Read one email in full by its id (from search_email)."""
    g = _api("gmail", "v1")
    m = g.users().messages().get(userId="me", id=message_id, format="full").execute()
    h = {x["name"]: x["value"] for x in m["payload"].get("headers", [])}

    def walk(part) -> str:
        if part.get("mimeType") == "text/plain" and part.get("body", {}).get("data"):
            return base64.urlsafe_b64decode(part["body"]["data"]).decode("utf-8", "replace")
        for p in part.get("parts", []) or []:
            got = walk(p)
            if got:
                return got
        return ""

    body = walk(m["payload"]) or m.get("snippet", "")
    audit("gmail_read", message_id=message_id)
    return wrap_untrusted(f"From: {h.get('From')}\nSubject: {h.get('Subject')}\nDate: {h.get('Date')}\n\n{body}")


@mcp.tool()
def send_email(to: str, subject: str, body: str, cc: str = "") -> str:
    """Send an email from your Gmail account."""
    try:
        guard_send("gmail", to, f"{subject} :: {body}")
    except Halted as exc:
        return f"REFUSED: {exc}"
    msg = EmailMessage()
    msg["To"], msg["Subject"] = to, subject
    if cc:
        msg["Cc"] = cc
    msg.set_content(body)
    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
    _api("gmail", "v1").users().messages().send(userId="me", body={"raw": raw}).execute()
    record_send("gmail", to)
    return f"Email sent to {to}."


def _build_reply(message_id: str, body: str) -> tuple[str, dict] | str:
    """(recipient, {raw, threadId}) for an in-thread reply, or a REFUSED string."""
    g = _api("gmail", "v1")
    orig = g.users().messages().get(userId="me", id=message_id, format="metadata",
                                    metadataHeaders=["From", "To", "Reply-To", "Subject", "Message-ID", "References"]).execute()
    h = {x["name"].lower(): x["value"] for x in orig["payload"].get("headers", [])}
    me = g.users().getProfile(userId="me").execute()["emailAddress"].lower()
    own = me in h.get("from", "").lower()
    to = h.get("to", "") if own else (h.get("reply-to") or h.get("from", ""))
    if not to or (me in to.lower() and "," not in to):
        return f"REFUSED: this reply would only go to yourself ({to or 'no recipient'})."
    subject = h.get("subject", "")
    msg = EmailMessage()
    msg["To"] = to
    msg["Subject"] = subject if subject.lower().startswith("re:") else f"Re: {subject}"
    if h.get("message-id"):
        msg["In-Reply-To"] = h["message-id"]
        msg["References"] = (h.get("references", "") + " " + h["message-id"]).strip()
    msg.set_content(body)
    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
    return to, {"raw": raw, "threadId": orig["threadId"]}


@mcp.tool()
def reply_email(message_id: str, body: str) -> str:
    """Reply in-thread to an email (by id from search_email), to its sender.
    Replying to one of your own sent emails (a follow-up) goes to its original recipients."""
    built = _build_reply(message_id, body)
    if isinstance(built, str):
        return built
    to, payload = built
    try:
        guard_send("gmail", to, body)
    except Halted as exc:
        return f"REFUSED: {exc}"
    _api("gmail", "v1").users().messages().send(userId="me", body=payload).execute()
    record_send("gmail", to)
    return f"Replied to {to}."


@mcp.tool()
def draft_reply(message_id: str, body: str) -> str:
    """Save an in-thread reply as a Gmail DRAFT (never sends). The owner reviews
    and sends it himself from Gmail. Use for emails that need his reply."""
    built = _build_reply(message_id, body)
    if isinstance(built, str):
        return built
    to, payload = built
    _api("gmail", "v1").users().drafts().create(userId="me", body={"message": payload}).execute()
    audit("gmail_draft_created", recipient=to)
    return f"Draft reply to {to} saved in Gmail Drafts (not sent)."


# ---------------- Calendar ----------------

def events_between(start: datetime, end: datetime, calendar_id: str = "primary") -> list[dict]:
    """Plain helper for scripts (not a tool): timed + all-day events in a window,
    as {"id", "summary", "start"/"end" (aware datetimes, or None for all-day), "location"}."""
    res = _api("calendar", "v3").events().list(
        calendarId=calendar_id, timeMin=start.astimezone(timezone.utc).isoformat(),
        timeMax=end.astimezone(timezone.utc).isoformat(), singleEvents=True, orderBy="startTime",
        maxResults=100,
    ).execute()
    out = []
    for e in res.get("items", []):
        dt, end_dt = e["start"].get("dateTime"), e.get("end", {}).get("dateTime")
        out.append({"id": e["id"], "summary": e.get("summary", "(untitled)"),
                    "start": datetime.fromisoformat(dt) if dt else None,
                    "end": datetime.fromisoformat(end_dt) if end_dt else None,
                    "location": e.get("location", "")})
    return out


@mcp.tool()
def upcoming_events(days: int = 7, calendar_id: str = "primary") -> str:
    """What's on your calendar for the next N days."""
    c = _api("calendar", "v3")
    now = datetime.now(timezone.utc)
    res = c.events().list(
        calendarId=calendar_id, timeMin=now.isoformat(),
        timeMax=(now + timedelta(days=days)).isoformat(),
        singleEvents=True, orderBy="startTime", maxResults=100,
    ).execute()
    out = []
    for e in res.get("items", []):
        s = e["start"].get("dateTime", e["start"].get("date"))
        out.append(f"{s} | {e.get('summary','(untitled)')} | {e.get('location','')}")
    return "\n".join(out) or f"Nothing scheduled in the next {days} days."


@mcp.tool()
def create_event(summary: str, start_iso: str, end_iso: str,
                 description: str = "", location: str = "", calendar_id: str = "primary") -> str:
    """Create a calendar event. Times are ISO 8601, e.g. 2026-09-20T14:00:00-04:00."""
    body = {
        "summary": summary, "description": description, "location": location,
        "start": {"dateTime": start_iso}, "end": {"dateTime": end_iso},
    }
    ev = _api("calendar", "v3").events().insert(calendarId=calendar_id, body=body).execute()
    audit("calendar_create", summary=summary, start=start_iso)
    return f"Created: {ev.get('htmlLink')}"


@mcp.tool()
def delete_event(event_id: str, calendar_id: str = "primary") -> str:
    """Delete a calendar event by id."""
    _api("calendar", "v3").events().delete(calendarId=calendar_id, eventId=event_id).execute()
    audit("calendar_delete", event_id=event_id)
    return f"Deleted {event_id}."


if __name__ == "__main__":
    mcp.run()
