#!/usr/bin/env python3
"""Slack MCP server using a USER token (xoxp-), so it sees your DMs, not just a bot's."""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from lib.guard import Halted, audit, guard_send, record_send, wrap_untrusted  # noqa: E402

from mcp.server.mcpserver import MCPServer  # noqa: E402
from slack_sdk import WebClient  # noqa: E402

mcp = MCPServer("slack")
_client: WebClient | None = None


def _c() -> WebClient:
    global _client
    if _client is None:
        tok = os.environ.get("SLACK_USER_TOKEN")
        if not tok:
            raise RuntimeError("SLACK_USER_TOKEN not set. See SETUP.md.")
        _client = WebClient(token=tok)
    return _client


@mcp.tool()
def list_conversations(limit: int = 50) -> str:
    """List Slack channels and DMs you're in."""
    r = _c().conversations_list(types="public_channel,private_channel,im,mpim", limit=limit)
    out = []
    for ch in r["channels"]:
        name = ch.get("name") or f"DM:{ch.get('user','?')}"
        out.append(f"{name}  [{ch['id']}]")
    return "\n".join(out) or "No conversations."


@mcp.tool()
def read_channel(channel_id: str, limit: int = 50) -> str:
    """Read recent messages from a Slack channel or DM by id."""
    r = _c().conversations_history(channel=channel_id, limit=limit)
    out = [f"{m.get('user','?')}: {m.get('text','')}" for m in reversed(r["messages"])]
    audit("slack_read", channel=channel_id, count=len(out))
    return wrap_untrusted("\n".join(out)) if out else "No messages."


@mcp.tool()
def search(query: str, limit: int = 30) -> str:
    """Search Slack messages you have access to."""
    r = _c().search_messages(query=query, count=limit)
    out = [f"{m['channel']['name']} | {m.get('username','?')}: {m.get('text','')}"
           for m in r["messages"]["matches"]]
    audit("slack_search", query=query, count=len(out))
    return wrap_untrusted("\n".join(out)) if out else f"No matches for {query!r}."


@mcp.tool()
def send_message(channel_id: str, text: str) -> str:
    """Post a Slack message to a channel or DM."""
    try:
        guard_send("slack", channel_id, text)
    except Halted as exc:
        return f"REFUSED: {exc}"
    _c().chat_postMessage(channel=channel_id, text=text)
    record_send("slack", channel_id)
    return f"Posted to {channel_id}."


if __name__ == "__main__":
    mcp.run()
