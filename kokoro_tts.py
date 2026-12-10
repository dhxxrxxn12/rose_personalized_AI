"""Optional offline natural voice for Rose (Kokoro, runs on your Mac).

Setup, once:   ./venv/bin/pip install kokoro-onnx soundfile
               ./venv/bin/python setup_voice.py
Then restart Rose and pick one of the "Offline natural voices" in the voice list.
"""
import io
import os
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
MODEL = os.path.join(HERE, "models", "kokoro-v1.0.int8.onnx")
VOICES = os.path.join(HERE, "models", "voices-v1.0.bin")

_lock = threading.Lock()
_engine = None


def available() -> bool:
    try:
        import kokoro_onnx  # noqa: F401
        import soundfile  # noqa: F401
    except ImportError:
        return False
    return os.path.exists(MODEL) and os.path.exists(VOICES)


def warm() -> bool:
    """Load the model ahead of the first reply so it doesn't stall the voice."""
    global _engine
    if not available():
        return False
    with _lock:
        if _engine is None:
            from kokoro_onnx import Kokoro
            _engine = Kokoro(MODEL, VOICES)
    return True


def _fade(audio, rate=48000):
    """Short fades hide the click at the start/end of each synthesized chunk."""
    try:
        length = len(audio)
    except TypeError:
        return audio
    if length < 2:
        return audio
    fade = min(int(rate * 0.008), length // 2)  # about 8 ms
    if fade < 2:
        return audio
    try:
        import numpy as np
        ramp = np.linspace(0.0, 1.0, fade, dtype=audio.dtype)
        audio[:fade] *= ramp
        audio[-fade:] *= ramp[::-1]
    except Exception:
        pass
    return audio


def synth(text: str, voice: str = "bf_emma", speed: float = 1.0) -> bytes:
    """Turn text into WAV audio. Voices starting with 'b' are British, 'a' American."""
    global _engine
    import soundfile as sf
    lang = "en-gb" if voice.startswith("b") else "en-us"
    try:
        speed = min(1.3, max(0.7, float(speed)))
    except (TypeError, ValueError):
        speed = 1.0
    with _lock:
        if _engine is None:
            from kokoro_onnx import Kokoro
            _engine = Kokoro(MODEL, VOICES)
        audio, rate = _engine.create(text, voice=voice, speed=speed, lang=lang)
    buf = io.BytesIO()
    sf.write(buf, _fade(audio, rate), rate, format="WAV", subtype="PCM_16")
    return buf.getvalue()
