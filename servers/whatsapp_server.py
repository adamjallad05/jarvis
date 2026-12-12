#!/usr/bin/env python3
"""WhatsApp MCP server. Thin client over the local Baileys bridge.

WhatsApp has no official personal-account API. This talks to bridges/whatsapp,
which links as a companion device. Unofficial - see SETUP.md for the ban risk.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from lib.guard import Halted, audit, guard_send, record_send, wrap_untrusted  # noqa: E402

from mcp.server.mcpserver import MCPServer  # noqa: E402

mcp = MCPServer("whatsapp")
BASE = os.environ.get("WHATSAPP_BRIDGE_URL", "http://127.0.0.1:8787")
HEADERS = {"x-jarvis-token": os.environ.get("WHATSAPP_BRIDGE_TOKEN", "change-me")}


def _get(path: str, **params):
    try:
        r = requests.get(f"{BASE}{path}", headers=HEADERS, params=params, timeout=20)
    except requests.RequestException as exc:
        raise RuntimeError(
            f"WhatsApp bridge unreachable at {BASE}: {exc}. "
            "Start it with: cd bridges/whatsapp && npm start"
        ) from exc
    r.raise_for_status()
    return r.json()


@mcp.tool()
def status() -> str:
    """Check whether the WhatsApp bridge is linked."""
    s = _get("/status")
    return f"linked={s['ready']} buffered_messages={s['buffered']}"


@mcp.tool()
def list_chats() -> str:
    """List WhatsApp chats the bridge knows about."""
    rows = _get("/chats")
    return "\n".join(f"{c.get('name') or '(no name)'}  [{c['id']}]" for c in rows) or "No chats yet."


@mcp.tool()
def recent_messages(limit: int = 50, chat: str = "") -> str:
    """Recent WhatsApp messages. Only covers what arrived while the bridge was running."""
    rows = _get("/messages", limit=limit, chat=chat)
    audit("whatsapp_read", count=len(rows), chat=chat)
    if not rows:
        return "No WhatsApp messages buffered. The bridge only captures messages received while it is running."
    return wrap_untrusted("\n".join(f"{m['when']} | {m['chat']} | {m['from']}: {m['text']}" for m in rows))


@mcp.tool()
def search(query: str, limit: int = 40) -> str:
    """Search buffered WhatsApp messages."""
    rows = _get("/messages", limit=limit, q=query)
    audit("whatsapp_search", query=query, count=len(rows))
    if not rows:
        return f"No buffered matches for {query!r}."
    return wrap_untrusted("\n".join(f"{m['when']} | {m['from']}: {m['text']}" for m in rows))


@mcp.tool()
def send_message(to: str, text: str) -> str:
    """Send a WhatsApp message. `to` is a phone number or a full JID."""
    try:
        guard_send("whatsapp", to, text)
    except Halted as exc:
        return f"REFUSED: {exc}"
    r = requests.post(f"{BASE}/send", headers=HEADERS, json={"to": to, "text": text}, timeout=30)
    if r.status_code != 200:
        return f"FAILED: {r.text}"
    record_send("whatsapp", to)
    return f"Sent to {to}."


if __name__ == "__main__":
    mcp.run()
