"""Speech to text with faster-whisper, running locally on the server CPU."""
import io
import logging
import os
import threading
import time
import wave

import numpy as np

log = logging.getLogger("webnote.stt")
# Words the user says often, so the model hears "to-dos" rather than "two do's" or "tissues".
HINT = "To-dos, habits, calendar, notes, remind me to."
_model = None


def _samples(wav_bytes: bytes) -> np.ndarray:
    """A 16-bit WAV as the 16 kHz mono float samples the model wants. The device records at
    16 kHz mono already; other rates and stereo are converted simply."""
    with wave.open(io.BytesIO(wav_bytes)) as w:
        if w.getsampwidth() != 2:
            raise ValueError("the recording must be 16-bit")
        rate, channels = w.getframerate(), w.getnchannels()
        audio = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float32) / 32768.0
    if channels > 1:
        audio = audio.reshape(-1, channels).mean(axis=1)
    if rate != 16000 and len(audio):
        n = int(len(audio) * 16000 / rate)
        audio = np.interp(np.linspace(0, len(audio) - 1, n), np.arange(len(audio)), audio).astype(np.float32)
    return audio


_lock = threading.Lock()


def _load():
    global _model
    with _lock:
        if _model is None:
            from faster_whisper import WhisperModel  # heavy import

            _model = WhisperModel(os.getenv("WHISPER_MODEL", "base.en"), device="cpu", compute_type="int8")
            # The first transcription also loads the voice-activity filter; do it now.
            list(_model.transcribe(np.zeros(16000, dtype=np.float32), vad_filter=True)[0])
    return _model


def warm_up() -> None:
    """Load the model in the background at server start; otherwise the first voice note
    after a restart waited ~8 s for it."""
    def run():
        try:
            t0 = time.time()
            _load()
            log.info("whisper model loaded in %.1f s", time.time() - t0)
        except Exception as e:
            log.error("whisper model not loaded: %s", e)

    threading.Thread(target=run, daemon=True).start()


def transcribe(wav_bytes: bytes) -> str:
    audio = _samples(wav_bytes)
    segments, _ = _load().transcribe(audio, vad_filter=True, initial_prompt=HINT)
    return " ".join(s.text.strip() for s in segments).strip()
