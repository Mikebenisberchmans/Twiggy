"""Speech on two Hugging Face ZeroGPU Spaces, through gradio_client.

Endpoint names and parameters were read from each Space's app.py (December 2026):
  STT  /transcribe(audio_path, style) -> str
  TTS  /speak_stream(text, lang, voice, normalize, seed, randomize) -> yields
       {"type": "audio", "audio": b64} ..., {"type": "done"} or {"type": "error", "message"}
  TTS  /warmup() -> {"warm": true, "seconds": n}
Arguments are passed by name, so a renamed parameter fails loudly instead of shifting values.
Run scripts/check_spaces.py to compare these with the live schemas.
"""

from __future__ import annotations

import asyncio
import json
import logging
import tempfile
import time
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from contextlib import aclosing, suppress
from pathlib import Path
from typing import Any

from gradio_client import Client, handle_file

from twiggy.config import Settings
from twiggy.speech.provider import SpeechError

log = logging.getLogger(__name__)
WARM_FOR_SECONDS = 300
POLL_SECONDS = 0.05


def classify_error(raw: str) -> SpeechError:
    """Map host error text to a fixed, safe message. The raw text is logged, never returned."""
    low = raw.lower()
    if "quota" in low or "zerogpu runs limit" in low:
        return SpeechError(
            "Today's free voice quota is used up. You can carry on by typing.",
            code="VOICE_QUOTA_EXCEEDED",
        )
    if any(s in low for s in ("401", "403", "unauthorized", "invalid credentials")):
        return SpeechError("Voice is not set up correctly on the server.", code="VOICE_AUTH")
    if any(s in low for s in ("timeout", "timed out", "queue", "no gpu was available")):
        return SpeechError(
            "The voice engine is busy. Try again in a moment, or type instead.",
            code="VOICE_TIMEOUT",
        )
    return SpeechError("The voice engine is unavailable or still starting. Try again, or type.")


def _payload(item: Any) -> dict[str, Any]:
    while isinstance(item, (list, tuple)) and item:
        item = item[0]
    if isinstance(item, str):
        with suppress(json.JSONDecodeError):
            item = json.loads(item)
    if not isinstance(item, dict) or "type" not in item:
        log.error("unexpected TTS payload: %.200r", item)
        raise SpeechError("The voice engine sent an unexpected reply.", code="VOICE_BAD_RESPONSE")
    return item


class HuggingFaceSpeech:
    name = "huggingface-zerogpu"

    def __init__(self, settings: Settings, client_factory: Callable[..., Any] = Client) -> None:
        self.s = settings
        self._factory = client_factory
        self._clients: dict[str, Any] = {}
        # One GPU request at a time: the TTS Space has one seat and the quota is shared.
        self._gpu = asyncio.Lock()
        self._warm_until = 0.0
        self._warming = asyncio.Lock()

    async def _client(self, space: str) -> Any:
        if space not in self._clients:
            token = self.s.hf_token or None
            self._clients[space] = await asyncio.wait_for(
                asyncio.to_thread(self._factory, space, token=token, verbose=False),
                self.s.voice_connect_timeout_seconds,
            )
        return self._clients[space]

    async def _run(
        self, space: str, api_name: str, limit_seconds: float, **kwargs: Any
    ) -> AsyncGenerator[Any]:
        """Yield the job's outputs as they arrive; cancel the job if we stop early."""
        try:
            await asyncio.wait_for(self._gpu.acquire(), self.s.voice_queue_timeout_seconds)
        except TimeoutError:
            raise SpeechError(
                "The voice engine is busy with another request.", code="VOICE_BUSY"
            ) from None
        job = None
        try:
            client = await self._client(space)
            job = client.submit(api_name=api_name, **kwargs)
            deadline = time.monotonic() + limit_seconds
            sent = 0
            while True:
                done = job.done()  # read before outputs(), so nothing is missed at the end
                outputs = job.outputs()
                for item in outputs[sent:]:
                    yield item
                sent = len(outputs)
                if done:
                    break
                if time.monotonic() > deadline:
                    raise TimeoutError("timed out")
                await asyncio.sleep(POLL_SECONDS)
            if (exc := job.exception()) is not None:
                raise exc
            if sent == 0:
                yield job.result()
        except SpeechError:
            raise
        except Exception as exc:
            log.warning("speech call %s%s failed: %s: %s", space, api_name, type(exc).__name__, exc)
            self._clients.pop(space, None)  # reconnect next time; the Space may have restarted
            raise classify_error(f"{type(exc).__name__} {exc}") from None
        finally:
            if job is not None and not job.done():
                job.cancel()
            self._gpu.release()

    async def warmup(self) -> None:
        async with self._warming:  # two tabs entering Live mode share one GPU call
            if time.monotonic() < self._warm_until:
                return
            async with aclosing(
                self._run(self.s.tts_space_id, "/warmup", self.s.warmup_timeout_seconds)
            ) as outputs:
                async for _ in outputs:
                    pass
            self._warm_until = time.monotonic() + WARM_FOR_SECONDS

    async def transcribe(self, wav_16k_mono: bytes, *, style: str) -> str:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "clip.wav"
            path.write_bytes(wav_16k_mono)
            result: Any = None
            async with aclosing(
                self._run(
                    self.s.stt_space_id,
                    "/transcribe",
                    self.s.stt_timeout_seconds,
                    audio_path=handle_file(str(path)),
                    style=style,
                )
            ) as outputs:
                async for item in outputs:
                    result = item
        if not isinstance(result, str):
            log.error("unexpected STT result: %.200r", result)
            raise SpeechError(
                "The voice engine sent an unexpected reply.", code="VOICE_BAD_RESPONSE"
            )
        return result.strip()

    async def synthesize(
        self, text: str, *, lang: str, voice: str, normalize: bool
    ) -> AsyncIterator[str]:
        heard = False
        async with aclosing(
            self._run(
                self.s.tts_space_id,
                "/speak_stream",
                self.s.tts_timeout_seconds,
                text=text,
                lang=lang,
                voice=voice,
                normalize=normalize,
                seed=0,
                randomize=True,
            )
        ) as outputs:
            async for item in outputs:
                data = _payload(item)
                if data["type"] == "error":
                    log.warning("TTS error event: %.300s", data.get("message"))
                    raise classify_error(str(data.get("message")))
                if data["type"] == "audio" and isinstance(data.get("audio"), str):
                    heard = True
                    yield data["audio"]
        if not heard:
            raise SpeechError("The voice engine produced no audio.", code="VOICE_BAD_RESPONSE")
        self._warm_until = time.monotonic() + WARM_FOR_SECONDS
