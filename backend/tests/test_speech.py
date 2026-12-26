"""Voice: language switching, consent by voice, speakable text, audio limits, host errors.
gradio_client is faked; nothing here touches Hugging Face."""

from __future__ import annotations

import io
import json
import wave

import pytest

from twiggy.agent import gate
from twiggy.agent.genie import system_prompt
from twiggy.config import Settings
from twiggy.errors import ValidationFailed
from twiggy.speech import audio, catalog, text
from twiggy.speech.huggingface import HuggingFaceSpeech, classify_error
from twiggy.speech.provider import SpeechError, get_provider


def make_wav(seconds: float, rate: int = 16_000, channels: int = 1) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x01\x00" * int(seconds * rate) * channels)
    return buf.getvalue()


def test_prompt_switches_language():
    english = system_prompt("food", "p", "english")
    hinglish = system_prompt("food", "p", "hinglish", spoken=True)
    assert "English only" in english and "Roman" not in english and "VOICE:" not in english
    assert "Hinglish" in hinglish and "Roman" in hinglish and "VOICE:" in hinglish


def test_voice_validation():
    assert len(catalog.VOICES) == len(set(catalog.VOICES)) == 20
    assert catalog.canonical_voice(" ahana ") == "Ahana"
    assert catalog.canonical_voice("Bob") is None and catalog.canonical_voice("") is None


def test_text_is_cleaned_for_speech():
    said = text.sanitize(
        "**Paneer** ₹280 🌿\n- see [menu](http://x.y/z)\n```\ncode\n```\nhttps://a.b/c"
    )
    assert said == "Paneer ₹280. see menu."
    assert text.speech_chunks("OK.") == [] and text.speech_chunks("```x```") == []


@pytest.mark.parametrize(
    "reply", ["This is a sentence. " * 200, "word " * 900, "x" * 3000 + " and more words"]
)
def test_chunks_respect_the_cap(reply):
    chunks = text.speech_chunks(reply)
    assert chunks and all(0 < len(c) <= text.MAX_CHARS for c in chunks)


def test_last_chunk_is_not_a_fragment():
    chunks = text.speech_chunks("Alpha beta gamma delta. Eta theta iota kappa. Ok.", limit=48)
    assert all(len(c.split()) >= 3 for c in chunks)


def test_audio_limits_and_conversion():
    out = audio.to_16k_mono(make_wav(2, rate=48_000, channels=2))
    with wave.open(io.BytesIO(out)) as w:
        assert (w.getframerate(), w.getnchannels(), w.getnframes()) == (16_000, 1, 32_000)
    assert audio.to_16k_mono(make_wav(30))
    for bad, code in [
        (make_wav(30.1), "AUDIO_TOO_LONG"),
        (make_wav(0.05), "AUDIO_TOO_SHORT"),
        (b"not audio", "BAD_AUDIO"),
    ]:
        with pytest.raises(ValidationFailed) as exc:
            audio.to_16k_mono(bad)
        assert exc.value.code == code


@pytest.mark.parametrize("said", ["yes", "haan kar do", "हाँ", "हां कर दो"])
def test_spoken_yes_never_orders(said):
    state = gate.GateState(stage="AWAIT_CONFIRM", confirmation_id="c", total=5, asked=True)
    reply = gate.on_user_message(state, said, via_voice=True)
    assert reply and "Confirm order" in reply and state.stage == "AWAIT_CONFIRM"
    gate.on_user_message(state, "", button_confirm=True)
    assert state.stage == "CLEARED" and state.direct


def test_hindi_script_yes_and_no_are_understood():
    assert gate.is_affirmative("हाँ।") and gate.is_affirmative("हां कर दो")
    assert not gate.is_affirmative("हाँ लेकिन") and not gate.is_affirmative("नहीं")
    assert gate.is_refusal("नहीं") and gate.is_refusal("मत करो")
    state = gate.GateState(stage="AWAIT_CONFIRM", confirmation_id="c", asked=True)
    assert gate.on_user_message(state, "नहीं", via_voice=True) and state.stage == "NONE"


def test_spoken_yes_cannot_loosen_settings():
    state = gate.GateState(pending_prefs={"budget": 9}, pending_changes=["budget"])
    assert gate.on_user_message(state, "yes", via_voice=True)
    assert state.pending_prefs and not state.prefs_cleared


