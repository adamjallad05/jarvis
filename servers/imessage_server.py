#!/usr/bin/env python3
"""iMessage + SMS MCP server (macOS).

READ  : direct SQLite over ~/Library/Messages/chat.db (opened read-only).
SEND  : AppleScript against Messages.app.

Requires, on the Mac:
  * Full Disk Access for whatever runs this (Terminal / iTerm / your launchd job)
  * Automation permission for Messages.app on first send

SMS shows up here too if "Text Message Forwarding" is on for this Mac.
"""
from __future__ import annotations

import os
import re
import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from lib.guard import Halted, audit, guard_send, record_send, wrap_untrusted  # noqa: E402

from mcp.server.mcpserver import MCPServer  # noqa: E402

mcp = MCPServer("imessage")

DB = Path(os.path.expanduser("~/Library/Messages/chat.db"))
APPLE_EPOCH = 978307200  # 2001-01-01 -> unix

TMP_DIR = Path(__file__).resolve().parent.parent / "tmp"
TMP_DIR.mkdir(exist_ok=True)


def _connect() -> sqlite3.Connection:
    if not DB.exists():
        raise RuntimeError(f"{DB} not found. Is this macOS?")
    try:
        con = sqlite3.connect(f"file:{DB}?mode=ro&immutable=0", uri=True)
    except sqlite3.OperationalError as exc:
        raise RuntimeError(
            f"Cannot open {DB}: {exc}. This is almost always missing Full Disk "
            "Access. System Settings > Privacy & Security > Full Disk Access, "
            "add the app running this agent, then restart it."
        ) from exc
    con.row_factory = sqlite3.Row
    return con


def _apple_to_dt(raw: int | None) -> datetime | None:
    if not raw:
        return None
    secs = raw / 1_000_000_000 if raw > 1_000_000_000_000 else raw
    return datetime.fromtimestamp(secs + APPLE_EPOCH, tz=timezone.utc)


def _decode_attributed_body(blob: bytes | None) -> str | None:
    """Modern macOS stores the body in an NSAttributedString typedstream, not `text`.

    Layout after the class chain (NSMutableString / NSString / NSObject) is a
    `+` marker, then a length, then UTF-8 bytes. Length is one byte for <=0x80,
    or 0x81 + uint16-LE, or 0x82 + uint32-LE.
    """
    if not blob:
        return None
    anchor = -1
    for marker in (b"NSMutableString", b"NSString"):
        i = blob.find(marker)
        if i != -1:
            anchor = i if anchor == -1 else min(anchor, i)
    if anchor == -1:
        return None

    p = blob.find(b"+", anchor)
    if p == -1 or p + 1 >= len(blob):
        return None
    p += 1

    ln = blob[p]
    p += 1
    if ln == 0x81:
        if p + 2 > len(blob):
            return None
        ln = int.from_bytes(blob[p : p + 2], "little")
        p += 2
    elif ln == 0x82:
        if p + 4 > len(blob):
            return None
        ln = int.from_bytes(blob[p : p + 4], "little")
        p += 4
    elif ln > 0x82:
        return None

    if ln <= 0 or p + ln > len(blob):
        return None
    text = blob[p : p + ln].decode("utf-8", errors="replace").strip()
    return text or None


def _body(row: sqlite3.Row) -> str:
    return (row["text"] or _decode_attributed_body(row["attributedBody"]) or "").strip()


def _fmt(row: sqlite3.Row) -> dict:
    dt = _apple_to_dt(row["date"])
    return {
        "when": dt.isoformat() if dt else None,
        "from": "me" if row["is_from_me"] else (row["handle_id"] or "unknown"),
        "chat": row["chat_name"] or row["handle_id"] or "unknown",
        "text": _body(row),
        "service": row["service"] or "",
    }


