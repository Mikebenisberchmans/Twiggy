"""What a speech host must offer. Moving to another GPU host means one new class and VOICE_PROVIDER."""

from __future__ import annotations

from collections.abc import AsyncIterator
from functools import lru_cache
from typing import Protocol

from twiggy.config import get_settings
from twiggy.errors import DomainError

SAMPLE_RATE = 24_000  # PCM16 mono, what synthesize() yields


class SpeechError(DomainError):
    """A speech-host failure with a message that is safe to show. Never carries host output."""

    status_code = 503
    default_code = "VOICE_UNAVAILABLE"


class SpeechProvider(Protocol):
    name: str

    async def warmup(self) -> None: ...

    async def transcribe(self, wav_16k_mono: bytes, *, style: str) -> str: ...

    def synthesize(
        self, text: str, *, lang: str, voice: str, normalize: bool
    ) -> AsyncIterator[str]:
        """Base64 PCM16 chunks for one piece of at most 1200 characters."""
        ...


@lru_cache
def get_provider() -> SpeechProvider:
    settings = get_settings()
    if settings.voice_provider == "huggingface":
        from twiggy.speech.huggingface import HuggingFaceSpeech

        return HuggingFaceSpeech(settings)
    raise SpeechError("No speech provider is configured.", code="VOICE_NOT_CONFIGURED")