class FakeJob:
    def __init__(self, outputs, error=None):
        self._outputs, self._error, self.cancelled, self.finished = outputs, error, False, True

    def done(self):
        return self.finished

    def outputs(self):
        return self._outputs

    def exception(self):
        return self._error

    def result(self):
        return self._outputs[0] if self._outputs else None

    def cancel(self):
        self.cancelled = True


class FakeClient:
    def __init__(self, job):
        self.job, self.calls = job, []

    def submit(self, **kw):
        self.calls.append(kw)
        return self.job


def speech(job):
    client = FakeClient(job)
    return HuggingFaceSpeech(Settings(), client_factory=lambda *a, **k: client), client


async def collect(provider):
    return [
        c
        async for c in provider.synthesize(
            "hello there friend", lang="en", voice="Ahana", normalize=True
        )
    ]


async def test_stream_and_parameters():
    provider, client = speech(FakeJob([{"type": "audio", "audio": "AAA="}, [{"type": "done"}]]))
    assert await collect(provider) == ["AAA="]
    assert client.calls[0]["api_name"] == "/speak_stream" and client.calls[0]["normalize"] is True


@pytest.mark.parametrize(
    "job",
    [
        FakeJob([{"type": "error", "message": "You have exceeded your GPU quota (60s left)"}]),
        FakeJob([], error=RuntimeError("You have exceeded your ZeroGPU runs limit hf_secret")),
    ],
)
async def test_quota_errors_are_clean(job):
    provider, _ = speech(job)
    with pytest.raises(SpeechError) as exc:
        await collect(provider)
    assert exc.value.code == "VOICE_QUOTA_EXCEEDED" and "hf_secret" not in exc.value.message


def test_other_errors_are_classified():
    assert classify_error("503 Space is sleeping").code == "VOICE_UNAVAILABLE"
    assert classify_error("Request timed out").code == "VOICE_TIMEOUT"
    assert classify_error("401 Unauthorized").status_code != 401  # must not log the user out


async def test_closing_early_cancels_the_job():
    job = FakeJob([{"type": "audio", "audio": "AAA="}])
    job.finished = False
    provider, _ = speech(job)
    stream = provider.synthesize("hello there friend", lang="en", voice="Ahana", normalize=True)
    assert await anext(stream) == "AAA="
    await stream.aclose()
    assert job.cancelled and not provider._gpu.locked()


class StubProvider:
    name = "stub"

    async def warmup(self):
        raise SpeechError("used up", code="VOICE_QUOTA_EXCEEDED")

    async def transcribe(self, wav_16k_mono, *, style):
        return f"heard {style}"

    async def synthesize(self, text, *, lang, voice, normalize):
        yield f"{lang}-{voice}"


async def test_voice_routes(app, http, make_user):
    app.dependency_overrides[get_provider] = StubProvider
    try:
        u = await make_user()
        assert (await http.get("/api/voice/config")).status_code == 401
        assert len((await u.get("/api/voice/config")).json()["voices"]) == 20
        r = await u.post("/api/voice/warmup")
        assert r.json()["error"]["code"] == "VOICE_QUOTA_EXCEEDED"
        r = await http.post("/api/voice/transcribe", content=make_wav(1), headers=u.headers)
        assert r.json()["text"] == "heard mixed"
        body = {"text": "Your order is ready now.", "language": "hinglish", "voice": "ahana"}
        r = await u.post("/api/voice/synthesize", body)
        events = [json.loads(x[6:]) for x in r.text.split("\n\n") if x]
        assert events[0]["audio"] == "hi-Ahana" and events[-1] == {"type": "done"}
        r = await u.post("/api/voice/synthesize", body | {"voice": "Nobody"})
        assert r.status_code == 422 and r.json()["error"]["code"] == "UNKNOWN_VOICE"
    finally:
        app.dependency_overrides.pop(get_provider)


async def test_preferences_persist(http):
    signup = {"email": "voice-pref@example.com", "password": "password123", "city": "Pune"}
    r = await http.post("/api/auth/signup", json=signup)
    if r.status_code == 409:
        r = await http.post("/api/auth/login", json=signup)
    headers = {"Authorization": f"Bearer {r.json()['token']}"}
    r = await http.patch(
        "/api/me",
        headers=headers,
        json={"language": "english", "tts_voice": "siddhant", "voice_onboarded": True},
    )
    assert r.status_code == 200, r.text
    me = (await http.get("/api/me", headers=headers)).json()
    assert (me["language"], me["tts_voice"], me["voice_onboarded"]) == ("english", "Siddhant", True)
    r = await http.patch("/api/me", headers=headers, json={"tts_voice": "Nobody"})
    assert r.status_code == 422