_BASE_SELECT = """
SELECT m.ROWID, m.date, m.text, m.attributedBody, m.is_from_me, m.service,
       h.id AS handle_id,
       COALESCE(c.display_name, c.chat_identifier) AS chat_name
FROM message m
LEFT JOIN handle h            ON m.handle_id = h.ROWID
LEFT JOIN chat_message_join j ON m.ROWID = j.message_id
LEFT JOIN chat c              ON j.chat_id = c.ROWID
"""


@mcp.tool()
def recent_messages(hours: int = 24, limit: int = 100) -> str:
    """Every iMessage/SMS from the last N hours, newest first."""
    since = int((datetime.now(timezone.utc) - timedelta(hours=hours)).timestamp() - APPLE_EPOCH) * 1_000_000_000
    with _connect() as con:
        rows = con.execute(
            _BASE_SELECT + " WHERE m.date > ? ORDER BY m.date DESC LIMIT ?",
            (since, limit),
        ).fetchall()
    out = [_fmt(r) for r in rows if _body(r)]
    audit("imessage_read", tool="recent_messages", hours=hours, count=len(out))
    if not out:
        return f"No messages in the last {hours}h."
    lines = [f"{m['when']} | {m['chat']} | {m['from']}: {m['text']}" for m in out]
    return wrap_untrusted("\n".join(lines))


@mcp.tool()
def search_messages(query: str, limit: int = 50, days: int = 0, scan_cap: int = 40000) -> str:
    """Full-text search your whole iMessage history. days=0 means all time.

    SQLite LIKE does not reliably match inside the attributedBody BLOB, and on
    modern macOS most message bodies live only there. So the SQL narrows to
    rows that either match on plain text or have no plain text at all, and the
    decoded body is filtered in Python. scan_cap bounds the work on very large
    databases.
    """
    sql = _BASE_SELECT + " WHERE (m.text LIKE ? OR m.text IS NULL)"
    params: list = [f"%{query}%"]
    if days:
        since = int((datetime.now(timezone.utc) - timedelta(days=days)).timestamp() - APPLE_EPOCH) * 1_000_000_000
        sql += " AND m.date > ?"
        params.append(since)
    sql += " ORDER BY m.date DESC LIMIT ?"
    params.append(scan_cap)

    with _connect() as con:
        rows = con.execute(sql, params).fetchall()

    needle = query.lower()
    out = []
    for r in rows:
        if needle in _body(r).lower():
            out.append(_fmt(r))
            if len(out) >= limit:
                break
    audit("imessage_read", tool="search_messages", query=query, count=len(out), scanned=len(rows))
    if not out:
        return f"No matches for {query!r}."
    lines = [f"{m['when']} | {m['chat']} | {m['from']}: {m['text']}" for m in out]
    return wrap_untrusted("\n".join(lines))


@mcp.tool()
def conversation(handle: str, limit: int = 60) -> str:
    """Thread with one person. `handle` is a phone number, email, or group name."""
    with _connect() as con:
        rows = con.execute(
            _BASE_SELECT
            + """ WHERE h.id LIKE ? OR c.chat_identifier LIKE ? OR c.display_name LIKE ?
                  ORDER BY m.date DESC LIMIT ?""",
            (f"%{handle}%", f"%{handle}%", f"%{handle}%", limit),
        ).fetchall()
    out = [_fmt(r) for r in reversed(rows) if _body(r)]
    audit("imessage_read", tool="conversation", handle=handle, count=len(out))
    if not out:
        return f"No conversation found matching {handle!r}. Try list_chats."
    lines = [f"{m['when']} | {m['from']}: {m['text']}" for m in out]
    return wrap_untrusted("\n".join(lines))


@mcp.tool()
def list_chats(limit: int = 50) -> str:
    """Active conversations, most recent first. Use this to find exact handles."""
    with _connect() as con:
        rows = con.execute(
            """
            SELECT COALESCE(c.display_name, c.chat_identifier) AS name,
                   c.chat_identifier, MAX(m.date) AS last
            FROM chat c
            JOIN chat_message_join j ON c.ROWID = j.chat_id
            JOIN message m           ON j.message_id = m.ROWID
            GROUP BY c.ROWID ORDER BY last DESC LIMIT ?
            """,
            (limit,),
        ).fetchall()
    lines = []
    for r in rows:
        dt = _apple_to_dt(r["last"])
        lines.append(f"{r['name']}  [{r['chat_identifier']}]  last: {dt.isoformat() if dt else '?'}")
    return "\n".join(lines) or "No chats found."


