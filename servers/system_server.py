#!/usr/bin/env python3
"""Local macOS system utilities MCP server. No credentials needed.

Focus mode control (via two tiny Shortcuts app shortcuts - see README), a
Downloads-folder summary, screen capture, upcoming birthdays from Contacts,
and a best-effort price watchlist.
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from lib.guard import audit, wrap_untrusted  # noqa: E402

from mcp.server.mcpserver import MCPServer  # noqa: E402

mcp = MCPServer("system")
_BASE = Path(__file__).resolve().parent.parent
TMP_DIR = _BASE / "tmp"
WATCHLIST_FILE = _BASE / "config" / "price_watches.json"


@mcp.tool()
def set_focus(mode: str) -> str:
    """Turn Do Not Disturb on or off. mode: "on" or "off". Requires a
    one-time Shortcuts app setup (shortcuts named "Focus On"/"Focus Off",
    each a single "Set Focus" action) - see README's Focus mode section."""
    mode = mode.strip().lower()
    if mode not in ("on", "off"):
        return "mode must be 'on' or 'off'."
    shortcut = "Focus On" if mode == "on" else "Focus Off"
    proc = subprocess.run(["shortcuts", "run", shortcut], capture_output=True, text=True, timeout=15)
    if proc.returncode != 0:
        return (f"FAILED: {proc.stderr.strip() or 'shortcuts run failed'}. "
                f"Make sure a shortcut named {shortcut!r} exists (a single Set Focus action) - see README.")
    audit("focus_set", mode=mode)
    return f"Focus turned {mode}."


@mcp.tool()
def downloads_summary(max_items: int = 40) -> str:
    """Summarize ~/Downloads: name, size, age in days, oldest first. Use
    this before proposing a cleanup plan - moving files still needs
    confirmation per the usual policy, this just informs the plan."""
    d = Path.home() / "Downloads"
    if not d.exists():
        return "No Downloads folder found."
    now = time.time()
    items = []
    for p in d.iterdir():
        if p.name.startswith("."):
            continue
        try:
            st = p.stat()
        except OSError:
            continue
        age_days = int((now - st.st_mtime) / 86400)
        size_mb = st.st_size / (1024 * 1024)
        kind = "dir" if p.is_dir() else (p.suffix.lstrip(".") or "file")
        items.append((age_days, p.name, size_mb, kind))
    items.sort(reverse=True)  # oldest first
    audit("downloads_summary", count=len(items))
    if not items:
        return "Downloads is empty."
    lines = [f"{age}d old, {size:.1f}MB, .{kind}: {name}" for age, name, size, kind in items[:max_items]]
    header = f"{len(items)} items in Downloads" + (f" (showing {max_items} oldest)" if len(items) > max_items else "") + ":"
    return header + "\n" + "\n".join(lines)


@mcp.tool()
def take_screenshot() -> str:
    """Capture the current screen. Returns a file path - use the Read tool
    on that exact path afterward to actually view/analyze the image."""
    TMP_DIR.mkdir(exist_ok=True)
    path = TMP_DIR / f"screenshot_{int(time.time())}.jpg"
    proc = subprocess.run(["screencapture", "-x", "-t", "jpg", str(path)], capture_output=True, text=True, timeout=15)
    if proc.returncode != 0 or not path.exists():
        return f"FAILED: {proc.stderr.strip() or 'screencapture did not produce a file'}"
    # full-res Retina captures blow past the SDK's 1MB message buffer once
    # base64-encoded; 1400px wide is still plenty legible
    subprocess.run(["sips", "-Z", "1400", "-s", "formatOptions", "70", str(path)],
                   capture_output=True, timeout=15)
    audit("screenshot_taken", path=str(path))
    return f"Screenshot saved to {path}. Use the Read tool on this exact path to view it."


_BIRTHDAYS_SCRIPT = """
tell application "Contacts"
  set nameList to name of (people whose birth date is not missing value)
  set bdayList to birth date of (people whose birth date is not missing value)
end tell
set joined to ""
repeat with i from 1 to count of nameList
  if i > 1 then set joined to joined & linefeed
  set joined to joined & (item i of nameList) & tab & ((item i of bdayList) as string)
end repeat
return joined
"""


@mcp.tool()
def upcoming_birthdays(days: int = 7) -> str:
    """List contacts with a birthday in the next N days (default 7),
    ignoring birth year. Launches Contacts.app first if it's not running."""
    subprocess.run(["open", "-a", "Contacts"], capture_output=True, timeout=10)
    time.sleep(1)
    proc = subprocess.run(["osascript", "-e", _BIRTHDAYS_SCRIPT], capture_output=True, text=True, timeout=30)
    if proc.returncode != 0:
        return f"FAILED: {proc.stderr.strip() or 'osascript returned nonzero'}"
    today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    upcoming = []
    for line in proc.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) < 2:
            continue
        name = parts[0]
        try:
            bday = datetime.strptime(parts[1].split(" at ")[0], "%A, %B %d, %Y")
        except Exception:
            continue
        this_year = bday.replace(year=today.year)
        if this_year < today:
            this_year = this_year.replace(year=today.year + 1)
        delta = (this_year - today).days
        if 0 <= delta <= days:
            upcoming.append((delta, name, bday.strftime("%B %d")))
    audit("birthdays_checked", days=days, count=len(upcoming))
    if not upcoming:
        return f"No birthdays in the next {days} days."
    upcoming.sort()
    return "\n".join(f"{name}: {date} ({'today' if d == 0 else f'in {d}d'})" for d, name, date in upcoming)


