#!/usr/bin/env python3
"""Persistent fact memory MCP server. Local file, no credentials needed.

Unlike the journal (a chronological log of events), this is current-state
facts Jarvis should just know - preferences, standing info, context - keyed
by a short topic so re-telling something updates it instead of duplicating.
Automatically injected into Jarvis's system prompt every run (see
jarvis.py's build_options/_memory_snippet) so recall doesn't depend on the
model remembering to look it up.
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from lib.guard import audit  # noqa: E402

from mcp.server.mcpserver import MCPServer  # noqa: E402

mcp = MCPServer("memory")
_BASE = Path(__file__).resolve().parent.parent
MEMORY_FILE = _BASE / "config" / "memory.json"


def _load() -> dict:
    try:
        return json.loads(MEMORY_FILE.read_text())
    except Exception:
        return {"facts": []}


def _save(data: dict) -> None:
    MEMORY_FILE.parent.mkdir(parents=True, exist_ok=True)
    MEMORY_FILE.write_text(json.dumps(data, indent=2))


@mcp.tool()
def remember(topic: str, fact: str) -> str:
    """Save or update a durable fact about the user, keyed by a short topic
    (e.g. "coffee order", "allergy", "roommate"). Re-saving the same topic
    replaces the old fact rather than duplicating it. Use this whenever
    the user tells you something worth knowing going forward, even if he
    doesn't say "remember this" - preferences, standing facts, context."""
    data = _load()
    topic_key = topic.strip().lower()
    entry = {"topic": topic.strip(), "fact": fact.strip(), "updated_at": datetime.now(timezone.utc).isoformat()}
    facts = data.get("facts", [])
    for i, f in enumerate(facts):
        if f["topic"].strip().lower() == topic_key:
            facts[i] = entry
            _save({"facts": facts})
            audit("memory_updated", topic=topic)
            return f'Updated memory: "{topic}" -> {fact}'
    facts.append(entry)
    _save({"facts": facts})
    audit("memory_added", topic=topic)
    return f'Remembered: "{topic}" -> {fact}'


@mcp.tool()
def forget(topic: str) -> str:
    """Remove a remembered fact by topic."""
    data = _load()
    topic_key = topic.strip().lower()
    facts = data.get("facts", [])
    kept = [f for f in facts if f["topic"].strip().lower() != topic_key]
    if len(kept) == len(facts):
        return f'No memory found for topic "{topic}".'
    _save({"facts": kept})
    audit("memory_forgotten", topic=topic)
    return f'Forgot "{topic}".'


@mcp.tool()
def list_memory() -> str:
    """List everything currently remembered. Rarely needed directly since
    it's already injected into context automatically - useful if the user asks
    "what do you know about me" or to audit/clean up memory."""
    facts = _load().get("facts", [])
    if not facts:
        return "Nothing remembered yet."
    return "\n".join(f'{f["topic"]}: {f["fact"]}' for f in facts)


# ---------------- Promises ----------------
from lib import promises as _promises  # noqa: E402


@mcp.tool()
def track_promise(direction: str, who: str, what: str, due_date: str = "", source: str = "") -> str:
    """Track a promise so the owner gets reminded. direction: "mine" (he promised
    someone something) or "theirs" (someone promised him: a refund, a delivery,
    a callback). due_date: YYYY-MM-DD - work it out when the text gives a window
    ("refund in 5-7 business days" -> the last day of that window); leave empty
    if there truly is none. source: where it came from, e.g. "email from Amazon, Dec 3"."""
    p = _promises.add(direction, who, what, due_date, source)
    audit("promise_tracked", id=p["id"], direction=p["direction"])
    return "Tracking " + _promises.describe(p)


@mcp.tool()
def list_promises() -> str:
    """Open promises (his and other people's), with ids for close_promise."""
    items = _promises.open_items()
    return "\n".join(_promises.describe(p) for p in items) or "No open promises."


@mcp.tool()
def close_promise(promise_id: str, status: str = "kept", note: str = "") -> str:
    """Close a tracked promise: status "kept" (it happened) or "dropped" (no longer matters)."""
    p = _promises.close(promise_id, status, note)
    if not p:
        return f"No promise with id {promise_id}."
    audit("promise_closed", id=p["id"], status=p["status"])
    return f"Closed ({p['status']}): " + _promises.describe(p)


if __name__ == "__main__":
    mcp.run()
