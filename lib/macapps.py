"""Helpers for scripting Mac apps from background (launchd) jobs."""
from __future__ import annotations

import subprocess
import time


def ensure_running(app: str, settle: float = 3.0) -> None:
    """Background jobs get AppleScript error -600 ("Application isn't
    running") instead of auto-launching the app, so start it hidden first."""
    if subprocess.run(["pgrep", "-xq", app]).returncode == 0:
        return
    subprocess.run(["open", "-g", "-j", "-a", app], capture_output=True)
    time.sleep(settle)


# The app quit before the script reached it: nothing ran, always safe to retry.
_NOT_RUNNING = "(-600)"
# The app quit mid-script: a read can be retried, but a write may already have
# happened, so writes only retry on _NOT_RUNNING.
_CONNECTION_LOST = "(-609)"


def run_app_script(app: str, argv: list[str], timeout: float, write: bool = False) -> subprocess.CompletedProcess:
    """Run an osascript command that drives `app`, relaunching the app and
    retrying once if it disappeared underneath the script.

    macOS automatically terminates hidden, idle apps - which is exactly how
    ensure_running() starts them - so Calendar in particular can quit between
    the pgrep check and the query, failing with -600 or -609. Raises
    subprocess.TimeoutExpired like subprocess.run."""
    retry_on = (_NOT_RUNNING,) if write else (_NOT_RUNNING, _CONNECTION_LOST)
    for attempt in range(2):
        ensure_running(app)
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
        if proc.returncode == 0 or attempt or not any(code in proc.stderr for code in retry_on):
            return proc
        time.sleep(2)
    return proc
