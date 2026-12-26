"""Voice API. The browser talks only to these routes, so HF_TOKEN never leaves the server."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import aclosing
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from twiggy.api.deps import SlidingWindowLimiter, UserId
from twiggy.config import get_settings
from twiggy.errors import ValidationFailed
from twiggy.schemas import Language
from twiggy.speech import audio, catalog, text
from twiggy.speech.provider import SAMPLE_RATE, SpeechError, SpeechProvider, get_provider

router = APIRouter(prefix="/api/voice", tags=["voice"])
Provider = Annotated[SpeechProvider, Depends(get_provider)]

_limit = SlidingWindowLimiter(per_minute=15)  # per user and route
_preview_cache: dict[tuple[str, str], list[str]] = {}


class SynthesizeIn(BaseModel):
    text: str = Field(min_length=1, max_length=8000)
    language: Language = "hinglish"
    voice: str = Field(max_length=40)
    normalize: bool = True


class PreviewIn(BaseModel):
    language: Language = "hinglish"
    voice: str = Field(max_length=40)


def _voice(name: str) -> str:
    voice = catalog.canonical_voice(name)
    if voice is None:
        raise ValidationFailed(f"Unknown voice. Choose one of: {', '.join(catalog.VOICES)}.",
                               code="UNKNOWN_VOICE")  # fmt: skip
    return voice


def _sse_response(events: AsyncIterator[dict[str, Any]]) -> StreamingResponse:
    async def stream() -> AsyncIterator[bytes]:
        async with aclosing(events) as evs:  # type: ignore[type-var]
            try:
                async for ev in evs:
                    yield f"data: {json.dumps(ev)}\n\n".encode()
            except SpeechError as exc:
                ev = {"type": "error", "code": exc.code, "message": exc.message}
                yield f"data: {json.dumps(ev)}\n\n".encode()

    return StreamingResponse(
        stream(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )  # fmt: skip


async def _speak(
    provider: SpeechProvider, chunks: list[str], lang: str, voice: str, normalize: bool
) -> AsyncIterator[dict[str, Any]]:
    for chunk in chunks:
        async with aclosing(
            provider.synthesize(chunk, lang=lang, voice=voice, normalize=normalize)  # type: ignore[type-var]
        ) as parts:
            async for pcm in parts:
                yield {"type": "audio", "audio": pcm, "sample_rate": SAMPLE_RATE}
    yield {"type": "done"}


@router.get("/config")
async def config(uid: UserId) -> dict[str, Any]:
    s = get_settings()
    return {
        "provider": s.voice_provider,
        "languages": list(catalog.TTS_LANG),
        "default_language": s.default_language,
        "default_voice": s.default_voice,
        "max_record_seconds": audio.MAX_SECONDS,
        "voices": [
            {"name": name, "group": key, "group_label": label}
            for key, label, names in catalog.GROUPS
            for name in names
        ],
    }


@router.post("/warmup")
async def warmup(uid: UserId, provider: Provider) -> dict[str, bool]:
    _limit.check(f"warmup:{uid}")
    await provider.warmup()
    return {"warm": True}


@router.post("/transcribe")
async def transcribe(
    request: Request,
    uid: UserId,
    provider: Provider,
    language: Annotated[Language, Query()] = "hinglish",
) -> dict[str, str]:
    """Body: a WAV file (Content-Type audio/wav), at most 30 seconds."""
    _limit.check(f"stt:{uid}")
    body = bytearray()
    async for part in request.stream():
        body += part
        if len(body) > audio.MAX_UPLOAD_BYTES:
            break  # to_16k_mono refuses it
    wav = audio.to_16k_mono(bytes(body))
    # "mixed" keeps English words in Latin script, which suits both modes.
    return {"text": await provider.transcribe(wav, style="mixed"), "language": language}


@router.post("/synthesize")
async def synthesize(body: SynthesizeIn, uid: UserId, provider: Provider) -> StreamingResponse:
    _limit.check(f"tts:{uid}")
    voice = _voice(body.voice)
    chunks = text.speech_chunks(body.text)
    lang = catalog.TTS_LANG[body.language]
    return _sse_response(_speak(provider, chunks, lang, voice, body.normalize))


@router.post("/preview")
async def preview(body: PreviewIn, uid: UserId, provider: Provider) -> StreamingResponse:
    _limit.check(f"preview:{uid}")
    voice = _voice(body.voice)
    key = (voice, body.language)

    async def events() -> AsyncIterator[dict[str, Any]]:
        if key in _preview_cache:
            for pcm in _preview_cache[key]:
                yield {"type": "audio", "audio": pcm, "sample_rate": SAMPLE_RATE}
            yield {"type": "done"}
            return
        got: list[str] = []
        line = [catalog.PREVIEW_TEXT[body.language]]
        async for ev in _speak(provider, line, catalog.TTS_LANG[body.language], voice, True):
            if ev["type"] == "audio":
                got.append(ev["audio"])
            elif ev["type"] == "done":
                _preview_cache[key] = got
            yield ev

    return _sse_response(events())
