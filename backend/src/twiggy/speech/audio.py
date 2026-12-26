"""Validate an uploaded WAV clip and convert it to what the STT Space wants: 16 kHz mono PCM16."""

from __future__ import annotations

import array
import io
import sys
import wave

from twiggy.errors import ValidationFailed

TARGET_RATE = 16_000
MAX_SECONDS = 30
MAX_UPLOAD_BYTES = 6_000_000  # 30 s of 48 kHz stereo PCM16, plus the header


def _bad(message: str, code: str = "BAD_AUDIO") -> ValidationFailed:
    return ValidationFailed(message, code=code)


def to_16k_mono(data: bytes) -> bytes:
    if len(data) > MAX_UPLOAD_BYTES:
        raise _bad(f"Recordings can be at most {MAX_SECONDS} seconds.", "AUDIO_TOO_LONG")
    try:
        with wave.open(io.BytesIO(data)) as w:
            channels, width, rate = w.getnchannels(), w.getsampwidth(), w.getframerate()
            frames = w.readframes(w.getnframes())
    except (wave.Error, EOFError) as exc:
        raise _bad("Send the recording as a PCM WAV file.") from exc
    if width != 2 or channels < 1 or not 8_000 <= rate <= 96_000:
        raise _bad("Send 16-bit PCM WAV audio between 8 and 96 kHz.")
    samples = array.array("h", frames[: len(frames) - len(frames) % (2 * channels)])
    if sys.byteorder == "big":
        samples.byteswap()
    n = len(samples) // channels
    if n / rate > MAX_SECONDS:
        raise _bad(f"Recordings can be at most {MAX_SECONDS} seconds.", "AUDIO_TOO_LONG")
    if n < rate // 5:
        raise _bad("That recording was too short. Tap the mic and try again.", "AUDIO_TOO_SHORT")
    if channels > 1:
        samples = array.array(
            "h", (sum(samples[i * channels : (i + 1) * channels]) // channels for i in range(n))
        )
    if rate != TARGET_RATE:  # linear interpolation; the browser normally resamples before upload
        step = rate / TARGET_RATE
        out = array.array("h")
        for i in range(int(n / step)):
            pos = i * step
            j = int(pos)
            nxt = samples[min(j + 1, n - 1)]
            out.append(int(samples[j] + (nxt - samples[j]) * (pos - j)))
        samples = out
    if sys.byteorder == "big":
        samples.byteswap()
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(TARGET_RATE)
        w.writeframes(samples.tobytes())
    return buf.getvalue()
