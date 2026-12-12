#!/usr/bin/env python3
"""Always-on voice trigger: say "Hey Jarvis", then your request, out loud.

Pipeline, all local except the Jarvis run itself:
  1. openWakeWord listens to the default mic for "hey jarvis" (on-device,
     nothing recorded or sent while idle).
  2. The request is captured straight from the wake word onward - the chime
     plays without pausing the mic, and a short pre-roll is kept - so
     "Hey Jarvis what's on my calendar" works in one breath. Silero VAD
     (bundled with openWakeWord) decides when you've stopped talking.
  3. faster-whisper base.en transcribes it (~0.5 s once loaded).
  4. `./jarvis -c` runs it with voice_preamble.txt. While it works, a short
     cached acknowledgement plays; the "SAY:" line of the answer is then
     spoken with Kokoro (local neural TTS, British male voice), sentence by
     sentence so speech starts before the whole reply is synthesized.
     Falls back to macOS `say` if the Kokoro model files are missing.

Memory: idle, only the wake-word + VAD models are resident (~140 MB).
Whisper (~450 MB), Kokoro (~190 MB) and the Jarvis session load on the first
request; after IDLE_UNLOAD_S of quiet the session is closed and the listener
re-execs itself, since Python/onnxruntime never hand freed model memory back
to macOS. Keeping everything warm froze the 8 GB MacBook.

Sends, deletes, orders and posts are never done straight from a voice
request - anyone in the room, or a TV, can say the wake word. Jarvis returns
a PENDING action instead; this listener reads it back and only runs it after
a spoken "yes". See voice_preamble.txt.

Launched by "~/Applications/Jarvis Voice.app" (so macOS grants it the mic),
which the com.personalagent.jarvis.voice LaunchAgent opens at login. Env
overrides: JARVIS_TTS_VOICE (Kokoro voice, default bm_george),
JARVIS_VOICE (`say` fallback voice), JARVIS_WAKE_THRESHOLD (default 0.5),
JARVIS_TTS_SPEED (default 1.0).
"""
from __future__ import annotations

import collections
import os
import queue
import random
import re
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import numpy as np
import sounddevice as sd

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from lib.guard import audit  # noqa: E402
from lib import owner  # noqa: E402

PREAMBLE_FILE = BASE / "watcher" / "voice_preamble.txt"
JARVIS_BIN = BASE / "jarvis"
KOKORO_MODEL = BASE / "models" / "kokoro" / "kokoro-v1.0.int8.onnx"
KOKORO_VOICES = BASE / "models" / "kokoro" / "voices-v1.0.bin"
JARVIS_TIMEOUT_SECONDS = 300
MODE_FILE = BASE / "config" / "voice_mode"   # "siri" (default) or "wake"

RATE = 16000
FRAME = 1280                       # 80 ms - openWakeWord's chunk size
WAKE_THRESHOLD = float(os.environ.get("JARVIS_WAKE_THRESHOLD", "0.5"))
TTS_VOICE = os.environ.get("JARVIS_TTS_VOICE", "bm_george")
TTS_SPEED = float(os.environ.get("JARVIS_TTS_SPEED", "1.0"))
SAY_VOICE = os.environ.get("JARVIS_VOICE", "Daniel")

PREROLL_FRAMES = 4                 # 320 ms kept from just before the trigger
VAD_SPEECH = 0.5                   # Silero probability that counts as speech
START_TIMEOUT_S = 4.0              # wake word but nothing said
END_SILENCE_S = 0.7                # this much non-speech after talking ends it
MAX_REQUEST_S = 20.0
CONFIRM_TIMEOUT_S = 6.0
MIN_SPEECH_FRAMES = 4              # < ~0.3 s of speech is treated as nothing
SILENT_MIC_FRAMES = 250            # ~20 s of exact zeros = no mic permission
IDLE_UNLOAD_S = 300                # restart lean after 5 min idle (see docstring)

CHIME_START = "/System/Library/Sounds/Tink.aiff"
CHIME_END = "/System/Library/Sounds/Pop.aiff"
ACKS = ["On it, sir.", "One moment.", "Right away.", "Let me check."]

