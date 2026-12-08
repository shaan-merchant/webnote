"""Spoken replies: text -> 16 kHz 16-bit mono WAV for the board's speaker, made locally with Piper.

The voice file lives outside the project (it is 60 MB): PIPER_VOICE in .env, default
~/.webnote/piper/en_US-lessac-medium.onnx. Download others with
    python -m piper.download_voices --download-dir ~/.webnote/piper <voice name>
WEBNOTE_SPEAK=0 in .env turns spoken replies off on the server side.

Clips are kept in memory for a few minutes under a short random id; the board fetches one
with GET /v1/say/{id} right after drawing the reply.
"""
import io
import logging
import os
import secrets
import threading
import time
import wave

import numpy as np

log = logging.getLogger("webnote.tts")

ENABLED = os.getenv("WEBNOTE_SPEAK", "1") != "0"
VOICE_PATH = os.path.expanduser(os.getenv("PIPER_VOICE", "~/.webnote/piper/en_US-lessac-medium.onnx"))
RATE = 16000          # what the board's codec is set up for
MAX_CHARS = 400       # about 25 s of speech; the board's buffer holds 30 s
KEEP_S = 300          # how long a clip can be fetched
KEEP_N = 8

_voice = None
_lock = threading.Lock()
_clips: dict[str, tuple[float, bytes]] = {}


def _load():
    global _voice
    with _lock:
        if _voice is None:
            import onnxruntime
            from piper_tts import PiperVoice
            t0 = time.time()
            voice = PiperVoice.load(VOICE_PATH)
            # Piper's default session uses every core; inside the server that made each reply
            # take 1.3 s instead of 0.1 s (threads fighting). A few threads is plenty.
            opts = onnxruntime.SessionOptions()
            opts.intra_op_num_threads = 4
            opts.inter_op_num_threads = 1
            voice.session = onnxruntime.InferenceSession(VOICE_PATH, sess_options=opts, providers=["CPUExecutionProvider"])
            _voice = voice
            list(_voice.synthesize("Ready."))  # the first synthesis is slow; do it now
            log.info("piper voice %s loaded in %.1f s", os.path.basename(VOICE_PATH), time.time() - t0)
    return _voice


def warm_up() -> None:
    """Load the voice in the background so the first reply is not slow."""
    if not ENABLED:
        return

    def run():
        try:
            _load()
        except Exception as e:  # missing voice file or package: replies still work, just silent
            log.error("piper voice not loaded: %s", e)

    threading.Thread(target=run, daemon=True).start()


def _resample(x: np.ndarray, src: int, dst: int) -> np.ndarray:
    """Band-limited resample of a short clip by cutting the spectrum (fine for a few seconds)."""
    if src == dst or not len(x):
        return x
    n = int(round(len(x) * dst / src))
    spec = np.fft.rfft(x)
    keep = n // 2 + 1
    out = np.fft.irfft(spec[:keep] if keep <= len(spec) else np.pad(spec, (0, keep - len(spec))), n)
    return out * (n / len(x))


def synthesize(text: str) -> bytes:
    """WAV bytes (16 kHz, 16-bit, mono) for the text."""
    voice = _load()
    t0 = time.time()
    chunks = list(voice.synthesize(text))
    if not chunks:
        return b""
    t1 = time.time()
    x = np.concatenate([c.audio_float_array for c in chunks]).astype(np.float64)
    x = _resample(x, chunks[0].sample_rate, RATE)
    log.debug("piper %.2f s, resample %.2f s", t1 - t0, time.time() - t1)
    pcm = (np.clip(x, -1.0, 1.0) * 32767).astype("<i2").tobytes()
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm)
    return buf.getvalue()


def speech_for(reply: dict) -> str:
    """What to say for a reply: the agent's own spoken line, else built from the screen."""
    said = (reply.get("speech") or "").strip()
    if said:
        return said
    title, body, items = reply.get("title", ""), reply.get("body", ""), reply.get("items") or []
    if reply.get("screen") == "mission":  # rules mode saved the words as a note: don't read them back
        return f"Saved a note: {title}." if title else "Saved as a note."
    parts = [p for p in (title, body) if p]
    if len(parts) == 2 and parts[0].strip(" .?!").lower() == parts[1].strip(" .?!").lower():
        parts = parts[:1]
    if items:
        parts.append(", ".join(items[:3]) + (f", and {len(items) - 3} more" if len(items) > 3 else ""))
    return ". ".join(p.rstrip(".") for p in parts) + "."


def attach(reply: dict) -> dict:
    """Add a spoken clip to a reply: "a" = clip id, "al" = WAV length in bytes.
    Removes the agent's "speech" field, which the board does not need."""
    said = speech_for(reply)
    reply.pop("speech", None)
    if not ENABLED or not said.strip(". "):
        return reply
    said = said[:MAX_CHARS]
    try:
        t0 = time.time()
        wav = synthesize(said)
    except Exception as e:
        log.error("speech failed: %s", e)
        return reply
    if not wav:
        return reply
    now = time.time()
    for k, (t, _) in list(_clips.items()):
        if now - t > KEEP_S:
            _clips.pop(k, None)
    while len(_clips) >= KEEP_N:
        _clips.pop(next(iter(_clips)))
    clip_id = secrets.token_urlsafe(6)
    _clips[clip_id] = (now, wav)
    log.info("speech %.1f s of audio made in %.2f s: %s", (len(wav) - 44) / (2 * RATE), time.time() - t0, said)
    reply["a"] = clip_id
    reply["al"] = len(wav)
    return reply


def clip(clip_id: str) -> bytes | None:
    entry = _clips.get(clip_id)
    return entry[1] if entry else None
