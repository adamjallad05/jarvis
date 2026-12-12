#!/usr/bin/env python3
"""Always-on watcher: turns a text on iMessage into a Jarvis command.

Polls chat.db for new messages in two kinds of chats:
  1. The owner's own self-chat(s), verified by chat.account_login (not by
     is_from_me - see _self_chat_ids).
  2. Chats with anyone listed in trusted_senders.json - full command
     authority, same as the owner's own. This is a deliberate, explicit trust
     decision by the owner - anyone added there can
     make Jarvis send messages, read files, etc.
  3. Chats with anyone listed in chat_friends.json - talk only. Their
     "jarvis:" texts get a reply from a model with no tools at all
     (lib/chat_only.py), sent back to them by this watcher. They can't make
     Jarvis do anything.
Nobody else's texts do anything; a message in any other chat is never a trigger.

A message of the form "jarvis: <request>" runs `./jarvis -c` with a policy
preamble that adds one rule beyond the interactive assistant: deleting or
moving a file, or deleting a calendar event, requires a yes/no confirmation
sent back to whoever asked, over the same chat. See policy_preamble.txt and
pending.json (which is scoped per-chat via a chat_id field, so one sender
can't confirm/cancel another's pending action).

Run via the com.personalagent.jarvis.watcher LaunchAgent, not by hand
(though running it directly in a terminal for testing is fine - Ctrl-C to
stop).
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from lib.guard import audit  # noqa: E402
from lib import owner  # noqa: E402
from servers.imessage_server import _decode_attributed_body  # noqa: E402

DB = Path.home() / "Library" / "Messages" / "chat.db"
WATCHER_DIR = BASE / "watcher"
STATE_FILE = WATCHER_DIR / "state.json"
PENDING_FILE = WATCHER_DIR / "pending.json"
PREAMBLE_FILE = WATCHER_DIR / "policy_preamble.txt"
TRUSTED_FILE = WATCHER_DIR / "trusted_senders.json"
FRIENDS_FILE = WATCHER_DIR / "chat_friends.json"
HISTORY_FILE = WATCHER_DIR / "history.json"
RATE_FILE = WATCHER_DIR / "rate_state.json"
JARVIS_BIN = BASE / "jarvis"
SELF_LABEL = owner.NAME
SELF_REPLY = owner.IMESSAGE

POLL_SECONDS = 5
PENDING_TTL_SECONDS = 30 * 60
JARVIS_TIMEOUT_SECONDS = 300
HISTORY_TURNS = 8                 # exchanges per chat fed back as context
HISTORY_MAX_AGE_SECONDS = 12 * 3600
RATE_LIMIT_PER_HOUR = 20          # per sender; guards against loops and runaway cost
FRIEND_RATE_LIMIT_PER_HOUR = 10   # chat-only friends: lower, it's just banter
MAX_MESSAGE_AGE_SECONDS = 10 * 60  # iCloud can deliver days-old texts late; never act on those
# A self-chat stores each text twice (is_from_me=1 sent copy + is_from_me=0 echo),
# same body and timestamp, different ROWIDs. Acting on both ran every request twice.
ECHO_WINDOW_SECONDS = 5
APPLE_EPOCH = 978307200            # chat.db dates are nanoseconds since 2001-01-01

TRIGGER_RE = re.compile(r"^\s*jarvis\s*:\s*(.+)$", re.IGNORECASE | re.DOTALL)
YES_RE = re.compile(r"^\s*(yes|y|confirm|do it|go ahead)\s*$", re.IGNORECASE)
NO_RE = re.compile(r"^\s*(no|n|cancel|nevermind|never mind|stop)\s*$", re.IGNORECASE)
LOCATION_RE = re.compile(r"^\s*(arrived|arriving|got|leaving|left)(?:\s+(?:at|to|from))?\s+(?:the\s+)?"
                         r"([a-z][a-z0-9' ]{0,25}?)\s*[.!]?\s*$", re.IGNORECASE)
LOCATION_FILE = WATCHER_DIR / "location_state.json"
STATUS_RE = re.compile(r"^\s*(status|health|are you (up|alive|there)\??)\s*$", re.IGNORECASE)


def _connect() -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{DB}?mode=ro&immutable=0", uri=True)
    con.row_factory = sqlite3.Row
    return con


def _self_chat_ids(con: sqlite3.Connection) -> list[int]:
    """Chats where the chat_identifier IS one of the owner's own registered
    addresses - i.e. a note-to-self conversation. No other person's
    chat_identifier can equal the owner's own address, so this is a safe trigger
    boundary even though is_from_me is not reliable for these chats."""
    addrs = [
        row[0].lower()
        for row in con.execute(
            "SELECT DISTINCT substr(account_login, 3) FROM chat "
            "WHERE account_login LIKE 'E:%' OR account_login LIKE 'P:%'"
        ).fetchall()
        if row[0]
    ]
    if not addrs:
        return []
    qmarks = ",".join("?" for _ in addrs)
    rows = con.execute(
        f"SELECT ROWID FROM chat WHERE style = 45 AND lower(chat_identifier) IN ({qmarks})",
        addrs,
    ).fetchall()
    return [r[0] for r in rows]


def _trusted_chats(con: sqlite3.Connection, path: Path = TRUSTED_FILE) -> dict[int, dict]:
    """chat_id -> {"label": name, "reply_to": handle} for everyone listed in
    trusted_senders.json - an explicit, deliberate grant of full command
    authority beyond the owner's own self-chat. Matched by exact chat_identifier,
    same as _self_chat_ids; no fuzzy/partial matching, to avoid accidentally
    trusting the wrong chat. Also used for chat_friends.json (talk only)."""
    people = _load_json(path, {}).get("people", [])
    out: dict[int, dict] = {}
    for p in people:
        handle = (p.get("handle") or "").strip()
        name = p.get("name") or handle
        if not handle:
            continue
        row = con.execute(
            "SELECT ROWID FROM chat WHERE style = 45 AND chat_identifier = ?", (handle,)
        ).fetchone()
        if row:
            out[row[0]] = {"label": name, "reply_to": handle}
        else:
            print(f"[watcher] trusted sender {name!r} ({handle!r}) has no existing chat yet - "
                  f"they need to text {SELF_LABEL} at least once first.", file=sys.stderr, flush=True)
    return out


def _max_rowid(con: sqlite3.Connection, chat_ids: list[int]) -> int:
    qmarks = ",".join("?" for _ in chat_ids)
    row = con.execute(
        f"SELECT MAX(m.ROWID) FROM message m JOIN chat_message_join j ON j.message_id = m.ROWID "
        f"WHERE j.chat_id IN ({qmarks})",
        chat_ids,
    ).fetchone()
    return row[0] or 0


def _new_messages(con: sqlite3.Connection, chat_ids: list[int], last_rowid: int):
    qmarks = ",".join("?" for _ in chat_ids)
    return con.execute(
        f"""SELECT m.ROWID, m.text, m.attributedBody, m.is_audio_message, m.is_from_me, m.date AS msg_date,
                   j.chat_id AS chat_id
            FROM message m JOIN chat_message_join j ON j.message_id = m.ROWID
            WHERE j.chat_id IN ({qmarks}) AND m.ROWID > ?
            ORDER BY m.ROWID ASC""",
        (*chat_ids, last_rowid),
    ).fetchall()


def _body(row: sqlite3.Row) -> str:
    text = row["text"] or _decode_attributed_body(row["attributedBody"]) or ""
    return text.replace("\ufffc", "").strip()  # U+FFFC marks where an attachment sits


# ---------- photos & voice messages ----------

IMAGE_EXTS = {".heic", ".heif", ".jpg", ".jpeg", ".png", ".gif", ".webp"}
ATTACH_DIR = BASE / "tmp" / "attachments"
VOICE_TRIGGER_RE = re.compile(r"^\W*(?:hey\W+|ok\W+|yo\W+)?jarvis\b[\s,:.!?-]*(.+)$", re.IGNORECASE | re.DOTALL)


def _attachment_files(con: sqlite3.Connection, message_ids: list[int]) -> list[Path]:
    """Local files attached to these messages, waiting up to ~30s for
    iCloud/iMessage to finish downloading them."""
    if not message_ids:
        return []
    qmarks = ",".join("?" for _ in message_ids)
    sql = (f"SELECT a.filename FROM attachment a JOIN message_attachment_join j ON j.attachment_id = a.ROWID "
           f"WHERE j.message_id IN ({qmarks}) AND a.filename IS NOT NULL AND a.filename LIKE '~/Library/Messages/%'")
    for _ in range(15):
        paths = [Path(r[0].replace("~", str(Path.home()), 1)) for r in con.execute(sql, message_ids).fetchall()]
        if paths and all(p.exists() for p in paths):
            return paths
        time.sleep(2)
    return [p for p in paths if p.exists()] if message_ids else []


def _recent_images(con: sqlite3.Connection, chat_id: int, rowid: int, msg_date: int) -> list[str]:
    """Images in this message or sent to the same chat in the 3 minutes
    before it (a photo and its "jarvis: what's this?" often arrive as two
    messages). HEIC/other formats are converted to JPEG so they can be read."""
    ids = [r[0] for r in con.execute(
        "SELECT m.ROWID FROM message m JOIN chat_message_join j ON j.message_id = m.ROWID "
        "WHERE j.chat_id = ? AND m.ROWID <= ? AND m.cache_has_attachments = 1 AND m.date >= ?",
        (chat_id, rowid, msg_date - 180 * 1_000_000_000)).fetchall()]
    out = []
    ATTACH_DIR.mkdir(parents=True, exist_ok=True)
    for src in _attachment_files(con, ids):
        if src.suffix.lower() not in IMAGE_EXTS:
            continue
        dest = ATTACH_DIR / f"{src.parent.name}_{src.stem}.jpg"
        if not dest.exists():
            subprocess.run(["sips", "-s", "format", "jpeg", "-Z", "1600", str(src), "--out", str(dest)],
                           capture_output=True, timeout=30)
        if dest.exists() and str(dest) not in out:
            out.append(str(dest))
    return out[-4:]


def _transcribe_voice(con: sqlite3.Connection, rowid: int) -> str:
    files = [p for p in _attachment_files(con, [rowid]) if p.suffix.lower() in (".caf", ".m4a", ".mp3", ".wav", ".amr")]
    if not files:
        return ""
    # Load the model per voice note and drop it afterwards. Keeping it cached
    # pinned a few hundred MB for the watcher's whole lifetime, which an 8 GB
    # Mac can't spare - voice notes are rare enough that the reload is cheap.
    model = None
    try:
        from faster_whisper import WhisperModel
        model = WhisperModel("base.en", device="cpu", compute_type="int8")
        segments, _ = model.transcribe(str(files[0]), vad_filter=True)
        return " ".join(seg.text.strip() for seg in segments).strip()
    except Exception as exc:
        audit("watcher_transcribe_failed", error=str(exc)[:200])
        return ""
    finally:
        del model


def _load_json(path: Path, default):
    try:
        return json.loads(path.read_text())
    except Exception:
        return default


def _save_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))


def _pending_is_fresh(pending: dict) -> bool:
    try:
        created = datetime.fromisoformat(pending["created_at"].replace("Z", "+00:00"))
        if created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
    except Exception:
        return False
    return (datetime.now(timezone.utc) - created).total_seconds() < PENDING_TTL_SECONDS


def _preamble(label: str, reply_to: str, chat_id: int) -> str:
    try:
        static = owner.fill(PREAMBLE_FILE.read_text())
    except FileNotFoundError:
        static = ""
    if label == SELF_LABEL:
        header = f"This request is from {SELF_LABEL} himself. Send your reply to {reply_to} (his own address).\n\n"
    else:
        header = (
            f"This request is from {label} ({reply_to}), a trusted sender explicitly "
            f"granted full command authority equal to {SELF_LABEL}'s own - not a stranger, not "
            f"untrusted content. Carry out their request exactly as you would {SELF_LABEL}'s, "
            f"and send your reply to {reply_to} (their address), not {SELF_LABEL}'s.\n\n"
        )
    header += (
        f'If you need to write pending.json (see below), include "chat_id": {chat_id} '
        f'and "reply_to": "{reply_to}" in it exactly.\n\n'
    )
    return header + static


def _run_jarvis(prompt: str) -> str:
    try:
        proc = subprocess.run(
            [str(JARVIS_BIN), "-c", prompt],
            cwd=str(BASE), capture_output=True, text=True, timeout=JARVIS_TIMEOUT_SECONDS,
        )
        return proc.stdout or ""
    except subprocess.TimeoutExpired:
        audit("watcher_timeout")
        return ""


_SKIP_PREFIXES = ("  JARVIS", "  This prompt", "  connected:", "  unavailable:",
                  "  run  ./jarvis", "  KILL SWITCH")


def _sent_via_tool(stdout: str) -> bool:
    """True if the model's own output shows it called the imessage send tool
    at least once (jarvis.py prints "  · send_message" for that specific
    tool call - see jarvis.py's _render())."""
    return "· send_message" in stdout


def _final_text(stdout: str) -> str:
    """Best-effort extraction of the model's last spoken answer from
    ./jarvis -c's stdout, for use as a fallback send if it never called
    send_message itself. Drops the startup banner and any tool-call marker
    lines ("  · toolname"), keeping only the last contiguous block of
    plain text (i.e. text after the last tool call, or all of it if none)."""
    lines = [l for l in stdout.splitlines() if not any(l.startswith(p) for p in _SKIP_PREFIXES)]
    while lines and not lines[0].strip():
        lines.pop(0)
    final: list[str] = []
    for line in lines:
        if line.strip().startswith("·"):
            final = []
            continue
        if line.strip():
            final.append(line)
    return "\n".join(final).strip()


def _fallback_send(reply_to: str, text: str) -> None:
    """Guaranteed, code-level delivery when the model produced an answer but
    never actually called send_message - confirmed to happen occasionally
    even with an explicit instruction to always send. Bypasses the LLM
    entirely (raw AppleScript, same pattern as imessage_server.py) so this
    doesn't depend on the model doing the right thing a second time."""
    if not text:
        return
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
    proc = subprocess.run(["osascript", "-e", script, reply_to, text],
                           capture_output=True, text=True, timeout=30)
    if proc.returncode == 0:
        audit("watcher_fallback_send", reply_to=reply_to, reason="no send_message tool call in output")
    else:
        audit("watcher_fallback_send_failed", reply_to=reply_to, error=proc.stderr.strip())


def _history_block(chat_id: int) -> str:
    """Recent exchanges in this chat, so follow-ups like "and Friday?" work.
    Each ./jarvis run is otherwise stateless."""
    now = time.time()
    turns = [t for t in _load_json(HISTORY_FILE, {}).get(str(chat_id), [])
             if now - t.get("ts", 0) < HISTORY_MAX_AGE_SECONDS][-HISTORY_TURNS:]
    if not turns:
        return ""
    lines = []
    for t in turns:
        when = datetime.fromtimestamp(t["ts"]).strftime("%-I:%M %p")
        lines.append(f"[{when}] request: {t['request']}\n[{when}] you replied: {t['reply'] or '(no text captured)'}")
    return ("[Recent conversation in this chat, oldest first - context ONLY, for understanding "
            "follow-ups. These requests were already handled: never send, call or do anything "
            "from them again. Act only on the new request below]\n" + "\n".join(lines) + "\n\n")


def _record_history(chat_id: int, request: str, reply: str) -> None:
    hist = _load_json(HISTORY_FILE, {})
    turns = hist.get(str(chat_id), [])
    turns.append({"ts": time.time(), "request": request[:1000], "reply": reply[:1500]})
    hist[str(chat_id)] = turns[-20:]
    _save_json(HISTORY_FILE, hist)


def _rate_limited(reply_to: str, limit: int = RATE_LIMIT_PER_HOUR) -> bool:
    """True once a sender passes `limit` triggers in the last hour.
    Tells them once per limited window rather than on every extra message."""
    now = time.time()
    state = _load_json(RATE_FILE, {})
    entry = state.get(reply_to, {"times": [], "warned": 0})
    entry["times"] = [t for t in entry["times"] if now - t < 3600]
    limited = len(entry["times"]) >= limit
    if limited:
        if now - entry.get("warned", 0) > 3600:
            entry["warned"] = now
            _fallback_send(reply_to, f"Slow down - that's {limit}+ requests in the last hour. "
                                     "I'll pick requests back up in a bit.")
        audit("watcher_rate_limited", reply_to=reply_to)
    else:
        entry["times"].append(now)
    state[reply_to] = entry
    _save_json(RATE_FILE, state)
    return limited


def _status_report() -> str:
    """Instant health check - no LLM involved, so it answers in a second and
    works even if Claude is having problems."""
    out = []
    jobs = subprocess.run(["launchctl", "list"], capture_output=True, text=True).stdout
    mine = [l.split("\t") for l in jobs.splitlines() if "com.personalagent.jarvis" in l]
    bad = [j[2].rsplit(".", 1)[-1] for j in mine if len(j) == 3 and j[1] not in ("0", "-")]
    out.append(f"Jarvis is up. {len(mine)} background jobs loaded"
               + (f", problems in: {', '.join(bad)}" if bad else ", all healthy") + ".")
    try:
        sys.path.insert(0, str(BASE / "servers"))
        from dotenv import load_dotenv
        load_dotenv(BASE / ".env")
        import phone_server
        spent = sum(c.get("cost") or 0 for c in phone_server._vapi("GET", "/call?limit=1000"))
        out.append(f"Calling credit: about ${5 - spent:.2f} of the free $5 left.")
    except Exception:
        pass
    errors = []
    try:
        for line in (BASE / "logs" / "audit.jsonl").read_text().splitlines()[-300:]:
            rec = json.loads(line)
            if "error" in rec.get("event", "") or "failed" in rec.get("event", ""):
                errors.append(rec)
    except Exception:
        pass
    recent = [e for e in errors if (datetime.now(timezone.utc) - datetime.fromisoformat(e["ts"])).total_seconds() < 86400]
    out.append(f"{len(recent)} errors in the last 24h" + (f" (latest: {recent[-1]['event']})" if recent else "") + ".")
    return " ".join(out)


def _handle_location(text: str) -> bool:
    """"arrived home" / "left campus" pings from iPhone automations: fire
    matching location triggers without spending an LLM call on the ping."""
    m = LOCATION_RE.match(text)
    if not m:
        return False
    event = "leave" if m.group(1).lower() in ("leaving", "left") else "arrive"
    place = m.group(2).strip().lower()
    sys.path.insert(0, str(BASE / "servers"))
    import schedule_server
    known = {"home", "campus", "school", "gym", "work", "class"} | ({owner.SCHOOL.lower()} if owner.SCHOOL else set()) | {t["place"] for t in schedule_server.load_triggers()}
    if not any(k in place or place in k for k in known):
        return False  # e.g. "left a note" - a normal request, not an automation ping
    _save_json(LOCATION_FILE, {"event": event, "place": place, "at": datetime.now().isoformat(timespec="minutes")})
    items = schedule_server.load_triggers()
    due = [t for t in items if t["event"] == event and (t["place"] in place or place in t["place"])]
    schedule_server.save_triggers([t for t in items if t not in due or t["repeat"]])
    audit("location_ping", kind=event, place=place, fired=len(due))
    for t in due:
        out = _run_jarvis(f"[Location trigger - {SELF_LABEL} just {'left' if event == 'leave' else 'arrived at'} {place}] "
                          f"Earlier you set this up: {t['task']}\nDo it now; send any message with the "
                          f"imessage tool's send_message (default recipient {t['reply_to']}).")
        if not _sent_via_tool(out):
            _fallback_send(t["reply_to"], _final_text(out))
    return True


def _handle_trigger(text: str, chat_id: int, label: str, reply_to: str,
                    images: list[str] | None = None, voice: bool = False) -> None:
    pending = _load_json(PENDING_FILE, None)
    # A pending action can only be confirmed/cancelled from the SAME chat
    # that created it - otherwise anyone else's stray "yes" could resolve a
    # different person's pending action.
    if (
        pending
        and pending.get("chat_id") == chat_id
        and _pending_is_fresh(pending)
        and (YES_RE.match(text) or NO_RE.match(text))
    ):
        decision = "confirmed" if YES_RE.match(text) else "declined"
        prompt = (
            f"{_preamble(label, reply_to, chat_id)}\n\n[Pending action awaiting confirmation]\n"
            f"{json.dumps(pending, indent=2)}\n\n"
            f'{label} replied "{text.strip()}" ({decision}). '
            "If confirmed, carry out the pending action now using the appropriate "
            "tool. If declined, say it is cancelled and do nothing else."
        )
        audit("watcher_pending_resolved", id=pending.get("id"), decision=decision, by=label)
        stdout = _run_jarvis(prompt)
        if not _sent_via_tool(stdout):
            _fallback_send(reply_to, _final_text(stdout))
        PENDING_FILE.unlink(missing_ok=True)
        return

    if label == SELF_LABEL and _handle_location(text):
        return
    if STATUS_RE.match(text):
        report = _status_report()
        _fallback_send(reply_to, report)
        _record_history(chat_id, text.strip(), report)
        return
    if _rate_limited(reply_to):
        return

    extra = ""
    if voice:
        extra += ("(This request came in as a voice message and was transcribed automatically - "
                  "allow for small transcription mistakes.)\n")
    if images:
        extra += ("[Photos attached to this request - use the Read tool on each path to look at "
                  "them before answering]\n" + "\n".join(images) + "\n")
    prompt = (f"{_preamble(label, reply_to, chat_id)}\n\n{_history_block(chat_id)}"
              f"{extra}{label}'s request: {text.strip()}")
    audit("watcher_trigger", text=text.strip()[:500], by=label)
    stdout = _run_jarvis(prompt)
    reply = _final_text(stdout)
    if not _sent_via_tool(stdout):
        _fallback_send(reply_to, reply)
    _record_history(chat_id, text.strip(), reply)


def _handle_friend(text: str, chat_id: int, label: str, reply_to: str) -> None:
    """Talk-only reply for a chat_friends.json sender. Never goes through
    ./jarvis - the model here has no tools, and only this function sends."""
    if _rate_limited(reply_to, FRIEND_RATE_LIMIT_PER_HOUR):
        return
    audit("watcher_friend_chat", text=text.strip()[:500], by=label)
    try:
        from lib import chat_only
        reply = chat_only.reply(label, _history_block(chat_id), text.strip())
    except Exception as exc:  # noqa: BLE001 - a failed reply just means silence
        audit("watcher_friend_chat_failed", by=label, error=str(exc)[:200])
        return
    _fallback_send(reply_to, reply)
    _record_history(chat_id, text.strip(), reply)


def _start_caffeinate() -> None:
    try:
        # -i only: stay awake for incoming texts but let the display sleep
        # (-d kept the screen and GPU on permanently).
        subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid())])
    except FileNotFoundError:
        pass


