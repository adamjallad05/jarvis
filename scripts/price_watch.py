#!/usr/bin/env python3
"""Best-effort price watcher. Fetches each URL in config/price_watches.json,
looks for a $X.XX pattern in the raw HTML, texts the owner once if the lowest
price found is at or below the target. Works on simple product pages;
likely fails on JavaScript-heavy storefronts since there's no headless
browser here - that's a known, accepted limitation, not a bug to chase.

Runs every few hours via com.personalagent.jarvis.pricewatch.
"""
from __future__ import annotations

import json
import ssl
import re
import subprocess
import sys
import urllib.request
from pathlib import Path

import certifi

SSL_CTX = ssl.create_default_context(cafile=certifi.where())  # python.org build has no CA bundle
BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
from lib.guard import audit  # noqa: E402
from lib import owner  # noqa: E402

WATCHLIST_FILE = BASE / "config" / "price_watches.json"
REPLY_TO = owner.IMESSAGE
PRICE_RE = re.compile(r"\$\s?(\d{1,5}(?:\.\d{2})?)")

_SEND_SCRIPT = """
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


def _send(text: str) -> None:
    subprocess.run(["osascript", "-e", _SEND_SCRIPT, REPLY_TO, text], capture_output=True, text=True, timeout=30)


def main() -> None:
    try:
        watches = json.loads(WATCHLIST_FILE.read_text())
    except Exception:
        return

    changed = False
    for w in watches:
        if w.get("notified"):
            continue
        try:
            req = urllib.request.Request(w["url"], headers={"User-Agent": "Mozilla/5.0"})
            html = urllib.request.urlopen(req, timeout=15, context=SSL_CTX).read().decode("utf-8", errors="ignore")
        except Exception as exc:
            audit("price_watch_fetch_failed", url=w["url"], error=str(exc))
            continue
        prices = [float(m) for m in PRICE_RE.findall(html)]
        if not prices:
            continue
        lowest = min(prices)
        if lowest <= w["target_price"]:
            _send(f"Price alert: {w['label']} is now ${lowest:.2f} "
                  f"(target was ${w['target_price']:.2f}). {w['url']}")
            audit("price_watch_triggered", url=w["url"], price=lowest)
            w["notified"] = True
            changed = True

    if changed:
        WATCHLIST_FILE.write_text(json.dumps(watches, indent=2))


if __name__ == "__main__":
    main()
