#!/usr/bin/env python3
"""Voice memo -> journal.

Watches the iCloud-synced Voice Memos folder for new recordings, transcribes
each one locally with faster-whisper (nothing leaves the Mac for the
transcription step), then hands the transcript to Jarvis to file in the
journal under a sensible category and text a one-line confirmation.

First run only records the existing memos as already seen, so the backlog
is never dumped into the journal. Runs every 5 min via
com.personalagent.jarvis.voicememos.
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
from lib.guard import audit  # noqa: E402
from lib import owner  # noqa: E402

MEMO_DIR = Path.home() / "Library/Group Containers/group.com.apple.VoiceMemos.shared/Recordings"
STATE_FILE = BASE / "scripts" / "voice_memo_state.json"
MODEL = "base.en"
SETTLE_SECONDS = 60  # skip files iCloud may still be writing


def _transcribe(path: Path) -> str:
    from faster_whisper import WhisperModel

    model = WhisperModel(MODEL, device="cpu", compute_type="int8")
    segments, _ = model.transcribe(str(path), vad_filter=True)
    return " ".join(s.text.strip() for s in segments).strip()


def main() -> None:
    try:
        memos = sorted(MEMO_DIR.glob("*.m4a"))
    except PermissionError as exc:
        audit("voice_memo_error", error=str(exc))
        return

    if not STATE_FILE.exists():
        STATE_FILE.write_text(json.dumps({"seen": [m.name for m in memos]}))
        audit("voice_memo_baseline", count=len(memos))
        return
    seen = set(json.loads(STATE_FILE.read_text()).get("seen", []))

    now = time.time()
    for memo in memos:
        if memo.name in seen or now - memo.stat().st_mtime < SETTLE_SECONDS:
            continue
        try:
            text = _transcribe(memo)
        except Exception as exc:
            audit("voice_memo_transcribe_failed", memo=memo.name, error=str(exc))
            continue
        if text:
            subprocess.run(
                [str(BASE / "jarvis"), "-c",
                 f"This is a transcript of a voice memo {owner.NAME} just recorded. Log it to the journal "
                 "via log_entry, picking the best category (workout, food, mood, note, idea, etc.) "
                 "and cleaning up filler words but keeping all the substance. Then send "
                 f"{owner.IMESSAGE} one short iMessage confirming what was logged.\n\n"
                 f"Transcript: {text}"],
                cwd=BASE, capture_output=True, text=True, timeout=300,
            )
        audit("voice_memo_processed", memo=memo.name, chars=len(text))
        seen.add(memo.name)
        STATE_FILE.write_text(json.dumps({"seen": sorted(seen)}))


if __name__ == "__main__":
    main()