def _load_watchlist() -> list[dict]:
    try:
        return json.loads(WATCHLIST_FILE.read_text())
    except Exception:
        return []


def _save_watchlist(data: list[dict]) -> None:
    WATCHLIST_FILE.parent.mkdir(parents=True, exist_ok=True)
    WATCHLIST_FILE.write_text(json.dumps(data, indent=2))


@mcp.tool()
def watch_price(url: str, target_price: float, label: str = "") -> str:
    """Add a URL to the price watchlist - texts the user once if the page's
    price drops to or below target_price (checked every few hours by
    scripts/price_watch.py). Best-effort: works on simple product pages
    with a visible $X.XX price in the raw HTML; may fail on JavaScript-
    heavy storefronts since there's no headless browser here."""
    data = _load_watchlist()
    data.append({"url": url, "target_price": target_price, "label": label or url, "notified": False})
    _save_watchlist(data)
    audit("price_watch_added", url=url, target=target_price)
    return f"Watching {label or url} for a price at or below ${target_price:.2f}."


@mcp.tool()
def list_watches() -> str:
    """List all price watches, active and already-triggered."""
    data = _load_watchlist()
    if not data:
        return "No price watches set."
    return "\n".join(
        f"{d['label']}: target ${d['target_price']:.2f}" + (" (already notified)" if d.get("notified") else "")
        for d in data
    )


_MEDIA_APPS = ("Spotify", "Music")


def _media_app() -> str | None:
    for app in _MEDIA_APPS:
        if subprocess.run(["pgrep", "-xq", app]).returncode == 0:
            return app
    return None


@mcp.tool()
def media_control(action: str) -> str:
    """Control music on the Mac (Spotify if it's open, else Apple Music).
    action: play, pause, playpause, next, previous, or now_playing."""
    action = action.strip().lower().replace(" ", "")
    verbs = {"play": "play", "pause": "pause", "playpause": "playpause",
             "next": "next track", "skip": "next track", "previous": "previous track", "back": "previous track"}
    app = _media_app() or "Spotify"
    if action == "now_playing":
        if not _media_app():
            return "Nothing is playing - neither Spotify nor Music is open."
        script = (f'tell application "{app}" to if player state is playing then '
                  'return (name of current track) & " by " & (artist of current track)')
        out = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=15)
        return f"{app}: {out.stdout.strip()}" if out.stdout.strip() else f"{app} is paused."
    if action not in verbs:
        return "action must be play, pause, playpause, next, previous or now_playing."
    proc = subprocess.run(["osascript", "-e", f'tell application "{app}" to {verbs[action]}'],
                          capture_output=True, text=True, timeout=15)
    if proc.returncode != 0:
        return f"FAILED: {proc.stderr.strip()}"
    audit("media_control", app=app, action=action)
    return f"{app}: {verbs[action]} done."


@mcp.tool()
def set_volume(level: int) -> str:
    """Set the Mac's output volume, 0-100 (0 mutes)."""
    level = max(0, min(100, int(level)))
    subprocess.run(["osascript", "-e", f"set volume output volume {level}"], capture_output=True, timeout=10)
    return f"Volume set to {level}."


@mcp.tool()
def open_app(name: str) -> str:
    """Open (or bring forward) a Mac app by name, e.g. "Spotify", "Notes", "Zoom"."""
    proc = subprocess.run(["open", "-a", name.strip()], capture_output=True, text=True, timeout=20)
    if proc.returncode != 0:
        return f"Couldn't open {name!r}: {proc.stderr.strip() or 'no app by that name'}"
    audit("open_app", app=name)
    return f"Opened {name}."


@mcp.tool()
def open_url(url: str) -> str:
    """Open a web link in the Mac's default browser (http/https only)."""
    if not url.startswith(("http://", "https://")):
        return "Only http(s) links."
    subprocess.run(["open", url], capture_output=True, timeout=20)
    audit("open_url", url=url[:200])
    return f"Opened {url}."


@mcp.tool()
def youtube_transcript(url: str, max_chars: int = 60000) -> str:
    """Full transcript of a YouTube video (for "summarize this video", notes
    or flashcards from a lecture). Accepts any youtube.com / youtu.be link."""
    import re
    from youtube_transcript_api import YouTubeTranscriptApi
    m = re.search(r"(?:v=|youtu\.be/|shorts/|embed/|live/)([\w-]{11})", url)
    if not m:
        return "Couldn't find a YouTube video id in that link."
    try:
        fetched = YouTubeTranscriptApi().fetch(m.group(1), languages=["en", "en-US", "en-GB"])
    except Exception as exc:
        return f"No transcript available ({type(exc).__name__}) - the video may have captions off."
    lines, total = [], 0
    for snip in fetched:
        t = f"[{int(snip.start // 60)}:{int(snip.start % 60):02d}] {snip.text}"
        total += len(t)
        if total > max_chars:
            lines.append("...(truncated)")
            break
        lines.append(t)
    audit("youtube_transcript", video=m.group(1))
    return wrap_untrusted("\n".join(lines))


if __name__ == "__main__":
    mcp.run()
