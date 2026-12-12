#!/usr/bin/env python3
"""Telegram MCP server via Telethon (MTProto, real user account).

Telegram officially supports third-party user clients, so this is a fully
legitimate path with no ban risk. You get everything your phone app sees.
"""
from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from lib.guard import Halted, audit, guard_send, record_send, wrap_untrusted  # noqa: E402

from mcp.server.mcpserver import MCPServer  # noqa: E402
from telethon import TelegramClient  # noqa: E402

mcp = MCPServer("telegram")

SESSION = str(Path(__file__).resolve().parent.parent / "config" / "telegram.session")
_client: TelegramClient | None = None
_lock = asyncio.Lock()


async def _get() -> TelegramClient:
    global _client
    async with _lock:
        if _client is None:
            api_id = os.environ.get("TELEGRAM_API_ID")
            api_hash = os.environ.get("TELEGRAM_API_HASH")
            if not api_id or not api_hash:
                raise RuntimeError("TELEGRAM_API_ID / TELEGRAM_API_HASH not set. See SETUP.md.")
            _client = TelegramClient(SESSION, int(api_id), api_hash)
            await _client.connect()
            if not await _client.is_user_authorized():
                raise RuntimeError(
                    "Telegram session not authorised. Run `python3 auth_telegram.py` "
                    "once to log in interactively, then restart Jarvis."
                )
        return _client


@mcp.tool()
async def recent_chats(limit: int = 25) -> str:
    """List your most recent Telegram conversations."""
    c = await _get()
    lines = []
    async for d in c.iter_dialogs(limit=limit):
        unread = f" ({d.unread_count} unread)" if d.unread_count else ""
        lines.append(f"{d.name}  [id={d.id}]{unread}")
    return "\n".join(lines) or "No chats."


@mcp.tool()
async def read_chat(chat: str, limit: int = 50) -> str:
    """Read a Telegram conversation. `chat` = @username, phone, title, or numeric id."""
    c = await _get()
    target: object = int(chat) if chat.lstrip("-").isdigit() else chat
    entity = await c.get_entity(target)
    out = []
    async for m in c.iter_messages(entity, limit=limit):
        if not m.text:
            continue
        who = "me" if m.out else (getattr(m.sender, "username", None) or getattr(m.sender, "first_name", "them"))
        out.append(f"{m.date.isoformat()} | {who}: {m.text}")
    audit("telegram_read", chat=chat, count=len(out))
    return wrap_untrusted("\n".join(reversed(out))) if out else "No messages."


@mcp.tool()
async def search(query: str, limit: int = 40) -> str:
    """Search across all your Telegram messages."""
    c = await _get()
    out = []
    async for m in c.iter_messages(None, search=query, limit=limit):
        if not m.text:
            continue
        chat = getattr(await m.get_chat(), "title", None) or "DM"
        out.append(f"{m.date.isoformat()} | {chat}: {m.text}")
    audit("telegram_search", query=query, count=len(out))
    return wrap_untrusted("\n".join(out)) if out else f"No matches for {query!r}."


@mcp.tool()
async def send_message(chat: str, text: str) -> str:
    """Send a Telegram message. `chat` = @username, phone, title, or numeric id."""
    try:
        guard_send("telegram", chat, text)
    except Halted as exc:
        return f"REFUSED: {exc}"
    c = await _get()
    target: object = int(chat) if chat.lstrip("-").isdigit() else chat
    await c.send_message(target, text)
    record_send("telegram", chat)
    return f"Sent to {chat}."


if __name__ == "__main__":
    mcp.run()