@mcp.tool()
def send_message(recipient: str, text: str) -> str:
    """Send an iMessage/SMS. `recipient` is a phone number (+1...) or email."""
    try:
        guard_send("imessage", recipient, text)
    except Halted as exc:
        return f"REFUSED: {exc}"

    if not re.match(r"^[+0-9a-zA-Z@._\- ()]+$", recipient):
        return f"REFUSED: recipient {recipient!r} is not a valid handle."

    script = """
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
    proc = subprocess.run(
        ["osascript", "-e", script, recipient, text],
        capture_output=True, text=True, timeout=30,
    )
    if proc.returncode != 0:
        err = proc.stderr.strip()
        audit("send_fail", platform="imessage", recipient=recipient, error=err)
        return f"FAILED: {err or 'osascript returned nonzero'}"
    record_send("imessage", recipient)
    return f"Sent to {recipient}."


@mcp.tool()
def send_attachment(recipient: str, file_path: str, text: str = "") -> str:
    """Send a file (image, etc.) as an iMessage/SMS attachment, with an optional caption.

    `recipient` is a phone number (+1...) or email. `file_path` must be an
    existing file readable by whatever runs this agent - if it currently
    lives in a temp/scratch location, copy it into this project's tmp/ dir
    first (Messages.app has repeatedly failed to resolve scratch paths). The
    caption, if given, is sent as a separate follow-up message immediately
    after the attachment (Messages.app has no single-call API for
    image-with-caption).
    """
    path = Path(file_path).expanduser().resolve()
    preview = f"[attachment: {path.name}]" + (f" {text}" if text else "")
    try:
        guard_send("imessage", recipient, preview)
    except Halted as exc:
        return f"REFUSED: {exc}"

    if not re.match(r"^[+0-9a-zA-Z@._\- ()]+$", recipient):
        return f"REFUSED: recipient {recipient!r} is not a valid handle."
    if not path.is_file():
        return f"REFUSED: {path} does not exist or is not a file."

    send_file_script = """
    on run {targetBuddy, filePath}
      tell application "Messages"
        set svc to 1st account whose service type = iMessage
        set theFile to (POSIX file filePath) as alias
        try
          set theBuddy to participant targetBuddy of svc
          send theFile to theBuddy
        on error
          send theFile to buddy targetBuddy of svc
        end try
      end tell
    end run
    """
    proc = subprocess.run(
        ["osascript", "-e", send_file_script, recipient, str(path)],
        capture_output=True, text=True, timeout=60,
    )
    if proc.returncode != 0:
        err = proc.stderr.strip()
        audit("send_fail", platform="imessage", recipient=recipient, error=err)
        hint = ""
        if "-1728" in err or "Can't get POSIX file" in err:
            hint = (f" Messages.app could not resolve {path} - copy the file into "
                    f"{TMP_DIR}/ and retry with that path.")
        return f"FAILED: {err or 'osascript returned nonzero'}{hint}"

    if text:
        send_text_script = """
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
        proc2 = subprocess.run(
            ["osascript", "-e", send_text_script, recipient, text],
            capture_output=True, text=True, timeout=30,
        )
        if proc2.returncode != 0:
            err = proc2.stderr.strip()
            audit("send_fail", platform="imessage", recipient=recipient, error=err)
            record_send("imessage", recipient)
            return f"Attachment sent, but caption FAILED: {err or 'osascript returned nonzero'}"

    record_send("imessage", recipient)
    return f"Sent {path.name} to {recipient}." + (f" Caption: {text!r}" if text else "")


if __name__ == "__main__":
    mcp.run()