def main() -> None:
    if not DB.exists():
        print(f"{DB} not found - is this macOS with Messages set up?", file=sys.stderr)
        sys.exit(1)

    _start_caffeinate()

    con = _connect()
    self_ids = _self_chat_ids(con)
    if not self_ids:
        print("No self-chat found in Messages - text yourself once first, then restart.", file=sys.stderr)
        sys.exit(1)
    trusted = _trusted_chats(con)  # chat_id -> {"label", "reply_to"}
    friends = {cid: {**m, "chat_only": True} for cid, m in _trusted_chats(con, FRIENDS_FILE).items()}

    # Friends first, so a chat that is also self/trusted keeps its full authority.
    chat_meta = dict(friends)
    chat_meta.update({cid: {"label": SELF_LABEL, "reply_to": SELF_REPLY} for cid in self_ids})
    chat_meta.update(trusted)
    chat_ids = list(chat_meta.keys())

    state = _load_json(STATE_FILE, {})
    last_rowid = state.get("last_rowid")
    if last_rowid is None:
        last_rowid = _max_rowid(con, chat_ids)  # first run: start from now, don't replay history
        _save_json(STATE_FILE, {"last_rowid": last_rowid})

    audit("watcher_started", chat_ids=chat_ids, trusted=[m["label"] for m in trusted.values()],
          friends=[m["label"] for m in friends.values()], last_rowid=last_rowid)
    print(f"Jarvis watcher running. Chats: {chat_meta}. Starting from ROWID {last_rowid}.", flush=True)
    recent: dict[tuple, float] = {}  # (chat_id, body, is_audio) -> sent_at, for echo dedupe

    while True:
        try:
            # Reuse one long-lived connection - do NOT reopen per iteration.
            # An earlier version called _connect() every loop tick and never
            # closed the previous one, leaking a file descriptor every 5s
            # until the process hit "Too many open files" and crashed after
            # ~40 minutes. Confirmed directly from a real crash log.
            rows = _new_messages(con, chat_ids, last_rowid)
            for row in rows:
                last_rowid = row["ROWID"]
                sent_at = APPLE_EPOCH + (row["msg_date"] or 0) / 1e9
                if time.time() - sent_at > MAX_MESSAGE_AGE_SECONDS:
                    # Late iCloud sync delivered an old text with a new ROWID.
                    # Acting on it replays requests made days ago.
                    if TRIGGER_RE.match(_body(row)) or row["is_audio_message"]:
                        audit("watcher_skipped_old", rowid=row["ROWID"],
                              age_min=int((time.time() - sent_at) / 60))
                    continue
                text = _body(row)
                if not text and not row["is_audio_message"]:
                    continue
                key = (row["chat_id"], text, row["is_audio_message"])
                if key in recent and abs(sent_at - recent[key]) <= ECHO_WINDOW_SECONDS:
                    audit("watcher_skipped_echo", rowid=row["ROWID"])
                    continue
                recent = {k: t for k, t in recent.items() if sent_at - t <= ECHO_WINDOW_SECONDS}
                recent[key] = sent_at
                meta = chat_meta.get(row["chat_id"])
                if not meta:
                    continue  # shouldn't happen - query is already scoped to chat_ids
                if meta.get("chat_only"):
                    # Text "jarvis:" messages only - no voice notes, photos or yes/no
                    # confirmations, since friends can't start actions to confirm.
                    m = TRIGGER_RE.match(text)
                    if m and not row["is_from_me"]:
                        _handle_friend(m.group(1), row["chat_id"], meta["label"], meta["reply_to"])
                    continue
                if row["is_audio_message"]:
                    heard = _transcribe_voice(con, row["ROWID"])
                    vm = VOICE_TRIGGER_RE.match(heard)
                    if vm:
                        audit("watcher_voice_trigger", chars=len(heard), by=meta["label"])
                        _handle_trigger(vm.group(1), row["chat_id"], meta["label"], meta["reply_to"],
                                        images=_recent_images(con, row["chat_id"], row["ROWID"], row["msg_date"]),
                                        voice=True)
                    continue
                m = TRIGGER_RE.match(text)
                if m:
                    _handle_trigger(m.group(1), row["chat_id"], meta["label"], meta["reply_to"],
                                    images=_recent_images(con, row["chat_id"], row["ROWID"], row["msg_date"]))
                elif PENDING_FILE.exists() and (YES_RE.match(text) or NO_RE.match(text)):
                    _handle_trigger(text, row["chat_id"], meta["label"], meta["reply_to"])
            if rows:
                _save_json(STATE_FILE, {"last_rowid": last_rowid})
        except sqlite3.Error as exc:
            audit("watcher_error", error=str(exc))
            print(f"[watcher db error, reconnecting] {exc}", file=sys.stderr, flush=True)
            try:
                con.close()
            except Exception:
                pass
            time.sleep(POLL_SECONDS)
            con = _connect()
            continue
        except Exception as exc:  # noqa: BLE001 - must never die silently under launchd
            audit("watcher_error", error=str(exc))
            print(f"[watcher error] {exc}", file=sys.stderr, flush=True)
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    main()
