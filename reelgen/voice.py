"""Narration: offline timing audio, Windows SAPI voice, imported WAV, word timing helpers."""

from __future__ import annotations

import array
import io
import math
import os
import re
import shutil
import struct
import subprocess
import tempfile
import wave
from pathlib import Path

from .errors import DependencyMissing, RenderError
from .models import WordTiming

SR = 24000
WORD_RE = re.compile(r"\S+")


def wav_duration(data_or_path: bytes | str | Path) -> float:
    f = io.BytesIO(data_or_path) if isinstance(data_or_path, bytes) else open(data_or_path, "rb")
    with f, wave.open(f, "rb") as w:
        return w.getnframes() / float(w.getframerate())


def proportional_words(text: str, start: float, end: float) -> list[WordTiming]:
    words = WORD_RE.findall(text)
    if not words:
        return []
    weights = [max(1, len(re.sub(r"\W", "", w))) + 1 for w in words]
    total = sum(weights)
    span = max(0.01, end - start)
    out, t = [], start
    for w, wt in zip(words, weights, strict=True):
        dur = span * wt / total
        out.append(WordTiming(word=w, start=round(t, 3), end=round(t + dur, 3)))
        t += dur
    return out


def words_from_char_alignment(text: str, chars: list[str], starts: list[float], ends: list[float]) -> list[WordTiming]:
    """Collapse per-character alignment (ElevenLabs) into word timings."""
    out: list[WordTiming] = []
    cur, cs, ce = "", None, None
    for ch, s, e in zip(chars, starts, ends, strict=False):
        if ch.isspace():
            if cur:
                out.append(WordTiming(word=cur, start=round(cs, 3), end=round(ce, 3)))
            cur, cs, ce = "", None, None
            continue
        if not cur:
            cs = s
        cur += ch
        ce = e
    if cur:
        out.append(WordTiming(word=cur, start=round(cs, 3), end=round(ce, 3)))
    return out


def timing_audio(text: str, wps: float = 2.8) -> tuple[bytes, float, list[WordTiming]]:
    """Clearly-labelled NON-SPEECH timing audio for CI/preview: one soft tone per word.

    Duration follows word count, so captions and cuts are timed realistically
    without any TTS. Manifests label it ``timing_audio``.
    """
    words = WORD_RE.findall(text) or ["…"]
    dur = round(max(0.6, len(words) / wps + 0.2), 3)
    n = int(round(dur * SR))
    timings = proportional_words(text, 0.08, dur - 0.08)
    samples = bytearray(n * 2)
    for i, wt in enumerate(timings):
        f0 = 170 + 30 * ((i * 7) % 5)
        a, b = int(wt.start * SR), int((wt.end - 0.04) * SR)
        length = max(1, b - a)
        for k in range(a, min(b, n)):
            env = math.sin(math.pi * (k - a) / length)
            t = k / SR
            v = 0.18 * env * (math.sin(2 * math.pi * f0 * t) + 0.35 * math.sin(4 * math.pi * f0 * t))
            struct.pack_into("<h", samples, k * 2, int(v * 32767))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(bytes(samples))
    return buf.getvalue(), dur, timings



KOKORO_DIR = Path(os.environ.get("REELGEN_MODELS") or Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "reelgen" / "models")
KOKORO_MODEL = "kokoro-v1.0.int8.onnx"
KOKORO_VOICES = "voices-v1.0.bin"
# SHA-256 of the files from github.com/thewh1teagle/kokoro-onnx release model-files-v1.1 (pinned 2026-12-06).
KOKORO_SHA256 = {
    KOKORO_MODEL: "ae315a79b623f244700e4afb9246c46a26066782e049ba174bf3ba433970ee9c",
    KOKORO_VOICES: "bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d",
}
_KOKORO = None


def kokoro_speech(text: str, voice: str = "af_heart", speed: float = 1.0) -> tuple[bytes, float, list[WordTiming]]:
    """Free local neural voice (Kokoro-82M, Apache-2.0). Runs offline on this PC; no account or key."""
    global _KOKORO
    try:
        from kokoro_onnx import Kokoro  # noqa: PLC0415
    except ImportError as exc:
        raise DependencyMissing("The local Kokoro voice needs the 'kokoro-onnx' package.",
                                hint="pip install -r requirements-voice.txt (inside the venv)") from exc
    m, v = KOKORO_DIR / KOKORO_MODEL, KOKORO_DIR / KOKORO_VOICES
    if not (m.exists() and v.exists()):
        raise DependencyMissing(f"Kokoro model files are missing in {KOKORO_DIR}.",
                                hint="Download kokoro-v1.0.int8.onnx and voices-v1.0.bin (see README: Local voice).")
    if _KOKORO is None:
        from .artifacts import sha256_file  # noqa: PLC0415

        for f in (m, v):
            if sha256_file(f) != KOKORO_SHA256[f.name]:
                raise DependencyMissing(f"{f.name} does not match its pinned SHA-256; refusing to load it.",
                                        hint="Delete it and download it again from the official release (README: Local voice).")
        _KOKORO = Kokoro(str(m), str(v))
    lang = "en-gb" if voice[:1] == "b" else "en-us"
    samples, sr = _KOKORO.create(text, voice=voice, speed=speed, lang=lang)
    pcm = array.array("h", (int(max(-1.0, min(1.0, float(x))) * 32767) for x in samples))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(int(sr))
        w.writeframes(pcm.tobytes())
    dur = len(samples) / float(sr)
    return buf.getvalue(), dur, proportional_words(text, 0.05, max(0.1, dur - 0.08))


SAPI_SCRIPT = Path(__file__).parent / "providers" / "sapi.ps1"


def sapi_available() -> bool:
    return shutil.which("powershell") is not None and SAPI_SCRIPT.exists()


def sapi_speech(text: str, voice: str | None = None) -> tuple[bytes, float, list[WordTiming]]:
    """Free offline Windows voice (System.Speech). Text goes through a UTF-8 file, never the command line."""
    if not sapi_available():
        raise DependencyMissing("Windows SAPI voice is unavailable on this machine.",
                                hint="Use voice = \"timing\" for CI, or configure ElevenLabs.")
    with tempfile.TemporaryDirectory() as td:
        tfile, wfile = Path(td) / "line.txt", Path(td) / "line.wav"
        tfile.write_text(text, encoding="utf-8")
        args = ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(SAPI_SCRIPT),
                "-TextFile", str(tfile), "-OutFile", str(wfile)]
        if voice:
            args += ["-Voice", voice]
        r = subprocess.run(args, capture_output=True, text=True, timeout=120)
        if r.returncode != 0 or not wfile.exists():
            raise RenderError(f"SAPI synthesis failed: {r.stderr.strip()[:300]}")
        data = wfile.read_bytes()
    dur = wav_duration(data)
    return data, dur, proportional_words(text, 0.05, max(0.1, dur - 0.1))
