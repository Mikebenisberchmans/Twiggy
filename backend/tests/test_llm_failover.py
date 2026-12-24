"""Two API keys: which one is used after rate limits and other failures."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from tests.test_agent import delta, sse
from twiggy.agent import llm as llm_mod
from twiggy.agent.llm import LLMError, OpenAICompatLLM
from twiggy.config import get_settings

OK = sse(delta(content="ok"), "[DONE]")


class Provider:
    """Answers per key with the queued statuses, then 200."""

    def __init__(self, **queued):
        self.queued = {k: list(v) for k, v in queued.items()}
        self.seen: list[tuple[str, str]] = []  # (key, model)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        key = request.headers["authorization"].removeprefix("Bearer ")
        self.seen.append((key, json.loads(request.content)["model"]))
        if self.queued.get(key):
            status = self.queued[key].pop(0)
            text = "API key not valid" if status == 400 else "busy"
            return httpx.Response(status, text=text)
        return httpx.Response(200, content=OK)

    @property
    def keys(self) -> list[str]:
        return [k for k, _ in self.seen]


@pytest.fixture
def clock(monkeypatch):
    """Sleeping advances a fake clock, so cooldowns are tested without waiting."""
    state = {"now": 1000.0, "slept": []}

    async def sleep(seconds):
        state["slept"].append(seconds)
        state["now"] += seconds

    monkeypatch.setattr(llm_mod.asyncio, "sleep", sleep)
    monkeypatch.setattr(llm_mod.time, "monotonic", lambda: state["now"])
    return state


def client(monkeypatch, provider, secondary="k2", retries=3, **settings) -> OpenAICompatLLM:
    s = get_settings()
    values = {
        "llm_api_key": "k1", "llm_secondary_api_key": secondary, "llm_model": "m1",
        "llm_secondary_model": None, "llm_fallback_model": None, "llm_max_retries": retries,
    } | settings  # fmt: skip
    for name, value in values.items():
        monkeypatch.setattr(s, name, value)
    return OpenAICompatLLM(s, httpx.AsyncClient(transport=httpx.MockTransport(provider)))


async def ask(llm) -> str:
    return (await llm.complete([], [])).content


async def test_429_promotes_the_secondary_at_once_and_it_stays(monkeypatch, clock):
    p = Provider(k1=[429])
    llm = client(monkeypatch, p, llm_secondary_model="m2")
    assert await ask(llm) == "ok"
    assert p.seen == [("k1", "m1"), ("k2", "m2")] and clock["slept"] == []
    clock["now"] += 3600  # the primary has long recovered, but no switch back without a 429
    await ask(llm)
    assert p.keys[-1] == "k2"


async def test_the_old_primary_takes_over_when_the_new_one_is_limited(monkeypatch, clock):
    p = Provider(k1=[429], k2=[])
    llm = client(monkeypatch, p)
    await ask(llm)
    p.queued["k2"] = [429]
    clock["now"] += 3600
    await ask(llm)
    assert p.keys == ["k1", "k2", "k2", "k1"] and clock["slept"] == []


async def test_both_limited_waits_for_the_first_to_recover(monkeypatch, clock):
    p = Provider(k1=[429], k2=[429])
    assert await ask(client(monkeypatch, p)) == "ok"
    assert p.keys == ["k1", "k2", "k1"]
    assert clock["slept"] == [llm_mod.DEFAULT_KEY_COOLDOWN]


async def test_gives_up_when_both_stay_limited_without_a_final_wait(monkeypatch, clock):
    p = Provider(k1=[429] * 20, k2=[429] * 20)
    with pytest.raises(LLMError, match="unavailable"):
        await ask(client(monkeypatch, p, retries=2))
    assert len(p.seen) == 4 and len(clock["slept"]) == 2  # one free switch, then two retries


async def test_switch_happens_even_with_no_retries_left(monkeypatch, clock):
    assert await ask(client(monkeypatch, Provider(k1=[429]), retries=0)) == "ok"


@pytest.mark.parametrize("status", [500, 503, 408])
async def test_other_errors_stay_on_the_same_key(monkeypatch, clock, status):
    p = Provider(k1=[status])
    await ask(client(monkeypatch, p))
    assert p.keys == ["k1", "k1"] and len(clock["slept"]) == 1


async def test_without_a_second_key_429_backs_off_as_before(monkeypatch, clock):
    p = Provider(k1=[429, 429])
    llm = client(monkeypatch, p, secondary=None, llm_fallback_model="small")
    await ask(llm)
    assert p.seen == [("k1", "m1"), ("k1", "m1"), ("k1", "small")]
    assert len(clock["slept"]) == 2


async def test_429_with_two_keys_does_not_change_model(monkeypatch, clock):
    p = Provider(k1=[429], k2=[429])
    await ask(client(monkeypatch, p, llm_fallback_model="small"))
    assert {model for _, model in p.seen} == {"m1"}


@pytest.mark.parametrize("status", [400, 401, 403])
async def test_a_rejected_secondary_key_hands_back_to_the_primary(monkeypatch, clock, status):
    p = Provider(k1=[429], k2=[status])
    llm = client(monkeypatch, p)
    assert await ask(llm) == "ok"
    assert p.keys == ["k1", "k2", "k1"]
    p.queued["k1"] = [429]
    await ask(llm)
    assert "k2" not in p.keys[3:]  # never tried again


async def test_a_rejected_primary_key_is_an_error(monkeypatch, clock):
    p = Provider(k1=[401])
    with pytest.raises(LLMError, match="401"):
        await ask(client(monkeypatch, p))
    assert p.keys == ["k1"]


async def test_concurrent_429s_do_not_flip_back(monkeypatch, clock):
    both_sent = asyncio.Event()
    keys: list[str] = []

    async def handler(request):
        key = request.headers["authorization"].removeprefix("Bearer ")
        keys.append(key)
        if key == "k2":
            return httpx.Response(200, content=OK)
        if keys.count("k1") == 2:
            both_sent.set()
        await both_sent.wait()
        return httpx.Response(429, text="busy")

    llm = client(monkeypatch, handler)
    assert await asyncio.gather(ask(llm), ask(llm)) == ["ok", "ok"]
    assert keys == ["k1", "k1", "k2", "k2"]


async def test_keys_never_reach_the_logs(monkeypatch, clock, caplog):
    llm = client(monkeypatch, Provider(**{"secret-one": [429], "secret-two": [503]}),
                 secondary="secret-two", llm_api_key="secret-one")  # fmt: skip
    await ask(llm)
    assert "secondary key is now in use" in caplog.text
    assert "secret-one" not in caplog.text and "secret-two" not in caplog.text
