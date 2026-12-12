#!/usr/bin/env python3
"""Signal MCP server wrapping signal-cli (linked as a secondary device).

signal-cli speaks the real Signal protocol and links exactly like Signal Desktop,
so this is legitimate use, not a scrape. It only sees messages that arrive while
it is linked - Signal has no server-side history to backfill.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from lib.guard import Halted, audit, guard_send, record_send, wrap_untrusted  # noqa: E402

from mcp.server.mcpserver import MCPServer  # noqa: E402

mcp = MCPServer("signal")

CLI = os.environ.get("SIGNAL_CLI_PATH", "signal-cli")
PHONE = os.environ.get("SIGNAL_PHONE", "")
STORE = Path(__file__).resolve().parent.parent / "logs" / "signal_messages.jsonl"


def _run(args: list[str], timeout: int = 60) -> str:
    if not PHONE:
        raise RuntimeError("SIGNAL_PHONE not set. See SETUP.md.")
    proc = subprocess.run([CLI, "-a", PHONE, *args], capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or "signal-cli failed")
    return proc.stdout


@mcp.tool()
def receive() -> str:
    """Pull new Signal messages off the server and append them to the local store."""
    raw = _run(["receive", "--json"], timeout=90)
    got = []
    STORE.parent.mkdir(parents=True, exist_ok=True)
    with STORE.open("a") as fh:
        for line in raw.splitlines():
            if not line.strip():
                continue
            try:
                env = json.loads(line).get("envelope", {})
            except json.JSONDecodeError:
                continue
            msg = (env.get("dataMessage") or {}).get("message")
            if not msg:
                continue
            rec = {
                "when": env.get("timestamp"),
                "from": env.get("sourceName") or env.get("sourceNumber"),
                "text": msg,
            }
            fh.write(json.dumps(rec) + "\n")
            got.append(rec)
    audit("signal_receive", count=len(got))
    if not got:
        return "No new Signal messages."
    return wrap_untrusted("\n".join(f"{r['from']}: {r['text']}" for r in got))


@mcp.tool()
def history(limit: int = 50, contains: str = "") -> str:
    """Read Signal messages Jarvis has already pulled down. Optionally filter."""
    if not STORE.exists():
        return "No Signal history yet. Call receive first."
    rows = [json.loads(l) for l in STORE.read_text().splitlines() if l.strip()]
    if contains:
        rows = [r for r in rows if contains.lower() in (r.get("text") or "").lower()]
    rows = rows[-limit:]
    return wrap_untrusted("\n".join(f"{r['from']}: {r['text']}" for r in rows)) if rows else "Nothing matched."


@mcp.tool()
def send_message(recipient: str, text: str) -> str:
    """Send a Signal message. `recipient` is a phone number in +1... form."""
    try:
        guard_send("signal", recipient, text)
    except Halted as exc:
        return f"REFUSED: {exc}"
    _run(["send", "-m", text, recipient])
    record_send("signal", recipient)
    return f"Sent to {recipient}."


if __name__ == "__main__":
    mcp.run()