YES_RE = re.compile(r"\b(yes|yeah|yep|yup|sure|do it|send it|go ahead|confirm|please do)\b", re.I)
NO_RE = re.compile(r"\b(no|nope|cancel|don'?t|stop|never ?mind|hold off)\b", re.I)
WAKE_PREFIX_RE = re.compile(r"^\W*(hey|hi|okay|ok|a)?[\s,]*jarvis\W*", re.I)
# What Whisper tends to invent from silence or noise.
HALLUCINATIONS = {"", "you", "thank you", "thanks", "thank you for watching",
                  "thanks for watching", "sorry", "bye", "okay", "uh", "um", "hmm",
                  "done", "that's done", "it's done", "ok"}
SIRI_ECHO_RE = re.compile(r"^\W*(done|that'?s done|ok(ay)?)\W+", re.I)  # Siri's own "Done."

_SKIP_PREFIXES = ("  JARVIS", "  This prompt", "  connected:", "  unavailable:",
                  "  run  ./jarvis", "  KILL SWITCH")


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def chime(path: str) -> None:
    subprocess.Popen(["afplay", path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


# ---------------------------------------------------------------- speech out

class Voice:
    """Kokoro neural TTS with sentence-level streaming; `say` as fallback."""

    def __init__(self) -> None:
        self.kokoro = None
        self.acks: list = []
        self.available = KOKORO_MODEL.exists() and KOKORO_VOICES.exists()

    def _load(self) -> None:
        if self.kokoro is not None or not self.available:
            return
        try:
            from kokoro_onnx import Kokoro
            self.kokoro = Kokoro(str(KOKORO_MODEL), str(KOKORO_VOICES))
            self.acks = [self._synth(a) for a in ACKS]
        except Exception as exc:
            self.available = False
            audit("voice_tts_load_failed", error=str(exc)[:200])

    def _synth(self, text: str):
        samples, sr = self.kokoro.create(text, voice=TTS_VOICE, speed=TTS_SPEED, lang="en-gb")
        return samples, sr

    def ack(self) -> None:
        self._load()
        if self.acks:
            samples, sr = random.choice(self.acks)
            sd.play(samples, sr)
            sd.wait()
        else:
            subprocess.run(["say", "-v", SAY_VOICE, random.choice(ACKS)], check=False)

    def speak(self, text: str) -> None:
        text = re.sub(r"\s+", " ", text).strip()
        if not text:
            return
        self._load()
        if not self.kokoro:
            subprocess.run(["say", "-v", SAY_VOICE, text], check=False)
            return
        sentences = [s for s in re.split(r"(?<=[.!?])\s+", text) if s.strip()]
        q: queue.Queue = queue.Queue(maxsize=2)

        def produce() -> None:
            for s in sentences:
                try:
                    q.put(self._synth(s))
                except Exception as exc:
                    audit("voice_tts_failed", error=str(exc)[:200])
            q.put(None)

        threading.Thread(target=produce, daemon=True).start()
        while (item := q.get()) is not None:
            samples, sr = item
            sd.play(samples, sr)
            sd.wait()


# ----------------------------------------------------------------- speech in

class Ears:
    def __init__(self) -> None:
        from openwakeword.model import Model
        from openwakeword.utils import download_models
        from openwakeword.vad import VAD
        download_models(model_names=["hey_jarvis"])          # no-op once cached
        self.wake = Model(wakeword_models=["hey_jarvis"], inference_framework="onnx")
        self.vad = VAD()
        self.whisper = None                                   # loaded on first transcribe

    def capture(self, stream: sd.InputStream, preroll: list[np.ndarray],
                start_timeout: float = START_TIMEOUT_S) -> np.ndarray | None:
        """Record until the speaker stops. Returns int16 audio, or None if
        nobody actually spoke."""
        frames = list(preroll)
        speech_frames = 0
        quiet = 0
        end_quiet = int(END_SILENCE_S * RATE / FRAME)
        start = time.monotonic()
        while True:
            chunk, _ = stream.read(FRAME)
            chunk = chunk[:, 0].copy()
            frames.append(chunk)
            if self.vad.predict(chunk) >= VAD_SPEECH:
                speech_frames += 1
                quiet = 0
            elif speech_frames:
                quiet += 1
            elapsed = time.monotonic() - start
            if speech_frames and quiet >= end_quiet:
                break
            if not speech_frames and elapsed > start_timeout:
                return None
            if elapsed > MAX_REQUEST_S:
                break
        return np.concatenate(frames) if speech_frames >= MIN_SPEECH_FRAMES else None

    def transcribe(self, audio: np.ndarray) -> str:
        try:
            if self.whisper is None:
                from faster_whisper import WhisperModel
                self.whisper = WhisperModel("base.en", device="cpu", compute_type="int8")
            segments, _ = self.whisper.transcribe(
                audio.astype(np.float32) / 32768.0, language="en", beam_size=5,
                initial_prompt=f"Hey Jarvis. {owner.NAME} is talking to his assistant.",
                condition_on_previous_text=False)
            text = " ".join(s.text.strip() for s in segments).strip()
        except Exception as exc:
            audit("voice_transcribe_failed", error=str(exc)[:200])
            return ""
        text = SIRI_ECHO_RE.sub("", WAKE_PREFIX_RE.sub("", text)).strip()
        if text.lower().strip(" .!?,") in HALLUCINATIONS:
            return ""
        return text

    def listen_once(self, timeout: float) -> str:
        """Short wake-word-free listen, used right after a yes/no question."""
        with sd.InputStream(samplerate=RATE, channels=1, dtype="int16", blocksize=FRAME) as s:
            self.vad.reset_states()
            audio = self.capture(s, [], start_timeout=timeout)
        return self.transcribe(audio) if audio is not None else ""


# ------------------------------------------------------------------- jarvis

SESSION_MAX_TURNS = 20             # fresh session after this many requests (caps context)


class Brain:
    """One warm Jarvis session (same options as jarvis.py: tools, system
    prompt, safety rules) kept connected on a background event loop, so a
    voice request doesn't pay CLI + MCP-server startup every time. Context
    carries across turns, so follow-up questions work."""

    def __init__(self) -> None:
        import asyncio
        self._asyncio = asyncio
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True).start()
        self.client = None
        self.turns = 0
        self.last_used = 0.0
        # Context carries across turns only while the session is open; it is
        # closed after IDLE_UNLOAD_S, so a follow-up after that starts fresh.

    async def _connect(self):
        import jarvis  # jarvis.py: build_options() is the single source of truth
        from claude_agent_sdk import ClaudeSDKClient
        options = jarvis.build_options()
        # Voice wants a fast spoken answer, not deliberation: skip extended
        # thinking and use low effort. Text/iMessage paths are unaffected.
        options.thinking = {"type": "disabled"}
        options.effort = "low"
        client = ClaudeSDKClient(options=options)
        await client.connect()
        return client

    async def _close(self):
        if self.client is not None:
            try:
                await self.client.disconnect()
            except Exception:
                pass
            self.client = None

    async def _ask(self, prompt: str) -> str:
        from claude_agent_sdk import AssistantMessage, ResultMessage
        if self.client is not None and self.turns >= SESSION_MAX_TURNS:
            await self._close()
        if self.client is None:
            await self._warm()
        self.turns += 1
        self.last_used = time.monotonic()
        now = time.strftime("%A %B %-d, %Y, %-I:%M %p %Z")
        full = (f"[Now: {now}] Request (spoken; same voice rules as before - end with SAY:, "
                f"use PENDING: for sends/deletes/orders): {prompt}")
        lines: list[str] = []
        await self.client.query(full)
        async for msg in self.client.receive_response():
            if isinstance(msg, AssistantMessage):
                for block in msg.content:
                    if getattr(block, "text", None):
                        lines.append(block.text)
                    elif getattr(block, "name", ""):
                        lines.append(f"  · {block.name.split('__', 2)[-1]}")
            elif isinstance(msg, ResultMessage) and msg.subtype != "success":
                audit("voice_run_ended", subtype=msg.subtype)
        return "\n".join(lines)

    async def _warm(self):
        """Connect and prime: the voice rules and Jarvis's big system prompt are
        processed here, before anyone speaks, instead of on the first request."""
        if self.client is None:
            self.client = await self._connect()
            await self.client.query(f"{preamble()}\n\nThis is the start of a voice session. "
                                    f"No request yet - reply with exactly: SAY: Ready.")
            async for _ in self.client.receive_response():
                pass
            self.turns = 0
            self.last_used = time.monotonic()

    def close(self) -> None:
        """Disconnect the session (stops its claude CLI and MCP servers)."""
        try:
            self._asyncio.run_coroutine_threadsafe(self._close(), self.loop).result(timeout=30)
        except Exception as exc:
            audit("voice_brain_close_failed", error=str(exc)[:200])

    def ask(self, prompt: str) -> str:
        fut = self._asyncio.run_coroutine_threadsafe(self._ask(prompt), self.loop)
        try:
            return fut.result(timeout=JARVIS_TIMEOUT_SECONDS)
        except Exception as exc:
            audit("voice_brain_error", error=str(exc)[:300])
            log(f"brain error: {exc} - reconnecting next time")
            self._asyncio.run_coroutine_threadsafe(self._close(), self.loop)
            return ""


BRAIN: Brain | None = None


def run_jarvis(prompt: str) -> str:
    """Use the warm session; fall back to a one-shot ./jarvis -c if it's down."""
    if BRAIN is not None:
        out = BRAIN.ask(prompt)
        if out:
            return out
    try:
        proc = subprocess.run([str(JARVIS_BIN), "-c", f"{preamble()}\n\nRequest (spoken): {prompt}"],
                              cwd=str(BASE), capture_output=True, text=True,
                              timeout=JARVIS_TIMEOUT_SECONDS)
        return proc.stdout or ""
    except subprocess.TimeoutExpired:
        audit("voice_timeout")
        return ""


def parse_reply(stdout: str) -> tuple[str, str]:
    """Return (say_text, pending_action). Falls back to the last plain-text
    block if the model forgot the SAY: line."""
    say = pending = ""
    for line in stdout.splitlines():
        s = line.strip()
        if s.startswith("SAY:"):
            say = s[4:].strip()
        elif s.startswith("PENDING:"):
            pending = s[8:].strip()
    if not say:
        block: list[str] = []
        for l in stdout.splitlines():
            if any(l.startswith(p) for p in _SKIP_PREFIXES):
                continue
            if l.strip().startswith("·"):
                block = []
            elif l.strip():
                block.append(l.strip())
        say = " ".join(block)[:600]
    return say, pending


def preamble() -> str:
    try:
        return owner.fill(PREAMBLE_FILE.read_text())
    except FileNotFoundError:
        return ""


def ask_jarvis(prompt: str, voice: Voice) -> str:
    """Run Jarvis in the background; acknowledge out loud if it's slow."""
    result: dict = {}
    t = threading.Thread(target=lambda: result.update(out=run_jarvis(prompt)), daemon=True)
    started = time.monotonic()
    t.start()
    t.join(2.0)
    if t.is_alive():
        voice.ack()
        t.join()
    log(f"jarvis took {time.monotonic() - started:.1f}s")
    return result.get("out", "")


def handle_request(text: str, ears: Ears, voice: Voice) -> None:
    audit("voice_request", text=text[:300])
    say, pending = parse_reply(ask_jarvis(text, voice))
    if not say and not pending:
        audit("voice_empty_reply")
        voice.speak("Sorry, something went wrong on my end.")
        return
    voice.speak(say)
    if not pending:
        return
    audit("voice_pending", action=pending[:300])
    log(f"pending: {pending}")
    answer = ears.listen_once(CONFIRM_TIMEOUT_S)
    log(f"confirm answer: {answer!r}")
    if answer and YES_RE.search(answer) and not NO_RE.search(answer):
        audit("voice_pending_confirmed", action=pending[:300])
        out = ask_jarvis(
            f"[Confirmed by voice] {owner.NAME} heard this proposed action read back and said "
            f"yes: {pending}\nCarry out exactly that action now, nothing more, then end with a "
            f"SAY: line confirming it in a few words.", voice)
        voice.speak(parse_reply(out)[0] or "Done.")
    else:
        audit("voice_pending_cancelled", action=pending[:300], answer=answer[:100])
        voice.speak("Very well, I won't.")


# --------------------------------------------------------------------- main

def trigger_mode() -> str:
    try:
        mode = MODE_FILE.read_text().strip().lower()
    except FileNotFoundError:
        mode = ""
    return mode if mode in ("siri", "wake") else "siri"


TRIGGER = threading.Event()
LAST_ACTIVE = time.monotonic()
LOADED = False                     # Whisper / Kokoro / Jarvis session may be in memory


def release_if_idle() -> None:
    """After IDLE_UNLOAD_S quiet, close the Jarvis session and re-exec this
    process to get back to the lean idle footprint. Called from the listening
    loops, so nothing is mid-use."""
    if not LOADED or time.monotonic() - LAST_ACTIVE < IDLE_UNLOAD_S:
        return
    if BRAIN is not None:
        BRAIN.close()                 # stops its claude CLI + MCP servers; exec would orphan them
    log("idle - restarting lean (dropping whisper, tts, jarvis session)")
    sys.stdout.flush()
    sys.stderr.flush()
    os.execv(sys.executable, [sys.executable, *sys.argv])


def wait_for_wake_word(ears: Ears, stream: sd.InputStream) -> list[np.ndarray]:
    """Always-open mic: block until "hey jarvis" is heard. Returns pre-roll."""
    ears.wake.reset()
    ears.vad.reset_states()
    ring: collections.deque = collections.deque(maxlen=PREROLL_FRAMES)
    zero_frames = 0
    while True:
        release_if_idle()
        chunk, _ = stream.read(FRAME)
        chunk = chunk[:, 0].copy()
        if not chunk.any():
            zero_frames += 1
            if zero_frames == SILENT_MIC_FRAMES:
                log("mic is returning pure silence - Microphone permission is probably "
                    "missing (System Settings > Privacy & Security > Microphone)")
                audit("voice_mic_silent")
            continue
        zero_frames = 0
        ring.append(chunk)
        ears.vad.predict(chunk)                               # keep VAD state warm
        score = ears.wake.predict(chunk)["hey_jarvis"]
        if score >= WAKE_THRESHOLD:
            log(f"wake word (score {score:.2f})")
            return list(ring)[-2:]


def main() -> None:
    global BRAIN, LAST_ACTIVE, LOADED
    log("loading wake-word model")
    ears = Ears()
    voice = Voice()
    BRAIN = Brain()                   # connects on the first request, not here
    log(f"tts: {'kokoro ' + TTS_VOICE if voice.available else 'say ' + SAY_VOICE}"
        f" (loaded on demand, released after {IDLE_UNLOAD_S}s idle)")
    mode = trigger_mode()
    signal.signal(signal.SIGUSR1, lambda *_: TRIGGER.set())
    mic = sd.query_devices(kind="input")["name"]
    if mode == "wake":
        log(f"listening for 'hey jarvis' on: {mic}")
    else:
        log(f"ready - mic stays off until triggered (Hey Siri, Jarvis / SIGUSR1); mic: {mic}")
    audit("voice_listener_started", mode=mode)
    while True:
        if mode == "siri":
            while not TRIGGER.wait(timeout=30):   # no mic open while waiting - no orange dot
                release_if_idle()
            TRIGGER.clear()
            log("triggered")
        with sd.InputStream(samplerate=RATE, channels=1, dtype="int16", blocksize=FRAME) as stream:
            preroll = wait_for_wake_word(ears, stream) if mode == "wake" else []
            ears.vad.reset_states()
            chime(CHIME_START)                                # async: mic keeps recording
            t0 = time.monotonic()
            audio = ears.capture(stream, preroll,
                                 start_timeout=START_TIMEOUT_S if mode == "wake" else 6.0)
        # mic closed from here until Jarvis is done talking, so it can't hear itself
        if audio is None:
            log("no request heard")
            continue
        chime(CHIME_END)
        LOADED, LAST_ACTIVE = True, time.monotonic()
        text = ears.transcribe(audio)
        log(f"heard: {text!r} ({len(audio) / RATE:.1f}s audio, ready in {time.monotonic() - t0:.1f}s)")
        if not text:
            voice.speak("Sorry, I didn't catch that.")
            continue
        try:
            handle_request(text, ears, voice)
        except Exception as exc:
            audit("voice_error", error=str(exc)[:300])
            log(f"error: {exc}")
            voice.speak("Sorry, something went wrong.")
        LAST_ACTIVE = time.monotonic()
        time.sleep(1.0)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
