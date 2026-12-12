#!/usr/bin/env python3
"""Instagram MCP server.

Read this before expecting parity with the other platforms.

Meta provides NO API for personal-account DMs. The Instagram Messaging API
requires a Professional (Business or Creator) account linked to a Facebook
Page, the instagram_business_manage_messages scope, and it only exposes
conversations with that business account - plus a 24-hour window for replies.

So this server gives you two real paths and refuses to pretend otherwise:

  1. live_*  - Graph API, works only if you convert to a Professional account.
  2. export_* - reads a "Download Your Information" JSON export. Full DM
     history, zero API, zero risk, but it is a point-in-time snapshot.

Deliberately NOT included: instagrapi / scraping a personal account with your
own password. It violates Meta's terms, and Meta is aggressive about detecting
it - the realistic outcome is a locked or permanently disabled account.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from lib.guard import Halted, audit, guard_send, record_send, wrap_untrusted  # noqa: E402

from mcp.server.mcpserver import MCPServer  # noqa: E402

mcp = MCPServer("instagram")
GRAPH = "https://graph.facebook.com/v21.0"


def _cfg() -> tuple[str, str]:
    tok = os.environ.get("IG_ACCESS_TOKEN", "")
    acct = os.environ.get("IG_BUSINESS_ACCOUNT_ID", "")
    if not tok or not acct:
        raise RuntimeError(
            "Instagram live access is not configured. It requires a Professional "
            "account + linked Facebook Page. See SETUP.md. For your personal DM "
            "history, use the export_* tools instead."
        )
    return tok, acct


@mcp.tool()
def capability_check() -> str:
    """Explain exactly what Instagram access is and isn't available right now."""
    live = bool(os.environ.get("IG_ACCESS_TOKEN") and os.environ.get("IG_BUSINESS_ACCOUNT_ID"))
    exp = os.environ.get("IG_DYI_EXPORT_DIR", "")
    exp_ok = bool(exp and Path(exp).expanduser().exists())
    return (
        f"Live Graph API (Professional accounts only): {'configured' if live else 'NOT configured'}\n"
        f"DYI export history: {'found at ' + exp if exp_ok else 'NOT configured'}\n\n"
        "Personal-account Instagram DMs have no API. If neither line above says "
        "configured, Jarvis cannot read your Instagram DMs, and no amount of "
        "retrying will change that."
    )


@mcp.tool()
def live_conversations(limit: int = 20) -> str:
    """List Instagram DM threads (Professional accounts only)."""
    tok, acct = _cfg()
    r = requests.get(f"{GRAPH}/{acct}/conversations",
                     params={"platform": "instagram", "access_token": tok, "limit": limit}, timeout=30)
    if r.status_code != 200:
        return f"Graph API error {r.status_code}: {r.text}"
    data = r.json().get("data", [])
    audit("instagram_read", tool="live_conversations", count=len(data))
    return "\n".join(f"thread {c['id']} updated {c.get('updated_time','?')}" for c in data) or "No threads."


@mcp.tool()
def live_read_thread(thread_id: str, limit: int = 40) -> str:
    """Read one Instagram DM thread (Professional accounts only)."""
    tok, _ = _cfg()
    r = requests.get(f"{GRAPH}/{thread_id}/messages",
                     params={"fields": "message,from,created_time", "access_token": tok, "limit": limit}, timeout=30)
    if r.status_code != 200:
        return f"Graph API error {r.status_code}: {r.text}"
    rows = r.json().get("data", [])
    audit("instagram_read", tool="live_read_thread", thread=thread_id, count=len(rows))
    out = [f"{m.get('created_time','')} | {m.get('from',{}).get('username','?')}: {m.get('message','')}" for m in rows]
    return wrap_untrusted("\n".join(reversed(out))) if out else "Empty thread."


@mcp.tool()
def live_send(recipient_id: str, text: str) -> str:
    """Send an Instagram DM (Professional accounts only, 24h reply window applies)."""
    try:
        guard_send("instagram", recipient_id, text)
    except Halted as exc:
        return f"REFUSED: {exc}"
    tok, acct = _cfg()
    r = requests.post(f"{GRAPH}/{acct}/messages",
                      params={"access_token": tok},
                      json={"recipient": {"id": recipient_id}, "message": {"text": text}}, timeout=30)
    if r.status_code != 200:
        return f"FAILED {r.status_code}: {r.text}"
    record_send("instagram", recipient_id)
    return f"DM sent to {recipient_id}."


def _export_root() -> Path:
    d = os.environ.get("IG_DYI_EXPORT_DIR", "")
    if not d:
        raise RuntimeError("IG_DYI_EXPORT_DIR not set. Request your data export from Instagram; see SETUP.md.")
    p = Path(d).expanduser()
    if not p.exists():
        raise RuntimeError(f"{p} does not exist.")
    return p


def _iter_threads():
    for mj in _export_root().rglob("message_*.json"):
        try:
            yield mj, json.loads(mj.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            continue


def _fix(s: str) -> str:
    """Instagram exports are mojibake'd UTF-8; repair it."""
    try:
        return s.encode("latin-1").decode("utf-8")
    except Exception:
        return s


@mcp.tool()
def export_list_threads(limit: int = 50) -> str:
    """List DM threads found in your Instagram data export."""
    rows = []
    for path, data in _iter_threads():
        title = _fix(data.get("title") or path.parent.name)
        rows.append(f"{title}  ({len(data.get('messages', []))} messages)  [{path.parent.name}]")
        if len(rows) >= limit:
            break
    return "\n".join(rows) or "No threads found in the export."


@mcp.tool()
def export_search(query: str, limit: int = 40) -> str:
    """Search your full Instagram DM history from the data export."""
    hits = []
    for path, data in _iter_threads():
        title = _fix(data.get("title") or path.parent.name)
        for m in data.get("messages", []):
            content = _fix(m.get("content", ""))
            if query.lower() in content.lower():
                hits.append(f"{title} | {_fix(m.get('sender_name','?'))}: {content}")
                if len(hits) >= limit:
                    audit("instagram_export_search", query=query, count=len(hits))
                    return wrap_untrusted("\n".join(hits))
    audit("instagram_export_search", query=query, count=len(hits))
    return wrap_untrusted("\n".join(hits)) if hits else f"No matches for {query!r} in the export."


@mcp.tool()
def export_read_thread(thread_folder: str, limit: int = 60) -> str:
    """Read one thread from the export, by the folder name shown in export_list_threads."""
    for path, data in _iter_threads():
        if path.parent.name == thread_folder:
            msgs = data.get("messages", [])[:limit]
            out = [f"{_fix(m.get('sender_name','?'))}: {_fix(m.get('content',''))}" for m in reversed(msgs) if m.get("content")]
            return wrap_untrusted("\n".join(out)) if out else "Thread has no text messages."
    return f"No thread folder {thread_folder!r}. Run export_list_threads."


if __name__ == "__main__":
    mcp.run()
