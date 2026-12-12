#!/usr/bin/env python3
"""Turn text into a voice note (Kokoro, the same local voice as voice mode).

make_voice_note renders speech to an .m4a in tmp/ and returns the path; send it
with the imessage tool's send_attachment. Rendering is local and offline.
Falls back to macOS `say` if the Kokoro model files are missing.
"""
from __future__ import annotations

import os
import subprocess
import sys
import wave
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
from lib.guard import audit  # noqa: E402

from mcp.server.mcpserver import MCPServer  # noqa: E402

mcp = MCPServer("audio")
TMP_DIR = BASE / "tmp"
KOKORO_MODEL = BASE / "models" / "kokoro" / "kokoro-v1.0.int8.onnx"
KOKORO_VOICES = BASE / "models" / "kokoro" / "voices-v1.0.bin"
VOICE = os.environ.get("JARVIS_TTS_VOICE", "bm_george")
MAX_CHARS = 4000  # ~4-5 minutes of speech


def _render_wav(text: str, out: Path) -> None:
    if KOKORO_MODEL.exists() and KOKORO_VOICES.exists():
        import numpy as np
        from kokoro_onnx import Kokoro
        samples, sr = Kokoro(str(KOKORO_MODEL), str(KOKORO_VOICES)).create(
            text, voice=VOICE, speed=1.0, lang="en-gb")
        pcm = (np.clip(samples, -1, 1) * 32767).astype(np.int16)
        with wave.open(str(out), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(sr)
            w.writeframes(pcm.tobytes())
    else:
        subprocess.run(["say", "-o", str(out), "--data-format=LEI16@22050", text], check=True, timeout=300)


@mcp.tool()
def make_voice_note(text: str, name: str = "") -> str:
    """Render `text` as spoken audio and return the .m4a path. Write it the way
    you'd say it out loud (no bullet points, emoji or URLs). Then send it with
    imessage send_attachment. Up to ~4000 characters."""
    text = " ".join(text.split())[:MAX_CHARS]
    if not text:
        return "REFUSED: no text."
    TMP_DIR.mkdir(exist_ok=True)
    stem = (name or "jarvis_voice_note") + datetime.now().strftime("_%Y%m%d_%H%M")
    wav, m4a = TMP_DIR / f"{stem}.wav", TMP_DIR / f"{stem}.m4a"
    try:
        _render_wav(text, wav)
        subprocess.run(["afconvert", "-f", "m4af", "-d", "aac", str(wav), str(m4a)],
                       check=True, capture_output=True, timeout=120)
    except Exception as exc:
        audit("voice_note_error", error=str(exc)[:200])
        return f"FAILED: {str(exc)[:200]}"
    finally:
        wav.unlink(missing_ok=True)
    audit("voice_note_made", path=str(m4a), chars=len(text))
    return str(m4a)


if __name__ == "__main__":
    mcp.run()
