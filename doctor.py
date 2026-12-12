#!/usr/bin/env python3
"""Pre-flight check. Tells you exactly what is and isn't wired up."""
import os, shutil, sqlite3, sys
from pathlib import Path
from dotenv import load_dotenv

BASE = Path(__file__).resolve().parent
load_dotenv(BASE / ".env")

G, Y, R, X = "\033[32m", "\033[33m", "\033[31m", "\033[0m"
OK, TODO, FAIL = f"{G} ok {X}", f"{Y}todo{X}", f"{R}FAIL{X}"
rows = []


def env(key: str) -> str:
    """Env value, treating .env.example placeholders as unset."""
    v = (os.environ.get(key) or "").strip()
    if not v or "XXXX" in v or v in {"change-me", "change-me-to-a-random-string"}:
        return ""
    return v


def add(status, name, hint=""):
    # hints only mean something when the check hasn't passed
    rows.append((status, name, "" if status == OK else hint))


add(OK if sys.platform == "darwin" else FAIL, "macOS",
    f"this is {sys.platform}; iMessage needs macOS")

db = Path(os.path.expanduser("~/Library/Messages/chat.db"))
if not db.exists():
    add(FAIL, "iMessage db", "chat.db not found")
else:
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        n = con.execute("SELECT COUNT(*) FROM message").fetchone()[0]
        con.close()
        rows.append((OK, "iMessage db", f"{n:,} messages readable"))
    except sqlite3.OperationalError:
        add(FAIL, "iMessage db", "GRANT FULL DISK ACCESS to Terminal, then reopen it")

add(OK if env("TELEGRAM_API_ID") else TODO, "Telegram creds", "TELEGRAM_API_ID in .env")
add(OK if (BASE/"config"/"telegram.session").exists() else TODO, "Telegram session",
    "./.venv/bin/python auth_telegram.py")
add(OK if shutil.which(os.environ.get("SIGNAL_CLI_PATH", "signal-cli")) else TODO,
    "signal-cli", "brew install signal-cli")
add(OK if env("SIGNAL_PHONE") else TODO, "Signal number", "SIGNAL_PHONE in .env")
add(OK if env("SLACK_USER_TOKEN").startswith("xoxp-") else TODO, "Slack token",
    "user token (xoxp-), not a bot token")
gs = Path(os.environ.get("GOOGLE_CLIENT_SECRETS", BASE/"config"/"google_client_secret.json"))
add(OK if gs.exists() else TODO, "Google secrets", "config/google_client_secret.json — SETUP.md §2")
add(OK if Path(os.environ.get("GOOGLE_TOKEN_STORE", BASE/"config"/"google_token.json")).exists() else TODO,
    "Google token", "created automatically on first Gmail use")
add(OK if (BASE/"bridges"/"whatsapp"/"node_modules").exists() else TODO,
    "WhatsApp deps", "needs Node — only for WhatsApp, nothing else uses it")
add(OK if (BASE/"bridges"/"whatsapp"/"auth").exists() else TODO, "WhatsApp linked",
    "npm start in bridges/whatsapp, scan the QR")
add(OK if env("IG_ACCESS_TOKEN") else TODO, "Instagram live", "Professional account only — SETUP.md §7")
add(OK if env("IG_DYI_EXPORT_DIR") else TODO, "Instagram export", "optional, for DM history")

book = BASE / "config" / "contacts.json"
if not book.exists():
    add(TODO, "Contact book", "cp config/contacts.example.json config/contacts.json")
else:
    import json
    try:
        people = json.loads(book.read_text()).get("people", [])
        sample = {"Jordan Reyes", "Maya Lund"}
        real = [p for p in people if p.get("name") not in sample]
        if real:
            rows.append((OK, "Contact book", f"{len(real)} contact(s)"))
        else:
            add(TODO, "Contact book", "still the example entries — add real people")
    except json.JSONDecodeError as e:
        add(FAIL, "Contact book", f"invalid JSON: {e}")

try:
    import claude_agent_sdk  # noqa
    add(OK, "claude-agent-sdk")
except ImportError:
    add(FAIL, "claude-agent-sdk", "./install.sh")

add(OK if shutil.which("claude") else FAIL, "claude CLI",
    "curl -fsSL https://claude.ai/install.sh | bash")
add(OK if (env("ANTHROPIC_API_KEY") or shutil.which("claude")) else TODO, "auth",
    "log into Claude Code, or set ANTHROPIC_API_KEY")

kill = BASE / "config" / "KILL"
if kill.exists():
    rows.append((TODO, "KILL SWITCH", "ON — sending disabled. `unkill` in Jarvis to clear"))

print(f"\n\033[1mJARVIS PRE-FLIGHT\033[0m\n" + "-" * 62)
for status, name, detail in rows:
    print(f"[{status}] {name:<18} {detail}")
print("-" * 62)

blocked = [n for s, n, _ in rows if s == FAIL]
todos = [n for s, n, _ in rows if s == TODO]
if blocked:
    print(f"{R}Blocking:{X} {', '.join(blocked)} — Jarvis won't work until these are fixed.")
if todos:
    print(f"{Y}Optional:{X} {', '.join(todos)} — Jarvis runs without them, those sources are just dark.")
if not blocked:
    print(f"{G}Ready.{X} Run ./jarvis")
print()
